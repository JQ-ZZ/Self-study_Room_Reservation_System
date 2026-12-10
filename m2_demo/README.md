# M2 · 整教室预约与审批

负责人：张海容（成员 B）

## 在系统里的位置

`main` 上三个业务模块和公共层都已合入，PR #1（M1）、#2（M3 + shared）、#3（M2）：

| 模块 | 负责人 | 目录 | 与 M2 的关系 |
|---|---|---|---|
| M1 自习座位预约 | A 夏永琪 | `m1_demo/` | M2 通过 HTTP 读教室/座位、写整教室限制，不读它的数据库 |
| M2 整教室预约与审批 | B 张海容 | `m2_demo/` | — |
| M3 物业报修工单 | C 张珈琪 | `m3/` | 和 M2 共用 M1 的限制来源，按来源分别解除，互不覆盖 |
| 公共层 | C 张珈琪 | `shared/` | 登录、RBAC、站内通知、操作审计；M2 的接入状态见下文 |

三个模块目前都是可运行的原型：M1、M3 用 SQLite + 原生页面，M2 在 Compose 里用 PostgreSQL、本地可切 SQLite。最终统一到 Vue 3 + Element Plus、PostgreSQL、SQLAlchemy + Alembic。

## 快速运行

前置 Docker + Compose。**M2 独立演示**（postgres + `m1_mock` + m2，不依赖其他模块），在仓库根目录执行：

```bash
cd m2_demo/deploy
docker compose up -d --build
cd ..
python3 m2_demo/scripts/smoke.py
```

- 演示页 <http://localhost:8080/demo/>，Swagger <http://localhost:8080/docs>
- M1 模拟服务 <http://localhost:8081/docs>，PostgreSQL `localhost:15432`（app/app，库 `m2_db`）
- 停止并清空数据（仓库根目录）：`cd m2_demo/deploy && docker compose down -v`

**全项目三模块**用根目录 `compose.yml`（m1 / m2 / m3 真实服务），入口与初始化见仓库根 `启动步骤.txt`。

不用 Docker：

```bash
python3 -m venv .venv
.venv/bin/pip install -r m2_demo/backend/services/m2/requirements-dev.txt -r m2_demo/backend/services/m1_mock/requirements.txt

# 终端 1：M1 模拟
(cd m2_demo/backend/services/m1_mock && ../../../.venv/bin/uvicorn app.main:app --port 8081)

# 终端 2：M2
(cd m2_demo/backend/services/m2 && \
  M2_DATABASE_URL=sqlite:///./m2.db M2_M1_BASE_URL=http://localhost:8081 \
  M2_AUTO_CREATE_TABLES=true ../../../.venv/bin/uvicorn app.main:app --port 8080)
```

对接 M1 真实服务时把 `M2_M1_BASE_URL` 指向 `http://127.0.0.1:8000`，适配层会处理 UTC→北京时间、字符串→整数教室 ID、演示身份头的转换。M1 没有 `/admin/state`，运维页会自动隐藏故障注入按钮，只保留只读限制列表。Docker 场景用 `host.docker.internal:8000`（Linux 需加 `extra_hosts`）。

## 功能

| 编号 | 功能 | 演示方式 |
|---|---|---|
| M2-01 | 提交教室预约申请 | 填写教室、时间、用途 |
| M2-02 | 权限门槛 | 学生不能审批、一级不能处理二级，返回 403 |
| M2-03 | 两级审批 | 待一级 → 待二级 → 已批准，逐级记录审批人和意见，同一人不能完成两级 |
| M2-04 | 冲突检查 | 同一教室重叠时段的第二份申请，二级审批返回 409，状态不变 |
| M2-05 | 超时撤销 | 后台扫描 `expires_at` 置为 `EXPIRED`（演示 90 秒） |
| M2-06 | 查询与取消 | 我的申请、审批轨迹、待审批列表；已批准且未开始可撤销并释放 |
| M2-07 | M2 → M1 状态写回 | 通过 HTTP 写 `M2:<application_id>` 整教室限制；驳回/撤销不产生限制 |

M2-07 的失败路径单独可演示：M1 故障时申请仍为「已批准」，但同步记录显示失败，后台退避重试；4xx 或 `active=0` 直接置 `DEAD`，不重试。审批结果和同步结果分开展示，M1 没确认就不会显示「已占用」。

演示账号（本地登录，不校验密码）：`student1` / `student2` / `teacher1` / `approver1` / `approver2` / `admin`，页面顶部切换。

## 关键设计

### 审批状态机

```text
PENDING_L1 ──一级通过──▶ PENDING_L2 ──二级通过──▶ APPROVED
    │                        │                        │
    ├─一级驳回─▶ REJECTED     ├─二级驳回─▶ REJECTED     └─开始前撤销─▶ CANCELLED（写回 RELEASE）
    ├─申请人撤销─▶ CANCELLED   ├─申请人撤销─▶ CANCELLED
    └─超时────▶ EXPIRED      └─超时────▶ EXPIRED
```

### 与 M1 的一致性：Outbox

审批通过与 `sync_records(OCCUPY, PENDING)` 在同一事务写入，后台任务调用 M1：

| M1 返回 | 处理 |
|---|---|
| 2xx | `SUCCEEDED` |
| 网络错误 / 5xx | `FAILED`，2/4/8/16/32 秒退避重试 |
| 4xx，或 2xx 但 `active=0` | `DEAD`，人工在运维台重试 |
| 超过最大次数 | `DEAD` |

### 冲突控制

- 提交时查 M2 已批准占用，提前 409。
- 二级审批通过前先做 `GET /api/seats` 只读预检，命中 `M1:个人预约` / `M2:*` / `M3:*` 返回 409，申请保持 `PENDING_L2`。预检是网络调用（默认 3 秒超时），**放在事务之外**：SQLite 下 `BEGIN IMMEDIATE` 从第一次读就持有写锁，把调用裹在锁里会让所有写请求排队（实测另一请求等待 1.8s → 0.01s）。
- 预检通过后重开事务、重读申请状态（防止预检期间被他人处理或超时撤销），再在 `room_locks` 行锁内检查 M2 冲突后落库。
- M1 临时不可用不阻塞审批，继续写 outbox 由后台重试；预检与写回之间的竞态由 outbox 的 409 兜底。
- SQLite 测试环境没有行锁，顺序用例仍可验证规则。

### 超时任务

`expires_at` 提交时写入，后台线程每 3 秒扫描（`M2_SYNC_INTERVAL_SECONDS`），不依赖页面刷新；单轮最多撤销 200 条（`EXPIRE_BATCH`），积压时逐轮消化。

每条同步记录由**条件 UPDATE 抢占**：抢占时把 `next_retry_at` 推后 60 秒当作租约，因此多副本下同一条记录只会被一个进程处理，进程崩在调用途中租约到期自动恢复，不依赖进程内锁。抢占与结果写回各是独立短事务，M1 调用不持有数据库写锁——否则一轮 50 条 × 3 秒超时最长会连续占锁约 150 秒。

M1↔M2 双向契约见 [`docs/api/m1-m2-contract.md`](docs/api/m1-m2-contract.md)，M2 接口全量契约见 [`docs/api/m2-api-contract.md`](docs/api/m2-api-contract.md)，需求与验收标准见 [`docs/requirements/m2.md`](docs/requirements/m2.md)。

## 接口契约

对外接口已整理成 [`docs/api/m2-api-contract.md`](docs/api/m2-api-contract.md)（v1.0，M2 侧已确认）。冻结状态：

| 部分 | 范围 | 状态 |
|---|---|---|
| M2 对外业务 API | 申请/审批/查询/撤销、教室列表、同步记录与运维、元信息，共 5 个 router | **已冻结** |
| M2 → M1 消费 | `/api/meta`、`/api/seats`、`POST`/`DELETE /api/integrations/restrictions` | 待 A 会签（A-01～A-09） |
| M2 → 公共层消费 | 认证、RBAC、服务 token、通知、审计 | 待 C 会签（C-01～C-08） |

**A 需确认 9 项**，影响最大的三条：

- **A-01** 已释放编号再次提交，M1 现在返回 `200 + active=0`，应改为 409。M2 已用「识别 `active=0` 转不可重试失败」兜住，但语义应由 M1 明确。
- **A-03** `GET /api/seats` 返回空数组时 M2 判为冲突。若 M1 有合法空数组场景，该教室将永远无法审批通过。
- **A-09** 占用请求体是否接受 `reason`（用途）字段 —— B 决定把 `purpose` 同步给 M1。

**C 需确认 8 项**，其中两条是业务口径而非技术问题：

- **C-01** 认证归属：公共层用 Bearer 会话令牌（服务端存摘要、每次查库），M2 自带 JWT（角色烧在令牌里、8 小时才刷新）。PR #7 已按「适配层双模式」落地：配了 `COMMON_BASE_URL` 走公共层，否则回退自带 JWT。
- **C-03** **学生能否申请整教室**：公共层 `student` 权限现已包含 `m2:apply`，与 M2 允许学生申请一致，该冲突已消除。

**B 已决定 8 项**（B-01～B-08）：演示接口统一受 `M2_DEMO_MODE` 门控、新增 `M2_CORS_ORIGINS`、`ApplicationOut` 补 `updated_at`、`SweepResult` 补 `skipped`，其中 5 项排期 v1.1、2 项转 A 会签。

## 测试

```bash
cd m2_demo/backend/services/m2
# 以下命令在装好 requirements-dev.txt 的环境执行（CI 中为仓库根的 .venv-m2）
python -m ruff check .
python -m pytest                          # 27 passed

# 故障注入：故意破坏实现，确认测试真的能发现（对应 M2 的三条不变量）
python check_mutations.py skip-room-conflict    # 去掉同教室时段冲突检查
python check_mutations.py skip-sync-record      # 审批通过后不写 outbox
python check_mutations.py ignore-sync-failure   # 同步失败也标成功

# 空库迁移与漂移检查
M2_DATABASE_URL=sqlite:////tmp/m2_empty.db python -m alembic upgrade head
M2_DATABASE_URL=sqlite:////tmp/m2_empty.db python -m alembic check
```

用例覆盖两级审批、越权、冲突、超时、M1 适配、同步失败重试、撤销释放。`check_mutations.py` 逐条破坏实现后跑对应用例，**测试必须失败**；如果仍然通过，说明那条断言是恒真的、没有保护住不变量。`scripts/smoke.py` 走完整链路：登录 → 读 M1 教室 → 提交 → 两级审批 → outbox 写回 → 校验 M1 限制 → 撤销 → 释放校验。

## 与公共层的联调

公共层（`shared/`）随 PR #2 合入，M2 侧接入在 PR #7 完成。当前状态：

| 能力 | 公共层提供 | M2 当前 | 状态 |
|---|---|---|---|
| 认证 | `POST /api/auth/login` 发 Bearer 会话令牌，`GET /api/auth/me` 校验，服务端存令牌摘要 | `auth.py` 适配层：配了 `COMMON_BASE_URL` 就走公共层校验，未配则退回自带 JWT 与演示账号 | 已接入（双模式） |
| RBAC | 角色含 `student` / `approver` / `approver_l1` / `approver_l2` / `technician` / `admin`，权限含 `m2:apply`、`m2:approve` | 公共层角色原样透传；两级审批的级别由 M2 审批步骤按 `approver_l1` / `approver_l2` 判定 | 已接入 |
| 通知 | `POST /api/integrations/notifications`，`X-Service-Token`，按 `event_id` 幂等 | `common_events.py`：审批记录插入时同事务写本地 outbox，后台按 `event_id` 幂等投递，失败退避重试 | 已接入 |
| 审计 | `POST /api/integrations/audit`，同样用服务凭据和幂等键 | 同上，与通知共用一套 outbox | 已接入 |
| 服务间认证 | `service_source` 已识别 `M2` 服务凭据 | 调 M1 支持 `M1_SERVICE_TOKEN_M2`；未配时仍用 `X-Demo-User: admin` | 部分接入，取决于 A 侧是否启用服务 token |

两点需要知道：适配层保留了自带 JWT 作为回退，因此 27 个用例不依赖公共层即可运行；通知与审计走**本地事务 outbox**，公共层不可用时事件留在待发送状态，不会丢失也不会阻塞审批。

## 工程化状态

PR #7 已完成全项目工程整合，M2 作为其中一个服务被纳入。以下为 `main` 上的实际状态：

| 项目 | 状态 | 说明 |
|---|---|---|
| Alembic 空库迁移 | 已跑通 | `0001_init` + `0002_common_events`，`upgrade head` + `alembic check` 通过 |
| pytest | 已跑通 | 27 个用例（`test_m2_flow` 12、`test_m1_client` 13、`test_unified_events` 2），在 CI 中执行 |
| 反向验证 | 已启用 | `check_mutations.py` 三条变异（冲突检查、outbox 记账、同步失败标记）在 CI 的故障注入阶段执行，测试必须因此失败 |
| CI | 已启用 | 根目录 `.github/workflows/ci.yml`：静态检查与单元回归 → 三模块真实 HTTP 集成 → 关键测试故障注入（M2 三条 + M3 两条）→ 完整容器构建 → 打包绑定 SHA 的不可变镜像 |
| 测试环境自动部署 | 已实现 | `main` 推送后 `staging` job 自动调用 `deploy.yml`，经 SSH 部署到 `/opt/self-study-room/staging` 并校验版本与迁移 |
| 生产审批发布 | 已实现 | `production` 环境配置 Required reviewers 且 `can_admins_bypass=false`；`deploy.yml` 的 `guard` job 用 API 断言强制校验这两条，未配置则拒绝发布 |
| 回滚 | 已实现 | `rollback.yml` 走同一套部署链路，按**完整提交 SHA** 选版本；每次部署先备份再切换 |
| 版本 tag | **未落地** | 仓库目前无任何 tag，发布与回滚以 40 位提交 SHA 定位，尚未满足「从部署版本 tag 找到对应提交」 |
| 全项目迁移链 | 未统一 | M1 仍无 Alembic；M2 两条（`0001`/`0002`）、M3 一条（`c0001`），三条链未合并为统一版本链 |
| 全项目 Compose | 已纳入三模块 | 根 `compose.yml` 构建 m1 / m2 / m3 三个真实服务及各自数据卷；前端尚未容器化 |

分支与发布规范见 [`docs/repo-and-ci-plan.md`](docs/repo-and-ci-plan.md)，五份决策记录见 [`docs/adr/`](docs/adr/)。

## 目录

```text
m2_demo/
├── backend/services/
│   ├── m2/            # FastAPI 服务：状态机、审批、outbox、定时任务、alembic、tests、web
│   └── m1_mock/       # 内存 M1，镜像 M1 的接口，供 Compose 与 CI 使用
├── web/               # 演示页面
├── deploy/compose.yml
├── scripts/smoke.py
├── docs/              # 需求、ADR、M1↔M2 契约、CI 方案、适配总结
└── deploy/compose.yml # M2 独立演示编排（postgres + m1_mock + m2）
```

全项目编排与流水线在**仓库根目录**：`compose.yml`（m1 / m2 / m3 三服务）、`.github/workflows/`（`ci.yml` / `deploy.yml` / `rollback.yml`）、`deploy/`（`remote.py` / `release.py` / `package.py` / `nginx.conf`）、`scripts/`（`integration_check.py` / `system.py`）。

## 十分钟演示

1. `student1` 提交 → `approver1` 通过 → `approver2` 通过，观察「同步中」→「已写回 M1」。
2. 运维台看 M1 限制里的 `M2:<application_id>` 和调用日志 `M2_OCCUPY`。
3. `student2` 提交同一教室重叠时段，二级审批被 409 拦下，状态保持「待二级审批」。
4. 运维台点「在 M1 制造个人预约」→ 再走一遍申请，二级审批返回「M1 侧冲突」。
5. 打开「模拟 M1 不可用」→ 新申请走完审批，同步记录变红但申请状态不谎报 → 关闭故障注入 → 重试变绿。
6. 提交后不审批，等 90 秒或点「立即执行超时扫描」→ 变为「超时撤销」，审批轨迹有系统记录。
7. 对已批准未开始的申请「撤销并释放」→ M1 限制被解除。
8. 工程证据：`docker compose ps`、`/docs`、`/version`、Alembic 迁移、CI 配置。

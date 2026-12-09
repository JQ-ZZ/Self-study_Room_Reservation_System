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

前置 Docker + Compose，在**仓库根目录**执行：

```bash
cd m2_demo/deploy
docker compose up -d --build
cd ..
python3 scripts/smoke.py
```

- 演示页 <http://localhost:8080/demo/>，Swagger <http://localhost:8080/docs>
- M1 模拟服务 <http://localhost:8081/docs>，PostgreSQL `localhost:15432`（app/app，库 `m2_db`）
- 停止并清空数据（仓库根目录）：`cd m2_demo/deploy && docker compose down -v`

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
- 二级审批通过前：`room_locks` 行 `SELECT … FOR UPDATE` 锁内检查 M2 冲突，再调 `GET /api/seats` 只读预检，命中 `M1:个人预约` / `M2:*` / `M3:*` 返回 409，申请保持 `PENDING_L2`。
- M1 临时不可用不阻塞审批，继续写 outbox 由后台重试；预检与写回之间的竞态由 outbox 的 409 兜底。
- SQLite 测试环境没有行锁，顺序用例仍可验证规则。

### 超时任务

`expires_at` 提交时写入，后台线程每 3 秒扫描（`M2_SYNC_INTERVAL_SECONDS`），不依赖页面刷新。多副本部署需换成 `FOR UPDATE SKIP LOCKED` 抢占或独立 scheduler。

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

- **C-01** 认证归属：公共层用 Bearer 会话令牌（服务端存摘要、每次查库），M2 自带 JWT（角色烧在令牌里、8 小时才刷新）。这决定前端拿谁的令牌。
- **C-03** **学生能否申请整教室**：公共层 `student` 权限里没有 `m2:apply`，但 M2 当前允许学生申请。接入后学生将无法提交，需 B 与 C 一起定口径。

**B 已决定 8 项**（B-01～B-08）：演示接口统一受 `M2_DEMO_MODE` 门控、新增 `M2_CORS_ORIGINS`、`ApplicationOut` 补 `updated_at`、`SweepResult` 补 `skipped`，其中 5 项排期 v1.1、2 项转 A 会签。

## 测试

```bash
cd m2_demo/backend/services/m2
../../../.venv/bin/ruff check .
../../../.venv/bin/pytest                 # 25 passed
M2_DATABASE_URL=sqlite:////tmp/m2_empty.db ../../../.venv/bin/alembic upgrade head
M2_DATABASE_URL=sqlite:////tmp/m2_empty.db ../../../.venv/bin/alembic check
```

用例覆盖两级审批、越权、冲突、超时、M1 适配、同步失败重试、撤销释放。`scripts/smoke.py` 走完整链路：登录 → 读 M1 教室 → 提交 → 两级审批 → outbox 写回 → 校验 M1 限制 → 撤销 → 释放校验。

## 与公共层的联调

公共层（`shared/`）已随 PR #2 合入，接口是现成的：

| 能力 | 公共层已提供 | M2 当前 | 待办（B） |
|---|---|---|---|
| 认证 | `POST /api/auth/login` 发 Bearer 会话令牌，`GET /api/auth/me` 校验，服务端存令牌摘要 | 自带本地 JWT + 演示账号，不校验密码 | 改为调用公共层校验，去掉本地演示身份 |
| RBAC | 四角色 `student/approver/technician/admin`，权限含 `m2:apply`、`m2:approve` | 演示 `approver_l1` / `approver_l2` 两级 | 两级区分放在 M2 的审批步骤里判定，不新增公共角色 |
| 通知 | `POST /api/integrations/notifications`，`X-Service-Token`，按 `event_id` 幂等 | 未接入 | 审批结果、驳回、超时撤销推送站内信 |
| 审计 | `POST /api/integrations/audit`，同样用服务凭据和幂等键 | 未接入 | 审批、驳回、撤销、人工重试写审计 |
| 服务间认证 | `service_source` 已识别 `M2` 服务凭据 | 调 M1 仍用 `X-Demo-User: admin` | 和 A 一起把 M1 侧换成服务 token，并统一带 offset 的时间格式 |

联调前需要对齐两处差异：公共层用的是**会话令牌、不是 JWT**，M2 走 HTTP 校验即可；公共层只有一个 `approver` 角色，两级审批的级别由 M2 自己的审批步骤决定。

## 工程化状态

| 项目 | 状态 | 说明 |
|---|---|---|
| Alembic 空库迁移 | 已跑通 | `0001_init`，`upgrade head` + `alembic check` 本地通过 |
| Docker Compose | 已跑通 | postgres + `m1_mock` + m2 三容器，冒烟通过；还不是「一套配置启动完整系统」 |
| pytest | 已跑通 | 25 passed，本地执行 |
| CI（lint / 测试 / 空库迁移 / 冒烟） | 未启用 | 4 条 workflow 写在 `m2_demo/.github/workflows/`，Actions 只认仓库根目录；文件内路径也按根目录写，需一并修正 |
| 测试环境自动部署 | 模板 | 还需 `DEPLOY_ENABLED`、SSH Secrets、服务器预 clone |
| 生产审批发布 / 回滚 | 模板 | 还需 `production` Environment 的 Required reviewers、`/srv/backup`、版本 tag；仓库目前无任何 tag |
| 全项目迁移链 / 全项目 Compose | 未完成 | M1 无 Alembic、M2 与 M3 各自一条链；Compose 未纳入真实 M1、M3、前端 |

CI/CD 目前是「配置写好、链路没通」，不是已实现。分支与发布规范见 [`docs/repo-and-ci-plan.md`](docs/repo-and-ci-plan.md)，五份决策记录见 [`docs/adr/`](docs/adr/)。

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
└── .github/workflows/ # CI 与部署配置，待迁到仓库根目录
```

## 十分钟演示

1. `student1` 提交 → `approver1` 通过 → `approver2` 通过，观察「同步中」→「已写回 M1」。
2. 运维台看 M1 限制里的 `M2:<application_id>` 和调用日志 `M2_OCCUPY`。
3. `student2` 提交同一教室重叠时段，二级审批被 409 拦下，状态保持「待二级审批」。
4. 运维台点「在 M1 制造个人预约」→ 再走一遍申请，二级审批返回「M1 侧冲突」。
5. 打开「模拟 M1 不可用」→ 新申请走完审批，同步记录变红但申请状态不谎报 → 关闭故障注入 → 重试变绿。
6. 提交后不审批，等 90 秒或点「立即执行超时扫描」→ 变为「超时撤销」，审批轨迹有系统记录。
7. 对已批准未开始的申请「撤销并释放」→ M1 限制被解除。
8. 工程证据：`docker compose ps`、`/docs`、`/version`、Alembic 迁移、CI 配置。

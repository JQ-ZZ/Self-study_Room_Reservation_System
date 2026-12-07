# 跨模块接口全景与冲突清单

日期：2026-12-07
状态：**B 起草，待 A / C 会签**。本文件不改变任何模块的实现，只把三个模块当前真实暴露的接口面、调用关系和彼此矛盾的地方记录下来，作为第 4 周跨模块集成的依据。
基线：`main` @ `39b557b`
范围：M1（`m1_demo/`）、M2（`m2_demo/`）、M3 + 公共层（`m3/`、`shared/`）
配套文档：[`m1-m2-contract.md`](../../m2_demo/docs/api/m1-m2-contract.md) v0.2、[`m2-api-contract.md`](../../m2_demo/docs/api/m2-api-contract.md) v1.0

---

## 0. 阅读指引

| 文档 | 覆盖 | 负责人 | 状态 |
|---|---|---|---|
| 本文件 | 三模块全景、调用关系、跨模块冲突 | B 起草 | 待 A/C 会签 |
| `m2_demo/docs/api/m2-api-contract.md` | M2 对外 API、M2→M1、M2→公共层 | B | §1 已冻结，§2/§3 待会签 |
| `m2_demo/docs/api/m1-m2-contract.md` | M1↔M2 双向契约 v0.2 | A 起草 | 第 8 节 6 条未确认 |
| `docs/api/m1-api-contract.md` | M1 对外 API（含 integrations） | B 起草 | 待 A 会签 |
| `docs/api/m3-api-contract.md` | M3 对外 API、M3→M1 | B 起草 | 待 C 会签 |
| `docs/M1演示与接口.md` | M1 演示脚本、需求追踪、接口表 | A | 已有，接口表较简 |

本文件第 4 节的冲突清单是核心。**这些冲突不解决，第 4 周的三人联合验收无法通过。**

---

## 1. 系统拓扑与调用关系

### 1.1 进程与数据库边界

| 模块 | 进程 | 数据库 | 迁移框架 | 身份来源 |
|---|---|---|---|---|
| M1 | 独立（`m1_demo/app.py`） | **SQLite**（`demo.sqlite3`，无迁移框架，`CREATE TABLE IF NOT EXISTS`） | 无 | `X-Demo-User` 硬编码三身份 |
| M2 | 独立（`m2_demo/backend/services/m2`） | 独立库（默认 SQLite `m2.db`，可配 PostgreSQL） | Alembic（`0001_init`） | 自带 JWT |
| M3 + 公共层 | **同一进程**（`m3/app.py` 挂载 `shared/routes.py`） | **同一数据库**（`m3_tickets` / `m3_history` / `m3_sync_jobs` + `c_users` / `c_sessions` / `c_notifications` / `c_audit` / `c_login_attempts`） | Alembic（`m3/migrations/`，`c_` 前缀） | Bearer 会话令牌 |

**这个边界差异决定了三件事**：

1. **M3 与公共层同进程同库**，所以 M3 的通知和审计是**直接写表**（`m3/service.py` 的 `record()` 在同一事务里调 `shared/events.py` 的 `audit()` / `notify()`），不走 HTTP。
2. **M2 是独立进程独立库**，所以 M2 的通知和审计**只能走 HTTP ingest**（`POST /api/integrations/notifications`、`/api/integrations/audit`），带 `X-Service-Token`。
3. **M1 完全独立**，既不接公共层也不接 Alembic，是三个模块里唯一没有迁移体系、没有真实认证的。

### 1.2 调用关系

```
                     ┌──────────────────────────────┐
                     │  M3 + 公共层（同一进程/同一库）  │
                     │  /api/auth/*  /api/users/*    │
                     │  /api/notifications  /api/audit│
                     │  /api/integrations/{notif,audit}│
                     │  /api/m3/*                    │
                     └──────┬───────────────┬────────┘
        直写 c_notifications │               │ HTTP GET /api/meta
        / c_audit（同事务）   │               │ HTTP POST/DELETE restrictions
                            │               ▼
                            │        ┌──────────────┐
                            │        │  M1（SQLite） │
                            │        │  /api/meta    │
                            │        │  /api/seats   │
                            │        │  /api/integrations/restrictions│
                            │        └──────▲───────┘
                            │               │ HTTP GET /api/meta
                            │               │ HTTP GET /api/seats
                            │               │ HTTP POST/DELETE restrictions
                     ┌──────┴───────────────┴────────┐
                     │  M2（独立进程/独立库）           │
                     │  /api/v1/applications  /rooms  │
                     │  /auth/*  /meta  /ops          │
                     │  outbox: sync_records          │
                     └───────────────────────────────┘
                            │
                            │ 尚未接入（消费数 = 0）
                            ▼
                     公共层 ingest（需 X-Service-Token）
```

### 1.3 跨模块 HTTP 调用清单

| 调用方 | 被调方 | 接口 | 触发时机 | 失败处理 |
|---|---|---|---|---|
| M2 | M1 | `GET /api/meta` | 教室列表页、审批前取教室信息 | 503 给前端 |
| M2 | M1 | `GET /api/seats?start&end&room_id` | 审批通过前冲突预检 | 抛 `M1Error`，由审批接口决定 |
| M2 | M1 | `POST /api/integrations/restrictions` | outbox OCCUPY | 可重试退避 / 不可重试置 DEAD |
| M2 | M1 | `DELETE /api/integrations/restrictions/M2/{id}` | outbox RELEASE | 同上 |
| M2 | M1 | `POST /api/reservations` | **仅演示**（制造冲突用） | — |
| M2 | M1 | `GET /api/admin/overview` | **仅演示**（`state()` 降级路径） | — |
| M3 | M1 | `GET /api/meta` | 创建工单校验教室、教室下拉 | 503 给前端 |
| M3 | M1 | `POST /api/integrations/restrictions` | 派单后 sync job `restrict` | 可重试 / `failed` + 手动 `/retry` |
| M3 | M1 | `DELETE /api/integrations/restrictions/M3/repair-{id}` | 验收通过后 sync job `release` | 同上 |
| M2 | 公共层 | `POST /api/integrations/notifications` | **未接入** | — |
| M2 | 公共层 | `POST /api/integrations/audit` | **未接入** | — |

---

## 2. 三模块接口面统计

| 模块 | 路由前缀 | 接口数 | 认证方式 | 权限检查 |
|---|---|---|---|---|
| M1 | `/api/*`、`/api/admin/*`、`/api/integrations/*`、`/api/demo/*` | 19 | `X-Demo-User`（`student-a` / `student-b` / `admin`） | `admin()` 仅判身份字符串 |
| M2 | `/api/v1/*`、`/auth/*` | 5 个 router（applications / rooms / auth / meta / ops） | 自带 JWT（HS256，8h） | 角色烧在令牌里 |
| M3 | `/api/m3/*`、`/health`、`/api/platform` | 11 | Bearer 会话令牌 | `require('tickets:*')` 查 `PERMISSIONS` |
| 公共层 | `/api/auth/*`、`/api/users/*`、`/api/notifications`、`/api/audit`、`/api/integrations/*` | 12 | Bearer 会话令牌 / `X-Service-Token` | `require()` + `service_source()` |

### 2.1 公共层权限矩阵（`shared/security.py`）

| 角色 | 权限 |
|---|---|
| `student` | `tickets:create`、`tickets:own`、`notifications:own`、`m1:book` |
| `approver` | 上述 + `m2:apply`、`m2:approve` |
| `technician` | `tickets:assigned`、`tickets:repair`、`notifications:own` |
| `admin` | `tickets:*`、`users:manage`、`audit:read`、`notifications:own`、`m1:book`、`m1:manage`、`m2:apply`、`m2:approve` |

**注意**：`student` **没有** `m2:apply`，`technician` **没有** `m1:book`。见 §4 冲突 X-02。

### 2.2 服务间凭据（`shared/security.py` 的 `service_source`）

```python
for source, expected in [('M1', settings.service_token_m1), ('M2', settings.service_token_m2)]:
```

公共层只承认 **M1 和 M2** 两个服务来源，**没有 M3**。这是正确的——M3 与公共层同进程，直接写表，不需要 ingest 凭据。但 `shared/events.py` 的 `audit()` / `notify()` 默认 `source='M3'`，即 M3 直写时来源标记为 M3。

---

## 3. 一致性机制对比

M2 和 M3 各自实现了一套 outbox，设计思路一致但实现差异很大。**这是 B 应当统一的部分。**

| 维度 | M2（`sync_records`） | M3（`m3_sync_jobs`） | 评价 |
|---|---|---|---|
| 状态值 | `PENDING` / `FAILED` / `SUCCEEDED` / `DEAD` / `SKIPPED` | `pending` / `retry` / `running` / `done` / `failed` | 语义不同：M2 有终态 `DEAD`，M3 无终态 |
| 唯一约束 | `(application_id, action)` | 无（每次 `queue()` 新建 uuid） | M2 天然防重复入队 |
| 租约 | **无** | `lease_until` + `lease_token`（60 秒） | **M3 更正确** |
| 并发保护 | `threading.Lock`（单进程内有效） | DB 条件 `UPDATE` + 租约（跨进程安全） | **M3 更正确** |
| 最终写入保护 | 无 | `WHERE lease_token = :token` 防过期 worker 覆盖 | **M3 更正确** |
| 退避 | `min(2^attempts, 60)` 秒 | `min(300, 2^min(attempts, 8))` 秒 | M3 退避更宽 |
| 次数上限 | `sync_max_attempts`（默认 5）后 `DEAD` | **无上限**，一直 `retry` | M2 会放弃，M3 永不放弃 |
| 手动重试 | 无独立端点（`POST /api/v1/ops/run-sweep` 触发整轮） | `POST /api/m3/tickets/{tid}/retry`（单条） | M3 可运维性更好 |
| 成功后的业务状态 | `SyncRecord` 只标 `SUCCEEDED`，不改 `Application.status` | 成功后才把工单推进：`starting`→`repairing`、`closing`→`closed` | **M3 状态机更严谨** |
| 失败记录 | `last_error`（截断 500） | `last_error`（截断 500）+ 写 `m3_history` | M3 留痕更完整 |

**结论**：M3 的队列实现（租约 + 条件 UPDATE + 成功后推进业务状态）明显更完备；M2 的 `threading.Lock` 在 Compose 多副本下会失效。M2 应向 M3 的模型收敛。

---

## 4. 跨模块冲突清单

> 编号规则：`X-` 跨模块冲突，`A-` 需 A 决策，`C-` 需 C 决策。严重度：**高** = 会导致联合验收失败或数据不一致；**中** = 语义不清，会在联调时踩坑；**低** = 演示期可接受，正式前需收。

### X-01【高】M1 拒绝在有个人预约的教室上创建限制，而 M3 不做预检 → 工单永久卡死

**M1 行为**（`m1_demo/app.py` 第 242-243 行）：

```python
if c.execute("SELECT 1 FROM reservations b JOIN seats s ON b.seat_id=s.id
              WHERE s.room_id=? AND b.status IN ('reserved','checked_in')
              AND b.start<? AND b.end>?", (p.room_id, end, start)).fetchone():
    fail(409, '该时段已有个人预约，需先协调取消')
```

**M2 有预检**（`m1_client.py` 的 `check_conflict()` 会查 `M1:个人预约` 并拒绝审批），所以正常流程不会撞上。

**M3 没有预检**（`m3/routes.py` 的 `assign()` 直接 `queue(db, ticket, 'restrict')`）。后果：

1. 教室已有学生预约 → M3 派单 → sync job 调 M1 → M1 返回 **409**；
2. M3 判 409 为**不可重试**（`m1_client.py`：`retryable = status >= 500 or status in (408, 429)`）→ `status='failed'`；
3. 管理员调 `POST /tickets/{tid}/retry` → 重新入队 → M1 **仍然返回 409** → 再次 `failed`；
4. 工单永久卡在 `starting`，M1 上没有限制，教室仍可被学生预约。

**这就是任务书第五部分描述的场景**，且 M3 侧无出路。

**需要 A 决定**（二选一）：

- **方案 A1（M1 强制接管）**：M1 允许创建限制，把冲突的个人预约标记为"被外部占用"，学生侧可见原因并可申请协调。语义上符合"教室被整间占用/维修"的业务事实。
- **方案 A2（调用方负责协调）**：保留 409，但 M1 必须提供"查询某教室某时段是否有个人预约"的接口（现有 `GET /api/seats` 可承担），且 M2/M3 在提交限制前必须预检并给出可操作的错误提示。

无论哪种，**M3 的 `/retry` 端点当前语义是"重试同一个必然失败的操作"**，需要一并调整。

### X-02【高】学生能否申请整教室：公共层与 M2 业务口径冲突

| 位置 | 结论 |
|---|---|
| 公共层 `PERMISSIONS['student']` | 无 `m2:apply` |
| M2 `APPLICANT_ROLES` | 含 `student` |

接入公共层后，学生将无法提交整教室预约申请。任务书 M2-02 只写"无权限用户不能申请或审批"，未规定学生算不算有权限。

**需要 B 与 C 共同定口径**（不是技术问题）。若决定"学生可申请"，C 需给 `student` 加 `m2:apply`；若决定"学生不可申请"，M2 需从 `APPLICANT_ROLES` 移除 `student`，并同步演示脚本与测试。

### X-03【高】M1 的 DELETE 对不存在的编号也返回 200，M2/M3 都无法察觉

**M1 行为**（第 247-252 行）：

```python
@app.delete('/api/integrations/restrictions/{source}/{external_id}')
def release(source: str, external_id: str, ...):
    admin(x_demo_user)
    with db(True) as c:
        c.execute('UPDATE restrictions SET active=0 WHERE source=? AND external_id=?', (source, external_id))
    return {'message': '已解除指定来源限制，其他限制继续有效'}
```

三个问题：

1. **不检查命中行数**，未命中也返回 200 + message；
2. **`source` 路径参数无格式校验**（POST 侧有 `pattern='^(M2|M3)$'`，DELETE 侧没有），任意字符串都返回 200；
3. **无幂等语义区分**：无法判断"已解除"和"从未存在"。

调用方现状：

| 调用方 | 校验 | 有效性 |
|---|---|---|
| M2 `release()` | 无（直接返回 `None`） | 释放一个从未占用的编号会**谎报成功** |
| M3 `release()` | `isinstance(data.get('message'), str)` | **无效**——M1 永远返回 message 字符串 |

**M2 的防御是不对称的**：`occupy()` 会主动识别 `200 + active=0` 并转成不可重试失败（`m1_client.py` 第 162-167 行），但 `release()` 完全不校验。**M3 反过来**：`restrict()` 校验了 `active != 1`，但 `release()` 的校验是假的。

**需要 A 明确**：DELETE 的响应是否区分"已解除 / 原本不存在"。建议返回 `{"released": true|false, "active": 0}`，并在 `source` 非法时返回 422。

### X-04【高】M1 幂等重放与首次创建的成功响应结构不同

**M1 行为**（第 238-245 行）：

| 场景 | 响应体 |
|---|---|
| 首次创建 | `{"id": 3, "message": "限制已生效"}` |
| 幂等重放（同参数） | `{"id": 3, "source": "M2", "external_id": "...", "room_id": 2, "start": "...", "end": "...", "active": 1}` |

**首次创建没有 `active` 字段**，重放有。调用方只能靠"字段是否存在"来判断：

- M3 `restrict()`：`data.get('active', 1) != 1` —— 靠默认值 1 兼容了两种结构（凑巧可用）；
- M2 `occupy()`：`"active" in payload and not payload["active"]` —— 首次创建时字段不存在，**跳过整个检查**。

两者都依赖了脆弱的信号。**契约必须冻结成功响应结构**：建议 M1 统一返回完整 restriction 对象（含 `active`），调用方一律按 `active == 1` 判定生效。

### X-05【中】`room_id` 类型不一致：M1 整数、M2 字符串、M3 整数

| 模块 | 字段 | 类型 |
|---|---|---|
| M1 | `rooms.id` / `restrictions.room_id` | `INTEGER` |
| M2 | `applications.room_id` | `String(32)`，`m1_client._room_id()` 做 `int()` 转换 |
| M3 | `m3_tickets.room_id` | `Integer` |

M2 在适配层边界做了转换（`list_rooms()` 把 `id` 转成 `str`），所以 M2 对外 API 的 `room_id` 是字符串，前端拿到的也是字符串；而 M3 对外是整数。**同一个教室在 M2 和 M3 的 API 里类型不同**，前端要分别处理。

**需要三方统一**。建议：对外一律用字符串（业务标识与数据库类型解耦），或一律用整数（M1 是主数据源）。

### X-06【中】M3 维修限制是无限期的，会阻断该教室的 M2 审批

M3 的 `restrict()` 写死 `'end': '9999-12-31T23:59:59'`，注释明确"不按预计完工时间自动放开，只有管理员验收后才解除"。

M2 的 `check_conflict()` 查 `GET /api/seats`，M1 的 `sources()` 会把时间重叠的 M3 限制算进 `sources`，所以 M2 会判冲突并拒绝审批。

**行为本身正确**（维修中的教室不应被整教室预约），但这是**跨模块业务规则**，需要三方确认，并写进契约：**M3 维修期间，该教室无法通过 M2 审批；M3 验收通过解除限制后，M2 才能审批该教室**。

另需确认：M3 无限期限制与 M2 的 `max_application_hours`（默认 12 小时）叠加时，`GET /api/seats` 的时段查询会不会因跨年而异常。当前 M1 用字符串比较 `start<? AND end>?`，`9999-12-31T23:59:59` 可行，但**没有测试覆盖**。

### X-07【中】三套认证并存，服务间认证未打通

| 方向 | 现状 |
|---|---|
| 前端 → M1 | `X-Demo-User`（三身份硬编码，**可伪造**） |
| 前端 → M2 | 自带 JWT（`M2_JWT_SECRET` 默认 `demo-only-secret-change-me`；`POST /auth/login` 只要 username **不要密码**） |
| 前端 → M3/公共层 | Bearer 会话令牌（scrypt 密码、登录限流、令牌只存 SHA-256 摘要） |
| M2 → M1 | `X-Demo-User: admin`（硬编码 `M2_M1_DEMO_USER`） |
| M3 → M1 | `m1_mode=demo` 时 `X-Demo-User: admin`；`m1_mode=service` 时 `Authorization: Bearer {m1_service_token}` |
| M2 → 公共层 | **未接入**，且 M2 的 `Settings` 里**没有任何公共层配置项**（无 base_url、无 service token） |

**关键事实：M1 不认 Bearer。** `identity()` 只检查 `x_demo_user in ('student-a','student-b','admin')`。所以 M3 的 `m1_mode=service` 模式**必然 401**，`M3_M1_SERVICE_TOKEN` 配了也没用。

**需要三方决定**：服务间调用用什么凭据。若统一到公共层签发的服务令牌，M1 需要改造支持 Bearer（目前 M1 连认证都是 demo）。

### X-08【中】M1 缺少查询单条限制的接口，M2/M3 无法确认同步结果

M1 只提供 `GET /api/admin/overview`（返回**全部** restrictions，需 admin 身份）来查看限制状态。**没有 `GET /api/integrations/restrictions/{source}/{external_id}`**。

后果：M2/M3 在 outbox 失败后，无法用服务身份查询"我那条限制现在是什么状态"，只能调管理接口或直接重放 POST。

**需要 A 补一个按 `(source, external_id)` 查询的接口**，返回 `active` 与有效区间。这是 X-03、X-04 的配套需求。

### X-09【低】M2 的演示用个人预约硬编码座位编号

`m1_client.create_personal_booking()` 写死 `seat_id = (room - 1) * 24 + 1`，依赖 M1 初始化时"每间教室 24 个座位"的顺序。但 M1 的 `POST /api/admin/seats` 可以新增座位，管理员操作后该假设失效。

**归入 B 的演示接口门控范围**（与 `m2-api-contract.md` 的 B-01 同批），联调前改为"取该教室第一个可用座位"。

### X-10【低】M1 的 `outlet` 参数语义易误读

`GET /api/seats?outlet=false` 的 SQL 是 `(?=0 OR s.outlet=1)`，`outlet=false` 表示**不过滤**而不是"只要无插座座位"。前端容易误解。

**需要 A 在契约里写明**，或增加 `outlet` 三态（`true` / `false` / 不传）。

### X-11【低】M3 直写通知/审计没有稳定幂等键

`shared/events.py` 的 `audit()` / `notify()` 默认 `event_id=uuid4()`（随机）。M3 每次调用 `record()` 都生成新 uuid，所以**同一逻辑事件重放会产生重复通知和审计**。

而公共层 ingest 接口要求调用方提供 `event_id`（`source` 由 token 决定），同一 `(source, event_id)` 内容不同返回 409。

**建议 M3 改用稳定键**（如 `f'{ticket.id}:{action}'`），与 ingest 语义对齐。

---

## 5. 时间与时区约定

| 模块 | 内部存储 | 对外序列化 | 对 M1 传参 |
|---|---|---|---|
| M1 | 北京时间 naive（`datetime.now(TZ).replace(tzinfo=None)`） | ISO 8601 **无时区后缀** | — |
| M2 | **UTC naive** | `isoformat() + "Z"` | `to_m1_time()` 转北京时间并去后缀 |
| M3 | naive（`clock` 注入，默认 `now`） | `isoformat(timespec='seconds')` | 直接 `maintenance_start.isoformat()` |

**M1 强制要求无时区后缀**（`interval()`：`if a.tzinfo or b.tzinfo: fail(422, '请使用北京时间，不携带时区后缀')`）。

**风险点**：

1. M2 对外是 UTC+Z，前端传参若不带后缀，M2 会**当作 UTC 解释**（与北京时间差 8 小时）。已在 `m2-api-contract.md` §1.3 记录。
2. M3 的 `restrict()` 直接把 `maintenance_start` 序列化传给 M1。**若 M3 的 clock 返回 aware datetime，会被 M1 判 422。** 当前默认 clock 是 naive，但 clock 是可注入的（测试里常注入固定值），**契约必须写明"M3 传给 M1 的时间必须是北京时间 naive"**。
3. M3 硬编码 `'end': '9999-12-31T23:59:59'` 无时区后缀，符合 M1 要求。

---

## 6. 建议的联调推进顺序

按依赖关系排，**前一步不完成，后一步无法验证**。

| 步骤 | 内容 | 参与方 | 阻塞项 |
|---|---|---|---|
| 1 | 定 X-02（学生权限）、X-05（`room_id` 类型）、X-07（服务间凭据）三个口径 | A+B+C | 无 |
| 2 | A 决策 X-01（限制与个人预约冲突）、X-03（DELETE 语义）、X-04（响应结构）、X-08（查询接口） | A 主导，B 提需求 | 步骤 1 的 X-07 |
| 3 | M2 按公共层改造：认证走 `/api/auth/me`、通知/审计走 ingest、新增公共层配置项 | B | X-02、X-07 |
| 4 | M3 补预检（若选 X-01 方案 A2）、稳定 `event_id`（X-11） | C | X-01 |
| 5 | M2 outbox 向 M3 的租约模型收敛（§3） | B | 无（可并行） |
| 6 | 三人联合验收：任务书第 4 周 6 个场景 | A+B+C | 以上全部 |

**第 4 周联合验收 6 个场景的当前可达成性**：

| 场景 | 当前状态 | 阻塞项 |
|---|---|---|
| M2 审批通过后查询 M1，同一时段座位不可预约 | 可达成（走 mock 或真实 M1 均可） | — |
| M2 审批未通过/撤销，不留下错误占用 | 可达成 | X-03（释放语义） |
| M3 工单进入维修中，目标教室座位全部下架 | **可能失败** | X-01（教室有个人预约时永久卡死） |
| M3 维修验收通过，解除维修限制 | 可达成 | X-03（释放校验是假的，但方向安全） |
| 同时存在 M2 占用与 M3 维修，解除其一另一个仍有效 | 可达成（M1 的 `sources()` 按来源分别计算） | — |
| M1 暂时不可用，M2/M3 不谎报成功、有失败记录并能重试 | 部分达成 | M2 的 `release()` 不校验（X-03）；M3 的 `/retry` 对必然失败的操作无意义（X-01） |

---

## 7. 变更记录

| 版本 | 日期 | 变更 |
|---|---|---|
| v0.1 | 2026-12-07 | B 起草：三模块接口全景、调用关系、一致性机制对比、11 条跨模块冲突、联调顺序建议 |

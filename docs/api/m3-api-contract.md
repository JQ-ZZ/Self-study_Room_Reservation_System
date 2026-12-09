# M3 物业报修工单 · 对外接口契约（含公共层）

日期：2026-12-07
状态：**B 起草，待成员 C 会签**。本文件逐条对照 `m3/` 与 `shared/` 的实际行为记录，不改动实现；需要 C 决策的项集中在第 9 节。
基线：`main` @ `39b557b`，`m3/routes.py`（11 个路由）+ `shared/routes.py`（12 个路由）
配套：[`cross-module-overview.md`](cross-module-overview.md)、[`../../m2_demo/docs/api/m2-api-contract.md`](../../m2_demo/docs/api/m2-api-contract.md) §3

---

## 0. 架构前提

**M3 与公共层是同一进程、同一数据库**（`m3/app.py` 挂载 `shared/routes.py` 的 router，共用 `shared/db.py` 的 `Base` 与同一 Alembic 迁移链 `m3/migrations/`）。

这个前提决定了三件事：

1. **M3 的通知与审计直接写表**，不走 HTTP ingest。`m3/service.py` 的 `record()` 在同一事务里调用 `shared/events.py` 的 `audit()` / `notify()`。
2. **公共层的 `service_source()` 只承认 M1 和 M2 两个服务来源**，没有 M3——这是正确的，M3 不需要 ingest 凭据。
3. **M2 不能模仿 M3 的做法**。M2 是独立进程独立库，通知和审计只能走 `POST /api/integrations/notifications` 与 `/api/integrations/audit`。

表命名前缀：公共层 `c_users` / `c_sessions` / `c_notifications` / `c_audit` / `c_login_attempts`；M3 `m3_tickets` / `m3_history` / `m3_sync_jobs`。

---

## 1. 通用约定

### 1.1 认证【现状】

| 场景 | 方式 |
|---|---|
| 用户请求 | `Authorization: Bearer {access_token}`，令牌由 `POST /api/auth/login` 签发 |
| 服务间 ingest | `X-Service-Token: {token}`，只能是 `service_token_m1` 或 `service_token_m2` |

**会话令牌机制**（`shared/security.py`）：

```python
def current_user(request, authorization: str = Header(default='')):
    scheme, _, token = authorization.partition(' ')
    if scheme.lower() != 'bearer' or not token or len(token) > 256:
        raise HTTPException(401, '请先登录', headers={'WWW-Authenticate': 'Bearer'})
    with request.app.state.sessions() as db:
        session = db.get(Session, digest_token(token))
        user = db.get(User, session.user_id) if session and session.expires > request.app.state.clock() else None
        if not user or not user.active:
            raise HTTPException(401, '会话已过期或账号已停用')
        return user
```

| 特性 | 说明 |
|---|---|
| 令牌存储 | **只存 SHA-256 摘要**（`digest_token`），不存明文 |
| 校验方式 | **每次请求查库**，不能本地验签 |
| 有效期 | `M3_SESSION_HOURS`（默认 8 小时） |
| 停用即失效 | `user.active=False` 或会话过期 → 401 |
| 令牌长度上限 | 256 字符，超长 401 |

**这对 M2 意味着**：M2 无法在本地验证公共层令牌，必须走 HTTP 调 `/api/auth/me`（或自行查 `c_sessions` 表——但跨库直查违反模块边界，不建议）。

### 1.2 请求体校验【现状】

`shared/routes.py` 的 `Input` 基类：

```python
class Input(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
```

| 行为 | 说明 |
|---|---|
| **额外字段** | **拒绝（422）**——调用方多传字段会失败 |
| 字符串 | 自动 `strip()` |
| 例外 | `Login` / `PasswordChange` 覆盖为 `str_strip_whitespace=False`（密码不做 strip） |

M2 接入 ingest 时必须严格按字段名传参。

### 1.3 权限矩阵【现状】

`shared/security.py` 的 `PERMISSIONS`：

| 角色 | 权限 |
|---|---|
| `student` | `tickets:create`、`tickets:own`、`notifications:own`、`m1:book` |
| `approver` | 上述 + `m2:apply`、`m2:approve` |
| `technician` | `tickets:assigned`、`tickets:repair`、`notifications:own` |
| `admin` | `tickets:create`、`tickets:all`、`tickets:assign`、`tickets:accept`、`tickets:retry`、`users:manage`、`audit:read`、`notifications:own`、`m1:book`、`m1:manage`、`m2:apply`、`m2:approve` |

`require(permission)` 依赖：`permission not in PERMISSIONS[user.role]` → 403 `当前角色无权执行此操作`。

**M2 需注意**：`student` 没有 `m2:apply`（见 `cross-module-overview.md` X-02）；`technician` 没有 `m1:book`。

### 1.4 错误响应

统一 `{"detail": "原因"}`。

| 码 | 含义 |
|---|---|
| 401 | 未登录 / 会话失效 / 无效服务凭据 |
| 403 | 角色无权限 / 只能处理指派给自己的工单 / 只有报修人可以评价 |
| 404 | 工单不存在（**含越权访问**）、教室不存在、收件人不存在 |
| 409 | 状态机不允许、工单已评价、教室已停用、没有可重试任务、事件编号内容冲突 |
| 422 | 入参校验失败、只能指派启用的维修人员 |
| 429 | 登录尝试过多 |
| 503 | M1 不可用（教室列表 / 创建工单） |

**越权一律返回 404 而非 403**（`visible_ticket`）：非 admin 访问不属于自己的工单返回 404 `工单不存在`，不泄露工单是否存在。这是正确的安全设计。

---

## 2. M3 工单接口

路由前缀 `/api/m3`。

### 2.1 `GET /api/m3/rooms`【现状】

需登录。代理调用 M1 `GET /api/meta`，返回教室数组。M1 不可用 → 503。

**M3 不缓存教室主数据**，M1 挂了就无法创建工单。

### 2.2 `POST /api/m3/tickets`【现状】201

权限：`tickets:create`。

请求体：

| 字段 | 类型 | 约束 |
|---|---|---|
| `room_id` | int | `> 0` |
| `description` | string | 长度 5–2000 |

处理流程：

| 顺序 | 检查 | 失败响应 |
|---|---|---|
| 1 | 权限 | 401 / 403 |
| 2 | 调 M1 `rooms()` | 503 |
| 3 | 教室在 M1 列表中 | 404 `教室不存在` |
| 4 | `room['active']` 为真 | 409 `教室已停用，请联系管理员` |
| 5 | 创建工单 | 201 |

工单初始值：`state='pending'`、`due = created + M3_SLA_HOURS`、`escalated=False`、`version=1`，并写一条 `created` 历史 + 通知（报修人 + 全体 admin）。

### 2.3 `GET /api/m3/tickets`【现状】

需登录。查询参数：`state`（可选）、`offset`（≥0，默认 0）、`limit`（1–100，默认 50）。

**可见性**：非 admin 只能看到 `reporter_id == user.id` 或 `assignee_id == user.id` 的工单；admin 看全部。

返回 `{"items": [...], "total": N, "offset": N, "limit": N}`，按 `created DESC, id` 排序。

### 2.4 `GET /api/m3/tickets/{tid}`【现状】

需登录 + 可见性检查（不可见 → 404）。返回完整视图，**额外含 `history` 数组**。

### 2.5 `POST /api/m3/tickets/{tid}/assign`【现状】202

权限：`tickets:assign`（仅 admin）。

请求体 `{"assignee_id": "uuid"}`（1–36 字符）。

| 顺序 | 检查 | 失败响应 |
|---|---|---|
| 1 | 工单存在 | 404 |
| 2 | `state IN ('pending', 'repairing')` | 409 `当前工单状态不允许该操作` |
| 3 | 被指派人是**启用**的 `technician` | 422 `只能指派启用的维修人员` |
| 4 | `state == 'pending'` → 置 `starting`、记 `maintenance_start`、入队 `restrict` 任务 | 202 |

**注意**：在 `repairing` 状态再次派单只换人，**不会重新入队 `restrict`**。

**不做 M1 冲突预检**——这是 `cross-module-overview.md` X-01 的根源。

### 2.6 `POST /api/m3/tickets/{tid}/complete`【现状】

权限：`tickets:repair`（technician）。

请求体 `{"note": "..."}`（2–2000）。

| 顺序 | 检查 | 失败响应 |
|---|---|---|
| 1 | 可见性 | 404 |
| 2 | `assignee_id == user.id` | 403 `只能处理指派给自己的工单` |
| 3 | `state == 'repairing'` | 409 |
| 4 | 置 `awaiting_acceptance`、记 `repair_note` | 200 |

### 2.7 `POST /api/m3/tickets/{tid}/accept`【现状】

权限：`tickets:accept`（仅 admin）。

请求体 `{"note": "...", "approved": true|false}`（`note` 2–2000）。

| `approved` | 结果 |
|---|---|
| `true` | `state='closing'`，入队 `release` 任务 |
| `false` | `state='repairing'`（驳回，继续维修），**不入队** |

前置：`state == 'awaiting_acceptance'`，否则 409。

### 2.8 `POST /api/m3/tickets/{tid}/review`【现状】

需登录。请求体 `{"rating": 1-5, "comment": "..."}`（comment ≤ 1000）。

| 顺序 | 检查 | 失败响应 |
|---|---|---|
| 1 | 可见性 | 404 |
| 2 | `reporter_id == user.id` | 403 `只有报修人可以评价` |
| 3 | `state == 'closed'` | 409 |
| 4 | `rating IS NULL` | 409 `该工单已评价` |
| 5 | 写入评分 | 200 |

**只能评价一次**。

### 2.9 `POST /api/m3/tickets/{tid}/retry`【现状】202

权限：`tickets:retry`（仅 admin）。无请求体。

| 顺序 | 检查 | 失败响应 |
|---|---|---|
| 1 | 工单存在 | 404 |
| 2 | `state IN ('starting', 'closing')` | 409 |
| 3 | 存在 `status IN ('retry','failed')` 的 sync job | 409 `没有可重试的失败任务，或任务正在执行` |
| 4 | 条件 UPDATE 抢租约（`lease_token IS NULL`） | `rowcount != 1` → 409 `任务正在执行，请稍后刷新` |
| 5 | 置 `pending`、`next_run=now` | 202 |

---

## 3. 工单状态机

```
  pending ──assign──▶ starting ──restrict 同步成功──▶ repairing ──complete──▶ awaiting_acceptance
                         │                              ▲                           │
                         │ restrict 失败                │ accept(approved=false)     │ accept(approved=true)
                         │ (retry / failed)             └───────────────────────────┤
                         ▼                                                          ▼
                    卡住，需 /retry                                              closing
                                                                                    │
                                                    release 失败 ◀─────────────────┤
                                                    (retry / failed)               │ release 同步成功
                                                                                    ▼
                                                                                  closed ──review──▶ (评分)
```

| 状态 | 含义 | 进入方式 |
|---|---|---|
| `pending` | 待派单 | 创建工单 |
| `starting` | 已派单，等 M1 维修限制生效 | `assign` |
| `repairing` | 维修中 | `restrict` 同步成功 / 验收驳回 |
| `awaiting_acceptance` | 待验收 | `complete` |
| `closing` | 验收通过，等 M1 解除限制 | `accept(approved=true)` |
| `closed` | 已关闭 | `release` 同步成功 |

**关键设计**：`starting` 和 `closing` 是两个**中间态**，业务状态由同步任务推进，而不是由 HTTP 请求直接推进。这保证了"M1 未确认前不谎报成功"。

**超时升级**（`worker.py` 的 `escalate_once`）：`state != 'closed'` 且 `escalated=False` 且 `due <= now` → 置 `escalated=True` + 写 `escalated` 历史 + 通知。**只升级一次**，用乐观锁（`version_id_col`）防并发重复升级。

**超时升级不改变 `state`**，只打标记并发通知。

---

## 4. 工单视图结构

`ticket_view()` 返回：

| 字段 | 类型 | 说明 |
|---|---|---|
| `id` | string(36) | uuid4 |
| `reporter_id` | string(36) | 外键 `c_users.id` |
| `room_id` | **int** | M1 教室主键 |
| `room_name` | string(100) | 创建时从 M1 快照 |
| `description` | string | — |
| `state` | string(32) | 见 §3 |
| `assignee_id` | string(36) \| null | 外键 `c_users.id` |
| `created` / `updated` / `due` | datetime | naive |
| `escalated` | bool | 超时升级标记 |
| `maintenance_start` | datetime \| null | `assign` 时设置 |
| `repair_note` / `acceptance_note` / `review` | string | 默认空串 |
| `rating` | int \| null | 1–5，DB 有 CHECK 约束 |
| `version` | int | 乐观锁版本号 |
| `sync_jobs` | array | 见下 |
| `history` | array | **仅详情接口** |

`sync_jobs[]`：`{id, operation, status, attempts, next_run, last_error}`
`history[]`：`{id, actor, action, note, created}`

**`action` 取值**：`created`、`assigned`、`completed`、`accepted`、`rejected`、`reviewed`、`retry_requested`、`sync_failed`、`sync_succeeded`、`escalated`。

**注意**：`ticket_view` **不返回 `history` 以外的操作审计**；审计在 `c_audit` 表（`GET /api/audit`）。

---

## 5. M3 → M1 调用

M3 通过 `m3/m1_client.py` 访问 M1，**不导入 `m1_demo`、不访问其表**。

### 5.1 认证头【现状】

```python
self.headers = ({'X-Demo-User': 'admin'} if settings.m1_mode == 'demo'
                else {'Authorization': f'Bearer {settings.m1_service_token}'})
```

**`m1_mode='service'` 当前必然失败**——M1 的 `identity()` 只认 `X-Demo-User` 三个值，不认 Bearer。见 `cross-module-overview.md` X-07。

### 5.2 错误分类【现状】

| 情况 | `retryable` | message |
|---|---|---|
| `httpx.TransportError`（连接失败/超时） | **True** | `M1 网络连接失败或超时` |
| 401 | False | `M1 HTTP 401: 认证失败` |
| 403 | False | `M1 HTTP 403: 无权限` |
| 404 | False | `M1 HTTP 404: 教室或接口不存在` |
| **409** | **False** | `M1 HTTP 409: 已有预约或幂等参数冲突，请协调处理` |
| 422 | False | `M1 HTTP 422: 参数不符合 M1 契约` |
| 408 / 429 / 5xx | **True** | `M1 HTTP {code}: 上游请求失败` |
| 响应非 JSON | True | `M1 返回非 JSON 响应` |
| 响应非 dict | True | `M1 响应结构不符合契约` |

**不持久化上游原始响应**（避免记录令牌、堆栈）。

### 5.3 `restrict()`【现状】

```python
data = self.request('POST', '/api/integrations/restrictions', json={
    'source': 'M3', 'external_id': f'repair-{ticket.id}', 'room_id': ticket.room_id,
    'start': ticket.maintenance_start.isoformat(timespec='seconds'),
    'end': '9999-12-31T23:59:59',
})
if not isinstance(data.get('id'), int) or data.get('active', 1) != 1:
    raise M1Error('M1 限制未确认生效；可能已被外部解除', retryable=False)
```

| 特征 | 说明 |
|---|---|
| 幂等键 | `external_id = repair-{ticket.id}`（7 + 36 = 43 字符，≤ M1 的 80 上限） |
| 起始时间 | `maintenance_start`（派单时刻），naive |
| 结束时间 | **硬编码 `9999-12-31T23:59:59`**——不按预计完工时间放开，只有验收后才解除 |
| 生效校验 | `id` 必须是 int 且 `active` 为真（**首次创建靠默认值 1 通过**） |

### 5.4 `release()`【现状】

```python
data = self.request('DELETE', f'/api/integrations/restrictions/M3/repair-{ticket.id}')
if not isinstance(data.get('message'), str):
    raise M1Error('M1 未返回解除确认')
```

**这个校验无效**——M1 的 DELETE 无条件返回 `{"message": "..."}`，无论是否命中。释放一个从未创建的限制也会"成功"。见 X-03。

### 5.5 `rooms()`【现状】

```python
data = self.request('GET', '/api/meta')
rooms = data.get('rooms')
if not isinstance(rooms, list) or any(
        not isinstance(r, dict) or not {'id', 'name', 'active'} <= r.keys() for r in rooms):
    raise M1Error('M1 空间列表结构错误')
```

**强校验**：每个 room 必须含 `id`、`name`、`active` 三个键，缺一即失败。

---

## 6. M3 同步任务队列（`m3_sync_jobs`）

### 6.1 表结构

| 字段 | 类型 | 说明 |
|---|---|---|
| `id` | string(36) | uuid4 主键 |
| `ticket_id` | string(36) | 外键 `m3_tickets.id` |
| `operation` | string(16) | `restrict` / `release` |
| `status` | string(20) | `pending` / `running` / `retry` / `done` / `failed` |
| `attempts` | int | 每次认领 +1 |
| `next_run` | datetime | 下次可执行时间 |
| `lease_until` | datetime \| null | 租约到期（60 秒） |
| `lease_token` | string(36) \| null | 认领者标识 |
| `last_error` | string(500) | 截断保存 |
| `created` | datetime | — |

**无唯一约束**——每次 `queue()` 新建一条。与 M2 的 `UNIQUE(application_id, action)` 不同。

### 6.2 执行流程（`worker.py` 的 `sync_once`）

1. 捞取 `status IN ('pending','retry','running')` 且 `next_run <= now` 且（`lease_until IS NULL` 或 `<= now`）的任务，`LIMIT 20`；
2. **条件 UPDATE 认领**：`status='running'`、`lease_until = now + 60s`、`lease_token = uuid4()`、`attempts += 1`，`rowcount != 1` 则跳过（被其他 worker 抢走）；
3. 执行 `restrict` / `release`；
4. **条件 UPDATE 释放租约**（`WHERE lease_token = :token`），`rowcount != 1` 则放弃写入（过期 worker 不覆盖新认领者）；
5. 按结果落库：

| 结果 | `status` | `next_run` | 业务状态 | 历史 |
|---|---|---|---|---|
| 成功 | `done` | — | `starting`→`repairing` 或 `closing`→`closed` | `sync_succeeded` |
| 可重试失败 | `retry` | `now + min(300, 2^min(attempts,8))` 秒 | 不变 | `attempts==1` 时写 `sync_failed` |
| 不可重试失败 | `failed` | 同上 | 不变 | 写 `sync_failed` |

**无次数上限**——可重试错误会一直 `retry`。不可重试错误（如 409）直接 `failed`，需管理员 `/retry`。

### 6.3 轮询

`tick()` = `sync_once()` + `escalate_once()`，按 `M3_POLL_SECONDS`（默认 2 秒）循环。

---

## 7. 公共层接口

路由前缀 `/api`。M2 是这些接口的目标消费方。

### 7.1 认证

| 方法 | 路径 | 请求体 | 响应 / 错误 |
|---|---|---|---|
| POST | `/api/auth/login` | `{username, password}` | 200 `{access_token, token_type:"bearer", expires_at, user}`；401 `账号或密码错误`；429 `登录尝试过多，请 5 分钟后重试` |
| GET | `/api/auth/me` | — | 200 `user_view`；401 |
| POST | `/api/auth/logout` | — | 200 `{"message":"已退出登录"}`（删除当前会话） |
| POST | `/api/auth/password` | `{old_password, new_password}` | 200（**删除该用户所有会话**）；403 `原密码不正确` |

**登录约束**：`username` 匹配 `^[a-zA-Z0-9_.-]+$`（1–64），`password` 1–128。

**登录限流**：同一 `username` 5 分钟内失败 ≥ 10 次 → 429。失败时用 `DUMMY_PASSWORD` 做常量时间比较，**不区分账号不存在 / 密码错误 / 账号停用**（防用户枚举）。

**密码**：`scrypt`（n=16384, r=8, p=1）+ 16 字节随机盐，`secrets.compare_digest` 校验。

**改密码 / 改角色 / 停用账号都会清空该用户全部会话**。

### 7.2 用户管理（权限 `users:manage`，仅 admin）

| 方法 | 路径 | 请求体 | 响应 / 错误 |
|---|---|---|---|
| GET | `/api/users` | — | 200 `[user_view]`（按 username 排序） |
| POST | `/api/users` 201 | `{username, password(≥12), display_name, role}` | 201 `user_view`；409 `账号已存在` |
| PUT | `/api/users/{uid}/access` | `{active, role}` | 200 `user_view`；404；409 `不能修改自己的角色或停用自己` |

`role` 取值：`student` / `approver` / `technician` / `admin`。

### 7.3 `user_view` 结构

```json
{
  "id": "uuid", "username": "zhangsan", "display_name": "张三",
  "role": "approver", "active": true,
  "permissions": ["tickets:create", "tickets:own", "notifications:own",
                  "m1:book", "m2:apply", "m2:approve"]
}
```

**`permissions` 直接内联在用户视图里**——M2 拿到后可直接判权限，无需再查权限表。

### 7.4 通知与审计（用户侧）

| 方法 | 路径 | 权限 | 说明 |
|---|---|---|---|
| GET | `/api/notifications?offset&limit` | 登录 | 返回**自己**的通知 `[{id, text, source, created, read_at}]`，按 id 倒序 |
| POST | `/api/notifications/{nid}/read` | 登录 | 标记已读；不存在或不属于自己 → 404 |
| GET | `/api/audit?offset&limit` | `audit:read`（admin） | `[{id, source, actor, action, target, detail, created}]`，按 id 倒序 |

### 7.5 服务间 ingest（M2 接入目标）

**均需 `X-Service-Token`**，且令牌只能是 `service_token_m1` 或 `service_token_m2`。`source` **由令牌决定**，调用方不能指定。

#### `POST /api/integrations/notifications`

请求体：

| 字段 | 类型 | 约束 |
|---|---|---|
| `event_id` | string | 1–100，**调用方提供的幂等键** |
| `user_id` | string | 1–36，必须是已存在的 `c_users.id` |
| `text` | string | 1–2000 |

| 情况 | 响应 |
|---|---|
| 成功 | 200 `{"id": 12}` |
| 重复提交（同 `source` + `event_id` + `user_id`，内容相同） | 200 `{"id": 12}`（幂等） |
| 重复提交但内容不同 | 409 `同一事件编号的内容不可更改` |
| `user_id` 不存在 | 404 `收件人不存在` |
| 并发唯一约束冲突 | 409 `事件写入冲突，请重试`（先重查一次再决定） |

#### `POST /api/integrations/audit`

请求体：

| 字段 | 类型 | 约束 |
|---|---|---|
| `event_id` | string | 1–100，幂等键 |
| `actor` | string | 1–80 |
| `action` | string | 1–80 |
| `target` | string | 1–100 |
| `detail` | string | ≤ 2000，默认空串 |

幂等语义同上，唯一约束是 `(source, event_id)`（**不含 user_id**）。

**M2 接入要点**：
- 必须先拿到 `c_users.id`（`GET /api/users` 需 `users:manage`，或从 `/api/auth/me` 拿当前用户）；
- `event_id` 必须稳定可重放（建议 `{application_id}:{action}:{level}`），不能用随机 uuid；
- 通知的 `user_id` 必须是真实存在的用户，否则 404。

---

## 8. 配置项（`shared/config.py`）

| 环境变量 | 默认值 | 说明 |
|---|---|---|
| `M3_DATABASE_URL` | `sqlite:///m3/data/m3.sqlite3` | — |
| `M3_M1_BASE_URL` | `http://127.0.0.1:8000` | — |
| `M3_M1_MODE` | `demo` | `demo` / `service` |
| `M3_M1_SERVICE_TOKEN` | 空 | `service` 模式必填 |
| `M3_M2_BASE_URL` | 空 | **当前未使用** |
| `M3_SLA_HOURS` | `24` | 超时升级时限 |
| `M3_POLL_SECONDS` | `2` | 同步与升级轮询周期 |
| `M3_SESSION_HOURS` | `8` | 会话有效期 |
| `M3_SERVICE_TOKEN_M1` | 空 | 公共层接收 M1 ingest 的凭据 |
| `M3_SERVICE_TOKEN_M2` | 空 | 公共层接收 M2 ingest 的凭据 |

**校验规则**（`validate()`）：

- `sla_hours` / `poll_seconds` / `session_hours` 必须为有限正数；
- 模块 URL 必须是 HTTP(S) 且有 hostname，**不能内嵌用户名密码**（凭据走独立配置）；
- `m1_mode` 只能是 `demo` / `service`；`service` 模式必须配 `M3_M1_SERVICE_TOKEN`；
- 服务凭据**至少 32 字符且互不相同**。

---

## 9. 待 C 决策清单

| # | 事项 | B 的建议 | 影响 |
|---|---|---|---|
| C-01 | `release()` 的成功校验无效（只判 `message` 是字符串） | 改为校验 M1 返回的 `active` / `released` 字段；配合 M1 的 A-03 | 释放从未创建的限制会谎报成功 |
| C-02 | 派单不做 M1 冲突预检，409 不可重试 → 工单永久卡在 `starting` | 方案随 A-05 决定；若保留 409，派单前先查 `GET /api/seats` 预检并返回可操作提示 | **第 4 周联合验收场景 3 会失败** |
| C-03 | `m3_sync_jobs` 无唯一约束，可能重复入队 | 加 `UNIQUE(ticket_id, operation)`，与 M2 对齐 | 幂等性依赖 M1 的 `(source, external_id)` |
| C-04 | `audit()` / `notify()` 用随机 uuid 作 `event_id` | 改用稳定键（如 `{ticket_id}:{action}`），与 ingest 语义对齐 | 重放会产生重复通知与审计 |
| C-05 | `/retry` 对必然失败的操作（409）语义不清 | 区分"可重试失败"与"需人工协调"，后者给出明确提示 | 管理员反复重试无效 |
| C-06 | M3 不缓存教室主数据，M1 挂则 503 | 评估是否本地快照 + 降级只读 | 可用性 |
| C-07 | `M3_M2_BASE_URL` 配了但未使用 | 明确 M3 是否需要调 M2；若不需要则移除配置项 | 契约完整性 |
| C-08 | `m1_mode='service'` 当前必然 401（M1 不认 Bearer） | 随 X-07 统一服务间凭据 | 正式部署阻塞 |
| C-09 | `ticket_view` 未返回 `updated_at` 之外的变更标识 | 前端增量轮询需确认是否够用 | 前端联调 |
| C-10 | 公共层 `service_source()` 只认 M1/M2 | 确认 M3 长期与公共层同进程；若将来拆分需补 M3 凭据 | 架构演进 |

---

## 10. 需求追踪

| 需求 | 实现位置 | 备注 |
|---|---|---|
| M3-01 创建报修工单 | `POST /api/m3/tickets` | 依赖 M1 校验教室 |
| M3-02 工单查询 | `GET /api/m3/tickets`、`/tickets/{tid}` | 越权返 404 |
| M3-03 管理员派单 | `POST /api/m3/tickets/{tid}/assign` | 只能指派启用的 technician |
| M3-04 维修状态更新 | `assign` / `complete` / `accept` + 状态机 | 中间态 `starting` / `closing` |
| M3-05 超时升级 | `worker.py` 的 `escalate_once` | 只升级一次，不改 `state` |
| M3-06 完工验收与评价 | `accept` / `review` | 评价限一次 |
| M3-07 M3→M1 状态写回 | `m1_client.restrict()` / `release()` + `m3_sync_jobs` | 无限期限制，验收后解除 |
| 公共：用户认证 | `/api/auth/*` | scrypt + 会话摘要 + 登录限流 |
| 公共：RBAC | `PERMISSIONS` + `require()` | 四角色 |
| 公共：通知 | `/api/notifications` + ingest | M3 直写表，M2 走 ingest |
| 公共：操作审计 | `/api/audit` + ingest | 同上 |
| 公共：基础页面 | `m3/static/` | **仅 M3 页面，未统一全系统布局** |

---

## 11. 变更记录

| 版本 | 日期 | 变更 |
|---|---|---|
| v0.1 | 2026-12-07 | B 起草：M3 11 个路由 + 公共层 12 个路由的现状契约、状态机、同步队列、M3→M1 调用行为、10 条待 C 决策 |

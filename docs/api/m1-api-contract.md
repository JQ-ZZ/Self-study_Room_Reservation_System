# M1 自习座位预约 · 对外接口契约

日期：2026-12-07
状态：**B 起草，待成员 A 会签**。本文件逐条对照 `m1_demo/app.py` 的实际行为记录，不改动实现；需要 A 决策的项集中在第 6 节。
基线：`main` @ `39b557b`，`m1_demo/app.py`（17 个路由）
配套：[`cross-module-overview.md`](cross-module-overview.md)、[`../../m2_demo/docs/api/m1-m2-contract.md`](../../m2_demo/docs/api/m1-m2-contract.md) v0.2、A 已有的 [`../M1演示与接口.md`](../M1演示与接口.md)

---

## 0. 冻结级别

| 标记 | 含义 |
|---|---|
| 【现状】 | 当前代码的实际行为，A 确认后即可视为契约 |
| 【建议】 | B 的修改建议，需 A 采纳才生效 |
| 【待 A 决策】 | 存在多种合理方案，必须 A 拍板 |

---

## 1. 通用约定

### 1.1 认证【现状】

请求头 `X-Demo-User`，合法值仅三个：`student-a`、`student-b`、`admin`。

```python
def identity(x_demo_user: str = Header(default='student-a')):
    if x_demo_user not in ('student-a', 'student-b', 'admin'):
        fail(401, '未知演示身份')
    return x_demo_user

def admin(user):
    if identity(user) != 'admin':
        fail(403, '需要管理员身份')
```

| 行为 | 说明 |
|---|---|
| 非法值（含空串） | 401 `未知演示身份` |
| 非 admin 访问管理接口 | 403 `需要管理员身份` |
| **业务接口不传该头** | **默认 `student-a`**，`GET /api/reservations`、`GET /api/messages`、`POST /api/reservations` 等不传头也能调用 |
| 管理接口不传该头 | 默认空串 → 401 |

【建议】演示期保留，正式验收前：业务接口的默认值应改为必填（缺失即 401），并整体切换到公共层认证（见 `cross-module-overview.md` X-07）。

### 1.2 时间格式【现状】

所有时间入参为 **ISO 8601，北京时间，不带时区后缀**，例如 `2026-12-08T14:00:00`。

`interval()` 校验顺序：

| 顺序 | 条件 | 响应 |
|---|---|---|
| 1 | `datetime.fromisoformat()` 失败 | 422 `时间格式错误` |
| 2 | 任一值带 `tzinfo` | 422 `请使用北京时间，不携带时区后缀` |
| 3 | `start >= end` | 422 `结束时间必须晚于开始时间` |

返回时统一用 `isoformat(timespec='seconds')`。

**区间语义**：半开区间 `[start, end)`。相邻预约（`A.end == B.start`）不冲突，重叠判定为 `start < other.end AND end > other.start`。

### 1.3 错误响应【现状】

统一 FastAPI 默认格式：`{"detail": "原因"}`。状态码约定：

| 码 | 含义 |
|---|---|
| 401 | 身份非法 |
| 403 | 身份合法但无权限（非 admin 访问管理接口） |
| 404 | 教室 / 座位 / 预约不存在 |
| 409 | 业务冲突（座位不可预约、时段重叠、编号参数变更、已有个人预约） |
| 422 | 入参不符合业务规则（时间格式、整点、4 小时上限、开放时间、签到码错误） |

### 1.4 并发控制【现状】

所有写操作走 `db(write=True)`，执行 `BEGIN IMMEDIATE`，**查询检查与插入在同一事务内**。SQLite 单写者保证串行化。

`reservations` 表有索引 `(seat_id, start, end, status)`，但**没有唯一约束**——防重复预约完全依赖事务串行化。

【建议】若 M1 迁到 PostgreSQL（`shared/AGENTS.md` 写明由 B 协调统一迁移框架），必须补上重叠排他约束（`EXCLUDE USING gist`）或显式行锁，不能沿用"先查后插"的乐观写法。这一点应写入迁移方案。

---

## 2. 空间与座位查询

### 2.1 `GET /api/meta`【现状】

无认证。返回：

```json
{
  "now": "2026-12-08T14:00:00",
  "rooms": [
    {"id": 1, "name": "明德楼 201", "area": "安静区", "opens": 8, "closes": 23, "active": 1}
  ],
  "demo": true
}
```

| 字段 | 类型 | 说明 |
|---|---|---|
| `now` | string | 服务器当前演示时间（含 `/api/demo/advance` 造成的偏移） |
| `rooms[].id` | int | 教室主键 |
| `rooms[].name` | string | 教室名 |
| `rooms[].area` | string | 区域 |
| `rooms[].opens` / `closes` | int | 开放小时（0–24） |
| `rooms[].active` | **int（0/1）** | 是否启用，**不是布尔** |
| `demo` | bool | 恒为 `true`，标识演示模式 |

**调用方注意**：`active` 是整数。M3 的 `m1_client.rooms()` 校验 `{'id','name','active'} <= r.keys()` 后直接把 `active` 传给 `if not room['active']`（0/1 都能正确判真伪）；M2 的 `list_rooms()` 做了 `bool(room.get('active', True))` 转换。

【建议】统一为布尔类型，或在契约中明确"0/1 整数"。当前 M2、M3 各自兼容，但前端直接消费会踩坑。

### 2.2 `GET /api/seats`【现状】

无认证。

| 参数 | 类型 | 必填 | 默认 | 说明 |
|---|---|---|---|---|
| `start` | string | 是 | — | 北京时间 naive |
| `end` | string | 是 | — | 北京时间 naive |
| `room_id` | int | 否 | `0` | **0 表示不过滤** |
| `outlet` | bool | 否 | `false` | **见下方语义说明** |

**`outlet` 语义**【待 A 决策】：SQL 为 `(?=0 OR s.outlet=1)`，即 `outlet=false` 表示**不过滤**，`outlet=true` 表示只要有插座的座位。**无法查询"无插座座位"**。前端极易误读为"筛选无插座"。

【建议】改为三态：`outlet=true`（有插座）/ `outlet=false`（无插座）/ 不传（全部）。

返回数组，每个元素：

```json
{
  "id": 25, "room_id": 2, "label": "01", "outlet": 1, "active": 1,
  "room_active": 1, "room": "明德楼 202", "area": "靠窗区", "opens": 8, "closes": 23,
  "sources": ["M2:approval-001", "M1:个人预约"],
  "available": false
}
```

| 字段 | 说明 |
|---|---|
| `sources` | **不可预约的原因列表**，为空则 `available=true` |
| `available` | `sources` 为空的布尔结果 |

**`sources` 的取值**（调用方按此做前缀匹配）：

| 值 | 产生条件 |
|---|---|
| `管理员停用` | 座位 `active=0` 或教室 `active=0` |
| `M2:{external_id}` | 存在 `source='M2'`、`active=1`、时间重叠的限制 |
| `M3:{external_id}` | 存在 `source='M3'`、`active=1`、时间重叠的限制 |
| `M1:个人预约` | 存在 `status IN ('reserved','checked_in')`、时间重叠的预约 |
| `非开放时间` | 仅本接口追加：跨日、`start.hour < opens`、`end.hour > closes`，或 `end.hour == closes` 且带非零分秒 |

**M2 依赖此格式**（`m1_client.check_conflict()` 按 `== 'M1:个人预约'` 或 `startswith(('M2:', 'M3:'))` 判断）。**改动 `sources` 字符串格式会直接破坏 M2 的冲突预检**，需同步升版本号。

### 2.3 开放时间判定差异【现状】

两个接口的判定不完全一致：

| 接口 | 判定 |
|---|---|
| `GET /api/seats` | 跨日 / `a.hour < opens` / `b.hour > closes` / (`b.hour == closes` 且分秒非零) → `非开放时间` |
| `POST /api/reservations` | 跨日 / `a.hour < opens` / `b.hour > closes` → 422（**无分秒检查**，因为已保证整点） |

预约创建只允许整点，所以两者等价。但 `GET /api/seats` 允许非整点查询，会出现"查询显示不可预约（`非开放时间`）但实际整点时段可预约"的显示差异。

---

## 3. 预约与签到

### 3.1 `POST /api/reservations`【现状】

请求体：

```json
{"seat_id": 25, "start": "2026-12-08T14:00:00", "end": "2026-12-08T16:00:00"}
```

**校验顺序**（顺序本身是契约的一部分——前端可据此定位错误）：

| 顺序 | 检查 | 失败响应 |
|---|---|---|
| 1 | 身份 | 401 |
| 2 | 时间格式 / 时区后缀 / 起止顺序 | 422 |
| 3 | 整点（分秒微秒全为 0）且时长 ≤ 4 小时 | 422 `仅支持整点时段，最多连续4小时` |
| 4 | `start >= now()` | 422 `不能预约过去的时间` |
| 5 | 座位存在 | 404 `座位不存在` |
| 6 | 跨日 / 超出教室开放时间 | 422 `预约超出教室开放时间` |
| 7 | `sources()` 非空 | 409 `座位不可预约：{原因1}、{原因2}` |
| 8 | 同一用户同一时段已有预约 | 409 `你在同一时段已有预约` |
| 9 | 写入 | 201 `{"id": 12, "message": "预约成功"}` |

第 7、8 步在同一 `BEGIN IMMEDIATE` 事务内完成，是并发防重复的落点。

### 3.2 `GET /api/reservations`【现状】

返回**当前身份**的预约历史（`ORDER BY id DESC`），含 `seat_id`、`label`、`room`、`room_id`、`user`、`start`、`end`、`status`、`created`。

### 3.3 `POST /api/reservations/{rid}/cancel`【现状】

| 条件 | 响应 |
|---|---|
| 预约不存在或不属于当前身份 | 404 `预约不存在` |
| `status != 'reserved'` | 409 `当前状态不能取消` |
| 成功 | 200 `{"message": "已取消预约"}` |

**注意**：只能取消 `reserved`。已签到（`checked_in`）、已完成、已违约、已取消均不可取消。

### 3.4 `POST /api/reservations/{rid}/checkin`【现状】

请求体 `{"code": "A1B2C3"}`。

| 顺序 | 检查 | 失败响应 |
|---|---|---|
| 1 | 身份 + 预约归属 | 401 / 404 `预约不存在` |
| 2 | `status == 'reserved'` | 409 `当前状态不能签到` |
| 3 | 签到窗口 | 409 `签到窗口为开始前15分钟至开始后15分钟（不含）` |
| 4 | 签到码 | 422 `签到码不正确` |
| 5 | 置 `checked_in` | 200 `{"message": "签到成功，祝学习顺利"}` |

**签到窗口**：`start - 15min <= now() < start + 15min`（右开）。

**签到码**：

```python
CODE_KEY = secrets.token_bytes(32)   # 进程启动时随机生成
def daily_code(room_id):
    return hashlib.sha256(CODE_KEY + f'{room_id}:{now().date()}'.encode()).hexdigest()[:6].upper()
```

【待 A 决策】`CODE_KEY` 是**进程内随机值**，重启后所有签到码改变；多副本部署时各副本签到码不同。这在单进程演示下没问题，但正式部署会出问题。需明确：签到码密钥是否改为环境变量 / 数据库存储。

### 3.5 `GET /api/messages`【现状】

返回当前身份的站内通知（`ORDER BY id DESC`），字段：`id`、`user`、`reservation_id`、`kind`、`text`、`created`。

`messages` 表有 `UNIQUE(reservation_id, kind)`，写入用 `INSERT OR IGNORE`，**每种 `kind` 对同一预约只发一次**。

**`kind` 取值**：`before`（开始前 15 分钟提醒）、`late`（开始后 10 分钟提醒）、`violation`（违约）。

### 3.6 后台定时任务 `tick()`【现状】

`lifespan` 中启动 `asyncio` 任务，**每 2 秒**执行一次 `tick()`（`asyncio.to_thread`）。满足任务书"定时业务不应只靠用户刷新页面触发"。

对每条 `status IN ('reserved','checked_in')` 的预约：

| 条件 | 动作 |
|---|---|
| `status='reserved'` 且 `now >= start + 15min` | 置 `violated`，写 `violation` 通知（座位随之释放，因为 `sources()` 只算 `reserved`/`checked_in`） |
| `now >= end` | 置 `completed` |
| `status='reserved'` 且 `start-15min <= now < start` | 写 `before` 通知 |
| `status='reserved'` 且 `start+10min <= now < start+15min` | 写 `late` 通知 |

**注意**：一次跳过整个提醒窗口（例如直接推进到开始后 15 分钟）只会产生 `violation`，**不补发** `before`/`late`。A 的演示文档已记录此行为。

---

## 4. 跨模块集成接口（M2 / M3 消费）

这是 M2、M3 唯一写入 M1 的入口，也是当前契约缺口最集中的部分。

### 4.1 `POST /api/integrations/restrictions`【现状】

**需要 admin 身份**（`X-Demo-User: admin`）。

请求体：

| 字段 | 类型 | 约束 |
|---|---|---|
| `source` | string | **`^(M2\|M3)$`**（Pydantic `pattern`） |
| `external_id` | string | 长度 1–80 |
| `room_id` | int | 教室主键 |
| `start` | string | 北京时间 naive |
| `end` | string | 北京时间 naive |

**校验顺序**：

| 顺序 | 检查 | 失败响应 |
|---|---|---|
| 1 | admin 身份 | 401 / 403 |
| 2 | 时间格式 / 时区 / 起止 | 422 |
| 3 | 教室存在 | 404 `教室不存在` |
| 4 | 幂等：同 `(source, external_id)` 已存在但 `(room_id, start, end)` 不同 | 409 `同一来源业务编号的参数不可更改` |
| 5 | 幂等：同参数 | **200**，返回既有记录（见下方结构差异） |
| 6 | 该教室该时段已有个人预约（`reserved`/`checked_in`） | 409 `该时段已有个人预约，需先协调取消` |
| 7 | 写入 | 200 `{"id": 3, "message": "限制已生效"}` |

**成功响应结构不一致**【待 A 决策】：

| 场景 | 响应体 |
|---|---|
| 首次创建 | `{"id": 3, "message": "限制已生效"}` — **无 `active` 字段** |
| 幂等重放 | `{"id": 3, "source": "M2", "external_id": "...", "room_id": 2, "start": "...", "end": "...", "active": 1}` — 完整行 |

调用方被迫依赖"字段是否存在"：

- M3：`data.get('active', 1) != 1` → 首次靠默认值 1 通过
- M2：`"active" in payload and not payload["active"]` → 首次**整个检查被跳过**

【建议】统一返回完整 restriction 对象（含 `active`），调用方一律按 `active == 1` 判定生效。这是 `cross-module-overview.md` X-04。

**已释放编号的语义**【待 A 决策】：`(source, external_id)` 联合唯一且**是终态**——解除后（`active=0`）再提交同编号，M1 返回 200 + `active=0`，**不会重新生效**。

M2 已在 `m1_client.occupy()` 主动识别这种情况并转为不可重试失败（避免 outbox 谎报成功）。但语义应由 M1 明确：建议改为返回 409。

**与个人预约冲突**【待 A 决策】：第 6 步是 `cross-module-overview.md` X-01 的根源。M3 不做预检，会永久卡在失败状态。详见该节。

**限制粒度**：`restrictions` 表只有 `room_id`，**没有 `seat_id`** → 一条限制作用于整间教室全部座位。符合任务书 M2-07 / M3-07。

**幂等键**：`UNIQUE(source, external_id)`，**不含 `room_id`**。因此 M2 的 `application.id` 和 M3 的 `repair-{ticket.id}` 必须全局唯一。当前 M2 用 36 字符 uuid、M3 用 `repair-` + 36 字符 uuid（43 字符），均未超 80 上限。

### 4.2 `DELETE /api/integrations/restrictions/{source}/{external_id}`【现状】

**需要 admin 身份**。

```python
c.execute('UPDATE restrictions SET active=0 WHERE source=? AND external_id=?', (source, external_id))
return {'message': '已解除指定来源限制，其他限制继续有效'}
```

**三个问题**【待 A 决策】：

1. **不检查命中行数**：未命中也返回 200 + message。调用方无法区分"已解除"和"从未存在"。
2. **`source` 无格式校验**：POST 侧有 `pattern='^(M2|M3)$'`，DELETE 侧是裸路径参数，`/api/integrations/restrictions/FOO/bar` 同样返回 200。
3. **不返回 `active`**：调用方无法确认结果。

调用方现状：

| 调用方 | 校验 | 有效性 |
|---|---|---|
| M2 `release()` | 无 | 释放从未占用的编号会谎报成功 |
| M3 `release()` | `isinstance(data.get('message'), str)` | **无效**，M1 恒返回该字符串 |

【建议】返回 `{"released": true|false, "active": 0}`；`source` 非法返回 422；重复解除返回 200 + `released=false`（保持幂等）。这是 X-03。

### 4.3 缺失接口【待 A 决策】

**`GET /api/integrations/restrictions/{source}/{external_id}`**

目前 M2/M3 只能通过 `GET /api/admin/overview`（需 admin 身份，返回**全部**限制）查看限制状态，没有按幂等键查询单条限制的接口。

后果：outbox 失败后无法用服务身份确认"我那条限制现在是什么状态"，只能重放 POST。

【建议】新增该接口，返回 `{"id", "source", "external_id", "room_id", "start", "end", "active"}`，不存在返回 404。这是 X-08。

---

## 5. 管理接口

均需 `X-Demo-User: admin`。

| 方法 | 路径 | 请求体 | 校验 | 响应 |
|---|---|---|---|---|
| GET | `/api/admin/rooms/{room_id}/code` | — | 教室存在（404） | `{"code": "A1B2C3", "date": "2026-12-08"}` |
| GET | `/api/admin/overview` | — | — | 见下 |
| POST | `/api/admin/rooms` | `{name, area, opens, closes, active}` | `name` 1–60，`area` 1–30，`opens` 0–23，`closes` 1–24，`opens < closes`（422 `开放时间范围错误`） | 200 `{"id": 4}` |
| PUT | `/api/admin/rooms/{rid}` | 同上 | 同上 + 教室存在（404） | 200 `{"message": "教室已更新"}` |
| POST | `/api/admin/seats` | `{room_id, label, outlet, active}` | `label` 1–12，教室存在（404），`(room_id, label)` 唯一（409 `座位编号已存在`） | 200 `{"id": 73}` |
| PUT | `/api/admin/seats/{sid}` | 同上 | 同上 + 座位存在（404） | 200 `{"message": "座位已更新"}` |

**`GET /api/admin/overview` 响应**：

```json
{
  "total": 42,
  "violations": 3,
  "checked_in": 5,
  "restrictions": [{"id": 1, "source": "M2", "external_id": "...", "room_id": 2,
                    "start": "...", "end": "...", "active": 1, "room": "明德楼 202"}],
  "usage": [{"name": "明德楼 201", "bookings": 12, "checked_in": 4}],
  "seats": [{"id": 1, "room_id": 1, "label": "01", "outlet": 1, "active": 1}]
}
```

`restrictions` 含 `active=0` 的已解除记录（软删除，无物理删除）。

**注意**：`POST /api/admin/seats` 可以新增座位，这会使 M2 演示代码里 `seat_id = (room-1)*24+1` 的硬编码假设失效（X-09）。

---

## 6. 演示专用接口

### 6.1 `POST /api/demo/advance`【现状】

需 admin 身份。请求体 `{"minutes": 15}`（0–10080）。

修改进程内全局 `OFFSET` 并立即执行一次 `tick()`，返回 `{"now": "..."}`。

**注意**：`OFFSET` 是进程内变量，**重启后恢复真实时间**（A 的演示文档已记录）。

【建议】与 `m2-api-contract.md` 的 B-01 一并纳入演示门控（`M1_DEMO_MODE`），正式环境关闭。

---

## 7. 数据模型（`CREATE TABLE IF NOT EXISTS`，无迁移框架）

| 表 | 字段 | 约束 / 索引 |
|---|---|---|
| `rooms` | `id`, `name`, `area`, `opens`, `closes`, `active` | `id` 主键 |
| `seats` | `id`, `room_id`, `label`, `outlet`, `active` | `room_id` 外键；`UNIQUE(room_id, label)` |
| `reservations` | `id`, `user`, `seat_id`, `start`, `end`, `status`, `created` | `seat_id` 外键；索引 `(seat_id, start, end, status)` |
| `restrictions` | `id`, `source`, `external_id`, `room_id`, `start`, `end`, `active` | `room_id` 外键；**`UNIQUE(source, external_id)`** |
| `messages` | `id`, `user`, `reservation_id`, `kind`, `text`, `created` | `reservation_id` 外键；`UNIQUE(reservation_id, kind)` |

`status` 取值：`reserved` / `checked_in` / `completed` / `cancelled` / `violated`。

**初始化**（`init()`）：若 `rooms` 为空，插入 3 间教室（明德楼 201 安静区、明德楼 202 靠窗区、图书馆 301 研读区，均 8–23 时），每间 24 个座位（`label` 为 `01`–`24`，`outlet = int(i % 3 != 0)`）。

**座位 id 分配顺序**：room 1 → seat 1–24，room 2 → 25–48，room 3 → 49–72。**这是 M2 演示代码 `(room-1)*24+1` 的唯一依据**，一旦管理员新增座位即失效（X-09）。

【待 A 决策 / B 协调】`shared/AGENTS.md` 写明"合并全局迁移框架时由 B 协调版本链"。M1 目前是**唯一没有 Alembic 的模块**，需明确：M1 迁入统一 PostgreSQL + Alembic 的时间点，以及 `restrictions` / `reservations` 的并发约束如何在 PostgreSQL 下落地（见 §1.4）。

---

## 8. 需求追踪

| 需求 | 实现位置 | 备注 |
|---|---|---|
| M1-01 查询自习室/座位 | `GET /api/seats`、`GET /api/meta` | — |
| M1-02 按时间、区域、插座筛选 | `GET /api/seats` 的 `room_id` / `outlet` | **无区域筛选参数**（`area` 只在返回里），插座筛选不可反向（§2.2） |
| M1-03 创建预约（整点，≤4h） | `POST /api/reservations` | — |
| M1-04 预约冲突检查 | `sources()` + `BEGIN IMMEDIATE` | 无 DB 唯一约束 |
| M1-05 签到（当日动态码） | `POST /api/reservations/{rid}/checkin` + `GET /api/admin/rooms/{id}/code` | 密钥为进程内随机（§3.4） |
| M1-06 定时提醒和违约 | `tick()`，每 2 秒 | 提前 15 / 开始后 10 / 15 分钟违约 |
| M1-07 历史预约 | `GET /api/reservations` | 再次预约由前端定位原教室 |
| M1-08 预约管理统计 | `GET /api/admin/overview` | — |
| M1-09 空间与座位基础管理 | `/api/admin/rooms`、`/api/admin/seats` | — |
| M1-10 跨模块座位状态 | `/api/integrations/restrictions`（POST/DELETE） | **缺单条查询接口**（§4.3） |

---

## 9. 待 A 决策清单

| # | 事项 | B 的建议 | 影响 |
|---|---|---|---|
| A-01 | 已释放编号再次提交返回 `200 + active=0` | 改为 409 | M2 已兜住，但语义应明确 |
| A-02 | 成功响应结构不一致（首次无 `active`） | 统一返回完整对象 | M2/M3 当前靠字段存在性判断，脆弱 |
| A-03 | DELETE 不检查命中行数、`source` 无校验、不返回 `active` | 返回 `{"released": bool, "active": 0}`，非法 source 返 422 | M2/M3 都无法察觉释放失败 |
| A-04 | 新增 `GET /api/integrations/restrictions/{source}/{external_id}` | 补上，返回 `active` 与区间 | outbox 失败后无法确认状态 |
| A-05 | 限制与个人预约冲突返回 409 | 二选一：M1 强制接管 / 调用方预检（详见 X-01） | **M3 会永久卡死** |
| A-06 | `outlet` 参数三态化 | `true`/`false`/不传 | 前端易误读 |
| A-07 | `rooms[].active` 类型（int 0/1 vs bool） | 统一为 bool | 前端直接消费会踩坑 |
| A-08 | 签到码 `CODE_KEY` 进程内随机 | 改为环境变量或入库 | 重启 / 多副本下签到码不一致 |
| A-09 | M1 迁入统一 Alembic + PostgreSQL 的时间点 | 与 B 协调版本链（`shared/AGENTS.md`） | 并发约束需重新设计（§1.4） |
| A-10 | 业务接口 `X-Demo-User` 默认 `student-a` | 改为必填，缺失即 401 | 当前不传头可读写 student-a 数据 |
| A-11 | `sources` 字符串格式是否为稳定契约 | 明确冻结，改动需升版本 | **M2 冲突预检按前缀匹配，破坏即失效** |
| A-12 | 演示接口（`/api/demo/advance`）门控 | 加 `M1_DEMO_MODE` | 正式环境需关闭 |

---

## 10. 变更记录

| 版本 | 日期 | 变更 |
|---|---|---|
| v0.1 | 2026-12-07 | B 起草：17 个路由的现状契约、跨模块集成接口的行为与缺口、12 条待 A 决策 |

# M2 接口契约（v1.0 草案）

日期：2026-12-07
状态：**v1.0（M2 侧已确认）**。第 1 部分 M2 对外 API **已冻结**；第 2 部分待 A 会签；第 3 部分待 C 会签。
基线：`m2_demo/backend/services/m2` @ `main`（含 5 个 router、状态机、outbox worker、M1 适配层）
配套文档：`m1-m2-contract.md` v0.2（M1↔M2，本文件第 2 部分与其对齐并补充 M2 侧实测行为）

---

## 0. 阅读约定

每个小节标注冻结级别：

| 标记 | 含义 |
|---|---|
| 【冻结】 | **B 已定稿**，改动需升版本号 |
| 【已决定】 | **B 已拍板**，但需后续代码实现，注明排期 |
| 【待 A 会签】 | 需成员 A 确认后才能定稿 |
| 【待 C 会签】 | 需成员 C 确认后才能定稿 |

**本文档只描述接口行为，不描述实现细节。** 字段类型以 `app/schemas.py` 为准，状态流转以 `app/state_machine.py` 为准。

---

## 1. M2 对外业务 API

统一前缀 `/api/v1`。`/health`、`/version` 额外在根路径暴露一份，供容器健康检查使用。

### 1.1 通用约定【冻结】

- 请求/响应均为 `application/json; charset=utf-8`。
- 错误响应统一为 FastAPI 默认结构：`{"detail": <string | object>}`。
  - `detail` 为字符串时可直接展示给用户；
  - `detail` 为对象时目前仅出现在 409 冲突场景，含 `message` 与 `conflicting_application_id` 两个键。
- 列表接口不返回分页包装，直接返回 JSON 数组。
- 未知字段：请求体中多余的字段**不会被拒绝**（未设 `extra='forbid'`），会被忽略。

### 1.2 认证与角色【待 C 会签 → 见 §3.1】

当前实现（demo）：

| 项 | 现状 |
|---|---|
| 方式 | `Authorization: Bearer <JWT>` |
| 算法 | HS256，密钥 `M2_JWT_SECRET` |
| 有效期 | `M2_TOKEN_TTL_HOURS`，默认 8 小时 |
| 载荷 | `sub`（用户 ID）、`name`、`roles`（字符串数组）、`iat`、`exp` |
| 缺/错令牌 | 401 `未登录` / `登录已失效` |
| 角色不足 | 403，detail 含所需角色名 |

**角色矩阵（M2 内部）：**

| 角色 | 可申请 | 可审批 | 可看他人申请 | 可管理运维接口 |
|---|---|---|---|---|
| `student` | ✅ | ❌ | ❌ | ❌ |
| `teacher` | ✅ | ❌ | ❌ | ❌ |
| `approver_l1` | ❌ | ✅ 仅一级 | ✅ | ❌ |
| `approver_l2` | ❌ | ✅ 仅二级 | ✅ | ❌ |
| `admin` | ✅ | ✅ 两级 | ✅ | ✅ |

> **注意**：该矩阵与公共层 `shared/security.py` 的 `PERMISSIONS` 存在实质冲突（学生无 `m2:apply`、`teacher` 角色不存在、审批人无级别区分）。详见 §3.2、§4 的 C-03 / C-04。

### 1.3 时间格式【冻结，但有陷阱需前端配合】

| 方向 | 格式 | 说明 |
|---|---|---|
| **入参** | ISO 8601，**建议必须带时区后缀** | 见下方警告 |
| **出参** | `YYYY-MM-DDTHH:MM:SSZ` | 固定 UTC，`timespec="seconds"` + 字面 `Z` |
| 存储 | UTC-naive | 不带时区信息 |

**⚠️ 入参陷阱（必须写进前端联调说明）**

`ApplicationCreate` 的时间归一化逻辑是：**带时区 → 转 UTC 后去掉时区；不带时区 → 原样保留，并被当作 UTC 解释。**

| 前端传入 | M2 内部值 | 实际对应的北京时间 |
|---|---|---|
| `2026-12-08T14:00:00+08:00` | `06:00` | 14:00 ✅ 符合直觉 |
| `2026-12-08T06:00:00Z` | `06:00` | 14:00 ✅ |
| `2026-12-08T14:00:00`（无后缀） | `14:00` | **22:00** ❌ 差 8 小时 |

**约定：所有调用方必须传带时区后缀的时间，推荐 `+08:00`。**

### 1.4 申请（applications）

#### 1.4.1 `POST /api/v1/applications` — 提交教室申请【冻结】

创建一条 `PENDING_L1` 状态的申请。

**请求体**

| 字段 | 类型 | 约束 | 说明 |
|---|---|---|---|
| `room_id` | string | 1–32 字符 | 教室 ID。M2 对外用**字符串**，调用 M1 前转整数 |
| `purpose` | string | 2–200 字符 | 用途 |
| `start_time` | datetime | 见 §1.3 | 开始时间 |
| `end_time` | datetime | 须晚于 `start_time` | 结束时间 |

**校验顺序与错误码**

| 顺序 | 条件 | 状态码 | detail |
|---|---|---|---|
| 1 | 未登录 | 401 | `未登录` / `登录已失效` |
| 2 | 角色不在 `student`/`teacher`/`admin` | 403 | `当前角色不能提交教室申请` |
| 3 | `end_time <= start_time` | 422 | pydantic 校验错误 |
| 4 | `start_time <= now - 60s` | 422 | `开始时间必须晚于当前时间` |
| 5 | 时长 > `M2_MAX_APPLICATION_HOURS`（默认 12） | 422 | `单次申请不能超过 12 小时` |
| 6 | M1 查不到该教室 | 404 | `教室不存在` |
| 7 | M1 不可达（非 404） | 503 | `无法校验教室：…` |
| 8 | 同教室同时间段已有 **APPROVED** 申请 | 409 | `{"message": "该教室在所选时段已被批准占用", "conflicting_application_id": "<id>"}` |

**成功**：201，返回 `ApplicationOut`（§1.4.8）。

**副作用**

- `status = PENDING_L1`
- `expires_at = now + M2_APPROVAL_TIMEOUT_SECONDS`（演示 90 秒，生产建议 86400）
- 写入一条 `ApprovalRecord`：`level=0`、`action=SUBMIT`、`comment="提交申请"`
- **不写** outbox 同步记录（此时尚未占用 M1）

**冲突判定口径**：仅检查 M2 库内 `status = APPROVED` 且时间段重叠（`start < 对方end AND end > 对方start`）的申请。**待审批（PENDING_L1/L2）的申请之间不冲突**，允许同一教室同时存在多份待审批申请，由二级审批阶段裁决。

#### 1.4.2 `GET /api/v1/applications/mine` — 我的申请【冻结】

返回 `applicant_id = 当前用户` 的申请，按 `created_at` **倒序**。需登录。

#### 1.4.3 `GET /api/v1/applications/pending` — 待审批列表【冻结】

按角色返回不同状态集，按 `created_at` **正序**。

| 角色 | 返回状态 |
|---|---|
| `admin` | `PENDING_L1` + `PENDING_L2` |
| `approver_l1` | `PENDING_L1` |
| `approver_l2` | `PENDING_L2` |
| 其他 | 403 `当前角色没有审批权限` |

#### 1.4.4 `GET /api/v1/applications/{application_id}` — 申请详情【冻结】

| 条件 | 状态码 |
|---|---|
| 申请不存在 | 404 `申请不存在` |
| 非申请人且非审批角色 | 403 `无权查看该申请` |

#### 1.4.5 `GET /api/v1/applications/{application_id}/approvals` — 审批记录【冻结】

返回 `ApprovalRecordOut` 数组，按 `id` **正序**。权限同 §1.4.4。

#### 1.4.6 `POST /api/v1/applications/{application_id}/approve` — 审批通过【冻结】

**请求体**：`{"comment": string | null}`，`comment` ≤ 500 字符。

**处理流程与错误码**

| 顺序 | 条件 | 状态码 | detail |
|---|---|---|---|
| 1 | 未登录 | 401 | — |
| 2 | 申请不存在 | 404 | `申请不存在` |
| 3 | 非审批角色 | 403 | `当前角色没有审批权限` |
| 4 | 状态 `PENDING_L1` 但非 `approver_l1`/`admin` | 403 | `需要一级审批权限` |
| 5 | 状态 `PENDING_L2` 但非 `approver_l2`/`admin` | 403 | `需要二级审批权限` |
| 6 | 状态既非 `PENDING_L1` 也非 `PENDING_L2` | 409 | `当前状态 {status} 不可审批` |
| 7 | 二级审批，且一级审批人与当前用户同一人 | 409 | `同一审批人不能完成两级审批` |
| 8 | 目标为 `APPROVED`，M2 库内已有同教室时段重叠的 `APPROVED` 申请 | 409 | `{"message": "该教室时段已被另一份申请占用，不能审批通过", "conflicting_application_id": "<id>"}` |
| 9 | 目标为 `APPROVED`，M1 预检报不可重试错误 | 503（401/403 时）/ 409 | `M1 教室状态校验失败：…` |
| 10 | 目标为 `APPROVED`，M1 预检发现冲突 | 409 | `M1 侧冲突：{原因}` |
| 11 | 状态机不允许该流转 | 409 | `非法状态流转：{from} -> {to}` |

**并发控制**：进入审批前对 `room_locks` 表按 `room_id` 加行锁（`SELECT … FOR UPDATE`），仅 PostgreSQL 生效；SQLite 演示环境降级为无锁。**这是防止两个审批同时通过造成重复占用的唯一保证**，生产必须用 PostgreSQL。

**M1 预检的降级策略（重要）**

| M1 预检结果 | M2 行为 |
|---|---|
| 返回冲突原因 | 立即 409，审批被拦下 |
| 抛**可重试**错误（网络错误 / 5xx） | **不阻塞审批**，继续通过并写入 outbox，由后台 worker 重试。日志记 warning |
| 抛**不可重试**错误（4xx 等） | 503 或 409，审批被拦下 |

设计意图：一次网络抖动不应把审批人卡死；但 M1 明确拒绝时必须拦下。预检与 outbox 执行之间仍存在竞态，最终以 outbox 执行时 M1 的 409 为准（该情况下同步记录置 `DEAD`）。

**成功**：200，返回 `ApplicationOut`。

**副作用**

| 目标状态 | 副作用 |
|---|---|
| `PENDING_L2`（一级通过） | 写 `ApprovalRecord(level=1, action=APPROVE)`；不写 outbox |
| `APPROVED`（二级通过） | 设 `decided_at`；**在同一事务内**写 `SyncRecord(action=OCCUPY, status=PENDING)`；写 `ApprovalRecord(level=2, action=APPROVE)` |

> **一致性关键**：`SyncRecord` 与 `Application.status` 在同一数据库事务内提交，避免「M2 显示已批准但 outbox 丢失」。该事务由 `get_db` 依赖统一 commit。

#### 1.4.7 `POST /api/v1/applications/{application_id}/reject` — 驳回【冻结】

**请求体**：`{"comment": string | null}`，≤ 500 字符。

| 条件 | 状态码 | detail |
|---|---|---|
| 非审批角色 | 403 | `当前角色没有审批权限` |
| `PENDING_L1` 但非 `approver_l1`/`admin` | 403 | `需要一级审批权限` |
| `PENDING_L2` 但非 `approver_l2`/`admin` | 403 | `需要二级审批权限` |
| 状态非待审批 | 409 | `当前状态 {status} 不可驳回` |

**成功**：200。`status = REJECTED`，`decided_at = now`，`reject_reason = comment 或 "审批驳回"`。

**副作用**：写 `ApprovalRecord(level=1|2, action=REJECT)`。**不写 outbox**——申请从未占用 M1，无需释放。

#### 1.4.8 `POST /api/v1/applications/{application_id}/cancel` — 撤销【冻结】

**请求体**：`{"reason": string | null}`，≤ 200 字符。

| 条件 | 状态码 | detail |
|---|---|---|
| 非申请人且非 `admin` | 403 | `只能撤销自己的申请` |
| 状态为 `APPROVED` 且 `now >= start_time` | 409 | `申请已开始，不能撤销` |
| 状态为 `REJECTED`/`CANCELLED`/`EXPIRED` | 409 | `当前状态 {status} 不可撤销` |

**按状态分支**

| 当前状态 | 行为 |
|---|---|
| `PENDING_L1` / `PENDING_L2` | `status = CANCELLED`；设 `decided_at`；`reject_reason = reason 或 "申请人撤销"`；写 `ApprovalRecord(level=0, action=CANCEL)`；不写 outbox |
| `APPROVED`（且未开始） | `status = CANCELLED`；设 `decided_at`；`reject_reason = reason 或 "申请人撤销（已批准的申请）"`；**将该申请下 `OCCUPY` 且状态为 `PENDING`/`FAILED` 的同步记录置为 `SKIPPED`**（`last_error="申请撤销，占用任务作废"`）；**新建 `SyncRecord(action=RELEASE, status=PENDING)`**；写 `ApprovalRecord(level=0, action=CANCEL)` |

> 释放走 outbox 而非同步调用，保证「M2 已撤销」与「M1 已释放」之间即使网络失败也不会出现状态矛盾；且释放接口幂等，失败可重试。

#### 1.4.9 `ApplicationOut` 响应结构【冻结】

| 字段 | 类型 | 说明 |
|---|---|---|
| `id` | string | UUID v4，36 字符 |
| `room_id` | string | 教室 ID（字符串） |
| `room_name` | string | 申请时从 M1 取的教室名，**快照**，不随后续 M1 改名而变 |
| `applicant_id` | string | 申请人用户 ID |
| `applicant_name` | string | 申请人姓名快照 |
| `purpose` | string | 用途 |
| `start_time` | string | `…Z` |
| `end_time` | string | `…Z` |
| `status` | string | 见 §1.9 |
| `reject_reason` | string \| null | 驳回/撤销/超时原因 |
| `created_at` | string | `…Z` |
| `expires_at` | string | `…Z`，审批超时截止时间，**创建后不再变化** |
| `decided_at` | string \| null | `…Z`，进入终态的时刻 |
| `sync_status` | string \| null | 该申请**最新一条**同步记录的状态；无记录时为 `null` |
| `sync_last_error` | string \| null | 最新一条同步记录的最近错误；无则 `null` |

**`sync_status` 取值口径**：取该申请下 `id` 最大的 `SyncRecord`（按 `id` 升序遍历覆盖）。因此「已批准后撤销」的申请，最新记录是 `RELEASE`，`sync_status` 反映的是释放任务的进度。

**已知缺口**：`ApplicationOut` **未暴露 `updated_at`**，前端若需增量轮询无法据此判断变更。见 §4 的 B-07。

#### 1.4.10 `ApprovalRecordOut` 响应结构【冻结】

| 字段 | 类型 | 说明 |
|---|---|---|
| `id` | int | 自增主键 |
| `application_id` | string | — |
| `level` | int | `1`=一级，`2`=二级，`0`=申请人或系统 |
| `approver_id` | string | 系统超时记录固定为 `"system"` |
| `approver_name` | string | 系统超时记录固定为 `"系统定时任务"` |
| `action` | string | `SUBMIT`/`APPROVE`/`REJECT`/`CANCEL`/`EXPIRE` |
| `comment` | string \| null | — |
| `created_at` | string | `…Z` |

### 1.5 教室（rooms）

#### `GET /api/v1/rooms` — 教室列表【冻结】

需登录。**M2 不存教室主数据**，实时代理 M1 的 `GET /api/meta`（§2.1）。

**`RoomOut`**

| 字段 | 类型 | 说明 |
|---|---|---|
| `id` | string | M1 的整数 ID 转字符串 |
| `name` | string | — |
| `area` | string | 区域，缺省 `""` |
| `opens` | int \| null | 开放小时（0–23） |
| `closes` | int \| null | 关闭小时 |
| `active` | bool | 教室是否启用 |

M1 不可用时返回 503 `教室主数据暂时不可用：…`。**不提供本地缓存**——每次请求都穿透到 M1。

### 1.6 同步记录与运维（ops）

#### 1.6.1 `GET /api/v1/sync` — 同步记录列表【冻结】

**查询参数**：`application_id`（可选）。

| 场景 | 行为 |
|---|---|
| 传 `application_id` | 申请不存在 → 404；非申请人且非 `admin` → 403 `无权查看该申请的同步记录`；否则只返回该申请的记录 |
| 不传，且非 `admin` | 只返回**自己名下申请**的同步记录 |
| 不传，且为 `admin` | 返回全部 |

返回最多 **100** 条，按 `id` **倒序**。

**`SyncOut`**：`id`(int)、`application_id`、`action`、`status`、`attempts`(int)、`last_error`(string|null)、`next_retry_at`(string|null, `…Z`)、`created_at`、`updated_at`。

#### 1.6.2 `POST /api/v1/sync/{record_id}/retry` — 手动重试【冻结】

**仅 `admin`**（其他角色 403 `需要管理员权限`）。

| 条件 | 行为 |
|---|---|
| 记录不存在 | 404 `同步记录不存在` |
| 状态为 `SUCCEEDED` | 直接原样返回，**不重跑** |
| 其他状态（含 `DEAD`） | 重置 `status=PENDING`、`attempts=0`、`last_error=null`、`next_retry_at=now`，提交后**立即执行一轮 sweep**，再重新读取返回 |

> 这是「失败记录可人工重试」的落点，满足任务书第 4 周「M1 接口暂时不可用时不得错误报告同步成功，有失败记录并能重试」。

#### 1.6.3 `POST /api/v1/ops/run-sweep` — 手动触发一轮扫描【冻结】

**仅 `admin`**。同步执行超时撤销 + outbox 重试，返回 `SweepResult`：

| 字段 | 说明 |
|---|---|
| `expired` | 本轮超时撤销的申请数 |
| `sync_attempted` | 本轮尝试的同步记录数 |
| `sync_succeeded` | 成功数 |
| `sync_failed` | 失败数（含永久失败） |

> 与后台 `Sweeper` 线程共用一把非阻塞锁。若后台正在执行，本接口立即返回全 0（内部带 `skipped: true`，但该键**不在 `SweepResult` 响应模型中**，调用方看不到）。

#### 1.6.4 演示专用运维接口【冻结，演示环境之外应关闭】

| 接口 | 权限 | 说明 |
|---|---|---|
| `POST /api/v1/ops/m1-failure` | admin | 切换 M1 mock 故障模式，body `{"enabled": bool}`，透传 M1 `/admin/failure-mode` |
| `POST /api/v1/ops/m1-reset` | admin | 重置 M1 mock 状态 |
| `GET /api/v1/ops/m1-state` | admin | 读取 M1 状态（含限制与预约列表） |
| `POST /api/v1/ops/m1-personal-booking` | admin | 在 M1 制造一条个人预约，用于验证二级审批冲突预检。body `{room_id, start_time, end_time}`。M1 的状态码**原样透传** |

> 上述接口依赖 M1 mock 的 `/admin/*` 与「每教室 24 座」的硬编码假设（`seat_id = (room_id - 1) * 24 + 1`），对接真实 M1 后不可用。见 §4 的 B-06。

### 1.7 元信息（meta）

| 接口 | 认证 | 响应 |
|---|---|---|
| `GET /health`（含根路径） | 无 | `{"status": "ok"\|"degraded", "service": "m2", "database": bool}` |
| `GET /version`（含根路径） | 无 | `{"service": "m2", "git_sha", "git_tag", "build_time"}` |
| `GET /api/v1/meta/runtime` | **无** | `{"m1_reachable": bool, "m1_failure_mode": bool\|null, "m1": {...}}` |

> `meta/runtime` 无需认证，且会触发对 M1 管理接口的调用。**建议正式环境收紧**（见 §4 的 B-02）。`git_sha`/`git_tag`/`build_time` 来自环境变量 `GIT_SHA`/`GIT_TAG`/`BUILD_TIME`，是发布与回滚演示的版本落点。

### 1.8 状态机【冻结】

```
                    ┌──────────────────────────────┐
                    │                              │
   提交              ▼          一级通过            │
  ──────►  PENDING_L1 ──────────────► PENDING_L2 ──┴──► APPROVED
              │   │                      │   │            │
              │   └── 一级驳回 ──────────┼───┼───────────►│
              │                          │   │            │
              ├── 申请人撤销 ────────────┼───┼───────────►│
              │                          │   │            │
              ├── 超时自动撤销 ──────────┼───┼───────────►│
              │                          │   │            │
              └──────────────────────────┘   └───────────►│
                                                        │
                              REJECTED / CANCELLED / EXPIRED（终态）
                                                        ▲
                                          APPROVED ─────┘
                                        （仅「开始前撤销」）
```

**合法流转表**

| 当前状态 | 可转目标 | 触发方式 |
|---|---|---|
| `PENDING_L1` | `PENDING_L2` | 一级审批通过 |
| `PENDING_L1` | `REJECTED` | 一级驳回 |
| `PENDING_L1` | `CANCELLED` | 申请人撤销 |
| `PENDING_L1` | `EXPIRED` | 后台超时扫描 |
| `PENDING_L2` | `APPROVED` | 二级审批通过 |
| `PENDING_L2` | `REJECTED` | 二级驳回 |
| `PENDING_L2` | `CANCELLED` | 申请人撤销 |
| `PENDING_L2` | `EXPIRED` | 后台超时扫描 |
| `APPROVED` | `CANCELLED` | 申请人在 `start_time` **之前**撤销（需释放 M1 占用） |
| `REJECTED` / `CANCELLED` / `EXPIRED` | — | **终态，不可再流转** |

**关键不变量**

1. 只有 `APPROVED` 会产生对 M1 的占用；`REJECTED` / `EXPIRED` / 待审批态的 `CANCELLED` **不产生也不需要**释放。
2. `APPROVED → CANCELLED` 是唯一需要写 `RELEASE` 同步记录的流转。
3. `expires_at` 仅在创建时设定，后台只扫描待审批状态，**已批准的申请不会被超时任务误撤销**。
4. 幂等键：`(application_id, action)` 唯一（数据库唯一约束 `uq_sync_application_action`），同一申请最多一条 `OCCUPY` 和一条 `RELEASE`。由于状态机不允许回到 `APPROVED`，该约束不会被重复触发。

### 1.9 枚举字典【冻结】

| 枚举 | 取值 | 含义 |
|---|---|---|
| `ApplicationStatus` | `PENDING_L1` | 待一级审批 |
| | `PENDING_L2` | 待二级审批 |
| | `APPROVED` | 已批准（已占用 M1） |
| | `REJECTED` | 已驳回（终态） |
| | `CANCELLED` | 已撤销（终态） |
| | `EXPIRED` | 超时自动撤销（终态） |
| `ApprovalAction` | `SUBMIT` | 提交申请（level=0） |
| | `APPROVE` | 审批通过（level=1/2） |
| | `REJECT` | 驳回（level=1/2） |
| | `CANCEL` | 撤销（level=0） |
| | `EXPIRE` | 系统超时撤销（level=0） |
| `SyncAction` | `OCCUPY` | 占用 M1 整教室 |
| | `RELEASE` | 释放 M1 占用 |
| `SyncStatus` | `PENDING` | 待执行 |
| | `SUCCEEDED` | 成功 |
| | `FAILED` | 失败，等待退避重试 |
| | `DEAD` | 永久失败，不再自动重试（需人工 `retry`） |
| | `SKIPPED` | 作废（如申请已撤销） |

### 1.10 错误码总表【冻结】

| 状态码 | 场景 |
|---|---|
| 401 | 未登录 / 令牌无效或过期 |
| 403 | 角色或归属校验不通过（跨资源越权） |
| 404 | 申请 / 同步记录 / 教室不存在 |
| 409 | 状态机非法流转、时段冲突、同一审批人完成两级审批、申请已开始不可撤销 |
| 422 | 入参校验失败（时间区间、时长、字段长度） |
| 503 | M1 不可达或返回 5xx |

### 1.11 后台任务（worker）行为【冻结】

`Sweeper` 守护线程按 `M2_SYNC_INTERVAL_SECONDS`（默认 3 秒）循环执行，**启动后立即跑第一轮**，单轮异常被捕获不退出线程。

**单轮两件事**

| 步骤 | 行为 |
|---|---|
| 1. 超时撤销 | 扫描 `status ∈ {PENDING_L1, PENDING_L2}` 且 `expires_at <= now` 的申请 → `EXPIRED`，设 `decided_at`，`reject_reason="审批超时，系统自动撤销"`，写 `ApprovalRecord(level=0, approver_id="system", approver_name="系统定时任务", action=EXPIRE, comment="待审批超过时限，自动撤销")` |
| 2. outbox 重试 | 取 `status ∈ {PENDING, FAILED}` 且 `next_retry_at` 为空或已到期的记录，按 `id` 升序，**每轮最多 50 条** |

**单条同步记录的执行**

| 情况 | 结果 |
|---|---|
| 记录不存在或状态非 `PENDING`/`FAILED` | 跳过 |
| 关联申请不存在 | `SKIPPED`，`last_error="关联申请不存在"` |
| `OCCUPY` 成功 | `SUCCEEDED`，清空错误与重试时间 |
| `RELEASE` 成功 | `SUCCEEDED` |
| **不可重试**错误（4xx、编号复用、占用未生效） | `attempts += 1`；**直接 `DEAD`**，`next_retry_at = null` |
| 可重试错误，`attempts < M2_SYNC_MAX_ATTEMPTS`（默认 5） | `FAILED`；`next_retry_at = now + min(2^attempts, 60)` 秒（指数退避，上限 60 秒） |
| 可重试错误，`attempts >= M2_SYNC_MAX_ATTEMPTS` | `DEAD` |

> **「不谎报成功」的落点**：`M1Client.occupy()` 会识别 M1 返回 `200 + active=0` 的情况并主动抛**不可重试**错误（见 §2.3），因此 outbox 不会把「2xx 但未生效」记为成功。

---

## 2. M2 → M1 消费接口【待 A 会签】

以下为 M2 侧**已实现**的调用行为。A 需确认 M1 实现与之匹配，或提出修订。

### 2.1 `GET /api/meta` — 教室主数据

**用途**：申请创建时校验教室存在并取名称；`GET /api/v1/rooms` 的数据源。

**M2 行为**：`M1Client.list_rooms()` 读取 `rooms` 数组，映射为 `{id: str(room.id), name, area, opens, closes, active: bool(room.active)}`。
**`get_room(room_id)`**：在 `list_rooms()` 结果中线性查找，**不单独发请求**；找不到抛 404（不可重试）。因此 M2 侧的「教室不存在」实际是「M1 列表里没有」，而非 M1 返回 404。

**需 A 确认**：`id` 为整数是否长期稳定；`active=0` 的教室是否应出现在列表中（M2 目前会返回，由前端决定是否可选）。

### 2.2 `GET /api/seats` — 冲突预检

**用途**：二级审批通过前的只读预检。

**请求**：`?start=<北京 naive>&end=<北京 naive>&room_id=<int>`

**M2 判定逻辑（按顺序）**

| 条件 | 判定 |
|---|---|
| 响应不是数组，或数组为空 | **判为冲突**：`M1 未返回该教室的座位状态，无法确认是否可以占用` |
| 任一座位的 `sources` 含 `M1:个人预约`，或以 `M2:` / `M3:` 开头 | **判为冲突**：`{room} 的座位 {label} 已被 {source} 占用` |
| **所有**座位 `available` 均为假 | **判为冲突**：`教室在所选时段不可用：{去重后的 sources 列表}` |
| 以上都不是 | 无冲突 |

> **需 A 确认（重要）**：「座位数组为空即判冲突」是 M2 的保守策略。若 M1 存在合法返回空数组的场景（例如按 `room_id` 过滤时教室无座位数据），M2 将**永远无法审批通过**该教室。见 §4 的 A-03。

**需 A 确认**：`GET /api/seats` 是否为稳定接口。若仅 demo 内部使用，M2 的预检需要替代方案（这是 v0.2 第 8 节遗留问题）。见 §4 的 A-04。

### 2.3 `POST /api/integrations/restrictions` — 占用整间教室

**请求头**：`X-Demo-User: {M2_M1_DEMO_USER}`（默认 `admin`，**演示专用，需替换**）

**请求体**

```json
{
  "source": "M2",
  "external_id": "<M2 application_id>",
  "room_id": 1,
  "start": "2026-12-08T14:00:00",
  "end": "2026-12-08T16:00:00"
}
```

- 时间由 M2 的 UTC-naive **转北京时间 naive**，格式 `isoformat(timespec="seconds")`，无时区后缀。
- `room_id` 由字符串转整数；转换失败抛 422（不可重试）。

**M2 侧响应处理**

| M1 响应 | M2 判定 | 同步记录结果 |
|---|---|---|
| 200 且正常 | 成功 | `SUCCEEDED` |
| **200 但 `active` 为假** | **不可重试失败**：`M1 返回成功但占用未生效：该业务编号已解除，不能复用，需人工确认` | `DEAD` |
| 401 / 403 | 不可重试 | `DEAD` |
| 404 | 不可重试 | `DEAD` |
| 409 | 不可重试 | `DEAD` |
| 422 | 不可重试 | `DEAD` |
| 5xx / 网络错误 / 超时 | 可重试 | `FAILED` → 指数退避 → 5 次后 `DEAD` |

> **需 A 修正（v0.2 第 8 节遗留）**：已释放的编号再次提交，M1 当前返回 `200 + active=0`，应改为 **409** 或显式支持重新激活。M2 已用「识别 `active=0` 并转不可重试失败」兜住，但语义应由 M1 明确。见 §4 的 A-01。

**已知缺口【已决定，待 A】**：`M1Client.occupy()` 接收 `reason` 参数（worker 传入 `application.purpose`），但**未写入请求体**，用途信息没有同步给 M1。**B 决定同步**，字段名与 M1 是否接受见 §4 的 A-09。

### 2.4 `DELETE /api/integrations/restrictions/M2/{external_id}` — 释放占用

**请求头**：`X-Demo-User: {M2_M1_DEMO_USER}`

- `external_id` 经 `urllib.parse.quote(application_id, safe='')` 转义。
- M2 认为该接口**幂等**：对不存在的编号返回 200 也视为成功。
- 只释放 `source=M2` 自己的记录，不影响 M3 维修限制。

### 2.5 `POST /api/reservations` — 个人预约（仅演示）

仅由 `POST /api/v1/ops/m1-personal-booking` 调用，用于验证冲突预检。**M2 业务代码不依赖该接口。**

- `seat_id = (room_id - 1) * 24 + 1`（硬编码，依赖 M1 demo 每教室 24 座）
- 请求头覆盖为 `X-Demo-User: student-a`

### 2.6 时间转换规则（适配层边界）

| 方向 | 转换 |
|---|---|
| M2 → M1 | `to_m1_time()`：UTC-naive → `Asia/Shanghai` naive，`isoformat(timespec="seconds")` |
| M1 → M2 | `from_m1_time()`：naive 视作北京时间 → 转 UTC-naive |

所有转换收敛在 `app/m1_client.py`，不扩散到业务代码。

**需 A 确认（v0.2 第 8 节遗留）**：M1 是否愿意接受带 offset 的 ISO 8601（如 `+08:00`）并内部归一化。当前「禁止时区后缀」容易在其他模块联调时出错。见 §4 的 A-02。

### 2.7 服务间认证

当前 M1 调用全部携带 `X-Demo-User`（客户端可伪造）。**正式联调前必须替换为 C 的服务 token。** 见 §3.3。

### 2.8 演示用 M1 管理接口

`M1Client` 还调用 `/admin/failure-mode`、`/admin/reset`、`/admin/state`。`state()` 在 `/admin/state` 返回 404 时**回退到 `GET /api/admin/overview`**（取 `restrictions` 字段）。

**需 A 确认**：真实 M1 是否提供 `/api/admin/overview`；若不提供，`GET /api/v1/ops/m1-state` 与 `meta/runtime` 将不可用。见 §4 的 A-06。

---

## 3. M2 → 公共层消费接口【待 C 会签】

公共层（`shared/`）已提供以下能力。**M2 当前消费数为 0**，全套自带。下表为对接清单。

### 3.1 认证【待 C 会签】

**公共层现状**

| 项 | 值 |
|---|---|
| 登录 | `POST /api/auth/login`，body `{username, password}` |
| 令牌 | `secrets.token_urlsafe(32)`，**不透明会话令牌，非 JWT** |
| 存储 | 数据库只存令牌的 SHA-256 摘要（`Session.token_hash`） |
| 校验 | `GET /api/auth/me`，携带 `Authorization: Bearer <token>` |
| 有效期 | `session_hours` 设置项 |
| 登出 | `POST /api/auth/logout` |
| 限流 | 5 分钟内失败 10 次 → 429 |
| 审计 | 登录成功/失败均写审计（`source='AUTH'`） |

**`/api/auth/me` 响应（`user_view`）**

| 字段 | 说明 |
|---|---|
| `id` | UUID 字符串 |
| `username` | 登录名 |
| `display_name` | 显示名 |
| `role` | `student` / `approver` / `technician` / `admin` |
| `active` | 是否启用 |
| `permissions` | 该角色的权限字符串数组 |

**M2 对接方案（建议）**

| 阶段 | 做法 |
|---|---|
| 联调期 | **保留 M2 自带 JWT**（`M2_DEMO_MODE=true`），避免 25 个现有测试全部返工；同时新增 `CommonClient.identity()` 适配层 |
| 验收期 | 切换为「每次请求用 Bearer 令牌调 `/api/auth/me` 校验」，删除自带登录 |

**关键行为差异（必须提前对齐）**

| 维度 | M2 自带 JWT | 公共层会话令牌 |
|---|---|---|
| 角色来源 | 烧在令牌载荷里 | **每次请求查库** |
| 角色变更生效 | 需等令牌过期（最长 8 小时） | **立即生效** |
| 停用账号 | 令牌未过期仍可用 | 立即失效（校验 `user.active`） |
| 校验方式 | 本地验签 | HTTP 调用，公共层不可用时 → 503 |
| 性能 | 无外部依赖 | 每请求一次 HTTP |

> 公共层不可用时返回 503 而非 401，M2 需区分「认证失败」与「认证服务不可用」，后者不应让用户重新登录。

### 3.2 RBAC 权限【待 C 会签，含业务决策】

**公共层权限表（`shared/security.py`）中与 M2 相关的部分**

| 角色 | `m2:apply` | `m2:approve` |
|---|---|---|
| `student` | ❌ | ❌ |
| `approver` | ✅ | ✅ |
| `technician` | ❌ | ❌ |
| `admin` | ✅ | ✅ |

**与 M2 内部矩阵的三处冲突**

| # | 冲突 | 影响 |
|---|---|---|
| 1 | 公共层 `student` **无** `m2:apply`，但 M2 的 `APPLICANT_ROLES` 含 `student` | 接入后**学生将无法提交教室申请**。这是业务口径问题，不是技术问题 |
| 2 | M2 的 `teacher` 角色在公共层**不存在** | 演示账号 `teacher1` 无法映射 |
| 3 | 公共层只有单一 `approver`，M2 区分 `approver_l1`/`approver_l2` | 两级审批的级别判定需放在 M2 内部 |

**M2 建议方案（待 C 确认）**

- **冲突 1**：请 C 与 B 共同确认业务口径——「学生能否申请整教室」。任务书 M2-02 只要求「无权限用户不能申请或审批」，未规定学生是否属于有权限用户。若学生可申请，C 需给 `student` 加 `m2:apply`；若不可申请，M2 移除 `student` 出 `APPLICANT_ROLES`。
- **冲突 2**：M2 移除 `teacher`，演示账号改用公共层角色。
- **冲突 3**：**不新增公共角色**。M2 在审批时按「申请当前所处级别」判定：状态 `PENDING_L1` 时检查 `m2:approve` + M2 内部一级标识，状态 `PENDING_L2` 时检查二级标识。级别标识的来源需与 C 约定（建议用公共层 `users` 表的 `display_name` 或在 M2 侧维护审批人级别配置）。

### 3.3 服务间认证【待 C 会签】

公共层 `service_source()` 依赖请求头 `X-Service-Token`，与 `settings.service_token_m1` / `service_token_m2` 做常量时间比较，返回来源标识 `M1` / `M2`；不匹配返回 401 `无效服务凭据`。

**需 C 提供**：`service_token_m2` 的取值与分发方式（当前 `shared/config.py` 中默认为空字符串）。

**M2 侧两处需替换**

| 位置 | 现状 | 目标 |
|---|---|---|
| `M1Client` | `X-Demo-User: admin` | M1 侧的服务 token（**需 A 与 C 共同约定**） |
| 通知 / 审计调用 | 未接入 | `X-Service-Token: <service_token_m2>` |

### 3.4 通知 ingest【待 C 会签】

**接口**：`POST /api/integrations/notifications`
**请求头**：`X-Service-Token: <service_token_m2>`
**请求体**（`extra='forbid'`，多余字段会被拒绝）

| 字段 | 约束 |
|---|---|
| `event_id` | 1–100 字符 |
| `user_id` | 1–36 字符 |
| `text` | 1–2000 字符 |

**幂等语义**：按 `(source, event_id)` 唯一。同一幂等键 + **相同内容** → 返回已有记录 `{"id": ...}`；同一幂等键 + **不同内容** → 409 `事件写入冲突，请重试`。并发提交由唯一约束兜底。

**M2 待发送的通知事件（建议清单，待 C 确认命名规范）**

| 事件 | 接收人 | 建议 `event_id` |
|---|---|---|
| 申请已提交 | 一级审批人 | `m2:{application_id}:submitted` |
| 一级已通过 | 二级审批人 | `m2:{application_id}:l1-approved` |
| 申请已批准 | 申请人 | `m2:{application_id}:approved` |
| 申请已驳回 | 申请人 | `m2:{application_id}:rejected` |
| 申请已撤销 | 申请人 + 审批人 | `m2:{application_id}:cancelled` |
| 审批超时撤销 | 申请人 | `m2:{application_id}:expired` |
| **占用同步永久失败** | 管理员 | `m2:{application_id}:sync-dead` |

> 最后一条对应任务书「M1 不可用时不错误报告同步成功，有失败记录」——`DEAD` 状态需要有人被通知到，否则只能靠管理员主动查运维页。

### 3.5 审计 ingest【待 C 会签】

**接口**：`POST /api/integrations/audit`
**请求头**：`X-Service-Token: <service_token_m2>`
**请求体**（`extra='forbid'`）

| 字段 | 约束 |
|---|---|
| `event_id` | 1–100 字符 |
| `actor` | 1–80 字符 |
| `action` | 1–80 字符 |
| `target` | 1–100 字符 |
| `detail` | ≤ 2000 字符，默认 `""` |

幂等语义同 §3.4。

**M2 待上报的审计事件（建议清单，待 C 确认 `action`/`target` 字典）**

| `action` | `target` | `actor` | 触发点 |
|---|---|---|---|
| `m2.submit` | `application:{id}` | 申请人 ID | 提交申请 |
| `m2.approve` | `application:{id}` | 审批人 ID | 一级/二级通过 |
| `m2.reject` | `application:{id}` | 审批人 ID | 驳回 |
| `m2.cancel` | `application:{id}` | 申请人/管理员 ID | 撤销 |
| `m2.expire` | `application:{id}` | `system` | 超时自动撤销 |
| `m2.sync_dead` | `application:{id}` | `system` | 同步永久失败 |
| `m2.sync_retry` | `sync_record:{id}` | 管理员 ID | 手动重试 |

> 任务书要求审计「记录谁在何时进行审批、派单、验收、关键状态修改」，因此审批三动作与同步失败必须上报。`detail` 建议放 JSON 字符串（含 level、comment、错误摘要）。

### 3.6 M2 侧接入后的接口变化【待 C 会签】

| 接口 | 变化 |
|---|---|
| `POST /api/v1/auth/login` | 保留（`M2_DEMO_MODE=true` 时）或移除 |
| `GET /api/v1/auth/demo-users` | 保留（演示）或移除 |
| `GET /api/v1/auth/me` | 改为透传公共层 `/api/auth/me` |
| `POST /api/v1/applications` | 权限判定从 `APPLICANT_ROLES` 改为检查 `m2:apply` |
| `POST /api/v1/applications/{id}/approve` | 权限判定改为 `m2:approve` + M2 内部级别判定 |
| `GET /api/v1/applications/pending` | 按 M2 内部级别标识过滤 |

---

## 4. 待确认清单

### 需 A 会签（M1 侧）

| # | 事项 | 现状 | 阻塞影响 |
|---|---|---|---|
| A-01 | 已释放编号复用：`200 + active=0` → 409 | M2 已用不可重试失败兜住 | 语义不明确，运维排查困难 |
| A-02 | M1 是否接受带 offset 的 ISO 8601 | M2 强制转北京 naive | 其他模块联调易出错 |
| A-03 | `GET /api/seats` 返回空数组时 M2 判为冲突 | **B 决定保留保守策略**（B-05） | 若 M1 有合法空数组场景，该教室**永远无法审批通过** |
| A-04 | `GET /api/seats` 是否为稳定接口 | M2 预检强依赖 | 若仅 demo 内部使用，需替代方案 |
| A-05 | 个人预约与整教室申请的协调策略 | 当前 409 拒绝 | 需三人确认是否接受「整教室申请不得覆盖个人预约」 |
| A-06 | 真实 M1 是否提供 `/api/admin/overview` | `m1.state()` 的回退依赖 | 缺失则 `ops/m1-state` 与 `meta/runtime` 不可用 |
| A-07 | 教室容量 / 楼栋字段是否补充 | M2 只用 `area`/`opens`/`closes` | 前端展示需求 |
| A-08 | 服务间认证方式 | `X-Demo-User` 可伪造 | 与 C 共同约定（§3.3） |
| A-09 | 占用请求体是否接受 `reason`（用途）字段 | **B 决定同步 `purpose`**（B-04），当前未写入 | M1 侧看不到申请用途 |

### 需 C 会签（公共层）

| # | 事项 | 现状 | 阻塞影响 |
|---|---|---|---|
| C-01 | 认证归属与切换时点 | M2 自带 JWT，公共层会话令牌 | **决定前端拿谁的令牌**，最高优先级 |
| C-02 | 两级审批的角色映射 | 公共层单一 `approver` | 建议级别判定放 M2 内部（§3.2） |
| C-03 | **学生能否申请整教室** | 公共层 `student` 无 `m2:apply`，M2 允许 | **业务口径冲突**，需 B+C 定 |
| C-04 | `teacher` 角色是否保留 | 公共层无此角色 | 演示账号需调整 |
| C-05 | 通知 `event_id` 命名规范 | M2 建议 `m2:{id}:{event}` | 幂等键冲突风险 |
| C-06 | 审计 `action`/`target` 字典 | M2 建议见 §3.5 | 审计查询一致性 |
| C-07 | `service_token_m2` 分发与轮换 | 配置默认为空 | 服务间调用无法认证 |
| C-08 | 公共层不可用时 M2 的降级策略 | `CommonClient` 返回 503 | 需确认是否允许「认证服务不可用时拒绝所有写操作」 |

### B 已决定（2026-12-07，不依赖他人）

以下 8 项 B 已拍板。标注 v1.1 的需后续代码实现，本次仅冻结约定。

| # | 事项 | 决定 | 排期 |
|---|---|---|---|
| B-01 | 无密码登录与 `demo-users` | **保留，但受 `M2_DEMO_MODE` 门控**。`M2_DEMO_MODE=false` 时 `POST /api/v1/auth/login` 与 `GET /api/v1/auth/demo-users` 返回 404 | v1.1 |
| B-02 | `GET /api/v1/meta/runtime` 无认证 | **演示期保持免认证**；`M2_DEMO_MODE=false` 时要求登录 | v1.1 |
| B-03 | CORS `allow_origins=["*"]` | **新增 `M2_CORS_ORIGINS` 配置项**，默认 `*`（演示），生产填具体来源 | v1.1 |
| B-04 | `occupy()` 的 `reason` 未写入请求体 | **决定把 `purpose` 同步给 M1**，字段名与是否接受需 A 确认 → 转 A-09 | 待 A |
| B-05 | 座位数组为空判为冲突 | **保留保守策略**（无法确认就不放行）。需 A 确认 M1 无合法空数组场景 → 见 A-03 | 待 A |
| B-06 | `seat_id = (room_id - 1) * 24 + 1` 硬编码 | **标记为演示专用**，`M2_DEMO_MODE=false` 时 `POST /api/v1/ops/m1-personal-booking` 关闭 | v1.1 |
| B-07 | `ApplicationOut` 未暴露 `updated_at` | **补上** `updated_at`，供前端增量轮询 | v1.1 |
| B-08 | `run-sweep` 被锁跳过的 `skipped` 未暴露 | **补进 `SweepResult`**，让调用方能区分「本轮无任务」与「本轮被跳过」 | v1.1 |

---

## 5. 附录：配置项

全部来自 `M2_` 前缀环境变量（`app/config.py`）。

| 变量 | 默认值 | 说明 |
|---|---|---|
| `M2_DATABASE_URL` | `sqlite:///./m2.db` | 生产应为 PostgreSQL（行锁依赖） |
| `M2_M1_BASE_URL` | `http://localhost:8081` | M1 地址 |
| `M2_M1_TIMEOUT_SECONDS` | `3` | M1 调用超时 |
| `M2_M1_DEMO_USER` | `admin` | `X-Demo-User` 值，**演示专用** |
| `M2_JWT_SECRET` | `demo-only-secret-change-me` | **必须替换** |
| `M2_TOKEN_TTL_HOURS` | `8` | 自带令牌有效期 |
| `M2_APPROVAL_TIMEOUT_SECONDS` | `90` | 审批超时；生产建议 `86400` |
| `M2_MAX_APPLICATION_HOURS` | `12` | 单次申请时长上限 |
| `M2_SYNC_MAX_ATTEMPTS` | `5` | outbox 最大重试次数 |
| `M2_SYNC_INTERVAL_SECONDS` | `3` | worker 轮询间隔 |
| `M2_WORKER_ENABLED` | `true` | 是否启动后台线程 |
| `M2_AUTO_CREATE_TABLES` | `false` | 生产应保持 false，用 Alembic 迁移 |
| `M2_DEMO_MODE` | `true` | 演示开关 |

发布与回滚相关（`app/routers/meta.py`）：`GIT_SHA`、`GIT_TAG`、`BUILD_TIME`。

---

## 6. 变更记录

| 版本 | 日期 | 内容 |
|---|---|---|
| v0.1 | 2026-10-21 | `m1-m2-contract.md` 初稿（M1↔M2 双向） |
| v0.2 | 2026-10-21 | 按 A 的 PR #1 调整 M1 接口路径与时间格式 |
| **v1.0** | 2026-12-07 | 本文件：补齐 M2 对外 API 全量契约（5 个 router、状态机、错误码、outbox 行为）、M2→M1 实测调用行为、M2→公共层对接清单与冲突清单。**M2 侧已确认**：第 1 部分冻结，B-01～B-08 已拍板（其中 5 项排期 v1.1，2 项转 A 会签）；A-01～A-09、C-01～C-08 保留待会签 |

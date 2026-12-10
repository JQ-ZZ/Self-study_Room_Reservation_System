# 数据层加固修改意见

- 日期：2026-12-10
- 提出：张海容（成员 B）
- 范围：三个模块的 SQLite 使用方式、发布目录清理、文档一致性
- 性质：**修改意见与建议，不是既定决策**；涉及他人模块的部分需要所有者确认

## 0. 结论摘要

**建议不重构数据层**（不合并为一个库、不迁移 PostgreSQL），只做三项低成本加固。
另有一项文档与实现的偏差需要组内确认，见第 4 节。

| 类别 | 项 | 建议 |
|---|---|---|
| 改 | 发布目录与备份无上限 | 增加保留策略 |
| 改 | 三个库均未启用 WAL | 启动时设置一次 |
| 改 | `restrictions` 缺少窗口查询索引 | 新增迁移 003 |
| **不改** | 合并为一个库 / 迁移 PostgreSQL | **本轮不做** |
| 不改 | M2 的 `BEGIN IMMEDIATE` 覆盖只读事务 | 保留，属有意设计 |
| 待确认 | ADR-0002 与实际实现不符 | 需 A / B / C 共同确认 |

## 1. 现状核实

以下结论均来自源码与仓库配置，不是推测。

| 项 | 核实结果 | 证据 |
|---|---|---|
| 库的数量 | 三个独立 SQLite 文件，一服务一库 | `deploy/compose.release.yml:6,18,32` |
| 公共层是否有独立库 | **没有**，与 M3 业务共用 `m3.sqlite3` | `shared/config.py:10` |
| 是否存在跨库直读 | **没有**，仅测试脚本直接打开库文件 | 全仓 grep `m1/m2/m3.sqlite3` 仅命中 `tests/`、`scripts/` |
| M2 是否存教室数据 | **不存**，实时调 M1 `/api/seats` | `app/routers/rooms.py:20` |
| WAL | **三个库全部未启用** | 全仓 grep `journal_mode` 零命中 |
| 忙等超时 | M1 15s、M2 30s、M3 15s，口径接近但不统一 | `m1_demo/app.py:32`、`m2/.../db.py:24`、`shared/db.py:28` |
| `restrictions` 索引 | 只有 `UNIQUE(source,external_id)`，**无 room 窗口索引** | `m1_demo/migrations/001_initial.sql:5` |
| 发布目录清理 | **无任何清理逻辑** | `deploy/release.py` 全文无 `rmtree` / `prune` |

已经做对、本轮**不建议动**的部分（一并列出，避免误改）：

- M2 索引齐全：`applicant_id`、`status`、`ix_applications_room_time`、`ix_applications_status_expires`
- 时区转换双向正确：发往 M1 前转北京时间（`m1_client.py:19`），收回转 UTC（`:27`）
- 幂等键有数据库级唯一约束，重复调用不会产生第二行
- `/health` 执行 `SELECT 1`，是真实探针而非固定返回值（`m3/app.py:92`）
- M1 通过触发器把审计事件写入 `common_outbox`，业务写入与事件在同一事务内

## 2. 建议改动

### 2.1 发布目录与备份需要保留策略（优先级最高）

**问题**：每部署一个版本，服务器上永久新增 `releases/<sha>/images.tar`（实测 88 MB）与
`backups/<时间戳>/`（三个库的全量快照）。`release.py` 没有任何清理逻辑，目录只增不减。

**已观察到的后果**：

- 2026-12-09 一次 staging 部署耗时 1 小时 51 分（正常同一步约 2 分钟）
- 2026-12-10 09:56–10:04 期间服务不可用约 8 分钟，nginx 按时返回 504，说明后端容器未在服务；同期 SSH 报 `Exceeded MaxStartups`
- 以上两条与磁盘/内存压力方向一致，但**尚未取得机器内部证据**（无 SSH 权限），因此列为推断而非结论

**改法**：`deploy()` 成功写入 `state.json` 之后再清理，保留：

- `releases/`：`state.current`、`state.previous`、本次 SHA 永不删除，其余只保留最近 3 个
- `backups/`：只保留最近 5 个

**安全性约束**（实现必须满足）：

1. 清理必须在 `state.json` 落盘**之后**执行，保证任何时刻都不存在"状态指向已删除目录"
2. 删除范围严格限定在 `<root>/<environment>/releases` 与 `backups` 内，不跟随符号链接
3. 清理失败只记录，**不得让已成功的部署变成失败**

### 2.2 三个库启用 WAL

**问题**：三个库都是默认的 rollback journal 模式。M2 对**每一个事务**（含只读）发
`BEGIN IMMEDIATE`（`db.py:34-37`），在默认模式下写者持锁期间读者被阻塞，所有请求被迫串行，
具体表现为并发审批时段响应变慢，极端情况下堆积到超时。

**改法**：在各自的连接初始化处执行一次 `PRAGMA journal_mode=WAL`。WAL 是写入库文件的持久属性，
设置一次即生效，不需要每次请求重复执行。

| 模块 | 位置 | 方式 |
|---|---|---|
| M1 | `m1_demo/app.py` `init()` | 启动时用独立连接设置一次 |
| M2 | `m2/.../db.py` 的 `configure_sqlite` | 连接事件内设置 |
| M3 / 公共层 | `shared/db.py` 的 `sqlite_setup` | 连接事件内设置 |

**风险**：WAL 依赖同主机文件系统（当前全部是 Docker 本地卷，满足）；会在库旁生成 `-wal`、`-shm`。
备份使用 `sqlite3` 的 backup API（`release.py:79-83`），对 WAL 安全，不会读到未合并的中间状态。

### 2.3 为 `restrictions` 增加窗口查询索引

**问题**：`/api/seats` 对**每个座位**执行一次区间查询：

```python
# m1_demo/app.py:91
SELECT * FROM restrictions WHERE room_id=? AND active=1 AND start<? AND end>?
```

现有索引只有 `UNIQUE(source,external_id)` 与 `reservations(seat_id,start,end,status)`，
该查询走全表扫描。一间教室 24 个座位即 24 次全扫，随限制记录增长而线性恶化。

**改法**：新增 `m1_demo/migrations/003_restrictions_index.sql`：

```sql
CREATE INDEX IF NOT EXISTS restriction_room_window
    ON restrictions(room_id, active, start, end);
```

**注意**：该迁移会把 M1 的 schema 版本从 2 提升到 3，`deploy/package.py:45-48` 会把新版本号写进
manifest，导致 `release.py:175` 拒绝回滚到本次之前的版本。详见第 5 节。

## 3. 明确不建议做的两项

### 3.1 不合并为一个库

合并会同时破坏两件事：模块边界与独立测试能力。当前 M2 的 24 个用例、M3 的 34 个用例都是
"模块能独立启动"才能跑起来的；一旦共库，任何一方的 DDL 都会影响另一方，契约也就失去约束力。

任务书把"直接访问其他模块数据库"列为不推荐做法，三库独立正是对该要求的落实。

### 3.2 不迁移 PostgreSQL

已知的跨模块缺陷（派单不预检、release 不校验、首次创建缺 `active` 字段）**全部是接口契约问题**，
换数据库一条都不会消失。反之会新增迁移统一、备份、运维三块成本，而项目已进入交付阶段。

**触发条件**（满足任意一条再评估）：

- 单个服务需要多副本部署（现有 `threading.Lock` 与多副本冲突）
- 需要跨模块联表报表
- 单库写入持续高于约 10 QPS
- 确实需要行级锁而非全库串行

### 3.3 关于 M2 的 `BEGIN IMMEDIATE`

`db.py:34-37` 对所有事务（含只读）申请写锁，代价是读也被串行。但这是**有意设计**：
它替代了 SQLite 下不可用的 `SELECT ... FOR UPDATE`（`applications.py:63` 已按方言判断，
仅 PostgreSQL 执行行锁），用于防止并发审批重复通过。开 WAL 后可缓解大部分症状，
彻底拆分为读写两路属于中等改动，本轮不做。

## 4. 文档与实现的不一致（需组内确认）

`m2_demo/docs/adr/0002-database-isolation.md` 写明：

> 一个 PostgreSQL 实例，三个独立数据库 `m1_db` / `m2_db` / `m3_db`，各模块自己的 Alembic 迁移链

实际实现是：

| 项 | ADR-0002 写的 | 实际 |
|---|---|---|
| 数据库 | PostgreSQL 单实例三库 | 三个 SQLite 文件 |
| 迁移 | 各模块 Alembic | M1 用 SQL + `user_version`；M2 用 Alembic；M3 用 `m3.manage migrate` |

该 ADR 状态仍是"提议"、决策者"待确认"，从未被批准，因此不算违约，
但**继续放着会误导后来的读者**（例如有人照 ADR 去找 `m1_db` 连接串）。

建议二选一，由 A / B / C 确认，不建议单方面修改：

- **方案一**：把 ADR-0002 标记为「已作废」，另写一份 ADR 记录"三个 SQLite 文件 + HTTP 协作"的实际决策与理由
- **方案二**：保留 ADR-0002 作为目标架构，明确标注"当前实现为过渡形态，尚未迁移"

## 5. 发布影响（合并前请确认）

| 影响 | 说明 |
|---|---|
| M1 schema 2 → 3 | 由迁移 003 引起；空库与存量库都会执行 |
| 回滚能力 | 新版本发布后，**无法自动回滚到本次之前的版本**（`release.py:175` 拒绝 schema 不一致）。若验收需要现场演示回滚，应把 2.3 拆到验收之后合并 |
| 首次启动 | WAL 设置在启动时执行，容器重启一次即生效 |
| 数据迁移 | 无，仅新增索引，不改表结构、不动数据 |

## 6. 待确认项

| 编号 | 事项 | 需要谁 |
|---|---|---|
| D-01 | ADR-0002 作废还是保留为目标架构 | A / B / C |
| D-02 | 迁移 003 是否在验收前合并（影响回滚演示） | 小组决定 |
| D-03 | 保留策略的具体数量（当前建议 3 个发布、5 个备份） | B 自定，可调 |
| D-04 | M1 / M3 是否同意在各自连接初始化处启用 WAL | 各自所有者 |

## 7. 验证方式

- `python -m pytest tests/test_release.py`：发布器故障路径与快照校验
- CI 集成阶段：空库迁移 → 三服务启动 → 真实 HTTP 链路
- 部署后手动确认：`PRAGMA journal_mode` 返回 `wal`；`EXPLAIN QUERY PLAN` 命中新索引

# 迁移 0004 提案（Phase 3B-R1.2 修订版）

状态：**提案，未应用**。`alembic/versions/` 中没有 0004，正式库 `pqp` 仍为 0003。
这里的 SQL 只在 `pqp_test` 上运行过，方式有三种：在一定回滚的事务中执行；用临时 versions 目录做真实的 Alembic 升级和降级；在测试库中提交后由测试夹具重建清除。

| 文件 | 执行者 | 说明 |
|---|---|---|
| `upgrade.sql` / `downgrade.sql` | 迁移（owner `pqp`） | 审查用 SQL，由 `scripts/gen_migration_0004.py` 生成；单元测试保证与生成器输出完全一致 |
| `0004_reviews_rules_admission.py.draft` | 迁移 | Alembic 脚本草稿，**SQL 直接写在文件里**；批准后改名放入 `alembic/versions/` |
| `roles.sql` | DBA（超级用户或 CREATEROLE） | 新建 `pqp_app`（应用运行账号）和 `pqp_reviewer`（复核组角色）；不含密码 |
| `grants.sql` | owner `pqp` | 按 `pqp.storage.privileges` 中的权限矩阵授权；可重复执行（先全部收回再授予） |
| `revoke.sql`（F2-2a 新增） | owner `pqp`；之后由 DBA `DROP ROLE` | `grants.sql` 以及 `roles.sql` 中 CONNECT 授权的**逆操作**：收回两个角色在 7 个业务 schema 上的表、序列、函数和 schema 权限，以及当前库的 CONNECT；可重复执行；角色不存在时报错；不删除任何对象，不修改 PUBLIC，从不使用 `DROP OWNED`。文件末尾的注释给出 `DROP ROLE` 之前的残留检查（`pg_shdepend` 覆盖所有库、`pg_auth_members`）。**提案，未执行** |

`roles.sql` / `grants.sql` / `revoke.sql` 由生成器的 `roles_sql(owner, app, reviewer)` / `grants_sql(...)` / `revoke_sql(...)` 渲染；文件中是正式角色名，测试用同一模板渲染 `zz_` 专用角色名（有测试保证二者只有角色名不同）。

**锁等待上限（F2-1）**：`upgrade.sql` 和 `downgrade.sql` 的第一条语句都是 `SET LOCAL lock_timeout = '10s'`。任一锁等待超过 10 秒，语句失败（55P03），整个迁移事务回滚，不留下任何对象；`SET LOCAL` 随事务结束失效。

## 新增对象（只新增，不修改任何已有对象）

| 对象 | 作用 | 保护 |
|---|---|---|
| `dq.reviews` + `dq.pqp_validate_review()` | 人工复核 | 只能追加；插入时检查证据结构和引用；`CONFIRMED_REAL` 需要 `pqp_reviewer` 成员以本人登录写入 |
| `dq.rule_sets` + `dq.pqp_rule_set_immutable()` | 质量规则版本 | 定义不可改、不可删、不可清空；生命周期单向（见下）；每类最多一个生效版本（部分唯一索引 `uq_rule_sets_one_active`） |
| `dq.admission_manifests` | 策略运行的数据清单 | 只能追加 |
| `dq.maintenance_runs` | 回算/回滚审计记录 | 只能追加；每次回算最多被回滚一次；`rule_version` 外键指向 `dq.rule_sets` |
| `dq.status_snapshot_rows` | 回算事务内的完整快照 | 只能追加；主键唯一；`run_id`、`instrument_id`、`source` 均有外键 |
| `curated.v_bar_admission` | 每根 K 线的准入等级和理由 | 与 Python 准入逻辑做 64 种组合的穷举一致性测试 |

| `md.pqp_require_bars_write_lock()` + `md.bars` 上的语句级触发器 `trg_05_require_write_lock`（R1.2.1） | 数据库层强制写锁 | 本事务未以**排他模式**持有顾问锁 7301000001 时（共享模式、其他键、其他会话持有都不算），对 `md.bars` 的 INSERT / UPDATE / DELETE / TRUNCATE 一律报错（SQLSTATE 55000）。这是本迁移对**已有表**的唯一改动（只加触发器，不改列、约束和数据）。三个 0004 函数都是 SECURITY INVOKER、`SET search_path = pg_catalog, pg_temp`、系统目录全部带 `pg_catalog.` 前缀 |

所有新对象 `REVOKE ALL ... FROM PUBLIC`；约束名与 ORM 命名规则一致（`pk_*`、`fk_<表>_<列>_<被引用表>`、`ck_<表>_<名>`）。五张表都有 ORM 模型（`pqp.storage.models.dq`，标记 `pending_revision = "0004"`）。

## 规则集生命周期（R1.2）

`NULL → 已启用 → 已停用`，只能单向：
- `activated_at` 一旦写入，不能再改，也不能改回空；
- 已停用的版本是终态：不能重新启用，`retired_at` 也不能再改；
- 同一类规则同时最多一个生效版本。

预置状态：`bars-v1` 从未记录启用、迁移时停用（`retired_at = created_at`）；`bars-v2` 迁移时启用（`activated_at = created_at`）。

## 降级保护（R1.2 加强）

下列任一情况成立，降级在**删除任何对象之前**报错退出（`restrict_violation`），整个事务回滚：
1. `dq.reviews`、`dq.admission_manifests`、`dq.maintenance_runs`、`dq.status_snapshot_rows` 有数据；
2. `dq.rule_sets` 不是恰好两行，或 `bars-v1` / `bars-v2` 的生命周期与预置状态不同（包括 owner 停用触发器后做的篡改）；
3. **规则已被使用**：`dq.events.details->>'rule_version'` 或 `dq.quality_scores.components->>'rule_version'` 引用了 `dq.rule_sets` 中的版本。

注意：迁移后只要运行一次采集，事件和评分就会带上 `bars-v2`，此后降级即被拒绝——这是设计目标。**正式库中现有的 dq 事件是否已带 `rule_version` 本阶段未检查（禁止连接 `pqp`）**；若已带，迁移后立即就无法降级。

## 角色与权限

| 角色 | 用途 |
|---|---|
| `pqp`（owner） | 拥有所有对象；执行迁移和经批准的回算/回滚（回滚需要 `ALTER TABLE md.bars`，只有 owner 能做）。**owner 可以停用触发器，这是 PostgreSQL 的固有能力**，所以运行中的应用不得使用 owner 账号 |
| `pqp_app` | 应用运行账号：无 DDL、无 TRUNCATE、不能改删只追加表和审计表、不能写复核/规则集/回算审计 |
| `pqp_reviewer` | 复核组角色（不能登录）；个人复核账号是其成员；唯一能写 `dq.reviews` 的角色 |

完整矩阵见 `docs/audits/phase3b-r1.2/README.md` 第 6 节。

## 批准后的激活步骤

1. 把 `.draft` 复制到 `alembic/versions/0004_reviews_rules_admission.py`（ORM 模型已就绪，`pending_revision` 过滤自动失效，`alembic check` 会开始比较这五张表）。
2. 测试库：`uv run alembic -x db=test upgrade head`，执行全量 `pytest` 和 `uv run alembic -x db=test check`。
3. 正式库：`pg_dump` 备份 → `uv run alembic upgrade head`（使用 `MIGRATION_DATABASE_URL`，即 owner）→ `alembic check`。
4. DBA 执行 `roles.sql`，为 `pqp_app` 和每位复核人设置密码；owner 执行 `grants.sql`。
5. 把应用的 `DATABASE_URL` 切换为 `pqp_app`；`pqp` 只用于迁移和经批准的维护。

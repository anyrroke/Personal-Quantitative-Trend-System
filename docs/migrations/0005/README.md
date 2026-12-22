# 迁移 0005 v2（提案，没有执行）— P2 R3 方案 A

| 项 | 内容 |
|---|---|
| revision / down_revision | `0005` / **`0004`** |
| 状态 | **提案，没有执行。** 没有放入 `alembic/versions/`，正式库和测试库都没有执行，两个库仍然停在 0003 |
| 版本 | **v2**（2026-11-21，按定稿方案第 3 节改写）。v1 原文保存在 `v1/` 目录，没有覆盖 |
| 为什么依赖 0004 | 新表要授权给 `pqp_app`，这个账号由 0004 的 `roles.sql` 创建。0004 现在冻结，所以 0005 必须等 0004 执行之后才能执行 |
| 测试库执行 | **没有执行。** 本阶段的授权不允许执行 0004 或 0005，因此只做静态检查（`tests/unit/p2/test_migration_0005_static.py`），并用内存仓储模拟唯一键的行为（`pqp.market_data.fundamentals.persistence`） |

## 对象（全部只追加）
1. **`fund.xbrl_facts`**：按申报原样保存的 XBRL fact。
   - 每个 `fact_key`（`xbrl-fact-key-v1`，自然键的 SHA-256）对应一行，`fact_key` 唯一；自然键本身也保留唯一约束。
   - **公开时间不放在这张表**：`published_at`、`accepted_at`、`accepted_at_raw` 都移到事件表。
   - 保留 `knowledge_time` 和 `raw_ref_id`。
2. **`fund.filing_publication_events`**：每份申报的每一次公开时间观察记一行，唯一键是 (accession_no, published_at, basis)。
   - basis 只能是 ACCEPTANCE_CONSERVATIVE、FILING_DATE_END_OF_DAY 或 MANUAL_REVIEW。
   - 同时记录 `rule_version`、`reason` 和 `recorded_at`。
   - 有效的公开时间 = 在 known_at 之前记录的事件中最大的 `published_at`。
3. **`fund.fact_conflicts`**：同一个 fact_key 出现不同的值时，记一行冲突，唯一键是 (fact_key, observed_value)，外键指向 `xbrl_facts.fact_key`。
   - numeric 按数值比较，所以 460 和 460.0 不算冲突，和 F-1 的规则一致。
4. **`fund.standardized_facts`**：**只保存直接报告的值**，派生值在查询时计算。
   - `xbrl_fact_id NOT NULL`（外键）；`std_key` 唯一。
   - 唯一键是 (xbrl_fact_id, metric, transform_version, metric_map_version)。
   - `alternates` 是备选候选值的 fact_key 组成的 JSON 数组。
   - 删除了 v1 中的 derivation、taxonomy、tag、accession_no、form、is_amendment、filed_on、published_at、accepted_at，因为它们都能从来源 fact 和事件表得到。
5. **`macro.observation_conflicts`**：FRED 同一序列、同一观测日、同一 vintage 出现了另一个值。唯一键是 (series_pk, observation_date, vintage_date, observed_value)，使用 NULLS NOT DISTINCT。
6. 以上 5 张表都挂上 0001 的 `public.pqp_forbid_modification()`：行级触发器禁止 UPDATE 和 DELETE，语句级触发器禁止 TRUNCATE。
7. `REVOKE ALL ... FROM PUBLIC`。`grants.sql` 只给 `pqp_app` SELECT 和 INSERT 权限。

## 各种写入场景（都没有 UPDATE 或 DELETE）
| 场景 | xbrl_facts | publication_events | fact_conflicts | standardized_facts |
|---|---|---|---|---|
| 完全相同地重新导入 | DO NOTHING | DO NOTHING | — | DO NOTHING |
| 同一 fact、值相同、公开时间不同 | 不插入 | **插入新事件** | — | 不插入 |
| 同一 fact、值不同 | 不插入 | — | **插入冲突** | 不插入 |
| 修订版（新的 accession） | 插入（fact_key 不同） | 插入这份申报自己的事件 | — | 插入 |
| 标准化规则升级 | — | — | — | 插入新版本的行（旧行保留） |

## 回滚
`downgrade.sql` 先检查 5 张表**全部为空**，有任何一张不为空就拒绝回滚。删除时先删子表、再删父表，不使用 CASCADE。

## 有意没有做的（等 0004 和 0005 获批后再做）
- ORM 模型（`info={"pending_revision": "0005"}`）、权限矩阵 `pqp.storage.privileges` 和数据库仓储。**原因：** 权限矩阵会被渲染进冻结的 0004 的 grants.sql，现在加入会改动 0004 的产物。
- 在测试库上演练升级、降级、再升级。

## 执行前需要（都需要单独授权）
1. 0004 获批并执行（先测试库，再正式库），然后执行 roles.sql 和 grants.sql。
2. 把 0005 写成 Alembic revision 放入 `alembic/versions/`，同时加入 ORM 模型、权限矩阵和数据库仓储。
3. 在测试库上演练升级、降级、再升级。
4. 灾难恢复和离线 age 私钥验证完成，这是操作正式库的前置条件。

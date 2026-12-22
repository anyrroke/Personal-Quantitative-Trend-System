# 迁移 0005（提案，没有执行）— P2 SEC EDGAR + FRED

| 项 | 内容 |
|---|---|
| revision / down_revision | `0005` / **`0004`** |
| 状态 | **提案。没有放入 `alembic/versions/`，正式库和测试库都没有执行。** 正式库和测试库仍然停在 0003 |
| 为什么依赖 0004 | 计划中的迁移顺序是 0004 → 0005（见架构文档第 6 节）；新表要给应用账号 `pqp_app` 授权，而这个账号由 0004 的 `roles.sql` 创建。0004 目前冻结，所以 0005 **在 0004 执行之前不能执行**。如果把 down_revision 设为 0003，以后 0004 加入时就会出现两个分支头，这等于擅自改变迁移链，所以不这样做 |
| 测试库执行 | **没有执行**。要执行 0005，必须先执行 0004（哪怕是在会回滚的事务里），这超出本次授权，因此只做静态检查（`tests/unit/p2/test_migration_0005_static.py`） |

## 对象
1. `fund.xbrl_facts`：按申报原样保存的 XBRL fact 版本。唯一键是（cik、taxonomy、tag、unit、accession、period_start、period_end），使用 `NULLS NOT DISTINCT`。保留 form、filed_on、accepted_at（保守解释）和 accepted_at_raw、published_at、knowledge_time、raw_ref_id。
2. `fund.standardized_facts`：标准化后的指标版本，包括直接报告的值和衍生值。字段有 period_kind、财年标签、币种、accession、是否修订、所用 tag 及其备选 tag、derivation（公式 id）、transform_version、metric_map_version、published_at 和 knowledge_time。直接报告的值通过 `xbrl_fact_id` 指回原始 fact。
3. 两张表都是 **append-only**：复用 0001 的 `public.pqp_forbid_modification()`，禁止 UPDATE、DELETE 和 TRUNCATE。修订和重述一律作为新的版本行写入。
4. `REVOKE ALL ... FROM PUBLIC`。授权放在单独的 `grants.sql` 里：`pqp_app` 只有 SELECT 和 INSERT。

## 不改的对象
- `macro.series` 和 `macro.observations` 已经能保存 FRED 的版本：`vintage_date` 对应 realtime_start；realtime_end 等于下一个版本的 realtime_start，在查询时推导；序列的额外元数据放在 `macro.series.attributes`（jsonb）中。**所以 0005 不改 macro。**
- `fund.financial_facts` 保持不变（迁移中没有任何 ALTER）。
- `fund.fundamental_metrics`（供应商的快照指标）还没有建，原因是 FMP 不在本次授权范围内。

## 回滚
`downgrade.sql` 先检查两张表是否为空，不为空就拒绝回滚；回滚时不使用 CASCADE。

## 执行前需要（都需要单独授权）
1. 0004 获批并执行（正式库和测试库），然后执行 roles.sql 和 grants.sql。
2. 把 0005 写成 Alembic revision，放入 `alembic/versions/`，同时加入 ORM 模型和权限矩阵（`pqp.storage.privileges`）。
3. 在测试库上做升级、降级、再升级的演练；之后再决定是否用于正式库。

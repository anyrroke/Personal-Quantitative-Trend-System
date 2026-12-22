"""English fields of the research hint (UI language switch). No network."""

from pqp.intelligence.hint import COMPONENT_EN, COMPONENT_ZH, HINT_EN, HINT_ZH, text_en


def test_every_label_has_english() -> None:
    assert set(HINT_EN) == set(HINT_ZH) and set(COMPONENT_EN) == set(COMPONENT_ZH)


def test_reason_block_and_invalidation_texts() -> None:
    assert text_en("新闻偏多 (原始值 0.88, 置信度 0.80, 来源 news)") == (
        "News bullish (raw 0.88, confidence 0.80, source news)")  # fmt: skip
    assert text_en("估值状态 OVERVALUED: 不给买入档") == "Valuation status OVERVALUED: no buy tier"
    assert text_en("个股风险 R3 高于 R2: 不给买入档") == "Stock risk R3 above R2: no buy tier"
    assert text_en("动量分回到 50 以上") == "Momentum score back above 50"
    assert text_en("没有对应的英文") == "没有对应的英文"  # unknown text is passed through

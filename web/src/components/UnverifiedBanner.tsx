import { tr } from "../i18n";

/** Non-dismissable banner for Phase 6 valuation output (always UNVERIFIED). No close control by design. */
export function UnverifiedBanner() {
  return (
    <div
      className="banner-unverified"
      role="alert"
      data-testid="valuation-unverified-banner"
    >
      <strong>{tr("估值未经验证", "UNVERIFIED VALUATION")}</strong>
      <p>
        {tr(
          "这份估值还在等待独立复核，不能用于决策。数字仅供研究参考，不得据此买入、卖出或决定仓位大小。",
          "This valuation is pending independent review and is disabled for decisions. Figures are shown for research only and must not be used to buy, sell or size a position.",
        )}
      </p>
    </div>
  );
}

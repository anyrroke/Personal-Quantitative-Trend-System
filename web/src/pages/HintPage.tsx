import { HintCard } from "../components/HintCard";
import { SymbolSearch } from "../components/SymbolSearch";
import { href } from "../state/router";
import { tr } from "../i18n";

/** #/hint/<ref>: research hint for any searched stock (seed id or adhoc:TICKER). */
export function HintPage({ instrumentRef }: { instrumentRef: string | null }) {
  const seed = instrumentRef !== null && /^\d+$/.test(instrumentRef);
  return (
    <div className="page">
      <h1>{tr("买卖研究提示", "Buy/sell research hint")}</h1>
      {!instrumentRef && (
        <>
          <p className="muted">
            {tr(
              "搜索任意美股，查看它的研究提示。",
              "Search any US stock to see its research hint.",
            )}
          </p>
          <SymbolSearch />
        </>
      )}
      {instrumentRef && (
        <div className="grid">
          <HintCard instrumentRef={instrumentRef} className="span-2" />
          {seed ? (
            <p>
              <a href={href("research", instrumentRef)}>
                {tr("打开个股研究页", "Open the stock research page")}
              </a>
            </p>
          ) : (
            <p className="small muted">
              {tr(
                '这只股票不在监控列表里：日线按需从 Yahoo 拉取（非官方、延迟），期权、新闻和估值暂未采集，所以提示常常是"数据不足"。',
                'This stock is not on the watch list: daily prices are fetched from Yahoo on demand (unofficial, delayed), and options, news and valuation are not collected yet, so the hint is often "not enough data".',
              )}
            </p>
          )}
        </div>
      )}
    </div>
  );
}

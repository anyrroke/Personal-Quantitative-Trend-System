import { useEffect, useRef, useState } from "react";
import { hintsApi, type SearchHit } from "../api/hints";
import { codesApi, type CodeHit } from "../api/instrumentCodes";
import { navigate } from "../state/router";
import { tr, useLang } from "../i18n";

const DEBOUNCE_MS = 250;

/** One row of the list: an SEC / watch-list hit, or a code hit (option, future, index, ETF...). */
interface Row {
  key: string;
  ticker: string;
  name: string | null;
  tag: string | null;
  inWatchlist: boolean;
  page: "stock" | "instrument";
  ref: string;
  unverified: boolean;
  source: string | null;
}

/** Derivative / index codes first, then the SEC hits (labelled with the vendor type when the
 * code search knows it), then code-only stocks and ETFs the SEC map lacks. */
export function mergeHits(sec: SearchHit[], codes: CodeHit[]): Row[] {
  const byRef = new Map(codes.map((c) => [c.instrument_ref.toUpperCase(), c]));
  const derivatives = codes.filter((c) => c.page === "instrument");
  const fromSec: Row[] = sec.map((h) => {
    const code =
      byRef.get(h.instrument_ref.toUpperCase()) ??
      byRef.get(`ADHOC:${h.ticker}`);
    return {
      key: `s:${h.instrument_ref}`,
      ticker: h.ticker,
      name: h.name,
      tag: code?.kind_label ?? null,
      inWatchlist: h.in_watchlist,
      page: "stock",
      ref: h.instrument_ref,
      unverified: false,
      source: null,
    };
  });
  const secTickers = new Set(sec.map((h) => h.ticker.toUpperCase()));
  const extra = codes.filter(
    (c) =>
      c.page === "stock" &&
      !secTickers.has(c.instrument_ref.replace(/^adhoc:/i, "").toUpperCase()),
  );
  const toRow = (c: CodeHit): Row => ({
    key: `c:${c.instrument_ref}`,
    ticker: c.ticker,
    name: c.name,
    tag: c.kind_label,
    inWatchlist: false,
    page: c.page,
    ref: c.instrument_ref,
    unverified: !c.verified,
    source: c.source ?? null,
  });
  return [...derivatives.map(toRow), ...fromSec, ...extra.map(toRow)];
}

/** Top-bar search: any US stock by ticker or company name -> its research-hint page
 * (`target` = the page to open with the hit's instrument_ref; the top bar uses "stock"). */
export function SymbolSearch({ target = "hint" }: { target?: string } = {}) {
  useLang();
  const [q, setQ] = useState("");
  const [hits, setHits] = useState<SearchHit[]>([]);
  const [codeHits, setCodeHits] = useState<CodeHit[]>([]);
  const [flags, setFlags] = useState<string[]>([]);
  const [open, setOpen] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const boxRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const query = q.trim();
    if (!query) {
      setHits([]);
      setCodeHits([]);
      setFlags([]);
      setError(null);
      return undefined;
    }
    const controller = new AbortController();
    const timer = window.setTimeout(() => {
      hintsApi
        .search(query, { signal: controller.signal })
        .then((env) => {
          setHits(env.data?.results ?? []);
          setFlags(env.meta.flags);
          setError(null);
          setOpen(true);
        })
        .catch((err: unknown) => {
          if (controller.signal.aborted) return;
          setError(
            err instanceof Error
              ? err.message
              : tr("搜索失败", "Search failed"),
          );
          setOpen(true);
        });
      // by code (options, futures, indices, ETFs the SEC map lacks): slower, merged when it lands
      codesApi
        .search(query, { signal: controller.signal })
        .then((env) => {
          setCodeHits(env.data?.results ?? []);
          setOpen(true);
        })
        .catch(() => {
          if (!controller.signal.aborted) setCodeHits([]);
        });
    }, DEBOUNCE_MS);
    return () => {
      controller.abort();
      window.clearTimeout(timer);
    };
  }, [q]);

  useEffect(() => {
    const onClick = (e: MouseEvent): void => {
      if (boxRef.current && !boxRef.current.contains(e.target as Node))
        setOpen(false);
    };
    document.addEventListener("mousedown", onClick);
    return () => document.removeEventListener("mousedown", onClick);
  }, []);

  const rows = mergeHits(hits, codeHits);

  function choose(row: Row): void {
    setOpen(false);
    setQ("");
    // a watch-list id travels with its ticker ("2~NVDA") so the stock page never depends on the id lookup
    const ref =
      row.page === "stock" && /^\d+$/.test(row.ref)
        ? `${row.ref}~${row.ticker}`
        : row.ref;
    navigate(row.page === "instrument" ? "instrument" : target, ref);
  }

  const mapMissing =
    flags.includes("SEC_TICKER_MAP_UNAVAILABLE") ||
    flags.includes("SYMBOL_SEARCH_NOT_CONFIGURED");

  return (
    <div className="symbol-search" ref={boxRef}>
      <input
        type="search"
        aria-label={tr("搜索股票", "Search stocks")}
        placeholder={tr(
          "搜索股票/ETF/期权/期货/指数代码或公司名",
          "Search stock/ETF/option/future/index code or company name",
        )}
        value={q}
        onChange={(e) => setQ(e.target.value)}
        onFocus={() => q.trim() && setOpen(true)}
        onKeyDown={(e) => {
          if (e.key === "Escape") setOpen(false);
          if (e.key === "Enter" && rows[0]) choose(rows[0]);
        }}
      />
      {open && (
        <div
          className="symbol-search-results"
          role="listbox"
          aria-label={tr("搜索结果", "Search results")}
        >
          {error && <p className="small state-error">{error}</p>}
          {mapMissing && (
            <p className="small muted">
              {tr(
                "SEC 代码表不可用，只搜索了监控列表。",
                "The SEC ticker list is unavailable; only the watch list was searched.",
              )}
            </p>
          )}
          {!error && rows.length === 0 && (
            <p className="small muted">
              {tr("没有匹配的股票", "No matching stocks")}
            </p>
          )}
          {rows.map((h) => (
            <button
              key={h.key}
              type="button"
              role="option"
              aria-selected={false}
              className="symbol-search-hit"
              onClick={() => choose(h)}
            >
              <strong>{h.ticker}</strong>
              <span className="muted">{h.name ?? ""}</span>
              {h.tag && (
                <span className="tag kind">
                  {h.tag}
                  {h.unverified ? "?" : ""}
                </span>
              )}
              {h.inWatchlist && (
                <span className="tag">{tr("监控列表", "Watch list")}</span>
              )}
              {h.source === "ibkr" && (
                <span className="tag">{tr("盈透", "IBKR")}</span>
              )}
            </button>
          ))}
        </div>
      )}
    </div>
  );
}

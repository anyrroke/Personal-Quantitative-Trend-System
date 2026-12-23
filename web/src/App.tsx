import { useEffect, useMemo, useState } from "react";
import { api } from "./api/endpoints";
import type { User } from "./api/types";
import { WsClient } from "./api/ws";
import { ConnectionIndicator } from "./components/Connection";
import { SymbolSearch } from "./components/SymbolSearch";
import { BacktestPage } from "./pages/BacktestPage";
import { HintPage } from "./pages/HintPage";
import { FactorRiskPage } from "./pages/FactorRiskPage";
import { MarketSentimentPage } from "./pages/MarketSentimentPage";
import { IntelligencePage } from "./pages/IntelligencePage";
import { LoginPage } from "./pages/LoginPage";
import { IngestionMonitorPage } from "./pages/IngestionMonitorPage";
import {
  DataQualityPage,
  FilingsPage,
  FinancialsPage,
  LiveMarketPage,
  MacroPage,
  NewsPage,
  OptionsPage,
  PredictionMarketsPage,
} from "./pages/LiveDataPages";
import { MarketOverviewPage } from "./pages/MarketOverviewPage";
import { OptionsIntelPage } from "./pages/OptionsIntelPage";
import { CtaPage } from "./pages/CtaPage";
import { PortfolioRiskPage } from "./pages/PortfolioRiskPage";
import { StrategyCoordinationPage } from "./pages/StrategyCoordinationPage";
import { PortfolioPage } from "./pages/PortfolioPage";
import { StockResearchPage } from "./pages/StockResearchPage";
import { StockPage } from "./pages/StockPage";
import { InstrumentPage } from "./pages/InstrumentPage";
import { TechnicalPage } from "./pages/TechnicalPage";
import { ProviderMonitorPage } from "./pages/ProviderMonitorPage";
import { PreNewsPage } from "./pages/PreNewsPage";
import { ValuationPage } from "./pages/ValuationPage";
import { WatchlistPage } from "./pages/WatchlistPage";
import { href, navigate, useRoute, type Route } from "./state/router";
import { WsProvider } from "./state/ws";
import { LangToggle, tr, useLang } from "./i18n";

export const NAV: {
  page: string;
  label: string;
  short: string;
  labelZh: string;
  shortZh: string;
}[] = [
  {
    page: "market",
    label: "Market Overview",
    short: "Market",
    labelZh: "市场总览",
    shortZh: "市场",
  },
  {
    page: "watchlist",
    label: "Watchlist",
    short: "Watch",
    labelZh: "监控列表",
    shortZh: "监控",
  },
  {
    page: "research",
    label: "Stock Research",
    short: "Research",
    labelZh: "个股研究",
    shortZh: "研究",
  },
  {
    page: "hint",
    label: "Buy / Sell Hint",
    short: "Hint",
    labelZh: "买卖提示",
    shortZh: "提示",
  },
  {
    page: "technical",
    label: "Technical Research",
    short: "Tech",
    labelZh: "技术分析",
    shortZh: "技术",
  },
  {
    page: "valuation",
    label: "Valuation",
    short: "Value",
    labelZh: "估值",
    shortZh: "估值",
  },
  {
    page: "backtest",
    label: "Backtesting",
    short: "Backtest",
    labelZh: "回测",
    shortZh: "回测",
  },
  {
    page: "cta",
    label: "CTA Trend",
    short: "CTA",
    labelZh: "CTA 趋势",
    shortZh: "CTA",
  },
  {
    page: "portfolio",
    label: "Portfolio & Risk",
    short: "Risk",
    labelZh: "组合与风险",
    shortZh: "风险",
  },
  {
    page: "factor-risk",
    label: "Factor Risk",
    short: "Factor",
    labelZh: "因子风险",
    shortZh: "因子",
  },
  {
    page: "portfolio-risk",
    label: "Portfolio Risk Engine",
    short: "PRisk",
    labelZh: "组合风险引擎",
    shortZh: "组合风险",
  },
  {
    page: "coordination",
    label: "Strategy Coordination",
    short: "Coord",
    labelZh: "策略协同",
    shortZh: "协同",
  },
  {
    page: "market-sentiment",
    label: "Market Sentiment",
    short: "Mood",
    labelZh: "市场情绪",
    shortZh: "情绪",
  },
  {
    page: "intelligence",
    label: "Intelligence Center",
    short: "Intel",
    labelZh: "情报中心",
    shortZh: "情报",
  },
  {
    page: "live",
    label: "Live Market",
    short: "Live",
    labelZh: "实时行情",
    shortZh: "实时",
  },
  {
    page: "news",
    label: "News",
    short: "News",
    labelZh: "新闻",
    shortZh: "新闻",
  },
  {
    page: "options",
    label: "Options",
    short: "Opts",
    labelZh: "期权",
    shortZh: "期权",
  },
  {
    page: "options-intel",
    label: "Options Intelligence",
    short: "OptIQ",
    labelZh: "期权情报",
    shortZh: "期权情报",
  },
  {
    page: "prediction",
    label: "Prediction Markets",
    short: "Kalshi",
    labelZh: "预测市场",
    shortZh: "预测",
  },
  {
    page: "financials",
    label: "Company Financials",
    short: "Fin",
    labelZh: "公司财报",
    shortZh: "财报",
  },
  {
    page: "filings",
    label: "SEC Filings",
    short: "SEC",
    labelZh: "SEC 文件",
    shortZh: "SEC",
  },
  {
    page: "macro",
    label: "Macro",
    short: "Macro",
    labelZh: "宏观",
    shortZh: "宏观",
  },
  {
    page: "monitoring",
    label: "Data Ingestion",
    short: "Feeds",
    labelZh: "数据采集",
    shortZh: "采集",
  },
  {
    page: "providers",
    label: "Provider Monitor",
    short: "Prov",
    labelZh: "数据源监控",
    shortZh: "数据源",
  },
  {
    page: "prenews",
    label: "Pre-News Monitor",
    short: "PreN",
    labelZh: "新闻前异动",
    shortZh: "异动",
  },
  {
    page: "quality",
    label: "Data Quality",
    short: "DQ",
    labelZh: "数据质量",
    shortZh: "质量",
  },
  {
    page: "stock",
    label: "Stock One-Page",
    short: "Stock",
    labelZh: "个股一页通",
    shortZh: "个股",
  },
];

export function PageFor({ route }: { route: Route }) {
  switch (route.page) {
    case "watchlist":
      return <WatchlistPage id={route.param} />;
    case "research":
      return <StockResearchPage id={route.param} />;
    case "hint":
      return <HintPage instrumentRef={route.param} />;
    case "stock":
      return <StockPage instrumentRef={route.param} />;
    case "instrument":
      return <InstrumentPage instrumentRef={route.param} />;
    case "prenews":
      return <PreNewsPage />;
    case "providers":
      return <ProviderMonitorPage />;
    case "technical":
      return <TechnicalPage id={route.param} />;
    case "valuation":
      return <ValuationPage id={route.param} />;
    case "backtest":
      return <BacktestPage runId={route.param} />;
    case "portfolio":
      return <PortfolioPage />;
    case "factor-risk":
      return <FactorRiskPage />;
    case "portfolio-risk":
      return <PortfolioRiskPage id={route.param} />;
    case "coordination":
      return <StrategyCoordinationPage param={route.param} />;
    case "market-sentiment":
      return <MarketSentimentPage />;
    case "intelligence":
      return <IntelligencePage id={route.param} />;
    case "monitoring":
      return <IngestionMonitorPage />;
    case "live":
      return <LiveMarketPage />;
    case "news":
      return <NewsPage />;
    case "options":
      return <OptionsPage />;
    case "options-intel":
      return <OptionsIntelPage />;
    case "cta":
      return <CtaPage />;
    case "prediction":
      return <PredictionMarketsPage />;
    case "financials":
      return <FinancialsPage />;
    case "filings":
      return <FilingsPage />;
    case "macro":
      return <MacroPage />;
    case "quality":
      return <DataQualityPage />;
    case "market":
      return <MarketOverviewPage />;
    default:
      return (
        <div className="page">
          <h1>{tr("页面不存在", "Not found")}</h1>
          <a href={href("market")}>
            {tr("返回市场总览", "Go to Market Overview")}
          </a>
        </div>
      );
  }
}

const defaultWsFactory = (): WsClient => new WsClient();

export function App({
  wsFactory = defaultWsFactory,
}: {
  wsFactory?: () => WsClient | null;
}) {
  const route = useRoute();
  const lang = useLang();
  const [user, setUser] = useState<User | null>(null);

  useEffect(() => {
    if (route.page === "login" || user) return;
    const controller = new AbortController();
    api
      .me({ signal: controller.signal })
      .then((env) => setUser(env.data?.user ?? null))
      .catch(() => undefined); // 401 → refresh → redirect is handled by the API client
    return () => controller.abort();
  }, [route.page, user]);

  const ws = useMemo(() => (user ? wsFactory() : null), [user, wsFactory]);
  useEffect(() => {
    if (!ws) return undefined;
    ws.connect();
    return () => ws.close();
  }, [ws]);

  if (route.page === "login") {
    return (
      <LoginPage
        onLoggedIn={(u) => {
          setUser(u);
          navigate("market");
        }}
      />
    );
  }

  async function logout(): Promise<void> {
    try {
      await api.logout();
    } finally {
      setUser(null);
      navigate("login");
    }
  }

  return (
    <WsProvider client={ws}>
      <div className="shell">
        <header className="topbar">
          <span className="brand">PQP Research</span>
          <span className="readonly-tag">
            {tr("仅研究 · 不交易", "Research only · no trading")}
          </span>
          <ConnectionIndicator />
          <SymbolSearch target="stock" />
          <span className="spacer" />
          {user && <span className="user">{user.username}</span>}
          <LangToggle />
          <button
            type="button"
            className="secondary"
            onClick={() => void logout()}
          >
            {tr("退出登录", "Sign out")}
          </button>
        </header>
        <nav className="nav" aria-label={tr("主导航", "Main")}>
          {NAV.map((n) => (
            <a
              key={n.page}
              href={href(n.page)}
              aria-current={route.page === n.page ? "page" : undefined}
            >
              <span className="nav-long">
                {lang === "zh" ? n.labelZh : n.label}
              </span>
              <span className="nav-short">
                {lang === "zh" ? n.shortZh : n.short}
              </span>
            </a>
          ))}
        </nav>
        <main className="content" key={lang}>
          <PageFor route={route} />
        </main>
      </div>
    </WsProvider>
  );
}

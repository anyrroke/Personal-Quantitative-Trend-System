/** UI language (zh / en). One global store so plain helpers (flags, formatters) translate too:
 * `tr("中文", "English")` returns the text for the current language; components that render
 * text call `useLang()` (or sit under the App shell, which re-renders on a switch). The choice
 * is kept in localStorage ("pqp.lang"); default Chinese. Data values, tickers, codes and
 * numbers are never translated. */
import { useSyncExternalStore } from "react";

export type Lang = "zh" | "en";
const KEY = "pqp.lang";
const listeners = new Set<() => void>();

function initial(): Lang {
  try {
    const v = globalThis.localStorage?.getItem(KEY);
    return v === "en" ? "en" : "zh";
  } catch {
    return "zh";
  }
}

let current: Lang = initial();

export function getLang(): Lang {
  return current;
}

export function setLang(lang: Lang): void {
  if (lang === current) return;
  current = lang;
  try {
    globalThis.localStorage?.setItem(KEY, lang);
  } catch {
    /* private mode: the choice lasts this tab only */
  }
  if (typeof document !== "undefined")
    document.documentElement.lang = lang === "zh" ? "zh-CN" : "en";
  listeners.forEach((f) => f());
}

function subscribe(f: () => void): () => void {
  listeners.add(f);
  return () => listeners.delete(f);
}

/** The current language; re-renders the component on a switch. */
export function useLang(): Lang {
  return useSyncExternalStore(subscribe, getLang, getLang);
}

/** Text for the current language. */
export function tr(zh: string, en: string): string {
  return current === "en" ? en : zh;
}

/** Pick any value by language (e.g. a label table). */
export function pick<T>(zh: T, en: T): T {
  return current === "en" ? en : zh;
}

export function LangToggle() {
  const lang = useLang();
  return (
    <button
      type="button"
      className="secondary lang-toggle"
      data-testid="lang-toggle"
      aria-label={lang === "zh" ? "Switch to English" : "切换到中文"}
      onClick={() => setLang(lang === "zh" ? "en" : "zh")}
    >
      {lang === "zh" ? "EN" : "中文"}
    </button>
  );
}

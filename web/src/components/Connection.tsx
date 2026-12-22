import type { ConnectionState } from "../api/ws";
import { useWsStatus } from "../state/ws";
import { tr, useLang } from "../i18n";

function label(state: ConnectionState): string {
  const table: Record<ConnectionState, [string, string]> = {
    idle: ["实时：空闲", "Live: idle"],
    connecting: ["实时：连接中", "Live: connecting"],
    open: ["实时：已连接", "Live: connected"],
    reconnecting: ["实时：重新连接中", "Live: reconnecting"],
    unauthorized: ["实时：已退出登录", "Live: signed out"],
    closed: ["实时：已关闭", "Live: off"],
  };
  const [zh, en] = table[state];
  return tr(zh, en);
}

export function ConnectionIndicator() {
  useLang();
  const status = useWsStatus();
  if (!status) return null;
  const tone =
    status.state === "open"
      ? "good"
      : status.state === "unauthorized"
        ? "bad"
        : "warn";
  return (
    <span
      className={`conn tone-${tone}`}
      data-testid="ws-state"
      data-state={status.state}
      title={status.lastError ?? ""}
    >
      <span className="dot" aria-hidden="true" />
      {label(status.state)}
      {status.state === "reconnecting" && status.attempt > 0
        ? ` (#${status.attempt})`
        : ""}
      <span className="latency" data-testid="ws-latency">
        {tr(" · 延迟 ", " · latency ")}
        {status.latencyMs === null ? "—" : `${Math.round(status.latencyMs)} ms`}
      </span>
    </span>
  );
}

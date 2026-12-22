import type { ReactNode } from "react";
import type { ApiError } from "../api/client";
import { FLAG_NO_DATA_SOURCE, type Envelope, type Meta } from "../api/types";
import type { Resource } from "../state/useResource";
import { tr } from "../i18n";
import { MetaBar } from "./MetaBar";

export function Loading({ label }: { label?: string }) {
  return (
    <div className="state state-loading" role="status" aria-live="polite">
      {label ?? tr("加载中…", "Loading…")}
    </div>
  );
}

export function ErrorView({
  error,
  onRetry,
}: {
  error: ApiError;
  onRetry?: () => void;
}) {
  return (
    <div className="state state-error" role="alert">
      <strong>
        {tr("请求失败", "Request failed")} ({error.code})
      </strong>
      <p>{error.message}</p>
      {error.requestId && (
        <p className="small">
          {tr("请求编号", "Request ID")}: {error.requestId}
        </p>
      )}
      {onRetry && (
        <button type="button" onClick={onRetry}>
          {tr("重试", "Retry")}
        </button>
      )}
    </div>
  );
}

export function EmptyState({ meta, what }: { meta?: Meta; what?: string }) {
  const w = what ?? tr("数据", "data");
  if (meta?.flags.includes(FLAG_NO_DATA_SOURCE)) {
    return (
      <div className="state state-empty" data-testid="no-data-source">
        <strong>{tr("未配置数据源", "No data source configured")}</strong>
        <p>
          {tr(
            `服务器没有接入已授权的数据源，所以没有${w}可显示。这不是数值为零，而是还没有测量。`,
            `The server has no authorised data source wired in, so there is no ${w} to show. This is not a zero value — nothing has been measured.`,
          )}
        </p>
      </div>
    );
  }
  if (meta?.status === "INSUFFICIENT_DATA") {
    return (
      <div className="state state-empty" data-testid="insufficient-data">
        <strong>{tr("数据不足", "Insufficient data")}</strong>
        <p>
          {tr(
            `服务器的数据不足以生成${w}。宁可不显示，也不给猜测的数值。`,
            `The server did not have enough data to produce ${w}. Nothing is shown rather than a guessed value.`,
          )}
        </p>
      </div>
    );
  }
  return (
    <div className="state state-empty" data-testid="empty">
      <strong>{tr(`没有${w}`, `No ${w}`)}</strong>
    </div>
  );
}

/** Notices for degraded-but-present data (stale / partial / unverified / not comparable / invalid input). */
export function QualityNotices({ meta }: { meta: Meta }) {
  return (
    <>
      {meta.status === "STALE" && (
        <div className="notice notice-warn" data-testid="stale-notice">
          {tr(
            "数据过期：数值比预期旧（以上方数据时间为准），不要当作最新数据。",
            "Stale data: values are older than expected (as of the time shown above). Do not treat them as current.",
          )}
        </div>
      )}
      {meta.status === "PARTIAL" && (
        <div className="notice notice-warn">
          {tr(
            "部分数据：有些输入缺失，见上方标记。",
            "Partial data: some inputs were missing; see flags.",
          )}
        </div>
      )}
      {meta.status === "NOT_COMPARABLE" && (
        <div className="notice notice-warn">
          {tr(
            "不可比：各输入的口径不一致。",
            "Not comparable: inputs do not share a common basis.",
          )}
        </div>
      )}
      {meta.status === "INVALID_INPUT" && (
        <div className="notice notice-bad">
          {tr(
            "输入无效：服务器拒绝了部分请求，见错误信息。",
            "Invalid input: the server rejected part of the request; see errors.",
          )}
        </div>
      )}
      {meta.trust === "UNVERIFIED" && (
        <div className="notice notice-bad" data-testid="unverified-notice">
          {tr(
            "未复核：至少有一项输入未经独立复核，不要据此做交易决定。",
            "Unverified: at least one input has not been independently verified. Do not use for decisions.",
          )}
        </div>
      )}
    </>
  );
}

function isEmptyData(data: unknown): boolean {
  return (
    data === null ||
    data === undefined ||
    (Array.isArray(data) && data.length === 0)
  );
}

/**
 * Standard rendering of a Resource: loading → error → MetaBar + (empty | notices + children).
 */
export function ResourceView<T>({
  resource,
  what,
  onRetry,
  children,
  idle,
}: {
  resource: Resource<T>;
  what: string;
  onRetry?: () => void;
  children: (data: T, envelope: Envelope<T>) => ReactNode;
  idle?: ReactNode;
}) {
  switch (resource.kind) {
    case "idle":
      return <>{idle ?? null}</>;
    case "loading":
      return <Loading label={tr(`正在加载${what}…`, `Loading ${what}…`)} />;
    case "error":
      return (
        <ErrorView error={resource.error} {...(onRetry ? { onRetry } : {})} />
      );
    case "ok": {
      const { envelope } = resource;
      const data = envelope.data;
      return (
        <div className="resource">
          <MetaBar meta={envelope.meta} />
          {data === null || isEmptyData(data) ? (
            <EmptyState meta={envelope.meta} what={what} />
          ) : (
            <>
              <QualityNotices meta={envelope.meta} />
              {children(data, envelope)}
            </>
          )}
        </div>
      );
    }
  }
}

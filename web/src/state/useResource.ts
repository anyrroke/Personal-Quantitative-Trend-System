import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError } from "../api/client";
import type { Envelope } from "../api/types";

export type Resource<T> =
  | { kind: "idle" }
  | { kind: "loading" }
  | { kind: "ok"; envelope: Envelope<T> }
  | { kind: "error"; error: ApiError };

export function toApiError(err: unknown): ApiError {
  if (err instanceof ApiError) return err;
  return new ApiError("INTERNAL_ERROR", err instanceof Error ? err.message : "Unexpected error", null, null);
}

/** Loads an envelope when `deps` change; `enabled=false` keeps it idle. */
export function useResource<T>(
  fetcher: (signal: AbortSignal) => Promise<Envelope<T>>,
  deps: readonly unknown[],
  enabled = true,
): [Resource<T>, () => void] {
  const [state, setState] = useState<Resource<T>>(enabled ? { kind: "loading" } : { kind: "idle" });
  const [tick, setTick] = useState(0);
  const fetcherRef = useRef(fetcher);
  fetcherRef.current = fetcher;
  const depsKey = JSON.stringify(deps);
  const lastDeps = useRef(depsKey);

  useEffect(() => {
    if (!enabled) {
      setState({ kind: "idle" });
      return;
    }
    const controller = new AbortController();
    let live = true;
    // a periodic refresh (same parameters) keeps showing the current data until the new answer
    // arrives; new parameters or a retry after an error show "loading" as before
    const sameDeps = lastDeps.current === depsKey;
    lastDeps.current = depsKey;
    setState((prev) => (sameDeps && prev.kind === "ok" ? prev : { kind: "loading" }));
    fetcherRef
      .current(controller.signal)
      .then((envelope) => {
        if (live) setState({ kind: "ok", envelope });
      })
      .catch((err: unknown) => {
        if (live) setState({ kind: "error", error: toApiError(err) });
      });
    return () => {
      live = false;
      controller.abort();
    };
  }, [...deps, enabled, tick]);

  const reload = useCallback(() => setTick((t) => t + 1), []);
  return [state, reload];
}

/** For user-triggered POSTs: returns the resource and a `run` function. */
export function useMutation<A, T>(
  fn: (arg: A) => Promise<Envelope<T>>,
): [Resource<T>, (arg: A) => Promise<Envelope<T> | null>] {
  const [state, setState] = useState<Resource<T>>({ kind: "idle" });
  const run = useCallback(
    async (arg: A) => {
      setState({ kind: "loading" });
      try {
        const envelope = await fn(arg);
        setState({ kind: "ok", envelope });
        return envelope;
      } catch (err) {
        setState({ kind: "error", error: toApiError(err) });
        return null;
      }
    },
    [fn],
  );
  return [state, run];
}

/** Re-fetch every `ms` milliseconds while mounted (live data pages; never faster than 5 s). */
export function useAutoRefresh(reload: () => void, ms: number): void {
  useEffect(() => {
    const id = window.setInterval(reload, Math.max(ms, 5000));
    return () => window.clearInterval(id);
  }, [reload, ms]);
}

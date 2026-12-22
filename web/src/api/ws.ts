// WebSocket client for `/api/v1/ws` (API contract v1, section 4).
// Auth is the HttpOnly `pqp_access` cookie sent by the browser on the upgrade request.
// Reconnects with exponential back-off 1 s → 30 s and re-subscribes every topic.

export type ConnectionState = "idle" | "connecting" | "open" | "reconnecting" | "unauthorized" | "closed";

export interface WsEvent {
  type: "event";
  topic: string;
  data: unknown;
  ts: string;
}

export type ServerMessage =
  | WsEvent
  | { type: "heartbeat"; ts: string }
  | { type: "subscribed"; topics: string[] }
  | { type: "error"; code: string; message: string }
  | { type: "pong" };

export interface WsStatus {
  state: ConnectionState;
  attempt: number;
  /** ms epoch of the last message of any kind received. */
  lastMessageAt: number | null;
  /** ms epoch of the last heartbeat received. */
  lastHeartbeatAt: number | null;
  /** Receive time minus server `ts` of the latest event/heartbeat, ms. */
  latencyMs: number | null;
  lastError: string | null;
}

export const WS_PATH = "/api/v1/ws";
export const BACKOFF_INITIAL_MS = 1_000;
export const BACKOFF_MAX_MS = 30_000;
export const HEARTBEAT_INTERVAL_MS = 15_000;
/** No message for this long → the socket is treated as dead and re-opened. */
export const HEARTBEAT_TIMEOUT_MS = HEARTBEAT_INTERVAL_MS * 3;
export const CLOSE_UNAUTHORIZED = 4401;

export function backoffDelay(attempt: number): number {
  return Math.min(BACKOFF_MAX_MS, BACKOFF_INITIAL_MS * 2 ** Math.max(0, attempt));
}

export function defaultWsUrl(): string {
  const loc = window.location;
  const scheme = loc.protocol === "https:" ? "wss:" : "ws:";
  return `${scheme}//${loc.host}${WS_PATH}`;
}

type SocketCtor = new (url: string) => WebSocket;

export interface WsClientOptions {
  url?: string;
  WebSocketImpl?: SocketCtor;
  now?: () => number;
}

type EventHandler = (ev: WsEvent) => void;
type StatusHandler = (s: WsStatus) => void;

export class WsClient {
  private readonly url: string;
  private readonly Impl: SocketCtor;
  private readonly now: () => number;
  private socket: WebSocket | null = null;
  private readonly topics = new Map<string, number>(); // topic → ref count
  private readonly eventHandlers = new Map<string, Set<EventHandler>>();
  private readonly statusHandlers = new Set<StatusHandler>();
  private reconnectTimer: ReturnType<typeof setTimeout> | null = null;
  private watchdogTimer: ReturnType<typeof setInterval> | null = null;
  private stopped = true;
  private status: WsStatus = {
    state: "idle",
    attempt: 0,
    lastMessageAt: null,
    lastHeartbeatAt: null,
    latencyMs: null,
    lastError: null,
  };
  /** Delays used for scheduled reconnects (exposed for diagnostics/tests). */
  readonly reconnectDelays: number[] = [];

  constructor(opts: WsClientOptions = {}) {
    this.url = opts.url ?? defaultWsUrl();
    this.Impl = opts.WebSocketImpl ?? WebSocket;
    this.now = opts.now ?? Date.now;
  }

  getStatus(): WsStatus {
    return this.status;
  }

  onStatus(h: StatusHandler): () => void {
    this.statusHandlers.add(h);
    h(this.status);
    return () => this.statusHandlers.delete(h);
  }

  /** Subscribes to a topic; returns an unsubscribe function. */
  subscribe(topic: string, handler: EventHandler): () => void {
    let set = this.eventHandlers.get(topic);
    if (!set) {
      set = new Set();
      this.eventHandlers.set(topic, set);
    }
    set.add(handler);
    const count = this.topics.get(topic) ?? 0;
    this.topics.set(topic, count + 1);
    if (count === 0) this.send({ op: "subscribe", topics: [topic] });
    return () => {
      set.delete(handler);
      const c = (this.topics.get(topic) ?? 1) - 1;
      if (c <= 0) {
        this.topics.delete(topic);
        this.eventHandlers.delete(topic);
        this.send({ op: "unsubscribe", topics: [topic] });
      } else {
        this.topics.set(topic, c);
      }
    };
  }

  subscribedTopics(): string[] {
    return [...this.topics.keys()];
  }

  ping(): void {
    this.send({ op: "ping" });
  }

  connect(): void {
    this.stopped = false;
    if (this.socket) return;
    this.open(this.status.attempt === 0 ? "connecting" : "reconnecting");
  }

  close(): void {
    this.stopped = true;
    this.clearTimers();
    const s = this.socket;
    this.socket = null;
    if (s) {
      s.onclose = null;
      s.onmessage = null;
      s.onopen = null;
      s.onerror = null;
      s.close(1000, "client closed");
    }
    this.setStatus({ state: "closed" });
  }

  private open(state: ConnectionState): void {
    this.setStatus({ state });
    let s: WebSocket;
    try {
      s = new this.Impl(this.url);
    } catch (err) {
      this.setStatus({ lastError: err instanceof Error ? err.message : "WebSocket error" });
      this.scheduleReconnect();
      return;
    }
    this.socket = s;
    s.onopen = () => {
      this.setStatus({ state: "open", attempt: 0, lastError: null, lastMessageAt: this.now() });
      const topics = this.subscribedTopics();
      if (topics.length > 0) this.send({ op: "subscribe", topics });
      this.startWatchdog();
    };
    s.onmessage = (ev: MessageEvent) => this.handleMessage(ev.data);
    s.onerror = () => {
      this.setStatus({ lastError: "WebSocket error" });
    };
    s.onclose = (ev: CloseEvent) => {
      this.socket = null;
      this.stopWatchdog();
      if (this.stopped) return;
      if (ev.code === CLOSE_UNAUTHORIZED) {
        this.setStatus({ state: "unauthorized", lastError: "Session expired — please sign in again" });
        return;
      }
      this.scheduleReconnect();
    };
  }

  private scheduleReconnect(): void {
    if (this.stopped) return;
    const attempt = this.status.attempt;
    const delay = backoffDelay(attempt);
    this.reconnectDelays.push(delay);
    this.setStatus({ state: "reconnecting", attempt: attempt + 1 });
    this.reconnectTimer = setTimeout(() => {
      this.reconnectTimer = null;
      if (!this.stopped) this.open("reconnecting");
    }, delay);
  }

  private startWatchdog(): void {
    this.stopWatchdog();
    this.watchdogTimer = setInterval(() => {
      const last = this.status.lastMessageAt;
      if (last !== null && this.now() - last > HEARTBEAT_TIMEOUT_MS && this.socket) {
        this.setStatus({ lastError: "Heartbeat missed" });
        this.socket.close(4000, "heartbeat timeout");
      }
    }, HEARTBEAT_INTERVAL_MS);
  }

  private stopWatchdog(): void {
    if (this.watchdogTimer !== null) clearInterval(this.watchdogTimer);
    this.watchdogTimer = null;
  }

  private clearTimers(): void {
    if (this.reconnectTimer !== null) clearTimeout(this.reconnectTimer);
    this.reconnectTimer = null;
    this.stopWatchdog();
  }

  private latencyFrom(ts: unknown): number | null {
    if (typeof ts !== "string") return this.status.latencyMs;
    const t = Date.parse(ts);
    return Number.isNaN(t) ? this.status.latencyMs : Math.max(0, this.now() - t);
  }

  private handleMessage(raw: unknown): void {
    if (typeof raw !== "string") return;
    let msg: ServerMessage;
    try {
      msg = JSON.parse(raw) as ServerMessage;
    } catch {
      return;
    }
    const now = this.now();
    switch (msg.type) {
      case "heartbeat":
        this.setStatus({ lastMessageAt: now, lastHeartbeatAt: now, latencyMs: this.latencyFrom(msg.ts) });
        return;
      case "event": {
        this.setStatus({ lastMessageAt: now, latencyMs: this.latencyFrom(msg.ts) });
        const handlers = this.eventHandlers.get(msg.topic);
        handlers?.forEach((h) => h(msg));
        return;
      }
      case "error":
        this.setStatus({ lastMessageAt: now, lastError: `${msg.code}: ${msg.message}` });
        return;
      default:
        this.setStatus({ lastMessageAt: now });
    }
  }

  private send(payload: unknown): void {
    const s = this.socket;
    if (s && s.readyState === 1 /* OPEN */) s.send(JSON.stringify(payload));
  }

  private setStatus(patch: Partial<WsStatus>): void {
    this.status = { ...this.status, ...patch };
    this.statusHandlers.forEach((h) => h(this.status));
  }
}

import { createContext, useContext, useEffect, useState, type ReactNode } from "react";
import type { WsClient, WsEvent, WsStatus } from "../api/ws";

const WsContext = createContext<WsClient | null>(null);

export function WsProvider({ client, children }: { client: WsClient | null; children: ReactNode }) {
  return <WsContext.Provider value={client}>{children}</WsContext.Provider>;
}

export function useWsClient(): WsClient | null {
  return useContext(WsContext);
}

export function useWsStatus(): WsStatus | null {
  const client = useWsClient();
  const [status, setStatus] = useState<WsStatus | null>(client ? client.getStatus() : null);
  useEffect(() => (client ? client.onStatus(setStatus) : undefined), [client]);
  return status;
}

/** Latest event on a topic (or null). No-op without a WS client. */
export function useTopic(topic: string | null): WsEvent | null {
  const client = useWsClient();
  const [last, setLast] = useState<WsEvent | null>(null);
  useEffect(() => {
    setLast(null);
    if (!client || !topic) return undefined;
    return client.subscribe(topic, setLast);
  }, [client, topic]);
  return last;
}

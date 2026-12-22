// Tiny hash router: `#/page/param`. No dependency.
import { useEffect, useState } from "react";

export interface Route {
  page: string;
  param: string | null;
}

export function parseHash(hash: string): Route {
  const path = hash.replace(/^#\/?/, "");
  const [page, ...rest] = path.split("/").filter((s) => s.length > 0);
  const param = rest.length > 0 ? decodeURIComponent(rest.join("/")) : null;
  return { page: page ?? "market", param };
}

export function href(page: string, param?: string | null): string {
  return param ? `#/${page}/${encodeURIComponent(param)}` : `#/${page}`;
}

export function navigate(page: string, param?: string | null): void {
  window.location.hash = href(page, param);
}

export function useRoute(): Route {
  const [route, setRoute] = useState<Route>(() => parseHash(window.location.hash));
  useEffect(() => {
    const onChange = (): void => setRoute(parseHash(window.location.hash));
    window.addEventListener("hashchange", onChange);
    return () => window.removeEventListener("hashchange", onChange);
  }, []);
  return route;
}

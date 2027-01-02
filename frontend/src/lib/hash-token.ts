import { useSyncExternalStore } from "react";

/**
 * The secret of an emailed link, from the URL fragment, which is sent to no server.
 * `undefined` until the browser has been asked, `null` if the link has none.
 */
export function useHashToken(): string | null | undefined {
  return useSyncExternalStore(
    (listener) => {
      window.addEventListener("hashchange", listener);
      return () => window.removeEventListener("hashchange", listener);
    },
    () => new URLSearchParams(window.location.hash.slice(1)).get("token"),
    () => undefined,
  );
}

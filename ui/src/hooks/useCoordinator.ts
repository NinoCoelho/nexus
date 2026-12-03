/**
 * useCoordinator — resolves the coordinator (master chat) identity from
 * /config so the UI can badge the master session. The coordinator is
 * always on; this only surfaces its session id and display name.
 * Refreshes when settings change.
 */

import { useEffect, useState } from "react";
import { getConfig } from "../api";

export interface CoordinatorState {
  sessionId: string | null;
  /** Display name for the master chat (default "Master"). */
  name: string;
}

export function useCoordinator(settingsRevision: number): CoordinatorState {
  const [state, setState] = useState<CoordinatorState>({
    sessionId: null,
    name: "Master",
  });

  useEffect(() => {
    let cancelled = false;
    getConfig()
      .then((cfg) => {
        if (cancelled) return;
        const coord = cfg.coordinator;
        setState({
          sessionId: coord?.session_id || null,
          name: coord?.name || "Master",
        });
      })
      .catch(() => {
        if (!cancelled) setState({ sessionId: null, name: "Master" });
      });
    return () => {
      cancelled = true;
    };
  }, [settingsRevision]);

  return state;
}

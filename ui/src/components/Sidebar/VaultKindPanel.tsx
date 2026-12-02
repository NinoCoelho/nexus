/**
 * VaultKindPanel — sidebar list of one *kind* of vault file.
 *
 * Boards and calendars are not separate stores; they are markdown files that
 * declare `kanban-plugin:` / `calendar-plugin:` in their frontmatter. So they
 * are two listings of the same vault, and they were two near-identical
 * components (`KanbanListPanel`, `CalendarListPanel`) differing in the fetch,
 * the label, and whether a count badge was shown. One component, one `kind`.
 *
 * Clicking a row opens the file in the main pane, where VaultEditorPanel
 * dispatches on the same frontmatter (boards render inline; calendars hand
 * off to the Calendar editor).
 */

import { useCallback, useEffect, useState } from "react";
import { listKanbanBoards } from "../../api";
import { listVaultCalendars } from "../../api/calendar";

export type VaultKind = "boards" | "calendars";

interface Row {
  path: string;
  title: string;
  /** Rendered as a trailing count badge. Calendars show their event count. */
  badge?: number;
}

interface Props {
  kind: VaultKind;
  selectedPath: string | null;
  onOpen: (path: string) => void;
  /** Bumped when files are created/deleted elsewhere so the list refreshes. */
  refreshKey?: number;
}

const META: Record<VaultKind, { label: string; empty: React.ReactNode; className: string }> = {
  boards: {
    label: "Boards",
    className: "sidebar-kanban-section",
    empty: (
      <>
        No boards yet — a markdown file with <code>kanban-plugin: basic</code> becomes one.
      </>
    ),
  },
  calendars: {
    label: "Calendars",
    className: "sidebar-calendar-section",
    empty: <>No calendars yet — use &ldquo;Add new&rdquo; in the calendar toolbar.</>,
  },
};

async function fetchRows(kind: VaultKind): Promise<Row[]> {
  if (kind === "boards") {
    const res = await listKanbanBoards();
    return res.boards.map((b) => ({ path: b.path, title: b.title }));
  }
  const res = await listVaultCalendars();
  return res.calendars.map((c) => ({ path: c.path, title: c.title, badge: c.event_count }));
}

export default function VaultKindPanel({ kind, selectedPath, onOpen, refreshKey = 0 }: Props) {
  const [rows, setRows] = useState<Row[] | null>(null);
  const [error, setError] = useState(false);
  const [loading, setLoading] = useState(false);
  const [revision, setRevision] = useState(0);
  const meta = META[kind];

  const refresh = useCallback(async () => {
    setLoading(true);
    setError(false);
    try {
      setRows(await fetchRows(kind));
    } catch {
      setError(true);
    } finally {
      setLoading(false);
    }
  }, [kind]);

  // `kind` is in `refresh`'s deps, so switching filters refetches — the list
  // must never show boards under the Calendars heading.
  useEffect(() => { void refresh(); }, [refresh, revision, refreshKey]);

  return (
    <div className={`sidebar-section ${meta.className}`}>
      <div className="sidebar-sessions-header">
        <div className="sidebar-section-label">
          {meta.label}{rows ? ` · ${rows.length}` : ""}
        </div>
        <button
          className="sidebar-collapse-all-btn"
          onClick={() => setRevision((n) => n + 1)}
          disabled={loading}
          title={`Reload ${meta.label.toLowerCase()}`}
          aria-label={`Reload ${meta.label.toLowerCase()}`}
        >
          <svg width="12" height="12" viewBox="0 0 20 20" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
            <polyline points="3 4 3 9 8 9" />
            <polyline points="17 16 17 11 12 11" />
            <path d="M5 9a6 6 0 0 1 10-2.5L17 9" />
            <path d="M15 11a6 6 0 0 1-10 2.5L3 11" />
          </svg>
          Refresh
        </button>
      </div>
      {error && <div className="sidebar-error">Couldn&apos;t load {meta.label.toLowerCase()}.</div>}
      <div className="sidebar-project-list">
        {(rows ?? []).map((r) => (
          <button
            key={r.path}
            className={`sidebar-project-row${selectedPath === r.path ? " sidebar-project-row--active" : ""}`}
            onClick={() => onOpen(r.path)}
            title={r.path}
          >
            <span className="sidebar-project-row-name">{r.title}</span>
            {r.badge !== undefined && <span className="sidebar-project-count">{r.badge}</span>}
          </button>
        ))}
        {rows !== null && rows.length === 0 && !error && (
          <div className="sidebar-project-empty">{meta.empty}</div>
        )}
      </div>
    </div>
  );
}

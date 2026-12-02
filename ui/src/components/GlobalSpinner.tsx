/**
 * GlobalSpinner — the header's running-work surface.
 *
 * It answers "what is this machine doing, and can I get to it?" Every row is a
 * control: clicking routes to the work (App.handleGoToJob), the × kills it.
 *
 * It used to hide itself whenever nothing was running, so you could not ask
 * the question — only notice the answer when it happened to be on screen. It
 * now renders in every state, idle included, the same call made for the
 * browser chip.
 */

import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import {
  Activity,
  Bot,
  Calendar,
  Cog,
  Download,
  HeartPulse,
  LayoutDashboard,
  MessageSquare,
  Moon,
  Sparkles,
  SquareTerminal,
  Workflow,
} from "lucide-react";
import type { RunningJob } from "../hooks/useRunningJobs";
import type { DownloadTask } from "../api/localLlm";
import { fmtBytes } from "../api/localLlm";
import "./GlobalSpinner.css";

interface Props {
  jobs: RunningJob[];
  downloads?: DownloadTask[];
  onKill: (jobId: string) => void;
  onGoTo: (sessionId: string | null, type: string) => void;
  onCancelDownload?: (taskId: string) => void;
}

/**
 * Per-job-type icon. There used to be a `view` field here too, but nothing
 * read it \u2014 `App.handleGoToJob` re-derives the destination from the job type,
 * so the table was quietly claiming to own routing it did not own (its
 * `calendar: "calendar"` entry never took effect).
 *
 * These were emoji, which rendered at the mercy of the platform font and
 * looked nothing like the rest of the app; everything else here speaks
 * lucide. The last five types are background work that only became visible
 * once `run_background_turn` started registering jobs.
 */
const TYPE_ICON: Record<string, typeof Activity> = {
  chat_turn: MessageSquare,
  terminal: SquareTerminal,
  subagent: Bot,
  dream: Moon,
  heartbeat: HeartPulse,
  calendar: Calendar,
  coordinator_sweep: Sparkles,
  dashboard_op: LayoutDashboard,
  vault_dispatch: Workflow,
  skill_wizard: Sparkles,
  background_turn: Activity,
};

function formatElapsed(seconds: number): string {
  if (seconds < 1) return "";
  if (seconds < 60) return `${Math.floor(seconds)}s`;
  const m = Math.floor(seconds / 60);
  const s = Math.floor(seconds % 60);
  return `${m}m${s > 0 ? ` ${s}s` : ""}`;
}

export default function GlobalSpinner({
  jobs,
  downloads = [],
  onKill,
  onGoTo,
  onCancelDownload,
}: Props) {
  const [open, setOpen] = useState(false);
  const triggerRef = useRef<HTMLDivElement>(null);
  const dropdownRef = useRef<HTMLDivElement>(null);
  // Re-render once a second so the elapsed labels advance. The value is the
  // clock the labels are computed against; it used to be added to `elapsed`
  // as `+ tick * 0`, a no-op that existed only to look like a read.
  const [nowSec, setNowSec] = useState(() => Date.now() / 1000);
  const [pos, setPos] = useState<{ top: number; right: number } | null>(null);

  const totalCount = jobs.length + downloads.length;

  useEffect(() => {
    if (totalCount === 0) return;
    const id = setInterval(() => setNowSec(Date.now() / 1000), 1000);
    return () => clearInterval(id);
  }, [totalCount]);

  useLayoutEffect(() => {
    if (!open || !triggerRef.current) return;
    const rect = triggerRef.current.getBoundingClientRect();
    setPos({ top: rect.bottom + 6, right: window.innerWidth - rect.right });
    return () => setPos(null);
  }, [open]);

  useEffect(() => {
    if (!open) return;
    const onClick = (e: MouseEvent) => {
      const target = e.target as Node;
      if (triggerRef.current?.contains(target)) return;
      if (dropdownRef.current?.contains(target)) return;
      setOpen(false);
    };
    document.addEventListener("mousedown", onClick);
    return () => document.removeEventListener("mousedown", onClick);
  }, [open]);

  // Rendered even at zero — see the file comment. `nowSec` only advances while
  // something is running, which is all the elapsed labels need.
  const idle = totalCount === 0;
  const now = nowSec;

  return (
    <div className="gs-container" ref={triggerRef}>
      <button
        className={`gs-trigger${idle ? " gs-trigger--idle" : ""}`}
        onClick={() => setOpen((v) => !v)}
        title={
          idle
            ? "Nothing running — open to confirm"
            : `${totalCount} background task${totalCount > 1 ? "s" : ""}`
        }
        type="button"
      >
        {idle ? <Activity size={14} /> : <span className="gs-spinner" />}
        <span className="gs-count">{idle ? "Idle" : totalCount}</span>
      </button>
      {open && pos && createPortal(
        <div
          className="gs-dropdown gs-dropdown--portal"
          ref={dropdownRef}
          style={{ top: pos.top, right: pos.right }}
        >
          {idle && (
            <div className="gs-empty">
              Nothing running.
              <div className="gs-empty-hint">
                Chat turns, scheduled runs, coordinator sweeps and downloads
                appear here while they work.
              </div>
            </div>
          )}
          {jobs.length > 0 && (
            <>
              <div className="gs-dropdown-header">Running tasks</div>
              {jobs.map((job) => {
                const Icon = TYPE_ICON[job.type] ?? Cog;
                const elapsed = Math.max(0, now - job.started_at);
                const elapsedStr = formatElapsed(elapsed);
                return (
                  <div key={job.id} className="gs-job-row">
                    <button
                      className="gs-job-label"
                      type="button"
                      onClick={() => {
                        onGoTo(job.session_id, job.type);
                        setOpen(false);
                      }}
                      title="Go to"
                    >
                      <span className="gs-job-icon"><Icon size={13} /></span>
                      <span className="gs-job-text">{job.label}</span>
                      {elapsedStr && <span className="gs-job-elapsed">{elapsedStr}</span>}
                    </button>
                    <button
                      className="gs-job-kill"
                      type="button"
                      onClick={() => onKill(job.id)}
                      title="Kill"
                    >
                      &times;
                    </button>
                  </div>
                );
              })}
            </>
          )}
          {downloads.length > 0 && (
            <>
              <div className="gs-dropdown-header">Downloads</div>
              {downloads.map((dl) => {
                const pct = dl.total_bytes > 0
                  ? Math.min(100, (dl.downloaded_bytes / dl.total_bytes) * 100)
                  : 0;
                return (
                  <div key={dl.task_id} className="gs-dl-row">
                    <div className="gs-dl-info">
                      <span className="gs-job-icon"><Download size={13} /></span>
                      <div className="gs-dl-detail">
                        <span className="gs-job-text">{dl.filename}</span>
                        <div className="gs-dl-bar">
                          <div className="gs-dl-fill" style={{ width: `${pct}%` }} />
                        </div>
                        <span className="gs-dl-meta">
                          {fmtBytes(dl.downloaded_bytes)} / {fmtBytes(dl.total_bytes)} ({pct.toFixed(0)}%)
                        </span>
                      </div>
                    </div>
                    <button
                      className="gs-job-kill"
                      type="button"
                      onClick={() => onCancelDownload?.(dl.task_id)}
                      title="Cancel download"
                    >
                      &times;
                    </button>
                  </div>
                );
              })}
            </>
          )}
        </div>,
        document.body,
      )}
    </div>
  );
}

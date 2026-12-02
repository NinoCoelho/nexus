/**
 * AgentStatusBar — the chat header's live session readout.
 *
 * Every pill is a control, not a label. These used to be inert `<span>`s: the
 * bar told you a turn had cost $0.42 over 23 tool calls and gave you nowhere
 * to go with that. Clicking any of them now opens one breakdown popover
 * (tokens in/out, tool calls, cost, context) with the actions that belong
 * there. The context pill keeps its own `ContextDropdown`, which already had
 * compaction wired.
 *
 * One popover rather than four: the underlying data is a single `SessionUsage`
 * record, so splitting it per pill would have meant four surfaces showing
 * slices of the same object.
 */

import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { ChevronDown, ChevronUp } from "lucide-react";
import type { SessionUsage } from "../api";
import type { CompactResult } from "../api/sessions";
import ContextDropdown from "./ContextDropdown";
import "./AgentStatusBar.css";

interface Props {
  usage: SessionUsage | null;
  thinking?: boolean;
  selectedModel?: string;
  sessionId?: string | null;
  onCompact?: (options?: { strategy?: string; force_summarize?: boolean }) => Promise<CompactResult | undefined>;
  compacting?: boolean;
  /** Opens the settings drawer (used by "Model settings" in the popover). */
  onOpenSettings?: () => void;
}

function fmtTokens(n: number): string {
  if (n < 1000) return String(n);
  if (n < 1_000_000) return `${(n / 1000).toFixed(n < 10000 ? 1 : 0)}k`;
  return `${(n / 1_000_000).toFixed(2)}M`;
}

function fmtCost(c: number | null, status: SessionUsage["cost_status"]): string {
  if (c == null) return status === "unknown" ? "—" : "$0";
  if (c < 0.01) return `$${c.toFixed(4)}`;
  return `$${c.toFixed(2)}`;
}

/**
 * Context-zone colour. Tokens, not hex: this used to be a local map of
 * #22c55e/#eab308/#f97316/#ef4444, which bypassed the theme system and so
 * ignored both the active theme and light mode.
 */
const ZONE_VARS: Record<string, string> = {
  green: "var(--ok)",
  yellow: "var(--warn)",
  orange: "var(--warn)",
  red: "var(--bad)",
};

export default function AgentStatusBar({
  usage,
  thinking,
  selectedModel,
  sessionId,
  onCompact,
  compacting,
  onOpenSettings,
}: Props) {
  const [open, setOpen] = useState(false);
  const [pos, setPos] = useState<{ top: number; right: number } | null>(null);
  const wrapRef = useRef<HTMLDivElement>(null);
  const popRef = useRef<HTMLDivElement>(null);

  // Portal to the body with fixed coords — the header's wrapper lets chat
  // content win hit-testing over header-anchored absolute panels (same reason
  // GlobalSpinner and BrowserIndicator portal theirs).
  useLayoutEffect(() => {
    if (!open || !wrapRef.current) {
      setPos(null);
      return;
    }
    const rect = wrapRef.current.getBoundingClientRect();
    setPos({ top: rect.bottom + 8, right: Math.max(8, window.innerWidth - rect.right) });
  }, [open]);

  useEffect(() => {
    if (!open) return;
    const onClick = (e: MouseEvent) => {
      const t = e.target as Node;
      if (wrapRef.current?.contains(t)) return;
      if (popRef.current?.contains(t)) return;
      setOpen(false);
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") setOpen(false);
    };
    window.addEventListener("mousedown", onClick);
    window.addEventListener("keydown", onKey);
    return () => {
      window.removeEventListener("mousedown", onClick);
      window.removeEventListener("keydown", onKey);
    };
  }, [open]);

  if (!usage) return null;
  const { input_tokens, output_tokens, tool_call_count } = usage;
  const total = input_tokens + output_tokens;
  const liveModel = selectedModel && selectedModel !== "auto" ? selectedModel : usage.model;
  if (!liveModel && total === 0 && tool_call_count === 0) return null;
  const shortModel = liveModel ? liveModel.split("/").pop() : null;
  const ctxZone = usage.context_zone ?? "unknown";
  const ctxPct = usage.context_pct ?? 0;
  const showCtx =
    (usage.context_window_tokens > 0 || usage.estimated_context_tokens > 0) && ctxZone !== "unknown";
  const zoneVar = ZONE_VARS[ctxZone];

  const toggle = () => setOpen((v) => !v);

  return (
    <div className={`agent-status-bar${thinking ? " is-thinking" : ""}`} ref={wrapRef}>
      {shortModel && (
        <button
          type="button"
          className="agent-status-pill agent-status-pill--btn"
          onClick={toggle}
          aria-expanded={open}
          title={`Model: ${liveModel} — click for this chat's usage`}
        >
          {shortModel}
        </button>
      )}
      {showCtx && (
        <span
          className="agent-status-pill agent-status-ctx"
          style={{ borderColor: zoneVar, color: zoneVar }}
          title={`Context: ~${usage.estimated_context_tokens?.toLocaleString()} / ${usage.context_window_tokens?.toLocaleString()} tokens (${ctxZone})`}
        >
          <span className="agent-status-ctx-dot" style={{ background: zoneVar }} />
          {sessionId && onCompact ? (
            <ContextDropdown
              sessionId={sessionId}
              onCompact={onCompact}
              compacting={compacting}
              polledPct={Math.round(ctxPct * 100)}
            />
          ) : (
            <span>{Math.round(ctxPct * 100)}%</span>
          )}
        </span>
      )}
      {total > 0 && (
        <button
          type="button"
          className="agent-status-pill agent-status-pill--btn"
          onClick={toggle}
          aria-expanded={open}
          title={`In: ${input_tokens.toLocaleString()} · Out: ${output_tokens.toLocaleString()} — click for the breakdown`}
        >
          {fmtTokens(input_tokens)}
          <ChevronUp size={10} /> {fmtTokens(output_tokens)}
          <ChevronDown size={10} />
        </button>
      )}
      {tool_call_count > 0 && (
        <button
          type="button"
          className="agent-status-pill agent-status-pill--btn"
          onClick={toggle}
          aria-expanded={open}
          title={`${tool_call_count} tool calls this session — click for the breakdown`}
        >
          {tool_call_count} tools
        </button>
      )}
      <button
        type="button"
        className="agent-status-pill agent-status-pill--btn agent-status-cost"
        onClick={toggle}
        aria-expanded={open}
        title={
          usage.cost_status === "unknown"
            ? "No pricing data for this model — click for the breakdown"
            : "Estimated session cost (USD) — click for the breakdown"
        }
      >
        {fmtCost(usage.estimated_cost_usd, usage.cost_status)}
      </button>

      {open && pos && createPortal(
        <div
          className="agent-status-pop"
          ref={popRef}
          style={{ top: pos.top, right: pos.right }}
          role="dialog"
          aria-label="Session usage"
        >
          <div className="agent-status-pop-head">This chat</div>
          <dl className="agent-status-rows">
            <div className="agent-status-row">
              <dt>Model</dt>
              <dd title={liveModel ?? undefined}>{liveModel ?? "—"}</dd>
            </div>
            <div className="agent-status-row">
              <dt>Input tokens</dt>
              <dd>{input_tokens.toLocaleString()}</dd>
            </div>
            <div className="agent-status-row">
              <dt>Output tokens</dt>
              <dd>{output_tokens.toLocaleString()}</dd>
            </div>
            <div className="agent-status-row">
              <dt>Tool calls</dt>
              <dd>{tool_call_count.toLocaleString()}</dd>
            </div>
            {showCtx && (
              <div className="agent-status-row">
                <dt>Context</dt>
                <dd style={{ color: zoneVar }}>
                  {usage.estimated_context_tokens.toLocaleString()} /{" "}
                  {usage.context_window_tokens.toLocaleString()} ({Math.round(ctxPct * 100)}%)
                </dd>
              </div>
            )}
            <div className="agent-status-row">
              <dt>Estimated cost</dt>
              <dd>
                {fmtCost(usage.estimated_cost_usd, usage.cost_status)}
                {usage.cost_status === "unknown" && (
                  <span className="agent-status-note"> no pricing data</span>
                )}
              </dd>
            </div>
          </dl>
          <div className="agent-status-pop-actions">
            {onCompact && (
              <button
                type="button"
                className="agent-status-action"
                disabled={compacting}
                onClick={() => {
                  setOpen(false);
                  void onCompact();
                }}
              >
                Compact now
              </button>
            )}
            {onOpenSettings && (
              <button
                type="button"
                className="agent-status-action"
                onClick={() => {
                  setOpen(false);
                  onOpenSettings();
                }}
              >
                Model settings
              </button>
            )}
          </div>
          <p className="agent-status-pop-hint">
            Cost is an estimate from the provider&apos;s reported token counts.
          </p>
        </div>,
        document.body,
      )}
    </div>
  );
}

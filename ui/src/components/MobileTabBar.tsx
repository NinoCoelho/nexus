/**
 * MobileTabBar — bottom navigation for small screens. Mirrors the main nav:
 * Bots, Apps, Vault, Workflows (+ menu drawer). App-database selection
 * happens inside the Apps view, not as tabs.
 *
 * Boards and Calendars are not tabs, for the same reason they are no longer
 * nav entries: they are filters on the vault (the chip row in the drawer's
 * Vault section), not separate stores. Their routes still exist, and the
 * Vault tab stays lit while you are on one — otherwise opening a board would
 * silently un-highlight every tab.
 */

import type { ComponentType } from "react";
import {
  IconVault, IconWorkflow, IconDatabase, IconBot,
} from "./Sidebar/icons";
import type { AnyView } from "../routes";

interface Props {
  view: AnyView;
  onViewChange: (v: AnyView) => void;
  onOpenDrawer: () => void;
}

const TABS: ReadonlyArray<{
  id: AnyView;
  label: string;
  Icon: ComponentType;
  /** Extra routes this tab owns (Vault covers boards and calendars). */
  alsoActiveFor?: ReadonlySet<AnyView>;
}> = [
  { id: "bots", label: "Bots", Icon: IconBot },
  { id: "apps", label: "Apps", Icon: IconDatabase },
  {
    id: "vault",
    label: "Vault",
    Icon: IconVault,
    alsoActiveFor: new Set<AnyView>(["kanban", "calendar"]),
  },
  { id: "workflows", label: "Flows", Icon: IconWorkflow },
];

export default function MobileTabBar({ view, onViewChange, onOpenDrawer }: Props) {
  return (
    <nav className="mobile-tab-bar" aria-label="Primary">
      <button
        type="button"
        aria-label="Open menu"
        onClick={onOpenDrawer}
      >
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
          <line x1="4" y1="6" x2="20" y2="6" />
          <line x1="4" y1="12" x2="20" y2="12" />
          <line x1="4" y1="18" x2="20" y2="18" />
        </svg>
        <span>Menu</span>
      </button>
      {TABS.map(({ id, label, Icon, alsoActiveFor }) => {
        const active = view === id || !!alsoActiveFor?.has(view);
        return (
        <button
          key={id}
          type="button"
          aria-label={label}
          aria-current={active ? "page" : undefined}
          className={active ? "is-active" : undefined}
          onClick={() => onViewChange(id)}
        >
          <Icon />
          <span>{label}</span>
        </button>
        );
      })}
    </nav>
  );
}

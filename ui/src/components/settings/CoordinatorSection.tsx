/**
 * CoordinatorSection — Settings → Features: the master-chat coordinator.
 * Always on (it is the "main" bot — there is no enable switch). Edits
 * take effect immediately (PATCH /config wires the service live + retitles
 * the "Master" session).
 */

import { useCallback, useEffect, useState } from "react";
import {
  getConfig,
  patchConfig,
  type CoordinatorConfig,
} from "../../api/config";
import { useToast } from "../../toast/ToastProvider";
import SettingsField from "./SettingsField";
import SettingsSection from "./SettingsSection";

const DEFAULT_CFG: CoordinatorConfig = {
  session_id: "",
  name: "Master",
  persona: "",
  auto_approve: [],
};

export default function CoordinatorSection() {
  const toast = useToast();
  const [cfg, setCfg] = useState<CoordinatorConfig>(DEFAULT_CFG);
  const [loading, setLoading] = useState(true);
  const [nameDraft, setNameDraft] = useState("Master");
  const [personaDraft, setPersonaDraft] = useState("");

  const load = useCallback(async () => {
    try {
      const c = await getConfig();
      if (c.coordinator) {
        setCfg({ ...DEFAULT_CFG, ...c.coordinator });
        setNameDraft(c.coordinator.name || "Master");
        setPersonaDraft(c.coordinator.persona ?? "");
      }
    } catch {
      // Section renders defaults; save will surface errors.
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  const save = useCallback(
    async (patch: Partial<CoordinatorConfig>) => {
      try {
        const updated = await patchConfig({ coordinator: patch });
        if (updated.coordinator) setCfg({ ...DEFAULT_CFG, ...updated.coordinator });
      } catch (e) {
        toast.error("Couldn't save coordinator settings", {
          detail: e instanceof Error ? e.message : undefined,
        });
      }
    },
    [toast],
  );

  return (
    <SettingsSection
      title="Coordinator"
      icon="🎯"
      description="One master chat that sees every project and session and can delegate into any chat."
    >
      {loading && <p className="s-field__hint">Loading…</p>}
      <SettingsField
        label="Name"
        hint={
          cfg.session_id
            ? `Master session provisioned (${cfg.session_id.slice(0, 8)}…).`
            : "The Master session is created on the next server sync."
        }
        help={{
          title: "Coordinator (master chat)",
          body: (
            <>
              One designated <b>Master</b> session gets <code>nexus_sessions</code>{" "}
              (inspect projects/chats) and <code>session_dispatch</code> (run
              turns in other chats).
            </>
          ),
        }}
        layout="row"
      >
        <input
          className="settings-input"
          type="text"
          value={nameDraft}
          maxLength={40}
          onChange={(e) => setNameDraft(e.target.value)}
          onBlur={() => {
            const v = nameDraft.trim() || "Master";
            setNameDraft(v);
            if (v !== cfg.name) void save({ name: v });
          }}
          style={{ width: 160 }}
        />
      </SettingsField>
      <SettingsField
        label="Persona"
        hint="How it behaves: tone, how it addresses you, focus areas. Fed verbatim to its prompt."
        help={{
          title: "Persona",
          body: (
            <>
              Free-text personality for the master chat — e.g. "Address me
              as Sir, dry British wit, be concise, proactively flag stale
              projects". Kept in <code>[coordinator].persona</code> and
              injected into every coordinator turn.
            </>
          ),
        }}
      >
        <textarea
          className="settings-input"
          rows={4}
          value={personaDraft}
          onChange={(e) => setPersonaDraft(e.target.value)}
          onBlur={() => {
            const v = personaDraft.trim();
            setPersonaDraft(v);
            if (v !== cfg.persona) void save({ persona: v });
          }}
          style={{ width: "100%", resize: "vertical" }}
        />
      </SettingsField>
    </SettingsSection>
  );
}

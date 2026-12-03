/**
 * Routing rules management UI.
 * Allows users to create, edit, delete, and reorder routing rules.
 */

import { useCallback, useEffect, useState } from "react";
import { Plus, Edit2, Trash2, GripVertical, TestTube2, AlertCircle } from "lucide-react";
import {
  getRoutingRules,
  createRoutingRule,
  updateRoutingRule,
  deleteRoutingRule,
  setRoutingMode,
  testRoutingRules,
  type Model,
  type RoutingRule,
  type RoutingRulesConfig,
} from "../../api";
import { useToast } from "../../toast/ToastProvider";
import RoutingRuleEditor from "../RoutingRuleEditor";
import SettingsSection from "./SettingsSection";
import Modal from "../Modal";
import "./RoutingSection.css";

interface Props {
  models: Model[];
}

export default function RoutingSection({ models }: Props) {
  const toast = useToast();
  const [config, setConfig] = useState<RoutingRulesConfig | null>(null);
  const [loading, setLoading] = useState(true);
  const [editingRule, setEditingRule] = useState<{
    rule?: RoutingRule;
    index?: number;
  } | null>(null);
  const [deletingIndex, setDeletingIndex] = useState<number | null>(null);
  const [testMessage, setTestMessage] = useState("");
  const [testResult, setTestResult] = useState<any>(null);
  const [testLoading, setTestLoading] = useState(false);

  const loadConfig = useCallback(async () => {
    try {
      setLoading(true);
      const data = await getRoutingRules();
      setConfig(data);
    } catch (err) {
      toast.error("Failed to load routing configuration");
      console.error(err);
    } finally {
      setLoading(false);
    }
  }, [toast]);

  useEffect(() => {
    loadConfig();
  }, [loadConfig]);

  const handleModeChange = useCallback(
    async (mode: "user-defined" | "auto" | "manual") => {
      try {
        await setRoutingMode(mode, config?.auto?.rules_first);
        await loadConfig();
        toast.success("Routing mode updated");
      } catch (err) {
        toast.error("Failed to update routing mode");
        console.error(err);
      }
    },
    [config, loadConfig, toast],
  );

  const handleRulesFirstChange = useCallback(
    async (checked: boolean) => {
      try {
        await setRoutingMode("auto", checked);
        await loadConfig();
      } catch (err) {
        toast.error("Failed to update routing mode");
        console.error(err);
      }
    },
    [loadConfig, toast],
  );

  const handleSaveRule = useCallback(
    async (rule: Omit<RoutingRule, "enabled"> & { enabled?: boolean }, index?: number) => {
      try {
        if (index !== undefined) {
          await updateRoutingRule(index, rule);
          toast.success("Rule updated");
        } else {
          await createRoutingRule(rule);
          toast.success("Rule created");
        }
        await loadConfig();
        setEditingRule(null);
      } catch (err) {
        toast.error(index !== undefined ? "Failed to update rule" : "Failed to create rule");
        console.error(err);
      }
    },
    [loadConfig, toast],
  );

  const handleDeleteRule = useCallback(
    async (index: number) => {
      try {
        await deleteRoutingRule(index);
        await loadConfig();
        toast.success("Rule deleted");
        setDeletingIndex(null);
      } catch (err) {
        toast.error("Failed to delete rule");
        console.error(err);
      }
    },
    [loadConfig, toast],
  );

  const handleToggleRule = useCallback(
    async (index: number, enabled: boolean) => {
      try {
        await updateRoutingRule(index, { enabled });
        await loadConfig();
      } catch (err) {
        toast.error("Failed to update rule");
        console.error(err);
      }
    },
    [loadConfig, toast],
  );

  const handleTestRules = useCallback(async () => {
    if (!testMessage.trim()) {
      toast.error("Please enter a test message");
      return;
    }

    try {
      setTestLoading(true);
      const result = await testRoutingRules(testMessage);
      setTestResult(result);
    } catch (err) {
      toast.error("Failed to test routing rules");
      console.error(err);
    } finally {
      setTestLoading(false);
    }
  }, [testMessage, toast]);

  if (loading) {
    return (
      <SettingsSection title="Routing Rules" icon="🔀">
        <div className="loading-state">Loading...</div>
      </SettingsSection>
    );
  }

  if (!config) {
    return null;
  }

  return (
    <>
      <SettingsSection
        title="Routing Rules"
        icon="🔀"
        help={{
          title: "Model Routing",
          body: (
            <>
              Control which model handles each conversation turn based on message
              characteristics. Rules are evaluated in priority order (higher first), and the
              first matching rule selects the model.
            </>
          ),
        }}
      >
        <div className="routing-section">
          {/* Mode selector */}
          <div className="routing-mode">
            <label>Routing Mode</label>
            <div className="mode-buttons">
              <button
                type="button"
                className={`mode-btn ${config.mode === "manual" ? "active" : ""}`}
                onClick={() => handleModeChange("manual")}
              >
                Manual
                <span className="mode-desc">Always use default model</span>
              </button>
              <button
                type="button"
                className={`mode-btn ${config.mode === "user-defined" ? "active" : ""}`}
                onClick={() => handleModeChange("user-defined")}
              >
                User-Defined
                <span className="mode-desc">Use routing rules</span>
              </button>
              <button
                type="button"
                className={`mode-btn ${config.mode === "auto" ? "active" : ""}`}
                onClick={() => handleModeChange("auto")}
              >
                Auto
                <span className="mode-desc">Pick per message</span>
              </button>
            </div>
          </div>

          {config.mode === "auto" && (
            <div className="auto-options">
              <label className="auto-option">
                <input
                  type="checkbox"
                  checked={config.auto?.rules_first ?? false}
                  onChange={(e) => handleRulesFirstChange(e.target.checked)}
                />
                <span>
                  Apply my rules first
                  <span className="auto-option-hint">
                    {config.auto?.rules_first
                      ? "Rules are evaluated first; Auto picks when no rule matches."
                      : "Full Auto: Nexus classifies each message (vision, code, long, reasoning, quick) and picks the best available model by capability and speed tier."}
                  </span>
                </span>
              </label>
            </div>
          )}

          {(config.mode === "user-defined" ||
            (config.mode === "auto" && config.auto?.rules_first)) && (
            <>
              {/* Rules list */}
              <div className="rules-container">
                <div className="rules-header">
                  <h3>Rules</h3>
                  <button
                    type="button"
                    className="btn-primary btn-sm"
                    onClick={() => setEditingRule({})}
                  >
                    <Plus size={14} />
                    Add Rule
                  </button>
                </div>

                {config.rules.length === 0 ? (
                  <div className="empty-state">
                    <AlertCircle size={32} />
                    <p>No routing rules defined</p>
                    <p className="empty-hint">
                      Create a rule to route messages to specific models based on conditions
                    </p>
                  </div>
                ) : (
                  <div className="rules-list">
                    {config.rules.map((rule, index) => (
                      <div key={index} className={`rule-card ${!rule.enabled ? "disabled" : ""}`}>
                        <div className="rule-drag">
                          <GripVertical size={16} />
                        </div>
                        <div className="rule-content">
                          <div className="rule-header">
                            <span className="rule-name">{rule.name || "Unnamed rule"}</span>
                            <span className="rule-priority">Priority: {rule.priority}</span>
                          </div>
                          <div className="rule-details">
                            <span className="rule-model">→ {rule.model}</span>
                            {Object.keys(rule.match).length > 0 && (
                              <span className="rule-conditions">
                                {Object.keys(rule.match).length} condition
                                {Object.keys(rule.match).length !== 1 ? "s" : ""}
                              </span>
                            )}
                          </div>
                        </div>
                        <div className="rule-actions">
                          <label className="toggle-switch">
                            <input
                              type="checkbox"
                              checked={rule.enabled}
                              onChange={(e) => handleToggleRule(index, e.target.checked)}
                            />
                            <span className="toggle-slider"></span>
                          </label>
                          <button
                            type="button"
                            className="btn-icon"
                            onClick={() => setEditingRule({ rule, index })}
                            title="Edit rule"
                          >
                            <Edit2 size={16} />
                          </button>
                          <button
                            type="button"
                            className="btn-icon"
                            onClick={() => setDeletingIndex(index)}
                            title="Delete rule"
                          >
                            <Trash2 size={16} />
                          </button>
                        </div>
                      </div>
                    ))}
                  </div>
                )}
              </div>
            </>
          )}

          {/* Preview — runs the real pipeline (rules + auto engine), so it
              can never drift from what turns actually do */}
          {config.mode !== "manual" && (
            <div className="test-section">
              <h3>
                <TestTube2 size={18} />
                Preview Routing
              </h3>
              <p className="test-hint">
                Enter a message to see which model would be selected
              </p>
              <div className="test-input-row">
                <input
                  type="text"
                  className="form-input"
                  value={testMessage}
                  onChange={(e) => setTestMessage(e.target.value)}
                  placeholder="Type a test message..."
                  onKeyDown={(e) => {
                    if (e.key === "Enter") {
                      handleTestRules();
                    }
                  }}
                />
                <button
                  type="button"
                  className="btn-primary"
                  onClick={handleTestRules}
                  disabled={testLoading || !testMessage.trim()}
                >
                  Test
                </button>
              </div>
              {testResult && (
                <div className={`test-result ${testResult.routed ? "matched" : "fallback"}`}>
                  <strong>Model:</strong> {testResult.model}
                  {testResult.matched_rule && (
                    <>
                      <br />
                      <strong>Rule:</strong> {testResult.matched_rule}
                    </>
                  )}
                  {testResult.signal && (
                    <>
                      <br />
                      <strong>Signal:</strong> {testResult.signal}
                    </>
                  )}
                  {testResult.reason && (
                    <>
                      <br />
                      {testResult.reason}
                    </>
                  )}
                </div>
              )}
            </div>
          )}
        </div>
      </SettingsSection>

      {/* Modals */}
      {editingRule && (
        <RoutingRuleEditor
          rule={editingRule.rule}
          ruleIndex={editingRule.index}
          models={models}
          onSave={handleSaveRule}
          onCancel={() => setEditingRule(null)}
        />
      )}

      {deletingIndex !== null && (
        <Modal
          kind="confirm"
          title="Delete Rule"
          message={`Are you sure you want to delete "${config.rules[deletingIndex]?.name || "this rule"}"?`}
          danger
          confirmLabel="Delete"
          onSubmit={() => handleDeleteRule(deletingIndex)}
          onCancel={() => setDeletingIndex(null)}
        />
      )}
    </>
  );
}

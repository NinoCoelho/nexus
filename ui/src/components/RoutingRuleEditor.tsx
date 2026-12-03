/**
 * Modal for creating/editing routing rules.
 */

import { useCallback, useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { Plus, Trash2 } from "lucide-react";
import type { Model, RoutingRule } from "../api";
import "./RoutingRuleEditor.css";

interface Props {
  rule?: RoutingRule;
  ruleIndex?: number;
  models: Model[];
  onSave: (rule: Omit<RoutingRule, "enabled"> & { enabled?: boolean }, index?: number) => void;
  onCancel: () => void;
}

interface Condition {
  key: string;
  value: string;
}

const CONDITION_TYPES = [
  { key: "message_contains", label: "Message contains", type: "text" },
  { key: "message_length", label: "Message length (min)", type: "number" },
  { key: "has_attachments", label: "Has attachments", type: "boolean" },
  { key: "attachment_type", label: "Attachment type", type: "text" },
];

export default function RoutingRuleEditor({ rule, ruleIndex, models, onSave, onCancel }: Props) {
  const { t } = useTranslation(["settings", "common"]);
  const [name, setName] = useState(rule?.name || "");
  const [model, setModel] = useState(rule?.model || "");
  const [priority, setPriority] = useState(rule?.priority || 0);
  const [conditions, setConditions] = useState<Condition[]>(() => {
    if (rule?.match && Object.keys(rule.match).length > 0) {
      return Object.entries(rule.match).map(([key, value]) => ({
        key,
        value: String(value),
      }));
    }
    return [{ key: "message_contains", value: "" }];
  });

  const handleAddCondition = useCallback(() => {
    setConditions([...conditions, { key: "message_contains", value: "" }]);
  }, [conditions]);

  const handleRemoveCondition = useCallback(
    (index: number) => {
      setConditions(conditions.filter((_, i) => i !== index));
    },
    [conditions],
  );

  const handleConditionChange = useCallback(
    (index: number, field: "key" | "value", value: string) => {
      const updated = [...conditions];
      updated[index] = { ...updated[index], [field]: value };
      setConditions(updated);
    },
    [conditions],
  );

  const handleSubmit = useCallback(
    (e: React.FormEvent) => {
      e.preventDefault();

      // Build match object from conditions
      const match: Record<string, any> = {};
      conditions.forEach((cond) => {
        if (cond.key && cond.value) {
          const condType = CONDITION_TYPES.find((ct) => ct.key === cond.key);
          if (condType?.type === "number") {
            match[cond.key] = parseInt(cond.value, 10);
          } else if (condType?.type === "boolean") {
            match[cond.key] = cond.value === "true";
          } else {
            match[cond.key] = cond.value;
          }
        }
      });

      onSave(
        {
          name,
          match,
          model,
          priority,
        },
        ruleIndex,
      );
    },
    [name, model, priority, conditions, onSave, ruleIndex],
  );

  const isValid = name.trim() && model && conditions.some((c) => c.key && c.value);

  return (
    <div className="modal-backdrop" onClick={onCancel}>
      <div className="modal-dialog routing-rule-editor" onClick={(e) => e.stopPropagation()}>
        <div className="modal-title">{rule ? "Edit Routing Rule" : "Create Routing Rule"}</div>

        <form onSubmit={handleSubmit}>
          <div className="form-group">
            <label htmlFor="rule-name">Rule Name</label>
            <input
              id="rule-name"
              type="text"
              className="form-input"
              value={name}
              onChange={(e) => setName(e.target.value)}
              placeholder="e.g., Long messages to slow model"
              required
            />
          </div>

          <div className="form-group">
            <label htmlFor="rule-model">Target Model</label>
            <select
              id="rule-model"
              className="form-select"
              value={model}
              onChange={(e) => setModel(e.target.value)}
              required
            >
              <option value="">Select a model...</option>
              {models.map((m) => (
                <option key={m.id} value={m.id}>
                  {m.id}
                </option>
              ))}
            </select>
          </div>

          <div className="form-group">
            <label htmlFor="rule-priority">Priority</label>
            <input
              id="rule-priority"
              type="number"
              className="form-input"
              value={priority}
              onChange={(e) => setPriority(parseInt(e.target.value, 10))}
              placeholder="0"
            />
            <p className="form-hint">Higher priority rules are evaluated first</p>
          </div>

          <div className="form-group">
            <label>Conditions (all must match)</label>
            <div className="conditions-list">
              {conditions.map((cond, index) => (
                <div key={index} className="condition-row">
                  <select
                    className="form-select condition-key"
                    value={cond.key}
                    onChange={(e) => handleConditionChange(index, "key", e.target.value)}
                  >
                    {CONDITION_TYPES.map((ct) => (
                      <option key={ct.key} value={ct.key}>
                        {ct.label}
                      </option>
                    ))}
                  </select>

                  {CONDITION_TYPES.find((ct) => ct.key === cond.key)?.type === "boolean" ? (
                    <select
                      className="form-select condition-value"
                      value={cond.value}
                      onChange={(e) => handleConditionChange(index, "value", e.target.value)}
                    >
                      <option value="true">Yes</option>
                      <option value="false">No</option>
                    </select>
                  ) : (
                    <input
                      type={
                        CONDITION_TYPES.find((ct) => ct.key === cond.key)?.type || "text"
                      }
                      className="form-input condition-value"
                      value={cond.value}
                      onChange={(e) => handleConditionChange(index, "value", e.target.value)}
                      placeholder={
                        CONDITION_TYPES.find((ct) => ct.key === cond.key)?.type === "number"
                          ? "0"
                          : "value"
                      }
                    />
                  )}

                  {conditions.length > 1 && (
                    <button
                      type="button"
                      className="btn-icon"
                      onClick={() => handleRemoveCondition(index)}
                      title="Remove condition"
                    >
                      <Trash2 size={16} />
                    </button>
                  )}
                </div>
              ))}
            </div>

            <button type="button" className="btn-secondary btn-sm" onClick={handleAddCondition}>
              <Plus size={14} />
              Add Condition
            </button>
          </div>

          <div className="modal-actions">
            <button type="button" className="modal-btn" onClick={onCancel}>
              {t("common:buttons.cancel")}
            </button>
            <button
              type="submit"
              className="modal-btn modal-btn--primary"
              disabled={!isValid}
            >
              {t("common:buttons.save")}
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}

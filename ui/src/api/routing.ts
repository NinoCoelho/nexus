// API client for model routing configuration.
import { BASE } from "./base";

export interface RoutingConfig {
  default_model: string;
  last_used_model: string;
  available_models: string[];
  embedding_model_id: string;
  extraction_model_id: string;
  vision_model_id: string;
}

export interface RoutingRule {
  name: string;
  match: Record<string, any>;
  model: string;
  priority: number;
  enabled: boolean;
}

export interface RoutingRulesConfig {
  mode: "user-defined" | "auto" | "manual";
  rules: RoutingRule[];
  fallback: {
    model: string;
  };
  auto: {
    rules_first: boolean;
    exclude: string[];
    budget_usd: number;
    long_input_tokens: number;
  };
}

export interface TestRoutingResult {
  mode: "user-defined" | "auto" | "manual";
  model: string;
  matched_rule?: string | null;
  signal?: string | null;
  reason?: string | null;
  routed: boolean;
}

export async function getRouting(): Promise<RoutingConfig> {
  const res = await fetch(`${BASE}/routing`);
  if (!res.ok) throw new Error(`Routing error: ${res.status}`);
  return res.json();
}

export async function putRouting(patch: {
  default_model?: string;
  last_used_model?: string;
  embedding_model_id?: string;
  extraction_model_id?: string;
  vision_model_id?: string;
}): Promise<RoutingConfig> {
  const res = await fetch(`${BASE}/routing`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(patch),
  });
  if (!res.ok) throw new Error(`Routing update error: ${res.status}`);
  return res.json();
}

// Routing rules management

export async function getRoutingRules(): Promise<RoutingRulesConfig> {
  const res = await fetch(`${BASE}/routing/rules`);
  if (!res.ok) throw new Error(`Failed to fetch routing rules: ${res.status}`);
  return res.json();
}

export async function createRoutingRule(rule: Omit<RoutingRule, "enabled"> & { enabled?: boolean }): Promise<RoutingRule> {
  const res = await fetch(`${BASE}/routing/rules`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(rule),
  });
  if (!res.ok) throw new Error(`Failed to create routing rule: ${res.status}`);
  return res.json();
}

export async function updateRoutingRule(index: number, patch: Partial<RoutingRule>): Promise<RoutingRule> {
  const res = await fetch(`${BASE}/routing/rules/${index}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(patch),
  });
  if (!res.ok) throw new Error(`Failed to update routing rule: ${res.status}`);
  return res.json();
}

export async function deleteRoutingRule(index: number): Promise<void> {
  const res = await fetch(`${BASE}/routing/rules/${index}`, {
    method: "DELETE",
  });
  if (!res.ok) throw new Error(`Failed to delete routing rule: ${res.status}`);
}

export async function setRoutingMode(
  mode: "user-defined" | "auto" | "manual",
  rulesFirst?: boolean,
): Promise<{ mode: string; rules_first: boolean }> {
  const res = await fetch(`${BASE}/routing/mode`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      mode,
      ...(rulesFirst !== undefined ? { rules_first: rulesFirst } : {}),
    }),
  });
  if (!res.ok) throw new Error(`Failed to set routing mode: ${res.status}`);
  return res.json();
}

export async function testRoutingRules(message: string, context?: Record<string, any>): Promise<TestRoutingResult> {
  const res = await fetch(`${BASE}/routing/test`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ message, context }),
  });
  if (!res.ok) throw new Error(`Failed to test routing rules: ${res.status}`);
  return res.json();
}

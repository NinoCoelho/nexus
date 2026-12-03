// API client for the cost-tracking surface (server/routes/costs.py).
// All endpoints read from the CostTracker tables in the sessions DB.

import { BASE } from "./base";

/** One aggregation bucket — "YYYY-MM-DD" for daily, "YYYY-MM" for monthly. */
export interface CostPeriod {
  period: string;
  total_cost: number;
  session_count: number;
  input_tokens: number;
  output_tokens: number;
}

/** Aggregated spend for one bot/project. */
export interface BotCost {
  project_id: string;
  total_cost: number;
  session_count: number;
  input_tokens: number;
  output_tokens: number;
}

/** Per-session spend (also used for the top-sessions listing). */
export interface SessionCost {
  session_id: string;
  input_cost: number;
  output_cost: number;
  total_cost: number;
  input_tokens: number;
  output_tokens: number;
  model: string;
}

export async function getTotalCost(): Promise<{ total_cost: number }> {
  const res = await fetch(`${BASE}/costs/total`);
  if (!res.ok) throw new Error(`Failed to fetch total cost: ${res.status}`);
  return res.json();
}

export async function getDailyCost(days = 14): Promise<{ periods: CostPeriod[] }> {
  const res = await fetch(`${BASE}/costs/daily?days=${days}`);
  if (!res.ok) throw new Error(`Failed to fetch daily costs: ${res.status}`);
  return res.json();
}

export async function getMonthlyCost(months = 12): Promise<{ periods: CostPeriod[] }> {
  const res = await fetch(`${BASE}/costs/monthly?months=${months}`);
  if (!res.ok) throw new Error(`Failed to fetch monthly costs: ${res.status}`);
  return res.json();
}

export async function getBotsCost(): Promise<{ bots: BotCost[] }> {
  const res = await fetch(`${BASE}/costs/bots`);
  if (!res.ok) throw new Error(`Failed to fetch bot costs: ${res.status}`);
  return res.json();
}

export async function getTopSessionsCost(
  limit = 10,
  projectId?: string,
): Promise<{ sessions: SessionCost[] }> {
  const q = new URLSearchParams({ limit: String(limit) });
  if (projectId) q.set("project_id", projectId);
  const res = await fetch(`${BASE}/costs/top-sessions?${q}`);
  if (!res.ok) throw new Error(`Failed to fetch top sessions: ${res.status}`);
  return res.json();
}

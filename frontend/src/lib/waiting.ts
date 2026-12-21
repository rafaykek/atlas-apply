import { agentLabel } from "@/lib/enums";

/**
 * Plain-language versions of why a task waits. The backend stores the reason a task deferred itself
 * (app/llm/client.py `check_budget`, the Claude Code backend); several daily caps can be named at once,
 * joined by "; ".
 */
export interface WaitingExplanation {
  /** One sentence per reason. */
  text: string;
  /** A budget is in the way: raising it in Settings → Budgets resumes the work right away. */
  budget: boolean;
}

const usd = (s: string) => `$${s}`;

function explainOne(reason: string): { text: string; budget: boolean } {
  let m = reason.match(/^daily LLM budget \$([\d.]+) reached for background work \(\$([\d.]+) kept for preparing applications\)$/);
  if (m) return { text: `Background agents have used their share of today's Claude budget (${usd(m[1])}); ${usd(m[2])} is kept for preparing applications.`, budget: true };
  m = reason.match(/^daily LLM budget \$([\d.]+) reached$/);
  if (m) return { text: `Today's Claude budget (${usd(m[1])}) is used up.`, budget: true };
  m = reason.match(/^monthly LLM budget \$([\d.]+) reached$/);
  if (m) return { text: `This month's Claude budget (${usd(m[1])}) is used up.`, budget: true };
  m = reason.match(/^(\w+) daily budget \$([\d.]+) reached$/);
  if (m) return { text: `The ${agentLabel(m[1])} agent's own daily cap (${usd(m[2])}) is used up.`, budget: true };
  if (/plan usage limit/i.test(reason)) return { text: "Your Claude plan's usage limit was reached; Atlas Apply resumes once it resets.", budget: false };
  if (/claude is busy/i.test(reason)) return { text: "Claude was busy; Atlas Apply tries again shortly.", budget: false };
  return { text: reason.charAt(0).toUpperCase() + reason.slice(1).replace(/\.?$/, "."), budget: false };
}

export function explainWaiting(reason: string | null | undefined): WaitingExplanation | null {
  if (!reason) return null;
  // Only budget caps are joined with "; " — other reasons may contain it themselves ("…reached; resuming after…").
  if (!/budget \$[\d.]+ reached/.test(reason)) return explainOne(reason);
  const parts = reason.split("; ").filter(Boolean).map(explainOne);
  return { text: parts.map((p) => p.text).join(" "), budget: parts.some((p) => p.budget) };
}

/** What the budget figures are (app/core/settings_store.py BudgetPrefs): estimates, not charges. */
export const BUDGET_NOTE = "Budgets are API-price estimates of how much of your Claude plan Atlas Apply uses, not charges.";

import type { HealthProblem } from "@/types/health";

const SEVERITY_ORDER = { critical: 0, error: 1, warning: 2, info: 3 } as const;
const SOURCE_ORDER = { registry: 0, config: 1, stream: 2 } as const;

/** critical first, then errors, warnings and info; within a severity by source, then scope */
export function sortHealthProblems(problems: HealthProblem[]): HealthProblem[] {
  return [...problems].sort(
    (a, b) =>
      SEVERITY_ORDER[a.severity] - SEVERITY_ORDER[b.severity] ||
      SOURCE_ORDER[a.source] - SOURCE_ORDER[b.source] ||
      (a.scope ?? "").localeCompare(b.scope ?? ""),
  );
}

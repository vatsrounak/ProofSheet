import type { Download, Report, ResultEntry } from "./types";

export const XLSX_MIME =
  "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet";

export const POLICY_LABELS: Record<string, string> = {
  discount_cap: "Discount cap",
  margin_floor: "Margin floor",
};

export function policyResults(report: Report): ResultEntry[] {
  return report.results.filter((r) => r.kind === "policy");
}

export function divisionResult(report: Report): ResultEntry | undefined {
  return report.results.find((r) => r.kind === "defined");
}

export interface DealView {
  seats: number | null;
  annualBilling: boolean | null;
  referral: boolean | null;
  quote: string | null;
  discount: string | null;
  margin: string | null;
}

export interface TraceNode {
  cell: string;
  label: string;
  value: string;
  breach?: boolean;
}

export interface ProofBlock {
  label: string;
  code: string;
}

function bool(v: number | boolean | undefined): boolean | null {
  return typeof v === "boolean" ? v : null;
}

/** Seats B4, annual billing B5, referral B6; quote B19, discount B20, margin B21. */
export function dealView(entry: ResultEntry): DealView | null {
  const w = entry.witness;
  if (!w) return null;
  const seats = w.inputs["B4"];
  return {
    seats: typeof seats === "number" ? seats : null,
    annualBilling: bool(w.inputs["B5"]),
    referral: bool(w.inputs["B6"]),
    quote: w.display["B19"] ?? null,
    discount: w.display["B20"] ?? null,
    margin: w.display["B21"] ?? null,
  };
}

/** Ordered formula cell-chain trace for the witness without duplicating rendered values. */
export function cellTrace(entry: ResultEntry): TraceNode[] {
  const w = entry.witness;
  if (!w) return [];
  const nodes: TraceNode[] = [];
  if (entry.kind === "defined" || w.undefined_cell) {
    const target = w.undefined_cell ?? "B24";
    const val = w.display[target] ?? "undefined";
    nodes.push({ cell: target, label: "Division result", value: val, breach: true });
    return nodes;
  }
  if (w.display["B19"]) {
    nodes.push({ cell: "B19", label: "Quoted price", value: w.display["B19"] });
  }
  if (w.display["B20"]) {
    nodes.push({
      cell: "B20",
      label: "Discount",
      value: w.display["B20"],
      breach: entry.check_id === "discount_cap",
    });
  }
  if (w.display["B21"]) {
    nodes.push({
      cell: "B21",
      label: "Gross margin",
      value: w.display["B21"],
      breach: entry.check_id === "margin_floor",
    });
  }
  return nodes;
}

/** Available Z3 SMT-LIB scripts returned by the backend for this check. */
export function proofBlocks(entry: ResultEntry): ProofBlock[] {
  const blocks: ProofBlock[] = [];
  if (entry.witness?.smtlib_witness) {
    blocks.push({ label: "Counterexample query (SAT)", code: entry.witness.smtlib_witness });
  }
  if (entry.witness?.smtlib_below) {
    blocks.push({ label: "Minimality proof (UNSAT below)", code: entry.witness.smtlib_below });
  }
  if (entry.smtlib_proof) {
    blocks.push({ label: "Policy proof (UNSAT)", code: entry.smtlib_proof });
  }
  return blocks;
}

/** True only when Calc actually ran for this check and every available cell matched. */
export function calcAgreement(entry: ResultEntry): boolean {
  const r = entry.replay;
  if (!r || r.recalculated_path === null || r.calc_unavailable_reason !== null) return false;
  if (r.mismatches.length > 0) return false;
  const cells = Object.values(r.cells);
  if (cells.some((c) => c.outcome === "mismatch" || c.outcome === "calc_unavailable")) return false;
  return cells.some((c) => c.outcome === "match");
}

export function downloadsFor(entry: ResultEntry, downloads: Download[]): Download[] {
  const stem = `${entry.check_id}_witness`;
  return downloads.filter((d) => d.filename === `${stem}.xlsx` || d.filename === `${stem}_recalc.xlsx`);
}

export function dataUrl(d: Download): string {
  return `data:${XLSX_MIME};base64,${d.content_base64}`;
}

export type Verdict =
  | "Violation found"
  | "Verified for the stated inputs"
  | "Unable to verify";

export interface WitnessJSON {
  inputs: Record<string, number | boolean>;
  cells: Record<string, string | boolean | null>;
  display: Record<string, string>;
  violation_kind: string;
  undefined_cell: string | null;
  minimal: boolean;
  minimality_reason: string | null;
  smtlib_witness?: string | null;
  smtlib_below?: string | null;
}

export interface ReplayCell {
  outcome: "match" | "mismatch" | "z3_unavailable" | "calc_unavailable";
  reason: string | null;
}

export interface ReplayJSON {
  witness_path: string;
  recalculated_path: string | null;
  calc_unavailable_reason: string | null;
  cells: Record<string, ReplayCell>;
  mismatches: string[];
  cone_mismatches: string[];
  unavailable: string[];
}

export interface ResultEntry {
  check_id: string;
  kind: "policy" | "defined" | "preserve";
  rule: string;
  verdict: Verdict;
  reason: string | null;
  affected_cell: string | null;
  witness: WitnessJSON | null;
  replay: ReplayJSON | null;
  smtlib_proof?: string | null;
  timeout_ms?: number | null;
}

export interface Report {
  workbook: { name: string; sha256: string };
  domain: string;
  warnings: string[];
  replay: { requested: boolean; available: boolean | null; reason: string | null };
  results: ResultEntry[];
  timeout_ms?: number | null;
  ruleset?: { name: string } | null;
}

export interface Download {
  filename: string;
  content_base64: string;
}

export interface VerifyResponse {
  report: Report;
  downloads: Download[];
}

export type VerifyInput =
  | { kind: "file"; file: File }
  | { kind: "sample"; sample: SampleId };

export type SampleId = "original" | "cap-only" | "repaired";

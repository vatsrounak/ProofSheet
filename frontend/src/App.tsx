import { useRef, useState } from "react";
import { verify } from "./api";
import {
  POLICY_LABELS,
  calcAgreement,
  cellTrace,
  dataUrl,
  dealView,
  divisionResult,
  downloadsFor,
  policyResults,
  proofBlocks,
} from "./model";
import type { Download, Report, ResultEntry, SampleId, VerifyInput, VerifyResponse } from "./types";

const SAMPLES: { id: SampleId; label: string; step: string; caption: string }[] = [
  { id: "original", label: "Original", step: "01", caption: "Unbounded discount stack" },
  { id: "cap-only", label: "Cap-only", step: "02", caption: "Capped discount, margin still fails" },
  { id: "repaired", label: "Repaired", step: "03", caption: "Both policies proven across domain" },
];

function yesNo(v: boolean | null): string {
  return v === null ? "n/a" : v ? "Yes" : "No";
}

function verdictClass(v: string): string {
  if (v === "Violation found") return "violation";
  if (v === "Unable to verify") return "unable";
  return "verified";
}

function DealTrace({ entry }: { entry: ResultEntry }) {
  const d = dealView(entry);
  if (!d) return null;
  const trace = cellTrace(entry);
  return (
    <div className="xray-panel" aria-label="Failing deal">
      <div className="xray-label">Failing Deal Inputs</div>
      <dl className="deal">
        <div>
          <dt><span className="cell-ref">B4</span> Seats</dt>
          <dd data-testid="deal-seats">{d.seats ?? "n/a"}</dd>
        </div>
        <div>
          <dt><span className="cell-ref">B5</span> Annual billing</dt>
          <dd>{yesNo(d.annualBilling)}</dd>
        </div>
        <div>
          <dt><span className="cell-ref">B6</span> Referral</dt>
          <dd>{yesNo(d.referral)}</dd>
        </div>
      </dl>
      {trace.length > 0 && (
        <div className="cell-chain" aria-label="Formula cell trace">
          <div className="xray-label">Evaluated Cell Trace</div>
          <div className="chain-nodes">
            {trace.map((node, idx) => (
              <div key={node.cell} className="chain-item">
                {idx > 0 && <span className="chain-arrow" aria-hidden="true">-&gt;</span>}
                <div className={`chain-node ${node.breach ? "breach" : ""}`}>
                  <span className="cell-ref">{node.cell}</span>
                  <span className="node-label">{node.label}</span>
                  <span className="node-value">{node.value}</span>
                </div>
              </div>
            ))}
          </div>
        </div>
      )}
    </div>
  );
}

function Replay({ entry }: { entry: ResultEntry }) {
  if (!entry.witness) return null;
  if (calcAgreement(entry)) {
    return (
      <p className="replay ok">
        Calc agreement: LibreOffice Calc recalculated this witness and matched.
      </p>
    );
  }
  const minimalityText = entry.witness.minimal
    ? "Proven minimal deal"
    : "Counterexample (minimality not proven)";
  return (
    <p className="replay z3-badge">
      <span className="status-dot" aria-hidden="true" />
      {minimalityText} · Z3 exact solver (Calc replay off)
    </p>
  );
}

function ProofDrawer({ entry }: { entry: ResultEntry }) {
  const blocks = proofBlocks(entry);
  const [copiedIdx, setCopiedIdx] = useState<number | null>(null);
  if (blocks.length === 0) return null;

  async function copy(code: string, idx: number) {
    try {
      await navigator.clipboard.writeText(code);
      setCopiedIdx(idx);
      window.setTimeout(() => setCopiedIdx((cur) => (cur === idx ? null : cur)), 1800);
    } catch {
      setCopiedIdx(null);
    }
  }

  return (
    <details className="proof-drawer">
      <summary>Inspect Z3 SMT-LIB Proof ({blocks.length})</summary>
      <div className="proof-list">
        {blocks.map((block, idx) => (
          <div key={block.label} className="proof-block">
            <div className="proof-header">
              <span>{block.label}</span>
              <button
                type="button"
                className="copy-btn"
                onClick={() => void copy(block.code, idx)}
              >
                {copiedIdx === idx ? "Copied" : "Copy SMT-LIB"}
              </button>
            </div>
            <pre className="proof-code"><code>{block.code}</code></pre>
          </div>
        ))}
      </div>
    </details>
  );
}

function Downloads({ entry, downloads }: { entry: ResultEntry; downloads: Download[] }) {
  const mine = downloadsFor(entry, downloads);
  if (mine.length === 0) return null;
  return (
    <ul className="downloads">
      {mine.map((d) => (
        <li key={d.filename}>
          <a className="download-btn" href={dataUrl(d)} download={d.filename}>
            Download {d.filename}
          </a>
        </li>
      ))}
    </ul>
  );
}

function Card({ entry, title, downloads }: { entry: ResultEntry; title: string; downloads: Download[] }) {
  const statusClass = verdictClass(entry.verdict);
  return (
    <section className={`card ${statusClass}`} data-testid={`check-${entry.check_id}`}>
      <div className="card-head">
        <div>
          <h3>{title}</h3>
          <p className="rule"><code>{entry.rule}</code></p>
        </div>
        <p className={`verdict-pill ${statusClass}`} data-testid={`verdict-${entry.check_id}`}>
          {entry.verdict}
        </p>
      </div>
      {entry.verdict === "Verified for the stated inputs" && (
        <p className="verified-note">
          Exhaustively proven across the declared input domain for this workbook revision.
        </p>
      )}
      {entry.verdict === "Unable to verify" && (
        <p className="unable-note">
          {entry.reason}
          {entry.affected_cell && <> (affected cell {entry.affected_cell})</>}
        </p>
      )}
      {entry.verdict === "Violation found" && entry.witness?.undefined_cell && (
        <p className="undefined-note">Undefined cell: {entry.witness.undefined_cell}</p>
      )}
      <DealTrace entry={entry} />
      <Replay entry={entry} />
      <ProofDrawer entry={entry} />
      <Downloads entry={entry} downloads={downloads} />
    </section>
  );
}

function SummaryStrip({ report }: { report: Report }) {
  const policies = policyResults(report);
  const violations = policies.filter((p) => p.verdict === "Violation found").length;
  const unable = policies.filter((p) => p.verdict === "Unable to verify").length;
  const allVerified = policies.length > 0 && violations === 0 && unable === 0;
  const badgeClass = violations > 0 ? "violation" : unable > 0 ? "unable" : "verified";
  const badgeText =
    violations > 0
      ? `${violations} Policy ${violations === 1 ? "Violation" : "Violations"}`
      : unable > 0
        ? `${unable} Unable to Verify`
        : allVerified
          ? `All ${policies.length} Policies Verified`
          : "Verification Complete";

  return (
    <div className="summary-strip">
      <div className="summary-top">
        <span className={`summary-badge ${badgeClass}`}>{badgeText}</span>
        <span className="summary-file">{report.workbook.name}</span>
      </div>
      <p className="meta">
        <span>SHA-256 <code>{report.workbook.sha256.slice(0, 12)}…</code></span>
        <span>Domain: <code>{report.domain}</code></span>
        {report.timeout_ms && <span>Solver cap: <code>{(report.timeout_ms / 1000).toFixed(0)}s</code></span>}
      </p>
    </div>
  );
}

export default function App() {
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [data, setData] = useState<VerifyResponse | null>(null);
  const [activeSample, setActiveSample] = useState<SampleId | null>(null);
  const fileRef = useRef<HTMLInputElement>(null);

  async function run(input: VerifyInput) {
    setLoading(true);
    setError(null);
    setData(null);
    setActiveSample(input.kind === "sample" ? input.sample : null);
    try {
      setData(await verify(input));
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setLoading(false);
    }
  }

  function onFile() {
    const file = fileRef.current?.files?.[0];
    if (file) void run({ kind: "file", file });
  }

  const report = data?.report;
  const division = report ? divisionResult(report) : undefined;

  return (
    <div className="shell">
      <main>
        <header className="hero">
          <div className="brand-row">
            <h1>
              ProofSheet <span className="brand-sub">by Aletric</span>
            </h1>
            <span className="engine-pill">Z3 SMT Formal Verifier</span>
          </div>
          <p className="hero-lead">
            Compile Excel pricing formulas into exact Z3 constraints. Prove discount caps and
            margin floors across every valid deal — or surface the minimal failing deal.
          </p>
        </header>

        <section className="control-panel">
          <label className="upload-zone">
            <span className="upload-title">Upload workbook (.xlsx)</span>
            <span className="upload-hint">Checks the Pricing worksheet with exact rational math</span>
            <input
              ref={fileRef}
              type="file"
              accept=".xlsx"
              aria-label="Upload workbook"
              disabled={loading}
              onChange={onFile}
            />
          </label>

          <div className="story-strip">
            <div className="story-header">Sample Revision Walkthrough</div>
            <div className="samples">
              {SAMPLES.map((s) => (
                <div
                  key={s.id}
                  className={`sample-step ${activeSample === s.id ? "active" : ""}`}
                >
                  <div className="step-meta">
                    <span className="step-num">{s.step}</span>
                    <button
                      type="button"
                      className={`sample-btn ${activeSample === s.id ? "active" : ""}`}
                      disabled={loading}
                      onClick={() => void run({ kind: "sample", sample: s.id })}
                    >
                      {s.label}
                    </button>
                  </div>
                  <p className="step-caption">{s.caption}</p>
                </div>
              ))}
            </div>
          </div>
        </section>

        {loading && (
          <div role="status" className="loading-panel">
            <span className="spinner" aria-hidden="true" />
            <span>Compiling formulas to Z3 SMT constraints and searching domain…</span>
          </div>
        )}

        {error && <p role="alert" className="error">{error}</p>}

        {!report && !loading && !error && (
          <section className="empty-state">
            <div className="empty-step">
              <span className="empty-num">01</span>
              <h3>Parse Workbook DAG</h3>
              <p>Extracts live Excel formulas from your Pricing sheet without relying on cached values.</p>
            </div>
            <div className="empty-step">
              <span className="empty-num">02</span>
              <h3>Solve with Z3 SMT</h3>
              <p>Encodes exact rational arithmetic across 1 to 5,000 seats, annual billing, and referral flags.</p>
            </div>
            <div className="empty-step">
              <span className="empty-num">03</span>
              <h3>Prove or Pinpoint</h3>
              <p>Returns a mathematical proof or a downloadable witness workbook with the minimal breach.</p>
            </div>
          </section>
        )}

        {report && data && (
          <div data-testid="results" className="results-wrap">
            <SummaryStrip report={report} />

            {report.warnings.length > 0 && (
              <ul className="warnings">
                {report.warnings.map((w) => <li key={w}>{w}</li>)}
              </ul>
            )}

            <div className="section-head">
              <h2>Pricing policies</h2>
              <span className="section-sub">Evaluated across all combinations in the declared domain</span>
            </div>
            <div className="cards">
              {policyResults(report).map((e) => (
                <Card
                  key={e.check_id}
                  entry={e}
                  title={POLICY_LABELS[e.check_id] ?? e.check_id}
                  downloads={data.downloads}
                />
              ))}
            </div>

            {division && (
              <div className="division-section">
                <div className="section-head">
                  <h2>Standalone division check</h2>
                  <span className="section-sub">Reported separately; this is not a pricing policy.</span>
                </div>
                <div className="cards single">
                  <Card entry={division} title="B24 division check" downloads={data.downloads} />
                </div>
              </div>
            )}
          </div>
        )}
      </main>
    </div>
  );
}

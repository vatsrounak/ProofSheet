import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import App from "./App";
import { calcAgreement } from "./model";
import type { ReplayJSON, ResultEntry, VerifyResponse } from "./types";

const witness = (inputs: Record<string, number | boolean>, display: Record<string, string>) => ({
  inputs, cells: {}, display, violation_kind: "policy_false",
  undefined_cell: null, minimal: true, minimality_reason: null,
});

function entry(over: Partial<ResultEntry>): ResultEntry {
  return {
    check_id: "discount_cap", kind: "policy", rule: "r", verdict: "Verified for the stated inputs",
    reason: null, affected_cell: null, witness: null, replay: null, ...over,
  };
}

function response(results: ResultEntry[], downloads: VerifyResponse["downloads"] = []): VerifyResponse {
  return {
    report: {
      workbook: { name: "w.xlsx", sha256: "abcdef0123456789" }, domain: "B4 in [1, 5000]",
      warnings: [], replay: { requested: false, available: null, reason: null }, results,
    },
    downloads,
  };
}

const failing = (id: string) =>
  entry({
    check_id: id, verdict: "Violation found",
    witness: witness({ B4: 101, B5: true, B6: true }, { B19: "$55.00", B20: "45.0%", B21: "11.2%" }),
  });

function mockFetch(body: unknown, status = 200) {
  const f = vi.fn().mockResolvedValue({ ok: status < 400, status, json: async () => body });
  vi.stubGlobal("fetch", f);
  return f;
}

afterEach(() => vi.unstubAllGlobals());

test("original sample shows both violations with the failing deal and a separate division check", async () => {
  const f = mockFetch(response(
    [failing("discount_cap"), failing("margin_floor"),
     entry({ check_id: "no_div_error_B24", kind: "defined", verdict: "Violation found",
       witness: { ...witness({ B4: 250, B5: false, B6: false }, { B24: "undefined" }), undefined_cell: "B24" } })],
    [{ filename: "discount_cap_witness.xlsx", content_base64: "QUJD" }],
  ));
  render(<App />);
  await userEvent.click(screen.getByRole("button", { name: "Original" }));
  await waitFor(() => expect(screen.getByTestId("results")).toBeInTheDocument());
  const body = f.mock.calls[0][1].body as FormData;
  expect(body.get("sample")).toBe("original");
  expect(screen.getByTestId("verdict-discount_cap")).toHaveTextContent("Violation found");
  expect(screen.getByTestId("verdict-margin_floor")).toHaveTextContent("Violation found");
  expect(screen.getAllByText("$55.00").length).toBe(2);
  expect(screen.getAllByText("11.2%").length).toBeGreaterThan(0);
  expect(screen.getByRole("link", { name: /discount_cap_witness.xlsx/ })).toHaveAttribute(
    "href", expect.stringContaining("base64,QUJD"));
  expect(screen.getByText("Standalone division check")).toBeInTheDocument();
  expect(screen.getByTestId("check-no_div_error_B24")).toHaveTextContent("Undefined cell: B24");
  expect(screen.queryByText(/Calc agreement/)).not.toBeInTheDocument();
  expect(screen.getAllByText(/Z3 exact solver/).length).toBe(3);
});

test("repaired shows verified verdicts", async () => {
  mockFetch(response([entry({}), entry({ check_id: "margin_floor" })]));
  render(<App />);
  await userEvent.click(screen.getByRole("button", { name: "Repaired" }));
  await waitFor(() => expect(screen.getByTestId("verdict-margin_floor")).toHaveTextContent("Verified for the stated inputs"));
  expect(screen.queryByText("Standalone division check")).not.toBeInTheDocument();
});

test("upload posts the file", async () => {
  const f = mockFetch(response([entry({})]));
  render(<App />);
  const file = new File(["x"], "book.xlsx");
  await userEvent.upload(screen.getByLabelText("Upload workbook"), file);
  await waitFor(() => expect(screen.getByTestId("results")).toBeInTheDocument());
  expect((f.mock.calls[0][1].body as FormData).get("file")).toBeInstanceOf(File);
});

test("server error detail is shown", async () => {
  mockFetch({ detail: "Workbook has no Pricing sheet" }, 400);
  render(<App />);
  await userEvent.click(screen.getByRole("button", { name: "Cap-only" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Workbook has no Pricing sheet");
});

test("calcAgreement only when Calc ran and matched", () => {
  const replay = (over: Partial<ReplayJSON>): ReplayJSON => ({
    witness_path: "a.xlsx", recalculated_path: "a_recalc.xlsx", calc_unavailable_reason: null,
    cells: { B19: { outcome: "match", reason: null } }, mismatches: [], cone_mismatches: [], unavailable: [], ...over,
  });
  expect(calcAgreement(entry({ replay: replay({}) }))).toBe(true);
  expect(calcAgreement(entry({ replay: null }))).toBe(false);
  expect(calcAgreement(entry({ replay: replay({ recalculated_path: null, calc_unavailable_reason: "no soffice",
    cells: { B19: { outcome: "calc_unavailable", reason: "x" } } }) }))).toBe(false);
  expect(calcAgreement(entry({ replay: replay({ cells: { B19: { outcome: "mismatch", reason: null } }, mismatches: ["B19"] }) }))).toBe(false);
});

test("renders the published original sample response", async () => {
  const { readFileSync } = await import("node:fs");
  const real = JSON.parse(readFileSync("../backend/web/sample_response_original.json", "utf8"));
  mockFetch(real);
  render(<App />);
  await userEvent.click(screen.getByRole("button", { name: "Original" }));
  await waitFor(() => expect(screen.getByTestId("results")).toBeInTheDocument());
  expect(screen.getAllByTestId("deal-seats").map((e) => e.textContent)).toEqual(["101", "101", "250"]);
  expect(screen.getAllByRole("link").length).toBe(3);
  expect(screen.queryByText(/Calc agreement/)).not.toBeInTheDocument();
});

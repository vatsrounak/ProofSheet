# Z3 compilation of dependency cones with definedness tracking

Task 4 adds `compile_cone`, which turns a checkable cone into exact Z3 terms. Each term carries a value and a separate `defined` flag, so Excel errors (division by zero) are tracked independently of values. It also adds `evaluate_at` for witness replay, `capture_query` for SMT-LIB text, and an independent Fraction oracle in `backend/tests/oracle.py` for differential tests. The approach matches design Component 4: formula cells get fresh `cell_<prefix><ref>` and `def_<prefix><ref>` constants tied to their expressions by assertions, and only mapped inputs are symbolic. All 320 tests pass, and the three checkpoints reproduce (101 seats gives 5500/4500/1120; B24 at 250 is undefined unguarded and 0 guarded; blocked cones raise `CompileError` naming the first blocker).

Watch for: (1) the default `prefix=""` lets two revisions compiled into one solver silently merge into one set of cells (confirmed); (2) the Property 1 generator almost never produces an Excel error, so the error path is barely covered by the differential test (confirmed, 1 of 200); (3) `evaluate_at` silently accepts wrong-sort, out-of-domain or missing pins (confirmed).

**Verdict**: NEEDS_CHANGES

## High-level view

The core compiler follows the spec, and I found no case where a defined value hides an error (IF condition and nested IF definedness included).

The risk is at the edges the later preservation and policy tasks will rely on. Revision isolation depends on the caller remembering a prefix, with no guard, and the prefix has no separator. `evaluate_at` is lenient where the replay path needs it strict.

The tests are good on unit rules and the definedness property. The compiler-versus-oracle property is weak where it matters most, because generated formulas almost never reach an error. The oracle is independent in code but shares every semantic decision with the compiler, so a shared misreading of Excel would pass.

<details>
<summary>Issues (8)</summary>

1. **Prefix defaults to empty (medium, confirmed)**: `compile_cone` called twice with `prefix=""` on different workbooks yields identical `cell_D1`/`def_D1` constants, and the combined assertions are unsat. Preservation would then "verify" nothing. Make `prefix` required when more than one compile shares a solver, or have the caller assert distinct prefixes.
2. **Prefix has no separator (low, confirmed)**: `cell_` + `X` + `B1` and `cell_` + `` + `XB1` both give `cell_XB1` (probe showed `.eq()` true). Emit `cell_{prefix}__{ref}` or reject prefixes not ending in `_`.
3. **Property 1 barely reaches errors (medium, confirmed)**: across 200 derandomized scenarios only 1 target value is an `OracleError` and 25 contain `/`. Bias denominators to `(B4-k)` with seats drawn equal to `k`, or add `@example`s, so error agreement is tested in the differential test.
4. **Property 1 omits coercion paths (low, confirmed by reading `expr_strategies`)**: no Bool operands in arithmetic, no numeric IF conditions, no blank references. These are only covered by hand-written expectations in `test_z3_compile.py`. Add them to the generator.
5. **`evaluate_at` input validation (low, confirmed)**: `B4=True`, `B5=1`, a missing `B6` pin and `B4=99999` (outside 1..5000) all return a value without error. Reject non-matching sorts, missing mapped inputs and out-of-domain seats, since a replayed witness must be a real domain point.
6. **Undefined values are unconstrained but not poisoned (informational, confirmed)**: with `IF(B5,1/(B4-1),2)`, `cell_D1 < 0` is sat with `def_D1` false. Correct by design, but Task 5/6 policy queries must always conjoin `Not(defined)` handling, or an undefined cell can yield a spurious violation witness. Add a policy-layer test.
7. **Shared semantic assumptions in oracle and compiler (possible)**: unary plus on a Boolean (`=+B5` compiles to numeric 1; Excel returns TRUE), blank-as-0, Bool ordering, MIN/MAX Boolean rejection. The first is per the spec text but differs from Excel in display only, never in a check that mixes sorts, because mixed comparisons are rejected. Replay in LibreOffice (not installed here, so not run) should cover `=+B5`.
8. **Captured SMT-LIB omits the timeout (low, confirmed)**: `to_smt2()` has no timeout or logic setting, so a Z3 binary replay can run unbounded. Note this in the Proof Receipt or prepend a `(set-option :timeout 3000)` line.

</details>

<details>
<summary>Details</summary>

## Revision isolation depends on an optional prefix

Input constants are named by bare cell (`B4`) so two compiles share them, which is what preservation needs. Formula cells are `cell_<prefix><ref>`. With the default empty prefix, compiling rev1 and rev2 into one solver makes `cell_D1` the same constant in both, so assertions that should differ become contradictory. The probe (`=B4+1` vs `=B4+2`, both prefix `""`) returned unsat. `test_prefix_shares_inputs_and_separates_cells` only exercises distinct prefixes, so nothing catches the default. The missing separator is a smaller version of the same problem: prefix `X` with `B1` and prefix `` with `XB1` produce the same name and compare equal. Neither bites with the documented `a_`/`b_` style, but the failure is silent and looks like a successful check.

## Conservative rejects

Mixed-sort comparison, mixed-sort IF branches, 2-argument IF with a numeric branch, Boolean in MIN/MAX, and a text literal in an untaken branch all raise `CompileError`. They can only produce Unable to verify, never a false Verified. Excel accepts several of these (for example `IF(c,B5,1)`), so later milestones may see more Unable to verify than Excel users expect.

## Witness replay and SMT-LIB capture

`capture_query` returns `solver.to_smt2()`, which lists the current assertions with declarations, so calling it before `pop()` includes the scoped violation. `test_capture_scope.py` proves this by replaying the text in a fresh solver and by showing the post-pop text fails the same check. This directly covers Requirement 4.7. The text has `let` bindings and no timeout, which is acceptable for replay but the receipt should say the 3 s limit is external.

`evaluate_at` uses a fresh 3 s solver and raises `RuntimeError` on non-sat, including the solver's reason, so the caller can map it to Unable to verify. It does not validate pins (issue 5).

## Oracle independence and test strength

`oracle.py` imports nothing from `backend.compiler` or z3 and has its own tokenizer, parser and evaluator, so implementation bugs are independent. Semantics are not: both sides coerce Booleans the same way, treat blanks as 0, and reject the same constructs, so a shared misreading of Excel would pass. The z3-safety steering file requires LibreOffice replay for this reason; it is not yet present and soffice is not installed in this environment.

`test_definedness_property.py` is stronger than the Property 1 test: about 3% of sampled points are errors (23 of 768), it has targeted branch-aware, MIN/MAX and condition-undefined properties, and asserts the guarded B24 is defined over the whole domain and the unguarded one is undefined only at 250.

</details>

<details>
<summary>File map</summary>

- `backend/compiler/z3_compile.py`: new Z3 compiler, `evaluate_at`, `capture_query`, `new_solver`
- `backend/tests/oracle.py`: new independent Fraction evaluator
- `backend/tests/test_z3_compile.py`: unit tests per rule, shifted-workbook and checkpoint tests
- `backend/tests/test_compiler_oracle_property.py`: Property 1 generator and fixture agreement
- `backend/tests/test_definedness_property.py`: Property 5 and domain-wide definedness checks
- `backend/tests/test_capture_scope.py`: SMT-LIB scope capture and replay
- `.kiro/specs/excel-z3-compiler/tasks.md`, `tasks.meta.json`: task status updates (tracked, modified)

Full change: untracked files, review directly with `git status`.

</details>

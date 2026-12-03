# Dependency-graph cones for the Excel-to-Z3 compiler (Task 3)

Adds `backend/compiler/depgraph.py` (graph build, per-target cone, cycle and unsupported reporting) and `backend/tests/test_depgraph.py` (68 passing tests). The cone walk stops at mapped inputs and literals, finds cycles with an iterative Tarjan pass restricted to the cone, and orders cells with a deterministic `(row, column)` Kahn pass. The user-required cases are covered: B24 depends only on B4, the circular fixture reports the B18/B19 cycle, and the unsupported B19 blocks the pricing checks while B24 stays checkable.

Watch for: (1) an absent mapped input cell is reported as `empty`, which the spec tells Task 4 to compile as constant 0 (confirmed); (2) `missing` flags any text or error literal in the cone, including one only in an untaken IF branch, which is stricter than the design (confirmed); (3) a target cell that does not exist reports `checkable == True` with an empty order (confirmed).

**Verdict**: NEEDS_CHANGES

## High-level view

The `empty` handling does not account for inputs. An input cell that is absent from the workbook is classed as an empty constant-0 cell, when it should be a symbolic variable. `ConeReport` also differs from the design: it adds an `empty` field, and `missing` has different semantics. The design file was not updated.

The tests prove the required cases and are not vacuous. They do not cover the edge cases that carry the two issues above.

<details>
<summary>Issues (6)</summary>

1. **Absent input reported as empty (medium, confirmed)** — `depgraph.py` L230: `empty` is computed from `seen` without excluding `input_cells`. With input `B4` absent, `cone_of` returns `empty=('B4',)` and `B4` is not in `order`. Exclude inputs from `empty` and keep them in `order`, or add a separate field. Add a test.
2. **`missing` is stricter than the design (medium, confirmed)** — L270-L276: any text or error literal in the cone sets `missing`. With `C1="abc"` and `D1=IF(B4>1,1,C1)`, the cone is blocked even though C1 is used only in a branch. The design says only text cells "in arithmetic" are missing, and the cone cannot see usage context. Either amend the design to state that every reference to a text or error literal blocks the check, or move this decision to Task 4, where the use context is known. Document the choice either way. An Unable to verify reason produced from this field must name the cell.
3. **Nonexistent target is checkable (low-medium, confirmed)** — `cone_of(g, "Z9", frozenset())` returns `checkable=True`, `order=()` and `empty=('Z9',)`. A misconfigured target would pass this stage. Make a non-input target absent from the sheet non-checkable, for example by treating it as missing.
4. **Design and report drift (low, confirmed)** — design.md Component 3 lists `ConeReport` without `empty`, `checkable` or `first_blocker`. Its `missing` comment says "empty or text". Update the design so Task 4 and the Unable to verify reasons rely on one definition.
5. **Input holding a formula is silently accepted (low, likely)** — L13-L15 and the `c not in input_cells` filters leave this to the ruleset validator. The test `test_cone_stops_at_input_cell_even_if_it_holds_a_formula` fixes this behavior. Confirm that the Task 2 validator rejects such a ruleset. Otherwise a formula in an input cell is ignored without notice.
6. **Test gaps (low, confirmed)** — There are no tests for: an absent input, a text literal in an untaken IF branch, an error-value literal, a Boolean literal, an unsupported cell inside a cycle, or a cycle reached from a target outside it, with `order` asserted. Add them alongside fixes 1-3.

</details>

<details>
<summary>Details</summary>

## Absent inputs fall into the "empty means 0" path

`cone_of` computes `empty` as every reached cell with no entry in `graph.cells`. Inputs are not excluded. A mapped input that is blank in a workbook revision (for example a revision that clears B6) therefore appears as `empty=('B6',)` and is missing from `order`. The documented rule tells Task 4 to compile `empty` cells as 0. The compiler would then check the policy with the flag fixed at 0 instead of the whole declared domain. It could report "Verified for the stated inputs" over a domain smaller than the declared one. This is a soundness risk for the verdict. Running it on `D1 = B4 + 1` with input `B4` absent gave `order=('D1',)` and `empty=('B4',)`.

## `missing` does not see usage

The cone is a reference graph. It does not know whether a text literal sits in arithmetic, an IF condition, or a branch. The module docstring says "referenced where a value is needed", but the code blocks on any reference. This fails safe, since the result is Unable to verify rather than a false pass. It is also stricter than Requirement 3 and the design comment, and a user could see a blocked check for a cell that is never evaluated. Boolean literals pass, which matches the docstring. Error literals block, which is correct when the cell is evaluated and over-conservative when it is not.

## Target not present in the sheet

If the target is neither an input nor a cell in the workbook, the walk records it in `empty` and returns an empty, checkable cone. A policy whose target cell is misspelled or cleared in a revision would pass this stage, and the check has to catch it later. Only a target that is an input is legitimately a leaf.

## What the tests prove

The required cases are proven by non-vacuous assertions (exact `order`, exact cycle tuple, exact unsupported cell list, and whole-`ConeReport` equality before and after editing B24). `assert_topological` skips pairs inside the same cycle, so no test checks that cycle cells stay contiguous in `order`.

</details>

<details>
<summary>File map</summary>

- `backend/compiler/depgraph.py`: new; graph build, SCC cycles, cone order, `ConeReport`.
- `backend/tests/test_depgraph.py`: new; fixture-based and synthetic-workbook tests.

Both files are untracked, so there is no git diff to point to. Review the files directly.

</details>

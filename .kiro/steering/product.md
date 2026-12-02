---
inclusion: always
---

# ProofSheet by Aletric

ProofSheet helps RevOps and deal-desk leads check Excel pricing workbooks before releasing a revision. A user uploads an .xlsx, reviews proposed policy checks, replays a violating deal in the workbook grid, and inspects the active formula path in Logic X-Ray. Auto-Heal proposes a formula repair. The user can export the checked workbook and a Proof Receipt after approval.

The LLM proposes structured rules and formula edits. The application validates both. The user confirms the exact cell, comparison, and threshold for a translated rule. Z3 determines whether a violation exists.

Use three primary verdicts: Violation found, Verified for the stated inputs, and Unable to verify. A verified result identifies the workbook revision, rule, and input domain.

Use one enterprise pricing workbook for the demo, with three revisions. At 101 seats, annual billing, with a referral, the original quote has 11.2% gross margin. Capping the discount at 40% raises margin to 18.6%, which still fails the 20% floor. The repaired revision reaches 20.0% on that deal. Verify both pricing policies across the declared domain before approving the repair. Preserve the quoted prices of deals that already satisfied both policies.

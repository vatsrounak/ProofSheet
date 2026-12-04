# ProofSheet demo script

Use the [live ProofSheet app](https://proofsheet.aletric.com/). The walkthrough runs about 2 minutes and 36 seconds.

| Time | On screen | Narration |
| --- | --- | --- |
| 0:00 to 0:26 | Show the live app, upload control, and three sample buttons. | "ProofSheet is a release check for Excel pricing workbooks. Upload a workbook that follows the pricing template or pick a sample revision." |
| 0:26 to 0:48 | Click **Original** and show the two violations. | "At 101 seats with annual billing and a referral, the workbook quotes $55.00 per seat. The 45.0% discount and 11.2% gross margin violate both pricing rules." |
| 0:48 to 1:09 | Show the domain and **Proven minimal deal** badge. | "The input domain covers 20,000 allowed deals. Z3 proves that neither pricing rule can fail at a smaller seat count in this workbook." |
| 1:09 to 1:29 | Open the proof drawer, copy the query, and show B24. | "One query reproduces the counterexample. The other proves that a smaller violating deal is impossible for the discount rule. The separate B24 check returns a division error at 250 seats." |
| 1:29 to 1:50 | Click **Cap-only** and show the split verdict. | "The discount cap holds, but the same deal still has an 18.6% margin against the 20% floor." |
| 1:50 to 2:01 | Click **Repaired** and show both pricing rules passing. | "This repaired revision passes both pricing policies across the full domain. The separate B24 check is still reported below." |
| 2:01 to 2:16 | Upload the original workbook and download the margin witness. | "The witness workbook contains the exact failing inputs. In the download, B4 is 101 and B5 and B6 are both true." |
| 2:16 to 2:36 | Show Kiro specs, steering, and hook evidence, then the app address. | "Kiro specs and steering defined the proof requirements. Parallel agents built the engine, browser, and tests. The verdict hook reran pricing regressions, and the backend suite passed 1,002 tests." |

## Notes for the presenter

- Do not claim Auto-Heal, natural-language rules, MCP, or OpenAI; they are not implemented.
- Do not show Calc agreement in the web demo; the web flow does not run Calc.
- General behavior: ProofSheet returns a violating deal. The verification result records whether Z3 proved it is the smallest, and the browser tags it "Proven minimal deal" or "Counterexample (minimality not proven)". The 101-seat claim is specific to the original fixture.
- Numbers above come from `python -m backend.compiler verify` on the fixtures. Check them against the live UI before recording.
- Useful screenshots show the original, cap-only, and repaired verdicts and the downloaded witness.

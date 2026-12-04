# ProofSheet demo script (DRAFT, target 2:40)

Placeholders in `[PLACEHOLDER: ...]` need real values. Rehearse against the deployed URL before recording: [PLACEHOLDER: deployed URL].

| Time | On screen | Narration |
| --- | --- | --- |
| 0:00 to 0:15 | Title card: ProofSheet by Aletric. [PLACEHOLDER: presenter name] | "Pricing workbooks get released after a few spot checks. ProofSheet checks the policy across every allowed deal." |
| 0:15 to 0:35 | Browser UI, empty state. Point at upload and the three sample buttons. | "Upload a pricing workbook or pick one of three revisions. The domain is 1 to 5,000 seats, annual billing yes or no, referral yes or no." |
| 0:35 to 1:05 | Click **original**. Show the failing deal and open the Z3 proof drawer. | "Both policies fail. The smallest violating deal for this fixture is 101 seats, annual billing, with a referral. The quote is $55.00 per seat, a 45.0% discount against a 40% cap, and an 11.2% margin against a 20% floor. You can inspect the exact solver query here." |
| 1:05 to 1:15 | Show the B24 check section. | "This standalone division, 100 divided by seats minus 250, is reported separately. It breaks at 250 seats." |
| 1:15 to 1:45 | Click **cap-only**. | "Capping the discount fixes the discount policy. Verified for the stated inputs. The margin is 18.6% at the same deal, still under 20%. A partial fix is not a pass." |
| 1:45 to 2:10 | Click **repaired**. | "The repaired revision passes both pricing policies across the whole domain. The verdict names what was checked: the workbook, the rule, and the input domain." |
| 2:10 to 2:30 | Upload a workbook from disk, then click a witness download. Open the downloaded workbook. | "Upload your own `.xlsx`. For a violation you can download a copy of the workbook with the failing deal filled in, and replay the Z3 query yourself." |
| 2:30 to 2:40 | Closing card with URL and repository. [PLACEHOLDER: URLs] | "Built with Kiro specs, steering, parallel agents, and a verdict hook. Auto-Heal and natural-language rules are next." |

## Notes for the presenter

- Do not claim Auto-Heal, natural-language rules, MCP, or OpenAI; they are not implemented.
- Do not show Calc agreement in the web demo; the web flow does not run Calc.
- General behavior: ProofSheet returns a violating deal. The verification result records whether Z3 proved it is the smallest, and the browser tags it "Proven minimal deal" or "Counterexample (minimality not proven)". The 101-seat claim is specific to the original fixture.
- Numbers above come from `python -m backend.compiler verify` on the fixtures. Check them against the live UI before recording.
- Screenshot slots: [PLACEHOLDER: original], [PLACEHOLDER: cap-only], [PLACEHOLDER: repaired], [PLACEHOLDER: witness download].

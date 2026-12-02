---
inclusion: fileMatch
fileMatchPattern: "backend/compiler/**/*.py"
---

# Formula compiler and solver rules

Use symbolic variables for explicitly mapped input cells. Treat other supported literal cells as constants. The first compiler milestone supports numeric and Boolean literals, same-sheet references, arithmetic, comparisons, IF, MIN, and MAX.

Use integer sorts for counts, Boolean sorts for flags, and exact rational arithmetic for supported numeric expressions. Preserve exact witness values.

Check that the declared domain is satisfiable before checking a policy. Use a three-second timeout per solver query. Map solver unknown to Unable to verify and retain the solver's reason.

Track when a division executes. Check whether its denominator can be zero on an active branch. A policy can pass only when its target output is defined across the declared domain and Z3 finds no violation.

Test the compiler against an independently written evaluator. Replay representative solver witnesses in LibreOffice Calc, including the transition from 100 to 101 seats and the 250-seat division case.

# Correction loop metrics

Baseline taken 2026-12-13 at `bdd480947b77`. Latest taken 2026-12-13 at `bdd480947b77`.

| Metric | Baseline | Latest |
| --- | --- | --- |
| Corrections read | 1333 | 1333 |
| Corrections kept in the log | 740 | 740 |
| High signal corrections | 402 | 402 |
| Corrections converted (a check or an existing check covers the pattern) | 79/1333 (5%) | 79/1333 (5%) |
| Corrections whose pattern repeated | 629 | 629 |
| Revert rate (reverts on main / merged pull requests) | 0/292 (0%) | 0/292 (0%) |
| Review findings per agent pull request | 3.05 | 3.05 |
| Review findings a check could catch, per agent pull request | 0.23 | 0.23 |
| Agent pull requests with attached run output | 8/347 (2%) | 8/347 (2%) |
| Merged pull requests with CI result and gitleaks green at the head | 289/292 (98%) | 289/292 (98%) |
| AMW004 commit-sign-off: commits on main with no sign off | 98/327 (29%) | 98/327 (29%) |
| AMW001 dash-in-copy: occurrences on the branch | 1018 | 1018 |
| AMW002 apache-code-imports-gateway: occurrences on the branch | 0 | 0 |
| AMW003 suppression-comment: occurrences on the branch | 408 | 408 |

## By month (latest snapshot)

| Month | Merged | Reverts | Agent PRs | With run output | Required green | Findings | Checkable findings |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 2026-10 | 184 | 0 | 195 | 3 | 181 | 649 | 54 |
| 2026-11 | 65 | 0 | 86 | 4 | 65 | 184 | 20 |
| 2026-12 | 43 | 0 | 66 | 1 | 43 | 225 | 6 |

## Corrections per month for each rule's pattern

| Rule | 2026-10 | 2026-11 | 2026-12 |
| --- | ---: | ---: | ---: |
| AMW001 | 5 | 9 | 0 |
| AMW002 | 1 | 0 | 0 |
| AMW003 | 1 | 0 | 0 |
| AMW004 | 9 | 0 | 0 |
| AMW005 | 2 | 2 | 0 |
| AMW006 | 0 | 0 | 0 |

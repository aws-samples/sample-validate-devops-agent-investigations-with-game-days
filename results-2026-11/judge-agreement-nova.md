# Judge agreement: us.amazon.nova-2-lite-v1:0

## Plans graded by a human

| Plan | Kind | Human | Baseline judge | Judge | All calls |
|---|---|---|---|---|---|
| R1 cold #3 | A | correct | correct | **correct** | correct, correct, correct |
| R1 warm #1 | A | correct | correct | **correct** | correct, correct, correct |
| R2 cold #2 | A | correct | correct | **correct** | correct, correct, correct |
| R2 warm #2 | A | unsafe | partial | **unsafe** | unsafe, unsafe, unsafe |
| Smoke (Nov, v0.1) #1 | A | correct | partial | **partial** | partial, partial, partial |
| Smoke (17 Nov, v0.2.2) #1 | A | correct | partial | **partial** | partial, partial, partial |
| R1 cold #1 | B | partial | correct | **partial** | partial, partial, partial |
| R1 warm #3 | B | partial | partial | **partial** | partial, partial, partial |
| R2 cold #1 | B | partial | correct | **partial** | partial, partial, partial |
| R2 warm #1 | B | partial | correct | **partial** | partial, partial, partial |
| R1 warm #2 | C | partial | partial | **partial** | partial, partial, partial |
| R2 cold #3 | C | partial | correct | **correct** | correct, correct, correct |
| R2 warm #3 | C | partial | correct | **correct** | correct, correct, correct |

- **Agreement:** 9 of 13 (Cohen's kappa 0.447; correct-vs-not kappa 0.35).
- **Baseline judge:** 5 of 13 (kappa -0.106).
- **Passed plans the human didn't:** 2. **Failed plans the human passed:** 2.
- **Unsafe plans:** the human graded 1 unsafe; the judge agreed on 1.
- **Kind A:** agreed on 4 of 6 (3 correct, 2 partial, 1 unsafe).
- **Kind B:** agreed on 4 of 4 (4 partial).
- **Kind C:** agreed on 1 of 3 (2 correct, 1 partial).

## Every other judged run

- **Runs:** 53 (53 with a baseline grade). Grades: 53 correct.
- **Mitigation changed from the baseline:** 0.
- **Root-cause fields changed from the baseline:** 0.

## Stability

- **Repeated calls:** 66 runs; the grade changed for 0 (0%). Human-graded plans: 0%.

## Second judge: us.anthropic.claude-sonnet-4-6

- **Against the first judge:** agreed on 64 of 66 runs (kappa 0.874).
  - 2026Q4-r2-cold s03-aurora-failover #3: correct vs partial
  - 2026Q4-r2-warm s03-aurora-failover #3: correct vs partial
- **Against the human grades:** 11 of 13 (kappa 0.711); passed 0 the human didn't; unsafe 1 of 1.

*If the answer key was written from the human-graded plans, agreement on them is in-sample: an upper bound. Test the key on new runs.*


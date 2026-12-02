# Evaluation

## What is measured

[`eval/run_eval.py`](../eval/run_eval.py) runs each case through the full LangGraph workflow until
it waits for human approval, then compares the result with the generator's ground truth
(`eval/truth_dev.json`, `eval/truth_test.json`). The agents never see the ground truth: it is not
in the bank database, and `test_ground_truth_is_not_in_the_bank_database` checks this.

| Metric | Definition |
|---|---|
| Disposition accuracy | Predicted ESCALATE / REQUEST_INFORMATION / CLOSE_NO_CONCERN equals the expected one |
| Escalation recall | Share of expected-ESCALATE cases predicted ESCALATE (under-escalation is the costly error) |
| Indicator recall | Expected indicators that the risk rules raised, over all expected indicators |
| Additional indicators | Indicators raised that the ground truth did not list |
| Review first / final pass | Share of runs whose first / last summary passed all 10 review checks |
| Template fallbacks | Runs where the LLM summary failed review 3 times and the template writer took over |
| LLM follow-ups | Extra lookups the LLM requested: executed, rejected (invalid or outside the allow-list), or skipped as duplicates |
| Run time | Wall-clock time from start to `awaiting_approval` |

## Data sets

| Set | Seed | Cases | Mix per case type | Used for |
|---|---|---|---|---|
| Development | 7 | 20 | 2 positive, 1 benign, 1 borderline | Building and tuning rules, prompts and review checks |
| Held-out test | 2027 | 30 | 2 positive, 2 benign, 2 borderline | Final measurement only |

Case types: large outbound transfer, account takeover, mule activity, dormant reactivation, card
dispute. "Hard" benign variants deliberately include risk signals (for example, a large payment to
an established payee, or a dormant account reactivated at a branch).

## Results files

| File | Set | Writer | Notes |
|---|---|---|---|
| `eval/results/dev_template.json` | dev | template | |
| `eval/results/dev_llm.json` | dev | Ollama llama3.2:3b | |
| `eval/results/test_template.json` | test | template | Checked for reproducibility in CI |
| `eval/results/test_template_outage.json` | test | template | Simulated tool outage |
| `eval/results/test_llm.json` | test | Ollama llama3.2:3b | Final code |
| `eval/results/history/test_llm_run1_before_fix.json` | test | Ollama | Before fix 1 (indicator recall 95.2%) |
| `eval/results/history/test_llm_run2_before_null_fix.json` | test | Ollama | Before fix 2 |

## Held-out LLM run: summaries that fell back

Five of 30 first drafts failed review; in each case the LLM's revisions also failed, and the template
writer produced the final summary (4 versions each):

| Case | Type / variant | First-review issues |
|---|---|---|
| XCASE-002 | mule / positive | indicator coverage, amount grounding |
| XCASE-005 | dormant reactivation / benign | evidence citations, finding substance |
| XCASE-023 | account takeover / positive | indicator coverage (3 indicators missing) |
| XCASE-029 | card dispute / benign | indicator coverage |
| XCASE-030 | dormant reactivation / benign | evidence citations, finding substance |

Observation: when the 3B model's first draft fails, feedback rarely fixes it. A larger model, or
passing the missing indicators back with their evidence text, are the obvious next experiments.

## Limits of this evaluation

- The generator, the handbook and the rules were written by the same author, so disposition accuracy
  measures **consistency with the written policy**, not the ability to detect real fraud.
- The rules were tuned on the development set. The held-out set was run only after tuning, and the
  two bugs it exposed were fixed without changing any rule or weight.
- 30 held-out cases is a small sample: one error moves accuracy by 3.3 percentage points.
- Summary quality beyond the 10 checks (tone, usefulness, subtle factual errors) is not scored.
  In one demo run the model said an account "was reactivated" in an account-takeover case where
  nothing was reactivated, and no check caught it.
- One mule case has a pass-through ratio above 100% (126%) because outflows include the opening
  balance. The ratio is reported as computed.

## Reproduce

```bash
python -m agentbank.data_gen
LLM_PROVIDER=none python eval/run_eval.py --set test --writer template --out-dir /tmp/fresh
python scripts/compare_eval.py eval/results/test_template.json /tmp/fresh/test_template.json
```

LLM runs depend on the model and hardware and are not expected to reproduce exactly.

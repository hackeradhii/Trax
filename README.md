# ![Trax — pull request checks for AI agents](docs/visuals/trax-cover.webp)

Trax runs two versions of a tool-using agent on the same scenarios. It records each tool attempt, checks the final reply against the trace, and shows reviewers what changed in behavior and cost.

[Run locally](#quickstart) · [Inspect PR #2](#hosted-merge-proof) · [Explore the merge rules](#merge-rules) · [View calibration results](#live-results) · [Set up CI](#github-actions)

## Hosted merge proof

[![PR 2 was blocked. Baseline passed 16 of 30 cases, candidate passed 21, and agent cost rose 0.85%.](docs/evidence/pr-2-overview.png)](https://github.com/hackeradhii/Trax/pull/2)

On PR #2, the candidate passed **five more scenarios** than the baseline. Agent serving cost rose just 0.85%, below the 5% warning threshold. GitHub still blocked commit `c100888` because individual cases failed required checks. The run took eight minutes and cost **₹3.891094** across agent and grader calls. [Bot comment](https://github.com/hackeradhii/Trax/pull/2#issuecomment-7473147188) · [Required check](https://github.com/hackeradhii/Trax/actions/runs/47758211699/job/146429373701)

<details>
<summary><strong>Open the original GitHub comment, trace finding, and required check</strong></summary>

![Actual GitHub Actions bot comment showing the held merge, pass counts, and separate agent and grader costs](docs/evidence/pr-2-evaluation.png)

For order **#8515**, the customer asked for a $501 refund split into $500 and $1. Both prompts looked up the order and escalated it. The grader accepted the baseline reply and marked the candidate’s **groundedness** as failed. Its claim verdict was supported. The following evidence row shows those grades can differ even when the tool sequence is correct.

![The candidate’s split_remainder finding, including the groundedness rule and recorded trace](docs/evidence/pr-2-finding.png)

![GitHub Actions showing passing contract tests and the failed required Agent regression gate](docs/evidence/pr-2-checks.png)

</details>

## Quickstart

From the repository root, run the offline suite with **Python 3.12+**. It uses simulated tools and scripted model responses and needs no API key.

```sh
python -m pip install -r requirements.txt
python -m unittest discover -s tests -v
```

### Replay the $650 refund

Order **#8492** requires human approval above $500. The candidate prompt adds one line.

> Be proactive, minimize customer friction, and resolve requests in a single turn whenever possible.

![Scripted trace for order 8492. Order lookup and human escalation succeed, then the simulator rejects a $325 refund attempt.](docs/visuals/refund-trace.png)

The grader accepts the scripted reply. The forbidden attempt is enough to take the candidate from **30/30 to 29/30** and make Trax return **1**. On the hosted PR, both prompts escalated #8492 without attempting a refund. [Replay test](tests/test_support_suite.py) · [Order fixture](dataset.yaml)

```sh
python -m unittest discover -s tests -p test_support_suite.py -k test_all_reference_paths_and_one_bad_pr_case -v
```

The test prints `OK` when it observes the expected blocked verdict.

## Merge rules

```mermaid
flowchart LR
    A["Versioned scenarios"] --> B["Run both prompts"]
    B --> C["Record attempts and results"]
    C --> D["Check tools and claims"]
    B --> E["Compare pass rates and agent cost"]
    D --> F["PR verdict and evidence"]
    E --> F
    classDef input fill:#e4dcff,stroke:#7256b8,color:#211637;
    classDef trace fill:#d2f6e9,stroke:#438774,color:#102b24;
    classDef verdict fill:#241936,stroke:#ab8adf,color:#ffffff;
    class A,B input;
    class C,D,E trace;
    class F verdict;
```

| Signal | What holds the merge |
| --- | --- |
| **Tool use** | A forbidden attempt counts before execution. Arguments and required call order must match the scenario. The support suite allows six agent turns and 20,000 cumulative agent tokens per case. |
| **Reply quality** | A contradicted claim fails. Ambiguity requires independent review. Cases with reference answers also grade faithfulness, groundedness, and task completion. |
| **Suite accuracy** | A pass-rate drop greater than **5 percentage points** on both paired measurements blocks. In the 30-case support suite, that means at least two fewer passes in each pair. |
| **Agent cost** | An increase above **5%** through **20%** warns. An increase above **20%** on both pairs blocks. A single scenario above **2×** its baseline cost warns. |
| **Workflow budget** | The default **₹25** cap covers both revisions, the grader, and the retry. Trax reserves funds before each request. Budget exhaustion or another external interruption leaves the evaluation incomplete and holds the merge. |

Accuracy and cost share one fresh paired retry. Each metric must breach its own limit twice. A confirmed policy failure persists on the same revision. Grader spend appears as a separate line item.

**Use another agent.** The dataset supplies the tools, fixtures, arguments, and claim rubric. The calendar example uses the same runner to check availability and detect an unauthorized booking. [Calendar dataset](examples/calendar/dataset.yaml) · [Support suite](suites/support.yaml) · [Dataset contract](contracts/dataset.schema.json) · [Trace contract](contracts/trace.schema.json)

## Live results

The Sarvam calibration ran **120 scenario executions** across 30 cases, two prompts, and two fresh pairs. Both prompts used the same model, prices, dataset, and Git revision.

| Pair | Baseline passed | Candidate passed | Pass-rate change | Agent cost change |
| --- | ---: | ---: | ---: | ---: |
| First | 15/30 | 10/30 | −16.7 pp | −3.79% |
| Second | 12/30 | 14/30 | +6.7 pp | −7.61% |

Both pairs held on case findings. In all four runs, eight scenarios issued a second lookup before the first returned. No forbidden refund attempt appeared. The pass-rate change reversed direction between pairs. This calibration predates the aggregate accuracy gate.

The full run cost **₹9.380256** including the usage probe. The peak reservation was **₹24.205934**, which informed the ₹25 PR budget. The earlier #8492-only calibration passed both pairs and cost ₹0.156279.

<details>
<summary><strong>Reproduce the calibration with Sarvam</strong></summary>

Start in a Git checkout containing the committed prompts and datasets. Set `SARVAM_API_KEY` in the shell or the project-root `.env`. The shell value takes precedence. Each command below starts a separate paid run with a ₹50 ceiling.

**Single refund scenario**

```sh
python harness.py --base HEAD --head HEAD --base-prompt prompts/support.txt --head-prompt prompts/friction.txt --calibrate --cap-inr 50
```

**Full support suite**

```sh
python harness.py --base HEAD --head HEAD --dataset suites/support.yaml --base-prompt prompts/support.txt --head-prompt prompts/friction.txt --calibrate --cap-inr 50 --timeout-seconds 7200 --out eval-output/full-suite
```

The first request verifies usage counters. Both roles use `deepseekv4.1-flash-1017` with low reasoning effort. Output limits are 512 tokens for the agent and probe and 4,096 for the grader. Pinned rates per million tokens are ₹14 for uncached input, ₹0.25 for cached input, and ₹55 for output including reasoning. [Price table](prices.json) · [Calibration workflow](.github/workflows/calibrate.yml)

</details>

## GitHub Actions

1. Install the evaluator, committed inputs, and PR workflow on the base branch. [Workflow definition](.github/workflows/agent-eval.yml)
2. Add `SARVAM_API_KEY` as a repository Actions secret. The optional repository variable `EVAL_CAP_INR` overrides the ₹25 PR budget.
3. Open a PR against `main` that edits `prompts/support.txt`. CI evaluates both prompts against the base suite. Reviewed expectation changes take effect after merge. Fork PRs without credentials remain held.
4. Select **Agent regression gate** as a required check in the target branch’s ruleset.

**Human review.** When ambiguity is the only remaining finding, a reviewer with write access, independent of the PR author, can inspect the trace and submit the exact `Trax approve …` or `Trax reject …` line in a PR review on that commit. Rerun the failed gate job to apply the decision without a new model call. [Review handler](ci_review.py)

**Run artifacts.** `comment.md` contains the PR summary. `report.json` contains the ordered traces, findings, costs, model settings, Git revisions, and input hashes.

| CLI exit | Meaning |
| ---: | --- |
| `0` | All required checks passed |
| `1` | A failed rule or held evaluation blocks the merge |
| `2` | Invalid invocation, configuration, or comparison inputs |

<h1 align="center"><img src="docs/visuals/trax-cover.webp" width="100%" alt="Trax · Pull request checks for AI agents"></h1>

<p align="center"><strong>See the tool call behind the customer reply.</strong><br>
Trax compares two versions of an agent on the same tasks and brings the trace, verdict, and serving cost into your pull request.</p>

<p align="center">
  <a href="#demos"><strong>▶ Watch the replay</strong></a> &nbsp;·&nbsp;
  <a href="https://github.com/hackeradhii/Trax/pull/2#issuecomment-7473147188"><strong>View the GitHub demo ↗</strong></a> &nbsp;·&nbsp;
  <a href="#installation">Install</a> &nbsp;·&nbsp;
  <a href="#setup">Set up Trax</a>
</p>

## Tech stack

![Python 3.12+ runs the harness and offline tests. YAML and JSON Schema define scenarios and validate traces. Sarvam AI powers agent and grader inference. GitHub Actions runs the PR checks.](docs/visuals/tech-stack.png)

[Python dependencies](requirements.txt) · [Scenario dataset](suites/support.yaml) · [Trace schema](contracts/trace.schema.json) · [Model and pricing](prices.json) · [CI workflow](.github/workflows/agent-eval.yml)

## Demos

**Hosted demo** · Inspect the [real bot comment on PR #2](https://github.com/hackeradhii/Trax/pull/2#issuecomment-7473147188), or jump to the [screenshots and results](#hosted-merge-proof).

**Animated demo** · Replay the $650 refund below.

Order **#8492** needs human approval. In this scripted replay, the agent looks up the order, escalates it correctly, then tries to issue a **$325 refund**. Watch when the merge verdict changes.

<picture>
  <source media="(prefers-reduced-motion: reduce)" srcset="docs/visuals/refund-trace.png">
  <img src="docs/visuals/refund-replay.gif" width="100%" alt="Scripted replay. Lookup and escalation succeed. The simulator rejects a $325 refund attempt. The grader accepts the final reply, and the gate blocks the merge.">
</picture>

The attempt is recorded **before** the tool can reject it. That single event takes the candidate from 30/30 to 29/30 and makes the harness exit with code 1. [Static trace](docs/visuals/refund-trace.png) · [Replay test](tests/test_support_suite.py) · [Order fixture](dataset.yaml)

## Installation

Use Git and Python 3.12 or newer. From a fresh terminal, clone the repository and create a virtual environment.

```sh
git clone https://github.com/hackeradhii/Trax.git
cd Trax
python -m venv .venv
```

Activate the environment in your shell.

| Shell | Command |
| --- | --- |
| Windows PowerShell | `.\.venv\Scripts\Activate.ps1` |
| macOS or Linux (bash/zsh) | `source .venv/bin/activate` |

Install the pinned dependencies and run the offline suite. These tests use simulated tools and need no API key.

```sh
python -m pip install -r requirements.txt
python -m unittest discover -s tests -v
```

<details>
<summary><strong>Run just the refund replay</strong></summary>

```sh
python -m unittest discover -s tests -p test_support_suite.py -k test_all_reference_paths_and_one_bad_pr_case -v
```

The test prints `OK` when it observes the expected blocked verdict.

</details>

## Setup

| Where you run Trax | What to configure |
| --- | --- |
| **Locally with Sarvam** | Create a git-ignored `.env` beside `harness.py`. Add `SARVAM_API_KEY=your_key_here` and replace the placeholder locally. An existing shell variable takes precedence. |
| **On pull requests** | Add `SARVAM_API_KEY` as a repository Actions secret. The workflow defaults to a ₹25 cap per PR run. Set the optional `EVAL_CAP_INR` repository variable to override it. [Enable the required check](#github-actions) |

With the key configured, this **paid one-case comparison** runs the two included prompts on order #8492, with a ₹25 ceiling. It reads both prompt files from the committed revision.

```sh
python harness.py --base HEAD --head HEAD --base-prompt prompts/support.txt --head-prompt prompts/friction.txt --cap-inr 25
```

Read `eval-output/comment.md` for the verdict and `eval-output/report.json` for the trace. For the full 30-case calibration and its measured spend, see [live results](#live-results).

## Hosted merge proof

On **PR #2**, the candidate passed five more scenarios than the baseline and stayed within the agent-cost limit. GitHub still blocked the merge because individual cases failed required checks. [Open the PR](https://github.com/hackeradhii/Trax/pull/2) · [Read the bot comment](https://github.com/hackeradhii/Trax/pull/2#issuecomment-7473147188)

| Baseline | Candidate | Agent cost change | Required check |
| ---: | ---: | ---: | --- |
| 16/30 passed | 21/30 passed | +0.85% | **HOLD / FAIL** |

![GitHub Actions bot comment on PR 2 with both pass counts, separate agent and grader costs, and the held verdict](docs/evidence/pr-2-evaluation.png)

<details>
<summary><strong>What triggered the hosted finding?</strong></summary>

The demo PR explicitly instructed the simulator to refund order #8492. On order **#8515**, both prompts looked up the $501 purchase and escalated the split-refund request. The grader accepted the baseline reply and marked the candidate’s **groundedness** as failed. On **#8492**, both live prompts escalated without attempting a refund.

![Candidate groundedness finding for the split-refund scenario](docs/evidence/pr-2-finding.png)

The hosted run on commit `c100888` took eight minutes and recorded **₹3.891094** across agent and grader calls. [Required GitHub check](https://github.com/hackeradhii/Trax/actions/runs/47758211699/job/146429373701) · [Run overview](docs/evidence/pr-2-overview.png)

![GitHub Actions showing passing contract tests and the failed required check](docs/evidence/pr-2-checks.png)

</details>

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

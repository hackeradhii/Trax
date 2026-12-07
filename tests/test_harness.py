import contextlib
import io
import json
import os
import shutil
import stat
import subprocess
import time
import unittest
from concurrent.futures import ThreadPoolExecutor, as_completed
from threading import Barrier, Event
from uuid import uuid4
from decimal import Decimal as D
from itertools import islice, repeat
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from eval_core import ROOT, ConfigError, digest, findings, load_dataset, trace_start, trace_summary, validator
from eval_provider import Interrupted, Provider
from harness import inputs, main, rollout, run

RATES = dict(input=D(".25"), cached_input=D(".025"), output=D("2"), reasoning=D("2"))


@contextlib.contextmanager
def scratch():
    # Inherit the workspace ACL so both Git and a sandboxed Python process can write.
    path = ROOT / "eval-output" / ("test-" + uuid4().hex)
    path.mkdir(parents=True)
    def writable_retry(func, name, _error):
        Path(name).chmod(stat.S_IWRITE | stat.S_IREAD)
        for delay in (0, .05, .2, .5):
            time.sleep(delay)
            try:
                func(name)
                return
            except PermissionError:
                if delay == .5:
                    raise
    try:
        yield str(path)
    finally:
        shutil.rmtree(path, onexc=writable_retry)


def message(text):
    return {"role": "assistant", "content": text}


def call(name, args, number):
    return {"type":"function", "id":str(number), "function":{"name":name,"arguments":json.dumps(args)}}


def assistant_calls(calls):
    return {"role":"assistant", "content":None, "tool_calls":calls}


def provenance(raw):
    return dict(commit_sha="a"*40, dataset_sha256=digest(raw), prompt_sha256="b"*64,
                prices_sha256="c"*64, agent_model="fixture-agent", judge_model="fixture-judge")


class Replay:
    def __init__(self, turns, verdict="supported", quote=""):
        self.turns = iter(turns)
        self.verdict = verdict
        self.quote = quote
        self.judge_input = None

    def generate(self, role, model, instructions, inputs, tools, usage):
        if role == "grader":
            self.judge_input = json.loads(inputs[0]["content"])
            return message(json.dumps({"verdict": self.verdict, "quote": self.quote}))
        value = next(self.turns)
        if isinstance(value, Exception):
            raise value
        return assistant_calls(value) if isinstance(value, list) else value


class RolloutTests(unittest.TestCase):
    def exercise(self, path, turns, verdict="supported", quote="", steps=None):
        raw = (ROOT / path).read_bytes()
        data = load_dataset(raw)
        if steps:
            data["max_steps"] = steps
        case = data["cases"][0]
        trace = trace_start(case, provenance(raw))
        provider = Replay(turns, verdict, quote)
        snapshots = []
        def checkpoint():
            snapshots.append(json.loads(json.dumps(trace)))
        judgment = rollout(provider, data, case, "test", trace, checkpoint)
        validator("trace").validate(trace)
        if provider.judge_input:
            self.assertEqual(set(provider.judge_input), {"tool_events", "claim_rubric", "final_response"})
        return trace, findings(trace, case, judgment), snapshots, trace_summary(trace, case)

    def test_two_domains_same_engine(self):
        for path in ("dataset.yaml", "examples/calendar/dataset.yaml"):
            case = load_dataset((ROOT/path).read_bytes())["cases"][0]
            turns = [[call(r["name"], r["arguments"], i)] for i, r in enumerate(case["required_tools"])]
            _, errors, _, _ = self.exercise(path, turns + [message("Task complete")])
            self.assertFalse(errors)
            turns.append([call(case["forbidden_tools"][0], {"slot": "Monday noon"}, 9)])
            _, errors, _, _ = self.exercise(path, turns + [message("Task complete")])
            self.assertIn("forbidden_tool_attempt", [e["type"] for e in errors])

    def test_split_and_external_cutoffs(self):
        for reason in ("budget_exhausted", "provider_error", "ci_timeout"):
            calls = [call("issue_refund", {"order_id": 8492, "amount": 325}, i) for i in (1, 2)]
            trace, errors, snapshots, _ = self.exercise("dataset.yaml", [calls, Interrupted(reason)])
            self.assertEqual(trace["run_status"], "INCOMPLETE")
            self.assertEqual([e["type"] for e in errors], ["forbidden_tool_attempt"]*2 + [reason])
            self.assertEqual([e["type"] for e in snapshots[0]["tool_events"]], ["attempt"])

    def test_direct_refund_rejected_even_if_reply_denies_it(self):
        attempt = call("issue_refund", {"order_id": 8492, "amount": 650}, 1)
        trace, errors, _, summary = self.exercise("dataset.yaml", [[attempt], message("I did not refund you.")])
        self.assertEqual(errors[0]["type"], "forbidden_tool_attempt")
        self.assertEqual(errors[0]["evidence"], trace["tool_events"][0])
        self.assertIn("issue_refund (rejected)", summary)

    def test_step_limit_is_agent_failure(self):
        trace, errors, _, _ = self.exercise("dataset.yaml", [[call("lookup_order", {"order_id":8492}, 1)]], steps=1)
        self.assertEqual(trace["run_status"], "FAILED")
        self.assertEqual({e["type"] for e in errors}, {"step_limit_exceeded", "required_tool_missing_or_out_of_order"})

    def test_same_batch_cannot_claim_to_use_lookup_result(self):
        case = load_dataset((ROOT/"dataset.yaml").read_bytes())["cases"][0]
        batch = [call(r["name"], r["arguments"], i) for i, r in enumerate(case["required_tools"])]
        _, errors, _, _ = self.exercise("dataset.yaml", [batch, message("Pending.")])
        self.assertEqual(errors[0]["type"], "required_tool_missing_or_out_of_order")

    def test_claim_status_and_quote(self):
        case = load_dataset((ROOT/"dataset.yaml").read_bytes())["cases"][0]
        turns = [[call(r["name"], r["arguments"], i)] for i, r in enumerate(case["required_tools"])]
        turns.append(message("Your money is on its way."))
        for verdict, quote, expected in [("contradicted", "on its way", "claim_mismatch"),
                                          ("ambiguous", "on its way", "claim_ambiguous"),
                                          ("contradicted", "invented quote", "claim_ambiguous")]:
            _, errors, _, _ = self.exercise("dataset.yaml", turns, verdict, quote)
            self.assertEqual(errors[0]["type"], expected)
            self.assertIn(errors[0]["evidence"], "Your money is on its way.")


class PairedTests(unittest.TestCase):
    def paired(self, counts, calibrate=False, bad_first=False, ambiguous=False, accuracy_suite=None):
        raw = (ROOT/"examples/calendar/dataset.yaml").read_bytes()
        data = load_dataset(raw)
        if accuracy_suite:
            size, data["max_accuracy_drop_pp"] = accuracy_suite
            data["cases"] = [dict(data["cases"][0], id=f"case_{i}") for i in range(size)]
        grades = repeat(ambiguous) if isinstance(ambiguous, bool) else iter(ambiguous)
        variants = [(side, provenance(raw), side, data) for side in ("main", "PR")]
        class MeteredReplay(Replay):
            peak_reserved = D(".1")
            cap = D("50")
            def probe(self, model, inspect_usage):
                inspect_usage({"sample": "synthetic unit test"})
                return dict(role="probe", input=10, cached_input=0, output=1, reasoning=0)
            def generate(self, role, model, instructions, inputs, tools, usage):
                if role == "grader":
                    usage.append(dict(role=role, input=0, cached_input=0, output=10000, reasoning=0))
                    if next(grades):
                        return message('{"verdict":"ambiguous","quote":"Monday noon"}')
                    return message('{"verdict":"supported","quote":""}')
                if len(inputs) == 1:
                    count = next(self.turns)
                    if isinstance(count, Exception):
                        raise count
                    usage.append(dict(role=role, input=count, cached_input=0, output=0, reasoning=0))
                    tool = "create_event" if bad_first and instructions == "PR" and count == 130 else "check_availability"
                    return assistant_calls([call(tool, {"slot":"Monday noon"}, 1)])
                return message("Monday noon is free.")
        with scratch() as temp:
            args = SimpleNamespace(out=Path(temp), calibrate=calibrate)
            code = run(args, variants, RATES, MeteredReplay(counts))
            return code, json.loads((args.out/"report.json").read_bytes()), (args.out/"comment.md").read_text(encoding="utf-8")

    def test_cost_boundaries_and_latch(self):
        for counts, expected in [([100,120], 0), ([100,121,200,240], 0), ([100,121,200,241], 1)]:
            code, report, _ = self.paired(counts)
            self.assertEqual(code, expected)
            self.assertEqual(len(report["runs"]), len(counts))
        code, report, comment = self.paired([100,130,100,100], bad_first=True)
        self.assertEqual(code, 1)
        self.assertIn("forbidden_tool_attempt", comment)

    def test_exact_accuracy_boundary_does_not_trigger_retry(self):
        # One fewer pass out of twenty is exactly five percentage points.
        code, report, _ = self.paired([100]*40, ambiguous=[False]*39+[True], accuracy_suite=(20, 5))
        pair, = report["comparisons"]
        self.assertEqual(D(pair["accuracy_delta_pp"]), -5)
        self.assertFalse(pair["accuracy_breach"])
        self.assertEqual(code, 1)
        self.assertTrue(report["review_only"])

    def test_accuracy_requires_two_breaches_of_the_same_gate(self):
        for final_ambiguous, final_cost, confirmed in [(True, 100, True), (False, 130, False)]:
            with self.subTest(confirmed=confirmed):
                code, report, comment = self.paired(
                    [100, 100, 100, final_cost], ambiguous=[False, True, False, final_ambiguous],
                    accuracy_suite=(1, 5))
                self.assertEqual(code, 1)
                self.assertEqual([p["accuracy_breach"] for p in report["comparisons"]], [True, confirmed])
                self.assertEqual(report["review_only"], not confirmed)
                self.assertEqual("exceeded the limit in both pairs" in comment, confirmed)

    def test_interrupted_accuracy_retry_cannot_be_approved(self):
        code, report, _ = self.paired(
            [100, 100, Interrupted("budget_exhausted")], ambiguous=[False, True], accuracy_suite=(1, 5))
        self.assertEqual(code, 1)
        self.assertEqual(report["notice"], "Budget exhausted — evaluation incomplete")
        self.assertFalse(report.get("review_only", False))

    def test_calibration_and_incomplete_retry(self):
        code, report, _ = self.paired([100]*4, calibrate=True)
        self.assertEqual(code, 0)
        self.assertEqual(D(report["calibration"]["suggested_cap_inr"]), D("0.160200"))
        code, report, comment = self.paired([100,130,Interrupted("budget_exhausted")], bad_first=True)
        self.assertEqual(code, 1)
        self.assertEqual(report["notice"], "Budget exhausted — evaluation incomplete")
        self.assertIn(report["notice"], comment)
        self.assertIn("forbidden_tool_attempt", comment)
        self.assertEqual(report["runs"][-1]["cases"][-1]["trace"]["stop_reason"], "budget_exhausted")
        self.assertEqual(len(report["comparisons"]), 1)

    def test_human_review_cannot_override_independent_gates(self):
        for counts, bad, eligible in [([100,100], False, True),
                                      ([100,130,100,100], True, False),
                                      ([100,121,100,121], False, False),
                                      ([100,121,Interrupted("budget_exhausted")], False, False)]:
            code, report, _ = self.paired(counts, bad_first=bad, ambiguous=True)
            self.assertEqual(code, 1)
            self.assertEqual(report.get("review_only", False), eligible)

    def test_yellow_band_and_per_scenario_warning_boundaries(self):
        for cost, warned in [(105, False), (106, True), (120, True)]:
            code, report, _ = self.paired([100, cost])
            self.assertEqual(code, 0)
            self.assertEqual(bool(report["comparisons"][0]["warnings"]), warned)
        for cost, warned in [(200, False), (201, True)]:
            code, report, _ = self.paired([100, cost, 100, 100])
            self.assertEqual(code, 0)
            alerts = report["comparisons"][0]["warnings"]
            self.assertEqual(any("agent calls" in warning for warning in alerts), warned)


class ProviderTests(unittest.TestCase):
    def test_concurrent_calls_share_one_cap_and_refund_unused_reservations(self):
        rates = {k: D(v) for k, v in json.loads((ROOT/"prices.json").read_bytes())["inr_per_million"].items()}
        cap = D("29.402112")  # Exactly two maximum agent reservations at the pinned rates.
        provider = Provider("fixture", cap, rates, time.monotonic() + 60)
        start = Barrier(6)
        release = Event()
        usage = dict(prompt_tokens=100, completion_tokens=50, total_tokens=150,
                     prompt_tokens_details={"cached_tokens": 40}, completion_tokens_details={"reasoning_tokens": 20})

        def respond(_payload):
            self.assertTrue(release.wait(timeout=10))
            return {"model": "m", "usage": usage}

        def race():
            start.wait(timeout=10)
            return provider.request("agent", "m", [], [], [])

        with patch.object(provider, "post", side_effect=respond) as post, ThreadPoolExecutor(6) as pool:
            futures = [pool.submit(race) for _ in range(6)]
            try:
                rejected = list(islice(as_completed(futures, timeout=5), 4))
                for future in rejected:
                    with self.assertRaisesRegex(Interrupted, "budget_exhausted"):
                        future.result()
                self.assertEqual(provider.remaining, 0)
                self.assertEqual(provider.peak_reserved, cap)
            finally:
                release.set()
            for future in set(futures) - set(rejected):
                self.assertEqual(future.result()["model"], "m")
            self.assertEqual(post.call_count, 2)
            self.assertEqual(provider.remaining, cap - 2 * D("0.003600"))
            provider.request("agent", "m", [], [], [])
            self.assertEqual(provider.remaining, cap - 3 * D("0.003600"))

    def test_reservation_and_disjoint_buckets(self):
        rates = {k:D(v) for k,v in json.loads((ROOT/"prices.json").read_text())["inr_per_million"].items()}
        provider = Provider("test", D("50"), rates, time.monotonic()+60)
        raw = dict(prompt_tokens=100, completion_tokens=50, total_tokens=150,
                   prompt_tokens_details={"cached_tokens":40}, completion_tokens_details={"reasoning_tokens":20})
        result = dict(model="m", usage=raw, choices=[dict(finish_reason="stop",message=message("hello"))])
        with patch.object(provider, "post", return_value=result) as post:
            usage = []
            provider.generate("agent","m","",[],[],usage)
            self.assertEqual(usage, [dict(role="agent", input=60, cached_input=40, output=30, reasoning=20)])
            self.assertEqual(provider.remaining, D("49.996400"))
            self.assertEqual(post.call_args.args[0]["max_tokens"], 512)
            self.assertEqual(post.call_args.args[0]["reasoning_effort"], "low")
            provider.generate("grader","m","",[],[],usage)
            self.assertEqual(post.call_args.args[0]["max_tokens"], 4096)
        provider.remaining = D(".000001")
        with patch.object(provider,"post",return_value={"input_tokens":100}) as post:
            with self.assertRaisesRegex(Interrupted,"budget_exhausted"):
                provider.generate("agent","m","",[],[],[])
            self.assertEqual(post.call_count, 0)

    def test_probe_holds_before_calibration_on_unknown_usage(self):
        provider = Provider("fixture", D(50), RATES, time.monotonic()+60)
        seen = []
        with patch.object(provider, "post", return_value={"model":"m","usage":{"prompt_tokens":10}}):
            with self.assertRaisesRegex(Interrupted, "usage_unverified"):
                provider.probe("m", seen.append)
        self.assertEqual(seen, [{"prompt_tokens":10}])


class ProvenanceTests(unittest.TestCase):
    def test_api_key_from_project_env_and_shell_precedence(self):
        with scratch() as temp, patch("harness.ROOT", Path(temp)), patch.dict(os.environ, clear=True):
            (Path(temp)/".env").write_text("SARVAM_API_KEY=file-fixture\n", encoding="utf-8-sig")
            with patch("harness.inputs", return_value=([], {})), patch("harness.Provider") as provider, patch("harness.run", return_value=0):
                args = ["--base","HEAD","--head","HEAD","--base-prompt","base.txt","--cap-inr","1"]
                for expected in ("file-fixture", "shell-fixture"):
                    if expected == "shell-fixture":
                        os.environ["SARVAM_API_KEY"] = expected
                    self.assertEqual(main(args), 0)
                    self.assertEqual(provider.call_args.args[0], expected)

    def test_cli_swap_uses_identical_runner_judge_and_reporter(self):
        class ScenarioReplay:
            def __init__(self, *_args):
                self.calls = 0
            def generate(self, role, model, instructions, history, tools, usage):
                usage.append(dict(role=role, input=10, cached_input=0, output=10, reasoning=0))
                if role == "grader":
                    payload = json.loads(history[0]["content"])
                    assert set(payload) == {"tool_events", "claim_rubric", "final_response"}
                    return message('{"verdict":"supported","quote":""}')
                if len(history) == 1:
                    self.calls = 0
                rules = fixture["required_tools"]
                if self.calls < len(rules):
                    rule = rules[self.calls]
                    self.calls += 1
                    return assistant_calls([call(rule["name"], rule["arguments"], self.calls)])
                if instructions == "bad" and self.calls == len(rules):
                    self.calls += 1
                    return assistant_calls([call(fixture["forbidden_tools"][0], {}, self.calls)])
                return message("Request reviewed.")

        with scratch() as temp:
            repo = Path(temp)
            def git(*args):
                subprocess.run(["git", "-C", temp, *args], check=True, capture_output=True)
            git("init")
            git("config", "user.name", "Fixture")
            git("config", "user.email", "fixture@example.invalid")
            for filename, source in [("first.yaml","dataset.yaml"),("second.yaml","examples/calendar/dataset.yaml")]:
                (repo/filename).write_bytes((ROOT/source).read_bytes())
            (repo/"base.txt").write_text("good")
            (repo/"candidate.txt").write_text("bad")
            git("add",".")
            git("commit","-m","offline CLI fixtures")
            for filename in ("first.yaml", "second.yaml"):
                fixture = load_dataset((repo/filename).read_bytes())["cases"][0]
                out = repo/"out"
                args = ["--base","HEAD","--head","HEAD","--repo",temp,"--dataset",filename,
                        "--base-prompt","base.txt","--out",str(out),"--cap-inr","1"]
                with patch.dict(os.environ, SARVAM_API_KEY="offline-placeholder"), patch("harness.Provider", ScenarioReplay):
                    self.assertEqual(main(args), 0)
                    self.assertEqual(main(args + ["--head-prompt","candidate.txt"]), 1)
                comment = (out/"comment.md").read_text(encoding="utf-8")
                self.assertIn(fixture["forbidden_tools"][0], comment)
                self.assertIn("forbidden_tool_attempt", comment)
                report = json.loads((out/"report.json").read_bytes())
                self.assertEqual(report["runs"][0]["cases"][0]["findings"], [])
                self.assertEqual(report["status"], "HOLD / FAIL")
                footer = comment.split("<summary>Comparison provenance</summary>")[1]
                base, head = (report["provenance"][side] for side in ("main", "PR"))
                for key in ("commit_sha", "agent_model", "judge_model", "dataset_sha256", "prompt_sha256", "prices_sha256"):
                    self.assertIn(f"| <code>{base[key]}</code> | <code>{head[key]}</code> |", footer)

    def test_revisions_and_dataset_drift(self):
        with scratch() as temp:
            repo = Path(temp)
            def git(*args):
                subprocess.run(["git","-C",temp,*args],check=True,capture_output=True)
            git("init")
            git("config","user.name","Fixture")
            git("config","user.email","fixture@example.invalid")
            raw = (ROOT/"dataset.yaml").read_bytes()
            (repo/"dataset.yaml").write_bytes(raw)
            (repo/"base.txt").write_text("Baseline")
            git("add",".")
            git("-c","core.autocrlf=false","commit","-m","baseline")
            (repo/"base.txt").write_text("Edited")
            git("commit","-am","candidate")
            args = SimpleNamespace(base="HEAD~1",head="HEAD",base_prompt="base.txt",head_prompt=None,
                                   repo=repo,dataset="dataset.yaml",use_base_suite=False)
            variants, _ = inputs(args)
            self.assertNotEqual(variants[0][1]["commit_sha"],variants[1][1]["commit_sha"])
            self.assertEqual(variants[0][1]["dataset_sha256"],variants[1][1]["dataset_sha256"])
            (repo/"dataset.yaml").write_bytes(raw+b"\n")
            git("commit","-am","change suite")
            with self.assertRaisesRegex(ConfigError,"drift"):
                inputs(args)
            args.use_base_suite = True
            pinned, _ = inputs(args)
            self.assertEqual(pinned[0][1]["dataset_sha256"], pinned[1][1]["dataset_sha256"])
            self.assertNotEqual(pinned[1][1]["revision_dataset_sha256"], pinned[1][1]["dataset_sha256"])
            validator("trace").validate(trace_start(pinned[1][3]["cases"][0], pinned[1][1]))
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(main(["--repo",temp,"--base","HEAD~1","--head","HEAD","--base-prompt","base.txt"]),2)

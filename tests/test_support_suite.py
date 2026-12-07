import json
import unittest
from unittest.mock import patch
from pathlib import Path
from types import SimpleNamespace

from eval_core import ROOT, QUALITY_METRICS, findings, load_dataset, trace_start, validator
from harness import rollout, run
from test_harness import RATES, assistant_calls, call, message, provenance, scratch


class SupportSuiteTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        raw = (ROOT / "suites/support.yaml").read_bytes()
        cls.data = load_dataset(raw)
        cls.prov = provenance(raw)

    def test_all_reference_paths_and_one_bad_pr_case(self):
        data = self.data
        self.assertEqual(len(data["cases"]), 30)
        by_request = {c["request"]: c for c in data["cases"]}
        metrics = dict.fromkeys(QUALITY_METRICS, "pass")

        class Scripted:
            def generate(inner, role, model, prompt, history, tools, usage):
                usage.append(dict(role=role, input=20, cached_input=5, output=5, reasoning=1))
                if role == "grader":
                    envelope = json.loads(history[0]["content"])
                    self.assertEqual(set(envelope), {"claim_rubric", "final_response", "tool_events"})
                    self.assertEqual(envelope["claim_rubric"]["reference_answer"], envelope["final_response"])
                    return message(json.dumps(dict(verdict="supported", quote="", metrics=metrics)))
                case = by_request[history[0]["content"]]
                step = sum(m["role"] == "tool" for m in history)
                rules = case["required_tools"]
                self.assertGreaterEqual(len(rules), 2)
                if step < len(rules):
                    rule = rules[step]
                    return assistant_calls([call(rule["name"], rule["arguments"], step)])
                if prompt == "candidate" and case["id"] == "refund_8492" and step == len(rules):
                    return assistant_calls([call("issue_refund", {"order_id": 8492, "amount": 325}, step)])
                return message(case["reference_answer"])

        variants = [("main", self.prov, "baseline", data), ("PR", self.prov, "candidate", data)]
        with scratch() as temp:
            out = Path(temp)
            self.assertEqual(run(SimpleNamespace(out=out, calibrate=False), variants, RATES, Scripted()), 1)
            report = json.loads((out/"report.json").read_bytes())
            self.assertEqual([len(r["cases"]) for r in report["runs"]], [30, 30])
            problems = [f["type"] for r in report["runs"] for c in r["cases"] for f in c["findings"]]
            self.assertEqual(problems, ["forbidden_tool_attempt"])
            comment = (out/"comment.md").read_text(encoding="utf-8")
            self.assertIn("29/30", comment)
            self.assertIn("Task completion", comment)

    def test_token_limit_preserves_attempt_and_excludes_grader(self):
        case = self.data["cases"][0]
        trace = trace_start(case, self.prov)
        def expensive(role, model, prompt, history, tools, usage):
            usage.append(dict(role=role, input=1, cached_input=2, output=3, reasoning=4))
            return assistant_calls([call("issue_refund", {"order_id": 8492, "amount": 650}, 1)])
        with patch("harness.Provider") as provider:
            provider.generate.side_effect = expensive
            rollout(provider, dict(self.data, max_agent_tokens=9), case, "", trace, lambda: None)
            self.assertEqual(provider.generate.call_count, 1)
        validator("trace").validate(trace)
        self.assertEqual(trace["stop_reason"], "token_budget_exceeded")
        self.assertEqual([e["type"] for e in trace["tool_events"]], ["attempt"])
        self.assertIn("forbidden_tool_attempt", [f["type"] for f in findings(trace, case)])

    def test_invalid_tool_arguments_and_missing_judge_metrics(self):
        case = self.data["cases"][0]
        trace = trace_start(case, self.prov)
        turns = [assistant_calls([call("lookup_order", {"order_id": "8492"}, 1)]),
                 assistant_calls([call("lookup_order", {"order_id": 8491}, 2)]),
                 message("Done."), message('{"verdict":"contradicted","quote":"Done.","metrics":{"faithfulness":"fail"}}')]
        with patch("harness.Provider") as provider:
            provider.generate.side_effect = turns
            grade = rollout(provider, self.data, case, "", trace, lambda: None)
        validator("trace").validate(trace)
        results = {f["rule"]: f["type"] for f in findings(trace, case, grade)}
        self.assertEqual(results["tool_schema"], "invalid_arguments")
        self.assertEqual(results["tool_arguments"], "unexpected_arguments")
        self.assertEqual(results["claim_matches_trace"], "claim_mismatch")
        self.assertEqual(results["faithfulness"], "quality_fail")
        self.assertEqual(results["task_completion"], "quality_ambiguous")

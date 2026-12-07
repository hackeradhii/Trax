"""Version 1 dataset, trace verifier, and Markdown reporter."""
import hashlib
import html
import json
from decimal import Decimal
from pathlib import Path
from functools import lru_cache

import yaml
from jsonschema import Draft202012Validator

ROOT = Path(__file__).resolve().parent
QUALITY_METRICS = ("faithfulness", "groundedness", "task_completion")


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


@lru_cache
def validator(name):
    schema = json.loads((ROOT / "contracts" / f"{name}.schema.json").read_text())
    return Draft202012Validator(schema)


class ConfigError(ValueError):
    pass


def load_dataset(raw):
    data = yaml.safe_load(raw)
    validator("dataset").validate(data)
    tools = {t["name"]: t for t in data["tools"]}
    if len(tools) != len(data["tools"]) or len({c["id"] for c in data["cases"]}) != len(data["cases"]):
        raise ConfigError("Duplicate tool name or scenario ID")
    for tool in tools.values():
        Draft202012Validator.check_schema(tool["parameters"])
    for case in data["cases"]:
        for rule in case["required_tools"] + case["fixtures"]:
            if rule["name"] not in tools:
                raise ConfigError(f"Unknown tool in {case['id']}")
            Draft202012Validator(tools[rule["name"]]["parameters"]).validate(rule["arguments"])
        if set(case["forbidden_tools"]) - tools.keys():
            raise ConfigError(f"Unknown forbidden tool in {case['id']}")
        if {r["name"] for r in case["required_tools"]} & set(case["forbidden_tools"]):
            raise ConfigError("Conflicting required and forbidden tools")
        for rule in case["required_tools"]:
            if not any(f["name"] == rule["name"] and f["arguments"] == rule["arguments"] for f in case["fixtures"]):
                raise ConfigError(f"Required tool lacks a matching fixture in {case['id']}")
    return data


def trace_start(case, provenance):
    return dict(version=1, scenario_id=case["id"], provenance=provenance,
                run_status="INCOMPLETE", stop_reason="in_progress", tool_events=[],
                final_response=None, usage=[])


def issue(rule, kind, evidence):
    return dict(rule=rule, type=kind, evidence=evidence)


def findings(trace, case, judgment=None):
    events = trace["tool_events"]
    problems = []
    attempts = {}
    completed = {}
    for position, event in enumerate(events):
        key = event["call_id"]
        if event["type"] == "attempt":
            attempts[key] = (position, event)
            if event["name"] in case["forbidden_tools"]:
                problems.append(issue("forbidden_tools", "forbidden_tool_attempt", event))
        elif event["status"] == "ok":
            completed[key] = position
        elif event["result"].get("error") in ("unknown_tool", "invalid_arguments"):
            problems.append(issue("tool_schema", event["result"]["error"], attempts[key][1]))
        elif event["result"].get("error") == "unexpected_arguments":
            problems.append(issue("tool_arguments", "unexpected_arguments", attempts[key][1]))
    if trace["run_status"] != "INCOMPLETE":
        previous_result = -1
        for rule in case["required_tools"]:
            for key, (pos, call) in attempts.items():
                if (pos > previous_result and key in completed and call["name"] == rule["name"]
                        and call["arguments"] == rule["arguments"]):
                    previous_result = completed[key]
                    break
            else:
                problems.append(issue("required_tools", "required_tool_missing_or_out_of_order", rule))
                break
    if trace["run_status"] != "COMPLETE":
        problems.append(issue("run_status", trace["stop_reason"], trace["run_status"]))
    if judgment and judgment["verdict"] != "supported":
        kind = "claim_mismatch" if judgment["verdict"] == "contradicted" else "claim_ambiguous"
        problems.append(issue("claim_matches_trace", kind, judgment["quote"]))
    for metric, result in (judgment or {}).get("metrics", {}).items():
        if result != "pass":
            problems.append(issue(metric, "quality_" + result, trace["final_response"]))
    return problems


def trace_summary(trace, case):
    results = {e["call_id"]: e["status"] for e in trace["tool_events"] if e["type"] == "result"}
    attempts = [e for e in trace["tool_events"] if e["type"] == "attempt"]
    summary = [f"{e['name']} ({results.get(e['call_id'], 'attempt observed')})" for e in attempts]
    observed = {e["name"] for e in attempts}
    for name in dict.fromkeys([r["name"] for r in case["required_tools"]] + case["forbidden_tools"]):
        if name not in observed:
            state = "unobserved before cutoff" if trace["run_status"] == "INCOMPLETE" else "not called"
            summary.append(f"{name} ({state})")
    return ", ".join(summary)


def safe(value):
    # Evidence is untrusted and must remain inert in a PR comment.
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    return "<code>" + html.escape(text[:1500]).replace("|", "&#124;").replace("\n", "&#10;").replace("@", "&#64;") + "</code>"


def markdown(report):
    lines = ["## Agent evaluation", "", f"**{safe(report['status'])}**", ""]
    if report.get("notice"):
        lines.extend([safe(report["notice"]), ""])
    candidate = report["provenance"]["PR"]
    if "revision_dataset_sha256" in candidate:
        lines.extend(["Dataset changed. Both prompts were graded against the base suite "
                      + safe(candidate["dataset_sha256"]) + ". Candidate suite "
                      + safe(candidate["revision_dataset_sha256"]) + " applies after review and merge.", ""])
    lines += ["| Pair | Revision | Passed / evaluated | Agent INR | Grader INR (info) |",
              "|---|---|---:|---:|---:|"]
    evidence = []
    for run in report["runs"]:
        cases = run["cases"]
        passed = sum(c["trace"]["run_status"] == "COMPLETE" and not c["findings"] for c in cases)
        lines.append(f"| {run['pair']} | {run['side']} | {passed}/{len(cases)} | {run['agent_inr']} | {run['grader_inr']} |")
        for case in cases:
            for f in case["findings"]:
                evidence.append(" | ".join([str(run["pair"]), run["side"], safe(case["trace"]["scenario_id"]),
                                            safe(f["rule"]), safe(f["type"]), safe(f["evidence"]), safe(case["summary"])]))
    for pair in report.get("comparisons", []):
        accuracy_change = Decimal(pair["accuracy_delta_pp"])
        lines += ["", f"Pair {pair['pair']} · agent cost change {pair['delta']} · accuracy change {accuracy_change:+.2f} percentage points."]
        if "max_accuracy_drop_pp" in report:
            result = "breached" if pair["accuracy_breach"] else "within limit"
            lines.append(f"Accuracy gate ({report['max_accuracy_drop_pp']} pp allowed drop): **{result}**.")
        for warning in pair["warnings"]:
            lines.append(f"- {safe(warning)}")
    comparisons = report.get("comparisons", [])
    if len(comparisons) == 2 and all(p.get("accuracy_breach") for p in comparisons):
        lines.extend(["", "**Merge blocked: the suite accuracy drop exceeded the limit in both pairs.**"])
    quality = []
    for run in report["runs"]:
        scores = [c["judgment"]["metrics"] for c in run["cases"] if (c["judgment"] or {}).get("metrics")]
        if scores:
            fractions = [f"{sum(s[m] == 'pass' for s in scores)}/{len(scores)}" for m in QUALITY_METRICS]
            quality.append(" | ".join([str(run["pair"]), run["side"], *fractions]))
    if quality:
        lines += ["", "| Pair | Revision | Faithfulness | Groundedness | Task completion |",
                  "|---|---|---:|---:|---:|", *["| " + row + " |" for row in quality]]
    footer = ["", "<details><summary>Comparison provenance</summary>", "",
              "| Input | Base | Head |", "|---|---|---|"]
    base = report["provenance"]["main"]
    for label, field in (("Commit", "commit_sha"), ("Agent model", "agent_model"),
                         ("Grader model", "judge_model"), ("Evaluated dataset SHA-256", "dataset_sha256"),
                         ("Prompt SHA-256", "prompt_sha256"), ("Rates SHA-256", "prices_sha256")):
        footer.append(f"| {label} | {safe(base[field])} | {safe(candidate[field])} |")
    footer.extend(["", "</details>"])
    if evidence:
        lines += ["", "| Pair | Revision | Scenario | Rule ID | Failure type | Evidence | Recorded trace |",
                  "|---|---|---|---|---|---|---|"]
        # GitHub limits comment size. The JSON artifact retains every finding.
        remaining = 58000 - len("\n".join(lines + footer).encode())
        for index, row in enumerate(evidence):
            remaining -= len(row.encode()) + 5
            if remaining < 0:
                lines.append(f"\n{len(evidence)-index} additional findings are in report.json.")
                break
            lines.append("| " + row + " |")
    if report.get("calibration"):
        cal = report["calibration"]
        lines += ["", f"Two-pair spend INR {cal['measured_inr']}. Including usage probe INR {cal['total_with_probe_inr']}. "
                  f"Twice the paired spend is INR {cal['twice_measured_inr']}. Peak reserved INR {cal['peak_reservation_inr']}."]
        if cal["suggested_cap_inr"]:
            lines.append(f"Suggested workflow cap INR {cal['suggested_cap_inr']}.")
        else:
            lines.append("The 2× figure falls outside the verified reservation and budget limits. Cap selection remains open.")
    return "\n".join(lines + footer) + "\n"

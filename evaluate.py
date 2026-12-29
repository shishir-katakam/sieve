"""Evaluate MiniLM and optional local Ollama planner accuracy on 120 labelled cases."""
import argparse
import json
import os
from pathlib import Path

from planner import suggest


def evaluate(cases, engine, limit=None):
    selected = cases[:limit] if limit else cases
    results = []
    correct = 0
    failed = 0
    for case in selected:
        try:
            prediction = suggest(case["instruction"], {}, engine)
            actual = {"strategy": prediction.strategy, "dedup": prediction.dedup}
            matched = actual == case["expected"]
            correct += int(matched)
            results.append({
                "id": case["id"], "expected": case["expected"],
                "actual": actual, "correct": matched,
            })
        except Exception as exc:
            failed += 1
            results.append({
                "id": case["id"], "expected": case["expected"],
                "error": type(exc).__name__ + ": " + str(exc)[:160],
                "correct": False,
            })
    n = len(selected)
    groups = {}
    for case, result in zip(selected, results):
        label = case["expected"]["strategy"] + "/" + case["expected"]["dedup"]
        bucket = groups.setdefault(label, {"cases": 0, "correct": 0})
        bucket["cases"] += 1
        bucket["correct"] += int(result["correct"])
    return {
        "engine": engine,
        "cases": n,
        "correct": correct,
        "failed": failed,
        "accuracy": round(correct / n, 4) if n else None,
        "by_policy": {
            label: {
                **bucket,
                "accuracy": round(bucket["correct"] / bucket["cases"], 4),
            }
            for label, bucket in groups.items()
        },
        "incorrect": [
            {
                "id": case["id"], "instruction": case["instruction"],
                "expected": case["expected"], "actual": result.get("actual"),
                "error": result.get("error"),
            }
            for case, result in zip(selected, results)
            if not result["correct"]
        ],
        "results": results,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ollama-limit", type=int, default=120)
    parser.add_argument("--details", action="store_true")
    args = parser.parse_args()
    fixture = json.loads(Path(__file__).with_name("advanced_eval_cases.json").read_text())
    cases = fixture["cases"]
    mini = evaluate(cases, "minilm")
    report = {"fixture": fixture["count"], "minilm": mini}
    if os.getenv("OLLAMA_URL"):
        report["ollama"] = evaluate(cases, "ollama", args.ollama_limit)
    else:
        report["ollama"] = {
            "status": "not_run",
            "reason": "Set OLLAMA_URL and OLLAMA_MODEL to evaluate the local Ollama planner.",
        }
    if not args.details:
        for engine in ("minilm", "ollama"):
            if engine in report and "results" in report[engine]:
                report[engine].pop("results")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()

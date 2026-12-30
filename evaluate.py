"""Evaluate MiniLM and an optional Ollama planner on 120 labelled instructions.

Run: python evaluate.py
Compare a local Ollama instance: OLLAMA_URL=http://127.0.0.1:11434 OLLAMA_MODEL=qwen2.5:3b python evaluate.py
"""
import argparse
import json
import os
from pathlib import Path

from fastapi import HTTPException
from planner import suggest

parser = argparse.ArgumentParser()
parser.add_argument("--cases", default="evaluation_cases.json")
parser.add_argument("--output", default="evaluation_results.json")
parser.add_argument("--ollama-limit", type=int, default=120)
args = parser.parse_args()

dataset = json.loads(Path(args.cases).read_text(encoding="utf-8"))
cases = dataset["cases"]
if len(cases) < 100:
    raise SystemExit("The labelled evaluation set must contain at least 100 cases.")

results = []
minilm_correct = 0
for case in cases:
    expected = case["expected"]
    prediction = suggest(case["goal"], {"emails": [1]}, "minilm")
    actual = {"strategy": prediction.strategy, "dedup": prediction.dedup}
    matched = actual == expected
    minilm_correct += int(matched)
    results.append({
        "id": case["id"],
        "split": case["split"],
        "goal": case["goal"],
        "expected": expected,
        "minilm": actual,
        "minilm_correct": matched,
    })

summary = {
    "cases": len(cases),
    "minilm": {
        "correct": minilm_correct,
        "accuracy": round(minilm_correct / len(cases), 4),
    },
    "ollama": {"status": "not_configured"},
}
if os.getenv("OLLAMA_URL"):
    limit = max(1, min(args.ollama_limit, len(cases)))
    ollama_correct = 0
    ollama_results = 0
    for index, case in enumerate(cases[:limit]):
        try:
            prediction = suggest(
                case["goal"], {"emails": [1]}, "ollama"
            )
            actual = {"strategy": prediction.strategy, "dedup": prediction.dedup}
            matched = actual == case["expected"]
            ollama_correct += int(matched)
            ollama_results += 1
            results[index]["ollama"] = actual
            results[index]["ollama_correct"] = matched
        except (HTTPException, OSError, ValueError) as exc:
            summary["ollama"] = {
                "status": "error",
                "completed": ollama_results,
                "error": str(exc)[:240],
            }
            break
    else:
        summary["ollama"] = {
            "status": "complete",
            "cases": ollama_results,
            "correct": ollama_correct,
            "accuracy": round(ollama_correct / max(1, ollama_results), 4),
        }
    summary["ollama"]["model"] = os.getenv("OLLAMA_MODEL", "qwen2.5:3b")

summary["by_split"] = {}
for split in sorted({case["split"] for case in cases}):
    group = [r for r in results if r["split"] == split]
    summary["by_split"][split] = {
        "cases": len(group),
        "minilm_accuracy": round(
            sum(r["minilm_correct"] for r in group) / max(1, len(group)), 4
        ),
    }

output = {"summary": summary, "results": results}
Path(args.output).write_text(json.dumps(output, indent=2), encoding="utf-8")
print(json.dumps(summary, indent=2))

"""Compare installed Ollama models on the labelled timeline benchmark."""

from __future__ import annotations

import argparse
import json
import os
import sys
import types
from pathlib import Path
from time import perf_counter

import requests


ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
DATASET = BACKEND / "tests" / "data" / "timeline_model_benchmark.json"
REPORT = BACKEND / "tests" / "data" / "timeline_model_benchmark_results.json"
OLLAMA_URL = os.getenv("OLLAMA_URL", "http://localhost:11434").rstrip("/")


def load_timeline_function():
    """Load the real timeline module without importing project dependencies."""
    sys.path.insert(0, str(BACKEND))

    # timeline_ai only needs settings.llm_model from this module.
    core = types.ModuleType("app.core")
    core.__path__ = []
    config = types.ModuleType("app.core.config")
    config.settings = types.SimpleNamespace(
        llm_model=os.getenv("BENCHMARK_DEFAULT_MODEL", "benchmark-placeholder")
    )

    sys.modules["app.core"] = core
    sys.modules["app.core.config"] = config

    from app.functions.timeline.timeline_ai import analyze_timeline_events

    return analyze_timeline_events


def installed_models() -> set[str]:
    response = requests.get(f"{OLLAMA_URL}/api/tags", timeout=10)
    response.raise_for_status()
    data = response.json()

    return {
        model.get("name") or model.get("model")
        for model in data.get("models", [])
        if model.get("name") or model.get("model")
    }


def score_model(model: str, examples: list[dict], analyze) -> dict:
    candidates = [(item["text"], "") for item in examples]
    contexts = [("", "", "") for _ in examples]

    started = perf_counter()
    analyses = analyze(candidates, contexts=contexts, model=model)
    elapsed = perf_counter() - started

    tp = fp = tn = fn = 0
    unresolved = []
    category_correct = 0
    category_total = 0
    evidence_correct = 0
    evidence_total = 0
    mistakes = []

    for example, analysis in zip(examples, analyses):
        expected = example["expected_event"]

        if analysis is None:
            unresolved.append(example["id"])
            continue

        predicted = analysis.keep

        if expected and predicted:
            tp += 1
        elif not expected and predicted:
            fp += 1
            mistakes.append({
                "id": example["id"],
                "type": "false_positive",
                "text": example["text"],
                "expected_category": example["expected_category"],
                "expected_evidence": example["expected_evidence"],
                "predicted_category": analysis.category,
                "predicted_evidence": analysis.evidence,
                "importance": analysis.importance,
                "reason": analysis.reason,
            })
        elif expected and not predicted:
            fn += 1
            mistakes.append({
                "id": example["id"],
                "type": "false_negative",
                "text": example["text"],
                "expected_category": example["expected_category"],
                "expected_evidence": example["expected_evidence"],
                "predicted_category": analysis.category,
                "predicted_evidence": analysis.evidence,
                "importance": analysis.importance,
                "reason": analysis.reason,
            })
        else:
            tn += 1

        if expected and predicted:
            category_total += 1
            if analysis.category == example["expected_category"]:
                category_correct += 1

            evidence_total += 1
            if analysis.evidence == example["expected_evidence"]:
                evidence_correct += 1

    scored = tp + fp + tn + fn
    precision = tp / (tp + fp) if tp + fp else 0.0
    recall = tp / (tp + fn) if tp + fn else 0.0
    f1 = (
        2 * precision * recall / (precision + recall)
        if precision + recall else 0.0
    )

    return {
        "model": model,
        "elapsed_seconds": round(elapsed, 3),
        "seconds_per_example": round(elapsed / len(examples), 3),
        "examples_total": len(examples),
        "examples_scored": scored,
        "unresolved_count": len(unresolved),
        "unresolved_ids": unresolved,
        "true_positives": tp,
        "false_positives": fp,
        "true_negatives": tn,
        "false_negatives": fn,
        "precision": round(precision, 4),
        "recall": round(recall, 4),
        "f1": round(f1, 4),
        "category_accuracy": (
            round(category_correct / category_total, 4)
            if category_total else None
        ),
        "evidence_accuracy": (
            round(evidence_correct / evidence_total, 4)
            if evidence_total else None
        ),
        "mistakes": mistakes,
    }


def main():
    parser = argparse.ArgumentParser(
        description="Benchmark installed Ollama models on D&D timeline events."
    )
    parser.add_argument(
        "--models",
        nargs="+",
        help="Exact Ollama model names to benchmark. No models are downloaded.",
    )
    args = parser.parse_args()

    try:
        available = installed_models()
    except (requests.RequestException, ValueError) as error:
        raise SystemExit(f"Cannot contact Ollama at {OLLAMA_URL}: {error}")

    print("Installed Ollama models:")
    if available:
        for name in sorted(available):
            print(f"  - {name}")
    else:
        print("  (none)")

    if not args.models:
        raise SystemExit(
            "\nNo benchmark models specified. Install the chosen models first, "
            "then run this script with --models and their exact names."
        )

    missing = [name for name in args.models if name not in available]
    if missing:
        raise SystemExit(
            "\nThese models are not installed; nothing was downloaded:\n  "
            + "\n  ".join(missing)
        )

    data = json.loads(DATASET.read_text(encoding="utf-8"))
    examples = data["examples"]

    if not examples:
        raise SystemExit("The benchmark dataset is empty.")

    print(
        f"\nDataset: {len(examples)} examples | "
        f"{sum(x['expected_event'] for x in examples)} positive | "
        f"{sum(not x['expected_event'] for x in examples)} negative"
    )

    analyze = load_timeline_function()
    reports = []

    for model in args.models:
        print(f"\nBenchmarking: {model}")
        result = score_model(model, examples, analyze)
        reports.append(result)

        print(
            f"  Precision: {result['precision']:.3f} | "
            f"Recall: {result['recall']:.3f} | "
            f"F1: {result['f1']:.3f}"
        )
        print(
            f"  FP: {result['false_positives']} | "
            f"FN: {result['false_negatives']} | "
            f"Unresolved: {result['unresolved_count']}"
        )
        print(
            f"  Category accuracy: {result['category_accuracy']} | "
            f"Evidence accuracy: {result['evidence_accuracy']}"
        )
        print(
            f"  Time: {result['elapsed_seconds']}s total | "
            f"{result['seconds_per_example']}s/example"
        )


    # Preserve previous benchmark results and update only models tested now.
    if REPORT.exists():
        report = json.loads(REPORT.read_text(encoding="utf-8"))
    else:
        report = {}

    report["dataset"] = str(DATASET.relative_to(ROOT))
    report["dataset_version"] = data.get("version")
    report["dataset_examples"] = len(examples)
    report["configuration"] = {
        "ollama_url": OLLAMA_URL,
        "timeout_seconds": float(os.getenv("TIMELINE_AI_TIMEOUT", "45")),
        "batch_size": 3,
    }

    existing_results = {
        result["model"]: result
        for result in report.get("results", [])
    }

    for result in reports:
        existing_results[result["model"]] = result

    report["results"] = list(existing_results.values())

    REPORT.write_text(
        json.dumps(report, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )

    REPORT.write_text(
        json.dumps(report, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    print(f"\nFull report saved to: {REPORT.relative_to(ROOT)}")


if __name__ == "__main__":
    main()

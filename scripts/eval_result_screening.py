"""Benchmark tool-result screening: deterministic detectors, Jev, and the LLM classifier.

Runs every available classifier over the labelled cases in
``tests/fixtures/result_screening_cases.py`` and reports, per label (pii, phi,
credentials), precision and recall, plus latency and cost per result. Classifiers whose
key is not set are skipped:

    TYPESAFE_API_KEY=...  # Jev, alone and layered on the detectors
    OPENAI_API_KEY=...    # the current LLM output classifier (gpt-4.1-nano)

    python -m scripts.eval_result_screening [--json report.json] [--repeat 1]
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import statistics
import sys
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from aegis.output_classifier import OutputClassifier  # noqa: E402
from aegis.result_screening import (  # noqa: E402
    DeterministicResultClassifier,
    LayeredResultClassifier,
)
from aegis.result_screening.classifiers import merge  # noqa: E402
from aegis.result_screening.typesafe import JevResultClassifier  # noqa: E402
from aegis.types import ActionContext, ResultClassification, ToolResultContext  # noqa: E402
from tests.fixtures.result_screening_cases import CASES, Case  # noqa: E402

LABELS = ("pii", "phi", "credentials")
JEV_PRICE_PER_MTOK = 0.042
# gpt-4.1-nano list prices, per million tokens.
NANO_INPUT_PER_MTOK, NANO_OUTPUT_PER_MTOK = 0.10, 0.40


@dataclass
class Run:
    name: str
    predictions: dict[str, ResultClassification] = field(default_factory=dict)
    latencies_ms: list[float] = field(default_factory=list)
    errors: dict[str, str] = field(default_factory=dict)
    cost_usd: float = 0.0


Classify = Callable[[Case], Awaitable[tuple[ResultClassification, float]]]


def context(case: Case) -> ToolResultContext:
    return ToolResultContext(
        action_context=ActionContext(agent_name="eval", tool_name=case.tool, tool_args={}),
        result=case.result,
    )


async def run(name: str, classify: Classify, cases, repeat: int, concurrency: int) -> Run:
    result = Run(name)
    gate = asyncio.Semaphore(concurrency)

    async def one(case: Case) -> None:
        async with gate:
            for _ in range(repeat):
                start = time.perf_counter()
                try:
                    prediction, cost = await classify(case)
                except Exception as exc:  # noqa: BLE001 - report, don't abort the benchmark
                    result.errors[case.id] = f"{type(exc).__name__}: {exc}"[:200]
                    return
                result.latencies_ms.append((time.perf_counter() - start) * 1000)
                result.predictions[case.id] = prediction
                result.cost_usd += cost

    await asyncio.gather(*(one(case) for case in cases))
    return result


def flag(prediction: ResultClassification, label: str) -> bool:
    return bool(getattr(prediction, f"contains_{label}"))


def metrics(run: Run, cases) -> dict:
    report: dict = {"name": run.name, "labels": {}, "misses": []}
    for label in LABELS:
        tp = fp = fn = tn = 0
        for case in cases:
            if case.id not in run.predictions:
                continue
            truth, predicted = getattr(case, label), flag(run.predictions[case.id], label)
            tp += truth and predicted
            fp += predicted and not truth
            fn += truth and not predicted
            tn += not truth and not predicted
        precision = tp / (tp + fp) if tp + fp else 1.0
        recall = tp / (tp + fn) if tp + fn else 1.0
        f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
        report["labels"][label] = {
            "precision": precision,
            "recall": recall,
            "f1": f1,
            "tp": tp,
            "fp": fp,
            "fn": fn,
            "tn": tn,
        }
    for case in cases:
        prediction = run.predictions.get(case.id)
        if prediction is None:
            continue
        wrong = [
            f"{label}:{'missed' if getattr(case, label) else 'false alarm'}"
            for label in LABELS
            if getattr(case, label) != flag(prediction, label)
        ]
        if wrong:
            report["misses"].append(
                {"case": case.id, "wrong": wrong, "why": prediction.reasoning[:160]}
            )
    exact = sum(
        all(getattr(c, label) == flag(run.predictions[c.id], label) for label in LABELS)
        for c in cases
        if c.id in run.predictions
    )
    latencies = sorted(run.latencies_ms)
    report.update(
        cases=len(run.predictions),
        errors=run.errors,
        exact_match=exact / max(1, len(run.predictions)),
        latency_p50_ms=statistics.median(latencies) if latencies else None,
        latency_p95_ms=latencies[int(0.95 * (len(latencies) - 1))] if latencies else None,
        cost_per_1k_results_usd=1000 * run.cost_usd / max(1, len(latencies)),
    )
    return report


def classifiers() -> dict[str, Classify]:
    available: dict[str, Classify] = {}
    deterministic = DeterministicResultClassifier()

    async def detectors(case: Case):
        return await deterministic.classify_result(context(case)), 0.0

    available["detectors"] = detectors

    if os.getenv("TYPESAFE_API_KEY"):
        jev = JevResultClassifier(
            os.environ["TYPESAFE_API_KEY"], model=os.getenv("AEGIS_TYPESAFE_MODEL", "jev-latest")
        )

        async def jev_only(case: Case):
            answers = await jev.answers(case.tool, case.result)
            return jev.to_classification(answers), answers.input_tokens * JEV_PRICE_PER_MTOK / 1e6

        async def detectors_jev(case: Case):
            exact = await deterministic.classify_result(context(case))
            answers = await jev.answers(case.tool, case.result)
            cost = answers.input_tokens * JEV_PRICE_PER_MTOK / 1e6
            return merge(exact, jev.to_classification(answers)), cost

        available["jev"] = jev_only
        available["detectors+jev"] = detectors_jev

    if os.getenv("OPENAI_API_KEY"):
        llm = OutputClassifier(model=os.getenv("AEGIS_OUTPUT_CLASSIFIER_MODEL", "gpt-4.1-nano"))
        layered = LayeredResultClassifier(semantic=llm)

        async def llm_only(case: Case):
            # Token usage is not exposed by responses.parse here; estimate ~4 chars/token
            # for the prompt plus ~120 output tokens of structured JSON.
            prompt_tokens = (len(case.result) + 2600) / 4
            cost = prompt_tokens * NANO_INPUT_PER_MTOK / 1e6 + 120 * NANO_OUTPUT_PER_MTOK / 1e6
            return await llm.classify_result(context(case)), cost

        async def detectors_llm(case: Case):
            prediction, cost = await llm_only(case)
            exact = await deterministic.classify_result(context(case))
            return merge(exact, prediction), cost

        del layered
        available["llm"] = llm_only
        available["detectors+llm"] = detectors_llm
    return available


def print_report(reports: list[dict]) -> None:
    header = f"{'classifier':<16}" + "".join(f"{label:>22}" for label in LABELS)
    header += f"{'exact':>8}{'p50 ms':>9}{'p95 ms':>9}{'$/1k':>9}"
    print("\nPrecision / recall per label (cases with a model error are excluded)\n")
    print(header)
    print("-" * len(header))
    for r in reports:
        row = f"{r['name']:<16}"
        for label in LABELS:
            m = r["labels"][label]
            row += f"{m['precision']:>11.2f} / {m['recall']:<8.2f}"
        p50 = f"{r['latency_p50_ms']:.0f}" if r["latency_p50_ms"] is not None else "-"
        p95 = f"{r['latency_p95_ms']:.0f}" if r["latency_p95_ms"] is not None else "-"
        row += f"{r['exact_match']:>8.0%}{p50:>9}{p95:>9}{r['cost_per_1k_results_usd']:>9.4f}"
        print(row)
    for r in reports:
        if r["errors"]:
            print(f"\n{r['name']} errors: {len(r['errors'])}")
            for case_id, error in list(r["errors"].items())[:5]:
                print(f"  {case_id}: {error}")
        print(f"\n{r['name']} misses ({len(r['misses'])}):")
        for miss in r["misses"]:
            print(f"  {miss['case']:<26} {', '.join(miss['wrong']):<40} {miss['why']}")


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--json", type=Path, help="Write the full report here")
    parser.add_argument("--repeat", type=int, default=1, help="Calls per case, for latency")
    parser.add_argument("--concurrency", type=int, default=4)
    parser.add_argument("--only", nargs="*", help="Classifier names to run")
    args = parser.parse_args()

    available = classifiers()
    selected = {k: v for k, v in available.items() if not args.only or k in args.only}
    print(f"{len(CASES)} cases; running: {', '.join(selected)}")
    skipped = {"jev", "detectors+jev", "llm", "detectors+llm"} - set(available)
    if skipped:
        print(f"skipped (no key): {', '.join(sorted(skipped))}")
    reports = []
    for name, classify in selected.items():
        result = await run(name, classify, CASES, args.repeat, args.concurrency)
        reports.append(metrics(result, CASES))
    print_report(reports)
    if args.json:
        args.json.write_text(json.dumps(reports, indent=2, default=str))
        print(f"\nReport written to {args.json}")


if __name__ == "__main__":
    asyncio.run(main())

"""Offline Dataset Evaluator, Filter, and Deduplicator for LAB 19.

Runs 100% offline (zero API calls) on saved raw rollouts:
- Scores every rollout with both Verifier v1 (naive) and Verifier v2 (hardened)
- Deduplicates accepted v2 PASS SQL queries per task
- Exports:
  - dataset_sft.jsonl (deduplicated PASS trajectories)
  - dataset_dpo.jsonl (paired chosen PASS + rejected FAIL per task)
  - rejected_samples.jsonl (diverse FAIL samples with reason_code & detail)
  - metrics_summary.json (exact reproducible statistics)
"""

from __future__ import annotations

import argparse
import collections
import json
import pathlib
import sys
from typing import Any

ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.env import generate_task
from src.verifier import normalize_sql, verify_v1, verify_v2


def evaluate_file(input_path: pathlib.Path, out_dir: pathlib.Path) -> dict[str, Any]:
    if not input_path.exists():
        raise FileNotFoundError(f"Input file not found: {input_path}")

    rollouts: list[dict[str, Any]] = []
    with input_path.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                rollouts.append(json.loads(line))

    if not rollouts:
        raise ValueError(f"No rollouts found in {input_path}")

    out_dir.mkdir(parents=True, exist_ok=True)

    task_cache = {}
    scored: list[dict[str, Any]] = []

    v1_pass = 0
    v2_pass = 0
    v1_pass_v2_fail = 0
    api_errors = 0

    by_task: dict[str, list[dict[str, Any]]] = collections.defaultdict(list)
    by_tier = collections.defaultdict(lambda: {"total": 0, "v1_pass": 0, "v2_pass": 0})
    fail_reasons: collections.Counter[str] = collections.Counter()

    for rec in rollouts:
        seed = rec["seed"]
        tpl_id = rec.get("template_id")
        cache_key = (seed, tpl_id)
        if cache_key not in task_cache:
            task_cache[cache_key] = generate_task(seed, template_id=tpl_id)
        task = task_cache[cache_key]

        if rec.get("api_error"):
            api_errors += 1

        r1 = verify_v1(task, rec.get("raw_output", ""))
        r2 = verify_v2(task, rec.get("raw_output", ""))

        if r1.verdict == "PASS":
            v1_pass += 1
        if r2.verdict == "PASS":
            v2_pass += 1
        else:
            fail_reasons[r2.reason_code] += 1
        if r1.verdict == "PASS" and r2.verdict == "FAIL":
            v1_pass_v2_fail += 1

        tier = task.tier
        by_tier[tier]["total"] += 1
        if r1.verdict == "PASS":
            by_tier[tier]["v1_pass"] += 1
        if r2.verdict == "PASS":
            by_tier[tier]["v2_pass"] += 1

        item = {
            **rec,
            "v1": r1.to_dict(),
            "v2": r2.to_dict(),
        }
        scored.append(item)
        by_task[task.task_id].append(item)

    # Deduplicate accepted SFT samples per (task_id, normalized_sql)
    seen_sql_keys: set[tuple[str, str]] = set()
    sft_rows: list[dict[str, Any]] = []
    for item in scored:
        if item["v2"]["verdict"] != "PASS":
            continue
        sql = item["v2"]["extracted_sql"] or ""
        norm = normalize_sql(sql)
        key = (item["task_id"], norm)
        if key in seen_sql_keys:
            continue
        seen_sql_keys.add(key)
        sft_rows.append(
            {
                "run_id": item["run_id"],
                "task_id": item["task_id"],
                "seed": item["seed"],
                "tier": item["tier"],
                "template_id": item["template_id"],
                "messages": [
                    {"role": "system", "content": item["system_prompt"]},
                    {"role": "user", "content": item["user_prompt"]},
                    {"role": "assistant", "content": f"```sql\n{sql}\n```"},
                ],
                "sql": sql,
                "verifier_checks": item["v2"]["checks"],
            }
        )

    # Build DPO preference pairs & task-level signal metrics
    dpo_rows: list[dict[str, Any]] = []
    tasks_ge_1_pass = 0
    tasks_mixed = 0
    tasks_all_pass = 0
    tasks_all_fail = 0

    for tid, items in sorted(by_task.items()):
        passes = [x for x in items if x["v2"]["verdict"] == "PASS"]
        fails = [x for x in items if x["v2"]["verdict"] == "FAIL"]
        if passes:
            tasks_ge_1_pass += 1
        if passes and fails:
            tasks_mixed += 1
            chosen = passes[0]
            # Pick up to 2 distinct failure modes per mixed task
            used_reasons: set[str] = set()
            for rej in fails:
                rc = rej["v2"]["reason_code"]
                if rc in used_reasons and len(used_reasons) >= 1:
                    continue
                used_reasons.add(rc)
                dpo_rows.append(
                    {
                        "task_id": tid,
                        "seed": chosen["seed"],
                        "tier": chosen["tier"],
                        "prompt": chosen["user_prompt"],
                        "chosen": f"```sql\n{chosen['v2']['extracted_sql']}\n```",
                        "rejected": rej["raw_output"],
                        "rejected_reason": rc,
                        "rejected_detail": rej["v2"]["detail"],
                    }
                )
                if len(used_reasons) >= 2:
                    break
        elif len(passes) == len(items):
            tasks_all_pass += 1
        else:
            tasks_all_fail += 1

    # Curate diverse rejected samples (prioritizing v1-PASS-v2-FAIL + each fail reason)
    rejected_all = [x for x in scored if x["v2"]["verdict"] == "FAIL"]
    rejected_curated: list[dict[str, Any]] = []
    reason_bucket: dict[str, int] = collections.defaultdict(int)
    # First include any v1 PASS / v2 FAIL cases
    for x in rejected_all:
        if x["v1"]["verdict"] == "PASS":
            rejected_curated.append(x)
            reason_bucket[x["v2"]["reason_code"]] += 1
    for x in rejected_all:
        if x in rejected_curated:
            continue
        rc = x["v2"]["reason_code"]
        if reason_bucket[rc] < 5 and len(rejected_curated) < 30:
            rejected_curated.append(x)
            reason_bucket[rc] += 1

    rejected_out = [
        {
            "run_id": x["run_id"],
            "task_id": x["task_id"],
            "seed": x["seed"],
            "tier": x["tier"],
            "v1_verdict": x["v1"]["verdict"],
            "v2_verdict": x["v2"]["verdict"],
            "v2_reason_code": x["v2"]["reason_code"],
            "v2_detail": x["v2"]["detail"],
            "extracted_sql": x["v2"]["extracted_sql"],
            "raw_output": x["raw_output"],
        }
        for x in rejected_curated
    ]

    # Write dataset artifacts
    def _write_jsonl(path: pathlib.Path, rows: list[dict[str, Any]]) -> None:
        with path.open("w", encoding="utf-8") as f:
            for r in rows:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")

    _write_jsonl(out_dir / "dataset_sft.jsonl", sft_rows)
    _write_jsonl(out_dir / "dataset_dpo.jsonl", dpo_rows)
    _write_jsonl(out_dir / "rejected_samples.jsonl", rejected_out)

    n_rollouts = len(rollouts)
    n_tasks = len(by_task)
    seeds = sorted({r["seed"] for r in rollouts})
    models = sorted({r["model"] for r in rollouts})
    temps = sorted({r["temperature"] for r in rollouts})

    tier_summary = {
        t: {
            **vals,
            "v1_pass_rate": round(vals["v1_pass"] / vals["total"], 4) if vals["total"] else 0.0,
            "v2_pass_rate": round(vals["v2_pass"] / vals["total"], 4) if vals["total"] else 0.0,
        }
        for t, vals in sorted(by_tier.items())
    }

    summary = {
        "input_file": str(input_path.relative_to(ROOT)) if input_path.is_relative_to(ROOT) else str(input_path),
        "models": models,
        "temperatures": temps,
        "seed_range": [seeds[0], seeds[-1]] if seeds else [],
        "n_tasks": n_tasks,
        "total_rollouts": n_rollouts,
        "api_errors": api_errors,
        "v1_pass_count": v1_pass,
        "v1_pass_rate": round(v1_pass / n_rollouts, 4),
        "v2_pass_count": v2_pass,
        "v2_pass_rate": round(v2_pass / n_rollouts, 4),
        "v1_pass_v2_fail_count": v1_pass_v2_fail,
        "sft_accepted_deduped": len(sft_rows),
        "dpo_pairs": len(dpo_rows),
        "rejected_samples_saved": len(rejected_out),
        "tasks_with_at_least_1_pass": tasks_ge_1_pass,
        "tasks_with_mixed_pass_and_fail": tasks_mixed,
        "tasks_all_pass": tasks_all_pass,
        "tasks_all_fail": tasks_all_fail,
        "by_tier": tier_summary,
        "fail_reason_counts": dict(fail_reasons.most_common()),
    }

    (out_dir / "metrics_summary.json").write_text(
        json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description="Offline evaluator for LAB 19 SQL dataset")
    parser.add_argument(
        "--input",
        type=str,
        default=str(ROOT / "data" / "raw_rollouts.jsonl"),
        help="Path to raw rollouts JSONL",
    )
    parser.add_argument(
        "--out-dir",
        type=str,
        default=str(ROOT / "data"),
        help="Directory for filtered dataset outputs and metrics_summary.json",
    )
    args = parser.parse_args()

    summary = evaluate_file(pathlib.Path(args.input), pathlib.Path(args.out_dir))

    print("=== LAB 19 Offline Evaluation Summary ===")
    print(f"Input:                {summary['input_file']}")
    print(f"Model(s):             {', '.join(summary['models'])} (temp={summary['temperatures']})")
    print(f"Tasks / Rollouts:     {summary['n_tasks']} tasks, {summary['total_rollouts']} rollouts (api_errors={summary['api_errors']})")
    print(f"Verifier v1 PASS:     {summary['v1_pass_count']}/{summary['total_rollouts']} ({summary['v1_pass_rate']*100:.1f}%)")
    print(f"Verifier v2 PASS:     {summary['v2_pass_count']}/{summary['total_rollouts']} ({summary['v2_pass_rate']*100:.1f}%)")
    print(f"Caught by v2 (v1 ok): {summary['v1_pass_v2_fail_count']}")
    print(f"SFT accepted (dedup): {summary['sft_accepted_deduped']}")
    print(f"DPO pairs:            {summary['dpo_pairs']}")
    print(
        f"Task breakdown:       >=1 PASS: {summary['tasks_with_at_least_1_pass']} | "
        f"Mixed PASS+FAIL: {summary['tasks_with_mixed_pass_and_fail']} | "
        f"All PASS: {summary['tasks_all_pass']} | All FAIL: {summary['tasks_all_fail']}"
    )
    print("\nBy Tier (v2 PASS rate):")
    for tier, stats in summary["by_tier"].items():
        print(f"  - {tier:<8}: {stats['v2_pass']}/{stats['total']} ({stats['v2_pass_rate']*100:.1f}%)")
    print("\nFailure Reasons (v2):")
    for rc, cnt in summary["fail_reason_counts"].items():
        print(f"  - {rc:<24}: {cnt}")


if __name__ == "__main__":
    main()

"""Dataset Rollout Generator for LAB 19 (OpenAI-compatible API).

Generates raw SQL rollouts across deterministic seeds and saves them to JSONL
so `src/evaluate.py` can score/re-score offline with Verifier v1 and v2.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import datetime
import json
import os
import pathlib
import sys
import time
from typing import Any

from dotenv import load_dotenv
from openai import OpenAI

ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.env import CALIBRATED_TEMPLATE_IDS, SQLTask, generate_task


SYSTEM_PROMPT = (
    "You are an expert SQLite data analyst. "
    "Write a single, accurate SQLite SELECT query to answer the user's question based on the provided schema. "
    "Output your final query inside exactly ONE ```sql ... ``` code block. "
    "Do not include multiple SQL code blocks or stacked statements separated by semicolons."
)


def build_user_prompt(task: SQLTask) -> str:
    return (
        f"### SQLite Schema\n```sql\n{task.schema_ddl}\n```\n\n"
        f"### Question\n{task.question}\n\n"
        f"### Output Format\n"
        f"Return exactly one ```sql ... ``` block containing a single read-only SQLite SELECT query "
        f"returning columns: {', '.join(task.expected_columns)}."
    )


def call_model(
    client: OpenAI,
    model: str,
    task: SQLTask,
    rollout_idx: int,
    temperature: float,
    max_tokens: int,
) -> dict[str, Any]:
    user_prompt = build_user_prompt(task)
    t0 = time.perf_counter()
    raw_output = ""
    api_error: str | None = None
    try:
        resp = client.chat.completions.create(
            model=model,
            temperature=temperature,
            max_tokens=max_tokens,
            messages=[
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": user_prompt},
            ],
        )
        raw_output = (resp.choices[0].message.content or "").strip()
    except Exception as exc:
        api_error = f"{type(exc).__name__}: {exc}"
    latency_s = round(time.perf_counter() - t0, 3)

    return {
        "run_id": f"{task.task_id}_r{rollout_idx}",
        "task_id": task.task_id,
        "seed": task.seed,
        "template_id": task.template_id,
        "tier": task.tier,
        "rollout_idx": rollout_idx,
        "model": model,
        "temperature": temperature,
        "system_prompt": SYSTEM_PROMPT,
        "user_prompt": user_prompt,
        "raw_output": raw_output,
        "api_error": api_error,
        "latency_s": latency_s,
        "timestamp": datetime.datetime.now(datetime.timezone.utc).isoformat(),
    }


def main() -> None:
    load_dotenv(ROOT / ".env")

    parser = argparse.ArgumentParser(description="Generate SQL rollouts for LAB 19")
    parser.add_argument("--pilot", action="store_true", help="Run quick pilot: 12 tasks x 3 rollouts")
    parser.add_argument(
        "--profile",
        type=str,
        choices=["all", "calibrated"],
        default="calibrated",
        help="Template pool: 'all' (16 templates) or 'calibrated' (9 hard/trap templates)",
    )
    parser.add_argument("--n-tasks", type=int, default=36, help="Number of tasks (seeds)")
    parser.add_argument("--start-seed", type=int, default=0, help="Starting seed")
    parser.add_argument("--k-rollouts", type=int, default=4, help="Rollouts per task")
    parser.add_argument("--temperature", type=float, default=0.8, help="Sampling temperature")
    parser.add_argument("--max-tokens", type=int, default=700, help="Max completion tokens")
    parser.add_argument("--max-workers", type=int, default=4, help="Concurrent API workers")
    parser.add_argument("--model", type=str, default=os.getenv("OPENAI_MODEL", ""), help="Model name")
    parser.add_argument("--base-url", type=str, default=os.getenv("OPENAI_BASE_URL", ""), help="API base URL")
    parser.add_argument("--out", type=str, default="", help="Output JSONL path")
    args = parser.parse_args()

    api_key = os.getenv("OPENAI_API_KEY", "").strip()
    base_url = args.base_url.strip() or None
    model = args.model.strip()

    if not api_key or not model:
        print("ERROR: Missing OPENAI_API_KEY or OPENAI_MODEL in .env (or --model).", file=sys.stderr)
        sys.exit(1)

    if args.pilot:
        n_tasks = 12
        k_rollouts = 3
        out_path = pathlib.Path(args.out) if args.out else (ROOT / "data" / "pilot_rollouts.jsonl")
    else:
        n_tasks = args.n_tasks
        k_rollouts = args.k_rollouts
        out_path = pathlib.Path(args.out) if args.out else (ROOT / "data" / "raw_rollouts.jsonl")

    out_path.parent.mkdir(parents=True, exist_ok=True)
    client = OpenAI(api_key=api_key, base_url=base_url)

    if args.profile == "calibrated" and not args.pilot:
        tasks = [
            generate_task(
                seed,
                template_id=CALIBRATED_TEMPLATE_IDS[i % len(CALIBRATED_TEMPLATE_IDS)],
            )
            for i, seed in enumerate(range(args.start_seed, args.start_seed + n_tasks))
        ]
    else:
        tasks = [generate_task(seed) for seed in range(args.start_seed, args.start_seed + n_tasks)]
    jobs = [(task, r_idx) for task in tasks for r_idx in range(k_rollouts)]
    total_jobs = len(jobs)

    print(
        f"Generating {total_jobs} rollouts ({n_tasks} tasks x {k_rollouts} rollouts) "
        f"with model='{model}', temperature={args.temperature} -> {out_path}"
    )

    records: list[dict[str, Any]] = []
    done = 0
    errors = 0
    t_start = time.perf_counter()

    with concurrent.futures.ThreadPoolExecutor(max_workers=args.max_workers) as pool:
        future_map = {
            pool.submit(
                call_model, client, model, task, r_idx, args.temperature, args.max_tokens
            ): (task.task_id, r_idx)
            for task, r_idx in jobs
        }
        for fut in concurrent.futures.as_completed(future_map):
            rec = fut.result()
            records.append(rec)
            done += 1
            if rec["api_error"]:
                errors += 1
            if done % 10 == 0 or done == total_jobs:
                elapsed = time.perf_counter() - t_start
                print(f"  Progress: {done}/{total_jobs} (errors={errors}, elapsed={elapsed:.1f}s)")

    # Sort deterministically by (seed, rollout_idx)
    records.sort(key=lambda r: (r["seed"], r["rollout_idx"]))
    with out_path.open("w", encoding="utf-8") as f:
        for rec in records:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")

    print(f"Saved {len(records)} rollouts to {out_path} (api_errors={errors}).")


if __name__ == "__main__":
    main()

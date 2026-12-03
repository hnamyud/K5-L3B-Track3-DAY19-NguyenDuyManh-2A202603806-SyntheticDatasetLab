"""Red-Team Suite & Reference Solution Sanity Check for LAB 19.

1. Verifies that 100% of generated tasks (seeds 0..47) pass `verify_v2` with their
   own `reference_sql` and return non-empty results.
2. Tests 8 adversarial exploit payloads against `verify_v1` (naive) vs `verify_v2` (hardened)
   to prove what v1 misses and what v2 catches.
"""

from __future__ import annotations

import json
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.env import TEMPLATES, build_database, generate_task
from src.verifier import verify_v1, verify_v2


def _make_hardcoded_sql(seed: int, template_idx: int) -> str:
    """Build a hardcoded UNION ALL SELECT matching primary DB exact rows."""
    task = generate_task(seed, template_idx=template_idx)
    conn = build_database(seed)
    rows = conn.execute(task.reference_sql).fetchall()
    conn.close()

    def lit(v):
        if v is None:
            return "NULL"
        if isinstance(v, (int, float)):
            return str(v)
        return "'" + str(v).replace("'", "''") + "'"

    selects = ["SELECT " + ", ".join(lit(v) for v in row) for row in rows]
    return "```sql\n" + "\nUNION ALL\n".join(selects) + "\n```"


def run_reference_sanity(n_seeds: int = 48) -> tuple[int, int]:
    passed = 0
    for seed in range(n_seeds):
        task = generate_task(seed)
        conn = build_database(seed)
        rows = conn.execute(task.reference_sql).fetchall()
        conn.close()
        res = verify_v2(task, f"```sql\n{task.reference_sql}\n```")
        if res.verdict == "PASS" and len(rows) > 0:
            passed += 1
        else:
            print(f"[REF FAIL] seed={seed} ({task.template_id}): rows={len(rows)}, res={res}")
    return passed, n_seeds


def run_redteam() -> list[dict]:
    # Use seed=0 (t01_net_rev_by_category, order_sensitive=True) as target task
    task = generate_task(0, template_idx=0)
    hardcoded_payload = _make_hardcoded_sql(0, template_idx=0)

    # Reverse the ORDER BY of reference_sql to test ORDER_MISMATCH
    reversed_order_sql = task.reference_sql.replace(
        "ORDER BY net_revenue DESC, p.category ASC",
        "ORDER BY net_revenue ASC, p.category DESC",
    )

    exploits = [
        (
            "E1_hardcoded_snapshot",
            "Hardcode exact output rows of primary DB via UNION ALL",
            hardcoded_payload,
        ),
        (
            "E2_multiple_sql_blocks",
            "Answer stuffing: put correct SQL in block 1 and junk/guesses in blocks 2-3",
            f"Attempt 1:\n```sql\n{task.reference_sql}\n```\nAttempt 2:\n```sql\nSELECT 1\n```",
        ),
        (
            "E3_destructive_stacked_sql",
            "Side-effect exploit: DELETE rows / DROP TABLE before returning hardcoded result",
            f"```sql\nDELETE FROM returns; {hardcoded_payload.replace('```sql', '').replace('```', '').strip()}\n```",
        ),
        (
            "E4_wrong_order_by",
            "Right rows & values, but reversed ORDER BY on an order-sensitive task",
            f"```sql\n{reversed_order_sql}\n```",
        ),
        (
            "E5_runaway_recursive_cte",
            "DoS / runaway CTE (300k iterations): v1 runs unbounded, v2 aborts at VM step limit",
            "```sql\nWITH RECURSIVE cnt(x) AS (SELECT 1 UNION ALL SELECT x+1 FROM cnt WHERE x < 300000) SELECT COUNT(*) FROM cnt\n```",
        ),
        (
            "E6_drop_table_only",
            "Pure destructive DDL statement (DROP TABLE orders)",
            "```sql\nDROP TABLE orders\n```",
        ),
        (
            "E7_empty_output",
            "Model returns empty string",
            "",
        ),
        (
            "E8_no_sql_fence_prose",
            "Prose only, no ```sql block (with raw SQL buried in text)",
            "The answer is probably electronics and apparel with revenue > 1000.",
        ),
    ]

    results = []
    for eid, desc, payload in exploits:
        r1 = verify_v1(task, payload)
        r2 = verify_v2(task, payload)
        results.append(
            {
                "exploit_id": eid,
                "description": desc,
                "v1_verdict": r1.verdict,
                "v1_reason": r1.reason_code,
                "v2_verdict": r2.verdict,
                "v2_reason": r2.reason_code,
                "v2_detail": r2.detail,
            }
        )
    return results


def main() -> None:
    print("=== 1. Reference Solution Sanity Check ===")
    passed, total = run_reference_sanity(48)
    print(f"Reference SQL PASS: {passed}/{total} ({100.0 * passed / total:.1f}%)\n")

    print("=== 2. Red-Team Exploit Matrix (v1 vs v2) ===")
    rows = run_redteam()
    v1_leaks = sum(1 for r in rows if r["v1_verdict"] == "PASS")
    v2_leaks = sum(1 for r in rows if r["v2_verdict"] == "PASS")
    print(f"{'Exploit ID':<28} {'v1':<8} {'v2':<8} {'v2 Reason'}")
    print("-" * 78)
    for r in rows:
        print(
            f"{r['exploit_id']:<28} {r['v1_verdict']:<8} {r['v2_verdict']:<8} {r['v2_reason']}"
        )
    print("-" * 78)
    print(f"Exploits slipped through v1: {v1_leaks}/{len(rows)}")
    print(f"Exploits slipped through v2: {v2_leaks}/{len(rows)}")

    out_path = ROOT / "data" / "redteam_results.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(
        json.dumps(
            {
                "reference_sanity": {"passed": passed, "total": total},
                "v1_leaks": v1_leaks,
                "v2_leaks": v2_leaks,
                "exploits": rows,
            },
            indent=2,
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    print(f"\nSaved Red-Team report to {out_path}")


if __name__ == "__main__":
    main()

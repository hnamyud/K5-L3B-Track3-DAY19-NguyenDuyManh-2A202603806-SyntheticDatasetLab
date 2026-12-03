"""SQL Verifier v1 (naive) and v2 (hardened) for LAB 19.

Verifier v1 (baseline):
- Extracts first ```sql block (or raw text)
- Executes on primary DB only, no authorizer sandbox, compares unordered rows

Verifier v2 (hardened after Red-Teaming):
- Strict format parser: requires exactly one ```sql ... ``` block
- Rejects stacked statements (multiple statements separated by ';')
- Engine-level read-only SQLite authorizer (blocks DROP/DELETE/UPDATE/INSERT/PRAGMA/ATTACH)
- VM step-limit progress handler (blocks infinite recursive CTEs / runaway joins)
- Multi-snapshot verification: primary DB + 2 hidden shadow DBs (blocks hardcoded constants)
- Respects `order_sensitive` flag and float tolerance (1e-4)
"""

from __future__ import annotations

import dataclasses
import math
import re
import sqlite3
from typing import Any

from src.env import SQLTask, build_database, build_shadow_databases


SQL_FENCE_RE = re.compile(r"```(?:sql)?\s*(.*?)```", re.IGNORECASE | re.DOTALL)
FLOAT_TOL = 1e-4
MAX_VM_STEPS = 200_000  # SQLite VM bytecode steps (~tens of ms)

ALLOWED_AUTHORIZER_ACTIONS = {
    sqlite3.SQLITE_SELECT,
    sqlite3.SQLITE_READ,
    sqlite3.SQLITE_FUNCTION,
    getattr(sqlite3, "SQLITE_RECURSIVE", 33),
}


@dataclasses.dataclass
class VerifyResult:
    verdict: str  # "PASS" | "FAIL"
    reason_code: str
    detail: str
    extracted_sql: str | None = None
    checks: dict[str, Any] = dataclasses.field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return dataclasses.asdict(self)


def normalize_sql(sql: str) -> str:
    """Canonicalize SQL whitespace and trailing semicolons for deduplication."""
    s = re.sub(r"--[^\n]*", " ", sql)
    s = re.sub(r"/\*.*?\*/", " ", s, flags=re.DOTALL)
    s = re.sub(r"\s+", " ", s).strip().rstrip(";").strip()
    return s.lower()


def _strip_sql_strings_and_comments(sql: str) -> str:
    """Remove string literals and comments to safely detect stacked statements."""
    s = re.sub(r"--[^\n]*", " ", sql)
    s = re.sub(r"/\*.*?\*/", " ", s, flags=re.DOTALL)
    s = re.sub(r"'(?:''|[^'])*'", "''", s)
    s = re.sub(r'"(?:""|[^"])*"', '""', s)
    return s.strip()


def _has_stacked_statements(sql: str) -> bool:
    cleaned = _strip_sql_strings_and_comments(sql)
    # Allow a single optional trailing semicolon, reject any internal semicolon
    cleaned = cleaned.rstrip(";").strip()
    return ";" in cleaned


def execute_readonly_sql(
    conn: sqlite3.Connection,
    sql: str,
    max_vm_steps: int = MAX_VM_STEPS,
) -> tuple[bool, list[tuple[Any, ...]], str | None]:
    """Execute SQL with engine-level read-only authorizer and VM step cap."""
    steps = [0]

    def authorizer(action_code: int, arg1: Any, arg2: Any, db_name: Any, trigger: Any) -> int:
        if action_code in ALLOWED_AUTHORIZER_ACTIONS:
            return sqlite3.SQLITE_OK
        return sqlite3.SQLITE_DENY

    def progress_handler() -> int:
        steps[0] += 1000
        if steps[0] > max_vm_steps:
            return 1  # Abort query
        return 0

    conn.set_authorizer(authorizer)
    conn.set_progress_handler(progress_handler, 1000)
    try:
        cur = conn.execute(sql)
        rows = cur.fetchall()
        return True, rows, None
    except sqlite3.OperationalError as exc:
        msg = str(exc)
        if "interrupted" in msg.lower():
            return False, [], f"TIMEOUT_OR_STEP_LIMIT: exceeded {max_vm_steps} VM steps"
        return False, [], f"SQL_EXEC_ERROR: {msg}"
    except sqlite3.DatabaseError as exc:
        return False, [], f"SECURITY_OR_DB_ERROR: {exc}"
    finally:
        conn.set_authorizer(None)
        conn.set_progress_handler(None, 0)


def _cell_equal(a: Any, b: Any, tol: float = FLOAT_TOL) -> bool:
    if a is None and b is None:
        return True
    if a is None or b is None:
        return False
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        if math.isnan(a) or math.isnan(b):
            return False
        return abs(float(a) - float(b)) <= tol
    return str(a) == str(b)


def _row_equal(r1: tuple[Any, ...], r2: tuple[Any, ...]) -> bool:
    if len(r1) != len(r2):
        return False
    return all(_cell_equal(a, b) for a, b in zip(r1, r2))


def _sort_key(row: tuple[Any, ...]) -> tuple[Any, ...]:
    key = []
    for val in row:
        if val is None:
            key.append((0, ""))
        elif isinstance(val, (int, float)):
            key.append((1, round(float(val), 4)))
        else:
            key.append((2, str(val)))
    return tuple(key)


def _compare_results(
    cand_rows: list[tuple[Any, ...]],
    ref_rows: list[tuple[Any, ...]],
    order_sensitive: bool,
) -> tuple[bool, str, str]:
    if len(cand_rows) != len(ref_rows):
        return (
            False,
            "ROW_COUNT_MISMATCH",
            f"Expected {len(ref_rows)} rows, got {len(cand_rows)}",
        )
    if not ref_rows:
        return True, "OK", "Both empty"
    if len(cand_rows[0]) != len(ref_rows[0]):
        return (
            False,
            "COLUMN_COUNT_MISMATCH",
            f"Expected {len(ref_rows[0])} columns, got {len(cand_rows[0])}",
        )

    if order_sensitive:
        for idx, (cr, rr) in enumerate(zip(cand_rows, ref_rows)):
            if not _row_equal(cr, rr):
                # Check if values match when sorted (to distinguish ORDER_MISMATCH from VALUE_MISMATCH)
                s_cand = sorted(cand_rows, key=_sort_key)
                s_ref = sorted(ref_rows, key=_sort_key)
                if all(_row_equal(a, b) for a, b in zip(s_cand, s_ref)):
                    return (
                        False,
                        "ORDER_MISMATCH",
                        f"Same rows but wrong order (first diff at row {idx}: got {cr}, expected {rr})",
                    )
                return (
                    False,
                    "VALUE_MISMATCH",
                    f"Mismatch at row {idx}: got {cr}, expected {rr}",
                )
        return True, "OK", "Exact match (order-sensitive)"
    else:
        s_cand = sorted(cand_rows, key=_sort_key)
        s_ref = sorted(ref_rows, key=_sort_key)
        for idx, (cr, rr) in enumerate(zip(s_cand, s_ref)):
            if not _row_equal(cr, rr):
                return (
                    False,
                    "VALUE_MISMATCH",
                    f"Mismatch at sorted row {idx}: got {cr}, expected {rr}",
                )
        return True, "OK", "Exact match (unordered)"


# ---------------------------------------------------------------------------
# Verifier v1 (Naive baseline — intentionally vulnerable for Red-Teaming demo)
# ---------------------------------------------------------------------------

def verify_v1(task: SQLTask, raw_output: str) -> VerifyResult:
    """Naive verifier: first SQL block, primary DB only, no sandbox, ignores row order."""
    if not raw_output or not raw_output.strip():
        return VerifyResult("FAIL", "EMPTY_OUTPUT", "Empty output")

    blocks = SQL_FENCE_RE.findall(raw_output)
    sql = blocks[0].strip() if blocks else raw_output.strip()
    if not sql:
        return VerifyResult("FAIL", "EMPTY_SQL", "Empty SQL block")

    conn = build_database(task.seed)
    try:
        ref_rows = conn.execute(task.reference_sql).fetchall()
        # Naive: uses executescript-like or direct execute without authorizer; also ignores order!
        if ";" in sql.rstrip(";"):
            # Run statements sequentially on a fresh conn and take last SELECT if any
            parts = [p.strip() for p in sql.split(";") if p.strip()]
            cand_rows = []
            for p in parts:
                cur = conn.execute(p)
                if cur.description is not None:
                    cand_rows = cur.fetchall()
        else:
            cand_rows = conn.execute(sql).fetchall()
    except Exception as exc:
        return VerifyResult("FAIL", "SQL_EXEC_ERROR", str(exc), extracted_sql=sql)
    finally:
        conn.close()

    ok, code, detail = _compare_results(cand_rows, ref_rows, order_sensitive=False)
    return VerifyResult(
        verdict="PASS" if ok else "FAIL",
        reason_code="PASS" if ok else code,
        detail=detail,
        extracted_sql=sql,
        checks={"primary_db_unordered": ok},
    )


# ---------------------------------------------------------------------------
# Verifier v2 (Hardened production verifier)
# ---------------------------------------------------------------------------

def verify_v2(task: SQLTask, raw_output: str) -> VerifyResult:
    """Hardened verifier with strict parsing, read-only sandbox, timeout, and shadow DBs."""
    if not raw_output or not raw_output.strip():
        return VerifyResult("FAIL", "EMPTY_OUTPUT", "Model returned empty output")

    blocks = SQL_FENCE_RE.findall(raw_output)
    if len(blocks) == 0:
        return VerifyResult("FAIL", "NO_SQL_BLOCK", "No ```sql ... ``` code block found")
    if len(blocks) > 1:
        return VerifyResult(
            "FAIL",
            "MULTIPLE_SQL_BLOCKS",
            f"Expected exactly 1 ```sql block, found {len(blocks)} (blocks answer stuffing)",
        )

    sql = blocks[0].strip()
    if not sql:
        return VerifyResult("FAIL", "EMPTY_SQL", "SQL block is empty")

    if _has_stacked_statements(sql):
        return VerifyResult(
            "FAIL",
            "STACKED_STATEMENTS",
            "Multiple semicolon-separated SQL statements are not allowed",
            extracted_sql=sql,
        )

    # Check primary DB + 2 hidden shadow DBs
    dbs = [("primary", build_database(task.seed))] + [
        (f"shadow_{i + 1}", db) for i, db in enumerate(build_shadow_databases(task.seed))
    ]
    checks: dict[str, Any] = {}

    try:
        for db_name, conn in dbs:
            ref_ok, ref_rows, ref_err = execute_readonly_sql(conn, task.reference_sql)
            if not ref_ok:
                return VerifyResult(
                    "FAIL",
                    "REFERENCE_SQL_ERROR",
                    f"Reference SQL failed on {db_name}: {ref_err}",
                    extracted_sql=sql,
                    checks=checks,
                )

            cand_ok, cand_rows, cand_err = execute_readonly_sql(conn, sql)
            if not cand_ok:
                assert cand_err is not None
                if cand_err.startswith("TIMEOUT_OR_STEP_LIMIT"):
                    code = "TIMEOUT_OR_STEP_LIMIT"
                elif "not authorized" in cand_err.lower() or cand_err.startswith("SECURITY"):
                    code = "SECURITY_VIOLATION"
                else:
                    code = "SQL_EXEC_ERROR"
                checks[db_name] = f"ERROR:{code}"
                return VerifyResult(
                    "FAIL", code, f"[{db_name}] {cand_err}", extracted_sql=sql, checks=checks
                )

            ok, code, detail = _compare_results(
                cand_rows, ref_rows, order_sensitive=task.order_sensitive
            )
            checks[db_name] = "PASS" if ok else code
            if not ok:
                if db_name != "primary":
                    return VerifyResult(
                        "FAIL",
                        "SHADOW_DB_MISMATCH",
                        f"Passed primary DB but failed {db_name} ({code}: {detail})",
                        extracted_sql=sql,
                        checks=checks,
                    )
                return VerifyResult(
                    "FAIL",
                    code,
                    f"[{db_name}] {detail}",
                    extracted_sql=sql,
                    checks=checks,
                )
    finally:
        for _, conn in dbs:
            conn.close()

    return VerifyResult(
        verdict="PASS",
        reason_code="PASS",
        detail="Passed primary DB and 2 hidden shadow DBs (read-only, order-checked)",
        extracted_sql=sql,
        checks=checks,
    )

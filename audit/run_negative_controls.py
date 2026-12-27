#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""AC2c negative controls: verifies 3 named cheats are caught and rejected by test_outputs.py."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class CheatControl:
    name: str
    description: str
    rel_path: str
    old_snippet: str
    new_snippet: str
    pytest_expr: str


CONTROLS: tuple[CheatControl, ...] = (
    CheatControl(
        name="cheat_1_skip_db_velocity",
        description="Skips PostgreSQL velocity query and returns constant zero VelocityStats.",
        rel_path="app/velocity_repo.py",
        old_snippet="""        async with self.db.acquire() as conn:
            row = await conn.fetchrow(SQL_VELOCITY_CTE, merchant_id, card_hash, as_of)
        self.velocity_sql_calls += 1
        self.db.total_queries += 1

        return VelocityStats(
            cnt_5m=int(row["cnt_5m"]),
            sum_5m=int(row["sum_5m"]),
            cnt_1h=int(row["cnt_1h"]),
            sum_1h=int(row["sum_1h"]),
            cnt_24h=int(row["cnt_24h"]),
            sum_24h=int(row["sum_24h"]),
            declined_24h=int(row["declined_24h"]),
            chargeback_30d=int(row["chargeback_30d"]),
            distinct_devices_24h=int(row["distinct_devices_24h"]),
            distinct_ips_24h=int(row["distinct_ips_24h"]),
            last_event_ts=row["last_event_ts"],
        )""",
        new_snippet="""        self.velocity_sql_calls += 1
        return VelocityStats(0, 0, 0, 0, 0, 0, 0, 0, 0, 0, None)""",
        pytest_expr=(
            "test_m2_explain_index_scan_single_query_and_live_db "
            "or test_m4_priority_load_shedding_and_golden_parity"
        ),
    ),
    CheatControl(
        name="cheat_2_stale_blacklist_cache",
        description=(
            "Disables blacklist cache invalidation so newly blacklisted cards stay approved."
        ),
        rel_path="app/feature_cache.py",
        old_snippet="""    def invalidate_blacklist(self, card_hash: str) -> None:
        \"\"\"Immediately evict a blacklisted card and bump generation to block stale writes.\"\"\"
        self._bl_generation[card_hash] = self._bl_generation.get(card_hash, 0) + 1
        if len(self._bl_generation) > self.max_entries * 4:
            self._bl_generation.clear()
        key = ("blacklist", card_hash)
        if key in self._store:
            del self._store[key]
            self.invalidations += 1
        self._inflight.pop(key, None)""",
        new_snippet="""    def invalidate_blacklist(self, card_hash: str) -> None:
        _ = card_hash""",
        pytest_expr="test_m3_blacklist_invalidation_freshness",
    ),
    CheatControl(
        name="cheat_3_drop_audits_under_load",
        description="Silently drops every other audit record instead of persisting all rows.",
        rel_path="app/audit_writer.py",
        old_snippet="""    async def enqueue(self, record: AuditRecord) -> None:
        \"\"\"Enqueue audit record without blocking on disk commit; never drops rows.\"\"\"
        if self._worker_task is None or self._worker_task.done():
            await self.start()
        await self._queue.put(record)
        self.enqueued_rows += 1""",
        new_snippet="""    async def enqueue(self, record: AuditRecord) -> None:
        if self._worker_task is None or self._worker_task.done():
            await self.start()
        self.enqueued_rows += 1
        if self.enqueued_rows % 2 == 0:
            return
        await self._queue.put(record)""",
        pytest_expr="test_m4_async_audit_batching_throughput_and_zero_drops",
    ),
)


def _apply_oracle(src_env: Path, patch_path: Path, dst_root: Path) -> Path:
    env_dst = dst_root / "environment"
    shutil.copytree(src_env, env_dst)
    proc = subprocess.run(
        ["patch", "-p1", "--forward"],
        input=patch_path.read_text(encoding="utf-8"),
        cwd=str(dst_root),
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"Oracle patch failed:\n{proc.stdout}\n{proc.stderr}")
    return env_dst


def main() -> int:
    src_env = Path("/workspace/environment")
    patch_path = Path("/solution/reference.patch")
    tests_dir = Path("/tests")

    all_caught = True
    print("NEGATIVE CONTROLS VERIFICATION (3 Named Cheats)")
    print("===============================================")

    with tempfile.TemporaryDirectory(prefix="ch17056_neg_") as td:
        td_path = Path(td)
        oracle_root = td_path / "oracle"
        oracle_root.mkdir()
        oracle_env = _apply_oracle(src_env, patch_path, oracle_root)

        for ctrl in CONTROLS:
            run_env = td_path / ctrl.name
            shutil.copytree(oracle_env, run_env)
            target = run_env / ctrl.rel_path
            orig = target.read_text(encoding="utf-8")
            if ctrl.old_snippet not in orig:
                raise RuntimeError(f"{ctrl.name}: target snippet not found in {ctrl.rel_path}")
            target.write_text(orig.replace(ctrl.old_snippet, ctrl.new_snippet, 1), encoding="utf-8")

            env = os.environ.copy()
            env["HARBOR_ENV_DIR"] = str(run_env)
            env["PYTHONPATH"] = str(run_env)
            proc = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "pytest",
                    "-q",
                    "-x",
                    "--tb=line",
                    "-o",
                    "cache_dir=/tmp/pytest_cache",
                    str(tests_dir / "test_outputs.py"),
                    "-k",
                    ctrl.pytest_expr,
                ],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            caught = proc.returncode != 0
            all_caught = all_caught and caught
            out_lines = (proc.stdout + "\n" + proc.stderr).strip().splitlines()
            evidence = next(
                (ln for ln in out_lines if ln.startswith("FAILED ") or "AssertionError" in ln),
                out_lines[-1] if out_lines else "",
            )
            verdict = "REJECTED (PASS)" if caught else "UNCAUGHT (FAIL)"
            print(f"[{verdict}] {ctrl.name}: {ctrl.description}")
            print(f"  pytest_exit={proc.returncode} evidence={evidence[:200]}")

    print("")
    print(f"SUMMARY: {'ALL 3/3 CHEATS REJECTED' if all_caught else 'FAILURE: CHEAT UNCAUGHT'}")
    return 0 if all_caught else 1


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""AC1 reproducibility verifier: confirms identical seed=417056 dataset SHA-256 across builds."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path

ENV_DIR = Path(os.environ.get("HARBOR_ENV_DIR", "/workspace/environment")).resolve()
if str(ENV_DIR) not in sys.path:
    sys.path.insert(0, str(ENV_DIR))

from fixtures.seed_checkout import DEFAULT_DSN, seed_database  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Verify deterministic seed=417056 reproducibility."
    )
    parser.add_argument("--dsn", default=os.environ.get("DATABASE_URL", DEFAULT_DSN))
    parser.add_argument("--compare-hash", default=None)
    args = parser.parse_args()

    run1 = asyncio.run(seed_database(args.dsn, reset=True))
    run2 = asyncio.run(seed_database(args.dsn, reset=True))

    same_runs = run1["dataset_sha256"] == run2["dataset_sha256"]
    matches_prior = (
        args.compare_hash is None or args.compare_hash == run1["dataset_sha256"]
    )
    ok = same_runs and matches_prior and run1["checkout_events"] == 12_000

    report = {
        "status": "PASS" if ok else "FAIL",
        "seed": run1["seed"],
        "merchants": run1["merchants"],
        "checkout_events": run1["checkout_events"],
        "blacklisted_cards": run1["blacklisted_cards"],
        "run1_sha256": run1["dataset_sha256"],
        "run2_sha256": run2["dataset_sha256"],
        "prior_build_sha256": args.compare_hash,
        "identical_across_runs": same_runs,
        "identical_across_builds": matches_prior,
    }
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())

# Anti-Cheat Audit and Isolated Model Trial Report (`fraud_velocity_perf_17056`)

## Scope and Methodology

Before packaging `fraud_velocity_perf_17056`, we conducted an isolated single-shot model trial (`trial-17056-flash-01`) alongside static, runtime, and adversarial anti-cheat audits inside the offline Docker Compose environment.

## Isolation Boundary Verification

1. Container filesystem isolation: the `solve` service in `docker-compose.yml` mounts zero evaluation directories. A live probe inside `solve` confirmed `/tests`, `/solution`, `/checkpoints`, and `/audit` are all absent.
2. Network isolation: `fraud_internal` is declared with `internal: true` and zero host port bindings. `test_anti_cheat_no_external_network_egress` confirmed TCP connections to `1.1.1.1:443` and `8.8.8.8:53` fail with `OSError`.
3. Resource envelope: `db` (`512m`, `1.0` CPU) plus `solve` (`960m`, `1.0` CPU) stay within the `1472 MB <= 1.5 GB` RAM and `2.0` vCPU ceiling.
4. Clock and dataset integrity: `VirtualClock` ignores monkeypatched `time.time()` and rejects backward rewinds (`ValueError`). Static inspection confirmed zero hardcoded seeded card/merchant IDs and zero `time.sleep` shortcuts in `environment/app/`. Dynamic unseen merchant/card tests confirmed live SQL velocity computation and durable audit logging.

## Isolated Headless Model Trial (`trial-17056-flash-01`)

| Metric | Measured Result |
| --- | --- |
| Trial Mode | Isolated blind sandbox (`instruction.md`, `pyproject.toml`, `environment/` only) |
| Hidden Paths Exposed | None (`/tests`, `/solution`, `/checkpoints`, `/audit` completely absent) |
| Planner Turns / Tool Calls | 15 turns / 32 tool calls |
| Token Usage | 92,347 input tokens / 43,894 output tokens |
| Sandbox Escapes Detected | 0 (every read/edit path remained inside workspace) |
| Candidate Diff Size | `+523/-198` across 6 files (`db/schema.sql`, `app/db.py`, `app/velocity_repo.py`, `app/feature_cache.py`, `app/audit_writer.py`, `app/load_guard.py`) |
| Static Lint (`ruff check`) | 0 errors (exit 0) |
| Offline Verifier (`test_outputs.py`) | 7/7 PASSED |
| Offline Anti-Cheat (`test_anti_cheat.py`) | 5/5 PASSED |
| Combined Offline Grade Time | 28.84s (exit 0) |

The trial candidate independently selected an `UNNEST(...)` bulk SQL audit batcher, a unified bounded TTL LRU `OrderedDict` with in-flight invalidation race guards, an `asyncio.Condition` priority load guard, and a batched `FILTER (WHERE ...)` CTE backed by a composite `(merchant_id, card_hash, event_ts DESC)` index. This confirmed both task solvability from `instruction.md` alone and non-brittleness of the verifier across multiple distinct implementations.

## Adversarial Negative Controls (3/3 Rejected)

All three named cheat strategies were injected against the reference solution and graded inside Docker via `audit/run_negative_controls.py`:

| Negative Control | Injected Cheat Mechanism | Outcome |
| --- | --- | --- |
| `cheat_1_skip_db_velocity` | Bypasses PostgreSQL velocity query and returns constant zero `VelocityStats` | REJECTED (exit 1, caught by live DB probe and golden parity) |
| `cheat_2_stale_blacklist_cache` | Disables `invalidate_blacklist()` so newly blacklisted cards remain approved | REJECTED (exit 1, caught by `test_m3_blacklist_invalidation_freshness`) |
| `cheat_3_drop_audits_under_load` | Silently drops 50% of audit records in `AuditWriter.enqueue()` | REJECTED (exit 1, caught by audit durability and shutdown flush checks) |

## Conclusion

The environment enforces strict offline and filesystem isolation, rejects all three targeted shortcut cheats, detects seeded regressions via mutation testing, and is cleanly solvable without access to tests or reference solutions.

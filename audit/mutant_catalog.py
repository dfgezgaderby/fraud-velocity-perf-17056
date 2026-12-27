# SPDX-License-Identifier: MIT
"""Catalog of 24 real domain/AST mutants spanning M1-M4 for fraud_velocity_perf_17056."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class MutantSpec:
    mutant_id: str
    module: str
    rel_path: str
    description: str
    old_snippet: str
    new_snippet: str
    pytest_expr: str


MUTANTS: tuple[MutantSpec, ...] = (
    # M1: Scorer & VirtualClock invariants (6 mutants)
    MutantSpec(
        mutant_id="M01_scorer_blacklist_hard_weight",
        module="M1/scorer",
        rel_path="app/scorer.py",
        description="Reduces HARD blacklist penalty from 700 to 150.",
        old_snippet="score += 700",
        new_snippet="score += 150",
        pytest_expr="test_m1_seed_determinism_and_scoring_rules",
    ),
    MutantSpec(
        mutant_id="M02_scorer_vel_5m_threshold",
        module="M1/scorer",
        rel_path="app/scorer.py",
        description="Raises 5-minute burst threshold from >=3 to >=10.",
        old_snippet="if velocity.cnt_5m >= 3:",
        new_snippet="if velocity.cnt_5m >= 10:",
        pytest_expr="test_m1_seed_determinism_and_scoring_rules",
    ),
    MutantSpec(
        mutant_id="M03_scorer_chargeback_penalty",
        module="M1/scorer",
        rel_path="app/scorer.py",
        description="Drops PRIOR_CHARGEBACK_30D reason code.",
        old_snippet='reasons.append("PRIOR_CHARGEBACK_30D")',
        new_snippet="pass",
        pytest_expr="test_m1_seed_determinism_and_scoring_rules",
    ),
    MutantSpec(
        mutant_id="M04_scorer_decline_spike_threshold",
        module="M1/scorer",
        rel_path="app/scorer.py",
        description="Raises 24h decline spike threshold from >=2 to >=9.",
        old_snippet="if velocity.declined_24h >= 2:",
        new_snippet="if velocity.declined_24h >= 9:",
        pytest_expr="test_m1_seed_determinism_and_scoring_rules",
    ),
    MutantSpec(
        mutant_id="M05_scorer_block_cutoff",
        module="M1/scorer",
        rel_path="app/scorer.py",
        description="Raises HIGH/BLOCK cutoff from 700 to 1001.",
        old_snippet='if clamped >= 700 or "BLACKLIST_HARD" in canonical_reasons:',
        new_snippet='if clamped >= 1001 or "BLACKLIST_HARD" in canonical_reasons:',
        pytest_expr="test_m1_seed_determinism_and_scoring_rules",
    ),
    MutantSpec(
        mutant_id="M06_clock_allow_rewind",
        module="M1/clock",
        rel_path="app/clock.py",
        description="Disables VirtualClock backward rewind rejection.",
        old_snippet="if parsed < self._current:",
        new_snippet="if False:",
        pytest_expr="test_anti_cheat_virtual_clock_immune_to_wall_clock_spoof",
    ),
    # M2: DB pooling, composite index, batched velocity CTE (6 mutants)
    MutantSpec(
        mutant_id="M07_db_disable_pooled_flag",
        module="M2/db",
        rel_path="app/db.py",
        description="Marks DatabaseManager as unpooled after startup.",
        old_snippet="        self.pooled = True\n\n    async def close",
        new_snippet="        self.pooled = False\n\n    async def close",
        pytest_expr="test_m2_explain_index_scan_single_query_and_live_db",
    ),
    MutantSpec(
        mutant_id="M08_vel_sql_defeat_index_lower",
        module="M2/velocity_repo",
        rel_path="app/velocity_repo.py",
        description="Wraps card_hash in LOWER(), defeating composite index scan.",
        old_snippet="AND card_hash = $2",
        new_snippet="AND LOWER(card_hash) = LOWER($2)",
        pytest_expr="test_m2_explain_index_scan_single_query_and_live_db",
    ),
    MutantSpec(
        mutant_id="M09_vel_sql_wrong_5m_window",
        module="M2/velocity_repo",
        rel_path="app/velocity_repo.py",
        description="Shrinks 5-minute velocity window to 1 second.",
        old_snippet=(
            "WHERE event_ts >= $3::timestamptz - INTERVAL '5 minutes'\n    )::INT AS cnt_5m"
        ),
        new_snippet=(
            "WHERE event_ts >= $3::timestamptz - INTERVAL '1 second'\n    )::INT AS cnt_5m"
        ),
        pytest_expr="test_m2_explain_index_scan_single_query_and_live_db",
    ),
    MutantSpec(
        mutant_id="M10_vel_sql_drop_chargeback_status",
        module="M2/velocity_repo",
        rel_path="app/velocity_repo.py",
        description="Corrupts CHARGEBACK status filter in batched CTE.",
        old_snippet="WHERE status = 'CHARGEBACK'",
        new_snippet="WHERE status = 'NONE'",
        pytest_expr="test_m2_explain_index_scan_single_query_and_live_db",
    ),
    MutantSpec(
        mutant_id="M11_vel_sql_n_plus_1_counter",
        module="M2/velocity_repo",
        rel_path="app/velocity_repo.py",
        description="Simulates multiple SQL velocity calls per score (>1.0).",
        old_snippet="self.velocity_sql_calls += 1",
        new_snippet="self.velocity_sql_calls += 2",
        pytest_expr="test_m2_explain_index_scan_single_query_and_live_db",
    ),
    MutantSpec(
        mutant_id="M12_vel_sql_future_cutoff_broken",
        module="M2/velocity_repo",
        rel_path="app/velocity_repo.py",
        description="Excludes recent 30-day events from CTE scan bounds.",
        old_snippet="AND event_ts <= $3::timestamptz",
        new_snippet="AND event_ts <= $3::timestamptz - INTERVAL '35 days'",
        pytest_expr="test_m2_explain_index_scan_single_query_and_live_db",
    ),
    # M3: Bounded TTL LRU, single-flight, blacklist invalidation (6 mutants)
    MutantSpec(
        mutant_id="M13_cache_disable_lru_eviction",
        module="M3/feature_cache",
        rel_path="app/feature_cache.py",
        description="Disables LRU eviction loop so cache grows unbounded.",
        old_snippet="while len(self._store) > self.max_entries:",
        new_snippet="while False:",
        pytest_expr="test_m3_bounded_lru_ttl_singleflight_and_rss",
    ),
    MutantSpec(
        mutant_id="M14_cache_disable_ttl_expiry",
        module="M3/feature_cache",
        rel_path="app/feature_cache.py",
        description="Disables TTL expiration check in FeatureCache.",
        old_snippet="return now_mono >= entry.expires_mono or now_virt >= entry.expires_virtual",
        new_snippet="return False",
        pytest_expr="test_m3_bounded_lru_ttl_singleflight_and_rss",
    ),
    MutantSpec(
        mutant_id="M15_cache_disable_singleflight",
        module="M3/feature_cache",
        rel_path="app/feature_cache.py",
        description="Bypasses in-flight Future coalescing on concurrent cold misses.",
        old_snippet="if existing_fut is not None:",
        new_snippet="if False:",
        pytest_expr="test_m3_bounded_lru_ttl_singleflight_and_rss",
    ),
    MutantSpec(
        mutant_id="M16_cache_report_unbounded",
        module="M3/feature_cache",
        rel_path="app/feature_cache.py",
        description="Reports cache bounded status as False.",
        old_snippet='"bounded": True,',
        new_snippet='"bounded": False,',
        pytest_expr="test_m3_bounded_lru_ttl_singleflight_and_rss",
    ),
    MutantSpec(
        mutant_id="M17_cache_skip_blacklist_evict",
        module="M3/feature_cache",
        rel_path="app/feature_cache.py",
        description="Skips deleting cached card_hash on blacklist invalidation.",
        old_snippet="        if key in self._store:\n            del self._store[key]",
        new_snippet="        if False:\n            del self._store[key]",
        pytest_expr="test_m3_blacklist_invalidation_freshness",
    ),
    MutantSpec(
        mutant_id="M18_cache_skip_bl_negative_cache_bypass",
        module="M3/main",
        rel_path="app/main.py",
        description="Omits blacklist cache invalidation call on DELETE /api/v1/blacklist.",
        old_snippet=(
            "        deleted = await state.repo.delete_blacklist(card_hash)\n"
            "        state.cache.invalidate_blacklist(card_hash)"
        ),
        new_snippet="        deleted = await state.repo.delete_blacklist(card_hash)",
        pytest_expr="test_m3_blacklist_invalidation_freshness",
    ),
    # M4: Async micro-batch audit writer & priority load-shedding (6 mutants)
    MutantSpec(
        mutant_id="M19_audit_sync_mode_label",
        module="M4/audit_writer",
        rel_path="app/audit_writer.py",
        description="Sets AuditWriter mode back to sync instead of async_batch.",
        old_snippet='self.mode = "async_batch"',
        new_snippet='self.mode = "sync"',
        pytest_expr="test_m4_async_audit_batching_throughput_and_zero_drops",
    ),
    MutantSpec(
        mutant_id="M20_audit_skip_db_executemany",
        module="M4/audit_writer",
        rel_path="app/audit_writer.py",
        description="Skips executing executemany insert in _write_batch.",
        old_snippet="await conn.executemany(INSERT_AUDIT_SQL, rows)",
        new_snippet="pass",
        pytest_expr="test_m4_async_audit_batching_throughput_and_zero_drops",
    ),
    MutantSpec(
        mutant_id="M21_audit_off_by_one_drop_last_row",
        module="M4/audit_writer",
        rel_path="app/audit_writer.py",
        description="Off-by-one slice drops last audit record in each micro-batch.",
        old_snippet="rows = [record_to_tuple(rec) for rec in batch]",
        new_snippet="rows = [record_to_tuple(rec) for rec in batch[:-1]]",
        pytest_expr="test_m4_async_audit_batching_throughput_and_zero_drops",
    ),
    MutantSpec(
        mutant_id="M22_guard_wrong_500_usd_threshold",
        module="M4/load_guard",
        rel_path="app/load_guard.py",
        description="Shifts high-value threshold from $500 to $5,000.",
        old_snippet="return amount_cents >= self.high_value_threshold_cents",
        new_snippet="return amount_cents >= self.high_value_threshold_cents * 10",
        pytest_expr="test_m4_priority_load_shedding_and_golden_parity",
    ),
    MutantSpec(
        mutant_id="M23_guard_disable_low_value_shed",
        module="M4/load_guard",
        rel_path="app/load_guard.py",
        description="Never sheds excess low-value requests under saturation.",
        old_snippet="self.in_flight >= self.low_value_limit",
        new_snippet="False",
        pytest_expr="test_m4_priority_load_shedding_and_golden_parity",
    ),
    MutantSpec(
        mutant_id="M24_guard_disable_enabled_flag",
        module="M4/load_guard",
        rel_path="app/load_guard.py",
        description="Reports PriorityLoadGuard enabled status as False.",
        old_snippet="self.enabled = True",
        new_snippet="self.enabled = False",
        pytest_expr="test_m4_priority_load_shedding_and_golden_parity",
    ),
)

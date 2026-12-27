# Checkpoint M1: Slow Baseline & Seed=417056

Validates deterministic `seed=417056` generation (60 merchants, 12,000 checkout events, 250 blacklisted cards), exact integer scoring rules, and confirms the baseline exhibits the unoptimized N+1 boundary (unpooled DB + 6 SQL scans per score + unbounded cache).

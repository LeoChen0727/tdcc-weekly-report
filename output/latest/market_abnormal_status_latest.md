# Market Abnormal Status Latest

- target_date: `20261211`
- fetch_date: `20261214`
- fetched_at: `2026-12-14 05:38:36 Asia/Taipei`
- access_mode: `historical_unavailable`
- raw_bundle_manifest: `data/market_abnormal_status/bundles/20261211/manifest.json`
- raw_bundle_manifest_sha256: `1d67933032cd77f0a41c3c395ec9c59f75a171439bbae72a184a0107d574b515`
- intended_source: TWSE / TPEx official OpenAPI (not available for this target date)
- usage: execution-risk flag for daily candidate, short-term research, and backtest segmentation.
- limitation: legacy history rows with blank target_date predate exact-target bundle lineage and must not be used as point-in-time evidence.

## Availability

- status: `historical_unavailable`
- reason: `exact_target_raw_bundle_unavailable`
- interpretation: advisory execution-risk status was not checked; no stock may be inferred normal from this empty snapshot.


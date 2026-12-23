# Monthly Revenue History Data Layer

- generated_at: `2026-12-23 19:29:42 Asia/Taipei`
- history_id: `monthly_revenue_history`
- history_version: `official_mops_monthly_revenue_v1`
- source_kind: `official_mops_current_monthly_revenue_openapi;official_mops_static_monthly_revenue_html_conservative_available_date_v1`
- source_fetch_mode: `official_current_sources`
- latest_build_rows: `1990`
- total_history_rows: `60896`
- unique_stocks: `1997`
- revenue_period_min: `202405`
- revenue_period_max: `202611`
- allowed_use: save full-market official monthly revenue rows and join research rows where `source_table_date <= signal_date`.
- forbidden_use: do not label older historical signals with the latest saved revenue period; formal model gates require sufficient coverage audit and promotion.
- current_limitation: the current official OpenAPI returns the latest available revenue period only; older periods require validated historical backfill or accumulation over future runs.
- historical_backfill_policy: static MOPS monthly revenue HTML backfill uses a conservative next-month-17 source date so historical research joins do not look ahead.
- official_source_fallback_policy: if any official OpenAPI source is empty or unavailable, reuse validated cached history for at most `25` days from its latest `source_table_date`; stale cache fails closed.

## Source Fetch Status

| market | source_market_name | raw_rows | standardized_rows | status |
| --- | --- | --- | --- | --- |
| listed | TWSE | 1090 | 1090 | ok |
| otc | TPEX | 900 | 900 | ok |

## Period Coverage

| revenue_period | rows | unique_stocks | source_table_date |
| --- | --- | --- | --- |
| 202405 | 1929 | 1929 | 20240617 |
| 202406 | 1931 | 1931 | 20240717 |
| 202407 | 1933 | 1933 | 20240817 |
| 202408 | 1940 | 1940 | 20240917 |
| 202409 | 1943 | 1943 | 20241017 |
| 202410 | 1951 | 1951 | 20241117 |
| 202411 | 1957 | 1957 | 20241217 |
| 202412 | 1960 | 1960 | 20250117 |
| 202501 | 1962 | 1962 | 20250217 |
| 202502 | 1962 | 1962 | 20250317 |
| 202503 | 1964 | 1964 | 20250417 |
| 202504 | 1966 | 1966 | 20250517 |
| 202505 | 1969 | 1969 | 20250617 |
| 202506 | 1970 | 1970 | 20250717 |
| 202507 | 1970 | 1970 | 20250817 |
| 202508 | 1971 | 1971 | 20250917 |
| 202509 | 1971 | 1971 | 20251017 |
| 202510 | 1971 | 1971 | 20251117 |
| 202511 | 1972 | 1972 | 20251217 |
| 202512 | 1972 | 1972 | 20260117 |
| 202601 | 1972 | 1972 | 20260217 |
| 202602 | 1972 | 1972 | 20260317 |
| 202603 | 1972 | 1972 | 20260417 |
| 202604 | 1972 | 1972 | 20260517 |
| 202605 | 1973 | 1973 | 20260617 |
| 202606 | 1974 | 1973 | 20260717 |
| 202607 | 1975 | 1975 | 20260817 |
| 202608 | 1978 | 1978 | 20260917 |
| 202609 | 1981 | 1981 | 20261017 |
| 202610 | 1973 | 1973 | 20261112 |
| 202611 | 1990 | 1990 | 20261217 |

## Market Coverage

| revenue_period | market | rows | unique_stocks |
| --- | --- | --- | --- |
| 202405 | listed | 1053 | 1053 |
| 202405 | otc | 876 | 876 |
| 202406 | listed | 1054 | 1054 |
| 202406 | otc | 877 | 877 |
| 202407 | listed | 1056 | 1056 |
| 202407 | otc | 877 | 877 |
| 202408 | listed | 1060 | 1060 |
| 202408 | otc | 880 | 880 |
| 202409 | listed | 1062 | 1062 |
| 202409 | otc | 881 | 881 |
| 202410 | listed | 1067 | 1067 |
| 202410 | otc | 884 | 884 |
| 202411 | listed | 1073 | 1073 |
| 202411 | otc | 884 | 884 |
| 202412 | listed | 1073 | 1073 |
| 202412 | otc | 887 | 887 |
| 202501 | listed | 1074 | 1074 |
| 202501 | otc | 888 | 888 |
| 202502 | listed | 1074 | 1074 |
| 202502 | otc | 888 | 888 |
| 202503 | listed | 1075 | 1075 |
| 202503 | otc | 889 | 889 |
| 202504 | listed | 1077 | 1077 |
| 202504 | otc | 889 | 889 |
| 202505 | listed | 1078 | 1078 |
| 202505 | otc | 891 | 891 |
| 202506 | listed | 1079 | 1079 |
| 202506 | otc | 891 | 891 |
| 202507 | listed | 1079 | 1079 |
| 202507 | otc | 891 | 891 |
| 202508 | listed | 1080 | 1080 |
| 202508 | otc | 891 | 891 |
| 202509 | listed | 1080 | 1080 |
| 202509 | otc | 891 | 891 |
| 202510 | listed | 1080 | 1080 |
| 202510 | otc | 891 | 891 |
| 202511 | listed | 1081 | 1081 |
| 202511 | otc | 891 | 891 |
| 202512 | listed | 1081 | 1081 |
| 202512 | otc | 891 | 891 |
| 202601 | listed | 1081 | 1081 |
| 202601 | otc | 891 | 891 |
| 202602 | listed | 1081 | 1081 |
| 202602 | otc | 891 | 891 |
| 202603 | listed | 1081 | 1081 |
| 202603 | otc | 891 | 891 |
| 202604 | listed | 1081 | 1081 |
| 202604 | otc | 891 | 891 |
| 202605 | listed | 1082 | 1082 |
| 202605 | otc | 891 | 891 |
| 202606 | listed | 1082 | 1082 |
| 202606 | otc | 892 | 892 |
| 202607 | listed | 1085 | 1085 |
| 202607 | otc | 890 | 890 |
| 202608 | listed | 1086 | 1086 |
| 202608 | otc | 892 | 892 |
| 202609 | listed | 1088 | 1088 |
| 202609 | otc | 893 | 893 |
| 202610 | listed | 1076 | 1076 |
| 202610 | otc | 897 | 897 |
| 202611 | listed | 1090 | 1090 |
| 202611 | otc | 900 | 900 |

## Numerical Anomaly Labels

| revenue_numerical_anomaly_reason | rows |
| --- | --- |
| latest_revenue_yoy_abs_ge_300pct | 893 |
| latest_revenue_yoy_abs_ge_300pct;cumulative_revenue_yoy_abs_ge_500pct | 437 |
| cumulative_revenue_yoy_abs_ge_500pct | 175 |
| monthly_revenue_negative | 72 |
| latest_revenue_yoy_abs_ge_300pct;monthly_revenue_negative | 15 |
| cumulative_revenue_yoy_abs_ge_500pct;monthly_revenue_negative | 5 |
| latest_revenue_yoy_abs_ge_300pct;cumulative_revenue_yoy_abs_ge_500pct;monthly_revenue_negative | 5 |

## Current Sample

| market | stock_id | stock_name | revenue_period | source_table_date | latest_revenue_yoy_pct | cumulative_revenue_yoy_pct | revenue_strong_flag | allowed_for_formal_historical_model_use |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| listed | 1101 | 台泥 | 202611 | 20261217 | 6.352391 | 5.070789 | False | False |
| listed | 1102 | 亞泥 | 202611 | 20261217 | 10.539884 | -3.880604 | False | False |
| listed | 1103 | 嘉泥 | 202611 | 20261217 | -9.75223 | -7.438962 | False | False |
| listed | 1104 | 環泥 | 202611 | 20261217 | -4.700429 | -7.531915 | False | False |
| listed | 1108 | 幸福 | 202611 | 20261217 | 0.5059 | -15.510315 | False | False |
| listed | 1109 | 信大 | 202611 | 20261217 | -16.004419 | -18.731517 | False | False |
| listed | 1110 | 東泥 | 202611 | 20261217 | 20.500233 | -6.572852 | True | False |
| listed | 1201 | 味全 | 202611 | 20261217 | 6.80661 | -0.961075 | False | False |
| listed | 1203 | 味王 | 202611 | 20261217 | 10.582916 | -6.12926 | False | False |
| listed | 1210 | 大成 | 202611 | 20261217 | 12.095885 | 10.227855 | True | False |
| listed | 1213 | 大飲 | 202611 | 20261217 | -3.140127 | 9.571047 | False | False |
| listed | 1215 | 卜蜂 | 202611 | 20261217 | 7.316498 | 5.877203 | False | False |
| listed | 1216 | 統一 | 202611 | 20261217 | 6.419476 | 4.519392 | False | False |
| listed | 1217 | 愛之味 | 202611 | 20261217 | 16.933207 | 2.808841 | False | False |
| listed | 1218 | 泰山 | 202611 | 20261217 | -31.792393 | -17.029793 | False | False |
| listed | 1219 | 福壽 | 202611 | 20261217 | -19.111419 | -10.168772 | False | False |
| listed | 1220 | 台榮 | 202611 | 20261217 | -9.985589 | -1.497626 | False | False |
| listed | 1225 | 福懋油 | 202611 | 20261217 | -6.811965 | -4.361675 | False | False |
| listed | 1227 | 佳格 | 202611 | 20261217 | 2.738178 | 6.118485 | False | False |
| listed | 1229 | 聯華 | 202611 | 20261217 | -17.556002 | -5.156295 | False | False |
| listed | 1231 | 聯華食 | 202611 | 20261217 | 3.976811 | 2.741352 | False | False |
| listed | 1232 | 大統益 | 202611 | 20261217 | 41.978414 | 22.046615 | True | False |
| listed | 1233 | 天仁 | 202611 | 20261217 | 4.434446 | 4.904526 | False | False |
| listed | 1234 | 黑松 | 202611 | 20261217 | 0.548914 | -3.472511 | False | False |
| listed | 1235 | 興泰 | 202611 | 20261217 | -18.933764 | -14.160093 | False | False |
| listed | 1236 | 宏亞 | 202611 | 20261217 | 13.815664 | 5.006903 | False | False |
| listed | 1256 | 鮮活果汁-KY | 202611 | 20261217 | 30.51195 | 37.596769 | True | False |
| listed | 1301 | 台塑 | 202611 | 20261217 | 11.847824 | 1.860018 | False | False |
| listed | 1303 | 南亞 | 202611 | 20261217 | 80.464864 | 34.949249 | True | False |
| listed | 1304 | 台聚 | 202611 | 20261217 | 33.268632 | 0.882957 | True | False |

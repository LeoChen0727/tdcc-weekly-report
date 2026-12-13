# TDCC Weekly Data Readiness

- status: `pass`
- generated_at: `2026-12-14 05:53:24 Asia/Taipei`
- as_of_date: `20261214`
- target_week: `20261207 ~ 20261211`
- selected_official_date: `20261211`
- latest_official_date: `20261211`
- previous_official_date: `20261204`
- official_date_source: `https://www.tdcc.com.tw/portal/zh/smWeb/qryStock`

正式週報只能使用 target week 內由 TDCC 官方查詢頁列出的資料日期。
若該期尚未出現，workflow 必須停止且由外部 orchestrator 稍後重試，不得沿用舊 snapshot。

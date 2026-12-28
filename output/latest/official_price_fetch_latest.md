# Official Daily Price Fetch Report

- generated_at: `2026-12-28 19:29:22 Asia/Taipei`
- target_date: `20261228`
- saved_price_date: `20261228`
- is_target_date: `True`
- result: `success_target_full_market`
- reason: 成功取得目標日 TWSE + TPEx 官方日線資料。
- twse_rows: `1245`
- tpex_rows: `892`
- total_rows: `2137`
- full_market_ok: `True`

## Output Paths

- dated_csv: `data/daily_price/20261228.csv`
- dated_alt_csv: `data/daily_price/daily_price_20261228.csv`
- latest_csv: `output/latest/official_daily_price_latest.csv`

## Fetch Attempts

- 20261228: TWSE=1245 / TPEx=892 / Total=2137 / full_market_ok=True

## Fetch Logs

- Start official daily price fetch target_date=20261228 max_seconds=480
- ===== Fetch price for date 20261228 =====
- Loaded universe rows=2136
- Trying TWSE batch source=TWSE_RWD_JSON_MI_INDEX date=20261228
- GET https://www.twse.com.tw/rwd/zh/afterTrading/MI_INDEX?date=20261228&type=ALLBUT0999&response=json -> status=200, chars=234129
- TWSE_RWD_JSON_MI_INDEX: parsed TWSE rows=1245
- TWSE batch selected source=TWSE_RWD_JSON_MI_INDEX, rows=1245
- Trying TPEx batch source=TPEX_NEW_AFTERTRADING_JSON date=20261228
- GET https://www.tpex.org.tw/www/zh-tw/afterTrading/dailyCloseQuotes?date=2026/12/28&type=EW&response=json -> status=200, chars=11865
- TPEX_NEW_AFTERTRADING_JSON: JSON parse failed
- Trying TPEx batch source=TPEX_NEW_AFTERTRADING_CSV date=20261228
- GET https://www.tpex.org.tw/www/zh-tw/afterTrading/dailyCloseQuotes?date=2026/12/28&type=EW&response=csv -> status=525, chars=1236
- Trying TPEx batch source=TPEX_OTC_QUOTES_NO1430_JSON date=20261228
- GET https://www.tpex.org.tw/web/stock/aftertrading/otc_quotes_no1430/stk_wn1430_result.php?l=zh-tw&o=json&d=115/12/28&se=EW -> status=200, chars=140380
- TPEX_OTC_QUOTES_NO1430_JSON: parsed TPEx JSON rows=892
- TPEx batch selected source=TPEX_OTC_QUOTES_NO1430_JSON, rows=892
- Applied canonical stock names from metadata snapshot changed_rows=17
- date=20261228 twse_rows=1245 tpex_rows=892 total_rows=2137 full_market_ok=True

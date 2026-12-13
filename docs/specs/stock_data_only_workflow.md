# 純資料定期收集

`stock_data_only.yml` 僅接受 `workflow_dispatch`，input `family` 為 `daily` 或
`tdcc`。外部 Google Apps Script 發起；repository 不自觸發其他 workflow。

`daily` 分開執行行情、月營收、權證、異常交易、指數、期權／VIX來源，每項
獨立驗證與 forward commit，`fail-fast: false`。行情原始快照完成後可獨立累積；
個股價格衍生歷史另外執行，既有 continuity 驗證不變。舊缺口會阻擋衍生歷史發布，
不會撤銷其他已驗證的原始資料交易。本入口不執行歷史區間回補。

`tdcc` 以官方查詢表單提供的日期驗證當前已完成週次，再執行
`tdcc_holder_ratio_top10.py --fetch-only --use-existing-readiness`。只保存原始及
日期確認的 holder-ratio data snapshot，不建立 signal、排名或報告。

純資料年度日曆適配器按 Asia/Taipei 當年查詢證交所正式歷年 JSON 表單，嚴格
驗證查詢年、ROC title、schema、日期及重複列，再交由既有市場日曆 parser 與
DGPA 當日臨時休市規則判斷。此適配器不更動正式 Daily Full／PDF 的來源實作。
來源 owner 的 CLI 邊界分別為 `scripts/resolve_stock_data_only_market_session.py`
與 `scripts/validate_stock_data_only_tdcc.py`；orchestrator 不跨 owner import 業務函式。

任何來源失敗、日期不符、fallback、越界寫入或 moving-main 實際 staged overlap
都停止該筆發布。原子 Git commit 包含來源交易的完整檔案；不修改
`data_freshness_latest.csv`、model readiness、舊報告或 PDF。

異常交易來源只接受完整原始 bundle 的 `live_current_endpoints` 或
`exact_target_bundle_replay`。`historical_unavailable` 僅是不可取得的證據，不是收集
成功，不得發布空白 latest 覆蓋既有真實快照；完整來源確認當日無異常列時，則允許
真正的空結果。既有 snapshot 必須保留原日期，不能改標成新目標日。

純資料期權收集明確傳入 `--vix-target-date`，其值必須等於 `--end-date`，以目標日
月份抓 VIX，避免停更的個股歷史使本月來源未被查詢。其他入口未帶此參數時維持
原月份選擇行為。權證在單一 job 內最多三次同日可用性抓取，每次總時限 180 秒、
單一請求 20 秒，重試間隔 10／20 秒；失敗診斷僅保留該次修改的狀態檔至證據，
不發布失敗輸出、不使用 noncritical grace。

Apps Script 的十個指定 handler 保留無參數宣告與手動路徑。定時事件辨識必須是
函式第一個分支 `arguments[0] && arguments[0].triggerUid`：Daily／TDCC 改向純資料
family；其餘分析、舊 repair 與 poll/resume handler 直接 return。event 原樣保留。
舊 evening repair 會接續 Daily Full、舊 TDCC repair 會建立 signals，因此定時不可
再呼叫；本次不重用這兩條 workflow。

驗證：`python -B -m pytest tests/test_stock_data_only_collection.py tests/test_stock_data_only_workflow.py -q`。
本機僅以 synthetic data 驗證；main 收集由官方 workflow 執行，失敗證據不能當成功。

# Network Service Monitor｜本機服務健康監控

MIS／資訊助理／網路維運求職作品。以 Python 3.10+ 標準函式庫與 SQLite 建立實際服務健檢、可追溯的狀態紀錄、延遲趨勢與本機維運儀表板。不需安裝第三方套件、資料庫伺服器或雲端帳號。

## 展示功能

- HTTP GET /health 實際檢查（2xx 為正常，其餘含 3xx 為異常，絕不跟隨重導向）。
- TCP 實際建立連線（連線成功不代表應用層健康）。
- 監控時間、延遲、UP/DOWN、失敗類型持久化至 SQLite。
- 初次狀態與 UP→DOWN、DOWN→UP 轉換記錄；連續異常不重複產生事件。
- 儀表板：服務狀態、最近 30 筆延遲、近期成功率、狀態轉換與檢查明細。
- CSV 下載最近 10,000 筆檢查；JSON API 提供最近 30 筆／目標與最近 50 筆事件。
- 由本機設定檔管理預先核准的目標，支援停用與安全參數驗證。

## Windows 快速開始

在 Windows PowerShell 進入專案資料夾，開啟兩個終端機。

**終端機 A：啟動合成展示服務**

~~~powershell
py -3 monitor.py demo
~~~

**終端機 B：啟動實際監控器**

~~~powershell
py -3 monitor.py serve
~~~

打開 <http://127.0.0.1:8765>。HTTP 與 TCP 目標皆指向同一台本機展示服務，兩種檢查獨立執行。下列流程可重現真實狀態轉換，不使用假資料：

1. 等約 3–6 秒，確認兩個目標皆為 UP。
2. 在 A 按 Ctrl+C 關閉展示服務，等待 B 偵測 DOWN；查看事件與詳情。
3. 在 A 再次執行 `py -3 monitor.py demo`，確認 DOWN→UP 恢復事件。
4. 在儀表板下載 CSV。停止 B 按 Ctrl+C。再次啟動 B 可查看原有資料。

Linux/macOS 將 `py -3` 換成 `python3`。命令列一次檢查：

~~~powershell
py -3 monitor.py --db lab.db once
py -3 monitor.py --db lab.db export
py -3 monitor.py --config config/demo.json --db lab.db serve --port 8765
~~~

全域參數（--config、--db）必須在子命令之前；若埠被其他軟體占用，可改展示服務埠（例如 demo --port 8767）並同步修改設定中的兩筆埠號。監控器與展示服務請使用不同埠。

## 目標管理與安全範圍

編輯 `config/demo.json`，確認每個目標是自己管理且獲准健康檢查的本機應用。重啟監控器後生效。最多 16 筆固定端點；host 硬性固定為 IPv4 127.0.0.1，沒有 DNS、掃描、任意 URL 輸入或動態探測接口。埠範圍 1024–65535，interval_seconds 2–3600 秒，timeout_seconds 0.1–5 秒。HTTP path 只接受簡單絕對路徑，不接受 URL、查詢、上層路徑與雙斜線開頭。不要對外公開儀表板；它固定綁定 loopback 且檢查 Host header，沒有登入、多使用者或遠端部署能力。

ID 應維持穩定；變更端點時視為新監控位置，原紀錄仍可在 CSV 查詢。停用不再探測，歷史仍保留。SQLite DB 檔案預設在目前工作目錄，未提交 GitHub。若需全新練習，使用新的 --db 路徑，不必刪除歷史。

## 架構

~~~text
config/demo.json         固定目標／timeout／頻率
        │
        ▼
monitor.py  worker ──→ HTTP / TCP (只連 loopback)
        │
        ▼
SQLite checks + events (BEGIN IMMEDIATE; 狀態比較與插入原子化)
        │
        ├── /api/status JSON (Host 限制)
        ├── /export.csv
        └── dashboard.html (純 HTML/CSS/JS；只讀、無外部資源)
~~~

### 設計與面試討論

- HTTP 200 和 TCP connect 有什麼不同？前者驗證特定應用健康端點，後者只判斷埠連通。
- 為什麼將監控和 Web response 分開？背景 worker 讓 UI 不必等待 probe。SQLite transaction 避免重複事件在多寫入情況脫離狀態比較。
- 如何降低告警噪音？用狀態轉換而不是每次 DOWN 都新增事件。實務會再加去抖動、多次失敗閾值及通知節流。
- 為何事件時間保存 UTC？跨時區及排序一致；前端可另顯示本地時區。
- 安全考量：明確 loopback 範圍、固定設定、無跳轉、有限逾時、Host 檢查、唯讀 API、DOM textContent、安全 CSV 儲存格處理。
- 近期成功率是抽樣紀錄的成功比例，而非以時間加權的 SLA。

## 測試

~~~powershell
py -3 -m unittest discover -s tests -v
~~~

包含實際 socket/HTTP 啟停恢復、事件去重、SQLite 持久紀錄、CSV 匯出、設定安全限制、重導向拒絕、CLI 程序啟動與 dashboard HTTP API、Host header 檢查。GitHub Actions 已配置 Windows / Ubuntu × Python 3.10 / 3.12；本機驗證於 Linux Python 3.12，Windows 實機仍待 CI。

## MVP 限制與後續項目

- 不做遠端主機探索、ICMP、SNMP、HTTPS 憑證監控、登入、推播、部署防火牆規則。
- 序列探測，當目標普遍失敗時實際週期可能超過設定。socket timeout 是 I/O 等待限制，不是對任意慢速 HTTP 回應的全請求硬期限；此版本只監控可信本機服務。
- 儲存歷史目前不自動裁切，長期運作需規劃保留政策、DB 備份與監控器自身健康告警。
- 本課題僅為本機學習／求職展示，不宣稱生產級高可用服務、真實企業維運經歷或已部署外網。

### 選用瀏覽器驗證

`tests/browser_smoke.py` 為選用的 Playwright 測試（不是正常執行依賴）。若環境已安裝 Playwright 與 Chromium，可執行 `python tests/browser_smoke.py`（自訂瀏覽器執行檔可設 CHROMIUM_PATH）。已在 Linux Chromium 實際確認畫面自動刷新 UP→DOWN→UP、事件歷史及 375px 寬度無全頁水平溢出。

# tw-big-player-dashboard（台股大戶進出儀表板 & 排行榜）

自動化追蹤台股三大法人進出、融資融券、借券賣出、期貨未平倉、P/C Ratio、大盤融資維持率（含 120% 新制追繳紅線）、TDCC 集保大戶週變化與 20MA／量比／RS% 技術面指標。

## 固定網址（啟用 GitHub Pages 後）
`https://<你的GitHub帳號>.github.io/tw-big-player-dashboard/`

## 自動排程更新
- 透過 GitHub Actions（`.github/workflows/update-dashboard.yml`）於 **每週一至週五 22:00（台灣時間，UTC 14:00）** 自動執行。
- 非交易日（國定假日）會自動偵測並跳過；週五會額外抓取 TDCC 官方 1-5 集保股權分散表更新週增減%。
- 亦可隨時至 Repo 的 **Actions → Update TW Big Player Dashboard → Run workflow** 手動觸發更新。

## 檔案結構
```
tw-big-player-dashboard/
├── index.html                           # 主儀表板頁面（GitHub Pages 入口）
├── data/dashboard_data.json             # 最新籌碼與技術指標原始 JSON
├── scripts/update_dashboard.py          # 每日自動抓取與重建腳本
├── requirements.txt                     # Python 套件清單
└── .github/workflows/update-dashboard.yml # GitHub Actions 排程設定
```

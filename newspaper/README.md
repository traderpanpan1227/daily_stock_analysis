# 股票早報

每天早上把你選的股票排成一份繁體中文早報,傳到你的 Telegram。

分析用的是 [ZhuLinsen/daily_stock_analysis](https://github.com/ZhuLinsen/daily_stock_analysis)(MIT 授權),
這個資料夾是另外加的排版程式:`make_paper.py` 讀分析結果,每檔股票排成三版圖片。

## 安裝

1. 按右上角 **Fork**,複製一份到自己的帳號。
2. 到 **Settings → Secrets and variables → Actions**,在 Secrets 新增三個:
   - `GEMINI_API_KEY`:在 https://aistudio.google.com/apikey 申請,有免費額度
   - `TELEGRAM_BOT_TOKEN`:在 Telegram 找 `@BotFather`,傳 `/newbot` 取得
   - `TELEGRAM_CHAT_ID`:你跟機器人的聊天室編號(要先對機器人按「開始」)
3. 同一頁切到 **Variables**,新增 `STOCK_LIST`,填你要的股票,用逗號分開,例如 `2330.TW,2327.TW,NVDA`。
   上市加 `.TW`,上櫃加 `.TWO`,美股直接寫代號。
4. 到 **Actions**,按下啟用,左邊選「股票早報」,按 **Enable workflow**,再按 **Run workflow** 先跑一次。

之後週一到週六早上會自動送,大約六點到七點,GitHub 忙的時候會晚一點。Actions 裡會看到很多 Skipped,那是在等時間到,一天只會送一次。

## 要知道的事

- Fork 出來的是公開的:別人看不到你的金鑰,但看得到執行紀錄,裡面有你選的股票。
- 分數和文字是 AI 寫的,可能會錯,不是投資建議。看報前先對一下收盤價。
- 不支援加密貨幣。

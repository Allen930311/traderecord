# traderecord

**以證據為核心的交易紀錄引擎，給人類與 AI Agent 一起使用。**

traderecord 為每筆交易保留一份不可悄悄改寫的紀錄：發生了什麼、當時為什麼進場、圖表證據，以及事後的獨立檢討。AI Agent 可以協助維護，但永遠不是「什麼是真的」的權威。

> **狀態：早期公開版（v0.1）。** 引擎取自一個已實際運作數月的私有 repo。公開版不含任何真實交易資料，但附有一份小型合成基準資料（[`examples/`](examples/)），多數測試可直接執行；需要維護者私有紀錄的測試列在 [`private_only.json`](private_only.json)（見下方路線圖）。

## 四個獨立操作

| 操作 | 用途 |
|---|---|
| **Sync** | 唯讀取得券商／平台資料，產生確定性的帳本。 |
| **Register** | 經 Owner 確認事實、理由與圖表證據後，才建立交易紀錄。 |
| **Review** | 對單筆已登錄交易做獨立檢討，只保存 Owner 確認的結論。 |
| **Analyze** | 描述性統計，以及明確要求時的跨交易診斷。 |

## 示範影片

[![Trading Record 概念示範（28 秒，無聲，繁體中文）](docs/media/demo-zh-TW.gif)](docs/media/demo-zh-TW.mp4)

28 秒無聲概念示範，介紹四個操作。點擊可看完整畫質 MP4。使用虛構介面資料，不含任何績效宣稱。

## 架構

YAML 工作流程驅動公開引擎，產生正式紀錄、內容定址證據與衍生匯出。個人資料不會進入此儲存庫。

## 開源模式

引擎由私有儲存庫單向匯出，經去識別化與洩漏掃描；真實交易資料不會被匯出。

## 設計原則

- Agent 提案、Owner 確認一次、凍結後的登錄封包才會被執行。
- 證據以 SHA-256 內容定址，無法被悄悄替換。
- 紀錄只增不改；修正是新紀錄取代舊紀錄。
- 依能力路由，不依 Agent 名稱。
- 每筆交易綁定登錄當時凍結的策略規則版本。

## 快速開始

需要 Python 3.10 以上，從 checkout 直接執行：

```bash
git clone https://github.com/Allen930311/traderecord.git
cd traderecord
pip install pyyaml pytest
python -m pytest
python -m trading_os --help
```

[`registry/`](registry/) 內的策略都是**合成範例**，請換成你自己的策略定義。

## 桌面 APP（Windows）

![桌面 APP 總覽，顯示虛構的範例交易](docs/media/desktop-app.png)

用一個視窗看你的交易紀錄：累計 R、勝率、RR、交易清單、復盤進度和策略表現。先完成上面的「快速開始」，再在專案資料夾執行：

```powershell
python -m trading_os projections refresh      # first run only: build the example data
python -m trading_os.desktop_app install      # creates a private venv and the shortcuts
```

完成後從桌面或開始選單打開 **Trading Record**。需要 Microsoft Edge WebView2 執行元件，安裝時 pip 會下載 `pywebview`。APP 只在本機 `127.0.0.1` 提供畫面。

> **已知限制：** 公開版的「登記交易」頁面目前還無法完成登記，因為上傳前的檢查包含只存在於私有版的測試。這個功能可用時會 commit 並 push 到 `origin/main`，所以真實的交易紀錄請放在**私有**儲存庫，不要放在公開的 fork。

## 路線圖

- [x] 合成基準資料（12 筆虛構交易），讓 register、review、analyze 與多數測試可執行；以 `python examples/make_synthetic_baseline.py` 重新產生。
- [ ] 為 `private_only.json` 中仍未涵蓋的測試（一次性舊資料遷移、私有 adapter）補合成對應版本。
- 可 `pip install` 的套件。

## 免責聲明

本專案是紀錄工具，不是投資建議，也不是下單或訊號系統。

## 授權

[Apache-2.0](LICENSE)

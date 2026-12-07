# 在手機上用 Mortise

這份說明給「想拿手機拍文件、直接轉檔」的人看。Mortise 跑在你的 Mac 上，手機用瀏覽器連過去。

## 1. 在 Mac 上啟動（一行）

在 Mortise 的資料夾裡（已經照 README 裝好環境、`web/` 也 `npm run build` 過）執行：

```
python -m mortise serve --lan
```

畫面會印出：

- 這台電腦用的網址（`http://127.0.0.1:8000/`）
- 手機用的網址（例如 `http://192.168.1.20:8000/`）
- 一個 QR code（在終端機裡用方塊畫出來）
- 安全提醒

用完在終端機按 `Ctrl + C` 關掉。

- 連接埠被占用時：`python -m mortise serve --lan --port 8080`
- 不加 `--lan`：只有這台 Mac 自己打得開（手機連不到），比較安全。
- Mac 的防火牆開著時，第一次可能會問「是否允許 Python 接受連入連線」，要按「允許」手機才連得到。
- **開著 VPN 時**：印出來的第一個網址可能是 VPN 的位址，手機連不到。請改用印出來的其他網址，或先關掉 VPN 再啟動。
- 終端機的 QR code 掃不到時：終端機是深色背景、又沒有顏色（例如把畫面導到檔案）時會黑白顛倒，很多手機掃不到。把終端機換成淺色背景，或改掃網頁「帳號」選單 →「在手機上開啟」裡的 QR code。
- 好幾支手機可以同時用：兩份照片同時處理時，第③步（辨識）一次只算一份，另一份排隊等，不會互相干擾（以前會讓伺服器當掉，已修好）。

## 2. 手機打開

1. 手機和 Mac 連**同一個 Wi-Fi**。
2. 用手機相機掃終端機上的 QR code，點跳出來的網址。
   也可以在 Mac 的網頁右上角「帳號」選單 →「在手機上開啟」，那裡有同一個 QR code。
   （沒加 `--lan` 啟動時，那裡會顯示要打的指令，不會有 QR code。）
3. 手機的網頁上有兩個按鈕：
   - **拍照**：直接打開相機拍文件（只有手機、平板這類觸控螢幕才看得到這個按鈕）。
   - **選擇檔案**：從相簿或「檔案」App 挑照片、PDF。

照片在手機上就會先顯示出來；按「轉換」之前不會上傳。

### 用電腦名稱（而不是數字網址）打開時出現「Host 不在允許清單」

為了擋掉「別的網站假冒成這台電腦」的攻擊，伺服器只接受這幾種網址：`localhost`、`127.0.0.1`、終端機印出來的區網網址、`<電腦名稱>.local`。
用路由器給的名稱打開（例如 `http://my-mac.lan:8000/`、`http://my-mac.home:8000/`、`http://my-mac.fritz.box:8000/`）會看到 400「Host 不在允許清單」，
以前存成書籤的這類網址也一樣。要讓它可以用，啟動時把那個名稱加進環境變數 `MORTISE_ALLOWED_HOSTS`（好幾個用逗號隔開）：

```
MORTISE_ALLOWED_HOSTS=my-mac.lan python -m mortise serve --lan
```

錯誤畫面與終端機都會印出被擋的那個名稱，照著抄就可以。只加你自己網路裡的名稱；不要加你不認得的網域。

## 3. iPhone 的照片格式（HEIC）

iPhone 預設把照片存成 HEIC。**Mortise 的伺服器不收 HEIC**：能讀 HEIC 的元件（pillow-heif）裡面包了 LGPL 與 GPL 授權的程式庫，不能直接放進要商用的產品，所以沒有加。好在大部分情況，iPhone 交給網頁的本來就是 JPEG：

> **決定（創辦人，2026-12-05）：伺服器不讀 HEIC。**
> - 原因：伺服器要讀 HEIC，得加進 LGPL／GPL 授權的元件（pillow-heif 裡包的 libheif、x265 等），不符合「只用可商用、非 GPL 元件」的規則。
> - 做法維持現狀：iPhone 上傳時本來就會自動轉成 JPEG（拍照、從照片圖庫挑都是，見下表）；少數還是拿到 HEIC 的情況，由瀏覽器在手機或電腦上先轉成 JPEG 再上傳（`web/src/lib/imagePrep.ts`），轉不了就白話說明怎麼改。
> - 要重新考慮的時機：出現不含 LGPL／GPL 的 HEIC 解碼元件，或實機測到 iPhone 常常交出 HEIC。

| 情況 | 會發生什麼 | 依據 |
|---|---|---|
| iPhone 按「拍照」直接拍 | iOS 一律交給網頁 JPEG（檔名 `image.jpg`），跟網頁怎麼寫無關；但**不帶相機資料**（廠牌、型號、焦距）。第①步不靠相機資料也判得出是照片（見第 4 節）；第②步沒有焦距可用，改用其他方法估透視 | 已查證（WebKit 原始碼） |
| iPhone 按「選擇檔案」→ 照片圖庫 | iOS 交出「相容格式」：HEIC 先轉成 JPEG，跟網頁怎麼寫無關（「保留原始格式」的選項預設是關的） | 已查證（WebKit 原始碼） |
| iPhone 按「選擇檔案」→「檔案」App | 只有 JPEG、PNG、PDF 選得到，HEIC 檔是灰的、選不到 | 依原始碼推論，需實機確認 |
| Mac 的 Safari 用「選擇檔案」挑 HEIC | Safari 把 HEIC 轉成選檔清單裡第一個它能存的格式；Mortise 把 JPEG 排第一，所以轉成 JPEG | 已查證（WebKit commit） |
| 還是拿到 HEIC（例如拖進網頁、其他瀏覽器） | 瀏覽器看得懂 HEIC（Safari）：網頁先在本機轉成 JPEG 再上傳，並顯示「已轉成 JPEG」。看不懂（Chrome、Firefox）：顯示白話說明；電腦上教你用「預覽程式」輸出成 JPEG，手機上教你按「拍照」或改 iPhone 設定 | 實測（Chromium） |
| 用指令直接把 HEIC 傳給伺服器 | 伺服器回 422，訊息說明這是 HEIC、要怎麼改；AVIF 也一樣 | 實測（自動測試） |

**最保險的做法**：iPhone「設定」>「相機」>「格式」選「**最相容**」，之後拍的照片都是 JPEG。
已經是 HEIC 的照片：在 Mac 上用「預覽程式」打開 →「檔案」>「輸出⋯」，格式選 JPEG。

「已查證」的意思：讀過 WebKit（Safari 的核心）或 Chromium 的原始碼、commit 原文；**沒有在 iPhone 實機上試過**，實際行為仍要以實機為準（舊版 iOS 可能不同）。

### 查到的資料（2026-12-05 重新查證）

上一版這一節只看過搜尋摘要，而且**把 2024 年 4 月那個 WebKit 改動讀反了**（寫成「只有 accept 限定圖片類型時才轉 JPEG」；其實那是 3 月的改動，4 月已經撤回）。這次讀了原文：commit 訊息用 GitHub 的搜尋 API 讀，原始碼從 GitHub 下載；bugs.webkit.org 這台機器仍然連不到。

1. 已查證：iPhone「拍照」交出的是 JPEG、不帶相機資料。WebKit 原始碼 `WKFileUploadPanel.mm`：相機拍的照片沒有檔案網址，改用 `UIImageJPEGRepresentation`（品質 0.8）存成 `image.jpg`，旁邊的註解寫著「FIXME: Should EXIF data be maintained?」（相機資料要不要保留，還沒做）。同一個檔案裡，`accept` 只要有任何一種圖片類型（例如 `image/jpeg`），相機就會開「拍照片」模式。
   <https://github.com/WebKit/WebKit/blob/main/Source/WebKit/UIProcess/ios/forms/WKFileUploadPanel.mm>
2. 已查證：iPhone 從照片圖庫挑的照片，交出「相容格式」（HEIC → JPEG）。同一個檔案的 `_preferredAssetRepresentationMode`：除非開了「Photo Picker Prefers Original Image Format」這個內部設定，否則一律用相容格式；這個設定預設是關的。
   <https://github.com/WebKit/WebKit/blob/main/Source/WTF/Scripts/Preferences/UnifiedWebPreferences.yaml>（`PhotoPickerPrefersOriginalImageFormat`，`defaultValue: false`）
3. 已查證：這個行為的來歷。
   - 2017 年（iOS 11）起，照片圖庫用「相容」格式匯出，HEIF 由系統轉成 JPEG：WebKit commit e78e55803c（bug 174723）。
     <https://github.com/WebKit/WebKit/commit/e78e55803c5239c78f649f8da0502936b19c1ed5>
   - 2024-03-05：改成「只有 `accept` 限定了圖片類型才轉，`accept` 沒寫或寫 `image/*` 就給原檔」：commit 0f76043f78（275726@main，bug 267277）。
     <https://github.com/WebKit/WebKit/commit/0f76043f78527099a8af73cff7e76c489fd79568>
   - 2024-04-30：因為 Adobe Express 收到 HEIC 傳不上去，**把上一條關掉、恢復舊行為**（一律轉成相容格式）：commit 687fbeefa8（278196@main，bug 273444）。原文：「Disable the setting which only transcodes HEIC photo uploads to JPEG if the "accept" attribute on file inputs excludes the HEIC MIME type. … Fix by restoring the old behavior.」
     <https://github.com/WebKit/WebKit/commit/687fbeefa8983eea099702a84f940cbc3ed74b6a>
   - 這兩個改動之間有沒有哪個 iOS 正式版帶著「只限定時才轉」的行為：需查證。就算有，Mortise 的「選擇檔案」本來就限定了圖片類型（JPEG 排第一），一樣會轉成 JPEG。
4. 已查證：Mac 的 Safari 從「選擇檔案」挑到 HEIC 時，若 HEIC 不在 `accept` 裡，就轉成 `accept` 裡第一個系統能寫的格式：commit 1fd3fe3f40（2020，bug 213347）。`accept="image/*"` 時不會轉（HEIC 本來就算在 image/* 裡），要列出具體類型才轉；WebKit 只替 zillow.com、canva.com 兩個網站加了例外：commit ac5ea97ba2（2025-05，294726@main，bug 292041）、7c351be901（2025-06，bug 293886）。
   <https://github.com/WebKit/WebKit/commit/1fd3fe3f407ad3cbc9fde83b03a9a0641e6d3e58>、<https://github.com/WebKit/WebKit/commit/ac5ea97ba27365aafaa79c15b47f935e076d2e51>
5. 已查證：`accept` 裡寫了 `image/heic`，Safari 17 反而會把 JPEG、PNG 轉成 HEIC。Apple 開發者論壇的回報（2023-12 發問，回覆到 2024-11 都是其他開發者，沒有 Apple 員工回應）；WebKit 在 2026-01-08 修好（commit 4a46daaf00，305283@main，bug 303803：`accept="image/*, image/heic"` 時 PNG 不再轉成 HEIC）。還沒更新的 iPhone 仍有這個問題，所以 Mortise 的選檔清單**不列** HEIC。
   <https://developer.apple.com/forums/thread/743049>、<https://github.com/WebKit/WebKit/commit/4a46daaf002f2033d4e7425f4690c8fc759a606a>
6. 已查證：Android 的 Chrome，`capture` 加上 `accept` 全部是圖片類型時直接開相機（`SelectFileDialog.java` 的 `captureImage`：每個類型都以 `image` 開頭）。
   <https://github.com/chromium/chromium/blob/main/ui/android/java/src/org/chromium/ui/base/SelectFileDialog.java>
7. 需查證：照片圖庫交出的「相容」JPEG 有沒有保留相機資料。之前引用的 WebKit bug 207088 沒讀到原文。Mortise 不靠相機資料判斷「這是照片」（見第 4 節的量測），影響的只有第②步估透視時有沒有焦距可用。

依這些資料做的決定（已實作）：

- 「選擇檔案」：`accept="image/jpeg,application/pdf,image/png,.jpg,.jpeg,.png,.pdf"`（JPEG 第一、沒有 HEIC）。
- 「拍照」：`accept="image/jpeg,image/png" capture="environment"`（直接開後鏡頭）。上一版是 `image/*`；對 iPhone 的相機沒有差別（一律 JPEG），但手機沒有相機、改開選單時，`image/*` 可能交出原檔 HEIC，現在一樣會是 JPEG。依原始碼，iPhone 與 Android 的相機都還會直接打開；**需在實機確認一次**。
- 網頁收到 HEIC：瀏覽器解得開就轉 JPEG（`web/src/lib/imagePrep.ts`），解不開就白話說明（電腦、手機各一種）。
- 伺服器收到 HEIC／AVIF：回 422 白話說明（`mortise/stages/s1_input.py` 的 `known_unsupported`）。

## 4. 很大的照片（例如 4800 萬像素）

長邊超過 **4096 像素**的 JPEG，手機會在上傳前先縮成長邊 4096（JPEG 品質 0.9），並且：

- 依 EXIF 方向標記轉正（新檔的方向標記改成 1）；
- 保留伺服器用得到的相機資料：廠牌、型號、焦距、35mm 等效焦距、原始像素寬高（第②步用來判斷透視）；
- 不保留位置、時間、縮圖等其他資料。

為什麼是 4096：1200 萬像素（4032 × 3024，iPhone 預設）剛好不用縮；4800 萬像素（8064 × 6048）縮成 4096 × 3072，紙占畫面大半時仍有約 250 dpi，遠高於伺服器處理時用的 150 dpi；也在 iOS Safari 畫布的像素上限（約 1670 萬）以內。

量測（合成照片：虛構的 `tests/fixtures/doc_a4.pdf` 拍成手機照片、像手機一樣橫著存＋EXIF 方向 6；`web/e2e/make_big_photo.py`）：

三張 4800 萬像素照片（種子 11、12、13），每張比較「手機原檔直接上傳」與「網頁縮小後上傳」（縮小用的是真的網頁程式，在 Chromium 模擬 iPhone 13 裡跑出來的檔案）：

| 照片 | 上傳大小 原檔 → 縮小後 | 伺服器看到的像素 | 第②步時間 原檔 → 縮小後 | 第③步字元錯誤 原檔 → 縮小後 | 全部流程時間 原檔 → 縮小後 |
|---|---|---|---|---|---|
| 種子 11 | 7.66 MB → 1.41 MB | 6048 × 8064 → 3072 × 4096 | 13.4 s → 4.1 s | 3 → 4 個（384 字中） | 77.9 s → 23.0 s |
| 種子 12 | 5.92 MB → 1.34 MB | 6048 × 8064 → 3072 × 4096 | 10.4 s → 4.0 s | 3 → 3 個 | 66.8 s → 17.9 s |
| 種子 13 | 9.10 MB → 2.00 MB | 6048 × 8064 → 3072 × 4096 | 18.2 s → 5.9 s | 4 → 3 個 | 101.2 s → 35.5 s |
| 合計 | 22.68 MB → 4.75 MB（約 1/4.8） | | 42.0 s → 14.0 s（約 1/3） | 10 → 10 個（1152 字中，0.87% → 0.87%） | 245.9 s → 76.4 s |

- 第①步的分類：全部都判成「照片」（信心 0.95）。把縮小後的檔案再拿掉全部 EXIF，仍然判成「照片」（信心 0.90），第③步錯誤 3 個（384 字中）：①不靠 EXIF 也分得對。
- 1200 萬像素（4032 × 3024 存、轉正後 3024 × 4032，1.85 MB）：網頁不縮小、原檔上傳（量過：上傳的位元組和原檔一模一樣），伺服器看到的是轉正後的 3024 × 4032，第②步 4.5 s。
- 手機上縮小花的時間（Chromium，這台 4 核心的機器）：1.3～1.5 秒。真的 iPhone 沒量。
- 量的時候同一台機器上還有其他程式在跑測試，時間只能看大概；字元錯誤數不受影響。
- 字元錯誤：第③步辨識出的文字依位置排好，和原始 PDF 的文字比對（不算空白）。

量測腳本與原始數字在開發機的暫存區，沒有放進版本庫；照片可以用 `web/e2e/make_big_photo.py` 重做。

## 5. 一份工作輸出多種格式

轉完一次之後，**只換「轉換為」**（檔案、原始尺寸、輸出尺寸都沒變），再按「轉換」：

- 不會重新上傳；同一份工作多產生一個格式；
- 只重跑第⑥步（輸出新格式）和第⑦步（驗證全部格式），第①到⑤步的結果直接沿用；
- 你拉過的紙張四角、所有修正都保留；
- 結果卡片的下載區會列出這份工作所有做好的格式；
- 結果卡片的「還原度」是**畫面上那個格式自己的分數**；有兩種以上格式時，下面另有一行「所有格式合起來 N%（以最差的那個格式為準）」。
  例（合成照片實測）：只有 PDF 時 70%；加了 Word（81%）、PowerPoint（36%）之後，合起來是 38%，但 PDF 自己仍是 70%。以前結果卡只顯示合起來的分數，看 PDF 時會誤以為 PDF 變差了。
- 工作還在處理時就加格式：狀態維持「處理中」、進度不會歸零，全部（含新格式）做完才算完成。
- 處理失敗的工作不能加格式（會說明要重新轉換）。

換了檔案、原始尺寸或輸出尺寸，就會當成新的工作重新上傳。

（給工程師：`POST /api/jobs/{id}/outputs {"format": "docx_fixed"}`；後加的格式記在工作資料夾的 `added_outputs.json`，之後的修正重跑也會一起重新輸出。）

## 6. 安全提醒（很重要）

- `--lan` 模式**沒有密碼**：連在同一個 Wi-Fi 的任何人，都打得開這個網頁、上傳檔案；知道工作編號的人也看得到那份工作的結果。
- **只在信任的 Wi-Fi 開**：家裡、公司。咖啡店、機場、飯店、展場等公共 Wi-Fi **不要**用 `--lan`。
- 用完按 `Ctrl + C` 關掉。
- 不需要手機時，啟動不要加 `--lan`。

## 7. 測過什麼、還沒測什麼

- 測過：Chromium 模擬 iPhone 13（390 × 664、像素比 3、觸控）與桌面 1440 × 900，對著真的後端跑完整流程（`web/e2e/mobile.mjs`）：拍照（相機輸入）→ 轉 PDF → 黃色提示 → 拉四角 → 套用 → 換 Word 再轉換（沒有重新上傳、四角保留）→ 兩種格式都下載得到；4800 萬像素照片在瀏覽器縮小並轉正。
- 測過：兩張、八張照片同時上傳（預設 2 條工作執行緒），都做完、伺服器沒有當掉（`tests/api/test_mobile_inputs.py` 也有一個「兩份照片同時跑」的自動測試）。
- **沒測**：真的 iPhone、真的 iOS Safari（這台機器只有 Chromium）。第 3 節的 iOS 行為是讀原始碼查證的，「拍照」按鈕改成 `image/jpeg,image/png` 之後相機是否照樣直接打開，要在實機上確認一次。

## 8. 授權

- 終端機和網頁上的 QR code 是 Mortise 自己寫的（`mortise/serve.py`，依 QR code 公開標準 ISO/IEC 18004），沒有加新的套件。
- 網頁端縮圖、HEIC 轉檔用的是瀏覽器內建功能，沒有加新的套件。

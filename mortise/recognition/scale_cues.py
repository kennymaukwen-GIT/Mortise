"""尺度線索（②照片路線、③辨識之前）：從攤平後的頁面量「跟紙的實際大小有關」的量，讓 page_size 在長寬比相同的規格之間
（A3／A4／A5／A6／B4／B5）排出按鈕的順序與預選。全部是便宜的影像量測（不做文字辨識）：縮到寬 text_work_width 像素再量，
花的時間見 docs/architecture/README.md「照片的頁面尺寸」。

照片只有長寬比是量得到的；「多大」要靠這些線索推。每個線索給的是「頁寬 W pt 的某個候選尺寸」的對數似然 log p(量到的值 | 尺寸)，
page_size.infer_size 在每個長寬比家族裡把它們加進先驗（尺度線索只在家族內重新分配，不改變家族之間的比較）。
結果只用來決定「預選哪一個、按鈕怎麼排」：長寬比相同的尺寸一律請使用者確認（創辦人 2026-12-05 的決定），
只有吻合常見規格的掃描 dpi 例外（見 (f)）。

2026-12-07 審查後改成保守（理由與數字見回報）：在兩組獨立的合成照片上，原本的「全部線索、權重 0.5～1」讓 A4 的預選變差
（審查的 108 張：A4 預選從 61% 掉到 33%）。現在：
  - 預設只用 (a) 字的大小、(d) 對焦距離、(f) 掃描 dpi；(b)(c)(e) 權重 0（(b)(c) 照量、只記錄；(e) 連量都不量）。
  - (a) 用混合分布（大字、手寫、縮印不會被當成「小張紙」），而且「軟的」線索的對數似然再乘 soft_scale（溫度），不說得太有把握。
  - 結果：字的大小主要用來排按鈕順序（例如 A4 第一、A5 第二）與調低 A4 的信心，很少改變預選；預選幾乎總是先驗最大的 A4。

線索、似然與誤差（σ 都是自然對數尺度，0.1 ≈ 10%）
  (a) 字的大小 text_size（權重 1）：
      量法：黑帽運算＋門檻得到字的遮罩 → 連通元件（濾掉表格線、大色塊、碰到頁邊的）→ 先看字是不是直的（頁面轉了 90°、直排：
      整欄空白比整列空白多 text_vertical_margin 以上）：是的話不用字的大小 → 水平閉運算把同一行的字連起來 →
      每一行的「墨水高度」（有墨水的列從頭到尾：拉丁字母是上伸部到下伸部、中文是字身）→ 依高度分群（相差 < 8% 同群），
      行長加總最多、至少 3 行的那群是內文。拉丁字母的行沒有 g、p、q、y 時墨水高度少約 20%：核心高度（x 高度）相同的群是同一個字級，
      內文取其中墨水最高的那群，其餘不當成另一種字級。
      換算：字級（em）≈ 墨水高度 ÷ text_ink_em（拉丁 0.93、中日文 0.96，都只用調參組的合成照片定；依「核心高度 ÷ 墨水高度」分辨，
      拉丁字母的 x 高度區墨水特別多，比值約 0.5；中文約 0.8）。
      似然：候選尺寸下的內文字級 pt = em 像素 × W ÷ 頁寬像素；
        L = (1 − ε) × 常態(ln pt; ln 該紙張的內文字級中位數, σ) ＋ ε × 對數均勻(6～48 pt)，ε = text_broad_weight 0.3，
        σ = √(紙張先驗 σ² + 量測 σ²)。寬的成分是「字級跟紙張大小沒關係」的情況（海報、公告、手寫、縮印）。
      紙張先驗（text_size_priors）：A4 中位數 11 pt、A5 10、B5 10.5、A6 9、A3 14（σ 0.3，很寬）……**沒有來源、待真實統計**
      （工程判斷；要改可在設定 [page] size_cue_params 覆寫 text_size_priors）。
      量測 σ（text_meas_sigma 0.08）：字型的墨水高度 ÷ em 在常見字型間約差 ±5%，加上模糊、門檻、像素取整
      （另加 1.5 像素 ÷ 墨水高度）。
  (b) 字級格點 font_grid（預設權重 0：只記錄）：量到兩種以上的字級（例如標題與內文）時，看哪個尺寸下它們「同時」落在常用字級上
      （8、9、10、10.5、11、12、14、15、16、18、20、22、24、26、28、36、42 pt；含中文號數：五號 10.5、小四 12、四號 14、小三 15、
      三號 16、小二 18、二號 22、小一 24、一號 26、小初 36、初號 42）。
      似然：∫ Π_i g(ln pt_i + k) N(k; 0, σ_k) dk；k 是全部字級共同的換算誤差（同一份文件通常同一套字型，σ_k = text_meas_sigma），
      g = (1 − ε) × 常用字級附近的常態（σ_g 0.03）+ ε × 均勻（ε 0.3：縮印、放大的文件不在格點上）。
      和 (a) 用的是同一組字高量測，相關很強；合成照片上沒有幫助，所以預設不計分。
  (c) 邊界 margin（預設權重 0：只記錄）：內文行的左端（第 10 百分位）→ 左邊界佔頁寬的比例 → 候選尺寸下的邊界 mm
      （右邊界也量、只記錄不用：不齊行的文件右邊界會量大）。先驗是混合分布：常見預設值（1 吋 25.4 mm：英文版 Word；3.17／3.18 cm：中文版 Word 左右邊界（需查證）；
      1.91 cm、1.27 cm：Word 的「中等」「窄」；20 mm、15 mm）各 σ 0.08，合計權重 0.5，加上寬的對數常態（中位數 20 mm、σ 0.5）權重 0.5。
      和字的大小有相關（縮印的文件字與邊界一起變小）；合成照片上沒有幫助，所以預設不計分。
  (d) 對焦距離 focus（權重 1）：EXIF 的 SubjectDistance（0x9206，公尺；標準 EXIF）或 Apple MakerNote 的 FocusDistanceRange
      （0x000c，兩個值，公尺；ExifTool 標籤文件，但同一份原始碼也記另一個名稱，語意未確定 → 預設不用，size_focus_apple = false）。
      推導（針孔相機、焦距 f 像素由 35mm 等效焦距換算、主點在畫面中央）：頁面四角 → 單應矩陣 H（頁面座標以頁寬為單位）；
      K⁻¹H = s [r1 r2 t]，s 由 |r1| = |r2| = 1 定出；紙面法向量 n = r1 × r2；光軸（畫面中央那條光線）打到紙面的深度
      z = (n·t) ÷ n_z，單位是「頁寬」。對焦距離 d（公尺）≈ 相機到畫面中央那點的距離 → 頁寬 ≈ d ÷ z。
      近似條件：對焦點在畫面中央附近（點別處對焦時不準）、對焦距離就是到紙面的距離、EXIF 焦距與畫面沒被裁切。
      誤差：SubjectDistance σ 0.25；FocusDistanceRange σ = √(0.3² + (½ ln(遠 ÷ 近))²)（很保守：對焦距離的刻度本身不準）。
      似然也是混合分布：(1 − focus_outlier 0.25) × 常態 ＋ 0.25 × 對數均勻（頁寬 40～1500 mm）：EXIF 寫的距離可能不是到紙面，
      錯的距離不會把錯的尺寸推到很高的信心。沒有真機照片驗證（需查證）；測試用合成 EXIF。
  (e) 打孔 holes（預設關閉，連量都不量；設定 size_cue_params.weights.holes > 0 才量）：ISO 838 的兩孔：中心距 80 ±0.5 mm、
      孔徑 6 ±0.5 mm、孔心距紙邊 12 ±1 mm、對稱於紙邊中點（ISO 838:1974，需查證原文；美式三孔沒有列入：見 hole_spacings_mm 的說明）。
      在頁面四邊的帶狀區找「和紙不同色的圓」：面積在 π(直徑/2)² 的 0.7～1.1 倍、圓度 4πA ÷ 周長² ≥ 0.85（實心方塊、字塊不算）、
      孔的周圍沒有別的墨水（項目符號、字旁邊一定有字）；要成對、等距、孔距 ÷ 孔徑 9～20、離邊 ÷ 孔徑 1.2～3.2、兩孔中點靠近邊的中點。
      似然：ln(孔距 mm) ~ 常態(ln 80, 0.025)，再混 50% 的「不是打孔」（均勻）：真實照片裡有打孔的紙少，偵測到的多半是誤判。
  (f) 掃描 dpi（權重 1；只給「整張圖就是頁面」的掃描影像，②傳 dpi 進來）：dpi 是掃描器的常見值（150、200、240、300、400、600、1200）
      而且照片沒有相機資訊時，頁寬 = 像素 ÷ dpi，σ 0.015。②再檢查 dpi 推得的寬、高是不是某個常見規格（各差 dpi_match_rel 1.5% 以內）：
      是 → 「可信的絕對尺度」（不必請使用者確認）；不是（例如 300 dpi 但寬 190 mm）→ 不採用 dpi（記在 dpi_rejected，請使用者確認）。
  合併：log L = Σ 權重_k × (soft_scale 0.7，只乘 (a)(b)(c) 這些「軟的」線索) × log L_k（size_cue_weights）。
  page_size 判斷「哪個長寬比家族、能不能直接套用」時不看尺度線索（用沒有線索的信心），只在家族裡挑成員、排按鈕時才用。

已知限制
  - 縮印、放大的文件（A4 內容印在 A5 上，字、邊界一起變小）：字的大小與邊界看起來都像 A4，只有 (d)(e)(f) 能分辨。
  - 海報、名片、大字報的字級分布和文件差很多：混合分布的寬的成分讓它們「沒有證據」，不會被推向別的尺寸，但也幫不上忙。
  - 先驗沒有真實照片統計；合成資料的評估見回報（真實照片未驗證）。
"""

from __future__ import annotations

import math
import re
import time
from dataclasses import dataclass, field
from typing import Any, Optional

import numpy as np

MM_PER_PT = 25.4 / 72.0

DEFAULT_PARAMS: dict[str, Any] = {
    # ---- (a) 字的大小 ----
    "text_work_width": 1600,  # 量字之前縮到的寬度（像素）（初始值）
    "text_min_lines": 3,  # 內文那群至少幾行才算量到（初始值）
    "text_cluster_gap": 0.08,  # 墨水高度相差小於這個比例的行歸同一群（初始值）
    "text_same_core": 0.1,  # 核心高度（拉丁字母的 x 高度）相差在這個比例（對數）內的行群當成同一個字級（初始值）
    "text_min_ink_px": 12.0,  # 內文墨水高度至少幾個像素（攤平後的頁面原解析度）才用字的大小（初始值：1～2 像素的模糊在這以下會讓字級多估 20% 以上）
    "text_full_row_frac": 0.005,  # 一列的墨水量至少是最多那列的這個比例才算這一行的墨水高度（初始值；原本 3% 會漏掉下伸部）
    "text_ink_em_latin": 0.93,  # 拉丁文字一行的墨水高度（上伸部頂到下伸部底）÷ 字級（初始值；合成調參組的照片 Liberation Serif、Carlito 量得中位數 0.93）
    "text_ink_em_cjk": 0.96,  # 中日文一行的墨水高度（字身）÷ 字級（初始值；只用調參組的照片定：文泉驛正黑量得 0.96。
    # 2026-12-07 修正：以前取調參組與保留組的中間值 0.93，等於拿保留組調參（審查指出），改回只用調參組。其他字型可能差 ±5%，算在 text_meas_sigma 裡）
    "text_cjk_core_ratio": 0.8,  # 核心高度 ÷ 墨水高度 至少這個就當中日文（初始值；合成頁面：拉丁 0.50～0.75、中日文 0.88～1.0）
    "text_meas_sigma": 0.08,  # 字級換算的量測誤差（對數；字型差異 ±5%＋模糊與門檻）（初始值）
    "text_px_sigma": 1.5,  # 另加 這個像素 ÷ 墨水高度 的誤差（字小時像素取整的影響）（初始值）
    # 「字是直的」判斷（頁面轉了 90°、或直排）：在字的遮罩上比較「整列沒有墨水」與「整欄沒有墨水」的比例（橫排的字行與行之間有空白列）。
    # 整欄空白的比例比整列空白多這個量以上，就當成字是直的，不用字的大小（初始值；合成頁面：橫排 列 0.25～0.5、欄 0.0～0.1）
    "text_vertical_margin": 0.08,
    # 字級的「寬的成分」（2026-12-07 審查修正）：每種紙張都可能有大字（海報、公告、公文 16 pt、手寫字），也可能縮印成小字，
    # 這些情況字級跟紙張大小沒有固定關係。似然 =（1 − ε）× 該紙張的一般文件字級（下面的先驗）＋ ε × 在 [下限, 上限] pt 之間對數均勻。
    # 以前只有一般文件那一項，A4 上 20 pt 的手寫字會被當成「A6 上的 10 pt」而信心 0.8 以上猜 A6（審查的 108 張合成照片裡 A4 從 11/11 掉到 6/11）。
    # ε 是工程判斷（沒有真實照片統計），用調參組決定（見回報）。
    "text_broad_weight": 0.3,  # ε（初始值）
    "text_broad_range": [6.0, 48.0],  # 寬的成分的字級範圍（pt）（初始值）
    # 「軟的」線索（字的大小、字級格點、邊界：都是「一般文件大概長這樣」的統計推論，彼此相關、而且先驗沒有真實統計）的對數似然再乘這個（溫度的倒數），
    # 避免把不確定的推論說得很有把握（初始值；調參組上信心值最可靠的值，見回報）。物理量測（對焦距離、打孔、掃描 dpi）不乘。
    "soft_scale": 0.7,
    # 各種紙張的內文字級先驗（名稱去掉「直／橫」→ [中位數 pt, 對數標準差]）（初始值；**沒有來源、待真實統計**：是工程判斷，
    # 沒有任何真實照片或文件的字級統計；之後要用真實照片、或使用者在「這張紙是哪個尺寸？」按鈕上的選擇回填）：
    #   A4、Letter：常見文書軟體的預設內文字級在 10.5～12 pt 之間（例如英文版 Word 的 11 pt；中文版與新的預設字型 Aptos 的字級需查證）→ 11 pt、σ 0.16
    #   A5、B5：小冊子、講義、課本 → 10～10.5 pt；A6：便條、小卡 → 9 pt；
    #   A3、8 開：海報、放大影印、考卷 → 14 pt、σ 0.3（很寬）；B4：考卷 → 12 pt
    # 照這組先驗與照片的 A4 先驗權重 6 倍（page_size.photo_size_priors），預選的決策邊界（換算成「如果是 A4，內文是幾 pt」；乾淨頁面、
    # 只用字的大小）見 docs/architecture/README.md「照片的頁面尺寸」：只靠字的大小時，「如果是 A4」內文 6～32 pt 都預選 A4
    # （信心 0.44～0.70）；A5 要「如果是 A4」內文約 14 pt 以上（也就是 A5 上約 10 pt 以上）才排第二，A6 在 20～24 pt 排第二，
    # B5 最多排第二（11～13 pt），A5、A6、B5 都不會被預選。要預選它們只能靠物理量測（對焦距離、可信的掃描 dpi）。
    "text_size_priors": {
        "A4": [11.0, 0.16], "Letter": [11.0, 0.16], "Legal": [11.0, 0.18], "A5": [10.0, 0.16], "B5（JIS）": [10.5, 0.16],
        "16 開": [10.5, 0.16], "A6": [9.0, 0.2], "A3": [14.0, 0.3], "B4（JIS）": [12.0, 0.22], "8 開": [14.0, 0.3],
        "名片": [8.0, 0.25], "信用卡大小": [8.0, 0.25], "5×7 吋相片": [11.0, 0.3],
    },
    "text_doc_default": [11.0, 0.25],  # 先驗表沒列的文件尺寸（初始值）
    "text_slide_default": [20.0, 0.4],  # 簡報類（與 page_size 的 text_slide_pt 相同）
    # ---- (b) 字級格點 ----
    "grid_sizes": [8, 9, 10, 10.5, 11, 12, 14, 15, 16, 18, 20, 22, 24, 26, 28, 36, 42],  # 常用字級（含中文號數）
    "grid_sigma": 0.03,  # 字級落在格點附近的寬度（對數）（初始值）
    "grid_eps": 0.3,  # 不在格點上的機率（縮印、放大、自訂字級）（初始值）
    "grid_min_lines": 2,  # 第二種字級至少幾行（初始值）
    "grid_min_weight": 0.04,  # 或至少佔全部行長的這個比例（初始值）
    # ---- (c) 邊界 ----
    "margin_min_lines": 6,  # 至少幾行才量邊界（初始值）
    "margin_defaults_mm": [[25.4, 0.30], [31.75, 0.25], [19.05, 0.15], [12.7, 0.10], [20.0, 0.10], [15.0, 0.10]],  # 常見預設邊界（mm、相對權重）
    "margin_default_sigma": 0.08,  # 每個預設值的寬度（對數）（初始值）
    "margin_default_weight": 0.5,  # 預設值合計的權重；其餘是寬的對數常態（初始值）
    "margin_broad": [20.0, 0.5],  # 寬的對數常態（中位數 mm、對數標準差）（初始值）
    # ---- (d) 對焦距離 ----
    "focus_sigma": 0.25,  # SubjectDistance 推得頁寬的誤差（對數）（初始值；保守，需真機驗證）
    "focus_apple_sigma": 0.3,  # Apple FocusDistanceRange 的基本誤差（對數）（初始值）
    "focus_min_m": 0.05,  # 對焦距離合理範圍（公尺）
    "focus_max_m": 5.0,
    # 對焦距離是「錯的值」的機率（初始值）：EXIF 寫的距離可能不是到紙面（對焦在別處、相機寫的是估計值），範圍內但錯的值
    # 以前會把錯的尺寸推到信心 0.95 以上（審查：寫入 2.0 m → 推得紙寬 1351 mm，A3 信心 0.97）。似然 =（1 − ε）× 常態 ＋ ε × 對數均勻
    "focus_outlier": 0.25,
    "focus_outlier_range_mm": [40.0, 1500.0],  # 「錯的值」推得的頁寬範圍（mm，對數均勻）（初始值）
    # ---- (e) 打孔 ----
    "hole_band": 0.16,  # 在頁面四邊各取這個比例（佔頁寬）寬的帶狀區找孔（初始值）
    # 孔距（mm、權重）：ISO 838 兩孔 80 mm。美式三孔（相鄰 4¼ 吋 = 108 mm）偵測時找的是「對稱於邊中點的一對」，
    # 會是外側兩孔（8½ 吋 = 215.9 mm），孔距 ÷ 孔徑（約 8 mm）≈ 27 超出偵測範圍，所以不列（初始值）
    "hole_spacings_mm": [[80.0, 1.0]],
    "hole_sigma": 0.025,  # 孔距推得頁寬的誤差（對數；±0.5 mm 公差＋量測）（初始值）
    # 找到的「孔」其實不是打孔的機率（初始值；2026-12-07 從 0.15 提高：真實照片裡有打孔的紙很少，偵測到的多半是誤判
    # （審查的 108 張合成照片誤判 2 張、實作者的 48 張誤判 1 張），陽性預測值不高）
    "hole_false_rate": 0.5,
    "hole_min_circularity": 0.85,  # 孔的圓度 4πA ÷ 周長² 至少這個（初始值；實心方塊約 0.785、圓約 0.9）
    "hole_max_fill": 1.1,  # 孔的面積最多是 π(直徑/2)² 的這個倍數（初始值；實心方塊是 1.27 倍）
    "hole_clear": 0.5,  # 孔的周圍（孔緣往外這個倍數的直徑）不能有別的墨水（打孔在邊界的空白處；項目符號、字旁邊一定有字）（初始值；
    # ISO 838 孔心離邊 12 mm、孔徑 6 mm，孔緣到 15 mm，0.5 倍＝再往外 3 mm：內文左邊界 18 mm 以內的頁面量不到孔）
    # ---- (f) 掃描 dpi ----
    "dpi_scanner_values": [150, 200, 240, 300, 400, 600, 1200],
    "dpi_sigma": 0.015,
    "dpi_match_rel": 0.015,  # dpi 推得的頁寬和某個規格相差在這之內才算可信（初始值）
    # ---- 合併 ----
    # 權重 0 的線索照量（記在摘要裡）但不計分。2026-12-07 審查修正：字級格點、邊界、打孔在兩組獨立的合成照片上都沒有幫助
    # （實作者的保留組：只有字高 44.4%、加邊界 41.7%；審查的 108 張：只有字高前兩名 62.5%、全部 53.6%），先關掉（初始值），
    # 等真實照片驗證；打孔關掉時連量都不量（省時間）。
    "weights": {"text_size": 1.0, "font_grid": 0.0, "margin": 0.0, "focus": 1.0, "holes": 0.0, "dpi": 1.0},
}

SOFT_CUES = ("text_size", "font_grid", "margin")  # 乘 soft_scale 的線索


def _p(params: Optional[dict]) -> dict:
    p = dict(DEFAULT_PARAMS)
    if params:
        for k, v in params.items():
            if k == "weights" and isinstance(v, dict):
                p["weights"] = {**DEFAULT_PARAMS["weights"], **v}
            else:
                p[k] = v
    return p


def paper_key(name: str) -> str:
    """尺寸名稱 → 先驗表的鍵：去掉「直／橫」（例如「B5 直（JIS）」→「B5（JIS）」）。"""
    return re.sub(r"\s*[直橫]\s*", "", name).strip()


def _lognorm(x: float, mu: float, sig: float) -> float:
    """ln(x) 在 常態(ln mu, sig) 下的對數密度（以 ln x 為變數）。"""
    z = (math.log(x) - math.log(mu)) / sig
    return -0.5 * z * z - math.log(sig) - 0.5 * math.log(2 * math.pi)


def _logsumexp(v: list[float]) -> float:
    m = max(v)
    return m + math.log(sum(math.exp(x - m) for x in v))


@dataclass
class ScaleCues:
    """一頁的尺度線索（量測值）；loglik() 給某個候選尺寸的對數似然。像素都是量測影像（攤平後的頁面）的原始解析度。"""

    page_px: tuple[int, int] = (0, 0)
    n_lines: int = 0
    body_em_px: Optional[float] = None  # 內文的字級（em，像素）
    body_ink_px: Optional[float] = None  # 內文的墨水高度（像素）
    body_lines: int = 0
    body_core_ratio: Optional[float] = None  # 內文行的「核心高度 ÷ 墨水高度」（分辨拉丁與中日文）
    script: str = ""  # "latin"、"cjk"
    sizes_em_px: list[tuple[float, float, int]] = field(default_factory=list)  # 各字級群（em 像素、行長權重、行數），內文在第一個
    margin_frac: Optional[tuple[float, float]] = None  # 左、右邊界佔頁寬的比例
    focus: Optional[dict] = None  # {"width_mm": 推得的頁寬, "sigma": 對數誤差, "source": "SubjectDistance"…, "distance_m": …}
    holes: Optional[dict] = None  # {"spacing_frac": 孔距 ÷ 頁寬, "n": 孔數, "edge": "left"…, "diam_frac": 孔徑 ÷ 頁寬}
    dpi: Optional[dict] = None  # {"dpi": …, "width_pt": 推得的頁寬}
    dpi_rejected: Optional[dict] = None  # 不採用的掃描 dpi（推得的大小不是常見規格；②填）：{"dpi", "width_mm", "height_mm"}
    seconds: float = 0.0
    params: dict = field(default_factory=dict, repr=False)
    notes: list[str] = field(default_factory=list)

    # ------------------------------------------------------------------ 打分
    def informative(self) -> bool:
        """有沒有「會計分」的線索（權重 0 的線索只記錄、不算）。"""
        p = self.params or _p(None)
        wts = p["weights"]
        text = bool(self.body_em_px) and float(self.body_ink_px or 0.0) >= float(p["text_min_ink_px"]) and float(wts.get("text_size", 1.0)) > 0
        other = [(self.margin_frac, "margin"), (self.focus, "focus"), (self.holes, "holes"), (self.dpi, "dpi")]
        return text or any(x is not None and float(wts.get(k, 1.0)) > 0 for x, k in other)

    def parts(self, w_pt: float, h_pt: float, name: str, slide: bool) -> dict[str, float]:
        """各線索的對數似然（未乘權重）。沒有量到的線索不列。"""
        p = self.params or _p(None)
        out: dict[str, float] = {}
        pw = float(self.page_px[0]) if self.page_px and self.page_px[0] else 0.0
        if pw <= 0:
            return out
        if slide:
            pri_mu, pri_s = p["text_slide_default"]
        else:
            pri_mu, pri_s = p["text_size_priors"].get(paper_key(name), p["text_doc_default"])
        meas = math.hypot(float(p["text_meas_sigma"]), float(p["text_px_sigma"]) / max(self.body_ink_px or 1e9, 1.0))
        # 字太小（墨水高度不到 text_min_ink_px 像素）就不用字的大小：模糊會把字量大（解析度低的照片、離很遠拍的大張紙）
        text_ok = bool(self.body_em_px) and float(self.body_ink_px or 0.0) >= float(p["text_min_ink_px"])
        if text_ok:
            pt = self.body_em_px * w_pt / pw
            # 混合分布：（1 − ε）× 這種紙的一般文件字級 ＋ ε × 寬的成分（大字、手寫、縮印：字級跟紙張大小沒有固定關係）
            eps = float(p["text_broad_weight"])
            lo, hi = (float(v) for v in p["text_broad_range"])
            narrow = _lognorm(pt, float(pri_mu), math.hypot(float(pri_s), meas))
            broad = -math.log(math.log(hi / lo))
            if pt < lo or pt > hi:  # 範圍外平滑地變小（不要一刀切）
                broad += -0.5 * (math.log(pt / (lo if pt < lo else hi)) / 0.15) ** 2
            if eps <= 0:
                out["text_size"] = narrow
            else:
                out["text_size"] = _logsumexp([math.log(1 - eps) + narrow, math.log(eps) + broad]) if eps < 1 else broad
        if text_ok and len(self.sizes_em_px) >= 2:
            out["font_grid"] = self._grid(w_pt / pw, meas, p)
        if self.margin_frac is not None and not slide:
            # 只用左邊界：右邊界在不齊行（每行長短不一）的文件會量大，合成頁面的「齊行」內文右邊界也平均多 5～9 mm
            m_mm = max(self.margin_frac[0], 1e-4) * w_pt * MM_PER_PT
            comps = []
            dw = float(p["margin_default_weight"])
            tot = sum(float(wt) for _, wt in p["margin_defaults_mm"]) or 1.0
            for mm, wt in p["margin_defaults_mm"]:
                comps.append(math.log(dw * float(wt) / tot) + _lognorm(m_mm, float(mm), float(p["margin_default_sigma"])))
            bm, bs = p["margin_broad"]
            comps.append(math.log(1 - dw) + _lognorm(m_mm, float(bm), float(bs)))
            out["margin"] = _logsumexp(comps)
        if self.focus is not None:
            # 混合分布：（1 − ε）× 常態（對焦距離是對的）＋ ε × 對數均勻（錯的值：對焦在別處、估計值）
            eps = float(p["focus_outlier"])
            lo, hi = (float(v) for v in p["focus_outlier_range_mm"])
            good = _lognorm(w_pt * MM_PER_PT, float(self.focus["width_mm"]), float(self.focus["sigma"]))
            out["focus"] = _logsumexp([math.log(1 - eps) + good, math.log(eps) - math.log(math.log(hi / lo))]) if 0 < eps < 1 else good
        if self.holes is not None:
            sp_mm = float(self.holes["spacing_frac"]) * w_pt * MM_PER_PT
            fr = float(p["hole_false_rate"])
            tot = sum(float(wt) for _, wt in p["hole_spacings_mm"]) or 1.0
            comps = [math.log((1 - fr) * float(wt) / tot) + _lognorm(sp_mm, float(mm), float(p["hole_sigma"])) for mm, wt in p["hole_spacings_mm"]]
            comps.append(math.log(fr) - math.log(math.log(300.0 / 20.0)))  # 不是打孔：孔距在 20～300 mm 之間均勻（對數）
            out["holes"] = _logsumexp(comps)
        if self.dpi is not None:
            out["dpi"] = _lognorm(w_pt, float(self.dpi["width_pt"]), float(p["dpi_sigma"]))
        return out

    def loglik(self, w_pt: float, h_pt: float, name: str, slide: bool) -> tuple[float, list[str]]:
        """候選尺寸（寬、高 pt、名稱、是不是簡報類）的對數似然（依權重合併）與白話說明。"""
        p = self.params or _p(None)
        wts = p["weights"]
        parts = {k: v for k, v in self.parts(w_pt, h_pt, name, slide).items() if float(wts.get(k, 1.0)) > 0}
        soft = float(p["soft_scale"])
        total = sum(float(wts.get(k, 1.0)) * v * (soft if k in SOFT_CUES else 1.0) for k, v in parts.items())
        why = []
        pw = float(self.page_px[0]) if self.page_px and self.page_px[0] else 0.0
        if "text_size" in parts and pw:
            why.append(f"內文字高換算成這個尺寸是 {self.body_em_px * w_pt / pw:.1f} pt")
        if "margin" in parts and pw:
            why.append(f"左邊界約 {self.margin_frac[0] * w_pt * MM_PER_PT:.0f} mm")
        if "focus" in parts:
            why.append(f"依對焦距離推得紙寬約 {self.focus['width_mm']:.0f} mm")
        if "holes" in parts:
            why.append(f"打孔的孔距換算成 {float(self.holes['spacing_frac']) * w_pt * MM_PER_PT:.0f} mm（標準 80 mm）")
        if "dpi" in parts:
            why.append(f"掃描 {self.dpi['dpi']:g} dpi 推得頁寬 {self.dpi['width_pt'] * MM_PER_PT:.0f} mm")
        return total, why

    def _grid(self, pt_per_px: float, meas: float, p: dict) -> float:
        """字級格點：全部字級群同時落在常用字級上的對數似然（積分掉共同的換算誤差 k）。"""
        grid = np.log(np.asarray(p["grid_sizes"], dtype=np.float64))
        sg, eps = float(p["grid_sigma"]), float(p["grid_eps"])
        lo, hi = math.log(5.0), math.log(72.0)
        ks = np.linspace(-3 * meas, 3 * meas, 31)
        wk = np.exp(-0.5 * (ks / meas) ** 2)
        wk /= wk.sum()
        acc = np.zeros_like(ks)
        for em, _, _ in self.sizes_em_px:
            x = math.log(em * pt_per_px) + ks  # 各 k 下的 ln pt
            d = x[:, None] - grid[None, :]
            on = np.exp(-0.5 * (d / sg) ** 2).sum(axis=1) / (sg * math.sqrt(2 * math.pi) * len(grid))
            acc += np.log((1 - eps) * on + eps / (hi - lo))
        m = float(acc.max())
        return m + math.log(float(np.sum(wk * np.exp(acc - m))))

    def summary(self) -> dict:
        """給 PageSpec 與回報的摘要（只有數字，不含影像內容）。"""
        out: dict[str, Any] = {"seconds": round(self.seconds, 3), "lines": self.n_lines}
        if self.body_em_px:
            out["body_em_frac"] = round(self.body_em_px / max(self.page_px[0], 1), 5)
            out["body_ink_px"] = round(float(self.body_ink_px or 0.0), 1)
            out["body_lines"] = self.body_lines
            out["script"] = self.script
        if len(self.sizes_em_px) >= 2:
            out["size_ratios"] = [round(e / self.sizes_em_px[0][0], 3) for e, _, _ in self.sizes_em_px[1:4]]
        if self.margin_frac:
            out["margin_frac"] = [round(v, 4) for v in self.margin_frac]
        if self.focus:
            out["focus"] = {k: (round(v, 4) if isinstance(v, float) else v) for k, v in self.focus.items()}
        if self.holes:
            out["holes"] = {k: (round(v, 4) if isinstance(v, float) else v) for k, v in self.holes.items()}
        if self.dpi:
            out["dpi"] = {k: (round(v, 2) if isinstance(v, float) else v) for k, v in self.dpi.items()}
        if getattr(self, "dpi_rejected", None):
            out["dpi_rejected"] = dict(self.dpi_rejected)
        if self.notes:
            out["notes"] = list(self.notes)[:4]
        return out


# ====================================================================== 量測


def measure(page: np.ndarray, params: Optional[dict] = None, *, exif_focus: Optional[dict] = None, dpi: Optional[float] = None,
            camera: bool = False) -> ScaleCues:
    """量一頁（攤平後的頁面影像，RGB 或灰階 uint8）的尺度線索。
    exif_focus：focus_from_exif() 的結果（已換算成頁寬 mm）；dpi：整張圖就是頁面時檔案標記的 dpi（camera 為 True 時不用）。"""
    import cv2

    t0 = time.perf_counter()
    p = _p(params)
    a = np.asarray(page)
    if a.ndim == 3:
        a = cv2.cvtColor(np.ascontiguousarray(a[..., :3]), cv2.COLOR_RGB2GRAY)
    H, W = a.shape[:2]
    cues = ScaleCues(page_px=(int(W), int(H)), params=p)
    if W >= 64 and H >= 64:
        try:
            _measure_text(a, cues, p)
        except Exception as e:  # noqa: BLE001 —— 量不到就沒有這個線索，不中斷②
            cues.notes.append(f"字的大小量不到（{type(e).__name__}）")
        if float(p["weights"].get("holes", 0.0)) > 0:  # 打孔預設關閉（權重 0）：不量，省時間
            try:
                _measure_holes(a, cues, p)
            except Exception as e:  # noqa: BLE001
                cues.notes.append(f"打孔量不到（{type(e).__name__}）")
    if exif_focus:
        cues.focus = dict(exif_focus)
    if dpi and not camera:
        d = float(dpi)
        if any(abs(d - v) < 0.5 for v in p["dpi_scanner_values"]):
            cues.dpi = {"dpi": d, "width_pt": W / d * 72.0}
    cues.seconds = time.perf_counter() - t0
    return cues


def _measure_text(gray: np.ndarray, cues: ScaleCues, p: dict) -> None:
    import cv2

    H, W = gray.shape[:2]
    s = min(1.0, float(p["text_work_width"]) / W)
    g = cv2.resize(gray, (max(16, int(round(W * s))), max(16, int(round(H * s)))), interpolation=cv2.INTER_AREA) if s < 1 else gray
    gh, gw = g.shape[:2]
    k = max(15, int(round(gw / 25)) | 1)
    bh = cv2.morphologyEx(g, cv2.MORPH_BLACKHAT, cv2.getStructuringElement(cv2.MORPH_RECT, (k, k)))
    if int(bh.max()) < 25:
        return
    thr, _ = cv2.threshold(bh, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    mask = (bh >= max(float(thr), 20.0)).astype(np.uint8)
    n, lab, st, _ = cv2.connectedComponentsWithStats(mask, connectivity=8)
    if n <= 1:
        return
    x, y, w, h, area = st[1:, 0], st[1:, 1], st[1:, 2], st[1:, 3], st[1:, 4]
    edge = max(2, int(0.005 * gw))
    keep = (h >= 2) & (area >= 4) & (h <= 0.15 * gw) & (w <= 0.6 * gw)
    keep &= ~((w > 15 * h) & (h <= max(3, 0.004 * gw)))  # 橫線（表格線、底線）
    keep &= ~((h > 15 * w) & (w <= max(3, 0.004 * gw)))  # 直線
    keep &= ~((h > 0.03 * gw) & (area > 0.8 * w * h))  # 大色塊
    keep &= (x > edge) & (y > edge) & (x + w < gw - edge) & (y + h < gh - edge)  # 碰到頁邊（攤平時帶進來的桌面）
    lut = np.zeros(n, np.uint8)
    lut[1:][keep] = 1
    clean = lut[lab]
    if int(keep.sum()) < 6:
        return
    vert = _text_vertical(clean, p)
    if vert is not None:
        # 字是直的（頁面轉了 90°、或直排）：底下的量法是一行一行橫著量的，量到的是亂的（審查：A4 兩欄頁轉 90° 字高 −27%、被當成中文），不用
        cues.notes.append(f"字看起來是直的（整欄空白 {vert[1]:.2f}、整列空白 {vert[0]:.2f}），不用字的大小")
        return
    kx = max(3, int(round(0.012 * gw)))
    closed = cv2.morphologyEx(clean, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_RECT, (kx, 1)))
    m2, lab2, st2, _ = cv2.connectedComponentsWithStats(closed, connectivity=8)
    centers_x = (x + w / 2)[keep]
    centers_y = (y + h / 2)[keep]
    lines = []
    for j in range(1, m2):
        bx, by, bw, bhh = (int(v) for v in st2[j, :4])
        if bw < 6 or bhh < 3:
            continue
        # 只算這一行自己的墨水（框裡也可能有上一行的下伸部伸進來）
        sub = (lab2[by:by + bhh, bx:bx + bw] == j) & (clean[by:by + bhh, bx:bx + bw] > 0)
        rows = sub.sum(axis=1).astype(np.float64)
        if rows.max() <= 0:
            continue
        # 墨水高度：只要有墨水的列都算（下伸部 g、p、q、y 在一行裡只有幾個字，那幾列的墨水量常不到最多那列的 3%，
        # 門檻高了會把整行當成沒有下伸部，字級少估約 20%）
        full_idx = np.where(rows >= max(1.0, float(p["text_full_row_frac"]) * rows.max()))[0]
        core_idx = np.where(rows >= 0.35 * rows.max())[0]
        full = float(full_idx[-1] - full_idx[0] + 1)
        core = float(core_idx[-1] - core_idx[0] + 1)
        if bw < 2.5 * full or full < 3:
            continue
        inside = int(np.sum((centers_x >= bx) & (centers_x < bx + bw) & (centers_y >= by) & (centers_y < by + bhh)))
        if inside < 3:
            continue
        lines.append((full, core, float(bw), float(bx), float(bx + bw)))
    cues.n_lines = len(lines)
    if not lines:
        return
    arr = np.array(lines)
    # 依墨水高度分群（對數空間相鄰差 < text_cluster_gap 同群）
    order = np.argsort(arr[:, 0])
    logs = np.log(arr[order, 0])
    groups: list[list[int]] = [[int(order[0])]]
    for i in range(1, len(order)):
        if logs[i] - logs[i - 1] <= float(p["text_cluster_gap"]):
            groups[-1].append(int(order[i]))
        else:
            groups.append([int(order[i])])
    total_w = float(arr[:, 2].sum())
    info = []
    for gi in groups:
        sub = arr[gi]
        o = np.argsort(sub[:, 0])
        cw = np.cumsum(sub[o, 2])
        med = float(sub[o, 0][np.searchsorted(cw, cw[-1] / 2)])  # 依行長加權的中位數
        ratio = float(np.median(sub[:, 1] / sub[:, 0]))
        info.append({"ink": med, "w": float(sub[:, 2].sum()), "n": len(gi), "ratio": ratio, "core": float(np.median(sub[:, 1]))})
    cands = [g for g in info if g["n"] >= int(p["text_min_lines"])]
    if not cands:
        return
    body = max(cands, key=lambda g: g["w"])
    # 同一個字級、只是有沒有下伸部（拉丁字母的行沒有 g、p、q、y 時墨水高度約少 20%）：核心高度（x 高度）相同的群是同一個字級。
    # 內文用其中墨水最高的那群（有下伸部的行才是完整的上伸部到下伸部），其餘的不當成另一種字級（不進字級格點）。
    gap = float(p["text_same_core"])
    same = [g for g in info if g is not body and abs(math.log(max(g["core"], 1e-6) / max(body["core"], 1e-6))) <= gap
            and (g["n"] >= 2 or g["w"] >= 0.1 * body["w"])]
    taller = [g for g in same if g["ink"] > body["ink"] and g["ratio"] < float(p["text_cjk_core_ratio"])]
    if taller and body["ratio"] < float(p["text_cjk_core_ratio"]):
        top = max(taller, key=lambda g: g["ink"])
        body = {**top, "w": top["w"] + body["w"] + sum(g["w"] for g in same if g is not top), "n": top["n"] + body["n"] + sum(g["n"] for g in same if g is not top)}
    same_ids = {id(g) for g in same}
    cjk = body["ratio"] >= float(p["text_cjk_core_ratio"])
    ink_em = float(p["text_ink_em_cjk"] if cjk else p["text_ink_em_latin"])
    cues.script = "cjk" if cjk else "latin"
    cues.body_core_ratio = body["ratio"]
    cues.body_ink_px = body["ink"] / s
    cues.body_em_px = body["ink"] / ink_em / s
    cues.body_lines = body["n"]
    others = [g for g in info if g is not body and id(g) not in same_ids and g["ink"] != body["ink"]
              and (g["n"] >= int(p["grid_min_lines"]) or g["w"] >= float(p["grid_min_weight"]) * total_w)]
    others.sort(key=lambda g: -g["w"])
    cues.sizes_em_px = [(cues.body_em_px, body["w"] / total_w, body["n"])]
    for g in others[:4]:
        cjk_g = g["ratio"] >= float(p["text_cjk_core_ratio"])
        cues.sizes_em_px.append((g["ink"] / float(p["text_ink_em_cjk"] if cjk_g else p["text_ink_em_latin"]) / s, g["w"] / total_w, g["n"]))
    if len(lines) >= int(p["margin_min_lines"]):
        left = float(np.percentile(arr[:, 3], 10)) / gw
        right = 1.0 - float(np.percentile(arr[:, 4], 90)) / gw
        if 0.0 < left < 0.45 and 0.0 < right < 0.45:
            cues.margin_frac = (left, right)


def _text_vertical(clean: np.ndarray, p: dict) -> Optional[tuple[float, float]]:
    """字是不是直的（頁面轉了 90°、或直排）。橫排的字：行與行之間有整列空白（直條裡量），整欄空白很少（同一條橫帶裡有好幾行，
    字與字的空隙很少剛好對齊）；直的字相反。在字的範圍裡切 4 條直條、4 條橫帶，各量「空白列（欄）佔的比例」取中位數。
    是直的就回傳（空白列比例、空白欄比例），不是就 None。"""
    ys, xs = np.nonzero(clean)
    if ys.size < 200:
        return None
    y0, y1 = (int(v) for v in np.percentile(ys, [1, 99]))
    x0, x1 = (int(v) for v in np.percentile(xs, [1, 99]))
    sub = clean[y0:y1 + 1, x0:x1 + 1]
    if sub.shape[0] < 30 or sub.shape[1] < 30:
        return None

    def empty_frac(m: np.ndarray) -> float:
        """m 切成 4 條直條，各條的逐列墨水量，在這條自己的墨水範圍裡「整列沒墨水」的比例（中位數）。"""
        fr = []
        edges = np.linspace(0, m.shape[1], 5).astype(int)
        for i in range(4):
            prof = m[:, edges[i]:edges[i + 1]].sum(axis=1)
            nz = np.nonzero(prof)[0]
            if nz.size < 10:
                continue
            fr.append(float(np.mean(prof[nz[0]:nz[-1] + 1] == 0)))
        return float(np.median(fr)) if fr else 0.0

    rows, cols = empty_frac(sub), empty_frac(sub.T)
    if cols > rows + float(p["text_vertical_margin"]) and cols > 0.15:
        return rows, cols
    return None


def _measure_holes(gray: np.ndarray, cues: ScaleCues, p: dict) -> None:
    """頁面四邊的帶狀區找打孔（和紙不同色的圓，成對、等距、對稱於邊的中點）。找到就記下孔距佔頁寬的比例。"""
    import cv2

    H, W = gray.shape[:2]
    s = min(1.0, 1000.0 / W)
    g = cv2.resize(gray, (max(16, int(round(W * s))), max(16, int(round(H * s)))), interpolation=cv2.INTER_AREA) if s < 1 else gray
    gh, gw = g.shape[:2]
    band = max(8, int(round(float(p["hole_band"]) * gw)))
    paper = float(np.percentile(g, 75))
    best = None
    for edge in ("left", "right", "top", "bottom"):
        if edge == "left":
            strip = g[:, :band]
        elif edge == "right":
            strip = g[:, gw - band:]
        elif edge == "top":
            strip = g[:band, :]
        else:
            strip = g[gh - band:, :]
        diff = np.abs(strip.astype(np.float32) - paper)
        m = (diff >= 35).astype(np.uint8)
        m = cv2.morphologyEx(m, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
        n, lab, st, cen = cv2.connectedComponentsWithStats(m, connectivity=8)
        blobs = []
        for j in range(1, n):
            bx, by, bw, bhh, area = (int(v) for v in st[j])
            d = (bw + bhh) / 2.0
            if not (0.012 * gw <= d <= 0.07 * gw) or not (0.75 <= bw / max(bhh, 1) <= 1.33):
                continue
            disk = math.pi * (d / 2) ** 2
            if area < 0.7 * disk or area > float(p["hole_max_fill"]) * disk:  # 實心方塊的面積是圓的 1.27 倍
                continue
            comp = (lab[by:by + bhh, bx:bx + bw] == j).astype(np.uint8)
            cnts, _ = cv2.findContours(comp, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
            per = sum(cv2.arcLength(cc, True) for cc in cnts)
            if per <= 0 or 4 * math.pi * area / per ** 2 < float(p["hole_min_circularity"]):  # 圓度：方塊、字塊不是孔
                continue
            # 孔在邊界的空白處：孔緣往外 hole_clear 倍直徑內不能有別的墨水（項目符號「●」、字旁邊一定有字）
            r = int(math.ceil(float(p["hole_clear"]) * d)) + 1
            ry0, ry1, rx0, rx1 = max(0, by - r), min(m.shape[0], by + bhh + r), max(0, bx - r), min(m.shape[1], bx + bw + r)
            ring = lab[ry0:ry1, rx0:rx1]
            if np.any((ring != 0) & (ring != j)):
                continue
            cx, cy = float(cen[j][0]), float(cen[j][1])
            # 離邊距離（沿邊的法向）與沿邊的位置
            if edge == "left":
                dist, along, L = cx, cy, gh
            elif edge == "right":
                dist, along, L = band - cx, cy, gh
            elif edge == "top":
                dist, along, L = cy, cx, gw
            else:
                dist, along, L = band - cy, cx, gw
            if not (1.2 * d <= dist <= 3.2 * d):
                continue
            blobs.append((along, dist, d, L))
        blobs.sort()
        for i in range(len(blobs)):
            for j in range(i + 1, len(blobs)):
                a1, d1, s1, L = blobs[i]
                a2, d2, s2, _ = blobs[j]
                dd = (s1 + s2) / 2
                sp = a2 - a1
                if abs(d1 - d2) > 0.5 * dd or abs(s1 - s2) > 0.3 * dd or not (9 * dd <= sp <= 20 * dd):
                    continue
                mid = (a1 + a2) / 2
                if abs(mid - L / 2) > 0.06 * L:
                    continue
                # 同一欄裡還有別的同樣大小的圓、而且比孔距近（例如清單的項目符號「●」一個接一個）→ 不是打孔
                # （ISO 838 的四孔是等距 80 mm，第三、四個孔在孔距之外，不受影響）
                crowd = False
                for k2 in range(len(blobs)):
                    if k2 in (i, j):
                        continue
                    a3, d3, s3, _ = blobs[k2]
                    if abs(s3 - dd) <= 0.3 * dd and abs(d3 - (d1 + d2) / 2) <= 0.5 * dd:
                        if min(abs(a3 - a1), abs(a3 - a2)) < 0.6 * sp or a1 < a3 < a2:
                            crowd = True
                            break
                if crowd:
                    continue
                score = abs(mid - L / 2) / L + abs(d1 - d2) / dd
                if best is None or score < best[0]:
                    best = (score, sp / gw, dd / gw, edge)
    if best is not None:
        cues.holes = {"spacing_frac": float(best[1]), "diam_frac": float(best[2]), "edge": best[3], "n": 2}


# ====================================================================== EXIF：對焦距離


def read_focus_exif(im: Any) -> Optional[dict]:
    """照片 EXIF 的對焦距離（公尺）：SubjectDistance（0x9206）；Apple MakerNote 的 FocusDistanceRange（0x000c，兩個值）。
    回傳 {"source": "SubjectDistance"｜"AppleFocusDistanceRange", "near_m", "far_m"}；沒有就 None。"""
    try:
        ex = im.getexif()
        sub = ex.get_ifd(0x8769)
    except Exception:  # noqa: BLE001
        return None
    v = sub.get(0x9206)
    try:
        if v is not None:
            d = float(v)
            if math.isfinite(d) and d > 0:
                return {"source": "SubjectDistance", "near_m": d, "far_m": d}
    except (TypeError, ValueError, ZeroDivisionError):
        pass
    mn = sub.get(0x927C)
    if isinstance(mn, (bytes, bytearray)):
        rng = _apple_focus_range(bytes(mn))
        if rng is not None:
            return {"source": "AppleFocusDistanceRange", "near_m": min(rng), "far_m": max(rng)}
    return None


def _apple_focus_range(mn: bytes) -> Optional[tuple[float, float]]:
    """Apple MakerNote（"Apple iOS\\0"、版本 2 位元組、位元組序 "MM"／"II"、IFD 從第 14 位元組開始，偏移以 MakerNote 起點為準；
    ExifTool MakerNotes.pm 的 MakerNoteApple）裡 0x000c FocusDistanceRange（rational64s × 2，公尺）。"""
    import struct

    if not mn.startswith(b"Apple iOS\x00") or len(mn) < 16:
        return None
    bo = mn[12:14]
    e = ">" if bo == b"MM" else ("<" if bo == b"II" else None)
    if e is None:
        return None
    off = 14
    try:
        (cnt,) = struct.unpack_from(e + "H", mn, off)
        for i in range(min(cnt, 200)):
            tag, typ, count, val = struct.unpack_from(e + "HHII", mn, off + 2 + 12 * i)
            if tag == 0x000C and typ in (5, 10) and count == 2:
                fmt = e + ("iiii" if typ == 10 else "IIII")
                n1, d1, n2, d2 = struct.unpack_from(fmt, mn, val)
                if d1 and d2:
                    a, b = abs(n1 / d1), abs(n2 / d2)
                    if a > 0 and b > 0:
                        return a, b
    except struct.error:
        return None
    return None


def focus_width_mm(focus: dict, corners: np.ndarray, size: tuple[int, int], focal_px: float, aspect: float,
                   params: Optional[dict] = None) -> Optional[dict]:
    """由對焦距離推頁寬（mm）。corners：頁面四角（來源影像像素，左上、右上、右下、左下）；size：來源影像寬高；
    focal_px：焦距（像素，主點在中央）；aspect：頁面長寬比（高 ÷ 寬）。推導見模組說明 (d)。"""
    p = _p(params)
    near, far = float(focus["near_m"]), float(focus["far_m"])
    d = math.sqrt(near * far)
    if not (float(p["focus_min_m"]) <= d <= float(p["focus_max_m"])) or focal_px <= 0:
        return None
    import cv2

    W, H = size
    src = np.array([[0, 0], [1, 0], [1, aspect], [0, aspect]], np.float32)
    Hm = cv2.getPerspectiveTransform(src, np.asarray(corners, np.float32))
    K = np.array([[focal_px, 0, W / 2.0], [0, focal_px, H / 2.0], [0, 0, 1.0]])
    M = np.linalg.inv(K) @ Hm
    sc = (np.linalg.norm(M[:, 0]) + np.linalg.norm(M[:, 1])) / 2.0
    if sc <= 0:
        return None
    r1, r2, t = M[:, 0] / sc, M[:, 1] / sc, M[:, 2] / sc
    if t[2] < 0:
        r1, r2, t = -r1, -r2, -t
    nrm = np.cross(r1, r2)
    if abs(nrm[2]) < 1e-6:
        return None
    z = float(nrm @ t / nrm[2])  # 光軸打到紙面的深度（頁寬為單位）
    if not (z > 0 and math.isfinite(z)):
        return None
    width_mm = d * 1000.0 / z
    if focus["source"] == "SubjectDistance":
        sig = float(p["focus_sigma"])
    else:
        sig = math.hypot(float(p["focus_apple_sigma"]), 0.5 * math.log(max(far, 1e-9) / max(near, 1e-9)))
    return {"width_mm": float(width_mm), "sigma": float(sig), "source": focus["source"], "distance_m": float(d), "depth_page_widths": z}

"""尺寸判斷（②頁面用）：由長寬比與尺度線索，在規格表中排出頁面尺寸的候選清單。

做法（貝氏比較，信心值就是後驗機率）
    1. 規格表整理：sizes 是「名稱 → (寬 pt, 高 pt)」。規格表沒有的另一方向（例如只有「A5 直」）自動補上旋轉版
       （add_rotated）。長寬比（高 ÷ 寬）相對差在 family_tol 之內的尺寸歸為同一個「家族」
       （例如 A3 直、A4 直、A5 直都是 √2 直式）。
    2. 長寬比似然：以對數比的常態分布 exp(−½ (ln(r量/r規) / σ)²)，σ 是長寬比的相對誤差
       （hints["aspect_error"] 為絕對誤差，例如 PageQuad.aspect.error；沒有就用預設值，下限 aspect_sigma_floor）。
    3. 尺度似然（只在家族內分大小；有哪些線索就用哪些，都沒有時同家族各尺寸的似然相同）：
       - dpi：hints["page_px"]（頁面的像素寬高）與 hints["dpi"]（可信的檔案標記，例如掃描器寫入）
         推得頁寬 pt，與候選的寬比較（σ = dpi_sigma）。
       - 字級：hints["text_px"]（內文字級的 em 像素大小，可給一串量測值，取中位數）與 page_px，
         推得每個候選尺寸下的內文 pt，再用內文字級的先驗（文件約 10.5 pt、簡報約 20 pt，對數常態）評分。
         這是弱線索：A4 與 A5 只差 √2 倍，先驗分布的寬度與之相當，所以只會「偏向」不會「確定」。
    4. 先驗：每個家族相同，家族內平分（size_priors 可另給權重）；另有「非標準尺寸」假設，
       其似然是常數 exp(−½ k²)（相當於「差 k 個 σ」），先驗 p_nonstandard_prior。
    5. 後驗 = 先驗 × 長寬比似然 × 尺度似然，正規化（含非標準假設）。所以候選信心值的總和 = 1 − P(非標準)。
    judge() 依後驗把結果分成三種：
       "clear"（遙遙領先）、"ambiguous"（前兩名接近，應請使用者選）、"nonstandard"（都不符）。

    單張照片的絕對尺度不可觀測：沒有 dpi、字級線索時，同家族各尺寸的信心值相同，judge() 會回報 ambiguous
    （家族本身可能是 clear，另以 family_verdict 回報）。

照片用的決定（decide()；②照片路線）
    - 先驗改成「每個尺寸各自的權重」（prior_mode="size"、photo_size_priors）：照片裡的文件最常見 A4、其次 Letter；
      簡報轉成直式（規格表沒有、由旋轉補上的）很少見，權重乘 rotated_slide_prior。以前每個家族先驗相同、家族內平分，
      所以「4:3 簡報 直」（家族只有它一個）會贏過長寬比更接近、卻要和 A3、A5 平分的 A4。
    - 長寬比誤差是「窄＋寬」的混合（hints 的 aspect_error、aspect_error_wide、wide_weight）：多半的照片透視反推很準，
      少數（被裁切過的照片、彎曲的紙）會偏好幾 %；用對數空間的機率密度比較，非標準尺寸的密度是 1 ÷ nonstandard_log_range。
    - 先選家族、再選家族裡的大小：家族信心值夠高（snap_min_conf）而且相差在「量測誤差容許範圍」內就吸附成標準尺寸，
      沒有尺度線索時選先驗最高的（A4、Letter）。容許範圍 = min(snap_max_rel, snap_max_sigma × 窄的誤差)：
      平的紙量得很準（窄的誤差約 0.5%），所以只差 1.5% 以內才吸附；差 2%（例如 16 開與 A4）就不硬套。
      寬的誤差成分只用來排候選（被裁切過的照片可能偏好幾 %），不用來放寬吸附。
    - 結果有四種（verdict）：snapped（吸附）；ambiguous（幾個規格都在容許範圍內、沒有一個家族夠高，或容許範圍內另一個
      家族也有一定的信心值：先用其中長寬比最接近的那個規格，信心值低，請使用者選）；near（最接近的規格超出容許範圍、或上游說四角不可靠 allow_snap=False：
      不吸附，長寬比照量的，大小照最接近的規格的長邊，請使用者確認）；nonstandard（不像任何規格）。
    - 行距（measure_line_pitch）可當弱的尺度線索（hints["line_pitch_px"]），②預設不開（見 default.toml size_use_line_pitch）。
    - 規格表沒列的另一方向（例如照片專用的「16 開 直」補上的「16 開 橫」）：先驗是原方向的權重 × rotated_doc_prior。

已知限制
    - 字級先驗是通用值：海報、名片、大字報的內文字級遠大於文件，字級線索會把它推向小尺寸。
      已知文件類型時，上游可用 params 換先驗。
    - dpi 標記只在掃描檔可信；截圖與照片的 dpi 標記多半是 72／96／144 等無意義的值，上游不要傳。
    - 規格家族的命名只認得 ISO A、Letter、4:3、16:9、16:10 等常見比例，其他以長寬比數字命名。
    - 照片分不出 A3、A4、A5、A6、B5、B4（長寬比幾乎相同，只差大小）：沒有尺度線索時一律先用 A4（信心值因此不高），
      請使用者確認；行距線索翻不過這個先驗。A5 與 A4 的長寬比其實差 0.33%（規格的捨入），但小於照片的量測誤差，不拿來分。
    - 先驗權重是依「台灣的文件以 A4 為主」設的初始值，沒有真實照片統計。

可單獨升級的點
    - 字級先驗可改用真實樣本統計（依文件類型分開）。
    - 加入其他尺度線索（例如照片 EXIF 的對焦距離、畫面中已知尺寸的物體），在 _scale_likelihood() 加一項即可。
"""

from __future__ import annotations

import math
from typing import Optional

import numpy as np

from .types import SizeCandidate

DEFAULT_PARAMS: dict = {
    # ---- 長寬比 ----
    "aspect_sigma": 0.012,  # 沒有給長寬比誤差時的預設相對誤差（1σ，無單位；0.012 = 1.2%）
    "aspect_sigma_floor": 0.003,  # 長寬比相對誤差的下限（截圖像素取整、規格本身的捨入）
    "family_tol": 0.004,  # 長寬比相對差在這之內的尺寸歸同一家族
    "add_rotated": True,  # 規格表沒有的另一方向是否自動補上
    # ---- 非標準尺寸假設 ----
    "p_nonstandard_prior": 0.1,  # 非標準尺寸的先驗機率
    "nonstandard_k": 2.5,  # 非標準假設的似然 = exp(−½ k²)：長寬比差超過約 k 個 σ 時，非標準勝出
    # ---- 尺度線索 ----
    "dpi_sigma": 0.03,  # 由 dpi 標記推得頁寬的相對誤差（1σ）
    "text_doc_pt": 10.5,  # 文件內文字級的典型值（pt）
    "text_doc_log_sigma": 0.25,  # 文件內文字級的對數標準差（無單位）
    "text_slide_pt": 20.0,  # 簡報內文字級的典型值（pt）
    "text_slide_log_sigma": 0.4,  # 簡報內文字級的對數標準差
    "line_pitch_doc_pt": 15.0,  # 文件內文的行距（上一行基線到下一行基線，pt）典型值：10.5 pt 字 × 1.4 倍行高（初始值）
    "line_pitch_doc_log_sigma": 0.3,  # 文件行距的對數標準差（初始值）
    "line_pitch_slide_pt": 32.0,  # 簡報內文的行距典型值（pt）（初始值）
    "line_pitch_slide_log_sigma": 0.4,  # 簡報行距的對數標準差（初始值）
    "pitch_work_width": 1000,  # measure_line_pitch：量行距前縮到的寬度（像素）
    "pitch_strips": 6,  # measure_line_pitch：頁面中間切成幾條直條各量一次
    "pitch_min_corr": 0.3,  # measure_line_pitch：自相關峰值至少這個才算量到（初始值）
    "slide_keywords": ["簡報", "slide", "Slide", "螢幕", "screen"],  # 名稱含這些字的尺寸視為簡報類
    "slide_ratios": [16 / 9, 4 / 3, 16 / 10],  # 長寬比（長邊 ÷ 短邊）符合這些的尺寸也視為簡報類
    "size_priors": {},  # 各尺寸的先驗權重（名稱 → 倍數），預設全為 1
    # ---- 結果判定（judge）----
    "clear_min_conf": 0.6,  # 第一名信心值至少這個才算遙遙領先
    "clear_ratio": 3.0,  # 且至少是第二名的這個倍數
    "family_clear_min_conf": 0.6,  # 家族層級的遙遙領先門檻
    # ---- 照片用的先驗與吸附（decide()；prior_mode="size" 時才用，預設的 infer_size 行為不變）----
    "prior_mode": "family",  # "family"：每個家族先驗相同、家族內平分（預設）；"size"：每個尺寸依 size_priors 的權重（照片用）
    "photo_size_priors": {  # 照片裡的文件最可能是哪種尺寸（相對權重；規格表沒列的尺寸權重 1）（初始值：台灣的文件以 A4 為主）
        "A4 直": 6.0, "A4 橫": 3.0, "Letter 直": 4.0, "Letter 橫": 1.5, "A3 直": 1.0, "A3 橫": 1.0, "A5 直": 1.0, "A5 橫": 0.5,
        "16:9 簡報": 3.0, "4:3 簡報": 2.0, "16:10 簡報": 1.0,
    },
    "rotated_slide_prior": 0.15,  # 簡報的直式（規格表沒有、由旋轉補上的）在照片裡很少見：權重乘上這個（初始值）
    "rotated_doc_prior": 0.5,  # 非簡報的尺寸，規格表與 size_priors 都沒列的另一方向：權重是原方向的這個倍數（初始值）
    "p_nonstandard_photo": 0.15,  # decide()：非標準尺寸的先驗機率（初始值）
    "nonstandard_log_range": 1.2,  # decide()：非標準尺寸的長寬比在對數空間大約分布在多寬的範圍（密度 = 1 ÷ 此值；1.2 約是 1:1 到 1:3.3）（初始值）
    "snap_min_conf": 0.6,  # decide()：最可能的家族信心值至少這個才吸附到標準尺寸（初始值）
    "snap_max_rel": 0.10,  # decide()：量到的長寬比與標準相差超過這個比例就不吸附（不論信心值）（初始值）
    "snap_max_sigma": 3.0,  # decide()：與標準相差超過「窄的誤差」的這個倍數就不吸附（初始值；平的紙窄的誤差約 0.5% → 1.5%）
    "ambiguous_max_none": 0.5,  # decide()：沒有家族夠高時，「不是標準規格」的機率低於這個才當成幾個規格之間分不出來（初始值）
    "ambiguous_min_conf": 0.2,  # decide()：分不出來時，信心值至少這個的規格才考慮先用（取長寬比最接近的）（初始值）
    "ambiguous_alt_conf": 0.2,  # decide()：容許範圍內另一個家族的信心值至少這個，就不算吸附、算分不出來（初始值）
    # decide()：長寬比明顯更接近（比信心最高的規格近了「窄的誤差」以上）的規格，信心值只要到這個就也算「可能」：
    # 量得準、資料明顯偏向它，只是先驗比較低（初始值；實測 16 開紙沒 EXIF 時 16 開的後驗 0.19、A4 0.43，
    # 彎的 Legal 紙 Legal 0.16；0.2 會把它們漏掉，被先驗較高的 A4 或長寬比相近的名片蓋過）
    "ambiguous_closer_conf": 0.1,
    # decide()：挑「長寬比最接近」時，和最接近的相差不到 min(窄的誤差, 這個比例) 就算一樣近、改取信心值高的
    # （例：91 × 55 mm 的卡片量到 0.604，Legal 橫差 0.45%、名片差 0.73%，誤差 1.4% → 名片（信心值較高））。
    # 上限的原因：四角沒把握時窄的誤差會放大到 6%，不設上限又變成只看先驗（名片會被當成 16:10 簡報）。
    # （初始值；合成模擬 300 例：固定 0.5% 對 216、只用窄的誤差 222、上限 1.5% 222 且拉歪的最少）
    "closest_tie_rel": 0.015,
    "near_conf_scale": 0.25,  # decide()：near（最接近某規格但不吸附）時的信心值 = 此值 × 該規格家族的信心值（初始值）
    "default_long_pt": 841.89,  # decide()：非標準尺寸又沒有尺度線索時，長邊先假設成 A4 的長邊（pt）（初始值）
    # ---- 要不要請使用者確認（decide()；創辦人 2026-12-05 的決定：長寬比相同的尺寸一律請使用者確認）----
    "auto_accept": 0.6,  # 信心值低於這個就請使用者確認（與 [page] size_auto_accept 相同，②會傳進來）
    "trusted_share_min": 0.9,  # 有可信的絕對尺度（掃描 dpi）時，選中的規格在家族裡佔這個比例以上才不問（初始值）
    "choice_min_conf": 0.05,  # 家族只有一個規格時，給介面的按鈕另加信心值至少這個的候選（初始值）
    "choice_max": 4,  # 同上，按鈕最多幾個
}

_FAMILY_NAMES = [(math.sqrt(2.0), "ISO A"), (792.0 / 612.0, "Letter"), (16 / 9, "16:9"), (4 / 3, "4:3"), (16 / 10, "16:10"), (14 / 8.5, "Legal")]


def _p(params: dict | None) -> dict:
    p = dict(DEFAULT_PARAMS)
    if params:
        p.update(params)
    return p


def _rotated_name(name: str, w: float, h: float) -> str:
    if "直" in name:
        return name.replace("直", "橫")
    if "橫" in name:
        return name.replace("橫", "直")
    return f"{name} {'直' if h > w else '橫'}"  # w、h 是旋轉後的寬高


def _family_label(ratio_hw: float, tol: float) -> str:
    long_short = max(ratio_hw, 1 / ratio_hw)
    orient = "直" if ratio_hw > 1 + 1e-6 else ("橫" if ratio_hw < 1 - 1e-6 else "方")
    for r, nm in _FAMILY_NAMES:
        if abs(math.log(long_short / r)) <= max(tol, 0.004):
            return f"{nm} {orient}"
    return f"長寬比 {ratio_hw:.3f}"


def _is_slide(name: str, w: float, h: float, p: dict) -> bool:
    if any(k in name for k in p["slide_keywords"]):
        return True
    ls = max(w, h) / min(w, h)
    return any(abs(math.log(ls / r)) < 0.004 for r in p["slide_ratios"]) and w > h


def _expand(sizes: dict[str, tuple[float, float]], p: dict) -> list[dict]:
    items = []
    for name, (w, h) in sizes.items():
        items.append({"name": name, "w": float(w), "h": float(h), "rotated": False})
    if p["add_rotated"]:
        extra = []
        for it in items:
            w, h = it["h"], it["w"]
            if abs(w - h) < 0.5:
                continue
            if any(abs(o["w"] - w) < 0.5 and abs(o["h"] - h) < 0.5 for o in items + extra):
                continue
            extra.append({"name": _rotated_name(it["name"], w, h), "w": w, "h": h, "rotated": True, "from": it["name"]})
        items += extra
    for it in items:
        it["slide"] = _is_slide(it.get("from", it["name"]), max(it["w"], it["h"]), min(it["w"], it["h"]), p) if it["rotated"] else _is_slide(it["name"], it["w"], it["h"], p)
    # 家族：依長寬比分群（依長寬比排序後，和前一個相差在 family_tol 之內就同一群；單一連結）。
    # 以前是和「這一群的第一個」比，A6（1.4095）開頭的話 B4（1.4163）、A5（1.4189）會被切到另一群，
    # A5 就變成和 A4 對抗的「另一個家族」。ISO A、JIS B 都是 √2 的長方形、只差規格捨入到 mm（±0.34%），應該同一群。
    items.sort(key=lambda it: it["h"] / it["w"])
    fam_id, last = -1, None
    for it in items:
        r = it["h"] / it["w"]
        if last is None or abs(math.log(r / last)) > p["family_tol"]:
            fam_id += 1
        last = r
        it["family_id"] = fam_id
    for fid in range(fam_id + 1):
        mem = [it for it in items if it["family_id"] == fid]
        r = float(np.exp(np.mean([math.log(m["h"] / m["w"]) for m in mem])))
        lab = _family_label(r, p["family_tol"])
        for m in mem:
            m["family"] = lab
            m["family_size"] = len(mem)
    return items


def _scale_likelihood(it: dict, hints: dict, p: dict) -> tuple[float, list[str]]:
    """家族內分大小的尺度似然與說明（回傳對數似然，避免好幾個線索相乘後下溢）。
    hints["scale_cues"]（recognition/scale_cues.ScaleCues）：②照片路線量的尺度線索（字的大小、字級格點、邊界、對焦距離、打孔、
    掃描 dpi），由它自己算這個尺寸的對數似然與說明。"""
    logL = 0.0
    why = []
    page_px = hints.get("page_px")
    wpx = float(page_px[0]) if page_px is not None else None
    cues = hints.get("scale_cues")
    if cues is not None:
        lc, wc = cues.loglik(it["w"], it["h"], it.get("from", it["name"]), it["slide"])
        logL += lc
        why += wc
    dpi = hints.get("dpi")
    if dpi and wpx:
        sig = float(hints.get("dpi_sigma", p["dpi_sigma"]))
        implied = wpx / float(dpi) * 72.0
        z = math.log(implied / it["w"]) / sig
        logL += -0.5 * z * z
        why.append(f"依 {float(dpi):g} dpi 推得頁寬 {implied:.0f} pt，與本尺寸 {it['w']:.0f} pt 相差 {100 * (implied / it['w'] - 1):+.1f}%")
    tp = hints.get("text_px")
    if tp is not None and wpx:
        arr = np.atleast_1d(np.asarray(tp, dtype=np.float64))
        arr = arr[np.isfinite(arr) & (arr > 0)]
        if arr.size:
            med = float(np.median(arr))
            body_pt = med * it["w"] / wpx
            if it["slide"]:
                mu, sg, kind = p["text_slide_pt"], p["text_slide_log_sigma"], "簡報"
            else:
                mu, sg, kind = p["text_doc_pt"], p["text_doc_log_sigma"], "文件"
            z = math.log(body_pt / mu) / sg
            logL += -0.5 * z * z
            why.append(f"內文字級中位數 {med:.1f} px 換算為 {body_pt:.1f} pt（{kind}典型 {mu:g} pt）")
    lp = hints.get("line_pitch_px")
    if lp is not None and wpx:
        arr = np.atleast_1d(np.asarray(lp, dtype=np.float64))
        arr = arr[np.isfinite(arr) & (arr > 0)]
        if arr.size:
            med = float(np.median(arr))
            pitch_pt = med * it["w"] / wpx
            if it["slide"]:
                mu, sg, kind = p["line_pitch_slide_pt"], p["line_pitch_slide_log_sigma"], "簡報"
            else:
                mu, sg, kind = p["line_pitch_doc_pt"], p["line_pitch_doc_log_sigma"], "文件"
            z = math.log(pitch_pt / mu) / sg
            logL += -0.5 * z * z
            why.append(f"內文行距 {med:.1f} px 換算為 {pitch_pt:.1f} pt（{kind}典型 {mu:g} pt）")
    return logL, why


def infer_size(
    aspect_ratio: float,
    sizes: dict[str, tuple[float, float]],
    hints: dict | None = None,
    params: dict | None = None,
) -> list[SizeCandidate]:
    """依長寬比（高 ÷ 寬）與尺度線索排出尺寸候選，信心值（後驗機率）由高到低。

    hints 可用的鍵：
        aspect_error：長寬比的絕對誤差（1σ，例如 PageQuad.aspect.error）
        page_px：頁面的像素（寬, 高）——攤平後的影像尺寸或整張圖
        dpi：可信的 dpi 標記（掃描檔）；dpi_sigma：其相對誤差
        text_px：內文字級的 em 像素大小（一個數或一串量測值）
    候選信心值的總和 = 1 − P(非標準尺寸)；用 judge() 取得三種結果的判定。
    """
    p = _p(params)
    hints = dict(hints or {})
    a = float(aspect_ratio)
    if not (a > 0 and math.isfinite(a)):
        return []
    sig = p["aspect_sigma"]
    if hints.get("aspect_error") is not None:
        sig = float(hints["aspect_error"]) / a
    sig = max(sig, p["aspect_sigma_floor"])
    # 照片：長寬比誤差是「窄＋寬」兩種情況的混合（hints["aspect_error_wide"]、hints["wide_weight"]）：
    # 大部分照片的透視反推很準（窄），少數（被裁切過、紙彎曲）會偏好幾 %（寬）。這時用對數空間的機率密度比較，
    # 非標準假設的密度是 1 ÷ nonstandard_log_range（長寬比在這麼寬的範圍內都有可能）。
    sig_w = None
    q_w = 0.0
    if hints.get("aspect_error_wide") is not None:
        sig_w = max(float(hints["aspect_error_wide"]) / a, sig)
        q_w = float(np.clip(float(hints.get("wide_weight", 0.2)), 0.0, 1.0))

    def lik(d: float) -> float:
        if sig_w is None:
            return math.exp(-0.5 * (d / sig) ** 2)
        return (1 - q_w) / sig * math.exp(-0.5 * (d / sig) ** 2) + q_w / sig_w * math.exp(-0.5 * (d / sig_w) ** 2)

    lik0 = lik(0.0)
    items = _expand(sizes, p)
    n_fam = len({it["family_id"] for it in items})
    p_std = 1.0 - p["p_nonstandard_prior"]
    scale_any = bool((hints.get("dpi") or hints.get("text_px") is not None or hints.get("line_pitch_px") is not None) and hints.get("page_px") is not None)
    scale_any = scale_any or bool(hints.get("scale_cues") is not None and hints["scale_cues"].informative())
    if p["prior_mode"] == "size":
        sp = {**p["photo_size_priors"], **p["size_priors"]}  # size_priors 的同名項蓋過照片的預設先驗

        def _wt(it: dict) -> float:
            if it["name"] in sp:
                w = float(sp[it["name"]])
            elif it["rotated"] and not it["slide"] and it.get("from") in sp:
                w = float(sp[it["from"]]) * float(p["rotated_doc_prior"])  # 照片專用尺寸的另一方向
            else:
                w = 1.0
            return w * (float(p["rotated_slide_prior"]) if it["rotated"] and it["slide"] else 1.0)

        wts = {it["name"]: _wt(it) for it in items}
        w_tot = max(sum(wts.values()), 1e-12)
    rows = []
    for it in items:
        r = it["h"] / it["w"]
        d = math.log(a / r)
        z = d / sig
        La = lik(d)
        Ls, why = _scale_likelihood(it, hints, p)
        if p["prior_mode"] == "size":
            prior = p_std * wts[it["name"]] / w_tot
        else:
            prior = p_std / n_fam / it["family_size"] * float(p["size_priors"].get(it["name"], 1.0))
        rows.append({"it": it, "La": La, "Ls": Ls, "prior": prior, "z": z, "d": d, "why": why})
    # 非標準假設：似然常數；尺度似然取 1（非標準尺寸對尺度線索沒有預測）
    L_none = math.exp(-0.5 * p["nonstandard_k"] ** 2) if sig_w is None else 1.0 / float(p["nonstandard_log_range"])
    ev_none = p["p_nonstandard_prior"] * L_none
    ev = np.array([r["prior"] * r["La"] for r in rows])
    # 尺度似然只在家族內有意義（長寬比相同、只差大小）：每個家族的尺度似然除以「依先驗加權的平均」，
    # 家族的總證據因此不變，尺度線索只在家族裡重新分配（例如 A4 → A5），不改變家族之間（例如 A4 對 Letter）的比較。
    # 以對數計算（好幾個線索相乘時不會下溢）。
    fam_ids = np.array([r["it"]["family_id"] for r in rows])
    logls = np.array([r["Ls"] for r in rows], dtype=np.float64)
    priors = np.array([r["prior"] for r in rows], dtype=np.float64)
    for fid in set(fam_ids.tolist()):
        m = fam_ids == fid
        lm = logls[m]
        wm = np.maximum(priors[m], 1e-300)
        top = float(lm.max())
        logmean = top + math.log(float(np.sum(wm * np.exp(lm - top))) / float(np.sum(wm)))
        ev[m] = ev[m] * np.exp(lm - logmean)
    total = ev.sum() + ev_none
    post = ev / total if total > 0 else np.zeros_like(ev)
    out = []
    for r, c in zip(rows, post):
        it = r["it"]
        mates = [o["it"]["name"] for o in rows if o["it"]["family_id"] == it["family_id"] and o["it"]["name"] != it["name"]]
        err_txt = f"±{100 * sig:.1f}%" if sig_w is None else f"多半 ±{100 * sig:.1f}%，最多約 ±{100 * sig_w:.0f}%"
        parts = [f"長寬比 {a:.4f}（誤差 {err_txt}）與本尺寸 {it['h'] / it['w']:.4f} 相差 {100 * (math.exp(r['d']) - 1):+.2f}%（{abs(r['z']):.1f}σ）"]
        if mates:
            if r["why"]:
                parts += r["why"]
            else:
                parts.append(f"同家族還有 {'、'.join(mates)}，沒有絕對尺度線索（單張影像的實際大小不可觀測），無法區分")
        if it["rotated"]:
            parts.append(f"規格表沒有這個方向，由「{it['from']}」旋轉而得")
        out.append(
            SizeCandidate(
                name=it["name"],
                width_pt=it["w"],
                height_pt=it["h"],
                confidence=float(c),
                reason="；".join(parts),
                aspect_score=float(r["La"] / lik0),
                family=it["family"],
                scale_evidence=bool(scale_any and r["why"]),
            )
        )
    out.sort(key=lambda s: (-s.confidence, s.name))
    return out


def judge(candidates: list[SizeCandidate], params: dict | None = None) -> dict:
    """把 infer_size 的結果分成三種情況。

    回傳 {"verdict": "clear"｜"ambiguous"｜"nonstandard", "best": 名稱或 None, "p_nonstandard": 機率,
          "family": 第一名的家族, "family_confidence": 該家族的總信心值, "family_verdict": "clear"｜"ambiguous"｜"nonstandard",
          "scale_observable": 是否有尺度線索}
    """
    p = _p(params)
    if not candidates:
        return {"verdict": "nonstandard", "best": None, "p_nonstandard": 1.0, "family": None, "family_confidence": 0.0, "family_verdict": "nonstandard", "scale_observable": False}
    c = sorted(candidates, key=lambda s: -s.confidence)
    p_none = max(0.0, 1.0 - sum(s.confidence for s in c))
    fam: dict[str, float] = {}
    for s in c:
        fam[s.family] = fam.get(s.family, 0.0) + s.confidence
    fam_sorted = sorted(fam.items(), key=lambda kv: -kv[1])
    top_f, top_fc = fam_sorted[0]
    second_fc = fam_sorted[1][1] if len(fam_sorted) > 1 else 0.0
    best, second = c[0].confidence, (c[1].confidence if len(c) > 1 else 0.0)
    if p_none >= best and p_none >= top_fc:
        verdict = fam_verdict = "nonstandard"
    else:
        verdict = "clear" if (best >= p["clear_min_conf"] and best >= p["clear_ratio"] * max(second, p_none)) else "ambiguous"
        fam_verdict = "clear" if (top_fc >= p["family_clear_min_conf"] and top_fc >= p["clear_ratio"] * max(second_fc, p_none)) else "ambiguous"
    return {
        "verdict": verdict,
        "best": c[0].name if verdict != "nonstandard" else None,
        "p_nonstandard": float(p_none),
        "family": top_f,
        "family_confidence": float(top_fc),
        "family_verdict": fam_verdict,
        "scale_observable": any(s.scale_evidence for s in c),
    }


def decide(
    aspect_ratio: float,
    sizes: dict[str, tuple[float, float]],
    hints: dict | None = None,
    params: dict | None = None,
) -> dict:
    """照片用：決定頁面尺寸（見 _decide_core），另加「要不要請使用者確認」與給介面的按鈕清單（創辦人 2026-12-05 的決定）：

    confirm（要請使用者確認）：
        - 用了標準規格（snapped、ambiguous），而那個規格屬於「長寬比相同的家族」（家族裡有兩個以上的規格，例如 A3、A4、A5、A6、
          B4、B5）：照片量不出實際大小，不論信心值一律請使用者確認，預選最可能的那個（沒有尺度線索時是先驗最高的 A4）。
          例外：有可信的絕對尺度（hints["scale_trusted"]，例如整張圖就是頁面的掃描檔、dpi 是掃描器的常見值），
          而且家族裡選中的那個佔了 trusted_share_min 以上。使用者填的尺寸不經過這裡（②直接照用）。
        - 其他情況信心值低於 auto_accept 就要確認（near、nonstandard 一定要）。
    confirm_reason："same_shape"（長寬比相同、大小量不出來）、"low_confidence"（信心值低）、""（不必確認）。
    family_sizes：選中規格的家族成員（依信心值由高到低；第一個是選中的），每個是 SizeCandidate。
    choices：給介面的按鈕（第一個是預選）：同家族有兩個以上時就是 family_sizes；否則是選中（或最接近）的規格加上其他信心值
        至少 choice_min_conf 的候選（最多 choice_max 個）。
    work_aspect：工作影像要攤平成的長寬比（只在用了標準規格時）：家族成員長寬比的幾何平均（ISO A、JIS B 就是 √2）。
        同一個家族的規格只差捨入到 mm（A5 比 √2 長 0.33%、A6 短 0.34%），工作影像用同一個長寬比，
        使用者在家族裡改選（A4 → A5）時工作影像不變、不必重跑③辨識；頁面的長寬比（aspect）仍用選中規格的確切值。
    """
    p = _p(params)
    out = _decide_core(aspect_ratio, sizes, hints, params)
    hp = dict(hints or {})
    cands_all: list[SizeCandidate] = out.pop("_all", None) or list(out.get("candidates") or [])
    accept = float(p["auto_accept"])
    out["family_sizes"], out["choices"], out["work_aspect"] = [], [], None
    lead_name = out.get("name") if out.get("snapped") else out.get("near")
    lead = next((c for c in cands_all if c.name == lead_name), None) if lead_name else None
    if out.get("snapped") and lead is not None:
        fam = sorted([c for c in cands_all if c.family == lead.family], key=lambda c: (c.name != lead.name, -c.confidence))
        out["family_sizes"] = fam
        out["work_aspect"] = float(math.exp(np.mean([math.log(c.height_pt / c.width_pt) for c in fam])))
        share = lead.confidence / max(sum(c.confidence for c in fam), 1e-12)
        trusted = bool(hp.get("scale_trusted")) and share >= float(p["trusted_share_min"])
        if len(fam) >= 2 and not trusted:
            out["confirm"], out["confirm_reason"] = True, "same_shape"
        elif float(out.get("confidence", 0.0)) < accept:
            out["confirm"], out["confirm_reason"] = True, "low_confidence"
        else:
            out["confirm"], out["confirm_reason"] = False, ""
        out["scale_trusted"] = trusted
    else:
        out["confirm"], out["confirm_reason"], out["scale_trusted"] = True, "low_confidence", False
    if len(out["family_sizes"]) >= 2:
        out["choices"] = list(out["family_sizes"])
    elif lead is not None and sum(1 for c in cands_all if c.family == lead.family) >= 2:
        # 沒吸附（四角沒把握、或長寬比差了一點），但最接近的規格屬於「長寬比相同、有好幾個大小」的家族：按鈕列出整個家族
        # （審查：以前只列信心值前幾名，30 張沒吸附的照片裡正確答案只有 15 張在按鈕裡），後面再加其他家族裡還算可能的（最多 2 個）
        fam = sorted([c for c in cands_all if c.family == lead.family], key=lambda c: (c.name != lead.name, -c.confidence))
        rest = [c for c in sorted(cands_all, key=lambda c: -c.confidence)
                if c.family != lead.family and c.confidence >= float(p["choice_min_conf"])][:2]
        out["choices"] = fam + rest
    else:
        lst = [lead] if lead is not None else []
        for c in sorted(cands_all, key=lambda c: -c.confidence):
            if len(lst) >= int(p["choice_max"]):
                break
            if c.confidence >= float(p["choice_min_conf"]) and all(c.name != x.name for x in lst):
                lst.append(c)
        out["choices"] = lst
    return out


def _decide_core(
    aspect_ratio: float,
    sizes: dict[str, tuple[float, float]],
    hints: dict | None = None,
    params: dict | None = None,
) -> dict:
    """照片用：決定頁面尺寸（要不要吸附到標準規格、用哪一個大小），給②直接採用。

    做法
        1. infer_size 以「每個尺寸有自己的先驗」（prior_mode="size"、photo_size_priors：文件最常見 A4、Letter）
           與「窄＋寬」的長寬比誤差（hints 的 aspect_error、aspect_error_wide、wide_weight）算後驗。
        2. 容許範圍 tol = min(snap_max_rel, snap_max_sigma × 窄的相對誤差)：量到的長寬比和規格相差超過 tol，
           就是「量得出來的不一樣」，不吸附（平的紙約 1.5%；彎的紙、四角不準的誤差大，容許範圍跟著放寬）。
        「可能的規格」：在容許範圍內，而且信心值至少 ambiguous_min_conf；或長寬比比信心最高的規格明顯更接近
           （近了窄的誤差以上）、信心值至少 ambiguous_closer_conf（量得準、資料偏向它，只是先驗低，例如 16 開對 A4）。
        3. snapped：最可能的家族信心值 ≥ snap_min_conf、高於非標準、在容許範圍內，而且其他家族沒有「可能的規格」
           （同家族以外的信心值合計也沒到 ambiguous_alt_conf）→ 長寬比改用標準值，尺寸用家族中後驗最高的那個
           （沒有尺度線索時就是先驗最高的：文件 → A4 或 Letter）。
        4. ambiguous：沒有家族夠高、或其他家族也有可能的規格（例如量到 1.400：A4 差 1.0%、5×7 吋相片差 0%），
           而不是標準規格的機率低於 ambiguous_max_none → 在可能的規格裡取長寬比最接近的（和最接近的相差不到 min(窄的誤差, closest_tie_rel) 的，取信心值高的），
           用它的標準尺寸，信心值就是它的後驗（低於 snap_min_conf），請使用者選。
        5. near：上游說四角不可靠（hints["allow_snap"] = False），或最可能的規格超出容許範圍、但還在 snap_max_rel 之內
           → 不吸附：長寬比照量的，大小照參考規格的長邊：四角不可靠時用最可能的規格（量到的長寬比本身不可信）；
           否則用「可能的規格」（放寬到 snap_max_rel 之內）裡長寬比最接近的，沒有就用最可能的規格；
           信心值 = near_conf_scale × 該家族信心值（很低），請使用者確認。
        6. nonstandard：其他情況。長寬比照量的；大小有行距線索就照線索，沒有就照「最接近的規格」的長邊
           （相差 snap_max_rel 以內），再不然就把長邊假設成 default_long_pt。
        「最接近」一律依長寬比的對數差 |ln(量到 ÷ 規格)| 算。

    回傳 dict：
        verdict（snapped、ambiguous、near、nonstandard）、snapped（用了標準尺寸：snapped 或 ambiguous）、
        name（標準尺寸名稱；不吸附時為 ""）、width_pt、height_pt、aspect（高 ÷ 寬，吸附時是標準值）、confidence、
        family、family_confidence、p_nonstandard、scale_observable（有沒有尺度線索）、tolerance（容許的相對差）、
        nearest（最接近的規格名稱與相對差）、reason（白話一句）、candidates（infer_size 的前幾名，SizeCandidate）。
    """
    p = _p(params)
    a = float(aspect_ratio)
    hp = dict(hints or {})
    q = dict(params or {})
    q["prior_mode"] = "size"
    q.setdefault("p_nonstandard_prior", p["p_nonstandard_photo"])
    cands = infer_size(a, sizes, hints, q)
    # 尺度線索只在家族裡重新分配（A4 ↔ A5），不該改變「吸附、分不出來、只是接近」這些判斷。這些判斷用到單一規格的信心值門檻
    # （ambiguous_min_conf 等），所以用「沒有尺度線索時」的信心值判斷（plain），選定家族之後才用尺度線索挑家族裡的哪一個。
    # （2026-12-07 審查修正：以前尺度線索把 A4 的信心值從 0.22 分到 0.09，A4 就從「分不出來、先用 A4」變成不吸附。）
    if hp.get("scale_cues") is not None:
        h0 = {k: v for k, v in hp.items() if k not in ("scale_cues", "scale_trusted")}
        plain = {c.name: c.confidence for c in infer_size(a, sizes, h0, q)}
    else:
        plain = {c.name: c.confidence for c in cands}

    def pc(c: SizeCandidate) -> float:
        return plain.get(c.name, c.confidence)

    out: dict = {"verdict": "nonstandard", "snapped": False, "name": "", "aspect": a, "candidates": cands[:5], "_all": cands,
                 "scale_observable": any(c.scale_evidence for c in cands)}
    if not cands:
        w = float(p["default_long_pt"]) / max(a, 1.0) if a > 0 else float(p["default_long_pt"])
        out.update({"width_pt": w, "height_pt": w * a, "confidence": 0.1, "family": "", "family_confidence": 0.0, "p_nonstandard": 1.0,
                    "tolerance": 0.0, "nearest": None, "reason": "量不到可信的長寬比，大小是假設的"})
        return out
    sig_n = float(hp["aspect_error"]) / a if hp.get("aspect_error") is not None else float(p["aspect_sigma"])
    sig_n = max(sig_n, float(p["aspect_sigma_floor"]))
    tol = min(float(p["snap_max_rel"]), float(p["snap_max_sigma"]) * sig_n)
    allow = bool(hp.get("allow_snap", True))
    tie = max(1e-3, min(sig_n, float(p["closest_tie_rel"])))  # 長寬比差距小於這個就算一樣近

    def rel_of(c: SizeCandidate) -> float:
        return abs(math.log(a / (c.height_pt / c.width_pt)))

    def pct(r: float) -> str:
        return f"{100 * (math.exp(r) - 1):.1f}%"

    fam: dict[str, float] = {}
    for c in cands:
        fam[c.family] = fam.get(c.family, 0.0) + c.confidence
    p_none = max(0.0, 1.0 - sum(fam.values()))
    top_f, top_fc = max(fam.items(), key=lambda kv: kv[1])
    members = sorted([c for c in cands if c.family == top_f], key=lambda c: -c.confidence)
    best = members[0]  # 家族裡依尺度線索最像的（吸附時用它）
    best0 = max(members, key=pc)  # 判斷用：沒有尺度線索時的第一名（家族裡先驗最高的）
    rel = rel_of(best0)

    def closest(lst: list[SizeCandidate], band: float = 1e-3) -> SizeCandidate:
        """長寬比最接近的；和最接近的相差不到 band 的（一樣近，例如 A3 與 A4；或差距小於量測誤差）取信心值高的（沒有尺度線索時的）。"""
        r_min = min(rel_of(c) for c in lst)
        return max((c for c in lst if rel_of(c) <= r_min + band), key=pc)

    def member(c: SizeCandidate, lim: float) -> SizeCandidate:
        """c 所屬家族裡（長寬比相差 lim 以內的）依尺度線索最像的那一個（家族只有它一個就是它自己）。"""
        mates = [x for x in cands if x.family == c.family and rel_of(x) <= lim]
        return max(mates, key=lambda x: x.confidence) if mates else c

    nearest = closest(cands)
    out.update({"family": top_f, "family_confidence": float(top_fc), "p_nonstandard": float(p_none), "tolerance": float(tol),
                "nearest": {"name": nearest.name, "rel": float(rel_of(nearest))}})

    def keep(c: SizeCandidate) -> None:  # 採用或最接近的規格一定列在候選裡（給介面選）
        if all(x.name != c.name for x in out["candidates"]):
            out["candidates"] = out["candidates"][:4] + [c]

    def standard(c: SizeCandidate, conf: float, verdict: str, why: str) -> dict:
        keep(c)
        out.update({"verdict": verdict, "snapped": True, "name": c.name, "width_pt": c.width_pt, "height_pt": c.height_pt,
                    "aspect": c.height_pt / c.width_pt, "confidence": float(conf), "reason": why})
        return out

    def plausible(c: SizeCandidate, lim: float) -> bool:
        """c 是不是「可能的規格」（相差 lim 以內）：信心值夠高，或長寬比比最可能的規格明顯更接近、信心值也不太低。"""
        if rel_of(c) > lim:
            return False
        if pc(c) >= float(p["ambiguous_min_conf"]):
            return True
        return pc(c) >= float(p["ambiguous_closer_conf"]) and rel_of(c) <= rel - sig_n

    within = [c for c in cands if rel_of(c) <= tol]  # cands 已依信心值由高到低
    rival = {}  # 容許範圍內的其他家族（例如量到 1.400：A4 差 1.0%、5×7 吋相片差 0%）
    for c in within:
        if c.family != top_f:
            rival[c.family] = rival.get(c.family, 0.0) + pc(c)
    contested = (any(v >= float(p["ambiguous_alt_conf"]) for v in rival.values())
                 or any(c.family != top_f and plausible(c, tol) for c in within))
    if allow and top_fc >= float(p["snap_min_conf"]) and top_fc > p_none and rel <= tol and not contested:
        others = [c.name for c in members[1:]]
        why = f"長寬比 {a:.3f} 與「{best.name}」（{best.height_pt / best.width_pt:.3f}）相差 {pct(rel)}，在量測誤差內，判為這個規格"
        if others:
            if out["scale_observable"]:
                why += f"；同樣長寬比的還有 {'、'.join(others[:4])}，依尺度線索（字的大小、邊界等）最像 {best.name}"
            else:
                why += f"；同樣長寬比的還有 {'、'.join(others[:4])}，照片量不出實際大小，先用文件最常見的 {best.name}"
        out["member_share"] = float(best.confidence / max(top_fc, 1e-12))
        return standard(best, best.confidence, "snapped", why)
    plaus = [c for c in within if plausible(c, tol)]
    if allow and (top_fc < float(p["snap_min_conf"]) or contested) and p_none < float(p["ambiguous_max_none"]) and plaus:
        # 分不出來時用長寬比最接近的（不必為了套規格多拉伸工作影像）；差距小於量測誤差的幾個（例如名片 90 × 54 與 Legal 橫，
        # 長寬比只差 0.3%）分不出誰比較近，取信心值高的
        pick = member(closest(plaus, tie), tol)  # 家族裡依尺度線索挑（沒有線索時就是先驗最高的）
        alts = [c.name for c in cands if c.name != pick.name and c.confidence >= 0.05][:3]
        why = f"長寬比 {a:.3f} 與「{pick.name}」相差 {pct(rel_of(pick))}，但在量測誤差內分不出" + (f"「{'」「'.join(alts)}」" if alts else "其他規格")
        if rel_of(pick) <= rel_of(nearest) + 1e-3:
            why += f"；先用長寬比最接近的 {pick.name}，請確認"
        else:
            why += f"；先用 {pick.name}（長寬比最接近的「{nearest.name}」相差 {pct(rel_of(nearest))}，但可能性低），請確認"
        return standard(pick, pick.confidence, "ambiguous", why)
    # 不吸附：長寬比照量的
    ref = None
    lim = float(p["snap_max_rel"])
    if p_none < 0.5 or not allow:
        # 參考的規格（不吸附的原因：超出容許範圍、或四角不可靠）：
        # 四角不可靠時量到的長寬比本身不可信 → 最可能的規格（例：框到內容區塊的 16:9 投影片量到 0.601，
        # 不因為名片只差 0.2% 就把大小當成 9 cm）；
        # 四角可靠時 → 可能的規格裡長寬比最接近的（例：彎的 Legal 紙量到 1.680：名片 0.08、差 0.8%；Legal 0.16、差 2% → Legal）；
        # 都沒有就用最可能的規格，再不然用長寬比最接近的（都要在 snap_max_rel 之內）。
        near_ok = [c for c in cands if plausible(c, lim)]
        if not allow and rel <= lim:
            ref = best
        elif near_ok:
            ref = member(closest(near_ok, tie), lim)
        elif rel <= lim:
            ref = best
        elif rel_of(nearest) <= lim:
            ref = member(nearest, lim)
    w_pt = None
    page_px = hp.get("page_px")
    pitch = hp.get("line_pitch_px")
    if pitch is not None and page_px is not None:
        arr = np.atleast_1d(np.asarray(pitch, dtype=np.float64))
        arr = arr[np.isfinite(arr) & (arr > 0)]
        if arr.size:
            w_pt = float(p["line_pitch_doc_pt"]) * float(page_px[0]) / float(np.median(arr))
    scale_ref = ref if ref is not None else (nearest if rel_of(nearest) <= float(p["snap_max_rel"]) else None)
    if w_pt is not None:
        size_conf = 0.35
        why_size = "大小依行距推估（一般文件內文行距約 15 pt）"
    elif scale_ref is not None:
        long_pt = max(scale_ref.width_pt, scale_ref.height_pt)
        w_pt = long_pt / a if a >= 1 else long_pt
        size_conf = 0.15
        why_size = f"照片量不出實際大小，先讓長邊和「{scale_ref.name}」一樣長"
    else:
        long_pt = float(p["default_long_pt"])
        w_pt = long_pt / a if a >= 1 else long_pt
        size_conf = 0.15
        why_size = "照片量不出實際大小，先假設長邊與 A4 一樣長"
    out.update({"width_pt": w_pt, "height_pt": w_pt * a})
    if ref is not None:
        keep(ref)
        out["verdict"] = "near"
        out["near"] = ref.name
        fc = fam.get(ref.family, 0.0)
        out["confidence"] = float(min(float(p["near_conf_scale"]) * fc, 0.25))
        is_nearest = rel_of(ref) <= rel_of(nearest) + 1e-3
        close = "最接近" if is_nearest else "接近"
        if not allow:
            lead = f"四角可能不準（{hp.get('unsure_reason') or '請先確認四角'}），先不套用規格；長寬比 {a:.3f} {close}「{ref.name}」（相差 {pct(rel_of(ref))}）"
        elif rel_of(ref) > tol:
            lead = (f"長寬比 {a:.3f} {close}「{ref.name}」，但相差 {pct(rel_of(ref))}，超出量測誤差（約 ±{100 * tol:.1f}%），"
                    f"不當成 {ref.name}")
        else:
            lead = f"長寬比 {a:.3f} {close}「{ref.name}」（相差 {pct(rel_of(ref))}），但哪個規格都沒有把握（不是常見規格的機率 {p_none:.0%}）"
        if not is_nearest:
            lead += f"；長寬比最接近的是「{nearest.name}」（相差 {pct(rel_of(nearest))}），但可能性低"
        out["reason"] = f"{lead}，照量到的長寬比；{why_size}"
        return out
    out["confidence"] = float(min(p_none, 1.0) * size_conf)
    out["reason"] = f"長寬比 {a:.3f} 不符合常見規格（最接近的「{nearest.name}」相差 {pct(rel_of(nearest))}），照量到的長寬比；{why_size}"
    return out


def measure_line_pitch(image: np.ndarray, params: dict | None = None) -> list[float]:
    """量攤平後頁面的內文行距（上一行到下一行的距離，像素）：尺寸判斷的絕對尺度線索（大小與字級成正比）。

    做法：縮到寬 pitch_work_width 像素；黑帽（淺底深字）＋ Otsu 得字的遮罩；頁面中間 80% 切成幾條直條，每條取逐列的
    「有字比例」剖面，算自相關，在合理範圍（頁高的 0.6% 到 8%）找最高峰，再檢查一半的位移是不是也是峰（避免抓到兩倍行距）。
    峰值夠高（自相關 ≥ pitch_min_corr）的直條各給一個行距；回傳這些行距（原影像像素）。量不到（沒有字、表格線太多）回傳空串列。
    呼叫端取中位數；只當弱線索（文件的行距大約 12 到 20 pt）。"""
    import cv2

    p = _p(params)
    a = np.asarray(image)
    if a.ndim == 3:
        a = cv2.cvtColor(np.ascontiguousarray(a[..., :3]), cv2.COLOR_RGB2GRAY)
    h, w = a.shape[:2]
    if h < 64 or w < 64:
        return []
    s = min(1.0, float(p["pitch_work_width"]) / w)
    g = cv2.resize(a, (max(16, int(round(w * s))), max(16, int(round(h * s)))), interpolation=cv2.INTER_AREA) if s < 1 else a
    gh, gw = g.shape[:2]
    k = max(9, int(round(gw / 40)) | 1)
    bh = cv2.morphologyEx(g, cv2.MORPH_BLACKHAT, cv2.getStructuringElement(cv2.MORPH_RECT, (k, k)))
    if int(bh.max()) < 20:
        return []
    _, m = cv2.threshold(bh, 0, 1, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    m = m.astype(np.float32)
    lo, hi = max(3, int(0.006 * gh)), max(6, int(0.08 * gh))
    n = int(p["pitch_strips"])
    x0, x1 = int(0.1 * gw), int(0.9 * gw)
    edges = np.linspace(x0, x1, n + 1).astype(int)
    out = []
    for i in range(n):
        prof = m[:, edges[i]:edges[i + 1]].mean(axis=1)
        prof = prof - prof.mean()
        den = float(prof @ prof)
        if den <= 1e-9 or hi >= gh // 2:
            continue
        ac = np.array([float(prof[:-L] @ prof[L:]) / den for L in range(lo, hi + 1)])
        j = int(np.argmax(ac))
        if ac[j] < float(p["pitch_min_corr"]) or j == 0 or j == len(ac) - 1:
            continue
        lag = lo + j
        half = lag // 2
        if half >= lo and ac[half - lo] >= 0.8 * ac[j]:  # 一半的位移也是峰：真正的行距是一半
            lag = half
        # 拋物線內插到次像素
        jj = lag - lo
        if 0 < jj < len(ac) - 1:
            y0, y1, y2 = ac[jj - 1], ac[jj], ac[jj + 1]
            dn = y0 - 2 * y1 + y2
            off = 0.5 * (y0 - y2) / dn if abs(dn) > 1e-12 else 0.0
            lag = lag + float(np.clip(off, -0.5, 0.5))
        out.append(float(lag) / s)
    return out

"""② 頁面：收來源文件，交出頁面規格 PageSpec（四角、長寬比、比例尺、工作影像）。

步驟：
  s2.box        原生 PDF：選頁框（裁切框與媒體框的交集）、套用旋轉
  s2.corners    照片：recognition/page_geometry.find_page_quad 找頁面四角，連同狀態（ok、low_contrast、curved_edge、multiple_pages、
                cut_off、not_found）、各角誤差、其他候選（第二張紙、三條邊＋畫面邊）與彎曲外框寫進 PageSpec 的 quad_* 欄位；
                找不到就以整張圖為頁面（紙被畫面切掉、三條邊都量到時預選「三條邊＋畫面邊」）。截圖與掃描以整張圖為頁面。
                使用者拉過四角（修正單 corners，原圖像素）時一律用使用者的四角，不再自動找；紙是彎的照樣攤平（四角釘住不動）。
  s2.rectify    透視攤平，建立頁面座標系（頁寬為 1）。照片另試彎曲攤平（recognition/dewarp.py；設定 dewarp_photos）：
                判定彎曲、驗證比透視好才採用，逐像素對應圖存進 dewarp_map。找不到四角時採用攤平量出的外框四角（需確認）。
  s2.review     要不要請使用者確認四角：status 不是 ok、信心值低於 quad_review_confidence、任一角誤差超過
                quad_max_corner_err_frac × 對角線、或攤平建議確認外框（quad_needs_review、quad_review_reason）。
  s2.enhance    去陰影、白平衡，產生工作影像（只對照片模式、像白紙、又不是平塗數位畫面的頁面做；找不到紙張四邊又光照均勻的照片也不做；
                未增強的影像另存 color_image）；反光只標記（glare_frac），寫進備註提醒重拍
  s2.size       尺寸判斷：使用者輸入永遠優先，其次檔案內建，都沒有才依長寬比推論候選規格。
                照片（_photo_aspect、_photo_size、recognition/page_size.decide）：長寬比的誤差誠實估（平的紙很準；裁切過的照片、
                彎曲的紙寬很多），長寬比在量測誤差內符合標準規格才吸附（A4 等；照片另加 16 開、B5 等補充規格 size_photo_extra），
                幾個規格分不出來時先用最接近的、信心值低；差得多（例如 16 開對 A4 差 2%）或四角不可靠（不只一張紙、紙超出畫面、
                四角信心低）時不吸附、不重新攤平，只列出最接近的規格請使用者確認。量不出大小時文件用最常見的 A4、Letter；
                吸附或使用者填了尺寸時，工作影像重新攤平成那個長寬比（_reaspect），輸出才會剛好是那個尺寸。推斷的尺寸寫進
                size_name、size_basis、size_inferred 與備註（「這是推斷的、可以改」）。以整張圖為頁面時（_whole_image_size）：
                判定整張圖就是頁面（掃描 App 裁好的、平台掃描）就照整張圖的長寬比判斷；找不到紙而整張圖是相機畫面時不猜規格。
                EXIF 有 35mm 等效焦距、照片也沒被裁切時，透視反推用已知焦距。
  s2.working    產生工作影像，計算有效解析度
"""

from __future__ import annotations

import io
from typing import Optional

from PIL import Image, ImageOps

from ..artifacts import Correction, InputType, PageSpec, PhysicalSize, Point, Provenance, SourceDoc, by_user, exact, measured
from ..config import Config
from ..pipeline.store import Store
from ..tools import pdfium as pdf
from ..tools.units import to_pt

NAME = "s2"
VERSION = "10"  # 7：照片的尺寸推斷（吸附標準規格、重新攤平成標準長寬比、EXIF 焦距）；8：只在量測誤差內吸附、四角不可靠不吸附、整張圖就是頁面時照它的長寬比；
# 9：長寬比相同的尺寸一律請使用者確認（size_confirm、size_choices）、尺度線索（字的大小等）排預選、工作影像用家族的標準長寬比
# 10：記下②自己推定的頁寬（estimated_width_pt，使用者改尺寸也不變；⑤⑦的尺度基準）


def _png(im: Image.Image) -> bytes:
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return buf.getvalue()


def _user_size(doc: SourceDoc, corrections: list[Correction]) -> Optional[PhysicalSize]:
    """使用者指定的尺寸：修正單優先於上傳時填的。"""
    for c in reversed(corrections):
        if c.field == "size" and c.new_value:
            return PhysicalSize(**c.new_value)
    return doc.intent.known_size


def pdf_matrix(box: tuple[float, float, float, float], rotation: int) -> tuple[list[float], float, float]:
    """PDF 使用者空間（pt，y 向上）→ 頁面相對座標（頁寬為 1，y 向下）。回傳（矩陣、顯示寬 pt、顯示高 pt）。"""
    l, b, r, t = box
    w, h = r - l, t - b
    rot = rotation % 360
    if rot == 0:
        dw, dh = w, h
        m = [1 / dw, 0, -l / dw, 0, -1 / dw, t / dw, 0, 0, 1]
    elif rot == 90:
        dw, dh = h, w
        m = [0, 1 / dw, -b / dw, 1 / dw, 0, -l / dw, 0, 0, 1]
    elif rot == 180:
        dw, dh = w, h
        m = [-1 / dw, 0, r / dw, 0, 1 / dw, -b / dw, 0, 0, 1]
    else:  # 270
        dw, dh = h, w
        m = [0, -1 / dw, t / dw, -1 / dw, 0, r / dw, 0, 0, 1]
    return m, dw, dh


def run(doc: SourceDoc, page_index: int, cfg: Config, corrections: list[Correction], store: Store) -> PageSpec:
    c = cfg.section("page")
    ref = doc.pages[page_index]
    user = _user_size(doc, corrections)
    notes: list[str] = []
    w_step = f"{NAME}.size@{VERSION}"
    size_dec = None  # 照片的尺寸決定（_image_geometry 做的）；PDF 與截圖沒有

    if doc.media_type == "application/pdf":
        pdoc = pdf.open_document(str(store.blob_path(doc.source)))
        reader = pdf.PageReader(pdoc, page_index)
        try:
            boxes = reader.boxes()
            media = boxes["media"]
            crop = boxes.get("crop", media)
            box = (max(crop[0], media[0]), max(crop[1], media[1]), min(crop[2], media[2]), min(crop[3], media[3]))
            if box[2] - box[0] <= 0 or box[3] - box[1] <= 0:
                box = media
            box_used = "crop" if "crop" in boxes and tuple(crop) != tuple(media) else "media"
            rotation = reader.rotation()
            matrix, dw, dh = pdf_matrix(box, rotation)
            dpi = c["working_dpi"]
            if dw * dh * (dpi / 72) ** 2 > c["max_working_pixels"]:
                dpi = 72 * (c["max_working_pixels"] / (dw * dh)) ** 0.5
                notes.append(f"頁面很大，工作影像解析度降為 {dpi:.0f} dpi。")
            image = reader.render(dpi)
        finally:
            reader.close()
            pdoc.close()
        l, b, r, t = box
        corners = {0: [(l, t), (r, t), (r, b), (l, b)], 90: [(l, b), (l, t), (r, t), (r, b)], 180: [(r, b), (l, b), (l, t), (r, t)], 270: [(r, t), (r, b), (l, b), (l, t)]}[rotation % 360]
        if ref.input_type.value == InputType.SCANNED_PDF:
            # 掃描 PDF 的頁面尺寸只是掃描器設定，只當強參考
            file_width = measured(dw, 0.7, Provenance.INFERRED, w_step)
        else:
            file_width = exact(dw, w_step)
        aspect = dh / dw
    else:
        sizes = {k: tuple(v) for k, v in cfg.section("page_sizes").items()}
        user_wh = (to_pt(user.width, user.unit), to_pt(user.height, user.unit)) if user is not None else None
        image, color, matrix, corners, aspect, quad_method, quad_conf, geo_notes, geo = _image_geometry(doc, ref, c, corrections, store, sizes, user_wh)
        size_dec, size_info = geo.pop("_size", None), geo.pop("_size_info", None)
        notes += geo_notes
        rotation, box_used = 0, None
        pw = image.size[0]
        aspect_err = _ASPECT_ERR.pop(id(image), None)
        size_candidates = _photo_candidates(size_dec) if size_dec is not None else _size_candidates(aspect, ref, image.size, cfg, c, aspect_err)
        top = size_candidates[0] if size_candidates else None
        if size_dec is not None:
            # 照片：尺寸已在 _image_geometry 決定（工作影像也已攤平成那個長寬比）；推斷的一律寫明「可以改」
            file_width = measured(float(size_dec["width_pt"]), round(float(size_dec["confidence"]), 3), Provenance.INFERRED, w_step)
            if size_dec.get("basis") != "user":
                notes.append(_size_note(size_dec, size_info or {}))
            geo.update(_photo_size_fields(size_dec, size_info or {}))
        elif top and top["confidence"] >= c.get("size_auto_accept", 0.6):
            file_width = measured(top["width_pt"], top["confidence"], Provenance.INFERRED, w_step)
            notes.append(f"尺寸推論為「{top['name']}」（{top['reason']}）。如果不對，請輸入實際尺寸。")
        elif top and top.get("verdict") == "ambiguous" and top["confidence"] > 0.2:
            # 長寬比對上了規格家族，但同家族的大小分不出來（單張照片的常態）：先預填第一名，請使用者確認
            file_width = measured(top["width_pt"], top["confidence"], Provenance.INFERRED, w_step)
            others = "、".join(x["name"] for x in size_candidates[1:3] if x["confidence"] > 0.05)
            maybe = f"（也可能是 {others}）" if others else ""
            notes.append(f"長寬比符合「{top['name']}」，但單張影像量不出實際大小{maybe}。已先用「{top['name']}」，請確認或輸入實際尺寸。")
        elif ref.dpi_hint and quad_method in ("full_image", ""):
            file_width = measured(pw * 72 / ref.dpi_hint, 0.4, Provenance.INFERRED, w_step)
            notes.append(f"尺寸依檔案標記的 {ref.dpi_hint:.0f} dpi 推算，可能不準，建議輸入實際尺寸。")
        else:
            file_width = measured(pw * 72 / c["assumed_image_dpi"], 0.2, Provenance.INFERRED, w_step)
            if size_candidates:
                names = "、".join(f"{x['name']}（{x['confidence']:.0%}）" for x in size_candidates[:3])
                notes.append(f"單張影像量不出實際大小。依長寬比最可能是：{names}。請選一個或輸入實際尺寸。")
            else:
                notes.append("單張影像量不出實際大小，長寬比也不符合常見規格，請輸入實際尺寸。")

    # ②自己推定的頁寬（不看使用者尺寸；PageSpec.estimated_width_pt，⑤⑦以它為尺度的基準）
    estimated = float(file_width.value)
    if user is not None and size_dec is not None and size_dec.get("basis") == "user":
        width = by_user(float(size_dec["width_pt"]), w_step)  # 照片：工作影像已攤平成使用者填的長寬比（必要時寬高對調）
        notes.append(_size_note(size_dec, size_info or {}))
        estimated = float(size_dec.get("auto_width_pt") or width.value)
    elif user is not None:
        uw, uh = to_pt(user.width, user.unit), to_pt(user.height, user.unit)
        if abs((uh / uw) / aspect - 1) > 0.02:
            notes.append(f"輸入的尺寸長寬比（{uh / uw:.3f}）與頁面（{aspect:.3f}）不符，已以寬度為準。")
        width = by_user(uw, w_step)
    else:
        width = file_width

    blob = store.put_blob(_png(image), "image/png", "png")
    extra = {}
    if doc.media_type != "application/pdf":
        extra = {
            "color_image": store.put_blob(_png(color), "image/png", "png") if color is not image else None,
            "size_candidates": size_candidates, "quad_method": quad_method, "quad_confidence": quad_conf,
            "enhanced": color is not image, **geo,
        }
    else:
        extra = {"quad_method": "pdf_box", "quad_confidence": 1.0}
    return PageSpec(
        page_index=page_index,
        source_corners=[Point(x=x, y=y) for x, y in corners],
        aspect_ratio=aspect, source_to_page=matrix, rotation_applied=rotation, box_used=box_used,
        working_image=blob, working_image_size=image.size,
        page_width_pt=width, effective_resolution=image.size[0] / width.value, notes=notes, estimated_width_pt=estimated, **extra,
    )


# ---------- 影像輸入：s2.corners、s2.rectify、s2.enhance ----------


_ASPECT_ERR: dict[int, Optional[float]] = {}  # 工作影像 → 透視反推的長寬比誤差（給尺寸判斷用）


def _user_corners(corrections: list[Correction], size: Optional[tuple[int, int]] = None, notes: Optional[list[str]] = None):
    """最新一張四角修正單（原圖像素，左上、右上、右下、左下）。格式不對、四邊形自我交叉或面積太小的修正單略過（寫進備註），
    改用前一張；點的順序不是順時針時自動排成左上、右上、右下、左下。角落可以在畫面外（紙超出畫面）。"""
    import math

    import numpy as np

    for c in reversed(corrections):
        if c.field != "corners" or not c.new_value:
            continue
        try:
            try:
                pts = np.array([[float(v) for v in pt] for pt in c.new_value], dtype=np.float64)
            except (TypeError, ValueError):
                raise ValueError("要四個 [x, y] 點，依左上、右上、右下、左下")
            if pts.shape != (4, 2) or not np.all(np.isfinite(pts)):
                raise ValueError("要四個 [x, y] 點，依左上、右上、右下、左下")
            from ..recognition import page_geometry as pg

            if not _clockwise_convex(pts):  # 照順序不是順時針的凸四邊形：重新排序（順時針時保留使用者的起點，可用來轉正頁面）
                pts = pg._order_corners(pts)
            area = pg._poly_area(pts)
            if size is not None:
                w, h = size
                if area < 0.002 * w * h or not _clockwise_convex(pts) or np.abs(pts).max() > 4 * math.hypot(w, h):
                    raise ValueError("四邊形自我交叉、太小或超出畫面太遠")
            return [tuple(map(float, pt)) for pt in pts]
        except (TypeError, ValueError) as e:
            if notes is not None:
                notes.append(f"有一張四角修正單的格式不對（{e}），已略過。")
    return None


def _clockwise_convex(q) -> bool:
    """四點依序是影像座標（y 向下）裡順時針的凸四邊形。"""
    cross = [(q[(i + 1) % 4][0] - q[i][0]) * (q[(i + 2) % 4][1] - q[(i + 1) % 4][1]) - (q[(i + 1) % 4][1] - q[i][1]) * (q[(i + 2) % 4][0] - q[(i + 1) % 4][0]) for i in range(4)]
    return all(v > 0 for v in cross)


def _image_geometry(doc: SourceDoc, ref, c: dict, corrections: list[Correction], store: Store, sizes: Optional[dict] = None,
                    user_wh: Optional[tuple[float, float]] = None):
    """找頁面四角、攤平（透視；彎曲的紙另做攤平）、增強。照片才找四角；截圖與一般影像以整張圖為頁面。
    回傳（工作影像、未增強的影像、來源到頁面的矩陣、四角、長寬比、四角的來源、信心值、備註、要寫進 PageSpec 的頁面確認欄位）。

    照片：find_page_quad 找四角（status、alternatives、各角誤差、彎曲外框一併交出）→ rectify（開 dewarp_photos 時先試攤平，
    判定彎曲、驗證比透視好才採用，對應圖存進 dewarp_map）→ 去陰影（反光只標記、寫進備註）。
    只有「整張圖＋紙被畫面切掉（cut_off）」時預選 alternatives[0]（三條量到的紙邊＋畫面邊）；找不到（not_found）不預選。
    找不到四角、但攤平時由紙邊量出外框四角（至少三邊有量測支持）時，用那組四角，標成需要確認。
    使用者拉過四角（修正單 corners）時一律用使用者的四角（method "user"、信心值 1.0）。照片照樣試攤平：四角釘住不動，
    只在四角之內攤平，同樣要判定彎曲、驗證比透視好才採用（使用者只是按「確認」時，彎紙也不會因此變成只做透視）。

    照片的尺寸（給了 sizes 時；s2.size 的照片路線）：攤平後依長寬比與誠實的誤差決定尺寸（_photo_size）：使用者填了尺寸
    （user_wh，pt）就照用；長寬比符合標準規格就吸附（A4 等）。兩種情況都把工作影像重新攤平成那個長寬比（_reaspect），
    輸出的頁面才會剛好是那個尺寸。EXIF 有 35mm 等效焦距（而且照片沒被裁切）時，透視反推用已知焦距。
    以整張圖為頁面時交給 _whole_image_size（整張圖就是頁面 → 照它的長寬比判斷；整張圖是相機畫面 → 不猜規格）。
    決定的結果放在 geo["_size"]、geo["_size_info"]，由 run() 取出。"""
    import math

    import numpy as np

    im0 = Image.open(store.blob_path(doc.source))
    raw = ImageOps.exif_transpose(im0).convert("RGB")
    pw, ph = raw.size
    notes: list[str] = []
    aspect_err = None
    full = ([1 / pw, 0, 0, 0, 1 / pw, 0, 0, 0, 1], [(0, 0), (pw, 0), (pw, ph), (0, ph)], ph / pw)
    user = _user_corners(corrections, (pw, ph), notes)
    kind = ref.input_type.value
    focal_px, camera, focal_note, cam_frame = _exif_focal(im0, (pw, ph), c) if kind == InputType.PHOTO else (None, False, "", False)
    fparams = {"focal_px": focal_px} if focal_px else None
    geo: dict = {"source_size": (pw, ph), "quad_status": "not_photo" if kind != InputType.PHOTO else "ok"}
    if user is not None:
        geo["quad_status"] = "user"
    try:
        from ..recognition import page_geometry as pg
        from ..recognition.types import PageQuad
    except Exception:  # 模組還沒有或壞掉：以整張圖為頁面
        return raw, raw, *full, "full_image", 0.5, ["頁面幾何模組無法載入，以整張圖為頁面。"], _review(geo, True, "頁面幾何模組無法載入，請確認頁面四角。")
    arr = np.asarray(raw)
    diag = float(np.hypot(pw, ph))
    try:
        quad = None
        if user is not None:
            corners = np.array(user, dtype=np.float64)
            try:
                est, amethod, focal = pg.estimate_aspect(corners, (pw, ph), np.full(4, 2.0), fparams)
                a_user = float(est.value)
            except Exception:  # 透視反推失敗：退回邊長比
                est, amethod, focal, a_user = None, "side_ratio", None, _aspect_from_corners(corners)
            quad = PageQuad(corners=corners, confidence=1.0, method="user", aspect_ratio=a_user, aspect=est, aspect_method=amethod,
                            focal_px=focal, corner_error_px=np.zeros(4), status="user")
        elif kind == InputType.PHOTO:
            quad = pg.find_page_quad(arr, {"input_type": kind.value, "review_conf": float(c.get("quad_review_confidence", 0.6)),
                                           "max_corner_err_frac": float(c.get("quad_max_corner_err_frac", 0.01)), "focal_px": focal_px})
        dres = None
        from_dres = False
        method, conf = "full_image", 1.0
        if quad is not None and user is None:
            geo.update(_quad_fields(quad, pw, ph))
            if quad.method == "full_image" and quad.status == "cut_off" and quad.alternatives:
                # 紙被畫面切掉、三條邊都量到：預選「三條邊＋畫面邊」的框當四角（仍需確認）
                alt0 = np.asarray(quad.alternatives[0], dtype=np.float64)
                est, amethod, focal = pg.estimate_aspect(alt0, (pw, ph), np.full(4, 0.01 * diag), fparams)
                quad = PageQuad(corners=alt0, confidence=float(quad.confidence), method="frame_edges", aspect_ratio=float(est.value), notes=list(quad.notes),
                                corner_error_px=np.full(4, 0.01 * diag), aspect=est, aspect_method=amethod, focal_px=focal, status="cut_off",
                                alternatives=list(quad.alternatives), alternative_scores=list(quad.alternative_scores))
                geo["quad_preselect"] = 0
            notes += list(getattr(quad, "notes", []))
        if quad is not None:
            # 攤平只給照片（使用者拉的四角也試：四角釘住不動）；find_page_quad 判定「整張圖就是頁面」（status ok 的整張圖，例如沒有雜訊的數位畫面）時不試
            whole_ok = quad.method == "full_image" and quad.status == "ok"
            params = {**c, "dewarp": bool(c.get("dewarp_photos", True)) and kind == InputType.PHOTO and not whole_ok}
            flat, H, dres = pg.rectify(arr, quad, params, return_dewarp=True)
            from_dres = dres is not None and dres.image is not None and flat is dres.image
            if from_dres and user is not None:
                corners_src = quad.corners  # 使用者的四角釘住不動（攤平只在四角之內）
                method, conf = "user", 1.0
            elif from_dres:
                corners_src = dres.corners if dres.corners is not None else (dres.pseudo_quad if dres.pseudo_quad is not None else quad.corners)
                if quad.method == "full_image":
                    method, conf = "outline", float(dres.confidence)
                    geo["quad_status"] = quad.status if quad.status != "ok" else "low_contrast"
                    notes.append("照片中找不到完整的頁面四角；已由紙邊量出外框的四角（至少三條邊有量測支持）先用，請確認四角。")
                else:
                    method, conf = quad.method, float(quad.confidence)
                    if np.max(np.linalg.norm(np.asarray(corners_src) - np.asarray(quad.corners), axis=1)) > 0.01 * diag:
                        geo.pop("quad_corner_error_px", None)  # 各角誤差是 find_page_quad 那組四角的，攤平量出的外框四角沒有逐角誤差
                        geo["quad_alternatives"] = [_pts(quad.corners)] + geo.get("quad_alternatives", [])
                        geo["quad_alternative_scores"] = [1.0] + geo.get("quad_alternative_scores", [])
                        geo["quad_alternative_labels"] = ["原本找到的四角"] + geo.get("quad_alternative_labels", [])
                        geo["quad_preselect"] = None  # 目前的四角是攤平時量出的外框，不是任何一組候選
            else:
                corners_src = quad.corners
                method, conf = quad.method, float(quad.confidence)
            if method == "full_image":
                image_arr = arr
                matrix, corners_l, aspect = full
                if user is None and not whole_ok:
                    notes.append("照片中找不到清楚的頁面邊緣，以整張圖為頁面。可以手動拉出四個角。")
                if kind == InputType.PHOTO and sizes is not None:
                    image_arr, matrix, aspect = _whole_image_size(arr, quad, whole_ok, cam_frame, sizes, user_wh, c, doc.media_type, geo,
                                                                  dpi=ref.dpi_hint, camera=camera)
            else:
                if kind == InputType.PHOTO and sizes is not None:
                    # s2.size（照片）：依長寬比決定尺寸；吸附到標準規格或使用者填的尺寸時，工作影像重新攤平成那個長寬比
                    pinfo = _photo_aspect(quad, method, flat.shape[0] / flat.shape[1], dres, from_dres, (pw, ph), focal_px, camera, c, doc.media_type,
                                          original=cam_frame)
                    if c.get("size_use_line_pitch", False):  # 行距當絕對尺度線索（弱；預設關閉，見 default.toml）
                        from ..recognition import page_size as _ps

                        pinfo["line_pitch_px"] = _ps.measure_line_pitch(flat)
                    # 尺度線索（字的大小、字級格點、邊界、打孔、EXIF 對焦距離）：只用來在長寬比相同的規格裡排預選
                    pinfo["scale_cues"] = _scale_cues(flat, im0, corners_src, (pw, ph), focal_px, pinfo["aspect"], c)
                    sdec = _photo_size(pinfo, sizes, user_wh, (flat.shape[1], flat.shape[0]), c)
                    tgt = sdec.get("target_aspect")
                    if tgt and abs(math.log(tgt / pinfo["aspect"])) > float(c.get("size_reaspect_min_rel", 0.001)):
                        flat, H = _reaspect(arr, quad, flat, H, dres, from_dres, tgt, params)
                    geo["_size"], geo["_size_info"] = sdec, pinfo
                    if focal_note:
                        notes.append(focal_note + "。")
                image_arr = flat
                fw = flat.shape[1]
                Hn = np.diag([1 / fw, 1 / fw, 1.0]) @ np.asarray(H, dtype=np.float64)
                matrix = [float(v) for v in (Hn / Hn[2, 2]).ravel()]
                corners_l = [tuple(map(float, pt)) for pt in corners_src]
                aspect = flat.shape[0] / flat.shape[1]
                if geo.get("_size") is not None and geo["_size"].get("target_aspect"):
                    # 吸附或使用者填的：頁面用規格的確切長寬比。工作影像攤平成家族的標準長寬比（A 系列、JIS B 都是 √2），
                    # 和確切值只差規格捨入到 mm（最多 0.34%）：在家族裡改選（A4 → A5）時工作影像不變，③不必重跑
                    aspect = float(geo["_size"]["aspect"])
                if getattr(quad, "aspect", None) is not None and method not in ("outline",):
                    aspect_err = float(quad.aspect.error)
                if method == "user":
                    notes.append("頁面四角使用你拉的位置，紙是彎的，已在這四角之內攤平。" if from_dres else "頁面四角使用你拉的位置，已透視攤平。")
                else:
                    notes.append(f"已找出頁面四角並透視攤平（{method}，信心值 {conf:.2f}）。")
            if dres is not None:
                geo.update(_dewarp_fields(dres, from_dres, store, geo, user_set=user is not None))
                if dres.applied or from_dres or dres.curved:
                    notes += list(dres.notes)
                elif any("UVDoc" in n and ("下載" in n or "無法取得" in n) for n in dres.notes):
                    notes += [n for n in dres.notes if "UVDoc" in n]
        else:
            image_arr = arr
            matrix, corners_l, aspect = full
        color = Image.fromarray(np.ascontiguousarray(image_arr))
        work = color
        if kind in (InputType.PHOTO, InputType.SCANNED_PDF) and c.get("enhance_photos", True) and _paper_like(image_arr, c):
            digital = _digital_content(image_arr, c)
            spread = _illumination_spread(image_arr) if kind == InputType.PHOTO and method == "full_image" else None
            if digital is not None:
                # 照片模式但畫面是平塗的數位內容（例如帶相機資訊的截圖、乾淨的掃描）：沒有光照不均可修，做了只會改掉原本的顏色
                notes.append(f"頁面是平塗的數位畫面（{digital}），不做去陰影與白平衡，顏色照原圖。")
            elif spread is not None and spread < float(c.get("enhance_uniform_max", 0.03)):
                # 判成照片、卻找不到紙張四邊，整頁的光照又幾乎完全均勻（底色亮度的落差不到 3%）：多半不是拍的照片，
                # 而是底色有細紋理的截圖（例如閱讀軟體的紙紋主題）或乾淨的掃描。沒有陰影可去；白平衡只會把米色、灰色的底改成白色
                notes.append(f"沒有找到紙張四邊，整頁的光照又很均勻（底色亮度落差 {spread:.1%}），不做去陰影與白平衡，顏色照原圖。")
            else:
                enhanced, info = pg.enhance(image_arr, c, return_info=True)
                work = Image.fromarray(np.ascontiguousarray(enhanced))
                geo["glare_frac"] = round(float(info.get("glare_frac", 0.0)), 5)
                notes.append("頁面像一般紙張，已去陰影與白平衡後再辨識；工作影像的顏色因此與原圖不同，未增強的原圖另外保留（color_image）。")
                notes += list(info.get("notes", []))
        _ASPECT_ERR[id(work)] = aspect_err
        if kind == InputType.PHOTO and user is None:
            _decide_review(geo, conf, diag, c, method, list(getattr(quad, "notes", []) or []) if quad is not None else [], from_dres)
        return work, color, matrix, corners_l, aspect, method, conf, notes, geo
    except Exception as e:  # 幾何處理失敗不中斷：退回整張圖
        geo = {"source_size": (pw, ph), "quad_status": "user" if user is not None else ("not_found" if kind == InputType.PHOTO else "not_photo")}
        if kind == InputType.PHOTO and sizes is not None:  # 整張照片的長寬比跟紙無關，不拿來猜規格
            geo["_size"], geo["_size_info"] = _photo_size_unknown(pw, ph, user_wh), {"aspect": None}
        return raw, raw, *full, "full_image", 0.3, [f"頁面幾何處理失敗（{e}），以整張圖為頁面。"], _review(geo, kind == InputType.PHOTO and user is None, "頁面幾何處理失敗，請確認頁面四角。")


def _pts(corners) -> list[Point]:
    return [Point(x=float(x), y=float(y)) for x, y in corners]


def _review(geo: dict, needs: bool, reason: str) -> dict:
    geo["quad_needs_review"] = bool(needs)
    geo["quad_review_reason"] = reason if needs else ""
    return geo


def _poly_iou(a, b) -> float:
    import cv2
    import numpy as np

    pa, pb = np.asarray(a, np.float32).reshape(-1, 1, 2), np.asarray(b, np.float32).reshape(-1, 1, 2)
    try:
        inter, _ = cv2.intersectConvexConvex(pa, pb)
    except cv2.error:
        return 0.0
    ua = abs(cv2.contourArea(pa)) + abs(cv2.contourArea(pb)) - inter
    return float(inter / ua) if ua > 0 else 0.0


def _alt_label(alt, main, pw: int, ph: int, quad, index: int) -> str:
    """其他候選四角的白話短標籤（給介面列出讓使用者選）。"""
    import cv2
    import numpy as np

    a = np.asarray(alt, np.float64)
    tol = 0.01 * min(pw, ph)
    on = [(abs(a[k, 1]) <= tol and abs(a[(k + 1) % 4, 1]) <= tol) or (abs(a[k, 1] - ph) <= tol and abs(a[(k + 1) % 4, 1] - ph) <= tol)
          or (abs(a[k, 0]) <= tol and abs(a[(k + 1) % 4, 0]) <= tol) or (abs(a[k, 0] - pw) <= tol and abs(a[(k + 1) % 4, 0] - pw) <= tol) for k in range(4)]
    if quad.method == "full_image" and quad.status == "cut_off" and index == 0:
        return "三條邊＋畫面邊"
    if quad.method == "full_image":
        return "三條邊＋畫面邊" if sum(on) == 1 else "可能的紙張範圍"
    iou = _poly_iou(a, main)
    area_a = abs(cv2.contourArea(a.astype(np.float32)))
    area_m = abs(cv2.contourArea(np.asarray(main, np.float32)))
    # 先看和目前的四角的關係：比目前的框大很多（貼著畫面邊也一樣）多半是連旁邊的紙一起框
    if iou < 0.3:
        return "另一張紙"
    if area_a > 1.15 * area_m:
        return "較大的框（可能連旁邊的紙一起框）"
    if sum(on) == 1:
        return "三條邊＋畫面邊"
    if area_a < 0.85 * area_m:
        return "較小的框（可能是紙上的一塊）"
    return "另一種框法"


def _quad_fields(quad, pw: int, ph: int) -> dict:
    """find_page_quad 的結果 → PageSpec 的 quad_* 欄位（四角誤差、其他候選與標籤、彎曲外框）。"""
    import numpy as np

    out: dict = {"quad_status": quad.status or "ok"}
    if quad.corner_error_px is not None and quad.method != "full_image":
        out["quad_corner_error_px"] = [round(float(v), 2) for v in np.asarray(quad.corner_error_px).ravel()[:4]]
    alts = [np.asarray(a, np.float64) for a in (quad.alternatives or [])]
    scores = list(quad.alternative_scores or [])
    out["quad_alternatives"] = [_pts(a) for a in alts]
    out["quad_alternative_scores"] = [round(float(np.clip(scores[i] if i < len(scores) else 0.0, 0.0, 1.0)), 3) for i in range(len(alts))]
    out["quad_alternative_labels"] = [_alt_label(a, quad.corners, pw, ph, quad, i) for i, a in enumerate(alts)]
    if quad.boundary is not None and len(quad.boundary) >= 4:
        out["source_outline"] = _pts(np.asarray(quad.boundary, np.float64))
    return out


def _outline_from_sides(sides, per_side: int = 24) -> list:
    """四條外框曲線（上、右、下、左；上與下由左到右、左與右由上到下）→ 順時針一圈的點（左上 → 右上 → 右下 → 左下）。"""
    import numpy as np

    if not sides or len(sides) != 4:
        return []
    t, r, b, l = (np.asarray(s, np.float64) for s in sides)

    def sub(a):
        if len(a) <= per_side:
            return a
        idx = np.linspace(0, len(a) - 1, per_side).round().astype(int)
        return a[idx]
    ring = np.vstack([sub(t)[:-1], sub(r)[:-1], sub(b)[::-1][:-1], sub(l)[::-1][:-1]])
    return _pts(ring)


def _dewarp_fields(dres, used: bool, store: Store, geo: dict, user_set: bool = False) -> dict:
    """攤平結果 → PageSpec 的 dewarp_* 欄位（採用時存對應圖）；沒採用的外框候選放進其他候選。
    user_set：四角是使用者拉的（已經確認過，不再請使用者確認外框，也不列其他候選）。"""
    import numpy as np

    # 攤平建議確認外框，只在真的採用了它的結果（攤平、或它量出的四角）時才算；沒採用的外框只放進其他候選
    out: dict = {"dewarp_confidence": round(float(dres.confidence), 3), "dewarp_needs_review": bool(dres.needs_review) and used and not user_set}
    if dres.applied and dres.map_x is not None:
        out["dewarp_map"] = store.put_blob(dres.maps_npz(), "application/x-npz", "npz")
        out["dewarp_source"] = dres.source or "measured"
        out["dewarp_residual_px"] = None if dres.residual_px is None else round(float(dres.residual_px), 3)
        ring = _outline_from_sides(dres.boundary)
        if ring:
            out["source_outline"] = ring
    if user_set:
        return out
    alts = list(geo.get("quad_alternatives", []))
    scores = list(geo.get("quad_alternative_scores", []))
    labels = list(geo.get("quad_alternative_labels", []))
    if dres.pseudo_quad is not None and not used:
        alts.append(_pts(dres.pseudo_quad))
        scores.append(round(float(np.clip(dres.confidence, 0, 1)), 3))
        labels.append("由紙邊量出的外框")
    if dres.candidate_outline and len(dres.candidate_outline) == 4 and dres.corners is not None and not used:
        alts.append(_pts(dres.corners))
        scores.append(round(float(np.clip(np.mean(dres.support) if dres.support else 0.0, 0, 1)), 3))
        labels.append("模型推估的外框（未經量測）")
    out.update({"quad_alternatives": alts, "quad_alternative_scores": scores, "quad_alternative_labels": labels})
    return out


_STATUS_REASON = {
    "low_contrast": "系統對四角的位置沒有把握，四角可能不準",
    "curved_edge": "紙邊是彎的，四角與外框可能不準",
    "multiple_pages": "照片裡有不只一張紙，請確認要的是哪一張",
    "cut_off": "紙有一部分超出畫面，已先用量到的三條邊加畫面邊",
    "not_found": "找不到紙張的邊緣，目前以整張圖為頁面",
}

# low_contrast 是「信心值低或某角誤差大」的總稱：依 find_page_quad 備註裡實際扣分的原因，換成白話（依序取第一個對上的）
_LOW_REASONS = [
    ("頁面與背景對比低", "紙和背景的顏色太接近，紙邊不夠清楚"),
    ("部分邊緣被遮住", "有一段紙邊被遮住或看不清楚"),
    ("某條邊兩側顏色幾乎相同", "有一條邊可能是紙上的線，不是紙邊"),
    ("某條邊外側緊貼著還有字", "有一條邊外面還有字，紙可能比框到的大"),
    ("相鄰兩邊越過角落後仍有邊緣", "框到的可能是紙上的色塊或圖框"),
    ("影像模糊", "照片有點模糊，紙邊不夠清楚"),
    ("同一張紙的其他框法", "同一張紙有幾種差不多的框法，四角可能差幾個像素"),
]
_NEIGHBOR_LABELS = ("另一張紙", "較大的框（可能連旁邊的紙一起框）")


def _decide_review(geo: dict, conf: float, diag: float, c: dict, method: str, quad_notes: Optional[list] = None, dewarped: bool = False) -> None:
    """要不要請使用者確認四角：status 不是 ok、信心值低於 quad_review_confidence、任一角誤差超過 quad_max_corner_err_frac × 對角線、
    或攤平建議確認外框。理由寫成白話一句，依實際的原因寫（旁邊有分數接近的另一張紙、紙邊對比低、紙邊彎曲……），
    不寫信心值數字（紙邊彎曲時信心值本來就很低，那不代表四角錯）。"""
    reasons = []
    status = geo.get("quad_status", "ok")
    labels = list(geo.get("quad_alternative_labels") or [])
    scores = list(geo.get("quad_alternative_scores") or [])
    neighbor = any(lb in _NEIGHBOR_LABELS and (scores[i] if i < len(scores) else 0.0) >= 0.3 for i, lb in enumerate(labels))
    if method == "outline":
        reasons.append("照片中找不到完整的頁面四角，四角是由紙邊量出的外框先填上的")
    elif status == "cut_off" and method != "frame_edges":
        reasons.append("紙的一角超出畫面，那個角是由紙邊延長推出來的")
    elif status == "low_contrast":
        if neighbor:
            reasons.append("旁邊還有一張紙（或框到兩張紙），請確認要的是哪一張")
        joined = "；".join(quad_notes or [])
        reasons.append(next((r for key, r in _LOW_REASONS if key in joined), _STATUS_REASON["low_contrast"]))
    elif status == "curved_edge":
        reasons.append("紙是彎的，已經攤平；外框是量出來的，請確認" if dewarped else _STATUS_REASON["curved_edge"])
    elif status not in ("ok", "user", "not_photo"):
        reasons.append(_STATUS_REASON.get(status, "四角可能不準"))
    if not reasons and conf < float(c.get("quad_review_confidence", 0.6)) and method != "full_image":
        reasons.append("系統對四角的位置沒有把握")
    errs = geo.get("quad_corner_error_px") or []
    lim = float(c.get("quad_max_corner_err_frac", 0.01)) * diag
    if errs and max(errs) > lim:
        # 紙邊彎曲、紙超出畫面時，各角誤差是刻意放大的保守估計，理由已經寫了原因，不再報像素數（免得嚇人又不準）
        if status in ("ok", "low_contrast") and method not in ("outline", "frame_edges"):
            reasons.append(f"有一個角的位置可能差到約 {max(errs):.0f} 像素")
        elif not reasons:
            reasons.append("有一個角的位置可能不準")
    if geo.get("dewarp_needs_review"):
        reasons.append("彎曲紙張攤平的外框有推估的部分")
    # 同樣的理由只留一個，最多兩個串成一句
    seen, uniq = set(), []
    for r in reasons:
        if r not in seen:
            seen.add(r)
            uniq.append(r)
    _review(geo, bool(uniq), ("；".join(uniq[:2]) + "：請拖曳四角確認。") if uniq else "")


def _paper_like(arr, c: dict) -> bool:
    """頁面是不是「白紙上印字」：最常見的顏色夠亮、幾乎沒有彩度。只有這種頁面才做白平衡與去陰影；
    彩色海報、深色投影片做了反而會破壞顏色與對比（白字壓在彩色底上會變得看不清楚）。"""
    import numpy as np

    small = arr[:: max(1, arr.shape[0] // 200), :: max(1, arr.shape[1] // 200)].reshape(-1, 3).astype(np.int32)
    q = (small // 16) * 16 + 8
    keys, counts = np.unique(q, axis=0, return_counts=True)
    dominant = keys[counts.argmax()]
    share = counts.max() / counts.sum()
    chroma = int(dominant.max() - dominant.min())
    return share >= c.get("paper_min_share", 0.25) and dominant.mean() >= c.get("paper_min_brightness", 150) and chroma <= c.get("paper_max_chroma", 40)


def _illumination_spread(arr) -> float:
    """頁面底色的亮度落差：縮圖上用形態學閉運算把字抹掉、只留底色，再取（第 95 百分位 − 第 5 百分位）÷ 中位數。
    拍照時光線、暗角一定讓底色有明暗變化（合成的手機照片實測 0.2 以上）；截圖與乾淨的掃描幾乎是 0。"""
    import cv2
    import numpy as np

    h, w = arr.shape[:2]
    small = cv2.resize(np.ascontiguousarray(arr[..., :3]), (256, max(8, round(256 * h / max(w, 1)))), interpolation=cv2.INTER_AREA).astype(np.float32)
    luma = small @ np.array([0.299, 0.587, 0.114], np.float32)
    bg = cv2.morphologyEx(luma, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (31, 31)))
    bg = cv2.GaussianBlur(bg, (0, 0), 8)
    p5, p50, p95 = np.percentile(bg, [5, 50, 95])
    return float((p95 - p5) / max(p50, 1.0))


def _digital_content(arr, c: dict) -> Optional[str]:
    """攤平後的頁面是不是平塗的數位畫面：有成片完全同色的區域（9×9 鄰域三個通道完全相同）。
    相機拍的影像到處都有感光雜訊與光照漸變，攤平時又重新取樣，不會有這種區域；截圖、軟體匯出的頁面、乾淨的掃描才有。
    是就回傳白話的量測值，否則回傳 None。①已依內容判斷類型（s1_input.classify_image），這裡是第二道防線：
    ①判成照片（例如檔案帶有相機資訊）而畫面其實是數位內容時，不要做白平衡與去光照而改掉原本的顏色。"""
    import numpy as np

    from .s1_input import _flat_map

    step = max(1, int(np.ceil(np.sqrt(arr.shape[0] * arr.shape[1] / 16e6))))
    sub = np.ascontiguousarray(arr[::step, ::step, :3])
    big = float(_flat_map(sub, int(c.get("enhance_flat_window", 9))).mean())
    if big >= float(c.get("enhance_max_flat", 0.25)):
        return f"成片完全同色的像素佔 {big:.0%}"
    return None


def _aspect_from_corners(corners) -> float:
    import math as _m

    top = _m.dist(corners[0], corners[1])
    bottom = _m.dist(corners[3], corners[2])
    left = _m.dist(corners[0], corners[3])
    right = _m.dist(corners[1], corners[2])
    return ((left + right) / 2) / max((top + bottom) / 2, 1e-6)


def _size_candidates(aspect: float, ref, pixel_size, cfg: Config, c: dict, aspect_err: Optional[float] = None) -> list[dict]:
    """依長寬比（與可用的尺度線索）列出尺寸候選，並依 judge() 判定：clear 可自動採用；
    ambiguous 要請使用者在前幾名中選；nonstandard 表示不是常見規格。dpi 只對掃描檔有意義，照片與截圖不傳。"""
    try:
        from ..recognition import page_size
    except Exception:
        return []
    sizes = {k: tuple(v) for k, v in cfg.section("page_sizes").items()}
    hints: dict = {"page_px": tuple(pixel_size)}
    if aspect_err:
        hints["aspect_error"] = aspect_err
    if ref.input_type.value == InputType.SCANNED_PDF and ref.dpi_hint:
        hints["dpi"] = ref.dpi_hint
    try:
        cands = page_size.infer_size(aspect, sizes, hints)
        verdict = page_size.judge(cands)
    except Exception:
        return []
    out = [{"name": x.name, "width_pt": x.width_pt, "height_pt": x.height_pt, "confidence": round(x.confidence, 3), "reason": x.reason, "family": getattr(x, "family", "")} for x in cands[:5]]
    if out:
        out[0]["verdict"] = verdict.get("verdict")
        if verdict.get("verdict") != "clear":
            out[0]["confidence"] = min(out[0]["confidence"], 0.5)  # 不能自動採用：請使用者選
    return out


# ---------- 照片的尺寸（s2.size 的照片路線）：長寬比的誠實誤差、吸附標準尺寸、重新攤平成標準長寬比 ----------


_CAMERA_RATIOS = (4 / 3, 3 / 2, 16 / 9, 1.0)  # 相機原始畫面常見的長寬比（長邊 ÷ 短邊）


def _camera_ratio(w: int, h: int, tol: float = 0.005) -> bool:
    """影像的長寬比是不是相機原始畫面的常見比例（4:3、3:2、16:9、1:1；相對差 tol 以內）。"""
    import math

    r = max(w, h) / max(min(w, h), 1)
    return any(abs(math.log(r / x)) <= tol for x in _CAMERA_RATIOS)


def _exif_focal(im: Image.Image, size: tuple[int, int], c: dict) -> tuple[Optional[float], bool, str, bool]:
    """照片 EXIF 的 35mm 等效焦距 → 焦距（像素）。回傳（焦距或 None、有沒有相機資訊、白話說明、是不是相機原始畫面）。
    35mm 等效焦距只對沒裁切過的照片成立（主點也才在畫面中央），所以三個條件都要成立才採用：
      1. 有相機廠牌或型號（Make、Model）；
      2. EXIF 記的原始像素寬高（PixelXDimension、PixelYDimension）與實際影像的長寬比相差不超過 size_exif_crop_tol
         （縮小過的照片長寬比不變，照樣可用）；
      3. 影像的長寬比是相機原始畫面的常見比例（4:3、3:2、16:9、1:1，相對差 size_frame_ratio_tol 以內）：
         編修軟體裁切後常把原始寬高也改成裁切後的大小，條件 2 抓不到，靠這一條。
    「相機原始畫面」＝條件 1 成立、條件 3 成立、條件 2 不違反（沒有寬高記錄也算）：整張圖就是相機的畫面，不是紙。
    設定 use_exif_focal = false 可關掉焦距（相機原始畫面照樣判斷）。"""
    import math

    try:
        ex = im.getexif()
    except Exception:  # noqa: BLE001 —— 讀不到 EXIF 就當沒有
        return None, False, "", False
    camera = bool(ex.get(271) or ex.get(272))
    try:
        sub = ex.get_ifd(0x8769)
    except Exception:  # noqa: BLE001
        sub = {}
    w, h = size
    dims = (sub.get(0xA002), sub.get(0xA003))
    dims_ok = True
    if all(isinstance(v, int) and v > 0 for v in dims):
        r0, r1 = max(dims) / min(dims), max(w, h) / max(min(w, h), 1)
        dims_ok = abs(math.log(r0 / r1)) <= float(c.get("size_exif_crop_tol", 0.003))
    frame_ok = _camera_ratio(w, h, float(c.get("size_frame_ratio_tol", 0.005)))
    original = camera and dims_ok and frame_ok
    f35 = sub.get(0xA405)
    if not c.get("use_exif_focal", True) or not f35:
        return None, camera, "", original
    if not camera:
        return None, camera, f"EXIF 有焦距（35mm 等效 {float(f35):g} mm），但沒有相機資訊，不確定是原始照片，不採用", original
    if not dims_ok or not frame_ok:
        return None, camera, f"EXIF 有焦距（35mm 等效 {float(f35):g} mm），但照片被裁切過，不採用", original
    from ..recognition import page_geometry as pg

    fpx = pg.focal_from_35mm(float(f35), (w, h))
    return fpx, camera, f"依 EXIF 的焦距（35mm 等效 {float(f35):g} mm）反推透視", original


def _ring_corners(ring) -> Optional[list]:
    """彎曲外框（左上 → 右上 → 右下 → 左下依序、每邊點數相同）→ 四條邊各自起點，就是量到的紙角。"""
    import numpy as np

    if ring is None:
        return None
    b = np.asarray(ring, np.float64)
    if b.ndim != 2 or len(b) < 8 or len(b) % 4:
        return None
    n = len(b) // 4
    return [b[0], b[n], b[2 * n], b[3 * n]]


def _photo_aspect(quad, method: str, aspect: float, dres, from_dres: bool, size: tuple[int, int], focal_px: Optional[float], camera: bool, c: dict,
                  media_type: str = "", original: Optional[bool] = None) -> dict:
    """照片頁面的長寬比與「誠實的」誤差，給尺寸判斷用（不改工作影像）。
    誤差分兩種情況混合：窄（多半的情況：平的紙、透視反推準）與寬（照片被裁切過而主點不在中央、紙彎曲、四角是推估的）。
    窄的誤差 = estimate_aspect 的誤差與下限 size_aspect_floor；寬的誤差另加「主點偏移」的敏感度（page_geometry.aspect_uncertainty）。
    寬的權重：有相機 EXIF 時最小（多半是原始照片；但 original=False，也就是 EXIF 有相機資訊、照片卻被裁切過時，
    窄的誤差另加主點偏移的敏感度、權重和 PNG 一樣），沒有 EXIF 的 JPEG 次之（聊天軟體轉傳，多半沒裁切），PNG 較大
    （不會是相機原檔，常是截圖裡的照片）；彎的紙（紙邊彎曲、或採用了彎曲攤平）、推估的四角最大。
    四角各自的誤差很大（捲起的角、被遮住）時，用四角誤差重新傳播長寬比的誤差。

    四角本身不可靠時（allow_snap = False，原因寫在 unsure_reason）不吸附、不重新攤平，只列出最接近的規格請使用者確認：
    照片裡不只一張紙（multiple_pages）、紙超出畫面（cut_off、frame_edges）、四角是攤平時量出的外框（outline）、
    或四角的信心值低於 quad_review_confidence、status 是 low_contrast（紙彎曲時信心值本來就低，那種情況另用彎紙的誤差，不算）。
    四角信心值偏低時，窄的誤差另加 size_aspect_lowconf ×（1 − 信心值 ÷ quad_review_confidence）。
    使用者拉過的四角一律可靠。"""
    import math

    import numpy as np

    from ..recognition import page_geometry as pg

    a = float(aspect)
    est = getattr(quad, "aspect", None) if quad is not None else None
    rel = float(est.error) / max(float(est.value), 1e-9) if est is not None and est.value else 0.0
    amethod = getattr(quad, "aspect_method", "") if quad is not None else ""
    curved = (quad is not None and quad.status == "curved_edge") or (from_dres and dres is not None and dres.applied)
    corners = None
    if from_dres and dres is not None and dres.corners is not None:
        corners = np.asarray(dres.corners, np.float64)
    elif quad is not None and quad.method != "full_image":
        corners = np.asarray(quad.corners, np.float64)
    unc = {"pp": 0.0, "focal": 0.0}
    if corners is not None and corners.shape == (4, 2):
        try:
            unc = pg.aspect_uncertainty(corners, size, focal_px)
        except Exception:  # noqa: BLE001
            pass
        cerr = getattr(quad, "corner_error_px", None) if quad is not None and not from_dres else None
        if cerr is not None and float(np.max(cerr)) > 1.0:
            try:  # find_page_quad 的長寬比誤差是在角落誤差放大之前算的：用最後的四角誤差重新傳播
                e2, _, _ = pg.estimate_aspect(corners, size, np.asarray(cerr, np.float64), {"focal_px": focal_px} if focal_px else None)
                rel = max(rel, float(e2.error) / max(float(e2.value), 1e-9))
            except Exception:  # noqa: BLE001
                pass
    floor = float(c.get("size_aspect_floor", 0.005))
    if curved or method in ("outline", "frame_edges"):
        sig_n = math.hypot(rel, float(c.get("size_aspect_floor_curved", 0.03)))
        sig_w = max(sig_n, float(c.get("size_aspect_wide_curved", 0.12)))
        q = float(c.get("size_wide_weight_curved", 0.35))
        kind = "curved"
    else:
        if amethod in ("focal_prior", "side_ratio"):
            floor = max(floor, 2 * floor)
        sig_n = math.hypot(rel, floor)
        cropped = camera and original is False  # 有相機資訊、卻不是原始畫面（_exif_focal 判定裁切過）：主點多半不在中央
        if cropped:
            sig_n = math.hypot(sig_n, unc["pp"])
        sig_w = math.hypot(sig_n, 1.5 * unc["pp"], float(c.get("size_aspect_wide", 0.02)))
        if cropped:
            q = float(c.get("size_wide_weight_png", 0.15))
        elif camera:
            q = float(c.get("size_wide_weight_exif", 0.02))
        elif media_type == "image/png":
            q = float(c.get("size_wide_weight_png", 0.15))
        else:
            q = float(c.get("size_wide_weight", 0.05))
        kind = "flat"
    # 四角可不可靠（使用者拉的四角一律可靠）
    review_conf = float(c.get("quad_review_confidence", 0.6))
    status = (getattr(quad, "status", "") or "ok") if quad is not None else "ok"
    qconf = float(getattr(quad, "confidence", 1.0)) if quad is not None else 1.0
    unsure = ""
    if method != "user" and status != "user":
        if method == "outline":
            unsure = "四角是由紙邊量出的外框，還沒確認"
        elif method == "frame_edges" or status == "cut_off":
            unsure = "紙有一部分超出畫面，量到的長寬比不是整張紙的"
        elif status == "multiple_pages":
            unsure = "照片裡不只一張紙，不確定框到的是哪一張"
        elif not curved and (status == "low_contrast" or qconf < review_conf):
            unsure = "系統對四角的位置沒有把握"
        if not curved and qconf < review_conf:
            sig_n = math.hypot(sig_n, float(c.get("size_aspect_lowconf", 0.02)) * (1.0 - max(qconf, 0.0) / max(review_conf, 1e-6)))
            sig_w = max(sig_w, sig_n)
    return {"aspect": a, "sig_n": sig_n, "sig_w": sig_w, "q": q, "kind": kind, "method": amethod, "pp": unc["pp"], "curved": bool(curved),
            "allow_snap": not unsure, "unsure_reason": unsure}


def _photo_sizes(sizes: dict, c: Optional[dict]) -> tuple[dict, dict]:
    """照片用的規格表：[page_sizes] 再加上 [page] size_photo_extra（台灣常用的 16 開、8 開、B5／B4（JIS）、A6、Legal、
    相片與卡片；只給照片用，截圖與掃描 PDF 的路線不變）。回傳（規格表、先驗權重）。"""
    out = dict(sizes)
    priors: dict = {}
    for row in (c or {}).get("size_photo_extra", []) or []:
        try:
            name, w, h = str(row[0]), float(row[1]), float(row[2])
        except (TypeError, ValueError, IndexError):
            continue
        if name in out or w <= 0 or h <= 0:
            continue
        out[name] = (w, h)
        if len(row) > 3:
            try:
                priors[name] = float(row[3])
            except (TypeError, ValueError):
                pass
    return out, priors


def _photo_size(info: dict, sizes: dict, user_wh: Optional[tuple[float, float]], page_px: tuple[int, int], c: Optional[dict] = None) -> dict:
    """照片的尺寸決定：使用者填的尺寸永遠優先；否則交給 page_size.decide（吸附標準尺寸、或照量到的長寬比）。
    回傳 decide 的結果，另加 target_aspect（工作影像要攤平成的長寬比；None 表示照目前的）、basis（user、standard、measured）。
    使用者填的：直式橫式和紙相反時寬高對調（swapped，原本填的寬高放在 user_wh）；長寬比和量到的差超過
    max(3 × 窄的誤差, size_user_mismatch) 時照樣用，但記下 mismatch（量到的長寬比、相差多少），備註會提醒。"""
    import math

    from ..recognition import page_size

    c = c or {}
    a = info["aspect"]
    if user_wh is not None:
        uw, uh = user_wh
        ua = uh / uw
        swapped = False
        if (ua - 1) * (a - 1) < 0 and abs(math.log(ua / a)) > 0.25:
            # 填的是直式、紙卻是橫的（或反過來）：寬高對調，數字照用
            uw, uh, ua, swapped = uh, uw, uw / uh, True
        lim = max(3.0 * float(info.get("sig_n", 0.0) or 0.0), float(c.get("size_user_mismatch", 0.02)))
        diff = math.log(ua / a)
        mismatch = {"measured": a, "rel": math.exp(diff) - 1} if abs(diff) > lim else None
        # 工作影像要不要重新攤平：和「沒有使用者尺寸時」會用的長寬比相差在 size_keep_image_rel 之內就不重做（同一張工作影像，③不重跑）。
        # 例：自動推斷吸附到 √2 家族（工作影像是 √2），使用者在「這張紙是哪個尺寸？」選 A5（長寬比比 √2 長 0.33%）→ 工作影像不變，
        # 頁面的長寬比用 A5 的確切值；選 Letter（差 9%）→ 重新攤平成 Letter 的長寬比（③要重跑）。
        auto = _photo_size(info, sizes, None, page_px, c)
        work = float(auto.get("target_aspect") or a)
        keep = abs(math.log(ua / work)) <= float(c.get("size_keep_image_rel", 0.004))
        table, _ = _photo_sizes(sizes, c)
        return {"snapped": False, "verdict": "user", "name": "", "user_name": _standard_name(uw, uh, table), "width_pt": uw, "height_pt": uh,
                "aspect": ua, "confidence": 1.0, "basis": "user", "target_aspect": work if keep else ua, "keep_image": keep, "swapped": swapped,
                "user_wh": tuple(user_wh), "mismatch": mismatch, "candidates": [], "reason": "使用者填的尺寸", "confirm": False,
                "auto_width_pt": float(auto["width_pt"])}  # 沒有使用者尺寸時會用的頁寬（PageSpec.estimated_width_pt）
    cues = info.get("scale_cues")
    hints = {"aspect_error": info["sig_n"] * a, "aspect_error_wide": info["sig_w"] * a, "wide_weight": info["q"], "page_px": tuple(page_px),
             "allow_snap": bool(info.get("allow_snap", True)), "unsure_reason": info.get("unsure_reason", "")}
    if info.get("line_pitch_px"):
        hints["line_pitch_px"] = info["line_pitch_px"]
    table, priors = _photo_sizes(sizes, c)
    if cues is not None:
        # 掃描器 dpi 只有在「像素 ÷ dpi」剛好吻合某個規格（dpi_match_rel 之內，預設 1.5%）時才是可信的絕對尺度（不必請使用者確認）。
        # 不吻合（例如手機掃描 App 標 300 dpi、像素卻是任意裁出來的；或紙本來就不是標準尺寸）就不用這個 dpi，照一般照片處理
        # （審查：300 dpi、寬 190 mm 的整頁圖以前被悄悄判成 B5、信心 0.989、不問）。
        if getattr(cues, "dpi", None) is not None:
            match = _dpi_standard_match(cues, table)
            if match:
                hints["scale_trusted"] = True
            else:
                info["scale_cues"] = cues = _drop_dpi(cues)
        hints["scale_cues"] = cues
    params = {"auto_accept": float(c.get("size_auto_accept", 0.6))}
    if priors:
        params["size_priors"] = priors
    d = page_size.decide(a, table, hints, params)
    d["basis"] = "standard" if d["snapped"] else "measured"
    d["target_aspect"] = (d.get("work_aspect") or d["aspect"]) if d["snapped"] else None
    d["auto_accept"] = params["auto_accept"]
    return d


def _dpi_standard_match(cues, table: dict) -> str:
    """掃描 dpi 推得的頁面寬高（像素 ÷ dpi）和規格表裡某個尺寸（含轉 90° 的方向）的寬、高都相差在 dpi_match_rel 之內 → 回傳名稱，否則空字串。"""
    import math

    d = getattr(cues, "dpi", None)
    if not d:
        return ""
    rel = float((cues.params or {}).get("dpi_match_rel", 0.015))
    w = float(d["width_pt"])
    h = float(cues.page_px[1]) / float(d["dpi"]) * 72.0
    for name, (sw, sh) in table.items():
        for a, b in ((sw, sh), (sh, sw)):
            if abs(math.log(w / a)) <= rel and abs(math.log(h / b)) <= rel:
                return name
    return ""


def _drop_dpi(cues):
    """不採用掃描 dpi（推得的大小不是常見規格）：回傳去掉 dpi 線索的複本，另記下原本的 dpi 與推得的大小（摘要與備註用）。"""
    import dataclasses

    d = cues.dpi
    w_mm = float(d["width_pt"]) * 25.4 / 72.0
    h_mm = float(cues.page_px[1]) / float(d["dpi"]) * 25.4
    note = f"檔案標的 {float(d['dpi']):g} dpi 換算成 {w_mm:.0f} × {h_mm:.0f} mm，不是常見規格，所以不採用（當成一般照片，請你確認尺寸）"
    return dataclasses.replace(cues, dpi=None, dpi_rejected={"dpi": float(d["dpi"]), "width_mm": round(w_mm, 1), "height_mm": round(h_mm, 1)},
                               notes=list(cues.notes) + [note])


def _standard_name(w: float, h: float, table: dict, tol_pt: float = 1.5) -> str:
    """寬高（pt）剛好是規格表裡的某個尺寸（或它轉 90° 的另一方向）時回傳名稱（例如「A5 直」「B5 橫（JIS）」），否則空字串。
    使用者在介面上點「A5」送出的修正單是 mm 取到 0.1，換成 pt 最多差 0.15 pt。"""
    from ..recognition import page_size

    for name, (sw, sh) in table.items():
        if abs(sw - w) <= tol_pt and abs(sh - h) <= tol_pt:
            return name
    for name, (sw, sh) in table.items():
        if abs(sh - w) <= tol_pt and abs(sw - h) <= tol_pt and abs(sw - sh) > tol_pt:
            return page_size._rotated_name(name, sh, sw)
    return ""


def _scale_cues(page, im0, corners, size: tuple[int, int], focal_px: Optional[float], aspect: float, c: dict, dpi: Optional[float] = None,
                camera: bool = False):
    """量尺度線索（recognition/scale_cues）。page：攤平後的頁面影像；im0：原始照片（讀 EXIF 的對焦距離）；corners：頁面四角
    （來源影像像素）；focal_px：EXIF 換算的焦距（像素，照片沒被裁切才有）。設定 size_use_scale_cues = false 時不量（回傳 None）。
    量失敗也回傳 None（不中斷②）。"""
    if not c.get("size_use_scale_cues", True):
        return None
    try:
        import numpy as np

        from ..recognition import scale_cues

        params = dict(c.get("size_cue_params") or {})
        focus = None
        if im0 is not None and focal_px and corners is not None:
            raw = scale_cues.read_focus_exif(im0)
            if raw is not None and (raw["source"] != "AppleFocusDistanceRange" or c.get("size_focus_apple", False)):
                focus = scale_cues.focus_width_mm(raw, np.asarray(corners, np.float64), size, float(focal_px), float(aspect), params)
        return scale_cues.measure(page, params, exif_focus=focus, dpi=dpi, camera=camera)
    except Exception:  # noqa: BLE001 —— 線索量不到就只靠先驗
        return None


def _photo_candidates(d: dict) -> list[dict]:
    """照片的尺寸候選（給 PageSpec.size_candidates）：格式與以前相同（名稱、寬 pt、高 pt、信心值、依據、家族），
    第一個另附 verdict：snapped（已吸附到這個規格）、ambiguous（幾個規格分不出來，先用了這一個，請使用者選）、
    near（最接近這個規格但沒有套用：差太多或四角不可靠，請使用者確認）、nonstandard（不是常見規格）、user（使用者填的）。
    已採用或最接近的規格排第一個（ambiguous、near 時它不一定是信心值最高的）。"""
    cap = float(d.get("conf_cap", 1.0))  # 不確定整張圖是不是頁面時，候選的信心值也不超過這個
    out = [{"name": x.name, "width_pt": x.width_pt, "height_pt": x.height_pt, "confidence": round(min(x.confidence, cap), 3), "reason": x.reason, "family": x.family}
           for x in d.get("candidates") or []]
    lead = d.get("name") if d.get("snapped") else d.get("near")
    if lead:
        k = next((i for i, x in enumerate(out) if x["name"] == lead), None)
        if k:
            out.insert(0, out.pop(k))
    if out:
        out[0]["verdict"] = "user" if d.get("basis") == "user" else d.get("verdict", "snapped" if d.get("snapped") else "nonstandard")
    return out


def _photo_size_fields(d: dict, info: dict) -> dict:
    """尺寸決定 → PageSpec 的 size_* 欄位（給前端顯示「這是推斷的、可以改」）。ambiguous 也有 size_name（先用的那個規格），
    信心值低於 size_auto_accept，介面應請使用者選。"""
    user = d.get("basis") == "user"
    out = {"size_name": d.get("name", "") if d.get("snapped") else (d.get("user_name", "") if user else ""), "size_basis": d.get("basis", ""),
           "size_inferred": not user}
    if info.get("aspect") is not None:
        out["measured_aspect_ratio"] = round(float(info["aspect"]), 5)
        out["measured_aspect_error"] = round(float(info.get("sig_n", 0.0)), 4)
    # 要不要請使用者確認（使用者填的、或可信的掃描 dpi 吻合某個規格時不問）；給介面的按鈕（第一個是預選）
    accept = float(d.get("auto_accept", 0.6))
    confirm = (not user) and (bool(d.get("confirm", True)) or float(d.get("confidence", 0.0)) < accept)
    out["size_confirm"] = confirm
    out["size_confirm_reason"] = (d.get("confirm_reason") or "low_confidence") if confirm else ""
    cap = float(d.get("conf_cap", 1.0))
    out["size_choices"] = [{"name": x.name, "width_pt": round(float(x.width_pt), 3), "height_pt": round(float(x.height_pt), 3),
                            "confidence": round(min(float(x.confidence), cap), 3)} for x in (d.get("choices") or [])] if not user else []
    cues = info.get("scale_cues")
    if cues is not None:
        out["size_cues"] = cues.summary()
    return out


def _photo_size_unknown(pw: int, ph: int, user_wh: Optional[tuple[float, float]]) -> dict:
    """照片裡找不到紙（以整張圖為頁面，而且整張圖是相機的畫面、不是紙）：整張照片的長寬比跟紙無關，不拿來猜規格。
    使用者填了尺寸就用寬度（高度照整張圖的比例，備註寫明高度沒有採用、請拉四角），
    沒有就把長邊假設成 A4 的長邊（文件照片最常見），信心值很低。"""
    long_pt = 841.89
    w = long_pt if pw >= ph else long_pt * pw / ph
    if user_wh is not None:
        return {"snapped": False, "verdict": "user", "name": "", "width_pt": user_wh[0], "height_pt": user_wh[0] * ph / pw, "aspect": ph / pw, "confidence": 1.0,
                "basis": "user", "target_aspect": None, "user_wh": tuple(user_wh), "candidates": [], "reason": "使用者填的尺寸", "auto_width_pt": w}
    return {"snapped": False, "verdict": "assumed", "name": "", "width_pt": w, "height_pt": w * ph / pw, "aspect": ph / pw, "confidence": 0.05,
            "basis": "assumed", "target_aspect": None, "candidates": [], "reason": "照片裡找不到紙的邊緣"}


def _whole_image_size(arr, quad, whole_ok: bool, cam_frame: bool, sizes: dict, user_wh: Optional[tuple[float, float]], c: dict, media_type: str,
                      geo: dict, dpi: Optional[float] = None, camera: bool = False):
    """照片以整張圖為頁面時的尺寸（s2.size）。回傳（工作影像、來源 → 頁面的矩陣、長寬比）；決定放進 geo["_size"]、geo["_size_info"]。
    分三種：
      whole       find_page_quad 判定整張圖就是頁面（status ok：四周是均勻的頁邊色、或沒有感光雜訊），而且不是相機的原始畫面
                  → 整張圖的長寬比就是紙的，照平的紙判斷（吸附標準規格；吸附或使用者填了尺寸時整張圖重新取樣成那個長寬比）。
      maybe_page  找不到紙（not_found 等），但整張圖不是相機的畫面比例（4:3、3:2、16:9、1:1；是相機比例但光照完全均勻也算）、
                  也沒有相機原檔的 EXIF → 可能是掃描 App 裁好的頁面：長寬比剛好符合標準規格才用那個規格，信心值最多 size_maybe_page_conf；
                  不符合就當找不到。使用者填的尺寸長寬比和整張圖相符才寬高都用。
      frame       其他（相機原始畫面、或整張圖是 4:3 等相機比例又有拍照的明暗變化）→ 整張照片的長寬比跟紙無關，不猜規格（_photo_size_unknown）。
    相機原始畫面：EXIF 有相機廠牌型號、沒被裁切（_exif_focal）；「整頁拍攝」的相機比例畫面也算，但沒有雜訊的數位畫面不算。"""
    import math

    ph, pw = arr.shape[:2]
    full_m = [1 / pw, 0, 0, 0, 1 / pw, 0, 0, 0, 1]
    camratio = _camera_ratio(pw, ph, float(c.get("size_frame_ratio_tol", 0.005)))
    noiseless = any("無雜訊" in n for n in (getattr(quad, "notes", None) or []))
    # 相機比例的畫面，光照又幾乎完全均勻（底色亮度落差低於 enhance_uniform_max）：不是拍的照片（拍照一定有明暗變化），
    # 是掃描或軟體輸出、剛好是 16:9 之類的比例（例如掃描 App 裁好的投影片）
    uniform = camratio and not noiseless and _illumination_spread(arr) < float(c.get("enhance_uniform_max", 0.03))
    if whole_ok and not (cam_frame or (camratio and not noiseless and not uniform)):
        mode = "whole"
    elif not whole_ok and not cam_frame and (not camratio or uniform):
        mode = "maybe_page"
    else:
        mode = "frame"
    if mode == "frame":
        geo["_size"], geo["_size_info"] = _photo_size_unknown(pw, ph, user_wh), {"aspect": None, "kind": "frame"}
        return arr, full_m, ph / pw
    info = _whole_image_info(pw, ph, c, media_type)
    info["kind"] = mode
    # 尺度線索；整張圖就是頁面（掃描）時另用檔案的 dpi（掃描器的常見值、沒有相機資訊才算，吻合某個規格就不必請使用者確認）
    info["scale_cues"] = _scale_cues(arr, None, None, (pw, ph), None, ph / pw, c, dpi=dpi if mode == "whole" else None, camera=camera)
    d = _photo_size(info, sizes, user_wh, (pw, ph), c)
    if mode == "maybe_page":
        if d.get("basis") == "user" and d.get("mismatch"):
            # 你填的長寬比和整張圖不符：整張圖不是頁面，只用寬度
            geo["_size"], geo["_size_info"] = _photo_size_unknown(pw, ph, user_wh), {"aspect": None, "kind": "frame"}
            return arr, full_m, ph / pw
        if d.get("basis") != "user":
            if not d.get("snapped"):
                geo["_size"], geo["_size_info"] = _photo_size_unknown(pw, ph, None), {"aspect": None, "kind": "frame"}
                return arr, full_m, ph / pw
            d["conf_cap"] = float(c.get("size_maybe_page_conf", 0.4))
            d["confidence"] = min(float(d["confidence"]), d["conf_cap"])
            d["verdict"] = "ambiguous"
    image, matrix, aspect = arr, full_m, ph / pw
    tgt = d.get("target_aspect")
    if tgt:
        if abs(math.log(tgt / (ph / pw))) > float(c.get("size_reaspect_min_rel", 0.001)):
            image, matrix = _resample_whole(arr, tgt)
        aspect = float(d.get("aspect") or tgt)  # 頁面用規格的確切長寬比；工作影像是家族的標準長寬比（見 _image_geometry）
    geo["_size"], geo["_size_info"] = d, info
    return image, matrix, aspect


def _whole_image_info(pw: int, ph: int, c: dict, media_type: str) -> dict:
    """整張圖就是頁面（掃描 App 裁好的、平台掃描存成影像）：長寬比就是整張圖的，誤差照平的紙
    （窄 size_aspect_floor；寬 size_aspect_wide，給掃描 App 自己的透視校正可能偏一點）。"""
    floor = float(c.get("size_aspect_floor", 0.005))
    q = float(c.get("size_wide_weight_png", 0.15)) if media_type == "image/png" else float(c.get("size_wide_weight", 0.05))
    return {"aspect": ph / pw, "sig_n": floor, "sig_w": max(floor, float(c.get("size_aspect_wide", 0.02))), "q": q, "kind": "whole",
            "method": "image", "pp": 0.0, "curved": False, "allow_snap": True, "unsure_reason": ""}


def _resample_whole(arr, target: float):
    """整張圖當頁面時改成指定的長寬比（高 ÷ 寬）：寬度不變、高度縮放。回傳（新影像、來源 → 頁面相對座標的矩陣）。"""
    import cv2

    h, w = arr.shape[:2]
    hn = max(1, int(round(w * float(target))))
    if hn == h:
        return arr, [1 / w, 0, 0, 0, 1 / w, 0, 0, 0, 1]
    new = cv2.resize(arr, (w, hn), interpolation=cv2.INTER_AREA if hn < h else cv2.INTER_LINEAR)
    return new, [1 / w, 0, 0, 0, (hn / h) / w, 0, 0, 0, 1]


def _reaspect(arr, quad, flat, H, dres, from_dres: bool, target: float, params: dict):
    """把攤平後的工作影像改成指定的長寬比（高 ÷ 寬）。只做透視攤平的：用同一組四角、指定長寬比重新攤平；
    彎曲攤平（或攤平函數量出的四角）的：寬度不變、高度縮放，逐像素對應圖一起縮放後從原照片重新取樣（不重複內插）。
    回傳（新影像、新的單應矩陣）；dres 的 image、map_x、map_y、homography 會就地更新（存檔的對應圖才對得上）。"""
    import dataclasses

    import cv2
    import numpy as np

    from ..recognition import page_geometry as pg

    if not from_dres:
        q2 = dataclasses.replace(quad, aspect_ratio=float(target))
        new, H2 = pg.rectify(arr, q2, {**params, "dewarp": False})
        return new, H2
    Ho, Wo = flat.shape[:2]
    Hn = max(1, int(round(Wo * float(target))))
    S = np.diag([1.0, Hn / Ho, 1.0])
    if dres.map_x is not None and dres.map_y is not None and dres.map_x.shape == (Ho, Wo):
        mx = cv2.resize(np.asarray(dres.map_x, np.float32), (Wo, Hn), interpolation=cv2.INTER_LINEAR)
        my = cv2.resize(np.asarray(dres.map_y, np.float32), (Wo, Hn), interpolation=cv2.INTER_LINEAR)
        new = cv2.remap(np.ascontiguousarray(arr), mx - 0.5, my - 0.5, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
        dres.map_x, dres.map_y = mx, my
    else:
        new = cv2.resize(flat, (Wo, Hn), interpolation=cv2.INTER_AREA if Hn < Ho else cv2.INTER_LINEAR)
    H2 = S @ np.asarray(H, np.float64)
    dres.image = new
    if dres.homography is not None:
        dres.homography = S @ np.asarray(dres.homography, np.float64)
    return new, H2


def _size_note(d: dict, info: dict) -> str:
    """給使用者看的尺寸說明（白話一句）：推斷的就說是推斷、可以改。"""
    mm = 25.4 / 72
    wmm, hmm = d["width_pt"] * mm, d["height_pt"] * mm

    def f(v: float) -> str:
        return f"{v:.1f}".rstrip("0").rstrip(".")

    whole = info.get("kind") in ("whole", "maybe_page")
    if d.get("basis") == "user":
        if d.get("target_aspect") is None:
            uh = (d.get("user_wh") or (0, 0))[1] * mm
            hint = f"你填的高度 {f(uh)} mm 沒有採用；" if uh else ""
            return (f"頁面寬度用你填的 {f(wmm)} mm（照片裡找不到紙的邊緣，長寬比只能照整張照片，高度因此是 {f(hmm)} mm）；"
                    f"{hint}請拖曳四角框出紙張，就會照你填的寬高。")
        where = "整張圖已重新取樣成這個長寬比" if whole else "工作影像已攤平成這個長寬比"
        if d.get("swapped"):
            ow, oh = (v * mm for v in d.get("user_wh") or (d["height_pt"], d["width_pt"]))
            filled = "橫式" if ow > oh else "直式"
            paper = "直的" if hmm > wmm else "橫的"
            note = (f"你填的是{filled} {f(ow)} × {f(oh)} mm，照片裡的紙是{paper}，已把寬高對調：頁面尺寸用 {f(wmm)} × {f(hmm)} mm，"
                    f"{where}。")
        else:
            label = f"你選的「{d['user_name']}」" if d.get("user_name") else "你填的 "
            tail = "（和照片裡的紙長寬比相同，工作影像不必重新攤平）。" if d.get("keep_image") else f"，{where}。"
            note = f"頁面尺寸用{label}{f(wmm)} × {f(hmm)} mm{tail}"
        mis = d.get("mismatch")
        if mis:
            note += (f"提醒：你填的尺寸長寬比是 {d['aspect']:.3f}，照片量到 {mis['measured']:.3f}，相差 {100 * abs(mis['rel']):.0f}%，"
                     f"已照你填的；如果填錯請修改。")
        return note
    if d.get("verdict") == "assumed" or info.get("aspect") is None:
        return f"照片裡找不到紙的邊緣，量不出頁面的長寬比；尺寸先假設為 {f(wmm)} × {f(hmm)} mm，請拖曳四角框出紙張或輸入實際尺寸。"
    lead = ""
    if info.get("kind") == "maybe_page":
        lead = "照片裡找不到紙的邊緣，但整張圖的長寬比剛好符合常見規格，可能是掃描 App 裁好的頁面；"
    elif info.get("kind") == "whole":
        lead = "整張圖就是頁面；"
    rej = getattr(info.get("scale_cues"), "dpi_rejected", None)
    if rej:
        lead += f"檔案標的 {rej['dpi']:g} dpi 換算成 {f(rej['width_mm'])} × {f(rej['height_mm'])} mm，不是常見規格，所以沒有照 dpi；"
    if d.get("snapped") and d.get("confirm_reason") == "same_shape":
        # 長寬比相同的尺寸有好幾個（A3、A4、A5…）：照片量不出實際大小，一律請使用者確認
        others = [x.name for x in (d.get("family_sizes") or []) if x.name != d["name"]][:5]
        why = (f"依字的大小等線索，「{d['name']}」最像" if d.get("scale_observable") else f"沒有其他線索，先用最常見的「{d['name']}」")
        return (f"{lead}推斷頁面是「{d['name']}」（{f(wmm)} × {f(hmm)} mm）；但{'、'.join(others)}的長寬比都一樣，"
                f"照片量不出實際大小（{why}）。這是推斷的，請確認是哪一個尺寸，不對請改選。")
    if d.get("verdict") == "ambiguous":
        return (f"{lead}推斷頁面可能是「{d['name']}」（{f(wmm)} × {f(hmm)} mm，信心值 {d['confidence']:.2f}；{d['reason']}）。"
                f"這是推斷的，請選正確的尺寸或輸入實際尺寸。")
    if d.get("snapped"):
        return f"{lead}推斷頁面是「{d['name']}」（{f(wmm)} × {f(hmm)} mm，信心值 {d['confidence']:.2f}；{d['reason']}）。這是推斷的，如果不對請改成實際尺寸。"
    if d.get("verdict") == "near":
        return f"{lead}頁面尺寸先用推估的 {f(wmm)} × {f(hmm)} mm（{d['reason']}）。如果其實是「{d['near']}」請改選，不是就請輸入實際尺寸。"
    return f"{lead}頁面尺寸是推估的 {f(wmm)} × {f(hmm)} mm（{d['reason']}），請輸入實際尺寸。"


def geometry_key(spec: PageSpec) -> str:
    """③只依賴頁面幾何與工作影像，不依賴比例尺：改尺寸不必重跑辨識。
    影像輸入（照片、截圖）的③只讀工作影像的像素（影像產線），頁面的長寬比由工作影像本身決定（像素寬高已在雜湊裡），
    所以不放 aspect_ratio：照片在長寬比相同的家族裡改選尺寸（A4 → A5，頁面長寬比只差規格捨入的 0.33%）時工作影像不變、
    ③不重跑。PDF（quad_method 是 pdf_box）的③會用 aspect_ratio，照舊放進去。"""
    if spec.quad_method == "pdf_box":
        return "|".join([spec.working_image.sha256, repr(spec.source_to_page), repr(spec.aspect_ratio), repr(spec.rotation_applied)])
    return "|".join([spec.working_image.sha256, repr(spec.source_to_page), repr(tuple(spec.working_image_size)), repr(spec.rotation_applied)])

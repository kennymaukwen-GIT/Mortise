"""尺度掃描：同一份輸入只改頁面大小，看⑤設定、⑥輸出、⑦驗證的分數會不會跟著跳。

    python -m mortise.eval.scale_sweep --out 目錄 [--inputs slide_photo,doc_photo,doc_curved,doc_native,slide_screenshot]
        [--k 0.5,0.6,0.71,0.85,1.0,1.18,1.41,1.7,2.0] [--formats pdf,docx_fixed,docx_flow,pptx,svg]
        [--set verify.render_dpi=100 ...] [--fixtures tests/fixtures] [--work 工作目錄]
    python -m mortise.eval.scale_sweep --table 目錄/sweep.json      ← 只把結果印成表

為什麼要有這個工具
  照片量不出實際大小，②推斷的頁面尺寸（A4、16:9 簡報……）可能和真正的大小差好幾成；使用者也可以在結果卡片改尺寸。
  同一張照片只是頁面大小不同，內容（字的相對大小、位置、換行）完全一樣，⑦的分數就應該一樣。
  第三輪的成績單發現同一張投影片照片只改頁寬，⑦總分 960 pt 0.613、1046 pt 0.672、1132.5 pt 0.698、1920 pt 0.526，
  表示⑤到⑦裡有和頁面大小有關的固定數值。這個工具把「只改頁面大小」做成可重現的量測。

做法
  1. 準備輸入（INPUTS）：和成績單同一種出題方式（runner._self_supervised）：原生 PDF 的工作影像（150 dpi）用 synth.degrade
     （或 degrade_curved）加上干擾，種子用 runner.variant_seed(0, 檔名, 0, 干擾)，和快速版考卷的那一題完全相同。
     原生 PDF 直接用 tests/fixtures 的檔案。
  2. 每份輸入在自己的工作目錄跑一次（沒有修正單），讀出②決定的頁面大小 W × H（基準）。
  3. 每個比例 k：只放一張使用者的尺寸修正單（field "size"，k·W × k·H pt，長寬比不變），重跑。
     ③辨識只依賴頁面幾何、不依賴比例尺（s2_page.geometry_key），所以①到④都用快取，變的只有⑤⑥⑦。
     每一次都記下：
       ⑦：整體分數、各格式分數（format_scores）、各格式的畫面相似度與文字一致率、逐行分數、各問題代碼的數量；
       ⑤：每一段的字級（除以 k 換回基準大小，方便比較吸附造成的差）、文字框寬（除以 k）；
       ⑥：⑦逐行比對裡「換行與原圖不同」「疊在一起」的行數（各格式）；PowerPoint 另記斷行不一致的文字框數。
       ③有沒有用快取（stage3_cached：false 表示改尺寸讓工作影像變了，這一點的分數就不只是⑤⑥⑦的差）。
  4. 輸出 sweep.json（全部數字）與 sweep.md（每份輸入、每個格式、每個 k 的分數表，以及 0.71–1.41、0.5–2.0 的最大減最小）。

結果怎麼看
  spread(0.71–1.41)：k 在 0.71 到 1.41 之間（紙張大一號、小一號）各格式分數的最大減最小。目標 ≤ 0.02。
  spread(0.5–2.0)：k 在 0.5 到 2.0 之間的最大減最小。目標 ≤ 0.04。

已知限制
  - 每一個 k 都要重跑⑤⑥⑦（含 LibreOffice 轉 Word、PowerPoint），一份輸入、九個比例、五個格式約 5 到 10 分鐘（4 核機器）。
  - 原生 PDF 的「改尺寸」也是用尺寸修正單（②照使用者的寬度換算），③的座標是相對單位，不受影響。
  - 這台機器沒有 LibreOffice 時，Word 與 PowerPoint 的分數是中性渲染的代用值（報告會寫明），量不到這兩個格式本身的尺度問題。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from pathlib import Path
from typing import Any, Callable, Optional

K_DEFAULT = (0.5, 0.6, 0.71, 0.85, 1.0, 1.18, 1.41, 1.7, 2.0)
FORMATS_DEFAULT = ("pdf", "docx_fixed", "docx_flow", "pptx", "svg")
# 輸入名稱 → （tests/fixtures 的檔名，干擾種類；None 表示原生 PDF 本身）
INPUTS: dict[str, tuple[str, Optional[str]]] = {
    "slide_photo": ("slide_basic.pdf", "photo"),
    "doc_photo": ("doc_a4.pdf", "photo"),
    "doc_curved": ("doc_a4.pdf", "curved_curl_top"),
    "doc_native": ("doc_a4.pdf", None),
    "slide_screenshot": ("slide_basic.pdf", "screenshot"),
    "slide_native": ("slide_basic.pdf", None),
    "cv_screenshot": ("cv_two_column.pdf", "screenshot"),
}
INPUTS_DEFAULT = ("slide_photo", "doc_photo", "doc_curved", "doc_native", "slide_screenshot")
NARROW = (0.71, 1.41)  # 目標：這個範圍內各格式分數的最大減最小 ≤ 0.02
WIDE = (0.5, 2.0)  # 目標 ≤ 0.04

# ⑦報告 notes 裡逐行比對摘要的渲染來源 → 格式（s7_verify._WHERE）
_WHERE_FMT = {"可編輯 PDF": "pdf", "SVG": "svg", "PowerPoint 經 LibreOffice 渲染": "pptx", "Word（版面固定）經 LibreOffice 渲染": "docx_fixed",
              "Word（可重排）經 LibreOffice 渲染": "docx_flow", "給 Illustrator 的 PDF": "ai_pdf", "成品自行渲染": "neutral"}
_LINES_RE = re.compile(r"^第 (\d+) 頁（(.+?)）逐行文字對照.*?判斷 (\d+) 行，找不到 (\d+) 行、一部分找不到 (\d+) 行、疊在一起 (\d+) 行、位置偏移 (\d+) 行(.*?)；逐行分數 ([0-9.]+|無)")
_MORE_RE = re.compile(r"、(換行與原圖不同|字在但位置或樣子不對|字的顏色不同|多出原圖沒有的字) (\d+) 行")
_MORE_KEY = {"換行與原圖不同": "rewrapped", "字在但位置或樣子不對": "misplaced", "字的顏色不同": "color", "多出原圖沒有的字": "extra"}


def _fixtures_dir(given: Optional[Path]) -> Path:
    if given is not None:
        return Path(given)
    return Path(__file__).resolve().parents[2] / "tests" / "fixtures"


def prepare_input(name: str, fixtures: Path, work: Path, cfg) -> Path:
    """做出一份輸入檔（和成績單同一種出題方式），回傳檔案路徑。原生 PDF 直接回傳 fixture。"""
    import numpy as np
    from PIL import Image

    from ..artifacts import Intent
    from ..pipeline import Pipeline
    from .runner import variant_seed
    from .synth import degrade, degrade_curved

    fname, variant = INPUTS[name]
    src = fixtures / fname
    if variant is None:
        return src
    out = work / "inputs" / f"{Path(fname).stem}.p001.{variant}.png"
    if out.exists():
        return out
    out.parent.mkdir(parents=True, exist_ok=True)
    pipe = Pipeline(work / "inputs" / f"_native_{Path(fname).stem}", cfg)
    pipe.state["corrections"] = []
    pipe.start(src, src.name, Intent(outputs=[]))
    pipe.run()
    from ..artifacts import PageSpec

    spec = pipe.store.load("s2/page-001", PageSpec)
    image = np.asarray(Image.open(pipe.store.blob_path(spec.working_image)).convert("RGB"))
    seed = variant_seed(0, fname, 0, variant)
    if variant.startswith("curved_"):
        img, _, _ = degrade_curved(image, variant[len("curved_"):], seed, 1.0, {})
    else:
        img, _, _ = degrade(image, variant, seed, 1.0, {})
    Image.fromarray(img).save(out, compress_level=1)
    return out


def _parse_lines(notes: list[str]) -> dict[str, dict[str, Any]]:
    """⑦報告 notes 裡各渲染來源的逐行比對摘要（只取第 1 頁）。"""
    out: dict[str, dict[str, Any]] = {}
    for n in notes:
        m = _LINES_RE.match(n)
        if not m or m.group(1) != "1":
            continue
        fmt = _WHERE_FMT.get(m.group(2), m.group(2))
        d: dict[str, Any] = {"checked": int(m.group(3)), "missing": int(m.group(4)), "partial": int(m.group(5)), "overlap": int(m.group(6)),
                             "offset": int(m.group(7)), "score": None if m.group(9) == "無" else float(m.group(9).rstrip("。"))}
        for key, v in _MORE_RE.findall(m.group(8)):
            d[_MORE_KEY[key]] = int(v)
        out[fmt] = d
    return out


def summarize_report(report, styled, k: float) -> dict[str, Any]:
    """一次執行的重點數字（見模組開頭）。"""
    rec: dict[str, Any] = {"overall": report.overall_score, "format_scores": dict(report.format_scores), "formats": {}}
    lines = _parse_lines(report.notes)
    for fr in report.format_reports:
        fp = next((p for p in fr.pages if p.page_index == 0), None)
        codes: dict[str, int] = {}
        for i in (fp.issues if fp else []):
            codes[i.code] = codes.get(i.code, 0) + 1
        rec["formats"][fr.format.value] = {"similarity": fp.similarity if fp else None, "text_match": fp.text_match_ratio if fp else None,
                                           "position_error_pt": fp.position_error_pt if fp else None, "lines": lines.get(fr.format.value), "codes": codes}
    if report.target_engine is not None and report.pages:
        p = report.pages[0]
        codes = {}
        for i in p.issues:
            codes[i.code] = codes.get(i.code, 0) + 1
        boxes = [e for e in p.elements if e.kind == "text_box"]
        rec["formats"]["pptx"] = {"similarity": p.target_similarity, "lines": lines.get("pptx"), "codes": codes,
                                  "linebreak_bad": sum(1 for e in boxes if e.linebreak_match is False),
                                  "position_bad": sum(1 for e in boxes if (e.position_error_pt or 0.0) > 1.5),
                                  "position_error_pt": [round(e.position_error_pt, 2) for e in boxes if e.position_error_pt is not None]}
    if "neutral" in lines:
        rec["neutral_lines"] = lines["neutral"]
    if report.pages and report.pages[0].neutral_similarity is not None:
        rec["neutral_similarity"] = report.pages[0].neutral_similarity
    if styled is not None and styled.pages:
        sp = styled.pages[0]
        rec["font_sizes"] = [round(max((r.size_pt.value for r in p.runs), default=0.0) / k, 3) for tb in sp.text_boxes for p in tb.paragraphs]
        rec["box_widths"] = [round(tb.box.w / k, 2) for tb in sp.text_boxes]
        rec["page_width_pt"] = sp.width_pt
    return rec


def sweep_input(name: str, fixtures: Path, work: Path, cfg, ks: list[float], formats: list[str],
                say: Callable[[str], None] = lambda s: None) -> dict[str, Any]:
    """一份輸入的完整掃描。"""
    from ..artifacts import Intent, OutputFormat, PageSpec, StyledDoc
    from ..pipeline import Pipeline
    from ..pipeline.runner import user_correction

    src = prepare_input(name, fixtures, work, cfg)
    events: list[dict] = []
    pipe = Pipeline(work / "jobs" / name, cfg, on_event=events.append)
    pipe.state["corrections"] = []
    pipe.start(src, src.name, Intent(outputs=[OutputFormat(f) for f in formats]))
    t0 = time.time()
    base = pipe.run()
    spec = pipe.store.load("s2/page-001", PageSpec)
    W = float(spec.page_width_pt.value)
    H = W * float(spec.aspect_ratio)
    res: dict[str, Any] = {"input": name, "source": INPUTS[name], "base_width_pt": W, "base_height_pt": H, "base_overall": base.overall_score,
                           "base_format_scores": dict(base.format_scores), "base_seconds": round(time.time() - t0, 1),
                           "working_image_size": list(spec.working_image_size), "runs": []}
    say(f"{name}：基準 {W:.1f} × {H:.1f} pt，⑦ {base.overall_score}")
    for k in ks:
        events.clear()
        # 不四捨五入：長寬比只要差一點，②就會把它當成使用者指定的新長寬比，③的快取鍵（geometry_key）跟著變
        corr = user_correction(2, "size", {"width": k * W, "height": k * H, "unit": "pt"})
        pipe.state["corrections"] = [corr.model_dump(mode="json")]
        pipe._save_state()
        t1 = time.time()
        try:
            report = pipe.run()
        except Exception as e:  # noqa: BLE001 —— 一個比例失敗不中斷整份
            res["runs"].append({"k": k, "error": f"{type(e).__name__}: {e}"})
            say(f"  k={k}：錯誤 {type(e).__name__}: {e}")
            continue
        styled = pipe.store.load("s5/styled_doc", StyledDoc) if pipe.store.has("s5/styled_doc") else None
        rec = summarize_report(report, styled, k)
        rec.update({"k": k, "seconds": round(time.time() - t1, 1), "rounds": list(pipe.state.get("rounds", [])),
                    "stage3_cached": all(e.get("status") == "cached" for e in events if e.get("stage") == 3),
                    "s3_hash": pipe.store.hash_of("s3/page-001") if pipe.store.has("s3/page-001") else None})
        res["runs"].append(rec)
        fs = " ".join(f"{f}={v:.3f}" for f, v in sorted(rec["format_scores"].items()))
        say(f"  k={k}：⑦ {rec['overall']:.3f}（{fs}）{rec['seconds']} 秒{'' if rec['stage3_cached'] else '（③重跑了）'}")
    res["spread"] = spreads(res)
    return res


def _spread(vals: list[float]) -> Optional[float]:
    return round(max(vals) - min(vals), 4) if vals else None


def spreads(res: dict[str, Any]) -> dict[str, Any]:
    """各格式與整體分數在 NARROW、WIDE 兩個範圍的最大減最小。"""
    out: dict[str, Any] = {}
    runs = [r for r in res["runs"] if "error" not in r]
    fmts = sorted({f for r in runs for f in r["format_scores"]})
    for label, (lo, hi) in (("narrow", NARROW), ("wide", WIDE)):
        sel = [r for r in runs if lo - 1e-9 <= r["k"] <= hi + 1e-9]
        d = {f: _spread([r["format_scores"][f] for r in sel if f in r["format_scores"]]) for f in fmts}
        d["overall"] = _spread([r["overall"] for r in sel if r["overall"] is not None])
        out[label] = d
    return out


def render_table(data: dict[str, Any]) -> str:
    """sweep.json → 給人看的表（Markdown）。"""
    L = [f"# 尺度掃描（{data.get('label', '')}）", "", f"- 產生時間：{data.get('created', '')}；設定覆寫：{data.get('overrides') or '無'}",
         f"- 比例 k：{', '.join(str(k) for k in data['ks'])}；格式：{', '.join(data['formats'])}", ""]
    for res in data["inputs"]:
        runs = [r for r in res["runs"] if "error" not in r]
        fmts = sorted({f for r in runs for f in r["format_scores"]})
        L += [f"## {res['input']}（基準 {res['base_width_pt']:.1f} × {res['base_height_pt']:.1f} pt）", "",
              "| k | 頁寬 pt | ⑦ 整體 | " + " | ".join(fmts) + " |", "|---|---|---|" + "---|" * len(fmts)]
        for r in runs:
            L.append(f"| {r['k']} | {r.get('page_width_pt', 0):.1f} | {r['overall']:.3f} | " + " | ".join(
                f"{r['format_scores'][f]:.3f}" if f in r["format_scores"] else "—" for f in fmts) + " |")
        for label, rng in (("narrow", NARROW), ("wide", WIDE)):
            sp = res["spread"][label]
            L.append(f"| 最大−最小 {rng[0]}–{rng[1]} | | {sp['overall']:.3f} | " + " | ".join(
                f"{sp[f]:.3f}" if sp.get(f) is not None else "—" for f in fmts) + " |")
        L.append("")
    return "\n".join(L) + "\n"


def _apply_sets(cfg, sets: list[str]) -> None:
    for s in sets:
        key, _, val = s.partition("=")
        section, _, name = key.partition(".")
        try:
            v: Any = json.loads(val)
        except ValueError:
            v = val
        cfg.data.setdefault(section, {})[name] = v


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m mortise.eval.scale_sweep", description="同一份輸入只改頁面大小，量⑤⑥⑦的分數變化。")
    ap.add_argument("--out", type=Path, help="輸出目錄（sweep.json、sweep.md）")
    ap.add_argument("--inputs", default=",".join(INPUTS_DEFAULT), help="輸入（逗號分隔）：" + "、".join(INPUTS))
    ap.add_argument("--k", default=",".join(str(k) for k in K_DEFAULT), help="頁面大小的比例（逗號分隔）")
    ap.add_argument("--formats", default=",".join(FORMATS_DEFAULT), help="輸出格式（逗號分隔）")
    ap.add_argument("--set", action="append", default=[], help="設定覆寫：節.鍵=值（值用 JSON 寫法），可重複")
    ap.add_argument("--fixtures", type=Path, default=None, help="tests/fixtures 的位置")
    ap.add_argument("--work", type=Path, default=None, help="工作目錄（預設 輸出目錄/work；同一個工作目錄重跑會沿用①到④的快取）")
    ap.add_argument("--label", default="", help="這次掃描的名稱（寫進報表）")
    ap.add_argument("--table", type=Path, default=None, help="只把已有的 sweep.json 印成表")
    a = ap.parse_args(argv)
    if a.table:
        print(render_table(json.loads(Path(a.table).read_text(encoding="utf-8"))))
        return 0
    if a.out is None:
        ap.error("要給 --out")
    os.environ.setdefault("MORTISE_OFFLINE", "1")
    from ..config import Config

    cfg = Config.load()
    _apply_sets(cfg, a.set)
    out = Path(a.out)
    work = Path(a.work) if a.work else out / "work"
    out.mkdir(parents=True, exist_ok=True)
    ks = [float(x) for x in a.k.split(",") if x.strip()]
    formats = [x.strip() for x in a.formats.split(",") if x.strip()]
    import datetime as _dt

    data: dict[str, Any] = {"created": _dt.datetime.now().isoformat(timespec="seconds"), "label": a.label, "overrides": a.set, "ks": ks,
                            "formats": formats, "inputs": []}

    def say(s: str) -> None:
        print(s, file=sys.stderr, flush=True)

    for name in [x.strip() for x in a.inputs.split(",") if x.strip()]:
        data["inputs"].append(sweep_input(name, _fixtures_dir(a.fixtures), work, cfg, ks, formats, say))
        (out / "sweep.json").write_text(json.dumps(data, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
        (out / "sweep.md").write_text(render_table(data), encoding="utf-8")
    say(f"完成：{out / 'sweep.md'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

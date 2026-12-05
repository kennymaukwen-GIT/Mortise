"""手機大照片的合成版（不放任何真實照片）：把虛構的 tests/fixtures/doc_a4.pdf 用 mortise/eval/synth.py 拍成照片，
放大成手機相機的像素數，並像手機一樣「橫著存、用 EXIF 方向標記轉正」。

    python3 web/e2e/make_big_photo.py 輸出.jpg [12|48] [方向 1/6/8] [種子]

12：1200 萬像素（存成 4032 × 3024，轉正後 3024 × 4032，iPhone 預設）
48：4800 萬像素（存成 8064 × 6048，轉正後 6048 × 8064，新款手機的「48MP」模式）
方向 6／8：像素橫著存，EXIF Orientation 標記 6 或 8（手機直拿拍照時就是這樣）；1：像素本身就是正的。
EXIF 也寫上虛構的相機資料（廠牌、型號、焦距、等效 35mm 焦距、像素尺寸），和真的手機照片一樣。
最後一行印出 JSON：檔案大小、存的像素、轉正後像素。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
from PIL import Image
from PIL.TiffImagePlugin import IFDRational

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))

from mortise.eval import synth  # noqa: E402

SIZES = {"12": (3024, 4032), "48": (6048, 8064)}  # 轉正後（直的）寬 × 高


def photo(upright: tuple[int, int], seed: int) -> Image.Image:
    """轉正後的照片：紙在桌面上，畫面大小剛好是 upright。"""
    tw, th = upright
    pdf = REPO / "tests" / "fixtures" / "doc_a4.pdf"
    dpi = 150.0
    for _ in range(2):  # 第一次量出輸出大小，第二次調整解析度讓照片接近目標像素（細節是真的，不是放大來的）
        page, _ = synth.render_pdf_page(pdf, 0, dpi=dpi)
        img, _, info = synth.degrade(page, "photo", seed, strength=0.6)
        ow, oh = info["output_size"]
        fit = min(tw / ow, th / oh)
        if 0.9 <= fit <= 1.1:
            break
        dpi *= fit
    pic = Image.fromarray(np.ascontiguousarray(img))
    fit = min(tw / pic.width, th / pic.height)
    pic = pic.resize((max(1, round(pic.width * fit)), max(1, round(pic.height * fit))), Image.LANCZOS)
    # 補滿手機的 3:4 畫面：用照片邊緣的顏色（桌面）補
    edge = np.concatenate([np.asarray(pic)[0], np.asarray(pic)[-1], np.asarray(pic)[:, 0], np.asarray(pic)[:, -1]])
    canvas = Image.new("RGB", (tw, th), tuple(int(v) for v in np.median(edge, axis=0)))
    canvas.paste(pic, ((tw - pic.width) // 2, (th - pic.height) // 2))
    return canvas


def save(out: Path, upright_img: Image.Image, orientation: int) -> dict:
    # 依 EXIF 方向把像素「存歪」：看圖程式依標記轉回來才是正的
    stored = {1: upright_img, 6: upright_img.transpose(Image.Transpose.ROTATE_90), 8: upright_img.transpose(Image.Transpose.ROTATE_270)}[orientation]
    exif = Image.Exif()
    exif[271], exif[272], exif[274] = "Fictional", "Phone 1", orientation
    sub = exif.get_ifd(0x8769)
    sub[0x920A] = IFDRational(686, 100)  # FocalLength（mm，和手機一樣存成分數）
    sub[0xA405] = 24  # FocalLengthIn35mmFilm
    sub[0xA002], sub[0xA003] = stored.width, stored.height  # PixelXDimension / PixelYDimension
    out.parent.mkdir(parents=True, exist_ok=True)
    stored.save(out, "JPEG", quality=92, exif=exif.tobytes())
    return {"bytes": out.stat().st_size, "stored": [stored.width, stored.height], "upright": [upright_img.width, upright_img.height]}


if __name__ == "__main__":
    target = Path(sys.argv[1])
    mp = sys.argv[2] if len(sys.argv) > 2 else "48"
    orient = int(sys.argv[3]) if len(sys.argv) > 3 else 6
    seed = int(sys.argv[4]) if len(sys.argv) > 4 else 11
    print(json.dumps(save(target, photo(SIZES[mp], seed), orient)))

"""端對端測試用的合成 A5 文件照片（不放任何真實照片、真實文件）：

    python3 web/e2e/make_a5_photo.py 輸出.jpg [種子]

用 reportlab 排一頁虛構的 A5 社區通訊（148 × 210 mm；標題 18 pt、內文 12 pt、邊界 15 mm，字級明確），
再用 mortise/eval/synth.py 的 degrade(…, "photo") 拍成手機照片（整張紙都在畫面裡）。
A3、A4、A5、A6、B5 的長寬比幾乎一樣，照片看不出紙有多大：②一定會在結果卡片問「這張紙是哪個尺寸？」。
印出一行 JSON：照片大小、紙的四角真值（原圖像素）、內文每一行的文字（給測試確認改過的字有進到輸出檔）。
"""

from __future__ import annotations

import io
import json
import sys
from pathlib import Path

import numpy as np
from PIL import Image

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))

from mortise.eval import synth  # noqa: E402

MM = 72 / 25.4
TITLE = "Maple Lane Garden News"
BODY = [
    "The spring seed swap opens on Saturday at nine.",
    "Bring labelled packets and a pencil for the list.",
    "Volunteers are needed to water the new beds on",
    "Tuesday and Friday evenings through the summer.",
    "The compost bins near the gate are now full, so",
    "please use the two bins behind the tool shed.",
    "A short talk on pruning fruit trees starts at ten",
    "in the greenhouse. Gloves and tea are provided.",
    "Plot fees for next year stay the same as before.",
    "Questions go to the garden desk by the notice board.",
]


def a5_pdf() -> bytes:
    from reportlab.pdfgen import canvas

    W, H = 148 * MM, 210 * MM
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=(W, H), invariant=1)
    x = 15 * MM
    y = H - 15 * MM - 18
    c.setFont("Helvetica-Bold", 18)
    c.drawString(x, y, TITLE)
    y -= 36
    c.setFont("Helvetica", 12)
    for i, line in enumerate(BODY):
        c.drawString(x, y, line)
        y -= 17.4 if i != 3 else 30  # 一段空行
    c.setFont("Helvetica", 9)
    c.drawString(x, 15 * MM, "Issue 12  -  Maple Lane Allotments")
    c.showPage()
    c.save()
    return buf.getvalue()


def make(out: Path, seed: int = 5) -> dict:
    page, _ = synth.render_pdf_page(a5_pdf(), 0, dpi=230.0)
    photo, matrix, _ = synth.degrade(page, "photo", seed, strength=0.5)
    h, w = page.shape[:2]
    corners = synth.apply_h(matrix, np.array([[0, 0], [w, 0], [w, h], [0, h]], dtype=np.float64))
    ex = Image.Exif()
    ex[271], ex[272] = "TestCam", "T1"  # 虛構的相機廠牌型號（①當成手機照片的旁證）
    Image.fromarray(np.ascontiguousarray(photo)).save(out, "JPEG", quality=90, exif=ex.tobytes())
    return {"size": [int(photo.shape[1]), int(photo.shape[0])], "corners": corners.round(1).tolist(), "title": TITLE, "body": BODY}


if __name__ == "__main__":
    target = Path(sys.argv[1])
    seed = int(sys.argv[2]) if len(sys.argv) > 2 else 5
    target.parent.mkdir(parents=True, exist_ok=True)
    print(json.dumps(make(target, seed)))

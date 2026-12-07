"""內容群組：同一份文件的小變形（縮放、壓縮、模糊）判成同一群，不同文件判成不同群（合成影像）；
文字指紋估的 Jaccard；索引只存加鹽的值；刪除；多程序寫入。"""

from __future__ import annotations

import io
import json
import os
import random
import string
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest
from PIL import Image, ImageDraw, ImageFilter

from mortise.learn import groups, ledger, paths, tombstones

REPO = Path(__file__).resolve().parents[2]


@pytest.fixture()
def learn_dir(tmp_path, monkeypatch):
    d = tmp_path / "learn"
    monkeypatch.setenv(paths.ENV, str(d))
    return d


# ---------------------------------------------------------------- 合成頁（色塊當字、灰塊當圖；不含任何真實文件）


def page(seed: int, w: int = 850, h: int = 1100) -> Image.Image:
    rnd = random.Random(seed)
    im = Image.new("RGB", (w, h), "white")
    d = ImageDraw.Draw(im)
    y = 60
    while y < h - 80:
        r = rnd.random()
        if r < 0.12:  # 圖
            bw, bh = rnd.randint(150, 600), rnd.randint(80, 260)
            x = rnd.randint(50, w - bw - 50)
            d.rectangle([x, y, x + bw, y + bh], fill=tuple(rnd.randint(40, 200) for _ in range(3)))
            y += bh + 20
        elif r < 0.22:  # 標題
            d.rectangle([60, y, 60 + rnd.randint(200, 600), y + 26], fill=(20, 20, 20))
            y += 50
        elif r < 0.3:  # 空白
            y += rnd.randint(30, 120)
        else:  # 一段字
            for _ in range(rnd.randint(2, 7)):
                x, end = 60, (rnd.randint(300, 790) if rnd.random() < 0.3 else 790)
                while x < end:
                    ww = rnd.randint(15, 70)
                    d.rectangle([x, y, min(x + ww, end), y + 9], fill=(60, 60, 60))
                    x += ww + 8
                y += 18
            y += 14
    return im


def _jpeg(im: Image.Image, q: int) -> Image.Image:
    b = io.BytesIO()
    im.save(b, "JPEG", quality=q)
    return Image.open(io.BytesIO(b.getvalue()))


def variants(im: Image.Image) -> dict[str, Image.Image]:
    w, h = im.size
    return {
        "縮成一半": im.resize((w // 2, h // 2), Image.Resampling.LANCZOS),
        "放大 1.5 倍": im.resize((int(w * 1.5), int(h * 1.5)), Image.Resampling.BICUBIC),
        "JPEG 品質 35": _jpeg(im, 35),
        "縮成 2/3 再 JPEG 50": _jpeg(im.resize((w * 2 // 3, h * 2 // 3)), 50),
        "模糊": im.filter(ImageFilter.GaussianBlur(1.5)),
    }


_VOCAB_RND = random.Random(5)
VOCAB = ["".join(_VOCAB_RND.choice(string.ascii_lowercase) for _ in range(_VOCAB_RND.randint(3, 9))) for _ in range(3000)]


def text(seed: int, n: int = 400) -> str:
    q = random.Random(seed)
    return " ".join(q.choice(VOCAB) for _ in range(n))


# ---------------------------------------------------------------- dHash


def test_same_document_variants_close_different_documents_far():
    docs = [page(s) for s in range(16)]
    hs = [groups.page_dhash(p) for p in docs]
    assert all(h is not None for h in hs)
    worst_same = 0
    for i, p in enumerate(docs):
        for name, v in variants(p).items():
            hv = groups.page_dhash(v)
            assert hv is not None, name
            d = groups.hamming(hs[i], hv)
            worst_same = max(worst_same, d)
            assert d <= groups.HAMMING_MAX, (i, name, d)
    diffs = [groups.hamming(hs[i], hs[j]) for i in range(len(hs)) for j in range(i + 1, len(hs))]
    assert min(diffs) > groups.HAMMING_MAX
    print(f"\n[量測] dHash：同文件變形最大漢明距離 {worst_same}；不同文件最小 {min(diffs)}（門檻 {groups.HAMMING_MAX}）")


def test_plain_pages_have_no_dhash():
    assert groups.page_dhash(Image.new("RGB", (850, 1100), "white")) is None
    title = Image.new("RGB", (1600, 900), "white")
    ImageDraw.Draw(title).rectangle([300, 400, 1300, 470], fill="black")  # 只有一行大標題
    assert groups.page_dhash(title) is None
    # 透明背景當白紙
    rgba = page(3).convert("RGBA")
    assert groups.page_dhash(rgba) == groups.page_dhash(page(3))
    assert groups.page_dhash(page(3).convert("L")) == groups.page_dhash(page(3))


# ---------------------------------------------------------------- 文字指紋


def test_minhash_estimates_jaccard(learn_dir):
    a = text(1)
    near = a[:-60] + text(99)[:40]  # 尾巴換掉一小段（真正的 Jaccard 約 0.95）
    assert groups.similar(groups.text_minhash(a), groups.text_minhash(near)) >= groups.JACCARD_MIN
    assert groups.similar(groups.text_minhash(a), groups.text_minhash(text(2))) < 0.2
    # 正規化：全形、大小寫、空白不影響
    assert groups.text_minhash("ＡＢＣ def  GHI jkl mno pqr") == groups.text_minhash("abcdefghijklmnopqr")
    assert groups.text_minhash("") == [] and groups.text_minhash("Q&A") == [] and groups.text_minhash("謝謝大家") == []
    m = groups.text_minhash("這是一段夠長的中文句子用來測試文字指紋")
    assert len(m) == groups.NUM_PERM and all(0 <= x < 2 ** 64 for x in m)
    assert groups.similar([], m) == 0.0


def test_minhash_depends_on_salt(tmp_path, monkeypatch):
    t = text(7)
    monkeypatch.setenv(paths.ENV, str(tmp_path / "one"))
    a = groups.text_minhash(t)
    monkeypatch.setenv(paths.ENV, str(tmp_path / "two"))
    b = groups.text_minhash(t)
    assert a != b and groups.similar(a, b) < 0.2  # 沒有這台機器的鹽，比不出同一段字


# ---------------------------------------------------------------- 指派、聯集、刪除


def _pages(seed: int, n: int = 3, transform=None) -> list:
    out = []
    for k in range(n):
        im = page(seed * 100 + k)
        out.append(groups.page_dhash(transform(im) if transform else im))
    return out


def test_assign_groups_same_content_together(learn_dir):
    t0 = time.perf_counter()
    g_a = groups.assign("20261201-aaaaaaaaaaaa", "a" * 64, _pages(1), groups.text_minhash(text(1)))
    dt = time.perf_counter() - t0
    # 同一份內容重新匯出（縮小 + JPEG、doc_id 不同、文字抽不出來）→ 靠 dHash 同群
    g_a2 = groups.assign("20261202-aaaaaaaaaaab", "b" * 64, _pages(1, transform=lambda im: _jpeg(im.resize((425, 550)), 45)), [])
    # 不同文件
    g_b = groups.assign("20261203-bbbbbbbbbbbb", "c" * 64, _pages(2), groups.text_minhash(text(2)))
    # B 的另一種檔（版面不同：例如 PDF 與截圖），文字幾乎一樣 → 靠文字指紋同群
    g_b2 = groups.assign("20261204-bbbbbbbbbbbc", "d" * 64, _pages(3), groups.text_minhash(text(2)[:-80]))
    # 同一個 doc_id 再傳一次（新工作）→ 同群，就算兩種指紋都沒有
    g_b3 = groups.assign("20261205-bbbbbbbbbbbd", "c" * 64, [None, None], [])
    # 都不像
    g_c = groups.assign("20261206-cccccccccccc", "e" * 64, _pages(4), groups.text_minhash(text(4)))
    assert g_a == g_a2 == paths.salted("a" * 64)  # 群組 id = 群裡最早那份文件的加鹽 doc
    assert g_b == g_b2 == g_b3 == paths.salted("c" * 64)
    assert len({g_a, g_b, g_c}) == 3
    assert groups.group_of("20261204-bbbbbbbbbbbc") == g_b
    assert groups.page_count() == {"docs": 6, "groups": 3, "pages": 15}
    # 一份新文件同時像 A 與 B → 兩群接起來，id 變成比較早的 A
    g_bridge = groups.assign("20261207-dddddddddddd", "f" * 64, _pages(1)[:1], groups.text_minhash(text(2)))
    assert g_bridge == g_a and groups.group_of("20261203-bbbbbbbbbbbb") == g_a
    assert groups.canonical(g_b) == g_a  # 帳本裡記的舊群組 id 換成現在的
    print(f"\n[量測] assign 一份 3 頁文件（含索引寫入）：{dt * 1000:.1f} 毫秒")


def test_index_holds_only_salted_values(learn_dir):
    dh = _pages(1, n=2)
    groups.assign("20261201-aaaaaaaaaaaa", "a1" * 32, dh, groups.text_minhash(text(1)))
    raw = paths.groups_index().read_text(encoding="utf-8")
    assert "20261201-aaaaaaaaaaaa" not in raw and ("a1" * 8) not in raw
    row = json.loads(raw.splitlines()[0])
    assert set(row) == {"v", "t", "job", "doc", "dh", "mh"}
    assert set(row["dh"]).isdisjoint(set(dh))  # 存的是遮罩過的值
    assert groups.hamming(row["dh"][0] ^ row["dh"][1], dh[0] ^ dh[1]) == 0  # 漢明距離不變
    # 同一份工作同樣的內容再指派一次：不重寫
    groups.assign("20261201-aaaaaaaaaaaa", "a1" * 32, dh, groups.text_minhash(text(1)))
    assert len(paths.groups_index().read_text().splitlines()) == 1


def test_forget_and_tombstone(learn_dir):
    groups.assign("20261201-aaaaaaaaaaaa", "a" * 64, _pages(1), [])
    g = groups.assign("20261202-aaaaaaaaaaab", "b" * 64, _pages(1), [])
    assert g == paths.salted("a" * 64)
    assert groups.forget("20261201-aaaaaaaaaaaa") == 1
    assert groups.group_of("20261201-aaaaaaaaaaaa") is None
    assert groups.group_of("20261202-aaaaaaaaaaab") == paths.salted("b" * 64)  # 最早那份刪了，群組 id 換人
    assert groups.forget("20261201-aaaaaaaaaaaa") == 0
    tombstones.add("20261203-cccccccccccc", None, "delete")
    assert groups.assign("20261203-cccccccccccc", "c" * 64, _pages(2), []) is None
    assert groups.group_of("20261203-cccccccccccc") is None
    ledger.forget_job("20261202-aaaaaaaaaaab", "b" * 64)
    assert groups.page_count()["docs"] == 0


def test_concurrent_assign_from_processes(learn_dir):
    code = textwrap.dedent("""
        import sys
        from mortise.learn import groups
        p = int(sys.argv[1])
        for i in range(25):
            h = (p * 7919 + i * 104729) * 0x9E3779B97F4A7C15 % (1 << 64)
            groups.assign(f"20261207-{p:02d}{i:010x}", f"{p:02d}{i:062x}", [h], [], wait_s=None)
        print(groups.page_count()["docs"], flush=True)
    """)
    env = dict(os.environ, PYTHONPATH=str(REPO))
    env[paths.ENV] = str(learn_dir)
    procs = [subprocess.Popen([sys.executable, "-c", code, str(p)], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              text=True) for p in range(4)]
    for p in procs:
        out, err = p.communicate(timeout=120)
        assert p.returncode == 0, err
    lines = paths.groups_index().read_bytes().split(b"\n")
    assert lines[-1] == b"" and len(lines) == 101
    for ln in lines[:-1]:
        json.loads(ln)
    assert groups.page_count()["docs"] == 100  # 這個程序增量讀到別人寫的列


def test_ten_page_job_under_a_second(learn_dir):
    imgs = [page(500 + k, 1240, 1754) for k in range(10)]  # 約 150 dpi 的 A4
    body = text(11, 3000)
    t0 = time.perf_counter()
    dh = [groups.page_dhash(im) for im in imgs]
    mh = groups.text_minhash(body)
    groups.assign("20261207-0123456789ab", "9" * 64, dh, mh)
    dt = time.perf_counter() - t0
    print(f"\n[量測] 10 頁（1240×1754）算 dHash + 約 2.4 萬字的文字指紋 + 寫索引：{dt * 1000:.0f} 毫秒")
    assert dt < 1.0  # 規格 4.x：觀察員處理一份 10 頁工作 ≤ 1 秒（含算內容群組）

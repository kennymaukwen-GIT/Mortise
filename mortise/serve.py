"""在這台電腦上啟動 Mortise（網頁＋API），並可以讓同一個 Wi-Fi 裡的手機打開。

    python -m mortise serve            只有這台電腦打得開（http://127.0.0.1:8000/）
    python -m mortise serve --lan      同一個區網（Wi-Fi）裡的手機也打得開：印出區網網址與 QR code
    python -m mortise serve --lan --port 8080

--lan 會在 0.0.0.0 上接受連線：同一個網路裡的任何人都能打開這個網頁、上傳檔案（沒有密碼）。
只在信任的網路（家裡、公司的 Wi-Fi）開，咖啡店、機場等公共 Wi-Fi 不要開。說明見 docs/mobile.md。

QR code 是這裡自己畫的（不用外部套件）：位元組模式、錯誤修正等級 M、版本 1～10（最多 213 個位元組，網址綽綽有餘），
依 QR code 標準（ISO/IEC 18004）的編碼、Reed–Solomon 錯誤修正、八種遮罩的扣分規則挑最好的遮罩。
網頁的「在手機上開啟」也用同一個函數（GET /api/lan 回傳模組矩陣，網頁畫成 SVG）。
"""

from __future__ import annotations

import argparse
import ipaddress
import os
import socket
import sys
from pathlib import Path
from typing import Optional

LAN_ENV = "MORTISE_LAN_URLS"  # 區網網址（逗號分隔）：serve --lan 啟動時設定，GET /api/lan 讀取

# ---------------------------------------------------------------------- QR code（錯誤修正等級 M，版本 1～10）

# 每個區塊的錯誤修正碼字數、區塊數（QR code 標準的表，錯誤修正等級 M；索引是版本，0 不用）
_ECC_PER_BLOCK_M = (-1, 10, 16, 26, 18, 24, 16, 18, 22, 22, 26)
_NUM_BLOCKS_M = (-1, 1, 1, 1, 2, 2, 4, 4, 4, 5, 5)
_FORMAT_BITS_M = 0  # 格式資訊裡錯誤修正等級的兩個位元：L=1、M=0、Q=3、H=2
MAX_VERSION = 10


def _gf_mul(x: int, y: int) -> int:
    """GF(2^8) 乘法（既約多項式 0x11D）。"""
    z = 0
    for i in reversed(range(8)):
        z = (z << 1) ^ ((z >> 7) * 0x11D)
        z ^= ((y >> i) & 1) * x
    return z


def _rs_divisor(degree: int) -> list[int]:
    result = [0] * (degree - 1) + [1]
    root = 1
    for _ in range(degree):
        for j in range(degree):
            result[j] = _gf_mul(result[j], root)
            if j + 1 < degree:
                result[j] ^= result[j + 1]
        root = _gf_mul(root, 0x02)
    return result


def _rs_remainder(data: list[int], divisor: list[int]) -> list[int]:
    result = [0] * len(divisor)
    for b in data:
        factor = b ^ result.pop(0)
        result.append(0)
        for i, coef in enumerate(divisor):
            result[i] ^= _gf_mul(coef, factor)
    return result


def _raw_modules(ver: int) -> int:
    """這個版本能放資料（含錯誤修正碼）的模組數。"""
    result = (16 * ver + 128) * ver + 64
    if ver >= 2:
        n = ver // 7 + 2
        result -= (25 * n - 10) * n - 55
        if ver >= 7:
            result -= 36
    return result


def _data_codewords(ver: int) -> int:
    return _raw_modules(ver) // 8 - _ECC_PER_BLOCK_M[ver] * _NUM_BLOCKS_M[ver]


def _align_positions(ver: int) -> list[int]:
    if ver == 1:
        return []
    n = ver // 7 + 2
    step = (ver * 8 + n * 3 + 5) // (n * 4 - 4) * 2
    size = ver * 4 + 17
    return [6] + sorted(size - 7 - i * step for i in range(n - 1))


def _bit(x: int, i: int) -> bool:
    return (x >> i) & 1 != 0


class _Matrix:
    def __init__(self, ver: int):
        self.ver = ver
        self.size = ver * 4 + 17
        self.dark = [[False] * self.size for _ in range(self.size)]
        self.func = [[False] * self.size for _ in range(self.size)]

    def set_func(self, x: int, y: int, dark: bool) -> None:
        self.dark[y][x] = dark
        self.func[y][x] = True

    def draw_function_patterns(self) -> None:
        s = self.size
        for i in range(s):  # 定時圖樣
            self.set_func(6, i, i % 2 == 0)
            self.set_func(i, 6, i % 2 == 0)
        for cx, cy in ((3, 3), (s - 4, 3), (3, s - 4)):  # 三個定位圖樣（含白邊）
            for dy in range(-4, 5):
                for dx in range(-4, 5):
                    x, y = cx + dx, cy + dy
                    if 0 <= x < s and 0 <= y < s:
                        self.set_func(x, y, max(abs(dx), abs(dy)) not in (2, 4))
        pos = _align_positions(self.ver)  # 校正圖樣（避開三個定位圖樣的角）
        last = len(pos) - 1
        for i, ax in enumerate(pos):
            for j, ay in enumerate(pos):
                if (i, j) in ((0, 0), (0, last), (last, 0)):
                    continue
                for dy in range(-2, 3):
                    for dx in range(-2, 3):
                        self.set_func(ax + dx, ay + dy, max(abs(dx), abs(dy)) != 1)
        self.draw_format(0)  # 先佔位，選好遮罩後再畫一次
        if self.ver >= 7:  # 版本資訊
            rem = self.ver
            for _ in range(12):
                rem = (rem << 1) ^ ((rem >> 11) * 0x1F25)
            bits = self.ver << 12 | rem
            for i in range(18):
                a, b = s - 11 + i % 3, i // 3
                self.set_func(a, b, _bit(bits, i))
                self.set_func(b, a, _bit(bits, i))

    def draw_format(self, mask: int) -> None:
        data = _FORMAT_BITS_M << 3 | mask
        rem = data
        for _ in range(10):
            rem = (rem << 1) ^ ((rem >> 9) * 0x537)
        bits = (data << 10 | rem) ^ 0x5412
        s = self.size
        for i in range(6):
            self.set_func(8, i, _bit(bits, i))
        self.set_func(8, 7, _bit(bits, 6))
        self.set_func(8, 8, _bit(bits, 7))
        self.set_func(7, 8, _bit(bits, 8))
        for i in range(9, 15):
            self.set_func(14 - i, 8, _bit(bits, i))
        for i in range(8):
            self.set_func(s - 1 - i, 8, _bit(bits, i))
        for i in range(8, 15):
            self.set_func(8, s - 15 + i, _bit(bits, i))
        self.set_func(8, s - 8, True)  # 固定的深色模組

    def draw_codewords(self, data: list[int]) -> None:
        i = 0
        s = self.size
        for right in range(s - 1, 0, -2):  # 兩欄一組，由右往左之字形
            if right <= 6:
                right -= 1  # 跳過垂直的定時圖樣
            upward = (right + 1) & 2 == 0
            for vert in range(s):
                y = s - 1 - vert if upward else vert
                for j in range(2):
                    x = right - j
                    if not self.func[y][x] and i < len(data) * 8:
                        self.dark[y][x] = _bit(data[i >> 3], 7 - (i & 7))
                        i += 1

    def apply_mask(self, mask: int) -> None:
        f = _MASKS[mask]
        for y in range(self.size):
            for x in range(self.size):
                if not self.func[y][x] and f(x, y):
                    self.dark[y][x] = not self.dark[y][x]

    def penalty(self) -> int:
        """QR code 標準的四條扣分規則（同色連續、2×2 同色、像定位圖樣的 1:1:3:1:1、深淺比例）。"""
        s, m = self.size, self.dark
        score = 0
        lines = [m[y] for y in range(s)] + [[m[y][x] for y in range(s)] for x in range(s)]
        pat_a = [True, False, True, True, True, False, True, False, False, False, False]
        pat_b = pat_a[::-1]
        for line in lines:
            run, prev = 0, None
            for v in line:
                if v == prev:
                    run += 1
                else:
                    if run >= 5:
                        score += 3 + run - 5
                    run, prev = 1, v
            if run >= 5:
                score += 3 + run - 5
            padded = [False] * 4 + list(line) + [False] * 4
            for i in range(len(padded) - 10):
                win = padded[i:i + 11]
                if win == pat_a or win == pat_b:
                    score += 40
        for y in range(s - 1):
            for x in range(s - 1):
                if m[y][x] == m[y][x + 1] == m[y + 1][x] == m[y + 1][x + 1]:
                    score += 3
        dark = sum(sum(row) for row in m)
        total = s * s
        score += ((abs(dark * 20 - total * 10) + total - 1) // total - 1) * 10
        return score


_MASKS = (
    lambda x, y: (x + y) % 2 == 0,
    lambda x, y: y % 2 == 0,
    lambda x, y: x % 3 == 0,
    lambda x, y: (x + y) % 3 == 0,
    lambda x, y: (x // 3 + y // 2) % 2 == 0,
    lambda x, y: x * y % 2 + x * y % 3 == 0,
    lambda x, y: (x * y % 2 + x * y % 3) % 2 == 0,
    lambda x, y: ((x + y) % 2 + x * y % 3) % 2 == 0,
)


def qr_matrix(text: str) -> list[list[bool]]:
    """文字（UTF-8 位元組模式）→ QR code 模組矩陣（True 是深色），不含四周的空白。太長（超過版本 10）丟 ValueError。"""
    data = text.encode("utf-8")
    for ver in range(1, MAX_VERSION + 1):
        cap = _data_codewords(ver) * 8
        ccbits = 8 if ver <= 9 else 16
        if 4 + ccbits + 8 * len(data) <= cap:
            break
    else:
        raise ValueError("文字太長，放不進 QR code（最多 213 個位元組）")
    bits: list[int] = []

    def put(value: int, n: int) -> None:
        bits.extend((value >> i) & 1 for i in reversed(range(n)))

    put(0b0100, 4)  # 位元組模式
    put(len(data), ccbits)
    for b in data:
        put(b, 8)
    put(0, min(4, cap - len(bits)))  # 結束符號
    put(0, (-len(bits)) % 8)
    pad = 0xEC
    while len(bits) < cap:
        put(pad, 8)
        pad ^= 0xEC ^ 0x11
    words = [int("".join(map(str, bits[i:i + 8])), 2) for i in range(0, len(bits), 8)]
    # 分區塊、各自算 Reed–Solomon 錯誤修正碼、交錯排列
    nblocks, ecclen = _NUM_BLOCKS_M[ver], _ECC_PER_BLOCK_M[ver]
    raw = _raw_modules(ver) // 8
    nshort = nblocks - raw % nblocks
    shortlen = raw // nblocks
    div = _rs_divisor(ecclen)
    blocks, k = [], 0
    for i in range(nblocks):
        dat = words[k:k + shortlen - ecclen + (0 if i < nshort else 1)]
        k += len(dat)
        ecc = _rs_remainder(dat, div)
        if i < nshort:
            dat = dat + [0]
        blocks.append(dat + ecc)
    out = []
    for i in range(len(blocks[0])):
        for j, blk in enumerate(blocks):
            if i != shortlen - ecclen or j >= nshort:
                out.append(blk[i])
    best: Optional[tuple[int, list[list[bool]]]] = None
    for mask in range(8):
        m = _Matrix(ver)
        m.draw_function_patterns()
        m.draw_codewords(out)
        m.apply_mask(mask)
        m.draw_format(mask)
        p = m.penalty()
        if best is None or p < best[0]:
            best = (p, [row[:] for row in m.dark])
    assert best is not None
    return best[1]


def qr_rows(text: str) -> list[str]:
    """模組矩陣 → 每列一個字串（"1" 深色、"0" 淺色），給網頁畫 SVG。"""
    return ["".join("1" if v else "0" for v in row) for row in qr_matrix(text)]


def qr_terminal(text: str, quiet: int = 4, color: bool = True) -> str:
    """在終端機畫 QR code：一個字元畫上下兩個模組（▀ ▄ █）。
    quiet：四周留白幾個模組。QR code 標準（ISO/IEC 18004）要 4 個，少了有些手機的相機會找不到 QR code。
    color：用 ANSI 色碼固定成白底黑字（深色主題的終端機也掃得到）；關掉時用終端機自己的顏色（淺色主題才掃得到，
    深色主題會變成黑白顛倒，很多手機掃不到，banner 會另外提醒）。"""
    m = qr_matrix(text)
    n = len(m)
    size = n + 2 * quiet

    def dark(x: int, y: int) -> bool:
        x, y = x - quiet, y - quiet
        return 0 <= x < n and 0 <= y < n and m[y][x]

    lines = []
    for y in range(0, size, 2):
        row = ""
        for x in range(size):
            top, bottom = dark(x, y), dark(x, y + 1) if y + 1 < size else False
            row += "█" if top and bottom else "▀" if top else "▄" if bottom else " "
        lines.append(f"\x1b[30;107m{row}\x1b[0m" if color else row)
    return "\n".join(lines)


# ---------------------------------------------------------------------- 區網網址


def lan_addresses() -> list[str]:
    """這台電腦在區網裡的 IPv4 位址（私有網段，例如 192.168.x.x、10.x.x.x；不含 127.x 與 169.254.x）。
    先問作業系統「要連出去會走哪張網卡」（UDP 的 connect 不會真的送出封包），再補上主機名稱查到的位址。"""
    found: list[str] = []
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.0.2.1", 9))  # 文件用的保留位址，不會真的連過去
            found.append(s.getsockname()[0])
    except OSError:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            found.append(str(info[4][0]))
    except OSError:
        pass
    out = []
    for ip in found:
        try:
            a = ipaddress.ip_address(ip)
        except ValueError:
            continue
        if a.is_private and not a.is_loopback and not a.is_link_local and ip not in out:
            out.append(ip)
    return out


def lan_urls(port: int) -> list[str]:
    return [f"http://{ip}:{port}/" for ip in lan_addresses()]


# ---------------------------------------------------------------------- 啟動


def add_arguments(p: argparse.ArgumentParser) -> None:
    p.add_argument("--lan", action="store_true", help="讓同一個 Wi-Fi 裡的手機也打得開（在 0.0.0.0 接受連線），並印出網址與 QR code")
    p.add_argument("--port", type=int, default=int(os.environ.get("MORTISE_PORT", "8000")), help="連接埠（預設 8000）")
    p.add_argument("--host", default=None, help="指定接受連線的位址（預設：只有這台電腦 127.0.0.1；--lan 時 0.0.0.0）")
    p.add_argument("--no-color", action="store_true", help="QR code 不用色碼（終端機不支援 ANSI 色碼時）")


def banner(host: str, port: int, urls: list[str], color: bool = True) -> str:
    lines = ["", "Mortise 已啟動。", f"  這台電腦：http://127.0.0.1:{port}/"]
    if host in ("0.0.0.0", "::"):
        if urls:
            lines.append("  手機（連同一個 Wi-Fi）：" + "　".join(urls))
            lines += ["", "用手機相機掃這個 QR code 就會打開：", "", qr_terminal(urls[0], color=color), ""]
            if not color:  # 沒有色碼（輸出不是終端機、或加了 --no-color）：深色背景上會黑白顛倒
                lines.append("若手機掃不到：把終端機換成淺色背景（白底黑字），或在網頁右上角「帳號」選單 →「在手機上開啟」掃那裡的 QR code。")
            lines.append("開著 VPN 時，上面的網址可能是 VPN 的、手機連不到：請改用列出的其他網址，或先關掉 VPN 再啟動。")
            lines.append("")
        else:
            lines.append("  找不到這台電腦的區網位址（沒有連上 Wi-Fi 或有線網路？）。連上網路後重新啟動。")
        lines += [
            "安全提醒：同一個網路裡的任何人都打得開這個網頁、上傳檔案（沒有密碼）。",
            "只在信任的 Wi-Fi（家裡、公司）開；咖啡店、機場等公共 Wi-Fi 請不要用 --lan。用完按 Ctrl+C 關掉。",
        ]
    lines.append("")
    return "\n".join(lines)


def run(args: argparse.Namespace) -> int:
    host = args.host or ("0.0.0.0" if args.lan else "127.0.0.1")
    urls = lan_urls(args.port) if host in ("0.0.0.0", "::") else []
    if urls:
        os.environ[LAN_ENV] = ",".join(urls)  # 給 GET /api/lan（網頁的「在手機上開啟」）
    else:
        os.environ.pop(LAN_ENV, None)
    dist = Path(os.environ.get("MORTISE_WEB_DIST", str(Path(__file__).resolve().parents[1] / "web" / "dist")))
    if not (dist / "index.html").exists():
        print(f"提醒：還沒有建置網頁（找不到 {dist / 'index.html'}）。請先執行：cd web && npm install && npm run build", file=sys.stderr)
    try:
        import uvicorn
    except ImportError:
        print("缺少 uvicorn：請先執行 pip install -e \".[api]\"", file=sys.stderr)
        return 2
    print(banner(host, args.port, urls, color=not args.no_color and sys.stdout.isatty()), flush=True)
    uvicorn.run("mortise.api.app:app", host=host, port=args.port, log_level="warning")
    return 0


def main(argv: Optional[list[str]] = None) -> int:
    p = argparse.ArgumentParser(prog="python -m mortise serve", description="啟動 Mortise 的網頁與 API")
    add_arguments(p)
    return run(p.parse_args(argv))


if __name__ == "__main__":
    raise SystemExit(main())

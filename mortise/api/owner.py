"""誰是「擁有者」、哪些 Host 可以進來（規格 6.1、6.6）。

為什麼要有：工作編號猜不到，是今天保護檔案的唯一方法；學習紀錄頁與「我的檔案」會列出所有工作，所以要更嚴。
「請求來自 127.0.0.1 就是擁有者」擋不住任何網站：
  - DNS rebinding：惡意網頁讓自己的網域先解析到外部、再改成 127.0.0.1，瀏覽器就把它的請求送進 Mortise。
    這種請求的 Host 是攻擊者的網域 → 第 1 道（Host 白名單）擋下。
  - 跨站請求：別的網站直接對 http://127.0.0.1:<埠>/api/learn/... 送表單。
    擁有者 cookie 是 SameSite=Strict，跨站請求帶不上 → 第 2 道擋下；寫入類再檢查 Origin／Sec-Fetch-Site → 第 3 道。

三道檢查：
  1. 全站的 Host 白名單（HostAllowlistMiddleware，所有路徑都過）：localhost、127.0.0.1、[::1]、
     用 --lan 時 mortise.serve 寫進 MORTISE_LAN_URLS 的區網位址、這台電腦的 <名稱>.local，以及 MORTISE_ALLOWED_HOSTS 列的；
     另外，Host 是 IP 位址而且正好是這條連線連進來的本機位址也放行（--host 指定位址、VPN）。可以帶埠號。不在名單 → 400。
  2. 擁有者（is_owner）：Host 合格、連線來源是這台電腦自己（127.0.0.1、::1，或 --lan 時這台電腦自己的區網位址）、
     帶著擁有者 cookie、而且沒有任何轉送標頭（前面架了反向代理時所有請求都像本機，所以一律不算擁有者）。
  3. 擁有者端點的寫入類請求（write_origin_ok）：有 Sec-Fetch-Site（瀏覽器自己填、網頁改不了）就必須是 same-origin；
     沒有的話看 Origin：要跟這個請求自己的「協定＋主機＋埠」完全相同（審查 F4：同一台電腦別的埠也算「同站」，
     SameSite=Strict 的 cookie 照樣帶得上，所以只比主機不夠）；兩個標頭都沒有（例如 curl）時，只接受來源位址是這台電腦的請求。
既有的上傳、修正、刪除端點第一期只過第 1 道（它們要知道猜不到的工作編號才有作用）。

擁有者 cookie 的值是學習資料夾 state/owner_token（權限 0600）裡的隨機權杖；第一次打開網頁（index.html）時發，
用 Vite 開發伺服器時（index.html 不經過這裡）由 GET /api/learn/status 發。權杖絕對不經 GET /api/lan 給出去。
"""

from __future__ import annotations

import hmac
import ipaddress
import logging
import os
import re
import secrets
import socket
import subprocess
import sys
import threading
from typing import Any, Iterable, Optional
from urllib.parse import urlsplit

from fastapi import HTTPException, Request

COOKIE = "mortise_owner"
FORWARD_HEADERS = ("x-forwarded-for", "x-forwarded-host", "x-real-ip", "forwarded")
ALLOWED_ENV = "MORTISE_ALLOWED_HOSTS"
LOOPBACK_HOSTS = ("localhost", "127.0.0.1", "::1")
LOOPBACK_CLIENTS = ("127.0.0.1", "::1", "::ffff:127.0.0.1")
WRITE_METHODS = ("POST", "PUT", "PATCH", "DELETE")
COOKIE_MAX_AGE = 365 * 24 * 3600
TOKEN_BYTES = 32

log = logging.getLogger(__name__)
_DEFAULT_PORT = {"http": 80, "https": 443}
# 400 的說明裡只回顯長得像主機名稱或 IP 的值（請求裡的字串不原樣丟回去）
_SAFE_NAME = re.compile(r"^[a-z0-9](?:[a-z0-9\-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9\-]{0,61}[a-z0-9])?)*$")
_LOGGED_REJECTS: set[str] = set()  # 已經在終端機說過的被拒名稱（每個只說一次，最多記 32 個，免得被掃描器洗版）
_LOGGED_MAX = 32
_LOGGED_LOCK = threading.Lock()


def _reject_body(name: Optional[str]) -> str:
    """Host 不在白名單時的說明（審查 F3：路由器給的名稱以前能用、現在 400，要告訴使用者怎麼加）。"""
    shown = name or "<名稱>"
    shown_en = name or "<name>"
    return (f"Host 不在允許清單。如果這是你自己電腦在區網裡的名稱，啟動伺服器前設定 MORTISE_ALLOWED_HOSTS={shown}"
            f"（好幾個用逗號隔開），再重新啟動。\n"
            f"This host name is not on the allow list. If it is your own computer's name on your network, "
            f"set MORTISE_ALLOWED_HOSTS={shown_en} (comma-separated) before starting the server, then restart.\n")


def _safe_name(host_header: Optional[str]) -> Optional[str]:
    h = _norm_host(host_header)
    if h is None or len(h) > 253:
        return None
    if _SAFE_NAME.match(h) or _ip(h) is not None:
        return h
    return None


def _note_reject(name: Optional[str]) -> None:
    """在終端機記一次被拒的名稱（只記名稱，不記 cookie 或任何權杖）。"""
    if not name:
        return
    with _LOGGED_LOCK:
        if name in _LOGGED_REJECTS or len(_LOGGED_REJECTS) >= _LOGGED_MAX:
            return
        _LOGGED_REJECTS.add(name)
    log.warning("有請求用「%s」這個名稱連進來，不在允許清單，已回 400。如果這是這台電腦在區網裡的名稱，"
                "用 MORTISE_ALLOWED_HOSTS=%s 啟動伺服器就可以用。", name, name)


# ---------------------------------------------------------------- Host 白名單


def _norm_host(value: Any) -> Optional[str]:
    """一個主機名稱（可能帶埠、可能是 [IPv6]）→ 小寫、不含埠與方括號、去掉結尾的點；格式不對 → None。"""
    if value is None:
        return None
    h = str(value).strip().lower()
    if not h:
        return None
    if h.startswith("["):
        end = h.find("]")
        if end < 0:
            return None
        rest = h[end + 1:]
        if rest and not (rest.startswith(":") and rest[1:].isdigit()):
            return None
        h = h[1:end]
    elif h.count(":") == 1:
        h, port = h.split(":", 1)
        if not port.isdigit():
            return None
    elif h.count(":") > 1:
        try:  # 沒有方括號的 IPv6（Host 標頭不該這樣寫，但設定值可能這樣寫）
            ipaddress.IPv6Address(h)
        except ValueError:
            return None
    h = h.rstrip(".")
    if not h or any(ch.isspace() or ch in "/\\@?#" for ch in h):
        return None
    return h


def _lan_hosts() -> set[str]:
    """python -m mortise serve --lan 寫進 MORTISE_LAN_URLS 的網址的主機（這台電腦自己的區網位址）。每次呼叫時讀環境。"""
    from ..serve import LAN_ENV

    out: set[str] = set()
    for u in os.environ.get(LAN_ENV, "").split(","):
        u = u.strip()
        if not u:
            continue
        try:
            h = _norm_host(urlsplit(u if "//" in u else "//" + u).hostname)
        except ValueError:
            h = None
        if h:
            out.add(h)
    return out


_MDNS: list[set[str]] = []
_MDNS_LOCK = threading.Lock()


def _mdns_names() -> set[str]:
    """這台電腦的 <名稱>.local（區網裡的 Bonjour／mDNS 名稱）。每個程序算一次。
    macOS 上主機名稱與 Bonjour 名稱可能不同（例如被改成 Name-2），所以另外問一次 scutil --get LocalHostName（最多 1 秒）。"""
    with _MDNS_LOCK:
        if _MDNS:
            return _MDNS[0]
        names: set[str] = set()
        try:
            hn = socket.gethostname().strip().lower().rstrip(".")
        except OSError:
            hn = ""
        if hn:
            names.add(hn if hn.endswith(".local") else hn.split(".")[0] + ".local")
        if sys.platform == "darwin":
            try:
                r = subprocess.run(["scutil", "--get", "LocalHostName"], capture_output=True, text=True, timeout=1.0)
                v = r.stdout.strip().lower()
                if r.returncode == 0 and v:
                    names.add(v + ".local")
            except (OSError, subprocess.SubprocessError):
                pass
        names = {n for n in names if _norm_host(n)}
        _MDNS.append(names)
        return names


def allowed_hosts() -> set[str]:
    """允許的 Host（小寫、不含埠）。每次呼叫時讀環境（測試會換 MORTISE_ALLOWED_HOSTS；--lan 在啟動前寫 MORTISE_LAN_URLS）。"""
    out = set(LOOPBACK_HOSTS) | _lan_hosts() | _mdns_names()
    for item in os.environ.get(ALLOWED_ENV, "").split(","):
        h = _norm_host(item)
        if h:
            out.add(h)
    return out


def _ip(value: Optional[str]) -> Optional[ipaddress._BaseAddress]:
    try:
        a = ipaddress.ip_address(value or "")
    except ValueError:
        return None
    mapped = getattr(a, "ipv4_mapped", None)  # ::ffff:192.168.1.5 與 192.168.1.5 當成同一個
    return mapped or a


def host_allowed(host_header: Optional[str], server: Any = None) -> bool:
    """Host 標頭（可以帶埠，含 [::1]:8000 的寫法）在白名單裡。沒有 Host → False。
    另外：Host 是一個 IP 位址、而且正好是這條連線連進來的本機位址（ASGI 的 scope["server"]）也放行——
    例如 serve --host 192.168.1.5（沒有 --lan，所以 MORTISE_LAN_URLS 是空的）或 VPN 介面。
    DNS rebinding 的 Host 一定是攻擊者的網域名稱，不會是 IP，所以這條不會放進它。"""
    h = _norm_host(host_header)
    if h is None:
        return False
    if h in allowed_hosts():
        return True
    want = _ip(h)
    if want is None or not server:
        return False
    try:
        local = _ip(_norm_host(server[0]))
    except (TypeError, IndexError):
        return False
    return local is not None and local == want


def _header(scope_headers: Iterable[tuple[bytes, bytes]], name: bytes) -> Optional[str]:
    for k, v in scope_headers:
        if k.lower() == name:
            return v.decode("latin-1")
    return None


class HostAllowlistMiddleware:
    """全站的 Host 白名單（ASGI；http 與 websocket 都檢查）。不在名單 → 400「Host 不在允許清單」。"""

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope.get("type") not in ("http", "websocket"):
            return await self.app(scope, receive, send)
        host = _header(scope.get("headers") or [], b"host")
        if host_allowed(host, scope.get("server")):
            return await self.app(scope, receive, send)
        from starlette.responses import PlainTextResponse

        name = _safe_name(host)
        _note_reject(name)
        await PlainTextResponse(_reject_body(name), status_code=400)(scope, receive, send)


# ---------------------------------------------------------------- 擁有者


def _client_host(request: Request) -> Optional[str]:
    c = getattr(request, "client", None)
    host = getattr(c, "host", None) if c is not None else None
    return _norm_host(host) if host else None


def is_local_client(request: Request) -> bool:
    """連線的來源位址是這台電腦自己：127.0.0.1、::1（含 ::ffff:127.0.0.1）、--lan 時這台電腦自己的區網位址，
    或來源位址等於這條連線連進來的本機位址（來源與目的是同一個位址，只可能是這台電腦自己連自己）。"""
    h = _client_host(request)
    if h is None:
        return False
    if h in LOOPBACK_CLIENTS or h in _lan_hosts():
        return True
    mine, server = _ip(h), request.scope.get("server")
    try:
        return mine is not None and bool(server) and mine == _ip(_norm_host(server[0]))
    except (TypeError, IndexError):
        return False


def forwarded(request: Request) -> bool:
    """帶著任何轉送標頭（前面有反向代理）。"""
    return any(request.headers.get(h) is not None for h in FORWARD_HEADERS)


_TOKEN_LOCK = threading.Lock()


def owner_token(root=None) -> str:
    """學習資料夾 state/owner_token 裡的權杖；第一次讀時產生（secrets.token_urlsafe(32)，權限 0600）。
    兩個程序同時第一次讀：以「不存在才建立」的方式寫，輸的那一個讀贏家寫的值。"""
    from ..learn import paths

    f = paths.owner_token_file(root)
    with _TOKEN_LOCK:
        try:
            value = f.read_text(encoding="utf-8").strip()
            if len(value) >= TOKEN_BYTES:
                return value
        except FileNotFoundError:
            pass
        except (OSError, UnicodeDecodeError):
            value = ""
        f.parent.mkdir(parents=True, exist_ok=True)
        new = secrets.token_urlsafe(TOKEN_BYTES)
        tmp = f.with_name(f".owner_token.{os.getpid()}.{threading.get_ident()}.tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            os.write(fd, new.encode("ascii"))
            os.fsync(fd)
        finally:
            os.close(fd)
        try:
            try:
                os.link(tmp, f)  # 不存在才建立
            except FileExistsError:
                if len(f.read_text(encoding="utf-8").strip()) < TOKEN_BYTES:
                    os.replace(tmp, f)  # 原本的檔壞了（太短）：換成新的
        finally:
            try:
                os.unlink(tmp)
            except FileNotFoundError:
                pass
        return f.read_text(encoding="utf-8").strip()


def _cookie_ok(request: Request) -> bool:
    got = request.cookies.get(COOKIE)
    if not got:
        return False
    try:
        want = owner_token()
    except OSError:
        return False
    return hmac.compare_digest(got.encode("utf-8"), want.encode("utf-8"))


def can_issue_cookie(request: Request) -> bool:
    """可以發擁有者 cookie：Host 合格、來源是這台電腦、沒有轉送標頭。"""
    return host_allowed(request.headers.get("host"), request.scope.get("server")) and is_local_client(request) and not forwarded(request)


def is_owner(request: Request) -> bool:
    """Host 合格、來源是這台電腦、cookie 與權杖相符、沒有任何轉送標頭。"""
    return can_issue_cookie(request) and _cookie_ok(request)


def _origin_tuple(scheme: str, netloc: str) -> Optional[tuple[str, str, int]]:
    """（協定, 主機, 埠）；埠沒寫就用協定的預設埠。格式不對 → None。"""
    if scheme not in _DEFAULT_PORT:
        return None
    try:
        parts = urlsplit("//" + netloc)
        port = parts.port
    except ValueError:
        return None
    h = _norm_host(parts.hostname)
    if h is None:
        return None
    return scheme, h, port if port is not None else _DEFAULT_PORT[scheme]


def same_origin(origin: str, request: Request) -> bool:
    """Origin 標頭跟這個請求自己的來源（協定＋Host 標頭的主機＋埠）完全相同。"null" 或格式不對一律 False。"""
    try:
        o = urlsplit(origin.strip())
    except ValueError:
        return False
    if o.path not in ("", "/") or o.query or o.fragment or o.username or o.password:
        return False
    mine = _origin_tuple(str(request.url.scheme).lower(), request.headers.get("host") or "")
    theirs = _origin_tuple(o.scheme.lower(), o.netloc)
    return mine is not None and theirs is not None and mine == theirs


def write_origin_ok(request: Request) -> bool:
    """寫入類請求的來源檢查（規格 6.6 第 3 道）：
    - 有 Sec-Fetch-Site（瀏覽器自己填，網頁改不了）→ 必須是 same-origin（same-site 也不行：同一台電腦別的埠就是 same-site）；
    - 沒有的話，有 Origin → 必須跟這個請求自己的「協定＋主機＋埠」相同（審查 F4：原本只比主機，
      http://localhost:3000 這種同一台電腦別的埠的網頁也過得了，而 SameSite=Strict 的 cookie 對它照樣會帶上）；
    - 兩個都沒有（例如 curl）→ 只接受來源位址是這台電腦的請求。"""
    site = request.headers.get("sec-fetch-site")
    if site is not None:
        return site.strip().lower() == "same-origin"
    origin = request.headers.get("origin")
    if origin is not None:
        return same_origin(origin, request)
    return is_local_client(request)


def require_owner(request: Request) -> None:
    """FastAPI 相依（Depends）：學習與檔案清單的端點都掛它。不是擁有者 → 403；寫入方法再過 write_origin_ok。"""
    if not is_owner(request):
        raise HTTPException(403, "只有這台電腦上的使用者（擁有者）可以使用這個功能。")
    if request.method.upper() in WRITE_METHODS and not write_origin_ok(request):
        raise HTTPException(403, "這個請求不是從 Mortise 自己的網頁送出的，已拒絕。")


def set_owner_cookie(response: Any, request: Request) -> bool:
    """擁有者 cookie：只在 can_issue_cookie 時設（HttpOnly、SameSite=Strict、Path=/、一年；本機是 http，所以不設 Secure）。
    已經帶著正確的 cookie 就不重設。回傳這個請求之後算不算擁有者（帶著或剛拿到 cookie）。"""
    if not can_issue_cookie(request):
        return False
    if _cookie_ok(request):
        return True
    try:
        token = owner_token()
    except OSError:
        return False
    response.set_cookie(COOKIE, token, max_age=COOKIE_MAX_AGE, path="/", httponly=True, samesite="strict", secure=False)
    return True

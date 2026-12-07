"""擁有者與 Host 白名單（規格 6.1、6.6；驗收第 11 項）。

- 假的 Host（DNS rebinding）→ 400；本機的各種寫法、--lan 的區網位址、<名稱>.local 都可以。
- 擁有者 cookie 跟著 index.html 發：HttpOnly、SameSite=Strict；只發給這台電腦自己、沒有轉送標頭的請求。
- 擁有者端點：沒有 cookie → 403；區網的手機拿著偷來的 cookie → 403；帶轉送標頭 → 403；
  跨站的寫入（Origin 是別的網站、Sec-Fetch-Site 不是 same-origin）→ 403。
- 既有的上傳、狀態、下載在白名單裡的 Host 照常可用（--lan 印出來的網址要能用）。
只用 tests/fixtures 的虛構檔。
"""

from __future__ import annotations

import importlib
import os
import stat
import time
from pathlib import Path

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from mortise.api import owner
from mortise.learn import paths

FIX = Path(__file__).parents[1] / "fixtures" / "slide_basic.pdf"
LAN_IP = "192.168.77.5"  # 假的區網位址（這台電腦自己）
PHONE = ("192.168.77.20", 50000)  # 同一個 Wi-Fi 的手機
LOCAL = ("127.0.0.1", 50000)


@pytest.fixture(scope="module")
def appmod(tmp_path_factory):
    os.environ["MORTISE_JOBS"] = str(tmp_path_factory.mktemp("jobs"))
    import mortise.api.app as appmod

    importlib.reload(appmod)
    return appmod


@pytest.fixture()
def lan_on(monkeypatch):
    """模擬 python -m mortise serve --lan：啟動前把這台電腦的區網網址寫進 MORTISE_LAN_URLS。"""
    from mortise.serve import LAN_ENV

    monkeypatch.setenv(LAN_ENV, f"http://{LAN_IP}:8000/")


def _client(appmod, who=LOCAL, base="http://127.0.0.1:8000") -> TestClient:
    return TestClient(appmod.app, client=who, base_url=base)


def _token() -> str:
    return owner.owner_token()


def _mini() -> FastAPI:
    """只有一個擁有者端點的小 app（地基還沒有真正的擁有者端點；學習與檔案清單的端點之後都會掛同一個相依）。"""
    mini = FastAPI()

    @mini.get("/owner-only")
    def read(_: None = Depends(owner.require_owner)) -> dict:
        return {"ok": True}

    @mini.post("/owner-only")
    def write(_: None = Depends(owner.require_owner)) -> dict:
        return {"ok": True}

    mini.add_middleware(owner.HostAllowlistMiddleware)
    return mini


# ---------------------------------------------------------------- Host 白名單


@pytest.mark.parametrize("host", ["evil.example", "evil.example:8000", "127.0.0.1.evil.example", "localhost.evil.example:8000",
                                  "", "[::1", "1.2.3.4:8000"])
def test_fake_host_is_rejected_everywhere(appmod, host):
    c = _client(appmod)
    for method, path in (("get", "/"), ("get", "/api/health"), ("get", "/api/learn/status"), ("post", "/api/jobs"),
                         ("delete", "/api/jobs/20260101-000000000000")):
        r = getattr(c, method)(path, headers={"host": host})
        assert r.status_code == 400, (host, path, r.status_code)
        assert "Host" in r.text and "set-cookie" not in r.headers


@pytest.mark.parametrize("host", ["localhost", "localhost:8000", "127.0.0.1:8000", "[::1]:8000", "LOCALHOST:5173", "localhost."])
def test_loopback_hosts_are_allowed(appmod, host):
    assert _client(appmod).get("/api/health", headers={"host": host}).status_code == 200


def test_lan_and_mdns_hosts_are_allowed(appmod, lan_on):
    c = _client(appmod, PHONE, f"http://{LAN_IP}:8000")
    assert c.get("/api/health").status_code == 200  # serve --lan 印出來的網址
    name = sorted(owner._mdns_names())
    if name:
        assert c.get("/api/health", headers={"host": name[0] + ":8000"}).status_code == 200


def test_lan_host_is_rejected_without_lan(appmod, monkeypatch):
    from mortise.serve import LAN_ENV

    monkeypatch.delenv(LAN_ENV, raising=False)
    c = _client(appmod, PHONE, "http://127.0.0.1:8000")
    assert c.get("/api/health", headers={"host": f"{LAN_IP}:8000"}).status_code == 400


def test_ip_host_that_is_the_listening_address_is_allowed(appmod):
    """serve --host 10.20.30.40（沒有 --lan）：Host 是連進來的那個 IP 就放行；別的 IP 不行。"""
    c = _client(appmod, PHONE, "http://10.20.30.40:8000")
    assert c.get("/api/health").status_code == 200
    assert c.get("/api/health", headers={"host": "10.20.30.41:8000"}).status_code == 400
    assert c.get("/api/learn/status").json() == {"owner": False}  # 區網的手機仍然不是擁有者


def test_allowed_hosts_env(appmod, monkeypatch):
    monkeypatch.setenv(owner.ALLOWED_ENV, "testserver,mortise.home.arpa")
    assert _client(appmod).get("/api/health", headers={"host": "mortise.home.arpa:8000"}).status_code == 200


def test_rejected_host_says_how_to_allow_it(appmod, monkeypatch, caplog):
    """審查 F3：路由器給的名稱（vm.lan、vm.fritz.box…）以前能用、現在 400；400 要說怎麼加進允許清單（中英文），
    伺服器的終端機也記一次（每個名稱只記一次；只記名稱）。"""
    import logging

    caplog.set_level(logging.WARNING, logger="mortise.api.owner")
    c = _client(appmod, PHONE, "http://127.0.0.1:8000")
    for _ in range(3):
        r = c.get("/api/health", headers={"host": "vm.lan:8765"})
        assert r.status_code == 400
    assert "MORTISE_ALLOWED_HOSTS=vm.lan" in r.text and "允許清單" in r.text and "allow" in r.text.lower()
    assert len([x for x in caplog.records if "vm.lan" in x.getMessage()]) == 1
    # 怪字元的名稱不回顯（純文字回應，但仍不把請求裡的字串原樣丟回去）
    r = c.get("/api/health", headers={"host": "<b>x</b>.example"})
    assert r.status_code == 400 and "<b>" not in r.text and "MORTISE_ALLOWED_HOSTS=" in r.text
    # 照著說明設定之後就可以用
    monkeypatch.setenv(owner.ALLOWED_ENV, "testserver,vm.lan")
    assert c.get("/api/health", headers={"host": "vm.lan:8765"}).status_code == 200


# ---------------------------------------------------------------- cookie 與擁有者


def _cookie_header(r) -> str:
    return "; ".join(v for k, v in r.headers.multi_items() if k.lower() == "set-cookie")


def test_index_html_issues_strict_httponly_cookie(appmod):
    c = _client(appmod)
    r = c.get("/")
    assert r.status_code == 200 and "text/html" in r.headers["content-type"]
    raw = _cookie_header(r).lower()
    assert f"{owner.COOKIE}=" in raw and "httponly" in raw and "samesite=strict" in raw and "path=/" in raw
    assert "secure" not in raw.replace("samesite", "")  # 本機是 http，不設 Secure
    assert c.cookies.get(owner.COOKIE) == _token()
    assert c.get("/api/learn/status").json()["owner"] is True
    again = c.get("/")
    assert owner.COOKIE not in _cookie_header(again)  # 已經帶著正確的 cookie：不重設
    f = paths.owner_token_file()
    assert stat.S_IMODE(f.stat().st_mode) == 0o600


def test_status_shape_for_owner(appmod):
    st = _client(appmod).get("/api/learn/status").json()  # 用 Vite 開發伺服器時 cookie 由這裡發
    assert st["owner"] is True and isinstance(st["enabled"], bool)
    assert st["consent_defaults"] == {"learn": True, "keep_copy": False, "cloud": False}  # 規格 9.2 的預設
    assert st["slots"] == [] and isinstance(st["warnings"], list)


def test_phone_on_lan_is_not_owner(appmod, lan_on):
    c = _client(appmod, PHONE, f"http://{LAN_IP}:8000")
    r = c.get("/")
    assert r.status_code == 200 and owner.COOKIE not in _cookie_header(r)
    assert c.get("/api/learn/status").json() == {"owner": False}
    stolen = {"cookie": f"{owner.COOKIE}={_token()}"}
    assert c.get("/api/learn/status", headers=stolen).json() == {"owner": False}
    m = TestClient(_mini(), client=PHONE, base_url=f"http://{LAN_IP}:8000")
    assert m.get("/owner-only", headers=stolen).status_code == 403
    assert m.post("/owner-only", headers={**stolen, "origin": f"http://{LAN_IP}:8000"}).status_code == 403


def test_this_computer_via_its_lan_address_is_owner(appmod, lan_on):
    c = _client(appmod, (LAN_IP, 50000), f"http://{LAN_IP}:8000")
    assert c.get("/api/learn/status").json()["owner"] is True


@pytest.mark.parametrize("header", ["x-forwarded-for", "x-forwarded-host", "x-real-ip", "forwarded"])
def test_forward_headers_are_never_owner(appmod, header):
    c = _client(appmod)
    c.get("/")  # 拿到 cookie
    fwd = {header: "for=203.0.113.9" if header == "forwarded" else "203.0.113.9"}
    assert c.get("/api/learn/status", headers=fwd).json() == {"owner": False}
    r = c.get("/", headers=fwd)
    assert owner.COOKIE not in _cookie_header(r)
    m = TestClient(_mini(), client=LOCAL, base_url="http://127.0.0.1:8000")
    cookie = {"cookie": f"{owner.COOKIE}={_token()}"}
    assert m.get("/owner-only", headers=cookie).status_code == 200
    assert m.get("/owner-only", headers={**cookie, **fwd}).status_code == 403


def test_owner_endpoint_needs_cookie_and_same_origin_writes(appmod):
    m = TestClient(_mini(), client=LOCAL, base_url="http://127.0.0.1:8000")
    assert m.get("/owner-only").status_code == 403  # 沒有 cookie
    assert m.get("/owner-only", headers={"cookie": f"{owner.COOKIE}=wrong-token-wrong-token-wrong-token-xx"}).status_code == 403
    ok = {"cookie": f"{owner.COOKIE}={_token()}"}
    assert m.get("/owner-only", headers=ok).status_code == 200
    # 寫入：Origin 是別的網站、"null"、格式不對 → 403；自己的網頁 → 200
    for bad in ("http://evil.example", "https://evil.example:8000", "null", "file://", "http://127.0.0.1.evil.example"):
        assert m.post("/owner-only", headers={**ok, "origin": bad}).status_code == 403, bad
    # 審查 F4：同一台電腦上別的埠（開發伺服器、Jupyter…）也是「同站」，SameSite=Strict 的 cookie 照樣會帶上；
    # 所以 Origin 要跟這個請求自己的「協定＋主機＋埠」完全相同，只有主機在白名單裡不夠
    for bad in ("http://localhost:3000", "http://127.0.0.1:9", "https://localhost:4443", "https://127.0.0.1:8000",
                "http://localhost:8000", "http://127.0.0.1"):
        assert m.post("/owner-only", headers={**ok, "origin": bad}).status_code == 403, bad
    assert m.post("/owner-only", headers={**ok, "origin": "http://127.0.0.1:8000"}).status_code == 200
    # 用哪個網址打開就是哪個來源：localhost:5173（Vite 開發伺服器轉送時 Host 照原樣）、[::1]、預設埠
    for origin, host in (("http://localhost:5173", "localhost:5173"), ("http://[::1]:8000", "[::1]:8000"),
                         ("http://localhost", "localhost"), ("http://localhost:80", "LOCALHOST")):
        assert m.post("/owner-only", headers={**ok, "origin": origin, "host": host}).status_code == 200, origin
    # Sec-Fetch-Site（瀏覽器自己填、網頁改不了）：有就以它為準
    assert m.post("/owner-only", headers={**ok, "origin": "http://localhost:3000", "sec-fetch-site": "same-site"}).status_code == 403
    assert m.post("/owner-only", headers={**ok, "origin": "http://127.0.0.1:8000", "sec-fetch-site": "cross-site"}).status_code == 403
    # 前面有一層改了 Host 的轉送（例如開發伺服器設了 changeOrigin）：瀏覽器說是同源就算數（規格 6.6 的「或」）
    assert m.post("/owner-only", headers={**ok, "origin": "http://localhost:5173", "sec-fetch-site": "same-origin"}).status_code == 200
    # 沒有 Origin：看 Sec-Fetch-Site
    assert m.post("/owner-only", headers={**ok, "sec-fetch-site": "cross-site"}).status_code == 403
    assert m.post("/owner-only", headers={**ok, "sec-fetch-site": "same-site"}).status_code == 403
    assert m.post("/owner-only", headers={**ok, "sec-fetch-site": "none"}).status_code == 403
    assert m.post("/owner-only", headers={**ok, "sec-fetch-site": "same-origin"}).status_code == 200
    # 兩個都沒有（curl）：只接受這台電腦
    assert m.post("/owner-only", headers=ok).status_code == 200
    # 讀取不查 Origin（跨站請求本來就帶不上 SameSite=Strict 的 cookie）
    assert m.get("/owner-only", headers={**ok, "origin": "http://evil.example"}).status_code == 200


def test_dns_rebinding_with_cookie_is_blocked(appmod):
    """惡意網域解析到 127.0.0.1：瀏覽器送的 Host 是攻擊者的網域 → 在最外層就被擋下，根本到不了端點。"""
    m = TestClient(_mini(), client=LOCAL, base_url="http://127.0.0.1:8000")
    ok = {"cookie": f"{owner.COOKIE}={_token()}"}
    r = m.post("/owner-only", headers={**ok, "host": "rebind.evil.example:8000", "origin": "http://rebind.evil.example:8000"})
    assert r.status_code == 400


# ---------------------------------------------------------------- 既有功能照常


def _wait(c, job_id, timeout=240):
    t0 = time.time()
    while time.time() - t0 < timeout:
        st = c.get(f"/api/jobs/{job_id}").json()
        if st["status"] in ("done", "failed"):
            return st
        time.sleep(0.4)
    raise AssertionError("工作逾時")


def test_lan_upload_status_download_still_work(appmod, lan_on):
    c = _client(appmod, PHONE, f"http://{LAN_IP}:8000")
    with FIX.open("rb") as f:
        r = c.post("/api/jobs", files={"file": ("slide_basic.pdf", f, "application/pdf")}, data={"outputs": "pptx"})
    assert r.status_code == 201, r.text
    st = r.json()
    assert st["origin"] == "lan" and st["consent"]["learn"] is False and st["consent"]["cloud"] is False
    job = st["job_id"]
    assert _wait(c, job)["status"] == "done"
    d = c.get(f"/api/jobs/{job}/download/pptx")
    assert d.status_code == 200 and len(d.content) > 1000
    # 同一份工作從這台電腦（localhost）也看得到；刪除照常
    local = _client(appmod)
    assert local.get(f"/api/jobs/{job}").status_code == 200
    assert c.delete(f"/api/jobs/{job}").status_code == 204
    assert local.get(f"/api/jobs/{job}").status_code == 404

"""整個測試套件共用的設定。

測試一律不連網下載模型權重：每個測試預設設 MORTISE_OFFLINE=1（UVDoc 有快取就用、沒有就不用）。
dewarp.py 在 pytest 裡本來就不下載，這是第二道保險。要測下載流程的測試，先把下載函數換成假的，
再在測試裡 monkeypatch.delenv("MORTISE_OFFLINE") 並設 MORTISE_ALLOW_DOWNLOAD=1。
不改 MORTISE_CACHE_DIR：那會讓字型快取和已經有的 UVDoc 快取失效。
"""

import os

import pytest


@pytest.fixture(autouse=True)
def _no_network_downloads(monkeypatch):
    monkeypatch.setenv("MORTISE_OFFLINE", "1")
    yield


@pytest.fixture(autouse=True)
def _claude_off(monkeypatch):
    """測試一律不呼叫 Claude，結果不隨「這台機器剛好有沒有金鑰」而變。要測 AI 路徑的測試直接把假供應商
    （FakeProvider）交給 AiDispatcher；要測開關本身的測試在測試裡自己改這兩個環境變數。"""
    monkeypatch.setenv("MORTISE_AI", "off")
    monkeypatch.setenv("MORTISE_PIPELINE_AI", "off")


@pytest.fixture(autouse=True, scope="session")
def _claude_off_session():
    """整個測試期間的預設（同 _learn_sandbox_session 的理由）：模組層級的 fixture（例如 tests/api 的工作）比每個測試的
    _claude_off 更早建立，背景的轉檔執行緒也可能跨測試；沒有這一層，它們的流水線拿不到 MORTISE_PIPELINE_AI=off。"""
    saved = {k: os.environ.get(k) for k in ("MORTISE_AI", "MORTISE_PIPELINE_AI")}
    os.environ["MORTISE_AI"] = "off"
    os.environ["MORTISE_PIPELINE_AI"] = "off"
    yield
    for k, v in saved.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v


def _with_testserver(hosts: str) -> str:
    """MORTISE_ALLOWED_HOSTS 原本的值再加上 testserver（TestClient 預設送的 Host）。"""
    items = [h for h in (hosts or "").split(",") if h]
    return ",".join(items + ([] if "testserver" in items else ["testserver"]))


@pytest.fixture(autouse=True, scope="session")
def _learn_sandbox_session(tmp_path_factory):
    """整個測試期間的預設：學習資料夾指到暫存資料夾、Host 白名單加 testserver。
    為什麼要有整個測試期間的這一層：tests/api 的 TestClient 與工作都是模組層級的 fixture，比每個測試的 fixture 更早建立，
    背景的轉檔執行緒也可能在測試之間還在跑；沒有這一層，它們會寫進真的學習資料夾（~/.local/share/mortise/learn），
    上傳也會被 Host 白名單擋掉。"""
    saved = {k: os.environ.get(k) for k in ("MORTISE_LEARN", "MORTISE_ALLOWED_HOSTS")}
    os.environ["MORTISE_LEARN"] = str(tmp_path_factory.mktemp("learn-session"))
    os.environ["MORTISE_ALLOWED_HOSTS"] = _with_testserver(saved["MORTISE_ALLOWED_HOSTS"] or "")
    yield
    for k, v in saved.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v


@pytest.fixture(autouse=True)
def _learn_sandbox(monkeypatch, tmp_path_factory):
    """每個測試一個新的學習資料夾（帳本、墓碑、花費帳本、擁有者權杖都在裡面），測試之間互不影響。"""
    monkeypatch.setenv("MORTISE_LEARN", str(tmp_path_factory.mktemp("learn")))
    monkeypatch.setenv("MORTISE_ALLOWED_HOSTS", _with_testserver(os.environ.get("MORTISE_ALLOWED_HOSTS", "")))

"""active.json 與停用名單：換上、退回都是原子的（讀的人只看到完整的舊檔或新檔；寫到一半被殺也一樣）；
models_for_job 濾掉停用、暫停、過期、壞掉的模型；快取命中夠快；過期的六樣。"""

from __future__ import annotations

import json
import os
import signal
import statistics
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest

from mortise.decide import model as M
from mortise.decide import slots as S
from mortise.learn import active, paths

REPO = Path(__file__).resolve().parents[2]

UPSTREAM = {"stages": {"1": "3", "2": "5", "3": "9", "4": "2", "5": "7"}, "cfg": "c0ffee00c0ffee00", "ocr": "1a2b3c",
            "uv": "none", "fonts": "f0f0f0f0f0f0", "canary": "ca11ab1e"}


@pytest.fixture()
def learn_dir(tmp_path, monkeypatch):
    d = tmp_path / "learn"
    monkeypatch.setenv(paths.ENV, str(d))
    monkeypatch.delenv("MORTISE_MODELS", raising=False)
    active.clear_caches()
    yield d
    active.clear_caches()


def make_pack(slot: str = "s5.bold", *, intercept: float = 0.0, tau: float = 0.5, upstream: dict | None = None) -> dict:
    cols = list(S.columns(slot))
    n = len(cols)
    body = {"format": M.FORMAT, "slot": slot, "schema": S.SLOTS[slot].schema, "kind": S.SLOTS[slot].kind, "group": "screenshot",
            "features": cols, "ranges": {"lo": [-1e6] * n, "hi": [1e6] * n, "margin": 0.1}, "algo": "logreg",
            "logreg": {"mean": [0.0] * n, "scale": [1.0] * n, "coef": [0.0] * n, "intercept": intercept}, "gbdt": None,
            "calibration": {"type": "none"}, "tau": tau,
            "upstream": {**(upstream or UPSTREAM), "code": "abc"},
            "trained": {"at": "2026-12-07T03:12:45Z", "backend": "numpy-logreg/1", "seed": 7, "rows": 300, "docs": 12}}
    sha = M.pack_sha256(body)
    return {**body, "sha256": sha, "id": M.model_id(slot, sha)}


def install(pack: dict) -> dict:
    d = paths.model_dir(pack["slot"], pack["id"])
    d.mkdir(parents=True, exist_ok=True)
    (d / "model.json").write_text(json.dumps(pack, sort_keys=True), encoding="utf-8")
    return {"model": pack["id"], "sha256": pack["sha256"], "tau": pack["tau"]}


def entry(pin: dict, state: str = "watch") -> dict:
    return {**pin, "state": state, "since": "2026-12-07T03:41:00Z", "previous": None}


def active_doc(slots: dict) -> dict:
    return {"format": "mortise.active/2", "updated": "2026-12-07T03:41:00Z", "slots": slots, "settings": {}, "calibration": {}}


# ---------------------------------------------------------------- 讀寫


def test_missing_or_broken_active_json(learn_dir):
    assert active.read_active() == {"format": "mortise.active/2", "updated": None, "slots": {}, "settings": {}, "calibration": {}}
    assert active.active_ok()
    paths.active_file().parent.mkdir(parents=True)
    paths.active_file().write_text("{不是 JSON", encoding="utf-8")
    assert active.read_active()["slots"] == {} and not active.active_ok()
    assert active.current_pins() == {}


def test_write_is_validated_and_canonical(learn_dir):
    pin = install(make_pack())
    doc = active_doc({"s5.bold": {"screenshot": entry(pin), "photo": None}})
    raw = active.write_active(doc)
    assert paths.active_file().read_bytes() == raw
    assert active.encode_active(json.loads(raw)) == raw  # 讀回來再編一次，位元組相同
    assert active.read_active()["slots"]["s5.bold"]["screenshot"]["model"] == pin["model"]
    with pytest.raises(ValueError):
        active.write_active(active_doc({"s5.bold": {"screenshot": {**entry(pin), "model": "s5.font@00000000"}}}))
    with pytest.raises(ValueError):
        active.write_active(b'{"format": "mortise.active/2", "slots": "x"}')
    assert paths.active_file().read_bytes() == raw  # 壞的沒有寫進去
    assert [p.name for p in paths.registry_dir().iterdir()] == ["active.json"]  # 沒有留下暫存檔


def test_swap_and_rollback_are_atomic_for_concurrent_readers(learn_dir):
    """另一個程序來回換上、退回 400 次；這裡同時一直讀：每次讀到的都是完整的 A 或 B（位元組完全相同）。"""
    a_pin = install(make_pack(intercept=0.0))
    b_pin = install(make_pack(intercept=1.0))
    a = active.encode_active(active_doc({"s5.bold": {"screenshot": entry(a_pin, "live")}}))
    b = active.encode_active(active_doc({"s5.bold": {"screenshot": entry(b_pin, "watch")}}))
    active.write_active(a)
    env = dict(os.environ, PYTHONPATH=str(REPO))
    code = textwrap.dedent(f"""
        from mortise.learn import active
        a, b = {a!r}, {b!r}
        print("go", flush=True)
        for i in range(400):
            active.write_active(b)   # 換上
            active.write_active(a)   # 退回（原樣寫回當初的位元組）
        print("done", flush=True)
    """)
    p = subprocess.Popen([sys.executable, "-c", code], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    assert p.stdout.readline().strip() == "go"
    seen = {"a": 0, "b": 0}
    f = paths.active_file()
    while p.poll() is None:
        data = f.read_bytes()
        assert data in (a, b), data[:80]
        seen["a" if data == a else "b"] += 1
        pins = active.current_pins()["s5.bold"]["screenshot"]["model"]
        assert pins in (a_pin["model"], b_pin["model"])
    out, err = p.communicate(timeout=60)
    assert p.returncode == 0, err
    assert f.read_bytes() == a  # 退回後與當初逐位元組相同
    assert seen["a"] + seen["b"] > 20


def test_writer_killed_midway_leaves_old_or_new(learn_dir):
    a_pin = install(make_pack(intercept=0.0))
    b_pin = install(make_pack(intercept=2.0))
    a = active.encode_active(active_doc({"s5.bold": {"screenshot": entry(a_pin, "live")}}))
    b = active.encode_active(active_doc({"s5.bold": {"screenshot": entry(b_pin, "watch")}}))
    active.write_active(a)
    env = dict(os.environ, PYTHONPATH=str(REPO))
    code = textwrap.dedent(f"""
        from mortise.learn import active
        a, b = {a!r}, {b!r}
        print("go", flush=True)
        while True:
            active.write_active(b)
            active.write_active(a)
    """)
    for delay in (0.05, 0.13, 0.31):
        p = subprocess.Popen([sys.executable, "-c", code], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        assert p.stdout.readline().strip() == "go"
        time.sleep(delay)
        p.send_signal(signal.SIGKILL)
        p.wait(10)
        assert paths.active_file().read_bytes() in (a, b)
        assert json.loads(paths.active_file().read_bytes())["format"] == "mortise.active/2"
    # 鎖隨程序死掉而放開
    active.write_active(a)


# ---------------------------------------------------------------- 釘住與一份工作的模型組


def test_current_pins_only_watch_and_live(learn_dir, monkeypatch):
    p1 = install(make_pack("s5.bold"))
    p2 = install(make_pack("s5.font"))
    p3 = install(make_pack("s5.bold", intercept=3.0))
    active.write_active(active_doc({
        "s5.bold": {"screenshot": entry(p1, "live"), "photo": entry(p3, "suspended"), "scanned_pdf": None},
        "s5.font": {"screenshot": entry(p2, "watch")},
    }))
    pins = active.current_pins()
    assert pins == {"s5.bold": {"screenshot": p1}, "s5.font": {"screenshot": p2}}
    # 停用名單上的不釘
    paths.revoked_file().write_text(json.dumps({"models": {p2["model"]: {"at": "2026-12-07T05:00:00Z", "reason": "rollback"}}}))
    assert active.current_pins() == {"s5.bold": {"screenshot": p1}}
    monkeypatch.setenv("MORTISE_MODELS", "none")
    assert active.current_pins() == {}


def test_models_for_job_filters(learn_dir):
    good = make_pack("s5.bold")
    font = make_pack("s5.font")
    old = make_pack("s5.bold", intercept=5.0, upstream={**UPSTREAM, "stages": {**UPSTREAM["stages"], "3": "8"}})
    pins = {"s5.bold": {"screenshot": install(good), "photo": install(old)}, "s5.font": {"screenshot": install(font)}}
    ms = active.models_for_job(pins, upstream=UPSTREAM)
    assert sorted((m.slot, m.group) for m in ms.models) == [("s5.bold", "screenshot"), ("s5.font", "screenshot")]
    st = active.pin_status(pins, upstream=UPSTREAM)
    assert st["s5.bold"]["photo"] == {"model": old["id"], "state": "expired", "reasons": ["stages"]}
    assert active.models_for_job(None) is M.EMPTY_MODELS and active.models_for_job({}) is M.EMPTY_MODELS

    # 暫停：active.json 同一格目前就是這個模型、而且 suspended
    active.write_active(active_doc({"s5.bold": {"screenshot": entry(pins["s5.bold"]["screenshot"], "suspended")}}))
    ms = active.models_for_job(pins, upstream=UPSTREAM)
    assert ms.get("s5.bold", "screenshot") is None and ms.get("s5.font", "screenshot") is not None
    # 同一格換成別的模型暫停：釘住的舊模型照用
    other = install(make_pack("s5.bold", intercept=7.0))
    active.write_active(active_doc({"s5.bold": {"screenshot": entry(other, "suspended")}}))
    assert active.models_for_job(pins, upstream=UPSTREAM).get("s5.bold", "screenshot") is not None

    # 停用名單：連已經釘住的舊工作也不再用
    paths.revoked_file().write_text(json.dumps({"models": {font["id"]: {"at": "2026-12-07T05:00:00Z", "reason": "rollback"}}}))
    ms = active.models_for_job(pins, upstream=UPSTREAM)
    assert ms.get("s5.font", "screenshot") is None and ms.get("s5.bold", "screenshot") is not None
    assert active.pin_status(pins, upstream=UPSTREAM)["s5.font"]["screenshot"]["state"] == "revoked"


def test_canary_unknown_means_expired(learn_dir):
    pins = {"s5.bold": {"screenshot": install(make_pack())}}
    assert not active.models_for_job(pins, upstream={**UPSTREAM, "canary": None})
    assert active.pin_status(pins, upstream={**UPSTREAM, "canary": None})["s5.bold"]["screenshot"]["reasons"] == ["canary_unknown"]


def test_bad_pack_reports_every_time(learn_dir):
    pack = make_pack()
    pin = install(pack)
    f = paths.model_dir("s5.bold", pack["id"]) / "model.json"
    broken = dict(pack, tau=0.9)  # 內容改了、雜湊沒改
    f.write_text(json.dumps(broken), encoding="utf-8")
    errors: list = []
    for _ in range(2):  # 第二次是快取命中：事件照樣記
        ms = active.models_for_job({"s5.bold": {"screenshot": pin}}, upstream=UPSTREAM, on_error=lambda *a: errors.append(a))
        assert not ms
    assert errors == [("s5.bold", "screenshot", "sha256")] * 2
    # 檔案不見
    errors.clear()
    missing = {"s5.bold": {"photo": {"model": "s5.bold@00000000", "sha256": "0" * 64, "tau": 0.5}}}
    assert not active.models_for_job(missing, upstream=UPSTREAM, on_error=lambda *a: errors.append(a))
    assert errors == [("s5.bold", "photo", "io")]


def test_unreadable_revoked_list_disables_everything(learn_dir):
    pins = {"s5.bold": {"screenshot": install(make_pack())}}
    assert active.models_for_job(pins, upstream=UPSTREAM)
    paths.registry_dir().mkdir(parents=True, exist_ok=True)
    paths.revoked_file().write_text("{壞掉", encoding="utf-8")
    errors: list = []
    assert not active.models_for_job(pins, upstream=UPSTREAM, on_error=lambda *a: errors.append(a))
    assert errors == [("s5.bold", "screenshot", "revoked_unreadable")]
    assert active.read_revoked() == {} and not active.revoked_ok()


def test_models_none_env_turns_everything_off(learn_dir, monkeypatch):
    pins = {"s5.bold": {"screenshot": install(make_pack())}}
    assert active.models_for_job(pins, upstream=UPSTREAM)
    monkeypatch.setenv("MORTISE_MODELS", "none")
    assert active.models_for_job(pins, upstream=UPSTREAM) is M.EMPTY_MODELS


def test_cache_hit_is_fast_and_invalidated_by_changes(learn_dir):
    pins = {"s5.bold": {"screenshot": install(make_pack())}, "s5.font": {"screenshot": install(make_pack("s5.font"))}}
    active.write_active(active_doc({}))
    first = active.models_for_job(pins, upstream=UPSTREAM)
    times = []
    for _ in range(300):
        t0 = time.perf_counter()
        ms = active.models_for_job(pins, upstream=UPSTREAM)
        times.append(time.perf_counter() - t0)
        assert ms is first
    med, worst = statistics.median(times) * 1000, max(times) * 1000
    print(f"\n[量測] models_for_job 快取命中：中位數 {med:.3f} 毫秒，最慢 {worst:.3f} 毫秒（300 次）")
    assert med <= 5.0
    paths.revoked_file().write_text(json.dumps({"models": {pins["s5.font"]["screenshot"]["model"]:
                                                           {"at": "2026-12-07T05:00:00Z", "reason": "manual"}}}))
    assert active.models_for_job(pins, upstream=UPSTREAM).get("s5.font", "screenshot") is None


# ---------------------------------------------------------------- 過期與目前的上游


@pytest.mark.parametrize("change,reason", [
    ({"stages": {**UPSTREAM["stages"], "5": "8"}}, "stages"),
    ({"cfg": "other"}, "cfg"),
    ({"ocr": "ffffff"}, "ocr"),
    ({"uv": "ab12"}, "uv"),
    ({"fonts": "another"}, "fonts"),
    ({"canary": "changed"}, "canary"),
    ({"canary": None}, "canary_unknown"),
])
def test_expired_reasons_each_item(change, reason):
    pack = make_pack()
    assert active.expired_reasons(pack, UPSTREAM) == []
    assert active.expired_reasons(pack, {**UPSTREAM, **change}) == [reason]


def test_expired_reasons_schema_and_missing():
    pack = make_pack()
    assert active.expired_reasons(dict(pack, schema="99"), UPSTREAM) == ["schema"]
    assert active.expired_reasons({k: v for k, v in pack.items() if k != "upstream"}, UPSTREAM) == ["upstream_missing"]
    assert active.expired_reasons(pack, None) == ["upstream_missing"]
    # code 欄只供參考，不觸發過期
    assert active.expired_reasons(dict(pack, upstream={**pack["upstream"], "code": "zzz"}), UPSTREAM) == []


def test_current_upstream_reads_canary_file(learn_dir, monkeypatch):
    from mortise import engine
    from mortise.config import Config
    from mortise.eval import machine

    monkeypatch.setattr(machine, "fingerprint", lambda *a, **k: {"hash": "m4c41n3", "fonts": {"hash": "f0n75", "count": 3}})
    monkeypatch.setitem(engine._VERIFY_ENGINE, "v", None)  # 不啟動 LibreOffice
    cfg = Config.load()
    up = active.current_upstream(cfg)
    assert set(up) >= {"stages", "cfg", "ocr", "uv", "fonts", "canary", "engine", "machine"}
    assert sorted(up["stages"]) == ["1", "2", "3", "4", "5"] and up["fonts"] == "f0n75" and up["canary"] is None
    assert up["cfg"] == cfg.key(*active.UPSTREAM_CFG_SECTIONS)
    assert "-dm" not in up["engine"]
    f = paths.canary_file(up["engine"], "m4c41n3")
    f.parent.mkdir(parents=True)
    f.write_text(json.dumps({"fingerprint": "abcd1234"}), encoding="utf-8")
    assert active.current_upstream(cfg)["canary"] == "abcd1234"  # 不用重啟就生效
    # 用真的上游判斷：剛剛算好金絲雀的模型沒過期
    pack = make_pack(upstream={k: up[k] for k in ("stages", "cfg", "ocr", "uv", "fonts")} | {"canary": "abcd1234"})
    pins = {"s5.bold": {"screenshot": install(pack)}}
    assert active.models_for_job(pins, cfg=cfg)
    f.write_text(json.dumps({"fingerprint": "different"}), encoding="utf-8")
    assert not active.models_for_job(pins, cfg=cfg)  # 金絲雀檔一變，快取跟著失效

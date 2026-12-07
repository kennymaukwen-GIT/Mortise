"""三個同意開關與來源（規格 3.5、6.1；驗收第 12 項的後端）。

- 上傳時的 learn、keep_copy、cloud 與來源（owner／lan）寫進 job.json（含時間）；allow_training 永遠等於 keep_copy。
- 只送舊欄位 allow_training 等同 keep_copy；兩個都送以 keep_copy 為準。
- 區網上傳（不是擁有者）預設全關；送了 cloud=true 也當 false。擁有者的預設照 learn.toml（預設：拿去學開、其他關）。
- 補開與撤回（JobManager.set_consent）：區網工作不能補開；撤回「拿去學」在回應前寫好墓碑。
只用 tests/fixtures 的虛構檔；工作建立後立刻刪掉（這裡不需要等它跑完）。
"""

from __future__ import annotations

import importlib
import json
import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from mortise.learn import paths, tombstones

FIX = Path(__file__).parents[1] / "fixtures" / "slide_basic.pdf"
LOCAL = ("127.0.0.1", 50000)
PHONE = ("192.168.77.20", 50000)


@pytest.fixture(scope="module")
def appmod(tmp_path_factory):
    os.environ["MORTISE_JOBS"] = str(tmp_path_factory.mktemp("jobs"))
    import mortise.api.app as appmod

    importlib.reload(appmod)
    return appmod


def _owner_client(appmod) -> TestClient:
    c = TestClient(appmod.app, client=LOCAL, base_url="http://127.0.0.1:8000")
    assert c.get("/api/learn/status").json()["owner"] is True  # 拿到擁有者 cookie
    return c


def _phone_client(appmod) -> TestClient:
    return TestClient(appmod.app, client=PHONE, base_url="http://127.0.0.1:8000")


def _upload(c: TestClient, **fields) -> dict:
    data = {"outputs": "pptx", **{k: ("true" if v is True else "false" if v is False else v) for k, v in fields.items()}}
    with FIX.open("rb") as f:
        r = c.post("/api/jobs", files={"file": ("slide_basic.pdf", f, "application/pdf")}, data=data)
    assert r.status_code == 201, r.text
    return r.json()


def _job_json(appmod, job_id: str) -> dict:
    return json.loads((appmod.JOBS.root / job_id / "job.json").read_text(encoding="utf-8"))


def _done(appmod, job_id: str) -> None:
    appmod.JOBS.delete(job_id)


def test_owner_defaults_and_job_json(appmod):
    c = _owner_client(appmod)
    st = _upload(c)
    try:
        assert st["origin"] == "owner"
        assert {k: st["consent"][k] for k in ("learn", "keep_copy", "cloud")} == {"learn": True, "keep_copy": False, "cloud": False}
        assert st["learned_models"] == [] and st["allow_training"] is False
        j = _job_json(appmod, st["job_id"])
        c_ = j["consent"]
        assert c_["learn"] is True and c_["keep_copy"] is False and c_["cloud"] is False and c_["origin"] == "owner"
        assert isinstance(c_["at"], str) and c_["at"].endswith("Z")
        assert j["allow_training"] is False and j["models"] == {}
    finally:
        _done(appmod, st["job_id"])


def test_owner_explicit_switches(appmod):
    c = _owner_client(appmod)
    st = _upload(c, learn=False, keep_copy=True, cloud=True)
    try:
        j = _job_json(appmod, st["job_id"])
        assert (j["consent"]["learn"], j["consent"]["keep_copy"], j["consent"]["cloud"]) == (False, True, True)
        assert j["allow_training"] is True and st["allow_training"] is True
    finally:
        _done(appmod, st["job_id"])


@pytest.mark.parametrize("who", ["owner", "lan"])
def test_allow_training_is_an_alias_of_keep_copy(appmod, who):
    c = _owner_client(appmod) if who == "owner" else _phone_client(appmod)
    a = _upload(c, allow_training=True)
    b = _upload(c, allow_training=True, keep_copy=False)  # 兩個都送：以 keep_copy 為準
    d = _upload(c, allow_training=False, keep_copy=True)
    try:
        for st, want in ((a, True), (b, False), (d, True)):
            j = _job_json(appmod, st["job_id"])
            assert j["consent"]["keep_copy"] is want and j["allow_training"] is want
    finally:
        for st in (a, b, d):
            _done(appmod, st["job_id"])


def test_lan_defaults_all_off_and_cloud_forced_off(appmod):
    c = _phone_client(appmod)
    st = _upload(c)
    st2 = _upload(c, learn=True, cloud=True, keep_copy=True)
    try:
        j = _job_json(appmod, st["job_id"])
        assert st["origin"] == "lan" and j["consent"]["origin"] == "lan"
        assert (j["consent"]["learn"], j["consent"]["keep_copy"], j["consent"]["cloud"]) == (False, False, False)
        j2 = _job_json(appmod, st2["job_id"])
        assert j2["consent"]["cloud"] is False  # 區網一律不讓 Claude 看
        assert j2["consent"]["learn"] is True and j2["consent"]["keep_copy"] is True  # 上傳的人自己勾的照收
    finally:
        _done(appmod, st["job_id"])
        _done(appmod, st2["job_id"])


def test_owner_without_cookie_counts_as_lan(appmod):
    """這台電腦上的 curl（沒有 cookie）或帶轉送標頭的請求：都當成區網上傳（預設全關），寧可少收。"""
    c = TestClient(appmod.app, client=LOCAL, base_url="http://127.0.0.1:8000")
    st = _upload(c)
    c2 = _owner_client(appmod)
    with FIX.open("rb") as f:
        r = c2.post("/api/jobs", files={"file": ("slide_basic.pdf", f, "application/pdf")}, data={"outputs": "pptx"},
                    headers={"x-forwarded-for": "203.0.113.9"})
    st2 = r.json()
    try:
        assert st["origin"] == "lan" and st["consent"]["learn"] is False
        assert st2["origin"] == "lan" and st2["consent"]["learn"] is False
    finally:
        _done(appmod, st["job_id"])
        _done(appmod, st2["job_id"])


def test_owner_defaults_follow_learn_toml(appmod):
    paths.ensure()
    paths.settings_file().write_text("[consent]\nowner_learn = false\nowner_keep_copy = true\n", encoding="utf-8")
    c = _owner_client(appmod)
    st = _upload(c)
    try:
        assert c.get("/api/learn/status").json()["consent_defaults"] == {"learn": False, "keep_copy": True, "cloud": False}
        j = _job_json(appmod, st["job_id"])
        assert (j["consent"]["learn"], j["consent"]["keep_copy"]) == (False, True)
    finally:
        _done(appmod, st["job_id"])


def test_job_manager_create_without_consent(appmod):
    from mortise.artifacts import Intent, OutputFormat

    jobs = appmod.JOBS
    a = jobs.create(FIX, "slide_basic.pdf", Intent(outputs=[OutputFormat.PPTX]), True)
    b = jobs.create(FIX, "slide_basic.pdf", Intent(outputs=[OutputFormat.PPTX]), False, origin="lan",
                    consent={"learn": True, "cloud": True})
    try:
        ja, jb = _job_json(appmod, a), _job_json(appmod, b)
        assert (ja["consent"]["learn"], ja["consent"]["keep_copy"], ja["consent"]["cloud"], ja["consent"]["origin"]) == (False, True, False, "owner")
        assert (jb["consent"]["learn"], jb["consent"]["keep_copy"], jb["consent"]["cloud"], jb["consent"]["origin"]) == (True, False, False, "lan")
    finally:
        _done(appmod, a)
        _done(appmod, b)


def test_old_job_without_consent_reads_as_lan(appmod):
    jobs = appmod.JOBS
    st = jobs.consent_of({"allow_training": True})
    assert st == {"learn": False, "keep_copy": True, "cloud": False, "at": None, "origin": "lan"}
    # 流水線用的來源也是區網（套區網每日上限），與狀態一致；有 consent 的工作照記錄的來源
    assert jobs._origin({"allow_training": True}) == "lan"
    assert jobs._origin({"consent": {"origin": "owner"}}) == "owner"
    assert jobs._origin({"consent": {"origin": "lan"}}) == "lan"


def test_set_consent_withdraw_and_lan_cannot_be_reenabled(appmod):
    c = _owner_client(appmod)
    mine = _upload(c)["job_id"]
    phone = _upload(_phone_client(appmod))["job_id"]
    jobs = appmod.JOBS
    try:
        out = jobs.set_consent(mine, learn=False)
        assert out["learn"] is False and tombstones.is_dead(mine)  # 回來之前已經寫好墓碑
        assert _job_json(appmod, mine)["consent"]["learn"] is False
        out = jobs.set_consent(mine, learn=True)  # 擁有者自己的工作可以補開：解除墓碑
        assert out["learn"] is True and not tombstones.is_dead(mine)
        with pytest.raises(PermissionError):
            jobs.set_consent(phone, learn=True)
        with pytest.raises(PermissionError):
            jobs.set_consent(phone, keep_copy=True)
        assert _job_json(appmod, phone)["consent"]["learn"] is False
        jobs.set_consent(phone, learn=False)  # 撤回（本來就關）照樣可以
    finally:
        _done(appmod, mine)
        _done(appmod, phone)


def test_running_pipeline_does_not_overwrite_withdrawn_consent(appmod):
    """正在跑的流水線拿著舊的 state：它寫回 job.json 時，剛撤回的同意不會被蓋回去。"""
    from mortise.api.jobs import JobPipeline

    c = _owner_client(appmod)
    job = _upload(c)["job_id"]
    try:
        stale = JobPipeline(appmod.JOBS.root / job)  # 撤回之前建的（像正在跑的那一個）
        appmod.JOBS.set_consent(job, learn=False)
        stale.state["status"] = "running"
        stale._save_state()
        j = _job_json(appmod, job)
        assert j["consent"]["learn"] is False
    finally:
        _done(appmod, job)

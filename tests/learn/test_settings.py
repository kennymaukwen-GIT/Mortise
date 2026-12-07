"""learn.toml 的讀取（缺鍵用預設、壞值只警告不當掉）與學習資料夾的位置規則。"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from mortise.learn import paths, settings


@pytest.fixture()
def learn_dir(tmp_path, monkeypatch):
    d = tmp_path / "learn"
    monkeypatch.setenv(paths.ENV, str(d))
    return d


# ---------------------------------------------------------------- 位置規則


def test_env_wins_over_everything(tmp_path, monkeypatch):
    monkeypatch.setenv(paths.ENV, str(tmp_path / "mine"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg"))
    assert paths.root() == tmp_path / "mine"
    monkeypatch.setattr(paths.sys, "platform", "darwin")
    assert paths.root() == tmp_path / "mine"


def test_env_expands_home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv(paths.ENV, "~/elsewhere")
    assert paths.root() == tmp_path / "elsewhere"


def test_default_locations(tmp_path, monkeypatch):
    monkeypatch.delenv(paths.ENV, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(paths.sys, "platform", "linux")
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg"))
    assert paths.root() == tmp_path / "xdg" / "mortise" / "learn"
    monkeypatch.delenv("XDG_DATA_HOME")
    assert paths.root() == tmp_path / ".local" / "share" / "mortise" / "learn"
    monkeypatch.setattr(paths.sys, "platform", "darwin")
    assert paths.root() == tmp_path / "Library" / "Application Support" / "Mortise" / "learn"


def test_empty_env_is_ignored(tmp_path, monkeypatch):
    monkeypatch.setenv(paths.ENV, "   ")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "x"))
    monkeypatch.setattr(paths.sys, "platform", "linux")
    assert paths.root() == tmp_path / "x" / "mortise" / "learn"


def test_root_is_read_at_call_time_and_not_created(tmp_path, monkeypatch):
    monkeypatch.setenv(paths.ENV, str(tmp_path / "a"))
    f1 = paths.ledger_file("decisions", "202612")
    monkeypatch.setenv(paths.ENV, str(tmp_path / "b"))
    f2 = paths.ledger_file("decisions", "202612")
    assert f1 == tmp_path / "a" / "ledger" / "decisions-202612.jsonl"
    assert f2 == tmp_path / "b" / "ledger" / "decisions-202612.jsonl"
    assert not (tmp_path / "a").exists() and not (tmp_path / "b").exists()


def test_ensure_creates_private_dirs(learn_dir):
    base = paths.ensure()
    assert base == learn_dir
    assert (learn_dir.stat().st_mode & 0o077) == 0  # 根本身也只給自己（審查 F7：原本是 0755）
    for name in ("ledger", "costs", "groups", "registry", "models", "state", "locks"):
        d = learn_dir / name
        assert d.is_dir()
        assert (d.stat().st_mode & 0o077) == 0, name


def test_ensure_does_not_tighten_an_existing_root(tmp_path, monkeypatch):
    """使用者自己建好、自己設權限的資料夾（MORTISE_LEARN 指過去）不去改它；只管新建的。"""
    d = tmp_path / "mine"
    d.mkdir(mode=0o750)
    d.chmod(0o750)
    monkeypatch.setenv(paths.ENV, str(d))
    paths.ensure()
    assert (d.stat().st_mode & 0o777) == 0o750
    assert ((d / "ledger").stat().st_mode & 0o077) == 0


def test_named_files(learn_dir):
    assert paths.lock_file("ledger") == learn_dir / "locks" / "ledger.lock"
    assert paths.active_file() == learn_dir / "registry" / "active.json"
    assert paths.busy_file() == learn_dir / "state" / "busy.json"
    assert paths.groups_index() == learn_dir / "groups" / "index.jsonl"
    assert paths.canary_file("mortise-1.0+s1v1-dmabc123", "m1") == learn_dir / "state" / "canary" / "mortise-1.0+s1v1__m1.json"
    with pytest.raises(ValueError):
        paths.ledger_file("notes", "202612")
    with pytest.raises(ValueError):
        paths.lock_file("other")
    with pytest.raises(ValueError):
        paths.model_dir("s5.bold", "../x")


def test_month_of_is_utc():
    assert paths.month_of("2026-12-31T23:59:59Z") == "202612"
    assert paths.month_of("2027-01-01T00:00:00Z") == "202701"


def test_salt_is_stable_and_private(learn_dir):
    a = paths.salted("20261207-aaaaaaaaaaaa")
    b = paths.salted("20261207-aaaaaaaaaaaa")
    assert a == b and len(a) == 16
    s = learn_dir / "state" / "salt"
    assert s.stat().st_size == 32 and (s.stat().st_mode & 0o077) == 0
    assert "20261207-aaaaaaaaaaaa" not in s.read_bytes().decode("latin-1")


def test_sync_warnings(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    assert paths.sync_warnings([tmp_path / "Documents" / "learn"]) == ["icloud_path"]
    assert paths.sync_warnings([tmp_path / "Library" / "Mobile Documents" / "x"]) == ["icloud_path"]
    assert paths.sync_warnings([tmp_path / ".local" / "share" / "mortise" / "learn"]) == []


def test_atomic_write_replaces_whole_file(tmp_path):
    f = tmp_path / "x.json"
    paths.atomic_write(f, b"old")
    paths.atomic_write(f, "new")
    assert f.read_bytes() == b"new"
    assert [p.name for p in tmp_path.iterdir()] == ["x.json"]  # 沒有留下暫存檔
    assert (f.stat().st_mode & 0o777) == 0o600


# ---------------------------------------------------------------- learn.toml


def test_no_file_gives_spec_defaults(learn_dir):
    s = settings.load()
    assert s.warnings == []
    assert s.learn.window == "01:00-06:00" and s.learn.idle_minutes == 30 and s.learn.max_minutes == 60
    assert s.consent.owner_learn is True
    assert s.consent.owner_keep_copy is False  # 規格 9.2 第 4 項的預設
    assert s.consent.owner_cloud is False  # 規格 9.2 第 3 項的預設
    assert (s.budget.learn_monthly_usd, s.budget.pipeline_monthly_usd, s.budget.lan_daily_usd) == (8.0, 15.0, 2.0)  # 9.2 第 5 項
    assert s.budget.learn_daily_usd == 0.5
    assert (s.shadow.min_jobs, s.shadow.wait_days, s.shadow.max_days) == (3, 3, 14)
    assert (s.watch.jobs, s.watch.days, s.watch.min_jobs) == (20, 14, 10)
    assert s.ledger.keep_days == 365
    assert s.gate == {}


def test_missing_keys_use_defaults(learn_dir):
    learn_dir.mkdir(parents=True)
    paths.settings_file().write_text("[learn]\nidle_minutes = 45\n\n[budget]\nlearn_monthly_usd = 5\n", encoding="utf-8")
    s = settings.load()
    assert s.warnings == []
    assert s.learn.idle_minutes == 45 and s.learn.window == "01:00-06:00"
    assert s.budget.learn_monthly_usd == 5.0 and s.budget.pipeline_monthly_usd == 15.0
    assert s.watch.jobs == 20


def test_bad_values_warn_and_keep_defaults(learn_dir):
    learn_dir.mkdir(parents=True)
    paths.settings_file().write_text(
        "\n".join([
            "[learn]", 'window = "25:00-99:00"', "idle_minutes = -5", 'max_minutes = "很久"', "enabled = false",
            "[budget]", 'learn_monthly_usd = "abc"', "lan_daily_usd = -1", "pipeline_monthly_usd = 20",
            "[claude]", 'auditor_effort = "extreme"',
            "[watch]", "jobs = 5", "min_jobs = 9",
            "[gate]", 'g1_min_answers = "多"', "g3_min_actions = 40",
            "[mystery]", "x = 1",
            "[ledger]", "unknown_key = 3",
        ]) + "\n", encoding="utf-8")
    s = settings.load()
    assert s.learn.window == "01:00-06:00" and s.learn.idle_minutes == 30 and s.learn.max_minutes == 60
    assert s.learn.enabled is False  # 好的鍵照用
    assert s.budget.learn_monthly_usd == 8.0 and s.budget.lan_daily_usd == 2.0 and s.budget.pipeline_monthly_usd == 20.0
    assert s.claude.auditor_effort == "low"
    assert s.watch.jobs == 5 and s.watch.min_jobs == 5  # 跨鍵檢查：min_jobs 不可大於 jobs
    assert s.gate == {"g3_min_actions": 40.0}
    text = "\n".join(s.warnings)
    for key in ("window", "idle_minutes", "max_minutes", "learn_monthly_usd", "lan_daily_usd", "auditor_effort",
                "min_jobs", "g1_min_answers", "[mystery]", "unknown_key"):
        assert key in text, key
    # 警告是中文白話，不是 pydantic 的英文訊息
    assert "Input should" not in text and "validation error" not in text


def test_broken_toml_never_raises(learn_dir):
    learn_dir.mkdir(parents=True)
    paths.settings_file().write_text("[learn\nidle_minutes = = 3\n", encoding="utf-8")
    s = settings.load()
    assert s.learn.idle_minutes == 30
    assert len(s.warnings) == 1 and "讀不懂" in s.warnings[0]


def test_unreadable_file_never_raises(learn_dir):
    learn_dir.mkdir(parents=True)
    paths.settings_file().write_bytes(b"\xff\xfe\x00bad")
    s = settings.load()
    assert s.budget.learn_monthly_usd == 8.0 and s.warnings


def test_section_not_a_table(learn_dir):
    s = settings.parse('learn = 3\nbudget = "x"\n')
    assert s.learn.idle_minutes == 30 and s.budget.learn_monthly_usd == 8.0
    assert len(s.warnings) == 2


def test_retro_days_capped_by_retention():
    s = settings.defaults()
    assert settings.retro_days_effective(s) == 30
    assert settings.retro_days_effective(s, 14) == 14
    assert settings.retro_days_effective(s, 90) == 30


def test_settings_file_lives_in_learn_dir(learn_dir):
    assert paths.settings_file() == Path(os.environ[paths.ENV]) / "learn.toml"

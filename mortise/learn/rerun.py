"""暫存複本重跑（規格 3.1 G4.5、3.4）：把一份工作複製到暫存資料夾，用指定的模型組重跑⑤到⑦。

為什麼要複製：關卡與影子要比「換了模型，成品會不會變差」，但絕對不能動到使用者的工作——
原工作資料夾裡的產物、快取、job.json 一個位元都不能改（測試：前後的雜湊相同）。

複製什麼：輸入檔、job.json（含修正單）、①到④的產物與它們用到的二進位檔、只含①到④的 manifest。
不複製：⑤⑥⑦的產物、decisions/（追蹤）、labels/、ai/（Claude 的回答快取）、feedback/。
複本在 out_root/<sha256(工作編號 + 模型組的 JSON) 前 16 碼>/；同一組再跑一次會先清掉舊的複本。

重跑時①到④一律沿用複本裡的產物（不重算）：比的只是⑤的判斷換了模型之後的差別，①到④跟原工作完全相同；
⑤到⑦用不到 Claude，所以 ai 參數只是照規格把 MORTISE_PIPELINE_AI 設成 off 或 replay（萬一用到也絕不連網）。

在子程序跑（python -m mortise.learn.rerun <複本> --pins <檔> --ai <off|replay>）：
流水線的模組層級快取、字型庫都不會跟伺服器或夜間流程的程序混在一起，逾時也可以整個停掉。

有墓碑（被刪除或撤回）或 consent.learn 不是 true 的工作：不複製，回 ok=False 與原因。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator, Optional

from . import paths

STAGES_COPIED = ("s1/", "s2/", "s3/", "s4/")
PINS_FILE = "rerun_pins.json"
STYLED = "artifacts/s5/styled_doc.json"
TRACE = "decisions/styled.jsonl"


@dataclass(frozen=True)
class RerunResult:
    ok: bool
    dir: Optional[Path]
    reason: Optional[str]  # "tombstone"、"no_consent"、"missing"、"timeout"、"error"
    styled_sha256: Optional[str]  # ⑤產物檔的 SHA-256
    trace: Optional[Path]  # 複本裡的 decisions/styled.jsonl


def _fail(reason: str, d: Optional[Path] = None) -> RerunResult:
    return RerunResult(False, d, reason, None, None)


def _blob_refs(obj: Any) -> Iterator[str]:
    """產物 JSON 裡所有的二進位檔參照（BlobRef：有 sha256 與 ext 的物件）→ blobs/ 底下的檔名。"""
    if isinstance(obj, dict):
        sha, ext = obj.get("sha256"), obj.get("ext")
        if isinstance(sha, str) and isinstance(ext, str) and len(sha) == 64 and "/" not in ext and "\\" not in ext:
            yield f"{sha}.{ext}"
        for v in obj.values():
            yield from _blob_refs(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _blob_refs(v)


def _original_ai(job_dir: Path) -> str:
    """原工作的⑤追蹤表頭有沒有用 Claude：有 → "replay"，沒有或讀不到 → "off"。"""
    try:
        with open(job_dir / TRACE, "r", encoding="utf-8") as f:
            head = json.loads(f.readline() or "{}")
    except (OSError, ValueError):
        return "off"
    return "replay" if isinstance(head, dict) and head.get("ai") is True else "off"


def _copy_dir_name(job_id: str, pins: dict) -> str:
    text = job_id + json.dumps(pins, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def _make_copy(job_dir: Path, dest: Path, state: dict, outputs: Optional[list[str]]) -> None:
    """只讀原工作資料夾，寫到 dest（見檔頭：複製什麼、不複製什麼）。"""
    if dest.exists():
        shutil.rmtree(dest)
    (dest / "artifacts").mkdir(parents=True)
    (dest / "blobs").mkdir()
    source = state.get("source")
    if not source or ".." in Path(source).parts or Path(source).is_absolute():
        raise ValueError("job.json 的 source 不對")
    (dest / source).parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(job_dir / source, dest / source)
    try:
        manifest = json.loads((job_dir / "manifest.json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        manifest = {}
    kept: dict[str, Any] = {}
    blobs: set[str] = set()
    for name, entry in manifest.items():
        if not isinstance(name, str) or not name.startswith(STAGES_COPIED) or ".." in name:
            continue
        src = job_dir / "artifacts" / f"{name}.json"
        try:
            raw = src.read_bytes()
        except FileNotFoundError:
            continue
        out = dest / "artifacts" / f"{name}.json"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(raw)
        kept[name] = entry
        try:
            blobs.update(_blob_refs(json.loads(raw)))
        except ValueError:
            pass
    for b in sorted(blobs):
        src = job_dir / "blobs" / b
        if src.is_file():
            shutil.copyfile(src, dest / "blobs" / b)
    (dest / "manifest.json").write_text(json.dumps(kept, indent=1), encoding="utf-8")
    copy_state = dict(state)
    copy_state.pop("error", None)
    copy_state["status"] = "ready"
    if outputs:
        intent = dict(copy_state.get("intent") or {})
        intent["outputs"] = list(outputs)
        copy_state["intent"] = intent
    (dest / "job.json").write_text(json.dumps(copy_state, ensure_ascii=False, indent=1), encoding="utf-8")


def rerun(job_dir: Path, *, out_root: Path, pins: Optional[dict] = None, ai: Optional[str] = None,
          outputs: Optional[list[str]] = None, timeout_s: Optional[float] = None, root: paths.Root = None) -> RerunResult:
    """把 job_dir 複製到 out_root 底下重跑⑤到⑦（見檔頭）。
    pins：None → 用 job.json 的 "models"；{} → 不用模型；其他 → 用給的那一組（關卡要比的挑戰者）。
    ai：None → 看原工作⑤追蹤表頭的 "ai"（true → "replay"，否則 "off"）；只接受 "off"、"replay"。
    outputs：只輸出這些格式（例如 ["pdf"]）；None → 照原工作的輸出格式。
    永不丟例外：失敗回 ok=False 與原因（"tombstone"、"no_consent"、"missing"、"timeout"、"error"）。"""
    from . import tombstones

    job_dir = Path(job_dir)
    job_id = job_dir.name
    try:
        why = tombstones.check(job_id, job_dir, root)
    except Exception:  # noqa: BLE001
        return _fail("error")
    if why is not None:
        return _fail(why)
    try:
        state = json.loads((job_dir / "job.json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        return _fail("missing")
    except (OSError, ValueError):
        return _fail("error")
    if not isinstance(state, dict):
        return _fail("error")
    use = state.get("models") if pins is None else pins
    use = use if isinstance(use, dict) else {}
    mode = ai if ai is not None else _original_ai(job_dir)
    if mode not in ("off", "replay"):
        mode = "off"  # 不認得的值：一律不用 Claude（重跑絕不花錢、不連網）
    dest = Path(out_root) / _copy_dir_name(job_id, use)
    try:
        _make_copy(job_dir, dest, state, outputs)
        pins_file = dest / PINS_FILE
        pins_file.write_text(json.dumps(use, sort_keys=True), encoding="utf-8")
    except Exception:  # noqa: BLE001 —— 原工作被刪到一半、磁碟滿了等
        shutil.rmtree(dest, ignore_errors=True)
        if not (job_dir / "job.json").exists():
            return _fail("missing")
        return _fail("error")
    # 複製完再查一次：複製的這段時間裡工作被刪除或撤回 → 複本丟掉
    if tombstones.check(job_id, job_dir, root) is not None:
        shutil.rmtree(dest, ignore_errors=True)
        return _fail(tombstones.check(job_id, job_dir, root) or "tombstone")
    env = dict(os.environ)
    env["MORTISE_PIPELINE_AI"] = mode
    if root is not None:
        env[paths.ENV] = str(Path(root))
    cmd = [sys.executable, "-m", "mortise.learn.rerun", str(dest), "--pins", str(pins_file), "--ai", mode]
    try:
        r = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=timeout_s)
    except subprocess.TimeoutExpired:
        return _fail("timeout", dest)
    except OSError:
        return _fail("error", dest)
    styled = dest / STYLED
    if r.returncode != 0 or not styled.is_file():
        return _fail("error", dest)
    digest = hashlib.sha256(styled.read_bytes()).hexdigest()
    trace = dest / TRACE
    return RerunResult(True, dest, None, digest, trace if trace.is_file() else None)


# ---------------------------------------------------------------- 子程序


def _run_copy(copy_dir: Path, pins: dict) -> int:
    """在複本裡跑流水線：①到④沿用複本裡的產物，⑤到⑦用 pins 那一組模型重算。"""
    from ..config import Config
    from ..decide.model import EMPTY_MODELS
    from ..pipeline.runner import STAGE_NAMES, Pipeline
    from . import active

    class _FrozenUpstream(Pipeline):
        def _cached(self, stage, name, cls, key, fn, page=None):
            if stage <= 4 and self.store.has(name):  # ①到④：跟原工作一樣，不重算（鍵不同也一樣，例如只輸出部分格式時①的鍵）
                self.on_event({"stage": stage, "stage_name": STAGE_NAMES[stage], "page": page, "status": "cached"})
                return self.store.load(name, cls), self.store.hash_of(name)
            return super()._cached(stage, name, cls, key, fn, page)

    cfg = Config.load()
    ms = active.models_for_job(pins, cfg=cfg) if pins else EMPTY_MODELS
    _FrozenUpstream(copy_dir, cfg=cfg.with_models(ms)).run()
    return 0


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m mortise.learn.rerun", description="在暫存複本裡用指定的模型組重跑⑤到⑦（由 rerun() 呼叫）")
    ap.add_argument("copy_dir", help="rerun() 做好的複本資料夾（絕不要指到原工作資料夾）")
    ap.add_argument("--pins", help="模型組的 JSON 檔（省略：不用模型）")
    ap.add_argument("--ai", choices=("off", "replay"), default="off")
    args = ap.parse_args(argv)
    os.environ["MORTISE_PIPELINE_AI"] = args.ai
    copy_dir = Path(args.copy_dir)
    if not (copy_dir / PINS_FILE).exists():
        print("這不是 rerun() 做的複本，不跑（免得動到原工作）。", file=sys.stderr)
        return 2
    pins: dict = {}
    if args.pins:
        try:
            pins = json.loads(Path(args.pins).read_text(encoding="utf-8")) or {}
        except (OSError, ValueError) as e:
            print(f"讀不到模型組（{type(e).__name__}）。", file=sys.stderr)
            return 2
    try:
        return _run_copy(copy_dir, pins)
    except Exception as e:  # noqa: BLE001
        print(f"重跑失敗：{type(e).__name__}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())

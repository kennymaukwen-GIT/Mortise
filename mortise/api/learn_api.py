"""學習系統的端點（上線站接手；規格 6.1、6.6）。

地基這一輪只有 GET /api/learn/status。規則（給接手的人）：
  - 除了 status，這裡每一個端點都要 Depends(owner.require_owner)（擁有者才能用；寫入類另外查 Origin／Sec-Fetch-Site）。
  - status 一律回 200；不是擁有者只回 {"owner": false}，不透露任何別的東西。
  - status 已有的鍵（owner、enabled、consent_defaults、slots、warnings）只准加新鍵，不准改意思。
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request, Response

from . import owner

router = APIRouter()


def _jobs():
    from .app import JOBS  # 延後匯入：app.py 匯入這個模組時 JOBS 已經建好

    return JOBS


@router.get("/api/learn/status")
def learn_status(request: Request, response: Response) -> dict[str, Any]:
    """學習系統的狀態。用 Vite 開發伺服器時 index.html 不經過這裡的伺服器，所以擁有者 cookie 也在這裡發：
    這台電腦自己、Host 合格、沒有轉送標頭的請求，還沒有 cookie 就發一個並當作擁有者回答（回答裡沒有任何文件資料）。
    其他（區網的手機、帶轉送標頭的）：{"owner": false}。"""
    response.headers["Cache-Control"] = "no-store"
    try:
        is_owner = owner.set_owner_cookie(response, request)
    except Exception:  # noqa: BLE001 —— 權杖讀寫不了：當作不是擁有者
        is_owner = False
    if not is_owner:
        return {"owner": False}
    from ..learn import boot

    jobs = _jobs()
    s = jobs._learn_settings()
    return {
        "owner": True,
        "enabled": bool(s.learn.enabled),
        "consent_defaults": jobs.consent_defaults("owner"),
        "slots": [],
        "warnings": boot.warnings(),
    }

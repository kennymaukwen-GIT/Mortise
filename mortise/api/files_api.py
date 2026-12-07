"""「我的檔案」的端點（收集站接手；規格 3.5、6.1）。

地基這一輪只放一個空的 router，app.py 先掛上，收集站之後只要在這裡加路由。
規則（給接手的人）：這裡的每一個端點都要 Depends(owner.require_owner)——檔案清單會列出所有工作，
區網上的其他人、帶轉送標頭的請求一律 403（規格 6.6）。
"""

from __future__ import annotations

from fastapi import APIRouter

router = APIRouter()

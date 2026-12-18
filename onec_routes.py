"""HTTP-маршрути для зв'язку з 1С (BAS). Підключаються в app.py: app.include_router(onec_router)."""
import asyncio

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

import onec

router = APIRouter(prefix="/api/1c")


def _off():
    return JSONResponse(status_code=400, content={"ok": False, "message": "Зв'язок з 1С не налаштовано (ONEC_ODATA_URL у .env)"})


@router.get("/status")
async def onec_status():
    return onec.status()


@router.post("/sync")
async def onec_sync():
    if not onec.configured():
        return _off()
    return await asyncio.to_thread(onec.sync)


@router.post("/match")
async def onec_match(request: Request):
    if not onec.configured():
        return {"configured": False, "results": []}
    try:
        body = await request.json()
    except Exception:
        return JSONResponse(status_code=400, content={"ok": False, "message": "Невірний JSON"})
    items = [p for p in (body.get("items") or [])[:500] if isinstance(p, dict)]
    return {"configured": True, "results": await asyncio.to_thread(onec.match_items, items)}


@router.get("/items")
async def onec_items(q: str = ""):
    if not onec.configured():
        return {"results": []}
    return {"results": await asyncio.to_thread(onec.search_items, q)}


@router.post("/link")
async def onec_link(request: Request):
    if not onec.configured():
        return _off()
    try:
        body = await request.json()
    except Exception:
        return JSONResponse(status_code=400, content={"ok": False, "message": "Невірний JSON"})
    res = await asyncio.to_thread(onec.link_item, body.get("site", ""), body.get("sku", ""), body.get("ref_key", ""))
    return res if res.get("ok") else JSONResponse(status_code=400, content=res)


@router.get("/partners")
async def onec_partners(q: str = ""):
    if not onec.configured():
        return {"results": []}
    return {"results": await asyncio.to_thread(onec.search_partners, q)}

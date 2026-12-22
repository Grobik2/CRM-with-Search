"""HTTP-маршрути для зв'язку з 1С (BAS). Підключаються в app.py: app.include_router(onec_router)."""
import asyncio

from fastapi import APIRouter, Request, UploadFile, File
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
    if not onec.enabled():
        return {"configured": False, "results": []}
    try:
        body = await request.json()
    except Exception:
        return JSONResponse(status_code=400, content={"ok": False, "message": "Невірний JSON"})
    items = [p for p in (body.get("items") or [])[:500] if isinstance(p, dict)]
    return {"configured": True, "results": await asyncio.to_thread(onec.match_items, items)}


@router.get("/items")
async def onec_items(q: str = ""):
    if not onec.enabled():
        return {"results": []}
    return {"results": await asyncio.to_thread(onec.search_items, q)}


@router.post("/link")
async def onec_link(request: Request):
    if not onec.enabled():
        return _off()
    try:
        body = await request.json()
    except Exception:
        return JSONResponse(status_code=400, content={"ok": False, "message": "Невірний JSON"})
    res = await asyncio.to_thread(onec.link_item, body.get("site", ""), body.get("sku", ""), body.get("ref_key", ""))
    return res if res.get("ok") else JSONResponse(status_code=400, content=res)


@router.get("/partners")
async def onec_partners(q: str = ""):
    if not onec.enabled():
        return {"results": []}
    return {"results": await asyncio.to_thread(onec.search_partners, q)}


@router.get("/partner")
async def onec_partner(ref: str = ""):
    """Повна картка контрагента з 1С (усі поля з вивантаження / OData)."""
    p = await asyncio.to_thread(onec.get_partner, ref)
    if not p:
        return JSONResponse(status_code=404, content={"ok": False, "message": "Контрагента не знайдено"})
    return {"ok": True, **p}


@router.post("/import/{kind}")
async def onec_import(kind: str, file: UploadFile = File(...)):
    """Завантаження довідника, вивантаженого з BAS у .xlsx (для файлової бази без OData)."""
    data = await file.read()
    if len(data) > 50 * 1024 * 1024:
        return JSONResponse(status_code=400, content={"ok": False, "message": "Файл завеликий (понад 50 МБ)"})
    res = await asyncio.to_thread(onec.import_excel, data, kind)
    return res if res.get("ok") else JSONResponse(status_code=400, content=res)

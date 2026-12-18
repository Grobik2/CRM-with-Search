"""Маршрути шаблонів КП під замовників (перегляд — усім, зміни — адміністратору CRM)."""
import asyncio
import os

from fastapi import APIRouter, Request, UploadFile, File
from fastapi.responses import JSONResponse

import kp_templates as kt
from crm.auth import user_from_request
from crm.config import settings as crm_settings

router = APIRouter()


def admin_of(request: Request) -> dict | None:
    """Адміністратор CRM. Якщо сайт відкритий без входу (CRM_PROTECT_SITE=0) — дозволено всім."""
    u = user_from_request(request)
    if u:
        return u if u.get("role") == "admin" else None
    return None if crm_settings.PROTECT_SITE else {"login": "local", "name": "local", "role": "admin"}


def _deny():
    return JSONResponse(status_code=403, content={"ok": False, "message": "Шаблони змінює лише адміністратор"})


@router.get("/api/kp-templates")
async def tpl_list(request: Request):
    return {"results": await asyncio.to_thread(kt.list_templates), "can_edit": bool(admin_of(request))}


@router.get("/api/kp-templates/{tid}")
async def tpl_get(tid: int):
    t = await asyncio.to_thread(kt.get_template, tid)
    if not t:
        return JSONResponse(status_code=404, content={"ok": False, "message": "Шаблон не знайдено"})
    return t


@router.post("/api/kp-templates")
async def tpl_save(request: Request):
    u = admin_of(request)
    if not u:
        return _deny()
    try:
        body = await request.json()
    except Exception:
        return JSONResponse(status_code=400, content={"ok": False, "message": "Невірний JSON"})
    res = await asyncio.to_thread(kt.save_template, body, u.get("name") or u.get("login") or "")
    return res if res.get("ok") else JSONResponse(status_code=400, content=res)


@router.delete("/api/kp-templates/{tid}")
async def tpl_delete(tid: int, request: Request):
    if not admin_of(request):
        return _deny()
    return await asyncio.to_thread(kt.delete_template, tid)


@router.post("/api/kp-templates/{tid}/logo")
async def tpl_logo(tid: int, request: Request, file: UploadFile = File(...)):
    if not admin_of(request):
        return _deny()
    t = kt.get_template(tid)
    if not t:
        return JSONResponse(status_code=404, content={"ok": False, "message": "Спершу збережіть шаблон"})
    ext = os.path.splitext(file.filename or "")[1].lower()
    if ext not in (".png", ".jpg", ".jpeg"):
        return JSONResponse(status_code=400, content={"ok": False, "message": "Логотип — PNG або JPG"})
    data = await file.read()
    if len(data) > 3 * 1024 * 1024:
        return JSONResponse(status_code=400, content={"ok": False, "message": "Логотип до 3 МБ"})
    os.makedirs(kt.LOGO_DIR, exist_ok=True)
    name = f"tpl_{tid}{ext}"
    for old in os.listdir(kt.LOGO_DIR):
        if old.startswith(f"tpl_{tid}."):
            os.remove(os.path.join(kt.LOGO_DIR, old))
    with open(os.path.join(kt.LOGO_DIR, name), "wb") as f:
        f.write(data)
    t["logo"] = name
    kt.save_template(t, t.get("updated_by") or "")
    return {"ok": True, "logo": name}

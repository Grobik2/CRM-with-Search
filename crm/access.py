from fastapi import HTTPException


def manager(u):
    if u["role"] not in ("admin", "member"):
        raise HTTPException(403, "Потрібні права менеджера")


def allowed(u, row, p):
    return (
        u["role"] == "admin"
        or u["id"] in (row["owner"], p.get("lead"))
        or u["id"] in p["team"]
    )

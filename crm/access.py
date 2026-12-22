from fastapi import HTTPException

PERMISSIONS = {
    "admin": frozenset({"administer", "manage_projects", "view_projects"}),
    "member": frozenset({"manage_projects", "view_projects"}),
    "installer": frozenset({"view_projects"}),
}


def can(u, permission):
    return permission in PERMISSIONS.get(u.get("role"), ())


def require_action(u, key):
    # Older profiles predate action-level restrictions. Base role checks still apply.
    if not u.get("rights", {}).get(key, True):
        raise HTTPException(403, "Цю дію обмежено у профілі доступу")


def manager(u):
    if not can(u, "manage_projects"):
        raise HTTPException(403, "Потрібні права менеджера")


def allowed(u, row, p):
    return can(u, "view_projects") and (
        can(u, "administer")
        or u["id"] in (row["owner"], p.get("lead"))
        or u["id"] in p["team"]
    )


def can_delete_task(u, task):
    if u.get("license", {}).get("readonly") or not u.get("rights", {}).get("task_delete", True):
        return False
    return can(u, "administer") or task["author_id"] == task["assignee_id"] == u["id"]

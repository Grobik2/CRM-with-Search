"""Check the new administrator and optionally activate a license inside the app container."""
import json
import os
import sys

import httpx


def verify(client, login, password, company, code):
    client.post("/crm/api/login", json={"login": login, "password": password}).raise_for_status()
    try:
        endpoint = "/crm/api/manage/license"
        info = client.get(endpoint).raise_for_status().json()
        if info["company"] != company:
            raise RuntimeError("Unexpected company")
        warning = ""
        if code:
            response = client.put(endpoint, json={"code": code})
            if response.status_code in (409, 422):
                warning = "Код не активовано. Перевірте його в розділі «Компанія та доступ → Ліцензія»."
            else:
                info = response.raise_for_status().json()
        return dict(plan=info["plan"], until=info["until"], warning=warning)
    finally:
        client.post("/crm/api/logout").raise_for_status()


if __name__ == "__main__":
    with httpx.Client(base_url="http://127.0.0.1:8000", trust_env=False, timeout=20) as client:
        result = verify(client, os.environ["CRM_ADMIN_LOGIN"], os.environ["CRM_ADMIN_PASSWORD"],
                        os.environ["CRM_COMPANY_ID"], sys.stdin.read().strip())
        print(json.dumps(result))

"""Optional independent loopback watchdog. Run in a separate process on the CRM host."""
import argparse
import asyncio
import os
from pathlib import Path

from dotenv import dotenv_values
import httpx


async def probe(client, port):
    try:
        response = await client.get(f"http://127.0.0.1:{port}/crm/api/company")
        data = response.json() if response.status_code == 200 else None
        return isinstance(data, dict) and bool(data.get("name"))
    except (httpx.HTTPError, ValueError):
        return False


async def watch(port):
    from crm.monitor_alerts import Alerts

    alerts = Alerts()
    if alerts.state != "ready":
        raise SystemExit("Перевірте CRM_MONITOR_BOT_TOKEN та CRM_MONITOR_CHAT_ID.")
    print(f"Контроль CRM на порту {port} щохвилини. Для зупинки натисніть Ctrl+C.", flush=True)
    previous = None
    async with httpx.AsyncClient(timeout=8, trust_env=False) as client:
        while True:
            ok = await probe(client, port)
            await alerts.tick(set() if ok else {"offline"})
            if previous != (ok, alerts.state):
                print("CRM відповідає" if ok else "CRM недоступна", "· Telegram", alerts.state, flush=True)
            previous = ok, alerts.state
            await asyncio.sleep(60)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env-file", type=Path, required=True)
    parser.add_argument("--port", type=int)
    args = parser.parse_args()
    if not args.env_file.is_file():
        parser.error("Не знайдено файл налаштувань.")
    values = dotenv_values(args.env_file, encoding="utf-8-sig", interpolate=False)
    for key in ("CRM_MONITOR_BOT_TOKEN", "CRM_MONITOR_CHAT_ID", "CRM_COMPANY_ID"):
        os.environ[key] = values.get(key) or ("cvit" if key == "CRM_COMPANY_ID" else "")
    try:
        port = args.port if args.port is not None else int(values.get("CRM_PORT") or "8000")
    except ValueError:
        parser.error("Перевірте порт.")
    if not 1 <= port <= 65535:
        parser.error("Перевірте порт.")
    try:
        asyncio.run(watch(port))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()

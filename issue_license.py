"""Offline issuer. Keep the signing key outside all CRM deployments."""
import argparse
from datetime import date
import os
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from crm.licensing import MODULES, Plan, today


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--key", type=Path, required=True)
    parser.add_argument("--init", action="store_true")
    parser.add_argument("--company")
    parser.add_argument("--plan")
    parser.add_argument("--seats", type=int)
    parser.add_argument("--until", type=date.fromisoformat)
    parser.add_argument("--modules", nargs="*", choices=MODULES, default=list(MODULES))
    args = parser.parse_args()
    if args.key.resolve().is_relative_to(Path(__file__).resolve().parent):
        parser.error("Store the signing key outside the CRM directory")
    if args.init:
        if args.key.exists():
            parser.error("Key already exists. Choose a new path or use the existing key to issue licenses.")
        key = Ed25519PrivateKey.generate()
        with os.fdopen(os.open(args.key, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as f:
            f.write(key.private_bytes_raw())
        print("CRM_LICENSE_PUBLIC_KEY=" + key.public_key().public_bytes_raw().hex())
        return
    if not args.until or args.until < today() or not all((args.company, args.plan, args.seats)):
        parser.error("Specify --company --plan --seats and --until YYYY-MM-DD")
    plan = Plan(company=args.company, plan=args.plan.strip(), seats=args.seats,
                until=args.until, modules=list(dict.fromkeys(args.modules)))
    key = Ed25519PrivateKey.from_private_bytes(args.key.read_bytes())
    raw = plan.model_dump_json().encode()
    print(raw.hex() + "." + key.sign(raw).hex())


if __name__ == "__main__":
    main()

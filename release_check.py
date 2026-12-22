"""Run acceptance tests on an isolated Git snapshot, never on a live installation."""
import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import zipfile

ROOT = Path(__file__).resolve().parent
REQUIRED = {"test_release", "test_backup_primary", "test_backup_crm", "test_update_crm", "test_ui_flow",
            "test_frontend_views", "test_commercial", "test_performance", "test_projects", "test_release_check"}


def summary(result, modules):
    missing = sorted(REQUIRED - modules)
    passed = bool(result.testsRun and result.wasSuccessful() and not result.skipped and not missing)
    return dict(automated="passed" if passed else "blocked", tests=result.testsRun,
                skipped=len(result.skipped), failures=len(result.failures),
                errors=len(result.errors), missing=missing, manual_acceptance="pending")


PILOT_CHECKS = ("restart", "restore", "rollback", "roles", "suppliers", "load", "finance")


def readiness(report, record=None):
    """Check the operator's sign-off separately from automated test results."""
    checks = {}
    if isinstance(record, dict) and record.get("commit") == report["commit"]:
        checks = record
    missing = [name for name in PILOT_CHECKS if checks.get(name) is not True]
    for field in ("installation", "approved_by", "rollback_owner"):
        if not isinstance(checks.get(field), str) or not checks[field].strip():
            missing.append(field)
    if checks.get("decision") != "approve":
        missing.append("decision")
    accepted = not missing
    return dict(report, manual_acceptance="recorded" if accepted else "pending",
                pending_checks=missing, release_ready=accepted and report["automated"] == "passed")


def run_suite():
    # Called only by the subprocess in the exported directory.
    from crm.version import VERSION
    suite = unittest.defaultTestLoader.discover(".")
    modules = set()

    class Result(unittest.TextTestResult):
        def startTest(self, test):
            modules.add(type(test).__module__)
            super().startTest(test)

    result = unittest.TextTestRunner(resultclass=Result, verbosity=2).run(suite)
    data = summary(result, modules)
    data.update(version=VERSION, python=sys.version.split()[0])
    (ROOT / "result.json").write_text(json.dumps(data), encoding="utf8")


def check(expected):
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    if revision != expected:
        raise SystemExit("HEAD differs from the requested commit. No tests started.")
    browser = Path(os.environ.get("CRM_CHROMIUM_PATH", ""))
    if not browser.is_file():
        raise SystemExit("Set CRM_CHROMIUM_PATH to the Chromium executable.")
    with tempfile.TemporaryDirectory() as folder:
        tmp = Path(folder)
        archive = tmp / "source.zip"
        subprocess.run(["git", "archive", "--format=zip", "-o", str(archive), revision],
                       cwd=ROOT, check=True)
        source = tmp / "source"
        with zipfile.ZipFile(archive) as files:
            files.extractall(source)
        env = {k: v for k, v in os.environ.items() if k.upper() in {
            "PATH", "HOME", "LANG", "SYSTEMROOT", "TEMP", "TMP", "USERPROFILE", "LOCALAPPDATA"}}
        env.update(CRM_CHROMIUM_PATH=str(browser.resolve()), PYTHON_DOTENV_DISABLED="1",
                   PYTHONUTF8="1", PYTHONUNBUFFERED="1")
        subprocess.run([sys.executable, "-c", "import release_check; release_check.run_suite()"],
                       env=env, cwd=source, check=True, stdout=sys.stderr)
        report = json.loads((source / "result.json").read_text(encoding="utf8"))
        report.update(commit=revision, finished_utc=datetime.now(timezone.utc).isoformat())
        return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--commit", required=True, help="full expected Git HEAD SHA")
    parser.add_argument("--acceptance", type=Path, help="Operator sign-off JSON for this exact commit")
    args = parser.parse_args()
    record = None
    if args.acceptance:
        record = json.loads(args.acceptance.read_text(encoding="utf-8-sig"))
    report = readiness(check(args.commit), record)
    print(json.dumps(report, indent=2))
    if report["automated"] != "passed":
        sys.exit(1)
    if args.acceptance and not report["release_ready"]:
        sys.exit(2)

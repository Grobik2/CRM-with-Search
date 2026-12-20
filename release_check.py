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
REQUIRED = {"test_release", "test_backup_crm", "test_update_crm", "test_ui_flow",
            "test_frontend_views", "test_commercial", "test_performance"}


def summary(result, modules):
    missing = sorted(REQUIRED - modules)
    passed = bool(result.testsRun and result.wasSuccessful() and not result.skipped and not missing)
    return dict(automated="passed" if passed else "blocked", tests=result.testsRun,
                skipped=len(result.skipped), failures=len(result.failures),
                errors=len(result.errors), missing=missing, manual_acceptance="pending")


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
    report = check(parser.parse_args().commit)
    print(json.dumps(report, indent=2))
    sys.exit(0 if report["automated"] == "passed" else 1)

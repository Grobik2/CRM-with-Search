import unittest
from unittest.mock import patch

import release_check as gate


class AcceptanceTests(unittest.TestCase):
    def test_report_requires_complete_suite_and_manual_signoff(self):
        result = unittest.TestResult()
        self.assertEqual(gate.summary(result, gate.REQUIRED)["automated"], "blocked")
        result.testsRun = 12
        ok = gate.summary(result, gate.REQUIRED)
        self.assertEqual(ok["automated"], "passed")
        self.assertEqual(ok["manual_acceptance"], "pending")
        self.assertEqual(gate.summary(result, gate.REQUIRED - {"test_ui_flow"})["automated"], "blocked")
        result.addSkip(self, "no browser")
        self.assertEqual(gate.summary(result, gate.REQUIRED)["automated"], "blocked")
        result.skipped.clear()
        result.failures.append((self, "failed"))
        self.assertEqual(gate.summary(result, gate.REQUIRED)["automated"], "blocked")

    def test_acceptance_must_match_commit_and_all_checks(self):
        report = dict(commit="a"*40, automated="passed")
        record = dict.fromkeys(gate.PILOT_CHECKS, True)
        record.update(commit=report["commit"], approved_by="A", rollback_owner="B",
                      installation="demo", decision="approve")
        self.assertFalse(gate.readiness(report)["release_ready"])
        self.assertTrue(gate.readiness(report, record)["release_ready"])
        self.assertFalse(gate.readiness(dict(report, automated="blocked"), record)["release_ready"])
        for change in (dict(restore=False), dict(commit="b"*40), dict(finance="yes"),
                       dict(rollback_owner=" "), dict(decision="hold")):
            self.assertFalse(gate.readiness(report, dict(record, **change))["release_ready"])

    def test_wrong_commit_stops_before_export(self):
        with patch.object(gate.subprocess, "check_output", return_value="a" * 40), \
                patch.object(gate.subprocess, "run") as run:
            with self.assertRaisesRegex(SystemExit, "HEAD differs"):
                gate.check("b" * 40)
            run.assert_not_called()

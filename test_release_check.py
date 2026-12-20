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

    def test_wrong_commit_stops_before_export(self):
        with patch.object(gate.subprocess, "check_output", return_value="a" * 40), \
                patch.object(gate.subprocess, "run") as run:
            with self.assertRaisesRegex(SystemExit, "HEAD differs"):
                gate.check("b" * 40)
            run.assert_not_called()

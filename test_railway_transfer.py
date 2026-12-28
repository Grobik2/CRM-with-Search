import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

import railway_transfer as transfer


class TransferTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        (self.root / transfer.MARKER).write_text(json.dumps({"port": 0}))
        self.run = Mock(return_value='[{"name":"cvit.lock"}]')
        self.file = self.root / "primary-test.cvit"
        self.file.write_bytes(b"example")
        for target in (patch.object(transfer, "ROOT", self.root),
                       patch.object(transfer.backup_primary, "backup", return_value=self.file),
                       patch("builtins.input", return_value="SEND")):
            target.start()
            self.addCleanup(target.stop)

    def test_no_password_in_args_and_no_live_switch(self):
        transfer.send(self.run, self.root, "vol", "proj")
        calls = self.run.call_args_list
        secret = calls[-3].kwargs["secret"].decode()
        self.assertGreater(len(secret), 32)
        self.assertNotIn(secret, str([item.args for item in calls]))
        self.assertIn("--skip-deploys", calls[-3].args)
        self.assertIn("--stdin", calls[-3].args)
        self.assertEqual(calls[-2].args, ("volume", "files", "--volume", "vol", "upload",
                                          self.file.name, "/transfer.cvit"))
        self.assertEqual(calls[-1].args, ("variable", "set", "CVIT_MODE=import"))

    def test_stop_before_existing_installation_or_transfer(self):
        for items in ([], ["cvit.lock", "live"], ["/cvit.lock", "/transfer.cvit"]):
            self.run.reset_mock()
            self.run.return_value = json.dumps(items)
            with self.assertRaises(SystemExit):
                transfer.send(self.run, self.root, "vol", "proj")
            self.assertEqual(self.run.call_count, 2)

    def test_no_import_on_upload_failure(self):
        self.run.side_effect = [None, '["cvit.lock"]', '["cvit.lock"]', None, SystemExit()]
        with self.assertRaises(SystemExit):
            transfer.send(self.run, self.root, "vol", "proj")
        self.assertIn("upload", self.run.call_args.args)

    def test_no_writes_after_decline(self):
        with patch("builtins.input", return_value="NO"), self.assertRaises(SystemExit):
            transfer.send(self.run, self.root, "vol", "proj")
        self.assertEqual(self.run.call_count, 2)

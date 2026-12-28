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
        self.target = dict(id="vol", serviceName="cvit-crm", mountPath="/vault")
        self.settings = dict(CVIT_MODE="prepare", RAILWAY_PROJECT_ID="proj", RAILWAY_VOLUME_ID="vol")
        self.run = Mock(side_effect=self.railway)
        self.file = self.root / "primary-test.cvit"
        self.file.write_bytes(b"example")
        for target in (patch.object(transfer, "ROOT", self.root),
                       patch.object(transfer.backup_primary, "backup", return_value=self.file),
                       patch("builtins.input", return_value="SEND")):
            target.start()
            self.addCleanup(target.stop)

    def railway(self, *args, **kwargs):
        if args[:2] == ("volume", "list"):
            return json.dumps(dict(environment="production", volumes=[self.target]))
        if args[:2] == ("variable", "list"):
            return json.dumps(self.settings)
        if args[:2] == ("volume", "files"):
            self.assertFalse(kwargs)

    def test_no_password_in_args_and_no_live_switch(self):
        transfer.send(self.run, self.root, "vol", "proj")
        calls = self.run.call_args_list
        secret = calls[-2].kwargs["secret"].decode()
        self.assertGreater(len(secret), 32)
        self.assertNotIn(secret, str([item.args for item in calls]))
        self.assertIn("--skip-deploys", calls[-2].args)
        self.assertIn("--stdin", calls[-2].args)
        self.assertEqual(calls[-3].args, ("volume", "files", "--volume", "vol", "upload",
                                          self.file.name, "/transfer.cvit"))
        self.assertEqual(calls[-1].args, ("variable", "set", "CVIT_MODE=import"))

    def test_wrong_service_or_mount_prevents_ssh(self):
        for key, value in (("id", "other"), ("serviceName", "wrong"), ("mountPath", "/other"),
                           ("isPendingDeletion", True)):
            self.run.reset_mock()
            with patch.dict(self.target, {key: value}), self.assertRaises(SystemExit):
                transfer.send(self.run, self.root, "vol", "proj")
            self.assertEqual(self.run.call_count, 2)

    def test_stop_before_existing_installation_or_transfer(self):
        for change in ({"CVIT_MODE": "live"}, {"CVIT_MODE": "import"},
                       {"CVIT_TRANSFER_PASSWORD": None}, {"RAILWAY_PROJECT_ID": "other"},
                       {"RAILWAY_VOLUME_ID": "wrong"}):
            self.run.reset_mock()
            with patch.dict(self.settings, change), self.assertRaises(SystemExit):
                transfer.send(self.run, self.root, "vol", "proj")
            self.assertEqual(self.run.call_count, 3)

    def test_recheck_after_snapshot(self):
        def mode_changed(*args):
            self.settings["CVIT_MODE"] = "live"
            return self.file
        transfer.backup_primary.backup.side_effect = mode_changed
        with self.assertRaises(SystemExit):
            transfer.send(self.run, self.root, "vol", "proj")
        self.assertEqual(self.run.call_count, 6)

    def test_no_import_on_upload_failure(self):
        def fail_upload(*args, **kwargs):
            if "upload" in args:
                raise SystemExit("failed")
            return self.railway(*args, **kwargs)
        self.run.side_effect = fail_upload
        with self.assertRaises(SystemExit):
            transfer.send(self.run, self.root, "vol", "proj")
        self.assertIn("upload", self.run.call_args.args)
        self.assertFalse(any("set" in call.args for call in self.run.call_args_list))

    def test_no_writes_after_decline(self):
        with patch("builtins.input", return_value="NO"), self.assertRaises(SystemExit):
            transfer.send(self.run, self.root, "vol", "proj")
        self.assertEqual(self.run.call_count, 4)
        self.assertEqual(self.run.call_args.args, ("volume", "files", "--volume", "vol", "list", "/"))

    def test_ssh_new_and_existing_pair(self):
        private = self.root / ".ssh/id_ed25519_cvit_railway"
        public = private.with_suffix(".pub")

        def create(args, check):
            self.assertTrue(check)
            self.assertEqual(args[-1], str(private))
            self.assertNotIn("-N", args)
            private.write_text("fixture")
            public.write_text("fixture-pub")

        with patch("shutil.which", return_value="ssh-keygen"), \
                patch("subprocess.run", side_effect=create) as generate:
            transfer.setup_ssh(self.run, self.root)
            transfer.setup_ssh(self.run, self.root)
        generate.assert_called_once()
        self.assertEqual(self.run.call_count, 2)
        self.run.assert_called_with("ssh", "keys", "add", "--key", str(public), "--name", "CVIT-Railway")

    def test_incomplete_keys_are_never_replaced(self):
        directory = self.root / ".ssh"
        directory.mkdir()
        for suffix in ("", ".pub"):
            f = directory / ("id_ed25519_cvit_railway" + suffix)
            f.write_bytes(b"keep")
            with patch("subprocess.run") as generate, self.assertRaises(SystemExit):
                transfer.setup_ssh(self.run, self.root)
            generate.assert_not_called()
            self.assertEqual(f.read_bytes(), b"keep")
            f.unlink()
        self.run.assert_not_called()

    def test_prompts_visible_but_secret_output_suppressed(self):
        with patch.dict(transfer.os.environ, {}, clear=True), \
                patch("shutil.which", return_value="railway.cmd"), \
                patch("subprocess.run", return_value=Mock(returncode=0, stdout=b"[]")) as invoke:
            cli = transfer.client(self.root)
            for action in ("list", "upload"):
                cli("volume", "files", "--volume", "vol", action, "/")
                for stream in ("input", "stdout", "stderr"):
                    self.assertIsNone(invoke.call_args.kwargs[stream])
            with self.assertRaises(ValueError):
                cli("volume", "files", "--volume", "vol", "list", "/", "--json", capture=True)
            cli("variable", "set", "CVIT_TRANSFER_PASSWORD", "--stdin", secret=b"fixture")
            self.assertEqual(invoke.call_args.kwargs["stderr"], transfer.subprocess.PIPE)
            self.assertEqual(invoke.call_args.kwargs["stdout"], transfer.subprocess.PIPE)

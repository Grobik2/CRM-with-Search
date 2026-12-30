"""Simulated Docker engine, real update transaction and on-disk journal."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from update_crm import Update, MOUNTS


class UpdateTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        env = Path(tmp.name) / ".env.cvit-demo-local"
        env.write_text("CRM_COMPANY_ID=demo\nPOSTGRES_PASSWORD=example\n")
        self.job = Update(env)
        self.enterContext(patch.object(self.job, "probe"))
        self.name = self.job.name
        self.active = self.name
        self.image = "original"
        self.tags = {"postgres:16-bookworm": "postgres", self.job.default: self.image}
        self.volumes = {self.name + "_" + v for group in MOUNTS.values() for v in group}
        self.calls = []
        self.fault = None
        self.enterContext(patch.object(self.job, "docker", self.docker))

    def docker(self, *args, capture=False):
        self.calls.append(args)
        if args[0] == "compose":
            args = args[len(self.job.compose):]
        cmd = args[0]
        if cmd == "config":
            prefix = self.job.config()[1]
            return json.dumps(dict(name=self.name,
                services=dict(app=dict(environment={"CVIT_INSTANCE": self.name, "CRM_COMPANY_NAME":"Demo"},
                                       ports=[dict(host_ip="127.0.0.1",target=8000,published="8010")]),
                              db=dict(environment={}, image="postgres:16-bookworm")),
                volumes={r: dict(name=prefix+"_"+r) for m in MOUNTS.values() for r in m}))
        if cmd == "ps":
            return "" if "--filter" in args else ("a" if args[-1] == "app" else "b") * 64
        if cmd == "inspect":
            if args[1] == "--format":
                return "exited:1" if self.fault == "db" else "exited:0"
            service = "app" if args[1][0] == "a" else "db"
            labels = {"com.docker.compose.project": self.name, "com.docker.compose.service": service}
            return json.dumps([dict(State=dict(Running=True), Config=dict(
                Env=["CVIT_INSTANCE="+self.name,"CRM_COMPANY_NAME=Demo"], Labels=labels),
                NetworkSettings={"Ports":{"8000/tcp":[{"HostIp":"127.0.0.1","HostPort":"8010"}]}},
                Mounts=[dict(Name=self.active+"_"+r, Destination=d) for r,d in MOUNTS[service].items()],
                Image=self.image if service == "app" else "postgres")])
        if cmd == "image":
            return self.tags[args[-1]]
        if cmd == "build":
            self.tags[args[2]] = "new"
        elif cmd == "tag":
            self.tags[args[-1]] = args[1]
        elif cmd == "volume" and args[1] == "ls":
            return "\n".join(self.volumes)
        elif cmd == "volume":
            self.volumes.add(args[-1])
        elif cmd == "up":
            self.active = self.job.config()[1]
            self.image = self.tags[self.job.default]
        elif cmd == "run":
            self.assertIn("src="+self.name+"_", args[7])
            self.assertIn("readonly", args[7])
            if self.fault == "copy":
                raise OSError("disk full")
        elif cmd == "exec" and self.image == "new" and self.fault in ("check", "interrupt"):
            if self.fault == "interrupt":
                raise SystemExit
            raise RuntimeError("failed check")
        elif cmd not in ("exec", "stop"):
            raise AssertionError(args)

    def test_switch_and_rollback(self):
        self.job.switch()
        target = self.active
        self.assertNotEqual(target, self.name)
        self.assertEqual(self.image, "new")
        self.assertEqual(len(self.volumes), 10)
        self.assertEqual(sum(a[0] == "run" for a in self.calls), 5)
        self.assertNotIn("example", self.job.previous.read_text())
        self.job.switch(rollback=True)
        self.assertEqual((self.active, self.image), (self.name, "original"))
        self.assertEqual(len(self.volumes), 10)
        self.job.switch(rollback=True)
        self.assertEqual((self.active, self.image), (target, "new"))

    def test_mismatched_mount(self):
        self.active = "wrong"
        with self.assertRaises(RuntimeError):
            self.job.switch()
        self.assertFalse(any("stop" in a for a in self.calls))

    def test_failures(self):
        for failure in ("db", "copy", "check"):
            with self.subTest(failure=failure):
                self.fault = failure
                with self.assertRaises((RuntimeError, OSError)):
                    self.job.switch()
                self.assertFalse(self.job.pending.exists())
                self.assertEqual((self.active, self.image), (self.name, "original"))

    def test_interruption(self):
        self.fault = "interrupt"
        with self.assertRaises(SystemExit):
            self.job.switch()
        with self.assertRaises(RuntimeError):
            self.job.switch()
        self.job.switch(recovery=True)
        self.assertFalse(self.job.pending.exists())
        self.assertEqual((self.active, self.image), (self.name, "original"))

    def test_refuse_changed_config_or_missing_volume(self):
        self.job.switch()
        current = self.job.env.read_bytes()
        self.job.env.write_bytes(current + b"CRM_PORT=9000\n")
        with self.assertRaises(RuntimeError):
            self.job.switch(rollback=True)
        self.job.env.write_bytes(current)
        self.volumes.remove(self.name + "_postgres")
        with self.assertRaises(RuntimeError):
            self.job.switch(rollback=True)
        self.assertEqual(self.image, "new")

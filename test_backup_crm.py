"""Real archive encryption, disk I/O and tar. Docker is replaced by temporary folders."""
import io
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import backup_crm as b


class FullBackupTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.name = "cvit-demo-local"
        self.prefix = self.name + "-r" + "1"*16
        self.password = "test-password-42"
        self.source = self.root / "source"
        self.target = self.root / "target"
        self.source.mkdir()
        self.target.mkdir()
        env = self.source / (".env." + self.name)
        env.write_text("CRM_COMPANY_ID=demo\nCRM_COMPANY_NAME='Місто'\nCRM_PORT=8010\n"
                       "CRM_ADMIN_PASSWORD='hidden-string'\nPOSTGRES_PASSWORD=postgres\n"
                       f"CVIT_VOLUME_PREFIX={self.prefix}\n", encoding="utf8")
        self.job = b.Update(env)
        self.enterContext(patch.object(b, "ROOT", self.target))
        self.preflight = self.enterContext(patch.object(b.deploy, "preflight"))
        self.ready = self.enterContext(patch.object(b.Update, "ready"))
        self.enterContext(patch.object(b.Update, "live", return_value=dict(app="app", db="db")))
        self.enterContext(patch.object(b.Update, "check"))
        self.enterContext(patch.object(b.Update, "docker", side_effect=self.docker))
        self.calls = []
        self.existing = set()
        self.status = "exited:0"

    def docker(self, *args, capture=False):
        self.calls.append(args)
        if args[:2] == ("volume", "ls"):
            if "--filter" in args:
                return "\n".join(self.prefix + "_" + role for role in b.ROLES)
            return "\n".join(self.existing)
        if args[0] == "inspect":
            return self.status
        if args[-1] == "--version":
            return "postgres (PostgreSQL) 16.2"
        if args[0] == "image":
            return "linux/amd64"
        return ""

    def sample(self):
        f = io.BytesIO()
        archive = b.Archive(f, self.password, create=True)
        config, _ = self.job.config()
        archive.put("settings", b.json.dumps(dict(project=self.name, config=config,
                    platform="linux/amd64", pg_minor=2, created="2026-12-20")).encode())
        for role in b.ROLES:
            archive.put(role, b"test")
            archive.put(role, b"")
        return f.getvalue()

    def use_local_tar(self):
        if not shutil.which("tar") or os.name != "posix":
            self.skipTest("GNU tar required")
        popen = subprocess.Popen

        def tar(args, **kwargs):
            if args[0] != "docker":
                return popen(args, **kwargs)
            mount = args[args.index("--mount") + 1]
            name = mount.split("src=")[1].split(",")[0]
            restore = "-i" in args
            folder = (self.target if restore else self.source) / name
            if restore:
                folder.mkdir()
            else:
                self.assertIn("readonly", mount)
            return popen(["tar", "-C", str(folder), *args[args.index("/store")+1:]], **kwargs)

        self.enterContext(patch.object(subprocess, "Popen", side_effect=tar))

    def test_disk_roundtrip(self):
        self.use_local_tar()
        for role in b.ROLES:
            folder = self.source / (self.prefix + "_" + role)
            folder.mkdir()
            (folder / ".cvit-volume").write_text(role)
            (folder / "файли").mkdir()
            (folder / "файли" / "data").write_bytes(os.urandom(b.BLOCK + 100) if role == "state" else role.encode())
        path = b.backup(self.job, self.root, self.password)
        self.assertNotIn(b"hidden-string", path.read_bytes())
        self.ready.assert_called_once_with(self.prefix, "app")
        with path.open("rb") as f:
            b.restore(f, self.password, confirm=lambda name, date, port: name == self.name and port == 8010)
        self.ready.assert_called_with(self.name, "linux/amd64")
        for role in b.ROLES:
            src = self.source / (self.prefix + "_" + role)
            dst = self.target / (self.name + "_" + role)
            for filename in (".cvit-volume", "файли/data"):
                self.assertEqual((src / filename).read_bytes(), (dst / filename).read_bytes())
        self.assertEqual((self.target / self.job.env.name).read_text(encoding="utf8"), self.job.config()[0])

    def test_wrong_password_corruption_and_truncation_before_restore(self):
        data = self.sample()
        for damaged, password in [(data, "wrong"), (data[:-1], self.password),
                                  (data + b"x", self.password),
                                  (data[:-10] + bytes([data[-10] ^ 1]) + data[-9:], self.password)]:
            with self.assertRaises(ValueError):
                b.restore(io.BytesIO(damaged), password, confirm=lambda *_: True)
        self.preflight.assert_not_called()
        self.assertFalse(list(self.target.iterdir()))

    def test_copy_failure_restarts_source(self):
        with patch.object(b, "transfer", side_effect=OSError("disk full")), self.assertRaises(OSError):
            b.backup(self.job, self.root, self.password)
        self.ready.assert_called_once_with(self.prefix, "app")
        self.assertFalse(list(self.root.glob("*.cvit")))
        self.assertTrue(list(self.root.glob("*.partial")))

    def test_unclean_postgres_shutdown(self):
        self.status = "exited:143"
        with patch.object(b, "transfer") as copy, self.assertRaises(RuntimeError):
            b.backup(self.job, self.root, self.password)
        copy.assert_not_called()
        self.ready.assert_called_once()

    def test_refuse_conflict_and_cancel(self):
        data = self.sample()
        b.restore(io.BytesIO(data), self.password, confirm=lambda *_: False)
        self.assertFalse(list(self.target.iterdir()))
        self.existing.add(self.name + "_state")
        with patch.object(b, "transfer") as copy, self.assertRaises(RuntimeError):
            b.restore(io.BytesIO(data), self.password, confirm=lambda *_: True)
        copy.assert_not_called()
        self.assertFalse(any("up" in args for args in self.calls))

    def test_refuse_pending_or_internal_destination(self):
        with self.assertRaises(ValueError):
            b.backup(self.job, self.source, self.password)
        self.job.pending.write_text("{}")
        with self.assertRaises(RuntimeError):
            b.backup(self.job, self.root, self.password)
        self.assertFalse(self.calls)

    def test_physical_postgres_roundtrip(self):
        self.use_local_tar()
        try:
            import pgserver
            import psycopg
        except ImportError:
            self.skipTest("Install pgserver and psycopg for the physical recovery test")
        tools = Path(pgserver.__file__).parent / "pginstall/bin"
        import secrets
        import socket
        password = secrets.token_hex(24)
        pw = self.root / "pw"
        pw.write_text(password)
        old = self.source / (self.prefix + "_postgres")
        subprocess.run([tools / "initdb", "-D", old, "-U", "postgres", "-A", "scram-sha-256", "--pwfile", pw,
                        "-E", "UTF8", "--no-locale"], check=True, stdout=subprocess.DEVNULL)

        def query(folder, sql):
            ctl = [tools / "pg_ctl", "-D", folder, "-w"]
            with socket.socket() as sock:
                sock.bind(("127.0.0.1", 0))
                port = sock.getsockname()[1]
            subprocess.run(ctl + ["-l", self.root / "pg.log", "-o",
                                  f"-h 127.0.0.1 -p {port} -c unix_socket_directories=''", "start"], check=True)
            try:
                with psycopg.connect(host="127.0.0.1", port=port, password=password, user="postgres", dbname="postgres") as db:
                    cursor = db.execute(sql)
                    return cursor.fetchone()[0] if cursor.description else None
            finally:
                subprocess.run(ctl + ["-m", "fast", "stop"], check=True)

        query(old, "CREATE TABLE customers AS SELECT 'Львів' AS city;")
        for role in b.ROLES[:-1]:
            (self.source / (self.prefix + "_" + role)).mkdir()
        path = b.backup(self.job, self.root, self.password)
        with path.open("rb") as f:
            b.restore(f, self.password, confirm=lambda *_: True)
        new = self.target / (self.name + "_postgres")
        self.assertEqual(query(new, "SELECT city FROM customers"), "Львів")

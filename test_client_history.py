from contextlib import closing
from datetime import date
import os
import tempfile
import unittest
from unittest.mock import patch

from fastapi import HTTPException
import onec
import projects
from crm import customers as c, db, sales_store


class ClientHistory(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        for override in (patch.object(db.settings, "DB_PATH", tmp.name + "/crm.db"),
                         patch.dict(os.environ, ONEC_DB_PATH=tmp.name + "/bas.db"),
                         patch.object(sales_store, "DSN", ""),
                         patch.object(c, "customer_jobs", return_value=[])):
            override.start()
            self.addCleanup(override.stop)
        with db.connect() as conn:
            conn.executescript(projects.SCHEMA)
        with closing(onec.connect()) as src:
            src.executemany("""INSERT INTO onec_partners(ref_key,name,name_norm,edrpou,deleted)
                VALUES(?,?,?,?,?)""", [
                    ("a", "Маяк", "маяк", "12345678", 0),
                    ("b", "Інше", "інше", "12345678", 0),
                    ("c", "Маяк", "маяк", "", 0),
                    ("d", "Маяк", "маяк", "", 1)])
            src.commit()
        self.me = dict(role="member", id=1)
        self.other = dict(role="member", id=2)

    def test_directory(self):
        with closing(onec.connect()) as src:
            src.executemany("INSERT INTO onec_partners(ref_key,name,name_norm,code) VALUES(?,?,?,?)",
                            [(f"x{i}", "Київ", "київ", f"X{i:03}") for i in range(31)])
            src.execute("UPDATE onec_partners SET is_folder=1 WHERE ref_key='x0'")
            src.commit()
        self.assertEqual(c.directory(u=self.me)["total"], 33)
        first = c.directory("КИЇВ", sort="-code", u=self.me)
        self.assertEqual(first["rows"][0]["code"], "X030")
        self.assertEqual(len(first["rows"]), 25)
        self.assertEqual(len(c.directory("x0", page=2, u=self.me)["rows"]), 5)
        self.assertEqual(c.directory("1234", u=self.me)["total"], 2)
        self.assertFalse(c.directory("%", u=self.me)["rows"])
        for actor in (dict(self.me,role="installer"),dict(self.me,rights={"customers":False})):
            with self.assertRaises(HTTPException):
                c.directory(u=actor)
        with self.assertRaises(HTTPException):
            c.directory(sort="details", u=self.me)

    def test_profit_and_duplicates(self):
        for i, cost in enumerate((None, 0, 250)):
            c.sale(c.Sale(ref="a", day=date.today(), document=str(i), description="Кабель",
                          cents=100, cost_cents=cost), self.me)
        data = c.client("a", self.me)
        self.assertEqual(data["stats"], dict(turnover=300, profit=-50, covered=2))
        self.assertEqual({x["ref_key"] for x in data["duplicates"]}, {"b", "c"})
        self.assertIsNone(c.client("a", self.other)["stats"]["profit"])

    def test_followup_and_history_access(self):
        note = c.add_note(c.Note(ref="a", body="Уточнити ціну", due=date.today()), self.me)
        quote = dict(total=12.34, number="1", title="Офіс")
        c.record_quote("a", quote, "PDF", self.me)
        self.assertEqual(c.client("a", self.me)["quotes"][0]["cents"], 1234)
        self.assertFalse(c.client("a", self.other)["quotes"])
        self.assertFalse(c.client("a", self.other)["notes"])
        self.assertEqual(len(c.client("a", dict(role="admin", id=3))["notes"]), 1)
        self.assertFalse(c.reminders(self.other))
        with self.assertRaises(HTTPException):
            c.complete(note["id"], self.other)
        self.assertEqual(c.reminders(self.me)[0]["customer"], "Маяк")
        c.complete(note["id"], self.me)
        self.assertFalse(c.reminders(self.me))
        self.assertTrue(c.client("a", self.me)["notes"][0]["done"])
        with self.assertRaises(HTTPException):
            c.reminders(dict(self.me, rights={"customers": False}))

import contextlib
import json
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path

from test_left_behind import NOW, run


class JsonTime(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "a folder #1" / "AgentsMemoryLedger" / "daily.json"
        self.path.parent.mkdir(parents=True)

    def check(self, field="looked[1]"):
        return run("26h", "json", self.path, field, "--name", "ledger")

    def write(self, data, modified=NOW):
        self.path.write_text(json.dumps(data), encoding="utf-8")
        os.utime(self.path, (modified, modified))

    @staticmethod
    def scan(at):
        return {"by": "hermes", "read": ["hermes"], "yes_at": NOW - 7 * 86400,
                "ran": True, "last": int(at), "looked": [int(at) - 86400, at], "tidied": NOW - 6 * 86400}

    def test_scans_and_writes_are_independent(self):
        # Relevant columns of Ledger's three fact tables. An ordinary chat can write all three.
        store = self.path.with_name("memory_store.db")
        with contextlib.closing(sqlite3.connect(store)) as db:
            db.execute("CREATE TABLE facts (fact_id INTEGER PRIMARY KEY, content TEXT NOT NULL UNIQUE, "
                       "updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)")
            db.execute("CREATE TABLE fact_revisions (rev INTEGER PRIMARY KEY, fact_id INTEGER NOT NULL, "
                       "digest TEXT NOT NULL, at TEXT NOT NULL, agent TEXT NOT NULL, via TEXT NOT NULL)")
            db.execute("CREATE TABLE fact_versions (version_id INTEGER PRIMARY KEY, fact_id INTEGER NOT NULL, "
                       "seq INTEGER NOT NULL, content TEXT NOT NULL, recorded_at TEXT NOT NULL, "
                       "recorded_on TEXT NOT NULL, UNIQUE (fact_id, seq))")
            for label, scanned, written, agent, expected in (
                ("scan and accepted change", True, True, "hermes", 0),
                ("empty scan", True, False, "hermes", 0),
                ("no new scan or write", False, False, "hermes", 1),
                ("missed scan and unrelated write", False, True, "codex", 1),
            ):
                with self.subTest(label):
                    at = NOW - (60 if written else 3 * 86400)
                    db.execute("INSERT OR REPLACE INTO facts VALUES (1, 'sample', datetime(?, 'unixepoch'))", (at,))
                    db.execute("INSERT OR REPLACE INTO fact_revisions VALUES "
                               "(1, 1, 'sample', strftime('%Y-%m-%dT%H:%M:%S+00:00', ?, 'unixepoch'), ?, 'tool')",
                               (at, agent))
                    db.execute("INSERT OR REPLACE INTO fact_versions VALUES "
                               "(1, 1, 1, 'sample', datetime(?, 'unixepoch'), date(?, 'unixepoch'))", (at, at))
                    db.commit()
                    self.write(self.scan(NOW - (90.25 if scanned else 3 * 86400)))
                    for query in ("SELECT max(updated_at) FROM facts", "SELECT max(at) FROM fact_revisions",
                                  "SELECT max(recorded_at) FROM fact_versions"):
                        self.assertEqual(run("26h", "sqlite", store, query)[0], 0 if written else 1)
                    code, said = self.check()
                    self.assertEqual(code, expected)
                    self.assertEqual(said, "" if scanned else
                                     "ledger: the newest result is 3.0 days old, allowed are 26.0 hours.\n")

    def test_no_scan_including_setup_with_a_young_last_and_a_reminder(self):
        missing = (1, "ledger: left nothing behind.\n")
        self.assertEqual(self.check(), missing)
        self.assertFalse(self.path.exists())
        setup = {"by": "hermes", "read": ["hermes"], "last": NOW - 86400,
                 "ran": False, "yes_at": NOW, "tidied": 0}
        self.write(setup)
        self.assertEqual(self.check("last"), (0, ""))  # Seeded yesterday, but no scan yet.
        self.assertEqual(self.check(), missing)
        reminder = {**setup, "yes_at": NOW - 3 * 86400, "last": NOW - 4 * 86400, "told": 1, "told_at": NOW}
        for state in ({"by": ""}, {"by": "off"}, reminder, {**setup, "ran": True},
                      {"looked": [NOW]}, {"looked": [NOW, None]}):
            with self.subTest(state):
                self.write(state)
                self.assertEqual(self.check(), missing)

    def test_preliminary_save_does_not_refresh_a_failed_scan(self):
        self.write(self.scan(NOW - 3 * 86400))
        self.path.with_suffix(".json.tmp").write_text('{"looked": [', encoding="utf-8")
        self.assertEqual(run("26h", "file", self.path), (0, ""))
        self.assertEqual(self.check()[0], 1)

    def test_rejections_do_not_advance_or_undo_a_saved_scan(self):
        # A refusal in Hermes can't refresh daily.json. A failure after a scan can't undo it either.
        self.write(self.scan(NOW - 90))
        self.assertEqual(self.check(), (0, ""))
        with contextlib.closing(sqlite3.connect(self.path.with_name("state.db"))) as db:
            db.execute("CREATE TABLE messages (session_id TEXT, role TEXT, tool_name TEXT, content TEXT, timestamp REAL)")
            db.executemany("INSERT INTO messages VALUES ('sample', 'tool', ?, ?, ?)",
                           [("mcp__agents_memory_ledger__fact_store", "user rejected MCP tool call", NOW - 60)] * 4)
            db.commit()
        self.assertEqual(self.check(), (0, ""))
        self.write(self.scan(NOW - 3 * 86400))
        self.assertEqual(self.check()[0], 1)
        self.write(self.scan(NOW - 86400))
        self.assertEqual(self.check(), (0, ""))

    def test_age_and_clock_boundaries_ignore_file_time(self):
        for delta, expected in ((-26 * 3600, 0), (-26 * 3600 - 0.1, 1), (300, 0), (301, 2)):
            with self.subTest(delta):
                self.write(self.scan(NOW + delta), modified=NOW - 3 * 86400)
                code, said = self.check()
                self.assertEqual(code, expected)
                if expected == 2:
                    self.assertIn("in the future", said)

    def test_broken_json_or_bad_time_never_echoes_the_value(self):
        for text in ('{"looked": [123,', '', '{"looked": "private"}', '{"looked": [1, "private"]}',
                     '{"looked": [1, false]}', '{"looked": [1, {}]}', '{"looked": [1, NaN]}',
                     '{"looked": [1, 1e999]}', '{"looked": [NaN, 1800000000]}'):
            with self.subTest(text):
                self.path.write_text(text, encoding="utf-8")
                code, said = self.check()
                self.assertEqual(code, 2)
                self.assertIn("ledger: could not look", said)
                self.assertNotIn("private", said)
        self.path.write_bytes(b'{"looked": [1, "\xff"]}')
        self.assertEqual(self.check()[0], 2)

    def test_single_timestamp_and_argument_errors(self):
        self.path.write_text(json.dumps(self.scan(NOW - 90)), encoding="utf-8-sig")
        self.assertEqual(self.check(), (0, ""))
        for value in ("2027-01-15T08:59:00+01:00", (NOW - 60) * 1000):
            self.write({"finished_at": value})
            self.assertEqual(self.check("finished_at"), (0, ""))
        self.assertEqual(run("26h", "json", self.path)[0], 2)
        self.assertEqual(self.check("looked[-1]")[0], 2)

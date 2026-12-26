import contextlib, io, json, os, sqlite3, tempfile, threading, unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from left_behind import main

NOW = 1_800_000_000  # 2027-01-15 08:00:00 UTC
Q = "SELECT max(updated_at) FROM facts"


def run(*args):
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
        try:
            code = main([str(a) for a in args], NOW)
        except SystemExit as e:
            code = e.code
    return code, out.getvalue()


class LeftBehind(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.dir = Path(folder.name) / "a folder #1"
        self.dir.mkdir()

    def db(self, *values):
        path = self.dir / "memory_store.db"
        with contextlib.closing(sqlite3.connect(path)) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("CREATE TABLE facts (updated_at TIMESTAMP)")
            db.executemany("INSERT INTO facts VALUES (?)", [(v,) for v in values])
            db.commit()
        return path

    def test_quiet_while_the_result_is_young(self):
        self.assertEqual(run("26h", "sqlite", self.db("2027-01-14 08:00:00"), Q), (0, ""))

    def test_a_job_that_ran_and_wrote_nothing(self):
        # The log is new, the facts are three days old: only the facts count.
        (self.dir / "run.log").write_text("cron_complete")
        code, said = run("26h", "sqlite", self.db("2027-01-12 08:00:00"), Q, "--name", "memory")
        self.assertEqual((code, said), (1, "memory: the newest result is 3.0 days old, allowed are 26.0 hours.\n"))

    def test_the_readme_query_counts_only_runs_that_really_looked(self):
        readme = (Path(__file__).parent / "README.md").read_text(encoding="utf-8")
        query = readme.split('sqlite ~/.hermes/state.db "', 1)[1].split('" --name memory', 1)[0]
        legacy = "cron_A1B2C3_20270115_070000"
        local = "local-" + "a" * 64
        plugin, mcp = "fact_store", "mcp__agents_memory_ledger__fact_store"
        read = '{"results": [], "count": 0}'
        refused = '{"error": "The fact store is read-only in this context"}'

        def wrapped(body):
            return f'<untrusted_tool_result source="{mcp}">\nExternal data\n\n{body}\n</untrusted_tool_result>'

        reply = json.dumps({"result": read})
        pending = json.dumps({"result": '{"status":"waiting_for_user"}'})
        cases = (
            ("empty search", [(plugin, read)], 0),
            ("read then refused write", [(plugin, read), (plugin, refused)], 0),
            ("MCP text", [(mcp, reply)], 0),
            ("MCP warning block", [(mcp, wrapped(reply))], 0),
            ("MCP with a notice", [(mcp, wrapped(reply + "\n\nMemory changed."))], 0),
            ("unwrapped search", [(mcp, read)], 0),
            ("nonempty list", [(plugin, '{"facts":[{"fact_id":1}],"count":1}')], 0),
            ("rejection quoted by a fact", [(plugin, '{"facts":[{"content":"user rejected MCP tool call"}]}')], 0),
            ("failed", [(plugin, '{"error": "_memory_session: not a parameter"}')] * 3, 1),
            ("rejected", [(mcp, "user rejected MCP tool call")] * 4, 1),
            ("wrapped refusal", [(mcp, wrapped(refused))], 1),
            ("nested error", [(mcp, wrapped(json.dumps({"result": refused})))], 1),
            ("awaiting approval", [(mcp, wrapped(pending))], 1),
            ("other key first", [(plugin, '{"count":0,"error":"failed","results":[]}')], 1),
            ("truncated", [(mcp, '{"results":[')], 1),
            ("empty content", [(plugin, None)], 1),
            ("other server", [("mcp__other__fact_store", reply)], 1),
            ("missing tool", [("terminal", "done")], 1),
            ("no tools", [], 1),
        )
        # Older profiles lack session_admissions. An upgraded profile can hold both kinds of run.
        for admissions, target in ((False, legacy), (True, legacy), (True, local)):
            sql = query if admissions else "\n".join(line for line in query.splitlines() if "-- gateway" not in line)
            path = self.dir / f"{admissions}-{target}.db"
            with contextlib.closing(sqlite3.connect(path)) as db:
                db.execute("CREATE TABLE sessions (id TEXT PRIMARY KEY, source TEXT NOT NULL)")
                db.execute("CREATE TABLE messages (session_id TEXT, role TEXT, tool_name TEXT, content TEXT, timestamp REAL)")
                old = "cron_A1B2C3_20270112_080000"
                noise = [("cron_A1B2C3_extra_20270115_070000", "cron"), ("cron_A1B2C3_20270115_070001", "cli"),
                         ("cron_A1B2C3_abcdefgh_ijklmn", "cron")]
                if admissions:
                    db.execute("CREATE TABLE session_admissions (target_session_id TEXT, principal_id TEXT, request_id TEXT)")
                    for letter, source, who, request in (
                        ("a", "cron", "cron-owner", "cron:A1B2C3:run"),
                        ("b", "cron", "cron-owner", "cron:A1B2C30:run"),
                        ("c", "cron", "other", "cron:A1B2C3:run"),
                        ("d", "cli", "cron-owner", "cron:A1B2C3:run"),
                        ("e", "cron", "cron-owner", "cron:A1B2C3:extra:run"),
                    ):
                        sid = "local-" + letter * 64
                        if sid == local and target != local:
                            continue
                        db.execute("INSERT INTO session_admissions VALUES (?, ?, ?)", (sid, who, request))
                        if sid != local:
                            noise.append((sid, source))
                    noise.append(("local-" + "f" * 64, "cron"))  # no job association
                db.executemany("INSERT INTO sessions VALUES (?, ?)", noise + [(target, "cron"), (old, "cron")])
                rows = [(old, "tool", plugin, read, NOW - 3 * 86400), (target, "assistant", plugin, read, NOW - 60)]
                db.executemany("INSERT INTO messages VALUES (?, ?, ?, ?, ?)", rows)
                checks = [(name, target, results, expected) for name, results, expected in cases]
                checks += [("wrong session " + sid, sid, [(plugin, read)], 1) for sid, _ in noise]
                for name, sid, results, expected in checks:
                    db.execute("DELETE FROM messages WHERE timestamp=?", (NOW - 3600,))
                    db.executemany("INSERT INTO messages VALUES (?, 'tool', ?, ?, ?)",
                                   [(sid, tool, content, NOW - 3600) for tool, content in results])
                    db.commit()
                    with self.subTest(admissions=admissions, target=target, case=name):
                        code, said = run("26h", "sqlite", path, sql)
                        self.assertEqual(code, expected, said)

    def test_every_way_to_write_a_time(self):
        for value in (NOW - 60, float(NOW - 60), (NOW - 60) * 1000, str(NOW - 60), "2027-01-15T07:59:00Z",
                      "2027-01-15 07:59:00", "2027-01-15T08:59:00+01:00", "2027-01-15T07:59:00.123456"):
            with self.subTest(value):
                (self.dir / "memory_store.db").unlink(missing_ok=True)
                self.assertEqual(run("5m", "sqlite", self.db(value), Q), (0, ""))
                self.assertEqual(run("5m", "sqlite", self.dir / "memory_store.db", Q.replace("max", "min"))[0], 0)

    def test_nothing_at_all_is_not_fine(self):
        self.assertEqual(run("1d", "sqlite", self.db(), Q), (1, "job: left nothing behind.\n"))
        self.assertEqual(run("1d", "file", self.dir / "*.md"), (1, "job: left nothing behind.\n"))

    def test_could_not_look_is_not_fine_either(self):
        missing = self.dir / "typo.db"
        self.assertEqual(run("1d", "sqlite", missing, Q)[0], 2)
        self.assertFalse(missing.exists())
        self.assertEqual(run("1d", "sqlite", self.db("yesterday"), Q)[0], 2)
        self.assertEqual(run("1d", "sqlite", self.dir / "memory_store.db", "SELECT max(nope) FROM facts")[0], 2)
        self.assertEqual(run("1d", "sqlite", self.dir / "memory_store.db", "DELETE FROM facts")[0], 2)
        (self.dir / "memory_store.db").unlink()
        self.assertEqual(run("1d", "sqlite", self.db("2027-01-15 10:00:00"), Q)[0], 2)

    def test_leaves_no_files_beside_a_closed_database(self):
        path = self.db("2027-01-14 08:00:00")
        before = sorted(self.dir.iterdir())  # Apple's SQLite keeps the writer's own -wal and -shm
        self.assertEqual(run("26h", "sqlite", path, Q), (0, ""))
        self.assertEqual(sorted(self.dir.iterdir()), before)

    def test_sees_rows_a_running_writer_has_not_merged_yet(self):
        with contextlib.closing(sqlite3.connect(self.db("2027-01-01 08:00:00"))) as db:
            db.execute("INSERT INTO facts VALUES ('2027-01-15 07:00:00')")
            db.commit()
            self.assertEqual(run("26h", "sqlite", self.dir / "memory_store.db", Q), (0, ""))

    def test_never_repeats_what_the_database_holds(self):
        code, said = run("1d", "sqlite", self.db("my secret"), Q)
        self.assertEqual((code, said), (2, "job: could not look. ValueError: the query did not return a time\n"))

    def test_an_empty_file_is_no_result(self):
        (self.dir / "a.md").touch()
        self.assertEqual(run("1d", "file", self.dir / "*.md")[0], 1)

    def test_the_newest_file_wins(self):
        for name, old in (("a.md", 90_000), ("b.md", 600)):
            (self.dir / name).write_text("x")
            os.utime(self.dir / name, (NOW - old, NOW - old))
        self.assertEqual(run("1h", "file", self.dir / "*.md"), (0, ""))
        self.assertEqual(run("5m", "file", self.dir / "*.md")[0], 1)

    def test_wrong_words(self):
        for args in (["26", "file", "x"], ["0h", "file", "x"], ["1d", "sqlite", "x.db"], ["1d", "file", "x", Q],
                     ["1d", "file", "x", "--post", ""], ["1d", "file", "x", "--post", "file:///tmp/x"]):
            self.assertEqual(run(*args)[0], 2)

    def test_post(self):
        got = []

        class Door(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.end_headers()

            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"])).decode()
                if self.path == "/old":
                    self.send_response(301)
                    self.send_header("Location", "/")
                    return self.end_headers()
                got.append(body)
                self.send_response(200)
                self.end_headers()

            def log_message(self, *_):
                pass

        with HTTPServer(("127.0.0.1", 0), Door) as server:
            threading.Thread(target=server.serve_forever, daemon=True).start()
            url = f"http://127.0.0.1:{server.server_port}/"
            self.assertEqual(run("1d", "file", self.dir / "*.md", "--post", url)[0], 1)
            code, said = run("1d", "file", self.dir / "*.md", "--post", url + "old")
            self.assertEqual(code, 2)
            self.assertIn("redirected", said)
            server.shutdown()
        self.assertEqual(got, ["job: left nothing behind."])
        self.assertEqual(run("1d", "file", self.dir / "*.md", "--post", url)[0], 2)


if __name__ == "__main__":
    unittest.main()

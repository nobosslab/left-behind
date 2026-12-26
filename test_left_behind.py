import contextlib, io, os, sqlite3, tempfile, threading, unittest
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
        query = next(line for line in readme.splitlines() if "state.db" in line).split('"')[1]
        read, refused = '{"results": [], "count": 0}', '{"error": "The fact store is read-only in this context"}'
        cases = (
            ("read, nothing to write", [("fact_store", read)], 0),
            ("read, the write was refused", [("fact_store", read), ("fact_store", refused)], 0),
            ("every call failed", [("fact_store", '{"error": "_memory_session: not a parameter"}')] * 3, 1),
            ("every call was rejected", [("fact_store", "user rejected MCP tool call")] * 4, 1),
            ("the tool was missing", [("terminal", "done")], 1),
            ("no tools at all", [], 1),
        )
        for name, results, expected in cases:
            with self.subTest(name):
                path = self.dir / f"{name}.db"
                with contextlib.closing(sqlite3.connect(path)) as db:
                    db.execute("CREATE TABLE messages (session_id TEXT, role TEXT, tool_name TEXT, content TEXT, timestamp REAL)")
                    rows = [("cron_A1B2C3_old", "tool", "fact_store", read, NOW - 3 * 86400)]
                    rows += [("cron_A1B2C3_new", "tool", tool, content, NOW - 3600) for tool, content in results]
                    rows += [("a_chat", "tool", "fact_store", read, NOW - 60), ("cron_A1B2C3_new", "assistant", None, "Done.", NOW - 60)]
                    db.executemany("INSERT INTO messages VALUES (?, ?, ?, ?, ?)", rows)
                    db.commit()
                self.assertEqual(run("26h", "sqlite", path, query)[0], expected)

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

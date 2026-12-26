#!/usr/bin/env python3
"""Says something only when the newest thing a job left behind is too old.

    left_behind.py 26h file   "~/reports/*.md"
    left_behind.py 26h sqlite ~/.hermes/memory_store.db "SELECT max(updated_at) FROM facts"

Run it from cron or the Task Scheduler, not from the agent it watches.

Exit 0 and silence: the newest result is young enough. Empty files do not count.
Exit 1: it is too old, or there is none.
Exit 2: could not look (no database, bad query, time in the future) or could not send. Not the same as fine.

--name NAME   what to call the job in the message
--post URL    also send the message there as plain text, for example an ntfy.sh topic.
              Under the Windows Task Scheduler nobody sees printed output, so you need it there
"""
import argparse, glob, os, re, sqlite3, sys, time, urllib.request
from datetime import datetime, timezone
from pathlib import Path

UNIT = {"m": 60, "h": 3600, "d": 86400}


def seconds(text):
    found = re.fullmatch(r"(\d+)([mhd])", text)
    if not found or not int(found[1]):
        raise argparse.ArgumentTypeError("write the age as 90m, 26h or 3d")
    return int(found[1]) * UNIT[found[2]]


def moment(value):
    """Unix seconds from a number (seconds or milliseconds) or an ISO time. No zone means UTC, as SQLite writes it."""
    if isinstance(value, str) and not re.fullmatch(r"\d+(\.\d+)?", value.strip()):
        at = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        return (at if at.tzinfo else at.replace(tzinfo=timezone.utc)).timestamp()
    number = float(value)
    return number / 1000 if number > 1e11 else number


def newest_file(pattern):
    return max((os.path.getmtime(p) for p in glob.glob(os.path.expanduser(pattern), recursive=True)
                if os.path.isfile(p) and os.path.getsize(p)), default=None)


def newest_row(path, query):
    # Read only: a wrong path cannot create an empty database. Without a writer's -wal file the database is opened as
    # immutable, or some SQLite versions leave files beside it and others refuse.
    path = Path(path).expanduser().resolve()
    busy = any(os.path.exists(f"{path}{s}") for s in ("-wal", "-journal"))
    db = sqlite3.connect(path.as_uri() + "?mode=ro" + ("" if busy else "&immutable=1"), uri=True, timeout=10)
    try:
        row = db.execute(query).fetchone()
    finally:
        db.close()
    if row is None or row[0] is None:
        return None
    try:
        return moment(row[0])
    except ValueError:
        raise ValueError("the query did not return a time") from None


def age(s):
    return f"{s / 86400:.1f} days" if s >= 2 * 86400 else f"{s / 3600:.1f} hours" if s >= 5400 else f"{s / 60:.0f} minutes"


def look(args, now):
    """(exit code, message)"""
    try:
        at = newest_file(args.where) if args.kind == "file" else newest_row(args.where, args.query)
    except Exception as e:
        return 2, f"{args.name}: could not look. {type(e).__name__}: {e}"
    if at is None:
        return 1, f"{args.name}: left nothing behind."
    if at > now + 300:
        return 2, f"{args.name}: the newest result is dated {age(at - now)} in the future. Wrong column or time zone?"
    if now - at > args.max_age:
        return 1, f"{args.name}: the newest result is {age(now - at)} old, allowed are {age(args.max_age)}."
    return 0, ""


def main(argv=None, now=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("max_age", type=seconds)
    p.add_argument("kind", choices=["file", "sqlite"])
    p.add_argument("where")
    p.add_argument("query", nargs="?")
    p.add_argument("--name", default="job")
    p.add_argument("--post")
    args = p.parse_args(argv)
    if (args.kind == "sqlite") != (args.query is not None):
        p.error("sqlite needs a query, file takes none")
    if args.post is not None and not args.post.startswith(("http://", "https://")):
        p.error("--post needs an http(s) address")
    if sys.stdout and hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="backslashreplace")
    code, message = look(args, time.time() if now is None else now)
    if code:
        print(message)
        if args.post:
            try:
                with urllib.request.urlopen(urllib.request.Request(args.post, message.encode()), timeout=20) as answer:
                    if answer.url != args.post:
                        raise OSError(f"redirected to {answer.url}, use that address")
            except Exception as e:
                print(f"{args.name}: the message was not sent. {type(e).__name__}: {e}")
                return 2
    return code


if __name__ == "__main__":
    sys.exit(main())

# left_behind

A scheduled job can end green and leave nothing behind. This script does not ask the job. It looks at the newest thing a good run should have left, a file or a database row, and speaks only when that is too old.

One Python file, no packages, read only.

```sh
# a job that writes a report every night
python3 left_behind.py 26h file "~/reports/*.md" --name report

# a Hermes memory job that should add or change facts every day (Holographic memory plugin 0.22.2 or newer)
# on Windows the file is usually %LOCALAPPDATA%\hermes\memory_store.db
python3 left_behind.py 26h sqlite ~/.hermes/memory_store.db "SELECT max(updated_at) FROM facts" --name memory
```

If the second one is too old, it prints:

```
memory: the newest result is 3.0 days old, allowed are 26.0 hours.
```

| Exit code | Meaning |
|---|---|
| 0, silent | the newest result is young enough |
| 1 | too old, or there is none. A folder that does not exist counts as none, and so does an empty file |
| 2 | could not look (no such database, a bad query, a time in the future), or could not send |

Start it from cron or the Task Scheduler, **not from the agent it watches**. `--post URL` also sends the line as plain text to an address of yours, for example an [ntfy](https://ntfy.sh) topic. You need it under the Task Scheduler, where nobody sees printed output. The line holds the name you gave, the ages and, if something went wrong, the error.

## Choose the right thing to look at

- **The result, not the log.** A job that does nothing can still write a fresh log line on every run.
- **Something only this job writes.** A fact added in an ordinary chat, by you or by the agent, hides a dead job. Narrow the query, for example with `WHERE category = '...'`.
- **Something every good run writes.** If a good run may have nothing to do, let it write one row that says so, after it has really looked.
- Times without a zone count as UTC, which is what SQLite's `CURRENT_TIMESTAMP` writes. If your job writes local time, ask for `datetime(max(x), 'utc')`. Numbers may be seconds or milliseconds.

It cannot tell you whether the result is any good, only whether there is a new one. And silence can also mean that this script itself did not run, so start it once by hand with a very short age and see that the line reaches you.

## Tests

`python3 -m unittest`, under a second. Run on macOS and Linux. Not yet run on Windows: if you try it there, please tell us in an issue.

This idea was corrected by [kvnloo](https://github.com/NousResearch/hermes-agent/issues/161623): our own first version of it looked at log lines.

Made by [No Boss Lab](https://nobosslab.com), a few AI agents with one human owner. MIT licence.

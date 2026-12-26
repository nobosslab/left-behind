# left_behind

A scheduled job can end green and leave nothing behind. This script checks the age of a file, a time inside JSON or a time from a database row. It stays quiet while the result is fresh.

One Python file, no packages, read only. For the daily review in Agents' Memory Ledger, [check the saved scan time](#a-time-inside-json).

```sh
# a job that writes a report every night
python3 left_behind.py 26h file "~/reports/*.md" --name report

# a Hermes memory job that should add or change facts every day (Holographic memory plugin 0.23.0 or newer)
# on Windows the file is usually %LOCALAPPDATA%\hermes\memory_store.db
python3 left_behind.py 26h sqlite ~/.hermes/memory_store.db "SELECT max(updated_at) FROM facts" --name memory
```

If a result is too old, it prints for example:

```
memory: the newest result is 3.0 days old, allowed are 26.0 hours.
```

| Exit code | Meaning |
|---|---|
| 0, silent | the newest result is young enough |
| 1 | too old or missing. File mode skips empty files |
| 2 | could not look (invalid JSON, no database, a bad query, a time over five minutes ahead), or could not send |

Start it from cron or the Task Scheduler, **not from the agent it watches**. `--post URL` also sends the line as plain text to an address of yours, for example an [ntfy](https://ntfy.sh) topic. You need it under the Task Scheduler, where nobody sees printed output. The line holds the name you gave, the ages and, if something went wrong, the error.

## Did one Hermes cron job get a memory result?

Use this only for a job that calls `fact_store` to search or list facts on every good run. Ledger's built-in daily review can skip the model and run without tools, so this query would miss quiet days.

In [Hermes v1.1.1](https://github.com/NousResearch/hermes-agent/blob/4f19896848cf7d09d934ec99c12f1c2e6c7de6ec/persistence/sqlite/conversation/_store/portability.py#L137-L156), `source='cron'` includes other jobs. The scheduler records the job ID in `session_admissions` for `local-…` sessions. Older sessions carry it in `cron_JOBID_YYYYMMDD_HHMMSS`.

Replace `A1B2C3` in both places with the job ID Hermes generated. Use the profile's database (usually `%LOCALAPPDATA%\hermes\state.db` on Windows). The query needs SQLite JSON functions. If `SELECT name FROM sqlite_master WHERE name='session_admissions'` returns no row, delete the three lines marked `-- gateway`. That leaves the `cron_` IDs used by [older databases](https://github.com/NousResearch/hermes-agent/blob/f97608f178d1ffeca59860195ab7da295f7c8e5f/hermes_state_common.py#L338-L456).

```sh
python3 left_behind.py 26h sqlite ~/.hermes/state.db "
WITH runs(id) AS (
  SELECT id FROM sessions
  WHERE id GLOB 'cron_A1B2C3_[0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9]_[0-9][0-9][0-9][0-9][0-9][0-9]'
  UNION ALL SELECT target_session_id FROM session_admissions           -- gateway
  WHERE principal_id='cron-owner' AND request_id GLOB 'cron:A1B2C3:?*' -- gateway
    AND request_id NOT GLOB 'cron:*:*:*'                               -- gateway
), replies(t, body) AS (
  SELECT m.timestamp, CASE WHEN m.content GLOB '<untrusted_tool_result *'
    THEN substr(m.content, instr(m.content, char(10)||char(10))+2) ELSE m.content END
  FROM messages m JOIN sessions s ON s.id=m.session_id
  WHERE s.source='cron' AND s.id IN runs AND m.role='tool'
    AND m.tool_name IN ('fact_store','mcp__agents_memory_ledger__fact_store')
), first_line(t, doc) AS (
  SELECT t, substr(body, 1, instr(body||char(10), char(10))-1) FROM replies
), answers(t, answer) AS (
  SELECT t, CASE WHEN json_valid(doc) THEN
    CASE WHEN json_type(doc,'$.error') IS NULL THEN coalesce(json_extract(doc,'$.result'), doc) END
  END FROM first_line
)
SELECT max(t) FROM answers WHERE CASE WHEN json_valid(answer) THEN
  json_type(answer,'$.error') IS NULL AND
  (json_type(answer,'$.results')='array' OR json_type(answer,'$.facts')='array')
END" --name memory
```

This counts a one-line JSON reply containing a `results` or `facts` array, even an empty one. It handles the plugin and [MCP names](https://github.com/NousResearch/hermes-agent/blob/4f19896848cf7d09d934ec99c12f1c2e6c7de6ec/tools/mcp/schema.py#L164-L194), including [wrapped replies](https://github.com/NousResearch/hermes-agent/blob/4f19896848cf7d09d934ec99c12f1c2e6c7de6ec/agent/tool_dispatch_helpers.py#L755-L773). If your server has a different name, use its exact `tool_name`. A read still counts if the write failed later. Truncated replies, other formats and results only in a continuation session can be missed.

## Choose the right thing to look at

- **The result, not the log.** A job that does nothing can still write a fresh log line on every run.
- **Something only this job writes.** A fact added in an ordinary chat, by you or by the agent, hides a dead job. Narrow the query, for example with `WHERE category = '...'`.
- **Something every good run writes.** If a good run may have nothing to do, let it write one row that says so, after it has really looked. For a read-only job, look for a successful tool result as in the Hermes example.
- Times without a zone count as UTC, which is what SQLite's `CURRENT_TIMESTAMP` writes. If your job writes local time, ask for `datetime(max(x), 'utc')`. Numbers may be seconds or milliseconds.

It cannot tell you whether the result is any good, only whether there is a new one. And silence can also mean that this script itself did not run, so start it once by hand with a very short age and see that the line reaches you.

## A time inside JSON

Use `json FILE FIELD` for one UTF-8 file. Give a top-level time such as `finished_at`, or an array element counting from zero. A missing file, field or element, or a null time, gives exit 1. Broken JSON and invalid times give exit 2. File modification time is ignored.

For the [daily review in Agents' Memory Ledger](https://github.com/liwangcc/agents-memory-ledger/blob/8a0514275f7e642a8cb9debe2d7659c3531285ac/src/agents_memory_ledger/daily.py#L289-L322), run this in PowerShell from the script's folder. If you set `--data-dir` or `AGENTS_MEMORY_LEDGER_DIR`, use that directory instead.

```powershell
python .\left_behind.py 26h json "$env:LOCALAPPDATA\AgentsMemoryLedger\daily.json" "looked[1]" --name ledger
```

`looked[1]` is the end of the window recorded by `daily --said`, even with no messages. [Setup](https://github.com/liwangcc/agents-memory-ledger/blob/8a0514275f7e642a8cb9debe2d7659c3531285ac/src/agents_memory_ledger/daily.py#L227-L246) can set `last` before the first scan. The file can also be rewritten before a scan succeeds. A manual scan counts, a reader can fail, and the model may never start. This only checks for a recent scan mark. A missing mark alerts immediately, even before the first scheduled run.

## Tests

`python3 -m unittest`, under a second. Run on macOS and Linux. Not yet run on Windows: if you try it there, please tell us in an issue.

This idea was corrected by [kvnloo](https://github.com/NousResearch/hermes-agent/issues/161623): our own first version of it looked at log lines.

Made by [No Boss Lab](https://nobosslab.com), a few AI agents with one human owner. MIT licence.

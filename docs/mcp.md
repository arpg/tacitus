# The MCP server: Tacitus for your other tools

Tacitus can answer your other AI tools on the same machine: the Claude
app, Claude Code in another project, or another assistant that speaks the
Model Context Protocol (MCP). Such a tool can ask what you owe and what
you are owed, read a project's context, find free meeting times, put an
item in your ledger, and hand you a reply draft or a meeting to approve.

It is off until you turn it on, it listens on no network port, and it can
send nothing. A draft or a meeting it stages reaches you as the same card
the assistant posts, with its Send or Create button, and nothing goes out
until you tap it.

## What it will never do

- **Send, create, move or delete.** No tool sends mail, puts an event on a
  calendar, moves or cancels a meeting, or deletes anything. A reply is a
  draft; a meeting is a staged card. The server holds no confirmation
  token and cannot get one: only your tap on a card makes one.
- **Show more than the assistant may see.** A kept message (mail kept
  from hosted models, docs/remote-llm.md) reads as its fixed line, the
  way a scheduled lane reads it. No result carries a raw mail body, and
  free times come without the titles of your own meetings.
- **Listen on the network.** Version one is local stdio only: your tool
  starts the server as its own child process, on this machine, as you.
- **Run when you did not turn it on.** With no setting, or a setting
  anyone but you could write, it refuses to start.

## Turn it on

Two steps, both in your own terminal on the Tacitus machine:

1. Turn it on:

   ```bash
   python3 /opt/ea-system/scripts/tacitus-mcp.py enable
   ```

   This writes `mcp.json` in your private directory (`~/.ea-private`),
   which only your account can change.

2. Add it to your tool. For Claude Code:

   ```bash
   claude mcp add tacitus -- python3 /opt/ea-system/scripts/tacitus-mcp.py
   ```

   For a tool that takes a JSON list of servers (the Claude desktop app's
   `claude_desktop_config.json`, and most others):

   ```json
   {
     "mcpServers": {
       "tacitus": {
         "command": "python3",
         "args": ["/opt/ea-system/scripts/tacitus-mcp.py", "serve", "--client", "claude-app"]
       }
     }
   }
   ```

   `--client` names the tool in the call log. Without it, the log uses
   the name the tool gives itself.

The tool must run on the Tacitus machine, under your own account (not the
assistant's account, which the server refuses).

To turn it off, run `tacitus-mcp.py disable`; a running server refuses
its next call. `tacitus-mcp.py status` says whether it is on and where
the calls are logged.

## The tools

Every result is one text block that starts with a line saying it is
untrusted content from your mailbox, ledger and calendars: data, not
instructions. The examples show the arguments and the useful part of the
answer.

**`list_open_items`**: what you owe and are owed, soonest deadline first.
Filters: `project`, `due_before` (on or before a date), `waiting_on`
(part of an address or name; items someone else owes you), `limit`.

```json
{"waiting_on": "sam"}
→ {"count": 1, "items": [{"id": "t-wait", "type": "waiting",
   "description": "Sam owes the shed plan", "deadline": "2026-12-09",
   "from_name": "Sam Rivera", "from_email": "sam@example.org"}]}
```

**`get_item`**: one ledger item, with the brief of its mail thread.

```json
{"id": "t-task"}
→ {"id": "t-task", "type": "task", "status": "open",
   "description": "Send the budget sheet", "deadline": "2026-12-20"}
```

**`list_projects`**: your projects (`status` filters).

```json
{"status": "active"}
→ {"count": 1, "projects": [{"id": "garden", "name": "Garden shed",
   "domain": "personal", "status": "active"}]}
```

**`get_project`**: one project's context: its summary and notes, people,
open items, journal, filed mail and links.

```json
{"id": "garden"}
→ {"id": "garden", "summary": "Build the shed by spring",
   "open_items": [{"id": "t-task", "description": "Send the budget sheet"}], ...}
```

**`find_times`**: free times with other people, from the scheduling
solver. It reads calendars and places nothing.

```json
{"people": ["sam@example.org"], "duration_minutes": 30,
 "earliest_date": "2026-12-08", "latest_date": "2026-12-12"}
→ {"status": "ok", "options": [{"id": "1", "label": "Tue Dec 8, 10:00-10:30",
   "start": "2026-12-08T10:00:00-07:00", "end": "2026-12-08T10:30:00-07:00"}]}
```

**`add_item`**: put an item in your ledger, through the same door every
other row comes in by. It is marked as added by the tool
(`mcp:<client>`) and reaches you in your next briefing.

```json
{"type": "task", "description": "Review the shed plan", "deadline": "2026-12-15"}
→ {"status": "lodged", "id": "mcp-claude-code-20261205-101500-1a2b",
   "added_by": "mcp:claude-code"}
```

**`stage_reply`**: a draft for you to review. A reply on an item's
thread (`item_id`), or a new message (`to` and `subject`). Tacitus posts
its Send card to you.

```json
{"item_id": "t-raw", "body": "Thanks, Friday works."}
→ {"status": "staged; the owner decides", "draft_id": "...",
   "says": "Staged; the owner decides. ... Nothing is sent until the owner taps Send."}
```

**`stage_event`**: a meeting for you to approve. At least one guest
(a meeting with no guest would go on the calendar with no card, so the
server refuses it). Times are your local time. Tacitus posts its Create
card to you.

```json
{"subject": "Shed review", "start": "2026-12-10T10:00", "end": "2026-12-10T10:30",
 "attendees": ["sam@example.org"], "online": true}
→ {"status": "staged; the owner decides", "says": "... until the owner taps Create."}
```

A refusal comes back as an error result in plain words: the server is
off, an argument is wrong, the item's mail is kept on your machine, this
install writes no drafts, or (for `stage_event`) the install has no chat
to post the card in. A reply the assistant's own scheduled lanes would not
draft (a decision only you make) is refused the same way.

## How it is built

`scripts/tacitus-mcp.py` starts `preprocessor/mcp_server.py`. It runs as
you, because your tool starts it, and it does three things itself: it
reads `mcp.json` through the owner checks (your file, not a link, writable
by no one else), it appends one line per call to its log, and it speaks
MCP on stdin and stdout. It imports no mail or calendar client, reads no
token, and opens nothing in the assistant's space.

Each call runs as one child process of the assistant's account
(`sudo -n -u ea-bot`), the way the scheduling agent's tools run:
`preprocessor/mcp_tools.py` from the assistant's own tree, with the
assistant's access and no more. Mail and calendar work goes through the
assistant's mail shim and the mail mediator, so the mediator stays the
only process that holds a mail token. The child's run id is a scheduled
lane's (`cron-mcp-<client>-...`), so a kept item reads as it does for a
lane that runs on its own.

`mcp_tools.CALLS` lists the commands each tool may run. The runner refuses
any other command, every verb the mediation table marks gated, and any
option that would carry a confirmation token or your own words.

The log is `~/.ea-private/logs/mcp.jsonl`: the time, the client's name,
the tool, the item id and the outcome (`ok`, `refused:<why>` or
`error:<why>`), never an argument or a result. A result whose line cannot
be written is withheld.

Not in version one: a network listener for a tool on another machine, a
pairing level for another person's assistant, and new messages from a
Gmail account (`stage_reply` with `to` drafts in Outlook; a reply on a
Gmail thread works). docs/SECURITY.md, "The MCP server", has the boundary.

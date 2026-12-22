# Meeting transcripts from a watched folder

You finish a meeting, and the transcript lands in a folder: a browser's
downloads after Zoom's "Download transcript", a recorder app's own folder,
a synced cloud folder. Tacitus watches the folders you name. For each new
meeting transcript it posts one line in the main conversation:

> Sensor review, from 2:00 to 2:45 PM today: a transcript of about 45
> minutes, two speakers.

with **Import** and **Skip**. Import files what the meeting decided and
who took on what, under the right project. Skip leaves it. Several
transcripts from one day come as one card with a list. A setting imports
them with no question.

Code: `preprocessor/transcript_watch.py` (the owner's pass, the press, the
settings), `preprocessor/transcript_offer.py` (the wording, the offers the
assistant reads, the hand-off to the filing step),
`preprocessor/transcript_formats.py` (the parsers). The assistant's guide
is `docs/ea/transcripts.md`.

## Core, not a plugin

A capability for one person, one institution or one service is a plugin
(CONTRIBUTING.md). A watched folder is none of these: any recorder that
writes a file works, and the parser table is the place a new recorder
goes. It feeds a core step (the filing of a dropped file, which records a
meeting's decisions and to-dos) and uses core reads (the calendar match). And it reads the
owner's own folders, so it must run as the owner: as a plugin that is an
owner-zone plugin, which a person installs with `ea-plugin.py install`,
capability consent and cron lines, the heaviest install the system has.
In core it costs nothing until a folder is named: with no folder the pass
returns at once, and no prompt grows (the guide loads only when a message
or a thread is about transcripts).

The one-service part is a plugin: a Zoom account source, which needs an
app token the institution may not allow. Its design is at the end of this
page.

## The flow, and where the boundary is

1. **The folder list is the owner's.** `<private_dir>/transcripts.json`
   holds the folders and the automatic-import setting. The resident cannot
   read or write it. A change comes from the owner's shell, the Settings
   page (Meeting transcripts, applied in the bot's process), or the owner's own words in chat: a chat turn
   runs `transcript_watch.py add-folder --path ... --quote "..."`, which in
   a resident process only stages the change (`owner_staged.py`). After
   the turn the bot applies it as the owner when the quote is the owner's
   own words in the message he typed and names the folder (its path, or
   its last part: "my Zoom folder"). The reply then says what was saved.
2. **Which folders.** Never `/`, the home folder or a folder above it, a
   hidden folder, a system folder, the resident's space, the owner's
   private folder, or a macOS folder of private app data (Keychains, Mail,
   Messages and the like). The check runs when a folder is added and again
   at every pass.
3. **The pass runs as the owner.** It lists each folder and its
   subfolders two levels deep without following a link or entering a
   hidden folder, and reads a file through directory descriptors opened
   without following a link at any level below the folder. It reads only
   files whose name may be a transcript's.
4. **Stable files only.** A file is taken once its modification time and
   its change time are both a minute old, so a file still being written,
   or just renamed into place by a browser or a sync client, waits for the
   next pass.
5. **Once only.** The seen index (`<private_dir>/transcript-watch.json`)
   keeps each path with its size, modification time and SHA-256, and each
   content hash. A path with the same size and time is not read again;
   content seen under any path is never offered again (a second download
   of the same file, a file you skipped). A folder's first pass records the
   files older than a day as there before and offers none of them.
6. **Only a transcript crosses.** A file that reads as a meeting
   transcript (below) is copied, with the resident's own access
   (`resident_io`), into `<EA_DIR>/uploads/transcripts/<offer id>/`, with
   its turns in one shape beside it (`turns.json`) and, for a form that is
   not cues, a WebVTT rendering of the same turns (the file the filing
   reads). That copy, and the
   offer in `uploads/transcripts/offers.json`, are all the resident ever
   gets from the folder. The resident never reads the folder, and the
   index it reads names no owner path.
7. **The offer.** The pass matches the calendar event at the transcript's
   time (the owner's calendar read), then offers each day's new
   transcripts as one batch: a card the bot posts in the main
   conversation. On an install with no bot step (below, "Running the
   pass"), the same offer comes as a plain post that you answer in words
   ("import", "skip the second one"). With automatic import on, the bot
   posts one line as its own conversation and files each transcript under
   it; that line and the filing's receipt are all you see.
8. **The press runs in the bot's process.** Import files each transcript
   exactly as a file dropped in the chat is filed (below, "The filing
   step"): read as the resident, matched to its project, recorded, a
   receipt in the card's thread, and a turn that journals its decisions
   and adds its to-dos. Skip empties the assistant's copy, its turns and
   its rendering, and records the skip.

The card's buttons carry the batch and offer ids, never a ledger row's id.
Offer ids (`tr` and ten hex characters) have no hyphen, so the web chat
never reads one as a ledger id in the thread's text.

## What counts as a transcript

By name: an extension the parser table knows (`.vtt`, `.srt`, `.txt`,
`.md`, `.markdown`, `.json`); not hidden; not a download or a write in
progress (`.part`, `.crdownload`, `.download`, `.tmp`, `~$...`); not a
chat log by name (`chat` as a word, as in Zoom's `meeting_saved_chat.txt`);
from 120 bytes to 5 MB.

By content: a parser reads it into at least four turns with at least two
named speakers who take turns; or, for a timed caption file that names
nobody (`.vtt`, `.srt`), at least six cues over at least two minutes. A
chat log (`10:02:11 From Ana to Everyone:`), meeting notes with labels
(`Agenda:`, `Action items:`) and a one-speaker dictation are not
transcripts. So a downloads folder is safe to name: nothing else in it
reaches the assistant.

## Formats

Each parser gives turns of (speaker, start, end, text), times in seconds
from the start of the recording.

| Form | Extension | What it reads |
|---|---|---|
| `webvtt` | `.vtt` | WEBVTT cues; the speaker from `<v Name>` or a `Name: ` prefix (Zoom's cloud transcript, `GMT20261204-210012_Recording.transcript.vtt`) |
| `srt` | `.srt` | numbered SubRip cues; a `Name: ` or `[Name]` prefix |
| `bracket_header` | `.txt`, `.md` | `[Name] 14:02:11` on its own line, the words below (Zoom's saved captions, `meeting_saved_closed_caption.txt`); clock times give the meeting's time of day |
| `name_time` | `.txt`, `.md` | `Name  00:03` or `Name (0:03)` on its own line, the words below (Otter's export and Zoom's web transcript download); a Markdown heading or bold name reads the same |
| `inline` | `.txt`, `.md` | one turn per line: `Speaker 1: words`, `[00:01:02] Name: words`, `Name (00:01): words`, `**Name:** words`; a line that starts no turn continues the one before |
| `json_segments` | `.json` | a list of segments at the top or under `segments`, `utterances`, `transcript` and the like, each with the words, the speaker and the times (seconds, `start_ms`, or `00:01:02.5`) |

The meeting's time comes from a time in the file's or its folder's name
(Zoom's `GMT20261204-210012` in UTC, `2026-12-04 14.00.12` in local time,
a recorder's epoch seconds), else from the transcript's own clock times on
the file's day, else from the calendar event that ended in the hours
before the file was saved, else from the file's saved time.

Recorder apps differ, and not every app documents its files. SuperWhisper,
for one, does not publish the layout of its recordings folder
(`~/superwhisper/recordings`, or `~/Documents/superwhisper/recordings` on
older installs); the generic `json_segments` and `inline` forms cover the
shapes it may write. When a real file does not read, add its form.

### Adding a form

1. Write a function in `preprocessor/transcript_formats.py` that reads the
   app's text into a list of `Turn`s and returns `[]` for a text it does
   not read. The helpers do the common work: `seconds()` reads a time
   stamp, `name_like()` tells a speaker's name from a label of notes, and
   `merge()` joins one speaker's consecutive cues.
2. Register it: `register(Parser("myapp", (".txt",), parse_myapp))`, which
   puts it first, before the generic forms. Give `timed=True` when its
   cues carry times and may name nobody, and `may_be_clock=True` when its
   time stamps may be times of day.
3. Add a made-up sample to `tests/fixtures/transcripts/` and a test to
   `tests/test_transcript_formats.py`.

`python3 preprocessor/transcript_formats.py detect <file>` says whether a
file reads as a transcript, and why not.

## Settings

| Setting | Where | Default |
|---|---|---|
| The watched folders (up to ten) | `<private_dir>/transcripts.json`, `folders` | none |
| Import with no question | `<private_dir>/transcripts.json`, `auto_import` | off |

**In chat.** Ask "watch my transcripts folder", or say where your
transcripts go. The assistant asks one question, "Do you keep meeting
transcripts in a folder? Which one?", and stages the folder on your
answer. First-run setup does not ask it.

**In your shell, as yourself:**

```
python3 preprocessor/transcript_watch.py add-folder --path ~/Documents/Zoom
python3 preprocessor/transcript_watch.py remove-folder --path ~/Documents/Zoom
python3 preprocessor/transcript_watch.py auto --enabled on
python3 preprocessor/transcript_watch.py status
python3 preprocessor/transcript_watch.py tick --dry-run
```

**On the Settings page.** Settings, Meeting transcripts: one row with the
folders named so far (each with its problem, such as the macOS
permission, and Remove), a field to add one by its full path, and the
choice Ask me first or Import at once. Each change is one save to
`/api/settings/transcripts`, which only the owner's own web chat may send
(never a relayed request; the row is hidden in a copy reached through the
relay). The bot's process applies it as the owner's shell would
(`transcript_watch.WebSettings`: `add_folder`, `remove_folder` and
`set_auto` with `how="settings"`), with the same folder checks, and a
refusal shows its one plain sentence under the row. A resident process
that calls those functions is refused, so a chat turn still only stages a
change. Home's Settings page registers the row's page beside it
(`home_screen.HomeSettings`).

The resident reads its copy of the list and the setting in
`<EA_DIR>/state/transcript-folders.json`, which the owner's process
rewrites after each change.

**Places to name.** On a Mac: Zoom's local recordings in `~/Documents/Zoom`
(each meeting a folder with `meeting_saved_closed_caption.txt` when you
saved captions); a browser's downloads in `~/Downloads`; SuperWhisper in
`~/superwhisper/recordings`; iCloud Drive in `~/Library/Mobile
Documents/com~apple~CloudDocs/<folder>`; Google Drive in
`~/Library/CloudStorage/GoogleDrive-<account>/My Drive/<folder>`. On
Linux: `~/Downloads`, `~/Documents/Zoom`, or a synced folder such as
`~/Dropbox/<folder>`.

### macOS privacy permission

macOS guards Documents, Downloads, Desktop and iCloud Drive. A program
reads them only with the owner's permission in System Settings, Privacy &
Security: Full Disk Access, or Files and Folders. The program is the one
that runs the pass: the bot's Python (the path the problem line names),
or `/usr/sbin/cron` on an install that runs the pass from cron. A pass
that is refused posts one line naming the program, once, and `status`
shows it. A folder
right in your home (`~/superwhisper/recordings`) needs no permission. A
cloud folder's files may be placeholders that download when the pass reads
them. Linux has no such permission.

## Running the pass

The bot runs it. Each minute the bot's event sweeper calls
`transcripts_tick()` (`preprocessor/chatbot/transcripts.py`), which runs
`transcript_watch.bot_tick()` in a worker of its own: it notes the bot is
up, runs one pass when a folder is named, and hands back the cards and
automatic imports to post. A pass still running when the next minute
comes (a slow network drive, a cloud folder's placeholders downloading)
is left to finish, and that minute starts none, so a folder never holds
the sweeper. With no folder named the pass returns at once: nothing is
read and nothing is posted.

Owner steps: name the folder, in chat or by the shell command above.
Nothing else. On a Mac, a folder in Documents, Downloads, Desktop or
iCloud Drive needs one privacy permission for the bot's Python (above).

An install with no chat bot running the minute step can run the pass from
cron instead; its offers then come as plain posts, answered in words, and
an automatic import's line says where the copy is:

```
1-59/2 * * * *  python3 /opt/ea-system/preprocessor/transcript_watch.py tick >> ~/.ea-private/logs/transcript-watch.log 2>&1
```

A cron line kept on an install whose bot runs the step does no harm: the
passes take one lock, and while the bot's step is seen (within five
minutes) a cron pass stages its cards and automatic imports for the bot,
which posts and files them as its own.

## The bot's hook

The bot's side is one part, `preprocessor/chatbot/transcripts.py`, bound
by `ea-chat-bot.py` (docs/dev/bot-split.md, How a part is wired):

1. **The minute step.** `transcripts_tick()`, the first line of each turn
   of the event sweeper's loop (`_pending_events_poller`, the loop that
   also posts a staged deferred send), starts the pass in a worker unless
   one still runs. Each post it hands back:
   - `kind` `card`: a `ConfirmationCard` of kind `transcript` with the
     post's title, fields, lines, Import and Skip, `block_id`
     `transcript_<batch>` and the plain post as its fallback text, posted
     in the main conversation as a conversation of its own.
   - `kind` `file` (automatic import): its line posted as a new
     conversation in the main channel, then `transcript_watch.act(value,
     "import", channel=, thread_ts=<that conversation>, how="auto")`,
     whose result is handled as a press's.

   A post the chat does not take (an outage, a 5xx) is staged again for
   the next minute, three tries in all (`transcript_watch.restage_post`):
   its file is in the seen index and is never offered again, so a post
   dropped there would be an offer lost.
2. **The buttons.** `@app.action("transcript_import")` and
   `@app.action("transcript_skip")` check the owner (`_verify_button_user`)
   and claim the card once (`_claim_plugin_card`, the guard the publish
   card uses), then `transcripts_press`: Import first shows "Importing…",
   and in a worker `transcript_watch.act(value, "import"|"skip",
   channel=ev.card.channel, thread_ts=ev.card.thread_key or ev.card.id)`.
   The buttons give way to `res["status"]`; `res["message"]` (what did not
   file) goes in the card's thread; files handed back as uploads (no
   filing step in the process) get a turn in the card's thread with
   `transcript_watch.upload_turn_text`. A card value carries the batch and
   offer ids only. There is no age limit on the card, as there is on a
   Send card: the offer's state is in the seen index, which the press
   reads again, and a refused old card would leave a file that is never
   offered again.
3. **The allowlist.** The chat lane's tools
   (`preprocessor/chatbot/turn_prompt.py`, `_BASH_ONLY_TOOLS`) grant
   `transcript_offer.py *` and `transcript_watch.py add-folder *`,
   `remove-folder *`, `auto *` and `status*`, so a chat turn can answer a
   plain post and stage a folder. Not `tick`: the pass runs as the owner.

The kind `transcript` is named "Meeting transcript" on its card's Home item
(`botcore/botcore/chat/action_requests.py`).

## The filing step

An imported transcript is filed the way a file dropped in the chat with no
conversation chosen is filed (the bot's file-drop part,
`preprocessor/chatbot/file_drop.py`, and `preprocessor/file_intake.py`):
the part reads it as the resident (`file_intake.inspect_file`), matches
its project (`file_intake.match`, which files only a clear match and else
asks), records it in the project store, posts its receipt card (filed, with
Wrong project; or which project), and gives a transcript one turn that
journals the decisions, adds the to-dos, and ties the calendar event to
the file. One receipt, one record and one turn, whether the file was
dropped or came from the folder.

`transcript_offer.hand_to_intake(offer, place)` makes the hand-off, in the
bot's process only, through one function of the part:

```
file_drop.filedrop_file(channel, thread_ts, local, name, typed="")
```

the body of `_filedrop_one` after its download: `local` is a file already
in the uploads. `_filedrop_one` downloads, then calls it. What this side
passes:

- `local`: the file the part reads. A `.vtt` or `.srt` goes as it is; any
  other form goes as a WebVTT rendering of the same turns beside the copy
  (`transcript_formats.as_webvtt`), because `file_intake.inspect` reads a
  JSON segment list or a `Speaker 1:` file with no time stamps as a
  document. The rendering is named after the meeting's start in Zoom's
  form (`GMT20261204-210012_<name>.vtt`) when the start is known, which
  `file_intake.meeting_hint` reads.
- `typed`: the matched calendar event's subject, read by the project match
  as the words a drop carries.
- `channel`, `thread_ts`: the card's conversation for a press; the
  conversation the bot opened for an automatic import.

The detection before the copy stays this side's
(`transcript_formats.detect`): it must run on the owner's file before
anything crosses, where `file_intake.inspect_file` reads only files in the
EA's tree, and it gives the offer its times, speakers and the JSON and
Markdown forms.

Where the part is not loaded and bound (a cron pass on an install with no
bot step, a resident turn answering a plain post), the import is an
ordinary upload: the cron pass's line says where the copy is, and a
resident turn reads the file and files what it finds itself
(`docs/ea/transcripts.md`).

## Later: a Zoom account source (design note)

Not built. This is what a source that reads your own Zoom cloud
recordings would need, so you can ask your institution a precise question.

**What it reads.** "List all recordings" (`GET /users/me/recordings`,
with `me` for a user-level app) returns each cloud recording's files; a
transcript is the file with `file_type` `TRANSCRIPT`, in VTT, the form the
`webvtt` parser reads. "Get meeting recordings" (`GET
/meetings/{meetingId}/recordings`) lists one meeting's files. A file's
`download_url` takes the user's OAuth access token as a Bearer header and
may redirect ([Meetings API](https://developers.zoom.us/docs/api/meetings/)).
Only cloud recordings have a transcript in the API: a local recording's
transcript is not there
([forum answer](https://devforum.zoom.us/t/cloud-transcript-available-but-unable-through-api/118125)),
so the watched folder stays the path for those. Cloud recording needs a
paid plan and the audio transcript setting on.

**Scopes, read only** ([granular scopes](https://developers.zoom.us/docs/integrations/oauth-scopes-granular/)):

| Call | Scope |
|---|---|
| List all recordings | `cloud_recording:read:list_user_recordings` |
| Get meeting recordings | `cloud_recording:read:list_recording_files` |
| Get a meeting transcript, if wanted | `cloud_recording:read:meeting_transcript` |

The classic scope that covers the first two is `recording:read`.

**App type.** A user-managed General app (OAuth, the authorization code
flow): each user adds it and signs in, and it can reach only that user's
own content. An app has user-level or admin-level scopes, never both
([app management](https://developers.zoom.us/docs/build-flow/basic-info/app-mgmt/)).
A Server-to-Server OAuth app is the wrong fit: an account admin creates
it, it skips the user's sign-in, and it reaches the whole account
([Server-to-Server OAuth](https://developers.zoom.us/docs/internal-apps/s2s-oauth/)).

**No webhook.** Zoom's `recording.transcript_completed` event says when a
transcript is ready, and its download link lasts 24 hours
([Meetings webhooks](https://developers.zoom.us/docs/api/meetings/events/)).
A webhook needs a public HTTPS endpoint, and this install keeps its
services on the tailnet, so the source polls instead: every few minutes,
`GET /users/me/recordings?from=<yesterday>`, and each new TRANSCRIPT file
into the same offer step as a watched file, with `source` `zoom`.

**Where the token lives.** With the owner-side key holder, never with the
resident, as the mail tokens are (docs/security-model.md, "Token custody"): the
app's client secret and the refresh token in the owner-private directory
at mode 0600, the poll and the download in an owner process, and only the
transcript's copy crossing into `uploads/transcripts/`, as from a folder.
It is one service, so it is an owner-zone plugin (docs/plugins.md): an
owner cron hook for the poll and the secrets for the token, which the
owner accepts at install.

**The question for your institution.** Zoom lets an account's admins
require their approval before a user adds an app; a multi-user account
that has not opened the Marketplace has this on, with a separate switch
for development apps
([Marketplace permissions](https://support.zoom.com/hc/en/article?id=zm_kb&sysparm_article=KB0089123)).
So ask:

> May I create and add a user-managed Zoom General app (OAuth) in my own
> account, for my own use, with the read-only scopes
> `cloud_recording:read:list_user_recordings` and
> `cloud_recording:read:list_recording_files`? It reads only my own cloud
> recordings' transcript files. It manages no meeting or user and uses no
> webhook. If development apps need approval, would you approve this one?
> And is cloud recording with the audio transcript on for my account?

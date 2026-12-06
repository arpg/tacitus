# Changelog

Versions restart at the public release: `v0.1.0` is the first public
commit. The sections from `v1.2.0` down are the history of the private
repository that preceded it.

## Unreleased

- **The doctor says when a mail or calendar setting names a source
  Tacitus cannot read yet.** Mail and calendars come only through
  Microsoft 365 today. `mail.backend` set to `gmail` or `macos`, or
  `calendar.backend` set to `google` or `macos`, is now a FAIL that says
  so, and the Microsoft sign-in is checked on every install. Nothing
  changes for an Outlook install: intake takes its mail and calendar
  client from one place (`preprocessor/accounts.py`), the first step
  toward Gmail and Mac accounts.
- **"Done", "cancel", "send it" and "try again" get an answer at once.**
  In the web chat, when your whole message is one of a few such phrases
  and the conversation gives it one meaning, Tacitus answers in code with
  no model turn: "done" closes the conversation's one open item as its
  Done button does, with Not done on the line; "cancel" presses Cancel on
  its one card; "send it" points at the card that waits for your tap and
  presses nothing; "try again" runs your last message again after a
  failed turn. Anything else goes to the model as before. The web block's
  `quick_answers: false` in `chat.json` turns it off.
- **A Send card can come in the conversation where you asked.** Settings,
  Home, Where you answer has a third choice, In the conversation: a Send,
  Create, Reschedule, Delete, Publish or Schedule card you ask for in a
  conversation comes under the reply there and changes in place, with no
  pointer and no second line; Action requests and Home link to it. A new
  install starts with it; an install from before keeps its cards in
  Action requests until you pick it.
Each change since the last version is a file in `changelog.d/`;
`python3 scripts/changelog_fragments.py list` prints them, newest first.

The entries below came before `changelog.d/`; the next version's fold
moves them with the files.

- **One confirmation covers the day's sends.** With a passkey for Send,
  the first send of the day asks your device to confirm it is you; the
  sends after it, from the same device, do not ask for 12 hours. The
  permission is kept on your phone and not on the computer, so a program
  on the computer still cannot send. A scheduled send always asks.
  `sudo bash deploy/enable-graph-gate.sh --pass-hours N` changes the
  hours; 0 asks at every send.
- **A file can go by email with no message text.** When you ask for a
  file sent with no words, Tacitus makes the draft with `create-draft
  --no-body` and attaches the file; the Send card says "No message text"
  and names the file. Send still refuses a message with no text and no
  file, and a reply still needs words.
- **The install steps use the product's name.** The steps setup lists,
  the root step's lines and the installer name the assistant from the
  brand, and the installer checks the brand's name with the app's own
  rule (a name with an accented letter now shows too).
- **Setup asks about eight questions first.** The setup page and
  `user_init.py` ask the mode and the notice, your name and work address,
  your time zone, the chat and how Outlook signs in. The other questions
  keep their defaults and say where they are asked later: in the first
  week, at first use, or when you ask. "More questions" (or
  `user_init.py --all`) shows the full list.
- **One root step on Linux.** `sudo bash deploy/apply-host.sh` now does
  every install step that needs your password: the service account, its
  Claude login, the web chat's address on your tailnet, the hardening
  and the scheduled jobs, then the audit's root scripts. It shows every
  value on one screen first and runs only what is missing. A new
  `assistant` install has seven steps of yours, not twelve.
- **The installer takes Codex in place of Claude Code.** With Codex on
  the machine and no Claude Code, `./install.sh` installs no Claude Code,
  says setup will use Codex, and opens the setup page in your browser.
  With both, `--harness codex` (or `EA_HARNESS=codex`) picks Codex. The
  pick is recorded, and setup's "Claude or Codex" question starts from it.
- **A room's name stays in its header on a folded phone.** In a narrow
  list a room's name broke one letter to a line and ran down over the
  list. It now takes two lines at most, and where the list sits beside
  the conversation at 300px the button says New, so the name has room.
- **Home says how closing went last week.** The first time you open Home
  in a new week, "Since you last checked in" starts with one line, such
  as "Last week 31 of 40 finished items closed without you having to tell
  Tacitus, 9 of them with a yes on a card, and 2 came back." It is
  counted in code from what Tacitus already records; no model reads
  anything for it. `closure_scorecard.py weeks` prints the weeks behind
  it, and every new to-do now records how it will close.
- **Chat turns carry less, and each turn records what it carried.** Guides
  and skills load on whole words ("newsletter" no longer loads the letter
  skill, "remove my name" no longer starts a scheduling turn), the main
  prompt stops restating two rules of CLAUDE.md, and `python3
  preprocessor/prompt_size.py report` shows each lane's prompt bytes by
  part. An optional setting, `scheduling_digest`, off by default, gives a
  scheduling turn a 6 KB digest of the 39 KB rules (docs/llm-lanes.md).
- **No more "Send all" card.** Each draft keeps its own Send card, and no
  card offers to send several at once. A "Send all" card already on your
  screen sends nothing when pressed.
- **"Calendar protection changed" is no longer a post.** The routine
  changes to your protected calendar holds go to the reconciler's log. A
  change that failed shows on the status light as "A scheduled job
  failed" for a day.
- **Replies name a draft by who it goes to and its subject.** Tacitus is
  told not to show you draft ids, message ids or the names of its own
  tools. The line under a reply that names the model, the time and the
  plan's use, and the scheduling tool lines, still show only while
  Settings, "Show agent and model details" is on (off for a new install).
- **No message twice in a row.** When Tacitus is about to post, in the
  same conversation, the exact words it posted there in the last 15
  minutes, and you have not written since, the second copy is left out.
  Cards and files always arrive.
- **A file Tacitus names arrives with the reply, however old it is.** A
  PDF, Office file, CSV, image or zip named by its full path comes
  attached even when an earlier turn wrote it, and a name with spaces is
  seen too. The size limit (10 MB) and the types stay as they were.
- **Failures in plain words.** A draft that Outlook does not find at
  first is read again a few seconds later before its Send card gives up.
  When something still fails, you get one line that says what failed and
  what to do, never a web address or an id.
- **The setup and the chat call the assistant by its name.** The setup
  page, the first-week questions, the chat's notices, the phone push
  titles and the install scripts said "the EA"; they now say Tacitus, or
  the name your brand gives the assistant. The Autonomy screen says "in
  the chat", and each level reads "ask first", "do it and tell me" or
  "do it quietly".
- **The installer says what it is and what is yours to do.** `./install.sh`
  opens with the TACITVS inscription and the name of what it sets up. It
  says in plain words what the computer already has and what is missing,
  with the command for each; before each step, what it does and that it
  needs no password; and at the end, what happens next. After the check it
  counts the steps that are yours in your mode and how many ask for your
  password, from the one list the setup page, docs/INSTALL.md and setup now
  read (`scripts/install/owner_steps.py`). On Linux, setup and the setup
  page now give you the remaining root steps (`deploy/apply-host.sh`), as
  docs/INSTALL.md already did. The health check and the setup headings
  name the product.
- **The name, explained.** The README and the short tour now say why
  it is called Tacitus: the Latin word for silent, and the historian who
  kept the record *sine ira et studio*, without anger or favour. The tour
  sets the wordmark in inscription capitals, closes with the engraving
  and the motto, and calls your tap what it is: the seal on the letter.
- **Each new email is read once.** Two background checks that start in
  the same minute no longer both ask your own model about the same new
  email, so they cannot keep two different summaries of it.
- **A background job that keeps failing shows on the status light.** A
  scheduled check that fails three times in a row turns the light, with
  the job's name in plain words; its next good run clears it.
- **No work on reports nobody sees.** With debug mode off, the reports
  only debug mode shows are no longer put together, and a test of
  Tacitus's answers that keeps failing goes to the status light instead.
- **The nightly look at your open items reads only what changed.** A
  project with no new mail, no change to its items and nothing you sent
  since the last look is skipped, so far fewer AI calls each night.
- **Logs stop growing without end.** A daily step packs old run logs
  into one archive a month and trims large logs, and the closure check
  writes each near miss once instead of on every run.
- **Scheduled jobs start a few minutes apart.** New installs no longer
  start most jobs on the hour, when Outlook limits a burst of reads.
  Existing installs can run setup again to take the new times; this is
  optional.
- **A draft you send from Outlook or Gmail settles its card by itself.**
  Send a draft from your mail program, or delete it there, and its Send
  card says so within about a minute, with the same effect on your list as
  the Send button. The card no longer has a "Done: I sent it" button where
  Tacitus can see the send. A record of each send keeps no text, only
  numbers: how the draft went out, and whether you changed its words
  first (`send_record.py report`).
- **Your other AI tools can work with Tacitus (optional, off by
  default).** Run `tacitus-mcp.py enable`, then add it to Claude Code or
  the Claude app as an MCP server. A tool on this machine can then read
  what you owe and are owed, a project's context and free times, add an
  item to your ledger, and hand you a draft or a meeting as the usual
  card. It sends nothing, and it listens on no network port. See
  docs/mcp.md.
- **The daily web check tells you what it found.** A check that found
  requests to look at (a blocked fetch, a long or encoded address, an
  unusual number of requests) now reaches you: the status light shows "Web
  requests to check" until you tap Got it. Before, it posted only with
  Debug mode on. The weather requests for the sky and Google's font files
  no longer count as findings.
- **A passkey for Send (with the Graph gate).** Settings, "Passkey for
  Send" makes a passkey on your phone or computer; one command with sudo
  turns it on. After that, each send asks the device to confirm it is you
  (a face, a finger, the device's code), and the gate checks the device's
  signature before the mail leaves. A process on your computer can no
  longer send by writing a confirmation. See docs/SECURITY.md, "The
  owner's passkey".
- **A product can give Tacitus its own name.** An install's brand (the
  product's name, the assistant's name, "Powered by Tacitus") sets the
  app's title and Home Screen name, the label on the assistant's
  messages, Ask and every line that names it. With no brand set, nothing
  changes. See docs/brand.md.
- **The urgent-mail check keeps running, and the weekly tip comes.** The
  check for urgent mail stopped, with no alert, on an email that a word
  like "urgent" marked urgent, so that email got no alert. The weekly
  tip waited while an onboarding question stayed open, and an open
  question comes back each morning; now only the morning a question is
  new holds the tip back.
- **The Graph gate (optional, Linux).** `sudo bash
  deploy/enable-graph-gate.sh` moves the Microsoft sign-in to a user of
  its own. After that no process of yours holds a Microsoft token: each
  request goes through a small gate that checks it against a fixed list,
  keeps a record you cannot change, and limits how many sends an hour.
  A deploy needs no sudo; only a change to the gate does. It starts in
  observe mode. See docs/SECURITY.md, "The Graph gate".
- **A project and its room keep one name.** Rename a project room from
  the room menu, and the project takes the new name too. Ask Tacitus in
  chat to rename a project, and it renames the project and its room
  together, then says so in one line. A name another room already has
  changes nothing, and Tacitus says why. The old name still finds the
  project. The first post in a project room shows the project's name
  only.
- **After work, Home shows a short list.** Once your working hours end,
  on weekends and on days off, Home shows only what takes a minute or two
  on your phone: a Send to glance at, a meeting to create, a "Looks done"
  to check, a short answer. Anything that cannot wait stays too. The
  smallest come first. Everything else waits for the morning, folded at
  the bottom of Home and one tap away; nothing is snoozed or changed.
  Tonight's heading, the greeting and a line about tomorrow's first
  meeting and first item say what time it is. "Show the whole list" shows
  the day's list for that evening only. The question of the day waits for
  the work day, and what changed and what got done are one line each.
  Your working hours come from the working-hours events on your calendar;
  on a trip they count where you are, so your evening there is your
  evening. Settings, Home, After work turns it off.
- **Home's words follow the clock.** "Coffee first" only in the morning,
  "on your list" instead of "for you today", a heading that says "The rest
  of today" once the day's meetings are over, "yesterday" on a check-in
  from yesterday, ended meetings muted on the calendar, and a view kept
  past its time says when it was last updated and reads Home again.

- **A rule you give Tacitus in chat counts as your own when you said it in
  your own words.** When you tell Tacitus in chat to skip a kind of mail or
  to change a setting, it saves the rule at once and follows it. After its
  answer, it checks your message: if the rule quotes your own words and
  says what it is about, it is marked as yours, and a line under the answer
  says so. Only your own rules let Tacitus close items without asking, and
  in the morning briefing too it closes an item by a rule only once it has
  checked that the rule is yours. A rule Tacitus wrote on its own still
  guides it, but it asks before it closes anything by it. Rules you had
  before keep working as they did.
- **"Soon" means the same everywhere: due by the end of the second working
  day.** Home, a letter or other work on Home, Action requests and the
  local briefing's dates at the top now all call an item soon when it is
  due by the end of the second working day after today. Weekends do not
  count, so on a Friday an item due on Tuesday is soon. Before, Home
  counted 48 hours and the local briefing three calendar days.
- **"It's done" closes on your own words.** When you tell Tacitus in chat
  that something is done, it closes as soon as Tacitus finishes its
  answer, once it finds those words in what you wrote. If it can't find
  them, the item stays on your list as "looks done" for your OK, and one
  line in the conversation says so. "It's not done" works the same way.
  In the morning briefing and other scheduled runs, which have no message
  of yours to check, "you said it's done" becomes a "looks done" item.
  A send closes only the items Tacitus recorded for that draft when it
  was made; anything else it might have finished waits for your OK.
- **Your privacy rules and autonomy tiers change only on your own words.**
  When you tell Tacitus in chat to keep someone's mail away from hosted
  models, to stop keeping it, or to just do a kind of task, the change is
  saved when that turn ends, and a line under the reply says what was
  saved, or why not and how to say it again. It is saved only when the
  words it quotes are in the message you typed and name the person, the
  mail or the task, so a mail, a page or a scheduled run cannot change
  them. The rules now live in your private settings, beside the keep
  list; the ones you had are carried over as they were, and the copies
  in `~/.ea/config` are only copies that Tacitus keeps in step. To stop
  archived mail from closing items, say so in chat. Applicant mail is
  read as a summary once you have written to the person, written in the
  thread or moved their mail back to the inbox yourself; being in a
  project, in the style profiles or on the VIP list no longer counts.

- **Not done means "still open, not now".** Not done on something that
  looks done, or on something Tacitus closed, keeps it open and takes it
  off Left for you at once. It waits in "Open, not now" at the foot of
  Home, one line each, and stays out of the briefings and the reply list.
  It comes back by itself when new mail arrives on it or, when its due
  date was further off as you held it, two days before that date. A tap on a line opens it with its usual choices; a note, a draft,
  Later or Done there brings it back for good.
- **You answer on Home; Action requests holds only what needs your lock.**
  On the web chat a reply that waits, something that looks done, a
  letter, a form, a review or a report, and a "which one was it?"
  question are Home items with the same buttons their cards had (Done
  and Not done for what looks done, with Undo), and nothing of the kind
  comes to Action requests, which keeps Send, Create, Publish and the
  other locked presses. A reply you start from Home says "Drafting the
  reply." and then turns, in the same place, into the way to its Send
  card; it is written in the item's own conversation, which Ask opens. A
  card of those kinds still waiting when this arrives gives way with one
  line, "This is on Home now.", and one notification opens Home where a
  card's used to. Settings, Home, Where you answer: In Action requests
  brings the cards back. Slack is unchanged.
- **One count, one conversation.** With answers on Home, Needs you is part
  of Home: a conversation that waits for your answer is an "Answer needed"
  item (Ask opens it, Done marks it done, with Undo), and the drawer has
  no Needs you entry or count. Edit on a Send card asks for the change in
  the item's own conversation, and the revised draft shows on the same
  card, with no second card and no new conversation.
- **Six words for every button.** The buttons and the lines after a tap
  use six verbs: Send, Draft, Done, Later, Not done and Ask. Close, Mark
  done, Handled and Sent myself are Done (Done: I sent it on a Send
  card, No reply needed for a reply); Still open, Reopen, Needs me and Not
  done yet are Not done; Waiting on someone is Later: waiting on them;
  Open in Ask Tacitus, Ask about it and Answer it are Ask; Draft it and
  Draft a reply are Draft, and Change the letter is Edit the letter (Edit
  changes a draft that exists; Try again retries one that did not start).
  A line after a tap says what happened in the same word ("Done.
  It is off your list.", "Not done. It stays on your list."), and a line
  after a failure says what did not happen and what to do next. Old words
  typed before a card's code still work. A test keeps the words from
  drifting.

- **One item stays in one place.** On the web chat the project rooms get
  no morning or afternoon briefing post: Home lists every item, and a
  room keeps its conversations (`"briefing_rooms": true` in
  remote-llm.json brings the posts back; Slack keeps them). A priority
  email about a conversation that already has a thread in Ask Tacitus
  goes into that thread, and a briefing's hand-off joins the thread of an
  alert that came first, so one mail conversation is one conversation. A
  thread the Scheduling channel works on, or one a briefing found needs
  no reply now, is not also a reply that waits; it comes back when the
  scheduling thread ends with the reply still owed. A hand-off's draft is
  tied to its item, so the reply list never says "no draft yet" beside it.
  The weekly review names each item once, and a room post names each
  thread once. The `briefing_rooms`, `briefing_review` and
  `briefing_audit` settings in remote-llm.json now take effect.

- **A tap on a Home item opens it right there.** The card shows what it
  is, what they asked for, where it stands and what Tacitus would do
  next, then the fuller briefing with its next steps first, then the
  item's own buttons: Draft a reply, Tell Tacitus what to say, Not
  needed, Later (tomorrow, Monday or a date), Start it with Tacitus,
  Done, Waiting on someone, or the answers to a question. A long briefing
  folds to a few lines with Show more. A briefing that comes after you
  open the card goes at the bottom, so no button moves under your thumb.
  A draft keeps you on Home, with a link to where its Send card comes in
  Action requests. Done, Not needed, Waiting and Later say what they did
  and offer Undo for 30 seconds, with the seconds counting down; the item
  leaves the list after that. A line of "So far today" that Tacitus
  closed offers Not done yet. Nothing on Home sends: Send stays in Action
  requests. A list that draws again while you type keeps your words, your
  choice and your place, on Home and in Action requests.
- **A letter someone asks you to write is one case per person.** The
  person's own request and each program's or portal's request mail join
  one case, with a date and a state for each place the letter goes. A
  reply in the thread never closes a letter and never asks "looks done?";
  only the submission, your word or your No closes it. Letter requests
  stay off the Replies card, and no scheduled run drafts a reply to one.
  A new case asks you once: will you write it?
- **A letter you were asked to write is worked to submission.** A new
  request gets one question: will you write it? Yes, Yes and ask for
  materials, or No. Asking for materials never asks for a file the
  request already carried, and says what came with it. The assistant
  drafts the letter from the materials, your earlier letters and your
  notes, and asks you about any fact or rating it cannot back up. It
  makes one copy per place only where a name changes, and checks that
  no other place's name stays in a copy. You read the letter as a PDF
  on your letterhead; it never goes into a chat post or the review
  repository unless you ask. After you approve it, the letter goes out
  by email with your Send button, by a portal upload you confirm, or as
  the link and the file for you. A decline is always yours.
- **A Home item you open explains itself.** Opening an item on Home now
  shows a fuller briefing at once: what happened so far, what is at stake
  and what Tacitus does not know, with two or three next steps as buttons
  (draft a reply that says this, ask them a question, wait until a day,
  mark it done, start on it, hold time on your calendar). Your own model
  writes each item's briefing ahead of time, when its mail or its record
  changes. At each morning briefing and afternoon update, Claude or Codex
  rewrites the briefings for the items on your list, except mail kept on
  your own model. The card adds how long they have waited and your next
  free time when you open it. A sentence Tacitus cannot check against its
  records shows as "Tacitus could not check this." A step never answers a
  choice that is yours, and never sends anything. Continue in a
  conversation opens one named after the item, with the briefing as its
  first message.
- **A letter someone asked you to write is one item, with its dates.**
  The briefings, Home, project rooms and the weekly audit show one line
  per person ("Letter for ...: 3 of 9 submitted. Next due Tue Dec 1: 2
  destinations."), never one line per portal email and never as a reply
  owed. A new request asks once in Action requests: Will you write it?
  Yes, Yes and ask for materials, or No. After that the case has one
  block there with each destination's date and state, and buttons to
  draft the letter, say one was submitted, set a date or decline.
  Reminders come 7 and 3 days before each date, and louder the day
  before, on the day and the day after, until that destination is
  submitted. The pre-send review cannot drop a letter as done after a
  reply.
- **An emailed request can require work instead of an email reply.**
  Recommendation letters, submissions, reports and forms stay out of the
  reply suggestions while their work and deadlines remain open. Old mail
  records are handled too; an acknowledgement does not complete the work.
- **A reply in the web chat no longer ends with the model and the time.**
  The line under each reply that names the model, how long it took and
  how much of the plan it used ("EA · opus: 11s"), and the scheduling
  tools' trace under it, now show only when Settings, "Show agent and
  model details" is on. It is off by default; the text stays as the bot
  wrote it, so turning the switch on shows them on every reply again.
- **New message and New room sit at the top of the menu.** A row under
  the menu's name, above Search, holds New message, which starts a new
  conversation with Tacitus from any place, and New room, which moved up
  from the foot of the menu. The status light stays beside the name.
- **Each room in the web chat menu has a color.** A room is now a card
  outlined in its own color, last in the menu, and the open room has a
  bar in its color beside it and the same outline around its name at the
  top of the list. A new room gets a color at random; a right-click on a
  room (or its menu button, or a long press on a phone) opens its menu,
  which now offers a grid of colors to pick another.
- **A project room's part of the briefing is named by what it holds.**
  Each room's post from the morning briefing or the afternoon update now
  opens with its first item's title in plain words, with "and 2 more"
  when it holds more, and its last line says which briefing it came from.
  It used to open with "Morning briefing" and the date, so five rooms made
  five rows alike in Recent with the project cut off. A room post you have
  not answered stays out of Recent; once you answer it, it shows there
  under that title. The topic that opens in Ask Tacitus when the briefing
  sends items to Claude now names its first item on its first line too.
- **The web chat opens on Home.** Home is a short page that says what
  Tacitus already did today and what is left for you: the requests that
  wait for a tap, the replies you owe and the morning's top items, with a
  ring that shows the split. It finds the next gap in your calendar ("You
  have 50 minutes before your 2:00. That is enough for the 2 replies."),
  lists what changed since you last looked, and greets you with one line
  your own model writes where you have one (a thumbs up or down teaches
  it; Settings, Home picks Breezy, Dry or Facts only). On a trip or on
  vacation it shows only what cannot wait. Each item opens its place: a
  request its block with the Send button, anything else a new
  conversation about it. On the web chat the morning briefing and the
  afternoon update no longer post in Ask Tacitus: Home shows them, and one
  notification says your morning is ready. Settings, Home turns the post
  back on. Slack works as before.
- **Mail you keep from hosted models stays off their work list.** A
  thread kept on your machine or at "facts only" is never handed to
  Claude or Codex by a scheduled run: not by the morning briefing, the
  weekly audit or the queue that opens their topics, and Claude or Codex
  drafts no reply on it in a scheduled run. Your own model still drafts
  replies to "facts only" mail; no scheduled run drafts on mail kept on
  your machine. The briefing, its room posts and the weekly audit name a
  kept item in fixed words, never a model's: "A kept message from Oct 5
  needs you. Open it in Outlook.", with the link, and the sender and
  subject too for "facts only" mail. Every path asks one check, which
  reads your keep list and your own model's records and, when it cannot
  read them, keeps the mail on your machine.
- **A hosted model checks each briefing before it goes out.** Before the
  morning briefing, the afternoon update, their project-room posts or
  the weekly audit go out, Claude or Codex (your Models choice for
  "Checking its own work") reads every item with its ledger records,
  your own words when you closed a row on the same thread, the thread's
  summary, its rooms and any reply waiting for Send. It can leave an
  item out (done, someone else's work, a duplicate, already on your
  calendar), move it to another section or room (never against a room
  choice you made), hold a reply, or reword a line; it cannot add items or close anything, and a "done"
  becomes a card for you to confirm. A held reply never reaches your
  Drafts and gets no Send card: it becomes a question under Needs you.
  Code holds a reply on a thread you closed yourself, and drops closed,
  snoozed or repeated rows and audit notes, before the model answers.
  The briefing ends with what the check changed and why, and says when
  it could not check or kept mail private. Three failed days in a row
  turn the status light yellow. `"briefing_review": false` in
  remote-llm.json turns it off.
- **A status light at the top of the app says whether everything works.**
  It is a green check while all is well, a yellow triangle when something
  is slow or will fix itself, and a red mark when something needs you,
  such as a lost Outlook or Claude sign-in. Hover over it, or tap it on a
  phone, to see what is wrong in plain words, since when, and what to do;
  each item opens to its details and recent log lines, with Copy, on your
  own network. What cleared in the last day stays listed. The alerts that
  used to land in Ask Tacitus while debug mode is off (a service down, a
  safety check, a plugin switched off) now set the light instead, the
  reports you must read stay on it until you tap Got it, and the urgent
  ones send one notification that opens the light's page. Debug mode and
  Slack work as before.
- **The message you are editing keeps its ring.** In the web chat, a
  reaction or the check Tacitus puts on a message drew the message again
  and dropped the ring that marks it as the one you are editing.
- **The test wall runs the web app's browser tests side by side.** The
  browser tests moved from `tests/test_webui.py` (about 200 seconds) to a
  file per area of the app, `tests/test_webui_<area>.py`, on shared
  fixtures in `tests/webui_browser.py`; `run_wall.py` runs them a few at
  a time beside the other files, gives each file's time, names a failing
  file's failing tests, keeps its output and names a file past 90
  seconds. Three races the tests had with the page (the stub's reply
  closing the message strip, the drawer drawn again when Recent arrives,
  a switch's request checked before it reached the stub) are gone. Pull
  requests run the browser tests in CI (the `browser` job). The app's
  line budget is a file per change in `tests/webui_budget/`.
- **A reply you answered in Action requests shows what really happened.**
  It stays at "Writing the reply" (then "Still writing") until the reply
  is drafted, and then opens its Send request, even when the draft comes
  late. If Tacitus needs one more answer, it asks it on a new request; if
  it could not write the reply, the request says why in plain words with
  Try again and Open in Ask Tacitus; if no reply is needed, it says so.
  A second tap never starts a second draft. Each request shows only its
  own messages, and a restart or a stop never leaves it saying it is
  still writing.
- **A question waits for your answer, and you answer it right there.**
  When a reply needs your decision, its request in Action requests puts
  the question first, says who wrote and how long it has waited, and
  offers the quick answers and a line to type, with one Draft the reply
  button that works once you have answered. The request then shows the
  reply being written and opens the draft's Send request in its place. If
  Tacitus needs one more fact, it asks it the same way, on a new request;
  if the draft did not start, Try again keeps your answer. Skip and Not
  needed are still there. Waiting requests count in the tab title, and
  "Soon" now means by the end of the second working day.
- **Action requests shows each request as a block you open in place.**
  Folded, a block says what you are deciding: Send email, Create meeting,
  Close item and so on, who and what it is about, the meeting's time, how
  long it has waited and its project. Its left edge shows how urgent it
  is, with the word Soon or Overdue: a deadline that passed or is near, a
  meeting that starts soon, a card about to expire, or a long wait. Tap it
  and the full card opens right there, with the same buttons as before;
  the Send button is only ever inside the opened card. Answered requests
  fold to one line each under Earlier, and the link in a conversation
  opens its request in place.
- **Action requests: the place for taps, apart from your conversations.**
  In the web chat, Direct messages is now Action requests: the one place
  where a Send, Create or other button waits for you. It takes taps only,
  so it has no box to type in; its count says how many requests wait;
  waiting ones come first and the rest fold under Earlier. Recent lists
  conversations only (a thread you wrote in, or a briefing), never a
  card. Needs you lists the conversations waiting on your answer and
  leaves the taps to Action requests. The app opens on Ask Tacitus. Words
  typed into the old place from an older copy of the app start a new
  conversation in Ask Tacitus. On Slack nothing changes: the cards stay
  in your DM.
- **The web chat's menu starts with Recent.** The latest conversations of
  every place, newest first, in the bot's order, so the list is the same
  on your phone and your computer and you can pick up on one what you
  began on the other. A card that waits for your tap stays at the top
  until you open it. Under Recent come Ask Tacitus and Direct messages;
  Scheduling, your rooms and Mail digests sit under More. Direct messages
  says in one line that drafts and meetings wait there as cards. A
  conversation you named (`name this conversation`) shows that name in
  the app.
- **The Models page asks one thing: Claude or Codex.** Settings, then
  Models, opens on "Which AI does the work", and a tap saves it at once.
  Each task's own pick, the presets, your own model and the floors are
  under Advanced, closed until you open it. A pick saves the one switch
  alone, so a task on your own model or set apart stays where it is,
  and the page says so in one line while you have one. With only Claude
  or only Codex set up, the page names it instead of offering a choice.
  Setup asks Claude or Codex only when Codex is on the machine, and
  skips the own-model step unless you ask for it.
- **The scheduled runs tell the model to send one command per shell
  call.** The cron and plugin lanes match each shell call against a
  literal allowlist, so a call with a part the list does not grant (a
  `cd`, a pipe into `head`) is refused.
  Their prompts now carry a rule that says so (about 900 bytes in a cron
  prompt, 260 in a plugin prompt). The cron rule names the lane's own
  commands, and no draft verb when drafting is off; a lane on Codex, which
  has no allowlist, gets no rule. `EA_LITERAL_COMMANDS=0` in `~/.ea/.env`
  turns it off; before, it was off unless set to `1`.
- **The web chat's unread counts are the same on every device.** The bot
  keeps a read mark per conversation; a conversation you read on your
  phone clears its badge on your computer at once, and the reverse. A
  list or a message the app only fetches no longer marks anything read.
- **Zulip support is removed.** The chat front ends are the web chat,
  which the bot serves itself on your machine (setup recommends it), and
  Slack. A Slack install can still run the web chat beside it
  (`"shadow": "web"`). A chat block that names `zulip` is refused: the
  bot does not start, and the doctor's `chat frontend` row fails with a
  fix that says to set `web` or `slack`. There is no migration path. A
  web chat store that holds history imported from Zulip still shows it.
  Removed: the Zulip adapter (`chat/zulip_frontend.py` and its emoji
  table), `deploy/zulip/`, the `scripts/zulip_*` scripts and
  `zulip_switch.sh`, `scripts/webchat-cutover.py`, the `zulip` Python
  dependency, the Docker stack's Zulip services, and
  `docs/zulip-switch.md`. `chat.text.mrkdwn_to_zulip` is now
  `mrkdwn_to_markdown`, and the web chat keeps Slack's emoji names.
- **Three install modes: reviewer, assistant, collaborator.** `profile`
  in `ea-config.json` names one of three modes, and setup asks for it
  first in one plain line each. `reviewer` has no chat: the EA reads
  mail and calendars, leaves drafts in the mailbox and writes its
  reports to files. `assistant` (the default) is one chat: the EA
  channel, the DM with the Send and Create cards, scheduling and
  digests, the resident and plugins, with no project rooms.
  `collaborator` is `assistant` plus project rooms. The old names keep
  working: `email` reads as `reviewer`, `review-only` as `reviewer`
  with `"drafting": false`, and a stored `assistant` with no
  `"profile_version": 2` as `collaborator`, since it had rooms. The
  doctor warns on a stored old name, and
  `ea_config.py normalize-profile` renames it after a yes;
  `ea_config.py set-profile <mode>` records a mode. `scripts/install/
  setup.sh` and `ea-doctor.py` take the new names on `--profile`, and
  the old ones with a note. The Graph scope sets of
  `published_apps.py` are `availability`, `read-only`, `reviewer`,
  `assistant` and `collaborator`.
- **Drafting is a switch, not a profile.** `"drafting": false` turns
  drafting off in any mode: every launcher, the chat bot included, adds
  `scripts/disallowed-tools.no-drafting.txt` (formerly the review-only
  fragment) to its deny list.
- **Reports when you want them.** `reports.schedule` (`weekdays`,
  `daily` or `none`) decides the report agents' cron lines; `none`
  leaves a report to `./run-agent.sh morning-briefing --now`. Setup
  asks it for a reviewer, `setup.sh --reports` records it, and the
  doctor names the schedule and the command.
- **Rooms are the collaborator mode's.** In the assistant mode every
  path that opens a room (the command, a staged `pending-channel.json`,
  the picker, a new project's room, a session room) answers that rooms
  come with the collaborator mode and how to switch; `add-project` says
  whether a room follows, the install overlay tells the EA, the room
  tip waits for the collaborator mode, and the web chat's `/api/me`
  says `rooms`, so the app shows its New room button only with rooms.
- **Keep from frontier models, by level.** The keep list is
  `keep_from_frontier` in `remote-llm.json` (the old name
  `keep_from_anthropic` is read, with a doctor warning to rename it), and
  it keeps mail from every hosted model, Claude and Codex alike: each
  check keys on the model's class (`model_routing.is_hosted`). Each mail
  record has a keep level (`local`, `facts`, `summary`, `full`), decided
  in code at every read from rules the user owns in the preferences store
  (scope `privacy`; the built-in ones are seeded there and shown by
  `preferences.py list --scope privacy`). Applicant mail stays on the
  machine until the user writes back, then reaches the lanes as the local
  model's summary, so the ledger, the scheduling sweep and the thread
  brief track it; its files stay on the machine at every level. A `facts`
  item carries `mail_privacy.FACT_FIELDS` alone. A chat turn reads kept
  mail as its record, never the text, under `enforce` too; no lane reads
  the files of kept mail. The tagger, the plugin mail triggers and the
  hosted admissions digest keep kept mail from their hosted model, and
  the release log counts reads by level and by the turn's model. The
  engaged-person store remembers whom the user wrote to. A first-week
  question asks how much of an applicant's mail the EA may see.
- **Presets, and a chat floor for now.** `model_routing.py preset list
  | apply <name> | save <name> [--note]`: the built-ins `private`,
  `claude` and `codex` (defined in code, never written) and the owner's
  saved tables under `presets` in routing.json. `apply` writes a
  preset's task values and switch and keeps only the overrides it names;
  `save` keeps the table in force. The Models page has a Presets row
  with a button each and "Save current as...". While `local_chat_ready`
  in ea-config.json is false, the default, talking with you (`chat`) and
  finding meeting times (`scheduling`) never run on your own model: `set
  chat local` and a preset naming it are refused with one plain line, an
  `@local` tag or a `use local` pin there answers with that line and runs
  on Claude or Codex, an A/B draw and a lane default go hosted too, the
  scheduling agent's `enforce` reads `shadow`, and `model_tiers.resolve`
  carries `floor: "local_chat"`. Each task's choice on the Models page
  reads Your own model, Claude or Codex by name, or Auto.
- **One switch moves every task between Claude and Codex.** The routing
  table takes `hosted_default` (`claude` or `codex`): every task without
  an override runs hosted on it, the chat and scheduling lanes' default
  tier included, the briefings, the audit and the digests, and the
  tool-less calls of the tagger, the thread states and the review. The
  per-task `hosted` map stays as overrides, which survive a flip. `mail`
  and `drafting` have no hosted model of their own and stay on Claude;
  `show` and the Models page say so. `model_routing.py set-hosted
  claude|codex [--task <task>]` and `--clear-task <task>` set it; `show`
  marks each task default, override or fixed. A table from before the
  switch that names a model for every task with a choice reads as a
  switch: the one model they name, else the `chat` entry's, with an
  override for each task that differs; the next save writes it in that
  shape. A message tag, a
  topic pin and a topic name still outrank it; `EA_MODEL` names the
  Claude model and does not pick between the two (docs/model-routing.md,
  the precedence table).
- **The hosted models are one registry.** `ea_config.HOSTED_MODELS` holds
  each model's name, harness, chat tier, arm, model-id prefixes and the
  tasks it can take; the tiers, their aliases, the footer's names, the
  A/B arms, the Settings choices and the validation come from it. The
  policy code asks `model_routing.is_hosted`, `is_local`, `is_base` and
  `for_model` instead of naming a model (the chat bot's tier and arm
  pick, its cost and ghost checks, the scheduling backstop's record, the
  tagger, `hosted_text`, the doctor row), and the harness code is found
  by the model's harness (`_HARNESS_TURNS`, `hosted_text.CALLS`).
  `tests/test_hosted_switch.py` fails on a new branch on a model's name
  outside its allowlist of harness and record files.

- **Words typed right after a tap stay in the web chat's composer.** A
  tap on a conversation changed the address at once, and the route that
  moves the composer to that conversation's draft ran a moment later.
  Words typed in between were saved as the draft of the place before,
  and the composer then emptied, so Send sent nothing. A link into the
  app, Back, New conversation and the other moves now change the address
  and the composer in one step (`goTo` in `app.js`).
- **A list read from before a state change no longer undoes it.** The
  web chat took a thread's state from a list read unless the state held
  had a later `at`, but shelving a state keeps its `at`. A Needs you read
  asked before a `thread_state` event and answered after it put the old
  state back: a shelved thread showed as fresh and counted in Needs you.
  The page now stamps each state it learns on its own (an event, the
  owner's change, the bot's answer) in the order it came, and a read
  sets a thread's state only when it was asked after that stamp.
- **A tier promotion is a verb.** `autonomy_tiers.py promote --task
  <task> --tier <tier> [--contact <addr>] --quote "<words>"` replaces the
  edit of `autonomy-tiers.json` that CLAUDE.md rule 12 asked for, refuses
  a button-required task and a contact override the task does not allow,
  and from a Codex turn is staged and applied after the turn like a
  preference.
- **A Codex turn writes no config file.** Its writable roots held the
  whole `~/.ea/config` folder for `preferences.py`'s sake, which also
  covered `ea-config.json`, `github.json` and `CLAUDE.install.md`. The
  folder is closed to the sandbox now; `preferences.py add|calibrate|
  retire` and `onboarding.py answer` stage the write and the bot applies
  it after the turn as the resident (`preferences.py apply-staged`), a
  rule or an answer only when the words it quotes are in the user's
  message of that turn. A refused record stays in
  `state/preferences-staged-refused.jsonl` with its reason.
- **Codex gets what Claude Code loads by itself.** A Claude chat turn in
  the deployed tree loads CLAUDE.md, CLAUDE.local.md and the resident's
  memory index on its own, so the bot's prompt leaves them out; a Codex
  turn got none of them, and its prompt said they were loaded. Each Codex
  turn now gets exactly what a Claude run in the same directory loads
  (`codex_turn.context_block`): the three for the deployed tree, nothing
  for the lane directories of the scheduling and slim reply prompts. The
  memory is read-only to Codex, as it is to every Claude lane. A live
  chat turn may end on a question for the user.
- **A live Codex turn writes where a Claude turn writes.** It ran in the
  resident's home, which Codex makes writable, so a turn could write the
  Codex binary, the Claude settings and the memory. It now runs in
  `state/codex-live`, and its writable folders are the Claude file tools'
  paths (`resident_write_paths`) plus the folders the allowlisted scripts
  write (config, logs, uploads).
- **Every Codex turn is a new thread.** `codex exec resume` drops the
  writable roots (a resumed turn's sandbox policy has none, and resume
  takes no `--add-dir`), so a resumed turn could write nothing but its
  working directory and `/tmp`. Each turn now starts a new Codex thread
  on the bot's fresh prompt, which carries the chat thread's history.
- **A follow-up about offered times keeps the scheduling guide.** A
  thread with two clock times counts as a scheduling thread, and a reply
  in it about days, weeks or the times themselves ("that's Thanksgiving
  week, it won't work", "offer X too") loads the guide and the user's
  scheduling rules. The guide now says to offer three distinct times and
  to join solver options that touch on one day into one range.

- **The EA reads Google Docs.** `preprocessor/drive_client.py` reads a
  Google Doc (as Markdown), Sheet (CSV of the first sheet) or Slides
  deck by its link, searches Drive, and saves a stored file for
  `doc_text.py`, through the install's own Google client with only the
  `drive.readonly` scope. The resident runs it through the mail
  mediator (SAFE verbs `read`, `search`, `download`, `accounts`), every
  lane grants it, and `fetch_url.py` points a Google link that answers
  401 or a sign-in page at it. A private Docs link used to fail: the
  claude.ai Drive connector loads only under a browser login, and a
  setup-token login loads no connector at all.
- **A Google account connects from the chat, with no terminal.** Say
  `connect Google Drive <account>`, or let the EA ask for it when a read
  finds no account (`pending-google-signin.json`): the bot posts a
  sign-in link, the user approves at Google on any device and pastes
  back the address the browser lands on, and the bot trades the code
  owner side (`preprocessor/google_signin.py`, PKCE). The pasted address
  never reaches a model, and the log keeps the code out. A Drive API
  that is still off comes back as its one-tap enable link.
- **Setup signs Drive in, and every step says why.** A `drive` phase
  (`drive_accounts` in `user-profile.json`), a Google Drive screen on the
  setup page, a Drive sign-in in `/setup` section 4 and in `setup.sh`,
  and a doctor row (`auth: google drive`). Every phase, question and
  finishing step carries the reason it is asked and how the answer helps
  (`WHY` and `PHASE_WHY` in `setup_questions.py`, a `why` per step in
  `setup_web.next_steps`, a **Why:** per `/setup` section); the
  terminal, the page and the skill show the same text, and a test holds
  every new question to one.

## v0.2.0 (2026-11-01)

- **Tacitus has its own chat.** A `WebFrontend` serves a web app from the
  bot (`docs/webchat.md`): channels, threads and the DM, cards with their
  buttons, uploads, mentions, history copied from Zulip, and Web Push. It
  runs in shadow mode beside Zulip (`chat.shadow`) or as the only
  frontend; a web-only install has scheduled posts, alerts, the doctor,
  setup and the seed. Setup runs in the browser from a loopback or tailnet
  page with one set of question definitions and the doctor at the end.
- **A phone that leaves the owner's network keeps working.** The app
  installs to the home screen; its files are signed by the bot (an Ed25519
  manifest the service worker checks, re-signed when they change on
  disk). Off the tailnet it talks through a relay on a public host
  (`relay/`, `docs/webchat-relay.md`): end-to-end keys made on the phone,
  pairing from one button in the app or from a link, device approval from
  the owner's DM, and the switch to the relay without a restart when the
  network drops. The phone keeps its key as PKCS#8 bytes, since WebKit
  returns no X25519 `CryptoKey` from IndexedDB. The notes the app shows
  when Tacitus is unreachable say what to do in plain words, and the app
  posts what it saw to the bot's log (`/api/diag`).
- **The look.** Threads in a channel are separate cards; messages sit in
  bubbles, yours on the right; blurred headers, a rounded composer, a
  radius and shadow scale, a raised dark theme, thin scrollbars on a
  desktop. A dual-screen Android device gets one pane per screen with the
  split at the hinge (`horizontal-viewport-segments`), and a two-pane
  fallback at 1000 to 1200 px.
- **A macOS native-accounts backend**, prototyped behind an availability
  seam: EventKit for the calendar and Mail.app through JXA, in place of
  app registrations, with the mediator in front.
- **Registration-free sign-in.** A published Entra app and a Google desktop
  client are wired behind empty ids; the terminal Google sign-in calls the
  client's own setup function.
- **The Docker web chat says what it exposes, and narrows it.** The
  Caddy example strips `Tailscale-User-Login`, `X-Tacitus-Relay` and
  `X-Tacitus-Relay-Cards` from every request, publishes on
  `WEBCHAT_TLS_BIND`, and carries commented `remote_ip` and client
  certificate blocks; `docs/docker.md` states that as shipped it puts the
  sign-in page on the internet, and shows nginx's `limit_req` and
  `limit_conn`. The web chat caps the connections one address other than
  loopback may hold (8 of 64; `peer_connections` in the web block, 0
  behind a proxy, which the Docker setup writes). The entrypoint's
  private-volume step never follows a link (`find`, `chown -h`).
- **The sign-in listener waits for its own redirect.** The loopback
  listener of the Graph sign-in took the first request it got, from any
  local process, and one idle connection held it past its timeout. It
  now answers only a GET to the redirect's path with the flow's `state`
  (anything else gets a 400, noted once), reads connections side by side
  with five seconds each, and binds `::1` beside `127.0.0.1`. A bad port
  in `GRAPH_REDIRECT_URI` is a clear error that falls back to the device
  code.
- **The keep floor covers the admissions rule and the digests.** The
  routing table's keep floor counted only listed domains and addresses;
  it now counts the admissions rule (on unless set false) too, and holds
  `digests` off `hosted` like `mail` and `tagging`. The routing change
  log records the credential of a web save (`cookie` or `header`) and the
  device of a relayed one.
- **Only update.json turns updates off.** `update.channel` in
  ea-config.json, which the EA user can write, now reads as `auto`; the
  doctor warns when it names `latest`, `stable` or `off`, and the owner
  moves it to `~/.ea-private/update.json`. The root step reads the same
  rule.
- **The published app's trust statement is corrected.** An owner of the
  Entra registration can add a redirect URI and a secret without a new
  consent, so the docs no longer say the project cannot widen its own
  access; they name the guards (a dedicated tenant, two owners with FIDO2
  keys, audit alerts on credential and redirect changes, publisher
  verification). The admin-consent link asks for the `email` profile's
  scopes unless `--profile` names another, and `it-request.md`
  recommends "Assignment required". For the published app an owner
  process takes `GRAPH_SCOPES`, `GRAPH_REDIRECT_URI` and
  `GRAPH_AUTH_METHOD` only from `~/.ea-private/secrets.env`, where setup
  now writes the profile's scopes.
- **Updates trust only signed releases on main, against a pinned key.**
  An install pins the release key in the owner-private `update.json`
  (`release_key`), written once by the root step from the first release,
  and verifies every release against it, never against a file in a
  release; a release that changes the key waits for the owner. The
  updater fetches `main` and installs a tag only when its commit is in
  `main`'s history, accepts only ED25519 signatures, and `check` warns
  when no release qualifies. The relay pins its key in its state
  directory. The CI `release` job runs in the `release` environment, pins
  its action by commit, and passes the signing key to one shell step and
  no Python step. Owner steps come only from commit messages and the
  signed tag, never from a Release or pull request body
  (docs/updates.md, Supply chain).
- **One routing table, task by task.** The owner says which model does
  each task (`mail`, `tagging`, `drafting`, `digests`, `briefing`,
  `audit`, `scheduling`, `chat`, `review`): `local`, `hosted` or `auto`,
  where `auto` keeps the remote-LLM switches and is every task's default,
  so nothing changes until the owner sets a value. Each lane asks the
  table where it reads its switch. Two floors sit under it: `review` (the
  still-open check, the nightly reconcile, the scheduling backstop) is
  hosted only, and `mail` and `tagging` cannot be hosted while the keep
  list has entries. The table is the owner-private `routing.json`, set
  from a new Settings screen in the web chat (`/api/settings/routing`) or
  `model_routing.py set`; `routing` in chat prints it, and the doctor's
  `model routing` row names each task's model and the local model's
  state.
- **Releases say what they changed.** The CI `release` job creates a
  GitHub Release for each signed tag, its body the notes
  `scripts/release_notes.py` writes: the pull request titles merged since
  the previous release, each linked, and the owner steps named by an
  `Owner-steps:` line in a pull request body or commit message
  (CONTRIBUTING.md). The updater records the installed release's notes in
  its status file, from the GitHub Release or made again from its cache
  when the API does not answer. The morning briefing line counts the
  changes and names the first two (`Updated to v0.1.7 (3 changes: ...)`)
  with any owner step, `version` lists the first three and the link, and
  the doctor's `updates` row says how many changes the install is behind.
- **A version bump reads only the released commit.** `update.py
  next-version` read `#minor` and `#major` in every commit message since
  the last release, so a message that described the markers raised the
  next release to a new major version. It now reads the released merge or
  squash commit and, in CI, the body of its pull request, and a marker
  counts only as a word of its own or a `release:` footer line.

- **Installs update themselves.** Every push to `main` that passes the
  full CI tiers becomes a release: the `release` job signs the next
  `vX.Y.Z` tag with an SSH key held as a repository secret, and
  `.release-key.pub` is the only trust root. `scripts/update.py`, run
  hourly by `tacitus-update.timer` (or a LaunchDaemon on macOS), installs
  the newest signed release on the install's channel (`update.channel`:
  `auto`, `latest`, `stable`, `off`): it verifies the tag, stages the
  tree under `/opt/ea-system.releases/`, runs a smoke, waits until no
  chat turn or cron lane runs, moves ea-bot's copy, switches a link,
  restarts the services and gives them 60 seconds to come up connected.
  A release that fails is switched back and held back. The doctor gains
  an `updates` row, the morning briefing one line when the version
  changed, and the chat bot a `version` command. `scripts/cut-tag.sh
  --stable` moves the `stable` channel. An install whose tree the
  post-commit hook writes and that has no `update` key is left to the
  hook (docs/updates.md).

- **`stop` and `cancel` work in rooms and the DM.** The cancel check
  read the header the bot puts before a room or DM message, so every
  message there was longer than six words and never a cancel. A `cancel
  that` in a project room waited behind the turn it was meant to stop,
  then ran as a turn of its own and retired the drafting rule the turn
  had just recorded. The check now reads only the user's words. A
  message deleted while it waits behind a running turn no longer starts.
- **Spreadsheets in the chat lane.** `doc_text.py` reads an .xlsx: every
  sheet prints as a table with row numbers and column letters.
  `doc_write.py xlsx --in <rows.csv> --out <path>.xlsx` writes one, and
  with `--template` it fills a copy of a form: the header, styles, widths
  and other sheets are kept, `--start-row N --replace` writes the rows
  from row N and clears the old ones, `--set C4=...` fills one cell. A
  value starting with `=` stays text. A chat turn had to stop because it
  could not open the form a department sent or write the updated one.
  `attach-file` now takes the attachment's type from the file name; it
  sent every file as application/pdf. `openpyxl` joins requirements.txt.
- **`validate-draft` says which times may be proposed.** It answers
  `valid: true` for a time outside working hours or on a p0 day, because
  a sender may offer such a time. A scheduling turn used that to fill an
  empty day with a Friday 5-7 PM time no one asked for. The answer now
  carries `proposable` and `not_proposable` (the times that break a rule
  propose-meeting enforces: wh, nm, p0), and the scheduling prompts say
  such a time is named only when the sender offered it or the user did.
- **A forward is not an answer.** `create-reply` skipped every thread
  whose newest message was the user's own, so a request the user had
  forwarded to a colleague could not get a reply draft. The guard now
  skips only when the user's latest message went to the sender being
  answered; it still fails closed when either message cannot be read.
  The skip names `--force` for a reply the user asked for.
- **A stale reply target in a branched thread is refused.** When a reply's
  message id had gone stale, `create_draft` re-resolved to the newest
  message in the conversation. In a thread the user had forwarded to a
  colleague, that is the aside: the reply went to the colleague and quoted
  it. The re-resolution now applies only to a thread with at most two
  senders; otherwise `create-reply` refuses and names the senders.
- **A booking link's empty days are not free.** The solver treats an
  internal attendee's stated windows as partial, so a colleague on the
  user's own domain who sent a booking link was offered times on days the
  link left empty. `booking_link.py` now marks the windows
  `"availability_complete": true`, and the solver blocks every day they
  leave out; getSchedule still applies on top.
- **The scheduler footer counts every option.** A chat turn keeps 300
  characters of each tool result, and the solver prints its calendar reads
  before its JSON, so the `:calendar:` footer said "1 options" for an
  answer with five. The capture now summarizes the whole result and the
  footer uses that. A `--help` call is no longer traced as a solver run,
  and `booking_link.py propose` and `read` are traced.
- **`booking_link.py` reads Calendly booking pages.** A
  `calendly.com/<user>/<event>` link now feeds the solver as a cal.com
  link does: the event lookup and the open spots come from the public
  GETs the booking page itself makes (`calendly.com/api/booking`), read in
  28-day pieces because Calendly refuses a range longer than about five
  weeks. Nothing is booked; a `calendly.com/d/` link stays with
  `poll_filler.py`. Before, the EA said it could not read the page and
  asked the user to book on the link by hand.
- **The deck tool is a plugin.** `preprocessor/deck_tools.py`, the
  deck-builder skill, its chat trigger and its allowlist line leave the
  core; every owner builds slides their own way, so a Slidev workflow is
  one owner's plugin (`ea-plugin-slidev-decks`), not a capability every
  install carries. The core keeps the hosting boundary: the mediated
  `deck_serve.py` route verb, the `scripts/deck-bin` shims, the resident
  deck ports, and `deploy/enable-deck-builder.sh` for the mounts, node,
  linger and the mediator restart. `deck.theme` leaves the config
  template. A plugin's tool reaches the core through `EA_CORE_DIR`.
- **`email_to_pdf.py --gmail <account>`** prints a Gmail message to PDF,
  as it does an Outlook message: the HTML part from the mediated
  `gmail_client.py get-message`, rendered offline with every request
  refused. A receipt that came only to a Gmail account had no PDF path,
  and the EA asked the user to forward it to Outlook. The page header now
  escapes its From, Subject and Date (a Gmail `Name <address>` sender
  lost its address), a plain-text body is escaped, and the header goes
  inside an upper-case `<BODY>` tag.
- **Plugins can ask for mail as it arrives.** A v2 manifest's
  `capabilities.mail_triggers` names the mail a plugin wants: a sender or
  domain, the tagger's topic tag, a subject substring, bulk mail only. The
  mail tagger's tick copies each match, with its body, to the plugin
  (`plugin_mail.py`), and `ea_plugins.mail.delivered()` reads the copies.
  A plugin that searched for its mail at its own hour missed mail deleted
  in between, since a move changes the Graph id and a mailbox search
  skips Deleted Items. A topic trigger must be bulk-only; kept mail never
  reaches an agent-zone plugin; sealed mail arrives without its body.
- **Drafting A/B pairs a draft with the call that wrote it.**
  `draft_ab.assign` took any `email-author` call in the run as the writer
  of every new Outlook draft: a draft the remote writer made, in a run
  that also called the subagent for a different email, had that other
  email's body put in it before the Send card. The pairing now requires
  the subagent's returned text in the draft (`author_match`), and the
  bot keeps that text whole in the tool log.
- **`invite_eval.py`**: nightly, every invite the scheduling pipeline
  staged is scored against the thread (the accepted time, phone or
  video), the intent (duration, the sender on the event), the user's zone
  and the calendar (created, and at the staged time). One line to the
  health channel, the scores in the owner's store.
- **The thread's own times decide an acceptance.** `sched_thread_state.py`
  reads the clock times in a thread with no model: the user's last message
  naming times is the offer, and the next inbound that names one of them
  is an acceptance, other times a counter. The scheduling detector runs
  it as a third pass over the Sent mail (bodies) and the inbox, so an
  accepted offer reaches the lane even when the remote record is missing
  or wrong, and the record pass's time is checked against the offer.
- **`sched_backtest.py`**: for the scheduling mail of the last N days
  (the remote records' request, proposes-times, reschedule and
  confirmation kinds), what reached the lane: a ledger row, a scheduling
  thread, a card, and whether the user answered by hand. Owner-side; the
  first run is the baseline for the scheduling work. The scheduling
  detector's record pass skips Outlook's own "Accepted:" and "Tentative:"
  replies, which the model labels as confirmations.
- **An accepted time becomes a scheduling turn.** The remote record's
  scheduling kind now feeds the scheduling detector beside the keyword
  list, also in a thread the user has written to: when the other side
  accepts a time the user offered (kind `confirmation`), the proactive
  queue opens a scheduling thread that checks the calendar, stages the
  Create card and drafts the confirming reply. Times proposed back and
  requests the keyword list misses come the same way.
- **A closed thread's row reopens on a newer ask.** A needs-response row
  is keyed by its conversation; a second ask in a thread whose row was
  closed used to be dropped as a duplicate. A message newer than the
  close reopens the row on it, with closure's reopen record.
- **A built deck or poster attaches from where it was built.** The mail
  mediator's attach and download roots gain the deck workspace
  (`EA_DECKS_ROOT`, else the resident's `presentations/`) and
  `~/.ea/exports`; a poster PDF no longer needs a copy the lane cannot
  make.
- **The Send-all card is filed with its drafts.** A "N drafts are
  ready" card whose drafts were all sent, cancelled or deleted on their
  own cards or in Outlook got a status edit and stayed unread in the
  Zulip Inbox; it now moves to the done stream like the draft cards.
- **Stop a running turn.** `stop` or `cancel` (also `never mind`, `wrong
  channel`) in a thread whose turn is still running ends that turn's
  Claude process instead of queueing behind it. The stopped turn posts
  no reply; a draft it made before the stop keeps its Send card, so it
  can be cancelled there. With nothing running, the word is an ordinary
  message. The resident pane and a parked (deferred) message are not
  affected.
- **A Word file from markdown.** `preprocessor/doc_write.py docx --in
  <file.md> --out <path>.docx` writes a .docx (headings, lists, tables,
  bold and italic, page breaks) under `~/.ea/docs`, `letters`, `state` or
  `research`; `--template` keeps a letterhead's styles, headers and
  footers. The chat and cron lanes allow it, so the EA no longer falls
  back to hand-written RTF when a document is wanted in Word.
- **A smaller root directory.** `SETUP.md`, `INSTALL.md` and the
  LLM-harness essay (now `llm-harness.md`) live in `docs/`; the
  scheduling channel's operating files live in `prompts/`; `setup.sh`,
  the two service-account installers and `user_init.py` live in
  `scripts/install/` (`install.sh` stays at the root and calls them).
  The `ea-slack-bot.py` shim is gone: a unit whose ExecStart still
  names it needs `deploy/rename-chat-bot.sh` first. `run-agent.sh`,
  `run-plugin.sh` and `ea-chat-bot.py` stay at the root, so no crontab
  or unit changes.
- **Sends stop filling the Zulip Inbox.** A draft outcome (Send, Sent
  myself, Handled, a send or a delete found in Outlook) names the ledger
  rows it closed on its one status line, instead of one "Closed
  obligation" post per row in the thread. A card settled outside chat (a
  draft sent or deleted in Outlook) is filed with `ChatFrontend.file_card`:
  on Zulip it moves, with its topic and without a notice, to a private
  stream the bot makes on first use (`<dm_stream>-done`, or
  `dm_done_stream`), only while that stream's subscribers are the bot and
  the owner. An edit had left a card the owner never opened unread.
- **A thumbs up never means anything but the card's approval.** A card
  that withholds its approval (a draft or an invite longer than one card
  shows, an unstored event, a plugin card with a cut value) used to give
  the thumbs up, the check and a bare code to the first action left:
  Edit on a draft card, Cancel on an event card. Such a card now has no
  default action (`ConfirmationCard.no_default`, kept on its registry
  row): no thumbs-up chip, and a thumbs up or a bare code selects
  nothing. Edit keeps its pencil chip.
- **The EA can save an image from the web.** `fetch_url.py --url <u>
  --save-image <path>` fetches under the same address policy and log as
  a page read, keeps only a PNG, JPEG, GIF or WebP by its first bytes
  (never SVG), at most 15 MB, and writes a new file (never over one,
  never through a symlink) in a deck's folder or `~/.ea/state`, with the
  suffix of its real type. A page read now also lists the page's images
  (`og:image` first) so the image URL can be found from the page that
  shows it. `fetch_url.py` was already granted in every lane, so no
  grant changes. docs/ea/web-reading.md, the deck skill and
  docs/SECURITY.md describe it.
- **The EA reads Word files again.** Since every headless lane runs with
  `--permission-mode dontAsk`, the improvised `unzip -p` or `python3 -c`
  that used to read a .docx is refused, and no granted tool read one.
  `preprocessor/doc_text.py <path>` prints the text of a .docx (headings,
  lists and tables in order; tracked changes accepted, or marked with
  `--tracked`; reviewer comments anchored and listed with their
  authors), a PDF or a text file. It reads only regular files that
  resolve under `~/.ea/{state,docs,uploads,letters,research}`, with
  size caps, and pages long text. The chat lanes and run-agent.sh grant
  it; CLAUDE.md rule 5d names it.
- **`/setup` goes on without an app registration.** With no registration
  the Outlook step used to stop the install until IT answered. It now
  also offers the owner plugin
  [outlook-web-auth](https://github.com/arpg/tacitus-plugin-outlook-web-auth),
  after saying what it does and asking whether the user's organization
  allows it. The steps (Playwright, the install with consent, the first
  sign-in and check, the harvest's crontab line) are SETUP.md "Option C:
  no registration (outlook-web-auth)"; `user_init.py` names the plugin
  where it said "an owner-side plugin".
- **An upgrade path for the Outlook web token path** (#16). The owner
  plugin that v0.1.0 moved this path to is published:
  [outlook-web-auth](https://github.com/arpg/tacitus-plugin-outlook-web-auth). INSTALL.md ("Upgrade") and
  docs/AUTHENTICATION.md say how an install on `GRAPH_AUTH_METHOD=playwright`,
  a pasted token or a `token_refresh.py` cron line moves to it. The
  doctor fails `auth: outlook web token path` while such an install has
  no owner plugin supplying a Graph token, or still runs the removed
  `token_refresh.py` from cron, and warns on a `GRAPH_AUTH_METHOD` value
  the core does not read.
- **Briefings also post to project rooms.** After the open-claims audit,
  each item in the morning briefing or the afternoon update that belongs
  to a project with a room is posted in that room too, one message per
  room in a new topic, with up to five other open rows of the project.
  The project comes from the ledger link, then the filed thread, then
  the strict project matcher. The full post still goes to the EA stream
  and ends with the rooms that got a slice. A room post goes only to a
  room the owner's record names (`room:<channel id>` keys in
  `chat_notify.post`, posted through the configured chat frontend), and
  quiet hours hold it. `"briefing_rooms": false` in remote-llm.json
  turns it off.
- **Intake for a public repository.** Issue forms that require the
  version, platform, profile and the doctor's output; `ea-doctor.py
  --share` masks addresses, account names, hosts and ids for pasting;
  Discussions for questions and ideas; SECURITY.md with private
  reporting; SUPPORT.md; Dependabot monthly; a stale rule for
  `needs-info` only.
- **CI.** Pull requests run the lint; the full tiers run on pushes to
  `main`, with the `full-ci` label or by hand. The release suite runs by
  hand only.
- **Scheduling.** The pipeline's invite path says when the meeting is
  already on the calendar and stages nothing; a reply the on-prem model
  wrote names the local tier in its footer.
- **Python 3.10 floor.** Five f-strings no longer nest their own quote
  type; a wall test compiles every file with python3.10 when present.

## v0.1.0 (2026-10-20)

- **Public release as Tacitus**, under AGPL-3.0-only: the README as a
  front page, INSTALL.md, the developer guide in `.claude/CLAUDE.md`
  (kept out of the EA's tree), the EA's portrait on Zulip and Slack.

- **The briefing checks that what it raises is still open.** The remote
  briefing's pre-send audit now asks about every ledger row the post
  shows, by id, not only rows whose words matched and had evidence. The
  evidence adds mail in the row's own thread, archived mail from the
  person a waiting row waits on, and rows closed since with the same
  thread or correspondent, with their notes. Kept mail is removed, and a
  tool-less Claude call gives the verdicts (`briefing_audit` in
  remote-llm.json; the remote model answers when Claude fails). A
  deadline email the user has answered in its own thread is no longer
  overdue work in `today_top`. A do-list item is named once: not again in
  the date banner, "Needs you" or "Sent to Claude".
- **Rooms are the bot's own.** The bot serves, posts in, reopens and
  archives a registered room only when the owner-private
  `~/.ea-private/owner-rooms.json` names it as a room the bot created for
  the owner; a row in `ea-channels.json` alone no longer reopens a stream
  or gets the project pack posted there. The first start takes over each
  registered room whose members are exactly the owner and the bot. On
  Zulip the bot does not start while the EA, scheduling or DM stream has
  a subscriber besides the owner and the bot, and a topic move by anyone
  else re-keys nothing. `owner_trust.py seed` now has every stream the bot
  posts to typed back (or passed: `--chat-stream`, `--chat-sched-stream`,
  `--chat-dm-stream`, `--chat-notify KEY=STREAM`), and the profile name
  too (`--profile-name`).
- **The owner-run evals read only repository content.** A full-mode eval
  (nightly, and the release tests' briefing lane) runs `claude -p` in a
  scratch directory outside any checkout, with config from
  `tests/evals/config/` and the templates, no settings file, no MCP
  server, only Bash for `ledger.py` and Read, the shared deny list, and
  `--permission-mode dontAsk`. The Codex harness is refused where the
  owner can read the resident's home. `eval_full_enabled` and
  `release_tests_enabled` moved from `ea-config.json` to the owner-private
  `~/.ea-private/evals.json`, and the nightly last-commit state to
  `~/.ea-private/evals/last-full-commit`.
- **Publishing a site or pushing to Overleaf is a button.** The EA
  commits in its clone and stages `pending-publish.json`; the bot posts a
  :lock: card with the files the commit changes and a scan of the added
  lines for email headers, email addresses, phone numbers and message
  ids. The click mints a one-time token bound to that commit and the
  remote head the card showed, and `site_tools.py publish` or
  `overleaf_tools.py push` pushes exactly that commit. Both verbs and raw
  `git push` are on the deny list. `site_tools.py commit` and `preview`
  and `overleaf_tools.py preview` are new; `revert` commits the undo
  without pushing. `doc_review.py` is unchanged.
- **The cron lanes have no WebFetch or WebSearch.** `run-agent.sh` and
  `run-plugin.sh` deny both; a scheduled run reads pages with
  `fetch_url.py`.
- **The outbound review cannot be steered by a forged time.** Each of
  its logs keeps its own byte-offset cursor (with the inode and a hash of
  the bytes before it), so a far-future time in `fetch-url.log` no longer
  hides the later records of any log. A future, non-ISO or out-of-order
  time, a line that is not JSON, and a log that shrank, changed or was
  replaced are named in the daily post. New flags: long or encoded path
  segments, query values and DNS labels, many subdomains under one
  domain, a host's count well above its recent days, and a busy new host;
  the hosts first seen that day are listed on one line.
- **More outbound requests reach the review.** `booking_link.py`,
  `list_digest.py`'s redirect walk and `poll_filler.py` log each request
  (`preprocessor/outbound_log.py`); each remote-writer brief is recorded
  owner-side (size, hash, first 200 characters) and counted in the post.
  `fill-poll` uses the configured display name and refuses any other
  `--name`; `owner_trust.py seed --profile` keeps an owner-private copy
  of the name the review checks against. `email_to_pdf.py` renders
  offline with scripts off and aborts every remote request.
- **The outbound review covers the model's web tools.** The bot records
  every WebFetch URL and WebSearch query of the chat and room lanes in the
  owner-private `web-tools.jsonl`; the daily review flags an email
  address, a long query string or an encoded payload there, and any web
  tool call from a cron lane.
- **A send approval is bound to what the draft says.** A Send or
  Schedule card stores a content fingerprint (recipients, subject, body,
  attachments; `preprocessor/draft_fingerprint.py`) computed owner-side
  from the read that renders it. A click on a draft that changed since
  its card sends nothing and posts a new card; the confirm token, the
  send verbs and the scheduled-send signature (payload version 2) carry
  the fingerprint and re-check the draft right before the send. A queued
  send whose draft changed is dropped with an alert, and a version 1
  queue entry is dropped too: schedule it again. Cards show Bcc.
- **No owner id, no clicks.** With `EA_SLACK_OWNER_ID` unset the Slack
  front end refuses every button click instead of taking the first
  clicker as the owner.

- **The user's time zone comes from config.** `preprocessor/user_tz.py`
  reads the profile's `timezone`, then scheduling-preferences.json, then
  the system's zone; no module falls back to a hard-coded zone. The
  scheduling-preferences template leaves `timezone` empty.
- **The online-meeting rule names the configured platform.** The install
  overlay, CLAUDE.md, the scheduling prompts, the pre-send check and the
  scheduling agent's rule check follow `institution.video.platform`.
- **The scheduling and slim reply lanes run outside the deployed tree**,
  each in its own directory under the resident's
  `~/.local/state/ea-lanes/`, so Claude Code adds no CLAUDE.md or
  CLAUDE.local.md to prompts that carry all their instructions. A
  session resumes where it began.
- **Setup renders the install overlay as ea-bot through the sudoers
  rule.** The rule `setup-ea-user.sh` writes (and the macOS and Docker
  installs write the same) lets the owner run any command as ea-bot
  without a password, `<you> ALL=(ea-bot) NOPASSWD: ALL`, since every
  lane runs `sudo -u ea-bot env ...` and `owner-io.sh` runs `sh -c` as
  ea-bot; a rule naming only the overlay render would break them. It
  grants nothing as root (SETUP.md "The sudoers rule").
- **License: AGPL-3.0-only.** `LICENSE` carries the GNU Affero General
  Public License, version 3; `AUTHORS` names the authors, who each keep
  the copyright in their own contributions. Contributions come in under
  the contributor license in CONTRIBUTING.md, which lets the maintainer
  also offer the code under other terms. The owner's account and
  personal data are out of the code, docs, config and skills.
- **Teams DMs and the Outlook-web token paths move to owner plugins.**
  The Teams chat-service read, its `get-teams-dms` verb and the headless
  token harvest are the owner-zone plugin `teams-dms`, which declares the
  verb as an alias on `graph_actions` and the harvest as an owner cron
  job; the preprocessor reads the DMs through `plugin_verbs.call_alias`.
  The pasted token and the Outlook-on-the-web browser harvest are the
  owner-zone plugin `outlook-web-auth`, an auth source that
  `graph_client.authenticate` asks after the MSAL cache. The core keeps
  MSAL silent refresh, the confidential client and the public-client
  flows, and routes an Outlook-audience token from a source to the
  Outlook REST API. `token_refresh.py` leaves the core; its token file
  rule is `owner_trust.token_file_mode`, and `owner_trust.py token-modes`
  sets it on the harvested token files (`deploy/harden-permissions.sh`
  step 4). Owner plugin verbs and cron jobs run with `EA_CORE_DIR` and
  the core on `PYTHONPATH`.
- **A parked trial leaves the tree.** The decision-model trial parked on
  2026-10-17 (its client, local server, backtest, live recorder and
  their hooks in the mail tick, the scheduling pipeline and the daily
  ghost post) is removed, with its two secret names. Its history is in
  a private archive repo.
- **The associate-editor workflow lives in its plugin.** The
  reviewer-invite card, its handlers and its poller leave the bot; the
  manuscript-reviewers plugin declares the card (`capabilities.cards`,
  same look, same Send and Skip), and its executor checks the click's
  token with `plugin_cards.consume_token`. The weekly coverage check is
  the plugin's `coverage` schedule (`run-plugin.sh manuscript-reviewers
  -- --coverage`, remote model first) instead of a `run-agent.sh` arm, and
  the ScholarOne tool denials and the ManuscriptCentral mail rules come
  from its manifest. The resident pane and the ea-bot shell now add the
  enabled plugins' tool denials too, as the other lanes do. Slack renders
  a plugin card like the other plain cards.
- **The University of Colorado adapters live in an institution plugin.**
  The CU CS travel form submitter, the CU budget-justification filler and
  skill, and the CU letterhead style move to the cu-boulder plugin. The
  core keeps the generic part: the reimbursement guide builds the trip
  packet and hands it to the user when no plugin files it;
  `compile_letter.py` takes a required asset from the template directory,
  then from `institution.letterhead.asset_dirs`; the calendar noise list
  no longer names a college, which belongs in the profile's
  `boilerplate_tokens`.
- **Scheduling pipeline: the shapes the shadow handed off.** Three days
  of shadow turns sorted into shapes; the free-form agent was 35% wrong
  on them, so each went into the pipeline, where code owns the numbers.
  Offered times are validated first and, when none is free, a
  counter-offer is proposed and said; an empty window is retried without
  CC'd attendees and widened past a single day, each said; "full
  availability" lists up to eight options; "send the invite" with an
  agreed time stages the event for the Create button (a hold for "my
  calendar"); a lowercase name after a preposition is found and a
  request's first word is not taken for one; a follow-up that names no
  one stays on the previous turn's thread. The bot runs the pipeline on
  a pure scheduling ask in any lane the arm is enabled for, rooms
  included. The release suite carries one case per shape with a canned
  thread (`docs/EVAL.md`, `docs/llm-lanes.md` 2.18).

## v1.2.0 (2026-10-16)

- **Release tests** (`tests/release/run_release.py`, `docs/EVAL.md`).
  The LLM-facing suite, run against the models in effect: the briefing
  fixtures on the bot's Claude default, drafting briefs through the
  remote writer (or Claude when the switch is off), scheduling requests
  through the remote scheduling agent with writes recorded. Every case
  is scored; a run is compared to the last one, and the verdict is
  `green`, `amber` (a lane's mean fell), `red` (a regression case
  failed) or `harness` (the models were not reached). Saturday 23:00 on
  cron (`run_weekly.sh`, skipped when code, models and switches are
  unchanged; alerts to the health channel), and on every tag cut
  (`scripts/cut-tag.sh vX.Y.Z`, which refuses to tag on red). Toggle
  `release_tests_enabled`. A bug that involves the model's judgment
  becomes a case in its lane.

### Fixes from the first install of v1.0.1 by someone other than the author

- **The un-gated calendar is per-install.** The id of the EA-Managed
  calendar, the one calendar the EA may write without a button, was a
  constant in `mail_mediation.py`: the author's. On any other install
  every hold and every reconciler write was refused. The id now comes
  from the owner-private `~/.ea-private/calendars.json`, written once
  by `owner_trust.py seed --calendar` from the installer's
  `scheduling-preferences.json`; the mediator reads only that file,
  because the config file is ea-bot's own. With no such file, no
  calendar write is un-gated. `ea-doctor.py` checks that the owner copy
  exists and matches the config.
- **ea-bot gets its own Claude Code.** The setup scripts took the
  owner's `which claude` for the sudoers entry, which on macOS (and on
  any native install) is a path under the owner's home; the owner's
  home is private, so ea-bot could not execute it, and the only way
  out was a job copying the owner's binary across, which no one should
  run. Both scripts now install Claude Code for ea-bot in ea-bot's own
  home with the native installer (self-updating) and name that binary
  in sudoers. `ea-doctor.py` and SETUP.md 8b say the same.

### Upgrade

- Run `python3 preprocessor/owner_trust.py seed --calendar` once as
  yourself. Until then holds and the reconciler's writes are refused
  and the doctor reports the missing owner copy.
- If ea-bot runs your own `claude` binary from a system path, nothing
  changes. If sudoers names a path under your home, give ea-bot its own
  install (SETUP.md 8b, step 0) and point sudoers at it.

## v1.1.0 (2026-10-15)

Ledger closure. No row closes by mistake, and every row that is done is
closed or put in front of you to confirm with one click.

### Closure

- **One closure policy** (`preprocessor/closure.py`). Every closer (the
  scrubber, `ledger_sync`, the mail tick, scheduled sends, the pre-send
  audit, item feedback, the dashboard, the admissions filter and the
  bot's send paths) names its evidence, and one function decides. These
  close a row on their own: your word or click, a standing rule, a
  duplicate, a draft, event or scheduled send that names the row, your
  reply on a row that owes a reply, your archive of a detector row's own
  mail, and the evidence a row declares with `closes_on`.
- **Everything else is a proposal.** The row stays open, and the bot
  posts one card in your DM: Close all, or one by one with Close or
  Still open. The briefings list such rows on a "Looks done?" line and
  keep them out of the queue. Model lanes (the briefing, the audit, the
  mail tick) only propose; a plain `ledger.py close` from a lane records
  a proposal and says so.
- **"Still open" and a reopen hold.** No evidence from before them closes
  or proposes the row again, under any signal name. Newer evidence on
  such a row proposes; only your word, a duplicate or a send that names
  the row closes it.
- **A send closes what its draft names.** The draft verbs take
  `--ledger-id` (Outlook and Gmail). A send (the Send button, Sent
  myself, Handled, or a send from Outlook) closes the rows its draft
  names and the thread's reply row; other rows on the thread are
  proposed, because a reply in a thread can be about something else in
  it.
- **A row declares what finishes it:** `ledger.py add --closes-on
  reply|submission|event|manual`.
- **The EA's own mail moves never read as your archive.** Every move the
  EA makes is recorded (owner-private); `ledger_sync` closes one row per
  archived mail, with no sweep of the thread, and a close archives the
  thread only when nothing on it is still open.
- **A history.** Every close, reopen, proposal, confirm and reject is a
  `ledger_events` row; `ledger.py closure-report --days N` counts
  per signal the closes later reopened, the proposals confirmed and
  rejected, and the closes you had to state.
- New ledger verbs: `propose`, `confirm` (owner only), `reject`,
  `proposals`, `closure-report`. `close` takes `--user-said`,
  `--duplicate-of`, `--user-rule`, `--no-sweep`.
- On the labelled corpus of 107 past cases: no wrong closes, 96% of done
  rows closed or proposed, 68% closed with no click.

### Also

- **A kept email that asks for something now reaches the ledger.** Under
  `mail = enforce`, mail on the keep-from-Anthropic list reached only the
  remote digest, which nothing reads; an AE recommendation nudged three
  times from ScholarOne made no row and missed its date. The mail tick
  writes a row from the remote model's record (subject, one-line
  summary, ask, deadline; no text), typed by the record's state, folds
  repeat nudges onto it, and proposes its close from the thread's records.
- **Mail rows are typed by the record.** A dated todo or decision makes
  a `deadline` row, an undated one a `task` row; archiving the nudge no
  longer closes the work it was about. A dated reminder the model files
  as FYI is repaired to a todo.
- `ledger.add_entry` takes `deadline` and `metadata`.
- **The router's always-on work runs with the resident off.** The
  late-draft sweep, the Outlook-send check and the outbox drain sat
  behind `resident_mode`, so a cron agent's draft got no Send card and a
  card whose draft was sent from Outlook kept its buttons.
- **Tool gateway.** The step budget counts the current turn only and
  does not apply to a request with no tools; call markup never reaches a
  reply.
- **The EA says "chat", not "Slack"**, in rule sources, confirmations,
  room notes and the guides.

### Upgrade

- Add the hourly closure check to your crontab (SETUP.md, "Background
  maintenance"): `closure_scrubber.py check` at 20 past the hours
  between briefings.
- The `ledger_events` table is created on first use. Existing rows keep
  working; a row with no `closes_on` follows its type.

## v1.0.1 (2026-10-14)

Two fixes to v1.0.0, found on the author's install the same evening.

- **The resident could pass the owner test.** v1.0.0 moved the private
  directory's default to `.ea-private` in the calling user's own home.
  A resident process whose home holds such a directory then counted as
  an owner process, so the ledger, the project store and the style
  profiles ran the owner-only database checks as the EA user and
  refused a WAL sidecar the owner's processes had created
  (`UnsafeDatabase`); the EA recorded nothing on such a turn.
  `owner_trust.is_owner_process()` now answers False for the process
  whose own home holds the resolved EA tree, whatever it keeps at its
  own `.ea-private`. The doctor asks the EA user itself ("resident
  trust") and fails when it answers as the owner.
- **The pipeline arm was never drawn.** The remote-LLM config loader
  dropped `ab.arm`, so a window set to `pipeline` drew the on-prem
  harness arm. The loader keeps the key. The pipeline also marks a
  solver option a p1/p2 token penalised in the pick listing and names
  the preference beside the time in the channel line.

## v1.0.0 (2026-10-14)

The first release meant for an install other than the author's. Three
install profiles (`email`, `review-only`, `assistant`), chat on a
self-hosted Zulip server or on Slack, and an optional remote writer.

### What is in it

- **Email triage and the obligations ledger.** Outlook through the
  Microsoft Graph API; every actionable mail becomes a ledger row that
  closes from evidence (replies, calendar responses, archives). Morning
  and afternoon briefings, a weekly audit, intraday intake.
- **Drafts in your voice.** Per-contact style profiles from sent mail;
  bodies written by the `email-author` subagent on Claude, or by the
  **remote writer** on any OpenAI-compatible https endpoint you run
  (`remote_llm.py init ... --drafting remote`; SETUP.md, "Optional:
  Remote writer"). Every draft is reviewed on one card (Send, Edit,
  Handled, Sent myself, Cancel) before anything leaves.
- **Chat on Zulip or Slack.** One interface behind both. Zulip is the
  recommended platform: the compose stack in `deploy/zulip/`, the
  bootstrap and switch scripts, topics as threads, reaction chips as
  buttons. `#ea-<project>` rooms with a persistent specialist session,
  `#tmp-` rooms that mirror a session, a private line for every
  confirmation card.
- **Scheduling.** An OR-tools solver over Outlook and Google calendars,
  rules kept as tokened events on an EA-Managed calendar, reschedule
  detection, poll filling, holds the EA parks and clears itself, and a
  Create, Reschedule or Delete button for every real event.
- **Projects, people and standing rules.** The project store and its
  context packs; preferences recorded in your own words and injected by
  scope into every prompt.
- **Safety model.** The LLM runs as a sandboxed Unix user that holds no
  send-capable credential; mail and calendar writes go through a
  mediator that runs as you; sending, event creation, moves, deletes and
  deferred sends need a one-time token the bot mints only after your
  click.
- **Plugins.** Scheduled plugins on cron with their own channel;
  interactive plugins loaded by keyword.
- **Optional layers.** The remote-LLM lanes beyond the writer (the mail
  gate, digests, briefings, a scheduling agent with a Claude backstop),
  the deck builder, GitHub Pages sites, Overleaf pushes, the doc-review
  pull-request flow, the backup mirror. Each is off until you enable it.

### Changed for this release

- The remote writer's API key is `REMOTE_LLM_API_KEY` in the owner's
  `secrets.env`. `remote_llm.py init --endpoint <https URL> --model
  <name> [--drafting remote]` writes the switch file; `/setup` offers
  the writer as its last optional screen; the doctor reports every
  remote switch in force.
- Owner-specific values moved from the code and the skills into config:
  group lists (`group-senders.json`), deadline sender categories
  (`deadline-senders.json`), the GitHub bot identity, the doc-review
  repo and the published sites (`github.json`), family members
  (`user-profile.json` `family`) and family calendars
  (`scheduling-preferences.json` `family_calendars`). The code ships no
  personal fallback for any of them.
- The owner's private directory defaults to `.ea-private` in the
  owner's own home; the sentinel reads the checkout it runs from and
  `~/crontab.master`; resident state files live under the EA user's
  tree. The Zulip compose file takes the host and the admin address
  from `deploy/zulip/.env` (`ZULIP_EXTERNAL_HOST`, `ZULIP_ADMIN_EMAIL`).
  The mirror requires `MIRROR_DEVICE`.
- The documentation, the skills and the EA's topic guides describe "the
  user" and "the owner"; command examples use `/home/<you>` and
  placeholders.

### Known limits

- The install is written for a CU Boulder account: `colorado.edu` is
  the home domain in several triage heuristics, the reimbursement
  adapter targets the CU CS finance form, and the admissions filter
  reads CU wording. Another institution needs those defaults changed.
- `America/Denver` is the fallback timezone in a few modules when
  `scheduling-preferences.json` has no `timezone`.
- The AE reviewer-coverage check, the budget-justification helper and
  the Teams DM harvest are tuned to one person's roles and tenant.
- CI runs the lints and the template checks; the test wall runs on the
  developer's machine (`python3 tests/run_wall.py`).

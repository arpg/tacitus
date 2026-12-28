"""The install questions, as data both front ends read.

`scripts/install/user_init.py` asks them at the terminal (or takes them
from `--answers FILE`); `scripts/install/setup_web.py` sends them to the
setup page and resolves what the page posts. Each phase is a dict:

    id        the phase name (`user_init.py --phase <id>`)
    header    the terminal's section header
    title     the page's screen title
    web       True when the page shows the phase
    intro     lines the terminal prints after the header (the page joins
              them into paragraphs); `{private_dir}` names the
              owner-private directory
    web_intro the page's intro, when the terminal's does not fit there
    why       why the step asks and how the answers help (PHASE_WHY;
              both front ends and the /setup skill show it)
    questions the questions, in the order they are asked
    repeat    keys asked again, as one more entry, while `again` says yes
              (the terminal's loop; an answers file and the page give one)
    again     the terminal's "add another" question

Each question is a dict:

    key        the answer key (docs/install-testing.md lists them)
    label      the terminal prompt; `{other-key}` takes an earlier answer
    web_label  the page's label, when the prompt does not read well there
    kind       text | secret | yesno | list | int | time | choice | accounts
               (accounts: a list of picks, each "kind:address", offered
               from the accounts this machine knows, setup_accounts.py)
    default    a list of sources, the first with a value wins:
               ["ex", file, "dotted.path"]  the existing config file
               ["answer", key]              an earlier answer
               ["domain_of", key]           the domain of an address answer
               ["first_of", key]            the first item of a list answer
               ["ctx", name]                a fact of this install
               ["literal", value]
    example    a list hint, as a string or as sources
    required   an empty answer with no default is an error
    check      email | emails | domains | timezone | url | host | login
    min        the least an `int` takes
    choices    [[value, page text, alias, ...], ...]
    choices_from  "accounts": the choices are the picks of that answer
               (pick_choices), made when the question is asked
    derive     a name in DERIVE: the question is never asked; its value
               comes from the answers before it (mail-source from the
               accounts picked), so the writers read it as before
    must       a yes/no that must be yes
    when       a condition, or a list of them that all hold:
               {"key": k, "is": v} | {"key": k, "in": [...]} |
               {"key": k, "not_in": [...]}, or "ctx" in place of "key"
               (a fact of the install, or an answer of an earlier phase
               the front end has recorded, such as the pack); on a list
               of picks, {"key": k, "has": kind} (a pick of that kind),
               {"key": k, "mail": kind} (the pick whose mail is read,
               mail_pick, is of that kind) and {"key": k, "picks_over": n}
    quiet      True: while `when` fails the question is not asked and
               takes its default, so its writer still writes the key
               (the academic questions on another pack); without it a
               question whose condition fails has no value
    variants   [{"when": condition, "label": text}, ...]: the first whose
               condition holds gives the label in place of `label` (the
               page's label too); the conditions are read like `when`
    note       lines the terminal prints before the question (the page
               shows them as help)
    why        why the question is asked and how the answer helps, in a
               sentence or two (WHY, keyed by the question's key; the
               terminal prints it before the prompt, the page shows it
               above the help, and tests hold every question to one)
    notice     the README's "Your responsibility" paragraph goes before it
    terminal_only  only the terminal asks it (it acts at once: a sign-in,
               a scan, a loop)
    later      set from LATER: where the question is asked instead of the
               first run (first-week:<id>, first-use or settings); the
               first run gives it its default

Text a person reads (a label, a note, an intro, a why) says `{assistant}`
where the assistant's name goes; `named` puts in the name from the
install's brand (docs/brand.md) when a front end shows the text.

A value comes in the shape an answers file gives it: a yes/no is a JSON
boolean or a string starting with "y"; a list is a JSON list or a
comma-separated string; anything else is text. An absent or empty value
takes the default. `parse` turns a raw value into a typed one, `problem`
says what is wrong with it, and `walk` runs a phase's questions in order
with a front end's own way to answer each.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

README = Path(__file__).resolve().parents[2] / "README.md"
NOTICE_HEADING = "## Your responsibility"

TIERS = ("ask-first", "do-and-tell", "fire-and-forget")
# What a person reads for each tier, beside the key autonomy-tiers.json
# stores; either one answers a tier question at the terminal.
TIER_LABELS = {"ask-first": "ask first", "do-and-tell": "do it and tell me",
               "fire-and-forget": "do it quietly"}
# (task key, what the terminal calls it, the default tier when the user
# sets each tier), in the order autonomy-tiers.json lists them.
TASK_TYPES = (
    ("draft_email_response", "Drafting email responses", "ask-first"),
    ("send_scheduling_availability", "Sending scheduling availability", "ask-first"),
    ("upload_letter_of_recommendation", "Uploading letters of recommendation", "do-and-tell"),
    ("prep_reimbursement_email", "Preparing reimbursement emails", "ask-first"),
    ("create_calendar_hold", "Creating calendar holds/focus blocks", "do-and-tell"),
    ("archive_organize_inbox", "Archiving/organizing processed inbox items", "do-and-tell"),
    ("update_obligations_ledger", "Updating the obligations ledger", "fire-and-forget"),
    ("post_slack_summary", "Posting briefing summaries to the chat", "fire-and-forget"),
)

# The assistant's name in the text a person reads (docs/brand.md). The
# questions, notes, intros and whys say {assistant} where it goes; `named`
# puts the install's name in when a front end shows them (describe and
# label_of here, the terminal's printing in user_init.py).
ASSISTANT = "{assistant}"
DEFAULT_ASSISTANT = "Tacitus"

PROFILE_FILE = "user-profile.json"
SCHED_FILE = "scheduling-preferences.json"
AUTONOMY_FILE = "autonomy-tiers.json"


def _ex(file: str, path: str) -> list:
    return ["ex", file, path]


def _lit(value) -> list:
    return ["literal", value]


def _q(key: str, label: str, kind: str = "text", **kw) -> dict:
    return {"key": key, "label": label, "kind": kind, **kw}


# The ctx profile is a mode (preprocessor/ea_config.py PROFILES): the two
# chat modes ask about the chat; the reviewer has none.
_CHAT_PROFILE = {"ctx": "profile", "not_in": ["reviewer"]}
_REVIEWER = {"key": "profile", "is": "reviewer"}
# The three modes, one plain line each (ea_config.PROFILE_SUMMARY says the
# same; tests/test_setup_modes.py holds the two together).
MODE_LINES = {
    "reviewer": "No chat. It reads your mail and calendar, leaves reply drafts in your "
                "mailbox, and writes you a report when you want one.",
    "assistant": "One chat on your phone. It drafts replies, finds meeting times and asks "
                 "before anything goes out.",
    "collaborator": "The assistant, plus a separate chat room for each big project.",
}
_CHAT_ASKED = [_CHAT_PROFILE, {"ctx": "chat", "not_in": ["web"]}]
# The pack the install runs (preprocessor/packs.py): user_init.context
# reads it, and the identity phase's work-kind answer replaces it for the
# phases after it. Only the academic pack is asked the academic questions;
# on any other pack they keep their defaults (`quiet`).
ACADEMIC = "academic"
_ACADEMIC_PACK = {"ctx": "pack", "is": ACADEMIC}
_ACADEMIC_KIND = {"key": "work-kind", "is": ACADEMIC}
_WEB_CHOSEN = [_CHAT_PROFILE, {"key": "chat-platform", "is": "web"}]
# The web chat's defaults (docs/webchat.md, Config) and the HTTPS port
# docs/SETUP.md "Web chat" publishes it on with `tailscale serve`.
WEB_PORT = 8470
WEB_BASE_PATH = "/chat"
WEB_SERVE_PORT = 8444


# The tasks only the academic pack has.
ACADEMIC_TASKS = ("upload_letter_of_recommendation",)


def _tier_question(i: int, task: str, desc: str, tier: str) -> dict:
    when = {"key": "conservative-defaults", "is": False}
    extra = {"when": [when, _ACADEMIC_PACK], "quiet": True} if task in ACADEMIC_TASKS \
        else {"when": when}
    q = _q("tier-" + task.replace("_", "-"), f"  {desc}", "choice",
           web_label=desc, choices=[[t, f"{TIER_LABELS[t]} ({t})", TIER_LABELS[t]] for t in TIERS],
           default=[_lit(tier)], **extra)
    if i == 0:
        q["note"] = ["\n  For each task type, choose ask first (ask-first), do it and tell me",
                     "  (do-and-tell), or do it quietly (fire-and-forget).\n"]
    return q


def _preprocessor_on_path() -> None:
    path = str(Path(__file__).resolve().parents[2] / "preprocessor")
    if path not in sys.path:
        sys.path.append(path)  # appended: never shadows a module the caller has


def work_kind_choices() -> list[list[str]]:
    """The packs the repository ships (preprocessor/packs.py) as the
    choices of `work-kind`: [id, "id: what it is for", n, aliases...],
    general last, so the academic pack is 1 as it was the only kind
    before."""
    _preprocessor_on_path()
    try:
        import packs
        names = sorted(packs.names(), key=lambda n: n == packs.DEFAULT)
        rows = []
        for i, n in enumerate(names, 1):
            meta = packs._pack(n)["meta"]
            rows.append([n, f"{n}: {meta['for']}", str(i), *meta.get("aliases", [])])
        if rows:
            return rows
    except Exception:  # noqa: BLE001 - the question still offers the two shipped packs
        pass
    return [["academic", "academic: teaching or research", "1"],
            ["general", "general: any other work", "2"]]


def pack_of_address(addr) -> str | None:
    """The pack an address suggests: academic for a university address
    (role_vocabulary.academic_signal's test), else general; None for no
    address."""
    if not isinstance(addr, str) or "@" not in addr:
        return None
    _preprocessor_on_path()
    try:
        import role_vocabulary
        return "academic" if role_vocabulary._academic_domain(addr) else "general"
    except Exception:  # noqa: BLE001
        return "general"


def accounts_source():
    """scripts/install/setup_accounts.py, the one list of the accounts this
    machine knows (the page, the terminal and the /setup skill read it)."""
    here = str(Path(__file__).resolve().parent)
    if here not in sys.path:
        sys.path.append(here)
    import setup_accounts
    return setup_accounts


def published_graph_client_id() -> str:
    """The project's published Graph client id (preprocessor/published_apps.py,
    docs/published-oauth-apps.md), "" until the maintainer registers it."""
    _preprocessor_on_path()
    import published_apps
    return published_apps.PUBLISHED_GRAPH_CLIENT_ID


def assistant_name() -> str:
    """The assistant's name from the install's brand (preprocessor/brand.py,
    which honours EA_BRAND_FILE), or DEFAULT_ASSISTANT when the brand
    cannot be read."""
    _preprocessor_on_path()
    try:
        import brand
        return brand.assistant()
    except Exception:  # noqa: BLE001 - a question always gets a name
        return DEFAULT_ASSISTANT


def named(text, name: str | None = None):
    """`text` with the assistant's name in place of each {assistant}; any
    other value as it is."""
    if not isinstance(text, str) or ASSISTANT not in text:
        return text
    return text.replace(ASSISTANT, name or assistant_name())


def _auth_phase(published: bool) -> dict:
    """The auth phase. With the project's published Graph app registered
    (`published`), its sign-in comes first, as 0, and is the default; the
    registration methods keep their numbers 1 to 4, so an answers file or a
    habit that names one by number still means it, and the registration
    questions follow only them. Without it, the phase offers the
    registration methods alone, as it always has."""
    # The accounts list comes first: Outlook's questions follow when an
    # Outlook account is picked, Gmail's when the mail read is Gmail's. A
    # person with no Microsoft account picks a Gmail account and is asked
    # nothing about Microsoft.
    outlook = {"key": "accounts", "has": "outlook"}
    gmail = {"key": "accounts", "mail": "gmail"}
    outlook_mail = {"key": "accounts", "mail": "outlook"}
    registration = [outlook, {"key": "graph-auth-method",
                              "not_in": ["skip", "published"] if published else ["skip"]}]
    secret = [outlook, {"key": "graph-auth-method", "in": ["confidential"]}]
    sign_in = [outlook, {"key": "graph-auth-method", "not_in": ["skip"]}]
    # (value, page text, the terminal menu's two columns and its second line)
    rows = [
        ["confidential", "confidential: auth-code flow and a client secret "
                         "(public client flows off)",
         "confidential  Auth-code flow + client secret",
         "(app registration; public client flows OFF)"],
        ["device_code", "device_code: a code you enter in any browser "
                        "(public client flows on)",
         "device_code   MSAL device code", "(app registration; public client flows ON)"],
        ["interactive", "interactive: a browser sign-in on this machine",
         "interactive   MSAL browser sign-in", "(app registration; public-client redirect URI)"],
        ["skip", "skip: set up later", "skip          Set up later", ""],
    ]
    web_intro = [
        "  {assistant} reads Outlook through your organization's app registration.",
        "  Give its values here; the sign-in itself runs on the machine after",
        "  this page, and the last screen has the command. docs/AUTHENTICATION.md",
        "  says how to pick a method. With no app registration, choose skip:",
        "  docs/it-request.md asks IT for one, and the owner plugin",
        "  outlook-web-auth can supply the token instead.",
    ]
    if published:
        rows.insert(0, ["published", "published: sign in with Microsoft, no registration "
                                     "(the Tacitus app; your IT consents once)",
                        "published     Sign in with Microsoft (no registration)",
                        "(the Tacitus app; your IT consents once)"])
        web_intro = [
            "  Sign in with Microsoft through the Tacitus app: no app registration,",
            "  and your institution's IT consents once for everyone",
            "  (docs/it-request.md, 'No registration: consent to the Tacitus app').",
            "  The sign-in itself runs on the machine after this page, and the last",
            "  screen has the command. With your own app registration, choose its",
            "  method and give its values; docs/AUTHENTICATION.md says how to pick.",
        ]
    first = 0 if published else 1
    menu: list[str] = []
    for n, row in enumerate(rows, first):
        menu.append(f"    {n}) {row[2]}")
        if row[3]:
            menu.append(f"                     {row[3]}")
    methods = [[row[0], row[1], str(n)] for n, row in enumerate(rows, first)]
    return {
        "id": "auth", "web": True,
        "header": "Phase 8: Your accounts",
        "title": "Your accounts",
        "web_intro": ["  Pick your mail and calendar accounts from the ones this computer",
                      "  knows, or add one. With an Outlook account, the questions under the",
                      "  list say how {assistant} signs in to Microsoft.", *web_intro],
        "intro": [
            "  {assistant} needs access to your email and calendar. First pick your",
            "  accounts from the ones this computer knows (or add one); then the",
            "  questions for each kind of account follow.\n",
            "  For an Outlook account, {assistant} signs in to Microsoft Graph:",
            *menu,
            "  See docs/AUTHENTICATION.md for how to pick. With no app registration,",
            "  the owner plugin outlook-web-auth can supply the token (skip here, then",
            "  see https://github.com/arpg/tacitus-plugin-outlook-web-auth).\n",
            "  With no Microsoft account, pick only a Gmail account: the Microsoft",
            "  questions are then skipped, and Gmail and the same Google account's",
            "  calendar are read instead.\n",
        ],
        "questions": [
            _q("accounts", "Your accounts", "accounts", web_label="Your accounts",
               note=["\n  Each account you pick is yours: its mail counts as yours, and its",
                     "  calendar counts toward your free time. One of them holds the mail",
                     "  {assistant} works on.\n"],
               default=[["ctx", "account_picks"], _lit(["outlook:"])]),
            _q("mail-account", "Which account's mail should {assistant} work on",
               "choice", web_label="The account whose mail {assistant} works on",
               choices=[], choices_from="accounts",
               when={"key": "accounts", "picks_over": 1},
               default=[["ctx", "recorded_mail_pick"]]),
            # What the questions below and the writers read, from the picks:
            # where the mail is, and the Gmail account when it is Gmail.
            _q("mail-source", "Where is your mail (outlook or gmail)", "choice",
               choices=[["outlook", "outlook: Outlook or Microsoft 365", "1"],
                        ["gmail", "gmail: Gmail or Google Workspace", "2"]],
               derive="mail-kind"),
            _q("gmail-account", "Your Gmail address", check="email", derive="gmail-address"),
            # A new Gmail install only: one that has signed in keeps what it
            # has, and the published client asks once Google approves the
            # scope (published_apps.gmail_labels_offered).
            _q("gmail-labels", "Let {assistant} change your Gmail labels?", "yesno",
               web_label="Let {assistant} change your Gmail labels",
               default=[_lit(True)], when=[gmail, {"ctx": "gmail_labels_ask", "is": True}]),
            _q("gmail-sign-in-now", "Sign in to Gmail and Google Calendar now?", "yesno",
               default=[_lit(True)], when=gmail, terminal_only=True),
            _q("graph-auth-method", f"Graph auth method [{first}-4]", "choice",
               web_label="How {assistant} signs in to Microsoft Graph",
               choices=methods, when=outlook,
               default=([["ctx", "graph_method"]] if published else []) + [_lit(str(first))]),
            _q("graph-client-id", "Application (client) ID", required=True, when=registration),
            _q("graph-tenant-id", "Tenant ID (blank = multi-tenant 'common')", when=registration),
            _q("graph-redirect-uri", "Redirect URI (Web platform)", check="url",
               default=[_lit("http://localhost:8400/callback")], when=secret),
            _q("graph-client-secret", "Client secret value", "secret", required=True,
               when=secret),
            _q("graph-sign-in-now", "Sign in to Microsoft Graph now?", "yesno",
               default=[_lit(True)], when=sign_in, terminal_only=True),
            _q("google-calendar-now", "Set up Google Calendar now?", "yesno",
               note=["\n  --- Google Calendar ---\n"], default=[_lit(True)], terminal_only=True,
               when=outlook_mail),
            _q("slack-bot-token", "Slack Bot Token (xoxb-..., or 'skip')", "secret",
               web_label="Slack bot token (xoxb-...; empty skips it)",
               note=["\n  --- Slack ---\n",
                     "  {assistant} talks to you in a private Slack channel.",
                     "  You need a Bot Token (xoxb-...) and App Token (xapp-...).\n"],
               default=[_lit("skip")], when=_CHAT_ASKED),
            _q("slack-app-token", "Slack App Token (xapp-..., or 'skip')", "secret",
               web_label="Slack app token (xapp-...; empty skips it)",
               default=[_lit("skip")], when=_CHAT_ASKED),
            _q("slack-channel-id", "Slack channel ID for {assistant} (C..., or 'skip')",
               default=[_lit("skip")], when=_CHAT_ASKED),
            _q("slack-channel-name-env", "Slack channel name for {assistant} (or 'skip')",
               default=[_lit("skip")], when=_CHAT_ASKED),
            _q("slack-owner-id", "Your Slack member ID (U..., or 'skip')",
               default=[_lit("skip")], when=_CHAT_ASKED),
        ],
    }


PHASES: list[dict] = [
    {
        "id": "profile", "web": True,
        "header": "Mode and Notice",
        "title": "Mode",
        "intro": [
            "  The mode decides how you work with {assistant} and which questions follow.",
            "  Most people pick assistant. You can change the mode later.",
            "",
        ],
        "questions": [
            _q("profile", "Mode (reviewer, assistant or collaborator)", "choice",
               web_label="Mode",
               choices=[[mode, f"{mode}: {line}"] for mode, line in MODE_LINES.items()],
               default=[["ctx", "recorded_profile"], _lit("assistant")]),
            _q("drafting", "Leave reply drafts in your mailbox for you to send?", "yesno",
               default=[["ctx", "recorded_drafting"], _lit(True)], when=_REVIEWER),
            _q("reports", "When should your report come (weekdays, daily or none)?", "choice",
               web_label="When your report comes",
               choices=[
                   ["weekdays", "weekdays: each weekday morning"],
                   ["daily", "daily: every morning, weekends too"],
                   ["none", "none: only when you ask for one"],
               ],
               default=[["ctx", "recorded_reports"], _lit("weekdays")], when=_REVIEWER),
            _q("acknowledged", "Have you read the notice above, and do you accept that what "
                               "{assistant} sends and files under your name is yours?", "yesno",
               web_label="I have read the notice and accept that what {assistant} sends and files "
                         "under my name is mine",
               notice=True, must=True, default=[_lit(False)],
               when={"ctx": "acknowledged", "is": False}),
        ],
    },
    {
        "id": "identity", "web": True,
        "header": "Phase 1: Identity & Profile",
        "title": "You",
        "intro": [
            "  Basic information about you. This is used for drafting emails,",
            "  scheduling, and letter composition.\n",
        ],
        "questions": [
            _q("full-name", "Full name", required=True, default=[_ex(PROFILE_FILE, "name")]),
            _q("work-email", "Primary work email", required=True, check="email",
               default=[_ex(PROFILE_FILE, "email")]),
            _q("work-kind", "What kind of work do you do", "choice",
               web_label="What kind of work you do",
               choices=work_kind_choices(),
               default=[["ctx", "recorded_pack"], ["pack_of", "work-email"], _lit("general")]),
            _q("role-description", "Role description (title, focus area)",
               default=[_ex(PROFILE_FILE, "role_description")]),
            _q("department", "Department", default=[_ex(PROFILE_FILE, "department")]),
            _q("university", "Organization", default=[_ex(PROFILE_FILE, "university")],
               variants=[{"when": _ACADEMIC_KIND, "label": "University/Organization"}]),
            _q("office", "Office location (optional)", default=[_ex(PROFILE_FILE, "office")]),
            _q("slack-channel-name", "Slack channel where {assistant} posts to you",
               default=[_ex(PROFILE_FILE, "slack_channel_name"), _lit("ea-assistant")]),
            _q("bio-blurb", "Brief professional bio (for letter drafting, optional)",
               default=[_ex(PROFILE_FILE, "bio_blurb")]),
            _q("calendar-accounts", "Google Calendar email(s), comma-separated", "list",
               check="emails", example="you@gmail.com, family@gmail.com",
               note=["\n  {assistant} reads these calendars and can put an event on one. An",
                     "  address here never counts as you: a shared or family calendar goes in",
                     "  this list alone. If one is your own account, add it to your other",
                     "  addresses too.\n"],
               default=[_ex(PROFILE_FILE, "calendar_accounts")]),
            _q("other-addresses", "Your other addresses, comma-separated (optional)", "list",
               check="emails", example="you@gmail.com",
               note=["\n  Your own addresses besides your work email, such as a personal Gmail.",
                     "  Mail from them counts as yours. A shared or family address does not",
                     "  go here.\n"],
               default=[_ex(PROFILE_FILE, "alt_emails")]),
            _q("institution-name", "Institution name",
               note=["\n  Your institution. CLAUDE.md names none; these answers are rendered",
                     "  into the install overlay that every session carries.\n"],
               default=[_ex(PROFILE_FILE, "institution.name"), ["answer", "university"]]),
            _q("institution-domains", "Mail domains that count as internal, comma-separated",
               "list", check="domains",
               example=[["domain_of", "work-email"], _lit("example.edu")],
               default=[_ex(PROFILE_FILE, "institution.domains"), ["domain_of", "work-email"]]),
            _q("institution-related-domains",
               "Other domains of your organization that count as internal (optional)",
               "list", check="domains", example="med.example.edu",
               default=[_ex(PROFILE_FILE, "institution.related_domains")],
               variants=[{"when": _ACADEMIC_KIND,
                          "label": "Sister-campus domains the admissions filter treats as internal (optional)"}]),
            _q("institution-safety-rail-domain",
               "Safety-rail domain (a first email outside it is never sent on its own)",
               default=[_ex(PROFILE_FILE, "institution.safety_rail_domain"),
                        ["first_of", "institution-domains"]]),
            _q("video-platform", "Video-meeting platform",
               default=[_ex(PROFILE_FILE, "institution.video.platform"), _lit("Zoom")]),
            _q("video-link", "Your personal meeting link on it (optional)", check="url",
               default=[_ex(PROFILE_FILE, "institution.video.link"),
                        _ex(PROFILE_FILE, "zoom_link")]),
        ],
    },
    {
        "id": "scheduling", "web": True,
        "header": "Phase 2: Scheduling Preferences",
        "title": "Scheduling",
        "intro": [
            "  These control how {assistant} proposes meeting times, protects your",
            "  focus blocks, and handles VIP contacts.\n",
        ],
        "questions": [
            _q("timezone", "Timezone (IANA format)", check="timezone",
               default=[_ex(SCHED_FILE, "timezone"), ["ctx", "detected_timezone"]]),
            _q("cluster-meetings", "Cluster meetings together (protect focus blocks)?", "yesno",
               note=[
                   "  Working hours, no-meeting days, lunch, and time-of-day preferences",
                   "  are NOT stored in config anymore. They live as tokened recurring",
                   "  events on your EA-Managed Google calendar, so you can drag/edit them",
                   "  any time without a config change. Tokens (leading word of the title):",
                   "    wh = working hours (meetings only inside these)",
                   "    nm = no meetings (protected)   p0/p1/p2 = hard/soft/preference",
                   "    wr = working remotely (informational)",
                   "  After setup, add to the EA-Managed calendar e.g. 'wh Working Hours'",
                   "  9-5 Mon-Fri, 'nm Lunch' 12-1, and 'nm No-meeting Friday' (all day).",
                   "  See skills/scheduling-rules.md for the full model.\n",
                   "\n  Meeting scheduling behavior:",
               ],
               default=[_ex(SCHED_FILE, "slot_selection.prefer_contiguous"), _lit(True)]),
            _q("default-duration-minutes", "Default meeting duration (minutes)", "int", min=5,
               default=[_ex(SCHED_FILE, "slot_selection.preferred_duration_minutes"), _lit(30)]),
            _q("vip-end-time", "Extended end time for VIP contacts", "time",
               note=["\n  VIP contacts get extended hours and more time options."],
               default=[_lit("17:00")]),
            _q("google-calendars", "Google Calendar email(s) that block availability", "list",
               check="emails", example="you@gmail.com",
               default=[["ctx", "recorded_google_calendars"]],
               note=["\n  Calendar configuration:",
                     "  Your Outlook calendar is always included (via Graph API)."]),
        ],
    },
    {
        "id": "inbox", "web": True,
        "header": "Phase 3: Inbox Management Philosophy",
        "title": "Inbox",
        "intro": [
            "  {assistant} can treat your inbox in different ways:\n",
            "  INBOX ZERO: Your inbox is a task queue. Every message in it is a",
            "  potential action item. When you archive an email, it means 'handled.'",
            "  {assistant} reads your entire inbox on each run.\n",
            "  RELAXED: Your inbox is for reference. You may keep emails around",
            "  without them being action items. Obligations are tracked",
            "  independently via the ledger. {assistant} reads only recent messages.\n",
        ],
        "questions": [
            _q("inbox-zero", "Use Inbox Zero philosophy?", "yesno", default=[_lit(True)]),
            _q("archive-as-completion", "Enable archive-as-completion?", "yesno",
               when={"key": "inbox-zero", "is": True},
               note=["",
                     "  ARCHIVE-AS-COMPLETION: When you manually archive an email (from",
                     "  Outlook, your phone, etc.), {assistant} automatically marks the",
                     "  corresponding tracked item as 'done.'\n"],
               default=[["ctx", "archive_completes"], _lit(True)]),
            _q("stale-thread-days", "Stale thread threshold (days)", "int", min=1,
               note=["", "  STALE THREAD THRESHOLD: How many days without a reply before",
                     "  {assistant} flags a conversation as potentially dropped?\n"],
               default=[_lit(3)]),
        ],
    },
    {
        "id": "autonomy", "web": True,
        "header": "Phase 4: Autonomy Tiers",
        "title": "Autonomy",
        "intro": [
            "  {assistant} has three levels of autonomy, set for each kind of task:\n",
            "    ask first (ASK-FIRST): it asks in the chat and waits for your OK.",
            "    do it and tell me (DO-AND-TELL): it acts, then tells you in the chat.",
            "    do it quietly (FIRE-AND-FORGET): it acts and lists it in the next briefing.\n",
        ],
        "questions": [
            _q("conservative-defaults",
               "Start with conservative defaults (all user-facing tasks = ask first)?", "yesno",
               default=[_lit(True)]),
            *[_tier_question(i, *t) for i, t in enumerate(TASK_TYPES)],
            _q("auto-promote-threshold",
               "\nAuto-promote threshold (after N successes without edits, suggest promotion)",
               "int", min=1,
               default=[_ex(AUTONOMY_FILE, "escalation_rules.promote_after_n_successes.threshold"),
                        _lit(5)]),
        ],
    },
    {
        "id": "groups", "web": True,
        "header": "Phase 5: Group Email Lists",
        "title": "Group lists",
        "intro": [
            "  If you belong to group email lists (scouts, church, HOA, department",
            "  committees, etc.) that produce reply-all storms, {assistant} can detect",
            "  these and offer to summarize them instead of treating each reply as",
            "  a separate action item.\n",
        ],
        "questions": [
            _q("groups-configure", "Do you have group email lists to configure?", "yesno",
               default=[_lit(False)]),
            _q("group-name", "Group name (e.g., 'book_club', 'hoa')", required=True,
               when={"key": "groups-configure", "is": True}),
            _q("group-addresses", "  Email addresses in '{group-name}' group (comma-separated)",
               "list", check="emails", example="alice@gmail.com, bob@gmail.com",
               when={"key": "groups-configure", "is": True}),
        ],
        "repeat": ["group-name", "group-addresses"],
        "again": _q("group-add-another", "\nAdd another group?", "yesno",
                    default=[_lit(False)], terminal_only=True),
    },
    {
        "id": "deadlines", "web": True,
        "header": "Phase 6: Deadline Sender Categories",
        "title": "Deadline senders",
        "intro": [
            "  When {assistant} detects deadline keywords in emails, it can categorize",
            "  them by the sender's domain. This helps prioritize: a grant deadline",
            "  from nsf.gov is different from a utility bill from your HOA.\n",
            "  Examples:",
            "    example.edu   -> university",
            "    nsf.gov       -> grants",
            "    statefarm.com -> financial",
            "    irs.gov       -> taxes\n",
        ],
        "questions": [
            _q("deadlines-configure", "Configure deadline sender categories?", "yesno",
               default=[_lit(False)]),
            _q("deadline-domain", "Sender domain (e.g., 'nsf.gov')", required=True,
               check="domain", when={"key": "deadlines-configure", "is": True}),
            _q("deadline-category", "  Category for '{deadline-domain}'",
               default=[_lit("general")], when={"key": "deadlines-configure", "is": True}),
        ],
        "repeat": ["deadline-domain", "deadline-category"],
        "again": _q("deadline-add-another", "Add another?", "yesno",
                    default=[_lit(True)], terminal_only=True),
    },
    {
        "id": "style", "web": True,
        "header": "Phase 7: Response Style Defaults",
        "title": "Reply style",
        "intro": [
            "  How should {assistant} draft responses? These are defaults that can",
            "  be overridden per-contact based on writing style analysis.\n",
        ],
        "questions": [
            _q("style-default", "Default style",
               default=[_lit("Propose 2-3 specific times. Short, professional.")]),
            _q("style-internal", "Style for colleagues at your organization",
               default=[_lit("Friendly but efficient.")]),
            _q("style-external-academic", "Style for external academics",
               default=[_lit("Professional, slightly more formal. Include timezone.")],
               when=_ACADEMIC_PACK, quiet=True),
            _q("style-student", "Style for students", default=[_lit("Warm, brief.")],
               when=_ACADEMIC_PACK, quiet=True),
        ],
    },
    {
        "id": "chat", "web": True,
        "header": "Phase 7b: Chat Platform",
        "title": "Chat",
        "intro": [
            "  The assistant and collaborator modes talk to you in a chat. The",
            "  web chat is the bot's own: an app on your phone over your tailnet,",
            "  with no chat server and nothing stored outside this machine. Slack",
            "  keeps every message, draft and card on Slack's servers.",
            "  docs/INSTALL.md 'Choosing a chat platform' compares them.\n",
        ],
        "questions": [
            _q("chat-platform", "Chat platform (web or slack)", "choice",
               web_label="Chat platform",
               choices=[
                   ["web", "web (recommended): the chat the bot serves itself, as an app on "
                           "your phone over your tailnet; no chat server", "1"],
                   ["slack", "slack: a Slack workspace; Slack keeps every message, draft "
                             "and card", "2"],
               ],
               default=[["ctx", "chat_choice"], _lit("web")], when=_CHAT_PROFILE),
            _q("web-chat-host", "This machine's tailnet name (empty: add it later)",
               web_label="This machine's tailnet name (empty: add it later)",
               note=["\n  The web chat's address is https://<tailnet name>:"
                     f"{WEB_SERVE_PORT}{WEB_BASE_PATH}.",
                     "  `tailscale status --json` shows the name as Self.DNSName.\n"],
               check="host", example="host.tailnet.ts.net",
               default=[["ctx", "web_host"]], when=_WEB_CHOSEN),
            _q("web-chat-login", "Your Tailscale login (empty: pair by token)",
               web_label="Your Tailscale login (empty: pair by token)",
               note=["\n  A request from this login is you. `tailscale whois <this machine's",
                     "  tailnet IP>` shows it. Left empty, you pair a browser once with the",
                     "  token the bot writes to its private directory.\n"],
               check="login", example="you@example.edu",
               default=[["ctx", "web_login"]], when=_WEB_CHOSEN),
        ],
    },
    _auth_phase(bool(published_graph_client_id())),
    {
        "id": "sorting", "web": True,
        "header": "Phase 8a: Mail Sorting",
        "title": "Mail sorting",
        "questions": [
            # Asked after the accounts, whose answers say whether the mailbox
            # takes labels at all (user_init.sorting_facts).
            _q("mail-sorting", "Sort new mail as it comes in?", "yesno",
               web_label="Sort new mail as it comes in",
               default=[["ctx", "sorting_default"], _lit(True)],
               when={"ctx": "sorting_ask", "is": True}),
        ],
    },
    {
        "id": "drive", "web": True,
        "header": "Phase 8b: Google Drive (Optional)",
        "title": "Google Drive",
        "intro": [
            "  A link to a Google Doc, Sheet or Slides deck in your mail is private",
            "  to your Google account, so {assistant} cannot open it on its own. With a",
            "  sign-in it reads those files, read only: it cannot change, share or",
            "  delete one. The sign-in uses the Google client of the calendar step,",
            "  with the Google Drive API turned on (docs/SETUP.md 'Google Drive').",
            "  Later, from the chat, `connect Google Drive <account>` adds one.\n",
        ],
        "questions": [
            _q("drive-accounts", "Google accounts whose Docs {assistant} may read, comma-separated "
                                 "(empty: none)", "list",
               web_label="Google accounts whose Docs and Drive files {assistant} may read",
               check="emails", example=[_ex(PROFILE_FILE, "email"), _lit("you@example.edu")],
               default=[_ex(PROFILE_FILE, "drive_accounts")]),
            _q("google-drive-now", "Sign these accounts in to Google Drive now?", "yesno",
               default=[_lit(True)], when={"key": "drive-accounts", "not_in": [[]]},
               terminal_only=True),
        ],
    },
    {
        "id": "tone", "web": False,
        "header": "Phase 9: Writing Style Detection",
        "title": "Writing style",
        "intro": [
            "  This scans your last 90 days of sent email to learn your",
            "  communication style: greetings, closings, formality level,",
            "  and per-contact tone. This helps {assistant} draft replies that",
            "  sound like you.\n",
        ],
        "questions": [
            _q("style-analysis-now", "Run writing style analysis now?", "yesno",
               default=[_lit(True)], terminal_only=True),
        ],
    },
    {
        "id": "reimbursement", "web": True,
        "header": "Phase 10: Reimbursement Configuration (Optional)",
        "title": "Reimbursement",
        "intro": [
            "  If your institution has a travel reimbursement form, {assistant} can",
            "  help collect receipts and prepare submissions.\n",
        ],
        "questions": [
            _q("reimbursement-configure", "Configure reimbursement automation?", "yesno",
               default=[_lit(False)]),
            _q("reimbursement-first-name", "Your first name", required=True,
               when={"key": "reimbursement-configure", "is": True}),
            _q("reimbursement-last-name", "Your last name", required=True,
               when={"key": "reimbursement-configure", "is": True}),
            _q("reimbursement-email", "Submission email (may differ from work email)",
               check="email", when={"key": "reimbursement-configure", "is": True}),
            _q("reimbursement-affiliation", "Affiliation", default=[_lit("Faculty / Staff")],
               when={"key": "reimbursement-configure", "is": True}),
            _q("reimbursement-form-url", "Reimbursement form URL (or leave empty if none)",
               check="url", when={"key": "reimbursement-configure", "is": True}),
        ],
    },
    {
        "id": "vip", "web": True,
        "header": "Phase 11: VIP Senders",
        "title": "VIP senders",
        "intro": [
            "  VIP senders get priority alerts and extended scheduling hours.",
            "  You can seed this list now, or let {assistant} learn VIPs over time",
            "  when you say 'this person is very important' in the chat.\n",
        ],
        "questions": [
            _q("vip-addresses", "VIP email addresses (comma-separated, or leave empty)", "list",
               check="emails", example="dean@example.edu, program-officer@example.org"),
        ],
    },
    {
        "id": "push", "web": True,
        "header": "Phase 12: Phone Push (Optional)",
        "title": "Phone push",
        "intro": [
            "  The reviewer mode has no chat: a report is a file in",
            "  ~/.ea/state/reports/. With the ntfy app on your phone, each report",
            "  also sends a short push. The settings are written to",
            "  {private_dir}/push.json (owner-only, mode 600).\n",
        ],
        "questions": [
            _q("push-configure", "Send each report to your phone through ntfy?", "yesno",
               default=[_lit(False)]),
            _q("push-ntfy-url", "ntfy server URL", default=[_lit("https://ntfy.sh")],
               when={"key": "push-configure", "is": True}),
            _q("push-topic", "Topic (a long random name; on a public server it is the password)",
               required=True, when={"key": "push-configure", "is": True}),
            _q("push-include-text", "Include the report text in the push?", "yesno",
               default=[_lit(False)], when={"key": "push-configure", "is": True}),
            _q("push-click", "Web board URL to open from the push (optional)",
               when={"key": "push-configure", "is": True}),
        ],
    },
]

# Why each step asks and how the answers help. Each front end shows it: the
# terminal after the header, the page under the intro, the /setup skill
# before its first question.
PHASE_WHY = {
    "profile": "The mode sets how you work with {assistant}: reports, one chat, or a chat with "
               "project rooms. It decides which of the later questions apply.",
    "identity": "{assistant} writes and files under your name. It must know who you are and which "
                "mail comes from your own institution.",
    "scheduling": "{assistant} proposes meeting times for you. These answers set the length of a "
                  "meeting and the calendars that must stay free.",
    "inbox": "{assistant} decides which mail is still open work. These answers tell it what your "
             "inbox means to you.",
    "autonomy": "{assistant} acts for you only as far as you allow. These answers set where it asks "
                "first and where it acts and then reports.",
    "groups": "A busy group list can fill your briefing with replies that ask nothing of you. "
              "A list named here is summarized as one item instead.",
    "deadlines": "A deadline from some senders matters more than from others. A category per "
                 "sender helps {assistant} rank the deadlines it finds.",
    "style": "{assistant} drafts replies in your voice. These defaults guide it until it learns "
             "your style from your sent mail.",
    "chat": "The assistant and collaborator modes talk to you in a chat. The platform you "
            "pick decides where your drafts, cards and replies are stored.",
    "auth": "{assistant} cannot read mail or calendars without your sign-in. This step connects "
            "your accounts; the tokens stay on this machine.",
    "sorting": "Labels show you at a glance which new mail needs a reply and which can wait.",
    "drive": "Your mail often links to a Google Doc, such as meeting notes or a draft for "
             "review. With this sign-in {assistant} reads that file instead of asking you to paste it.",
    "tone": "A draft that sounds like you needs fewer edits. This step learns your greetings, "
            "closings and tone from your sent mail.",
    "reimbursement": "A reimbursement form asks for the same facts each time. With them here, "
                     "{assistant} fills in a submission for you to check.",
    "vip": "Some people must never wait. A VIP gets an alert at once and more meeting times.",
    "push": "Without a chat, a report waits in a file until you open it. A phone push tells "
            "you that a report is ready.",
}

WHY = {
    # profile
    "profile": "The mode decides how you work with {assistant}. Reviewer sends reports, assistant is "
               "one chat, collaborator adds project rooms. It also decides which later questions "
               "apply to you.",
    "drafting": "With drafts on, a reply waits in your Drafts folder and you send it yourself. "
                "With drafts off, {assistant} only reads and reports.",
    "reports": "Without a chat, the report is how {assistant} tells you what needs you. Pick the "
               "days it comes; you can ask for one at any time.",
    "acknowledged": "What {assistant} sends and files goes out under your name. The install goes on "
                    "only after you accept that it is yours.",
    # identity
    "full-name": "{assistant} signs drafts and letters with your name and finds your own messages "
                 "by it.",
    "work-email": "{assistant} finds your sent mail and your own replies by this address. Its domain "
                  "is the default for your internal mail.",
    "work-kind": "This picks the words {assistant} uses for your work and the guides it loads. "
                 "You can change it later with one command.",
    "role-description": "Your role tells {assistant} which mail matters to you and how formal a reply "
                        "must be.",
    "department": "{assistant} uses your department to tell internal mail from outside mail and to "
                  "fill in letters and forms.",
    "university": "{assistant} puts your organization's name in letters and forms, and uses it as "
                  "the default institution name.",
    "office": "{assistant} gives your office as the place of an in-person meeting. Leave it empty if "
              "you do not want that.",
    "slack-channel-name": "On Slack, this is the private channel where {assistant} posts to you. "
                          "Other chat platforms do not use it.",
    "bio-blurb": "Letters and introductions need a short description of you. With this text "
                 "{assistant} does not have to invent one.",
    "calendar-accounts": "{assistant} reads these Google calendars and can put an event on one. "
                         "It names them when it says where an event is. A shared calendar can go "
                         "here, since an address here never counts as you.",
    "other-addresses": "{assistant} knows your own mail by these addresses. Your reply from one "
                       "counts as yours, so the item you answered closes.",
    "institution-name": "Every {assistant} session knows your institution by this name, and letters and "
                        "briefings use it.",
    "institution-domains": "Mail from these domains counts as internal. {assistant} sets its tone and "
                           "its safety rules by this list.",
    "institution-related-domains": "Mail from another domain of your organization is internal too. "
                                   "Without this list it looks like mail from a stranger.",
    "institution-safety-rail-domain": "{assistant} never sends a first email outside this domain on its "
                                      "own. A wrong guess then cannot reach a stranger.",
    "video-platform": "An online meeting {assistant} proposes uses this platform, so the invitation "
                      "carries the right kind of link.",
    "video-link": "The Create button adds this link to an online meeting, so you do not paste it "
                  "each time.",
    # scheduling
    "timezone": "Every time {assistant} proposes or reads is in this zone. A wrong zone gives meeting "
                "times that are hours off.",
    "cluster-meetings": "Meetings side by side leave longer free blocks for focused work. With "
                        "yes, {assistant} proposes times next to the meetings you already have.",
    "default-duration-minutes": "A request that names no length gets this one, and {assistant} "
                                "proposes slots of this length.",
    "vip-end-time": "A VIP may need a time after your normal day. {assistant} offers times up to this "
                    "hour for a VIP only.",
    "google-calendars": "An event on these calendars makes you busy. Without them {assistant} can "
                        "propose a time that clashes with a Google event.",
    # inbox
    "inbox-zero": "The answer tells {assistant} whether a message in your inbox is open work. It "
                  "decides how much of the inbox each run reads.",
    "archive-as-completion": "With yes, you close a tracked item by archiving its email from any "
                             "device. You do not have to tell {assistant}.",
    "stale-thread-days": "After this many days without a reply, {assistant} flags a thread as possibly "
                         "dropped. A smaller number flags more threads.",
    # autonomy
    "conservative-defaults": "With ask first for every task, you see each action before it "
                             "happens. You can promote a task later, in chat.",
    "tier-draft-email-response": "This sets whether {assistant} asks before it drafts a reply. A "
                                 "draft never goes out without your click on Send.",
    "tier-send-scheduling-availability": "This sets whether {assistant} asks before it offers your "
                                         "free times. A time once offered is hard to take back.",
    "tier-upload-letter-of-recommendation": "This sets whether {assistant} asks before it uploads a "
                                            "letter you wrote to a portal.",
    "tier-prep-reimbursement-email": "This sets whether {assistant} asks before it prepares a "
                                     "reimbursement email. The email itself always waits for "
                                     "your Send.",
    "tier-create-calendar-hold": "This sets whether {assistant} asks before it holds time on your "
                                 "calendar. A hold invites no one, and you can move it.",
    "tier-archive-organize-inbox": "This sets whether {assistant} asks before it archives mail it "
                                   "has handled. Archived mail is not deleted.",
    "tier-update-obligations-ledger": "The ledger is {assistant}'s own list of what you owe. Nobody "
                                      "else sees it, so most people let {assistant} update it silently.",
    "tier-post-slack-summary": "Briefings and status posts go to you only, so most people let "
                               "{assistant} post them without asking.",
    "auto-promote-threshold": "After this many approvals with no edits, {assistant} suggests that a "
                              "task can move up a tier. A smaller number suggests it sooner.",
    # groups
    "groups-configure": "Reply-all storms on a list can bury real requests. A list set up here "
                        "becomes one summary item.",
    "group-name": "The name labels the list's summary in your briefing.",
    "group-addresses": "Mail among these addresses belongs to the list. {assistant} summarizes it "
                       "instead of making an item for each reply.",
    "group-add-another": "Each list is summarized on its own, so each needs its own entry.",
    # deadlines
    "deadlines-configure": "A category per sender domain helps {assistant} rank a deadline: a grant "
                           "deadline then comes before a bill reminder.",
    "deadline-domain": "{assistant} matches a deadline's sender by this domain.",
    "deadline-category": "The category tells {assistant}, and you in the briefing, what kind of "
                         "deadline this sender sets.",
    "deadline-add-another": "Each sender domain gets its own category.",
    # style
    "style-default": "{assistant} follows this style when no other rule fits. As it learns from your "
                     "sent mail, each contact gets its own.",
    "style-internal": "Colleagues at your institution get this style, so a quick note does not "
                      "read like a form letter.",
    "style-external-academic": "People at other institutions get this style. It keeps a first "
                               "contact more formal.",
    "style-student": "Students get this style. It keeps your replies to them kind and short.",
    # chat
    "chat-platform": "The chat is where {assistant} shows you drafts and buttons. The platform decides "
                     "who stores that content: this machine only, or Slack.",
    "web-chat-host": "Your phone opens the web chat at this name over your tailnet. Without it "
                     "the chat has no address yet.",
    "web-chat-login": "A request from this login is you, so the chat needs no password. Left "
                      "empty, you pair a browser once with a token.",
    # auth
    "graph-auth-method": "{assistant} reads Outlook through Microsoft Graph. The method must match how "
                         "the app is registered, or the sign-in fails.",
    "graph-client-id": "This id names your institution's app registration. Microsoft signs you "
                       "in to that app and no other.",
    "graph-tenant-id": "The tenant id sends the sign-in to your institution's directory. Leave it "
                       "empty for a multi-tenant app.",
    "graph-redirect-uri": "Microsoft returns the sign-in to this address on your machine. It must "
                          "match the address in the app registration.",
    "graph-client-secret": "A confidential client proves it is your app with this secret. Setup "
                           "keeps it in a file only you can read.",
    "accounts": "{assistant} reads mail and calendars only from the accounts you pick, so it must "
                "know which ones are yours. Pick from the ones this computer knows, so you do not "
                "type an address or say which service holds it.",
    "mail-account": "{assistant} works on the mail of one account. The calendars of the others "
                    "still count toward your free time.",
    "mail-source": "{assistant} reads your mail where it is. Gmail needs only your Google "
                   "sign-in, with no IT group to ask.",
    "gmail-account": "{assistant} reads the inbox and sent mail of this one Gmail account, and the "
                     "calendar of the same account.",
    "gmail-labels": "With it, {assistant} can put labels on your mail and take a posted list "
                    "digest out of your inbox. Google asks on the same sign-in screen, and "
                    "sending still needs your click.",
    "gmail-sign-in-now": "Without a sign-in {assistant} cannot read your mail or your calendar. "
                         "Signing in now lets the later steps check that it works.",
    "graph-sign-in-now": "Without a sign-in {assistant} cannot read your mail. Signing in now lets the "
                         "later steps check that it works.",
    "mail-sorting": "{assistant} puts labels on each new message (categories in Outlook), such as "
                    "\"needs-reply\". It moves and deletes nothing. It uses your Claude or Codex plan, "
                    "or your own model if you have one.",
    "google-calendar-now": "A Google calendar counts toward your free time only after its "
                           "account signs in. You can also do it later.",
    "slack-bot-token": "{assistant} posts to you on Slack with this token. Setup keeps it in a file "
                       "only you can read.",
    "slack-app-token": "This token lets the bot receive your replies and button clicks without a "
                       "public web address.",
    "slack-channel-id": "{assistant} posts its briefings and cards in this channel only.",
    "slack-channel-name-env": "{assistant} names the channel in its messages and setup steps, so you "
                              "can find it.",
    "slack-owner-id": "A message or click from this member is you. {assistant} takes instructions "
                      "only from you.",
    # drive
    "drive-accounts": "A Google Docs link opens only for an account that can see the file. "
                      "{assistant} reads with these accounts and cannot change, share or delete a "
                      "file.",
    "google-drive-now": "Without a sign-in, a private Google Docs link answers with a refusal. "
                        "Each account signs in once in the browser, read only.",
    # tone
    "style-analysis-now": "A draft that matches your greetings, sign-offs and tone needs fewer "
                          "edits. The scan reads 90 days of sent mail once.",
    # reimbursement
    "reimbursement-configure": "With these facts, {assistant} fills in a reimbursement submission "
                               "from your receipts for you to check.",
    "reimbursement-first-name": "The form asks for your legal first name, which can differ from "
                                "the name you sign with.",
    "reimbursement-last-name": "The form asks for your legal last name.",
    "reimbursement-email": "The submission goes to this address. Some offices want another "
                           "address than your work email.",
    "reimbursement-affiliation": "The form asks for your affiliation, and it decides which rules "
                                 "apply to your claim.",
    "reimbursement-form-url": "{assistant} opens this form to fill it in. Without it, {assistant} prepares "
                              "an email instead.",
    # vip
    "vip-addresses": "Mail from a VIP is flagged at once, and a VIP gets more meeting times. You "
                     "can add more later by telling {assistant}.",
    # push
    "push-configure": "Without a chat platform, a report only lands in a file. A push tells your "
                      "phone that it is ready.",
    "push-ntfy-url": "The push goes through this ntfy server. Your own server keeps the pushes "
                     "off a public one.",
    "push-topic": "On a public server, anyone who knows the topic can read the pushes. A long "
                  "random topic keeps them yours.",
    "push-include-text": "With yes, you read the report on the lock screen. With no, the push "
                         "only says that a report is ready, and its text stays off the server.",
    "push-click": "Tapping the push opens this address, so you go straight to the report.",
}


def _all_questions() -> list[dict]:
    out = []
    for ph in PHASES:
        out += ph["questions"]
        if ph.get("again"):
            out.append(ph["again"])
    return out


# First run and later. The first run asks only what the install cannot
# work without: the mode and the notice, who you are, the Outlook sign-in,
# the chat choice and the time zone (working hours are the `wh` event on
# the EA-Managed calendar, not a question here). Every other question
# keeps its default on the first run and names where it is asked instead:
#   first-week:<id>  the first-week question of config/onboarding-questions.json
#   first-use        the first time the feature is used
#   settings         later, on request: ask the assistant, or "More questions"
#                    (the page's full list; `user_init.py --all` or --phase)
# A question with no entry is a first-run question.
_SETTINGS = ("role-description", "department", "university", "office", "slack-channel-name",
             "bio-blurb", "calendar-accounts", "other-addresses", "institution-name", "institution-domains",
             "institution-related-domains", "institution-safety-rail-domain", "video-platform",
             "video-link", "cluster-meetings", "default-duration-minutes", "vip-end-time",
             "google-calendars", "inbox-zero", "archive-as-completion", "stale-thread-days",
             "conservative-defaults", "auto-promote-threshold", "groups-configure", "group-name",
             "group-addresses", "group-add-another", "deadlines-configure", "deadline-domain",
             "deadline-category", "deadline-add-another", "reimbursement-configure",
             "reimbursement-first-name", "reimbursement-last-name", "reimbursement-email",
             "reimbursement-affiliation", "reimbursement-form-url", "push-configure",
             "push-ntfy-url", "push-topic", "push-include-text", "push-click",
             *("tier-" + task.replace("_", "-") for task, _d, _t in TASK_TYPES))
LATER: dict[str, str] = {
    **{key: "settings" for key in _SETTINGS},
    **{key: "first-week:sign-off" for key in ("style-default", "style-internal",
                                               "style-external-academic", "style-student")},
    "vip-addresses": "first-week:vip-senders",
    "drive-accounts": "first-use", "google-drive-now": "first-use",
    "style-analysis-now": "first-use",
}
# What each first-use question waits for, in words.
FIRST_USE = {
    "drive-accounts": "the first Google Docs link you want read: say connect Google Drive "
                      "<account> in the chat",
    "google-drive-now": "the first Google Docs link you want read: say connect Google Drive "
                        "<account> in the chat",
    "style-analysis-now": "the writing-style step in the list after these questions",
}
ONBOARDING_BANK = README.parent / "config" / "onboarding-questions.json"


for _ph in PHASES:
    _ph["why"] = PHASE_WHY.get(_ph["id"], "")
for _qq in _all_questions():
    _qq["why"] = WHY.get(_qq["key"], "")
    if _qq["key"] in LATER:
        _qq["later"] = LATER[_qq["key"]]


def first_run(q: dict) -> bool:
    """True for a question the first run asks."""
    return not q.get("later")


def first_run_phase(pid: str, front: str = "terminal") -> bool:
    """True when the first run asks at least one of the phase's questions."""
    return any(first_run(q) for q in questions(pid, front))


def _onboarding_question(qid: str) -> str:
    """The text of a first-week question, "" when the bank lacks it."""
    import json
    try:
        bank = json.loads(ONBOARDING_BANK.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    rows = bank.get("questions") if isinstance(bank, dict) else bank
    for row in rows if isinstance(rows, list) else []:
        if isinstance(row, dict) and row.get("id") == qid:
            return str(row.get("question") or row.get("text") or "")
    return ""


def later_text(q: dict, pid: str = "", name: str | None = None) -> str:
    """Where a later question is asked instead, in words ("" for a
    first-run question)."""
    where = q.get("later") or ""
    if not where:
        return ""
    if where.startswith("first-week:"):
        asked = named(_onboarding_question(where.split(":", 1)[1]), name)
        return ("Asked in the first week, one question a day after the briefing"
                + (f": \"{asked}\"" if asked else "."))
    if where == "first-use":
        return f"Asked when you first need it: {FIRST_USE.get(q['key'], 'the first time it is used')}."
    phase_hint = f" (python3 scripts/install/user_init.py --phase {pid})" if pid else ""
    return named(f"Its default stands. Change it later: ask {ASSISTANT}, or answer it under More "
                 f"questions{phase_hint}.", name)


_BY_ID = {p["id"]: p for p in PHASES}
TEXT_KINDS = ("text", "secret", "int", "time", "choice")
MAX_TEXT = 2000
MAX_ITEMS = 50
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
_TIME = re.compile(r"^([01]?\d|2[0-3]):[0-5]\d$")
_EMAIL = re.compile(r"^[^@\s,;<>]+@[^@\s,;<>]+\.[^@\s,;<>]+$")
_DOMAIN = re.compile(r"^@?[A-Za-z0-9]([A-Za-z0-9-]*[A-Za-z0-9])?(\.[A-Za-z0-9]([A-Za-z0-9-]*[A-Za-z0-9])?)+$")
_ZONE = re.compile(r"^[A-Za-z][A-Za-z0-9_+-]*(/[A-Za-z0-9_+-]+){0,2}$")
_HOST = re.compile(r"^[A-Za-z0-9]([A-Za-z0-9-]*[A-Za-z0-9])?(\.[A-Za-z0-9]([A-Za-z0-9-]*[A-Za-z0-9])?)+\.?$")
_LOGIN = re.compile(r"^[^@\s,;<>]+@[^@\s,;<>]+$")
_LABEL_REF = re.compile(r"\{([a-z0-9-]+)\}")

MESSAGES = {
    "required": "An answer is required.",
    "line": "One line of text, with no control characters.",
    "long": f"At most {MAX_TEXT} characters.",
    "items": f"At most {MAX_ITEMS} items.",
    "int": "A whole number of at least {min}.",
    "time": "A time as HH:MM, such as 09:00 or 17:30.",
    "choice": "One of: {choices}.",
    "email": "An email address, such as name@example.edu.",
    "emails": "Email addresses separated by commas; {bad} is not one.",
    "domain": "A mail domain, such as example.edu.",
    "domains": "Mail domains separated by commas, such as example.edu; {bad} is not one.",
    "timezone": "A timezone name, such as Europe/Berlin.",
    "url": "A web address starting with https:// or http://.",
    "host": "A host name, such as host.tailnet.ts.net, with no https:// and no port.",
    "login": "A login as Tailscale shows it, such as you@example.edu.",
    "must": "The install goes on only after you accept the notice.",
}


def phase(pid: str) -> dict:
    return _BY_ID[pid]


def web_phases() -> list[str]:
    return [p["id"] for p in PHASES if p.get("web")]


def questions(pid: str, front: str = "terminal") -> list[dict]:
    """The phase's questions for a front end: the page leaves out the ones
    only the terminal can act on. A question never asked (`derive`) is in
    both lists, for the walk to give it its value; asked_on_page leaves it
    out."""
    qs = phase(pid)["questions"]
    return [q for q in qs if front == "terminal" or not q.get("terminal_only")]


def asked_on_page(pid: str) -> list[dict]:
    """The questions the page shows and may post for a phase."""
    return [q for q in questions(pid, "web") if not q.get("derive")]


def notice_text(readme: Path = README) -> str:
    """The README's "Your responsibility" paragraph, word for word, as one
    line per paragraph."""
    try:
        lines = readme.read_text(encoding="utf-8").splitlines()
    except OSError:
        return ""
    out: list[str] = []
    inside = False
    for line in lines:
        if line.strip() == NOTICE_HEADING:
            inside = True
            continue
        if inside and line.startswith("## "):
            break
        if inside:
            out.append(line)
    return "\n".join(paragraphs(out))


def paragraphs(lines: list[str]) -> list[str]:
    """Terminal lines as page paragraphs: a blank line ends a paragraph, a
    line indented four spaces or more (a list row) stands alone, the rest
    join with spaces."""
    out: list[str] = []
    cur: list[str] = []

    def flush() -> None:
        if cur:
            out.append(" ".join(cur))
            cur.clear()
    for raw in lines:
        for line in str(raw).split("\n"):
            if not line.strip():
                flush()
            elif line.startswith("    "):
                flush()
                out.append(line.strip())
            else:
                cur.append(line.strip())
    flush()
    return out


# -- conditions and defaults ----------------------------------------------

def holds(cond, values: dict, ctx: dict) -> bool:
    if not cond:
        return True
    if isinstance(cond, list):
        return all(holds(c, values, ctx) for c in cond)
    got = ctx.get(cond["ctx"]) if "ctx" in cond else values.get(cond["key"])
    if "is" in cond:
        return got == cond["is"]
    if "in" in cond:
        return got in cond["in"]
    if "not_in" in cond:
        return got not in cond["not_in"]
    if "has" in cond:
        return any(k == cond["has"] for k, _a in accounts_source().picks_of(got))
    if "mail" in cond:
        pick = mail_pick(values)
        return bool(pick) and pick[0] == cond["mail"]
    if "picks_over" in cond:
        return len(accounts_source().picks_of(got)) > cond["picks_over"]
    return True


def mail_pick(values: dict):
    """(kind, address) of the account whose mail is read: the mail-account
    answer when it is one of the picks, else the first pick."""
    return accounts_source().mail_pick(values.get("accounts"), values.get("mail-account"))


def _derive_mail_kind(values: dict):
    pick = mail_pick(values)
    return pick[0] if pick else None


def _derive_gmail_address(values: dict):
    pick = mail_pick(values)
    return pick[1] if pick and pick[0] == "gmail" else None


# The values of the questions never asked, from the answers before them.
DERIVE = {"mail-kind": _derive_mail_kind, "gmail-address": _derive_gmail_address}


def pick_choices(values: dict) -> list[list[str]]:
    """The picks of the accounts answer as a choice question's rows:
    [value, page text, its number]."""
    src = accounts_source()
    return [[src.pick_text(k, a), f"{src.KINDS[k]['label']}: {a}" if a else src.KINDS[k]["label"],
             str(n)] for n, (k, a) in enumerate(src.picks_of(values.get("accounts")), 1)]


def upgrade_answers(raw: dict, ctx: dict | None = None) -> dict:
    """An answers mapping that names the mail the way setup asked it before
    the accounts list (`mail-source`, and `gmail-account` for Gmail), with
    `accounts` made from it: the Gmail account (else, as before, the one
    recorded or the work address), or Outlook with no address (its sign-in
    names the account); an empty one takes the default, as it did. A
    mapping that gives `accounts`, or no `mail-source`, is returned as it
    is."""
    if not isinstance(raw, dict) or "accounts" in raw or "mail-source" not in raw:
        return raw
    source = str(raw.get("mail-source") or "").strip().lower()
    out = {k: v for k, v in raw.items() if k not in ("mail-source", "gmail-account")}
    if not source:
        return out
    if source in ("gmail", "2"):
        ctx = ctx or {}
        acct = _first([["literal", str(raw.get("gmail-account") or "").strip()],
                       ["ctx", "recorded_gmail_account"], _ex(PROFILE_FILE, "email")], {}, ctx)
        out["accounts"] = [f"gmail:{acct}" if acct else "gmail"]
    elif source in ("outlook", "1"):
        out["accounts"] = ["outlook:"]
    else:
        out["accounts"] = [source]
    return out


def applies(q: dict, values: dict, ctx: dict) -> bool:
    return holds(q.get("when"), values, ctx)


def shown_as(q: dict, values: dict, ctx: dict) -> dict:
    """The question as this install is asked it: the label of its first
    variant whose condition holds, else its own; a choice made from the
    picks (`choices_from`) with them as its choices."""
    if q.get("choices_from"):
        q = {**q, "choices": pick_choices(values)}
    for v in q.get("variants") or []:
        if holds(v.get("when"), values, ctx):
            return {**q, "label": v["label"], "web_label": v.get("web_label") or v["label"]}
    return q


def _dig(data, path: str):
    for part in path.split("."):
        if not isinstance(data, dict):
            return None
        data = data.get(part)
    return data


def _source(src: list, values: dict, ctx: dict):
    kind = src[0]
    if kind == "literal":
        return src[1]
    if kind == "ex":
        return _dig((ctx.get("ex") or {}).get(src[1]) or {}, src[2])
    if kind == "answer":
        return values.get(src[1])
    if kind == "domain_of":
        addr = str(values.get(src[1]) or "")
        return addr.rsplit("@", 1)[-1].lower() if "@" in addr else None
    if kind == "first_of":
        items = values.get(src[1]) or []
        return items[0] if isinstance(items, list) and items else None
    if kind == "pack_of":
        return pack_of_address(values.get(src[1]))
    if kind == "ctx":
        got = ctx.get(src[1])
        return got() if callable(got) else got
    return None


def _first(sources, values: dict, ctx: dict):
    """The first source with a value: None, "" and [] have none; False and
    0 are values."""
    for src in sources or []:
        got = _source(src, values, ctx)
        if got is not None and got != "" and got != []:
            return got
    return None


def default_of(q: dict, values: dict, ctx: dict):
    """The default, typed by kind: a bool, a list, or a string (the text a
    terminal prompt shows in brackets)."""
    got = _first(q.get("default"), values, ctx)
    if q["kind"] == "yesno":
        return bool(got)
    if q.get("choices_from"):
        # A default that is not one of the picks gives way to the first pick.
        rows = pick_choices(values)
        if rows and (got is None or _choice({"choices": rows}, str(got)) is None):
            got = rows[0][0]
    if q["kind"] in ("list", "accounts"):
        if got is None:
            return []
        return [str(i) for i in got] if isinstance(got, list) else [str(got)]
    return "" if got is None else str(got)


def example_of(q: dict, values: dict, ctx: dict) -> str:
    ex = q.get("example") or ""
    if isinstance(ex, list):
        got = _first(ex, values, ctx)
        return "" if got is None else str(got)
    return ex


def label_of(q: dict, values: dict) -> str:
    """The terminal prompt, with the assistant's name, `{key}` taking that
    earlier answer."""
    return _LABEL_REF.sub(lambda m: str(values.get(m.group(1), "")), named(q["label"]))


def default_hint(q: dict) -> str:
    """What an empty answer takes, when that is an earlier answer."""
    names = {x["key"]: x for p in PHASES for x in p["questions"]}
    for src in q.get("default") or []:
        if src[0] in ("answer", "domain_of", "first_of") and src[1] in names:
            other = named(names[src[1]].get("web_label") or names[src[1]]["label"]).strip()
            what = {"answer": "your answer to", "domain_of": "the domain of",
                    "first_of": "the first of"}[src[0]]
            return f"Left empty, it takes {what} \"{other}\"."
    return ""


# -- parsing and checks ---------------------------------------------------

def parse(kind: str, raw, default=None):
    """A raw answer as the answers file gives it, typed: bool for yesno, a
    list of strings for list (no default applied: the caller's fallback),
    stripped text otherwise, the default when absent or empty."""
    if kind == "yesno":
        if raw is None or raw == "":
            return bool(default)
        if isinstance(raw, bool):
            return raw
        return str(raw).strip().lower().startswith("y")
    if kind in ("list", "accounts"):
        if raw is None:
            return []
        if isinstance(raw, list):
            return [str(item).strip() for item in raw if str(item).strip()]
        return [item.strip() for item in str(raw).split(",") if item.strip()]
    text = "" if raw is None else str(raw).strip()
    if text:
        return text
    return "" if default is None else str(default)


def _choice(q: dict, text: str) -> str | None:
    for row in q.get("choices") or []:
        if text == row[0] or text in row[2:]:
            return row[0]
    return None


def problem(q: dict, value) -> str | None:
    """What is wrong with a parsed answer, or None. An empty optional
    answer is never wrong."""
    kind, check = q["kind"], q.get("check")
    if kind == "yesno":
        return MESSAGES["must"] if q.get("must") and value is not True else None
    if kind == "accounts":
        if len(value) > MAX_ITEMS:
            return MESSAGES["items"]
        if any(_CONTROL.search(item) or len(item) > MAX_TEXT for item in value):
            return MESSAGES["line"]
        return accounts_source().picks_problem(value)
    if kind == "list":
        if len(value) > MAX_ITEMS:
            return MESSAGES["items"]
        for item in value:
            if _CONTROL.search(item) or len(item) > MAX_TEXT:
                return MESSAGES["line"]
            if check == "emails" and not _EMAIL.match(item):
                return MESSAGES["emails"].format(bad=item)
            if check == "domains" and not _DOMAIN.match(item):
                return MESSAGES["domains"].format(bad=item)
        return None
    text = str(value)
    if not text:
        return MESSAGES["required"] if q.get("required") else None
    if _CONTROL.search(text):
        return MESSAGES["line"]
    if len(text) > MAX_TEXT:
        return MESSAGES["long"]
    if kind == "int":
        if not re.fullmatch(r"\d{1,6}", text) or int(text) < q.get("min", 0):
            return MESSAGES["int"].format(min=q.get("min", 0))
    elif kind == "time":
        if not _TIME.match(text):
            return MESSAGES["time"]
    elif kind == "choice":
        if _choice(q, text) is None:
            names = [", ".join([r[0], *r[2:]]) for r in q.get("choices") or []]
            return MESSAGES["choice"].format(choices="; ".join(names))
    if check == "email" and not _EMAIL.match(text):
        return MESSAGES["email"]
    if check == "domain" and not _DOMAIN.match(text):
        return MESSAGES["domain"]
    if check == "timezone" and not _zone_ok(text):
        return MESSAGES["timezone"]
    if check == "url" and not re.match(r"^https?://[^\s/]+", text):
        return MESSAGES["url"]
    if check == "host" and not _HOST.match(text):
        return MESSAGES["host"]
    if check == "login" and not _LOGIN.match(text):
        return MESSAGES["login"]
    return None


def _zone_ok(text: str) -> bool:
    """An IANA zone name the timezone database knows; the shape alone on
    a machine with no database to ask."""
    if not _ZONE.match(text):
        return False
    try:
        import zoneinfo
        zoneinfo.ZoneInfo(text)
        return True
    except Exception:  # noqa: BLE001 - an unknown key or no database
        try:
            return not zoneinfo.available_timezones()
        except Exception:  # noqa: BLE001
            return True


def typed(q: dict, value):
    """A checked answer in the type its writer takes: an int, a choice's
    own value, else the value as it is."""
    if q["kind"] == "int" and value != "":
        return int(value)
    if q["kind"] == "choice" and value != "":
        return _choice(q, str(value))
    if q["kind"] == "accounts":
        src = accounts_source()
        return [src.pick_text(k, a) for k, a in src.picks_of(value)]
    return value


# -- walking a phase ------------------------------------------------------

def walk(pid: str, ctx: dict, answer, front: str = "terminal", again=None) -> dict:
    """Ask a phase's questions in order and return {key: typed answer}.

    `answer(q, default, values)` is the front end's way to answer one
    question; it returns the typed value. A question whose condition
    fails is not asked; a `quiet` one takes its default. The repeat block
    is asked once, then once more for each time `again(values)` says yes
    (the terminal's loop); every entry is kept, in order, under
    "_entries"."""
    ph = phase(pid)
    rep = set(ph.get("repeat") or [])
    values: dict = {}
    entries: list[dict] = []
    for q in questions(pid, front):
        if q["key"] in rep:
            continue
        if q.get("derive"):
            got = DERIVE[q["derive"]](values)
            if got is not None:
                values[q["key"]] = got
            continue
        if not applies(q, values, ctx):
            if q.get("quiet"):
                values[q["key"]] = typed(q, default_of(q, values, ctx))
            continue
        values[q["key"]] = answer(shown_as(q, values, ctx), default_of(q, values, ctx), values)
    block = [q for q in questions(pid, front) if q["key"] in rep]
    if block and all(applies(q, values, ctx) for q in block):
        while True:
            entry: dict = {}
            for q in block:
                scope = {**values, **entry}
                entry[q["key"]] = answer(q, default_of(q, scope, ctx), scope)
            entries.append(entry)
            if not entries[1:]:
                values.update(entry)
            if again is None or not again(values):
                break
    values["_entries"] = entries
    return values


def resolve(pid: str, raw: dict, ctx: dict, front: str = "web",
            used: set | None = None) -> tuple[dict, dict]:
    """(values, errors) for one phase from an answers mapping, the way an
    answers file is read: every applicable question takes its key, an
    absent or empty one the default. Every error is kept, by key."""
    errors: dict = {}
    raw = upgrade_answers(raw, ctx)

    def answer(q, default, values):
        key = q["key"]
        if used is not None:
            used.add(key)
        value = parse(q["kind"], raw.get(key), default)
        if q["kind"] in ("list", "accounts") and not value:
            value = list(default)
        err = problem(q, value)
        if err:
            errors[key] = err
            return value
        return typed(q, value)
    return walk(pid, ctx, answer, front), errors


# -- the page's view ------------------------------------------------------

def _web_when(cond):
    """A condition without its install facts (already decided here), or
    None when nothing is left for the page to check."""
    if not cond:
        return None
    conds = cond if isinstance(cond, list) else [cond]
    left = [c for c in conds if "key" in c]
    return left or None


def _web_variants(q: dict, ctx: dict, name: str) -> list[dict]:
    """The question's label variants for the page: each whose install
    facts hold, with the answers it still waits on as its `when` (None:
    it always applies, and the ones after it never do)."""
    out = []
    for v in q.get("variants") or []:
        conds = v.get("when") or []
        conds = conds if isinstance(conds, list) else [conds]
        if not all(holds(c, {}, ctx) for c in conds if "ctx" in c):
            continue
        out.append({"when": _web_when(v.get("when")),
                    "label": named(v.get("web_label") or v["label"], name).strip()})
        if out[-1]["when"] is None:
            break
    return out


def found_accounts(ctx: dict) -> dict:
    """The accounts this machine knows ({"rows", "mac"}, setup_accounts.found)
    as the front end put them in ctx; none when it put none."""
    got = ctx.get("found_accounts")
    got = got() if callable(got) else got
    return got if isinstance(got, dict) else {"rows": [], "mac": None}


def account_offer(ctx: dict, name: str | None = None) -> dict:
    """What the page shows with the accounts question: the options (one per
    address and kind, each with where it was found and whether it can be
    picked), the kinds an added account can be, and a line about this Mac's
    Mail and Calendar when they were not read."""
    src = accounts_source()
    doc = found_accounts(ctx)
    mac = doc.get("mac") or {}
    return {
        "options": [{**o, "note": named(o["note"], name)} for o in src.options(doc)],
        "kinds": [{"value": k, "label": v["label"]} for k, v in src.KINDS.items()
                  if src.pickable(k)],
        "mac": {"say": mac.get("say", ""), "can_ask": bool(mac.get("can_ask")),
                "before": mac.get("before", "") if mac.get("can_ask") else ""}
        if mac.get("say") else None,
        "more": f"Not listed? Add it below. Something else? Ask in {src.DISCUSSIONS}.",
    }


def describe(ctx: dict) -> list[dict]:
    """The page's phases: each web phase with the questions this install
    asks (a question that depends on the profile or the chat platform is
    in or out here), the help from the terminal's notes, and what an
    empty answer takes. A phase that asks this install nothing (the chat
    platform on a profile with no chat) is left out. Every text carries
    the assistant's name in place of {assistant}."""
    name = assistant_name()
    out = []
    for ph in PHASES:
        if not ph.get("web"):
            continue
        qs = []
        for q in asked_on_page(ph["id"]):
            conds = q.get("when") or []
            conds = conds if isinstance(conds, list) else [conds]
            if not all(holds(c, {}, ctx) for c in conds if "ctx" in c):
                continue
            row = {
                "key": q["key"], "kind": q["kind"],
                "label": named(q.get("web_label") or q["label"], name).strip(),
                "why": named(q.get("why") or "", name),
                "help": paragraphs([named(n, name) for n in q.get("note") or []]),
                "required": bool(q.get("required")),
                "when": _web_when(q.get("when")),
                "example": example_of(q, {}, ctx),
                "hint": default_hint(q),
                "check": q.get("check") or "",
            }
            variants = _web_variants(q, ctx, name)
            if variants:
                row["variants"] = variants
            if q["kind"] == "choice":
                row["choices"] = [{"value": r[0], "label": named(r[1], name)} for r in q["choices"]]
            if q.get("choices_from"):
                row["choices_from"] = q["choices_from"]
            if q["kind"] == "accounts":
                row.update(account_offer(ctx, name))
            if q["kind"] == "int":
                row["min"] = q.get("min", 0)
            if q.get("must"):
                row["must"] = True
            if q.get("notice"):
                row["notice"] = notice_text()
            if q.get("later"):
                row["later"] = {"where": q["later"], "text": later_text(q, ph["id"], name)}
            qs.append(row)
        if not qs:
            continue
        intro = [named(line, name).replace("{private_dir}", str(ctx.get("private_dir") or "~/.ea-private"))
                 for line in ph.get("web_intro") or ph.get("intro") or []]
        if ph["id"] == "vip" and ctx.get("vips"):
            intro.append(f"  Current VIPs: {', '.join(ctx['vips'])}. They stay; add more here.")
        out.append({"id": ph["id"], "title": ph["title"], "intro": paragraphs(intro),
                    "why": named(ph.get("why") or "", name), "questions": qs,
                    "first_run": any(not q.get("later") for q in qs)})
    return out


def current(ctx: dict) -> dict:
    """Every web question's value now: the existing config, else the
    default (the `--update` view). A secret is never sent back."""
    values: dict = {}
    for pid in web_phases():
        for q in asked_on_page(pid):
            got = default_of(q, values, ctx)
            if q["kind"] == "secret":
                got = ""
            elif q["kind"] in ("int", "choice") and got != "" and problem(q, got) is None:
                got = typed(q, got)
            values[q["key"]] = got
    return values

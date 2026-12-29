"""Which of the assistant's Outlook mail verbs work on a Gmail install or on
a Mac's own mail, and what it is told for each one that does not.

The assistant reaches mail through two CLIs: graph_actions.py (Outlook)
and mail_actions.py --provider outlook|gmail, which runs graph_actions or
gmail_client in its own process. Under mail mediation both forward the
call to the owner-side mediator, which runs it with the token. On an
install whose mail is Gmail (mail.backend "gmail", accounts.py) there is
no Microsoft sign-in, so a graph_actions mail verb would end on a Graph
sign-in error that says nothing useful. graph_actions asks this module
first, before the call leaves (refuse_on_gmail), and answers in one JSON
line with the command that does the same on Gmail, or why there is none:

- TWINS: the verb has a Gmail twin. The answer names it: the unified
  verb (mail_actions.py ... --provider gmail) where there is one, else
  gmail_client.py's own (get-thread, the attachment verbs), each of which
  goes through the mediator like every other.
- OUTLOOK_ONLY: the verb is Outlook's by nature (categories, a snooze to a
  folder, To Do, Teams, the People API); the answer says what to do
  instead.
- ON_GMAIL: graph_actions runs the verb itself on the Gmail backend
  (accounts.mail()): archive-message and archive-conversation, which
  ledger.py close calls for every close. They change labels, so they need
  the Gmail sign-in that allows it (gmail_client.py setup --labels).

Every other graph_actions verb runs as before: the calendar verbs follow
calendar.backend, and the bot's own verbs (send-draft, request-confirm,
draft-states, get-gmail-draft, send-gmail-draft, web-links, ...) are its
business. On an Outlook install nothing here answers.

On a Mac's own mail (mail.backend "macos") graph_actions reads mail through
the Mail app and nothing writes, sends or moves it. ON_MAC lists the verbs
that run; each other one, one added later too, is refused with one plain
sentence (mac_refusal). The entry point asks before the call leaves, from
the caller's record of the choice. graph_actions.run_verb asks again in the
process that would run the verb, which in an owner process reads the
owner's record, and before a one-time approval is spent.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

MA = "mail_actions.py"
GC = "gmail_client.py"

# graph_actions verb -> the command that does it on Gmail: the unified
# mail CLI's verb where it has one, else gmail_client's own (the verbs the
# unified CLI does not run, docs/ea/gmail.md). <account> is filled in.
TWINS = {
    "search-mail": f"{MA} search --provider gmail --query '<Gmail search syntax>'",
    "list-mail": (f"{MA} search --provider gmail --query 'in:inbox newer_than:2d' (in:sent, "
                  f"label:<name>)"),
    "get-message": f"{MA} get-message --provider gmail --message-id <id>",
    "get-conversation": f"{GC} get-thread --email <account> --thread-id <thread id>",
    "get-attachments": f"{GC} list-attachments --email <account> --message-id <id>",
    "download-attachment": (f"{GC} download-attachment --email <account> --message-id <id> "
                            f"--attachment-id <id> --output <file>"),
    "scan-attachments": (f"{GC} list-attachments --email <account> --message-id <id>, then "
                         f"{GC} download-attachment and doc_text.py on the file"),
    "mark-read": f"{MA} mark-read --provider gmail --message-id <id>",
    "mark-unread": f"{MA} mark-unread --provider gmail --message-id <id>",
    "create-draft": f"{MA} create-draft --provider gmail ...",
    "create-reply": f"{MA} create-reply --provider gmail --message-id <id> ...",
    "update-draft": f"{MA} update-draft --provider gmail --draft-id <id> ...",
    "delete-draft": f"{MA} delete-draft --provider gmail --draft-id <id>",
    "create-forward": f"{MA} create-forward --provider gmail --message-id <id> ...",
    "preflight-check": f"{MA} preflight-check --provider gmail --draft-id <id>",
    "attach-file": f"{GC} attach-file --email <account> --draft-id <id> --file <path>",
    "remove-attachment": f"{GC} remove-attachment --email <account> --draft-id <id> --name <file>",
}

# graph_actions verb -> why it has no Gmail twin, and what to do instead.
OUTLOOK_ONLY = {
    "set-categories": ("Categories are Outlook's. On Gmail the mail tagger writes labels of "
                       "the same names; there is no verb to set one by hand."),
    "snooze-message": ("A snooze moves the message to an Outlook folder until its day, and "
                       "the Gmail API has no snooze. Give the ledger row a --deadline instead."),
    "wake-snoozed": "There are no Outlook snoozes on a Gmail install.",
    "create-todo": "To Do lists are Microsoft's. Add a ledger row with ledger.py add instead.",
    "get-teams-chats": "Teams chats come only with a Microsoft account.",
    "resolve-contact": ("The contact lookup reads Microsoft's People API. Find the address "
                        f"in mail with {MA} search --provider gmail --query 'from:<name>'."),
}

# graph_actions verbs it runs itself on the Gmail backend.
ON_GMAIL = ("archive-message", "archive-conversation")


# graph_actions verbs that run on a Mac's own mail: the reads of mail,
# the calendar verbs (they follow calendar.backend), the approval step and
# the Gmail draft verbs of an account beside it.
ON_MAC = frozenset({
    "search-mail", "list-mail", "get-message", "get-conversation", "get-attachments",
    "download-attachment", "scan-attachments",
    "calendar-view", "get-event", "events-with", "check-tie", "create-event", "update-event",
    "delete-event", "clear-hold",
    "request-confirm", "get-gmail-draft", "send-gmail-draft",
})


def mail_backend() -> str:
    """The mail backend this process reads (accounts.configured). A record
    of it that cannot be read is accounts.AccountsUnreadable, and the verb
    ends with that sentence: Outlook never answers for another mailbox."""
    import accounts
    try:
        return accounts.configured("mail")
    except accounts.AccountsUnreadable:
        raise
    except Exception:
        return "graph"


def _account() -> str:
    try:
        import accounts
        return accounts.account("mail")
    except Exception:
        return ""


def gmail_answer(verb: str) -> dict | None:
    """The answer graph_actions gives for `verb` on a Gmail install, or
    None when the verb runs (any verb on an Outlook install)."""
    if verb not in TWINS and verb not in OUTLOOK_ONLY:
        return None
    if mail_backend() != "gmail":
        return None
    if verb in TWINS:
        use = TWINS[verb].replace("<account>", _account() or "<account>")
        return {"status": "error", "provider": "gmail",
                "message": (f"This install's mail is Gmail: graph_actions.py {verb} reads "
                            f"Outlook only. Run: python3 {HERE}/{use}"),
                "use": use}
    return {"status": "error", "provider": "gmail", "outlook_only": True,
            "message": f"This install's mail is Gmail: {verb} is Outlook only. "
                       f"{OUTLOOK_ONLY[verb]}"}


def _verb(argv: list[str]) -> str:
    return next((a for a in argv if not a.startswith("-")), "")


def refuse_on_gmail(argv: list[str]) -> None:
    """graph_actions' entry point: on a Gmail install, a mail verb with a
    Gmail twin or none ends here with its answer (exit 2), before the call
    goes to the mediator."""
    answer = gmail_answer(_verb(argv))
    if answer is not None:
        print(json.dumps(answer, indent=2))
        raise SystemExit(2)


def mac_refusal(verb: str, *, gmail: bool = False) -> str:
    """Why `verb` does not run on a Mac's own mail, in one plain sentence,
    or "" when it runs (any verb on another install). `gmail`: the call
    names a Gmail account (draft-states --email), so it reads that one."""
    if verb in ON_MAC or (verb == "draft-states" and gmail) or mail_backend() != "macos":
        return ""
    try:
        import native_accounts
    except ModuleNotFoundError:  # imported as preprocessor.<mod>
        from preprocessor import native_accounts
    return native_accounts.no_mail_writes_line()


def refuse_on_mac(verb: str, *, gmail: bool = False) -> None:
    """End here with mac_refusal's sentence (exit 2) when there is one."""
    line = mac_refusal(verb, gmail=gmail)
    if line:
        print(json.dumps({"status": "unsupported", "error": line}, indent=2))
        raise SystemExit(2)


def gmail_client_or_none():
    """The Gmail backend when this process's mail is Gmail (for the ON_GMAIL
    verbs), else None."""
    if mail_backend() != "gmail":
        return None
    import accounts
    return accounts.mail()


def table() -> list[dict]:
    """Every verb this module answers for, for the docs and the tests."""
    rows = [{"verb": v, "gmail": "twin", "use": TWINS[v]} for v in TWINS]
    rows += [{"verb": v, "gmail": "outlook-only", "why": OUTLOOK_ONLY[v]} for v in OUTLOOK_ONLY]
    rows += [{"verb": v, "gmail": "runs on gmail"} for v in ON_GMAIL]
    return rows

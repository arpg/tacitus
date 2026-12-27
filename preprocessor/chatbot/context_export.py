"""Context exports: a thread's context as a file, in three phases. The
owner's side gathers the mail and files into a private workspace; the
remote model, or the hosted model that chats run on, writes the briefing;
the bundle is uploaded. A basic briefing stands in when none is
written.

The owner's workspace holds the whole text. A hosted model and the
resident's account get the hosted manifest alone, where kept mail is no
more than its keep level gives a lane on its own
(preprocessor/context_export.py, hosted_manifest).
"""
import json
import logging
from datetime import datetime
from pathlib import Path
from preprocessor import chat as _chat, hosted_text as _hosted_text, resident_io as _resident_io
from preprocessor.chatbot.turns import _active_lock, _active_threads
from preprocessor.chatbot.claude_run import _sudo_claude_cmd
from preprocessor.chatbot.turn_prompt import (
    _build_claude_md, _read_file_safe, _resident_write_grants,
)
from preprocessor.chatbot.dash_rewrite import _remote_text

log = logging.getLogger("ea-chat-bot")

# Bound by ea-chat-bot.py when it imports this module (chatbot.bind):
# the bot's own objects, made once at its start and never replaced.
BOUND = (
    "EA_BOT_HOME", "EA_DIR", "FRONTEND", "MODEL", "SCRIPT_DIR", "_DISALLOWED_TOOLS",
    "_swap_reaction",
)
EA_BOT_HOME = None
EA_DIR = None
FRONTEND = None
MODEL = None
SCRIPT_DIR = None
_DISALLOWED_TOOLS = None
_swap_reaction = None


# The manifest text the remote model gets for a context export: well inside
# its context window, with room for the skill text and the briefing.
CONTEXT_EXPORT_MANIFEST_CHARS = 200_000
# A context export is one long remote call on demand; it can queue for a
# request slot far longer than the bot's other short remote calls can.
CONTEXT_EXPORT_SLOT_WAIT_S = 45.0
# How long the hosted model has for the briefing.
CONTEXT_EXPORT_HOSTED_S = 300
NO_SUMMARY = "The export has the conversation and the mail as they are, with no summary."


def _kept_line(kept: int) -> str:
    """The export's first line when a hosted model wrote it with `kept`
    emails held back; '' for none."""
    if not kept:
        return ""
    return (f"{kept} email{' is' if kept == 1 else 's are'} not here in full: your privacy rules keep "
            f"{'its' if kept == 1 else 'their'} text from hosted models.\n\n")


def _unread_line(unread: int) -> str:
    """The export's line for emails the thread names that could not be
    read; '' for none."""
    if not unread:
        return ""
    return (f"{unread} email{'' if unread == 1 else 's'} named in this conversation could not be read, so "
            f"{'it is' if unread == 1 else 'they are'} not in this export.\n\n")


def _hosted_view(export_dir: Path) -> tuple[str, int]:
    """(the manifest as a hosted model and the resident may have it, how
    many emails it holds back), by the rules in force now; ("", 0) when it
    could not be made: they get nothing then."""
    import subprocess as sp
    try:
        r = sp.run(
            ["python3", str(SCRIPT_DIR / "preprocessor" / "context_export.py"),
             "hosted", "--export-dir", str(export_dir)],
            capture_output=True, text=True, timeout=120, cwd=str(SCRIPT_DIR),
        )
        if r.returncode == 0:
            return r.stdout, int(json.loads(r.stdout)["emails_kept"])
        log.error(f"context_export hosted failed: {str(r.stderr or r.stdout)[-300:]}")
    except (OSError, sp.SubprocessError, ValueError, TypeError, KeyError) as e:
        log.error(f"context_export hosted failed: {type(e).__name__}")
    return "", 0


def _handle_context_export(channel: str, thread_ts: str | None, msg_ts: str):
    """Export thread context as a downloadable file.

    Three phases:
    1. Collect: run context_export.py collect (as the owner) to gather emails +
       attachments into an owner-private workspace
    2. Summarize: the remote model writes the briefing markdown from the
       manifest when one is configured; otherwise the hosted model that chats
       run on does (hosted_text.run), from the hosted manifest: Claude (as
       ea-bot) from a copy placed in the resident's exports dir, another one
       from its prompt. No model that is not set up here is started, and
       none when the hosted manifest cannot be made
    3. Package + upload: bundle the private workspace and upload it

    The resident sees only the hosted manifest and writes only briefing.md;
    the bot writes into the resident's space with the resident's access and
    reads briefing.md back the same way. What the remote model or code
    writes from the whole text stays in the private workspace.
    """
    import subprocess as sp
    import tempfile

    try:
        # Thread-only check
        if not thread_ts:
            FRONTEND.post(
                channel=channel,
                text=":x: Use 'export this' in a thread to export its context.",
            )
            _swap_reaction(channel, msg_ts, "eyes", "x")
            return

        FRONTEND.post(
            channel=channel, thread_ts=thread_ts,
            text=":package: Packaging context...",
        )

        # --- Phase 1: Collect ---
        # Fetch raw thread messages
        try:
            raw_messages = FRONTEND.thread_replies(channel, thread_ts, 50)
        except Exception as e:
            log.error(f"Failed to fetch thread: {e}")
            raw_messages = []

        # Format messages for the manifest
        thread_msgs = []
        from preprocessor import signin_addresses as _addresses
        for msg in raw_messages:
            sender = "EA" if msg.is_self or msg.is_bot else "User"
            text = _addresses.redact(msg.text.strip())
            if text and text != "Working on it...":
                thread_msgs.append({"sender": sender, "text": text})

        # The owner's workspace (thread, attachments, package) is private;
        # the resident gets its own dir for the manifest and the briefing.
        timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        export_dir = _chat.private_dir() / "exports" / timestamp
        export_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        share_dir = EA_DIR / "exports" / timestamp

        thread_json_path = export_dir / "thread-messages.json"
        thread_json_path.write_text(json.dumps(thread_msgs, indent=2))

        # Run collect (as the owner, needs Graph API)
        collect_result = sp.run(
            ["python3", str(SCRIPT_DIR / "preprocessor" / "context_export.py"),
             "collect",
             "--thread-json", str(thread_json_path),
             "--output-dir", str(export_dir)],
            capture_output=True, text=True, timeout=120,
            cwd=str(SCRIPT_DIR),
        )
        if collect_result.returncode != 0:
            log.error(f"context_export collect failed: {collect_result.stderr}")

        try:
            collect_data = json.loads(collect_result.stdout)
        except Exception:
            collect_data = {}

        log.info(f"Context export collect: {collect_data.get('emails_found', 0)} emails, "
                 f"{collect_data.get('attachments_downloaded', 0)} attachments, "
                 f"{collect_data.get('ledger_entries_matched', 0)} ledger entries")

        # --- Phase 2: a model writes the briefing ---
        own_manifest = export_dir / "manifest.json"
        manifest_path = share_dir / "manifest.json"
        briefing_path = share_dir / "briefing.md"
        try:
            manifest_text = own_manifest.read_text()
            manifest = json.loads(manifest_text)
            gathered = True
        except (OSError, ValueError):
            gathered = False
            manifest = {"exported_at": timestamp, "thread_messages": thread_msgs}
            manifest_text = json.dumps(manifest)
            FRONTEND.post(channel=channel, thread_ts=thread_ts,
                          text=":warning: I could not gather the mail. The export has the conversation alone.")

        skill_text = _read_file_safe(SCRIPT_DIR / "skills" / "context-export.md")

        # The remote model writes the briefing when one is configured: code
        # hands it the manifest and writes its answer where Claude would.
        def _in_thread_prompt(manifest_json: str) -> str:
            return f"""{skill_text}

You are in in-thread mode. The bot already ran the collect step. The
manifest JSON follows. Write the briefing markdown it describes. Output
only the markdown, with no preamble and no code fences.

Manifest:
{manifest_json[:CONTEXT_EXPORT_MANIFEST_CHARS]}"""

        briefing_text = _remote_text(
            _in_thread_prompt(manifest_text),
            purpose="chat-context-export", max_tokens=6000, timeout=300,
            slot_wait=CONTEXT_EXPORT_SLOT_WAIT_S)

        def _claude_briefing(_prompt, model, *, timeout):
            """Claude's own run: it reads the manifest file and writes the
            briefing file, so the result carries no text."""
            if not handed:
                return {"text": "", "rc": 1, "stderr": "the manifest was not handed over", "usage": {}}
            # The export reads the manifest and writes one file: no MCP
            # server and no connector.
            export_flags = ["--model", model, "--allowedTools",
                            "Read" + _resident_write_grants(), "--strict-mcp-config"]
            if _DISALLOWED_TOOLS:
                export_flags += ["--disallowedTools", _DISALLOWED_TOOLS]
            # The run starts in ea-bot's home, which holds no CLAUDE.md, so
            # the prompt carries the core and the overlay itself.
            claude_md = _build_claude_md(set(), export_flags, EA_BOT_HOME)
            prompt = f"""{claude_md}

{skill_text}

The manifest is at: {manifest_path}
Write the briefing markdown to: {briefing_path}

Read the manifest now and produce the briefing."""

            # The prompt goes in on stdin: an argument is readable in the
            # process list.
            manifest_claude_args = ["-p"] + export_flags
            r = sp.run(
                _sudo_claude_cmd(manifest_claude_args),
                input=prompt, capture_output=True, text=True, timeout=timeout,
                cwd=EA_BOT_HOME,
            )
            return {"text": "", "rc": r.returncode, "stderr": str(r.stderr or "")[-300:], "usage": {}}

        # Asked for only now, so a rule the owner set while the local model
        # tried counts.
        shared_text, emails_kept = _hosted_view(export_dir) if gathered and not briefing_text else ("", 0)
        if shared_text:
            handed = (_resident_io.make_dir(share_dir, 0o2775)
                      and _resident_io.replace_text(manifest_path, shared_text, 0o664))
            if not handed:
                log.warning("context export: could not hand the manifest to the resident")
            hosted = _hosted_text.run("chat", _in_thread_prompt(shared_text), MODEL,
                                      timeout=CONTEXT_EXPORT_HOSTED_S, claude=_claude_briefing)
            # Claude's briefing is read back as the resident: the text is
            # uploaded, so a link at the name must not hand the bot a file
            # only the owner may read.
            briefing_text = hosted.get("text") or _resident_io.read_text(briefing_path)
            if briefing_text:
                briefing_text = _kept_line(emails_kept) + briefing_text
            if hosted.get("failed"):
                FRONTEND.post(channel=channel, thread_ts=thread_ts, text=f"{hosted['failed']} {NO_SUMMARY}")
        elif gathered and not briefing_text:
            FRONTEND.post(channel=channel, thread_ts=thread_ts,
                          text=f"The mail could not be checked against your privacy rules. {NO_SUMMARY}")
        if not briefing_text:
            log.warning("no model wrote the briefing, creating it from the manifest")
            # Fallback: write a basic briefing from the manifest
            _write_fallback_briefing(manifest, export_dir / "briefing.md")
            briefing_text = (export_dir / "briefing.md").read_text()
        (export_dir / "briefing.md").write_text(_unread_line(len(manifest.get("emails_unread") or []))
                                                + briefing_text)

        # --- Phase 3: Package and upload ---
        package_result = sp.run(
            ["python3", str(SCRIPT_DIR / "preprocessor" / "context_export.py"),
             "package",
             "--export-dir", str(export_dir),
             "--briefing", "briefing.md"],
            capture_output=True, text=True, timeout=30,
            cwd=str(SCRIPT_DIR),
        )

        try:
            package_data = json.loads(package_result.stdout)
        except Exception:
            package_data = {}

        if package_data.get("status") != "ok":
            FRONTEND.post(
                channel=channel, thread_ts=thread_ts,
                text=f":x: Export packaging failed: {package_data.get('error', 'unknown')}",
            )
            _swap_reaction(channel, msg_ts, "eyes", "x")
            return

        # Upload files to Slack
        md_path = package_data.get("markdown_path")
        if md_path:
            FRONTEND.upload(
                channel, md_path,
                thread_ts=thread_ts,
                filename="context-export.md",
                title="Context Export",
                comment=":package: Here's the exported context (markdown).",
            )

        tarball_path = package_data.get("tarball_path")
        if tarball_path:
            FRONTEND.upload(
                channel, tarball_path,
                thread_ts=thread_ts,
                filename="context-export.tar.gz",
                title="Context Export (with attachments)",
                comment=":file_folder: Full export with attachments.",
            )

        _swap_reaction(channel, msg_ts, "eyes", "white_check_mark")

    except Exception as e:
        log.exception("Context export failed")
        FRONTEND.post(
            channel=channel, thread_ts=thread_ts or msg_ts,
            text=f":x: Export failed: {e}",
        )
        _swap_reaction(channel, msg_ts, "eyes", "x")
    finally:
        with _active_lock:
            _active_threads.discard(msg_ts)


def _write_fallback_briefing(manifest: dict, output_path: Path):
    """Write a basic briefing when no model produced one."""
    lines = ["# Context Export", f"Exported: {manifest.get('exported_at', 'unknown')}", ""]

    lines.append("## Conversation Thread")
    for msg in manifest.get("thread_messages", []):
        sender = msg.get("sender", "?")
        text = msg.get("text", "")
        lines.append(f"**[{sender}]**: {text}\n")

    if manifest.get("emails"):
        lines.append("## Email Content")
        for email in manifest["emails"]:
            lines.append(f"### {email.get('subject', '(no subject)')}")
            lines.append(f"From: {email.get('from_name', '')} <{email.get('from_email', '')}>")
            lines.append(f"Date: {email.get('date', '')}\n")
            lines.append(email.get("body_text", "(no body)"))
            lines.append("\n---\n")

    if manifest.get("ledger_entries"):
        lines.append("## Tracked Items")
        for entry in manifest["ledger_entries"]:
            lines.append(f"- **{entry.get('description', '')}** -- "
                         f"Status: {entry.get('status', '?')}, "
                         f"Due: {entry.get('due_by', 'none')}")

    output_path.write_text("\n".join(lines))

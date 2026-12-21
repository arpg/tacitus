"""
PDF attachment scanner for the EA preprocessor.

Extracts actionable information from PDF attachments on emails:
- Submission email addresses and instructions
- Deadlines and due dates
- Required documents or forms
- Portal URLs

Runs at zero Claude tokens — text extraction + regex, no model call.

No PDF reader runs in an owner process, where the mail tokens are:
extract_text_from_pdf hands an owner process's read to pdf_child.py, which
reads it in a confined child, or, on a host with no sandbox, in a
separated pdftotext child (pdf_fallback.py), or not at all (NOT_READ); the
reader's library loads only in the confined child or in the resident's
own process (extract_here).
"""

import base64
import importlib
import importlib.util
import io
import os
import re
import shutil
import subprocess
import sys
from typing import Optional


def _found(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError):
        return False


# Extraction backends, in preference order: the maintained `pypdf`, the
# legacy `PyPDF2` name, then poppler's pdftotext. A host with none of them
# must never return an empty string that reads like "this PDF holds no
# text"; extract_text_from_pdf keeps the two apart. The library is found
# here and imported only where a PDF is read (load_readers).
_PDF_LIB = "pypdf" if _found("pypdf") else ("PyPDF2" if _found("PyPDF2") else "")
PdfReader = None


def load_readers() -> None:
    """Import the PDF library, before the child confines itself."""
    global PdfReader
    if PdfReader is None and _PDF_LIB:
        try:
            PdfReader = importlib.import_module(_PDF_LIB).PdfReader
        except Exception:
            PdfReader = None


PDFTOTEXT = shutil.which("pdftotext")
# Kept for callers that only ask "can this host read a PDF at all?".
HAS_PDF = bool(_PDF_LIB or PDFTOTEXT)

# extract_text_from_pdf statuses.
OK = "ok"                       # an extractor ran and produced text
EMPTY = "empty"                 # it ran clean; the PDF genuinely has no text
NO_EXTRACTOR = "no_extractor"   # nothing on this host can read a PDF
NOT_READ = "not_read"           # an owner process with no sandbox and no pdftotext read nothing
NOT_READ_LINE = "the PDF was not read on this computer"


# Patterns for actionable info buried in PDFs.
EMAIL_PATTERN = re.compile(
    r'[\w.+-]+@[\w-]+\.[\w.-]+',
    re.IGNORECASE,
)

# Submission / send-to instructions
SUBMISSION_PATTERNS = [
    re.compile(r'(?:submit|send|email|forward|deliver|return)\s+(?:to|your|a|the|materials?|application|documents?|cv|letter|interest)\b[^.]{0,80}?(' + EMAIL_PATTERN.pattern + r')', re.IGNORECASE),
    re.compile(r'(' + EMAIL_PATTERN.pattern + r')[^.]{0,40}?(?:submit|send|email|forward|application|materials)', re.IGNORECASE),
    re.compile(r'(?:applications?\s+(?:are|should be)\s+(?:reviewed|sent|submitted|emailed))[^.]{0,80}?(' + EMAIL_PATTERN.pattern + r')', re.IGNORECASE),
]

# Deadline patterns
DEADLINE_PATTERNS = [
    re.compile(r'(?:deadline|due date|due by|submit by|no later than|before)\s*[:\-]?\s*(.{5,40}?)(?:\.|$)', re.IGNORECASE),
    re.compile(r'(?:by|before|until)\s+((?:January|February|March|April|May|June|July|August|September|October|November|December)\s+\d{1,2},?\s*\d{4})', re.IGNORECASE),
]

# Required documents
REQUIRED_DOC_PATTERNS = [
    re.compile(r'(?:please\s+(?:submit|provide|include|attach)|required\s+(?:documents?|materials?))[:\s]+(.{10,200}?)(?:\n\n|\.\s)', re.IGNORECASE | re.DOTALL),
    re.compile(r'(?:application\s+(?:requires?|consists?\s+of|includes?)|to\s+apply[,:])\s*(.{10,200}?)(?:\n\n|\.\s)', re.IGNORECASE | re.DOTALL),
]

# Portal / upload URLs
PORTAL_PATTERNS = [
    re.compile(r'(?:submit|upload|apply|portal|online\s+(?:form|application|system))[^.]{0,60}?(https?://[\w./\-?&=%#@!+~]+)', re.IGNORECASE),
    re.compile(r'(https?://[\w./\-?&=%#@!+~]+)[^.]{0,60}?(?:submit|upload|apply|portal|application)', re.IGNORECASE),
]


def _extract_with_library(pdf_bytes: bytes, max_pages: int) -> str:
    load_readers()
    if PdfReader is None:
        raise ImportError(f"{_PDF_LIB} did not load")
    reader = PdfReader(io.BytesIO(pdf_bytes))
    pages = reader.pages[:max_pages]
    return "\n".join(page.extract_text() or "" for page in pages)


def _extract_with_pdftotext(pdf_bytes: bytes, max_pages: int) -> str:
    """poppler's pdftotext, reading the PDF on stdin and writing to stdout.

    Nothing touches the filesystem: the bytes come from a Graph attachment
    and the resident must not be able to steer a temp-file path.
    """
    proc = subprocess.run(
        [PDFTOTEXT, "-q", "-f", "1", "-l", str(max_pages), "-", "-"],
        input=pdf_bytes, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        timeout=60,
    )
    if proc.returncode != 0:
        raise RuntimeError(
            (proc.stderr or b"").decode("utf-8", "replace").strip()[:200]
            or f"pdftotext exit {proc.returncode}")
    return proc.stdout.decode("utf-8", "replace")


def _owner_process() -> bool:
    """True in an owner process, where no PDF is parsed: the mediator's
    child (it marks every child it starts as owner-side), or a process the
    owner checks call the owner's. An unknown answer counts as owner."""
    try:
        import mail_mediation
        if os.environ.get(mail_mediation.OWNER_SIDE_ENV) == "1":
            return True
        import owner_trust
        return owner_trust.is_owner_process()
    except Exception:
        return True


def extract_text_from_pdf(pdf_bytes: bytes,
                          max_pages: int = 10, *, resident_ok: bool = False) -> tuple[str, str]:
    """Extract text from PDF bytes. Returns (text, status).

    status is OK, EMPTY, NO_EXTRACTOR, NOT_READ or "failed: <reason>". The
    split matters: a caller acting on "no text" must be able to tell a
    scanned image PDF (EMPTY, there really is nothing to read) from an
    extraction that never happened (NO_EXTRACTOR / NOT_READ / failed).

    In an owner process the read runs at the level pdf_child chooses
    (pdf_child.extract); elsewhere here (extract_here). `resident_ok`
    says the keep gate would hand the assistant account this file, so a
    host with no sandbox may read it as that account.
    """
    if _owner_process():
        try:
            import pdf_child
        except ModuleNotFoundError:
            from preprocessor import pdf_child
        return pdf_child.extract(pdf_bytes, max_pages, resident_ok=resident_ok)
    return extract_here(pdf_bytes, max_pages)


def extract_here(pdf_bytes: bytes, max_pages: int = 10) -> tuple[str, str]:
    """extract_text_from_pdf in this process: the resident's, or the
    confined child's.

    Every non-OK status is also reported on stderr, so an empty return is
    never silent.
    """
    reasons = []
    ran_clean = False
    for name, fn in ((_PDF_LIB, _extract_with_library),
                     ("pdftotext" if PDFTOTEXT else "", _extract_with_pdftotext)):
        if not name:
            continue                      # that backend is not on this host
        try:
            text = fn(pdf_bytes, max_pages)
        except Exception as e:
            reasons.append(f"{name}: {type(e).__name__}: {e}")
            continue
        ran_clean = True
        if text.strip():
            return text, OK

    if ran_clean and not reasons:
        # Every backend present ran and found nothing: a scan, or a PDF whose
        # text lives in images. That IS "no text in this PDF".
        print("  PDF holds no extractable text (scanned image?)",
              file=sys.stderr)
        return "", EMPTY
    if reasons:
        # Something errored, so "no text" is not an answer we can stand
        # behind, even if another backend returned empty cleanly.
        print("  PDF extraction failed: " + "; ".join(reasons), file=sys.stderr)
        return "", "failed: " + "; ".join(reasons)
    print("  PDF extraction unavailable: install pypdf (requirements.txt) "
          "or poppler-utils for pdftotext", file=sys.stderr)
    return "", NO_EXTRACTOR


def extract_text_from_pdf_bytes(pdf_bytes: bytes, max_pages: int = 10, *,
                                resident_ok: bool = False) -> str:
    """Text only, for callers that do not care why it is empty.

    Prefer extract_text_from_pdf: this one cannot tell you whether the PDF
    was empty or unreadable.
    """
    return extract_text_from_pdf(pdf_bytes, max_pages, resident_ok=resident_ok)[0]


def unread_reason(status: str) -> str:
    """What a caller says of a PDF that gave no text for `status`: the
    fixed line for NOT_READ, the status itself otherwise."""
    return NOT_READ_LINE if status == NOT_READ else status


def extract_actionable_info(text: str) -> dict:
    """
    Scan PDF text for actionable information.
    Returns a dict with found items; empty dict if nothing actionable.
    """
    if not text.strip():
        return {}

    info = {}

    all_emails = set(EMAIL_PATTERN.findall(text))
    # Strip trailing periods and drop image/document filenames.
    all_emails = {
        e.rstrip('.')
        for e in all_emails
        if not e.rstrip('.').endswith(('.png', '.jpg', '.gif', '.pdf'))
        and '@' in e
        and '.' in e.split('@')[1]
    }

    # Find submission-specific email addresses (with surrounding context)
    submission_emails = set()
    submission_context = []
    for pattern in SUBMISSION_PATTERNS:
        for match in pattern.finditer(text):
            email = match.group(1).rstrip('.')
            submission_emails.add(email)
            ctx = match.group(0).strip()
            if len(ctx) > 200:
                ctx = ctx[:200]
            submission_context.append(ctx)

    if submission_emails:
        info["submission_emails"] = sorted(submission_emails)
        info["submission_instructions"] = submission_context[:3]

    # Non-submission emails that might still be relevant contacts
    other_emails = all_emails - submission_emails
    # Filter to likely-relevant ones (not generic image/tracking addresses)
    other_emails = {
        e for e in other_emails
        if not any(skip in e.lower() for skip in [
            'noreply', 'no-reply', 'donotreply', 'tracking',
            'unsubscribe', 'bounce', 'mailer',
        ])
    }
    if other_emails:
        info["other_contacts"] = sorted(other_emails)

    deadlines = []
    for pattern in DEADLINE_PATTERNS:
        for match in pattern.finditer(text):
            deadline_text = match.group(1).strip() if match.lastindex else match.group(0).strip()
            if len(deadline_text) > 5:
                deadlines.append(deadline_text)
    if deadlines:
        info["deadlines"] = deadlines[:3]

    required_docs = []
    for pattern in REQUIRED_DOC_PATTERNS:
        for match in pattern.finditer(text):
            doc_text = match.group(1).strip()
            if len(doc_text) > 10:
                required_docs.append(doc_text)
    if required_docs:
        info["required_documents"] = required_docs[:3]

    portal_urls = set()
    for pattern in PORTAL_PATTERNS:
        for match in pattern.finditer(text):
            url = match.group(1)
            portal_urls.add(url)
    if portal_urls:
        info["portal_urls"] = sorted(portal_urls)

    return info


MAX_PDFS = 3
MAX_PDF_BYTES = 2_000_000


def is_pdf(att: dict) -> bool:
    """A Graph attachment ({"name", "contentType", ...}) that is a PDF, by
    its type or its file name."""
    return ((att.get("contentType") or "").lower() == "application/pdf"
            or (att.get("name") or "").lower().endswith(".pdf"))


def pdfs_to_read(attachments: list, max_pdfs: int = MAX_PDFS,
                 max_size_bytes: int = MAX_PDF_BYTES) -> list:
    """The PDFs a scan reads, in order: the first `max_pdfs` PDFs of the
    message, less any over `max_size_bytes` (a large one still counts
    toward the first `max_pdfs`)."""
    out = []
    for att in [a for a in attachments if is_pdf(a)][:max_pdfs]:
        size = att.get("size") or 0
        if size > max_size_bytes:
            print(f"  Skipping large PDF: {att.get('name', 'unknown.pdf')} ({size} bytes)", file=sys.stderr)
            continue
        out.append(att)
    return out


def scan_pdf_attachments(attachments: list, fetch, max_pdfs: int = MAX_PDFS,
                         max_size_bytes: int = MAX_PDF_BYTES, *,
                         resident_ok: bool = False) -> Optional[dict]:
    """The hints of one message's PDF attachments, or None when nothing
    actionable was found and nothing went unread.

    `attachments` is the message's Graph attachment list (name,
    contentType, size). `fetch(att)` gives one PDF's bytes; None skips the
    file without a word (an attachment with no bytes to read); a string is
    why the file could not be fetched, reported with the files that could
    not be read. The owner-side scan below and the resident's scan
    (attachment_reads.py) both read through here; `resident_ok` is
    extract_text_from_pdf's."""
    if not any(is_pdf(a) for a in attachments):
        return None

    combined_info = {}
    scanned_names = []
    unreadable = []

    for att in pdfs_to_read(attachments, max_pdfs, max_size_bytes):
        name = att.get("name", "unknown.pdf")
        pdf_bytes = fetch(att)
        if pdf_bytes is None:
            continue
        if isinstance(pdf_bytes, str):
            unreadable.append({"name": name, "reason": pdf_bytes})
            continue

        text, status = extract_text_from_pdf(pdf_bytes, resident_ok=resident_ok)
        if not text:
            # EMPTY means the PDF really holds no text. Any other status
            # means it was never read, which the caller must hear about.
            if status != EMPTY:
                unreadable.append({"name": name, "reason": unread_reason(status)})
            continue

        info = extract_actionable_info(text)
        if info:
            scanned_names.append(name)
            for key, value in info.items():
                if key not in combined_info:
                    combined_info[key] = value
                elif isinstance(value, list):
                    combined_info[key] = list(set(combined_info[key] + value))

    if not combined_info and not unreadable:
        return None

    if scanned_names:
        combined_info["scanned_attachments"] = scanned_names
    if unreadable:
        # Reported even when nothing else was found: "I could not read this"
        # is the one hint a caller must not mistake for "there was nothing
        # in it".
        combined_info["unreadable_attachments"] = unreadable
    return combined_info


def scan_message_pdf_attachments(
    message_id: str,
    graph_module,
    max_pdfs: int = MAX_PDFS,
    max_size_bytes: int = MAX_PDF_BYTES,
    *,
    resident_ok: bool = False,
) -> Optional[dict]:
    """
    Fetch PDF attachments for a message and extract actionable info, in
    this process: the preprocessor's scan of new mail. A lane's scan is
    `graph_actions.py scan-attachments`, which reads the files as the
    resident (attachment_reads.py).

    Args:
        message_id: Outlook message ID
        graph_module: The graph_client module (to avoid circular imports)
        max_pdfs: Max number of PDFs to scan per message
        max_size_bytes: Skip PDFs larger than this (2MB default)
        resident_ok: the keep gate would hand the assistant account
            these files (extract_text_from_pdf)

    Returns:
        Dict with attachment hints, or None if nothing actionable found.
    """
    try:
        attachments = graph_module.get_attachments(message_id)
    except Exception as e:
        print(f"  Failed to fetch attachments for ...{message_id[-20:]}: {e}", file=sys.stderr)
        return None

    def fetch(att):
        # Graph's list carries each file attachment's bytes.
        content_b64 = att.get("contentBytes", "")
        if not content_b64:
            return None
        try:
            return base64.b64decode(content_b64)
        except Exception:
            return None
    return scan_pdf_attachments(attachments, fetch, max_pdfs, max_size_bytes, resident_ok=resident_ok)

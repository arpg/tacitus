- **A PDF that comes with your mail is read in a sealed-off helper, away
  from your mail sign-in.** When the assistant reads the text of a PDF
  for a message's record, for a question about the mail, or for the
  morning briefing's hints, the reading now happens in a short-lived
  helper with no access to your private files, your sign-in or the
  network, and with limits on its memory and time. The text it reads is
  the same. On Linux this uses the kernel's own sandbox and on macOS the
  system sandbox; `python3 preprocessor/pdf_child.py --check` shows which
  one your computer uses. A computer with neither still reads PDFs in
  the helper, with the limits but not the sandbox, and one log line says
  so.

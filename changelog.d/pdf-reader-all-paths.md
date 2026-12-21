- **On a computer with no sandbox, a PDF in your mail is read by a
  separate, limited program, or not at all, and the status light says
  which.** Where the system sandbox for PDFs is missing (an older Linux
  kernel, some containers, a Mac without sandbox-exec), the assistant no
  longer reads a sender's PDF in its sandbox helper without the sandbox.
  It reads it with poppler's `pdftotext` in a separate process with no
  access to your settings or sign-in variables, with limits on its
  memory, time and output, and, on Linux, with no network; it runs as
  the assistant's own account for files that account may already open.
  Where `pdftotext` is missing too, it reads no PDF text, and the record
  and the briefing say "the PDF was not read on this computer". The
  status light shows "PDFs read with less protection" or "PDFs in mail
  are not read", and `python3 preprocessor/pdf_child.py --check` and the
  doctor's "PDF reader" row name the level and what holds there.

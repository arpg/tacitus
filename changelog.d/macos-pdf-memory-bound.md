- **On a Mac, a PDF in your mail can no longer make its reader take all the memory.**
  macOS refuses the memory limit the PDF reader set for itself, so a
  crafted PDF could grow it without bound until its time ran out. Now
  your own process watches the reader every 100 ms and ends it past 1 GB,
  and that read says the reader went past its memory bound.
  `python3 preprocessor/pdf_child.py --check` names the bound
  `rss-watch` instead of `unbounded-as`.

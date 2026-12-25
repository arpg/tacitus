- **The web chat and the setup page start at once on a machine that is
  slow to look up its own name.** Each server Tacitus runs (the web chat,
  the relay, the setup page, the tool gateway and the review pages) binds
  its address without a lookup of the address's name, which nothing read.
  On a Mac that gets no answer to it, the lookup can hold a start for half
  a minute.

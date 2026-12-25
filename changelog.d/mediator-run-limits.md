- **On Codex, a run now has the same limits as on Claude.** The mail
  service itself now checks what a run may do, so the answer does not
  depend on which of the two does the work. A scheduled run reads pages and
  booking links; the steps that change a site, an Overleaf project or a
  review pull request are for a run you asked for. A run that Tacitus
  cannot prove it started has the limits of a scheduled run. After this
  update, close and reopen the assistant's shell if you had one open.
- **With drafting off in your settings, no draft is written, on Claude or
  on Codex.** The assistant puts the text in its reply instead.
- **The check that reads a reply before it posts only reads.** The mail
  service gives it your mail, calendar and pages, and refuses it every
  change, also when the change is asked for late. When a reply says that
  something cannot be done and it can, the check now offers the step in
  place of trying it.
- **A long answer keeps its rights to the end.** A turn that needs the
  model more than once no longer drops to a scheduled run's limits.
- **A plugin can say which of its commands only read** (`reads` in its
  manifest, docs/plugins.md).

- **Answering the autonomy questions again keeps the permissions you gave
  for one contact.** "For this person, just send it" was lost when the
  autonomy step of setup ran again, in the terminal or on the page. Setup
  keeps it now, with every other setting in that file it does not ask
  about, and says for how many contacts a permission stays (#1110).
- **Setup and the doctor say what is true about a damaged or closed
  settings folder.** `setup.sh --profile assistant` over a damaged
  `ea-config.json` no longer says that the mode is reviewer. The doctor
  no longer stops with an error when `~/.ea/auth` is closed by its mode,
  and it no longer calls the files in a closed `~/.ea/config` or
  `~/.ea/auth` missing: one row names the folder and the fix.

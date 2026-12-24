- **A paused assistant stays paused when the chat is down.** While
  Tacitus is paused, a chat message starts no assistant turn even when
  the line that says "paused" cannot be posted. When your `policy.json` or
  `ea-config.json` is there and cannot be used (damaged, or with the wrong
  permissions), the bot cannot tell whether you paused it: it answers with
  a line that names the file and starts no turn. The doctor's `chat pause`
  rows give the reason and the repair. `policy_switches.py resume` keeps a
  damaged `ea-config.json` under another name and starts a new one, and it
  reports an error while the chat stays blocked.
- **An old-style plugin does not run for an account that cannot prove it
  is yours.** When your own account has no owner-private folder that it
  holds, it cannot read which plugins you adopted. It now runs none of
  the old-style plugins, gives them no chat trigger and no tool grant,
  and the run's log says why. The doctor names the fix.
- **A hold on the EA-Managed calendar signs in as the account in your
  own file.** The account comes from `~/.ea-private/calendars.json`,
  whatever account the request names. A file from before the account was
  kept there gets no hold and no reconciler write until you add it:
  `python3 preprocessor/owner_trust.py seed --calendar --calendar-account
  <the Google account>`. The doctor's row `EA-Managed calendar (owner
  account)` is a FAIL until then.
- **The manual step for the assistant's Python environment uses no
  sudo.** In docs/SETUP.md, "Python packages in three places", step 2
  runs as you: it builds the environment in a folder of yours and copies
  it into the assistant's copy of the code as files. It runs nothing from
  the assistant's home.

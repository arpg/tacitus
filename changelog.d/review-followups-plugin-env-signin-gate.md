- **A scheduled plugin gets only the secrets its accepted manifest
  declares.** The assistant account can write a plugin's `.env.secrets`,
  so the names now come from the manifest you accepted (`capabilities.secrets`
  in the lock). A name the file sets that the manifest does not declare is
  skipped, and the run log names it. Some names are never loaded, whatever
  the manifest says: the ones that change how a shell, the loader, a
  proxy, an interpreter or the Claude CLI behaves, and every `EA_*` name.
  An old-style (v1) plugin that declares no names loads what passes those
  checks, as before, and its log lists them; it may declare them with a
  top-level `"secrets": [...]` in its `plugin.json` and be adopted again.
  A secrets file larger than 1 MiB now stops the run with a clear line
  instead of being cut short (docs/plugins.md, "secrets").
- **Rotate the secrets of a plugin that ran on a schedule before the last
  release.** Until then each value went on the `sudo` command line that
  starts the plugin's commands, and sudo writes those lines to the
  system's log, which administrators can read. Make new values at each
  service the plugin signs in to and save them in its `.env.secrets`.
  `ea-doctor.py` names each such plugin until you have.
- **A sign-in address pasted with HTML entities is left out like any
  other.** The sign-ins decoded entities before they read an address; the
  web chat's copy and every reader now decode them the same way, so an
  address a sign-in would use never stays in the chat.
- **Your web chat message is no longer marked edited after a sign-in.**
  When the bot answered a pasted sign-in address, it rewrote your message
  with its own formatting and marked it edited; and with Slack as the main
  chat, each copy of your message from Slack rewrote it again. Both now
  leave it as stored. If the check that leaves the code out ever fails,
  the chat keeps a short placeholder and your message still goes through,
  once.
- **A used sign-in link keeps no verifier on disk.** After a pasted address
  claims its link, the link's record gives way to a mark that holds only
  the time; if that cannot be written, the record is removed. A Google
  link's mark goes after an hour, not two days.
- **A Graph gate marker that cannot be read counts as installed.** The
  owner's own Outlook sign-in from the chat refuses then, as it does where
  the gate is installed.

- **Your private settings stay read-only to the mail service after they change.**
  On Linux the mail service's sandbox kept your settings, env files and
  stores read-only with one mount per file, and the first time your own
  programs rewrote a file that mount went with the old file. Where your
  system runs AppArmor 4 or later, the root step now also loads a profile
  that refuses those writes by path, so a rewrite changes nothing. The
  boundary audit and the doctor check the running service and say which
  files it could write, if any. Run `sudo bash /opt/ea-system/deploy/apply-host.sh`
  once to apply it; it restarts the chat bot and the mail service.

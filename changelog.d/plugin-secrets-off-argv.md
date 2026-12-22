- **A scheduled plugin's secrets no longer go on a command line.** Each
  line of a plugin's `.env.secrets` was an argument of the `sudo` command
  that starts its collector and its Claude run, which every local account
  can read while the run lasts (on a Mac, any account's `ps` shows it).
  Now a small helper, `scripts/env-file-exec.py`, runs as the assistant
  account in front of each command: it reads the file, refuses the same
  variables as before (the loader's, the interpreter's, `PATH`, `HOME`,
  `EA_*`), and runs the command with the rest in its environment. The
  command line names the file only, and the runner itself never reads the
  file. A plugin sees the same variables as before.

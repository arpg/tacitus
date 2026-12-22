- **A scheduled plugin's secrets no longer go on a command line.** Each
  line of a plugin's `.env.secrets` was an argument of the `sudo` command
  that starts its collector and its Claude run, which every local account
  can read while the run lasts (on a Mac, any account's `ps` shows it).
  Now a small helper, `preprocessor/plugin_env.py`, runs as the assistant
  account in front of each command: it reads the file and runs the command
  with the plugin's secrets in its environment. The command line names the
  file, never a value, and the runner itself never reads the file. Which
  names it loads, and the plugin secrets to rotate, are in the entry on
  declared plugin secrets.

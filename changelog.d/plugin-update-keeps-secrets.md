- **A plugin update keeps the plugin's secrets.** An update of a plugin
  in the agent zone replaced its directory and kept the state folders
  only, so the `.env.secrets` file was deleted with the old files and
  the plugin's next run had no credentials. The update now moves that
  file into the new directory.

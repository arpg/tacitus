- **Setup stops on a settings file it cannot read, and leaves it as it is.** Turning mail mediation on,
  storing a Claude token, adding a passkey for Send and starting the Docker containers no longer replace a
  damaged settings file with an almost empty one. Your pause, your mode and your switches stay in the file,
  and one line names the file and says what to do. The same holds for your cron table, and for the files
  that hold one setting a line. In Docker, mail mediation follows the containers' own setting, and the Graph
  gate sends nothing while its passkey file cannot be used, and Settings and the setup check say so.

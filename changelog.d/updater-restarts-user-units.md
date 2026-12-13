- **An update restarts the tool gateway and the dashboard.** After a
  signed release installs and the bot passes its health check, the updater
  restarts `ea-tool-gateway` and `ea-dashboard` when each is running.
  Before, both kept running the old release's code until someone
  restarted them by hand. A restart that fails is one warning line; it
  never undoes the update.

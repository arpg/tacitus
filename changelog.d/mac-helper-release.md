- **A Mac gets the Tacitus app ready to run, and the hourly update keeps
  it current.** `python3 /opt/ea-system/scripts/native_app.py install`
  fetches the app that the signed release names, checks it and starts it,
  with no developer tools on the Mac. A new app takes the old one's place
  only when it starts; if it does not, the old one is back within two
  minutes. An old app at work finishes its request first. The app stays
  the same file until its own code changes, so macOS has no reason to ask
  for its permissions again after each update.
  No release names an app yet, so the command says that for now.

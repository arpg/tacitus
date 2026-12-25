- **A damaged settings file no longer turns the admissions filter off for good.**
  While `ea-config.json` cannot be read, Tacitus copies no switch from it into
  your own copy of the switches. The next scheduled run that can read the file
  copies what the file says. Pause works as before. Until that run, a switch
  that your copy does not name counts as off, and `policy_switches.py show`
  says so.
- **The root step no longer fails on the Graph gate when it runs from `/opt/ea-system`.**
  The gate's code comes from a git commit, and that folder holds none. The root
  step now lists the gate under the steps to do by hand, with the command to
  run from your git checkout.

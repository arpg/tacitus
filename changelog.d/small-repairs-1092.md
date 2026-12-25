- **A damaged settings file is no longer copied into your own switches as if it held the defaults.**
  While `ea-config.json` cannot be read, Tacitus copies no switch from it into
  your own copy of the switches. When you repair the file, the next scheduled
  run copies what it says, so an admissions filter that was on is on again.
  Pause works as before. Until that run, a switch that your copy does not name
  counts as off, and `policy_switches.py show` says so and names the damaged
  file. `resume` is different: it starts a new file with the default settings,
  and the next scheduled run may copy those. Then turn the filter on again with
  `policy_switches.py set admissions_filter on`.
- **The root step no longer fails on the Graph gate when it runs from `/opt/ea-system`.**
  The gate's code comes from a git commit, and that folder holds none. The root
  step now lists the gate under the steps to do by hand, with the command to
  run from your git checkout.

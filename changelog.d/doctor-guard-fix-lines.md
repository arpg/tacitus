- **The fix for the assistant's missing packages is a command that works on your layout.**
  The doctor row `ea-bot: packages` and the status light name pip as the
  account that holds the assistant's Python environment: with no `sudo`
  when that is your account, `sudo -u ea-bot` when the assistant holds
  it. The list is the copy of `requirements.txt` beside that environment,
  which the account can read. When that copy is not the release's list,
  the row says so.
- **The mediator guard no longer names a fix that changes nothing where AppArmor declines its profile.**
  On a host whose AppArmor runs but does not hold the mediator's profile,
  the root step keeps its reason in `/etc/ea/mediator-apparmor.declined`.
  The doctor and the boundary audit show that reason and say to run the
  step again after an AppArmor or kernel update. After a kernel change
  the step is the fix again.

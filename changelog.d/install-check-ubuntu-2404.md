- **On a new Ubuntu 24.04 machine the root step now stops ssh logins as
  the assistant's user.** There a socket starts the ssh server, so its
  runtime directory is missing until the first login, and the ssh
  server's own check refused the new rule. The step ended with
  `failed: ssh-deny-resident` and the rule was not in place. The step
  makes the directory first. Run the root step again on a machine where
  it failed.

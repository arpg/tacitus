# macOS parity

Each feature and protection of a Linux install, with its form on a Mac and
how far that form is shown to work. The install path itself is in
[install-macos.md](../install-macos.md) and its first run in
[vm-install-check-macos-26.md](vm-install-check-macos-26.md).

States:

- **proven**: works, and shown on the test Mac (macOS 26, arm64, a clean
  install by `scripts/dev/vm_install_check.py` with made-up answers, no
  mail, calendar or Claude account, no clicks in its window);
- **test**: works by the tests that run on the macOS wall, not run on the
  test Mac for want of an account or a click;
- **degraded**: works with less than Linux gives, or with a step more;
- **missing**: does not work on a Mac, or has no Mac form.

The last column names the issue that holds the open work, or the pull
request that closed the gap.

## The assistant account and its boundary

| Feature | Linux | macOS | State | Issue |
|---|---|---|---|---|
| The assistant account | `useradd` system user `ea-bot`, home 0750 | `dscl` hidden user (UID 499), shell `/usr/bin/false`, no password, home 0750 | proven | #773 |
| The owner's home closed to it | `chmod o-x` | the same | proven (audit) | |
| The services' code out of its reach | `/opt/ea-system` under root-owned `/opt` | the same | proven (audit) | |
| The services run as the owner from owner-private settings | systemd units and drop-ins (`harden-permissions.sh`) | root-owned LaunchDaemons and launcher (`deploy/macos/install-services.sh`) | proven | |
| Mail tokens only in the owner's mediator | `enable-mail-mediation.sh` | the same script, launchd branch | proven (audit; a decoy path refused); no real token, no account | |
| No crontab or `at` job of its own | `/etc/cron.deny`, `/etc/at.deny` (the hardening) | `/usr/lib/cron/cron.deny`, `at.deny` (`deploy/deny-resident-cron.sh`); before it, ea-bot installed a crontab | proven | PR #868 |
| No persistent job of its own | systemd user units, linger off | launchd refuses a bootstrap, load or submit from ea-bot, which has no login session; the audit lists its `~/Library/LaunchAgents` | proven | PR #868 |
| No ssh login as it | `DenyUsers` drop-in (`ssh-deny-resident.sh`) | the same drop-in (macOS includes `sshd_config.d/*`); PAM also refuses its `/usr/bin/false` shell | proven: with a real shell and the Remote Login group, ea-bot logged in and forwarded a port; with the drop-in, refused | PR #868 |
| Other users' processes hidden from it | `/proc` with `hidepid=invisible` | none: every account sees every process's arguments (not its environment), so no secret goes on a command line | missing (no Mac setting) | PR #903 |
| No secret on a command line | the Claude token, the gateway token and the Graph secret go as files; a plugin's secrets reach its commands through `preprocessor/plugin_env.py`, run as the resident | the same; the cron lanes' Graph secret moved to a file | test (`tests/test_no_token_on_argv.py` reads the process list during a plugin run) | PR #903 |
| The token folder pinned | bind mounts (`pin-auth-dir.sh`) | none: ea-bot can rename `auth/` or `~/.ea` aside, which stops mail and plants nothing; the audit says so | missing | #852 |
| No reach to local services and networks | nftables per uid (`enable-resident-netpolicy.sh`) | pf rules per uid in the anchor `com.apple/250.ea-resident` (the same script runs `deploy/macos/resident-netpolicy.sh`); a root job every minute refills this Mac's addresses and networks from the live interfaces and checks the policy is in effect; link-local through lo0 refused to every user; ICMP, multicast and a neighbour's IPv6 link-local are outside pf's `user` match | degraded: on the test Mac ea-bot was refused at the web chat's port, the LAN gateway, this Mac's tailnet and link-local addresses and an IPv4-mapped loopback, and reached the tailnet resolver, names and the internet, while the owner reached all of them; a network joined later (an alias on en0) was refused within the job's next run; the same after a reboot; `pfctl -d` was undone at once; a lo0 skip, a main ruleset without the anchor point and an earlier pass quick each made the job report "not in effect" and the doctor warn; multicast from ea-bot reached a listener | PR #910, #909 |
| The mediator's writes confined | systemd sandbox (`mediator-sandbox.sh`): its write roots, the owner-private files other services trust read-only, credential stores hidden | a sandbox-exec profile with the same roots, read-only files and hidden stores (`deploy/macos/mediator-sandbox.sh`), applied by the launcher, which exports only the keys a service takes; launchd jobs, preference writes, Apple Events and the keychain's services denied; a connect to a unix socket outside the system's and its own places and a look at another process's program path, working directory and open files denied; sudo is let out (a sandbox starts no setuid program), and the PDF reader's child is reached through a root-owned wrapper (a sandbox cannot nest); allow-default, so what it does not name stays open, the network included | proven: the mediator ran sandboxed and answered a request; writes outside its roots, to bot.env, the chat settings and the plugin lock, and reads of the keychains, `~/.ssh` and a cloud login were refused; launchctl, osascript, defaults and security did not start; `sudo -u ea-bot` copies, an https call and a PDF read worked inside the profile; a loader variable planted in bot.env was not exported; a mediator that crashed or did not answer in its sandbox went back out of it and the step failed; no mail account, so no real draft | PR #911, #920, #921 |
| A sender's PDF read in a confined child | Landlock and seccomp; 1 GB address space | sandbox-exec, its reads narrowed to Linux's (Homebrew's `var/` and `etc/` out); macOS refuses the memory limit, so the owner watches the child's process group every 100 ms and ends it past 1 GB; the CPU limit holds | proven: a child that wrote 3 GB was ended at 1.2 GB within a second (without the watch it wrote all 3 GB); a CPU-bound child ended at its limit | PR #905 |
| The ledger's open check | `/proc/self/fd` | `/dev/fd` and `F_GETPATH`; it was skipped | test | PR #868 |
| A second name of a file kept out of `auth/` | `fs.protected_hardlinks` and the link count | the link count (`deploy/tree-custody.sh`) | test | |
| The Graph gate (optional) | its own user and unit (`enable-graph-gate.sh`); the system's Python | the same script with its Mac parts (`deploy/macos/graph-gate.sh`): a hidden `dscl` user, a LaunchDaemon that starts it in a sandbox-exec profile, Apple's Python with a pinned package list, the caller read with `LOCAL_PEERCRED`; Apple silicon only; no form of the unit's address-family limit | proven with a made-up token and a stand-in for the sign-in: the owner was answered, ea-bot and `nobody` refused; a gate that did not start left the owner's file; the options, a restart after a kill, `--rollback`; no Microsoft account, so no real refresh, mail call or passkey | #851 |
| The boundary audit | every check | the same checks; the auth pin and the process view say "not available on macOS"; the network policy's probes read pf's refusals | proven | |

## Install, services and the web chat

| Feature | Linux | macOS | State | Issue |
|---|---|---|---|---|
| The one root step | `deploy/apply-host.sh` | its macOS order (`apply-host-macos.sh`) plus three of the audit's scripts | proven | #781, #794, PR #868 |
| The doctor | systemd checks | launchd checks | proven | |
| Updates | systemd timer | LaunchDaemon, hourly | test: loaded on the test Mac, no release installed there yet | |
| The chat's Python | the assistant's venv, else `/usr/bin/python3` | the folder of the Python setup filled, first on the services' PATH (`preprocessor/resident_python.py`); scheduled runs, plugins, the web form step and the ea-bot shell read it back from the service file | test | #1074, #1104, #1119 |
| The web chat on the tailnet | `tailscale serve` | the same | proven (loopback HTTP 200, the serve line) | |
| The web chat trusts the Tailscale sign-in | `/proc/net/tcp` names the client; then the source, version, TUN and local API checks | the kernel's socket list (`net.inet.tcp.pcblist_n`) gives the client socket's record: root must have made it and Tailscale's daemon itself (the standalone app, its signature checked, or `tailscaled` in folders root alone may change) must have used it last, read at each request; then the Linux TCP checks, but only a release on the shared safe list counts and no proof lifts that; no grace. On today's releases each browser pairs once with a one-time code (`scripts/webchat-pair.py`, or Settings, then Pair a browser) | degraded: the peer check proven (the tailnet front's socket was root's, last used by the extension; a forged login on the loopback port from a second account and from the bot's own account refused; a root-made socket another account's process used last refused; a client that reset its connection while a root socket took its address pair refused); on release 1.106, not on the list, the login refused with the pairing step named | PR #938 |
| The assistant's direct access to Tailscale's local API denied | an ACL on the daemon socket's directory before the daemon starts (`enable-resident-netpolicy.sh`), a path unit, the audit | the same root step, as defence in depth: its job denies ea-bot the standalone app's folder with entries new files inherit, and the open-source daemon's socket after the daemon makes it (a window until the next run), looks as a best effort for an earlier connection of ea-bot's, probes as ea-bot and records it; pf refuses ea-bot the app's loopback API port; the audit's line, the doctor's sign-in row; the web chat's sign-in does not rest on it | proven: with a throwaway account as ea-bot, the folder and the token refused (EACCES), the socket connect refused (EACCES), the loopback API port refused by pf, before any request; a file made in the folder after the deny was born denied; `--rollback` removed the entries | PR #938 |
| The bot reaps runs a restart orphaned | `ps -axo pid=,ppid=,command=` (`preprocessor/orphan_reap.py`) | the same listing (BSD `pgrep -a` prints ids only and there is no `/proc`) | test | PR #922 |
| The web chat backup | the script | the same, launchd restore lines | proven (backup written) | |

## Scheduled work

| Feature | Linux | macOS | State | Issue |
|---|---|---|---|---|
| The cron lines' Python | `/usr/bin/python3`, the install's | cron's own PATH finds Apple's 3.9, so setup.sh's block starts with a PATH line naming the python3 `install.sh` recorded; the root step writes it where missing, the doctor checks it | proven: the deferred-send line failed every five minutes, then ran after the root step's plan named the block and setup.sh wrote it | #865, PR #869 |
| Scheduled plugins | coreutils `timeout` bounds the run | no `timeout`: `scripts/run-bounded.py` stands in, 124 when the time runs out | test: the stand-in bounded `sudo -u ea-bot sleep 30` to its limit on the test Mac; a plugin's model run needs a Claude login | #866, PR #869 |
| Log rotation and the state tidy | the persistence digest's tick | the same Python | proven (by hand; its cron line with #865 fixed) | |
| Briefings and lanes | `run-agent.sh` from cron | the same; by hand they stop at the Outlook sign-in (no account) | test | |
| The sentinel | asks systemd; a line in setup.sh's block runs it | asks launchd for the bot and the mediator (`preprocessor/sentinel_host.py`); the same line | test (made-up launchd answers) | #1236 |

## Accounts and features

| Feature | Linux | macOS | State | Issue |
|---|---|---|---|---|
| Outlook, Gmail, Google Calendar, Drive | Graph and Google clients | the same clients | test (no account on the test Mac) | |
| Mail and calendar from the Mac's own accounts | none | EventKit and Mail.app | test (needs a click in the Mac's window) | #520 |
| The transcript folder | read as the owner | the same; a refused folder names Full Disk Access | test | |
| The browser tools (Playwright) | as the resident | the same | test (no Chromium on the test Mac) | |
| Codex does the work | `deploy/enable-codex.sh`; Codex's own sandbox (namespaces, seccomp) | the same step, in a Mac's form; Codex's own sandbox (Seatbelt), shown to hold before the sign-in and by the doctor (`preprocessor/codex_confined.py`) | test: with a throwaway account as ea-bot the step ran up to the sign-in's code, and a live turn ran against a stand-in for the model; its commands wrote only in the turn's folders and reached no address, name or program on the Mac; the check failed with the network opened, with a wide write folder in the settings and inside another sandbox; no Codex account, so no finished sign-in and no real turn | #1058 |
| The tool gateway (optional; for an install with its own model) | a systemd user unit (`deploy/enable-tool-gateway.sh`) | the same script with its Mac part (`deploy/macos/tool-gateway.sh`): one root-owned LaunchDaemon that runs the deployed copy as the owner; the updater and the deploy restart it with no root step | proven with a stand-in for the model: it asks for its token and listens on 127.0.0.1 alone; a request from ea-bot got its answer; ea-bot could not read the token file, end the process, change the program or the service file, or unload the job; a killed process came back; a second run changed nothing; `--rollback` removed it | #851 |
| The deck builder, the project dashboard | systemd user units, bind mounts, `/proc` | none; each enable script stops with one line and changes nothing. Home in the web app does the dashboard's daily work | missing: they run on Linux only | |
| The web chat relay | a public Linux host | not a Mac's | not applicable | |

## Counts

Of the 40 rows: 20 proven, 14 test, 2 degraded, 3 missing, 1 not
applicable.

## How the test Mac showed it

Each probe ran over ssh as the test account, with `sudo -u ea-bot` for the
assistant's side, against an install from `vm_install_check.py`; every
change for a probe was put back after it. The pull request that closed a
row names its probe. What stays unproven needs what the test Mac has not:
a mail or calendar account (the real tokens under mediation or in the
Graph gate, a briefing past the Outlook sign-in), a Codex account (the sign-in and a real turn), a
click in its window (the EventKit and
Mail.app prompts, #520) and Chromium (the browser tools). A reboot is
shown for the network policy, which came back at boot.

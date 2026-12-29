# Owner steps

Tacitus keeps its own code current: an hourly job installs each signed
release, restarts the chat bot and the mail mediator, and switches back
when the new release does not come up healthy
([updates.md](updates.md)). A few protections sit where that job may
not reach, on purpose: system settings that only root can change, the
Tailscale daemon, the Graph gate's own tree, and secrets that only you
can make. Each of those needs a step from you.

This page lists those steps. Each one says when it is needed, the
command, what it restarts, how to see that it worked and how to undo
it. The same steps apply to a new install and to one that updates. The
design behind each protection is in
[security-model.md](security-model.md).

## How you learn that a step is due

You do not need to remember this page. Three checks name a due step,
with its command:

- **The doctor.** Run `python3 /opt/ea-system/scripts/ea-doctor.py` as
  yourself. A row that needs you is a `[ WARN ]` or a `[ FAIL ]` with a
  fix line.
- **The boundary audit.** It runs every day as you, and each owner step
  that changes what it checks ends by running it once as you, so the
  status light shows the new result within a minute. Run it by hand with
  `python3 /opt/ea-system/scripts/boundary-audit.py`.
- **The status light** in the web chat. A security notice stays until
  you read it.

On an install that runs from your own checkout (not from `/opt`), use
the same commands with the checkout's path. Step 4 has two forms, one
for an install that updates itself and one for an install that you
deploy from your git checkout.

## The steps at a glance

| Step | When it is needed | Command |
|---|---|---|
| [1. The root step](#1-the-root-step) | after setup; when the doctor or the audit names a root script | `sudo bash /opt/ea-system/deploy/apply-host.sh` |
| [2. The assistant's network limit](#2-the-assistants-network-limit) | when the audit's network or `tailscaled:` line warns; after your networks or resolver change (Linux) | `sudo bash /opt/ea-system/deploy/enable-resident-netpolicy.sh` |
| [3. The web chat on its private socket](#3-the-web-chat-on-its-private-socket) | Linux web chat, when the doctor's `web chat: Tailscale sign-in` row warns | the `tailscale serve ... unix:...` line the row prints |
| [4. The Graph gate's code](#4-the-graph-gates-code) | an install with the Graph gate, when the audit says its list differs | `sudo bash /opt/ea-system/deploy/enable-graph-gate.sh --update`; an install you deploy yourself: `sudo bash <your git checkout>/deploy/enable-graph-gate.sh --update` |
| [5. A plugin's secrets](#5-a-plugins-secrets) | when the doctor shows `plugin <name>: rotate its secrets` | new values in the plugin's `.env.secrets` |
| [6. A plugin you never adopted](#6-a-plugin-you-never-adopted) | when the doctor shows `plugin <name>: not adopted` or `plugin <name>: ledger access refused` | `python3 /opt/ea-system/scripts/ea-plugin.py adopt <name> --accept-capabilities` |

Steps 1, 2 and 4 are root commands. Step 1 runs step 2 itself when its
audit finds it due, so on most days step 1 is the only command you
type. It runs step 4 too on an install that updates itself. On an
install you deploy yourself, run from `/opt/ea-system`, it does not start
step 4: it prints that step's command for you to run from your git
checkout.

## 1. The root step

```bash
sudo bash /opt/ea-system/deploy/apply-host.sh --plan   # what it would run; changes nothing
sudo bash /opt/ea-system/deploy/apply-host.sh
```

**When.** Once after setup (setup tells you), and again whenever the
doctor or the boundary audit names a script under `deploy/` as the fix.
A new install runs it from the checkout instead:
`sudo bash deploy/apply-host.sh`.

**What it does.** It first takes the install's own root steps that are
missing: the assistant's account, the install overlay, its Claude
login, the hardened services, your confirmed settings, the web chat on
your tailnet (step 3: on Linux its private socket; a route to the chat
that is there already stays as it is) and your cron lines. The values it
gives to `tailscale serve` come from your private `chat.json`, which the
hardening writes from the screen you confirmed, never from the
assistant's copy of the config. Then it runs the boundary
audit as you, runs each root script that fixes a finding, in a fixed
order, and runs the audit again. A script whose check passes does not
run. On Linux the scripts are, in order:

| Script | What it keeps in effect |
|---|---|
| `harden-permissions.sh` | your services run from `/opt/ea-system`, which the assistant cannot change, with your private settings; the mail mediator's guard on your files (an AppArmor profile where AppArmor 4 or later runs) |
| `deny-resident-cron.sh` | the assistant cannot schedule a job of its own |
| `enable-mail-mediation.sh` | your mail tokens stay yours; the assistant reads and drafts only through your mediator |
| `pin-auth-dir.sh` | the assistant cannot rename your token folder aside |
| `enable-resident-netpolicy.sh` | step 2 |
| `ssh-deny-resident.sh` | nobody logs in over ssh as the assistant |
| `stage-proc-hidepid.sh` | the assistant cannot see other users' processes (after a reboot) |
| `enable-graph-gate.sh` | step 4, on an install that has the gate; on an install you deploy yourself, from `/opt/ea-system`, step 1 prints the command for you to run from your git checkout |

On a Mac the same command runs the Mac order: the services as
LaunchDaemons, mail mediation with the mediator's sandbox, the network
limit as pf rules, the ssh deny, the cron and `at` deny and, on an
install that has it, the Graph gate. The audit
lists the protections that have no Mac form as not available
([dev/macos-parity.md](dev/macos-parity.md)).

**What it restarts.** Only what a script it runs changes. The
hardening and mail mediation restart the chat bot and the mail
mediator. The network limit restarts the Tailscale daemon once (step
2). The gate repair restarts the gate (step 4). The process view takes
effect at the next reboot.

**How to verify.** The command ends with "Every check passes." or with
the findings it could not fix, each with its fix. Afterwards the
doctor's rows and `python3 /opt/ea-system/scripts/boundary-audit.py`
show the same. The mediator's guard has its own audit line, `mediator
guard: owner files stay read-only to the mediator`.

**Run it from the right folder.** On an install with an update
channel, or one the deploy hook keeps, `/opt/ea-system` is the copy to
run it from, as above. On an install with updates off whose
`/opt/ea-system` is a plain folder with no git data, the hardening run
from there has no newer code to copy: it says so, names the commit of
the code that is there, leaves it as it is and does the rest. It first
checks that the folder is yours alone. When a file in it belongs to
another account, or group or others can write one, it names the file
and stops, since the services would run that code. To put new code
there, run the command from your checkout:
`sudo bash <your checkout>/deploy/apply-host.sh`.

**How to undo.** The hardening writes two unit drop-ins,
`/etc/systemd/system/ea-chat-bot.service.d/harden.conf` and
`/etc/systemd/system/ea-mail-mediator.service.d/harden.conf`. When a
run changes one, the one it replaces stays beside it as
`harden.conf.before-<date>-<time>` (systemd does not read that name),
and the run ends with the commands that put it back, of the form
`sudo cp -p <the copy> <the drop-in> && sudo systemctl daemon-reload &&
sudo systemctl restart <the unit>`. A run that stops part-way prints
them too. The newest three copies of each drop-in stay. A copy named
`...-unfinished` is the drop-in from before a run that stopped between
its copy and its write. The copy of the mediator's drop-in does not put
its AppArmor profile back; that is the separate step below. Each other
script has its own undo:
`enable-mail-mediation.sh --rollback`, `pin-auth-dir.sh --rollback`,
`enable-resident-netpolicy.sh --rollback`, `ssh-deny-resident.sh
--rollback`, `stage-proc-hidepid.sh --rollback` and
`enable-graph-gate.sh --rollback`, each run with `sudo bash` from the
same folder. The mediator's AppArmor profile is
`/etc/apparmor.d/ea-mail-mediator`: unload it with `sudo apparmor_parser
-R /etc/apparmor.d/ea-mail-mediator`, then remove the file. On a host
where the step declined the profile, its reason is in
`/etc/ea/mediator-apparmor.declined`; the audit shows it, and `sudo rm`
of that file makes the audit name the step as the fix again. Each undo
takes a protection away; the next audit names it again.

## 2. The assistant's network limit

```bash
sudo bash /opt/ea-system/deploy/enable-resident-netpolicy.sh            # load or refresh
sudo bash /opt/ea-system/deploy/enable-resident-netpolicy.sh --status   # what is in effect
```

**When.** Step 1 runs it on a new install and whenever the audit finds
it missing. Run it yourself when the doctor's `network policy` row or
the audit's `tailscaled: the resident cannot use tailscaled's local
API` line warns. On Linux the rules name this computer's resolver and
local networks as they are when the script runs, so run it again after
one of those changes; `--status` and the audit report the drift. On a
Mac a job refreshes the rules every minute from the live interfaces.

**What it does.** The assistant's account cannot connect to this
computer's own services, to your local networks or to your tailnet. It
still reaches the resolver, its own deck servers, the tool gateway and
the internet. The same step also keeps the assistant's account away
from the Tailscale daemon's local controls. On Linux it does so from
before the daemon starts each time, and the web chat's Tailscale
sign-in counts on that over loopback TCP (step 3). On a Mac the job that
keeps the rules loaded denies the assistant's direct access to those
controls every minute and checks that it holds; that is defence in
depth, and the sign-in does not count on it.

**What it restarts.** On Linux, the Tailscale daemon, once, when it
started before the deny was in place. Your tailnet drops for a few
seconds. Run over the tailnet, the restart goes on after the command
returns. Nothing else restarts.

**How to verify.** `--status` shows the unit, the table, the counters,
the drift and probes made as the assistant. The audit's `tailscaled:`
line checks that a connection made as the assistant fails. The doctor's
`network policy` row and the status light show within a minute on a Mac
when the policy is not in effect.

**How to undo.** `sudo bash /opt/ea-system/deploy/enable-resident-netpolicy.sh
--rollback` removes the rules, their unit (on a Mac, their job) and the
deny on the daemon's controls.

## 3. The web chat on its private socket

```bash
sudo tailscale serve --bg --https=8444 --set-path /chat unix:$HOME/.ea-private/webchat-serve.sock
```

The doctor's `web chat: Tailscale sign-in` row prints this line with
your install's own port, path and socket. Use the row's line.

**When.** On a Linux install with the web chat, when that row warns
that the sign-in runs over loopback TCP. A new install gets it from the
one root step: `deploy/apply-host.sh` points `tailscale serve` at the
socket after it starts the services, which make the socket. On an
install that already has a route to the chat, the root step leaves it
as it is: it never moves a route from the socket back to TCP, and it
never moves one from TCP to the socket for you. It reads the route from
`tailscale serve status --json`, as the handler on exactly the chat's
HTTPS port and path:

| The handler's target | The root step |
|---|---|
| the chat's own socket | done |
| another socket that is yours, in a folder only you or root can write | done, with a line on every run that names it and prints the line above |
| the chat's loopback TCP port and path | done, with that line on every run (on a Mac, TCP is the only form) |
| a socket in the assistant's home or tree, one that is not yours or is not there, a target that is not the chat, or any target with Funnel on | fails: it names the target and prints the line above, and changes nothing |
| no handler | publishes the route |

When the status cannot be read, the step fails and publishes nothing.
When a Tailscale too old to take a socket target refuses one, and only
then, the step publishes over loopback TCP and its result says "done
over loopback TCP, the weaker way". Any other error from `tailscale
serve` stops the step with nothing published.
`sudo bash /opt/ea-system/deploy/apply-host.sh --plan` says which route
it found. macOS has no socket (the standalone app's extension cannot
reach one): there the login counts only on a Tailscale release the chat
lists as safe, and until then every browser pairs once with a one-time
code (`python3 scripts/webchat-pair.py`).

**What it does.** The bot listens on `webchat-serve.sock` in your
private directory, which no other account can open, as well as on its
loopback TCP port. When `tailscale serve` connects on the socket, the
kernel names the process that connected, and the bot takes your
Tailscale login only when it is the Tailscale daemon. Over loopback TCP
the bot can prove less: that a socket of the daemon connected, not that
`tailscale serve` wrote the request. So over TCP the login counts only
on a Tailscale release the bot lists as safe for it (1.98) or once step
2 keeps the assistant away from the daemon's local controls. On every
other release, each browser pairs once with the token until you switch.

Your Tailscale version matters:

| Tailscale | The Tailscale sign-in |
|---|---|
| older than 1.98, or in userspace networking mode | never: every browser pairs with the token. Upgrade Tailscale. |
| 1.98 or newer, on the private socket | yes |
| 1.98, over loopback TCP | yes |
| newer than 1.98, over loopback TCP | only after step 2; switch to the socket |

An install whose chat store is older than these checks keeps the
login over TCP for seven days from the bot's first start on them, so a
phone away from the computer is not shut out at once. Meanwhile the
status light is red and a notice names the end date and these steps. A
new install starts without that grace.

**What it restarts.** Nothing. The command replaces the route in
`tailscale serve`. The TCP port keeps serving the browsers you paired
and the relay.

**How to verify.** The doctor's `web chat: Tailscale sign-in` row
passes, and `tailscale serve status` shows the `unix:` target.

**How to undo.** Point the route back at TCP, with your port and path:
`sudo tailscale serve --bg --https=8444 --set-path /chat
http://127.0.0.1:8470/chat`. The doctor then warns again. The TCP form
is the right one only where the socket is not there: on a Mac, on a
Tailscale too old to take a `unix:` target, or when the chat block sets
`web.unix_socket` to `""`.

`sudo` is not needed when `tailscale set --operator=<you>` has made you
this computer's Tailscale operator.

## 4. The Graph gate's code

```bash
sudo bash /opt/ea-system/deploy/enable-graph-gate.sh --update         # an install that updates itself
sudo bash <your git checkout>/deploy/enable-graph-gate.sh --update    # an install you deploy yourself
bash /opt/ea-system/deploy/enable-graph-gate.sh --status          # no sudo needed
```

**When.** Only on an install where root installed the Graph gate
(the gate holds the Microsoft sign-in, so no process of yours does).
The gate runs from its own tree in `/opt/ea-gate`, which updates do
not touch. When a release changes the gate or its list, the audit's
`graph gate: its list is the committed one` line warns until you run
this.

**Which of the two.** `ls -ld /opt/ea-system` shows it. A link (`->`)
is an install that updates itself: the script installs the gate of the
release that is live, the version the audit compares with. Your git
checkout can stay where it is. Without a link you deploy the install
yourself: run the script from your git checkout, the folder you cloned
Tacitus into, the one with a `.git` folder in it. The script installs the
commit that folder is at. There `/opt/ea-system` is a copy of the code
with no git data, so step 1 run from there prints this command for you
and does not start the script; step 1 run from your git checkout does the
same as this step.

**What it does.** It installs the release's gate and list into the
gate's tree and restarts the gate. The gate's settings in
`/etc/ea-gate/gate.env`, its mode and its sign-in from the chat among
them, stay as they are.

**What it restarts.** The gate's service, `ea-graph-gate` (on a Mac
`org.ea-system.ea-graph-gate`). A repair by
step 1 also restarts the gate's clients.

**How to verify.** `--status` shows the gate's state, and the audit's
gate lines pass. When the update finds the gate's Microsoft sign-in
gone, it says so and names `--sign-in`.

**How to undo.** Before the update, write down the commit of the gate you
have: `cat /opt/ea-gate/COMMIT` (`--status` shows it too). To step back,
make a separate worktree at that commit, from your git checkout, and run
its copy of the script (`<dir>` is a full path, such as `/home/you/gate-before`):

```
git -C <your git checkout> worktree add <dir> <commit>
sudo bash <dir>/deploy/enable-graph-gate.sh --update --from-checkout
```

`--from-checkout` installs the worktree's commit, not the live version's.

Never check out an older commit in the tree that deploys: that would put
the whole assistant at it. The older gate lacks the fixes made since, and
the audit's list line warns while you stay on it. To bring the gate
forward again, run this step's command again. `sudo bash /opt/ea-system/deploy/enable-graph-gate.sh
--rollback` is another thing: it gives the Microsoft sign-in back to you
and turns the gate off.

The gate's sign-in from the chat is off unless root turns it on:
`sudo bash /opt/ea-system/deploy/enable-graph-gate.sh --chat-sign-in on`
(on a gate older than that feature, run `--update` first). Read
[security-model.md](security-model.md), Layer 6, before you turn it
on: it makes a pasted sign-in address the routine way back in.

## 5. A plugin's secrets

**When.** The doctor shows `plugin <name>: rotate its secrets`. The
row names a scheduled plugin whose runs on an older release put its
secret values on the `sudo` command line. sudo writes its command lines
to the system's log (the auth log or the journal), which members of an
administrator group can read, so those values may still be there. The
row does not show where nobody but you can sign in and read that log.

**The step.** At each service the plugin signs in to, make new values
and revoke the old ones. Save the new values in the plugin's
`.env.secrets`; the doctor's row names its path.

**What it restarts.** Nothing. The plugin's next run reads the file.

**How to verify.** The doctor's row goes once the file is newer than
the plugin's last run of that kind.

**How to undo.** Not applicable: revoked values stay revoked.

## 6. A plugin you never adopted

```bash
python3 /opt/ea-system/scripts/ea-plugin.py adopt <name>                          # shows its capabilities, records nothing
python3 /opt/ea-system/scripts/ea-plugin.py adopt <name> --accept-capabilities    # after you read them
```

The doctor's row prints the first line with the plugin's folder. Read
what it shows before you run the second: the plugin's files are in the
assistant's space, and the refusal notice exists whether or not you put
the plugin there.

**When.** The doctor shows `plugin <name>: not adopted`. That is an
old-style (v1) plugin with no entry in your plugin lock: nothing checks
its files, so it is switched off. It gets no chat trigger, no tool
grant and no scheduled run until you adopt it. The same refusal, with
the first command, is in the plugin's run log, on the status light of
the web chat, and once on the health channel. Adopt it
again after you add a `"secrets": [...]` list to its `plugin.json`, so
that its runs load only the secret names you accepted
([plugins.md](plugins.md), "secrets").

The doctor shows `plugin <name>: ledger access refused` when a run of
the plugin asked the ledger for more than the manifest you accepted
grants. The call was refused, so the run stopped or missed rows. If you
want the plugin to have that access, add it to the plugin's
`plugin.json` (`"context": {"ledger_read": "own", "ledger_write":
"own"}`; `"ledger_read": "all"` lets it read your rows too) and adopt
it again. For a plugin installed from git, update it with `ea-plugin.py
update <name>` once its release declares the access. The row goes after
the plugin's next run that makes no refused call.

**What it does.** It records the plugin in your lock with the hash of
each file and the manifest you read. From then on your lock decides
what the plugin may do, and a changed file fails `ea-plugin.py verify`.

**What it restarts.** Nothing.

**How to verify.** The doctor's row reads `plugins: none left
unadopted`, and `python3 /opt/ea-system/scripts/ea-plugin.py verify
<name>` exits 0. A run's log lists no undeclared secret names.

**How to undo.** `python3 /opt/ea-system/scripts/ea-plugin.py disable
<name>` turns it off. `ea-plugin.py uninstall <name> --yes` removes its
lock entry; an adopted v1 plugin keeps its folder.

## Other rows that name a step

| Row | Where it is described |
|---|---|
| `updates`, and the briefing's `Owner step: run ...` line (a package a release needs and its pinned list does not cover) | [updates.md](updates.md), "New packages" |
| `ea-bot: packages` (the assistant's own Python environment lacks a package) | the row's fix line: pip as the assistant's account when that account holds the environment; the updater's run where the updater has a try to make; else no command, with the install step named ([updates.md](updates.md), "New packages"). The doctor and the status light name no command that has you or root run a file in the assistant's home |
| `PDF reader` (PDFs read with less protection, or not read) | [security-model.md](security-model.md), "Mail attachments" |
| `graph gate:` lines other than its list | [security-model.md](security-model.md), Layer 6 |

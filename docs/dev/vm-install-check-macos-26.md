<!-- The first report of scripts/dev/vm_install_check.py against the test Mac (#614), as it wrote it, with one change: the wall row's last lines were the passing files that ran last, so they are replaced by the failing file's own log lines (the harness now keeps those itself). The report holds no address or host name. -->

# Install check: macos-26, assistant mode

- Machine: macOS 26.6.2 25G83, arm64, Apple M4 (Virtual)
- Memory 8 GB, free disk at the start 13.8 GB
- System Python: Python 3.9.6; git version 2.50.1 (Apple Git-155); bash 3.2.57(1)-release
- Code: mac-first-run-fixes 8969f85 The install check runs the wall as CI does and names the files ...
- Started 2026-12-19T22:11:07Z

**FAIL: 13 passed, 3 stop at a person, 1 failed, 0 skipped (failed: wall)**

| Step | Result | Time | What it checks | Note |
|---|---|---|---|---|
| `facts` | pass | 0 s | Machine facts: OS, version, CPU, memory, free disk, Python, git | target macos-26, 13.8 GB free |
| `safety` | pass | 0 s | The target is not this machine and holds no Tacitus install or data | nothing of Tacitus found |
| `prereqs` | pass | 1 s | Prerequisites install.sh asks for, installed the way it says | git: present; curl: present; brew: present; python 3.10-3.14: present; sudo without a password: present; expect (the harness's root-step driver): present |
| `fetch` | pass | 4 s | The code: a clone of the ref, or the local work as a git bundle | ref mac-first-run-fixes |
| `install-check` | pass | 0 s | ./install.sh --check | exit 0 |
| `install` | pass | 6 s | ./install.sh --no-launch (Claude Code, the Python packages) | exit 0; setup itself starts with `claude "/setup"`, which needs a Claude sign-in |
| `setup-mode` | pass | 2 s | setup.sh --profile <mode> --acknowledged (the /setup skill, section 1) | exit 0 |
| `setup-questions` | pass | 1 s | The setup questions from the made-up answers file (user_init.py, by phase) | 13 phases from the made-up answers |
| `doctor-setup` | pass | 0 s | The doctor after setup: only the misses the root step and the accounts fill | 46 ok, 18 warn, 5 FAIL; FAIL: ea-bot user, EA-Managed calendar, auth: msal_token_cache.json, owner trust: chat settings, service: org.ea-system.ea-chat-bot |
| `root-plan` | pass | 1 s | sudo bash deploy/apply-host.sh --plan | exit 0; to do: the service account, the install overlay, ea-bot's Claude login, the web chat on your tailnet, the hardened services, mail mediation, the cron lines |
| `root` | person | 24 s | sudo bash deploy/apply-host.sh (the one root step, values typed back) | stops only at bot-login |
| `root-again` | person | 7 s | The root step again: it runs only what is missing and changes nothing else | stops only at bot-login; nothing else ran or changed |
| `doctor` | pass | 1 s | The doctor: only the misses no account can fill | 66 ok, 17 warn, 3 FAIL; FAIL: ea-bot: Claude login, EA-Managed calendar, auth: msal_token_cache.json |
| `first-run-services` | pass | 0 s | The services the root step loaded are running | running: ea-mail-mediator, ea-chat-bot |
| `first-run-webchat` | pass | 22 s | The web chat answers on loopback | HTTP 200 |
| `first-run-briefing` | person | 2 s | One briefing by hand: completes, or stops at the first account it needs | stops at the Outlook sign-in |
| `wall` | fail | 824 s | python3 tests/run_wall.py with the install's Python | 538/539 files clean in 823 s; failed: test_lane_denial_rule.py |

## Where a step stopped

### `root` (person)

Command:

```
cd ~/ea-system && /usr/bin/env expect ~/vmcheck/root-step.exp "sudo -n bash $HOME/ea-system/deploy/apply-host.sh"
```

Last lines:

```
     Why: Tacitus files mail and decisions by project, so it knows each one's context.
  5. Sign in Google Drive for the accounts your mail's Docs links belong to: say
     'connect Google Drive <account>' in the chat, or in a terminal run
     python3 /Users/admin/ea-system/preprocessor/drive_client.py setup --email <account>
     Why: a private Google Docs link opens only with this read-only sign-in
     (docs/SETUP.md 'Google Drive').
  6. Optional, with a browser login of ea-bot only: the claude.ai connectors
     (docs/SETUP.md 'Claude Code connectors').
     Why: a fallback; Tacitus's own clients already read Gmail, Calendar and Drive.
  7. Check: python3 /Users/admin/ea-system/scripts/ea-doctor.py --profile assistant
     Why: it proves each part works and prints the fix for each part that does not.
  8. Test with: ./run-agent.sh morning-briefing --now   (--now skips the 4 AM gate)
     Why: one briefing shows the whole path from mail to report.
All times are in your machine's local timezone (UTC).
For detailed setup instructions, see docs/SETUP.md
  the cron lines: done
Checking this machine (the daily boundary audit, run as admin)
Not available on macOS yet
  resident cron: ea-bot has no crontab; cron and at would accept one from it (no deny line)
  netpolicy: not installed: the resident can open connections to this host and to local networks
  ssh: not staged: sshd accepts a login for the resident with a key it plants
  proc: macOS has no setting that hides one user's processes from another, so ea-bot can list every process on this machine
  The scripts that fix these are written for Linux and do not run on a Mac.
  Every Mac shows these lines for now, and this command does not fail on them.
failed: bot-login
```

### `root-again` (person)

Command:

```
cd ~/ea-system && /usr/bin/env expect ~/vmcheck/root-step.exp "sudo -n bash $HOME/ea-system/deploy/apply-host.sh"
```

Last lines:

```
Step 1 of 1: ea-bot's Claude login
  What: signs ea-bot in to Claude with a token that lasts about a year, kept in ea-bot's settings since ea-bot has no keychain: open the link it prints, approve, paste the code back, then paste the token it shows (scripts/install/ea-bot-token.sh)
  Why:  Tacitus works through a Claude login of its own, kept apart from yours
1/2  claude setup-token as ea-bot. Open the link it prints, approve with the EA's
     Claude account, paste the code back. It then prints the token.
WelcometoClaudeCodev2.1.353
Thiswillguideyouthroughlong-lived(1-year)authtokensetupforyour
Claudeaccount.Claudesubscriptionrequired.
·Openingbrowsertosignin…
Browser didn't open?Use the URLbelowtosignin(ctocopy)
<sign-in link>
Pastecodehereifprompted
[vm_install_check: a person signs ea-bot in to Claude here; stopping claude setup-token]
2/2  Paste the token (not echoed), then Enter:
ea-bot-token: no token pasted; nothing was stored
  ea-bot's Claude login: failed (see above); the steps after it still run
Checking this machine (the daily boundary audit, run as admin)
Not available on macOS yet
  resident cron: ea-bot has no crontab; cron and at would accept one from it (no deny line)
  netpolicy: not installed: the resident can open connections to this host and to local networks
  ssh: not staged: sshd accepts a login for the resident with a key it plants
  proc: macOS has no setting that hides one user's processes from another, so ea-bot can list every process on this machine
  The scripts that fix these are written for Linux and do not run on a Mac.
  Every Mac shows these lines for now, and this command does not fail on them.
failed: bot-login
```

### `first-run-briefing` (person)

Command:

```
export PATH="$HOME/.local/share/ea-system/bin:$HOME/.local/bin:$PATH"; cd ~/ea-system && ./run-agent.sh morning-briefing --now </dev/null
```

Last lines:

```
  File "/Users/admin/ea-system/preprocessor/preprocess.py", line 2774, in run_full_daily
    inbox = graph.get_entire_inbox()
            ^^^^^^^^^^^^^^^^^^^^^^^^
  File "/Users/admin/ea-system/preprocessor/graph_client.py", line 1962, in get_entire_inbox
    return get_messages("inbox", days_back=None, **kwargs)
           ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
  File "/Users/admin/ea-system/preprocessor/graph_client.py", line 1953, in get_messages
    return graph_get_all(f"/me/mailFolders/{resolve_folder(folder)}/messages", params)
           ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
  File "/Users/admin/ea-system/preprocessor/graph_client.py", line 1765, in graph_get_all
    data = graph_get(endpoint, params, **kw)
           ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
  File "/Users/admin/ea-system/preprocessor/graph_client.py", line 1706, in graph_get
    resp = _http("GET", url, headers=_headers(), params=params, timeout=60)
                                     ^^^^^^^^^^
  File "/Users/admin/ea-system/preprocessor/graph_client.py", line 1319, in _headers
    "Authorization": f"Bearer {authenticate()}",
                               ^^^^^^^^^^^^^^
  File "/Users/admin/ea-system/preprocessor/graph_client.py", line 1063, in authenticate
    raise RuntimeError(
RuntimeError: Graph token expired and no refresh token available. Run `python graph_client.py` interactively to re-authenticate, or refresh the token an owner plugin's auth source supplies (docs/plugins.md)
[22:12:17] WARNING: Preprocessor failed.
[22:12:17] FATAL: Preprocessor failed and no stale briefing available. Aborting.
shell-init: error retrieving current directory: getcwd: cannot access parent directories: Permission denied
shell-init: error retrieving current directory: getcwd: cannot access parent directories: Permission denied
```

### `wall` (fail)

Command:

```
export PATH="$HOME/.local/share/ea-system/bin:$HOME/.local/bin:$PATH"; cd ~/ea-system && (python3 -m pip install -q -r requirements-slack.txt pytest pyyaml 2>/dev/null || python3 -m pip install -q --break-system-packages -r requirements-slack.txt pytest pyyaml) && rm -rf ~/vmcheck/wallhome && mkdir -p ~/vmcheck/wallhome/ea && HOME=~/vmcheck/wallhome EA_DIR=~/vmcheck/wallhome/ea python3 tests/run_wall.py </dev/null
```

Last lines (from the wall's log of the failing file):

```
FAIL test_installed_cli_still_prints_that_denial: /Users/admin/.local/share/claude/versions/2.1.353: the CLI no longer prints "Permission to use Bash has been denied because Claude Code is running in don't ask mode"
PASS test_slim_reply_prompt_retries_on_the_real_denial_text
PASS test_tools_block_carries_the_shape_rule_for_every_lane
PASS test_tools_block_renders_with_every_placeholder_stubbed
3 passed, 1 failed
```

# Installing Tacitus on a Mac, step by step

This is the macOS path of [INSTALL.md](INSTALL.md), one step at a time.
Each step says what you type, what you should see, and what to do when
you see something else. Setup runs every command it can; the steps marked
**yours** are the ones it hands to you. Seven of these steps are yours, the
same list `python3 scripts/install/owner_steps.py list --mode assistant
--platform macos` prints, and setup tells you each one when it comes.

The list is for the `assistant` mode with the web chat. It was checked on
a clean Mac with no accounts ([the report](dev/vm-install-check-macos-26.md));
the steps that need an account were checked as far as the point where you
act.

## Before you start

- A Mac that stays on, and an administrator account (you type its password
  once, in the root step).
- Your IT group's answer to [it-request.md](it-request.md) (the Outlook app
  registration). Send it first: it can take days. Setup can start before
  the answer and stops at the Outlook sign-in until it comes.
- A Claude Pro or Max account, and Tailscale on this Mac and on your phone.
  On the Mac take the standalone app from tailscale.com, not the App Store
  one: with it, and the root step for the network limit, your phone signs in
  to the web chat through Tailscale, and
  with the App Store app each browser pairs once with a token
  ([macos-compat.md](macos-compat.md), D).
- **Homebrew and Python 3.12.** Apple's own `python3` is 3.9, too old. If
  `brew` is not on your Mac, install it from [brew.sh](https://brew.sh)
  (one command; it asks for your password and may install Apple's Command
  Line Tools, a few minutes). Then type:

  ```bash
  brew install python@3.12
  ```

  You should see `python@3.12` poured and a note that `python3.12` is in
  `/opt/homebrew/bin`. Homebrew's plain `python3` may be newer (3.15); that
  is fine: the installer looks for 3.12 by name.

## The steps

1. **Start the installer** (yours). In Terminal:

   ```bash
   git clone https://github.com/arpg/tacitus.git ea-system && cd ea-system && ./install.sh
   ```

   You should see a table that ends `Everything setup needs is here.`,
   then `Yours to do`, then `Step 1 of 3` to `Step 3 of 3` (Claude Code,
   the code, the Python packages; about a minute), then Claude Code opens
   on setup.

   - `MISSING  python3 ... is newer than the requirements support`: Python
     3.12 is not installed yet. Type `brew install python@3.12` and run
     `./install.sh` again.
   - `MISSING  git`: type `xcode-select --install`, click Install, wait,
     and run the line again.
   - `pip could not install the Python packages`: the lines above it name
     the package. Run `./install.sh` again; if it stops the same way, name
     the Python with `EA_PYTHON=/opt/homebrew/opt/python@3.12/libexec/bin/python3 ./install.sh`.
   - Claude Code asks you to sign in: use your Claude Pro or Max account in
     the browser it opens.

2. **Answer setup's questions.** Setup offers a page in your browser or
   asks here, one question at a time: the mode, your name and work
   address, your time zone, the chat and its address, your accounts, how
   Outlook signs in. You should see each answer written to a file, and
   before each step of yours, the exact line to type.

   - The accounts list offers the accounts this Mac's Mail and Calendar
     have. To list them, open Mail first, then press "Look in this Mac's
     Mail and Calendar" (in the terminal's questions, type `mac`; `/setup`
     asks you first, then runs `setup_accounts.py --ask-mac`). Setup says
     first which app macOS will name and why: the app setup runs in,
     normally Terminal. macOS then asks once, on this Mac's screen,
     whether that app may control Mail and read your calendars; the app
     keeps the answer for any program you run in it. When setup ends it
     says where to remove the permission: System Settings, Privacy &
     Security, Automation (Mail, under that app) and Calendars (that
     app). An iCloud account shows as "Not yet": the assistant does
     not read mail through the Mac's own Mail yet.

   - Keep a second Terminal window open in `~/ea-system` (File, New
     Window, then `cd ~/ea-system`). The steps that need your password go
     there.

3. **Sign in to Outlook** (yours). In Claude Code, with a `!` in front:

   ```bash
   ! python3 preprocessor/graph_client.py --align --write
   ```

   You should see a link; open it, sign in with your work account, and the
   terminal says the sign-in worked.

   - `no GRAPH_CLIENT_ID`: IT has not sent the registration yet. Setup
     fills in the request and stops; run `claude "/setup"` in
     `~/ea-system` when IT answers.
   - `Need admin approval` (`AADSTS65001` or `AADSTS90094`): your
     organization lets only IT grant the permissions. Send IT
     [it-request.md](it-request.md).

4. **Make the Google OAuth app** (yours). In the Google Cloud console:
   docs/SETUP.md "Google OAuth app" (a project, the Calendar API, the
   consent screen published, a Desktop client saved as
   `~/.ea/auth/google_client_secret.json`). Skip steps 4 to 6 if you never
   use Google.

5. **Sign in to Google** (yours). In the second terminal:

   ```bash
   python3 preprocessor/google_calendar_client.py --setup
   ```

   You should see a link; open it, approve, and paste back the address your
   browser lands on. `python3 preprocessor/google_calendar_client.py --test`
   then lists your calendars.

   - "This app isn't verified": continue through Advanced. You are its
     only user.

6. **Make the EA-Managed calendar** (yours). In Google Calendar, a new
   calendar named `EA-Managed` with one recurring `wh Working Hours`
   event; setup asks for its id.

7. **Run the one root step** (yours). In the second terminal:

   ```bash
   sudo bash deploy/apply-host.sh
   ```

   You should see, after your password, the list of root steps marked
   `to do`, then one screen with every value. Type back the web chat's
   address, its port and your Tailscale login exactly as shown, then
   `yes`. Then `Step 1 of 7` to `Step 7 of 7`, each with what it does and
   why: the service account, the install overlay, ea-bot's Claude login,
   the web chat on your tailnet, the hardened services, mail mediation and
   the cron lines. At ea-bot's Claude login it prints a link: open it,
   approve with the Claude account Tacitus should use, paste the code back,
   then paste the token it shows. Then it checks the machine and runs three
   steps a new Mac needs: the lines that deny cron and `at` to ea-bot, the
   network policy that keeps ea-bot from this Mac's own services and from
   addresses on your local network (it cannot hold back ping, multicast or
   a neighbour's IPv6 link-local address), and the ssh line that refuses a
   login as ea-bot. It ends
   with two lines under `Not available on macOS yet` (the auth pin and the
   process view); every Mac shows these, and they do not fail the step
   ([macos-parity.md](dev/macos-parity.md) says why).

   - `failed: bot-login`: the Claude login did not finish. Type
     `bash scripts/install/ea-bot-token.sh` in this terminal, then run
     the root step again; it does only what is still missing.
   - `NOT confirmed`: a value was not typed back as shown. Nothing changed.
     If the value is wrong, correct it in setup, then run the root step
     again.
   - `The install's root steps need Python 3.10 or newer`: run
     `./install.sh` first.
   - `Tailscale is not installed`: install Tailscale, sign in on this Mac
     and your phone, and run the root step again.

8. **Check the install.** In Claude Code or a terminal:

   ```bash
   python3 scripts/ea-doctor.py --profile assistant
   ```

   You should see `0 FAIL` at the end. Warnings about features you do not
   use are expected.

   - Each FAIL line has its fix under it. Before your sign-ins, three are
     expected: `ea-bot: Claude login`, `auth: msal_token_cache.json` and
     `EA-Managed calendar`.

9. **See one briefing.**

   ```bash
   ./run-agent.sh morning-briefing --now
   ```

   You should see the briefing in the `ea` channel of the web chat.

   - `Graph token expired and no refresh token available`: there is no
     Outlook sign-in yet (step 3).

10. **Install the app on your phone** (yours). Open the chat's address on
    your phone, add it to the Home Screen, and turn on Notifications in
    the channel drawer.

## Afterwards

- The root step runs again at any time and does only what is missing:
  `sudo bash deploy/apply-host.sh` from `~/ea-system`.
- Updates install themselves (INSTALL.md, "Upgrade").
- To remove Tacitus: INSTALL.md, "Uninstall", the macOS block.

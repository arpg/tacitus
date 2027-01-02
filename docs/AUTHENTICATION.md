# Authentication Guide

This system connects to three external services: Microsoft Outlook
(Graph API), Slack, and Google Calendar/Gmail. Each service has its
own authentication pathway. Each pathway has different lifetimes,
refresh methods, and failure modes.

---

## Quick Reference

| Service | Method | Token Lifetime | Refresh | User Action Needed |
|---|---|---|---|---|
| **Outlook** (confidential) | Auth-code + client secret | ~1h access / long-lived refresh | Auto (silent refresh) | Re-auth on password/secret change |
| **Outlook** (MSAL public) | OAuth2 device-code/interactive | Months (refresh token) | Auto (silent refresh) | Re-auth on password change |
| **Outlook** (owner plugin) | A token an owner-zone plugin's auth source returns | Set by the source | The plugin's own | See the plugin's README |
| **Outlook** (published app) | The Tacitus app: auth-code with PKCE, or device code | Months (refresh token) | Auto (silent refresh) | IT consents once per tenant ([published-oauth-apps.md](published-oauth-apps.md)) |
| **Slack** | Bot + App tokens | Indefinite | None needed | Only if app is reinstalled |
| **Google Calendar** | OAuth2 desktop app | Indefinite (refresh token) | Auto | Re-auth if revoked |
| **Google (MCP)** | Claude Code OAuth | Indefinite (refresh token) | Auto (Claude manages) | Re-auth on first use |


---

## 1. Microsoft Outlook (Graph API)

This is the most complex authentication pathway. What works depends on
the Microsoft 365 tenant's policy on app registrations. Two methods exist
in the core. A third method comes from an owner-side plugin.

> **Which one applies to you.** Ask IT for an app registration with
> [it-request.md](it-request.md). If the registration comes with a client
> secret and "Allow public client flows" off, use **Option A**. If the
> tenant allows public clients (the "Mobile and desktop applications"
> platform with public client flows on), **Option B** is simpler. If the
> tenant registers no third-party apps at all, an owner-side plugin can
> supply the token from another source; see [plugins.md](plugins.md).

### Option A: Confidential Client (auth-code + secret)

**When:** the app registration has a client secret and "Allow public
client flows" is off. Device-code and public-client interactive sign-in
then fail with `AADSTS7000218` ("client_secret required"). The app is a
*confidential client*. You sign in through the browser once, and the token
exchange uses the **client secret**. Many institutions provision only this
kind of registration, on a limited basis and with admin consent.

**What IT provides:**
- Application (client) ID and Directory (tenant) ID
- A client secret value (sensitive; treat like a password; it expires)
- Delegated permissions on the app (Mail.ReadWrite, Mail.Send,
  Calendars.ReadWrite, MailboxSettings.Read, User.Read, offline_access, …)
- A redirect URI registered under the app's **Web** platform, matching
  `GRAPH_REDIRECT_URI` (default `http://localhost:8400/callback`, the
  value `graph_client.py` listens on; it must be a loopback URL)
- Admin consent granted for the app (so no per-user approval prompt)

**Setup:**
```bash
# ~/.ea/.env  (non-secret)
GRAPH_AUTH_METHOD=confidential
GRAPH_CLIENT_ID=<application-client-id>
GRAPH_AUTHORITY=https://login.microsoftonline.com/<tenant-id>
GRAPH_REDIRECT_URI=http://localhost:8400/callback

# ~/.ea-private/secrets.env  (chmod 600, sensitive)
GRAPH_CLIENT_SECRET=<client-secret-value>

# Sign in once (opens a browser, catches the redirect locally):
python3 preprocessor/graph_client.py
```
`python3 scripts/install/user_init.py --phase auth` walks through all of this and writes the
files for you. Choose method **confidential**.

**Ongoing operation:**
- One interactive sign-in seeds a refresh token into
  `~/.ea/auth/msal_token_cache.json`.
- Subsequent runs refresh silently using the cached refresh token and the
  client secret. No browser is needed, so the process works in headless
  environments. **No token-harvest cron needed.**
- Confidential-client refresh tokens are long-lived. They remain valid
  until a password change, admin revocation, or secret expiry.

**What expires:**
| Component | Lifetime | Recovery |
|---|---|---|
| Access token | ~1 hour | Auto (silent refresh) |
| Refresh token | Long-lived | Re-run `graph_client.py` after password change/revoke |
| Client secret | Set by IT (e.g., 6 to 24 mo) | Ask IT for a new secret (`AADSTS7000222` when expired) |

**Scope alignment:** every requested scope must be granted on the app
registration, or sign-in fails with a consent error. Setup handles this
automatically: it signs in requesting `.default`, reads the app's granted
delegated scopes, and writes an aligned `GRAPH_SCOPES` to `~/.ea/.env`, keeping
each granted scope, dropping a redundant `Mail.Read` when `Mail.ReadWrite` is
granted, and downgrading (e.g.) `Calendars.ReadWrite` → `Calendars.Read` when
only Read is granted. The full `SCOPES` list in `graph_client.py` stays the
default superset; `GRAPH_SCOPES` only narrows it.

When your admin later adds a permission (e.g., `Calendars.ReadWrite`), re-align
in one command:

```bash
python3 preprocessor/graph_client.py --align          # preview the new GRAPH_SCOPES line
python3 preprocessor/graph_client.py --align --write  # and write it into ~/.ea/.env
```

Do **not** just delete `GRAPH_SCOPES` to "get everything back". That requests the
full superset again, including scopes the app still lacks, and sign-in fails.
Re-aligning only adds what is actually granted.

**Files:**
- Token cache: `~/.ea/auth/msal_token_cache.json`
- Auth logic: `preprocessor/graph_client.py` (`_confidential_auth_code_flow`)

**Mail mediation:** in the hardened deployment, mail mediation is on by default (see
[security-model.md](security-model.md) Layer 5). The client secret and the token cache are owned by
you, not the `ea-bot` user that runs the LLM. The owner-side `ea-mail-mediator` service
loads `~/.ea-private/secrets.env` and runs `graph_client` on the agent's behalf. The
confidential flow works end-to-end without the secret ever entering the sandboxed
subprocess. `run-agent.sh` and the chat bot pass `GRAPH_CLIENT_SECRET` to the agent
only when mediation is disabled.

### Option B: MSAL public client (interactive or device code)

**When:** the tenant allows a public-client app registration. A
public-client app registration uses the "Mobile and desktop
applications" platform with "Allow public client flows" set to on. No
client secret exists, so nothing can leak from the machine except the
token cache.

**What it does:** This method uses a standard OAuth2 flow through
Microsoft's MSAL library. MSAL opens a browser window for the user to
grant consent. When no browser is available, MSAL prints a device code
that the user enters on another device. After consent, MSAL stores a
long-lived refresh token. The refresh token silently renews access
tokens on every API call.

**Registration:**
1. portal.azure.com > App registrations > New registration
2. Name: "EA Assistant"; platform **Mobile and desktop applications** with
   redirect URI `http://localhost` (MSAL picks the port at sign-in; the
   device-code flow needs no redirect)
3. Authentication > Allow public client flows: **Yes**
4. Add delegated permissions: Mail.Read, Mail.ReadWrite, Mail.Send,
   Calendars.ReadWrite, MailboxSettings.Read, Tasks.ReadWrite, People.Read

**Setup:**
```bash
# ~/.ea/.env
GRAPH_CLIENT_ID=<application-client-id>
GRAPH_AUTHORITY=https://login.microsoftonline.com/<tenant-id>
GRAPH_AUTH_METHOD=interactive      # or device_code over SSH, with no display

python3 preprocessor/graph_client.py
```

**Renewing from the chat.** The command `connect Outlook` signs in
through the authorization-code flow on the `http://localhost` redirect
described above. A registration made for `device_code` alone may lack
that redirect. When `GRAPH_AUTH_METHOD=device_code` is set, the sign-in
link's card indicates this. When Microsoft returns error AADSTS50011, the
chat reports that the registration cannot sign in from the chat. To fix
this, add the redirect URI to the app registration, or sign in on the
computer with `python3 preprocessor/graph_client.py`.

**Scopes:** Without `GRAPH_SCOPES`, the public-client sign-in requests the
full `SCOPES` list in `graph_client.py` (mail, calendar, mailbox settings,
tasks, people). Every scope in that list must be granted on the app, or
the sign-in ends in a consent error. Set `GRAPH_SCOPES` in `~/.ea/.env` to
the scopes the app grants. List them as space-separated short names, such
as `Mail.ReadWrite Calendars.Read`. The sign-in then asks for those scopes
only. The `--align` flag serves the confidential method only. For a public
client, write the `GRAPH_SCOPES` line by hand.

**Ongoing operation:**
- Refresh token lasts months (until password change or admin revocation)
- Access tokens auto-renew silently on every API call
- No cron needed, no manual intervention

**Files:**
- Token cache: `~/.ea/auth/msal_token_cache.json`
- Auth logic: `preprocessor/graph_client.py` (`_interactive_seed`)

### When the tenant blocks public clients or app registrations

Some tenants prohibit third-party app registrations, or register them
only without public client flows. The symptoms are the same everywhere:

- A registration with public client flows off fails device-code and
  interactive sign-in with `AADSTS7000218`. Use **Option A** with the
  secret IT issued.
- Microsoft's own well-known client IDs (Graph Explorer, Azure CLI, Office
  Desktop, Graph PowerShell and the like) fail with `AADSTS1001010` (no
  service principal in the tenant) or `AADSTS65002` (Microsoft blocks its
  first-party clients from third-party code). Do not run
  `graph_client.py` interactively with one of them; it fails and wastes
  time.
- A tenant that registers nothing leaves one path: an owner-side plugin
  that supplies the token from another source ([plugins.md](plugins.md)).

### Choosing Between Options

| Situation | Use |
|---|---|
| IT-provisioned app with a secret, public client flows off | **Option A** (confidential), no cron |
| Tenant that allows a public-client app registration | **Option B** (MSAL interactive or device code), simpler |
| Tenant that blocks app registrations entirely | An owner plugin's token source, such as [outlook-web-auth](https://github.com/arpg/tacitus-plugin-outlook-web-auth) |
| Tenant whose IT consents to the project's published app | **Option D** (SETUP.md), no registration; the doctor names it ([published-oauth-apps.md](published-oauth-apps.md)) |
| Headless server with no display (not even xvfb) | Option A or B with one sign-in from a desktop, or an owner plugin's token source |

The auth method is selected by the `GRAPH_AUTH_METHOD` setting in
`~/.ea/.env`. Valid values are `confidential`, `device_code`, and
`interactive`. If `GRAPH_AUTH_METHOD` is not set, a client secret causes
the `confidential` method to be used. If no client secret is present, the
public-client path is used instead. If `GRAPH_CLIENT_ID` is not set and the
project's published app is registered, the published app signs in instead.
The published app is always a public client. The bot's `authenticate()`
function tries three sources in order. First, it tries MSAL silent auth,
which uses a cached refresh token. Second, it tries the auth sources of
enabled owner-zone plugins. Third, it tries the configured interactive
seeding method.

### Signing in again from the chat

A refresh token can stop working. This can happen after a password
change, an admin revocation, or months of non-use. When this happens,
the owner signs in again from the chat. The owner can use a phone if
needed. No terminal is required.

1. Say `connect Outlook` in the chat, or tap **Sign in again** on the
   status light's "Mail sign-in needs you". The bot posts a :lock: card
   that names the account. Nothing starts yet.
2. Tap **Sign in**. A Microsoft link takes the card's place. Open it and
   sign in as that account.
3. The browser then opens a page that does not load (the app's loopback
   redirect). Copy the whole address from the address bar and paste it
   in the chat within 15 minutes.

The bot trades the code on the owner side. It saves the token in
`~/.ea/auth/msal_token_cache.json` with the owner checks. This is the
same file the terminal sign-in writes. This works for every option
above that signs in through the MSAL cache. These options are: Option
A with its secret and its registered redirect, Option B with
`http://localhost` registered, and the published app.

When the Graph gate holds the sign-in (docs/security-model.md, Layer 6), you
can sign the gate in again at the computer as root:
`sudo bash deploy/enable-graph-gate.sh --sign-in`. The chat names that
step. Root can let the same three steps above sign the gate in again from
the chat instead. The gate then makes the tap's token, the link, and the
code trade itself. It keeps the token in its own home. The chat only
passes the link and the address you paste. This is off by default. It
makes pasting a sign-in address into the chat the routine way back. A
program running as your user that is set against you could post a
look-alike link and use the address you paste. "A sign-in from the chat"
in docs/security-model.md says what that trades. To turn it on, at the
computer, from the repo's checkout:

```bash
sudo bash deploy/enable-graph-gate.sh --update            # once, on a gate installed before it
sudo bash deploy/enable-graph-gate.sh --chat-sign-in on   # says what it trades and asks first
```

`--chat-sign-in off` turns it off again. `--update` and a repair keep
what is set. `--status` shows it. On a Mac, `--sign-in` prints a link to
open in a browser on that Mac.

It does not apply in these cases. The chat says what does:

- **No account in the cache yet** (the owner's, or the gate's): the first
  sign-in is at the computer (`python3 preprocessor/graph_client.py`, or
  `sudo bash deploy/enable-graph-gate.sh --sign-in` with the gate). The
  chat only renews it.
- **Another account:** a sign-in as any account but the cache's is refused
  and saves nothing.

Why a tap and not a message: a sign-in is the owner's to make. Only the
owner's tap on the bot's card starts one. It uses the one-time token the
Send buttons use (docs/security-model.md, "Outlook sign-in from the chat").

### Token Sources From Owner Plugins

An owner-zone plugin can declare `owner_hooks.auth_sources`
([plugins.md](plugins.md)). Each entry is a function that takes no
arguments and returns a token or None. `graph_client.authenticate()`
calls these functions in plugin order, then manifest order. It calls
them after it checks the MSAL cache and before it attempts any
interactive sign-in. Only an owner process loads them. It loads them
from the owner-private plugin directory, after the owner and integrity
checks. The process keeps a token that has an `exp` claim until one
minute before that claim's expiry time.

The published plugin is [outlook-web-auth](https://github.com/arpg/tacitus-plugin-outlook-web-auth).
It accepts a pasted token. It can also run a headless browser every 30 minutes to read the token
that Outlook on the web holds for your own session. Use it only where your organization's rules
allow it. Its README has the install steps. To write your own plugin, start from
[tacitus-plugin-template](https://github.com/arpg/tacitus-plugin-template).

**Upgrading from the pre-release line.** Before v0.1.0 the core carried
this path itself (`GRAPH_AUTH_METHOD=playwright`, a pasted
`manual_token.txt`, and an owner cron line running
`preprocessor/token_refresh.py`). v0.1.0 removed it. Such an install
loses Outlook access when its last token expires unless it installs
outlook-web-auth (or moves to Option A or B) when it upgrades. The
plugin's README, "Moving from the core's copy", lists the steps.
`scripts/ea-doctor.py` fails `auth: outlook web token path` until they
are done.

### Permissions the saved sign-in carries

Tacitus requests only the permissions its own features need. These
include reading and filing mail, drafts, the Send button, the calendar
and the Create button, the time zone and working hours, Microsoft To Do,
and a person's address by name (`graph_client.py` `SCOPES`). Teams chats
request `Chat.Read` on their own. The constant `NEEDED` in
`preprocessor/graph_scopes.py` lists each permission and what uses it.

Microsoft does not limit the token to only those permissions. Each token
it issues carries every permission the user or an administrator has
granted to the app you signed in with, regardless of what Tacitus
requested. The saved sign-in (`msal_token_cache.json`) keeps that full
list. The permissions the saved sign-in carries are determined by where
the app's permissions are granted:

- **Your own app registration** (Options A and B) carries the permissions
  granted on it. Ask IT to grant only the ones in
  [it-request.md](it-request.md).
- **Microsoft Graph PowerShell's client**, the fallback when no app is
  configured, carries every permission anyone in your organization has
  granted that tool. This often includes directory, policy and role
  permissions that administrators use. Sign in with your own registration
  instead, or use the Tacitus app (Option D in SETUP.md, once it is
  registered).
- **An owner plugin's token** (such as one from Outlook on the web)
  carries that app's own permissions. The doctor does not read it.

A delegated permission never exceeds what your own account can do. For
example, a directory write permission lets the token change only what you
could change yourself. The risk is a stolen copy of the saved sign-in.
The more permissions it carries, the more valuable it is to an attacker.

The doctor's `auth: graph sign-in permissions` line counts the
permissions the saved sign-in carries beyond what Tacitus uses, grouped
by kind, and warns. It never fails. An owner whose organization granted
the permissions may not be able to change them, and Tacitus works either
way. The line never names a specific permission, so `--share` output
gives counts only. The permission names stay on your machine. Run
`python3 preprocessor/graph_scopes.py report` as the owner to see them.
Nothing in this command decodes or sends a token.

### Teams chats (optional, delegated Chat.Read)

The briefing's Teams section and `graph_actions.py get-teams-chats` read
your recent Teams 1:1 chats through Graph. This works when the app has the
delegated `Chat.Read` permission with consent. Your tenant admin adds
`Chat.Read` to the app registration and grants consent. No new sign-in is
needed after that. The cached sign-in gets a chat token silently.
`Chat.Read` is requested on its own, never with the mail scopes. A missing
consent only leaves Teams empty. To let the Send button on a Teams message
work, add the delegated `Chat.ReadWrite` permission the same way. It also is
requested on its own, and nothing sends without your press. With the Graph
gate on, Teams is read-only. A tenant that blocks `Chat.Read` can use
the teams-dms owner plugin instead (docs/plugins.md). The plugin wins when
it is installed. Your keep list and your rules for people hold for Teams
chats from either source (docs/remote-llm.md, "Teams chats"). Graph gives
the address of each person in a chat. The plugin gives a directory id in
its place (from version 1.1.0), and Tacitus finds the address by that id in
Microsoft's list of the people you work with (`People.Read`). A chat with a
person it does not find there is kept, and so is every chat of an older
plugin when your keep list names an address or a domain.

### REST API vs Graph API Compatibility

The system detects the audience of your token automatically and
routes API calls to the matching API:

| Token audience | API used | How to get |
|---|---|---|
| `https://graph.microsoft.com` | Microsoft Graph API v1.0 | MSAL app (Option A/B), or an owner plugin's token source |
| `https://outlook.office.com` | Outlook REST API v2.0 | An owner plugin's token source (Outlook on the web issues them) |

The EA system supports both APIs. `graph_client.py` reads the JWT
audience claim from a plugin source's token and sends each request
to the correct endpoint:

- Graph: `https://graph.microsoft.com/v1.0/me/messages`
- REST: `https://outlook.office.com/api/v2.0/me/messages`

The system normalizes response keys to camelCase regardless of
which API responds. The REST API returns keys in PascalCase. The
Graph API returns keys in camelCase.

**Limitations of the REST API path:**
- No `$filter` on `flag/flagStatus`, so flagged message detection
  returns empty results. The daily briefing skips this check
  automatically.
- Calendar operations may have minor behavioral differences.
- Microsoft is deprecating the REST API. There is no official sunset
  date yet, but new features are available only in the Graph API.

---

## 2. Slack

Slack authentication is the simplest method. It uses two tokens. Neither
token expires.

### Bot Token (`xoxb-...`)

**What it does:** Authenticates the bot so it can read channels, post
messages, upload files, and handle interactive buttons.

**How to get it:**
1. Create a Slack app at api.slack.com/apps, or use a shared one.
2. Go to OAuth & Permissions and add these scopes: `channels:history`,
   `channels:read`, `chat:write`, `files:read`, `groups:history`,
   `groups:read`, `users:read`.
3. Install the app to the workspace and copy the Bot Token.

**Lifetime:** The token does not expire on its own. It only becomes
invalid if the app is uninstalled from the workspace or an admin
revokes it.

**Shared across users:** Yes. One Slack app serves all EA users in a
workspace. Each user gets their own private channel.

### App-Level Token (`xapp-...`)

**What it does:** Authenticates Socket Mode. Socket Mode is a
persistent WebSocket connection that delivers real-time events
(messages, button clicks) to the bot without needing a public URL.

**How to get it:**
1. Slack app > Basic Information > App-Level Tokens > Generate
2. Add scope: `connections:write`
3. Copy the `xapp-...` token

**Lifetime:** Indefinite. Same as the bot token.

**Per-user:** Each user generates their own app-level token. This is
the only per-user Slack credential.

### Storage

Store both tokens in `~/.ea/.env`:
```
SLACK_BOT_TOKEN=xoxb-...
SLACK_APP_TOKEN=xapp-...
EA_SLACK_CHANNEL_ID=C0A...
EA_SLACK_CHANNEL_NAME=ai-assistant-yourname
```

### Failure Mode

If the bot token is revoked, the bot process exits immediately with a
Slack API error. Re-install the app and update `~/.ea/.env`.

---

## 3. Google Calendar and Gmail

Two independent authentication pathways connect to Google services.

### Direct Python Client (Calendar)

**What it does:** The scheduling engine reads Google Calendar events
directly through the Calendar API. It merges availability data from
Outlook and Google calendars.

**Setup (per Google account):**
1. Create a Google Cloud project with Calendar API enabled
2. Create OAuth Desktop App credentials
3. Download client secret JSON to `~/.ea/auth/google_client_secret.json`
4. Run: `python3 preprocessor/google_calendar_client.py --setup`
5. Complete browser-based OAuth consent
6. Repeat for each Google Calendar account

**Token lifetime:**
- Access token: about 1 hour. The system refreshes it automatically and
  transparently.
- Refresh token: indefinite. It remains valid until you manually revoke
  it or change your password.

**Storage:** `~/.ea/auth/google_token_<email>.json` (one per account)

**Failure mode:** If the refresh token is revoked (rare), re-run
`--setup` for that account. The bot logs a warning but continues
operating with Outlook-only calendar data.

### MCP Connectors (Gmail + Google Calendar)

**What it does:** the claude.ai account connectors give the Claude
subprocess Gmail read access and a second Google Calendar connection.
The tool names are `mcp__claude_ai_Gmail__*` and
`mcp__claude_ai_Google_Calendar__*`. The allowlists deny their write
verbs.

**Setup:** these connectors are not added with `claude mcp add`. Enable
Gmail and Google Calendar in claude.ai Settings > Connectors for the
account that ea-bot logs in with, and finish each one's Google sign-in
there. Claude Code loads them from that account. Running
`claude mcp list` as ea-bot shows them (SETUP.md "Claude Code
connectors").

**Token lifetime:** refresh tokens do not expire. Claude Code
manages them entirely. No user maintenance is required.

**Storage:** `~/.claude/.credentials.json` (Claude Code managed)

**Failure mode:** If Google OAuth is revoked, the next Claude run that
tries to use Gmail/Calendar will prompt for re-authentication.

---

## Technical Details

### Why the Outlook Auth Paths Exist

Microsoft's Graph API is the only way to get structured email access.
This includes JSON responses, server-side search, draft creation,
calendar events, and conversation threading. IMAP provides raw
message access. However, IMAP lacks calendar integration, draft
management, and efficient search.

Graph access needs an app registration in the user's own Microsoft 365
tenant. Tenants differ in what they allow. Three outcomes cover them:

| Tenant policy | Path |
|---|---|
| Registers a confidential client (secret, public client flows off) | Option A |
| Registers a public client (public client flows on) | Option B |
| Registers nothing for third parties | An owner plugin's token source, such as [outlook-web-auth](https://github.com/arpg/tacitus-plugin-outlook-web-auth) |

Every well-known Microsoft client ID fails in a tenant that has not
consented to it. None of them is a way around a registration:

| Client ID | App | Error |
|---|---|---|
| `de8bc8b5-...` | Graph Explorer | AADSTS1001010: no service principal |
| `9e5f94bc-...` | Thunderbird | AADSTS1001010 + only IMAP scopes |
| `1950a258-...` | Azure PowerShell | AADSTS65002: preauthorization required |
| `04b07795-...` | Azure CLI | AADSTS65002: Azure mgmt only |
| `d3590ed6-...` | Office Desktop | AADSTS65002: anti-impersonation block |
| `14d82eec-...` | Graph PowerShell | AADSTS1001010: blocked by tenant |

The AADSTS65002 error means Microsoft prevents its own first-party
client IDs from being used by third-party code. The AADSTS1001010 error
means the app's service principal doesn't exist in the tenant. Some
tenants allow self-service registration in the Azure Portal
(portal.azure.com > App registrations). In others, IT registers the
app. In that case, [it-request.md](it-request.md) is the request to
send.

### Token Flow: MSAL (When Available)

```
     ┌──────────────┐
     │ Any API call  │
     └──────┬───────┘
            │
     ┌──────▼───────┐     ┌───────────────────┐
     │ authenticate()├────►│ Try silent refresh │
     └──────┬───────┘     │ (cached refresh    │
            │             │  token, no browser) │
            │             └─────────┬───────────┘
            │                       │
            │              ┌────────▼────────┐
            │              │ Success? Return  │
            │              │ access token     │──► API call proceeds
            │              └────────┬────────┘
            │                       │ (fail)
            │              ┌────────▼────────┐
            │              │ Interactive auth │
            │              │ (opens browser)  │
            │              └─────────────────┘
```

### How Each Service Connects

```
┌─────────────────────────────────────────────────────┐
│                    EA System                         │
│                                                     │
│  ┌──────────────┐   ┌───────────────────────────┐  │
│  │ ea-chat-bot  │   │ Claude subprocess (ea-bot) │  │
│  │ (owner user)  │   │ (ea-bot user, sandboxed)   │  │
│  └──────┬───────┘   └──────────┬────────────────┘  │
│         │                      │                    │
│         │ Socket Mode          │ MCP connectors     │
│         │ (xapp- token)        │ (Claude OAuth)     │
│         │                      │                    │
│  ┌──────▼───────┐   ┌─────────▼──────────┐        │
│  │    Slack      │   │  Gmail MCP / GCal  │        │
│  │  (xoxb- bot   │   │  MCP servers       │        │
│  │   token)      │   │  (Google OAuth)    │        │
│  └──────────────┘   └────────────────────┘        │
│                                                     │
│  ┌──────────────────────────────────────────┐      │
│  │ preprocessor/ (Python, zero Claude cost)  │      │
│  │                                           │      │
│  │  graph_client.py ──► Graph / Outlook REST  │      │
│  │    (MSAL cache, then owner plugin tokens) │      │
│  │                                           │      │
│  │  google_calendar_client.py ──► GCal API   │      │
│  │    (google_token_*.json, auto-refresh)    │      │
│  └──────────────────────────────────────────┘      │
└─────────────────────────────────────────────────────┘
```

### Confirmation Tokens (Internal Security)

Certain actions are gated by one-time confirmation tokens: sending
email, creating an event (one with attendees or on a Google calendar
waits for the owner's press; an Outlook event with no attendees is
created by the bot at once, with the same token check), rescheduling,
deleting events, and scheduling a deferred send. These tokens are not
auth tokens for external services. They are internal security controls.
They keep the model from taking a high-impact action without the
owner's press of the card's button in the chat.

- Minted by the bot (`graph_actions.py request-confirm`) at the owner's
  press, never when the card is posted
- Kept in `pending-confirmations.json` in the owner-private directory
  (in `~/.ea/state` only on an install without mail mediation)
- Expire after 30 minutes
- Consumed on use (one-time)
- Validated at CLI level (`graph_actions.py`), which then mints a
  process-local approval (`graph_client.issue_inprocess_approval`) for
  the library call. The library approval is a random value that exists
  only in that process's memory. No file on disk can satisfy the
  second gate (security-model.md, Layer 3).

A deferred send needs a second credential because the 30-minute token
has long expired by the time the send fires. `schedule-send` signs the
queue entry with an HMAC keyed by `~/.ea/auth/scheduled-send-hmac.key`
(owner-only `0600`). The `*/5` cron verifies that signature before
touching the Graph token.

### File Reference

| File | Purpose |
|---|---|
| `~/.ea/auth/msal_token_cache.json` | MSAL refresh + access token cache |
| `~/.ea-private/plugins/<name>/` | Owner-zone plugins, such as a Graph token source ([plugins.md](plugins.md)) |
| `~/.ea/auth/google_client_secret.json` | Google OAuth app credentials |
| `~/.ea/auth/google_token_*.json` | Per-account Google refresh tokens |
| `~/.ea/auth/scheduled-send-hmac.key` | owner-only `0600` signing key for deferred sends (see security-model.md Layer 3) |
| `~/.ea/.env` | Slack tokens, channel config, env overrides |
| `~/.claude/.credentials.json` | Claude Code MCP connector credentials |
| `~/.ea/state/pending-confirmations.json` | One-time confirmation tokens |
| `preprocessor/graph_client.py` | Graph API auth logic (MSAL silent, then owner plugin auth sources, then interactive seed) |
| `preprocessor/outlook_signin.py` | Outlook signs in again from the chat (the card, the link, the pasted address) |
| `preprocessor/google_calendar_client.py` | Google Calendar OAuth client |

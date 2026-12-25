# Published OAuth apps: sign-in with no registration

- **Status:** design and code, with the identifiers empty. The Tacitus project has not registered
  the two apps yet. While `preprocessor/published_apps.py` holds empty ids, every client, the setup
  questions and the setup page behave as before. The doctor adds an informational row that names the
  sign-in path. "Maintainer steps" below describes the one-time work that fills the identifiers.
- **Code:** `preprocessor/published_apps.py` (the ids, the scopes per profile, the admin-consent
  link), `preprocessor/graph_client.py` (`_client_choice`, `_published_seed`, `_loopback_sign_in`),
  `preprocessor/google_calendar_client.py` and `preprocessor/gmail_client.py` (`_client_source`),
  `scripts/install/setup_questions.py` (`_auth_phase`), `scripts/install/user_init.py`
  (`published_graph_env`), `scripts/install/setup_web.py` (`next_steps`),
  `scripts/install/setup.sh`, `scripts/ea-doctor.py` (`graph_sign_in_path`, `google_client_path`),
  `tests/test_published_oauth.py`.
- **Companions:** [SETUP.md](SETUP.md) "Option D: no registration (the published app)",
  [it-request.md](it-request.md) "No registration: consent to the Tacitus app",
  [macos-native-accounts.md](macos-native-accounts.md) "The long-term path".

## In one paragraph

Today, every install needs its own app registration. The user's IT group
registers an Entra app (Options A and B), or each user creates a Google
Cloud project. The project instead registers once. It uses one
multitenant Microsoft Entra application and one Google OAuth client of
the desktop type. Both are **public clients**. Each client runs on the
user's machine and holds no confidential secret. Each client signs the
user in with the authorization-code flow and PKCE on a loopback redirect.
A user at any institution signs in with no registration. For Microsoft,
each institution's administrator consents once for the whole tenant.
Tokens go from Microsoft or Google to the user's machine and nowhere
else. The project runs no server and holds no token. Options A, B and C
stay. A client the user configured always wins.

## What the project registers

### Microsoft: one multitenant Entra app

| Setting | Value | Why |
|---|---|---|
| Supported account types | Accounts in any organizational directory (multitenant) | Users of every Entra tenant can sign in once their tenant consents [M1] |
| Authority in the code | `https://login.microsoftonline.com/organizations` | Work and school accounts of any tenant; `common` would also admit personal accounts [M1], and getSchedule does not support those [M2] |
| Platform and redirect | Mobile and desktop applications, `http://localhost` | The value for apps that use the system browser [M3]. Entra ignores the port of a localhost redirect when it matches one, so the code listens on 8400 (or the port in `GRAPH_REDIRECT_URI`) [M4] |
| Second redirect | `https://login.microsoftonline.com/common/oauth2/nativeclient`, same platform | Where the admin-consent link lands: a blank Microsoft page, not a refused connection on the administrator's own machine |
| Allow public client flows | Yes | The device-code flow, for a machine with no browser, needs it [M3] |
| Client secrets and certificates | None | A public client cannot keep a secret [M5] |
| Web and single-page platforms | None | No web server can receive an authorization code |
| API permissions | Delegated only (the table below); no application permissions | The app acts only as the signed-in user |
| Publisher domain and verification | The project's verified domain and Partner One ID | The blue badge and the consent policies that require it ("Publisher verification") |

The sign-in (`graph_client._published_seed`) works as follows. MSAL's `initiate_auth_code_flow`
creates the PKCE verifier and challenge (`msal/oauth2cli/oauth2.py`). The code prints the sign-in
link and opens a browser. A listener on `localhost:8400` catches the redirect. MSAL then redeems the
code with the verifier and no secret [M5]. The listener binds both `127.0.0.1` and `::1`, so no
other local process can hold the address family that a browser may resolve `localhost` to. It
answers any request other than the redirect with a 400 that includes the flow's `state`, and keeps
waiting. Each connection gets five seconds, so neither a stray request nor an idle connection ends
or stalls the sign-in. If `GRAPH_REDIRECT_URI` has a port that is not one, the browser attempt ends
with that error, and the device code flow follows. When no browser can reach the machine
(Linux with no display, a Mac or WSL over SSH, or `GRAPH_AUTH_METHOD=device_code`), the code prints
a device code instead [M5]. A browser sign-in that sees no redirect within five minutes also falls
back to the device code. An error from Entra (no consent, a blocked flow) ends the sign-in with the
next step, because another flow meets the same policy. Over SSH with device code blocked,
`GRAPH_AUTH_METHOD=interactive` (in `~/.ea-private/secrets.env`, "Coexistence") and
`ssh -L 8400:localhost:8400` let a laptop's browser finish the loopback sign-in. The refresh token
then renews silently, as on Options A and B.

**Delegated permissions, the least per feature.** The code asks for the
set of permissions that matches the install's mode
(`published_apps.GRAPH_SCOPES_BY_PROFILE`). A reviewer with
`"drafting": false` takes the `read-only` set. Setup writes this set to
`GRAPH_SCOPES`. The registration lists the union of all sets, so one
tenant-wide consent covers every mode. The registered list must contain
everything the code requests. Otherwise, a user is still blocked after
the administrator consents [M6].

| Feature | Graph call | Least privilege | Scope sets |
|---|---|---|---|
| Read mail, threads, search | `/me/messages`, `/me/mailFolders` | `Mail.Read` | read-only (the others hold it through `Mail.ReadWrite`) |
| Drafts, replies, filing, categories, a draft's attachments | `POST`/`PATCH` `/me/messages`, `/move` | `Mail.ReadWrite` (sends nothing) [M7] | reviewer, assistant, collaborator |
| Send after the owner clicks Send | `/me/messages/{id}/send` | `Mail.Send` | assistant, collaborator |
| The owner's calendar and an event's details | `/me/calendarView`, `/me/events/{id}` | `Calendars.Read` (`ReadBasic` omits the body) [M7] | read-only, reviewer |
| Other people's free/busy | `/me/calendar/getSchedule` | `Calendars.ReadBasic` [M2] | every set; the only one a native Mac needs |
| Create, move and delete events, EA holds | `POST`/`PATCH`/`DELETE` `/me/events` | `Calendars.ReadWrite` | assistant, collaborator |
| Time zone and working hours | `/me/mailboxSettings` | `MailboxSettings.Read` | read-only, reviewer, assistant, collaborator |
| A refresh token; the account's name | (MSAL adds them) | `offline_access`, `openid`, `profile` | all |

| Scope set | Scopes requested |
|---|---|
| `availability` (a Mac with native mail and calendars) | `Calendars.ReadBasic` |
| `read-only` (the reviewer mode with `"drafting": false`) | `Mail.Read Calendars.Read MailboxSettings.Read` |
| `reviewer` | `Mail.ReadWrite Calendars.Read MailboxSettings.Read` |
| `assistant`, `collaborator` (and the default) | `Mail.ReadWrite Mail.Send Calendars.ReadWrite MailboxSettings.Read` |

Left out: `User.Read` (the ID token names the account), `Contacts.Read`
and `Files.Read` (the code calls neither), `People.Read` (the name
lookup, `resolve-contact`, uses it and reports a failure without it; so
does the address lookup for Teams chats, which keeps a chat back without
it),
and `Tasks.ReadWrite` (Microsoft To Do, optional; an install that wants
it uses its own registration). None of the requested permissions needs
admin consent by Graph's own table [M7]. The next section says why an
administrator consents anyway.

### What an institution's IT does once

Microsoft lets a user consent to these permissions. However, a tenant
can turn user consent off. Microsoft recommends allowing user consent
only for apps from verified publishers and for permissions the tenant
classifies as low impact [M8]. Tacitus needs mail and calendar access.
The reliable path is one administrator consent per tenant:

1. The administrator opens the admin-consent link. The command
   `python3 preprocessor/published_apps.py admin-consent-url` prints this link:
   `https://login.microsoftonline.com/organizations/v2.0/adminconsent?client_id=<id>&scope=<one set's scopes>&redirect_uri=https://login.microsoftonline.com/common/oauth2/nativeclient&state=tacitus`.
   The path segment `organizations`, or the tenant's own id passed with `--tenant`, names the tenant
   [M9]. The prompt says "Accept for your organization" [M6]. Consent creates the app's service
   principal (an enterprise application) in the tenant and a tenant-wide grant [M1]. The link asks
   for the sign-in scopes and the `reviewer` set (drafts, filing, reading the calendar; no Send and
   no calendar writes) unless `--profile` names another set: `read-only` for fewer permissions,
   `assistant` or `collaborator` for the Send and Create buttons, `all` for every scope the
   registration lists. A tenant should grant the least permissions its users need.
2. Or the administrator signs in to Tacitus once and ticks "Consent on behalf of your organization".
   Only a Privileged Role Administrator or above sees that box [M6].
3. Recommended: set "Assignment required?" to Yes on the enterprise application, with the users who
   run the EA assigned [M10]. Consent covers the whole tenant. Assignment limits who can sign in,
   and so limits who a phishing link through the app can reach (see the trust statement below). Also
   in the tenant: a Conditional Access policy can block the device-code flow. Microsoft calls this
   flow high risk and recommends blocking it where possible [M11]. The browser sign-in still works.
   The sign-in logs show every sign-in by the app.
4. Revocation: go to Enterprise applications, then the app, then Permissions. After an administrator
   consents for the tenant, only an administrator can revoke consent, and the revocation applies to
   the whole app [M1].

### What a user sees

- **Before the tenant consents:** the consent prompt names the app, the
  publisher ("Unverified" until the project is verified, then the
  publisher's name and a blue badge) and the permissions [M6]. Where the
  tenant allows no user consent, the user is told to ask an
  administrator, and can send a request from the prompt when the tenant
  runs the admin consent workflow [M6]. A new multitenant app from an
  unverified publisher also meets risk-based step-up consent: users
  cannot consent and see a warning that the publisher is unverified
  [M12]. The code turns the matching Entra errors (AADSTS65001, 90094,
  90095) into "send your IT group docs/it-request.md".
- **After the tenant consents:** the usual sign-in (account, password,
  multifactor, Conditional Access) and no consent prompt [M1]; then
  silent renewal. The doctor reports "the Tacitus app, no registration
  (Option D)".

### Publisher verification: steps and why

Verification serves three purposes. The verified publisher badge appears
on the consent prompt. Some user consent policies allow only verified
publishers [M8]. Without verification, risk-based step-up consent blocks
users of other tenants and warns them that the publisher is unverified
[M12]. Verification certifies who publishes the app. It does not certify
the quality of the app [M12].

Verification requires the following [M12]: a Microsoft AI Cloud Partner
Program (CPP, formerly MPN) account that has completed verification,
used through its partner global account's Partner One ID (a location id
does not work); the app registered with a work or school account, in a
tenant associated with that partner global account; a publisher domain
that is not `*.onmicrosoft.com` and that matches the domain of the email
used in the CPP verification, or is a DNS-verified custom domain of the
tenant; a user who holds Application Administrator or Cloud Application
Administrator in Entra and CPP Partner Admin or Account Admin in Partner
Center, signed in with multifactor authentication; acceptance of the
Microsoft identity platform terms. There is no fee. National clouds are
not supported.

Steps [M13]: In the Microsoft Entra admin center, open App
registrations, select the app, and go to **Branding & properties**. Set
the publisher domain. Select **Add Partner ID to verify publisher**.
Enter the Partner One ID. Select **Verify and save**. Consent prompts
show the badge soon after, once the change replicates.

### Google: one desktop OAuth client

| Setting | Value |
|---|---|
| Client type | Desktop app (Google's `installed` client JSON) |
| Redirect | Loopback, `http://localhost:8400`; a desktop client takes any loopback port [G1] |
| PKCE | S256; `google-auth-oauthlib` makes the verifier (`Flow.authorization_url`) [G1] |
| Scopes the code requests | `calendar` (sensitive); `gmail.send` (sensitive); `gmail.readonly`, `gmail.compose` and `drive.readonly` (restricted) [G7]; `gmail.modify` (restricted) only from a Gmail sign-in with `--labels`: a new Gmail install's setup adds it on a yes to `gmail-labels`, once `GMAIL_LABELS_AT_NEW_SIGN_IN` is on (below), and anyone can add it later |
| Audience | External, In production |

Google classifies a desktop app as a public client, which means the app
cannot keep secrets. Google still issues such an app a client secret,
and lists that secret as optional in the token request [G1]. The Python
libraries send whatever value `PUBLISHED_GOOGLE_CLIENT_SECRET` holds.
That value is public, like the client id, and is not a credential.
Google removed the manual copy-and-paste redirect, which it calls "out
of band" [G1]. Tacitus uses the loopback redirect instead. On a machine
with no browser, the user copies the address that the browser lands on
and pastes it into the terminal. This is the same path that the per-user
flow uses today.

**Verification.** An app that requests sensitive or restricted scopes and is not verified
shows an unverified-app screen before the consent screen. Such an app also stops at 100 new
users in total [G2]. The following apps are exempt: personal use under 100 users, apps in
testing, apps internal to one Workspace or Cloud Identity organization, and apps that an
administrator marks trusted in the Google Admin console [G3]. Verification requires brand
verification, a demonstration video, limits on data use, and a justification for each scope
[G4]. A restricted scope adds an annual security assessment under the App Defense Alliance's
CASA framework, revalidated every year [G5]. A restricted scope also adds the Limited Use
rules: data may be used only for user-facing features, data may be transferred only with the
user's consent for those features, and no human may read the data outside narrow exceptions
[G6]. Workspace's own policy approves email clients and generative AI summaries. That policy
forbids using the data to train any model beyond the user's own [G8]. Tacitus sends mail text
to the user's own Claude account to provide the user's features. The privacy policy must say
so.

**Rollout order.** Calendar needs only the sensitive review. Gmail and Drive need the restricted
review. The client ships once the Calendar review passes. Until the security assessment passes,
Gmail and Drive show the unverified screen and stay within the 100-user cap. A Workspace
institution can mark the app trusted in the Admin console in the meantime [G3].

## Trust statement

- **The published apps hold no data and no secret.** The Entra app has no
  secret at all. The Google desktop client's secret is a public value by
  Google's own description [G1]. The project runs no server. Tokens go
  from Microsoft or Google to the user's machine.
- **A client id is a name, not a credential.** A token needs the user's
  own sign-in (password, multifactor, the tenant's Conditional Access)
  and a consent. PKCE binds each authorization code to the process that
  asked for it [M5] [G1]. The loopback redirect never leaves the machine
  [M4].
- **What the id does allow.** Anyone can start a sign-in with a public
  client's id. Once a tenant consents, a phishing message that gets a
  user to finish a device-code sign-in hands the sender that user's
  tokens for the consented scopes. That is why Microsoft rates the
  device-code flow high risk [M11]. The tenant's answers are assignment
  [M10], a Conditional Access block on the device-code flow [M11], the
  sign-in logs and revocation [M1].
- **Tokens stay on the user's machine,** in the owner-private auth
  directory (`~/.ea/auth/msal_token_cache.json`, `google_token_*.json`),
  owned by the user and unreadable to `ea-bot`. The mail mediator uses
  them on the resident's behalf (security-model.md, Layer 5). There is no
  keychain integration today. The macOS native backend keeps no token at
  all ([macos-native-accounts.md](macos-native-accounts.md)).
- **What an owner of the registration can do.** A new permission needs a
  new consent from each tenant. But whoever owns the registration (the
  project's accounts, or anyone who takes one of them over) can add a
  redirect URI and a client secret without any tenant's consent, since
  neither is a permission. With them, a phishing link that gets a user of
  a consenting tenant to sign in sends that user's authorization code to
  a server the owner chose. The user sees no new prompt for the scopes
  the tenant already granted. So the app is exactly as trustworthy as the
  accounts that own it. The project cannot prove from here that it will
  not widen its reach this way. The owner can also disable the app, which
  stops every install that uses it. Options A, B and C remain the way
  out.
- **What the project does about it.** The registration lives in a
  dedicated tenant that holds nothing else. It has two owners, each with
  phishing-resistant multifactor authentication (a FIDO2 key), and no
  other account with rights over it. An alert on the tenant's audit log
  reaches both owners when anyone adds or changes a credential
  ("Certificates and secrets management") or a redirect URI ("Update
  application"). The publisher is verified, so a look-alike app cannot
  borrow the badge (Maintainer steps).
- **What a tenant does about it.** Assignment required, with the users
  who run the EA assigned [M10], limits who the app can reach. Consent to
  one mode's scopes limits what it can ask for. The sign-in logs and the
  enterprise application's audit history show new sign-ins and changes.
  Revoking the consent stops it for the tenant [M1].
- **Nothing else moves.** The mediator, the buttons, the separate user
  and where data goes (it-request.md, "Where the data goes") are the same
  on every path.

## Coexistence

| Order | Microsoft (`graph_client._client_choice`) | Google (`_client_source`) |
|---|---|---|
| 1 | `GRAPH_CLIENT_ID` set: the user's registration, Option A or B as today | `~/.ea/auth/google_client_secret.json`: the user's own client |
| 2 | `PUBLISHED_GRAPH_CLIENT_ID` set: the Tacitus app (Option D) | `PUBLISHED_GOOGLE_CLIENT_ID` set: the Tacitus client |
| 3 | Neither: the earlier default (Microsoft Graph PowerShell's id); an owner plugin's token source (Option C) answers after the MSAL cache, as today | Neither: the error and the steps in SETUP.md "Google OAuth app" |

- A refresh token belongs to the client that issued it. A cache that holds
  a token from the earlier default, and no token from the published app,
  keeps the earlier default. An install never loses its silent sign-in
  during an upgrade. A Google token file names its own client. Old tokens
  keep refreshing through the client that issued them.
- The published app is never a confidential client. A `GRAPH_CLIENT_SECRET`
  left from Option A is ignored on that path.
- Setup offers the published app first, as choice 0 and the default. The
  registration methods keep their numbers 1 to 4. An install whose
  `~/.ea/.env` records its own registration keeps that method as the
  default. The published choice writes `GRAPH_SCOPES` for the profile into
  the owner-private `~/.ea-private/secrets.env`. It clears
  `GRAPH_CLIENT_ID`, `GRAPH_AUTH_METHOD`, `GRAPH_AUTHORITY` and
  `GRAPH_SCOPES` in `~/.ea/.env`. A tenant in `GRAPH_AUTHORITY` stays when
  the user sets one by hand.
- **Where the published path reads its settings.** `~/.ea/.env` is the
  resident's file. `run-agent.sh` exports its `GRAPH_*` values into the
  owner's processes. For the published app, an owner process takes
  `GRAPH_SCOPES`, `GRAPH_REDIRECT_URI` and `GRAPH_AUTH_METHOD` only from
  `~/.ea-private/secrets.env` (`owner_trust.PRIVATE_SETTING_KEYS`). The
  resident cannot widen the scopes a sign-in asks for, move its redirect to
  a port it listens on, or pick its flow. When those keys are unset in
  `~/.ea-private/secrets.env`, the published defaults apply: the assistant
  mode's scopes, port 8400, the flow by browser. The flows of a registered
  app (Options A and B) still read them from `~/.ea/.env`, as before.
- **The macOS native backend.** Mail and calendars stay native. The
  published app serves only other people's free/busy
  (`availability.provider` `graph`) with `GRAPH_SCOPES=Calendars.ReadBasic`
  in `~/.ea-private/secrets.env`. The administrator can consent to that one
  permission with the link
  `published_apps.py admin-consent-url --profile availability` prints. This
  is the "long-term path" of
  [macos-native-accounts.md](macos-native-accounts.md).
- **Linux, macOS and containers** use the same two ids. A machine with no
  browser signs in with the device code (Microsoft) and the pasted address
  (Google).

## Maintainer steps (one time)

Use a Microsoft account in a work or school tenant that is associated
with the project's CPP partner global account. The tenant must have a
DNS-verified custom domain.

1. In the Entra admin center, go to **App registrations** and select
   **New registration**. Set the name to `Tacitus`. Set the supported
   account types to **Accounts in any organizational directory (Any
   Microsoft Entra ID tenant - Multitenant)**. Set the redirect URI
   platform to **Public client/native (mobile & desktop)** with the value
   `http://localhost`. Register the app.
2. Under **Authentication**, go to the Mobile and desktop applications
   section and add
   `https://login.microsoftonline.com/common/oauth2/nativeclient`. Set
   **Allow public client flows: Yes**. Do not add a Web or SPA platform.
3. **Certificates & secrets:** do not add any.
4. **API permissions:** remove the default `User.Read`. Add Microsoft
   Graph delegated permissions: `openid`, `profile`, `offline_access`,
   `Mail.Read`, `Mail.ReadWrite`, `Mail.Send`, `Calendars.ReadBasic`,
   `Calendars.Read`, `Calendars.ReadWrite`, `MailboxSettings.Read`
   (`published_apps.graph_registered_scopes()`). Do not add application
   permissions.
5. **Branding & properties:** set the name, logo, home page (the
   repository), terms of service and privacy statement URLs, and the
   publisher domain (the verified custom domain). Then select **Add
   Partner ID to verify publisher** and **Verify and save**.
6. Test in a second tenant. Test the admin-consent link. If the
   `nativeclient` redirect is refused in that tenant, set
   `PUBLISHED_GRAPH_CONSENT_REDIRECT` to `http://localhost`. The browser
   then shows a refused connection after consent, which records the
   consent anyway [M9]. Also test a browser sign-in, a device code, and
   the badge on the prompt.
7. Commit the Application (client) ID as `PUBLISHED_GRAPH_CLIENT_ID` in
   `preprocessor/published_apps.py`.
8. Guard the registration with a Trust statement. The tenant holds
   nothing but this app. **Owners** lists exactly two accounts. Each
   account has a FIDO2 key as its only sign-in method and no standing
   admin role beyond the app. Set up an alert rule on the audit log (a
   Log Analytics workspace, or Microsoft Sentinel) that mails both owners
   on `Update application – Certificates and secrets management` and on
   `Update application` events that change a redirect URI. The publisher
   stays verified (step 5).

Use Google, in a Cloud project that the project owns:

1. **APIs & Services, Library:** enable the Google Calendar API, the Gmail API and
   the Google Drive API.
2. **Google Auth Platform, Branding:** set the app name, support email, logo, home
   page, privacy policy and terms. The privacy policy and terms must be on a domain
   verified in Search Console, and that domain must be listed under authorized
   domains. Add a developer contact.
3. **Audience:** select External. Then select **Publish app** (In production). When
   the app is in testing, Google ends refresh tokens after seven days (SETUP.md
   "Google OAuth app").
4. **Data access:** add exactly the scopes the code requests: `calendar`,
   `gmail.send`, `gmail.readonly`, `gmail.compose`, `gmail.modify` (requested only
   with `gmail_client.py setup --labels`), `drive.readonly`. A request for a scope
   outside the list shows the unverified screen [G2]. The justification for
   `gmail.modify`: "Tacitus adds and removes labels the user chose to have it
   manage: it files incoming mail under category labels, moves admissions inquiries
   to one label and archives a mailing-list digest after posting its summary to the
   user. It never deletes or trashes mail; sending stays on gmail.send behind the
   user's click."
5. **Clients, Create client, Desktop app** (`Tacitus desktop`); download the JSON.
6. **Verification Center:** submit for the sensitive scopes. Then submit for the
   restricted ones with the CASA assessment, which must be renewed each year [G5].
7. Try a sign-in and a token refresh with `PUBLISHED_GOOGLE_CLIENT_SECRET` empty,
   because Google lists the secret as optional [G1]. If Google refuses, commit the
   secret too. Then `tests/secrets_lint.sh` needs `preprocessor/published_apps.py`
   exempted from its Google client-secret pattern. GitHub's secret scanning
   recognises Google OAuth client secrets, blocks the push under push protection
   and reports them to Google as a partner [G9]. Bypass the block by marking the
   value as public.
8. Commit `PUBLISHED_GOOGLE_CLIENT_ID` (and the secret, if step 7 requires it).
9. Once the restricted-scope review approves `gmail.modify` for the client, set
   `GMAIL_LABELS_AT_NEW_SIGN_IN = True` in `preprocessor/published_apps.py`. From
   then on, a new Gmail install that signs in through the Tacitus client is asked
   `gmail-labels` at setup. A yes to that prompt asks for the scope on the same
   consent screen as the rest. An install that has already signed in is not asked,
   and its token is not widened. Until the review approves, only installs with
   their own Google client are asked. Run
   `python3 preprocessor/published_apps.py gmail-labels` to see which applies.

After the commit, run
`python3 -m pytest -q tests/test_published_oauth.py`. This test covers
both states. The doctor of an install with no registration reports the
Tacitus app. The project takes on these responsibilities: both
registrations, Google's yearly reassessment, a privacy policy, keeping
the consent screen's scopes equal to the code's, and administrators'
consent questions.

## Sources

- [M1] Convert a single-tenant app to multitenant (authorities, consent, service principal, revocation): https://learn.microsoft.com/en-us/entra/identity-platform/howto-convert-app-to-be-multi-tenant
- [M2] Microsoft Graph `calendar: getSchedule`, permissions (least privilege `Calendars.ReadBasic`; personal accounts not supported): https://learn.microsoft.com/en-us/graph/api/calendar-getschedule
- [M3] Configure desktop apps (redirect `http://localhost` for the system browser; "Allow public client flows" for the device-code flow): https://learn.microsoft.com/en-us/entra/identity-platform/scenario-desktop-app-configuration
- [M4] Redirect URI restrictions, localhost exceptions (http allowed; the port ignored): https://learn.microsoft.com/en-us/entra/identity-platform/reply-url
- [M5] MSAL Python, acquiring tokens (public clients cannot store a secret; PKCE; `http://localhost`; device code): https://learn.microsoft.com/en-us/entra/msal/python/getting-started/acquiring-tokens
- [M6] Consent experience (the prompt, "Unverified", the admin's checkbox, admin approval, static permissions a superset of dynamic ones): https://learn.microsoft.com/en-us/entra/identity-platform/application-consent-experience
- [M7] Microsoft Graph permissions reference (descriptions; admin consent not required for the delegated Mail, Calendars and MailboxSettings permissions): https://learn.microsoft.com/en-us/graph/permissions-reference
- [M8] Configure how users consent to applications (the verified-publisher recommendation; built-in policies): https://learn.microsoft.com/en-us/entra/identity/enterprise-apps/configure-user-consent
- [M9] Admin consent protocols (the v2 `/adminconsent` endpoint; `organizations`; a registered redirect): https://learn.microsoft.com/en-us/entra/identity-platform/v2-admin-consent
- [M10] Restrict an app to a set of users ("Assignment required?"): https://learn.microsoft.com/en-us/entra/identity-platform/howto-restrict-your-app-to-a-set-of-users
- [M11] Authentication flows in Conditional Access (device-code flow: high risk, block where possible): https://learn.microsoft.com/en-us/entra/identity/conditional-access/concept-authentication-flows
- [M12] Publisher verification overview (requirements, Partner One ID, the November 2020 step-up consent rule): https://learn.microsoft.com/en-us/entra/identity-platform/publisher-verification-overview
- [M13] Mark an app as publisher verified (the steps): https://learn.microsoft.com/en-us/entra/identity-platform/mark-app-as-publisher-verified
- [G1] Google, OAuth 2.0 for iOS and desktop apps (public clients; client secret optional; loopback; PKCE S256; out-of-band removed): https://developers.google.com/identity/protocols/oauth2/native-app
- [G2] Google Cloud, unverified apps (the screen; 100 new users in total): https://support.google.com/cloud/answer/7454865
- [G3] Google Cloud, when verification is not needed: https://support.google.com/cloud/answer/13464323
- [G4] Google Cloud, verification requirements (sensitive and restricted scopes): https://support.google.com/cloud/answer/13464321
- [G5] Google Cloud, security assessment (annual, CASA): https://support.google.com/cloud/answer/13465431
- [G6] Google API Services User Data Policy (Limited Use): https://developers.google.com/terms/api-services-user-data-policy
- [G7] Google Cloud, restricted scopes (the Gmail list): https://support.google.com/cloud/answer/13464325
- [G8] Google Workspace API user data and developer policy (approved Gmail uses; AI and ML training): https://developers.google.com/workspace/workspace-api-user-data-developer-policy
- [G9] GitHub, supported secret scanning patterns (Google OAuth client id and secret: partner, push protection): https://docs.github.com/en/code-security/secret-scanning/introduction/supported-secret-scanning-patterns

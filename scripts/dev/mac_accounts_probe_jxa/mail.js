// mail.js: the Mail half of scripts/dev/mac_accounts_probe.py (issue #520).
//
// READS ONLY. It sends Mail no command that changes anything: no send,
// reply, forward, move, delete, save, make or flag, and it sets no
// property of any object (the file holds no assignment to a dotted name;
// tests/test_mac_accounts_probe.py checks both). It never launches Mail.
//
// What it prints is JSON with counts, yes/no answers, timings, the exact
// text of each error, and one row per message read: its date and the hour
// it arrived in, its sender as x@<domain type>, the length of its subject,
// which threading headers it carries, its read state and its mailbox's
// role. Each account's own addresses are written as x@<domain type> too. No
// address, name, subject, body or minute of arrival leaves this script,
// with two exceptions the person asks for: "samples" adds up to three
// samples per account, each subject cut to three characters, and "personal"
// adds the real account names, addresses, senders, subjects and mailbox
// names and each message's time to the minute, for the person's own screen.
//
//     osascript -l JavaScript mail.js '{"step": "status"}'
//     osascript -l JavaScript mail.js '{"step": "read", "samples": false}'
//
// More keys of "read": "account" (a number from 1) reads the mailboxes and
// messages of that account alone and only lists the others; "ask": false
// sends Mail no Apple event while the Automation permission was never
// answered, so no prompt shows; "bodies": true also reads each message's
// text and raw source (slow on a large message; off unless asked).
//
// "status" sends Mail no Apple event: it asks macOS whether this process
// may automate Mail (AEDeterminePermissionToAutomateTarget, no prompt).
// "read" sends the first Apple event, which shows the Automation prompt
// when it was never answered, then reads each account.

'use strict';

const NEWEST = 10;                 // messages read per inbox
const BULK_CAP = 20000;            // inbox size up to which every date is read at once
const SAMPLES = 3;
const MAILBOX_DEPTH = 4;
// Role mailboxes by the names Mail shows for each kind of account. Only a
// name from this list is ever printed, never a mailbox's own name.
const ROLE_NAMES = {
  inbox: ['INBOX', 'Inbox'],
  sent: ['Sent Items', 'Sent Messages', 'Sent Mail', 'Sent', '[Gmail]/Sent Mail'],
  drafts: ['Drafts', '[Gmail]/Drafts'],
  archive: ['Archive', 'All Mail', '[Gmail]/All Mail'],
  trash: ['Deleted Items', 'Deleted Messages', 'Trash', 'Bin', '[Gmail]/Trash', '[Gmail]/Bin'],
};
const HEADER_NAMES = ['message-id', 'references', 'in-reply-to', 'thread-index', 'thread-topic',
                      'list-id', 'list-unsubscribe'];
// Names a conversation or thread id could have on a message. Mail's
// dictionary lists none; each is asked once, on one message, to be sure.
const THREAD_PROPERTIES = ['conversationId', 'conversation', 'threadId', 'thread'];
const WEBMAIL = ['gmail.com', 'googlemail.com', 'outlook.com', 'hotmail.com', 'live.com', 'msn.com',
                 'icloud.com', 'me.com', 'mac.com', 'yahoo.com', 'aol.com', 'proton.me',
                 'protonmail.com', 'fastmail.com'];
const AUTOMATION_STATES = {'0': 'allowed', '-1744': 'not asked yet', '-1743': 'refused',
                           '-600': 'Mail is not running', '-1712': 'timed out'};

function seconds(t0) {
  return Math.round((Date.now() - t0) / 10) / 100;
}

function errorText(e) {
  const text = (e && e.message !== undefined) ? String(e.message) : String(e);
  const number = (e && e.errorNumber !== undefined) ? e.errorNumber : null;
  return {text: text, number: number};
}

function attempt(read) {
  try {
    return {ok: true, value: read()};
  } catch (e) {
    return {ok: false, error: errorText(e)};
  }
}

function filled(value) {
  if (value === null || value === undefined) return false;
  if (typeof value === 'string') return value.trim() !== '';
  if (Array.isArray(value)) return value.length > 0;
  return true;
}

function cut3(text) {
  return String(text || '').slice(0, 3);
}

function domainType(domain) {
  const d = String(domain || '').trim().toLowerCase().replace(/\.$/, '');
  if (d === '') return 'none';
  if (WEBMAIL.indexOf(d) >= 0) return 'webmail';
  if (/(^|\.)edu$/.test(d) || /\.edu\.[a-z]{2}$/.test(d) || /\.ac\.[a-z]{2}$/.test(d)) return 'edu';
  if (/(^|\.)(gov|mil)$/.test(d) || /\.gov\.[a-z]{2}$/.test(d)) return 'gov';
  const tld = d.split('.').pop();
  if (['com', 'org', 'net'].indexOf(tld) >= 0) return tld;
  return 'other';
}

function maskAddress(text) {
  const m = /[A-Za-z0-9._%+'-]+@([A-Za-z0-9.-]+)/.exec(String(text || ''));
  return m ? 'x@' + domainType(m[1]) : 'x@none';
}

// The kind of account, from its type and server name, both read here and
// never printed.
function accountKind(type, server) {
  const t = String(type || '').toLowerCase();
  const s = String(server || '').toLowerCase();
  if (t.indexOf('icloud') >= 0 || /(^|\.)mail\.me\.com$/.test(s)) return 'iCloud';
  if (t.indexOf('ews') >= 0 || t.indexOf('exchange') >= 0 ||
      /office365\.com$|outlook\.com$|exchange/.test(s)) return 'Exchange';
  if (/gmail|google/.test(s)) return 'Google';
  if (t === 'pop') return 'POP';
  if (t === 'imap') return 'other IMAP';
  return 'other';
}

// Counts of yes, readable and the first error, per field.
function tally() {
  return {readable: 0, yes: 0, of: 0, error: null};
}

function count(t, read) {
  const r = attempt(read);
  t['of'] += 1;
  if (r.ok) {
    t['readable'] += 1;
    if (filled(r.value) && r.value !== false) t['yes'] += 1;
  } else if (t['error'] === null) {
    t['error'] = r.error;
  }
  return r.ok ? r.value : null;
}

function automationState() {
  // AEDeterminePermissionToAutomateTarget with askUserIfNeeded false asks
  // macOS for the Automation state and shows no prompt.
  try {
    ObjC.import('CoreServices');
    const target = $.NSAppleEventDescriptor.descriptorWithBundleIdentifier('com.apple.mail');
    // Bound every time: CoreServices's own binding types the first argument
    // as an AEAddressDesc, and the bridge refuses target.aeDesc there with
    // "Ref has incompatible type" (the test Mac, macOS 26).
    ObjC.bindFunction('AEDeterminePermissionToAutomateTarget',
                      ['int', ['void *', 'unsigned int', 'unsigned int', 'bool']]);
    const typeWildCard = 0x2A2A2A2A;   // '****': any event class and id
    const code = Number($.AEDeterminePermissionToAutomateTarget(target.aeDesc, typeWildCard,
                                                                 typeWildCard, false));
    return {code: code, state: AUTOMATION_STATES[String(code)] || 'unknown'};
  } catch (e) {
    return {error: errorText(e)};
  }
}

function statusStep() {
  const Mail = Application('Mail');
  const running = attempt(() => Mail.running());
  return {step: 'status', running: running, automation: automationState()};
}

function mailboxPaths(container, prefix, depth, out) {
  const children = attempt(() => container.mailboxes());
  if (!children.ok) return children.error;
  children.value.forEach(child => {
    const name = attempt(() => child.name());
    const path = name.ok ? (prefix ? prefix + '/' + name.value : String(name.value)) : '';
    if (path && out.indexOf(path) < 0) {
      out.push(path);
      if (depth > 0) mailboxPaths(child, path, depth - 1, out);
    }
  });
  return null;
}

function findRole(paths, role) {
  const wanted = ROLE_NAMES[role];
  for (let i = 0; i < wanted.length; i++) {
    const w = wanted[i].toLowerCase();
    for (let j = 0; j < paths.length; j++) {
      const p = paths[j].toLowerCase();
      if (p === w || p.split('/').pop() === w) return {found: true, name: wanted[i], path: paths[j]};
    }
  }
  return {found: false};
}

function newestIndexes(dates, n) {
  const idx = [];
  for (let i = 0; i < dates.length; i++) idx.push(i);
  idx.sort((a, b) => new Date(dates[b]).getTime() - new Date(dates[a]).getTime());
  return idx.slice(0, n);
}

function newestFirst(dates) {
  for (let i = 1; i < dates.length; i++) {
    if (new Date(dates[i]).getTime() > new Date(dates[i - 1]).getTime()) return false;
  }
  return true;
}

function headerFlags(all) {
  const out = {};
  HEADER_NAMES.forEach(h => {
    out[h] = new RegExp('^' + h + ':', 'im').test(String(all || ''));
  });
  return out;
}

// Which of THREAD_PROPERTIES a message answers with a value.
function threadProperties(m) {
  const out = {};
  THREAD_PROPERTIES.forEach(name => {
    const r = attempt(() => m[name]());
    out[name] = r.ok && filled(r.value);
  });
  return out;
}

function minute(date) {
  const t = new Date(date).getTime();
  return isNaN(t) ? null : new Date(t).toISOString().slice(0, 16) + 'Z';
}

// The date and the hour a time falls in (2026-01-31T09Z): the order of the
// messages and their spread stay readable, the minute does not.
function hour(date) {
  const t = new Date(date).getTime();
  return isNaN(t) ? null : new Date(t).toISOString().slice(0, 13) + 'Z';
}

function messagesReport(box, opts) {
  const r = {};
  const total = attempt(() => box.messages.length);
  r['count'] = total.ok ? total.value : null;
  if (!total.ok) {
    r['error'] = total.error;
    return r;
  }
  let picks = [];
  if (total.value <= BULK_CAP) {
    const t0 = Date.now();
    const dates = attempt(() => box.messages.dateReceived());
    r['all_dates_seconds'] = seconds(t0);
    if (dates.ok) {
      picks = newestIndexes(dates.value, NEWEST);
      r['newest_first_in_mail_order'] = newestFirst(dates.value);
    } else {
      r['all_dates_error'] = dates.error;
    }
  } else {
    r['all_dates_skipped'] = 'more than ' + BULK_CAP + ' messages';
  }
  if (picks.length === 0) {
    for (let i = 0; i < Math.min(NEWEST, total.value); i++) picks.push(i);
    r['picked_by'] = 'position in Mail';
  } else {
    r['picked_by'] = 'date received';
  }
  const f = {};
  ['message_id', 'date_received', 'date_sent', 'sender', 'to', 'cc', 'read_flag', 'flagged',
   'attachments', 'body', 'all_headers', 'source', 'mailbox', 'size', 'mail_id'].forEach(k => {
    f[k] = tally();
  });
  const headers = {};
  HEADER_NAMES.forEach(h => {
    headers[h] = 0;
  });
  const samples = [];
  const rows = [];
  const readBefore = [];
  let firstId = null;
  let angle = null;
  const t0 = Date.now();
  let bodySeconds = 0;
  picks.forEach((i, n) => {
    const m = box.messages[i];
    const before = attempt(() => m.readStatus());
    readBefore.push(before.ok ? before.value : null);
    if (n === 0) r['thread_properties'] = threadProperties(m);
    const id = count(f['message_id'], () => m.messageId());
    if (filled(id) && firstId === null) {
      firstId = id;
      angle = /^<.*>$/.test(String(id).trim());
    }
    const received = count(f['date_received'], () => m.dateReceived());
    count(f['date_sent'], () => m.dateSent());
    const sender = count(f['sender'], () => m.sender());
    count(f['to'], () => m.toRecipients.address());
    count(f['cc'], () => m.ccRecipients.address());
    count(f['read_flag'], () => typeof m.readStatus() === 'boolean');
    count(f['flagged'], () => typeof m.flaggedStatus() === 'boolean');
    count(f['attachments'], () => m.mailAttachments.length > 0);
    if (opts.bodies) {
      const b0 = Date.now();
      count(f['body'], () => m.content());
      bodySeconds += (Date.now() - b0) / 1000;
    }
    const all = count(f['all_headers'], () => m.allHeaders());
    const flags = headerFlags(all);
    HEADER_NAMES.forEach(h => {
      if (flags[h]) headers[h] += 1;
    });
    if (opts.bodies) count(f['source'], () => m.source());
    const boxName = count(f['mailbox'], () => m.mailbox().name());
    count(f['size'], () => m.messageSize());
    count(f['mail_id'], () => m.id());
    const subject = attempt(() => m.subject());
    const row = {received: opts.personal ? minute(received) : hour(received),
                 from: maskAddress(sender),
                 subject_chars: subject.ok ? String(subject.value || '').length : null,
                 message_id: filled(id), references: flags['references'],
                 in_reply_to: flags['in-reply-to'], thread_index: flags['thread-index'],
                 read: before.ok ? Boolean(before.value) : null, mailbox_role: 'inbox'};
    if (opts.personal) {
      row['personal'] = {from: String(sender || ''), subject: subject.ok ? String(subject.value || '') : '',
                         mailbox: String(boxName || ''), message_id: String(id || '')};
    }
    rows.push(row);
    if (opts.samples && n < SAMPLES) {
      samples.push({subject: subject.ok ? cut3(subject.value) : '',
                    from: maskAddress(sender)});
    }
  });
  // The read state again, after every read above: a read must not change it.
  let unchanged = 0;
  picks.forEach((i, n) => {
    const after = attempt(() => box.messages[i].readStatus());
    if (after.ok && after.value === readBefore[n]) unchanged += 1;
  });
  r['read_state_unchanged'] = unchanged;
  r['bodies_read'] = Boolean(opts.bodies);
  r['rows'] = rows;
  r['newest_seconds'] = seconds(t0);
  r['body_seconds'] = Math.round(bodySeconds * 100) / 100;
  r['read'] = picks.length;
  r['fields'] = f;
  r['headers'] = headers;
  r['message_id_angle_brackets'] = angle;
  if (firstId !== null) {
    const l0 = Date.now();
    const hit = attempt(() => box.messages.whose({messageId: firstId})().length);
    r['lookup'] = hit.ok ? {found: hit.value > 0, seconds: seconds(l0)}
                         : {error: hit.error, seconds: seconds(l0)};
  }
  if (opts.samples) r['samples'] = samples;
  return r;
}

function accountReport(acct, opts, listedOnly) {
  const r = {};
  const own = attempt(() => acct.emailAddresses());
  const ownList = own.ok && Array.isArray(own.value) ? own.value : [];
  r['addresses'] = ownList.map(maskAddress);
  if (opts.personal) {
    const name = attempt(() => acct.name());
    r['personal'] = {name: name.ok ? String(name.value) : '', addresses: ownList.map(String)};
  }
  const type = attempt(() => String(acct.accountType()));
  const server = attempt(() => acct.serverName());
  r['type'] = type.ok ? type.value : null;
  r['kind'] = accountKind(type.ok ? type.value : '', server.ok ? server.value : '');
  const enabled = attempt(() => acct.enabled());
  r['enabled'] = enabled.ok ? enabled.value : null;
  if (listedOnly) {
    r['listed_only'] = true;
    return r;
  }
  const paths = [];
  const t0 = Date.now();
  const listError = mailboxPaths(acct, '', MAILBOX_DEPTH, paths);
  r['mailboxes'] = paths.length;
  r['mailboxes_seconds'] = seconds(t0);
  if (listError) r['mailboxes_error'] = listError;
  const roles = {};
  Object.keys(ROLE_NAMES).forEach(role => {
    const hit = findRole(paths, role);
    roles[role] = hit.found ? hit.name : null;
  });
  r['roles'] = roles;
  const inbox = findRole(paths, 'inbox');
  if (!inbox.found) {
    r['inbox'] = {readable: false, error: {text: 'no mailbox named INBOX or Inbox', number: null}};
    return r;
  }
  const box = attempt(() => acct.mailboxes.byName(inbox.path));
  if (!box.ok) {
    r['inbox'] = {readable: false, error: box.error};
    return r;
  }
  const report = messagesReport(box.value, opts);
  report['readable'] = report['count'] !== null;
  r['inbox'] = report;
  return r;
}

function readStep(opts) {
  const out = {step: 'read'};
  const Mail = Application('Mail');
  const running = attempt(() => Mail.running());
  out['running'] = running;
  if (!running.ok || running.value !== true) {
    out['skipped'] = 'Mail is not running: open Mail, then run the probe again';
    return out;
  }
  out['automation_before'] = automationState();
  // With no prompt allowed, an Apple event goes to Mail only when macOS
  // says outright that it is allowed (0). Never answered (-1744), any other
  // code and a check that could not run all stop here: each could prompt.
  if (opts.ask === false && out['automation_before'].code !== 0) {
    const before = out['automation_before'];
    const why = before.code === -1744 ? 'the Automation permission for Mail was never answered'
      : typeof before.code === 'number' && before.code === before.code
        ? 'the Automation permission for Mail is not "allowed" (' + before.state + ', ' + before.code + ')'
        : 'the Automation permission for Mail could not be checked' +
          (before.error ? ' (' + String(before.error.text || before.error) + ')' : '');
    out['skipped'] = why + ', and this run raises no prompt: run it in Terminal on the Mac, ' +
                     'or with --allow-prompts';
    return out;
  }
  const t0 = Date.now();
  const accounts = attempt(() => Mail.accounts());
  out['first_event'] = accounts.ok ? {allowed: true, seconds: seconds(t0)}
                                   : {allowed: false, seconds: seconds(t0), error: accounts.error};
  out['automation_after'] = automationState();
  if (!accounts.ok) return out;
  const version = attempt(() => Mail.version());
  out['mail_version'] = version.ok ? String(version.value) : null;
  const only = Number(opts.account) > 0 ? Number(opts.account) : null;
  out['account_chosen'] = only;
  out['accounts'] = accounts.value.map((a, i) => accountReport(a, opts, only !== null && only !== i + 1));
  return out;
}

function run(argv) {
  let opts = {};
  try {
    opts = JSON.parse((argv && argv[0]) || '{}');
  } catch (e) {
    return JSON.stringify({error: errorText(e)});
  }
  try {
    return JSON.stringify(opts.step === 'status' ? statusStep() : readStep(opts));
  } catch (e) {
    return JSON.stringify({step: opts.step || 'read', error: errorText(e)});
  }
}

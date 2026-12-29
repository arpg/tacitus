// mail.js: the Mail.app half of the macOS helper (docs/macos-native-accounts.md).
//
// build-app.sh puts this text inside the program, which runs it with
// `osascript -l JavaScript -e <this text>`, one request on stdin,
// {"verb": ..., "args": {...}, "mail_running": ...}, and reads the answer from stdout:
// {"ok": true, "result": {...}} or {"ok": false, "error": {"code", "message"}}.
// The request and every value read from mail are data only: nothing here
// builds script source from them, and no verb runs a shell.
//
// It only reads. No function here saves, sends, moves, marks or deletes.
//
// Mail has no public framework; JavaScript for Automation drives its
// scripting dictionary through the Automation permission the helper holds.
// Lines marked VERIFY rely on dictionary behaviour that the Mac test list in
// the design document checks first.

ObjC.import('Foundation');

const Mail = Application('Mail');

function readStdin() {
  const data = $.NSFileHandle.fileHandleWithStandardInput.readDataToEndOfFile;
  return $.NSString.alloc.initWithDataEncoding(data, $.NSUTF8StringEncoding).js;
}

function fail(code, message) {
  const e = new Error(message);
  e.helperCode = code;
  return e;
}

// The Apple event errors that say something about the read itself: Mail gave
// no answer in time, macOS refused the event, the object asked for is gone.
const TIMED_OUT = -1712;
const REFUSED_EVENT = -1743;
const GONE = [-1728, -1719];

function unanswered(e) {
  return e.errorNumber === TIMED_OUT || e.errorNumber === REFUSED_EVENT;
}

// One detail of a message that may be missing. A list of messages is never
// read through this: a read that fails is not an empty mailbox.
function safe(read, fallback) {
  try {
    const value = read();
    return value === undefined || value === null ? fallback : value;
  } catch (e) {
    if (unanswered(e)) throw e;
    return fallback;
  }
}

function iso(date) {
  return date ? new Date(date).toISOString() : '';
}

function bare(messageId) {
  return String(messageId || '').trim().replace(/^</, '').replace(/>$/, '').trim();
}

// ── accounts and mailboxes ──────────────────────────────────────────

function account(name) {
  const hits = Mail.accounts.whose({name: name})();
  if (hits.length === 0) throw fail('not-found', 'no Mail account named ' + name);
  return hits[0];
}

function mailbox(acct, name) {
  // VERIFY: a nested mailbox is named by its path ("Parent/Child").
  const box = acct.mailboxes.byName(name);
  try {
    box.name();
  } catch (e) {
    if (unanswered(e)) throw e;
    throw fail('not-found', 'no mailbox ' + name + ' in ' + acct.name());
  }
  return box;
}

function boxesOf(list) {
  if (!list || list.length === 0) throw fail('bad-request', 'the request names no mailbox');
  return list.map(b => ({account: b.account, mailbox: b.mailbox,
                         box: mailbox(account(b.account), b.mailbox)}));
}

// The names below `box`, an account first and then its mailboxes. An account
// that does not answer is an error; a mailbox may have none below it.
function mailboxNames(box, prefix, depth, out) {
  (prefix ? safe(() => box.mailboxes(), []) : box.mailboxes()).forEach(child => {
    const name = prefix ? prefix + '/' + child.name() : child.name();
    out.push(name);
    if (depth > 0) mailboxNames(child, name, depth - 1, out);
  });
  return out;
}

// ── message records ─────────────────────────────────────────────────

function headerMap(raw) {
  // Unfold continuation lines, then keep the threading headers.
  const text = String(raw || '').replace(/\r?\n[ \t]+/g, ' ');
  const out = {'in-reply-to': '', 'references': ''};
  text.split(/\r?\n/).forEach(line => {
    const i = line.indexOf(':');
    if (i <= 0) return;
    const name = line.slice(0, i).trim().toLowerCase();
    if (name in out && !out[name]) out[name] = line.slice(i + 1).trim();
  });
  return out;
}

function address(r) {
  return {name: safe(() => r.name(), ''), address: safe(() => r.address(), '')};
}

// True for a message that is not in its mailbox any more.
function hasLeft(m) {
  try {
    m.messageId();
    return false;
  } catch (e) {
    return GONE.includes(e.errorNumber);
  }
}

// One message, or null when it has left its mailbox since it was listed. What
// says which message it is, who wrote it to whom, when, and in which thread is
// read last and without safe(): a blank there would put the message in another
// thread or at the end of the list.
function record(m, acctName, boxName, full) {
  const rec = {
    account: acctName,
    mailbox: boxName,
    local_id: safe(() => m.id(), 0),
    read: safe(() => m.readStatus(), false),
    flagged: safe(() => m.flaggedStatus(), false),
    attachments: safe(() => m.mailAttachments().map(a => ({
      name: safe(() => a.name(), ''),
      mime: safe(() => a.mimeType(), ''),
      size: safe(() => a.fileSize(), 0),
      downloaded: safe(() => a.downloaded(), false),
    })), []),
  };
  if (full) rec.content = String(safe(() => m.content(), ''));
  try {
    rec.message_id = bare(m.messageId());
    rec.subject = m.subject() || '';
    rec.sender = m.sender() || '';
    rec.to = (m.toRecipients() || []).map(address);
    rec.cc = (m.ccRecipients() || []).map(address);
    rec.bcc = (m.bccRecipients() || []).map(address);
    rec.date_received = iso(m.dateReceived());
    rec.date_sent = iso(m.dateSent());
    rec.headers = headerMap(m.allHeaders());
  } catch (e) {
    if (GONE.includes(e.errorNumber) && hasLeft(m)) return null;
    throw e;
  }
  return rec;
}

// The records of the messages a read has found, each {m, account, mailbox}.
// One that has left since then is not in them. When not one is still there,
// Mail does not answer for its own messages, which is no empty mailbox.
function records(found, full) {
  const out = found.map(f => record(f.m, f.account, f.mailbox, full)).filter(rec => rec !== null);
  if (found.length > 0 && out.length === 0) throw fail('internal', 'Mail found messages and then gave none of them');
  return out;
}

// Every message of a collection with the properties named, one Apple event
// for each property. A read that fails ends the request. Mail can take in or
// lose a message between two of the events, so lists of different lengths are
// read once more.
function bulk(collection, names) {
  for (let tries = 0; tries < 2; tries++) {
    const columns = names.map(name => collection[name]());
    if (columns.every(c => c.length === columns[0].length)) {
      return columns[0].map((_, i) => {
        const row = {};
        names.forEach((name, n) => { row[name] = columns[n][i]; });
        return row;
      });
    }
  }
  throw fail('internal', 'the mailbox changed while it was read');
}

// The newest `top` rows of a bulk read that has the dates.
function newest(rows, top) {
  const time = row => (row.dateReceived ? new Date(row.dateReceived).getTime() : 0);
  const order = rows.map(row => ({row: row, t: time(row)})).sort((a, b) => b.t - a.t);
  const kept = top ? order.slice(0, top) : order;
  return {rows: kept.map(o => o.row), more: kept.length < order.length};
}

function since(args) {
  return args.since ? new Date(args.since) : null;
}

// ── verbs ───────────────────────────────────────────────────────────

function mailStatus(args) {
  const running = Mail.running();
  if (!running) return {running: false, accounts: []};
  return {
    running: true,
    accounts: Mail.accounts().map(a => ({
      name: a.name(),
      enabled: safe(() => a.enabled(), true),
      addresses: safe(() => a.emailAddresses(), []),
      kind: String(safe(() => a.accountType(), 'unknown')),
    })),
  };
}

function listMailboxes(args) {
  return {mailboxes: mailboxNames(account(args.account), '', 3, []).sort()};
}

function listMessages(args) {
  const detail = args.detail === undefined ? 'full' : args.detail;
  if (detail !== 'full' && detail !== 'ids') throw fail('bad-request', 'list-messages has no detail ' + detail);
  const acct = account(args.account);
  const box = mailbox(acct, args.mailbox);
  const from = since(args);
  const collection = from ? box.messages.whose({dateReceived: {_greaterThan: from}}) : box.messages;
  if (detail === 'ids') {
    // Nothing here is read message by message, so a large mailbox fits.
    const all = newest(bulk(collection, ['id', 'messageId', 'dateReceived', 'readStatus', 'flaggedStatus']),
                       args.top || 0);
    return {
      messages: all.rows.map(row => ({
        account: args.account, mailbox: args.mailbox, local_id: row.id, message_id: bare(row.messageId),
        date_received: iso(row.dateReceived), read: !!row.readStatus, flagged: !!row.flaggedStatus,
      })),
      has_more: all.more,
    };
  }
  const pick = newest(bulk(collection, ['id', 'dateReceived']), args.top || 0);
  // The body costs one read per message, so it comes only when asked for.
  const withBody = !!args.preview;
  return {
    // VERIFY: Mail's message element takes the by-id reference form.
    messages: records(pick.rows.map(row => (
      {m: box.messages.byId(row.id), account: args.account, mailbox: args.mailbox})), withBody),
    has_more: pick.more,
  };
}

function searchMessages(args) {
  const q = String(args.query || '');
  if (!q) throw fail('bad-request', 'search-messages needs a query');
  const from = since(args);
  const hits = [];
  boxesOf(args.mailboxes).forEach(b => {
    const any = [{subject: {_contains: q}}, {sender: {_contains: q}}];
    if (args.body) any.push({content: {_contains: q}});
    let test = {_or: any};
    if (from) test = {_and: [{dateReceived: {_greaterThan: from}}, test]};
    bulk(b.box.messages.whose(test), ['id', 'dateReceived'])
      .forEach(row => hits.push({b: b, id: row.id, dateReceived: row.dateReceived}));
  });
  const pick = newest(hits, args.top || 25);
  return {
    messages: records(pick.rows.map(h => (
      {m: h.b.box.messages.byId(h.id), account: h.b.account, mailbox: h.b.mailbox})), !!args.preview),
    has_more: pick.more,
  };
}

// The message with that Message-ID, from the first mailbox named that holds
// it, or null when none does. The sender writes the Message-ID, so every
// mailbox is read: copies that agree on sender, sent date and subject (Gmail's
// Inbox and All Mail) are one message, and others make it ambiguous.
function findIn(list, messageId) {
  const id = bare(messageId);
  if (!id) throw fail('bad-request', 'get-message needs a Message-ID');
  const found = [];
  boxesOf(list).forEach(b => {
    b.box.messages.whose({messageId: id})().forEach(m => found.push({m: m, account: b.account, mailbox: b.mailbox}));
  });
  if (found.length === 0) return null;
  const said = found.length < 2 ? [] :
    found.map(f => JSON.stringify([f.m.sender(), iso(f.m.dateSent()), f.m.subject()]));
  return {first: found[0], ambiguous: said.some(s => s !== said[0])};
}

// `message` is null when every mailbox named was read and none holds it. A
// mailbox that is not there is the error not-found.
function getMessage(args) {
  const hit = findIn(args.mailboxes, args.message_id);
  if (!hit) return {message: null};
  const out = {message: records([hit.first], args.full !== false)[0]};
  if (hit.ambiguous) out.ambiguous = true;
  return out;
}

// Every message whose headers name the thread's root Message-ID (its own
// Message-ID, In-Reply-To or References). The Python side keeps the ones
// whose own root is that id.
function findThread(args) {
  const root = bare(args.root);
  if (!root) throw fail('bad-request', 'find-thread needs a root');
  const from = since(args);
  const out = [];
  boxesOf(args.mailboxes).forEach(b => {
    let test = {allHeaders: {_contains: root}};
    if (from) test = {_and: [{dateReceived: {_greaterThan: from}}, test]};
    b.box.messages.whose(test)().forEach(m => out.push({m: m, account: b.account, mailbox: b.mailbox}));
  });
  return {messages: records(out, true)};
}

const VERBS = {
  'mail-status': mailStatus,
  'list-mailboxes': listMailboxes,
  'list-messages': listMessages,
  'search-messages': searchMessages,
  'get-message': getMessage,
  'find-thread': findThread,
};

// The protocol's verbs that change mail or send it. This version has none.
const REFUSED = ['save-draft', 'delete-draft', 'send-message', 'move-message', 'set-flags'];

function run(argv) {
  let request;
  try {
    request = JSON.parse(readStdin());
  } catch (e) {
    return JSON.stringify({ok: false, error: {code: 'bad-request', message: 'the request is not JSON'}});
  }
  if (REFUSED.includes(request.verb)) {
    return JSON.stringify({ok: false, error: {code: 'permission-denied',
                                              message: 'this version of the helper only reads'}});
  }
  const verb = Object.prototype.hasOwnProperty.call(VERBS, request.verb) ? VERBS[request.verb] : null;
  if (!verb) {
    return JSON.stringify({ok: false, error: {code: 'unknown-verb', message: 'unknown verb ' + request.verb}});
  }
  try {
    // The helper has looked at the permission only where Mail ran. In a Mail
    // that started since then, a read would put up the prompt.
    if (request.mail_running === false || !Mail.running()) {
      if (request.verb !== 'mail-status') throw fail('mail-not-running', 'Mail is not running');
      return JSON.stringify({ok: true, result: {running: false, accounts: []}});
    }
    return JSON.stringify({ok: true, result: verb(request.args || {})});
  } catch (e) {
    let code = e.helperCode || 'internal';
    if (e.errorNumber === REFUSED_EVENT) code = 'permission-denied';
    if (e.errorNumber === TIMED_OUT) code = 'timeout';
    return JSON.stringify({ok: false, error: {code: code, message: String(e.message || e)}});
  }
}

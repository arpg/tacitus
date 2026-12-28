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

function safe(read, fallback) {
  try {
    const value = read();
    return value === undefined || value === null ? fallback : value;
  } catch (e) {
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
    throw fail('not-found', 'no mailbox ' + name + ' in ' + acct.name());
  }
  return box;
}

function boxesOf(list) {
  return (list || []).map(b => ({account: b.account, mailbox: b.mailbox,
                                 box: mailbox(account(b.account), b.mailbox)}));
}

function mailboxNames(box, prefix, depth, out) {
  safe(() => box.mailboxes(), []).forEach(child => {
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

function record(m, acctName, boxName, full) {
  const rec = {
    account: acctName,
    mailbox: boxName,
    local_id: safe(() => m.id(), 0),
    message_id: bare(safe(() => m.messageId(), '')),
    subject: safe(() => m.subject(), ''),
    sender: safe(() => m.sender(), ''),
    to: safe(() => m.toRecipients().map(address), []),
    cc: safe(() => m.ccRecipients().map(address), []),
    bcc: safe(() => m.bccRecipients().map(address), []),
    date_received: iso(safe(() => m.dateReceived(), null)),
    date_sent: iso(safe(() => m.dateSent(), null)),
    read: safe(() => m.readStatus(), false),
    flagged: safe(() => m.flaggedStatus(), false),
    headers: headerMap(safe(() => m.allHeaders(), '')),
    attachments: safe(() => m.mailAttachments().map(a => ({
      name: safe(() => a.name(), ''),
      mime: safe(() => a.mimeType(), ''),
      size: safe(() => a.fileSize(), 0),
      downloaded: safe(() => a.downloaded(), false),
    })), []),
  };
  if (full) rec.content = String(safe(() => m.content(), ''));
  return rec;
}

// The newest `top` of a collection. Ids and dates come in one Apple event
// each for the whole collection; only the kept messages are read one by one.
function newest(collection, top) {
  const ids = safe(() => collection.id(), []);
  const dates = safe(() => collection.dateReceived(), []);
  const order = ids.map((id, i) => ({id: id, t: dates[i] ? new Date(dates[i]).getTime() : 0}))
    .sort((a, b) => b.t - a.t);
  const kept = top ? order.slice(0, top) : order;
  return {ids: kept.map(o => o.id), more: top ? order.length > top : false};
}

function since(args) {
  return args.since ? new Date(args.since) : null;
}

function byIds(box, ids) {
  // VERIFY: Mail's message element takes the by-id reference form.
  return ids.map(id => box.messages.byId(id));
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
  const acct = account(args.account);
  const box = mailbox(acct, args.mailbox);
  const from = since(args);
  const collection = from ? box.messages.whose({dateReceived: {_greaterThan: from}}) : box.messages;
  const pick = newest(collection, args.top || 0);
  // The body costs one read per message, so it comes only when asked for.
  const withBody = !!args.preview;
  return {
    messages: byIds(box, pick.ids).map(m => record(m, args.account, args.mailbox, withBody)),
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
    const collection = b.box.messages.whose(test);
    const ids = safe(() => collection.id(), []);
    const dates = safe(() => collection.dateReceived(), []);
    ids.forEach((id, i) => hits.push({b: b, id: id, t: dates[i] ? new Date(dates[i]).getTime() : 0}));
  });
  hits.sort((x, y) => y.t - x.t);
  const top = args.top || 25;
  return {
    messages: hits.slice(0, top).map(h =>
      record(h.b.box.messages.byId(h.id), h.b.account, h.b.mailbox, !!args.preview)),
    has_more: hits.length > top,
  };
}

function findIn(list, messageId) {
  const id = bare(messageId);
  for (const b of boxesOf(list)) {
    const found = b.box.messages.whose({messageId: id})();
    if (found.length > 0) return {b: b, m: found[0]};
  }
  return null;
}

function getMessage(args) {
  const hit = findIn(args.mailboxes, args.message_id);
  if (!hit) throw fail('not-found', 'no mailbox named holds that message');
  return {message: record(hit.m, hit.b.account, hit.b.mailbox, args.full !== false)};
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
    b.box.messages.whose(test)().forEach(m => out.push(record(m, b.account, b.mailbox, true)));
  });
  return {messages: out};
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
    if (e.errorNumber === -1743) code = 'permission-denied';
    return JSON.stringify({ok: false, error: {code: code, message: String(e.message || e)}});
  }
}

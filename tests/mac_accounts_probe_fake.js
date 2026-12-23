// A made-up Mac for scripts/dev/mac_accounts_probe_jxa/*.js under node
// (tests/test_mac_accounts_probe.py).
//
//     node tests/mac_accounts_probe_fake.js <script.js> '<opts json>' <state.json>
//
// It runs the script's run(argv) with stand-ins for what JavaScript for
// Automation gives it: Application('Mail') with Mail's element and
// property shapes (callable element lists, .length, [i], .byName,
// .whose(...)(), bulk property reads), and ObjC/$ with EventKit's
// EKEventStore, NSDate, NSRunLoop and AEDeterminePermissionToAutomateTarget.
// state.json holds the made-up accounts, calendars and permission states;
// a step that changes a permission writes it back, as macOS keeps it.
// Every property the script touches on a Mail or EventKit object is logged
// in state.json's "touched" (as kind.property), so a test can check that it
// only reads.
'use strict';

const fs = require('fs');
const vm = require('vm');

const [scriptPath, optsJson, statePath] = process.argv.slice(2);
const state = JSON.parse(fs.readFileSync(statePath, 'utf8'));
state.calls = state.calls || [];
state.touched = state.touched || [];
const log = (name) => state.calls.push(name);

// The object, with each property read logged as kind.property.
function watch(obj, kind) {
  return new Proxy(obj, {
    get: (t, prop) => {
      if (typeof prop === 'string') state.touched.push(kind + '.' + prop);
      return t[prop];
    },
    set: (t, prop) => {
      state.touched.push('SET ' + kind + '.' + String(prop));
      return true;
    },
  });
}

function jxaError(message, number) {
  const e = new Error(message);
  e.errorNumber = number;
  return e;
}

// ── Mail ─────────────────────────────────────────────────────────────

// A JXA element list: callable for every element, .length, [i], and a bulk
// read of one property for every element at once.
function elements(items, extra) {
  const target = function () {};
  return new Proxy(target, {
    apply: () => items.slice(),
    get: (t, prop) => {
      if (prop === 'length') return items.length;
      if (typeof prop === 'string' && /^\d+$/.test(prop)) return items[Number(prop)];
      if (extra && prop in extra) return extra[prop];
      return () => items.map(it => it[prop]());
    },
  });
}

function message(spec, box) {
  const val = (v) => () => {
    if (v === '__throw__') throw jxaError('Error: Can\'t get object.', -1728);
    return v;
  };
  return watch({
    messageId: val(spec.id),
    dateReceived: val(new Date(spec.received)),
    dateSent: val(new Date(spec.sent || spec.received)),
    sender: val(spec.from),
    subject: val(spec.subject),
    toRecipients: {address: val(spec.to || [])},
    ccRecipients: {address: val(spec.cc || [])},
    readStatus: val(Boolean(spec.read)),
    flaggedStatus: val(Boolean(spec.flagged)),
    mailAttachments: {length: spec.attachments || 0},
    content: val(spec.body),
    allHeaders: val(spec.headers),
    source: val(spec.headers + '\n\n' + spec.body),
    mailbox: () => box,
    messageSize: val(1000),
    id: val(spec.mailId || 1),
  }, 'message');
}

function mailbox(name, children, messageSpecs) {
  const raw = {name: () => name};
  const box = watch(raw, 'mailbox');
  const msgs = (messageSpecs || []).map(spec => message(spec, box));
  raw.mailboxes = elements(children);
  raw.messages = elements(msgs, {
    whose: (query) => () => {
      log('whose');
      return msgs.filter(m => m.messageId() === query.messageId);
    },
  });
  return box;
}

function account(spec) {
  // A path "Parent/Child" is a child mailbox; Mail lists only the top level
  // at the account, and each mailbox lists its own children.
  const made = {};
  const make = (path) => {
    if (made[path]) return made[path];
    const kids = [];
    const parts = path.split('/');
    made[path] = {kids: kids, box: mailbox(parts[parts.length - 1], kids,
                                           path === spec.inbox ? spec.messages : [])};
    if (parts.length > 1) make(parts.slice(0, -1).join('/')).kids.push(made[path].box);
    return made[path];
  };
  (spec.mailboxes || []).forEach(make);
  const boxes = Object.keys(made).map(path => ({path: path, box: made[path].box}));
  const top = boxes.filter(b => b.path.indexOf('/') < 0);
  return watch({
    accountType: () => spec.type,
    serverName: () => spec.server,
    enabled: () => spec.enabled !== false,
    name: () => spec.name,
    emailAddresses: () => spec.addresses || [],
    mailboxes: elements(top.map(t => t.box), {
      byName: (name) => {
        const hit = boxes.find(b => b.path === name);
        if (!hit) return {name: () => { throw jxaError('Error: Can\'t get object.', -1728); }};
        return hit.box;
      },
    }),
  }, 'account');
}

function application(name) {
  log('Application:' + name);
  if (name !== 'Mail') throw new Error('the fake has only Mail');
  const m = state.mail;
  return watch({
    running: () => Boolean(m.running),
    version: () => '16.0',
    accounts: () => {
      log('accounts');
      if (m.automation === 'refuse') {
        m.ae = -1743;
        throw jxaError('Error: Not authorized to send Apple events to Mail.', -1743);
      }
      m.ae = 0;
      return m.accounts.map(account);
    },
  }, 'Mail');
}

// ── ObjC and EventKit ────────────────────────────────────────────────

const NIL = {isNil: () => true};
const nsString = (s) => (s === null || s === undefined ? NIL : {__str: String(s), isNil: () => false});
const nsArray = (a) => (a === null || a === undefined ? NIL : {__arr: a, isNil: () => false});

function event(spec) {
  const people = spec.attendees ? spec.attendees.map(p => watch({
    participantStatus: p.status,
    isCurrentUser: Boolean(p.me),
    URL: nsString('mailto:' + p.address),
    name: nsString(p.name),
  }, 'participant')) : null;
  const startMs = Date.parse(spec.start);
  const cal = state.calendar.calendars[spec.calendar || 0] || {};
  return watch({
    __start: startMs,
    startDate: {timeIntervalSince1970: startMs / 1000},
    endDate: {timeIntervalSince1970: (startMs + (spec.minutes || 60) * 60000) / 1000},
    calendar: {calendarIdentifier: nsString('cal-' + (spec.calendar || 0)), title: nsString(cal.title)},
    title: nsString(spec.title),
    attendees: nsArray(people),
    organizer: spec.organizer ? {isNil: () => false, name: nsString(spec.organizer)} : NIL,
    URL: spec.url ? {isNil: () => false, absoluteString: nsString(spec.url)} : NIL,
    availability: spec.availability === undefined ? 0 : spec.availability,
    hasRecurrenceRules: Boolean(spec.recurring),
    calendarItemExternalIdentifier: nsString(spec.externalId),
    eventIdentifier: nsString(spec.eventId),
    isAllDay: Boolean(spec.allDay),
    timeZone: spec.allDay ? NIL : {isNil: () => false},
    status: 1,
    isDetached: false,
    notes: nsString(spec.notes),
    location: nsString(spec.location),
  }, 'event');
}

function eventStore() {
  const c = state.calendar;
  const answer = (cb) => {
    if (c.status === 0) c.status = c.grant ? 3 : 2;
    if (!c.silentCallback) cb(c.status === 3, NIL);
  };
  return watch({
    respondsToSelector: (sel) => Boolean(c.full) && sel === 'requestFullAccessToEventsWithCompletion:',
    requestFullAccessToEventsWithCompletion: (cb) => { log('requestFullAccess'); answer(cb); },
    requestAccessToEntityTypeCompletion: (type, cb) => { log('requestAccess'); answer(cb); },
    calendarsForEntityType: () => nsArray(c.calendars.map((cal, n) => watch({
      calendarIdentifier: nsString('cal-' + n),
      source: watch({sourceType: cal.sourceType, title: nsString(cal.sourceTitle)}, 'source'),
      title: nsString(cal.title),
      allowsContentModifications: cal.write !== false,
      type: cal.type === undefined ? 1 : cal.type,
    }, 'calendar'))),
    predicateForEventsWithStartDateEndDateCalendars: (s, e) => ({s: s.__ms, e: e.__ms}),
    eventsMatchingPredicate: (p) => nsArray(c.events.map(event).filter(
      ev => ev.__start >= p.s && ev.__start < p.e)),
  }, 'store');
}

const $ = function () { return NIL; };
$.EKEventStore = {
  authorizationStatusForEntityType: () => state.calendar.status,
  get alloc() { return {get init() { return eventStore(); }}; },
};
$.NSDate = {
  dateWithTimeIntervalSinceNow: (s) => ({__ms: Date.now() + s * 1000}),
  dateWithTimeIntervalSince1970: (s) => ({__ms: s * 1000}),
};
$.NSRunLoop = {currentRunLoop: {runUntilDate: () => {}}};
$.NSAppleEventDescriptor = {descriptorWithBundleIdentifier: () => ({aeDesc: {}})};
$.AEDeterminePermissionToAutomateTarget = () => {
  const m = state.mail;
  if (m.ae === 'throw') throw new Error('Ref has incompatible type');
  if (!m.running) return -600;
  return m.ae === undefined ? -1744 : m.ae;
};

const ObjC = {
  import: (name) => log('import:' + name),
  bindFunction: (name) => log('bind:' + name),
  unwrap: (v) => {
    if (v && v.__arr !== undefined) return v.__arr;
    if (v && v.__str !== undefined) return v.__str;
    if (v && typeof v.isNil === 'function' && v.isNil()) return undefined;
    return v;
  },
};

// The scripts' clock: state.now, moving 10 ms at each Date.now(), so a
// test's dates do not depend on the day it runs.
const NOW = state.now ? Date.parse(state.now) : Date.now();
let ticks = 0;
class PinnedDate extends Date {
  constructor(...args) {
    if (args.length === 0) super(NOW);
    else super(...args);
  }
  static now() {
    ticks += 1;
    return NOW + ticks * 10;
  }
}

const context = vm.createContext({Application: application, ObjC: ObjC, $: $, Date: PinnedDate,
                                  JSON: JSON, Math: Math, Number: Number, String: String,
                                  Boolean: Boolean, RegExp: RegExp, Object: Object, Array: Array});
vm.runInContext(fs.readFileSync(scriptPath, 'utf8'), context, {filename: scriptPath});
context.__argv = [optsJson];
const out = vm.runInContext('run(__argv)', context);
fs.writeFileSync(statePath, JSON.stringify(state));
process.stdout.write(out + '\n');

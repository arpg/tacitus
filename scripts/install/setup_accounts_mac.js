// setup_accounts_mac.js: the Mac half of scripts/install/setup_accounts.py
// (issue #617): the accounts in this Mac's Mail and the calendar accounts in
// Calendar, for setup's list of accounts to pick from.
//
// READS ONLY. It sends Mail no command that changes anything, sets no
// property of any object (the file holds no assignment to a dotted name;
// tests/test_setup_accounts.py checks both) and never opens Mail: with Mail
// closed it reads nothing from Mail. It prints each Mail account's name,
// type, server and addresses, and each calendar account's title and type:
// no message, no mailbox, no calendar and no event.
//
//     osascript -l JavaScript setup_accounts_mac.js '{"ask": false}'
//
// With "ask" false it reads Mail only when macOS already lets this app
// automate Mail, and Calendar only when it already has full access to
// calendars: the states come from AEDeterminePermissionToAutomateTarget
// (askUserIfNeeded false) and authorizationStatusForEntityType:, and
// neither shows a prompt. With "ask" true, macOS shows its question for
// each one never answered, on the Mac's screen.

'use strict';

const EVENT = 0;                   // EKEntityTypeEvent
const WAIT_MS = 120000;            // how long a Calendars question waits for a click
const AUTOMATION = {'0': 'allowed', '-1744': 'not asked yet', '-1743': 'refused',
                    '-600': 'Mail is not open', '-1712': 'timed out'};
const CALENDAR = {0: 'not asked yet', 1: 'restricted', 2: 'refused', 3: 'allowed', 4: 'add-only'};
const SOURCE = {0: 'local', 1: 'exchange', 2: 'caldav', 3: 'mobileme', 4: 'subscribed',
                5: 'birthdays'};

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

function isNil(obj) {
  return obj === null || obj === undefined || (typeof obj.isNil === 'function' && obj.isNil());
}

function str(obj) {
  if (isNil(obj)) return '';
  const v = ObjC.unwrap(obj);
  return v === null || v === undefined ? '' : String(v);
}

function list(obj) {
  if (isNil(obj)) return [];
  const v = ObjC.unwrap(obj);
  return Array.isArray(v) ? v : [];
}

function automationState() {
  // AEDeterminePermissionToAutomateTarget with askUserIfNeeded false asks
  // macOS for the Automation state and shows no prompt.
  try {
    ObjC.import('CoreServices');
    const target = $.NSAppleEventDescriptor.descriptorWithBundleIdentifier('com.apple.mail');
    ObjC.bindFunction('AEDeterminePermissionToAutomateTarget',
                      ['int', ['void *', 'unsigned int', 'unsigned int', 'bool']]);
    const typeWildCard = 0x2A2A2A2A;   // '****': any event class and id
    const code = Number($.AEDeterminePermissionToAutomateTarget(target.aeDesc, typeWildCard,
                                                                 typeWildCard, false));
    return AUTOMATION[String(code)] || 'unknown';
  } catch (e) {
    return 'unknown';
  }
}

function text(read) {
  const r = attempt(read);
  return r.ok && r.value !== null && r.value !== undefined ? String(r.value) : '';
}

function mailPart(ask) {
  const Mail = Application('Mail');
  const running = attempt(() => Mail.running());
  if (!running.ok) return {state: 'unknown', error: running.error};
  if (running.value !== true) return {state: 'Mail is not open'};
  const before = automationState();
  if (before !== 'allowed' && !(ask && before === 'not asked yet')) return {state: before};
  const accounts = attempt(() => Mail.accounts());
  if (!accounts.ok) {
    const state = {'-1743': 'refused', '-1712': 'timed out'}[String(accounts.error.number)];
    return {state: state || 'unknown', error: accounts.error};
  }
  const rows = [];
  accounts.value.forEach(acct => {
    const addresses = attempt(() => acct.emailAddresses());
    const enabled = attempt(() => acct.enabled());
    rows.push({name: text(() => acct.name()), type: text(() => acct.accountType()),
               server: text(() => acct.serverName()),
               addresses: addresses.ok && Array.isArray(addresses.value)
                 ? addresses.value.map(String) : [],
               enabled: enabled.ok ? Boolean(enabled.value) : null});
  });
  return {state: 'allowed', accounts: rows};
}

function calendarStatus() {
  return Number($.EKEventStore.authorizationStatusForEntityType(EVENT));
}

function askCalendar() {
  // The one Calendars question: requestFullAccessToEventsWithCompletion:
  // where macOS has it (macOS 14 and later), else the older request.
  const store = attempt(() => $.EKEventStore.alloc.init);
  if (!store.ok) return;
  const answer = {done: false};
  const handler = function () {
    answer['done'] = true;
  };
  const full = attempt(() => Boolean(store.value.respondsToSelector(
    'requestFullAccessToEventsWithCompletion:')));
  attempt(() => {
    if (full.ok && full.value) store.value.requestFullAccessToEventsWithCompletion(handler);
    else store.value.requestAccessToEntityTypeCompletion(EVENT, handler);
    const deadline = Date.now() + WAIT_MS;
    while (!answer['done'] && calendarStatus() === 0 && Date.now() < deadline) {
      $.NSRunLoop.currentRunLoop.runUntilDate($.NSDate.dateWithTimeIntervalSinceNow(0.25));
    }
    return true;
  });
}

function calendarPart(ask) {
  ObjC.import('EventKit');
  let status = attempt(calendarStatus);
  if (!status.ok) return {state: 'unknown', error: status.error};
  if (status.value === 0 && ask) {
    askCalendar();
    status = attempt(calendarStatus);
    if (!status.ok) return {state: 'unknown', error: status.error};
  }
  if (status.value !== 3) return {state: CALENDAR[status.value] || 'unknown'};
  const store = attempt(() => $.EKEventStore.alloc.init);
  if (!store.ok) return {state: 'unknown', error: store.error};
  const cals = attempt(() => list(store.value.calendarsForEntityType(EVENT)));
  if (!cals.ok) return {state: 'unknown', error: cals.error};
  const seen = {};
  const sources = [];
  cals.value.forEach(cal => {
    const title = attempt(() => str(cal.source.title));
    const type = attempt(() => Number(cal.source.sourceType));
    const t = title.ok ? title.value : '';
    const kind = type.ok ? (SOURCE[type.value] || 'unknown') : 'unknown';
    if (seen[kind + '|' + t]) return;
    seen[kind + '|' + t] = true;
    sources.push({title: t, type: kind});
  });
  return {state: 'allowed', sources: sources};
}

function run(argv) {
  let opts = {};
  try {
    opts = JSON.parse((argv && argv[0]) || '{}');
  } catch (e) {
    return JSON.stringify({error: errorText(e)});
  }
  const ask = opts.ask === true;
  const mail = attempt(() => mailPart(ask));
  const calendar = attempt(() => calendarPart(ask));
  return JSON.stringify({
    mail: mail.ok ? mail.value : {state: 'unknown', error: mail.error},
    calendar: calendar.ok ? calendar.value : {state: 'unknown', error: calendar.error},
  });
}

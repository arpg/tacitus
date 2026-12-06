// calendar.js: the EventKit half of scripts/dev/mac_accounts_probe.py (issue #520).
//
// READS ONLY. It calls no EventKit method that saves, removes, commits or
// refreshes, and it sets no property of any object (the file holds no
// assignment to a dotted name; tests/test_mac_accounts_probe.py checks both).
//
// What it prints is JSON with counts, yes/no answers, timings and the exact
// text of each error, never a calendar's name, an event's title, a place,
// a note or an address. With "samples" on it adds up to three events, each
// title cut to three characters.
//
//     osascript -l JavaScript calendar.js '{"step": "request"}'
//     osascript -l JavaScript calendar.js '{"step": "read", "samples": false}'
//
// "request" asks for access to calendars: the one Calendars prompt, when it
// was never answered. It uses requestFullAccessToEventsWithCompletion: where
// macOS has it (macOS 14 and later), else the older
// requestAccessToEntityType:completion:, and reads the state before and
// after from authorizationStatusForEntityType:, which never prompts.
// "read" reads the calendars and the events of one day and of 30 days.

'use strict';

const EVENT = 0;                 // EKEntityTypeEvent
const WAIT_MS = 120000;          // how long the request waits for a click
const FIELD_CAP = 300;           // events whose fields are counted
const SAMPLES = 3;
const STATUS = {0: 'not determined', 1: 'restricted', 2: 'denied',
                3: 'full access (authorized, before macOS 14)', 4: 'write only'};
const SOURCE = {0: 'On My Mac', 1: 'Exchange', 2: 'CalDAV', 3: 'MobileMe', 4: 'subscribed',
                5: 'birthdays'};
const PARTICIPANT = {0: 'unknown', 1: 'pending', 2: 'accepted', 3: 'declined', 4: 'tentative',
                     5: 'delegated', 6: 'completed', 7: 'in process'};
const AVAILABILITY = {'-1': 'not supported', 0: 'busy', 1: 'free', 2: 'tentative', 3: 'unavailable'};
const MEETING_HOSTS = [['Teams', /teams\.microsoft\.com|teams\.live\.com/i],
                       ['Zoom', /zoom\.us|zoomgov\.com/i],
                       ['Google Meet', /meet\.google\.com/i],
                       ['Webex', /webex\.com/i]];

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

function cut3(text) {
  return String(text || '').slice(0, 3);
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

// A BOOL property whose getter has another name (allDay, isAllDay): the
// bridge may answer to either.
function flag(obj, prop, getter) {
  const v = obj[prop];
  return Boolean(v === undefined ? obj[getter] : v);
}

function bump(counts, key) {
  counts[key] = (counts[key] || 0) + 1;
}

function meetingHost(text) {
  const t = String(text || '');
  if (!/https?:\/\//i.test(t)) return null;
  for (let i = 0; i < MEETING_HOSTS.length; i++) {
    if (MEETING_HOSTS[i][1].test(t)) return MEETING_HOSTS[i][0];
  }
  return 'other link';
}

// The kind of a calendar's account: EventKit's source type, and for CalDAV
// whether its account looks like iCloud or Google. The account's title is
// read here and never printed.
function sourceKind(type, title) {
  const name = SOURCE[type] || 'unknown';
  if (name !== 'CalDAV') return name;
  const t = String(title || '').toLowerCase();
  if (t === 'icloud') return 'CalDAV (iCloud)';
  if (/google|gmail/.test(t)) return 'CalDAV (Google)';
  return 'CalDAV (other)';
}

function status() {
  return Number($.EKEventStore.authorizationStatusForEntityType(EVENT));
}

function described(code) {
  return {code: code, state: STATUS[code] || 'unknown'};
}

function requestStep() {
  const out = {step: 'request'};
  const before = attempt(status);
  out['before'] = before.ok ? described(before.value) : {error: before.error};
  const store = attempt(() => $.EKEventStore.alloc.init);
  if (!store.ok) {
    out['error'] = store.error;
    return out;
  }
  const answer = {done: false, granted: null, error: null};
  const handler = function (granted, err) {
    answer['granted'] = Boolean(granted);
    if (!isNil(err)) answer['error'] = str(err.localizedDescription);
    answer['done'] = true;
  };
  const full = attempt(() => Boolean(store.value.respondsToSelector(
    'requestFullAccessToEventsWithCompletion:')));
  const useFull = full.ok && full.value;
  out['api'] = useFull ? 'requestFullAccessToEventsWithCompletion:'
                       : 'requestAccessToEntityType:completion:';
  const t0 = Date.now();
  const asked = attempt(() => {
    if (useFull) store.value.requestFullAccessToEventsWithCompletion(handler);
    else store.value.requestAccessToEntityTypeCompletion(EVENT, handler);
    const deadline = Date.now() + WAIT_MS;
    while (!answer['done'] && status() === 0 && Date.now() < deadline) {
      $.NSRunLoop.currentRunLoop.runUntilDate($.NSDate.dateWithTimeIntervalSinceNow(0.25));
    }
    return true;
  });
  out['seconds'] = seconds(t0);
  if (!asked.ok) out['error'] = asked.error;
  out['callback'] = answer['done'] ? {granted: answer['granted'], error: answer['error']}
                                   : {called: false};
  const after = attempt(status);
  out['after'] = after.ok ? described(after.value) : {error: after.error};
  return out;
}

function nsDate(ms) {
  return $.NSDate.dateWithTimeIntervalSince1970(ms / 1000);
}

function eventsBetween(store, startMs, endMs) {
  const t0 = Date.now();
  const got = attempt(() => {
    let pred;
    try {
      pred = store.predicateForEventsWithStartDateEndDateCalendars(nsDate(startMs), nsDate(endMs), null);
    } catch (e) {
      pred = store.predicateForEventsWithStartDateEndDateCalendars(nsDate(startMs), nsDate(endMs), $());
    }
    return list(store.eventsMatchingPredicate(pred));
  });
  return got.ok ? {events: got.value, count: got.value.length, seconds: seconds(t0)}
                : {events: [], error: got.error, seconds: seconds(t0)};
}

function tally() {
  return {readable: 0, yes: 0, of: 0, error: null};
}

function count(t, read) {
  const r = attempt(read);
  t['of'] += 1;
  if (r.ok) {
    t['readable'] += 1;
    // An empty list is no attendees, though JavaScript counts it as true.
    if (Array.isArray(r.value) ? r.value.length > 0 : r.value) t['yes'] += 1;
  } else if (t['error'] === null) {
    t['error'] = r.error;
  }
  return r.ok ? r.value : null;
}

function eventFields(events, opts) {
  const f = {};
  ['attendees', 'organizer', 'url', 'availability', 'recurring', 'external_id', 'event_id',
   'all_day', 'time_zone', 'status', 'detached', 'notes', 'location'].forEach(k => {
    f[k] = tally();
  });
  const responses = {};
  const availability = {};
  const links = {url: {}, location: {}, notes: {}};
  let attendeeCount = 0;
  let ownStatus = 0;
  const samples = [];
  events.slice(0, FIELD_CAP).forEach((ev, n) => {
    const people = count(f['attendees'], () => list(ev.attendees));
    (people || []).forEach(p => {
      attendeeCount += 1;
      const s = attempt(() => Number(p.participantStatus));
      bump(responses, s.ok ? (PARTICIPANT[s.value] || 'other') : 'unreadable');
      const me = attempt(() => flag(p, 'currentUser', 'isCurrentUser'));
      if (me.ok && me.value) ownStatus += 1;
    });
    count(f['organizer'], () => !isNil(ev.organizer));
    // An NSURL does not unwrap to text; its absoluteString does.
    const url = count(f['url'], () => (isNil(ev.URL) ? '' : str(ev.URL.absoluteString)));
    const a = count(f['availability'], () => {
      const v = Number(ev.availability);
      bump(availability, AVAILABILITY[v] || 'other');
      return v !== -1;
    });
    count(f['recurring'], () => Boolean(ev.hasRecurrenceRules));
    count(f['external_id'], () => str(ev.calendarItemExternalIdentifier) !== '');
    count(f['event_id'], () => str(ev.eventIdentifier) !== '');
    const allDay = count(f['all_day'], () => flag(ev, 'allDay', 'isAllDay'));
    count(f['time_zone'], () => !isNil(ev.timeZone));
    count(f['status'], () => Number(ev.status) !== 0);
    count(f['detached'], () => flag(ev, 'detached', 'isDetached'));
    const notes = count(f['notes'], () => str(ev.notes));
    const place = count(f['location'], () => str(ev.location));
    [['url', url], ['location', place], ['notes', notes]].forEach(pair => {
      const host = meetingHost(pair[1]);
      if (host) bump(links[pair[0]], host);
    });
    if (opts.samples && n < SAMPLES) {
      const title = attempt(() => str(ev.title));
      samples.push({title: title.ok ? cut3(title.value) : '', all_day: allDay === true,
                    attendees: (people || []).length, availability_supported: a === true});
    }
  });
  const out = {counted: Math.min(events.length, FIELD_CAP), fields: f, responses: responses,
               attendees_seen: attendeeCount, own_response_rows: ownStatus,
               availability: availability, meeting_links: links};
  if (opts.samples) out['samples'] = samples;
  return out;
}

function readStep(opts) {
  const out = {step: 'read'};
  const now = attempt(status);
  out['status'] = now.ok ? described(now.value) : {error: now.error};
  if (!now.ok || now.value !== 3) {
    out['skipped'] = 'no full access to calendars, so no calendar or event can be read';
    return out;
  }
  const store = attempt(() => $.EKEventStore.alloc.init);
  if (!store.ok) {
    out['error'] = store.error;
    return out;
  }
  const s = store.value;
  const cals = attempt(() => list(s.calendarsForEntityType(EVENT)));
  if (!cals.ok) {
    out['calendars_error'] = cals.error;
    return out;
  }
  const kinds = {};
  let readOnly = 0;
  let subscribed = 0;
  cals.value.forEach(cal => {
    const type = attempt(() => Number(cal.source.sourceType));
    const title = attempt(() => str(cal.source.title));
    bump(kinds, sourceKind(type.ok ? type.value : -1, title.ok ? title.value : ''));
    const write = attempt(() => Boolean(cal.allowsContentModifications));
    if (write.ok && !write.value) readOnly += 1;
    const ctype = attempt(() => Number(cal.type));
    if (ctype.ok && ctype.value === 3) subscribed += 1;
  });
  out['calendars'] = {total: cals.value.length, by_source: kinds, read_only: readOnly,
                      subscription: subscribed};
  const today = new Date();
  const start = new Date(today.getFullYear(), today.getMonth(), today.getDate()).getTime();
  const day = eventsBetween(s, start, start + 86400000);
  const month = eventsBetween(s, start, start + 30 * 86400000);
  out['day'] = {count: day.count === undefined ? null : day.count, seconds: day.seconds,
                error: day.error || null};
  out['month'] = {count: month.count === undefined ? null : month.count, seconds: month.seconds,
                  error: month.error || null};
  out['events'] = eventFields(month.events, opts);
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
    ObjC.import('EventKit');
    return JSON.stringify(opts.step === 'request' ? requestStep() : readStep(opts));
  } catch (e) {
    return JSON.stringify({step: opts.step || 'read', error: errorText(e)});
  }
}

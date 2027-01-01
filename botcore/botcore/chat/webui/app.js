/* Tacitus web chat: the client. One file, no framework, no build step.
 *
 * The page reads the API under the path it was served from (the base
 * path, such as /chat), shows the channels, the threads of the open
 * channel and the open thread, and follows the server's event stream.
 * Text from the server reaches the page only as text nodes: the markdown
 * renderer builds every element itself and never parses HTML.
 *
 * Off the tailnet a paired phone reaches the bot through the relay
 * (docs/webchat-relay.md): the same calls, sealed end to end with
 * WebCrypto (X25519, HKDF, AES-GCM), behind the one transport interface.
 */
'use strict';

const BASE = location.pathname.replace(/\/index\.html$/, '').replace(/\/+$/, '');
const enc = encodeURIComponent;
const EVENT_TYPES = ['message', 'update', 'reaction', 'card', 'status', 'file', 'channel', 'thread_state', 'release', 'read', 'light', 'home',
  'home-item', 'acted'];
const CREATED = new Set(['message', 'card', 'file']); // the event types that post a message
const KIND_ORDER = { main: 0, dm: 1, sched: 2, room: 3, digest: 4 };
const NEW_THREAD = '+'; // never a thread key: every key opens with a letter or digit
const EVERY = '*'; // Everything's list in S.threads: never a channel id
const RECENT = '~'; // Recent's, in the bot's order
const PAGE = 50;
const QUOTED_LABEL = 'Rest of the body: the earlier messages it quotes';
const CANCEL_WORDS = ['cancel', 'keep', 'skip', 'later', 'dismiss', 'one by one'];
const RECIPIENT_LABELS = new Set(['to', 'cc', 'bcc', 'reply-to', 'from', 'attendees', 'optional']);

// Shortcode -> glyph, under the Slack name and the Zulip name (imported history).
const EMOJI = Object.fromEntries(Object.entries({
  '🔒': 'lock locked', '🔓': 'unlock unlocked', '📧': 'email e-mail', '✉️': 'envelope',
  '📨': 'incoming_envelope mail_received', '📩': 'envelope_with_arrow mail_sent',
  '📥': 'inbox_tray inbox', '📤': 'outbox_tray outbox', '📬': 'mailbox', '📅': 'calendar date',
  '🗓️': 'spiral_calendar_pad spiral_calendar calendar_spiral', '⚠️': 'warning',
  '✅': 'white_check_mark check', '✔️': 'heavy_check_mark check_mark',
  '☑️': 'ballot_box_with_check checkbox', '❌': 'x cross_mark',
  '✖️': 'heavy_multiplication_x multiplication', '👀': 'eyes',
  '⏳': 'hourglass_flowing_sand time_ticking', '⌛': 'hourglass', '❓': 'question',
  '❔': 'grey_question', '❗': 'exclamation heavy_exclamation_mark', '❕': 'grey_exclamation',
  '⏸️': 'double_vertical_bar pause pause_button', '👍': '+1 thumbsup thumbs_up',
  '👎': '-1 thumbsdown thumbs_down', '✏️': 'pencil2 pencil', '📝': 'memo', '📎': 'paperclip',
  '🔗': 'link', '🔍': 'mag search', '🔔': 'bell', '📌': 'pushpin push_pin',
  '🤖': 'robot_face robot', '📋': 'clipboard', '📜': 'scroll', '🚧': 'construction',
  '🚨': 'rotating_light', '⚡': 'zap', '🔴': 'red_circle large_red_circle',
  '🟢': 'large_green_circle green_circle', '🟡': 'large_yellow_circle yellow_circle',
  '⚪': 'white_circle', '💬': 'speech_balloon', '💭': 'thought_balloon thought',
  '⏰': 'alarm_clock', '⏱️': 'stopwatch', '⏲️': 'timer_clock timer', '🕐': 'clock clock1',
  '⭐': 'star', '✨': 'sparkles', '🎉': 'tada', '🤔': 'thinking_face thinking',
  '✋': 'raised_hand', '👉': 'point_right', '➡️': 'arrow_right right', '⬆️': 'arrow_up',
  '⬇️': 'arrow_down', '🔄': 'arrows_counterclockwise counterclockwise', '🔁': 'repeat',
  '🆕': 'new', '🆘': 'sos', '💡': 'bulb', '🔥': 'fire', '🚀': 'rocket', '⚙️': 'gear',
  '🛠️': 'hammer_and_wrench', '📦': 'package', '💰': 'moneybag money', '💵': 'dollar',
  '📈': 'chart_with_upwards_trend chart', '📊': 'bar_chart', '📚': 'books', '🏠': 'house',
  '🏢': 'office', '✈️': 'airplane', '✍️': 'writing_hand writing',
  '📞': 'telephone_receiver landline', '📱': 'phone iphone', '🎥': 'movie_camera video_camera',
  '🤝': 'handshake', '👥': 'busts_in_silhouette silhouettes', '👤': 'bust_in_silhouette silhouette',
  '🔑': 'key', '🛡️': 'shield', '⛔': 'no_entry', '🚫': 'no_entry_sign prohibited',
  '🛑': 'stop_sign octagonal_sign', '🗑️': 'wastebasket', '📁': 'file_folder',
  '🗂️': 'card_index_dividers', '🗄️': 'file_cabinet', '📇': 'card_index',
  '📄': 'page_facing_up document', '📰': 'newspaper', '🏷️': 'label', '🧹': 'broom',
  '♻️': 'recycle', '👌': 'ok_hand', '🎯': 'dart', '🍂': 'leaves', '🌐': 'globe_with_meridians',
  '🎓': 'mortar_board', '☀️': 'sunny', '☕': 'coffee', '💤': 'zzz', '👋': 'wave', '🙏': 'pray',
  '👏': 'clap', '❤️': 'heart', 'ℹ️': 'information_source info', '🖼️': 'image frame_with_picture', '⏩': 'fast_forward', '1️⃣': 'one', '2️⃣': 'two', '3️⃣': 'three',
  '↩️': 'leftwards_arrow_with_hook', '🎛️': 'control_knobs', '😴': 'sleeping', '🔕': 'no_bell', '🌱': 'seedling', '🌅': 'sunrise', '🔧': 'wrench',
}).flatMap(([glyph, names]) => names.split(' ').map((n) => [n, glyph])));

const S = {
  me: null,
  channels: [],
  channel: '',          // the open channel id
  thread: '',           // the open thread key, NEW_THREAD, or ''
  threads: new Map(),   // channel id -> {list: [parent messages], more}
  msgs: new Map(),      // channel + thread key -> [messages], oldest first
  known: new Set(),     // channel + message id, for every message seen
  unread: new Map(),    // channel + thread key -> unread messages, as the server counts them
  counted: new Map(),   // channel id -> the seq of the last event those counts take in
  tallied: new Set(),   // channel + message id, for every message counted or found in the counts
  readTo: new Map(),    // channel + thread key -> the newest message this page marked read
  nodes: new Map(),     // message id -> element, for the open thread
  lastSeq: 0,
  es: null,
  downAt: 0,            // when the event stream went down; 0 while it is open
  retry: 0,
  ready: false,
  queue: [],
  route: 0,
  sending: false,
  push: undefined,      // {reg, key, sub} once the toggle is ready
  states: new Map(),    // channel + thread key -> {state, by, reason, at, stale}
  tag: '',              // the project a new message is tagged with: a room id, or none
  offers: new Map(),    // channel + thread key -> the room a new topic's words named (the bot's `suggest`)
  card: 0,              // the welcome's card on show
  welcomed: false,      // the welcome had its chance on this page
  updateReady: false,   // a new release is kept and waits for a reload
  looking: false,       // a look for a new release is under way
  lookedAt: 0,          // when the app last looked, coming back to the screen
  light: null,          // the status light's summary (GET /status, the `light` event)
};

const $ = (id) => document.getElementById(id);
const tkey = (ch, tk) => ch + '\n' + tk;
const threadOf = (m) => m.thread_key || m.id;

/* -- The names a person meets (docs/brand.md) ----------------------- */

// The product's name (the title, the Home Screen name) and the assistant's (its messages, "Ask ..."). The bot sends
// them in /api/me, and this browser keeps the last ones, so the next start shows them before the bot answers. Each
// reaches the page as text only; a name that fails the bot's own check reads as the engine's.
const ENGINE = 'Tacitus';
const BRAND_KEY = 'tacitus-brand';
const BRAND_MANIFEST = 'brand.webmanifest';
const B = { product: ENGINE, assistant: ENGINE, engine: ENGINE, powered_by: '', manifest: '' };
const NAME_RE = /^\p{L}[\p{L}0-9 .'-]{0,23}$/u;
const NAMES = ['product', 'assistant', 'engine'];
function useBrand(b, keep = true) {
  if (!b || typeof b !== 'object') return;
  for (const k of NAMES) B[k] = typeof b[k] === 'string' && NAME_RE.test(b[k]) ? b[k] : ENGINE;
  B.powered_by = B.product === B.engine ? '' : `Powered by ${B.engine}`;
  B.manifest = b.manifest === BRAND_MANIFEST ? BRAND_MANIFEST : '';
  if (keep) { // the engine's own names keep nothing
    try { if (NAMES.some((k) => B[k] !== ENGINE)) localStorage.setItem(BRAND_KEY, JSON.stringify(B)); else localStorage.removeItem(BRAND_KEY); } catch { /* read from /api/me at each start */ }
    navigator.serviceWorker?.ready.then((r) => r.active?.postMessage({ product: B.product })); // for the worker's own words (bundle.js)
  }
  drawBrand();
}
// The window names where you are (Chat, a project, a thread or an item), then the app; first how many items wait on the owner.
const pageTitle = () => `${waitingAll() ? `(${waitingAll()}) ` : ''}${S.where ? `${S.where} · ` : ''}${B.product}`;
const CHAT = 'Chat'; // the main conversation's name in its header, its tab and the window
// The names in the page's own markup (each [data-brand] element, the title, the labels and Settings' foot).
function drawBrand() {
  if (S.halted) return; // the refusal took the page
  document.querySelectorAll('[data-brand]').forEach((el) => { el.textContent = B[el.dataset.brand] || ENGINE; });
  document.title = pageTitle();
  document.querySelector('meta[name="apple-mobile-web-app-title"]').setAttribute('content', B.product);
  document.querySelector('a.brand').setAttribute('aria-label', `${B.product}, go to Home`);
  $('welcome').setAttribute('aria-label', `Welcome to ${B.product}`);
  $('tour-again').querySelector('.s-label').textContent = `How ${B.product} works`;
  $('powered-by').textContent = B.powered_by;
  $('powered-by').hidden = !B.powered_by;
  homeScreenLink();
}
// The Home Screen's name: the bot's own web manifest when the product has a name of its own. A new link element makes
// the browser read it again (`fresh`: once the worker holds the release that names the file).
function homeScreenLink(fresh = false) {
  const old = document.querySelector('link[rel="manifest"]');
  const want = B.manifest || 'manifest.webmanifest';
  if (old && (old.getAttribute('href') !== want || (fresh && B.manifest))) old.replaceWith(h('link', { rel: 'manifest', href: want }));
}

/* -- DOM and HTTP helpers ------------------------------------------- */

function h(tag, attrs, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v == null || v === false) continue;
    if (k === 'class') el.className = v;
    // A custom property through the CSSOM (a room's color): the page's CSP (style-src 'self') refuses a style attribute.
    else if (k === 'css') for (const [prop, val] of Object.entries(v)) el.style.setProperty(prop, val);
    else if (k.startsWith('on')) el.addEventListener(k.slice(2), v);
    else el.setAttribute(k, v === true ? '' : String(v));
  }
  for (const kid of kids.flat()) {
    if (kid != null && kid !== false) el.append(kid instanceof Node ? kid : String(kid));
  }
  return el;
}

// Two ways to the bot behind one interface (docs/webchat-relay.md, For the
// web app): api(method, path, body) answers a Response, and events(since,
// sink) opens the event stream and calls sink.open(), sink.event(type, id,
// data) and sink.down(closed). DIRECT is fetch and EventSource on the base
// path; relayTransport (below) seals each call for the bot. `keep` asks the
// browser to finish the call though the page goes away (fetch's keepalive).
const apiUrl = (path) => BASE + '/api' + path;

const DIRECT = {
  relay: false,
  api(method, path, body, keep = false) {
    const opt = { method, credentials: 'same-origin', keepalive: keep, headers: { Accept: 'application/json' } };
    if (body instanceof FormData) opt.body = body;
    else if (body !== undefined) {
      opt.body = JSON.stringify(body);
      opt.headers['Content-Type'] = 'application/json';
    }
    return fetch(apiUrl(path), opt);
  },
  events(since, sink) {
    const es = new EventSource(apiUrl('/events') + (since ? `?since=${since}` : ''));
    ['ping', ...EVENT_TYPES].forEach((t) => es.addEventListener(t, (ev) => sink.event(t, ev.lastEventId, ev.data)));
    let gone = null; // the host has not answered since this timer was set
    es.addEventListener('open', () => { clearTimeout(gone); gone = null; sink.open(); });
    // A dropped connection reconnects by itself with Last-Event-ID; a
    // refused one (an HTTP error) is closed, so the app reconnects. A host
    // that stays silent (the phone left the owner's network) is given up
    // after a while when this browser holds a pairing: the reconnect then
    // picks the relay.
    es.addEventListener('error', () => {
      sink.down(es.readyState === EventSource.CLOSED);
      if (es.readyState === EventSource.CLOSED || gone) return;
      gone = setTimeout(async () => {
        gone = null;
        if (es.readyState === EventSource.OPEN || !(await loadPairing())) return;
        es.close();
        sink.down(true);
      }, HOST_GONE_MS);
    });
    return { close: () => { clearTimeout(gone); es.close(); } };
  },
};
let T = DIRECT;
let RELAY = null; // the relay transport of this browser's pairing, once made
const HOST_GONE_MS = 8000;

// A press on what a tap acts on (PRESS.of) holds what would draw it again: answers of calls, stream events and the timers
// that draw (drawLater, talkSearchSoon) wait until its click has run. A browser drops the click of what is replaced
// between finger down and finger up, or gives it to what moved under the finger, so a Send tapped as news comes would
// send nothing. A press that ends with no click (a scroll, a finger that slid off) lets go at once or PRESS.grace after,
// and one never seen to end after PRESS.most.
const PRESS = { of: 'button, a[href], summary, label, input, select, [role=option], .trow', on: false, held: [], timer: 0, grace: 400, most: 3000 };
const pressEnds = (ms) => { clearTimeout(PRESS.timer); PRESS.timer = setTimeout(letGo, ms); };
function letGo() {
  clearTimeout(PRESS.timer);
  PRESS.on = false;
  while (PRESS.held.length && !PRESS.on) try { PRESS.held.shift()(); } catch (e) { console.error(e); }
}
const unpressed = (fn) => { if (PRESS.on || PRESS.held.length) PRESS.held.push(fn); else fn(); };
const drawLater = (fn, ms) => setTimeout(() => unpressed(() => S.halted || fn()), ms);
const pressOver = () => new Promise(unpressed);
function watchPress() {
  const on = (t, fn) => addEventListener(t, fn, true);
  on('pointerdown', (e) => {
    if (!e.isPrimary || e.button || !(e.target instanceof Element) || !e.target.closest(PRESS.of)) return;
    PRESS.on = true;
    pressEnds(PRESS.most);
  });
  on('pointerup', () => { if (PRESS.on) pressEnds(PRESS.grace); }); // its click follows, on some phones a moment later
  on('click', () => { if (PRESS.on) pressEnds(0); }); // once the click's own handlers have run
  on('pointercancel', letGo);
  addEventListener('blur', letGo);
  document.addEventListener('visibilitychange', letGo);
}

// One call on the API. Of several calls on one path the newest says how things are now: a read answered after a newer
// read of its path started gives that one's answer, so a slow answer never draws an old list over a new one. A settings
// page's save answers its values, so there a read follows a newer save too, and a save a newer save: a read asked
// before the owner flipped a switch never turns it back. <html data-calls> counts the calls on their way.
const PATHS = new Map(), onWay = (d) => { document.documentElement.dataset.calls = String((onWay.n += d)); };
const STOPPED = new Promise(() => {}); // an answer that lands after halt: it settles nothing, so no handler runs on a page with no panes
onWay.n = 0;
async function call(method, path, body) {
  const n = (call.n = (call.n || 0) + 1), p = request(method, path, body), read = method === 'GET';
  const at = PATHS.get(path) || { open: 0, read: { n: 0 }, save: { n: 0 } };
  PATHS.set(path, Object.assign(at, { open: at.open + 1, [read ? 'read' : 'save']: { n, p } }));
  const kinds = /^\/settings\//.test(path) ? (read ? ['read', 'save'] : ['save']) : read ? ['read'] : [];
  onWay(1);
  try {
    let got;
    try { got = await p; } catch (e) { if (PRESS.on) await pressOver(); if (S.halted) return STOPPED; throw e; }
    for (let seen = n, q; (PRESS.on && await pressOver(), q = kinds.map((k) => at[k]).reduce((a, b) => (b.n > a.n ? b : a), { n: 0 })).n > seen;) {
      seen = q.n;
      try { got = await q.p; } catch { break; } // a newer call that failed: this answer stands
    }
    return S.halted ? STOPPED : got; // the app stopped on a notice meanwhile: nothing is left to draw it in
  } finally { onWay(-1); if (--at.open === 0) PATHS.delete(path); }
}

// One request on the transport in use. A direct call that fails on the
// network (the phone left the owner's network while the app was open)
// picks the transport again; when that is the relay now, the call goes
// again through it and the event stream moves over. An answer is read as that
// of the transport that carried it (`t`), also when the app moved meanwhile.
async function request(method, path, body) {
  let res, t = T;
  try {
    res = await t.api(method, path, body);
  } catch (e) {
    if (t.relay || !(e instanceof TypeError) || body instanceof FormData) throw e;
    await pickTransport();
    if (!T.relay) throw e;
    t = T;
    followPath().catch(() => {}).then(() => { if (S.es && T === t) connect(); });
    res = await t.api(method, path, body);
  }
  let data = null;
  try { data = await res.json(); } catch { /* an empty or non-JSON body */ }
  if (res.status === 401 && !t.relay) { showPair(); throw new Error('This browser is not signed in.'); }
  if (t.relay && t === T) {
    if (res.status === 403 && data && data.pending) relayNote(pendingNote(t.rec));
    else if (res.status === 403 && awayHere()) pathNote(); // a refused button: the note says why, with the way back
    else relayNote('');
  }
  if (!res.ok) throw Object.assign(new Error((data && (data.error || data.said)) || `HTTP ${res.status}`), { status: res.status, proof: data && data.proof, passEnded: Boolean(data && data.pass_ended) });
  return data;
}

// A read that waits out a restart of the bot (a deploy takes the server away for a few seconds): a network error or a
// 502, 503 or 504 is tried again, 0.5 s, 1 s, then every 2 s, for RECONNECT_MS before the error reaches the caller.
// `waiting` runs once, at the first retry, to draw a neutral "Reconnecting" state; `stale` ends the wait when the
// person has moved on.
const RECONNECT_MS = 30000;
const restarting = (e) => e instanceof TypeError || [502, 503, 504].includes(e.status);
async function patiently(path, { waiting, stale } = {}) {
  const t0 = Date.now();
  for (let i = 0; ; i++) {
    try { return await call('GET', path); } catch (e) {
      const pause = Math.min(2000, 500 * 2 ** i);
      if (!restarting(e) || S.halted || (stale && stale()) || Date.now() - t0 + pause > RECONNECT_MS) throw e;
      if (!i && waiting) waiting();
      await new Promise((resolve) => { setTimeout(resolve, pause); });
    }
  }
}

// An error line in place of a view, with a Retry button.
const failed = (text, retry) => [h('p', { class: 'empty' }, text),
  h('button', { type: 'button', class: 'btn small retry-load', onclick: retry }, 'Retry')];

function toast(text) {
  const el = $('toast');
  el.textContent = text;
  el.hidden = false;
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => { el.hidden = true; }, 6000);
}

/* -- Text: cleaning, inline markup, blocks -------------------------- */

// Characters that change how text displays without being seen: shown as
// a visible mark on cards, as the core's card_text.clean does.
const HIDDEN_RE = /[\p{Cc}\p{Cf}\p{Co}\p{Cs}\p{Cn}\u034F\u115F\u1160\u17B4\u17B5\u180B-\u180F\u2800\u3164\uFFA0\uFFF9-\uFFFB\u{E0100}-\u{E01EF}]/gu;

function clean(text, keepInert) {
  const s = String(text ?? '').replace(/\r\n|[\r\u2028\u2029\x85\x0b\x0c]/g, '\n');
  return s.replace(HIDDEN_RE, (ch, at, all) => {
    if (ch === '\t' || ch === '\n') return ch;
    if (keepInert && (ch === '\uE000' || ch === '\uE001')) return ch;
    if (ch === '\u200D' || ch === '\u200C') {
      const prev = [...all.slice(0, at)].pop() || '';
      const next = String.fromCodePoint(all.codePointAt(at + 1) || 32);
      const ok = ch === '\u200D'
        ? /[\p{So}\p{Sk}\uFE0F]/u.test(prev) && /[\p{So}\p{Sk}\uFE0F]/u.test(next)
        : prev > '\x7f' && next > '\x7f' && /\p{L}/u.test(prev) && /\p{L}/u.test(next);
      if (ok) return ch;
    }
    return `[U+${ch.codePointAt(0).toString(16).toUpperCase().padStart(4, '0')}]`;
  });
}

// One line of `text` to read, cut on a word with an ellipsis past `limit`. The bot's cut marker (card_text.CUT_MARK: a
// value cut for a model, or upstream) reads as the ellipsis too: a person never sees "[cut: N more characters]".
const CUT_RE = /\s*\[cut: \d+ more characters\](\uE001?)$/;
const unCut = (t) => { const m = CUT_RE.exec(t || ''); return m ? `${t.slice(0, m.index).replace(/\s+\S*$/, '')}\u2026${m[1]}` : t || ''; };
function oneLine(text, limit = 300, keepInert = false) {
  const flat = unCut(clean(text, keepInert).split(/\s+/).filter(Boolean).join(' '));
  if (!limit || flat.length <= limit) return flat;
  let head = flat.slice(0, limit - 1).replace(/\s+\S*$/, (m) => (m.length < limit / 2 ? '' : m)).replace(/[\s,;:-]+$/, '');
  if (head.lastIndexOf('\uE000') > head.lastIndexOf('\uE001')) head += '\uE001';
  return `${head}\u2026`;
}

const stripInert = (s) => String(s ?? '').replace(/[\uE000\uE001]/g, '');

const INLINE = {
  inert: /\uE000(?<inert>[^\uE000\uE001]*)\uE001/,
  code: /(?<tick>`+)(?<code>[^\n]+?)\k<tick>(?!`)/,
  mdlink: /\[(?<label>[^\]\n]+)\]\((?<href>[^()\s]+)\)/,
  angle: /<(?<aurl>(?:https?|mailto):[^|>\s]+)(?:\|(?<alabel>[^>\n]*))?>/,
  // A mention shows its name: @**Name**, and @**Name|id** or #**stream** in imported history.
  mention: /(?<sigil>[@#])_?\*\*(?<mention>[^*|\n]+?)(?:\|\d+)?\*\*/,
  bold: /\*\*(?=\S)(?<bold>[^\n]*?\S)\*\*/,
  strike: /~~(?=\S)(?<strike>[^\n]*?\S)~~/,
  star: /(?<![\w*])\*(?=[^\s*])(?<star>[^*\n]*?[^\s*])\*(?![\w*])/,
  under: /(?<![\w_])_(?=[^\s_])(?<under>[^_\n]*?[^\s_])_(?![\w_])/,
  tilde: /(?<![\w~])~(?=[^\s~])(?<tilde>[^~\n]*?[^\s~])~(?![\w~])/,
  emoji: /:(?<emoji>[a-z0-9_+-]+):/,
  url: /(?<url>\bhttps?:\/\/[^\s<>]*[^\s<>.,;:!?'")\]*_~])/,
};
const join = (names) => names.map((n) => INLINE[n].source).join('|');
// Markdown is the text the store holds, history imported from Zulip too; card
// text is Slack mrkdwn as the card builders write it (*bold*, _italic_, <url|label>).
const MD_SRC = join(['inert', 'code', 'mdlink', 'angle', 'mention', 'bold', 'strike', 'star', 'emoji', 'url']);
const CARD_SRC = join(['inert', 'code', 'angle', 'bold', 'strike', 'star', 'under', 'tilde', 'emoji', 'url']);

// The addresses of this app, each with its base path and a slash: this page's,
// the bot's own (public_url, which its links carry, and which the website's
// copy or a page on the bot's machine does not share) and the relay's copy of
// this browser's pairing.
function appBases() {
  const rec = T.rec || (RELAY && RELAY.rec);
  return [location.origin + BASE, S.me && S.me.public_url, rec && rec.relay].filter(Boolean).flatMap((u) => {
    try { const a = new URL(u); return [a.origin + a.pathname.replace(/\/+$/, '') + '/']; } catch { return []; }
  });
}

// The #/ route of a link into this app at any of its addresses, else ''.
function ownRoute(url) {
  if (!/^(https?:\/\/|\/(?!\/))/i.test(url)) return '';
  let u;
  try { u = new URL(url, location.href); } catch { return ''; }
  return /^#\/[^#]+$/.test(u.hash) && !u.search && !u.username && appBases().includes(u.origin + u.pathname) ? u.hash : '';
}

// A permalink into this app opens in it, in place, also installed; any other
// link opens in the browser, outside the app's window.
function link(url, label) {
  const route = ownRoute(url);
  if (!route && !/^(https?:|mailto:)/i.test(url)) return null;
  return h('a', route ? { href: route } : { href: url, target: '_blank', rel: 'noopener noreferrer' }, label || url);
}

function emojiNode(name) {
  const glyph = EMOJI[name];
  return glyph ? h('span', { class: 'emoji', title: `:${name}:`, role: 'img', 'aria-label': name }, glyph) : null;
}

// A labelled link's target as a card shows it: whole up to 60 characters; a longer
// one (an Outlook link's id) shows its site, read from the address, and all of it on hover.
function shownTarget(url) {
  let u;
  try { u = new URL(url); } catch { return url; }
  return url.length <= 60 || !/^https?:$/.test(u.protocol) ? url : `${u.protocol}//${u.host}/…`;
}

// Appends `text` to `out` with inline markup; card mode reads Slack mrkdwn
// and shows a labelled link's target, so a label cannot hide where it goes.
function inline(text, card, out) {
  const re = new RegExp(card ? CARD_SRC : MD_SRC, 'g');
  const wrap = (tag, inner) => inline(inner, card, h(tag));
  let last = 0;
  let m;
  while ((m = re.exec(text))) {
    if (m.index > last) out.append(text.slice(last, m.index));
    last = re.lastIndex;
    const g = m.groups;
    if (g.inert !== undefined) out.append(h('code', { class: 'inert' }, g.inert));
    else if (g.code !== undefined) {
      const c = g.code;
      out.append(h('code', {}, /^ .*\S.* $/.test(c) ? c.slice(1, -1) : c));
    } else if (g.href !== undefined) out.append(link(g.href, g.label) || m[0]);
    else if (g.aurl !== undefined) {
      const label = (g.alabel || '').trim();
      if (card && label) {
        const a = link(g.aurl, shownTarget(g.aurl));
        if (a && a.textContent !== g.aurl) a.title = g.aurl;
        out.append(label + ' (', a || g.aurl, ')');
      }
      else out.append(link(g.aurl, label) || m[0]);
    } else if (g.mention !== undefined) out.append(h('span', { class: 'mention' }, g.sigil + g.mention));
    else if (g.bold !== undefined) out.append(wrap('strong', g.bold));
    else if (g.strike !== undefined) out.append(wrap('s', g.strike));
    else if (g.star !== undefined) out.append(wrap(card ? 'strong' : 'em', g.star));
    else if (g.under !== undefined) out.append(wrap('em', g.under));
    else if (g.tilde !== undefined) out.append(wrap('s', g.tilde));
    else if (g.emoji !== undefined) {
      const node = emojiNode(g.emoji);
      if (node) out.append(node);
      else { // not an emoji: keep the text, and let its closing colon open the next one
        out.append(':' + g.emoji);
        last = re.lastIndex = re.lastIndex - 1;
      }
    } else if (g.url !== undefined) out.append(link(g.url) || g.url);
  }
  if (last < text.length) out.append(text.slice(last));
  return out;
}

const FENCE_RE = /^ {0,3}(`{3,}|~{3,})\s*(.*)$/;
const HEADING_RE = /^ {0,3}(#{1,6})\s+(.*?)\s*#*\s*$/;
const RULE_RE = /^ {0,3}([-*_])(\s*\1){2,}\s*$/;
const QUOTE_RE = /^ {0,3}>/;
const LIST_RE = /^(\s*)([-*+]|\d{1,9}[.)])\s+(.*)$/;
const TABLE_RE = /^\s*\|.*\|\s*$/;
const startsBlock = (ln) => FENCE_RE.test(ln) || HEADING_RE.test(ln) || RULE_RE.test(ln)
  || QUOTE_RE.test(ln) || LIST_RE.test(ln);

function list(lines, i, out) {
  const ordered = /\d/.test(LIST_RE.exec(lines[i])[2]);
  const el = h(ordered ? 'ol' : 'ul');
  const start = parseInt(LIST_RE.exec(lines[i])[2], 10);
  if (ordered && start !== 1) el.setAttribute('start', String(start));
  let li = null;
  for (; i < lines.length; i++) {
    const m = LIST_RE.exec(lines[i]);
    if (m && /\d/.test(m[2]) === ordered) {
      const depth = Math.min(3, Math.floor(m[1].replace(/\t/g, '  ').length / 2));
      li = h('li', depth ? { class: 'd' + depth } : {});
      el.append(inline(m[3], false, li));
    } else if (!m && li && /^\s+\S/.test(lines[i])) {
      li.append(h('br'));
      inline(lines[i].trim(), false, li);
    } else break;
  }
  out.append(el);
  return i;
}

function table(lines, i, out) {
  const cells = (ln) => ln.trim().replace(/^\|/, '').replace(/\|$/, '').split('|').map((c) => c.trim());
  const head = h('tr', {}, cells(lines[i]).map((c) => inline(c, false, h('th'))));
  const body = h('tbody');
  for (i += 2; i < lines.length && TABLE_RE.test(lines[i]); i++) {
    body.append(h('tr', {}, cells(lines[i]).map((c) => inline(c, false, h('td')))));
  }
  out.append(h('div', { class: 'table-wrap' }, h('table', {}, h('thead', {}, head), body)));
  return i;
}

// The stored Markdown to a fragment: fences (and imported history's spoiler and
// quote fences), headings, rules, quotes, lists, pipe tables and paragraphs.
function markdown(text) {
  const out = document.createDocumentFragment();
  const lines = String(text ?? '').replace(/\r\n?/g, '\n').split('\n');
  let i = 0;
  while (i < lines.length) {
    const ln = lines[i];
    let m;
    if (!ln.trim()) { i++; continue; }
    if ((m = FENCE_RE.exec(ln))) {
      const close = new RegExp(`^ {0,3}\\${m[1][0]}{${m[1].length},}\\s*$`);
      const body = [];
      for (i++; i < lines.length && !close.test(lines[i]); i++) body.push(lines[i]);
      i++;
      const info = m[2].trim();
      const src = body.join('\n');
      if (/^spoiler\b/.test(info)) {
        out.append(h('details', { class: 'spoiler' },
          h('summary', {}, info.slice(7).trim() || 'Hidden text'), markdown(src)));
      } else if (info === 'quote') out.append(h('blockquote', {}, markdown(src)));
      else out.append(h('div', { class: 'code-box' }, h('pre', {}, h('code', {}, src)),
        h('button', { type: 'button', class: 'btn small code-copy', 'aria-label': 'Copy this block', onclick: () => copyText(src) }, 'Copy')));
    } else if ((m = HEADING_RE.exec(ln))) {
      out.append(inline(m[2], false, h('h' + Math.min(6, m[1].length + 2))));
      i++;
    } else if (RULE_RE.test(ln)) {
      out.append(h('hr'));
      i++;
    } else if (QUOTE_RE.test(ln)) {
      const q = [];
      while (i < lines.length && QUOTE_RE.test(lines[i])) q.push(lines[i++].replace(/^ {0,3}> ?/, ''));
      out.append(h('blockquote', {}, markdown(q.join('\n'))));
    } else if (LIST_RE.test(ln)) {
      i = list(lines, i, out);
    } else if (TABLE_RE.test(ln) && /^\s*\|?\s*:?-{2,}/.test(lines[i + 1] || '')) {
      i = table(lines, i, out);
    } else {
      const p = h('p');
      do {
        if (p.firstChild) p.append(h('br'));
        inline(lines[i++], false, p);
      } while (i < lines.length && lines[i].trim() && !startsBlock(lines[i]));
      out.append(p);
    }
  }
  return out;
}

// Card text (a title, a line, the footer, a status): cleaned, inert spans
// kept literal, each line inline only, so nothing in it opens a block.
function cardText(text, cls) {
  const box = h('div', { class: cls || 'card-line' });
  clean(text, true).split('\n').filter((ln) => ln.trim()).map(unCut).forEach((ln, k) => {
    if (k) box.append(h('br'));
    inline(ln, true, box);
  });
  return box;
}

function emojify(s) {
  return s.replace(/:([a-z0-9_+-]+):/g, (all, n) => EMOJI[n] || all);
}

function plainLine(text) {
  const line = String(text ?? '').split('\n').map((s) => s.trim()).find(Boolean) || '';
  return emojify(stripInert(line)
    .replace(/^(?:[>#]+\s*)+/, '')
    .replace(/\[([^\]]*)\]\([^)\s]*\)/g, '$1')
    .replace(/<[^<>|\s]+\|([^<>]*)>/g, '$1')
    .replace(/([@#])_?\*\*([^*|\n]+?)(?:\|\d+)?\*\*/g, '$1$2')
    .replace(/[*~`]|(?<!\w)_|_(?!\w)/g, ''));
}

function threadTitle(m) {
  if (!m) return '';
  if (m.deleted) return 'You removed this message';
  let t = m.title || S.names.get(tkey(m.channel, threadOf(m))) || ''; // the name the owner gave it
  if (!t && m.card && m.card.title) t = plainLine(String(m.card.title).replace(/^\s*:(?:lock|locked):\s*/, ''));
  if (!t) t = plainLine(m.text);
  if (!t && m.file) t = m.file.name || 'File';
  return (t.length > 90 ? t.slice(0, 88) + '...' : t) || '(no text)';
}

/* -- Rendering: times, sizes, files, cards, messages ---------------- */

function when(ts, short) {
  if (!ts) return '';
  const d = new Date(ts * 1000);
  const now = new Date();
  const time = d.toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' });
  if (d.toDateString() === now.toDateString()) return time;
  const opts = (now - d) < 6 * 864e5 ? { weekday: 'short' }
    : { month: 'short', day: 'numeric', ...(d.getFullYear() !== now.getFullYear() ? { year: 'numeric' } : {}) };
  const day = d.toLocaleDateString([], opts);
  return short ? day : `${day} ${time}`;
}

function size(n) {
  if (!(n >= 0)) return '';
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(n < 10240 ? 1 : 0)} KB`;
  return `${(n / 1048576).toFixed(1)} MB`;
}

function fileUrl(f) {
  if (f.id) return `${BASE}/api/files/${enc(f.id)}`;
  return /^https?:/i.test(f.url || '') ? f.url : null;
}

// A picture whose size the server read keeps its room while it loads, so nothing under it moves (app.css). Through the
// relay it has no address yet, and a browser gives a picture with none the room of its alt text: an empty one of its size waits.
function pictureRoom({ width: w, height: hi }, viaRelay) {
  if (![w, hi].every((n) => Number.isInteger(n) && n > 0)) return {};
  return { width: w, height: hi, css: { '--w': `${w}px`, '--ratio': w / hi },
    ...(viaRelay ? { src: `data:image/svg+xml,${enc(`<svg xmlns="http://www.w3.org/2000/svg" width="${w}" height="${hi}"/>`)}` } : {}) };
}

function renderFile(f) {
  const url = fileUrl(f);
  const viaRelay = Boolean(T.relay && f.id); // the bytes come through the transport
  const href = viaRelay ? '#' : url;
  const box = h('div', { class: 'file' });
  if (url && /^image\//.test(f.mimetype || '')) {
    box.append(h('a', { href, target: '_blank', rel: 'noopener' },
      h('img', { src: viaRelay ? null : url, alt: f.name || 'image', loading: 'lazy', ...pictureRoom(f, viaRelay) })));
  }
  const label = [emojiNode('paperclip'), ' ', h('span', { class: 'file-name' }, f.name || 'file'),
    f.size != null ? h('span', { class: 'size' }, size(f.size)) : null];
  box.append(url ? h('a', { class: 'file-link', href, download: f.name || true }, label)
    : h('span', { class: 'file-link' }, label));
  if (url && f.id && HANDOFF_FILE.test(f.name || '')) box.append(claudeButton(f));
  const sheet = url && homeScreenIOS();
  if (viaRelay) relayFile(f, box, !sheet);
  if (sheet) {
    for (const a of box.querySelectorAll('a')) {
      a.removeAttribute('target');
      a.addEventListener('click', (e) => { e.preventDefault(); fileSheet(f); });
    }
  }
  return box;
}

// A handoff file for the Claude app (skills/claude-handoff.md): one tap
// hands it to the share sheet, where the owner picks Claude. The file is
// fetched when the button shows, once per file, since iOS shares only while
// a tap is fresh; where the page cannot share a file, the button saves it.
const HANDOFF_FILE = /.\.claude\.md$/i;
const handoffs = new Map(); // file id -> the fetch of its bytes
function claudeButton(f) {
  const btn = h('button', { type: 'button', class: 'btn primary small to-claude-file', disabled: true }, 'Getting the file\u2026');
  let got = handoffs.get(f.id);
  if (!got) {
    got = fetchFile(f);
    handoffs.set(f.id, got);
    got.catch(() => handoffs.delete(f.id));
  }
  got.then((file) => {
    btn.disabled = false;
    if (navigator.canShare && navigator.canShare({ files: [file] })) {
      btn.textContent = 'Send to Claude';
      btn.onclick = () => navigator.share({ files: [file] }).catch((e) => { if (e.name !== 'AbortError') toast(`Not shared: ${e.message}`); });
      return;
    }
    btn.textContent = 'Save for Claude';
    btn.onclick = () => {
      const u = URL.createObjectURL(file), a = h('a', { href: u, download: file.name });
      document.body.append(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(u), 60000);
    };
  }).catch((e) => {
    btn.textContent = 'Could not get the file';
    btn.title = e.message;
  });
  return btn;
}

// In the iPhone or iPad home-screen app a link to a file takes the app's
// only window to the file, and that window has no back button: the app is
// stuck until it is closed (issue #294). There a tap on a file opens this
// sheet instead, and Save hands the file to the share sheet (Save to Files,
// AirDrop, another app), which returns to the chat. The file is fetched
// when the sheet opens and shared on the Save tap: iOS lets a page share
// only while a tap is fresh, and a fetch can outlast that.
const homeScreenIOS = () => navigator.standalone === true;

async function fetchFile(f) {
  const res = await T.api('GET', `/files/${enc(f.id)}`);
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
  const type = String(res.headers.get('content-type') || f.mimetype || '').split(';')[0].trim();
  return new File([await res.arrayBuffer()], f.name || 'file', { type: type || 'application/octet-stream' });
}

function fileSheet(f) {
  if (!f.id) {
    // A file another service holds: the browser outside the app opens it.
    if (fileUrl(f)) window.open(fileUrl(f), '_blank', 'noopener');
    return;
  }
  let dlg = $('file-sheet');
  if (!dlg) {
    dlg = h('dialog', { id: 'file-sheet', 'aria-labelledby': 'file-sheet-title' });
    dlg.addEventListener('click', (e) => { if (e.target === dlg) dlg.close(); });
    document.body.append(dlg);
  }
  const status = h('p', { class: 'note', 'aria-live': 'polite' }, 'Getting the file\u2026');
  const close = h('button', { type: 'button', class: 'btn', onclick: () => dlg.close() }, 'Close');
  const save = h('button', { type: 'button', class: 'btn primary', disabled: true }, 'Save');
  dlg.replaceChildren(h('div', { class: 'sheet' },
    h('h2', { id: 'file-sheet-title' }, f.name || 'file'),
    f.size != null ? h('p', { class: 'size' }, size(f.size)) : null,
    status, h('div', { class: 'dialog-actions' }, close, save)));
  if (!dlg.open) dlg.showModal();
  const shown = dlg.firstChild;
  fetchFile(f).then((file) => {
    if (dlg.firstChild !== shown) return; // another file's sheet replaced this one
    if (!(navigator.canShare && navigator.canShare({ files: [file] }))) {
      status.textContent = 'This device cannot save files from the app. Open the chat in Safari to download it.';
      return;
    }
    status.textContent = '';
    save.disabled = false;
    save.onclick = async () => {
      try {
        await navigator.share({ files: [file] });
        dlg.close();
      } catch (e) {
        if (e.name !== 'AbortError') status.textContent = `Could not save the file: ${e.message}`;
      }
    };
  }).catch((e) => {
    if (dlg.firstChild === shown) status.textContent = `Could not fetch the file: ${e.message}`;
  });
}

// Through the relay a stored file has no address the phone can reach: an
// image shows from a blob, and a link takes the blob's address on a tap.
// A blob page has this page's origin, so only a raster image keeps its
// type; anything else (SVG, HTML) is plain bytes, and every link downloads.
const RASTER = /^image\/(png|jpeg|gif|webp)$/;
function relayFile(f, box, links = true) {
  let got = null;
  const blob = () => (got ||= T.api('GET', `/files/${enc(f.id)}`).then(async (res) => {
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const type = String(res.headers.get('content-type') || '').split(';')[0].trim().toLowerCase();
    return URL.createObjectURL(new Blob([await res.arrayBuffer()], { type: RASTER.test(type) ? type : 'application/octet-stream' }));
  }).catch((e) => { got = null; throw e; }));
  const img = box.querySelector('img');
  if (img) blob().then((u) => { img.src = u; if (links) img.parentElement.href = u; }).catch(() => img.removeAttribute('src'));
  if (!links) return; // the home-screen file sheet takes the taps (fileSheet)
  for (const a of box.querySelectorAll('a')) {
    a.setAttribute('download', f.name || 'file');
    a.removeAttribute('target');
    a.addEventListener('click', async (e) => {
      if (a.href.startsWith('blob:')) return;
      e.preventDefault();
      try { a.href = await blob(); a.click(); } catch (err) { toast(`Could not fetch the file: ${err.message}`); }
    });
  }
}

const norm = (w) => String(w || '').toLowerCase().split(/\s+/).filter(Boolean).join(' ');

// The action a check selects and the one a cross selects, as cards.py
// picks them: the primary is styled primary (else the first action, unless
// the card has no default); the cancel carries a cancel word, else it is
// the first danger action that is not the primary.
function primaryId(card, withDefault) {
  const acts = card.actions || [];
  const p = acts.find((a) => a.style === 'primary');
  if (p) return p.id;
  return acts.length && withDefault ? acts[0].id : null;
}

function cancelId(card) {
  const acts = card.actions || [];
  const w = acts.find((a) => CANCEL_WORDS.includes(norm(a.word)));
  if (w) return w.id;
  const prim = primaryId(card, true);
  const d = acts.find((a) => a.style === 'danger' && a.id !== prim);
  return d ? d.id : null;
}

// The owner's passkey (docs/webchat.md, A passkey for Send): base64url both ways.
const b64u = (buf) => btoa(String.fromCharCode(...new Uint8Array(buf))).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
const unB64u = (text) => Uint8Array.from(atob(text.replace(/-/g, '+').replace(/_/g, '/')), (c) => c.charCodeAt(0));

// The day pass the gate gave this device after a signed send: kept here,
// on the device, and sent with a Send tap in place of a new signature. It
// lies in IndexedDB sealed with a key WebCrypto made non-extractable; Web
// Storage holds none of it. With no storage the device signs each send.
const passGet = async () => {
  try {
    const r = await idb('readonly', (st) => st.get('send-pass'));
    return r ? new TextDecoder().decode(await crypto.subtle.decrypt({ name: 'AES-GCM', iv: r.iv }, r.key, r.ct)) : '';
  } catch { return ''; }
};
const passSet = async (value) => {
  try {
    if (!value) return void await idb('readwrite', (st) => st.put(null, 'send-pass')); // over: an empty place
    const key = await crypto.subtle.generateKey({ name: 'AES-GCM', length: 256 }, false, ['encrypt', 'decrypt']);
    const iv = crypto.getRandomValues(new Uint8Array(12));
    const ct = await crypto.subtle.encrypt({ name: 'AES-GCM', iv }, key, new TextEncoder().encode(value));
    await idb('readwrite', (st) => st.put({ key, iv, ct }, 'send-pass'));
  } catch { /* not kept */ }
};

// A passkey answers only on the address it was made for (docs/webchat.md, A passkey for Send). /api/me brings the
// addresses the bot remembers, which can be old or wrong, so they add a hint beside Send and never take it away. The
// gate's request to sign, the answer to a tap, says where the passkeys work now: when it names no key of this address,
// the card says where and opens itself there, and nothing is signed or sent here. A day pass is this address's own.
const PROOF_ACTS = new Set(['approve_send', 'approve_schedule_send', 'approve_bulk_send']);
Object.assign(S, { keyOrigins: null });
const hostOf = (o) => { try { return new URL(o).host; } catch { return String(o || ''); } };
const keysAway = () => (S.keyOrigins && S.keyOrigins.length && !S.keyOrigins.includes(location.origin) ? S.keyOrigins : null);
const appAt = (origin) => ((S.me && S.me.apps) || []).find((a) => new URL(a).origin === origin) || `${origin}/`; // the app's address there, its path included
const cardHash = (msg) => `#/${enc(msg.channel)}/${enc(msg.thread_key || msg.id)}/${enc(msg.id)}`;
const thereLink = (msg, origin, label = 'Open this there') => h('a', { class: 'btn primary card-there', href: `${appAt(origin)}${cardHash(msg)}`,
  target: '_blank', rel: 'noopener' }, label);
// Beside Send: before a tap one hint, with no link; after the gate's answer the way to the passkey's address.
function awayPart(msg, origins, tapped) {
  const there = origins[0];
  if (!tapped) return h('div', { class: 'card-away', role: 'note' }, h('p', {}, `Your passkey was made at ${hostOf(there)}. Send may ask you to go there.`));
  return h('div', { class: 'card-away', role: 'alert' }, h('p', {},
    `Your passkey works at ${hostOf(there)}. This window is at ${location.host}. Your draft is safe; nothing was sent.`),
  h('div', { class: 'card-actions' }, thereLink(msg, there),
    h('button', { type: 'button', class: 'btn plain small', onclick: () => passkeyHere() }, 'Use a passkey on this address too')));
}
// Settings at its passkey row, with what a passkey here takes.
function passkeyHere() {
  openSettings();
  const row = $('passkey-row');
  if (row.hidden) return;
  $('passkey-detail').textContent = `Tap here to make one on this device. Then one command on the computer ${B.product} runs on turns it on.`;
  row.focus();
}

// The device signs the gate's request for a send (Face ID, a finger, the
// device's code). Only a passkey made on this address can answer: the
// caller reads the request's own addresses first (away, in act).
async function passkeySign(ask) {
  const mine = (ask.keys || []).filter((k) => k.origin === location.origin);
  if (!mine.length) throw Object.assign(new Error('not on this address'), { away: true });
  const got = await navigator.credentials.get({ publicKey: {
    challenge: unB64u(ask.challenge), rpId: mine[0].rp_id, userVerification: 'required', timeout: 60000,
    allowCredentials: mine.map((k) => ({ type: 'public-key', id: unB64u(k.id) })) } });
  return { challenge: ask.challenge, assertion: { id: b64u(got.rawId), authenticator_data: b64u(got.response.authenticatorData),
    client_data_json: b64u(got.response.clientDataJSON), signature: b64u(got.response.signature) } };
}

// What a press got (its note, a device's prompt to answer again), by card: a redraw draws it until the card changes.
Object.assign(S, { cardSaid: new Map() });
const saidOf = (m) => { const x = S.cardSaid.get(m.id); return x && x.at === m.updated_at ? x : {}; };
async function act(msg, body, box) {
  const controls = [...box.querySelectorAll('.card-actions button, .card-actions select, .card-actions input')];
  const note = box.querySelector('.card-note');
  const say = (text, ask = null) => { note.textContent = text; box.proofAsk = ask; S.cardSaid.set(msg.id, { at: msg.updated_at, text, ask }); };
  let at; // when the press went: the stream's word of it can come before the reply does
  const post = (b) => { at = Date.now(); return call('POST', `/cards/${enc(msg.channel)}/${enc(msg.id)}/actions`, b); };
  controls.forEach((c) => { c.disabled = true; });
  note.textContent = 'Working...';
  box.dataset.acting = ''; // on its way: a redraw keeps this card as it is (drawItem, renderThread)
  // The item it is pressed from, known before the press goes: the answer can come by the stream before the reply does.
  const ref = (box.closest('[data-item]') || {}).dataset?.item || (box.closest('.h-block') || {}).dataset?.ref || (box.closest('#item') ? S.item : '');
  if (ref) S.pressed.set(msg.id, ref);
  try {
    // A send with a passkey installed: the first answer is the request to
    // sign (428); the tap goes again with the device's answer. A device
    // that wants a fresh tap for its prompt keeps the request for it.
    // After one signed send the gate hands this device a day pass: the
    // next sends carry it, with no prompt, until it ends.
    let r;
    const away = (ask) => { // the passkeys are for another address: say where, sign and send nothing
      S.keyOrigins = [...new Set((ask.keys || []).map((k) => k.origin).filter(Boolean))];
      if (!keysAway()) { // this address: no card keeps the hint
        document.querySelectorAll('.card-away').forEach((x) => x.remove());
        return false;
      }
      note.textContent = '';
      S.cardSaid.set(msg.id, { at: msg.updated_at, text: '', away: true });
      box.querySelector('.card-away')?.remove();
      note.before(awayPart(msg, keysAway(), true));
      drawLater(() => { if (inThread()) renderThread(); else redraw(); }); // the other Send cards say it before a tap
      return true;
    };
    try {
      r = await post(box.proofAsk ? { ...body, proof: await passkeySign(box.proofAsk) } : body);
    } catch (e) {
      if (e.status !== 428 || !e.proof) throw e;
      if (away(e.proof)) return;
      const ask = e.proof, held = ask.pass_ok ? await passGet() : '';
      if (held) {
        try { r = await post({ ...body, proof: { challenge: ask.challenge, pass: held } }); } catch (e1) {
          if (e1.status !== 428 || !e1.passEnded) throw e1;
          await passSet(''); // over: the device signs the request it has
        }
      }
      if (!r) {
        note.textContent = 'Confirm on this device...';
        try { r = await post({ ...body, proof: await passkeySign(ask) }); } catch (e2) {
          if (e2.name !== 'NotAllowedError' && e2.name !== 'SecurityError') throw e2;
          say('Nothing was sent. Tap again to confirm on this device.', ask);
          return;
        }
      }
    }
    if (r && r.pass) passSet(r.pass);
    say(`Received. The card updates when ${B.assistant} answers.`);
    if (S.es && S.es.expect) S.es.expect(at); // its answer comes by the stream
    if (ref) hold(ref, false); // its row shows Working until the answer, then leaves (reqNews; an answer first holds)
    // A button that opens a window (Edit) answers it here once Tacitus has it.
    const w = r && r.trigger ? await call('GET', `/modals/${enc(r.trigger)}`) : null;
    if (w && w.modal) { say(''); openModal(r.trigger, w.modal); }
  } catch (e) { // a refusal the bot words (a day out of its range) in its own words
    S.pressed.delete(msg.id);
    say(e.status === 403 && T.relay ? noCards() : e.status === 400 ? e.message : `Nothing was done: ${e.message}`);
  } finally {
    controls.forEach((c) => { c.disabled = false; });
    delete box.dataset.acting;
    if (S.homeOpen) drawItem(S.homeOpen); // what changed while it was on its way
  }
}

// A label's words without its emoji; one with no name (empty, or "Submitted: " with the name missing) is never drawn.
const labelWords = (a) => oneLine(stripInert(a.label || '').replace(/^\s*:[a-z0-9_+-]+:\s*/, ''), 80);
const named = (a) => /[^\s:]/.test(labelWords(a)) && !/:$/.test(labelWords(a));

// A day to pick, the one control wherever Tacitus asks for a date (a card action's `date`: proposed, min, max; a Home
// choice or step with `input: "date"`; a window's `datepicker`): a native date field within min and max at the proposed
// day, and the button that sends it says the day in words; no free text. The day and a card's open control are kept by
// place (S.days), so a redraw draws them as they were. A window's field has no Use: its Save sends, the words under it.
Object.assign(S, { days: new Map() });
const isDay = (a) => Boolean(a && a.date && a.date.min);
const dayOk = (v, o) => /^\d{4}-\d\d-\d\d$/.test(v || '') && !(o.min && v < o.min) && !(o.max && v > o.max);
const dayState = (key, o) => S.days.get(key) || S.days.set(key, { value: dayOk(o.proposed, o) ? o.proposed : '' }).get(key);
const dayWords = (iso, [y, m, d] = iso.split('-').map(Number)) => new Date(y, m - 1, d).toLocaleDateString('en-US', {
  weekday: 'short', month: 'short', day: 'numeric', ...(y !== new Date().getFullYear() ? { year: 'numeric' } : {}) }).replace(',', '');
function dayPick(key, o, send) {
  const st = dayState(key, o), use = send && h('button', { type: 'button', class: 'btn primary day-use', onclick: () => go() });
  const f = h('input', { type: 'date', class: 'card-ask', min: o.min, max: o.max, value: st.value, 'aria-label': o.ask || 'The date',
    enterkeyhint: 'done', oninput: () => sync(), onkeydown: (e) => { if (e.key === 'Enter' && !e.isComposing && use) { e.preventDefault(); go(); } } });
  const hint = h('p', { class: 'day-hint', 'aria-live': 'polite' });
  const sync = () => {
    const ok = dayOk(st.value = f.value, o), words = ok ? dayWords(f.value) : '';
    if (use) Object.assign(use, { textContent: ok ? `Use ${words}` : 'Use this date', disabled: !ok || cardsOff() });
    hint.textContent = ok ? (use ? '' : words) : f.value && o.min && o.max ? `Pick a day from ${dayWords(o.min)} to ${dayWords(o.max)}.` : 'Pick a day.';
  };
  const go = () => { if (use && !use.disabled) Promise.resolve(send(f.value)).then(sync); };
  sync();
  return h('div', { class: 'card-actions day-pick', role: 'group', 'aria-label': o.label || 'Pick a day' }, f, use, hint);
}
// A card's date action: its button opens and shuts the day control under the buttons; Use sends the day as its line.
function dayAction(key, a, btn, send) {
  const st = dayState(key, a.date), part = dayPick(key, { ...a.date, ask: a.ask, label: labelWords(a) }, send);
  const show = () => { part.hidden = !st.open; btn.setAttribute('aria-expanded', String(Boolean(st.open))); };
  btn.setAttribute('aria-controls', part.id = `day-${key.replace(/\s/g, '')}`);
  btn.addEventListener('click', () => { // a menu: one open at a time, closed by a press outside or Escape
    if (st.open) { if (POP.open && POP.open.from === btn) popClose(); else { st.open = false; show(); } return; }
    popOpen({ from: btn, inside: (t) => part.contains(t), close: () => { st.open = false; show(); } });
    st.open = true; show(); part.querySelector('input').focus();
  });
  show();
  return part;
}

// A window a card button opened, in Slack's view shape: its text lines and
// its inputs (text, a choice, or a day); Save sends the inputs back to Tacitus.
function openModal(trigger, view) {
  let dlg = $('modal');
  if (!dlg) {
    dlg = h('dialog', { id: 'modal', 'aria-labelledby': 'modal-title' });
    document.body.append(dlg);
  }
  const txt = (o) => String((o && o.text) || '');
  const fields = [];
  const form = h('form', { novalidate: true }, h('h2', { id: 'modal-title' }, txt(view.title) || 'Edit'));
  for (const b of view.blocks || []) {
    if (b.type === 'context') (b.elements || []).forEach((e) => form.append(cardText(txt(e), 'sheet-note')));
    else if (b.type === 'section' && b.text) form.append(cardText(txt(b.text), 'card-line'));
    else if (b.type === 'input' && b.element) {
      const el = b.element;
      const id = `modal-f${fields.length}`;
      let input;
      if (el.type === 'static_select') {
        const at = el.initial_option ? el.initial_option.value : '';
        input = h('select', { id }, b.optional ? h('option', { value: '' }, '') : null,
          (el.options || []).map((o) => h('option', { value: o.value, selected: o.value === at }, txt(o.text))));
      } else if (el.type === 'datepicker') { // the day control, sent by Save
        const part = dayPick(`${trigger}/${id}`, { proposed: el.initial_date, ask: txt(b.label) }, null);
        form.append(h('label', { for: id }, txt(b.label)), part);
        fields.push([b.block_id, el.action_id, Object.assign(part.querySelector('input'), { id })]);
        continue;
      } else {
        input = h(el.multiline ? 'textarea' : 'input', { id, maxlength: 3000, rows: el.multiline ? 12 : null });
        input.value = el.initial_value || '';
      }
      fields.push([b.block_id, el.action_id, input]);
      form.append(h('label', { for: id }, txt(b.label)), input);
    }
  }
  const err = h('p', { class: 'error', 'aria-live': 'polite' });
  const save = h('button', { type: 'submit', class: 'btn primary' }, txt(view.submit) || 'Save');
  form.append(err, h('div', { class: 'dialog-actions' },
    h('button', { type: 'button', class: 'btn', onclick: () => dlg.close() }, txt(view.close) || 'Cancel'), save));
  form.addEventListener('submit', async (e) => {
    e.preventDefault();
    const values = {};
    for (const [bid, aid, input] of fields) (values[bid] ||= {})[aid] = input.value;
    save.disabled = true;
    err.textContent = '';
    try {
      await call('POST', `/modals/${enc(trigger)}`, { values });
      dlg.close();
      toast(`Saved. The card updates when ${B.assistant} answers.`);
    } catch (x) {
      err.textContent = x.message;
    } finally {
      save.disabled = false;
    }
  });
  dlg.replaceChildren(form);
  if (!dlg.open) dlg.showModal();
  (fields[0] ? fields[0][2] : save).focus();
}

const noCards = () => (T.rec && T.rec.hosted ? `Approve this in ${B.product} on your phone: this computer`
  : `Approve this in ${B.product} on your computer: this phone`) + ' does not press card buttons unless you allow it there.';

// A card's AI sign-in while it runs (`live`): the link opens the company's page in a new tab. Codex gives a code for that
// page, large and with a Copy button; for Claude (`paste`) that page gives the code, and it goes from the field here to
// Claude Code. The bot keeps none of it in the chat, so the app reads it for this card alone and holds it only as long as
// it is drawn: also after the phone loaded the app again. The sign-in of another card is not drawn here. The service's
// words come with it, so the next one needs no change here.
function signinPart(msg) {
  const part = h('div', { class: 'signin', 'aria-live': 'polite' }), old = () => part.replaceChildren(h('p', {}, 'This sign-in no longer works.'));
  let sent = false;
  const load = async (said) => {
    if (!sent) part.replaceChildren(h('p', {}, 'Getting your sign-in...'));
    try {
      const s = (await call('GET', '/settings/signin-live')).signin;
      if (s && s.id === msg.id && s.channel === msg.channel) show(s, said); else if (!sent) old();
    } catch (e) {
      if (sent) setTimeout(() => { if (part.isConnected) load(); }, 3000);
      else part.replaceChildren(h('p', {}, `Could not get your sign-in: ${e.message}`),
        h('button', { type: 'button', class: 'btn small', onclick: () => load() }, 'Try again'));
    }
  };
  const show = (s, said) => {
    if (s.paste && !s.ask) { // the code is with Claude Code: the bot's next words on the card end this
      if (!sent) part.replaceChildren(h('p', {}, `${s.name} checks your code. This can take a minute.`));
      sent = true;
      setTimeout(() => { if (part.isConnected) load(); }, 1500);
      return;
    }
    sent = false;
    const left = h('p', { class: 'signin-left' });
    const tick = () => {
      const min = Math.ceil((s.until * 1000 - Date.now()) / 60000);
      if (min > 0) left.textContent = `${s.paste ? 'This sign-in stays open' : 'It works'} for ${min === 1 ? 'one more minute' : `${min} more minutes`}.`;
      else old();
      if (min <= 0 || !left.isConnected) clearInterval(clock);
    };
    const clock = setInterval(tick, 5000);
    part.replaceChildren(h('a', { class: 'btn primary signin-open', href: s.link, target: '_blank', rel: 'noopener noreferrer' }, `Open ${s.company}`),
      ...(s.paste ? pasted(s, said) : [h('p', {}, 'Then type this code there:'),
        h('div', { class: 'signin-code' }, h('code', {}, s.code),
          h('button', { type: 'button', class: 'btn', onclick: () => copyText(s.code) }, 'Copy'))]),
      left,
      h('p', { class: 'signin-care' }, s.paste ? `The link comes from ${s.name} and opens ${s.company}'s own page. Your code goes to ${s.name} and is kept nowhere else. Never paste a code that someone sent you.`
        : `Type it only on ${s.company}'s own page, and only because you tapped Sign in here. Never type a code that someone sent you. ${s.help}`));
    tick();
  };
  // No form and no name: a browser offers to keep neither the field nor what was in it, and Send empties it first.
  const pasted = (s, said) => {
    const field = h('input', { type: 'text', 'aria-label': `The code from ${s.company}'s page`, autocomplete: 'off', autocapitalize: 'off', autocorrect: 'off', spellcheck: 'false', enterkeyhint: 'send' });
    const send = async () => {
      const code = field.value.trim();
      field.value = '';
      if (!code) return;
      go.disabled = true;
      try {
        const now = (await call('POST', '/settings/signin-live', { channel: msg.channel, id: msg.id, ask: s.ask, code })).signin;
        if (now) show(now); else load();
      } catch (e) { load(e.message); }
    };
    const go = h('button', { type: 'button', class: 'btn', onclick: send }, 'Send');
    field.addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); send(); } });
    return [h('p', {}, 'Sign in there. The page then gives you a code. Copy it, come back and paste it here:'),
      h('div', { class: 'signin-code' }, field, go),
      said || s.again ? h('p', { class: 'error' }, said || `That was not the code from ${s.company}'s page. Copy the long one, with the # in the middle.`) : ''];
  };
  load();
  return part;
}

// The lock marks a card whose press passes the bot's confirmation gate (its token or its stale-card check: a send, a
// meeting, a publish, a plugin's or the browser's write); any other card keeps its own leading emoji.
// The bot says which: it sends `locked` on the card (action_requests.lock), and the app keeps no list of kinds.
function renderCard(msg) {
  const c = msg.card || {};
  const box = h('div', { class: 'card', 'data-kind': c.kind || '' });
  const title = String(c.title || '').replace(/^\s*:(?:lock|locked):\s*/, '');
  const head = cardText(title || 'Confirm', 'card-title');
  if (c.locked === true) head.prepend(emojiNode('lock'), ' ');
  box.append(head);
  if ((c.fields || []).length) {
    const dl = h('dl', { class: 'card-fields' });
    for (const f of c.fields) {
      const limit = RECIPIENT_LABELS.has(norm(f.label)) ? 2000 : 300;
      dl.append(h('dt', {}, oneLine(f.label, 60)),
        h('dd', {}, h('code', { class: 'inert' }, oneLine(stripInert(f.value), limit))));
    }
    box.append(dl);
  }
  for (const ln of c.lines || []) box.append(cardText(ln));
  if (c.live === 'signin' && !(S.me && S.me.card_actions === false)) box.append(signinPart(msg));
  if (c.body) box.append(h('div', { class: 'card-label' }, 'Body'), h('pre', { class: 'card-body' }, clean(c.body)));
  if (c.quoted) {
    box.append(h('details', { class: 'card-quoted' }, h('summary', {}, QUOTED_LABEL),
      h('pre', { class: 'card-body' }, clean(c.quoted))));
  }
  const row = h('div', { class: 'card-actions' });
  const selects = [c.select, ...(c.selects || [])].filter((s) => s && (s.options || []).length);
  for (const s of selects) {
    const sel = h('select', { 'aria-label': oneLine(s.placeholder || 'Choose', 80) },
      h('option', { value: '', disabled: true, selected: true }, oneLine(s.placeholder || 'Choose', 80)));
    for (const o of s.options) {
      const [label, value] = Array.isArray(o) ? o : [o.label, o.value];
      if (named({ label })) sel.append(h('option', { value: String(value ?? '') }, oneLine(stripInert(label), 80)));
    }
    sel.addEventListener('change', () => act(msg, { action_id: s.id, selected: sel.value }, box));
    row.append(sel);
  }
  // An action with `ask` takes one line of the owner's words: the field is
  // above the buttons, and an empty one is a plain press. One that asks for
  // a day opens the day control under the buttons instead (dayAction).
  const acts = (c.actions || []).filter(named), ask = acts.find((a) => a.ask && !isDay(a)), days = [];
  const words = ask && oneLine(ask.ask, 60).replace(/^./, (ch) => ch.toUpperCase());
  const line = ask && h('input', { class: 'card-ask', maxlength: 300, autocomplete: 'off', enterkeyhint: 'send',
    'aria-label': words, placeholder: `${words} (optional)` });
  const press = (a, text = a.ask && line ? line.value.trim() : null) => act(msg, { action_id: a.id, value: a.value ?? '',
    ...(text != null ? { text } : {}) }, box);
  if (line) row.append(line), line.addEventListener('keydown', (e) => { if (e.key === 'Enter' && !e.isComposing) press(ask); });
  const prim = primaryId(c, !c.no_default);
  const canc = cancelId(c);
  for (const a of acts) {
    const cls = a.id === prim ? 'btn primary' : a.id === canc ? 'btn plain' : 'btn';
    const btn = h('button', { type: 'button', class: cls + (a.style === 'danger' ? ' danger' : ''), 'data-action': a.id });
    inline(oneLine(a.label, 80, true), true, btn);
    if (isDay(a)) days.push(dayAction(`${msg.id}/${a.id}`, a, btn, (day) => press(a, day)));
    else btn.addEventListener('click', () => press(a));
    row.append(btn);
  }
  // A press that did not work: the bot's words in the card, which keeps its place.
  if (c.failed) box.append(h('p', { class: 'answer-failed', role: 'alert' }, oneLine(c.failed, 300)));
  if (row.firstChild) box.append(row, ...days);
  // A phone the bot does not let confirm cards (paired on the relay's own
  // origin) sees the buttons but cannot press them.
  const locked = Boolean(row.firstChild && S.me && S.me.card_actions === false);
  if (locked) row.querySelectorAll('button, select, input').forEach((c) => { c.disabled = true; });
  // The passkeys are known for another address: a line under the buttons, and Send stays (awayPart).
  if (!locked && keysAway() && acts.some((a) => PROOF_ACTS.has(a.id))) box.append(awayPart(msg, keysAway(), Boolean(saidOf(msg).away)));
  box.append(h('div', { class: 'card-note', 'aria-live': 'polite' }, locked ? noCards() : saidOf(msg).text || null));
  box.proofAsk = saidOf(msg).ask || null;
  if (c.footer) box.append(cardText(c.footer, 'card-footer'));
  return box;
}

// A file's server path in a reply, which the bot attached below it (reply_files.py), reads as the file's name: a link
// that shows the attachment. The text the bot keeps is unchanged.
const PATH_RE = /(~?\/[^\s`'"<>|()[\]{}*,;]*[^\s`'"<>|()[\]{}*,;.:!?_])/;
function fileNames(frag, m) {
  const files = new Map((S.msgs.get(tkey(m.channel, threadOf(m))) || []).filter((x) => x.author !== 'owner' && x.file
    && (x.seq || 0) > (m.seq || 0)).reverse().map((x) => [x.file.name, x]));
  const walk = document.createTreeWalker(frag, NodeFilter.SHOW_TEXT), hits = [];
  for (let n = walk.nextNode(); n && files.size; n = walk.nextNode()) hits.push(n);
  const f = (p) => p.lastIndexOf('/') > 0 && files.get(p.slice(p.lastIndexOf('/') + 1));
  for (const n of hits) {
    const bits = n.nodeValue.split(PATH_RE), out = bits.map((b, i) => (i % 2 && f(b) ? fileRef(f(b)) : b)).filter(Boolean);
    if (!bits.some((b, i) => i % 2 && f(b))) continue;
    const code = n.parentNode.nodeName === 'CODE' && n.parentNode.childNodes.length === 1 && out.length === 1;
    (code ? n.parentNode : n).replaceWith(...out);
  }
  return frag;
}
const fileRef = (x) => h('a', { class: 'file-ref', href: '#', onclick: (e) => {
  e.preventDefault();
  const box = S.nodes.get(x.id);
  if (box) { box.scrollIntoView({ block: 'nearest' }); (box.querySelector('.file-link') || box).focus(); }
} }, x.file.name);

function renderMsg(m) {
  const own = m.author === 'owner';
  // The message being edited keeps its ring when an event draws it again (a reaction, the bot's check).
  const editing = S.editing && S.editing.id === m.id ? ' editing' : '';
  const el = h('article', { class: `msg ${own ? 'own' : 'bot'} kind-${m.kind || 'message'}${m.deleted ? ' removed' : ''}${editing}`, 'data-id': m.id,
    'data-at': stamp(m) });
  const edited = m.kind === 'message' && !m.deleted && m.updated_at && m.posted_at && m.updated_at - m.posted_at > 1;
  el.append(h('header', { class: 'meta' },
    h('span', { class: 'who' }, own ? 'You' : B.assistant),
    h('time', { datetime: new Date((m.posted_at || 0) * 1000).toISOString() }, when(m.posted_at)),
    edited ? h('span', { class: 'edited' }, 'edited') : null, msgAct(m)));
  if (m.deleted) el.append(h('div', { class: 'text' }, 'You removed this message'));
  else if (m.kind === 'card' && m.card) el.append(renderCard(m));
  else if (m.kind === 'status') el.append(cardText(m.text, 'card status'));
  else {
    // A reply's details (the model, the time, the tool trace) leave the reply while the bot's setting says off; a
    // trace posted on its own then leaves nothing to show (docs/webchat.md, Agent and model details).
    const text = S.showDetails === false && m.details_at != null ? m.text.slice(0, m.details_at) : m.text;
    if (!text && !m.file) el.hidden = true;
    if (text) el.append(h('div', { class: 'text' }, own ? markdown(text) : fileNames(markdown(text), m)));
    if (m.file) el.append(renderFile(m.file));
  }
  const chips = m.deleted ? null : reactionRow(m);
  if (chips) el.append(chips);
  return el;
}

/* -- Channels and threads ------------------------------------------- */

const chan = (id) => S.channels.find((c) => c.id === id);
const KIND_NAMES = { main: 'Ask Tacitus', dm: 'Action requests', sched: 'Scheduling', digest: 'Mail digests' };
const kindName = (kind) => (kind === 'main' ? `Ask ${B.assistant}` : KIND_NAMES[kind]); // Ask takes the assistant's own name
// A project room shows its project's name (the room row's `project`); a room with none, its own name with no "ea-".
const roomSlug = (c) => String(c.name || c.id).replace(/^ea-(?=.)/, '');
const channelName = (c) => (c ? kindName(c.kind) || unCut((c.project || {}).name) || roomSlug(c) : '');
const hashFor = (ch, tk) => '#/' + enc(ch) + (tk ? '/' + enc(tk) : '');

// The thread on screen shows no count while the page is in view: the owner is reading it (readSoon).
const countOf = (k) => (k === tkey(S.channel, S.thread) && tagInView() ? 0 : S.unread.get(k) || 0);
const unreadFor = (ch) => [...S.unread.keys()].reduce((n, k) => n + (k.startsWith(ch + '\n') ? countOf(k) : 0), 0);
// A number in a badge is what waits on the owner, the items Today lists (docs/webchat.md, One number); with Home off, the
// requests that wait for a tap. A new message is a quiet dot with no number.
const waitingAll = () => (homeOn() ? ((S.home || {}).left || []).length : S.channels.reduce((n, c) => n + (c.kind === 'dm' ? c.waiting || 0 : 0), 0));
const newDot = () => h('span', { class: 'new-dot', role: 'img', 'aria-label': 'new messages' });

// The bot's counts for a channel (its row, a `channel` or `read` event, a read's answer) take in every event up to
// their `as_of`: they replace this page's unless the page has taken in a later event of the channel already.
function takeCounts(ch, row) {
  if (!row || !row.unread_threads || (row.as_of || 0) < (S.counted.get(ch) || 0)) return;
  for (const k of [...S.unread.keys()]) if (k.startsWith(ch + '\n')) S.unread.delete(k);
  for (const [tk, n] of Object.entries(row.unread_threads)) S.unread.set(tkey(ch, tk), Number(n) || 0);
  S.counted.set(ch, row.as_of || 0);
}
// The stream brings events in order: the page's counts of a channel take in this event and each one before it.
const passed = (ch, seq) => { if (seq > (S.counted.get(ch) || 0)) S.counted.set(ch, seq); };

// The places and every count from the bot: at the start, back on the screen, and when the stream opens again
// (an iPhone's home-screen app loses its stream while it is away).
async function loadChannels(waiting) {
  S.channels = (await (waiting ? patiently('/channels', { waiting }) : call('GET', '/channels'))) || [];
  S.channels.forEach((c) => takeCounts(c.id, c));
}
const redraw = () => { renderChannels(); renderThreads(); };
const recount = () => loadChannels().then(redraw, () => {});

// The owner reads the thread on screen: the bot marks it read up to the newest message shown here, and its `read`
// event clears the count on every device. Once, a moment after the last cue, while it has a count or a message
// newer than the last mark this page sent.
function readSoon() {
  clearTimeout(readSoon.timer);
  readSoon.timer = setTimeout(() => {
    const ch = S.channel, tk = S.thread, key = tkey(ch, tk);
    const upto = Math.max(0, ...(S.msgs.get(key) || []).map((m) => m.seq || 0));
    if (tagInView() !== `${ch}/${tk}` || !upto || (!S.unread.get(key) && upto <= (S.readTo.get(key) || 0))) return;
    call('POST', `/channels/${enc(ch)}/threads/${enc(tk)}/read`, { upto }) // a failure keeps the count for the next look
      .then((out) => { S.readTo.set(key, upto); takeCounts(ch, out); redraw(); }, () => {});
  }, 400);
}

// The top bar's colours (docs/webchat.md, Home beside the conversation): Everything, then each open project room as
// a chip in its own colour with the number of what waits on the owner there and a dot for a new message; More holds every room's options, the archived ones and New project.
// A chip narrows Home to its project and puts its conversation beside it. In a project the Everything chip counts
// what waits on Home outside it, so a colour never hides work. A muted room shows no dot. The health room is no project (docs/webchat.md, Debug mode): hidden while debug mode is off, and in any
// mode left out of the colours, Everything, the explorer, the counts and Find; the status sheet opens it.
const backstage = (c) => Boolean(c && (c.hidden || c.diagnostic));
const projectRoom = (c) => Boolean(c) && c.kind === 'room' && !backstage(c);
const rooms = () => S.channels.filter((c) => projectRoom(c) && !c.archived).sort((a, b) => channelName(a).localeCompare(channelName(b)));
// The picked colour (S.pick: a room's id, or '' for Everything) is the page's own, apart from the conversation on show:
// a thread opened from Everything leaves Everything picked (route).
Object.assign(S, { pick: '' });
const lensRoom = () => { const c = chan(S.pick); return c && c.kind === 'room' && !c.archived ? c : null; };
// The top bar holds a few projects, never all (docs/webchat.md, Projects are colours): Everything, then as many as fit
// on one line, each whole and none scrolled: the picked one always, then one made while the app is open, then the
// pinned ones, then the ones where something waits on the owner (Home's items there, then unread), then the most
// recently used. They show in name order
// so a chip never moves under the pointer. Projects at the end opens the explorer with all of them and counts the ones
// the bar leaves out. No project: no row at all; one or two: their chips alone.
Object.assign(S, { newRooms: new Set() });
// What waits on the owner in a project, and outside it: one rule (inLens) for the bar, the explorer and the project's Home.
const waitingIn = (c) => (S.home && S.home.left ? S.home.left.filter((it) => inLens(it, c)).length : 0);
const waitingOut = (c) => (S.home && S.home.left ? S.home.left.length - waitingIn(c) : 0);
function chipOrder(lens, all) {
  const out = [], seen = new Set(), add = (c) => { if (c && !seen.has(c.id)) { seen.add(c.id); out.push(c); } };
  add(lens);
  all.filter((c) => S.newRooms.has(c.id)).forEach(add); // one made while the app is open: about to be used
  all.filter((c) => c.pinned).forEach(add);
  all.filter((c) => waitingIn(c) || unreadFor(c.id)).sort((a, b) => waitingIn(b) - waitingIn(a) || unreadFor(b.id) - unreadFor(a.id)).forEach(add);
  [...all].sort((a, b) => (b.last_at || 0) - (a.last_at || 0)).forEach(add);
  return out;
}
// A chip's name that does not fit its chip shows its first words whole and an ellipsis, never a word cut in two (a
// first word too long for the line is cut); the whole name is its title.
function wordFit(el) {
  const nm = el.querySelector('.c-name'), words = nm.textContent.split(' ');
  if (nm.scrollWidth > nm.clientWidth + 1) el.title = nm.textContent;
  while (words.length > 1 && nm.scrollWidth > nm.clientWidth + 1) { words.pop(); nm.textContent = `${words.join(' ').replace(/[\s,;:-]+$/, '')}…`; }
}
function renderChannels() {
  const lens = lensRoom(), main = mainChannel(), all = rooms(), away = lens ? waitingOut(lens) : 0;
  const chip = (c, label, n, fresh, on) => h('a', { class: 'chip' + (on ? ' on' : '') + (c.kind === 'room' ? ' room' : ''), href: hashFor(c.id),
    'aria-current': on ? 'true' : null, 'data-room': c.kind === 'room' ? c.id : null, css: c.color ? { '--room-color': c.color } : null },
  h('span', { class: 'c-name' }, label), n ? h('span', { class: 'badge' + (c.kind === 'room' ? '' : ' muted'),
    'aria-label': `${n} waiting${c.kind === 'room' ? '' : ' outside this project'}` }, String(n)) : null, fresh ? newDot() : null);
  const row = $('channel-list'), every = main ? chip(main, 'Everything', away, lens ? newIn(EVERY, (ch) => ch === lens.id) : earlierNew(EVERY), !lens) : null;
  const had = row.contains(document.activeElement) ? document.activeElement.getAttribute('href') : ''; // a redraw keeps the focus on its chip
  document.body.classList.toggle('no-rooms', !all.length);
  const chips = chipOrder(lens, all).map((c) => chip(c, channelName(c), waitingIn(c), newIn(c.id), c === lens));
  const gap = parseFloat(getComputedStyle(row).columnGap) || 0;
  let room = Infinity, used = 0;
  const fit = () => { room = Math.min(room, row.clientWidth); used = every ? every.offsetWidth : 0;
    let full = false; // in order: a chip that does not fit ends the line, so a later one never takes an earlier one's place
    return room ? chips.filter((el) => { const w = (used ? gap : 0) + el.offsetWidth; if (full || used + w > room) { full = true; return false; } used += w; return true; }) : chips; };
  // One or two projects: their chips alone, unless the line cannot hold them; archived ones count, the explorer is where they wait.
  $('all-rooms').hidden = S.channels.filter(projectRoom).length < 3;
  const label = (left) => { $('all-rooms').textContent = left ? `Projects +${left}` : 'Projects';
    $('all-rooms').setAttribute('aria-label', left ? `Projects: ${left} more not shown` : 'Projects'); };
  let keep = [];
  label(0);
  for (let pass = 0; pass < 3; pass++) { // Projects' count changes its width, and so the row's: fit again in the narrower one
    row.replaceChildren(...[every, ...chips].filter(Boolean));
    if (!pass) chips.forEach(wordFit); // a long name: its first words whole
    keep = fit();
    if ($('all-rooms').hidden && keep.length < chips.length) { $('all-rooms').hidden = false; keep = fit(); }
    if (room && chips.length && !keep.includes(chips[0]) && (lens || !keep.length)) { // the picked one (or the first) always shows: its name shortened to the room left
      Object.assign(chips[0].style, { flex: '0 1 auto', minWidth: '0', maxWidth: `${Math.max(0, room - (every ? every.offsetWidth + gap : 0))}px` });
      wordFit(chips[0]);
      keep.splice(0, keep.length, chips[0]);
    }
    label(all.length - keep.length);
    if (row.clientWidth >= room) break;
  }
  row.replaceChildren(...[every, ...keep.sort((a, b) => a.textContent.localeCompare(b.textContent))].filter(Boolean));
  const back = had && [...row.children].find((el) => el.getAttribute('href') === had);
  if (back) back.focus({ preventScroll: true });
  S.chipW = row.clientWidth;
  document.title = pageTitle();
  talkHead();
}

Object.assign(S, { names: new Map() });
// The names the owner gave conversations, from every list the bot sends: the cards and the header show them.
const noteNames = (rows) => rows.forEach((r) => { if (r.title) S.names.set(tkey(r.channel, threadOf(r)), r.title); });
// The events that change what waits for a tap: a card's arrival or its answer.
const TAP_CUES = new Set(['card', 'status', 'update']);
const conversation = (r, c) => !CARD_KINDS.has(r.kind) && (c.kind !== 'dm' || r.author === 'owner');
const CARD_KINDS = new Set(['card', 'status']);

// Refresh Today and the current channel together so their counts and marks agree.
function renderThreads() {
  if (homeOn()) {
    renderChatSky();
    drawPeek();
    document.title = pageTitle();
    keepField($('thread-list'), () => renderHome($('thread-list')));
  }
  if (S.ready && S.placed && !inThread()) drawRows();
  if (S.item) itemSoon();
}
// Give a file (a phone has no drag) is Home's first row, so it scrolls away with Home.
const giveRow = () => (S.giveRow ||= $('give'));

/* -- Chat (docs/webchat.md, Home beside the conversation) -- */

// Chat shows the selected project's room or the EA channel. Today sits beside chat on wide screens
// and opens as a tray on narrow screens.
// It is a channel of threads (docs/webchat.md, Threads), as Slack's: each thread once, as its first message, oldest at
// the top and the newest by the box, a reply line under each; a tap opens the thread in the same pane, with a row back
// to the channel. The channel's box starts a thread; an open thread's box replies in it.
const WIDE = matchMedia('(min-width: 900px)');
// Today is a pane beside chat on a wide screen and on a phone on its side (body.side); else a tray chat pulls up.
const docked = () => WIDE.matches || document.body.classList.contains('side');
const talkShown = () => !S.halted && !$('today-tray').open && !S.item; // a stopped app shows neither (halt)
const newest = (list) => [...list].sort((a, b) => (b.last_at || b.posted_at || 0) - (a.last_at || a.posted_at || 0));
const topicsOf = (ch) => ((S.threads.get(ch) || {}).list || []).filter((p) => conversation(p, chan(ch) || {}));
const inThread = () => Boolean(S.thread && S.thread !== NEW_THREAD);
// Everything (docs/webchat.md, Everything): with Everything picked the list beside Home holds the threads of every
// conversation (GET /api/everything): the EA channel's and each room's, and Scheduling's that wait on the owner; never
// the DM's or the digests'. One list in a channel's order, each row with its project's colour and name.
const everyPlace = (c) => Boolean(c) && !c.archived && !backstage(c) && ['main', 'room', 'sched'].includes(c.kind);
const listKey = () => (!lensRoom() && (chan(S.channel) || {}).kind === 'main' ? EVERY : S.channel);
const sameRow = (x, ch, tk) => (x.channel || ch) === ch && threadOf(x) === tk;
// Scheduling's threads are Everything's while they wait on the owner: a card that acts, or Needs you off the shelf.
const waitsOn = (p) => { const st = S.states.get(tkey(p.channel, threadOf(p))) || {};
  return [p, ...(p.cards || [])].some(liveCard) || (st.state === 'needs_you' && !st.stale); };
const everyRow = (p) => { const c = chan(p.channel); return everyPlace(c) && (c.kind !== 'sched' || waitsOn(p)); };
// Whether a list (a place's, or Everything's) has a new message, but for the threads `but` names. A muted place says none.
const newIn = (list, but = () => false) => [...S.unread.keys()].some((key) => {
  const [ch, tk] = key.split('\n'), c = chan(ch);
  if (!c || c.muted || !countOf(key) || but(ch, tk)) return false;
  return list !== EVERY ? ch === list : everyPlace(c)
    && (c.kind !== 'sched' || ((S.threads.get(EVERY) || {}).list || []).some((p) => sameRow(p, ch, tk) && waitsOn(p)));
});
// The rows a list has read, and whether a thread below them has a new message: Show earlier says so, and the list's chip.
const rowsRead = (key) => { const th = S.threads.get(key) || {}, floor = th.more ? th.floor || 0 : 0; return (th.list || []).filter((p) => (p.seq || 0) >= floor); };
const earlierNew = (key) => { const th = S.threads.get(key), rows = rowsRead(key);
  return Boolean(th && th.more && !th.loading) && newIn(key, (ch, tk) => rows.some((p) => sameRow(p, ch, tk))); };
// Back from a thread: to the picked project's list, to Everything's from a thread it holds, else to its own place's.
const backHash = () => { const c = chan(S.channel) || {}, main = mainChannel();
  return hashFor(lensRoom() ? S.pick : main && everyPlace(c) ? main.id : S.channel); };
function whereAt(place) {
  if (S.where === place) return;
  S.where = place;
  document.title = pageTitle();
}
function talkHead() {
  const c = chan(S.channel), room = lensRoom(), list = S.msgs.get(tkey(S.channel, S.thread)) || [], open = inThread();
  const name = !c || c.kind === 'main' ? CHAT : channelName(c), away = open && Boolean(c) && c.kind === 'room' && !room;
  $('talk-name').textContent = name;
  const back = room ? channelName(room) : backHash() === hashFor(S.channel) ? name : CHAT;
  $('channel-back-name').textContent = back;
  // Chat is one tap away from any other list and from a thread whose way back goes elsewhere.
  const m = mainChannel();
  $('to-main').hidden = !m || (open ? back === CHAT : !room && (!c || c.kind === 'main'));
  if (m) $('to-main').setAttribute('href', hashFor(m.id));
  $('thread').classList.toggle('in-thread', open);
  if (open) $('recent').hidden = true; // Recent is the list's; drawRecent brings it back with the list
  // A project's thread opened from Everything: the project in the header, a tap that picks it.
  $('thread').classList.toggle('away', away);
  const pj = $('thread-proj');
  pj.hidden = !away;
  if (away && pj.dataset.room !== `${c.id}\n${channelName(c)}\n${c.color}`) {
    pj.dataset.room = `${c.id}\n${channelName(c)}\n${c.color}`;
    pj.replaceChildren(h('span', {}, channelName(c)));
    Object.assign(pj, { href: hashFor(c.id), title: 'Go to this project' });
    pj.setAttribute('aria-label', `Go to ${channelName(c)}`);
    pj.style.setProperty('--room-color', c.color || '');
  }
  $('talk-name').hidden = open;
  $('to-channel').hidden = !open;
  $('thread-title').hidden = !open;
  $('talk-find').hidden = open || !S.channel;
  if (open && list[0]) $('thread-title').textContent = threadTitle(list[0]); // a name the owner gave may come with the list, later
  if (!S.item) whereAt(open ? $('thread-title').textContent || name : name);
  document.body.style.setProperty('--lens', (room && room.color) || 'var(--border-strong)');
  document.body.classList.toggle('lensed', Boolean(room));
  // Something new in the list the way back opens, beside the thread on screen.
  $('back-new').hidden = !open || !newIn(room ? S.pick : m && everyPlace(c) ? EVERY : S.channel, (ch, tk) => ch === S.channel && tk === S.thread);
  $('tag').hidden = open || !c || c.kind !== 'main' || !(rooms().length || roomsOn());
  if (room && S.tag) setTag('');
}

// The channel's rows: each thread once, as its first message, then the cards in it that wait for a tap (so nothing
// that needs the owner hides inside a thread), then its reply line: its mark when it waits on him or is at work, how
// many replies, who wrote last and when, one line of it, and how many are new. A reply in an old thread moves nothing:
// its row stays at its first message's time, and its line and count change. A tap on the row or its line opens it.
const liveCard = (m) => m.kind === 'card' && !m.deleted && Boolean(m.card && ((m.card.actions || []).length || m.card.select) && !m.card.undo);
function threadRow(p) {
  const ch = p.channel || S.channel, c = chan(ch) || {}, tk = threadOf(p), k = tkey(ch, tk), n = countOf(k), st = S.states.get(k) || {};
  // An old one is muted with its age as the bot counts it (from the owner's tap, else the last message): "Needs you · 9 days".
  const word = STICKERS[st.state] && (st.stale ? `${STICKERS[st.state]} · ${ageDays(st.by === 'owner' ? st.at : p.last_at || p.posted_at)}` : STICKERS[st.state]);
  const replies = p.reply_count || 0, last = p.last, cards = (p.cards || []).filter(liveCard);
  const line = h('a', { class: 'rline' + (n ? ' unread' : ''), href: hashFor(ch, tk), title: word ? st.reason || word : null, 'data-channel': ch, 'data-thread': tk },
    word ? h('span', { class: `sticker st-${st.state}` + (st.stale ? ' stale' : ''), role: 'img', 'aria-label': st.reason ? `${word}: ${st.reason}` : word }, word) : null,
    h('span', { class: 'r-n' }, replies ? `${replies} ${replies === 1 ? 'reply' : 'replies'}` : 'Reply'),
    last ? h('span', { class: 'r-who' }, `${last.author === 'owner' ? 'You' : B.assistant} · ${when(last.at, true)}`) : null,
    last && last.text ? h('span', { class: 'r-text' }, plainLine(last.text)) : null,
    draftIn(S.drafts.get(k)) ? h('span', { class: 't-draft' }, 'Draft') : null,
    n ? h('span', { class: 'r-new' }, `${n} new`) : null);
  const head = renderMsg(p), named = p.title || S.names.get(k); // a name the owner gave the thread, over its row
  [head, ...cards.map(renderMsg)].forEach((el) => { S.nodes.set(el.dataset.id, el); });
  if (listKey() === EVERY && c.kind !== 'main') { // Everything: the row's project, its colour and name, by the time
    head.querySelector('.meta time').after(h('span', { class: 'r-proj' + (c.kind === 'room' ? ' room' : ''), css: c.color ? { '--room-color': c.color } : null }, channelName(c)));
  }
  return h('div', { class: 'trow', 'data-channel': ch, 'data-thread': tk }, named ? h('p', { class: 'r-title' }, named) : null, head, ...cards.map((m) => S.nodes.get(m.id)), line);
}
// The channel on show: its loaded threads in order, filtered by the header's words, a button for earlier ones at the
// top (and a read of them when the scroll reaches it); the reading place is kept from the foot through a redraw.
// A list shows the threads from the oldest page read on (its `floor`): one older than that (a late reply in a thread no
// page holds yet) waits for its page.
// A place held from the foot moves the row being read when a row below it changes height (its new messages read
// folds its line): the row at the top of the view is put back where it was. Only a small drift is mended this way:
// a list replaced or reloaded wholesale keeps the foot's place.
const DRIFT = 48;
function viewMark(box) {
  const top = box.getBoundingClientRect().top, el = [...box.querySelectorAll('.trow')].find((r) => r.getBoundingClientRect().bottom > top);
  return el ? { ch: el.dataset.channel, tk: el.dataset.thread, at: el.getBoundingClientRect().top - top } : null;
}
function markBack(box, m) {
  const el = rowEl(m.ch, m.tk), d = el ? el.getBoundingClientRect().top - box.getBoundingClientRect().top - m.at : 0;
  if (Math.abs(d) <= DRIFT) box.scrollTop += d;
}
// The filter reads a thread's title, its first message and its latest reply as loaded; each word it does not find there
// is looked up by the server's full-text index (the Find search), which reads every message of every thread, cards
// included. A word counts when a message of the thread holds it, so the words of one thread may sit in different messages.
const TALKQ = { hit: new Map(), timer: 0 }; // `${list}\n${word}` -> the tkeys of the threads with a message holding it
function rowFits(key, terms, p) {
  const hay = `${threadTitle(p)} ${p.text || ''} ${(p.last || {}).text || ''}`, tk = tkey(p.channel || S.channel, threadOf(p));
  return terms.every((t) => fits([t], hay) || (TALKQ.hit.get(`${key}\n${t}`) || new Set()).has(tk));
}
function talkSearchSoon() {
  clearTimeout(TALKQ.timer);
  TALKQ.timer = setTimeout(async () => {
    const key = listKey(), q = $('talk-q').value;
    for (const t of wordsOf(fold(q.trim()))) {
      const id = `${key}\n${t}`;
      if (TALKQ.hit.has(id)) continue;
      let got = null;
      try { got = await call('GET', `/search?q=${enc(t)}&limit=200${key === EVERY ? '' : `&channel=${enc(key)}`}`); } catch (e) { return; }
      TALKQ.hit.set(id, new Set(((got || {}).results || []).map((r) => tkey(r.channel, r.thread_key))));
      if ($('talk-q').value !== q) return; // the words changed; the newer look draws
    }
    unpressed(drawRows);
  }, 200);
}
function drawRows() { if (S.halted || inThread()) return; // the refusal took the page, or an open thread has the pane
  const box = $('messages'), key = listKey(), th = S.threads.get(key), every = key === EVERY, only = narrowed();
  if (!th || th.loading) { drawRecent(); return; }
  const terms = wordsOf(fold($('talk-q').value.trim()));
  const rows = (only ? recents() : rowsRead(key).filter((p) => !every || everyRow(p))
    .sort((a, b) => (a.posted_at || 0) - (b.posted_at || 0) || (a.seq || 0) - (b.seq || 0)))
    .filter((p) => !terms.length || rowFits(key, terms, p));
  const foot = box.scrollHeight - box.scrollTop, stick = !only && nearBottom(), held = heldMsg(box), mark = stick ? null : viewMark(box);
  S.nodes = new Map();
  const first = (every || (chan(key) || {}).kind === 'main') && !th.list.length;
  const kids = [th.more && !only ? h('button', { type: 'button', class: 'btn plain more', onclick: () => olderRows() }, 'Show earlier', earlierNew(key) ? newDot() : null) : null,
    ...rows.map(threadRow),
    rows.length ? null : first ? firstAsk() : h('p', { class: 'empty' }, terms.length ? 'Nothing here has those words.' : 'Nothing here yet. Write below to start.')].filter(Boolean);
  const twin = held && S.nodes.get(held.dataset.id); // a card on a row a person is using stays as it is while unchanged
  if (twin && twin !== held && (held.matches(':has([data-acting])') || twin.dataset.at === held.dataset.at)) { twin.replaceWith(held); S.nodes.set(held.dataset.id, held); }
  keepField(box, () => patch(box, kids));
  box.scrollTop = stick ? box.scrollHeight : box.scrollHeight - foot;
  if (mark) markBack(box, mark);
  talkHead();
  drawRecent();
  readRowsSoon();
}
// A new install's first screen: what to type, and three asks to start from, the first-week tips' own (usage_tips.py).
const firstAsk = () => h('div', { class: 'empty first' }, h('p', {}, 'Ask for something in plain words. For example:'),
  ...FIRST_ASKS.map((t) => h('button', { type: 'button', class: 'example', onclick: (e) => prefill(e.currentTarget) }, ...t)));
const FIRST_ASKS = [['What is on ', h('b', {}, 'tomorrow'), '?'], ['Write a reply to ', h('b', {}, 'Sam'), ' and say Tuesday works.'],
  ['Find 30 minutes with ', h('b', {}, 'Alex'), ' next week.']];
async function olderRows() {
  const ch = listKey(), th = S.threads.get(ch);
  if (!th || !th.more || th.paging || narrowed()) return;
  th.paging = true;
  await loadThreads(ch, true);
  (S.threads.get(ch) || {}).paging = false;
}
// The rows that are whole on screen (a thread with no replies yet) are read once seen; a thread with replies is read
// when it is opened. A reply that stands in for its thread's row (`partial`, ingest) is no whole thread.
function readRowsSoon() {
  clearTimeout(readRowsSoon.timer);
  readRowsSoon.timer = setTimeout(() => {
    if (inThread() || document.visibilityState !== 'visible' || !talkShown()) return;
    for (const p of (narrowed() ? recents() : rowsRead(listKey())).filter((x) => !x.reply_count && !x.partial && countOf(tkey(x.channel || S.channel, threadOf(x)))).slice(0, 20)) {
      const ch = p.channel || S.channel;
      call('POST', `/channels/${enc(ch)}/threads/${enc(threadOf(p))}/read`, { upto: p.seq })
        .then((out) => { takeCounts(ch, out); redraw(); }, () => {});
    }
  }, 400);
}
// Recent (docs/webchat.md, Recent), one line above the box in Everything's list: the conversations the owner worked in,
// his newest own act first, in the bot's order (GET /api/recent), so what the assistant does never moves one. Each is a
// tap into its thread, with a dot for a new message; the row scrolls sideways. Its first button narrows the list to
// those conversations in that order, and back.
const recents = () => ((S.threads.get(RECENT) || {}).list || []).filter((p) => { const c = chan(p.channel); return Boolean(c) && !c.archived && !backstage(c); });
const narrowed = () => Boolean(S.recentOnly) && listKey() === EVERY && recents().length > 0;
async function loadRecent() {
  const asked = S.stateSeq;
  let rows;
  try { rows = (await call('GET', '/recent')).threads || []; } catch { return; } // the last one stays; the next cue reads again
  noteNames(rows);
  const old = (S.threads.get(RECENT) || {}).list || [];
  S.threads.set(RECENT, { list: rows.map((r) => {
    remember(r);
    noteState(r.channel, r, asked);
    return newerReplies(r, old.find((p) => sameRow(p, r.channel, threadOf(r))));
  }) });
  if (narrowed()) drawRows(); else drawRecent();
}
const recentSoon = () => { clearTimeout(S.recentTimer); S.recentTimer = setTimeout(() => unpressed(() => S.halted || loadRecent()), 150); };
// While a finger is on the row, or it still rolls, it is not drawn again: no button changes place under a finger.
const STRIP = { touch: false, timer: 0 };
const stripRests = (ms) => { clearTimeout(STRIP.timer); STRIP.timer = setTimeout(() => { STRIP.timer = 0; if (!STRIP.touch) drawRecent(); }, ms); };
function stripMoves() {
  const on = (t, fn) => $('recent').addEventListener(t, fn, { passive: true });
  on('touchstart', () => { STRIP.touch = true; });
  ['touchend', 'touchcancel'].forEach((t) => on(t, () => { STRIP.touch = false; stripRests(300); }));
  on('scroll', () => stripRests(300));
}
function drawRecent() {
  const box = $('recent'), on = listKey() === EVERY && !inThread(), list = on ? recents() : [];
  if (on && !S.threads.has(RECENT)) { S.threads.set(RECENT, { list: [] }); loadRecent(); }
  if (on && !list.length) S.recentOnly = false;
  if (!list.length) { box.hidden = true; return; }
  if (!box.hidden && (STRIP.touch || STRIP.timer)) return;
  const all = h('button', { type: 'button', id: 'recent-all', 'aria-pressed': String(Boolean(S.recentOnly)),
    'aria-label': S.recentOnly ? 'Recent: show everything' : 'Recent: show only the conversations you worked in',
    onclick: () => { S.recentOnly = !S.recentOnly; clearTimeout(STRIP.timer); STRIP.timer = 0; drawRows(); if (S.recentOnly) $('messages').scrollTop = 0; else toBottom(); } }, 'Recent');
  const chips = list.map((p) => { const c = chan(p.channel), title = threadTitle(p);
    return h('a', { class: 'rc' + (c.kind === 'room' ? ' room' : ''), href: hashFor(p.channel, threadOf(p)), css: c.color ? { '--room-color': c.color } : null,
      title: c.kind === 'main' ? title : `${channelName(c)}: ${title}` }, h('span', {}, title), countOf(tkey(p.channel, threadOf(p))) ? newDot() : null); });
  const at = box.scrollLeft, a = document.activeElement, had = box.contains(a) ? a.getAttribute('href') || a.id : '';
  const kids = [all, ...chips], same = box.children.length === kids.length && kids.every((el, i) => el.isEqualNode(box.children[i]));
  box.hidden = false;
  if (same) return;
  box.replaceChildren(...kids);
  box.scrollLeft = at;
  const back = had && kids.find((el) => (el.getAttribute('href') || el.id) === had);
  if (back) back.focus({ preventScroll: true });
}

// The channel's header search: the words narrow its rows; Escape or an empty field puts the name back.
function talkFind(on) {
  $('thread').classList.toggle('searching', on);
  $('talk-find').setAttribute('aria-expanded', String(on));
  if (on) $('talk-q').focus(); else { $('talk-q').value = ''; TALKQ.hit.clear(); drawRows(); }
}

/* -- Action requests: each request's card, opened in place on Home ----- */

// The DM holds Action requests (GET /api/requests), a place no more: each request that waits is an item on Home (its
// `href` names the card), and a tap opens the card there, in place, with the same buttons, the same route and the same
// rules. The item's own read carries its card (`req`); the list's copy counts where it is newer (an answer since). A
// link to a card (the bot's pointer, a notification) opens its item; one Home does not list, or the item already open,
// opens the card's thread where it is.
Object.assign(S, { reqs: null, reqMore: new Set() });
const URGENT = { overdue: 'Overdue', soon: 'Soon' };
const reqOf = (href) => { const [, ch, , id] = /^#\/([^/]+)\/([^/]+)\/([^/]+)$/.exec(href || '') || [];
  return ch && S.reqs ? [...S.reqs.waiting, ...S.reqs.done].find((r) => r.id === decodeURIComponent(id) && r.channel === decodeURIComponent(ch)) : null; };
const reqFor = (x, it) => { const own = x && x.req, kept = x && reqOf(own ? `${hashFor(own.channel, own.thread_key)}/${enc(own.id)}` : x.goto || it.href);
  return own && kept ? ((kept.updated_at || 0) >= (own.updated_at || 0) ? { ...own, ...kept } : own) : own || kept; };
async function loadRequests() {
  try { S.reqs = await call('GET', '/requests'); } catch { return; } // the list keeps what it had
  const ref = S.homeOpen, r = ref && reqFor(S.homeCards.get(ref), listed(ref) || {});
  if (r && S.homeActed.has(ref) && r.kind === 'status' && !r.working) hold(ref, true, r); // its answer, the event missed
  if (ref) drawItem(ref);
}
function openRequest(ch, tk, id) {
  const it = S.home && S.home.left.find((x) => (x.href || '').split('/').at(-1) === enc(id));
  if (it) openItem(refOf(it), hashFor(S.channel || mainChannel()?.id || '', S.thread));
  else goTo(hashFor(ch, tk));
}
// A card's change reaches the open item that shows it at once, merged into the item's copy (the bot's block fields
// stay); a card still waiting reads its item again, an answered one keeps its place until its line has been read.
function reqNews(m) {
  const pressed = S.pressed.get(m.id), ref = pressed || S.homeOpen, x = ref && S.homeCards.get(ref);
  const busy = m.kind === 'status' && /^\s*:hourglass/.test(m.text || ''); // thread_state.outcome's `busy`: Tacitus acts on the press
  if (pressed && !liveCard(m) && !busy) { S.pressed.delete(m.id); hold(ref, true, m); } // answered: the row leaves with its line
  if (pressed && liveCard(m) && m.card.failed) { S.pressed.delete(m.id); S.homeActed.delete(ref); renderThreads(); } // it did nothing: the row waits again
  if (!x || !x.req || x.req.id !== m.id || x.req.channel !== m.channel || (m.updated_at || 0) < (x.req.updated_at || 0)) { if (pressed) drawItem(ref); return; }
  x.req = { ...x.req, ...m, waiting: liveCard(m), working: busy };
  const kept = reqOf(`${hashFor(m.channel, x.req.thread_key)}/${enc(m.id)}`); // the list's copy too, its lines kept
  if (kept) Object.assign(kept, m, { waiting: x.req.waiting, working: busy });
  if (liveCard(m)) loadItem(ref); else if (!pressed) hold(ref, !busy, m);
  drawItem(ref);
}
// An item whose card was pressed here shows Working on its row while Tacitus works on the press (Home lists no such
// request), then leaves the list at once as the card's status line ("Sent.") for a moment; its thread keeps the outcome.
const SETTLE_MS = 5000;
function hold(ref, done, m = null) {
  const at = listOf(ref) || 'left';
  const spot = S.homeActed.get(ref) || { it: listed(ref) || S.itemSeen.get(ref), list: at, at: Math.max(0, (S.home[at] || []).findIndex((y) => refOf(y) === ref)), back: true };
  if (!spot.it) return;
  S.homeActed.set(ref, spot);
  if (spot.ends && (spot.done || !done)) return;
  clearTimeout(spot.ends);
  spot.done = done; // an answer that never comes lets go once a turn's window is past
  spot.busy = !done;
  if (done) Object.assign(spot, { back: false, undo: '', card: true, said: plainLine(String((m && m.text) || '').replace(/^\s*:[a-z0-9_+-]+:\s*/, '')) || 'Done.' });
  spot.ends = drawLater(() => { if (S.homeActed.get(ref) === spot) { S.homeActed.delete(ref); renderThreads(); drawItem(ref); } }, done ? SETTLE_MS : 180000);
  drawItem(ref);
}

// Opened: the card as the bot posted it, with its buttons while they act; its status line once answered (Tacitus at
// work on the press while it says so); then the bot's lines under it (a question, a pointer) and a link to the
// conversation it came from, or lives in (a card the conversation asked for).
function reqBody(r) {
  // Only the lines the bot says are this request's own (a thread several requests share shows each its own).
  const lines = (r.lines || []).map((m) => h('div', { class: 'req-line' }, markdown(m.text))), at = r.place || r.origin;
  const from = at ? h('a', { class: 'req-from', href: hashFor(at.channel, at.thread_key) + (r.place ? `/${enc(r.id)}` : '') }, 'Open the conversation') : null;
  if (r.kind === 'card' && r.card) return [r.briefing ? caseBrief(r) : null, (r.card.question || {}).text ? answerCard(r) : renderCard(r), ...lines, from];
  if (r.kind === 'status') return [h('div', { role: 'status' }, cardText(r.text, `card status${r.working ? ' req-busy' : ''}`)), ...lines, from];
  return [h('div', { class: 'text' }, markdown(r.text || '')), r.file ? renderFile(r.file) : null, ...lines,
    h('a', { class: 'req-from', href: hashFor(r.channel, r.thread_key) }, 'Open it')];
}

// Show more and Show less unfold the text just before them in place, so the focus stays on the button (a redraw
// would take it to the page); `set` keeps which ones are open through a later redraw.
const unfold = (set, key) => (e) => { const on = !set.has(key), b = e.currentTarget;
  if (on) set.add(key); else set.delete(key);
  b.previousSibling.classList.toggle('h-fold', !on); b.textContent = on ? 'Show less' : 'Show more'; b.setAttribute('aria-expanded', String(on)); };
// A case's briefing (the bot's, written ahead) above its card, folded past a few lines; Show more unfolds it in place.
function caseBrief(r) {
  const t = String(r.briefing.text || ''), more = S.reqMore.has(r.id), long = t.length > 320 || t.split('\n').length > 8;
  return h('div', { class: 'req-brief' }, h('p', { class: 'h-label' }, `What ${B.assistant} knows`), h('div', { class: `text${long && !more ? ' h-fold' : ''}` },
    markdown(t)), long ? h('button', { type: 'button', class: 'btn plain small', 'aria-expanded': String(more), onclick: unfold(S.reqMore, r.id) }, more ? 'Show less' : 'Show more') : null);
}

// A question for the owner (a Replies row that waits on a decision, or Tacitus's one more question about it): the
// question is the headline, with who wrote and how long it has waited, then one "Your answer" control: the quick
// answers the card offers, each one tap that answers, and a line to type, whose one primary button shows once there
// are words to send. Each press is one of the card's own actions on the card's own route; Later and No reply needed stay quiet below.
// A Home item that waits on an answer draws its choices here too, each press sent its own way (`send`).
function answerCard(msg, send = (body, box) => act(msg, body, box)) {
  const c = msg.card, q = c.question, acts = (c.actions || []).filter(named), words = labelWords;
  const picks = acts.filter((a) => (a.pick || /^reply_choice_/.test(a.id)) && !isDay(a)), ask = acts.find((a) => a.ask && !isDay(a));
  const rest = acts.filter((a) => a !== ask && !picks.includes(a)), days = [];
  const box = h('div', { class: 'card answer', 'data-kind': c.kind || '' });
  const more = rest.map((a) => { // quiet, below; one that asks for a day opens the day control
    const b = h('button', { type: 'button', class: 'btn plain small' + (a.style === 'danger' ? ' danger' : ''), 'data-action': a.id }, words(a));
    if (isDay(a)) days.push(dayAction(`${msg.id}/${a.id}`, a, b, (day) => send({ action_id: a.id, value: a.value ?? '', text: day }, box)));
    else b.addEventListener('click', () => send({ action_id: a.id, value: a.value ?? '' }, box));
    return b;
  });
  let chosen = picks.find((a) => words(a) === q.answer) || null; // a press that failed keeps its answer for Try again
  const field = ask ? h('input', { class: 'card-ask', maxlength: 300, autocomplete: 'off', enterkeyhint: 'send',
    'aria-label': 'Your answer', placeholder: picks.length ? 'Or type your answer' : 'Type your answer' }) : null;
  if (field && !chosen && q.answer) field.value = q.answer;
  const go = h('button', { type: 'button', class: 'btn primary', 'data-action': 'answer' }, q.failed ? 'Try again' : q.go || 'Draft');
  const chips = picks.map((a) => h('button', { type: 'button', class: 'btn answer-pick', 'data-action': a.id,
    onclick: () => { if (field) field.value = ''; chosen = null; send({ action_id: a.id, value: a.value ?? '' }, box).then(sync); } }, words(a)));
  const locked = Boolean(S.me && S.me.card_actions === false);
  const sync = () => {
    chips.forEach((b, i) => b.setAttribute('aria-pressed', String(picks[i] === chosen)));
    go.disabled = locked || !(chosen || (field && field.value.trim())); go.hidden = Boolean(picks.length) && go.disabled; // with quick answers, for typed words only
  };
  const press = () => !go.disabled && send(chosen ? { action_id: chosen.id, value: chosen.value ?? '' }
    : { action_id: ask.id, value: ask.value ?? '', text: field.value.trim() }, box).then(sync);
  go.addEventListener('click', press);
  if (field) {
    field.addEventListener('input', () => { if (field.value.trim()) chosen = null; sync(); });
    field.addEventListener('keydown', (e) => { if (e.key === 'Enter' && !e.isComposing) { e.preventDefault(); press(); } });
    field.addEventListener('focus', () => setTimeout(() => field.scrollIntoView({ block: 'center' }), 250)); // above the keyboard
  }
  const since = Date.parse(q.since || '');
  const from = [q.from && `From ${q.from}`, since && `waiting ${ageDays(since / 1000)}`].filter(Boolean).join(' · ');
  box.append(...[q.text ? h('p', { class: 'answer-q' }, oneLine(q.text, 300)) : null, from ? h('p', { class: 'answer-from' }, from) : null,
    q.about ? h('p', { class: 'answer-about' }, oneLine(q.about, 120)) : null,
    q.failed ? h('p', { class: 'answer-failed', role: 'alert' }, 'The draft did not start. Your answer is kept: tap Try again.') : null,
    h('fieldset', { class: 'card-actions answer-ctl' }, h('legend', {}, 'Your answer'),
      chips.length ? h('div', { class: 'answer-picks', role: 'group', 'aria-label': 'Quick answers' }, chips) : null, field, go),
    more.length ? h('div', { class: 'card-actions answer-more' }, more) : null, ...days,
    h('div', { class: 'card-note', 'aria-live': 'polite' }, locked ? noCards() : saidOf(msg).text || null)].filter(Boolean));
  if (locked) box.querySelectorAll('button, input').forEach((x) => { x.disabled = true; });
  sync();
  return box;
}

// A card's arrival or its answer changes what waits for a tap: the counts and the requests come from the bot again.
function tapSoon() {
  clearTimeout(S.tapTimer);
  S.tapTimer = setTimeout(() => {
    loadChannels().then(redraw, () => {});
    if (S.reqs || homeOn()) loadRequests(); // a first read that failed is made again here
  }, 300);
}

/* -- Today: one ranked list (docs/webchat.md, Today) ---------------- */

// Today (GET /api/home) is everything that waits on the owner, in one order, each row with the plain reason it sits
// where it does, and nothing that decides for him. The bot builds every word, for this device's time zone; a `home`
// event says it changed and the page reads it again. A row opens its item's thread in chat (#561).
const HOME = 'home';
const TODAY = 'today'; // #/today/<names>: a push about some items opens Today with those rows marked
const VISIT_MS = 30 * 60000; // back after this long: Today is read again
const FOLD_AT = 10; // a screen of rows or so; a longer list folds behind "Show N more", in the same order
Object.assign(S, { home: null, homeAt: 0, homeStale: false, homeFocus: '', named: null, listAll: false, rowMenu: '' });
const homeOn = () => Boolean(S.me && S.me.home);
const todayVisible = () => !S.halted && homeOn() && ($('today-tray').open || docked() && !document.body.classList.contains('talk-full'));

function placeToday() {
  const tray = $('today-tray'), pane = $('threads'), install = $('install');
  $('today-peek').hidden = docked() || !homeOn();
  if (docked() && pane.parentNode === tray) {
    if (tray.open) tray.close();
    tray.before(pane);
    $('today-head').after(install);
    $('thread-list').scrollTop = S.todayScroll || 0;
  } else if (!docked() && pane.parentNode !== tray) {
    tray.append(pane);
    $('chat-sky').after(install);
  }
}

function openToday() {
  const tray = $('today-tray');
  if (docked() || !homeOn() || tray.open) return;
  tray.showModal();
  $('today-peek').setAttribute('aria-expanded', 'true');
  const list = $('thread-list'), focus = S.homeFocus;
  if (S.home) keepField(list, () => renderHome(list));
  if (!focus) list.scrollTop = S.todayScroll || 0;
  enterHome();
  seenHere(HOME).catch(() => {});
}

// The line above the composer on a phone: how many things wait, the number in its badge. A tap or a pull up opens the tray.
function drawPeek() {
  const n = S.home ? S.home.left.length : 0, c = $('today-peek-count');
  Object.assign(c, { hidden: !n, textContent: n ? String(n) : '' });
  $('today-peek-text').textContent = n ? `${n === 1 ? 'waits' : 'wait'} on you` : S.home ? 'Nothing waits on you' : 'Today'; // Today: not read yet
}
// One finger's drag on `el`: its start, each move (which may take the touch from the browser's scroll) and its end or cancel.
const onTouch = (el, start, move, end) => { el.addEventListener('touchstart', start, { passive: true }); el.addEventListener('touchmove', move, { passive: false });
  ['touchend', 'touchcancel'].forEach((n) => el.addEventListener(n, end)); };
// The tray follows the finger. The line pulled up brings the tray's top edge up under the finger; a drag down that starts
// on the tray's head, or on its list at the top, takes it down. Let go, it opens when it is a quarter of the way up (it
// closes when it is a quarter of the way down) or with a flick that way, and goes back where it was otherwise; the
// stylesheet slides it there. With reduced motion nothing slides: a pull opens it at once.
function trayPull() {
  const tray = $('today-tray'), peek = $('today-peek'), calm = matchMedia('(prefers-reduced-motion: reduce)');
  let g = null; // the touch under way: from the line (up) or on the tray, where it began; once it pulls, the tray's height (h), how far down it is (off) and its speed (v)
  const draw = (off) => { const on = off !== null && !calm.matches;
    tray.classList.toggle('pull', on); tray.style.transform = on ? `translateY(${off}px)` : ''; tray.style.setProperty('--pull', on ? off / g.h : ''); };
  const start = (up) => (e) => { const t = e.touches[0];
    g = e.touches.length === 1 && (up || e.target.closest('#today-head') || $('thread-list').scrollTop <= 0) ? { up, x: t.clientX, y0: t.clientY, y: t.clientY, t: e.timeStamp, v: 0 } : null; };
  const move = (e) => {
    if (!g) return;
    const { clientX: x, clientY: y } = e.touches[0];
    if (!g.h) { // the first move says what the touch is: the line goes up, the tray goes down, and the list's own scroll is not ours
      if (g.up ? y >= g.y0 : y - g.y0 <= Math.abs(x - g.x) || !e.cancelable) { if (!g.up) g = null; return; }
      if (g.up) openToday();
      tray.classList.add('pull'); // measured at rest, not on its way in
      Object.assign(g, { h: tray.offsetHeight, top: g.up ? tray.getBoundingClientRect().top : g.y0 });
    }
    if (e.cancelable) e.preventDefault();
    Object.assign(g, { off: Math.max(0, Math.min(g.h, y - g.top)), v: (y - g.y) / Math.max(1, e.timeStamp - g.t), y, t: e.timeStamp });
    draw(g.off);
  };
  const end = (e) => {
    const s = g, v = s && e.timeStamp - s.t <= 100 ? s.v : 0; // a finger that rested before it let go did not flick
    g = null;
    if (!s || !s.h) return;
    draw(null);
    if (!(e.type === 'touchend' ? (calm.matches && s.up) || v < -.3 || (v <= .3 && s.off < s.h * (s.up ? .75 : .25)) : !s.up)) closeToday();
  };
  peek.addEventListener('click', openToday);
  onTouch(peek, start(true), move, end);
  onTouch(tray, start(false), move, end);
}

function closeToday() {
  const tray = $('today-tray');
  if (tray && tray.open) {
    S.todayScroll = $('thread-list').scrollTop;
    tray.close();
  }
}

// A row of Today's list answers a sideways swipe on a touch screen (docs/webchat.md, The action list and the item's
// thread): to the right its closing choice (Done, or No reply needed where it has no Done), to the left Later until
// tomorrow, each only where the row's menu has it. The row follows the finger over the word of the choice. Let go past a
// third of its width, or with a flick, and it slides off and the choice is made as its button makes it (choose); a
// shorter swipe springs back. A drag up or down scrolls, and the screen's left 24 px are the phone's own back swipe.
function rowSwipe() {
  let g = null; // the touch under way: its row (li), its item and the choice each way; once it swipes, the row's width (w), how far it is (dx) and its speed (v)
  const lean = (li, dx, word, cls) => { li.className = li.className.replace(/ (swipe|drag|past|off|left)\b/g, '') + cls; li.dataset.swipe = word; li.style.setProperty('--dx', dx); };
  onTouch($('thread-list'), (e) => {
    const { clientX: x, clientY: y } = e.touches[0], li = e.touches.length === 1 && x > 24 && e.target.closest('.h-list .h-block.has-menu'), it = li && listed(li.dataset.ref);
    const pick = (...ids) => ids.map((id) => rowActs(it).find((c) => c.id === id)).find(Boolean);
    g = it ? { li, it, x0: x, y0: y, x, t: e.timeStamp, v: 0, right: pick('done', 'not_needed'), left: pick('later') } : null;
  }, (e) => {
    if (!g) return;
    const { clientX: x, clientY: y } = e.touches[0], dx = x - g.x0, c = dx > 0 ? g.right : g.left;
    if (!g.w && (!c || Math.abs(dx) < 1.5 * Math.abs(y - g.y0))) { g = null; return; } // the first move: up or down scrolls, and a row goes only toward a choice it has
    Object.assign(g, { w: g.li.offsetWidth, c, dx: c ? dx : 0, v: (x - g.x) / Math.max(1, e.timeStamp - g.t), x, t: e.timeStamp });
    lean(g.li, `${g.dx}px`, c ? c.label : '', ` swipe drag${Math.abs(g.dx) > g.w / 3 ? ' past' : ''}${dx < 0 ? ' left' : ''}`);
  }, (e) => {
    const s = g, v = s && e.timeStamp - s.t <= 100 ? s.v : 0; // a finger that rested before it let go did not flick
    g = null;
    if (!s || !s.w) return;
    letGo(); // no click follows a swipe: what waited for one draws now
    const ref = refOf(s.it), left = s.dx < 0, go = e.type === 'touchend' && s.c && Math.abs(s.dx) > (v * s.dx > 0 && Math.abs(v) > .5 ? 40 : s.w / 3);
    S.swiped = go ? { ref, word: s.c.label, cls: ` swipe past off${left ? ' left' : ''}` } : null;
    lean(s.li, `${go ? (left ? -s.w : s.w) : 0}px`, s.c ? s.c.label : '', ` swipe${go ? ' past' : ''}${left ? ' left' : ''}`);
    drawLater(async () => { // once it has slid: the choice, as a tap on it (a left swipe is Later's Tomorrow), and the row as it is now
      const out = go ? await choose(s.it, s.c, left ? 'tomorrow' : undefined) : null, a = S.homeActed.get(ref);
      if (out && out.ok && left && a) a.day = (s.c.options || []).find((o) => o.arg === 'monday'); // beside Undo: Later's other near day
      S.swiped = null;
      drawItem(ref);
      if (out && !out.ok) toast(out.said || 'That did not work.');
    }, 180);
  });
}

const oneList = () => homeOn() && Boolean(S.me.one_list); // Home is the one place to act (docs/webchat.md, One list)
const homeZone = () => { try { return Intl.DateTimeFormat().resolvedOptions().timeZone || ''; } catch { return ''; } };

async function loadHome(visit = false) {
  if (!homeOn()) return; // a page behind others is not where the owner is: it names no device, whose time zone Home would take
  try { S.home = await call('GET', `/home?tz=${enc(homeZone())}${document.hidden ? '' : `&dev=${enc(devKey())}`}`); S.homeGot = Date.now(); } catch { return; }
  if (visit) S.homeAt = Date.now();
  S.homeStale = false;
  if ((S.home.sky || {}).want) followHere();
  if (S.ready) { renderThreads(); renderChannels(); drawItem(S.homeOpen); } // the open block kept, its line new; Everything's count
  const c = S.homeCards.get(S.homeOpen) || {}, o = S.homeOpen && listOf(S.homeOpen) && listed(S.homeOpen); // a deeper briefing the stream missed, or an item that
  if (o && ((c.deeper || {}).state === 'working' || (c.kind && !c.pending && (o.kind !== c.kind || o.detail !== c.detail)))) loadItem(S.homeOpen); // turned (written, now its Send card)
}
// A change the page hears of: Home is read again in a moment, and more slowly behind other windows, where the title shows its number.
const homeSoon = () => {
  if (!homeOn()) return;
  clearTimeout(S.homeTimer);
  S.homeStale = true; // until a read lands (loadHome)
  S.homeTimer = setTimeout(loadHome, document.hidden ? 3000 : 300);
};
setInterval(() => { if (S.ready && document.visibilityState === 'visible') loadHome(); }, 5 * 60000);
// Today's words ("Due today") hold until the bot's `stale_after`, counted on its clock from when this page read it.
const homeOld = () => S.home.as_of + (Date.now() - S.homeGot) / 1000 > S.home.stale_after;
function enterHome() { // its push (Home is ready) clears as a thread's does: tagInView, watchSeen
  const visit = !S.homeAt || Date.now() - S.homeAt > VISIT_MS;
  if (visit || S.homeStale || !S.home || homeOld()) loadHome(visit);
  if (S.homeOpen) loadItem(S.homeOpen); // the open item as it is now (its deeper briefing may have come while away)
}

// A new thread in the channel beside Home (the project's while one is picked, else the EA channel's), `text` in the
// composer with `pick` of it selected, the keyboard up within the tap. A Home item's Ask, an example, Find's last row.
function newTopic(text = '', pick = [text.length, text.length]) {
  const c = lensRoom() || mainChannel();
  if (!c) return;
  closeToday();
  if (S.item) { hideItem(); S.itemFrom = null; }
  goTo(hashFor(c.id));
  if (text) { $('text').value = text; saveDraft(); grow(); }
  $('text').focus();
  $('text').setSelectionRange(...pick);
}
const askAbout = (text) => newTopic(text);

const svgEl = (tag, attrs, ...kids) => {
  const el = document.createElementNS($('search-open').querySelector('svg').namespaceURI, tag);
  Object.entries(attrs).forEach(([k, v]) => el.setAttribute(k, String(v)));
  el.append(...kids); return el;
};
// A row of Today (docs/webchat.md, Today): its title on one line, and under it the plain reason it sits where it does
// (or what a send did and what still waits), its project's colour and Working; its edge by urgency. A tap opens it in
// chat, in its own thread (#/item/<ref>); the row never opens in place. Its quick choices that need no model (Done,
// Later, No reply needed) are under its menu, and under the row while its thread is open. A row a choice took off is its
// line and its Undo until the window ends, then it goes.
const itemHash = (ref) => `#/item/${enc(ref)}`;
const busyOn = (it, x) => it.state === 'working' || ((x.note || {}).last || {}).state === 'working' || Boolean((S.homeActed.get(refOf(it)) || {}).busy);
const pushNamed = (it) => Boolean(S.named) && [...S.named].some((n) => refOf(it) === n || refOf(it).endsWith(`:${n}`));
const rowActs = (it, x = S.homeCards.get(refOf(it)) || it) => (x.pending ? [] : x.acts || it.acts || []);
const homeItem = (it) => {
  const ref = refOf(it), a = S.homeActed.get(ref), sel = S.item === ref, row = DONE_KINDS.has(it.kind);
  if (a && !a.back) { // its line in its place, Undo while the window runs (and Later's other near day, after a swipe to tomorrow)
    undoTick();
    return h('li', { class: 'h-block h-gone', 'data-ref': ref }, h('p', { class: 'h-said', role: 'status' }, a.said),
      a.undo ? h('p', { class: 'h-undo' }, h('button', { type: 'button', class: 'btn small', 'data-key': `${ref}/undo`, onclick: () => undoItem(ref, a.undo) }, 'Undo'),
        a.day ? h('button', { type: 'button', class: 'btn small', 'data-key': `${ref}/day`, onclick: () => undoItem(ref, a.undo).then(() => a.back && homeAct(a.it, 'later', a.day.arg)) }, a.day.label) : null,
        h('span', { class: 'h-quiet', 'data-end': a.end }, undoWords(a.end))) : null);
  }
  const x = S.homeCards.get(ref) || it, busy = busyOn(it, x), c = projOf(it), off = busy && S.swiped && S.swiped.ref === ref ? S.swiped : null; // swiped off: out of sight until the bot answers
  // The open item draws its own buttons (actsPart), so its row shows no menu while it is open.
  const acts = rowActs(it, x), menu = acts.length > 0 && !row && !sel, open = menu && S.rowMenu === ref;
  return h('li', { class: `${row ? '' : `req u-${it.urgency || 'calm'} `}h-block${sel ? ' sel' : ''}${pushNamed(it) ? ' named' : ''}${menu ? ' has-menu' : ''}${off ? off.cls : ''}`, 'data-ref': ref, 'data-swipe': off && off.word },
    h('a', { class: row ? 'h-row' : 'req-head h-item', href: itemHash(ref), 'aria-current': sel ? 'true' : null, title: row ? null : it.title,
      'data-key': `${ref}/head`, 'data-pane': 'head', onclick: (e) => { e.preventDefault(); openItem(ref); } },
    ...(row ? [h('span', { class: `h-by by-${it.by}` }, it.by === 'you' ? 'You' : B.assistant), h('span', { class: 'h-title' }, it.title), h('time', {}, hm(it.at))]
      : [h('span', { class: 'h-title' }, it.title), h('span', { class: 'h-why' }, h('span', { class: it.after ? 'h-after' : 'h-reason' }, it.after || it.why || it.label),
        it.project ? h('span', { class: 'req-proj' + (c ? ' room' : ''), css: c && c.color ? { '--room-color': c.color } : null }, it.project) : null,
        busy ? h('span', { class: 'sticker st-working' }, 'Working') : null)])),
    menu ? h('button', { type: 'button', class: 'icon h-menu', 'aria-label': `Choices for ${it.title}`, 'aria-expanded': String(open),
      'data-key': `${ref}/menu`, onclick: () => { S.rowMenu = S.rowMenu === ref ? '' : ref; renderThreads(); } }, '⋯') : null,
    open ? h('div', { class: 'h-acts', 'data-pane': 'acts' }, actsRow(it, x, acts)) : null);
};
// The room of an item's project, for its colour (inLens's rule).
const projOf = (it) => (it.project ? rooms().find((r) => inLens(it, r)) : null);
const items = (list, label, kind) => h('ul', { class: 'h-items', 'aria-label': label }, withActed(list, kind).map(homeItem));
const DONE_KINDS = new Set(['closed', 'answered']);
const hm = (ts) => new Date(ts * 1000).toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' });

// The sky where the owner is (docs/webchat.md, The sky): a scene above chat. The bot sends sky.svg's layers
// back to front for each place they sit, the hour, the weather and where the sun or the moon stands; the page only stacks
// them, and the words sit at the right of the day. The drift of clouds and snow stops while the sky is off screen.
const skySeen = window.IntersectionObserver ? new IntersectionObserver((seen) => seen.forEach((e) => e.target.classList.toggle('hid', !e.isIntersecting))) : null;
const SCENE = { sky: '0 0 640 72', body: '0 0 16 16', land: '0 0 640 40', drift: '0 0 640 40', low: '0 -16 640 56' };
// Each layer twice more on each side for a wide window (sky.css), the nearer copy mirrored, so every edge meets its own twin.
// What makes the place (LANDMARK: in columns 200 to 440 of every scenery) is in the middle copy alone, as past about 2,000 px
// it would show backwards or twice: the others keep those layers' outer columns (OUTER) and hide a window that lies on it.
const TILE = (i) => (i % 2 ? { transform: `matrix(-1 0 0 1 ${640 * i + 640} 0)` } : i ? { transform: `translate(${640 * i})` } : {});
const LANDMARK = /#(house|gold|door|smoke|(far|mid|cap)-mark)$/, OUTER = (href) => (LANDMARK.test(href) ? { mask: 'url(#sky-edge)' } : /#window$/.test(href) ? { mask: 'url(#sky-pane)' } : {});
const skyMasks = (land, r = (x, width) => svgEl('rect', { x, width, height: 40, fill: '#fff' })) => svgEl('defs', {}, svgEl('mask', { id: 'sky-edge' }, r(0, 200), r(440, 200)),
  svgEl('mask', { id: 'sky-pane' }, r(200, 240), ...land.filter((x) => LANDMARK.test(x)).map((href) => svgEl('use', { href })), r(0, 200), r(440, 200)));
function skyScene(head, s) {
  head.classList.add('scene', `sc-${s.look || s.scenery}`, `b-${s.band}`, `c-${s.cover}`, `f-${s.fall || 'none'}`, ...(s.still ? ['still'] : []));
  ['x', 'h'].forEach((k) => head.style.setProperty(`--${k}`, s[k]));
  const layer = ([k, box]) => { const art = svgEl('svg', { viewBox: box }, ...(k === 'land' ? [skyMasks(s.land)] : [])); (k === 'body' ? [0] : [0, -1, 1, -2, 2]).forEach((i) => [s[k]].flat().forEach((href) => art.append(svgEl('use', { href, ...TILE(i), ...(i && k === 'land' ? OUTER(href) : {}) })))); return h('div', { class: `sc-${k}` }, art); };
  head.prepend(h('div', { class: 'h-scene', 'aria-hidden': 'true' }, h('div', { class: 'h-stage' }, Object.entries(SCENE).filter(([k]) => s[k].length).map(layer))));
  head.append(h(s.ask ? 'button' : 'div', { type: s.ask ? 'button' : null, class: 'h-sky', role: s.ask ? null : 'img', 'aria-label': s.say,
    onclick: s.ask ? skyHere : null }, h('span', { class: 'sky-words' }, h('span', {}, s.temp ? h('b', {}, s.temp) : null,
    s.at ? `at ${s.at}` : s.label), h('span', { class: s.ask ? 'sky-ask' : null }, s.ask || s.line))));
  if (skySeen) { skySeen.disconnect(); skySeen.observe(head); }
}
// Follow where I am (docs/webchat.md, The sky): this browser's own key, so Tacitus keeps each device's time zone apart; when
// Home asks (`want`) and this browser already may tell where it is, its place goes, rounded here to 0.1 degree. The
// browser's own location prompt opens only from the owner's tap in Settings.
const DEVICE_KEY = 'tacitus-device', devKey = () => { try { let k = localStorage.getItem(DEVICE_KEY); if (!k) localStorage.setItem(DEVICE_KEY, k = crypto.randomUUID().replace(/-/g, '').slice(0, 16)); return k; } catch { return ''; } };
const geoState = () => (navigator.permissions ? navigator.permissions.query({ name: 'geolocation' }).then((p) => p.state, () => '') : Promise.resolve(''));
const sendPlace = (c) => call('POST', '/home/here', { lat: +c.latitude.toFixed(1), lon: +c.longitude.toFixed(1), tz: homeZone(), dev: devKey(), auto: true });
async function followHere() {
  if (S.followAt > Date.now() - 1800e3 || !navigator.geolocation || (await geoState()) !== 'granted') return;
  S.followAt = Date.now();
  navigator.geolocation.getCurrentPosition((p) => sendPlace(p.coords).then(() => loadHome(), () => {}), () => {}, { timeout: 15000, maximumAge: 600000 });
}
// This device's location, read only on a tap, and sent to the owner's own Tacitus alone.
const located = (then) => (navigator.geolocation ? navigator.geolocation.getCurrentPosition((p) => then(p.coords),
  () => toast(`${B.product} could not get this device's location.`), { timeout: 15000, maximumAge: 600000 }) : toast('This device cannot tell where it is.'));
const skyHere = () => located((c) => call('POST', '/home/here', { lat: c.latitude, lon: c.longitude, tz: homeZone() })
  .then((r) => { toast(r.said || 'Saved.'); loadHome(); }, (e) => toast(`Not saved: ${e.message}`)));

// The commute card (docs/webchat.md, The commute), every word the bot's. A choice's text, fetched when the card draws,
// is copied inside the tap (a phone lets a page write the clipboard only there); one with no text yet is made at the
// tap, the copy waiting on it as a clipboard item that holds a promise. Where the phone refuses, a sheet shows the
// text with Copy. A copy that went through records the start, sent so it ends though he leaves for the Claude app.
const commuteAct = (act, n) => call('POST', '/home/commute', { act, batch: n }).then((r) => { if (!r.ok || act === 'not_today') toast(r.said); }, (e) => toast(e.message)).then(() => loadHome());
const commuteStart = (n) => T.api('POST', '/home/commute', { act: 'start', batch: n }, true).catch(() => {}).then(() => loadHome());
const commuteTexts = new Map(); // text id -> { got: the fetch of its words, text: the words once in }
function commuteText(f) {
  let x = commuteTexts.get(f.id);
  if (!x) {
    x = { got: T.api('GET', `/files/${enc(f.id)}`).then((r) => { if (!r.ok) throw new Error(`HTTP ${r.status}`); return r.text(); }) };
    x.got.then((t) => { x.text = t; }, () => commuteTexts.delete(f.id));
    commuteTexts.set(f.id, x);
  }
  return x;
}
function commuteCopy(c, n, f, said) {
  const x = f && commuteText(f);
  const got = x ? x.got : call('POST', '/home/commute', { act: 'prepare', batch: n })
    .then((r) => (r.ok && r.file ? commuteText(r.file).got : Promise.reject(new Error(r.said || c.wait))));
  let write; // first, inside the tap: nothing is awaited before it
  try {
    write = x && x.text != null ? navigator.clipboard.writeText(x.text)
      : navigator.clipboard.write([new ClipboardItem({ 'text/plain': got.then((t) => new Blob([t], { type: 'text/plain' })) })]);
  } catch (e) { write = Promise.reject(e); }
  const done = () => { toast(said || c.copied); commuteStart(n); };
  if (!x) { S.commuteWait = n; renderThreads(); }
  write.then(done, () => got.then((t) => commuteSheet(c, t, done), (e) => toast(e.message)))
    .finally(() => { if (S.commuteWait === n) { S.commuteWait = 0; renderThreads(); } });
}
// Where the phone refuses the copy: the text, selected, with Copy (a tap of its own) and Close.
function commuteSheet(c, text, done) {
  let dlg = $('commute-sheet');
  if (!dlg) {
    dlg = h('dialog', { id: 'commute-sheet', 'aria-label': c.title });
    dlg.addEventListener('click', (e) => { if (e.target === dlg) dlg.close(); });
    document.body.append(dlg);
  }
  const box = h('textarea', { readonly: true, rows: 10, 'aria-label': c.title });
  box.value = text;
  const copied = () => { dlg.close(); done(); };
  const copy = () => {
    box.select();
    let ok = false;
    try { ok = document.execCommand('copy'); } catch { /* the clipboard below */ }
    if (ok) return copied();
    try { navigator.clipboard.writeText(text).then(copied, () => box.select()); } catch { box.select(); }
  };
  dlg.replaceChildren(h('div', { class: 'sheet' }, h('p', {}, c.sheet.line), box, h('div', { class: 'dialog-actions' },
    h('button', { type: 'button', class: 'btn', onclick: () => dlg.close() }, c.sheet.close),
    h('button', { type: 'button', class: 'btn primary', onclick: copy }, c.sheet.copy))));
  if (!dlg.open) dlg.showModal();
  box.focus();
  box.select();
}
function commuteCard(c, folded = false) {
  const copy = (n, f, label, cls, said) => { if (f) commuteText(f); return h('button', { type: 'button', class: cls, onclick: () => commuteCopy(c, n, f, said) }, label); };
  const line = (l) => h('li', { role: 'group', 'aria-labelledby': `cm-${l.n}` }, h('p', { id: `cm-${l.n}` }, l.line),
    l.left_out ? h('p', { class: 'h-detail' }, l.left_out) : null,
    S.commuteWait === l.n ? h('p', { class: 'h-detail', role: 'status' }, c.wait) : copy(l.n, l.file, l.button, 'btn primary', l.copied));
  return h('section', { class: folded ? 'h-commute' : 'h-card h-commute' }, folded ? null : h('h2', {}, c.title), c.under ? h('p', {}, c.under) : null,
    c.lines.length ? h('ul', {}, c.lines.map(line)) : null, ...c.said.map((t, i) => h('p', { class: i ? null : 'h-said' }, t)),
    c.next ? copy(c.next.n, c.next.file, c.next.button, 'btn primary', c.next.copied) : null,
    c.again ? copy(c.again.n, c.again.file, c.again.button, 'btn') : null,
    c.not_today ? h('button', { type: 'button', class: 'btn plain', onclick: () => commuteAct('not_today', 0) }, c.not_today) : null);
}

// Today's heading over chat: the date and one count line, both the bot's, built in code ("7 things. 2 due today,
// 1 overdue."). No model writes it, and it never says anything about Tacitus itself: the status light does.
function renderChatSky() {
  const x = S.home, box = $('chat-sky');
  const hidden = !x || Boolean(lensRoom());
  const sig = hidden ? '' : JSON.stringify([x.day, x.heading, x.sky]);
  if (box.hidden === hidden && (hidden || box.dataset.sig === sig)) return;
  const stick = nearBottom();
  box.hidden = hidden;
  if (!hidden && box.dataset.sig !== sig) {
    const head = h('header', { class: 'h-hello' }, h('p', { class: 'h-day' }, x.day || ''),
      h('p', { class: 'h-greet h-count-line' }, x.heading || ''));
    if (x.sky) skyScene(head, x.sky);
    else skySeen?.disconnect();
    box.dataset.sig = sig;
    box.replaceChildren(head);
  }
  if (stick) toBottom();
}

// Today in its pane (docs/webchat.md, Today): the one list, in the bot's order, folded after a screen or so behind
// "Show N more" in the same order (a fold, not a judgment), what a push named marked; then each part under it folded
// to one line: what he set aside himself (Open, not now), what got done today, today's calendar, what to read, the briefing where
// it goes to Home alone, the commute where it is on; Give a file last.
function renderHome(box) {
  const x = S.home, lens = lensRoom();
  if (!x) { box.replaceChildren(h('p', { class: 'empty' }, 'Loading...'), giveRow()); return; }
  if (lens) { lensHome(box, x, lens); return; }
  const was = (cls) => Boolean(box.querySelector(`details.${cls}[open]`)); // a part the owner opened stays open
  const rows = withActed(x.left, 'left'), marked = rows.filter(pushNamed);
  if ([...marked, rows.find((it) => refOf(it) === S.item)].some((it) => it && rows.indexOf(it) >= FOLD_AT)) S.listAll = true; // a row a push named, or the one open, is never under the fold
  const cut = S.listAll || rows.length <= FOLD_AT + 2 ? rows.length : FOLD_AT;
  const main = [h('section', { class: 'h-card h-list' }, h('div', { class: 'h-list-head h-count-head' }, h('h2', {}, x.heading)), // over chat where docked
    S.named && !marked.length ? h('p', { class: 'h-quiet h-gone-named', role: 'status' }, 'What that notification named is off your list now.') : null,
    rows.length ? h('ul', { class: 'h-items', 'aria-label': 'Today' }, rows.slice(0, cut).map(homeItem)) : null,
    rows.length > cut ? h('button', { type: 'button', id: 'list-more', class: 'btn plain h-more',
      onclick: () => { S.listAll = true; renderThreads(); } }, `Show ${rows.length - cut} more`) : null)];
  const folds = [];
  const fold = (cls, head, ...kids) => folds.push(h('details', { class: `h-card ${cls}`, open: was(cls) }, h('summary', {}, head), ...kids));
  if ((x.held || []).length) fold('h-peek', `Open, not now (${x.held.length})`, h('p', { class: 'h-fold-line' }, 'You set these aside. Each comes back when something changes, or in a week.'), items(x.held, 'Open, not now', 'held'), doneAll(x.held));
  const done = x.done || [];
  if (done.length) {
    const shown = S.doneAll ? done : done.slice(0, 5);
    fold('h-done', `Done today (${done.length})`, h('ul', {}, withActed(shown, 'done').map(homeItem)),
      done.length > 5 ? h('button', { type: 'button', id: 'done-all', class: 'btn plain small', 'aria-expanded': String(Boolean(S.doneAll)),
        onclick: () => { S.doneAll = !S.doneAll; renderThreads(); $('done-all').focus(); } }, S.doneAll ? 'Show less' : 'Show all') : null);
  }
  const cal = x.calendar || [];
  if (cal.length) {
    fold('h-cal', `Today's calendar (${cal.length})`, h('ul', {}, cal.map((e) => h('li', { class: e.past ? 'past' : null },
      h('time', {}, e.all_day ? 'All day' : `${hm(e.start)} to ${hm(e.end)}`), h('span', { class: 'h-title' }, e.title)))));
  } else folds.push(h('p', { class: 'h-card h-cal-none' }, x.calendar_not_read || 'Nothing on your calendar today.'));
  // To read: the newest mail digests, each opening beside Today; a digest not yet read carries a dot. Its menu
  // mutes or unmutes the digests, as a colour's menu does a project.
  const dg = S.channels.find((c) => c.kind === 'digest' && !c.archived && !c.hidden), reads = dg ? newest(topicsOf(dg.id)).slice(0, 4) : [];
  if (reads.length) {
    folds.push(h('details', { class: 'h-card h-read', open: was('h-read') }, h('summary', { class: 'h-read-head' }, h('span', {}, `To read (${reads.length})`), h('button', { type: 'button',
      class: 'icon h-read-menu', 'aria-label': 'Mail digests: options', 'aria-haspopup': 'dialog', onclick: (e) => { e.preventDefault(); roomMenu(dg.id); } }, '⋯')),
    h('ul', {}, reads.map((p) => {
      const n = countOf(tkey(dg.id, threadOf(p)));
      return h('li', {}, h('a', { class: 'h-row' + (n ? ' unread' : ''), href: hashFor(dg.id, threadOf(p)) }, h('span', { class: 'h-title' }, threadTitle(p)),
        n ? newDot() : h('time', {}, when(p.last_at || p.posted_at, true))));
    }))));
  }
  for (const r of x.reports || []) { // the briefing where it went to Home alone (in chat otherwise), folded
    folds.push(h('details', { class: `h-card h-report r-${r.kind}`, id: `home-${r.kind}`, open: S.homeFocus === r.kind || was(`r-${r.kind}`) },
      h('summary', {}, r.title), h('div', { class: 'text' }, markdown(r.text)),
      h('button', { type: 'button', class: 'btn small', onclick: () => askAbout(`About ${r.title.toLowerCase()}: `) }, 'Ask')));
  }
  if (x.commute && x.commute.show) fold('h-commute-fold', x.commute.title, commuteCard(x.commute, true)); // where it is on: one line
  folds.push(giveRow()); // Give a file, where there is no drag: last, never over the list
  keepOpen(box, [h('div', { class: 'h-area' }, h('div', { class: 'h-page' }, h('div', { class: 'h-main' }, ...main), h('div', { class: 'h-side' }, ...folds)))],
    S.homeOpen && `.h-block[data-ref="${CSS.escape(S.homeOpen)}"]`);
  const focus = S.homeFocus && $(`home-${S.homeFocus}`);
  if (focus && todayVisible()) { S.homeFocus = ''; focus.scrollIntoView({ block: 'start' }); }
  const first = marked.length && todayVisible() && !S.namedShown && box.querySelector('.h-block.named');
  if (first) { S.namedShown = true; first.scrollIntoView({ block: 'center' }); }
}

// An item is a project's when it names the room's project (or the room's own name), or it is a topic of the room.
const keyOf = (t) => fold(t).replace(/[^\p{L}\p{N}]+/gu, '');
const inLens = (it, room) => (Boolean(it.project) && [(room.project || {}).name, roomSlug(room)].some((n) => n && keyOf(n) === keyOf(it.project)))
  || (it.href || '').startsWith(`${hashFor(room.id)}/`);
// One project's Home: its name in its colour, what is left for the owner in it, anything overdue elsewhere under it, what
// waits for later and what got done in it today, and how many things wait outside it, a tap from Everything. Its count is
// the explorer's, and the count outside it the Everything chip's (waitingIn, waitingOut).
function lensHome(box, x, room) {
  const mine = (list) => (list || []).filter((it) => inLens(it, room) || it.urgency === 'overdue'), main = mainChannel();
  const left = x.left.filter((it) => inLens(it, room)), late = x.left.filter((it) => !inLens(it, room) && it.urgency === 'overdue');
  const out = waitingOut(room), done = mine(x.done), held = mine(x.held);
  keepOpen(box, [h('div', { class: 'h-area' }, h('div', { class: 'h-page h-lens' }, h('header', { class: 'h-hello' }, h('p', { class: 'h-day' }, x.day || ''),
    h('h1', { class: 'h-greet room-title', css: room.color ? { '--room-color': room.color } : null }, channelName(room))),
  h('div', { class: 'h-main' }, out && main ? h('p', { class: 'h-shape' }, `${out} ${out === 1 ? 'thing waits' : 'things wait'} outside this project. `,
    h('a', { href: hashFor(main.id) }, 'Show everything')) : null,
  h('section', { class: 'h-card h-list' }, h('div', { class: 'h-list-head' }, h('h2', {}, `In this project (${left.length})`)),
    left.length ? items(left, 'In this project', 'left') : h('p', { class: 'h-quiet' }, 'Nothing waits for you in this project.')),
  late.length ? h('section', { class: 'h-card h-list h-late' }, h('div', { class: 'h-list-head' }, h('h2', {}, `Overdue elsewhere (${late.length})`)),
    items(late, 'Overdue elsewhere', 'late')) : null, giveRow()),
  h('div', { class: 'h-side' }, done.length ? h('details', { class: 'h-card h-done' }, h('summary', {}, `Done today (${done.length})`),
    h('ul', {}, withActed(done, 'done').map(homeItem))) : null,
  held.length ? h('details', { class: 'h-card h-peek' }, h('summary', {}, `Open, not now (${held.length})`), items(held, 'Open, not now', 'held')) : null)))],
  S.homeOpen && `.h-block[data-ref="${CSS.escape(S.homeOpen)}"]`);
}

/* -- Home items (docs/webchat.md, Home) ------------------------------ */

// A tap opens an item in place, one at a time, as a request's block (GET /api/home/item): the quick briefing the bot
// builds in code, the deeper briefing a model wrote ahead of the tap with its next steps, then the item's own choices
// and the line or the date a choice asks for. Only where the bot has none, one older than the thread or a failed one
// does the page ask for it (POST /api/home/deeper) and read the item again on its `home-item` event; one that comes
// after the card opened goes below everything, so nothing under a thumb moves, and above the choices on the next open.
// A choice acts at once (POST /api/home/act) and the card says what the bot did; one it can take back
// offers Undo, counting down to the end of the bot's window (`undo_until`). The item holds its place from the tap until
// then, though Home read again lacks it. No choice sends: Send is the request's card, opened in its item.
Object.assign(S, { homeOpen: '', homeCards: new Map(), homeActed: new Map(), homeSaid: new Map(), homeIn: null, itemSeq: {}, undoMs: 30000,
  homeTop: {}, homeMore: new Set(), homeNotes: {} });
const ready = (x) => Boolean(x && x.deeper && x.deeper.state === 'ready' && !x.deeper.stale);
// The milliseconds left of the bot's Undo window ending at `until` (its clock's seconds); a clock far from the bot's reads its whole window.
const undoLeft = (until) => { const ms = until * 1000 - Date.now(); return ms > 0 && ms <= 60000 ? ms : S.undoMs; };
const undoWords = (end) => `${Math.max(0, Math.ceil((end - Date.now()) / 1000))} seconds to undo`;
const undoTick = () => { S.undoTick = S.undoTick || setInterval(() => { // the seconds left, on each card that offers Undo
  const on = document.querySelectorAll('[data-end]'); // on a row and in its thread
  on.forEach((el) => { el.textContent = undoWords(Number(el.dataset.end)); });
  if (!on.length) S.undoTick = clearInterval(S.undoTick);
}, 1000); };
const refOf = (it) => it.ref || it.id;
const cardsOff = () => Boolean(S.me && S.me.card_actions === false); // the rule Action requests' buttons follow
const itemLi = (ref) => $('thread-list').querySelector(`.h-block[data-ref="${CSS.escape(ref)}"]`);
const listOf = (ref) => ['left', 'held', 'done'].find((k) => (S.home[k] || []).some((it) => refOf(it) === ref));
const listed = (ref) => (listOf(ref) ? S.home[listOf(ref)].find((it) => refOf(it) === ref) : (S.homeActed.get(ref) || {}).it);
// An item a choice took off Home holds its place until its line has been read; one Home lists again (in any list) is not drawn twice.
const withActed = (list, kind) => [...S.homeActed].reduce((out, [ref, a]) => (a.list === kind && !listOf(ref)
  ? [...out.slice(0, a.at), a.it, ...out.slice(a.at)] : out), list);

// Gives `parent` the children `kids`, where those it holds already stay in the page: a focused field among them keeps
// its focus, its words and a phone's keyboard through a redraw.
function patch(parent, kids) {
  [...parent.childNodes].forEach((n) => { if (!kids.includes(n)) n.remove(); });
  let at = parent.firstChild;
  for (const k of kids) { if (k === at) at = at.nextSibling; else parent.insertBefore(k, at); }
}
const sameAttrs = (a, b) => {
  [...a.attributes].forEach((x) => { if (!b.hasAttribute(x.name)) a.removeAttribute(x.name); });
  [...b.attributes].forEach((x) => a.setAttribute(x.name, x.value));
};
// A list drawn again (an event, a read every five minutes) as `kids`, the open block `sel` finds in both kept as it is
// (an answer chosen, words typed, the focus), the new drawing around it: Home's open item, Action requests' open request.
function keepOpen(box, kids, sel) {
  const wrap = h('div', {}, ...kids), old = sel && box.querySelector(sel), twin = old && wrap.querySelector(sel);
  const up = (n, top) => { const out = []; for (; n && n !== top; n = n.parentNode) out.push(n); return out; };
  const A = twin ? up(old, box) : [], B = twin ? up(twin, wrap) : [];
  if (!twin || A.length !== B.length || A.some((n, i) => n.tagName !== B[i].tagName)) { box.replaceChildren(...wrap.childNodes); return; }
  for (let i = 1; i < A.length; i++) { patch(A[i], [...B[i].childNodes].map((n) => (n === B[i - 1] ? A[i - 1] : n))); sameAttrs(A[i], B[i]); }
  patch(box, [...wrap.childNodes].map((n) => (n === B[B.length - 1] ? A[A.length - 1] : n)));
}
// One item drawn again where it is: its row's head and the parts of its row whose data changed (`data-sig`), and its
// thread in chat while it is open there. A part with a card on its way stays as it is until the answer comes (act).
function drawItem(ref) {
  if (ref && ref === S.item) drawItemView();
  const old = ref && itemLi(ref), it = old && listed(ref);
  if (!it) return;
  const fresh = homeItem(it);
  if (old.classList.contains('h-gone') !== fresh.classList.contains('h-gone')) { old.replaceWith(fresh); return; }
  sameAttrs(old, fresh);
  keepField(old, () => patch(old, [...fresh.children].map((n) => {
    const o = old.querySelector(`:scope > [data-pane="${n.dataset.pane}"]`);
    if (!o || !n.dataset.pane) return n;
    sameAttrs(o, n);
    if (n.dataset.pane === 'head') o.replaceChildren(...n.childNodes);
    else patch(o, [...n.children].map((k) => [...o.children].find((x) => x.dataset.part && x.dataset.part === k.dataset.part
      && (x.dataset.sig === k.dataset.sig || Boolean(x.querySelector('[data-acting]')))) || k));
    return o;
  })));
}

/* -- An item's thread (docs/webchat.md, The item's thread) -- */

// A row opens its item in the chat pane: its title, project and state over its context (the
// email folded, what Tacitus has, the deeper briefing), its card where it has one (the real Send or Create card, on its
// own route), its conversation with Tacitus and a box that tells Tacitus what to do with it. Everything that asks the
// model runs there, visibly; Back, Escape or the browser's Back return to the conversation's list. On a phone it takes
// the screen. The address is #/item/<ref>, so a link opens it the same way.
const ITEM = 'item';
Object.assign(S, { item: '', itemConv: null, itemSeen: new Map(), pressed: new Map() });
function openItem(ref, from = location.hash) {
  if (!ref) return;
  if (S.item === ref) { loadItem(ref); $('item-title').focus({ preventScroll: true }); return; } // its row again: read anew
  if (!S.item) S.itemFrom = { hash: from, today: $('today-tray').open };
  goTo(itemHash(ref), Boolean(S.item)); // one entry from the list to the items (route shows it)
}
function showItem(ref) {
  const was = S.item;
  if (was !== ref) {
    if (was) S.homeNotes[was] = $('item-text').value; // what he typed stays with its item
    $('item-text').value = S.homeNotes[ref] || '';
    growItem();
    Object.assign(S, { item: ref, homeOpen: ref, itemConv: null, homeIn: null });
    S.homeSaid.delete(ref); S.homeMore.delete(ref);
    S.homeTop = { ref, top: ready(S.homeCards.get(ref)) };
    if (POP.open && POP.open.homeIn) popClose(false);
  }
  $('item').hidden = false;
  $('thread').classList.add('item-on');
  document.body.classList.add('item-view');
  if (was && was !== ref) drawItem(was);
  drawItem(ref);
  shape();
  if (was === ref) return;
  loadItem(ref, true);
  setTimeout(() => { if (!$('item').contains(document.activeElement)) $('item-title').focus({ preventScroll: true }); }); // never over its box
}
function hideItem() {
  const was = S.item;
  Object.assign(S, { item: '', homeOpen: '', itemConv: null, homeIn: null });
  $('item').hidden = true;
  $('thread').classList.remove('item-on');
  document.body.classList.remove('item-view');
  if (was) drawItem(was);
  shape();
}
const itemBack = () => {
  const c = chan(S.channel) || mainChannel();
  S.returnToday = true;
  goBack(S.itemFrom?.hash || (c ? hashFor(c.id, S.channel === c.id ? S.thread : '') : hashFor(HOME)));
};
// Its title, its project in its colour, and where it stands (its kind, how urgent, Working, what a send left open).
function itemHead(it, x) {
  // Its reason, as its row says it ("Due tomorrow", "Waiting 4 days"), says Due or Overdue already: no urgency word then.
  const c = projOf(it), why = (x && x.why) || it.why || '', word = why ? '' : URGENT[it.urgency], busy = busyOn(it, x || {});
  $('item-title').textContent = (x && x.title) || it.title || 'An item';
  $('item-meta').replaceChildren(...[h('span', { class: 'h-label' }, (x && x.label) || it.label || ''),
    why ? h('span', { class: 'h-reason' }, why) : null, word ? h('span', { class: `req-flag u-${it.urgency}` }, word) : null,
    it.project ? h('a', { class: 'req-proj' + (c ? ' room' : ''), href: c ? hashFor(c.id) : null, css: c && c.color ? { '--room-color': c.color } : null }, it.project) : null,
    busy ? h('span', { class: 'sticker st-working' }, 'Working') : null,
    S.itemLeft ? h('span', { class: 'sticker st-done' }, 'Done here') : null].filter(Boolean));
  const to = S.itemFrom?.today && !docked() ? 'Today' : CHAT; // where Back goes: the tray it came from on a phone, else chat
  $('item-back-name').textContent = to;
  $('item-back').setAttribute('aria-label', `Back to ${to === CHAT ? 'chat' : to}`);
  whereAt($('item-title').textContent);
}
// The item's conversation (its turns with Tacitus), read once and then kept by the stream; the first line Tacitus wrote
// when it opened is the context above, said once.
const OPENING = /From Home \((?:item|case) /;
async function loadConv(ch, tk) {
  const key = tkey(ch, tk);
  if (S.msgs.has(key) && S.msgs.get(key).read) return;
  if (!S.msgs.has(key)) S.msgs.set(key, []);
  try {
    const rows = await call('GET', `/channels/${enc(ch)}/threads/${enc(tk)}`);
    rows.forEach(remember);
    const held = new Map(S.msgs.get(key).map((m) => [m.id, m]));
    const merged = rows.map((r) => { const mine = held.get(r.id); held.delete(r.id); return mine && (mine.updated_at || 0) > (r.updated_at || 0) ? mine : r; })
      .concat([...held.values()]).sort((x, y) => (x.seq || 0) - (y.seq || 0));
    S.msgs.set(key, Object.assign(merged, { read: true }));
  } catch { return; }
  if (S.itemConv && tkey(...S.itemConv) === key) drawItemView();
}
const itemSoon = () => { clearTimeout(S.itemTimer); S.itemTimer = drawLater(drawItemView, 60); };
function drawItemView() {
  const ref = S.item;
  if (!ref) return;
  const it = listed(ref) || S.itemSeen.get(ref) || { id: ref, kind: '', title: '' };
  if (listed(ref)) S.itemSeen.set(ref, it);
  const x = S.homeCards.get(ref), gone = !listOf(ref) && Boolean(x) && !S.homeActed.has(ref);
  S.itemLeft = gone;
  const th = x && x.thread;
  S.itemConv = th && th.channel && th.thread_key ? [th.channel, th.thread_key] : null;
  if (S.itemConv) loadConv(...S.itemConv);
  itemHead(it, x);
  const box = $('item-body'), stick = box.scrollHeight - box.scrollTop - box.clientHeight < 120, held = heldMsg(box);
  const msgs = S.itemConv ? (S.msgs.get(tkey(...S.itemConv)) || []).filter((m, i) => !(i === 0 && m.author !== 'owner' && OPENING.test(m.text || ''))) : [];
  const r = x && reqFor(x, it), inConv = r && S.itemConv && msgs.some((m) => m.id === r.id && m.channel === r.channel);
  const last = (x && x.note && x.note.last) || {}, next = gone ? (S.home ? S.home.left.find((y) => refOf(y) !== ref) : null) : null;
  // Each part drawn again only where its data changed, so a field in use, an answer chosen or a card on its way stays.
  const kept = (cls, kids) => { const fresh = h('div', { class: `${cls} h-body`, 'data-item': ref }, ...kids);
    const old = box.querySelector(`:scope > .${cls}[data-item="${CSS.escape(ref)}"]`);
    if (!old) return fresh;
    sameAttrs(old, fresh);
    patch(old, [...fresh.children].map((k) => [...old.children].find((x) => x.dataset.part && x.dataset.part === k.dataset.part
      && (x.dataset.sig === k.dataset.sig || Boolean(x.querySelector('[data-acting]')))) || k));
    return old; };
  keepField(box, () => patch(box, [kept('i-ctx', itemBody(it, { inConv, conv: Boolean(S.itemConv), left: gone })),
    ...msgs.map((m) => (keeps(held, m) ? held : renderMsg(m))),
    S.itemConv && r && !inConv ? kept('i-card', [reqPart(r)]) : null,
    last.state === 'working' ? h('p', { class: 'req-busy i-busy', role: 'status' }, `${B.assistant} is working on it.`) : null,
    gone ? h('div', { class: 'i-next', role: 'status' }, h('p', {}, 'This item is off your list.'),
      next ? h('a', { class: 'btn primary', href: itemHash(refOf(next)), onclick: (e) => { e.preventDefault(); openItem(refOf(next)); } }, `Next: ${next.title}`)
        : h('a', { class: 'btn', href: '#', onclick: (e) => { e.preventDefault(); itemBack(); } }, 'Back to the conversation')) : null].filter(Boolean)));
  if (stick && msgs.length) box.scrollTop = box.scrollHeight;
  itemBox(it, x);
}
// The box under the item: what typing does for this kind (a note: one turn in the item's thread that answers, drafts or
// both), its quick answers above it; an item that takes no words says what to do instead.
function itemBox(it, x) {
  const n = (x && x.note) || null, open = Boolean(n && n.open) && !S.itemLeft, busy = ((n || {}).last || {}).state === 'working';
  const words = `Tell ${B.assistant} what to do with this`, ta = $('item-text');
  ta.hidden = !open; $('item-send').hidden = !open;
  if (ta.placeholder !== words) Object.assign(ta, { placeholder: words }), ta.setAttribute('aria-label', words);
  S.itemSendable = open && !busy && !cardsOff();
  sendable();
  const off = !open && x ? (S.itemLeft ? '' : reqFor(x, it) ? 'Nothing goes out until you tap its button above.' : '') : '';
  Object.assign($('item-off'), { hidden: !off, textContent: off });
  const chips = open ? (n.chips || []) : [];
  $('item-box').hidden = !open && !off; // nothing to type and nothing to say: no box
  if ($('item-chips').dataset.sig !== JSON.stringify(chips)) {
    $('item-chips').dataset.sig = JSON.stringify(chips);
    $('item-chips').replaceChildren(...chips.map((c) => h('button', { type: 'button', class: 'btn answer-pick', title: c, onclick: () => {
      ta.value = S.homeNotes[S.item] = c; growItem(); ta.focus(); ta.setSelectionRange(c.length, c.length); } }, c)));
  }
  $('item-chips').hidden = !chips.length;
}
const growItem = () => { const ta = $('item-text'); ta.style.height = ''; if (ta.value) ta.style.height = `${Math.min(ta.scrollHeight, 160)}px`; sendable(); };
const sendable = () => { $('item-send').disabled = !S.itemSendable || !$('item-text').value.trim(); }; // words, and no turn at work
async function itemSend() {
  const ref = S.item, ta = $('item-text'), words = ta.value.trim(), it = listed(ref) || S.itemSeen.get(ref);
  if (!words || !it || $('item-send').disabled) return;
  ta.value = ''; delete S.homeNotes[ref]; growItem();
  const o = await homeAct(it, 'note', words);
  if (o.ok) loadItem(ref); else if (!ta.value.trim()) { ta.value = words; S.homeNotes[ref] = words; growItem(); }
}

// The item from the bot (the last answer asked for wins). An open asks for a deeper briefing the bot lacks, holds from
// an older thread or could not write; a read after the `home-item` event never does.
async function loadItem(ref, opened = false) {
  const n = (S.itemSeq[ref] = (S.itemSeq[ref] || 0) + 1);
  let x;
  try { x = await call('GET', `/home/item?ref=${enc(ref)}&tz=${enc(homeZone())}`); } catch (e) {
    if (e.status === 404 && (S.homeActed.has(ref) || (S.item === ref && S.homeCards.has(ref)))) { drawItem(ref); return; } // it left Home: its thread stays
    x = { ...S.homeCards.get(ref), error: `${B.assistant} could not open this item: ${e.message}` };
  }
  if (n !== S.itemSeq[ref]) return;
  S.homeCards.set(ref, x);
  if (opened && S.homeOpen === ref) S.homeTop = { ref, top: ready(x) };
  drawItem(ref);
  const d = x.deeper || {};
  if (opened && S.homeOpen === ref && !x.error && !x.pending && (['none', 'failed'].includes(d.state) || d.stale)) deeper(ref);
}
async function deeper(ref) {
  const n = S.itemSeq[ref];
  let out;
  try { out = await call('POST', '/home/deeper', { ref }); } catch (e) { out = { state: 'failed', note: `${B.assistant} could not start reading it: ${e.message}` }; }
  const x = S.itemSeq[ref] === n && S.homeCards.get(ref); // a read since is newer than this answer
  if (x && ['working', 'failed'].includes(out.state)) { x.deeper = { ...x.deeper, state: out.state, note: out.note }; drawItem(ref); }
  else if (x && out.state !== (x.deeper || {}).state) loadItem(ref);
}

// The card: the quick briefing, the deeper briefing (here when it was ready as the card opened), the choices, the line
// or the date a choice asks for, the bot's line (and the deeper briefing that came later). Ask is one of the choices. An act Undo
// can take back: the bot's line and Undo.
function itemBody(it, o = {}) {
  const ref = refOf(it), a = S.homeActed.get(ref), x = S.homeCards.get(ref) || (it.brief ? it : null), b = (x && x.brief) || {};
  const held = a && !a.back ? a : x && x.pending && { ...x.pending, end: Date.now() + undoLeft(x.pending.until) };
  if (held) undoTick();
  const m = S.homeIn && S.homeIn.ref === ref && !onRow(x || it, S.homeIn.id) ? S.homeIn : null, step = Boolean(m && m.id.startsWith('step:'));
  // A request's card shows in its item's thread: its Send or Create with the card's own route, in place of Open it (with
  // a conversation, under it: reqPart), also one that lives in a conversation.
  const r = x && reqFor(x, it), c = r ? { ...x, choices: (x.choices || []).filter((ch) => ch.id !== 'open') } : x;
  const none = Boolean(c && !(c.choices || []).length), told = S.homeSaid.get(ref) || {};
  const said = r && told.goto ? {} : told; // the card is here: no link to it
  const top = S.homeTop.ref === ref && S.homeTop.top, d = (x && x.deeper) || {}, mail = x && x.mail;
  if (said !== told) S.homeSaid.delete(ref); // its Send card has shown: the line does not come back when that card is thrown away
  const deep = x ? part('deeper', [d, step && [m.id, m.mode], cardsOff(), S.showDetails], deeperPart(it, d, step && m)) : null;
  return [mail ? part('mail', [mail], h('details', { class: 'card-quoted' }, h('summary', {}, mail.label),
    h('pre', { class: 'card-body' }, clean(mail.text)), mail.cut ? h('p', { class: 'h-quiet' }, 'The rest is in your mail.') : null)) : null,
  part('brief', [x && b, x && x.error], x ? [...[b.what, b.asked, b.due].filter(Boolean).map((t) => h('p', {}, t)),
    (b.standing || []).length ? h('ul', {}, b.standing.map((t) => h('li', {}, t))) : null, b.next ? h('p', { class: 'h-then' }, b.next) : null,
    x.error ? h('p', { class: 'answer-failed', role: 'alert' }, x.error) : null] : h('p', { class: 'h-quiet' }, 'Loading...')),
  c !== x && !o.conv && !o.inConv ? reqPart(r) : null,
  top && !o.left ? deep : null, x && (x.acts || []).length && !held && !o.left ? actsPart(it, x, x.acts) : null,
  c && !none && !held && !o.left ? part('choices', [c.kind, c.choices, c.goto, cardsOff()], choiceRow(it, c)) : null,
  part('in', !step && m && [m.id, m.mode], !step && m && !o.left ? inputRow(it, m) : null), // an item off the list offers nothing more
  x && x.note && !o.conv && !held ? part('tell', [x.note, cardsOff()], tellPart(it, x)) : null, saidLine(said),
  part('links', [none, c !== x], none && c === x && it.href ? h('a', { class: 'req-from', href: it.href }, 'Open it there') : null,
    none && it.link ? h('a', { class: 'req-from', href: it.link, target: '_blank', rel: 'noopener noreferrer' }, 'Open in Outlook') : null),
  top || o.left ? null : deep,
  held && !held.card ? part('outcome', [held.said, held.undo, held.end], h('p', { class: 'h-said', role: 'status' }, held.said), held.undo ? h('p', { class: 'h-undo' },
    h('button', { type: 'button', class: 'btn small', 'data-key': `${ref}/undo-i`, onclick: () => undoItem(ref, held.undo) }, 'Undo'),
    h('span', { class: 'h-quiet', 'data-end': held.end }, undoWords(held.end))) : null) : null];
}
const reqPart = (r) => part('req', [r.updated_at, r.waiting, r.working, (r.lines || []).length, r.next, cardsOff()], reqBody(r));
const part = (name, sig, ...kids) => h('div', { class: `h-${name}`, 'data-part': name, 'data-sig': JSON.stringify(sig) }, ...kids);
const onRow = (x, id) => (x.acts || []).some((c) => c.id === id);
const saidLine = (said) => h('p', { class: 'card-note h-note', 'data-part': 'note', 'data-sig': JSON.stringify(said), 'aria-live': 'polite' },
  said.text || '', said.goto ? [' ', h('a', { class: 'req-from', href: said.goto }, 'Open the card')] : null);
// One list: the row's buttons in the open item too (Done, Later, ...), with Later's days under them, so an item opened
// from Today on a phone, where the tray is closed, still has them.
function actsPart(it, x, acts) {
  const ref = refOf(it), m = S.homeIn && S.homeIn.ref === ref && onRow({ acts }, S.homeIn.id) ? S.homeIn : null;
  return part('acts', [acts, cardsOff(), m && [m.id, m.mode]], h('div', { class: 'card-actions', role: 'group', 'aria-label': 'Done or later' },
    acts.filter(named).map((c) => choiceBtn(it, c, x))), m ? inputRow(it, m) : null);
}
// One list: the row's buttons, Later's days under them, and the line a press gets, from the row's menu.
function actsRow(it, x, acts) {
  const ref = refOf(it), m = S.homeIn && S.homeIn.ref === ref && onRow({ acts }, S.homeIn.id) ? S.homeIn : null;
  return [part('row', [acts, cardsOff()], h('div', { class: 'card-actions', role: 'group', 'aria-label': 'Next step' },
    acts.filter(named).map((c) => choiceBtn(it, c, x))), cardsOff() ? h('p', { class: 'card-note' }, noCards()) : null),
  part('in', m && [m.id, m.mode], m ? inputRow(it, m) : null), saidLine(S.homeSaid.get(ref) || {})];
}
// The last note's turn where the item has no thread to show it in yet: what he asked, Tacitus working, then its answer
// or that a draft is ready. The box that takes a note is the item thread's own (itemBox).
function tellPart(it, x) {
  const last = x.note.last || {}, busy = last.state === 'working';
  if (!last.state) return [];
  return [h('p', { class: 'h-asked' }, h('span', { class: 'h-label' }, last.tap ? 'You tapped: ' : 'You asked: '), last.asked),
    busy ? h('p', { class: 'req-busy', role: 'status' }, `${B.assistant} is working on it.`)
      : h('p', { class: last.state === 'failed' ? 'answer-failed' : 'h-answer', role: 'status' }, last.said),
    last.state === 'drafted' && !x.req ? h('p', { class: 'h-then' }, 'A draft is ready.', last.card ? [' ', h('a', { class: 'req-from',
      href: last.card }, 'Open the card')] : null) : null];
}
// The choices as buttons, as Action requests' decision draws its answers for an item that waits on one.
function choiceRow(it, x) {
  if (x.kind === 'question' && x.choices.some((c) => /^answer/.test(c.id))) {
    const acts = x.choices.map((c) => ({ ...c, pick: /^answer:/.test(c.id), ask: c.input === 'text' && c.label }));
    return answerCard({ card: { question: { go: x.choices.some((c) => c.id === 'not_needed') ? '' : 'Answer' }, actions: acts } },
      ({ action_id: id, text }) => choose(it, x.choices.find((c) => c.id === id), text));
  }
  return [h('div', { class: 'card-actions', role: 'group', 'aria-label': 'Next step' }, x.choices.filter(named).map((c) => choiceBtn(it, c, x))),
    cardsOff() ? h('p', { class: 'card-note' }, noCards()) : null];
}
// A choice that only leads where the item names (its block, Outlook) is a link, as a step that opens a page (a case's
// portal) is; the rest are buttons, a step's with its words.
function choiceBtn(it, c, x) {
  const ref = refOf(it), cls = `btn${{ primary: ' primary', danger: ' danger', plain: ' plain' }[c.style] || ''}`;
  if (['open', 'outlook'].includes(c.id) && x.goto) { // Open the card: its thread, where it is (the item is open already)
    const to = c.id === 'open' ? x.goto.replace(/^(#\/[^/]+\/[^/]+)\/[^/]+$/, '$1') : x.goto;
    return h('a', { class: cls, href: to, ...(/^https:/.test(to) ? { target: '_blank', rel: 'noopener noreferrer' } : {}) }, c.label);
  }
  if (/^https:\/\/[^\s<>|]+$/.test(c.href || '')) {
    return h('a', { class: cls, href: c.href, target: '_blank', rel: 'noopener noreferrer', 'data-key': `${ref}/${c.id}` }, c.label,
      c.detail ? [' ', h('span', { class: 'h-detail' }, c.detail)] : null);
  }
  return h('button', { type: 'button', class: cls, 'data-key': `${ref}/${c.id}`, disabled: cardsOff(), onclick: () => choose(it, c),
    'aria-expanded': c.input ? String(Boolean(S.homeIn && S.homeIn.ref === ref && S.homeIn.id === c.id)) : null },
  c.label, c.detail ? [' ', h('span', { class: 'h-detail' }, c.detail)] : null);
}
// Later's days, the day control (a date choice, Later's Pick a date), or one line of the owner's words (what the reply
// says), its own button acting with it.
function inputRow(it, m) {
  const ref = refOf(it), go = (arg) => homeAct(it, m.id, arg), btn = (label, onclick) => h('button', { type: 'button', class: 'btn', onclick }, label);
  if (m.mode === 'later') {
    return h('div', { class: 'card-actions', role: 'group', 'aria-label': 'Later' }, (m.options || [{ arg: 'tomorrow', label: 'Tomorrow' },
      { arg: 'monday', label: 'Monday' }, { arg: 'date', label: 'Pick a date' }]).map((o) => btn(o.label, () => (o.arg !== 'date' ? go(o.arg)
      : (Object.assign(m, { mode: 'date', min: o.min, max: o.max }), drawItem(ref),
        itemNodes(ref).map((n) => n.querySelector('.day-pick input')).find(Boolean)?.focus())))));
  }
  if (m.mode === 'date') return dayPick(`${ref}/${m.id}`, { ...m, min: m.min || new Date(Date.now() + 864e5).toLocaleDateString('en-CA') }, go);
  const f = h('input', { class: 'card-ask', maxlength: 300, autocomplete: 'off', 'data-key': `${ref}/in`, 'aria-label': m.label,
    placeholder: 'What should it say?', enterkeyhint: 'done' });
  f.value = m.text;
  const ok = () => f.value.trim() && go(f.value.trim());
  f.addEventListener('input', () => { m.text = f.value; });
  f.addEventListener('keydown', (e) => { if (e.key === 'Enter' && !e.isComposing) { e.preventDefault(); ok(); } });
  return h('div', { class: 'card-actions' }, f, h('button', { type: 'button', class: 'btn primary', onclick: ok }, 'Draft'));
}
// The deeper briefing: its text (folded past a few lines, with Show more), its next steps as buttons (the last one
// Ask, where the item's own choices have none), which model wrote it only where Settings shows agent and model details; while a newer
// one is written, the old text and a quiet line, no steps; a failure or the day's limit in the bot's plain words.
function deeperPart(it, d, m) {
  const ref = refOf(it), x = S.homeCards.get(ref) || {}, busy = ['working', 'none'].includes(d.state) || d.stale;
  const done = d.state === 'ready' && !busy, more = S.homeMore.has(ref), long = (d.text || '').length > 320 || (d.text || '').split('\n').length > 8;
  const by = S.showDetails === true && done && (d.by === 'local' ? 'Your own model' : d.model || (d.by && 'A hosted model'));
  const note = d.note || (d.state === 'failed' ? `${B.assistant} could not read the messages this time.` : d.state === 'unavailable' && d.text);
  return [...(d.text && d.state !== 'unavailable' ? [h('p', { class: 'h-label' }, 'From the messages'),
    h('div', { class: `text${long && !more ? ' h-fold' : ''}` }, markdown(d.text)), long ? h('button', { type: 'button', class: 'btn plain small',
      'aria-expanded': String(more), onclick: unfold(S.homeMore, ref) }, more ? 'Show less' : 'Show more') : null] : []),
    busy ? h('p', { class: 'req-busy', role: 'status' }, 'Reading the messages...') : null,
    by ? h('p', { class: 'h-quiet' }, [by, d.at && when(d.at)].filter(Boolean).join(' · ')) : null,
    note ? h('p', { class: 'h-quiet' }, note, d.state === 'failed' ? h('button', { type: 'button', class: 'btn small',
      onclick: () => deeper(ref) }, 'Try again') : null) : null,
    done && (d.steps || []).length ? h('div', { class: 'card-actions', role: 'group', 'aria-label': 'Next steps' }, d.steps.filter(named).map((st) =>
      choiceBtn(it, { ...st, id: `step:${st.id}`, style: st.id === 'continue' ? 'plain' : st.style }, x))) : null, m ? inputRow(it, m) : null];
}

// A choice that asks for words or a day opens its part first; the rest act at once.
function choose(it, c, arg) {
  const ref = refOf(it);
  if (c.input && arg == null) {
    const again = Boolean(S.homeIn && S.homeIn.ref === ref && S.homeIn.id === c.id);
    popClose(false); // the choice's days or line are a menu: one open at a time, the same choice again closes it
    S.homeIn = again ? null : { ...c, ref, mode: c.input, text: '' }; // a day's: min, max, proposed
    S.days.delete(`${ref}/${c.id}`); // a day control opens at its proposed day
    drawItem(ref);
    const key = `[data-key="${CSS.escape(`${ref}/${c.id}`)}"]`, li = itemNodes(ref).find((n) => n.querySelector(key)); // its row or its thread
    if (!li) return Promise.resolve();
    const own = li.querySelector(key);
    li.querySelectorAll('.h-acts [aria-expanded], .h-body [aria-expanded]').forEach((el) => el.setAttribute('aria-expanded', String(el === own && Boolean(S.homeIn))));
    if (again) return Promise.resolve();
    popOpen({ from: own, homeIn: true, inside: (t) => Boolean(t.closest(`:is(.h-block[data-ref="${CSS.escape(ref)}"], #item) :is(.h-in, .h-deeper [role="group"], .day-pick)`)),
      close: () => { if (S.homeIn && S.homeIn.ref === ref) { S.homeIn = null; drawItem(ref); } } });
    const f = li.querySelector('.h-in input, .h-in button, .h-deeper input, .h-deeper [role="group"][aria-label="Later"] button') || own;
    if (f) f.focus(); // within the tap, so a phone's keyboard comes up
    return Promise.resolve();
  }
  return c.confirm && !confirm(c.confirm) ? Promise.resolve() : homeAct(it, c.id, arg);
}
// The choices whose turn the item shows as a note's: the note box, and a meeting thread's fixed notes (Reply with times,
// Send an invite), so the bot's line is the note's and not a second line under the row.
const NOTED = ['note', 'times', 'invite'];
// A choice from the row or the item's thread: the row shows Working while it goes; the bot's line shows in both. One the
// bot takes off Home (Done, Later, a send) leaves the list at once as its line and its Undo; the thread stays open on
// the item with the outcome. A choice that starts a turn (a note, Reply with times) runs in the item's thread, on show.
const itemNodes = (ref) => [itemLi(ref), S.item === ref ? $('item') : null].filter(Boolean);
async function homeAct(it, choice, arg) {
  const ref = refOf(it), ctl = itemNodes(ref).flatMap((n) => [...n.querySelectorAll('.h-acts button, .h-body button, .h-body input, .h-body textarea')]);
  const note = (text) => itemNodes(ref).forEach((n) => n.querySelectorAll('.h-note').forEach((el) => { el.textContent = text; }));
  const list = listOf(ref) || 'left', spot = { it, list, at: Math.max(0, (S.home[list] || []).findIndex((x) => refOf(x) === ref)), back: true, busy: true };
  S.homeActed.set(ref, spot);
  if (S.item !== ref && NOTED.includes(choice)) openItem(ref); // its turn runs where it can be seen
  ctl.forEach((c) => { c.disabled = true; });
  drawItem(ref);
  note('Working...');
  let out;
  try {
    out = await call('POST', '/home/act', { ref, choice, version: (S.homeCards.get(ref) || {}).version, ...(arg == null ? {} : { arg }) });
  } catch (e) { out = { said: e.status === 403 && T.relay ? noCards() : `That did not work: ${e.message}` }; }
  spot.busy = false;
  ctl.forEach((c) => { c.disabled = cardsOff(); });
  if (out.item) S.homeCards.set(ref, out.item); // a refusal carries the item as it is now
  if (!out.ok) {
    if (S.homeActed.get(ref) === spot) S.homeActed.delete(ref);
    drawItem(ref);
    note(out.said || 'That did not work.');
    return out;
  }
  if (POP.open && POP.open.homeIn) popClose(false);
  S.homeIn = null;
  const ms = out.undo ? undoLeft(out.undo_until) : S.undoMs;
  const req = /^#\//.test(out.goto || '') && (chan(decodeURIComponent(out.goto.split('/')[1] || '')) || {}).kind === 'dm';
  if (out.undo || out.held || out.gone) Object.assign(spot, { said: out.said, undo: out.undo || '', back: false, end: Date.now() + ms }); // a Not done, a room opened: its line alone
  else S.homeSaid.set(ref, { text: NOTED.includes(choice) ? '' : out.said || '', goto: req ? out.goto : '' }); // a draft's place: a link, Home stays
  if (NOTED.includes(choice)) loadItem(ref); // the turn in its thread: Working, then its answer or its card
  drawLater(() => { if (S.homeActed.get(ref) === spot) { S.homeActed.delete(ref); renderThreads(); drawItem(ref); } }, ms);
  homeSoon();
  if (out.goto && /^https:/.test(out.goto)) window.open(out.goto, '_blank', 'noopener');
  else if (out.goto && !req) { goTo(out.goto); if (out.said) toast(out.said); } // a conversation where the work goes on
  else { drawItem(ref); if (!itemLi(ref)) renderThreads(); }
  return out;
}
async function undoItem(ref, token) {
  let out;
  try { out = await call('POST', '/home/undo', { token }); } catch (e) { out = { said: `Could not undo: ${e.message}` }; }
  const a = S.homeActed.get(ref), x = S.homeCards.get(ref);
  if (!out.ok && a && !a.back) Object.assign(a, { said: out.said || 'Could not undo.', undo: '' });
  else if (!out.ok) toast(out.said || 'Could not undo.');
  else {
    if (a) a.back = true; // the row again, until Home lists it again
    if (x) delete x.pending;
    S.homeSaid.set(ref, { text: out.said || 'Undone.' });
    homeSoon();
    loadItem(ref);
  }
  drawItem(ref);
}

/* -- The state of a thread: stickers and the override ---------------- */

// The sticker's words per state (`none` has no sticker).
const STICKERS = { needs_you: 'Needs you', working: 'Working', waiting: 'Waiting', done: 'Done' };

// A thread row carries state_by, state_reason, state_at; an event carries by, reason, at.
const rowState = (r) => ({ state: r.state, by: r.state_by ?? r.by, reason: r.state_reason ?? r.reason, at: r.state_at ?? r.at ?? 0,
  stale: Boolean(r.stale), tap: Boolean(r.tap), aside: Boolean(r.aside) });
const stateOf = (ch, tk) => (S.states.get(tkey(ch, tk)) || {}).state || 'none';
const ageDays = (at) => { const d = Math.max(1, Math.floor((Date.now() / 1000 - (at || 0)) / 86400)); return `${d} ${d === 1 ? 'day' : 'days'}`; };

// A state the page learned on its own (an event, the owner's change, the
// bot's answer to it) is stamped in the order it came. `at` cannot order
// them: it is when the state was set, and shelving a state keeps it.
Object.assign(S, { stateSeq: 0, stateMark: new Map() });
function putState(key, s) { S.states.set(key, s); S.stateMark.set(key, ++S.stateSeq); }

// A row read from the bot sets its thread's state unless the page learned
// one after the read was asked (`asked`, S.stateSeq then): one the read did not see.
function noteState(ch, r, asked) {
  if (!r || !r.state) return;
  const key = tkey(ch, threadOf(r));
  if ((S.stateMark.get(key) || 0) <= asked) S.states.set(key, rowState(r));
}

// A tap within FLIP_GUARD_MS of the header button's label flipping was aimed at the old
// label (a card's Done, then the header's Done at once as a rule settles it): it does nothing.
const FLIP_GUARD_MS = 1500, shown = { key: '', label: '', at: 0 };

function stateShown() {
  renderChannels();
  if (S.placed && !inThread()) drawRows(); // a row's mark
  const btn = $('thread-state');
  btn.hidden = !inThread() || (chan(S.channel) || {}).kind === 'digest'; // a digest: no turn reads it, nothing to hand off or finish
  claudeShown();
  const label = stateOf(S.channel, S.thread) === 'done' ? 'Not done' : 'Done', key = tkey(S.channel, S.thread);
  if (key === shown.key && label !== shown.label) shown.at = Date.now();
  Object.assign(shown, { key, label });
  btn.textContent = label;
}

// The Claude button shows with Done, unless the bot says Claude is not set up on its computer (/me's
// `claude`, false only then). Each /me read while the app is open (`me`) brings it up to date.
function claudeShown(me) { if (me && S.me) S.me.claude = me.claude; $('to-claude').hidden = $('thread-state').hidden || (S.me || {}).claude === false; }

// The Claude button: asks Tacitus for one file for the Claude app (skills/claude-handoff.md),
// back on its reply with Send to Claude (claudeButton). A canned text a tap
// sends carries `tap`: the bot never takes it for typed words (owner_words).
const HANDOFF_ASK = 'Make a Claude handoff file for this conversation.';
function toClaude() {
  const { ch, tk } = target();
  if (!tk) return;
  const n = sendNonce();
  submit(() => call('POST', `/channels/${enc(ch)}/messages`, { text: HANDOFF_ASK, thread_key: tk, nonce: n, tap: true }), HANDOFF_ASK, []);
}

// A `thread_state` event: the sticker and the header's button follow.
function onState(d) {
  putState(tkey(d.channel, d.thread_key), rowState(d));
  // Scheduling's thread that now waits on the owner joins Everything's list.
  if (d.state === 'needs_you' && (chan(d.channel) || {}).kind === 'sched' && S.threads.has(EVERY)
    && !S.threads.get(EVERY).list.some((p) => sameRow(p, d.channel, d.thread_key))) everySoon();
  stateShown();
}
// Everything's list read again a moment after what changes which threads it holds.
const everySoon = () => { clearTimeout(S.everyTimer); S.everyTimer = setTimeout(() => loadThreads(EVERY), 300); };

// The conversations folded at Home's foot (Still open: a question older than the wait), done in one tap, asked once, as
// Needs you's Older shelf did: each as its own Done does it, but for Recent (`bulk`). Nothing is sent or deleted.
function doneAll(list) {
  const talks = (list || []).filter((it) => it.kind === 'conversation' && /^#\/[^/]+\/[^/]+$/.test(it.href || ''));
  if (talks.length < 2) return null;
  return h('button', { type: 'button', id: 'done-talks', class: 'btn plain small', onclick: async (e) => {
    if (!confirm(`Done with these ${talks.length} conversations? They leave Home. Nothing is sent or deleted.`)) return;
    e.currentTarget.disabled = true;
    for (const it of talks) {
      const [ch, tk] = it.href.slice(2).split('/').map(decodeURIComponent);
      try { await call('POST', `/threads/${enc(ch)}/${enc(tk)}/state`, { state: 'done', bulk: true }); } catch (err) { toast(`Not changed: ${err.message}`); break; }
    }
    loadHome();
  } }, `Done with the ${talks.length} conversations`);
}

// The owner's own state for a thread: done, or back to needing them. The
// sticker changes at once; the bot's answer and its event confirm it.
async function setState(ch, tk) {
  const key = tkey(ch, tk);
  const old = S.states.get(key);
  const state = old && old.state === 'done' ? 'needs_you' : 'done';
  putState(key, { state, by: 'owner', at: old ? old.at : 0,
    reason: state === 'done' ? 'You tapped Done.' : 'You tapped Not done.' });
  stateShown();
  const mark = S.stateSeq, last = () => S.stateMark.get(key) === mark; // a state learned since (an event) is newer than this answer
  try {
    const row = await call('POST', `/threads/${enc(ch)}/${enc(tk)}/state`, { state });
    if (row && row.state && last()) putState(key, rowState(row));
  } catch (e) {
    if (last()) { if (old) S.states.set(key, old); else S.states.delete(key); }
    toast(e.status === 403 && T.relay ? noCards() : `Not changed: ${e.message}`);
  }
  stateShown();
}

function remember(m) { S.known.add(tkey(m.channel, m.id)); }

async function loadThreads(ch, older) {
  // A channel read for the first time gets its list at once, marked as
  // loading: a message the stream brings during the read lands in it, and
  // the merge below keeps it (the read may predate it). Everything's list
  // (EVERY) reads every conversation's threads.
  if (!S.threads.has(ch)) S.threads.set(ch, { list: [], more: false, loading: true });
  const th = S.threads.get(ch);
  const oldest = older ? th.floor : 0;
  let q = `?limit=${PAGE}`;
  if (older && oldest) q += `&before=${oldest}`;
  const asked = S.stateSeq;
  try {
    const got = await patiently(ch === EVERY ? `/everything${q}` : `/channels/${enc(ch)}/threads${q}`, { waiting: () => toast('Reconnecting...') });
    const rows = ch === EVERY ? got.threads : got;
    noteNames(rows);
    const list = older ? th.list : th.list.filter((p) => !rows.some((r) => sameRow(r, p.channel || ch, threadOf(p))));
    for (const read of rows) {
      remember(read);
      noteState(read.channel || ch, read, asked);
      const r = newerReplies(read, th.list.find((p) => sameRow(p, read.channel || ch, threadOf(read))));
      const i = list.findIndex((p) => sameRow(p, r.channel || ch, threadOf(r)));
      if (i >= 0) list[i] = r; else list.push(r);
    }
    const floor = rows.length ? Math.min(...rows.map((r) => r.seq || Infinity)) : th.floor || 0;
    S.threads.set(ch, { list, more: older || th.loading ? rows.length >= PAGE : th.more, // a fresh read keeps the older pages
      floor: th.loading || !th.floor ? floor : Math.min(th.floor, floor) });
  } catch (e) {
    toast(`Could not load conversations: ${e.message}`);
    th.loading = false;
  }
  if ((chan(ch) || {}).kind === 'digest') renderThreads();
  if (ch === EVERY) renderChannels(); // its chip's dot is for what lies below the rows read
  if (ch === listKey()) { talkHead(); if (S.placed && !inThread()) drawRows(); }
}

// A redraw keeps what a person is using: the message that holds the focused field (or a card on its way, act) stays the
// same node while it is unchanged (`data-at`), and a field drawn anew gets the focus back with its words and where the
// cursor was, found by its place (its message, its item) and its own name. The open day control keeps itself (S.days).
const stamp = (m) => String(m.updated_at || m.posted_at || 0);
const FIELDS = 'input:not([type=hidden]), textarea, select';
function heldMsg(box) {
  const a = document.activeElement, own = a && a !== document.body && box.contains(a) && a.closest('.msg');
  return box.querySelector('.msg:has([data-acting])') || (own && own.dataset.id ? own : null);
}
const keeps = (held, m) => Boolean(held) && held.dataset.id === m.id && (held.matches(':has([data-acting])') || held.dataset.at === stamp(m));
const fieldKey = (f) => [f.tagName, f.type, f.getAttribute('aria-label'), f.dataset.key, f.dataset.action, f.placeholder].join('|');
function keepField(box, draw) {
  const a = document.activeElement, host = a && box.contains(a) && a.matches(FIELDS) && a.closest('.msg[data-id], .h-block[data-ref], [data-item]');
  draw();
  if (!host || box.contains(a)) return;
  const sel = host.dataset.id ? `.msg[data-id="${CSS.escape(host.dataset.id)}"]` : host.dataset.item
    ? `[data-item="${CSS.escape(host.dataset.item)}"]` : `.h-block[data-ref="${CSS.escape(host.dataset.ref)}"]`;
  const twin = [...box.querySelectorAll(`${sel} :is(${FIELDS})`)].find((f) => fieldKey(f) === fieldKey(a) && !f.disabled);
  if (!twin) return;
  if (twin.tagName !== 'SELECT' && twin.type !== 'date' && !twin.value && a.value) { twin.value = a.value; twin.dispatchEvent(new Event('input')); }
  twin.focus({ preventScroll: true });
  try { twin.setSelectionRange(a.selectionStart, a.selectionEnd); } catch { /* a field with no cursor */ }
}
function renderThread() {
  const box = $('messages');
  const list = S.msgs.get(tkey(S.channel, S.thread)) || [];
  const held = heldMsg(box); // a card on its way, or one a person is using, stays as it is (act, keepField)
  S.nodes = new Map();
  keepField(box, () => patch(box, list.map((m) => { // patch: a node kept stays in the page, its focus too
    const el = keeps(held, m) ? held : renderMsg(m);
    S.nodes.set(m.id, el);
    return el;
  })));
  $('thread-title').textContent = threadTitle(list[0]) || 'Conversation';
  drawSuggest();
  talkHead();
  readSoon();
}

const nearBottom = () => {
  const box = $('messages');
  return !!box && box.scrollHeight - box.scrollTop - box.clientHeight < 120;
};
const toBottom = () => { const box = $('messages'); if (box) box.scrollTop = box.scrollHeight; };

// The channel: its rows from the list of its threads, read first when it has none yet. Back from a thread finds the list
// where it was left: the opened row where it was on screen, else as far from the foot.
Object.assign(S, { feet: new Map() }); // list -> {ch, tk, top: the row's place in the view, foot} as a thread opened from it
const rowEl = (ch, tk) => $('messages').querySelector(`.trow[data-channel="${CSS.escape(ch)}"][data-thread="${CSS.escape(tk)}"]`);
function keepPlace(ch, tk) {
  const box = $('messages'), el = rowEl(ch, tk);
  S.feet.set(listKey(), { ch, tk, top: el ? el.getBoundingClientRect().top - box.getBoundingClientRect().top : null, foot: box.scrollHeight - box.scrollTop });
}
async function openChannel(ch, token, back = false) {
  const kind = (chan(ch) || {}).kind, key = listKey();
  $('text').placeholder = S.tag && chan(S.tag) ? `Message ${channelName(chan(S.tag))}` : `Message ${kind === 'main' ? B.assistant : channelName(chan(ch))}`;
  S.nodes = new Map();
  if (!S.threads.has(key) || S.threads.get(key).loading) {
    $('messages').replaceChildren(h('p', { class: 'empty' }, 'Loading...'));
    await loadThreads(key);
  }
  if (token !== S.route) return;
  drawRows();
  const was = back ? S.feet.get(key) : undefined, box = $('messages'), el = was && was.top !== null && rowEl(was.ch, was.tk);
  S.feet.delete(key);
  if (el) box.scrollTop += el.getBoundingClientRect().top - box.getBoundingClientRect().top - was.top;
  else if (was) box.scrollTop = box.scrollHeight - was.foot;
  else if (!showHit()) toBottom();
}

async function openThread(ch, tk, token) {
  const box = $('messages');
  S.nodes = new Map();
  $('text').placeholder = 'Reply';
  const key = tkey(ch, tk);
  if (S.msgs.has(key)) { renderThread(); place(); } else {
    S.msgs.set(key, []); // collects what the stream brings while the read runs
    $('thread-title').textContent = 'Conversation';
    box.replaceChildren(h('p', { class: 'empty' }, 'Loading...'));
  }
  const cached = S.msgs.get(key).length > 0;
  try {
    const rows = await patiently(`/channels/${enc(ch)}/threads/${enc(tk)}`, {
      stale: () => token !== S.route,
      waiting: () => { if (!cached) box.replaceChildren(h('p', { class: 'empty reconnecting' }, 'Reconnecting...')); },
    });
    rows.forEach(remember);
    // The read wins, except where the stream brought a newer copy or a
    // message the read did not see yet.
    const held = new Map(S.msgs.get(key).map((m) => [m.id, m]));
    const merged = rows.map((r) => {
      const mine = held.get(r.id);
      held.delete(r.id);
      return mine && (mine.updated_at || 0) > (r.updated_at || 0) ? mine : r;
    }).concat([...held.values()]).sort((a, b) => (a.seq || 0) - (b.seq || 0));
    S.msgs.set(key, merged);
    if (token !== S.route) return;
    renderThread();
    place();
  } catch (e) {
    if (token === S.route) box.replaceChildren(...failed(`Could not load the conversation: ${e.message}`, () => openThread(ch, tk, token)));
  }
}

/* -- Routing -------------------------------------------------------- */

function parseHash(hash = location.hash) {
  const dec = (s) => { try { return decodeURIComponent(s || ''); } catch { return ''; } };
  const [ch, tk, id] = hash.replace(/^#\/?/, '').split('/');
  return { ch: dec(ch), tk: dec(tk), id: dec(id) };
}

// Chat owns the address. Home links open Today and any requested briefing, then restore the chat address.
async function route() {
  if (!S.ready) return;
  let { ch, tk, id } = parseHash();
  const returning = S.returnToday || S.item && S.itemFrom?.today && S.itemFrom.hash === location.hash;
  S.returnToday = false;
  // An item's thread (#/item/<ref>) opens over the conversation pane; on a fresh page the conversation is placed under it.
  if (ch === ITEM) {
    if (!homeOn() || !tk) { location.replace(hashFor(HOME)); return; }
    closeToday();
    showItem(tk);
    const m = mainChannel();
    if (S.placed || !m) return;
    [ch, tk, id] = [m.id, '', ''];
  } else if (S.item) { hideItem(); S.itemFrom = null; }
  const c = chan(ch);
  // A notification of the status light opens its sheet over the conversation beside Home.
  if (ch === STATUS) { location.replace(S.channel ? hashFor(S.channel, S.thread) : hashFor('')); closeToday(); openStatus(); return; }
  if (id && c && c.kind === 'dm') { openRequest(ch, tk, id); return; }
  if (!c || (c.kind === 'dm' && !tk)) {
    // Home (Everything) or an unknown place: the EA channel beside Home, its open thread kept; the DM is no place (its
    // cards are on Home).
    if (ch === HOME) {
      S.homeFocus = tk;
      if (!docked()) S.returnToday = true;
    }
    if (ch === TODAY) { // a push about some items: Today with those rows marked and in view
      S.named = new Set(tk.split(',').filter(Boolean));
      S.namedShown = false;
      if (!docked()) S.returnToday = true;
      if (S.home) loadHome();
    }
    const to = (ch === HOME || ch === TODAY || !ch ? mainChannel() : chan(S.channel)) || mainChannel() || S.channels.find((x) => !x.archived);
    if (!to) { $('messages').replaceChildren(h('p', { class: 'empty' }, 'Nothing here yet.')); return; }
    location.replace(hashFor(to.id, to.id === S.channel && inThread() ? S.thread : ''));
    if (S.placed) renderThreads();
    return;
  }
  if (id) S.hit = { ch, tk, id, words: [] };
  const token = ++S.route, first = !S.placed, back = S.placed && inThread() && (!tk || tk === NEW_THREAD);
  if (S.placed && !inThread() && tk && tk !== NEW_THREAD) keepPlace(ch, tk);
  S.placed = true;
  document.documentElement.dataset.placed = ''; // <html data-placed>: the first conversation is on its way
  const left = S.channel !== ch;
  S.channel = ch;
  S.thread = tk === NEW_THREAD ? '' : tk; // `#/<place>/+`, an older app's new topic, is the channel
  // The picked colour: a place names its own (a project's, else Everything); a thread keeps the one that holds it
  // (Everything holds every thread) and moves it only from a project the thread is not in. Back and forward, and a
  // reload, take the one the history entry kept.
  const kept = history.state && typeof history.state.pick === 'string' ? history.state.pick : null;
  if (kept !== null && (kept ? kept === ch && projectRoom(c) : inThread() || !projectRoom(c))) S.pick = kept;
  else if (!inThread()) S.pick = projectRoom(c) ? ch : '';
  else if (S.pick && S.pick !== ch) S.pick = projectRoom(c) ? ch : '';
  if (kept !== S.pick) try { history.replaceState({ ...(history.state || {}), pick: S.pick }, ''); } catch { /* the pick lasts this page */ }
  if (left && $('thread').classList.contains('searching')) talkFind(false);
  composerView();
  swapDraft();
  stateShown();
  talkHead();
  if (first || S.lens !== (lensRoom() || {}).id) {
    S.lens = (lensRoom() || {}).id; S.recentOnly = false; S.todayScroll = 0;
    renderThreads(); $('thread-list').scrollTop = 0;
  }
  if (returning || S.returnToday) { S.returnToday = false; openToday(); }
  else if (ch !== ITEM) closeToday();
  if (first && homeOn() && !$('today-tray').open) { if (docked()) enterHome(); else loadHome(); }
  if (!inThread()) { await openChannel(ch, token, back); return; }
  if (!S.threads.has(ch)) loadThreads(ch);
  await openThread(ch, S.thread, token);
}

/* -- Live events ---------------------------------------------------- */

// The live dot: `on` while the stream is open, `wait` while it opens or opens
// again, and `off` only once it has been down for setLive.grace (S.downAt, when
// it went down). A routine re-open (the bot restarts for a deploy, the relay
// ends a stream) reads "Reconnecting", never "Not connected".
function setLive(state) {
  const el = $('live');
  if (state === 'down') {
    if (!S.downAt) {
      S.downAt = Date.now();
      setLive.off = setTimeout(() => setLive('off'), setLive.grace);
    }
    state = el.classList.contains('off') ? 'off' : 'wait';
  } else if (state === 'on') {
    clearTimeout(setLive.off);
    S.downAt = 0;
  }
  el.className = 'live ' + state;
  el.title = { on: 'Live', off: 'Not connected', wait: S.downAt ? 'Reconnecting' : 'Connecting' }[state];
  if ($('settings').open) connLine();
  drawLight();
}
setLive.grace = 10000;

// The event stream on the transport in use; `ready` settles once it opens.
// A stream that ends for good reconnects from here, with ?since= (or the
// relay's `open` frame) naming the last event seen. A connection can also die
// with no error (a laptop that slept, a changed network): the bot's `ping`
// every 20 s says the stream lives, and one that says nothing for
// connect.quiet, or for connect.answer after a pressed card (expect), is
// opened again. An older bot sends no ping: its open stream is not watched.
function connect() {
  if (S.es) S.es.close();
  if (!S.downAt) setLive('wait');
  let opened, heard = Date.now(), watched = true;
  const handle = { ready: new Promise((resolve) => { opened = resolve; }) };
  const lost = () => { if (S.es === handle && watched) { handle.close(); setLive('down'); reconnect(handle); } };
  handle.check = () => { if (Date.now() - heard > connect.quiet) lost(); };
  handle.expect = (at = Date.now()) => { setTimeout(() => { if (heard < at) lost(); }, connect.answer); };
  const watch = setInterval(handle.check, connect.look);
  const es = T.events(S.lastSeq, {
    open: () => { heard = Date.now(); watched = false; S.retry = 0; setLive('on'); opened(); loadLight(); if (S.ready) { resync(); recount(); homeSoon(); tapSoon(); } },
    event: (type, id, raw) => { heard = Date.now(); if (type === 'ping') watched = true; else onEvent(type, id, raw); },
    down: (closed) => {
      heard = Date.now(); watched = true;
      setLive('down');
      if (closed) clearInterval(watch);
      if (closed) setTimeout(() => reconnect(handle), Math.min(30000, 1000 * 2 ** S.retry++));
    },
  });
  handle.close = () => { clearInterval(watch); es.close(); };
  S.es = handle;
  return handle;
}
Object.assign(connect, { quiet: 45000, look: 5000, answer: 5000 });
const checkStream = () => { if (!document.hidden && S.es && S.es.check) S.es.check(); };

// The stream is back after a drop (a deploy restarts the bot): the open
// place is read again, so what the stream missed in between shows now.
function resync() {
  if (!S.channel) return;
  loadThreads(listKey());
  recentSoon();
  if (inThread()) openThread(S.channel, S.thread, S.route).catch(() => {});
}

// Opens the stream again in place of `handle`. One chain of tries runs: a return to the page tries at once and takes
// over from the try to come and from one that still waits (its connection may be dead); only the newest sets the next.
async function reconnect(handle) {
  const at = Date.now();
  if (S.es !== handle || at - (handle.trying || 0) < 300) return; // one return can come as two events
  const later = (ms) => { if (S.es === handle && handle.trying === at) reconnect.timer = setTimeout(() => reconnect(handle), ms); };
  clearTimeout(reconnect.timer);
  handle.trying = at;
  try {
    await pickTransport();
    const me = await Promise.race([call('GET', '/me'), // on a dead connection it may never answer
      new Promise((_, no) => { setTimeout(() => no(new Error('no answer')), 15000); })]);
    claudeShown(me);
    if (relayCopy() && !(await checkBundle())) {
      // the copy is being replaced or refused: look again, never stop here
      later(30000);
      return;
    }
    // The other path than before: what the bot allows on it (this `me`) is in place before the stream draws.
    const moved = await followPath(me);
    if (S.es !== handle) return; // another path opened its stream meanwhile
    connect();
    // A restart for a deploy drops the stream: the bot may sign another release now.
    if (!moved && !relayCopy()) lookAgain(me).catch(() => {});
  } catch {
    if ($('pair').hidden && handle.trying === at) later(Math.min(30000, 1000 * 2 ** S.retry++));
  } finally {
    if (handle.trying === at) handle.trying = 0;
  }
}

// A stream through the relay holds one of the few the relay keeps for an
// install: a page hidden for closeWhenHidden.ms closes it, and back in view
// opens one again at once (reconnect), from the last event it saw.
function closeWhenHidden() {
  clearTimeout(closeWhenHidden.timer);
  if (!document.hidden && S.es && S.es.asleep) {
    setLive('down');
    reconnect(S.es);
  } else if (document.hidden) {
    closeWhenHidden.timer = setTimeout(() => {
      if (!document.hidden || !T.relay || !S.es || S.halted) return;
      S.es.close();
      S.es = { asleep: true, close() {} };
    }, closeWhenHidden.ms);
  }
}
closeWhenHidden.ms = 5 * 60000;

function onEvent(type, id, raw) {
  const seq = Number(id) || 0;
  if (seq && seq <= S.lastSeq) return;
  if (seq) S.lastSeq = seq;
  let data;
  try { data = JSON.parse(raw); } catch { return; }
  if (!data || typeof data !== 'object') return;
  if (S.ready) unpressed(() => S.halted || apply(type, data, seq)); else S.queue.push([type, data, seq]);
}

function apply(type, data, seq = 0) {
  // A card's arrival or answer anywhere changes what waits for a tap, on Home too.
  if (TAP_CUES.has(type) && ((chan(data.channel) || {}).kind === 'dm' || type !== 'update')) { tapSoon(); homeSoon(); }
  if (type === 'home') { homeSoon(); return; }
  if (type === 'home-item') { if (data.ref && data.ref === S.homeOpen) loadItem(data.ref); return; }
  if (type === 'acted') { recentSoon(); return; } // the owner pressed a card or set an answer, on some device
  if (type === 'thread_state') {
    if (data.channel && data.thread_key) onState(data);
    return;
  }
  if (type === 'release') {
    if (data.bundle && S.me && data.bundle !== S.me.bundle) lookAgain().catch(() => {});
    return;
  }
  if (type === 'light') { S.light = { ...data, details: S.light ? S.light.details : !T.relay }; drawLight(); homeSoon(); signinsAgain(); return; }
  // A thread read on some device: the channel's counts as the bot keeps them.
  if (type === 'read') { takeCounts(data.channel, data); passed(data.channel, seq); redraw(); return; }
  if (type === 'channel') {
    const i = S.channels.findIndex((c) => c.id === data.id);
    if (i >= 0) S.channels[i] = { ...S.channels[i], ...data }; else S.channels.push(data);
    // A new room's event names no project: the list read once the bot has bound it gives its project's name.
    if (i < 0 && data.kind === 'room') { S.newRooms.add(data.id); [3000, 15000].forEach((ms) => setTimeout(recount, ms)); }
    takeCounts(data.id, data);
    passed(data.id, seq);
    recentSoon(); // a place archived or back
    renderChannels();
    if ($('status').open) drawStatus(); // the health room's offer follows its room
    if ($('explorer') && $('explorer').open) exDraw();
    // A channel event can follow rows stored with no event of their own (the
    // history the bot copies in when it starts): the open channel reads its
    // threads again. Another channel reads them when it is opened.
    if (data.id === S.channel) loadThreads(data.id);
    if (S.threads.has(EVERY) && ['main', 'room', 'sched'].includes((chan(data.id) || {}).kind)) everySoon(); // a room archived, back or renamed
    return;
  }
  if (data.channel && data.id) { reqNews(data); ingest(data, CREATED.has(type), seq); passed(data.channel, seq); }
}

// Takes one message (from the stream or a post's answer) into every view
// that holds it. It is idempotent on (channel, id): a message seen before
// is replaced when it is as new as the copy held, never counted twice. Only
// a message just posted counts as unread or as a reply; an edit of one never
// loaded here does not.
function ingest(m, created = true, seq = 0) {
  const tk = threadOf(m);
  const key = tkey(m.channel, tk);
  const fresh = !m.updated_at || !m.posted_at || m.updated_at - m.posted_at < 2;
  const isNew = created && fresh && !S.known.has(tkey(m.channel, m.id));
  remember(m);
  const msgs = S.msgs.get(key);
  let merged = m;
  if (msgs) {
    const i = msgs.findIndex((x) => x.id === m.id);
    if (i < 0) msgs.push(m);
    else if ((m.updated_at || 0) >= (msgs[i].updated_at || 0)) merged = msgs[i] = { ...msgs[i], ...m };
    else merged = msgs[i];
  }
  // Its thread's row, in its channel's list and in Everything's (a conversation's thread, or Scheduling's that waits).
  const rows = new Map(), c = chan(m.channel);
  for (const list of [m.channel, EVERY, RECENT]) {
    const th = S.threads.get(list);
    if (!th) continue;
    let row = th.list.find((x) => sameRow(x, m.channel, tk));
    if (!row && list === RECENT) continue; // the bot says what joins it
    if (!row && list === EVERY && !(everyPlace(c) && (c.kind !== 'sched' || liveCard(merged)))) continue;
    if (!row && list === EVERY && rows.has(m.channel)) { th.list.push(row = { ...rows.get(m.channel) }); rows.set(EVERY, row); continue; }
    if (!row) {
      th.list.push(row = { ...m, reply_count: 0, last_at: m.posted_at, partial: m.id !== tk });
      if (m.id !== tk && (list === m.channel || !S.threads.has(m.channel))) fixParent(m.channel, tk);
    } else {
      if (row.id === m.id) Object.assign(row, m, { reply_count: m.reply_count ?? row.reply_count });
      else if (isNew) row.reply_count = (row.reply_count || 0) + 1;
      row.last_at = Math.max(row.last_at || 0, m.posted_at || 0);
    }
    if (row.id !== m.id) { // the reply line and the cards that wait on the row
      if (!row.last || (m.posted_at || 0) >= (row.last.at || 0) || row.last.id === m.id) row.last = lastOf(m);
      row.cards = (row.cards || []).filter((x) => x.id !== m.id);
      if (liveCard(merged)) row.cards.push(merged);
    }
    rows.set(list, row);
  }
  const viewing = m.channel === S.channel && tk === S.thread;
  // A message counts once, when the bot's counts do not take it in yet (a post's answer, an event after them), as the
  // bot counts it: the owner's own (here, or mirrored) reads its thread; the bot's adds one, which the screen reads.
  const counts = created && fresh && !S.tallied.has(tkey(m.channel, m.id)) && !(seq && seq <= (S.counted.get(m.channel) || 0));
  if (created && fresh) S.tallied.add(tkey(m.channel, m.id));
  if (m.author === 'owner' && (isNew || m.deleted)) recentSoon();
  if (counts && m.author === 'owner') S.unread.delete(key);
  else if (counts) S.unread.set(key, (S.unread.get(key) || 0) + 1);
  if (isNew && viewing && m.author !== 'owner') readSoon();
  if (isNew && viewing && S.push && !S.push.sub) seenLater(`${m.channel}/${tk}`); // push off here: no worker says it
  if (viewing) {
    const stick = nearBottom();
    // A file the bot attached draws again the replies above it that name its path.
    for (const x of isNew && m.file && msgs ? msgs : []) {
      const old = x.author !== 'owner' && String(x.text || '').includes(`/${m.file.name}`) && S.nodes.get(x.id);
      if (old) { S.nodes.set(x.id, renderMsg(x)); old.replaceWith(S.nodes.get(x.id)); }
    }
    const old = S.nodes.get(m.id); // a card on its way stays for a copy with no change: the words of its press go in it (act)
    const el = old && old.matches(':has([data-acting])') && old.dataset.at === stamp(merged) ? old : renderMsg(merged);
    if (old && old !== el) keepField($('messages'), () => old.replaceWith(el));
    else if (!old) {
      if (!S.nodes.size) $('messages').replaceChildren();
      $('messages').append(el);
    }
    S.nodes.set(m.id, el);
    if (stick || (isNew && m.author === 'owner')) toBottom();
    if (msgs && msgs[0] === merged) $('thread-title').textContent = threadTitle(merged);
  }
  if (rows.has(listKey()) && !inThread() && S.placed) rowFor(rows.get(listKey()), m.author === 'owner' && isNew); // its count in too
  renderChannels();
  if ((chan(m.channel) || {}).kind === 'digest') renderThreads();
  if (viewing) drawSuggest();
  if (S.itemConv && key === tkey(...S.itemConv)) itemSoon(); // the item's thread in chat: its turn as it comes
}

// The channel on show draws one row again (a new thread joins at the foot), the reading place kept. A row older than
// the list's pages waits for its page, under Show earlier's dot (drawRows). What the owner writes in the box ends Recent's narrowing, so it shows.
function rowFor(p, mine) {
  const box = $('messages'), tk = threadOf(p), ch = p.channel || S.channel, th = S.threads.get(listKey()) || {};
  const old = rowEl(ch, tk);
  if (narrowed()) { if (mine) S.recentOnly = false; drawRows(); if (mine) toBottom(); return; }
  if ($('talk-q').value.trim() || (!old && box.querySelector('.empty'))) { drawRows(); return; }
  if (th.more && (p.seq || 0) < (th.floor || 0)) { drawRows(); return; }
  const stick = nearBottom(), el = threadRow(p);
  if (old) old.replaceWith(el); else box.append(el);
  if (stick || mine) toBottom();
  talkHead();
  drawRecent();
}

// A message in a thread the list does not hold: read the thread so its
// parent, not the newest reply, names it, and its newest reply is its
// reply line. A read marks nothing read.
const lastOf = (m) => ({ id: m.id, author: m.author, kind: m.kind, at: m.posted_at, text: m.deleted ? '' : m.text || (m.card || {}).title || (m.file || {}).name || '' });
// A read's row against the one the page holds: the read wins, but a reply the stream brought after the read was made
// keeps its count, its line and its time, so an answer that lands late never moves a row back.
const newerReplies = (r, held) => (held && (held.last_at || 0) > (r.last_at || 0)
  ? { ...r, reply_count: Math.max(held.reply_count || 0, r.reply_count || 0), last: held.last, last_at: held.last_at } : r);
async function fixParent(ch, tk) {
  try {
    const rows = await call('GET', `/channels/${enc(ch)}/threads/${enc(tk)}`);
    if (!rows.length) return;
    rows.forEach(remember);
    for (const key of [ch, EVERY, RECENT]) {
      const p = ((S.threads.get(key) || {}).list || []).find((x) => sameRow(x, ch, tk));
      if (!p) continue;
      Object.assign(p, { partial: false }, newerReplies({ ...rows[0], reply_count: rows.length - 1, last_at: rows.at(-1).posted_at, last: rows.length > 1 ? lastOf(rows.at(-1)) : undefined }, p));
      if (key === listKey()) { renderThreads(); if (!inThread()) rowFor(p, false); }
    }
    renderChannels(); // a thread below the rows read puts its dot on Everything
  } catch { /* the list keeps the message it has */ }
}

/* -- Composer, drafts and attachments ------------------------------- */

function note(text) { $('composer-note').textContent = text || ''; }

function grow() {
  const ta = $('text');
  if (!ta.value) { ta.style.height = ''; return; } // empty: one row, however long the box's hint
  ta.style.height = 'auto';
  ta.style.height = Math.min(ta.scrollHeight, 200) + 'px';
}

// Where a post goes: the hash, which a click changes at once (or the place a Back is leaving for, S.leaving), while
// the route that follows it runs a moment later.
function target() {
  const { ch, tk } = parseHash(S.leaving || location.hash);
  return chan(ch) ? { ch, tk: tk && tk !== NEW_THREAD ? tk : null } : { ch: S.channel, tk: null };
}

// A draft per place (a conversation, or a new one in a channel): the words
// and the files the owner left there stay with it, come back on the return,
// and go with a send. Web Storage keeps the words and the files' names, a
// key per place, the newest DRAFTS_KEPT; a file's bytes stay in this page.
const DRAFT_KEY = 'tacitus-draft:';
const DRAFTS_KEPT = 50;
const MAX_FILES = 10, MAX_BYTES = 50 * 1024 * 1024; // one message's files, as the bot takes them
Object.assign(S, { drafts: new Map(), draftAt: null, pending: [] }); // place -> {text, files, at, lost}
const placeOf = (ch, tk) => (ch ? tkey(ch, tk || NEW_THREAD) : '');
const draftIn = (d) => Boolean(d && (d.text.trim() || d.files.length));
const draftKeys = () => Object.keys(localStorage).filter((k) => k.startsWith(DRAFT_KEY));
const readDraft = (k) => { try { return JSON.parse(localStorage.getItem(k)) || {}; } catch { return {}; } };
try {
  for (const k of draftKeys()) {
    const d = readDraft(k);
    if (typeof d.text === 'string') S.drafts.set(k.slice(DRAFT_KEY.length), { text: d.text, files: [], lost: Array.isArray(d.files) ? d.files : null, at: d.at || 0 });
  }
} catch { /* no storage: drafts last this visit */ }

function keepDraft(place) {
  const d = S.drafts.get(place);
  try {
    if (!draftIn(d)) { localStorage.removeItem(DRAFT_KEY + place); return; }
    localStorage.setItem(DRAFT_KEY + place, JSON.stringify({ text: d.text, files: d.files.map((f) => f.name), at: d.at }));
    const keys = draftKeys();
    if (keys.length > DRAFTS_KEPT) {
      keys.map((k) => [k, readDraft(k).at || 0]).sort((a, b) => b[1] - a[1]).slice(DRAFTS_KEPT).forEach(([k]) => localStorage.removeItem(k));
    }
  } catch { /* kept in this page */ }
}

// The composer into its place's draft. Words under edit are no draft: the
// draft is what the edit put aside.
function saveDraft() {
  const place = S.draftAt;
  if (!place || S.editing) return;
  const had = draftIn(S.drafts.get(place));
  const d = { text: $('text').value, files: [...S.pending], at: Date.now() };
  if (draftIn(d)) S.drafts.set(place, d); else S.drafts.delete(place);
  keepDraft(place);
  if (had !== draftIn(d)) renderThreads(); // its card's Draft mark
}

// The composer follows the place in view: what it held stays where it was
// written, and the new place's draft comes back, with a word on the files a
// reload took from it.
function swapDraft() {
  const { ch, tk } = target();
  const place = placeOf(ch, tk);
  if (place === S.draftAt) return;
  if (S.editing) endEdit();
  saveDraft();
  S.draftAt = place;
  const d = S.drafts.get(place) || { text: '', files: [] };
  $('text').value = d.text;
  S.pending = [...d.files];
  grow();
  renderPending();
  note(d.lost && d.lost.length ? `Attach again: ${d.lost.join(', ')}. A file does not stay when the app closes.` : '');
  d.lost = null;
}

// A move to another place changes the hash and the composer in one step.
// The route runs a task after the hash changes; words typed in between
// would go to the old place's draft while Send posts to the new place.
// The entry it makes keeps the address it left (`from`, in history.state beside the pick); `swap` takes the current
// entry's place and keeps what that one left. The on-screen Back of a conversation or an item reads it (goBack): with
// its place in the entry behind it leaves history as the phone's own Back does, once however often it is tapped, and
// the composer is that place's at once (S.leaving, until the hash changes); else it moves on there, as a link does.
function goTo(hash, swap = false) {
  const was = location.hash, from = swap ? (history.state || {}).from : was;
  if (swap) location.replace(hash); else location.hash = hash;
  if (from && location.hash !== was) try { history.replaceState({ from }, ''); } catch { /* Back moves on, as from a link */ }
  swapDraft();
}
const goBack = (to) => { if ((history.state || {}).from !== to) goTo(to); else if (!S.leaving) { S.leaving = to; history.back(); swapDraft(); } };

// The files waiting for Send, a chip each: its name, its size, and a cross
// that takes it off. An edit hides them: they wait for the draft's send.
function renderPending() {
  const box = $('pending');
  box.hidden = !S.pending.length || Boolean(S.editing);
  box.replaceChildren(...S.pending.map((f, i) => h('span', { class: 'pend' }, emojiNode('paperclip'),
    h('span', { class: 'file-name' }, f.name || 'file'), h('span', { class: 'size' }, size(f.size)),
    h('button', { type: 'button', class: 'icon', 'aria-label': `Remove ${f.name || 'file'}`, onclick: () => {
      S.pending.splice(i, 1);
      renderPending();
      saveDraft();
      const left = box.querySelectorAll('button');
      (left[Math.min(i, left.length - 1)] || $('attach')).focus();
    } }, '×'))));
  $('composer').classList.toggle('has-files', !box.hidden);
}

// A file chosen, dropped or pasted waits in the composer until Send.
function attach(list) {
  const files = [...(list || [])];
  if (!files.length || !S.draftAt) return;
  if (S.editing) { note('Finish the edit first, then attach.'); return; }
  const room = Math.max(0, MAX_FILES - S.pending.length);
  S.pending.push(...files.slice(0, room));
  note(files.length > room ? `One message takes at most ${MAX_FILES} files.` : '');
  renderPending();
  saveDraft();
}

// A send takes out of its place's draft the words it carried, while they
// are as sent, and its files; what was typed meanwhile stays.
function sent(place, text, files) {
  if (place !== S.draftAt) {
    const d = S.drafts.get(place);
    if (!d) return;
    Object.assign(d, { text: d.text === text ? '' : d.text, files: d.files.filter((f) => !files.includes(f)) });
    if (!draftIn(d)) S.drafts.delete(place);
    keepDraft(place);
    renderThreads();
    return;
  }
  if ($('text').value === text) $('text').value = '';
  if (S.editing && S.editing.kept === text) S.editing.kept = '';
  S.pending = S.pending.filter((f) => !files.includes(f));
  grow();
  renderPending();
  saveDraft();
}

// A file dragged over the open conversation rings it, and dropped there
// waits in the composer; dropped on Home it is given to Tacitus (give). A
// drop anywhere else does nothing, so a near miss never opens the file in
// the app's place.
function dropFiles() {
  const dragged = (e) => [...((e.dataTransfer && e.dataTransfer.types) || [])].includes('Files');
  const on = (e, id) => Boolean(e.target.closest && e.target.closest(`#${id}`));
  const here = (e) => on(e, 'thread') && !document.body.classList.contains('no-composer'), home = (e) => on(e, 'threads') && homeOn();
  const ring = (e) => { $('thread').classList.toggle('dropping', Boolean(e && here(e))); $('threads').classList.toggle('dropping', Boolean(e && home(e))); };
  window.addEventListener('dragover', (e) => {
    if (!dragged(e)) return;
    e.preventDefault();
    e.dataTransfer.dropEffect = here(e) || home(e) ? 'copy' : 'none';
    ring(e);
    clearTimeout(S.dropTimer); // no dragleave to trust: the ring goes once the drag stops passing over
    S.dropTimer = setTimeout(() => ring(null), 200);
  });
  window.addEventListener('drop', (e) => {
    if (!dragged(e)) return;
    e.preventDefault();
    ring(null);
    if (here(e)) attach(e.dataTransfer.files); else if (home(e)) give(e.dataTransfer.files);
  });
}

// A file given to Tacitus (dropped on Home, or Give a file where there is no drag) is filed with its project by what
// it holds: POST /api/intake starts a topic in the EA channel, on show after, where its receipt comes as a card. With a
// project's colour picked the project is said: an upload to that project's conversation. A bot with no intake route
// (404) takes it as an upload in a new topic of the EA channel.
async function give(list) {
  const files = [...(list || [])], room = lensRoom(), main = mainChannel(), most = T.relay ? RELAY_MAX_BODY : MAX_BYTES;
  if (!files.length || !main) return;
  if (files.length > MAX_FILES || files.reduce((sum, f) => sum + f.size, 0) > most) { toast(`You can give at most ${MAX_FILES} files and ${size(most)} at once.`); return; }
  const to = room ? await topicIn(room.id) : { ch: main.id, tk: null }, n = sendNonce();
  const form = () => { const fd = new FormData(); files.forEach((f) => fd.append('file', f, f.name)); if (to.tk) fd.append('thread_key', to.tk); fd.append('nonce', n); return fd; };
  const upload = () => call('POST', `/channels/${enc(to.ch)}/files`, form());
  toast(`Giving ${files.length === 1 ? files[0].name : `${files.length} files`} to ${B.assistant}...`);
  try {
    const m = await sending(() => (room ? upload() : call('POST', '/intake', form()).catch((e) => { if (e.status === 404) return upload(); throw e; })));
    if (m && m.id) ingest(m);
    if (m && m.thread_key) goTo(hashFor(m.channel || to.ch, m.thread_key)); // the thread it starts, where its receipt comes
  } catch (e) { toast(`Not given: ${e.message}`); }
}

// A send that the host did not take (the connection refused while the bot
// restarts for a deploy, or a 502/503/504) goes again, with the same nonce
// so the host posts it once, for up to ~45 s. `step` says how long the
// composer has been trying.
const SEND_RETRY_S = [1, 2, 4, 8, 10, 10, 10];
function retriable(e) {
  return e instanceof TypeError || [502, 503, 504].includes(e && e.status);
}
async function sending(fn, step) {
  for (let i = 0; ; i++) {
    try {
      return await fn();
    } catch (e) {
      if (!retriable(e) || i >= SEND_RETRY_S.length) throw e;
      if (step) step(i);
      await new Promise((resolve) => { setTimeout(resolve, SEND_RETRY_S[i] * 1000); });
    }
  }
}
function sendNonce() {
  return (crypto.randomUUID ? crypto.randomUUID() : `${Date.now()}-${Math.random()}`);
}

// `to` sends elsewhere than the conversation on show ({ch, tk, from}: a tagged message, a move to a project), its words
// out of the composer's draft (`from`) as they go, the conversation it went to on show after.
async function submit(build, text, files, to = null) {
  if (S.sending) return;
  if (!S.channel) { note('Not sent: the app is still connecting. Try again in a moment.'); return; }
  const { ch, tk } = to || target();
  const place = to ? to.from || placeOf(ch, tk) : placeOf(ch, tk);
  S.sending = true;
  $('composer').classList.add('busy');
  try {
    const m = await sending(() => build(ch, tk), () => note(`${B.assistant} is not answering (a restart?). Trying again.`));
    sent(place, text, files);
    note('');
    if (m && m.id) ingest(m);
    if (m && m.suggest) { S.offers.set(tkey(ch, m.thread_key), m.suggest); drawSuggest(); }
    // A message for a project (the tag, the move offer) shows that project's channel, its new thread at the foot; a
    // message in a channel stays there, its row at the foot, where the reply line shows the answer coming.
    if (to && m && m.thread_key) goTo(hashFor(ch));
  } catch (e) {
    note(`Not sent: ${e.message}`);
  } finally {
    S.sending = false;
    $('composer').classList.remove('busy');
  }
}

// Send: the words alone, or the words and every file waiting, in one
// request; the bot posts the files in order in the conversation and
// Tacitus reads them as one message. Away from home the relay takes at most
// RELAY_MAX_BODY in a request, so larger files wait for the own network.
// A message tagged with a project goes to that project's conversation (its room's newest topic), where its turn has
// the project's context, and that conversation is on show after.
async function send() {
  // A pairing link signs a browser in: it opens there and is never sent (the bot refuses it as well, and ends its code).
  if (/(?:#|%23)tp=[\w-]{16,}/i.test($('text').value)) { note('Not sent: this holds a pairing link. Open the link in the browser to pair. Never send it in the chat.'); return; }
  if (S.editing) return saveEdit();
  const text = $('text').value, files = [...S.pending];
  if (!text.trim() && !files.length) return;
  const n = sendNonce(), to = S.tag ? await topicIn(S.tag, S.draftAt) : null;
  if (to) setTag('');
  if (!files.length) {
    submit((ch, tk) => call('POST', `/channels/${enc(ch)}/messages`, tk ? { text, thread_key: tk, nonce: n } : { text, nonce: n }), text, files, to);
    return;
  }
  const total = files.reduce((sum, f) => sum + f.size, 0);
  const bytes = total + TE.encode(text).length + 1024 * (files.length + 1); // the form's own lines too
  if (T.relay && bytes > RELAY_MAX_BODY) {
    note('Away from home you can send at most 10 MB of files at once. Send larger ones when you are on your own network.');
    return;
  }
  if (bytes > MAX_BYTES) { note('You can send at most 50 MB of files at once.'); return; }
  note(`Uploading ${files.length === 1 ? files[0].name : `${files.length} files`} (${size(total)})...`);
  submit((ch, tk) => {
    const fd = new FormData();
    files.forEach((f) => fd.append('file', f, f.name));
    if (text.trim()) fd.append('text', text);
    if (tk) fd.append('thread_key', tk);
    fd.append('nonce', n);
    return call('POST', `/channels/${enc(ch)}/files`, fd);
  }, text, files, to);
}

// A project's channel: a message sent there starts a thread of its own (`from`: the draft the words leave).
const topicIn = async (ch, from) => ({ ch, tk: null, from });

/* -- The project tag, and the bot's offer to move a topic --------------- */

// The tag beside the box (in the EA channel's conversation): the projects' colours to pick from (a search box once
// there are many), No project (the default) and New project, which asks the bot for a room as New project always did.
const roomsOn = () => Boolean(S.me && S.me.rooms !== false && mainChannel());
function setTag(id) {
  S.tag = id;
  const c = chan(id), b = $('tag');
  if (POP.open && POP.open.from === b) popClose(false);
  $('tag-box').hidden = true;
  b.setAttribute('aria-expanded', 'false');
  b.classList.toggle('on', Boolean(c));
  b.style.setProperty('--room-color', (c && c.color) || '');
  b.setAttribute('aria-label', c ? `Project: ${channelName(c)}. Change it` : 'Project: none. Pick one');
  b.title = c ? channelName(c) : '';
  $('text').placeholder = c ? `Message ${channelName(c)}` : (chan(S.channel) || {}).kind === 'main' ? `Message ${B.assistant}` : $('text').placeholder;
}
function tagPick() {
  const box = $('tag-box');
  if (!box.hidden) { popClose(); return; }
  popOpen({ from: $('tag'), dim: true, inside: (t) => box.contains(t), close: () => {
    box.hidden = true; $('tag').setAttribute('aria-expanded', 'false'); } });
  const q = h('input', { type: 'search', placeholder: 'Find a project', 'aria-label': 'Find a project', autocomplete: 'off' });
  const pick = (c) => h('button', { type: 'button', class: 'sheet-item' + (c ? ' room' : '') + (c && c.id === S.tag ? ' on' : ''), 'aria-pressed': String((c ? c.id : '') === S.tag),
    css: c && c.color ? { '--room-color': c.color } : null, onclick: () => { setTag(c ? c.id : ''); $('text').focus(); } }, c ? channelName(c) : 'No project');
  const list = h('div', { class: 'tag-list' });
  const draw = () => list.replaceChildren(pick(null), ...rooms().filter((c) => fits(wordsOf(fold(q.value.trim())), channelName(c)) || !q.value.trim()).map(pick),
    ...(roomsOn() ? [h('button', { type: 'button', class: 'sheet-item', onclick: () => { setTag(S.tag); newProject(); } }, 'New project')] : []));
  q.addEventListener('input', draw);
  draw();
  box.replaceChildren(...[h('p', { class: 'h-label' }, 'Send this to a project'), rooms().length > 6 ? q : null, list].filter(Boolean));
  box.hidden = false;
  fitTag();
  $('tag').setAttribute('aria-expanded', 'true');
  (rooms().length > 6 ? q : list.querySelector('[aria-pressed="true"]') || list.firstChild).focus();
}

// The tag's list never runs past what the screen shows above the box: the conversation's header, or the keyboard's
// visual viewport; its list scrolls under the search field. Where that leaves too little (the keyboard up on a short
// screen) it covers the dimmed header whole, never half of it.
function fitTag() {
  const box = $('tag-box'), vv = window.visualViewport;
  if (box.hidden) return;
  const floor = $('composer').getBoundingClientRect().top, bar = $('thread').querySelector('.bar').getBoundingClientRect();
  const over = floor - bar.bottom < 180; // too little room under the header: the list covers all of it, edge to edge
  box.classList.toggle('over', over);
  const top = Math.max(over ? $('thread').getBoundingClientRect().top : bar.bottom, vv && vv.offsetTop > 0 ? vv.offsetTop : 0);
  box.style.setProperty('--pop-room', `${Math.round($('composer').getBoundingClientRect().top - top)}px`);
}

// The bot's offer under a new topic whose words name a project with a room (the answer's `suggest`): Move this sends
// the topic's first words to that project's conversation, where the turn has its context; Not now leaves it.
function drawSuggest() {
  const key = tkey(S.channel, S.thread), hint = S.offers.get(key), list = S.msgs.get(key) || [];
  if (!inThread()) return;
  $('messages').querySelectorAll('.suggest').forEach((el) => el.remove());
  const room = hint && chan(hint.channel), first = list.find((m) => m.author === 'owner');
  if (!room || room.archived || !first || !list.some((m) => m.author !== 'owner')) return;
  $('messages').append(h('div', { class: 'suggest', role: 'group', 'aria-label': 'A project for this', css: room.color ? { '--room-color': room.color } : null },
    h('span', {}, `This sounds like ${hint.name || channelName(room)}.`),
    h('button', { type: 'button', class: 'btn small primary', onclick: async () => { S.offers.delete(key); const n = sendNonce(), text = first.text;
      submit((ch, tk) => call('POST', `/channels/${enc(ch)}/messages`, tk ? { text, thread_key: tk, nonce: n } : { text, nonce: n }), text, [], await topicIn(room.id, null)); } },
    `Move this to ${channelName(room)}`),
    h('button', { type: 'button', class: 'btn small plain', onclick: () => { S.offers.delete(key); drawSuggest(); } }, 'Not now')));
}

/* -- Popovers, menus and dialogs: how each lets go (docs/webchat.md, Popovers) -- */

// One popover or menu open at a time (Earlier, the project tag's list, a message's options, an answer's days): a click
// or a tap outside it, Escape, or opening another closes it, and the focus goes back to the control that opened it (its
// copy, when a redraw replaced it). One drawn over the conversation dims the rest of the screen, so its edge is plain and
// a tap on the dim only closes it. `p`: {inside(node), close(), from, dim}.
const POP = { open: null };
const keyOfEl = (el) => (!el ? '' : el.id ? `#${CSS.escape(el.id)}` : el.dataset.room ? `.chip[data-room="${CSS.escape(el.dataset.room)}"]`
  : el.dataset.key ? `[data-key="${CSS.escape(el.dataset.key)}"]` : '');
const backTo = (el, key) => { const to = el && el.isConnected ? el : key && document.querySelector(key); if (to) to.focus({ preventScroll: true }); };
function popOpen(p) {
  if (POP.open) popClose(false);
  POP.open = { ...p, key: keyOfEl(p.from) };
  document.body.classList.toggle('popped', Boolean(p.dim));
  ['scrim', 'talk-scrim'].forEach((id) => { $(id).hidden = !p.dim; });
  fitScrim();
}
// The conversation's header stays live over the dim: the popover hangs from it, and its buttons still answer.
function fitScrim() {
  if ($('talk-scrim').hidden) return;
  $('talk-scrim').style.top = `${Math.round($('thread').querySelector('.bar').getBoundingClientRect().bottom - $('thread').getBoundingClientRect().top)}px`;
}
function popClose(refocus = true) {
  const p = POP.open;
  if (!p) return;
  POP.open = null;
  document.body.classList.remove('popped');
  ['scrim', 'talk-scrim'].forEach((id) => { $(id).hidden = true; });
  p.close();
  if (refocus) backTo(p.from, p.key);
}
// A press that starts and ends outside the open popover (and off the control that toggles it) closes it; the focus
// goes back to its control unless the press landed on another control, which then takes it.
function popovers() {
  let down = null;
  const outside = (t) => { const p = POP.open, from = p && (p.from && p.from.isConnected ? p.from : p.key && document.querySelector(p.key));
    return p && !p.inside(t) && !(from && from.contains(t)) && !t.closest('dialog[open]'); };
  document.addEventListener('pointerdown', (e) => { down = outside(e.target) ? e.target : null; }, true);
  document.addEventListener('click', (e) => {
    if (!down || !outside(e.target)) return;
    down = null;
    const scrim = e.target.classList.contains('scrim');
    if (scrim) { e.preventDefault(); e.stopPropagation(); }
    popClose(scrim || !e.target.closest('button, a[href], input, textarea, select, summary, label, [tabindex]'));
  }, true);
  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape' && POP.open && !document.querySelector('dialog[open]')) { e.preventDefault(); popClose(); }
  });
  // A dialog opening closes the popover under it (opening another closes the first).
  new MutationObserver(() => { if (POP.open && document.querySelector('dialog[open]')) popClose(false); })
    .observe(document.body, { subtree: true, attributes: true, attributeFilter: ['open'] });
}

// A dialog lets go as a popover does: a press on its dimmed backdrop (that started there, not a drag out of it, nor
// the end of the long press that opened it) closes it, unless words typed in it would be lost; Escape is the
// browser's. A sheet docked at a phone's foot closes with a swipe down from its top too. The focus goes back to the
// control that opened it.
function dialogs() {
  let from = null;
  document.addEventListener('pointerdown', (e) => { from = e.target.closest('button, a[href], [tabindex], summary') || from; }, true);
  document.addEventListener('focusin', (e) => { if (!e.target.closest('dialog')) from = e.target; });
  const watch = (d) => {
    if (d.dataset.letsGo) return;
    d.dataset.letsGo = '1';
    let downOn = false, swipe = null;
    d.addEventListener('input', (e) => { if (e.target.matches('textarea, input:not([type]), input[type=text]')) d.dataset.typed = '1'; });
    d.addEventListener('pointerdown', (e) => { downOn = e.target === d; });
    d.addEventListener('click', (e) => {
      const on = e.target === d && downOn, r = d.getBoundingClientRect();
      downOn = false;
      if (!on || (e.clientX >= r.left && e.clientX <= r.right && e.clientY >= r.top && e.clientY <= r.bottom)) return;
      if (!d.dataset.typed) d.close();
    });
    // The swipe: a finger that starts on a docked sheet scrolled to its top and goes 80px down, not sideways.
    const atTop = (t) => { for (let a = t; a && a !== d.parentElement; a = a.parentElement) if (a.scrollTop > 0) return false; return true; };
    const start = (x, y, t) => { const r = d.getBoundingClientRect(); swipe = d.id !== 'today-tray' && r.bottom >= innerHeight - 2 && r.top > 8 && atTop(t) ? { x, y } : null; }; // Today's tray follows the finger (trayPull)
    const end = (x, y) => { if (swipe && y - swipe.y > 80 && Math.abs(x - swipe.x) < y - swipe.y) d.close(); swipe = null; };
    d.addEventListener('pointerdown', (e) => { if (e.pointerType === 'touch') start(e.clientX, e.clientY, e.target); });
    d.addEventListener('pointerup', (e) => { if (e.pointerType === 'touch') end(e.clientX, e.clientY); });
    d.addEventListener('touchstart', (e) => start(e.touches[0].clientX, e.touches[0].clientY, e.target), { passive: true });
    d.addEventListener('touchend', (e) => end(e.changedTouches[0].clientX, e.changedTouches[0].clientY), { passive: true });
    d.addEventListener('close', () => {
      delete d.dataset.typed;
      const back = d.opener;
      if (!document.querySelector('dialog[open]')) setTimeout(() => {
        if (!document.querySelector('dialog[open]') && !editing() && !(d.id === 'today-tray' && S.item)) backTo(back, d.openerKey);
      }, 0);
    });
  };
  new MutationObserver((rows) => rows.forEach((r) => {
    const d = r.target;
    if (d.tagName !== 'DIALOG' || !d.open || r.oldValue !== null) return;
    watch(d);
    d.opener = from && !from.closest('dialog') ? from : null;
    d.openerKey = keyOfEl(d.opener);
  })).observe(document.body, { subtree: true, attributes: true, attributeOldValue: true, attributeFilter: ['open'] });
}

/* -- Owner actions: search, reactions, edit and delete -------------- */

// The owner's own reactions (the bot keeps them apart from its status
// marks) with the words a screen reader says, and how long the owner's
// message stays open to an edit or a removal (the bot's EDIT_WINDOW_S).
const MINE = [['+1', '👍', 'Thumbs up'], ['white_check_mark', '✅', 'Check mark'], ['heart', '❤️', 'Heart'],
  ['eyes', '👀', 'Eyes'], ['joy', '😂', 'Laughing']];
const EDIT_MS = 15 * 60 * 1000;
Object.assign(S, { hit: null, editing: null, strip: null });
const mineOf = (r) => MINE.find(([k]) => k === r);
const TURN_CONTROL_PREFIX = 'turn-running:';
const TURN_CANCELLED = 'turn-cancelled';
const msgById = (id) => (S.msgs.get(tkey(S.channel, S.thread)) || []).find((x) => x.id === id);
// Search words as the bot's index splits them: letters and digits.
const wordsOf = (q) => String(q || '').match(/[\p{L}\p{N}]+/gu) || [];

// Under a message, one chip per emoji, the bot's marks and the owner's
// together, with the count; the owner's are highlighted, and a tap on one of
// the owner's five takes it away or adds it.
function reactionRow(m) {
  const bot = m.reactions || [], mine = new Set(m.owner_reactions || []);
  const names = [...new Set([...bot, ...mine])];
  if (!names.length) return null;
  const turn = bot.find((r) => r.startsWith(TURN_CONTROL_PREFIX));
  const cancelled = !turn && bot.includes(TURN_CANCELLED);
  const cancel = m.author === 'owner' && turn ? h('button', {
    type: 'button', class: 'chip turn-cancel', 'aria-label': 'Cancel running request',
    onclick: (event) => cancelTurn(m, turn.slice(TURN_CONTROL_PREFIX.length), event.currentTarget),
  }, h('span', { class: 'pill' }, 'Cancel')) : null;
  const visible = names.filter((r) => !r.startsWith(TURN_CONTROL_PREFIX) && r !== TURN_CANCELLED && !(cancelled && r === 'x'));
  return h('div', { class: 'reactions' }, visible.map((r) => {
    const n = Number(bot.includes(r)) + Number(mine.has(r));
    const pill = h('span', { class: 'pill' }, emojiNode(r) || (mineOf(r) || [])[1] || `:${r}:`, h('span', { class: 'n' }, String(n)));
    return mineOf(r) ? h('button', { type: 'button', class: 'chip' + (mine.has(r) ? ' mine' : ''), title: `:${r}:`,
      'aria-pressed': String(mine.has(r)), 'aria-label': `${mineOf(r)[2]}, ${n}`, onclick: () => react(m, r) }, pill)
      : h('span', { class: 'chip', title: `:${r}:` }, pill);
  }), cancel, cancelled ? h('span', { class: 'pill' }, 'Cancelled') : null);
}

async function cancelTurn(m, runId, button) {
  button.disabled = true;
  try {
    const { stopped } = await call('POST', `/messages/${enc(m.channel)}/${enc(m.id)}/cancel-turn`, { run_id: runId });
    button.remove();
    toast(stopped ? 'Request cancelled.' : 'This request is no longer running.');
  } catch (e) {
    button.disabled = false;
    toast(`Could not cancel request: ${e.message}`);
  }
}

// The pointer and keyboard way to the strip; a touch screen long-presses.
const msgAct = (m) => (m.deleted || m.kind === 'status' ? null
  : h('button', { type: 'button', class: 'msg-act', 'aria-label': 'Message options', 'aria-haspopup': 'true' }, '⋯'));

async function react(m, name) {
  closeStrip();
  try { ingest(await call('POST', `/messages/${enc(m.channel)}/${enc(m.id)}/react`, { emoji: name }), false); } catch (e) { toast(`Not changed: ${e.message}`); }
}

// A message's words as shown, without the Copy buttons of its code blocks.
function textOf(node) {
  if (!node) return '';
  const btns = [...node.querySelectorAll('.code-copy')];
  btns.forEach((b) => { b.hidden = true; });
  const text = node.innerText || '';
  btns.forEach((b) => { b.hidden = false; });
  return text;
}

// The strip over a message: the five reactions, then Edit and Delete on the
// owner's own words in their first 15 minutes, and Copy, since a long press
// on a phone selects no text.
function openStrip(el, keyboard) {
  const m = el && msgById(el.dataset.id);
  closeStrip();
  if (!m || m.deleted) return;
  const mine = new Set(m.owner_reactions || []);
  const own = m.author === 'owner' && m.kind === 'message' && Date.now() - m.posted_at * 1000 < EDIT_MS;
  const text = m.kind === 'message' || m.kind === 'file' ? textOf(el.querySelector('.text')) : '';
  const acts = [own && h('button', { type: 'button', class: 'btn small', onclick: () => startEdit(m) }, 'Edit'),
    own && h('button', { type: 'button', class: 'btn small danger', onclick: () => removeMsg(m) }, 'Delete'),
    text && h('button', { type: 'button', class: 'btn small', onclick: () => copyText(text) }, 'Copy')].filter(Boolean);
  const strip = h('div', { id: 'msg-strip', role: 'toolbar', 'aria-label': 'Message options' },
    h('div', { class: 'strip-row' }, MINE.map(([k, glyph, word]) => h('button', { type: 'button', class: 'strip-emoji',
      'aria-label': word, 'aria-pressed': String(mine.has(k)), onclick: () => react(m, k) }, glyph))),
    acts.length ? h('div', { class: 'strip-row' }, acts) : null);
  document.body.append(strip);
  // Above the message when there is room under the header, else below it, inside what the screen shows of the conversation.
  const r = el.getBoundingClientRect(), s = strip.getBoundingClientRect();
  const floor = $('thread').querySelector('.bar').getBoundingClientRect().bottom + 8, pane = $('thread').getBoundingClientRect();
  const vv = window.visualViewport, foot = vv && vv.height > 0 ? Math.min(innerHeight, vv.offsetTop + vv.height) : innerHeight; // above a keyboard
  const top = r.top - s.height - 8 >= floor ? r.top - s.height - 8 : Math.min(r.bottom + 8, foot - s.height - 8);
  strip.style.top = `${Math.max(8, top)}px`;
  strip.style.left = `${Math.max(pane.left + 8, Math.min(m.author === 'owner' ? r.right - s.width : r.left, pane.right - s.width - 8))}px`;
  S.strip = { el: strip };
  popOpen({ from: el.querySelector('.msg-act'), inside: (t) => strip.contains(t), close: () => { strip.remove(); if (S.strip && S.strip.el === strip) S.strip = null; } });
  if (keyboard) strip.querySelector('button').focus();
}

function closeStrip() {
  if (S.strip) popClose(false);
}

async function copyText(text) {
  closeStrip();
  try { await navigator.clipboard.writeText(text); toast('Copied.'); } catch { toast('This browser did not let the app copy.'); }
}

// Edit: the words go to the composer under an "Editing" line with Cancel;
// Send saves them, and what was typed before comes back.
function startEdit(m) {
  closeStrip();
  if (!S.editing) S.editing = { kept: $('text').value };
  Object.assign(S.editing, { ch: m.channel, tk: threadOf(m), id: m.id });
  $('text').value = m.text;
  document.querySelectorAll('.msg.editing').forEach((x) => x.classList.remove('editing'));
  (S.nodes.get(m.id) || h('i')).classList.add('editing');
  $('editing').hidden = false;
  $('attach').disabled = true;
  renderPending();
  grow();
  $('text').focus();
}

function endEdit() {
  if (!S.editing) return;
  $('text').value = S.editing.kept;
  (S.nodes.get(S.editing.id) || h('i')).classList.remove('editing');
  S.editing = null;
  $('editing').hidden = true;
  $('attach').disabled = false;
  renderPending();
  note('');
  grow();
}

async function saveEdit() {
  const { ch, id } = S.editing;
  const text = $('text').value;
  if (S.sending) return;
  if (!text.trim()) { note('Type the new words, or tap Cancel.'); return; }
  if (text === (msgById(id) || {}).text) { endEdit(); return; }
  S.sending = true;
  try { ingest(await call('PATCH', `/messages/${enc(ch)}/${enc(id)}`, { text }), false); endEdit(); } catch (e) { note(`Not changed: ${e.message}`); }
  S.sending = false;
}

async function removeMsg(m) {
  closeStrip();
  if (!confirm('Delete this message? This cannot be undone.')) return;
  if (S.editing && S.editing.id === m.id) endEdit();
  try { ingest(await call('DELETE', `/messages/${enc(m.channel)}/${enc(m.id)}`), false); } catch (e) { toast(`Not deleted: ${e.message}`); }
}

// Find or ask (docs/webchat.md, Find or ask): one box for every place, to-do, person, conversation and message. The
// app ranks the places it names (fits: find.py's rule without the typing error); the bot ranks the rest (GET
// /api/find). The arrows move, Enter or a click opens, Escape closes; the last row hands the words to Tacitus.
const FIND_KINDS = [['places', 'Places'], ['items', 'To-dos'], ['people', 'People'], ['conversations', 'Conversations'], ['messages', 'Messages']];
const FIND_STATES = ['open', 'waiting', 'closed', 'done', 'archived'];
const F = { q: '', scope: 'all', at: 0, got: null, error: '', seq: 0, timer: 0, rows: [] };
const fold = (t) => String(t || '').normalize('NFKD').replace(/\p{M}/gu, '').toLowerCase();
function fits(terms, text) {
  const ws = wordsOf(fold(text));
  let sum = 0;
  for (const t of terms) {
    const best = Math.max(0, ...ws.map((w) => (w === t ? 4 : w.startsWith(t) ? 3 : t.length >= 3 && w.includes(t) ? 2 : 0)));
    if (!best) return 0;
    sum += best;
  }
  return sum;
}

const newMessage = (text) => newTopic(text || '');

// An item Home lists opens there, in place; Home may still be on its way.
// A link to an item's card (the bot's pointer, a notification, Find): the item's thread in chat.
const openOnHome = (ref) => openItem(ref);

const findPlace = (c) => ({ title: channelName(c), detail: c.archived ? 'Archived room' : c.kind === 'room' ? 'Room' : '',
  go: () => goTo(hashFor(c.id)) });
function findPlaces(q) {
  const terms = wordsOf(fold(q)), states = new Set();
  while (FIND_STATES.includes(terms[0])) states.add(terms.shift());
  while (FIND_STATES.includes(terms.at(-1))) states.add(terms.pop());
  if (states.size && !states.has('archived')) return [];
  return S.channels.filter((c) => !backstage(c) && c.kind !== 'dm' && (!states.size || c.archived)) // the DM is no place: its cards are on Home
    .map((c) => [terms.length ? fits(terms, `${channelName(c)} ${c.kind === 'room' ? roomSlug(c) : ''}`) : 1, c]).filter(([n]) => n)
    .sort((a, b) => Number(a[1].archived) - Number(b[1].archived) || b[0] - a[0]).map(([, c]) => findPlace(c));
}

// The rows on screen, in the order of FIND_KINDS, and how many each kind has. With nothing typed: the places and
// the conversations at hand, Recent's first in Recent's order.
function findRows() {
  const q = F.q, g = F.got || {}, rows = [], counts = {}, cap = F.scope === 'all' ? 5 : 30;
  const add = (kind, list, n) => {
    counts[kind] = n ?? list.length;
    if (F.scope === 'all' || F.scope === kind) rows.push(...list.slice(0, cap).map((r) => ({ ...r, kind })));
  };
  if (!q) {
    const shown = (c) => c && !c.archived && !backstage(c);
    add('places', S.channels.filter((c) => shown(c) && c.kind !== 'dm').sort((a, b) => (KIND_ORDER[a.kind] ?? 9) - (KIND_ORDER[b.kind] ?? 9)
      || channelName(a).localeCompare(channelName(b))).map(findPlace));
    add('conversations', [...new Map([...recents(), ...[...S.threads.values()].flatMap((t) => t.list)]
      .filter((r) => shown(chan(r.channel)) && conversation(r, chan(r.channel)))
      .map((r) => [tkey(r.channel, threadOf(r)), { title: threadTitle(r), detail: channelName(chan(r.channel)),
        go: () => goTo(hashFor(r.channel, threadOf(r))) }])).values()]);
    return { rows: rows.slice(0, 12), counts };
  }
  add('places', findPlaces(q));
  add('items', ((g.items || {}).rows || []).map((r) => ({ title: r.title, tag: r.state,
    detail: r.state === 'closed' ? `Closed ${when(r.at, true)} by ${r.by === 'you' ? 'you' : B.assistant}` : r.detail,
    go: () => (r.on_home || listOf(r.ref) ? openOnHome(r.ref) : newMessage(`About "${r.title}" (${r.state}): `)) })), (g.items || {}).n);
  add('people', ((g.people || {}).rows || []).map((r) => ({ title: r.title, detail: r.detail, stay: true,
    go: () => { $('find-q').value = F.q = r.title; Object.assign(F, { scope: 'items', at: 0, got: null }); findDraw(); findRun(); } })), (g.people || {}).n);
  add('conversations', ((g.conversations || {}).rows || []).map((r) => ({ title: plainLine(r.title),
    detail: [channelName(chan(r.channel)) || r.channel_name, when(r.at, true)].filter(Boolean).join(' · '),
    go: () => goTo(hashFor(r.channel, r.thread_key)) })), (g.conversations || {}).n);
  add('messages', ((g.messages || {}).rows || []).map((r) => ({ title: plainLine(r.snippet), words: wordsOf(q),
    detail: `${r.author === 'owner' ? 'You' : B.assistant} · ${when(r.posted_at)} · in ${threadTitle({ text: r.thread_title })}`,
    go: () => {
      S.hit = { ch: r.channel, tk: r.thread_key, id: r.id, words: wordsOf(q) };
      if (location.hash === hashFor(r.channel, r.thread_key)) showHit(); else goTo(hashFor(r.channel, r.thread_key));
    } })), (g.messages || {}).n);
  if (mainChannel()) rows.push({ kind: 'ask', title: `Ask ${B.assistant}: “${q}”`, detail: 'A new message', go: () => newMessage(q) });
  return { rows, counts };
}

function findDraw() {
  const { rows, counts } = findRows(), q = F.q, g = F.got || {}, total = FIND_KINDS.reduce((n, [k]) => n + (counts[k] || 0), 0);
  F.rows = rows;
  F.at = Math.min(F.at, Math.max(rows.length - 1, 0));
  const chip = (id, label, n) => h('button', { type: 'button', class: 'chip-f' + (F.scope === id ? ' on' : ''), 'aria-pressed': String(F.scope === id),
    onclick: () => { Object.assign(F, { scope: id, at: 0 }); findDraw(); findRun(); $('find-q').focus(); } }, label, h('span', { class: 'n' }, String(n)));
  $('find-kinds').hidden = !q;
  $('find-kinds').replaceChildren(chip('all', 'All', total), ...FIND_KINDS.filter(([k]) => counts[k]).map(([k, label]) => chip(k, label, counts[k])));
  const note = F.error ? `Could not look: ${F.error}` : q && !F.got ? 'Looking...'
    : (g.states || []).length ? `Only ${g.states.join(' and ')} to-dos. The words open, waiting, closed and archived filter the list.`
      : q && !total ? 'Nothing has that name.' : '';
  $('find-note').hidden = !note;
  $('find-note').textContent = note;
  let kind = '';
  $('find-list').replaceChildren(...rows.flatMap((r, i) => {
    const head = r.kind !== kind && r.kind !== 'ask' ? h('li', { class: 'f-head', role: 'presentation' }, FIND_KINDS.find(([k]) => k === r.kind)[1]) : null;
    kind = r.kind;
    return [head, h('li', { id: `find-${i}`, role: 'option', class: `f-row f-${r.kind}` + (i === F.at ? ' on' : ''), 'aria-selected': String(i === F.at),
      onclick: () => findGo(r) }, h('span', { class: 'f-main' }, r.words ? marked(r.title, r.words, h('span', { class: 'f-title' })) : h('span', { class: 'f-title' }, r.title),
      r.detail ? h('span', { class: 'f-detail' }, r.detail) : null), r.tag ? h('span', { class: `f-tag ${r.tag}` }, r.tag[0].toUpperCase() + r.tag.slice(1)) : null)];
  }).filter(Boolean));
  if (rows.length) $('find-q').setAttribute('aria-activedescendant', `find-${F.at}`); else $('find-q').removeAttribute('aria-activedescendant');
}

async function findRun() {
  const q = F.q, seq = ++F.seq;
  if (!q) return;
  let got = null, error = '';
  try { got = await call('GET', `/find?q=${enc(q)}&limit=${F.scope === 'all' ? 5 : 30}&tz=${enc(homeZone())}`); } catch (e) { error = e.message; }
  if (seq !== F.seq || q !== F.q || !$('find').open) return; // a newer look is on its way, or the words changed
  Object.assign(F, { got: got || {}, error });
  findDraw();
}

function findGo(r) {
  if (!r.stay) $('find').close();
  r.go();
}

function openFind() {
  if (!$('find')) {
    const field = h('input', { id: 'find-q', type: 'search', placeholder: 'Find a place, a to-do, a person or a message', autocomplete: 'off', spellcheck: 'false',
      enterkeyhint: 'go', 'aria-label': 'Find or ask', role: 'combobox', 'aria-controls': 'find-list', 'aria-expanded': 'true' });
    const dlg = h('dialog', { id: 'find', 'aria-label': 'Find or ask' },
      h('div', { class: 'f-top' }, field, h('button', { type: 'button', class: 'btn small plain', onclick: () => dlg.close() }, 'Close')),
      h('div', { id: 'find-kinds', role: 'group', 'aria-label': 'Kinds' }), h('p', { id: 'find-note', role: 'status' }),
      h('ul', { id: 'find-list', role: 'listbox', 'aria-label': 'Results' }));
    field.addEventListener('input', () => {
      Object.assign(F, { q: field.value.trim(), at: 0, got: null, error: '' });
      findDraw();
      clearTimeout(F.timer);
      F.timer = setTimeout(findRun, 150);
    });
    field.addEventListener('keydown', (e) => {
      const n = F.rows.length;
      if ((e.key === 'ArrowDown' || e.key === 'ArrowUp') && n) {
        e.preventDefault();
        F.at = (F.at + (e.key === 'ArrowDown' ? 1 : n - 1)) % n;
        findDraw();
        $(`find-${F.at}`).scrollIntoView({ block: 'nearest' });
      } else if (e.key === 'Enter' && !e.isComposing && F.rows[F.at]) {
        e.preventDefault();
        findGo(F.rows[F.at]);
      } else if (e.key === 'Escape') { // a search field would clear its words first
        e.preventDefault();
        dlg.close();
      }
    });
    document.body.append(dlg);
  }
  Object.assign(F, { at: 0, got: null, error: '' }); // the words of the last look stay, selected: the hits are one key away
  $('find-q').value = F.q;
  findDraw();
  findRun();
  if (!$('find').open) $('find').showModal();
  $('find-q').focus();
  $('find-q').select();
}

// `text` into `box`, each place a search word starts a word in a <mark>.
function marked(text, words, box) {
  let last = 0;
  for (const m of words.length ? text.matchAll(new RegExp(`(?<![\\p{L}\\p{N}])(?:${words.join('|')})`, 'giu')) : []) {
    box.append(text.slice(last, m.index), h('mark', {}, m[0]));
    last = m.index + m[0].length;
  }
  box.append(text.slice(last));
  return box;
}

// The hit in the open conversation: ringed, its words marked, in the middle of the pane.
function showHit() {
  const hit = S.hit;
  const el = hit && hit.ch === S.channel && hit.tk === S.thread && S.nodes.get(hit.id);
  if (!el) return false;
  el.classList.add('hit');
  const re = new RegExp(`(?<![\\p{L}\\p{N}])(?:${hit.words.join('|') || '(?!)'})`, 'iu');
  for (const part of el.querySelectorAll('.text, .card')) {
    const walk = document.createTreeWalker(part, NodeFilter.SHOW_TEXT), found = [];
    while (walk.nextNode()) if (re.test(walk.currentNode.data) && !walk.currentNode.parentElement.closest('mark')) found.push(walk.currentNode);
    found.forEach((t) => t.replaceWith(marked(t.data, hit.words, document.createDocumentFragment())));
  }
  el.scrollIntoView({ block: 'center' });
  return true;
}
const place = () => { if (!showHit()) toBottom(); };

// A long press (500 ms, held still) on a message on a touch screen opens the
// strip; the tap that ends it opens nothing, and a link, a button or a code
// block keeps the phone's own press.
function ownerActions() {
  const box = $('messages');
  let timer = 0, fired = 0, at = [0, 0];
  const stop = () => { clearTimeout(timer); timer = 0; };
  box.addEventListener('pointerdown', (e) => {
    const el = e.pointerType === 'touch' && !e.target.closest('a, button, select, summary, input, pre') && e.target.closest('.msg[data-id]');
    if (!el) return;
    at = [e.clientX, e.clientY];
    timer = setTimeout(() => { timer = 0; fired = Date.now(); openStrip(el); }, 500);
  });
  box.addEventListener('pointermove', (e) => { if (timer && Math.hypot(e.clientX - at[0], e.clientY - at[1]) > 10) stop(); });
  ['pointerup', 'pointercancel'].forEach((t) => box.addEventListener(t, stop));
  box.addEventListener('click', (e) => { if (Date.now() - fired < 800) { e.preventDefault(); e.stopPropagation(); } }, true);
  box.addEventListener('contextmenu', (e) => { if (timer || Date.now() - fired < 800) e.preventDefault(); });
  box.addEventListener('click', (e) => { const b = e.target.closest('.msg-act'); if (b) openStrip(b.closest('.msg'), true); });
  box.addEventListener('scroll', () => { if (Date.now() - fired > 800) closeStrip(); }, { passive: true });
  $('search-open').addEventListener('click', openFind);
  $('edit-cancel').addEventListener('click', () => { endEdit(); $('text').focus(); });
  // Leaving a conversation ends its edit and its mark.
  window.addEventListener('hashchange', () => {
    const { ch, tk } = parseHash();
    closeStrip();
    if (S.hit && (S.hit.ch !== ch || S.hit.tk !== tk)) S.hit = null;
    if (S.editing && (S.editing.ch !== ch || S.editing.tk !== tk)) endEdit();
  });
  document.addEventListener('keydown', (e) => {
    if (e.key !== 'Escape' || document.querySelector('dialog[open]') || POP.open) return;
    if (S.editing && document.activeElement === $('text')) endEdit();
    else if (S.item && !e.defaultPrevented) { e.preventDefault(); itemBack(); } // an item's thread: back to the list
    else if (!e.defaultPrevented && !e.target.closest?.('input, textarea, select, [contenteditable]')) {
      // Any other conversation or place: back to Chat. Never from a field, where Esc may mean "stop typing".
      const m = mainChannel();
      if (m && (S.channel !== m.id || S.thread)) { e.preventDefault(); location.hash = hashFor(m.id); }
    }
  });
  // Cmd+K (Ctrl+K on Windows and Linux) opens Find or ask from anywhere, the reply box too;
  // / opens it outside a text field. Neither acts over another open dialog.
  document.addEventListener('keydown', (e) => {
    if (e.isComposing || e.defaultPrevented || !S.ready || S.halted) return;
    const other = document.querySelector('dialog[open]:not(#find)');
    if ((e.metaKey || e.ctrlKey) && !e.altKey && !e.shiftKey && e.key.toLowerCase() === 'k') {
      if (other) return;
      e.preventDefault();
      openFind();
    } else if (e.key === '/' && !e.metaKey && !e.ctrlKey && !e.altKey && !other
      && !e.target.closest?.('input, textarea, select, [contenteditable]')) {
      e.preventDefault();
      openFind();
    }
  });
}

/* -- Notifications (Web Push) --------------------------------------- */

// The server's public key (base64url) as the bytes subscribe() takes.
function keyBytes(b64) {
  const s = b64.replace(/-/g, '+').replace(/_/g, '/');
  return Uint8Array.from(atob(s + '='.repeat((4 - s.length % 4) % 4)), (c) => c.charCodeAt(0));
}

const sameKey = (buf, key) => !buf || String(new Uint8Array(buf)) === String(keyBytes(key));

// The switch on Settings' Notifications page. A subscription this browser already holds is posted
// again, so the server keeps it after a reset; one made with another key
// (the server's key was replaced) is dropped. iOS takes notifications only
// in the app added to the Home Screen; outside it the page and the install line say how.
// A subscription names this browser's relay device, if it has one: removing
// the device on the tailnet drops it.
const subBody = async (sub) => ({ ...sub.toJSON(), device: (await loadPairing())?.device || undefined });

async function initPush() {
  const box = $('notify');
  if (!S.me.push) return;
  const sw = 'serviceWorker' in navigator;
  // A browser that takes no push still tells the bot the thread it shows (watchSeen).
  if (!sw || !('PushManager' in window) || !('Notification' in window)) { S.push = {}; notifyState(); watchSeen(); return; }
  const reg = await navigator.serviceWorker.ready;
  const { key } = await call('GET', '/push/vapid');
  let sub = await reg.pushManager.getSubscription();
  if (sub && !sameKey(sub.options.applicationServerKey, key)) { await sub.unsubscribe(); sub = null; }
  if (sub && Notification.permission === 'granted') await call('POST', '/push/subscribe', await subBody(sub));
  S.push = { reg, key, sub };
  box.checked = Boolean(sub) && Notification.permission === 'granted';
  box.disabled = false;
  box.addEventListener('change', toggleNotify);
  notifyState();
  watchSeen();
}

// A thread this page shows clears its notifications everywhere, push on here or not: the page closes them
// here and tells the bot, which owes this browser no clear for it and clears the owner's other browsers.
// Opening the thread or bringing the page into view is the owner's look; a push or a message that arrives
// for the thread in view counts only while the page has the focus (a screen left on is not the owner
// reading), and else clears this browser alone. It waits SEEN_MS first: Firefox counts a push whose
// notification is gone in three seconds as silent. The worker says {shown: tag} for a push here; with push
// off here, the message on the stream says it (ingest).
const SEEN_MS = 5000;
// Home in view is the tag of its push (Your morning is ready), so its notification clears the same way.
const tagInView = () => (document.visibilityState !== 'visible' ? '' : talkShown() && S.thread && S.thread !== NEW_THREAD
  ? `${S.channel}/${S.thread}` : todayVisible() ? HOME : '');
async function seenHere(tag, elsewhere = true) {
  if (!tag || !S.push) return;
  const { reg, sub } = S.push;
  if (reg) (await reg.getNotifications({ tag })).forEach((n) => n.close());
  if (sub || elsewhere) await call('POST', '/push/seen', { endpoint: sub ? sub.endpoint : undefined, tag, elsewhere });
}
const seenLater = (tag) => setTimeout(() => tagInView() === tag && seenHere(tag, document.hasFocus()).catch(() => {}), SEEN_MS);
// Notifications no clear reached here (Apple's push service takes none; one past its budget is skipped): the
// bot keeps their tags and the next push closes them; the page also asks for them when it starts or comes
// back into view, closes them, and the bot drops what it answered.
async function sweep() {
  const { reg, sub } = S.push || {};
  if (!sub || document.visibilityState !== 'visible') return;
  const tags = new Set(((await call('POST', '/push/unclosed', { endpoint: sub.endpoint })) || {}).tags || []);
  if (tags.size) (await reg.getNotifications()).forEach((n) => tags.has(n.tag) && n.close());
}
function watchSeen() { // Home is in view beside an open conversation too: both tags are seen
  const seen = () => [tagInView(), todayVisible() && document.visibilityState === 'visible' ? HOME : ''].filter((t, i, a) => a.indexOf(t) === i)
    .forEach((t) => seenHere(t).catch(() => {}));
  const back = () => { sweep().catch(() => {}); seen(); };
  window.addEventListener('hashchange', seen);
  document.addEventListener('visibilitychange', back);
  navigator.serviceWorker?.addEventListener('message', (e) => {
    const tag = String((e.data && e.data.shown) || '');
    if (tag) seenLater(tag);
  });
  back();
}

// Whether this browser gets notifications, and why not, in one line each for the
// menu, the page and the dot on the Settings button (notifications off where they could be on).
const here = () => (phoneHere() ? 'phone' : 'browser');
function notifyState() {
  $('notify-here').textContent = `Notifications on this ${here()}`;
  const p = S.push;
  if (!p) return; // the browser not asked yet: initPush calls again
  const why = !p.reg ? (navigator.standalone === false ? ['Only in the app on your Home Screen', 'On an iPhone or iPad, notifications '
    + `come only in the app on your Home Screen. Tap Share, then Add to Home Screen, and open ${B.product} from there.`]
    : ['This browser does not show them', 'This browser does not show notifications.'])
    : Notification.permission === 'denied' ? ['Blocked in the browser settings', 'Notifications are blocked for this site in the browser settings.'] : null;
  const on = Boolean(p.sub) && !why;
  $('notify-why').textContent = why ? why[1] : '';
  $('notify-why').hidden = !why;
  $('notify-detail').textContent = why ? why[0] : `${on ? 'On' : 'Off'} for this ${here()}`;
  $('settings-hint').hidden = on || !p.reg;
}

// Every browser the bot pushes to, named by its push service's maker, each with Remove; this one's own is its switch.
const MAKERS = [['push.apple.com', 'An iPhone, iPad or Mac'], ['googleapis.com', 'Chrome or Android'], ['mozilla.com', 'Firefox'],
  ['windows.com', 'Microsoft Edge']];
const maker = (host) => (MAKERS.find(([end]) => host === end || host.endsWith(`.${end}`)) || ['', 'A browser'])[1];
async function listSubs() {
  const subs = await call('GET', '/push/subscriptions').catch(() => []);
  const mine = S.push && S.push.sub ? (await sha256Hex(S.push.sub.endpoint)).slice(0, 16) : '';
  $('subs-title').hidden = !subs.length;
  $('push-subs').replaceChildren(...subs.map((s) => h('li', null,
    h('span', null, `${s.id === mine ? `This ${here()}` : maker(s.host)}, since ${when(s.created_at, true)}`),
    s.id === mine ? null : h('button', { type: 'button', class: 'btn small', onclick: () => call('POST', '/push/revoke', { id: s.id })
      .then(listSubs, (e) => toast(`Notifications: ${e.message}`)) }, 'Remove'))));
}

async function toggleNotify() {
  const box = $('notify');
  const on = box.checked;
  box.disabled = true;
  try {
    let { reg, key, sub } = S.push;
    if (on) {
      // subscribe() asks for the permission; Safari asks only straight from a tap.
      sub = await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: keyBytes(key) });
      await call('POST', '/push/subscribe', await subBody(sub));
    } else if (sub) {
      await call('POST', '/push/unsubscribe', { endpoint: sub.endpoint });
      await sub.unsubscribe();
      sub = null;
    }
    S.push.sub = sub;
  } catch (e) {
    box.checked = !on;
    toast(Notification.permission === 'denied'
      ? 'Notifications are blocked for this site in the browser settings.' : `Notifications: ${e.message}`);
  } finally {
    box.disabled = false;
    notifyState();
    listSubs();
  }
}

/* -- Installing the app, and the phone's viewport -------------------- */

// Outside the installed app a line at the top of Home says how to install it: on iOS (navigator.standalone false) Share,
// then Add to Home Screen; in Chrome its own prompt. Hidden, it stays so 30 days, in this browser only. Settings always
// says it: the browser's prompt, else the steps in this browser (howToInstall), else that this is the installed app.
const INSTALL_KEY = 'tacitus-install-hidden';
let installPrompt = null;
let installHidden = 0;
try { installHidden = Number(localStorage.getItem(INSTALL_KEY)) || 0; } catch { /* no storage: shown each visit */ }
const howToInstall = (ios, ua = navigator.userAgent) => (ios || /iPhone|iPad/.test(ua) ? 'Tap Share, then Add to Home Screen.'
  : /Android/.test(ua) ? "Open the browser's menu (⋮), then Add to Home screen."
  : /Firefox\//.test(ua) ? 'Firefox does not install apps. Open this page in Chrome, Edge or Safari to install it.'
  : /Edg\//.test(ua) ? 'Open the menu (…) at the top right, then Apps, then Install this site as an app.'
  : /Chrome\//.test(ua) ? "Open Chrome's menu (⋮) at the top right, then Cast, save, and share, then Install."
  : /Safari\//.test(ua) ? 'In the menu bar, choose File, then Add to Dock.' : 'Open this page in Chrome, Edge or Safari to install it.');

function installHint(prompt) {
  if (prompt !== undefined) installPrompt = prompt;
  const ios = navigator.standalone === false;
  const installed = navigator.standalone ?? !matchMedia('(display-mode: browser)').matches;
  $('install-text').textContent = installPrompt ? `Install ${B.product} as an app.`
    : 'Tap Share, then Add to Home Screen, so notifications work.';
  $('install-btn').hidden = !installPrompt;
  $('install').hidden = installed || !(installPrompt || ios) || Date.now() - installHidden < 30 * 864e5;
  $('install-go').hidden = installed || !installPrompt;
  $('install-how').textContent = installed ? 'Already installed: you are using the app.'
    : installPrompt ? 'Opens in a window of its own, with its own icon.' : howToInstall(ios);
}

// iOS shrinks the visual viewport for the keyboard, and from iOS 27 the window
// too (interactive-widget=resizes-content), the two out of step while the
// keyboard moves. The visual viewport is the one measure while a field has
// the focus: the app takes its height (--app-h) at the top, so the composer
// stays above the keyboard. The pin is set only around the keyboard; otherwise
// the stylesheet's own height rules, so a screen that changes size (a foldable
// opening, a window resized) is never held at the old height.
let lastSize = '';
let lastShort = '';
let lastEdit = 0; // when a text field last had the focus
let full = { w: 0, h: 0 }; // the window with no keyboard, per width (a fold changes the width)
let wasKeyboard = false;
let keyboardNotes = 0;
let bare = 0; // the window's height with no keyboard
let lastField = null; // the text field the keyboard is for
// The keyboard is up only while a text field has the focus: a screen that
// reports a short visual viewport for another reason (a foldable open in
// landscape) must not pin the app to that height.
const editing = () => { const el = document.activeElement; return Boolean(el) && (el.tagName === 'TEXTAREA' || el.tagName === 'INPUT' || el.isContentEditable === true); };
function fitViewport() {
  const vv = window.visualViewport;
  const root = document.documentElement.style;
  const focused = editing();
  if (focused) { lastEdit = Date.now(); lastField = document.activeElement; }
  const recent = focused || Date.now() - lastEdit < 1000;
  // Only a plausible visual viewport counts: a foldable can report a negative or
  // huge height after a fold, and a stale one on the way to a new posture.
  const client = document.documentElement.clientHeight;
  const plausible = Boolean(vv) && Number.isFinite(vv.height) && vv.height > 0 && vv.height <= Math.max(window.innerHeight, client) && Math.abs(vv.scale - 1) <= 0.01;
  // The screen without the keyboard: the tallest window seen at this width, so a
  // window that shrinks with the keyboard still counts as one with a keyboard.
  if (full.w !== window.innerWidth) full = { w: window.innerWidth, h: 0 };
  if (!recent && (!plausible || vv.height >= window.innerHeight - 1)) full.h = Math.max(full.h, window.innerHeight);
  const screen = Math.max(full.h, window.innerHeight, client);
  const shorter = plausible && screen - vv.height > Math.max(40, screen * 0.1);
  // A field has the focus, or had it within the last second: the focus moves to
  // Send while the keyboard is still up.
  const keyboard = shorter && recent;
  if (keyboard) root.setProperty('--app-h', `${vv.height}px`);
  else root.removeProperty('--app-h');
  bare = recent ? screen : window.innerHeight;
  // The page itself never scrolls: back to the top once the app fits the visual
  // viewport, or once the keyboard is gone; not while the browser is still
  // bringing the focused field into view.
  if ((keyboard || !shorter) && (window.scrollY || (vv && vv.offsetTop))) window.scrollTo(0, 0);
  const size = `${window.innerWidth}x${window.innerHeight}`;
  const vvSize = vv ? `${Math.round(vv.width)}x${Math.round(vv.height)}` : '';
  if (lastSize && size !== lastSize && !keyboard) diagNote({ what: 'resize', from: lastSize, to: size, vv: vvSize });
  if (shorter && !keyboard && lastShort !== `${size}/${vvSize}`) { lastShort = `${size}/${vvSize}`; diagNote({ what: 'short-viewport', size, vv: vvSize }); }
  lastSize = size;
  // Each keyboard change, a few times a visit: where the composer landed against
  // the visual viewport, for the phone's own account of a keyboard that hid it.
  if (keyboard !== wasKeyboard && keyboardNotes < 6) {
    keyboardNotes++;
    diagNote({ what: 'keyboard', up: keyboard, size, vv: vvSize, client, offsetTop: Math.round((vv && vv.offsetTop) || 0),
      composer: Math.round($('composer').getBoundingClientRect().bottom), thread: S.thread === NEW_THREAD ? 'new' : S.thread ? 'open' : 'none' });
    if (!keyboard) flushDiag().catch(() => {});
  }
  wasKeyboard = keyboard;
  shape();
}

// An item thread on a phone and a chat field with the keyboard up use the full visual viewport; a phone on its side
// keeps Today beside chat.
function shape() {
  if (S.halted) return; // the refusal took the page
  const b = document.body.classList;
  // A phone on its side, 760px wide and up (the Duo open in landscape too): Today beside chat, as on a computer.
  const side = homeOn() && !WIDE.matches && window.innerWidth >= 760 && bare > 0 && bare < window.innerWidth;
  if (side !== b.contains('side')) { b.toggle('side', side); if (S.ready) placeToday(); }
  const full = wasKeyboard && Boolean(lastField && $('thread').contains(lastField)) || !docked() && Boolean(S.item);
  [['low', bare > 0 && bare < 480], ['kb', wasKeyboard], ['talk-full', full]].forEach(([c, on]) => b.toggle(c, on));
  fitTag();
  fitScrim();
  if (S.ready && $('channel-list').clientWidth !== S.chipW) renderChannels(); // the bar holds what its new width fits
}

/* -- The relay: crypto (relay_crypto.py is the reference) ------------ */

// Byte for byte as relay_crypto.py, which tests/fixtures/relay_vectors.json
// pins: X25519 for every agreement, HKDF-SHA256, AES-256-GCM, a 256-byte
// padding, and frames bound to their session, kind and id.
const TE = new TextEncoder();
const TD = new TextDecoder();
const PROTO = 'tacitus-relay/1';
const RELAY_PAD = 256;
const RELAY_WINDOW = 4096;
const RELAY_MAX_BODY = 10 * 1024 * 1024;
const ZERO_NONCE = new Uint8Array(12);
const LOOPBACK_HOSTS = ['127.0.0.1', 'localhost', '[::1]'];

function b64e(bytes) {
  let s = '';
  for (let i = 0; i < bytes.length; i += 0x8000) s += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
  return btoa(s).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
}

function b64d(text) {
  if (typeof text !== 'string' || !/^[A-Za-z0-9_-]*$/.test(text)) throw new Error('not base64url');
  const s = atob(text.replace(/-/g, '+').replace(/_/g, '/') + '='.repeat((4 - (text.length % 4)) % 4));
  return Uint8Array.from(s, (c) => c.charCodeAt(0));
}

function cat(...parts) {
  const out = new Uint8Array(parts.reduce((n, p) => n + p.length, 0));
  parts.reduce((at, p) => { out.set(p, at); return at + p.length; }, 0);
  return out;
}

const bytesOf = (buf) => new Uint8Array(buf);
const hex = (b) => Array.from(b, (x) => x.toString(16).padStart(2, '0')).join('');
const unhex = (s) => Uint8Array.from(String(s).match(/../g) || [], (x) => parseInt(x, 16));
const newId = () => hex(crypto.getRandomValues(new Uint8Array(16)));
const u32 = (b) => new DataView(b.buffer, b.byteOffset, b.byteLength).getUint32(0);
const frameAad = (sid, kind, id) => TE.encode(`${PROTO}|${sid}|${kind}|${id}`);

const sha256 = async (...parts) => bytesOf(await crypto.subtle.digest('SHA-256', cat(...parts)));

async function hkdf(ikm, salt, info, length = 32) {
  const key = await crypto.subtle.importKey('raw', ikm, 'HKDF', false, ['deriveBits']);
  return bytesOf(await crypto.subtle.deriveBits({ name: 'HKDF', hash: 'SHA-256', salt, info: TE.encode(info) },
    key, length * 8));
}

async function dh(priv, pub) {
  const key = await crypto.subtle.importKey('raw', pub, { name: 'X25519' }, true, []);
  return bytesOf(await crypto.subtle.deriveBits({ name: 'X25519', public: key }, priv, 256));
}

const gcmKey = (raw) => crypto.subtle.importKey('raw', raw, 'AES-GCM', false, ['encrypt', 'decrypt']);
const gcm = async (key, iv, data, aad) => bytesOf(await crypto.subtle.encrypt(
  { name: 'AES-GCM', iv, additionalData: aad, tagLength: 128 }, key, data));
const ungcm = async (key, iv, data, aad) => bytesOf(await crypto.subtle.decrypt(
  { name: 'AES-GCM', iv, additionalData: aad, tagLength: 128 }, key, data));

// A sealed plaintext: its length in 4 bytes, the data, then zeros up to a
// multiple of 256 bytes, so the relay sees sizes only that coarsely.
function pad(data) {
  const out = new Uint8Array(Math.ceil((data.length + 4) / RELAY_PAD) * RELAY_PAD);
  new DataView(out.buffer).setUint32(0, data.length);
  out.set(data, 4);
  return out;
}

function unpad(data) {
  if (data.length < 4 || u32(data) > data.length - 4) throw new Error('bad padding');
  return data.subarray(4, 4 + u32(data));
}

// A frame's plaintext: a 4-byte length, a JSON head, then the raw body.
function pack(meta, body = new Uint8Array(0)) {
  const head = TE.encode(JSON.stringify(meta));
  const out = cat(new Uint8Array(4), head, body);
  new DataView(out.buffer).setUint32(0, head.length);
  return out;
}

function unpack(data) {
  if (data.length < 4 || u32(data) > data.length - 4) throw new Error('bad plaintext');
  const meta = JSON.parse(TD.decode(data.subarray(4, 4 + u32(data))));
  if (!meta || typeof meta !== 'object' || Array.isArray(meta)) throw new Error('bad plaintext');
  return [meta, data.subarray(4 + u32(data))];
}

// A direction tag and an 8-byte counter.
function nonce(dir, n) {
  const out = new Uint8Array(12);
  out.set(TE.encode(dir));
  const v = new DataView(out.buffer);
  v.setUint32(4, Math.floor(n / 2 ** 32));
  v.setUint32(8, n % 2 ** 32);
  return out;
}

// An X25519 pair. An ephemeral one lives in this page alone. The device's
// own (`keep`) must outlive the page: its private half is kept as PKCS#8
// bytes in IndexedDB, since WebKit does not give an X25519 CryptoKey back
// from there, and the key the page computes with is a non-extractable
// import of those bytes (importPriv).
const importPriv = (bytes) => crypto.subtle.importKey('pkcs8', bytes, { name: 'X25519' }, false, ['deriveBits']);
async function newKeys(keep = false) {
  const pair = await crypto.subtle.generateKey({ name: 'X25519' }, keep, ['deriveBits']);
  const pub = bytesOf(await crypto.subtle.exportKey('raw', pair.publicKey));
  if (!keep) return { priv: pair.privateKey, pub };
  const privBytes = bytesOf(await crypto.subtle.exportKey('pkcs8', pair.privateKey));
  return { priv: await importPriv(privBytes), privBytes, pub };
}

// The phone's hello (docs/webchat-relay.md, Handshake and sessions): its
// ephemeral key in the clear, its static key sealed under es, then the
// clock and its name sealed under es and ss; when it pairs, the pairing
// secret goes into both keys. `fixed` (the test vectors) gives the
// ephemeral pair, the payload and the frame id.
async function relayHello(rec, pairing, fixed = {}) {
  const eph = fixed.eph || await newKeys();
  const psk = pairing ? pairing.psk : new Uint8Array(0);
  const header = pairing ? cat(Uint8Array.of(1, 1), unhex(pairing.id)) : Uint8Array.of(1, 0);
  const zero = Uint8Array.of(0);
  let h = await sha256(TE.encode(PROTO), zero, TE.encode(rec.install), zero, rec.botPublic, header, eph.pub);
  const es = await dh(eph.priv, rec.botPublic);
  const cS = await gcm(await gcmKey(await hkdf(cat(es, psk), h, `${PROTO} static`)), ZERO_NONCE, rec.pub, h);
  h = await sha256(h, cS);
  const ss = await dh(rec.priv, rec.botPublic);
  const payload = fixed.payload
    || TE.encode(JSON.stringify({ name: deviceName(), t: Math.floor(Date.now() / 1000) }));
  const cP = await gcm(await gcmKey(await hkdf(cat(es, ss, psk), h, `${PROTO} hello`)), ZERO_NONCE, pad(payload), h);
  h = await sha256(h, cP);
  const id = fixed.id || newId();
  return { frame: { id, k: 'hello', c: b64e(cat(header, eph.pub, cS, cP)) }, pending: { id, eph, rec, psk, es, ss, h } };
}

// The keys a welcome's ephemeral key gives: c2b, b2c and the session id.
async function sessionKeys(p, eb) {
  const ee = await dh(p.eph.priv, eb);
  const se = await dh(p.rec.priv, eb);
  const okm = await hkdf(cat(p.es, p.ss, ee, se, p.psk), await sha256(p.h, eb), `${PROTO} session`, 80);
  return { c2b: okm.slice(0, 32), b2c: okm.slice(32, 64), sid: hex(okm.slice(64, 80)) };
}

// Only the holder of the bot's private key makes a welcome that opens here.
async function relayFinish(p, frame) {
  if (!frame || frame.k !== 'welcome' || frame.id !== p.id) throw new Error('the answer was not for this phone');
  const blob = b64d(frame.c);
  const keys = await sessionKeys(p, blob.subarray(0, 32));
  if (frame.sid !== keys.sid) throw new Error('the answer did not check out');
  const s = { sid: keys.sid, send: await gcmKey(keys.c2b), recv: await gcmKey(keys.b2c), ctr: 0, top: -1, seen: new Set() };
  s.device = String(unpack(await openRaw(s, 'welcome', frame.id, frame.n, blob.subarray(32)))[0].device || '');
  return s;
}

async function sealFrame(s, kind, id, data) {
  if (s.ctr >= 2 ** 48) throw new RelayError('session'); // spent: hello again
  const n = s.ctr++;
  const c = await gcm(s.send, nonce('c2b\0', n), pad(data), frameAad(s.sid, kind, id));
  return { id, k: kind, sid: s.sid, n, c: b64e(c) };
}

// Each counter opens once, within RELAY_WINDOW of the newest; a frame that
// fails to open does not spend its counter.
const fresh = (s, n) => n > s.top || (s.top - n < RELAY_WINDOW && !s.seen.has(n));

async function openRaw(s, kind, id, n, ct) {
  if (!Number.isSafeInteger(n) || n < 0 || n >= 2 ** 48 || !/^[A-Za-z0-9_-]{1,64}$/.test(String(id))) {
    throw new Error('bad frame');
  }
  if (!fresh(s, n)) throw new Error('replayed frame');
  const plain = await ungcm(s.recv, nonce('b2c\0', n), ct, frameAad(s.sid, kind, id));
  if (!fresh(s, n)) throw new Error('replayed frame');
  s.seen.add(n);
  if (n > s.top) {
    s.top = n;
    if (s.seen.size > 2 * RELAY_WINDOW) for (const k of s.seen) if (s.top - k >= RELAY_WINDOW) s.seen.delete(k);
  }
  return unpad(plain);
}

// A frame of the kind and id this side waits for (the answer to its
// request, an event of its stream), and nothing else.
function openFrame(s, frame, kind, id) {
  if (!frame || frame.k !== kind || frame.id !== id || frame.sid !== s.sid) throw new Error('bad frame');
  return openRaw(s, frame.k, frame.id, frame.n, b64d(frame.c));
}

// The pairing code: six digits of the hello's transcript hash, which the
// bot shows beside the device on the tailnet (relay_crypto.pairing_code).
async function pairCode(h) {
  return String(u32(await sha256(TE.encode(`${PROTO} code`), Uint8Array.of(0), h)) % 1e6).padStart(6, '0');
}
const spaced = (code) => String(code || '').replace(/^(\d{3})/, '$1 ');

/* -- The relay: this browser's pairing and the transport ------------- */

// The pairing lives in IndexedDB: the relay, the install, the bot's public
// key and this browser's key pair, whose private half WebCrypto made
// non-extractable. Web Storage holds none of it.
function idb(mode, fn) {
  return new Promise((resolve, reject) => {
    const open = indexedDB.open('tacitus-relay', 1);
    open.onupgradeneeded = () => open.result.createObjectStore('kv');
    open.onerror = () => reject(open.error);
    open.onsuccess = () => {
      const db = open.result;
      const tx = db.transaction('kv', mode);
      const req = fn(tx.objectStore('kv'));
      tx.oncomplete = () => { db.close(); resolve(req.result); };
      tx.onerror = tx.onabort = () => { db.close(); reject(tx.error); };
    };
  });
}
// A storage that cannot be read is remembered (S.pairingError): a phone
// whose setup is there but unreadable gets other words than one never set up.
const loadPairing = () => idb('readonly', (st) => st.get('pairing'))
  .then(async (rec) => {
    S.pairingError = '';
    if (rec && !rec.priv && rec.privBytes) rec.priv = await importPriv(rec.privBytes); // the kept bytes, usable
    return rec;
  })
  .catch((e) => { S.pairingError = (e && e.message) || String(e); return undefined; });
// A record with its key's bytes is kept without the CryptoKey; one from
// before (the CryptoKey alone, kept by browsers that give it back) stays as it is.
function savePairing(rec) {
  const kept = { ...rec };
  if (kept.privBytes) delete kept.priv;
  return idb('readwrite', (st) => st.put(kept, 'pairing'));
}

// On a phone the home-screen app and the browser keep separate storage, so
// each is its own device; the name says which one was set up.
const standalone = () => matchMedia('(display-mode: standalone)').matches || navigator.standalone === true;
const phoneHere = () => matchMedia('(pointer: coarse)').matches;
function deviceName() {
  const ua = navigator.userAgent;
  const kind = ['iPhone', 'iPad', 'Android', 'Mac', 'Windows', 'Linux'].find((k) => ua.includes(k));
  return `${kind || 'Device'} ${standalone() ? 'home-screen app' : 'browser'}`;
}

// What this browser saw when it could not connect, kept for the bot
// (POST /diag on the next connection, logged there): a phone that fails
// off the owner's network can be read about without a cable.
const DIAG_KEY = 'tacitus-diag';
function diagNote(entry) {
  try {
    const kept = JSON.parse(localStorage.getItem(DIAG_KEY) || '[]');
    kept.push({ at: new Date().toISOString(), standalone: standalone(), ua: navigator.userAgent, ...entry });
    localStorage.setItem(DIAG_KEY, JSON.stringify(kept.slice(-20)));
  } catch { /* no storage: the note is lost */ }
}
async function flushDiag() {
  let kept = [];
  try { kept = JSON.parse(localStorage.getItem(DIAG_KEY) || '[]'); } catch { return; }
  if (!kept.length) return;
  await call('POST', '/diag', { entries: kept });
  try { localStorage.removeItem(DIAG_KEY); } catch { /* sent anyway */ }
}
// Whether this browser's IndexedDB keeps a plain value: 'ok', or the error.
const idbProbe = () => idb('readwrite', (st) => st.put(Date.now(), 'probe'))
  .then(() => idb('readonly', (st) => st.get('probe'))).then((v) => (v ? 'ok' : 'empty'))
  .catch((e) => `error: ${(e && e.message) || e}`);

// One line on this browser's own setup, for the phone dialog.
async function selfState() {
  const rec = await loadPairing();
  const what = phoneHere() ? 'phone' : 'browser';
  if (S.pairingError) return `This ${what} cannot read its saved setup (${S.pairingError}). Close the app fully and open it again.`;
  if (rec) return `This ${what} is set up${rec.code ? ` (code ${spaced(rec.code)})` : ''}.`;
  return `This ${what} is not set up yet.` + (phoneHere() && !standalone()
    ? ` The home-screen app keeps its own setup: set it up there if that is where you use ${B.product}.` : '');
}

// What a relay error says. An err frame is not authenticated (the relay
// can forge one), so it is only a hint: the app reports it and tries
// again, and never drops its keys over one.
const RELAY_SAYS = {
  get auth() { return `${B.product} did not accept this device. If it was removed, set it up again under Settings, then Devices.`; },
  get offline() { return `${B.product} cannot be reached away from home right now.`; },
  get timeout() { return `${B.product} did not answer in time.`; },
  busy: 'The away-from-home connection is busy.',
  get unsure() { return `the connection broke off, and ${B.product} may have it anyway. Look in the conversation before you send it again.`; },
};
const pendingNote = (rec) => (rec.hosted ? 'This computer waits for approval. On the phone or computer that gave you the code,'
  : `This phone waits for approval. On your computer, open Settings, then Devices, in ${B.product} and`) + ` tap Approve next to code ${spaced(rec.code)}.`;

class RelayError extends Error {
  constructor(code, text) {
    super(RELAY_SAYS[code] || text || 'The away-from-home connection did not answer.');
    this.code = code;
  }
}

// The note at the top of the screen. A plain note goes when the next relayed call works, or on a tap. A note with an
// action (holdNote: the path in use, with the way to the other one) is held: it stays through working calls, and goes
// on a tap, when its time is up (`ms`) or when another note takes its place.
function relayNote(text) {
  if (!text && relayNote.held) return;
  clearTimeout(relayNote.timer);
  relayNote.held = false;
  $('relay-note').textContent = text || '';
  $('relay-note').hidden = !text;
}
function holdNote(text, label, run, ms = 0) {
  if (!text && !relayNote.held) return;
  relayNote.held = false;
  relayNote(text);
  if (!text) return;
  $('relay-note').append(' ', h('button', { type: 'button', class: 'btn small', onclick: run }, label));
  relayNote.held = true;
  if (ms) relayNote.timer = setTimeout(() => holdNote(''), ms);
}

function relayTransport(rec) {
  const base = `${rec.relay}/r/${rec.install}`;
  const headers = { 'Content-Type': 'application/json', 'X-Relay-Key': rec.clientKey };
  const self = { relay: true, rec, session: null, helloing: null };

  // One frame to the relay; its answer frame. The key rides in a header.
  async function post(route, frame, keepalive = false) {
    const res = await fetch(`${base}/${route}`, {
      method: 'POST', credentials: 'omit', cache: 'no-store', keepalive, headers, body: JSON.stringify(frame),
    });
    let out = null;
    try { out = await res.json(); } catch { /* not JSON */ }
    if (out && out.k === 'err') {
      if (out.e === 'auth') relayNote(RELAY_SAYS.auth);
      throw new RelayError(out.e);
    }
    if (!res.ok || !out) throw new RelayError(res.status === 503 ? 'offline' : '', out && out.error);
    return out;
  }

  self.hello = async (pairing) => {
    const { frame, pending } = await relayHello(rec, pairing);
    if (pairing) self.code = await pairCode(pending.h);
    self.session = await relayFinish(pending, await post('c', frame));
    if (!pairing) relayNote('');
    return self.session;
  };
  const session = () => (self.session ? Promise.resolve(self.session)
    : (self.helloing ||= self.hello(null).finally(() => { self.helloing = null; })));
  const forget = (s) => { if (self.session === s) self.session = null; };

  self.api = async (method, path, body, keep = false) => {
    let ctype = '';
    let data = new Uint8Array(0);
    if (body instanceof FormData) {
      const r = new Response(body);
      ctype = r.headers.get('content-type');
      data = bytesOf(await r.arrayBuffer());
    } else if (body !== undefined) {
      ctype = 'application/json';
      data = TE.encode(JSON.stringify(body));
    }
    const h = { accept: 'application/json', ...(ctype ? { 'content-type': ctype } : {}) };
    const plain = pack({ m: method, p: '/api' + path, h }, data);
    for (let attempt = 0; ; attempt++) {
      const s = await session();
      const id = newId();
      try {
        const [meta, bytes] = unpack(await openFrame(s, await post('c', await sealFrame(s, 'req', id, plain), keep), 'res', id));
        const status = meta.s >= 200 && meta.s <= 599 ? meta.s : 502;
        return new Response([204, 205, 304].includes(status) ? null : bytes, { status, headers: meta.h || {} });
      } catch (e) {
        if (!['session', 'replay', 'bad'].includes(e.code)) throw e;
        // A bot that restarted has forgotten the session: hello again. Only
        // a GET goes twice; an err frame is not sealed (the relay can forge
        // one after the bot ran a POST), so a POST is not sent again.
        forget(s);
        if (attempt || method !== 'GET') throw new RelayError('unsure');
      }
    }
  };

  // The stream opens with a one-time ticket for its sealed `open` frame,
  // so its URL carries neither the key nor the frame. `since` resumes
  // after the last event seen; EventSource's own retry would replay the
  // same frame, so the app reconnects with a fresh one instead.
  self.events = (since, sink) => {
    const ctl = new AbortController();
    (async () => {
      const s = await session();
      try {
        const opener = await sealFrame(s, 'open', newId(), pack(since ? { since } : {}));
        const { ticket } = await post('sse', opener);
        const res = await fetch(`${base}/sse?t=${enc(ticket)}`, { credentials: 'omit', cache: 'no-store', signal: ctl.signal });
        if (!res.ok || !res.body) throw new RelayError(res.status === 503 ? 'offline' : '');
        // Open once the bot's first frame comes (its stream's `retry`): the
        // relay answers before the bot has its own stream, and an event in
        // between would be lost.
        let opened = false;
        const reader = res.body.pipeThrough(new TextDecoderStream()).getReader();
        let buf = '';
        for (;;) {
          const { value, done } = await reader.read();
          if (done) return;
          buf += value;
          for (let at = buf.indexOf('\n'); at >= 0; at = buf.indexOf('\n')) {
            const line = buf.slice(0, at);
            buf = buf.slice(at + 1);
            if (!line.startsWith('data: ')) continue;
            const fr = JSON.parse(line.slice(6));
            if (fr.k === 'err') throw new RelayError(fr.e);
            if (fr.k === 'end') return;
            if (fr.k !== 'sse') continue;
            const [ev] = unpack(await openFrame(s, fr, 'sse', opener.id));
            if (!opened) { opened = true; sink.open(); }
            if (ev.event || ev.data) sink.event(String(ev.event || 'message'), String(ev.id ?? ''), String(ev.data ?? ''));
          }
        }
      } catch (e) {
        if (['session', 'replay', 'bad'].includes(e.code)) forget(s);
        if (e.code === 'auth') relayNote(RELAY_SAYS.auth);
        throw e;
      }
    })().catch(() => {}).finally(() => { if (!ctl.signal.aborted) sink.down(true); });
    return { close: () => ctl.abort() };
  };
  return self;
}

// The relay carries the chat when this origin's API does not answer (off the tailnet, or on the relay's own copy of the
// app) and this browser holds a pairing. Without a pairing nothing changes: the API, and the token form on a 401. The
// order: no pairing, the API; the API answers GET /me with 200, the API; anything else, the relay. PATH.status keeps what
// the API said (0: no answer), so a 401 (the bot is there, and this browser is not signed in to it) is told apart from a
// bot out of reach. On the bot's own origin the relay is never the last word: tryDirect asks the API again and moves back.
const PATH = { status: 0, ui: null, tries: 0, timer: null, trying: null, moving: null, asked: false, told: false };
// The bot's own copy of the app on the relay: the one place with a way back. A pairing with no address has none.
const awayHere = () => { try { return Boolean(T.relay && !relayCopy()); } catch { return false; } };
async function pickTransport() {
  const rec = await loadPairing();
  if (!rec) { T = DIRECT; watchDirect(); return; }
  const res = await directGet('/me');
  PATH.status = res ? res.status : 0;
  if (PATH.status === 200) { T = DIRECT; watchDirect(); return; }
  if (!RELAY || b64e(RELAY.rec.pub) !== b64e(rec.pub)) RELAY = relayTransport(rec);
  if (T !== RELAY) PATH.tries = 1; // a call just failed there: the next try waits a moment (boot asks at once)
  T = RELAY;
  watchDirect();
}

// A GET on this origin's API, given up after `ms` (four seconds: a host off
// the tailnet may not answer at all); null without an answer.
async function directGet(path, ms = 4000) {
  const ctl = new AbortController();
  const timer = setTimeout(() => ctl.abort(), ms);
  try {
    return await fetch(apiUrl(path), { credentials: 'same-origin', cache: 'no-store', signal: ctl.signal });
  } catch {
    return null;
  } finally {
    clearTimeout(timer);
  }
}

// The bot's own copy of the app on the relay (the phone was away, its VPN was still waking, or one answer was slow) asks
// the bot's own API again: at once and a few times in the first seconds (tryDirect.steps), then on a slow timer, and
// whenever the page comes back to the screen or the network changes. A hidden page asks nothing, and keeps looking
// whether it is shown again (tryDirect.idle), since not every browser says so with an event. The first 200 moves the
// app back, the event stream with it: the new stream opens from the last event seen (S.lastSeq), and onEvent drops an
// event it has seen, so none is lost and none comes twice. The move changes only which way this browser asks: the API
// signs each direct call in as it always does, and what the bot allows a relayed call stays as it is.
function watchDirect(ms) {
  clearTimeout(PATH.timer);
  PATH.timer = null;
  if (!awayHere() || S.halted) return;
  const steps = tryDirect.steps;
  PATH.timer = setTimeout(() => {
    PATH.timer = null;
    if (document.hidden) return watchDirect(tryDirect.idle);
    tryDirect().finally(() => { if (!PATH.timer) watchDirect(); });
  }, ms ?? steps[Math.min(PATH.tries++, steps.length - 1)]);
}

// One try of the bot's own API from the relay; `asked`: the owner tapped for it, so the answer is said either way.
function tryDirect(asked = false) {
  PATH.asked ||= asked;
  PATH.trying ||= (async () => {
    const off = () => !awayHere() || S.halted || !S.ready || !$('pair').hidden;
    if (off()) return;
    const res = await directGet('/me', tryDirect.ms);
    const me = res && res.status === 200 ? await res.json().catch(() => null) : null;
    if (off()) return; // the app moved or stopped meanwhile
    PATH.status = !res || (res.status === 200 && !me) ? 0 : res.status;
    if (!me) {
      if (PATH.asked || (PATH.status === 401 && !PATH.told)) pathNote(true);
      return;
    }
    T = DIRECT;
    watchDirect();
    await followPath(me).catch(() => {});
    if (S.es && !T.relay) connect();
  })().finally(() => { PATH.trying = null; PATH.asked = false; });
  return PATH.trying;
}
tryDirect.steps = [0, 2000, 5000, 15000, 60000]; // ms before each try; the last one repeats
tryDirect.ms = 10000; // how long one try waits for the answer
tryDirect.idle = 5000; // how often a hidden page looks whether it is shown again

// The page is back on the screen, or the network changed: ask at once, and start the quick tries again. A stream that
// slept while the page was hidden opens through reconnect, which picks the transport itself.
function pathEvents() {
  const again = () => {
    if (document.hidden || !awayHere() || (S.es && S.es.asleep)) return;
    PATH.tries = 1;
    tryDirect().finally(watchDirect);
  };
  document.addEventListener('visibilitychange', again);
  window.addEventListener('online', again);
  if (navigator.connection && navigator.connection.addEventListener) navigator.connection.addEventListener('change', again);
}

// The app runs on another path than the one its screen was set up for (PATH.ui): what the bot says of this path (`me`:
// the owner routes, the card buttons) takes the place of what it said of the other, and the rows and the note follow.
// One move runs at a time, and a second caller waits for it. The release this page checked (S.me.bundle) stays the one
// named until the look at the new one ends well; that look runs beside the stream, never before it. True when it
// changed something.
function followPath(me) {
  PATH.moving ||= (async () => {
    let changed = false;
    for (; S.ready && !S.halted && PATH.ui !== Boolean(T.relay); me = null) {
      const relay = Boolean(T.relay);
      const now = me || await call('GET', '/me');
      if (Boolean(T.relay) !== relay) continue; // moved again meanwhile
      S.me = { ...now, bundle: S.me.bundle };
      PATH.ui = relay;
      changed = true;
      if (S.light) S.light = { ...S.light, details: !relay }; // as the bot answers /status on each path
      ownerRows();
      claudeShown();
      pathNote();
      drawLight();
      if ($('settings').open) { connLine(); settingsAgain(); }
      if (!relay) toast('Back on your own network.');
      // A release signed meanwhile: through the relay, or checked as at a start on the bot's own address.
      (relay ? lookAgain(now) : checkBundle().then((v) => {
        S.me = { ...S.me, bundle: now.bundle };
        if (v) homeScreenLink(true);
      })).catch(() => {});
    }
    return changed;
  })().finally(() => { PATH.moving = null; });
  return PATH.moving;
}

// An open Settings page is read and drawn again for the new path, where it was. What the person typed, picked or
// scrolled to wins over the redraw.
function settingsAgain() {
  const box = $('settings'), page = box.dataset.page, top = box.scrollTop, at = document.activeElement;
  if (!page || page === 'menu') return;
  const drawn = settingsPage(page, true), low = box.scrollTop; // lower than `top` where the page is emptied for the read
  drawn.then(() => {
    if (box.dataset.page !== page) return;
    if (box.scrollTop === low) box.scrollTop = top; // else the person scrolled meanwhile
    settingsFocus(at);
  }, () => {});
}
// Where a redraw of a Settings page took the focus: on the same choice or "?" help again, or on Back.
function settingsFocus(at) {
  const box = $('settings');
  if (!at || at === document.body || box.contains(at) || document.activeElement !== document.body) return;
  const help = at.getAttribute('aria-controls');
  const same = [...box.querySelectorAll('input, .s-help-btn')].find((el) => (at.name ? el.name === at.name && el.value === at.value
    : help && el.getAttribute('aria-controls') === help));
  (same || $('settings-back')).focus({ preventScroll: true });
}

// The path in words, when it is the relay on the bot's own origin, with the way to the other one. `failed`: a try of
// the owner's network just failed.
const pathWhy = () => (PATH.status ? `Your own network answered with an error (${PATH.status}).` : 'Your own network does not answer from here.');
function pathNote(failed = false) {
  if (!awayHere()) return holdNote('');
  if (PATH.status === 401) {
    PATH.told = true;
    return holdNote(`Your own network answers, but this ${phoneHere() ? 'phone' : 'browser'} is not signed in there, so it uses `
      + 'the away-from-home connection. Some buttons need your own network.', 'Sign in', signInDirect);
  }
  const why = pathWhy();
  return holdNote(failed ? `${why} Still on the away-from-home connection.`
    : 'On the away-from-home connection. Some buttons need your own network.', 'Try my own network', () => tryDirect(true), pathNote.ms);
}
pathNote.ms = 8000;

// The sign-in form over a chat the relay carries: "Not now" goes back to it.
function signInDirect() {
  showPair();
  $('pair-later').hidden = false;
}
function signInLater() {
  $('pair').hidden = true;
  $('pair-later').hidden = true;
  if (S.ready) connect(); else boot();
}

// A pairing link (`<app>#tr2=<payload>`, or `#tr1=` from before, made by
// "Add a device") opened here: the fragment leaves the address bar first,
// then this browser makes its key pair, keeps it, and pairs through the
// relay. The new phone then waits for the owner's approval, by its code.
// `text` is an object for a computer set up with a code (setUp): the
// pairing opened from the sealed handoff, never in an address.
async function pairFromLink(kind, text, self = false) {
  history.replaceState(null, '', location.pathname + location.search);
  const old = await loadPairing();
  const hosted = typeof text === 'object';
  let saved = false;
  try {
    const p = hosted ? text : JSON.parse(TD.decode(b64d(text)));
    if (!p || p.v !== (kind === 'tr2' ? 2 : 1) || !/^[0-9a-f]{32}$/.test(p.p) || b64d(String(p.s)).length !== 32
      || (p.b !== undefined && !/^[0-9a-f]{64}$/.test(p.b))) {
      throw new Error('this is not a setup link');
    }
    if (p.a !== undefined && new URL(p.a).origin !== location.origin) throw new Error('this link opens the app elsewhere');
    if (!(p.x * 1000 > Date.now())) throw new Error('the link has expired; open a new one under Settings, then Devices');
    // On the bot's own origin the link gives only the pairing secret: the
    // relay, the install and the keys come from the bot, which answers
    // there. A link whose relay is this page's origin is for the relay's
    // copy of the app, where no bot answers: it needs the bot's hash (`b`).
    let at = p;
    if (hosted) { // the website's copy: like the relay's copy, it checks its code against `b`
      if (!p.b || p.a !== appHere()) throw new Error(`the code is for ${B.product} at another address`);
      if (typeof verifyBundle !== 'function') return halt(UNCHECKED());
    } else if (new URL(p.r).origin !== location.origin) {
      const got = await directGet('/relay/status');
      const st = got && got.status === 200 ? await got.json().catch(() => null) : null;
      if (!st || !st.install_id) throw new Error('open the link while this phone is on your own network');
      if (st.install_id !== p.i || st.bot_public !== p.k) throw new Error(`the link is for a different ${B.product}`);
      at = { r: st.relay_url, i: st.install_id, k: st.bot_public, c: st.client_key };
    } else if (!p.b) throw new Error('the link has no fingerprint of the app; open a new one under Settings, then Devices');
    else if (typeof verifyBundle !== 'function') return halt(UNCHECKED()); // before it makes a key
    if (!safeRelay(at.r)) throw new Error('the link does not use a secure (https) connection');
    if (!/^[a-z2-7]{26}$/.test(at.i) || b64d(String(at.k)).length !== 32 || !/^[A-Za-z0-9_-]{43}$/.test(at.c)) {
      throw new Error('this is not a setup link');
    }
    if (old && !confirm('This browser is set up already. Replace that setup?')) return;
    const keys = await newKeys(true);
    const rec = { v: 1, relay: String(at.r).replace(/\/+$/, ''), install: at.i, clientKey: at.c,
      botPublic: b64d(at.k), priv: keys.priv, privBytes: keys.privBytes, pub: keys.pub, device: '', bundle: p.b || '', hosted };
    // Kept before the hello: a phone whose welcome is lost says a plain
    // hello next time, with the key the bot registered.
    await savePairing(rec);
    saved = true;
    const relay = relayTransport(rec);
    await relay.hello({ id: p.p, psk: b64d(p.s) });
    Object.assign(rec, { device: relay.session.device, code: relay.code });
    await savePairing(rec);
    const back = await loadPairing();
    if (!back || back.device !== rec.device) { // the setup must survive this page
      diagNote({ what: 'pairing-readback', got: back ? 'other' : 'none', pairingError: S.pairingError || '', idb: await idbProbe() });
      toast('This phone saved its setup but cannot read it back, so it may not work away from home.');
    }
    RELAY = relay;
    if (self) { // the owner set up the phone in hand: signed in here, so no code to compare
      await call('POST', '/relay/approve', { device: rec.device, cards: false });
      relayNote('This phone is set up. It works anywhere now; card buttons work when you are on your own network.');
    } else {
      relayNote(pendingNote(rec));
    }
    return true;
  } catch (e) {
    if (saved && old) await savePairing(old).catch(() => {}); // a failed pairing keeps the earlier one
    else if (saved && hosted) await idb('readwrite', (st) => st.delete('pairing')).catch(() => {}); // its code is spent: set up anew
    toast(`Setup failed: ${e.message}`);
    return false;
  }
}

/* -- A computer through the website's copy of the app ----------------- */

// The owner's device asks the bot for a handoff (POST /api/relay/handoff):
// a short code, and the pairing sealed under a key the code gives, left
// with the relay under a mailbox the code and that relay name
// (docs/webchat-relay.md). The computer types the code at the website's
// copy of the app, takes the sealed pairing once and pairs as from a link,
// with no secret in its address. Both come from one PBKDF2 block, so no
// relay can try codes fast, and each relay sees a mailbox of its own.
const CODE_ABC = '0123456789ABCDEFGHJKMNPQRSTVWXYZ';
const HANDOFF = 'tacitus-handoff/1';
const appHere = () => `${location.origin}${BASE}/`;
const safeRelay = (u) => { try { const url = new URL(u); return url.protocol === 'https:'
  || (url.protocol === 'http:' && LOOPBACK_HOSTS.includes(url.hostname)); } catch { return false; } };

// The ten symbols of a typed code, or '' when it is not one, read as the bot reads it (ASCII only).
function handoffCode(text) {
  const s = String(text || '').toUpperCase().replace(/[ -]/g, '').replace(/O/g, '0').replace(/[IL]/g, '1');
  return /^[\x20-\x7e]*$/.test(String(text || '')) && s.length === 10 && [...s].every((c) => CODE_ABC.includes(c)) ? s : '';
}

async function handoffSecret(code, iterations = 600000) {
  const base = await crypto.subtle.importKey('raw', TE.encode(code), 'PBKDF2', false, ['deriveBits']);
  return bytesOf(await crypto.subtle.deriveBits({ name: 'PBKDF2', hash: 'SHA-256', salt: TE.encode(HANDOFF), iterations }, base, 256));
}
const hmac256 = async (key, text) => bytesOf(await crypto.subtle.sign('HMAC',
  await crypto.subtle.importKey('raw', key, { name: 'HMAC', hash: 'SHA-256' }, false, ['sign']), TE.encode(text)));
// The mailbox at one relay, and the key (the same at each), from the code's secret.
const handoffKeys = async (secret, relay) => ({ key: await hmac256(secret, `${HANDOFF} key`),
  mailbox: hex((await hmac256(secret, `${HANDOFF} mailbox\0${relay.replace(/\/+$/, '')}`)).subarray(0, 16)) });

// The pairing in a sealed handoff (nonce, then the AES-GCM text); throws when it does not open.
async function openHandoff(keys, blob) {
  const raw = b64d(String(blob));
  const plain = await ungcm(await gcmKey(keys.key), raw.subarray(0, 12), raw.subarray(12), TE.encode(HANDOFF + keys.mailbox));
  return JSON.parse(TD.decode(plain));
}

// The relays to ask: the address's ?relay=, else the website's list
// (relays.json); null where neither is there (not the website's copy).
async function hostedRelays() {
  const given = new URLSearchParams(location.search).get('relay');
  let list = given ? [given] : null;
  if (!list) {
    const res = await fetch(`${BASE}/relays.json`, { cache: 'no-store', credentials: 'omit' }).catch(() => null);
    list = res && res.ok ? await res.json().catch(() => null) : null;
  }
  return Array.isArray(list) ? list.filter((u) => typeof u === 'string' && safeRelay(u)).map((u) => u.replace(/\/+$/, '')) : null;
}

function showSetup(relays) {
  S.relays = relays;
  $('setup').hidden = false;
  $('setup-code').focus();
}

const WRONG_CODE = 'That code did not work. Check it, or make a new one.';
async function setUp(e) {
  e.preventDefault();
  const say = (text, cls = 'error') => { $('setup-error').textContent = text; $('setup-error').className = cls; };
  const code = handoffCode($('setup-code').value);
  if (!code) return say('A code has ten letters and digits, like ABCDE-FGHJK.');
  if (!S.relays.length) return say('Open the whole address your other device shows, then type the code.');
  say('Checking the code...', '');
  $('setup-go').disabled = true;
  try {
    const secret = await handoffSecret(code);
    let p = null;
    for (const relay of S.relays) { // a relay that answers nothing that opens, or in time, does not end the search
      const keys = await handoffKeys(secret, relay);
      const res = await fetch(`${relay}/h/${keys.mailbox}`, { credentials: 'omit', cache: 'no-store', signal: AbortSignal.timeout(setUp.wait) }).catch(() => null);
      if ((p = res && res.ok ? await res.json().then((got) => openHandoff(keys, got.c)).catch(() => null) : null)) break;
    }
    if (!p || p.v !== 2) return say(WRONG_CODE);
    if (p.a !== appHere()) return say(`That code is for ${B.product} at another address. Make a new one and open the address it shows.`);
    $('setup').hidden = true;
    if (await pairFromLink('tr2', p)) return boot();
    $('setup').hidden = false;
    say('Setup did not finish. Make a new code and try again.');
  } finally {
    $('setup-go').disabled = false;
  }
}
setUp.wait = 8000; // ms for each relay's answer, its body included

// "Add a device". This phone: one button pairs this browser in place and
// approves it, the owner being signed in here already. Another phone scans
// a QR code, then waits for Approve beside its code; a relay that serves the
// app adds the way for a phone that never joins the tailnet. A computer
// types a short code at the website's copy of the app (handoff).
const ownerRoutes = () => (S.me && S.me.owner_routes) || (T.relay ? 'none' : 'all');
async function addDevice(way) {
  const dlg = $('phone');
  if (!dlg.open) dlg.showModal();
  selfState().then((text) => { $('phone-self').textContent = text; });
  pairPhone.out = handoff.out = null;
  $('phone-link').value = ''; // nothing of an earlier opening shows while the bot answers
  $('phone-qr').width = 0;
  const st =await call('GET', '/relay/status').catch(() => ({})); // relayed, the bot may refuse it: owner_routes says
  const routes = ownerRoutes();
  const own = isSecureContext && Boolean(S.me.public_url) && new URL(S.me.public_url, location.href).origin === location.origin;
  const can = { here: routes === 'all' && own && Boolean(st.pair_own), phone: routes === 'all',
    computer: routes === 'handoff' ? Boolean(S.me.handoff) : routes === 'all' && Boolean(st.handoff) };
  Object.assign(addDevice, { st, can });
  Object.entries(can).forEach(([w, ok]) => { $(`way-${w}`).hidden = !ok; });
  $('way-here').textContent = phoneHere() ? 'This phone' : 'This computer';
  $('add-ways').hidden = Object.values(can).filter(Boolean).length < 2;
  showWay([way, phoneHere() && 'here', 'phone', 'computer'].find((w) => w && can[w]) || 'phone');
  clearInterval(addDevice.timer);
  addDevice.timer = setInterval(() => (dlg.open ? listPhones() : clearInterval(addDevice.timer)), 3000);
  listPhones();
}

function showWay(way) {
  for (const w of ['here', 'phone', 'computer']) {
    $(`add-${w}`).hidden = w !== way;
    $(`way-${w}`).setAttribute('aria-pressed', String(w === way));
  }
  if (way === 'computer') handoff();
  else if (!pairPhone.out) pairPhone();
}

async function pairPhone(via) {
  const st = addDevice.st || {};
  $('phone-link').value = '';
  $('phone-qr').width = 0;
  $('phone-here').hidden = true;
  $('phone-scan').hidden = true;
  $('phone-note').textContent = 'One moment...';
  const relayWay = Boolean(st.pair_relay && st.relay_app);
  $('phone-relay').hidden = via === 'relay' || !relayWay;
  if (via !== 'relay' && !addDevice.can.here) {
    $('phone-note').textContent = relayWay ? 'This address does not open on a phone. Use "Phone not on your network" instead.'
      : st.pair_own ? `Open ${B.product} at its address on your own network to set up a phone.`
      : `Setting up a phone needs the signed app, which this copy of ${B.product} does not have.`;
    return;
  }
  try {
    const out = pairPhone.out = await call('POST', '/relay/pair', via === 'relay' ? { via } : {});
    QR.draw($('phone-qr'), out.qr, 4);
    $('phone-link').value = out.link;
    const frag = /#(tr[12])=([A-Za-z0-9_-]+)$/.exec(out.link);
    if (out.origin !== 'relay' && frag) {
      $('phone-here').hidden = false;
      $('phone-here').textContent = phoneHere() ? 'Set up this phone' : 'Set up this browser';
      $('phone-here').onclick = () => { $('phone').close(); pairFromLink(frag[1], frag[2], true); };
      $('phone-scan').hidden = false;
    }
    $('phone-note').textContent = out.origin === 'relay'
      ? `Scan this with the phone's camera. It opens ${B.product} from anywhere; once you tap Approve below it can read and reply, and press buttons only if you allow it. The QR code works once, until ${when(out.expires)}. Never send this link through chat or mail.`
      : `When the other phone shows a six-digit code, tap Approve below if it is the same code. The QR code works once, until ${when(out.expires)}. Never send this link through chat or mail.`;
  } catch (e) {
    $('phone-note').textContent = `Could not start: ${e.message}`;
  }
}

// A computer: the bot makes the code (POST /api/relay/handoff); the address
// to open and the code show here, and the computer that took it waits below.
async function handoff() {
  if (handoff.out && handoff.out.expires * 1000 > Date.now()) return;
  $('handoff-code').textContent = $('handoff-open').textContent = '';
  $('handoff-note').textContent = 'One moment...';
  try {
    const out = handoff.out = await call('POST', '/relay/handoff', {});
    $('handoff-code').textContent = out.code;
    $('handoff-open').textContent = String(out.open || '').replace(/^https:\/\//, '');
    $('handoff-note').textContent = `The code works once, until ${when(out.expires)}. Never send this code through chat or mail.`;
  } catch (e) {
    $('handoff-note').textContent = `Could not start: ${e.message}`;
  }
}

// The computer that waits: the one that took the code shown here (its `pairing`), not yet approved.
function waiting(rows, mine) {
  const d = S.waiting = handoff.out && rows.find((r) => r.pending && r.pairing === handoff.out.pairing && mine(r));
  $('handoff-wait').hidden = !d;
  if (!d) return;
  $('handoff-ask').textContent = `The computer shows a six-digit code. Tap Approve if it is ${spaced(d.code)}.`;
  $('handoff-cards').checked = CARDS.has(d.id);
}

// The devices the bot lists, with Remove and Approve; relayed, Remove, Approve and the
// card choice only for a computer this phone added (`by`): the bot refuses the rest.
const WHERE = { own: '', hosted: ', opened with a code', relay: ', not on your network' };
async function listPhones() {
  const box = $('phone-devices');
  const me = T.relay ? T.rec.device : '';
  const mine = (d) => !me || (d.handoff === true && d.by === me);
  try {
    const rows = await call('GET', '/relay/devices');
    waiting(rows, mine);
    box.replaceChildren(...rows.map((d) => h('li', { 'data-device': d.id },
      h('span', {}, d.pending ? `${d.name}, code ${spaced(d.code)}, waits for approval` : `${d.name}, set up ${when(d.paired_at, true)}`
        + (d.origin === 'own' ? '' : `${WHERE[d.origin] ?? WHERE.relay}${d.bundle_verified ? '' : ', app not checked'}`)),
      d.origin === 'own' || !mine(d) ? null : h('label', {}, h('input', { type: 'checkbox', checked: d.pending ? CARDS.has(d.id) : d.cards_allowed,
        onchange: (e) => cardsFor(d, e.target.checked) }), d.origin === 'hosted' ? 'Allow Send and Create buttons on this computer'
        : 'Allow card buttons on this phone'),
      d.pending && mine(d) ? h('button', { type: 'button', class: 'btn small primary', onclick: () => phoneAct('approve', d) }, 'Approve') : null,
      !mine(d) || d.this_device ? null : h('button', { type: 'button', class: 'btn small plain', onclick: () => phoneAct('revoke', d) }, 'Remove'))));
    if (!rows.length) box.append(h('li', { class: 'empty' }, 'No device is set up yet.'));
  } catch (e) {
    box.replaceChildren(h('li', { class: 'error' }, e.message));
  }
}

// Card buttons on a relay-origin phone are the owner's choice: sent with Approve, or by approving again.
const CARDS = new Set();
const cardsFor = (d, on) => { CARDS[on ? 'add' : 'delete'](d.id); if (!d.pending) phoneAct('approve', d); };

async function phoneAct(verb, d) {
  if (verb === 'revoke' && !confirm(`Remove ${d.name}? It can no longer reach ${B.product} away from home.`)) return;
  const cards = verb === 'approve' ? CARDS.has(d.id) : undefined; // revoke takes the device alone
  try { await call('POST', `/relay/${verb}`, { device: d.id, cards }); } catch (e) { toast(e.message); }
  listPhones();
}

/* -- Settings: which model does each task (docs/llm-lanes.md, 1.1) -- */

// The page opens on one choice, which AI does the work (the switch, `hosted_default`), saved
// at once and alone, so a task set apart or on the owner's own model stays where it is; a
// line says so when there is one. With one AI set up, a line names it instead, and no pick shows. Advanced,
// closed each time the page opens, holds the rest: the presets, the local model's state and
// a row per task: local, hosted or auto (the remote-LLM switches decide), what the task does,
// the model it runs on now and any floor's line, with the values the floor refuses disabled.
// A task that can use both also picks its own, following the pick at the top or set apart
// (Use default follows it again); under any other task a line says what Hosted means there.
// A choice reads Your own model, the task's hosted model by name or Auto. Only the owner's
// own web chat saves.
const ROUTE_WORDS = { local: 'Your own model', hosted: 'Claude or Codex', auto: 'Auto' };
let presetPick = ''; // the preset button pressed since the page was drawn, sent alone on Save
const cap = (t) => (t ? t[0].toUpperCase() + t.slice(1) : t);
const pickIn = (box, m) => { const i = box.querySelector(`input[value="${m}"]`); if (i && !i.disabled) i.checked = true; };
const seg = (data, name, by, now, ok, change) => h('span', { class: 'seg', role: 'radiogroup', 'aria-labelledby': by,
  onchange: change }, (data.hosted_values || []).map((m) => h('label', {}, h('input', { type: 'radio', name,
  value: m, checked: now === m, disabled: !ok(m) }), (data.hosted_names || {})[m] || m)));

function defaultPick(data) {
  const s = data.simple || { choices: [] }, box = $('settings-default'), adv = $('settings-advanced');
  const ready = s.choices.filter((c) => c.ready), one = ready.length === 1 ? ready[0] : null;
  box.dataset.was = data.hosted_default;
  box.replaceChildren(...[h('span', { class: 's-name', id: 'hosted-default-name' }, 'Which AI does the work'),
    !one && seg(data, 'hosted-default', 'hosted-default-name', data.hosted_default,
      (m) => !ready.length || ready.some((c) => c.model === m), (e) => pickAI(e.target.value)),
    h('p', {}, one ? s.line : `${B.assistant} does its work with the AI you pick.`),
    one && one.model !== data.hosted_default && h('button', { type: 'button', class: 'btn small', onclick: () => pickAI(one.model) }, `Use ${one.name}`),
    s.custom && h('p', { class: 's-custom' }, s.custom_line),
    s.custom && h('button', { type: 'button', class: 'btn small',
      onclick: () => { adv.open = true; adv.querySelector('summary').focus(); } }, 'Open Advanced')].filter(Boolean));
}

// A pick saves the switch alone, at once, and the page redraws from the answer.
async function pickAI(model) {
  try {
    renderSettings(await call('POST', '/settings/routing', { hosted_default: model }));
    $('simple-note').textContent = "Saved. The change starts with each task's next run.";
  } catch (e) {
    $('simple-note').textContent = `Not saved: ${e.message}`;
    pickIn($('settings-default'), $('settings-default').dataset.was);
  }
}

// The presets: a button each, the built-ins first, the one in force pressed; "Save current
// as..." keeps the table in force under a name the owner types.
function presetsRow(data) {
  presetPick = '';
  const pick = (p, b) => { presetPick = p.name; $('settings-note').textContent = `Save applies ${p.label}.`;
    b.parentNode.querySelectorAll('button').forEach((x) => x.setAttribute('aria-pressed', String(x === b))); };
  $('settings-presets').replaceChildren(h('span', { class: 's-name' }, 'Presets'),
    h('button', { type: 'button', class: 'btn small', onclick: savePreset }, 'Save current as...'),
    h('span', { class: 'seg ways' }, (data.presets || []).map((p) => h('button', { type: 'button', title: p.note,
      'aria-pressed': String(p.name === data.preset_now), onclick: (e) => pick(p, e.currentTarget) }, p.label))));
}

async function savePreset() {
  const name = (window.prompt('A name for these settings:') || '').trim();
  if (!name) return;
  try {
    renderSettings(await call('POST', '/settings/routing', { preset: { save: name } }));
    $('settings-note').textContent = `Saved as ${name}.`;
  } catch (e) { $('settings-note').textContent = `Not saved: ${e.message}`; }
}

function hostedPick(data, r) {
  const own = h('p', { class: 's-own' });
  const mark = (apart) => own.replaceChildren(apart ? 'Set for this task. ' : 'Follows your pick at the top.',
    apart ? h('button', { type: 'button', class: 'btn small', onclick: () => { own.closest('li').dataset.follow = '1';
      pickIn(own.closest('li'), $('settings-default').dataset.was); mark(false); } }, 'Use default') : '');
  mark(r.hosted_source === 'override');
  return [h('span', { class: 's-hosted' }, h('span', { class: 's-sub', id: `hosted-${r.task}-name` }, 'Hosted model'),
    seg(data, `hosted-${r.task}`, `hosted-${r.task}-name`, r.hosted, (m) => r.hosted_allowed.includes(m),
      (e) => { delete e.currentTarget.closest('li').dataset.follow; mark(true); })), own];
}

// A "?" beside a task's name opens what the task is, in plain words, under the row:
// a tap on a phone, a click on a computer; a second press closes it.
function helpFor(r) {
  if (!r.help) return [null, null];
  const note = h('p', { class: 's-help', id: `help-${r.task}`, hidden: true }, r.help);
  const btn = h('button', { type: 'button', class: 's-help-btn', 'aria-expanded': 'false',
    'aria-controls': note.id, 'aria-label': `What is "${r.label}"?`,
    onclick: () => { note.hidden = !note.hidden; btn.setAttribute('aria-expanded', String(!note.hidden)); } },
  h('span', { 'aria-hidden': 'true' }, '?'));
  return [btn, note];
}

function renderSettings(data) {
  const loc = data.local;
  $('settings-local').textContent = loc.configured ? `Local model ${loc.model}: `
    + `${loc.reachable === false ? 'not reachable' : loc.reachable ? 'reachable' : 'not checked yet'}. ${loc.detail}` : loc.detail;
  $('settings-local').className = loc.reachable === false ? 'error' : '';
  defaultPick(data);
  presetsRow(data);
  $('settings-rows').replaceChildren(...data.rows.map((r) => { const [ask, help] = helpFor(r); return h('li', { 'data-task': r.task,
    'data-follow': r.hosted_source !== 'override' && '1', 'data-was': r.hosted_source, 'data-model': r.hosted },
    h('span', { class: 's-name' }, r.label, ask),
    h('span', { class: 'seg', role: 'radiogroup', 'aria-label': r.label }, data.values.map((v) => h('label', {},
      h('input', { type: 'radio', name: `route-${r.task}`, value: v, checked: r.value === v,
        disabled: !r.allowed.includes(v) }), v === 'hosted' ? cap(r.hosted_name) || ROUTE_WORDS[v]
        : ROUTE_WORDS[v] || v))),
    help,
    (r.hosted_allowed || []).length > 1 ? hostedPick(data, r) : null,
    h('p', {}, r.what),
    r.hosted_note ? h('p', { class: 's-note' }, r.hosted_note) : null,
    h('p', { class: 's-now' }, `Now on ${r.runs_on || r.effective}. ${cap(r.why)}.`),
    r.floor ? h('p', { class: 's-floor' }, r.floor) : null); }));
  routeDrawn = routePicks();
}
// Advanced's choices as they stand, and as the page opened with them or the last answer drew them: apart, a
// pick is not saved yet, and an answer read again leaves the page as it is. An open "?" help stays open over a redraw.
const routePicks = () => JSON.stringify([presetPick, ...[...$('settings-rows').querySelectorAll('input:checked')].map((el) => [el.name, el.value, el.closest('li').dataset.follow])]);
let routeDrawn = '';
function drawRouting(data) {
  if (routeDrawn && routePicks() !== routeDrawn) return;
  const rows = $('settings-rows'), open = [...rows.querySelectorAll('.s-help-btn[aria-expanded="true"]')].map((b) => b.getAttribute('aria-controls'));
  renderSettings(data);
  rows.querySelectorAll('.s-help-btn').forEach((b) => { if (open.includes(b.getAttribute('aria-controls'))) b.click(); });
}

// The AI services set up here (/settings/signin): which one does the work and whether each is signed in. A service that
// signs in from the chat has a button, which asks for the card as saying the words would; the others name the step.
function drawSignins(d) {
  const list = d.models || [];
  $('signins').hidden = !list.length;
  $('signin-rows').replaceChildren(...list.map((m) => h('li', { 'data-model': m.model },
    h('span', { class: 's-name' }, m.name, m.works && list.length > 1 ? h('span', { class: 's-works' }, ' does the work') : null),
    m.action ? h('button', { type: 'button', class: 'btn small primary', onclick: () => { $('settings').close(); statusAction(m.action); } }, m.action.label) : null,
    h('p', { class: m.ok === false ? 's-out' : '' }, m.words),
    m.step ? h('p', { class: 's-step' }, h('code', {}, m.step), h('button', { type: 'button', class: 'btn small', onclick: () => copyText(m.step) }, 'Copy')) : null)));
}

// The private mail threads the owner opened, each with the button of its Home item that takes it back (/settings/opened):
// shown only while there is one, or to say what the last one's button did.
function drawOpened(d, said = '') {
  const list = d.threads || [];
  $('opened').hidden = !list.length && !said;
  $('op-list').replaceChildren(...list.map((t) => h('li', {}, h('span', { class: 's-name' }, t.title),
    h('p', {}, `${t.who ? `${t.who}. ` : ''}${t.at ? `Opened ${new Date(t.at * 1000).toLocaleDateString([], { month: 'short', day: 'numeric' })}.` : ''}`),
    h('button', { type: 'button', class: 'btn small', 'aria-label': `${d.label}: ${t.title}`, onclick: () => keepAgain(t.id) }, d.label))));
  $('op-note').textContent = said;
}
async function keepAgain(id) {
  $('op-list').querySelectorAll('button').forEach((el) => { el.disabled = true; }); // one at a time: each answer is the whole list
  try {
    const got = await call('POST', '/settings/opened', { unshow: id });
    S.homeStale = true;
    drawOpened(got, keepAgain.said = got.said);
  } catch (e) {
    $('op-note').textContent = keepAgain.said = `Not changed: ${e.message}`;
    $('op-list').querySelectorAll('button').forEach((el) => { el.disabled = false; });
  }
  $('settings-back').focus({ preventScroll: true }); // the button is gone, or was off for a moment
}

// The light looked again and found a change, so Settings > Models, where it is open, reads the sign-ins again.
function signinsAgain() {
  const box = $('settings');
  if (!box.open || box.dataset.page !== 'routing' || !((S.me && S.me.settings) || []).includes('signin')) return;
  const run = settingsPage.run;
  call('GET', '/settings/signin').then((d) => {
    if (settingsPage.run !== run) return;
    const at = document.activeElement;
    drawSignins(d);
    settingsFocus(at);
  }, () => {});
}

// The sections the bot serves: the routing table, and the notification switches where push works.
const settingsShown = () => {
  const pages = (S.me && S.me.settings) || [];
  return { notify: pages.includes('notify') && Boolean(S.me.push), routing: pages.includes('routing'), home: pages.includes('home'), passkey: pages.includes('passkey') };
};

/* -- Settings: the menu and its pages ------------------------------- */

// The top bar's Settings button opens a menu of what this browser can change:
// Notifications where the bot pushes, Devices where adding one works from here,
// Models where the bot serves the table and the copy is the owner's own, and the
// tour; under them, how this browser reaches Tacitus now. A page opens in place
// with Back, and Escape on a page goes back to the menu; Devices and the tour
// are dialogs of their own, so the menu closes for them.
const PAGES = { menu: ['settings-menu', 'Settings'], notify: ['notify-settings', 'Notifications'],
  routing: ['routing-settings', 'Models'], home: ['home-settings', 'Home'], transcripts: ['transcript-settings', 'Meeting transcripts'],
  week: ['week-settings', 'This week'], closed: ['closed-settings', 'Closed without asking'] };

// Settings, "Passkey for Send": shown where the Graph gate holds the mail
// sign-in. A tap makes a passkey on this device; the owner installs its
// public half for the gate with one command, and the row says which.
function passkeyRow(d) {
  $('passkey-row').hidden = !d.gate;
  // Where the passkeys were made (the host alone), as the bot remembers it: the gate says it anew at each send.
  const hosts = [...new Set((d.origins || []).map(hostOf))], here = (d.origins || []).includes(location.origin);
  const at = hosts.length ? ` Made at ${hosts.join(', ')}${here ? '' : `; this is ${location.host}`}.` : '';
  $('passkey-detail').textContent = d.unusable
    ? `Not working: the passkey file on your computer cannot be used, so Send can be refused. To see what to do, run there: ${d.status_command}`
    : d.pending
    ? `Made on this address, code ${d.pending.code}. To turn it on, run on your computer: ${d.command} (check that it shows the same code).`
    : d.passkeys ? `On: a send asks this device to confirm it is you (${d.passkeys} installed).${at} Tap to add this device.`
      : 'Off. Tap to make one on this device: each send then asks for your face, finger or device code.';
}

async function passkeyMake() {
  try {
    const d = await call('GET', '/settings/passkey');
    if (d.unusable) { passkeyRow(d); return; } // a new passkey cannot be turned on until the file is mended
    const made = await navigator.credentials.create({ publicKey: {
      challenge: unB64u(d.challenge), rp: { id: location.hostname, name: B.product },
      user: { id: unB64u(d.user.id), name: d.user.name, displayName: d.user.name },
      pubKeyCredParams: [{ type: 'public-key', alg: -7 }], timeout: 120000,
      authenticatorSelection: { userVerification: 'required', residentKey: 'preferred' } } });
    passkeyRow(await call('POST', '/settings/passkey', { id: b64u(made.rawId), alg: made.response.getPublicKeyAlgorithm(),
      public_key: b64u(made.response.getPublicKey()), client_data_json: b64u(made.response.clientDataJSON), rp_id: location.hostname }));
  } catch (e) { $('passkey-detail').textContent = `No passkey was made: ${e.message}`; }
}

function openSettings(page = 'menu') {
  if (!$('settings').open) $('settings').showModal();
  settingsPage(page);
}

// Resolves once the page's rows are read and drawn. `again`: the page is drawn again where it is (settingsAgain), and
// what is not saved stays: drawRouting and skyTyped look for it as the answer comes, and `call` gives a read that a save
// overtook the save's answer. Only the last call draws or says that its read failed.
async function settingsPage(page, again = false) {
  const from = $('settings').dataset.page, run = (settingsPage.run = (settingsPage.run || 0) + 1);
  const draw = (f) => (d) => {
    if (settingsPage.run !== run) return;
    const y = $('settings').scrollTop, at = document.activeElement;
    f(d);
    if (again) { $('settings').scrollTop = y; settingsFocus(at); } // the browser may move the scroll as it lays out the new rows
  };
  const failed = (id, what = 'the settings') => (e) => { if (settingsPage.run === run) $(id).textContent = `Could not read ${what}: ${e.message}`; };
  for (const [name, [id]] of Object.entries(PAGES)) $(id).hidden = name !== page;
  $('settings-title').textContent = PAGES[page][1];
  $('settings-back').hidden = page === 'menu';
  $('settings').dataset.page = page;
  if (!again) $('settings').scrollTop = 0;
  if (page === 'menu') {
    connLine();
    for (const k of ['debug', 'quick']) if (!$(`${k}-row`).hidden) call('GET', `/settings/${k}`).then((d) => { $(k).checked = d.on === true; }, () => {});
    if (!$('details-row').hidden) loadShowDetails().catch(() => {});
    if (from && from !== 'menu') $(`go-${from}`).focus(); // back where Back came from
    return;
  }
  if (!again) $('settings-back').focus();
  if (page === 'notify') {
    $('notify-note').textContent = '';
    notifyState();
    listSubs();
    if (!$('notify-kinds').hidden) {
      await call('GET', '/settings/notify').then(draw(renderNotify), failed('notify-note'));
    }
    return;
  }
  if (page === 'home') {
    $('home-note').textContent = '';
    const reads = [
      call('GET', '/settings/home').then(draw(renderHomeSettings), failed('home-note')),
      call('GET', '/settings/sky').then(draw(again ? skyAgain : renderSky), () => { if (!again && settingsPage.run === run) $('sky-rows').hidden = true; })]; // a bot without the sky has no page
    const tidy = ((S.me && S.me.settings) || []).includes('tidy'); // the owner's own copy
    if (!again || !tidy) $('tidy-rows').hidden = true;
    if (tidy) reads.push(call('GET', '/settings/tidy').then(draw(renderTidy), () => {}));
    await Promise.all(reads);
    return;
  }
  if (page === 'week') { // This week: the measured facts Today no longer says, each a line; only reads
    $('week-note').textContent = '';
    $('week-rows').replaceChildren();
    await call('GET', '/settings/week').then(draw((d) => {
      const all = [...(d.lines || []), ...(d.patterns || [])];
      $('week-rows').replaceChildren(...all.map((t) => h('li', {}, t)));
      if (!all.length) $('week-note').textContent = 'Nothing to report yet this week.';
    }), failed('week-note', 'this week'));
    return;
  }
  if (page === 'closed') {
    $('cl-note').textContent = '';
    $('cl-list').replaceChildren(); $('cl-kinds').replaceChildren();
    await call('GET', '/settings/closed').then(draw(renderClosed), failed('cl-note', 'the list'));
    return;
  }
  if (page === 'transcripts') {
    $('tr-note').textContent = '';
    await call('GET', '/settings/transcripts').then(draw(renderTranscripts), failed('tr-note'));
    return;
  }
  if (!again) { $('settings-note').textContent = ''; $('settings-advanced').open = false; routeDrawn = routePicks(); }
  $('simple-note').textContent = '';
  const reads = [call('GET', '/settings/routing').then(draw(drawRouting)).catch(failed('simple-note'))];
  if (((S.me && S.me.settings) || []).includes('signin')) {
    reads.push(call('GET', '/settings/signin').then(draw(drawSignins), () => { if (settingsPage.run === run) $('signins').hidden = true; }));
  }
  if (!again) { $('opened').hidden = true; $('op-list').replaceChildren(); keepAgain.said = ''; }
  if (((S.me && S.me.settings) || []).includes('opened')) {
    reads.push(call('GET', '/settings/opened').then(draw((d) => drawOpened(d, keepAgain.said)), (e) => {
      if (settingsPage.run === run) $('opened').hidden = e.status === 403; // a device that may not press the button
      failed('op-note', 'the list')(e);
    }));
  }
  await Promise.all(reads);
}

// The menu's last line, and the status light's while the stream is not open: how this browser reaches
// Tacitus now, the live dot (or the light that carries it) in words.
function connWords() {
  const dot = $('live').classList;
  const how = T.relay ? `away from home, through ${new URL(T.rec.relay).host}` : 'on your own network';
  const since = new Date(S.downAt).toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' });
  return dot.contains('off') ? `Not connected since ${since}. Trying again ${how}.`
    : dot.contains('wait') ? `${S.downAt ? 'Reconnecting' : 'Connecting'} ${how}...` : `Connected ${how}.`;
}
function connLine() {
  $('settings-conn').textContent = connWords();
  const own = awayHere(); // the relay on the bot's own origin: the way to the other path
  $('settings-direct').hidden = !own;
  $('settings-direct').textContent = own && PATH.status === 401 ? 'Sign in on my own network' : 'Try my own network';
}

function settingsMenu() {
  $('open-settings').addEventListener('click', () => openSettings());
  $('settings-back').addEventListener('click', () => settingsPage('menu'));
  $('go-notify').addEventListener('click', () => settingsPage('notify'));
  $('go-routing').addEventListener('click', () => settingsPage('routing'));
  $('go-home').addEventListener('click', () => settingsPage('home'));
  $('go-transcripts').addEventListener('click', () => settingsPage('transcripts'));
  $('go-week').addEventListener('click', () => settingsPage('week'));
  $('go-closed').addEventListener('click', () => settingsPage('closed'));
  $('tr-go').addEventListener('click', addFolder);
  $('tr-rows').addEventListener('change', ({ target: t }) => { if (t.name === 'auto' && t.checked) saveTranscripts({ auto: t.value === 'auto' }); });
  $('home-rows').addEventListener('change', saveHomeSettings);
  $('tidy-rows').addEventListener('change', ({ target: t }) => { if (t.checked) { $('tidy-note').textContent = ''; saveTidy(t.value); } });
  $('sky-rows').addEventListener('change', ({ target: t }) => { if (t.type === 'checkbox' || t.checked) saveSky({ [t.name]: t.type === 'checkbox' ? t.checked : t.value }); });
  $('sky-save').addEventListener('click', skyPlace);
  $('sky-allow').addEventListener('click', () => located((c) => sendPlace(c).then(() => call('GET', '/settings/sky').then((d) => renderSky(d, false)), (e) => toast(`Not saved: ${e.message}`))));
  // Enter in a field never submits the dialog's form, which would close Settings; in the home place it saves the place.
  $('settings').addEventListener('keydown', (e) => { if (e.key === 'Enter' && e.target.tagName === 'INPUT') { e.preventDefault(); if (e.target.closest('#sky-place')) skyPlace(); if (e.target.id === 'tr-path') addFolder(); } });
  $('sky-here').addEventListener('click', () => located((c) => { $('sky-lat').value = c.latitude.toFixed(3); $('sky-lon').value = c.longitude.toFixed(3); }));
  $('settings').addEventListener('cancel', (e) => {
    if ($('settings').dataset.page !== 'menu') { e.preventDefault(); settingsPage('menu'); }
  });
  $('pair-phone').addEventListener('click', () => { $('settings').close(); addDevice(); });
  $('pair-once-open').addEventListener('click', () => { $('settings').close(); pairOnce(); });
  // The link leaves the page with the dialog: no copy of a live code stays in a field.
  $('pair-once').addEventListener('close', () => { $('once-link').value = ''; $('once-qr').width = 0; $('once-note').textContent = ''; });
  $('paired-open').addEventListener('click', () => { $('settings').close(); pairedList(); });
  $('tour-again').addEventListener('click', () => { $('settings').close(); welcome(0); });
  $('passkey-row').addEventListener('click', passkeyMake);
  $('settings-save').addEventListener('click', saveSettings);
  $('notify-rows').addEventListener('change', saveNotify);
  $('debug').addEventListener('change', (e) => saveSwitch(e));
  $('quick').addEventListener('change', (e) => saveSwitch(e, 'quick', 'Quick answers'));
  $('show-details').addEventListener('change', saveShowDetails);
}

// Advanced's Save sends the values and a task's own hosted model only where it changed
// ('default' when the task follows the pick at the top again); the pick saves on its own.
async function saveSettings() {
  const tasks = {}, hosted = {}, body = { tasks };
  for (const el of $('settings-rows').querySelectorAll('input:checked:not(:disabled)')) {
    const li = el.closest('li'), apart = li.dataset.was === 'override';
    if (!el.name.startsWith('hosted-')) tasks[li.dataset.task] = el.value;
    else if (li.dataset.follow) { if (apart) hosted[li.dataset.task] = 'default'; }
    else if (!apart || el.value !== li.dataset.model) hosted[li.dataset.task] = el.value;
  }
  if (Object.keys(hosted).length) body.hosted = hosted;
  $('settings-save').disabled = true;
  try {
    const out = await call('POST', '/settings/routing', presetPick ? { preset: presetPick } : body);
    renderSettings(out);
    $('settings-note').textContent = ['Saved. Each task uses its model from its next run.', ...(out.notes || [])].join(' ');
  } catch (e) {
    $('settings-note').textContent = `Not saved: ${e.message}`;
  } finally {
    $('settings-save').disabled = false;
  }
}

/* -- Settings: notifications (docs/webchat.md, Notifications) ------- */

// Three switches and the quiet-hours choice: the web block's notify_push, which the bot
// writes. Each change saves at once and the section redraws from the answer; a refusal
// stays on screen and the section shows what is saved.
function renderNotify(data) {
  for (const el of $('notify-rows').querySelectorAll('input')) {
    el.checked = el.type === 'radio' ? data.quiet === el.value : data[el.name] === true;
  }
}

async function saveNotify(e) {
  const el = e.target;
  if (!el.name || (el.type === 'radio' && !el.checked)) return;
  const inputs = [...$('notify-rows').querySelectorAll('input')];
  inputs.forEach((i) => { i.disabled = true; }); // one save at a time: each answer is the whole section
  $('notify-note').textContent = '';
  try {
    renderNotify(await call('POST', '/settings/notify', { [el.name]: el.type === 'radio' ? el.value : el.checked }));
    $('notify-note').textContent = 'Saved.';
  } catch (err) {
    $('notify-note').textContent = `Not saved: ${err.message}`;
    await call('GET', '/settings/notify').then(renderNotify, () => {});
  } finally {
    inputs.forEach((i) => { i.disabled = false; });
  }
}

// The watched transcript folders (docs/transcripts.md, Settings): the folders named so far, each with its problem in plain
// words and Remove; a field adds one; the choice says whether a new transcript is asked about or imported at once. Each
// change is one save, which the bot's own process applies as the owner's (transcript_watch.WebSettings).
function renderTranscripts(d) {
  const list = d.folders || [];
  $('tr-list').replaceChildren(...list.map((f) => h('li', {}, h('span', { class: 'tr-path' }, f.path),
    h('button', { type: 'button', class: 'btn small plain', 'aria-label': `Stop watching ${f.path}`, onclick: () => saveTranscripts({ remove: f.path }) }, 'Remove'),
    f.problem ? h('p', { class: 'tr-problem' }, f.problem) : null)), ...(list.length ? [] : [h('li', { class: 'tr-none' }, 'No folder yet.')]));
  $('tr-path').disabled = $('tr-go').disabled = list.length >= (d.max || 10);
  $('tr-rows').querySelectorAll('input[name="auto"]').forEach((el) => { el.checked = (d.auto_import ? 'auto' : 'ask') === el.value; });
}
const addFolder = () => { const path = $('tr-path').value.trim(); if (path) saveTranscripts({ add: path }); else $('tr-path').focus(); };
async function saveTranscripts(body) {
  const ctl = [...$('transcript-settings').querySelectorAll('input, button')];
  ctl.forEach((el) => { el.disabled = true; }); // one save at a time: each answer is the whole row
  $('tr-note').textContent = '';
  let got = null;
  try {
    got = await call('POST', '/settings/transcripts', body);
    if (body.add) $('tr-path').value = '';
    $('tr-note').textContent = 'Saved.';
  } catch (e) {
    $('tr-note').textContent = `Not saved: ${e.message}`;
    got = await call('GET', '/settings/transcripts').catch(() => null);
  } finally { ctl.forEach((el) => { el.disabled = false; }); }
  if (got) renderTranscripts(got);
}

// Closed without asking (closed_unasked_page.py): one list of what was closed without a card in the last 30 days, the ones
// that still stand first with Not done, then each kind of evidence with what it does now, what it still needs and the
// owner's choice for it. Each change is one save the bot's own process applies as the owner's; through the relay the
// page only reads, and says so.
const HANDS = [['ask', 'Ask me'], ['quiet', 'Close quietly'], ['auto', 'Let my record decide']];
let closedShown = null; // the last answer drawn: what the bot holds, as far as this page knows
function renderClosed(d) {
  closedShown = d;
  const list = d.closes || [], kinds = d.signals || [], own = !T.relay;
  const day = (at) => new Date(at * 1000).toLocaleDateString([], { month: 'short', day: 'numeric' });
  $('cl-list').replaceChildren(...list.map((c) => h('li', {}, h('span', { class: 'cl-title' }, c.title),
    c.undo && own ? h('button', { type: 'button', class: 'btn small plain', 'aria-label': `Not done: ${c.title}`, onclick: () => saveClosed({ undo: c.id }) }, 'Not done') : null,
    h('p', {}, `${day(c.at)}. ${c.why}. ${c.state}.`))),
  ...(d.more ? [h('li', { class: 'cl-none' }, `And ${d.more} older ones.`)] : []),
  ...(list.length ? [] : [h('li', { class: 'cl-none' }, `Nothing was closed without asking in the last ${d.days || 30} days. When ${B.assistant} takes an item off your list by itself, it shows here with Not done.`)]));
  $('cl-kinds').replaceChildren(...kinds.map((s, i) => h('li', {}, h('span', { class: 's-name', id: `cl-kind-${i}` }, s.name), h('span', { class: 'cl-now' }, s.now),
    h('span', { class: 'seg', role: 'radiogroup', 'aria-labelledby': `cl-kind-${i}` }, ...HANDS.map(([v, words]) => h('label', {},
      h('input', { type: 'radio', name: `cl-hand-${i}`, value: v, checked: s.hand === v, disabled: !own, onchange: () => saveClosed({ signal: s.signal, hand: v }) }), ` ${words}`))),
    ...s.lines.map((t) => h('p', {}, t)))),
  ...(kinds.length ? [] : [h('li', { class: 'cl-none' }, `No kind of evidence has a record yet, so ${B.assistant} asks you before it closes anything. Each Done or Not done you answer on a card builds the record.`)]));
  if (!own) $('cl-note').textContent = `To change these, open ${B.product} on your own network.`;
  else if (d.on === false) $('cl-note').textContent = `Closing without asking is turned off on this computer, so ${B.assistant} asks every time.`;
}
async function saveClosed(body) {
  const ctl = [...$('closed-settings').querySelectorAll('input, button')], group = document.activeElement?.name;
  ctl.forEach((el) => { el.disabled = true; }); // one save at a time: each answer is the whole page
  $('cl-note').textContent = '';
  let got = null, said = '';
  try {
    got = await call('POST', '/settings/closed', body);
    said = got.said || 'Saved.';
    if (body.undo) S.homeStale = true;
  } catch (e) {
    said = `Not saved: ${e.message}`;
    got = await call('GET', '/settings/closed').catch(() => null);
  }
  // Neither the save nor the read after it answered: the last answer drawn again, so no choice shows that was not saved.
  if (got || closedShown) renderClosed(got || closedShown); else ctl.forEach((el) => { el.disabled = false; });
  (group && $('cl-kinds').querySelector(`[name="${group}"]:checked`) || $('settings-back')).focus(); // the redraw took the focus: back on the choice, or on Back
  $('cl-note').textContent = said;
}

// Home's page: where the briefing goes and where you answer, each saved on change (the web block's `home`).
const renderHomeSettings = (data) => $('home-rows').querySelectorAll('input').forEach((el) => { el.checked = data[el.name] === el.value; });
async function saveHomeSettings(e) {
  const el = e.target, inputs = [...$('home-rows').querySelectorAll('input')];
  if (!el.checked) return;
  inputs.forEach((i) => { i.disabled = true; });
  try {
    const out = await call('POST', '/settings/home', { [el.name]: el.value });
    renderHomeSettings(out);
    $('home-note').textContent = 'Saved.';
    S.homeStale = true;
  } catch (err) {
    $('home-note').textContent = `Not saved: ${err.message}`;
    await call('GET', '/settings/home').then(renderHomeSettings, () => {});
  } finally { inputs.forEach((i) => { i.disabled = false; }); }
}

// The scratch-file tidy's switch on Home's page: Report, On or Off, saved on change by the bot as the owner's.
function renderTidy(d) {
  $('tidy-rows').hidden = false;
  $('tidy-rows').querySelectorAll('input').forEach((el) => { el.checked = d.mode === el.value; });
  $('tidy-last').textContent = d.last ? `Last run, ${new Date(d.last.at * 1000).toLocaleDateString()}: ${d.last.files} ${d.last.mode === 'apply' ? 'removed' : 'could go'}.` : '';
}
const saveTidy = (mode) => call('POST', '/settings/tidy', { mode }).then((d) => { renderTidy(d); $('tidy-note').textContent = 'Saved.'; },
  (e) => { $('tidy-note').textContent = `Not saved: ${e.message}`; call('GET', '/settings/tidy').then(renderTidy, () => {}); });

// The sky's part of Home's page (docs/webchat.md, The sky): a choice saves on change, the place on Save; the location
// button only fills the boxes. A save's answer leaves the boxes alone: the owner may already be typing in them.
function renderSky(d, boxes = true) {
  $('sky-rows').hidden = false;
  const pick = (c) => h('label', {}, h('input', { type: 'radio', name: 'scenery', value: c.id }), ` ${c.name}`), groups = (d.sceneries || []).filter((c) => c.group);
  if (d.sceneries) { $('sky-sceneries').replaceChildren(...[{ id: 'match', name: 'Match my place' }, ...d.sceneries.filter((c) => !c.group)].map(pick)); $('sky-cities').replaceChildren(...groups.map(pick)); }
  $('sky-group').textContent = (groups[0] || {}).group || ''; $('sky-group').hidden = $('sky-cities').hidden = !groups.length;
  $('sky-rows').querySelectorAll('[name]').forEach((el) => { el.checked = el.type === 'checkbox' ? d[el.name] === true : d[el.name] === el.value; });
  skyBoxes().forEach((el) => { el.defaultValue = (d.place || {})[el.id.slice(4)] ?? ''; if (boxes) el.value = el.defaultValue; });
  $('sky-note').textContent = d.note || '';
  $('sky-matched').textContent = d.matched || '';
  geoState().then((g) => { // the tap that lets Tacitus follow this device, unless the browser says it may already, or never
    $('sky-allow').hidden = !d.follow || !navigator.geolocation || g === 'granted' || g === 'denied';
    $('sky-following').textContent = [d.following, d.follow && g === 'denied' ? `This browser does not let ${B.product} know where this device is; you can allow it in its settings for this site.` : ''].filter(Boolean).join(' ');
  });
}
const skyBoxes = () => ['name', 'lat', 'lon'].map((k) => $(`sky-${k}`)); // each with the saved value as its default
const skyTyped = () => skyBoxes().some((el) => el.value !== el.defaultValue || el === document.activeElement);
function skyAgain(d) { // a page read again: what a save made meanwhile said of itself stays
  const said = $('sky-note').textContent;
  renderSky(d, !skyTyped());
  if (/^(Saved|Not saved)/.test(said)) $('sky-note').textContent = said;
}
const skyPlace = () => saveSky({ place: { name: $('sky-name').value, lat: $('sky-lat').value, lon: $('sky-lon').value } });
async function saveSky(body) {
  $('sky-note').textContent = ''; // "Saved." is this save's word, never the last one's
  try { renderSky(await call('POST', '/settings/sky', body), false); $('sky-note').textContent = 'Saved.'; S.homeStale = true; } catch (err) {
    $('sky-note').textContent = `Not saved: ${err.message}`;
  }
}

// Debug mode (docs/webchat.md): saved at once; the bot's `channel` event then shows or hides its place on every open app.
// Answer done, cancel and try again at once (quick answers) saves the same way.
async function saveSwitch(e, page = 'debug', what = 'Debug mode') {
  const box = e.target;
  box.disabled = true;
  try { box.checked = (await call('POST', `/settings/${page}`, { on: box.checked })).on === true; } catch (err) {
    box.checked = !box.checked;
    $('settings-conn').textContent = `${what} not saved: ${err.message}`;
  } finally { box.disabled = false; }
}

// Show agent and model details (docs/webchat.md): the bot keeps the setting; a change draws the open thread again.
// A bot that serves no such page leaves every reply whole.
async function loadShowDetails() {
  const on = (await call('GET', '/settings/details')).on === true;
  $('show-details').checked = on;
  if (on !== S.showDetails) { S.showDetails = on; if (inThread()) renderThread(); else if (S.placed) drawRows(); }
}

async function saveShowDetails(e) {
  const box = e.target;
  box.disabled = true;
  try {
    S.showDetails = (await call('POST', '/settings/details', { on: box.checked })).on === true;
    box.checked = S.showDetails;
    if (inThread()) renderThread(); else if (S.placed) drawRows();
  } catch (err) {
    box.checked = !box.checked;
    $('settings-conn').textContent = `Not saved: ${err.message}`;
  } finally { box.disabled = false; }
}

/* -- The status light (docs/webchat.md, Status light) --------------- */

// The bot's answer to "is everything working": a light in the top bar with a shape and words as well as a
// colour, its words in a tooltip under a mouse or the keyboard, and a sheet a tap opens: each condition in plain
// words with what to do, its details on the owner's own network, and the history of two weeks (each condition's
// start, changes and end, and the system's reports), with a quiet mark on the light for what came and went since
// the sheet was last open. The `light` event redraws it on every device; while the app is not connected the light
// says it does not know.
const STATUS = 'status'; // the sheet's route (#/status), which the light's notification opens
const MARK = (y1, y2, dot) => [['path', { d: `M12 ${y1}v${y2 - y1}`, class: 'mark' }], ['circle', { cx: 12, cy: dot, r: 0.5, class: 'mark' }]];
const LIGHT_SHAPES = {
  ok: [['circle', { cx: 12, cy: 12, r: 8, class: 'ring' }], ['path', { d: 'M8.6 12.3l2.3 2.3 4.5-4.8', class: 'ink' }]],
  warn: [['path', { d: 'M12 3.6l9.4 16.4H2.6z', class: 'fill' }], ...MARK(9.6, 14, 17.1)],
  problem: [['circle', { cx: 12, cy: 12, r: 9, class: 'fill' }], ...MARK(7.2, 12.8, 16.5)],
  unknown: [['circle', { cx: 12, cy: 12, r: 8, class: 'ring dash' }]],
  info: [['circle', { cx: 12, cy: 12, r: 4, class: 'fill' }]], // a report in the history: it tells, it does not warn
};

function lightIcon(level) {
  const svg = document.createElementNS($('search-open').querySelector('svg').namespaceURI, 'svg'); // the page's own icons' namespace
  [['viewBox', '0 0 24 24'], ['aria-hidden', 'true']].forEach(([k, v]) => svg.setAttribute(k, v));
  for (const [tag, attrs] of LIGHT_SHAPES[level] || LIGHT_SHAPES.unknown) {
    const el = svg.appendChild(document.createElementNS(svg.namespaceURI, tag));
    Object.entries(attrs).forEach(([k, v]) => el.setAttribute(k, String(v)));
  }
  return svg;
}

const lightLevel = () => (!S.light || $('live').classList.contains('off') ? 'unknown' : S.light.level);
const lightLine = () => (lightLevel() === 'unknown' ? `Not connected, so ${B.product} cannot say` : S.light.line);
const badge = (level) => h('span', { class: `lv lv-${level}` }, lightIcon(level));

async function loadLight() {
  if (!S.me || !S.me.light) return; // a bot from before the light has none
  try { // an answer older than the summary a `light` event brought meanwhile is left
    const got = await call('GET', '/status');
    if (!S.light || !(got.as_of < S.light.as_of)) S.light = got;
  } catch (e) { if (e.status === 404) S.light = null; }
  drawLight();
}

// The light carries the connection too: the dot beside it leaves while it shows, it pulses while the
// stream opens again, and turns to the dashed ring once the stream has been down past the dot's grace.
function drawLight() {
  const level = lightLevel(), line = lightLine(), conds = (S.light && S.light.conditions) || [];
  const away = level === 'unknown' || $('live').classList.contains('wait'), news = (S.light && S.light.news) || 0;
  $('live').classList.toggle('folded', Boolean(S.light));
  for (const id of ['light-nav']) {
    const b = $(id);
    b.hidden = !S.light;
    b.className = `icon light-btn lv-${level}${away && level !== 'unknown' ? ' wait' : ''}${news ? ' news' : ''}`;
    b.replaceChildren(lightIcon(level));
    b.setAttribute('aria-label', `Status: ${line}${away && level !== 'unknown' ? `. ${connWords()}` : ''}${news ? `. ${news} new in the history` : ''}`);
  }
  // One condition: its sentence under its name; more: a name each, the first four.
  const rows = () => (level === 'unknown' || !conds.length ? [] : conds.length === 1 ? [h('p', {}, conds[0].line)]
    : [...conds.slice(0, 4).map((c) => h('span', {}, badge(c.level), c.title)),
      ...(conds.length > 4 ? [h('span', {}, `and ${conds.length - 4} more`)] : [])]);
  const hint = away ? connWords() : 'Click for the details.';
  document.querySelectorAll('.light-tip').forEach((tip) => tip.replaceChildren(h('strong', {}, line), ...rows(),
    h('span', { class: 's-key' }, hint)));
  if ($('status').open) drawStatus();
}

async function openStatus() {
  if (!$('status').open) $('status').showModal();
  drawStatus.hist = ''; // its "still so" lines read the clock again
  drawStatus();
  seenHere(STATUS).catch(() => {}); // its notification is done with here and on the owner's other devices
  if (S.light && S.light.news) { // the history's quiet mark goes once the sheet is open
    try { S.light = { ...(await call('POST', '/status/seen', {})), details: S.light.details }; drawLight(); return; } catch { /* the read below */ }
  }
  await loadLight();
}

const lasted = (s) => { const [n, unit] = s < 3600 ? [Math.max(1, Math.round(s / 60)), 'minute'] : s < 172800 ? [Math.round(s / 3600), 'hour'] : [Math.round(s / 86400), 'day'];
  return `${n} ${unit}${n === 1 ? '' : 's'}`; };
// An entry's times and end in plain words: since when and still so, how long it lasted and how it ended, or a report's time.
// An entry's times as one true sequence: since when, each time it cleared and came back (`cleared`, the server's record of
// each return; a record from before it says the return alone), then still so, or how long it lasted and that it cleared.
function histWhen(e) {
  if (e.how === 'event') return when(e.until);
  const backs = (e.changes || []).filter((x) => x.what === 'back');
  const gap = (x) => (x.cleared ? `cleared at ${when(x.cleared)} and came back at ${when(x.at)}` : `cleared and came back at ${when(x.at)}`);
  const gaps = !backs.length ? '' : backs.length > 2
    ? ` It cleared and came back ${backs.length} times; the last time it ${gap(backs[backs.length - 1])}.`
    : ` It ${backs.map(gap).join(', then ')}.`;
  if (!e.until) return `Since ${when(e.since)}.${gaps} Still so after ${lasted(Date.now() / 1000 - e.since)}.`;
  if (e.how === 'read') return `${when(e.since)}. You marked it seen ${when(e.until)}.`;
  return `${e.since ? `${when(e.since)} to ${when(e.until)}, ${lasted(e.until - e.since)}` : when(e.until)}.${gaps} It cleared${backs.length ? ' again' : ''}.`;
}
const changeWords = (x) => `${when(x.at)}: changed to ${x.title}`; // a return is in the entry's own line (histWhen)

function histItem(e, wasOpen) {
  const li = h('li', { class: `hist${e.until ? ' past' : ''}`, 'data-key': e.key }, badge(e.level),
    h('div', {}, h('strong', {}, e.title), h('p', { class: 's-key' }, histWhen(e)), e.how === 'event' && e.line ? h('p', {}, e.line) : null,
      ...(e.changes || []).filter((x) => x.what !== 'back').slice(-3).map((x) => h('p', { class: 's-key' }, changeWords(x)))));
  if (e.details && S.light.details) {
    const d = h('details', { 'data-id': e.key }, h('summary', {}, 'Details'), h('div', { class: 'cond-more' }));
    d.addEventListener('toggle', () => { if (d.open) loadDetails({ id: e.key }, d); });
    d.open = wasOpen;
    li.lastChild.append(d);
  }
  return li;
}

function drawStatus() {
  const level = lightLevel(), conds = (S.light && S.light.conditions) || [], hist = (S.light && S.light.history) || [];
  const openIds = new Set([...$('status').querySelectorAll('details[open]')].map((d) => d.dataset.id));
  const away = level === 'unknown' || $('live').classList.contains('wait');
  $('status-head').replaceChildren(badge(level), h('strong', {}, level === 'ok' ? 'Everything is working.' : lightLine()),
    ...(away ? [h('span', { class: 's-key' }, connWords())] : []),
    ...(S.light && level !== 'unknown' ? [h('span', { class: 's-key' }, `Checked ${when(S.light.as_of)}`)] : []));
  $('status-list').replaceChildren(...(level === 'unknown' ? [] : conds.map((c) => condBlock(c, openIds.has(c.id)))));
  $('status-off').hidden = !conds.length || !S.light || S.light.details !== false;
  const own = awayHere(); // the way back to the owner's network, where the sheet says its details are away
  $('status-direct-row').hidden = !own;
  $('status-direct').textContent = own && PATH.status === 401 ? 'Sign in on my own network' : 'Try my own network';
  if (!own) $('status-direct-note').textContent = '';
  $('status-history').hidden = !hist.length;
  // Drawn again only when an entry changed: a late answer never takes an entry from under a press or a scroll.
  const sig = JSON.stringify([hist.map((e) => [e.key, e.until, e.level, (e.changes || []).length]), S.light && S.light.details]);
  if (sig !== drawStatus.hist) { drawStatus.hist = sig; $('status-history-list').replaceChildren(...hist.map((e) => histItem(e, openIds.has(e.key)))); }
  const room = S.channels.find((c) => c.diagnostic && !c.hidden && !c.archived); // debug mode: the log of every report
  $('status-health').hidden = !room;
  $('status-health').onclick = () => { $('status').close(); goTo(hashFor(room.id)); };
}

function condBlock(c, wasOpen) {
  const times = [c.since && `Since ${when(c.since)}`, c.until && `Until ${when(c.until)}`].filter(Boolean).join('. ');
  // Got it and a settings button are drawn only where a notice may be marked read and a setting changed (the owner's
  // own network). Elsewhere the card takes the bot's words for that place (`todo_away`): it names no button it lacks.
  const todo = (!S.light.details && c.todo_away) || c.todo;
  const box = h('section', { class: 'cond', 'data-level': c.level, 'data-id': c.id },
    h('h3', {}, badge(c.level), c.title), h('p', {}, c.line), times && h('p', { class: 's-key' }, times),
    todo && h('p', { class: 'cond-todo' }, todo));
  const acts = h('div', { class: 'cond-acts' });
  const a = c.action;
  if (a && (a.say || (a.settings && S.light.details && !$(`go-${a.settings}`)?.hidden))) {
    acts.append(h('button', { type: 'button', class: 'btn small primary', onclick: () => statusAction(a) }, a.label));
  }
  if (c.read && S.light.details) acts.append(h('button', { type: 'button', class: 'btn small', onclick: (e) => markRead(c, e.target) }, 'Got it'));
  if (acts.children.length) box.append(acts);
  if (S.light.details) {
    const d = h('details', { 'data-id': c.id }, h('summary', {}, 'Details'), h('div', { class: 'cond-more' }));
    d.addEventListener('toggle', () => { if (d.open) loadDetails(c, d); });
    d.open = wasOpen;
    box.append(d);
  }
  return box;
}

// The technical detail and the log lines of one condition, which the bot reads, bounds and masks.
async function loadDetails(c, d) {
  const box = d.querySelector('.cond-more');
  if (!box.children.length) box.append(h('p', { class: 's-key' }, 'Reading...'));
  try {
    const x = await call('GET', `/status/${enc(c.id)}`);
    const log = x.log || [], from = x.log_from || '';
    const text = [x.detail, ...(log.length ? ['', `The last lines of ${from}:`, ...log] : [])].join('\n');
    box.replaceChildren(h('pre', {}, x.detail || ''),
      ...(log.length ? [h('p', { class: 's-key' }, `The last lines of ${from}:`), h('pre', {}, log.join('\n'))] : []),
      h('button', { type: 'button', class: 'btn small', onclick: () => copyText(text) }, 'Copy'));
  } catch (e) {
    box.replaceChildren(h('p', { class: 'error' }, e.status === 404 ? 'This has cleared.' : `Could not read the details: ${e.message}`));
  }
}

// An action the bot offers: words it posts as the owner in a new Ask Tacitus conversation, which then opens, or a Settings page.
async function statusAction(a) {
  if (a.settings) { $('status').close(); openSettings(a.settings); return; }
  const main = mainChannel();
  if (!main) return;
  try {
    const m = await call('POST', `/channels/${enc(main.id)}/messages`, { text: a.say, tap: true });
    $('status').close();
    if (m && m.id) ingest(m);
    goTo(hashFor(main.id, m && m.thread_key));
  } catch (e) { toast(`Not sent: ${e.message}`); }
}

async function markRead(c, btn) {
  btn.disabled = true;
  try {
    S.light = { ...(await call('POST', `/status/${enc(c.id)}/read`, {})), details: S.light.details };
    drawLight();
  } catch (e) { btn.disabled = false; toast(`Not saved: ${e.message}`); }
}

/* -- A project's menu: colour, rename, mute, archive, bring back ----- */

// A project's colour at the top has a menu: a right-click opens it with a mouse, a long press (600 ms, held still)
// with a finger, and More lists every project, open and archived, with New project. It gives the room its colour,
// renames it in place, mutes or unmutes it, archives it after one plain question, or brings an archived one back. The
// answer redraws the colours at once, and the bot's `channel` event does in every other open app.
const hasMenu = (c) => c.kind === 'room' || c.kind === 'digest'; // the digests' menu (To read) mutes them
function newProject() {
  if ($('room-menu').open) $('room-menu').close();
  $('room-name').value = '';
  roomError('');
  $('room').showModal();
}

// The colors a room's menu offers, as the bot's ROOM_COLORS: six columns, the greys last.
const ROOM_COLORS = ['#56C1FF', '#73FDEA', '#88FA4E', '#FFF56D', '#FF968D', '#FF8AD8',
  '#00A2FF', '#16E7CF', '#61D836', '#FFD932', '#FF644E', '#FF42A1', '#0076BA', '#00AB8E', '#1DB100', '#FEAE00',
  '#EE220C', '#D31876', '#004D80', '#006C65', '#017100', '#F27200', '#B51800', '#970E53',
  '#FFFFFF', '#D6D5D5', '#929292', '#5E5E5E', '#000000'];

/* -- The project explorer: every project, found, picked, pinned ---------- */

// Projects, at the end of the colours, opens every project (docs/webchat.md, The project explorer): a search field
// with the focus, filters by the project's status (Open by default, Dormant, Closed for closed and completed ones,
// Archived for the rooms put away), and a row per project with its colour, its name, what waits on the owner there,
// a dot for a new message, when it last moved, a pin that keeps it in the top bar and its menu. Waiting ones first, then the
// most recent; grouped by the store's domain when the projects use more than one. A row picks its project and closes
// the explorer. The arrows move, Enter opens, Escape closes. New project is at its foot.
const EX = { by: 'active', at: 0, rows: [] };
const EX_BY = [['active', 'Open'], ['dormant', 'Dormant'], ['closed', 'Closed'], ['archived', 'Archived']];
const exState = (c) => (c.archived ? 'archived' : { dormant: 'dormant', closed: 'closed', completed: 'closed' }[(c.project || {}).status] || 'active');
function exDraw() {
  const terms = wordsOf(fold($('ex-q').value.trim())), places = S.channels.filter(projectRoom);
  const counts = Object.fromEntries(EX_BY.map(([k]) => [k, places.filter((c) => exState(c) === k).length]));
  $('ex-by').replaceChildren(...EX_BY.filter(([k]) => k === 'active' || counts[k]).map(([k, label]) => h('button', { type: 'button',
    class: 'chip-f' + (EX.by === k ? ' on' : ''), 'aria-pressed': String(EX.by === k), onclick: () => { EX.by = k; EX.at = 0; exDraw(); $('ex-q').focus(); } },
  label, h('span', { class: 'n' }, String(counts[k])))));
  EX.rows = places.filter((c) => exState(c) === EX.by && (!terms.length || fits(terms, `${channelName(c)} ${roomSlug(c)}`)))
    .sort((a, b) => waitingIn(b) - waitingIn(a) || (b.last_at || 0) - (a.last_at || 0));
  const domains = [...new Set(EX.rows.map((c) => (c.project || {}).domain || ''))];
  const dom = (c) => (c.project || {}).domain || '';
  if (domains.length > 1) EX.rows.sort((a, b) => Number(!dom(a)) - Number(!dom(b)) || dom(a).localeCompare(dom(b))); // no domain: Other, last
  EX.at = Math.min(EX.at, Math.max(0, EX.rows.length - 1));
  let group = null;
  $('ex-list').replaceChildren(...EX.rows.flatMap((c, i) => {
    const d = (c.project || {}).domain || '', head = domains.length > 1 && d !== group ? h('li', { class: 'f-head', role: 'presentation' }, cap(d) || 'Other') : null;
    group = d;
    const w = waitingIn(c), meta = [w ? `${w} waiting` : '', c.last_at ? when(c.last_at, true) : ''].filter(Boolean).join(' · ');
    return [head, h('li', { id: `ex-${i}`, role: 'option', class: 'f-row ex-row room' + (i === EX.at ? ' on' : ''), 'aria-selected': String(i === EX.at),
      css: c.color ? { '--room-color': c.color } : null, onclick: (e) => { if (!e.target.closest('button')) exGo(c); } },
    h('span', { class: 'f-main' }, h('span', { class: 'f-title' }, channelName(c), unreadFor(c.id) ? newDot() : null), meta ? h('span', { class: 'f-detail' }, meta) : null),
    c.archived ? null : h('button', { type: 'button', class: 'icon ex-pin' + (c.pinned ? ' on' : ''), 'aria-pressed': String(Boolean(c.pinned)),
      'aria-label': c.pinned ? `Unpin ${channelName(c)} from the top bar` : `Pin ${channelName(c)} to the top bar`, onclick: () => exPin(c) }, c.pinned ? '★' : '☆'),
    h('button', { type: 'button', class: 'icon ex-menu', 'aria-label': `${channelName(c)}: options`, onclick: () => { $('explorer').close(); roomMenu(c.id); } }, '⋯'))];
  }).filter(Boolean), ...(EX.rows.length ? [] : [h('li', { class: 'f-head', role: 'presentation' }, terms.length ? 'No project has those words.' : 'None here.')]));
  if (EX.rows.length) $('ex-q').setAttribute('aria-activedescendant', `ex-${EX.at}`); else $('ex-q').removeAttribute('aria-activedescendant');
}
function exGo(c) { $('explorer').close(); goTo(hashFor(c.id)); }
async function exPin(c) {
  try { apply('channel', await call('PATCH', `/channels/${enc(c.id)}`, { pinned: !c.pinned })); } catch (e) { toast(`Not changed: ${e.message}`); return; }
  exDraw();
}
function openExplorer() {
  if (!$('explorer')) {
    const field = h('input', { id: 'ex-q', type: 'search', placeholder: 'Find a project', autocomplete: 'off', spellcheck: 'false', enterkeyhint: 'go',
      'aria-label': 'Find a project', role: 'combobox', 'aria-controls': 'ex-list', 'aria-expanded': 'true' });
    const dlg = h('dialog', { id: 'explorer', 'aria-label': 'Projects' },
      h('div', { class: 'f-top' }, field, h('button', { type: 'button', class: 'btn small plain', onclick: () => dlg.close() }, 'Close')),
      h('div', { id: 'ex-by', role: 'group', 'aria-label': 'Which projects' }), h('ul', { id: 'ex-list', role: 'listbox', 'aria-label': 'Projects' }),
      h('div', { class: 'ex-foot' }, h('button', { type: 'button', id: 'ex-new', class: 'btn small', onclick: () => { dlg.close(); newProject(); } }, 'New project')));
    field.addEventListener('input', () => { EX.at = 0; exDraw(); });
    field.addEventListener('keydown', (e) => {
      const n = EX.rows.length;
      if ((e.key === 'ArrowDown' || e.key === 'ArrowUp') && n) {
        e.preventDefault();
        EX.at = (EX.at + (e.key === 'ArrowDown' ? 1 : n - 1)) % n;
        exDraw();
        $(`ex-${EX.at}`).scrollIntoView({ block: 'nearest' });
      } else if (e.key === 'Enter' && !e.isComposing && EX.rows[EX.at]) { e.preventDefault(); exGo(EX.rows[EX.at]); }
    });
    document.body.append(dlg);
  }
  $('ex-new').hidden = !roomsOn();
  Object.assign(EX, { by: 'active', at: 0 });
  $('ex-q').value = '';
  exDraw();
  if (!$('explorer').open) $('explorer').showModal();
  $('ex-q').focus();
}

function roomMenu(id, mode = 'menu') {
  const c = chan(id) || { kind: 'room', id: '' }, dlg = $('room-menu');
  if (!hasMenu(c) || !c.id) return;
  const name = channelName(c);
  const cancel = h('button', { type: 'button', class: 'btn', onclick: () => dlg.close() }, 'Cancel');
  const item = (label, next, cls = '') => h('button', { type: 'button', class: `sheet-item ${cls}`, onclick: next }, label);
  const error = h('p', { class: 'error', id: 'room-menu-error', 'aria-live': 'polite' });
  const body = {
    rename: () => [h('label', { for: 'room-menu-name' }, 'New name'),
      h('input', { id: 'room-menu-name', value: name, maxlength: 60, autocomplete: 'off', enterkeyhint: 'done', 'aria-describedby': 'room-menu-error' }),
      error, h('div', { class: 'dialog-actions' }, cancel, h('button', { type: 'submit', class: 'btn primary' }, 'Save'))],
    archive: () => [h('p', {}, `Archive ${name}? Its conversations stay, and Projects lists it under Archived.`),
      error, h('div', { class: 'dialog-actions' }, cancel, h('button', { type: 'submit', class: 'btn primary danger' }, 'Archive'))],
    menu: () => {
      const mute = item(c.muted ? 'Unmute' : 'Mute', () => roomDo(c, c.muted ? 'unmute' : 'mute'));
      const now = (c.color || '').toUpperCase();
      const colors = h('div', { class: 'swatches', role: 'group', 'aria-label': 'Color' }, ROOM_COLORS.map((col, i) =>
        h('button', { type: 'button', class: 'swatch' + (col === now ? ' on' : ''), css: { background: col },
          'aria-label': `Color ${i + 1} of ${ROOM_COLORS.length}`, 'aria-pressed': String(col === now),
          onclick: () => roomDo(c, 'color', col) })));
      return [...(c.kind !== 'room' ? [mute] : c.archived ? [item('Bring back', () => roomDo(c, 'unarchive'))]
        : [colors, item('Rename', () => roomMenu(id, 'rename')), mute, item('Archive', () => roomMenu(id, 'archive'), 'danger')]),
      ...(c.kind === 'room' && c.archived ? [] : [h('p', { class: 'sheet-note' }, c.muted
        ? 'Muted: its new messages show a grey count and leave the count in the title alone.'
        : 'Mute it to keep its new messages out of the count in the title.')]), error, cancel];
    },
  }[mode]();
  dlg.replaceChildren(h('form', { class: 'sheet', novalidate: true, 'data-mode': mode,
    onsubmit: (e) => { e.preventDefault(); roomDo(c, mode); } }, h('h2', { id: 'room-menu-title', class: c.kind === 'room' && c.id ? 'room' : null,
    css: c.color ? { '--room-color': c.color } : null }, name), body));
  if (!dlg.open) { roomMenu.at = Date.now(); dlg.showModal(); }
  const field = $('room-menu-name');
  if (field) { field.focus(); field.select(); }
}

async function roomDo(c, verb, color) {
  const dlg = $('room-menu');
  let body;
  if (verb === 'rename') {
    const typed = $('room-menu-name').value.trim().replace(/\s+/g, ' ');
    if (!typed) { $('room-menu-error').textContent = 'Type a name for the room.'; return; }
    if (typed === channelName(c)) { dlg.close(); return; }
    // The app shows a room without the bot's "ea-" mark; its new name keeps the mark.
    body = { name: /^ea-./.test(c.name || '') && !typed.startsWith('ea-') ? `ea-${typed}` : typed };
  } else if (verb === 'color') body = { color };
  const buttons = [...dlg.querySelectorAll('button')];
  buttons.forEach((b) => { b.disabled = true; });
  try {
    const row = body ? await call('PATCH', `/channels/${enc(c.id)}`, body)
      : await call('POST', `/channels/${enc(c.id)}/${verb}`);
    // A project room's rename is its project's too (the bot's project_rename): its name shows as typed at once.
    if (row && row.id) apply('channel', verb === 'rename' && c.project ? { ...row, project: { ...c.project, name: body.name.replace(/^ea-/, '') } } : row);
    dlg.close();
  } catch (e) {
    $('room-menu-error').textContent = `Not changed: ${e.message}`;
  } finally {
    buttons.forEach((b) => { b.disabled = false; });
  }
}

// The menu's own dialog, a tap outside it to close it (not the end of the
// press that opened it), and the long press on a project's colour.
function roomMenus() {
  const dlg = h('dialog', { id: 'room-menu', 'aria-labelledby': 'room-menu-title' });
  document.body.append(dlg);
  const list = $('channel-list');
  let timer = 0, fired = 0, at = [0, 0], swallow = false;
  const stop = () => { clearTimeout(timer); timer = 0; };
  list.addEventListener('pointerdown', (e) => {
    const row = e.pointerType === 'touch' && e.target.closest('[data-room]');
    if (!row) return;
    at = [e.clientX, e.clientY];
    timer = setTimeout(() => { timer = 0; fired = Date.now(); swallow = true; roomMenu(row.dataset.room); }, 600);
  });
  list.addEventListener('pointermove', (e) => { if (timer && Math.hypot(e.clientX - at[0], e.clientY - at[1]) > 10) stop(); });
  ['pointerup', 'pointercancel'].forEach((t) => list.addEventListener(t, stop));
  list.addEventListener('click', (e) => { if (Date.now() - fired < 800) { e.preventDefault(); e.stopPropagation(); } }, true);
  // Nor does it press the sheet's button that opened under the finger: the sheet takes a click after a press of its own.
  dlg.addEventListener('pointerdown', () => { swallow = false; }, true);
  dlg.addEventListener('click', (e) => { if (swallow) { swallow = false; e.preventDefault(); e.stopPropagation(); } }, true);
  // A right-click on a project's colour opens its menu, as the long press does with a finger.
  list.addEventListener('contextmenu', (e) => {
    const row = e.target.closest('[data-room]');
    if (!row) return;
    e.preventDefault();
    if (!timer && Date.now() - fired >= 800) roomMenu(row.dataset.room);
  });
}

/* -- Teaching: the welcome, the examples, New project ---------------- */

// The welcome: three cards, shown once per browser after the channels
// load, again from "How Tacitus works". Next, a swipe or an arrow key
// moves; Skip, Done or Escape closes it, and closing it is what counts.
const WELCOME_KEY = 'tacitus-welcome-seen';
const mainChannel = () => S.channels.find((c) => c.kind === 'main' && !c.archived);

function welcome(at) {
  const cards = [...$('welcome-cards').children];
  S.card = Math.max(0, Math.min(cards.length - 1, at));
  cards.forEach((c, i) => c.classList.toggle('on', i === S.card));
  [...$('welcome-dots').children].forEach((d, i) => d.classList.toggle('on', i === S.card));
  $('welcome-dots').setAttribute('aria-label', `Card ${S.card + 1} of ${cards.length}`);
  $('welcome-next').textContent = S.card === cards.length - 1 ? 'Done' : 'Next';
  $('welcome-skip').hidden = S.card === cards.length - 1;
  if ($('welcome').open) return;
  $('welcome').showModal();
  $('welcome').focus(); // the dialog itself, not its first example: Enter taps nothing by surprise
}

function welcomeOnce() {
  let seen = '';
  try { seen = localStorage.getItem(WELCOME_KEY); } catch { /* no storage: shown each visit */ }
  if (!seen && !S.welcomed) welcome(0);
  S.welcomed = true;
}

// An example opens a new topic with its words in the composer; a name in
// bold is selected, so typing replaces it. The view changes at once, so the
// focus opens a phone's keyboard within the tap.
function prefill(btn) {
  if ($('welcome').open) $('welcome').close();
  const text = btn.textContent, slot = (btn.querySelector('b') || {}).textContent || '', at = slot ? text.indexOf(slot) : text.length;
  newTopic(text, [at, at + slot.length]);
}

// Two places take no message, so their topics show no composer, and a line says why: the digests (the bot posts there
// and reads no reply) and the DM (it takes taps only; words go to the EA channel).
const DIGEST_NOTE = () => `${B.assistant} posts your mail digests here; it does not read replies.`;
function composerView() {
  const kind = (chan(S.channel) || {}).kind;
  document.body.classList.toggle('no-composer', kind === 'digest' || kind === 'dm');
  $('composer-off').hidden = kind !== 'digest' && kind !== 'dm';
  if (kind === 'digest') $('composer-off').replaceChildren(DIGEST_NOTE());
  else if (kind === 'dm') $('composer-off').replaceChildren(...tapsOnly());
}
const tapsOnly = (main = mainChannel()) => [`Here you only tap buttons. To ask ${B.assistant} something, use `,
  main ? h('a', { href: hashFor(main.id) }, 'the conversation') : 'the conversation', '.'];

// New project: the owner's own words to the bot ("open a room for ..."), in a
// new topic in the EA channel, which then opens; the bot answers there and the
// room arrives as a channel event, a new colour at the top.
function roomError(text) {
  $('room-error').textContent = text;
  $('room-name').setAttribute('aria-invalid', String(Boolean(text)));
}

async function openRoom(e) {
  e.preventDefault();
  const name = $('room-name').value.trim().replace(/\s+/g, ' ');
  const main = mainChannel();
  if (!name || !main) {
    roomError(main ? 'Type the name of the project.' : `${B.assistant} has no place to ask for a project yet.`);
    $('room-name').focus();
    return;
  }
  $('room-open').disabled = true;
  try {
    const m = await call('POST', `/channels/${enc(main.id)}/messages`, { text: `open a room for ${name}` });
    $('room').close();
    if (m && m.id) ingest(m);
    goTo(hashFor(main.id, m && m.thread_key));
  } catch (err) {
    roomError(`Not sent: ${err.message}`);
  } finally {
    $('room-open').disabled = false;
  }
}

function teaching() {
  $('welcome-next').addEventListener('click', () => (S.card === $('welcome-cards').children.length - 1 ? $('welcome').close() : welcome(S.card + 1)));
  $('welcome').addEventListener('close', () => { try { localStorage.setItem(WELCOME_KEY, '1'); } catch { /* shown again next visit */ } });
  $('welcome').addEventListener('keydown', (e) => {
    if (e.key === 'ArrowRight' || e.key === 'ArrowLeft') welcome(S.card + (e.key === 'ArrowRight' ? 1 : -1));
  });
  // A swipe across the cards: where the finger went down, and when it last
  // swiped, since the tap that ends a swipe over an example is no tap on it.
  let from = null, swiped = 0;
  $('welcome-cards').addEventListener('pointerdown', (e) => { from = [e.clientX, e.clientY]; });
  $('welcome-cards').addEventListener('pointerup', (e) => {
    const dx = from ? e.clientX - from[0] : 0;
    if (Math.abs(dx) > 40 && Math.abs(dx) > Math.abs(e.clientY - from[1])) { swiped = Date.now(); welcome(S.card + (dx < 0 ? 1 : -1)); }
    from = null;
  });
  $('welcome-cards').addEventListener('click', (e) => { if (Date.now() - swiped < 500) e.stopPropagation(); }, true);
  for (const b of $('welcome').querySelectorAll('.example')) b.addEventListener('click', () => prefill(b));
  $('room-form').addEventListener('submit', openRoom);
  $('room-cancel').addEventListener('click', () => $('room').close());
  $('room-name').addEventListener('input', () => roomError(''));
}

/* -- Code integrity (docs/webchat.md, Code integrity) ---------------- */

// The bot signs the app's files at start. The page checks the signed manifest
// (verifyBundle, bundle.js) and hands it to the service worker, which serves
// only matching files. The bot's own copy checks after start-up; the relay's
// before the chat runs, through the sealed channel, against its pairing's
// `bundle` (the QR's hash) first and the key that signed it (`signKey`) after,
// and takes each file its copy lacks from the bot (bring), never the relay.
// With neither, or no check that runs, it stops; checked, it attests. The
// website's copy (`hosted`) checks the same way, takes each file that
// differs from the bot and runs that (a reload): it never stops on a release.
const relayCopy = () => Boolean(T.relay && (T.rec.hosted || new URL(T.rec.relay).origin === location.origin));
const UNCHECKED = () => `This copy of the app cannot check its code against your ${B.product}, so it does not run. `
  + 'Set up this phone again once the away-from-home connection has the latest version.';

async function checkBundle() {
  const rec = T.relay ? T.rec : null;
  if (rec && !rec.bundle) return halt('This phone was set up without a fingerprint of the app. Set it up again.');
  let doc;
  if (rec) doc = await call('GET', '/bundle');
  else if (!S.me.bundle) return null; // a bot that signs nothing (no cryptography package)
  else {
    const res = await fetch(`${BASE}/manifest.sig.json`, { credentials: 'same-origin', cache: 'no-store' });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    doc = await res.json();
  }
  let v;
  try {
    v = await verifyBundle(doc, rec && !rec.signKey ? rec.bundle || null : null, rec ? rec.signKey || null : null);
  } catch (e) {
    if (e instanceof BundleError) return refuseApp('manifest.sig.json');
    if (rec) return halt(`${UNCHECKED()} (${e.message})`); // no check ran: no chat either
    throw e;
  }
  if (rec && !rec.signKey) await savePairing(Object.assign(rec, { signKey: v.key }));
  const out = (await (rec ? bring(doc, v, true, rec.hosted) : toWorker({ bundle: doc }))) || (await checkFiles(v.files));
  if (out.refused) return refuseApp(out.refused, true);
  if (out.error || !out.ok) {
    if (rec) relayNote(`This phone could not take the latest version of the app from ${B.product} yet. Trying again.`);
    throw new Error(out.error || 'the check of the app did not finish');
  }
  if (rec) await call('POST', '/relay/attest', { bundle: v.hash }); // the release its worker now keeps
  // The website's copy checks before its chat opens: the page runs the bot's release from a
  // reload. Once the chat is open, a release waits for the owner (appUpdated), as everywhere.
  if (out.updated && rec && rec.hosted && !S.ready) return location.reload();
  if (out.updated) appUpdated();
  return v;
}

// A release through the relay: the worker answers the files its copy lacks, the
// page fetches each from the bot (/api/app/<file>) and checks it against the
// manifest, and the worker checks each again and keeps all or none. `pin`: the
// relay's copy, whose first check this is too; `replace`: the website's copy
// (adopt in bundle.js). Null with no worker.
async function bring(doc, v, pin, replace = false) {
  const t = T;
  const out = await toWorker({ fromRelay: doc, pin, replace });
  if (!out || !out.want || !out.want.length) return out;
  const files = {};
  for (const path of out.want) {
    const res = await t.api('GET', `/app/${path}`);
    if (!res.ok) return { error: `${path}: HTTP ${res.status}` };
    const bytes = await res.arrayBuffer();
    if ((await sha256Hex(new Uint8Array(bytes))) !== v.files[path]) return { error: `${path} does not match the manifest` };
    files[path] = { type: res.headers.get('content-type') || '', bytes };
  }
  const last = (await toWorker({ fromRelay: doc, pin, replace, files })) || {};
  return last.want && last.want.length ? { error: `missing ${last.want.join(', ')}` } : last;
}

// The bot's own copy off the tailnet, after start-up: its worker cannot reach this origin.
async function updateOverRelay() {
  if (!S.me.bundle) return;
  const doc = await call('GET', '/bundle');
  const out = (await bring(doc, await verifyBundle(doc), false)) || {};
  if (out.error) throw new Error(out.error);
  if (out.updated) appUpdated();
}

// A new release is kept, and runs from the next start: the page does not
// reload in the middle of a conversation. The note above the composer stays
// until the owner taps Update (a reload, which runs the kept release) or the
// app starts again.
function appUpdated() {
  S.updateReady = true;
  $('app-update').hidden = false;
}

// A release while the app is open. The bot says so on the stream when it signs
// the app again (`release`: a deploy that changed the app's files), a restart
// for a deploy drops the stream and the reconnect brings /me, and a phone that
// comes back to the screen asks /me (LOOK_MS apart). A /me that names another
// bundle than the one this page checked is taken as at start: checked and kept
// by the worker (checkBundle, or through the relay off the tailnet), and offered
// by appUpdated. A look that fails leaves S.me as it was, so the next one tries again.
const LOOK_MS = 60000;
async function lookAgain(me) {
  if (S.halted || !S.ready || S.updateReady || S.looking || !S.me) return;
  S.looking = true;
  try {
    const now = me || await call('GET', '/me');
    claudeShown(now);
    if (!now || !now.bundle || now.bundle === S.me.bundle) return;
    if (!T.relay || relayCopy()) await checkBundle();
    else await updateOverRelay();
    S.me = now;
  } finally {
    S.looking = false;
  }
}

// The service worker's answer, or null without one (none yet, or blocked).
async function toWorker(msg) {
  if (!('serviceWorker' in navigator)) return null;
  const reg = await Promise.race([navigator.serviceWorker.ready, new Promise((r) => { setTimeout(r, 5000); })]);
  if (!reg || !reg.active) return null;
  return new Promise((resolve) => {
    const ch = new MessageChannel();
    ch.port1.onmessage = (e) => resolve(e.data || {});
    setTimeout(() => resolve({ error: 'the service worker did not answer' }), 60000);
    reg.active.postMessage(msg, [ch.port2]);
  });
}

// Without a service worker the page checks the files itself, fetched fresh.
async function checkFiles(files) {
  for (const [path, want] of Object.entries(files)) {
    const res = await fetch(`${BASE}/${path === 'index.html' ? '' : path}`, { cache: 'no-store' }).catch(() => null);
    if (res && res.ok && (await sha256Hex(new Uint8Array(await res.arrayBuffer()))) !== want) return { refused: path };
  }
  return { ok: true };
}

// A file that is not the signed one: the worker (`told` when it knows)
// drops its copy and moves each page to its refusal; this page stops here
// too, in case it cannot.
async function refuseApp(path, told) {
  halt(`This copy of the app is not the one your ${B.product} signed: ${path} does not match it. ${B.product} and the away-from-home `
    + 'connection run different versions, or the app was changed. Open the app on your own network, or tell whoever runs that connection.');
  if (!told) await toWorker({ refuse: path }).catch(() => {});
  return null;
}

// The app stops on a notice, and nothing runs past it (boot and reconnect).
function halt(text) {
  if (S.es) { S.es.close(); S.es = null; }
  S.ready = false;
  S.halted = true;
  document.body.replaceChildren(h('main', { class: 'refusal', role: 'alert' }, h('h1', {}, `${B.product} stopped`), h('p', {}, text)));
  return null;
}

/* -- Pairing and start-up ------------------------------------------- */

function showPair() {
  if (!$('pair').hidden) return;
  if (S.es) { S.es.close(); S.es = null; }
  $('pair').hidden = false;
  $('pair-later').hidden = true;
  if (S.pairOnceError) { $('pair-error').textContent = S.pairOnceError; S.pairOnceError = ''; }
  $('pair-token').focus();
}

// A one-time pairing link (`#tp=`, docs/webchat.md, Pairing): the code goes to the
// bot once, which spends it and sets the sign-in cookie. The fragment leaves the
// address at once, so the code stays in no history entry.
async function pairWithCode(code) {
  history.replaceState(null, '', location.pathname + location.search);
  try {
    const res = await fetch(apiUrl('/pair'), {
      method: 'POST', credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ code }),
    });
    if (!res.ok) {
      const j = await res.json().catch(() => ({}));
      S.pairOnceError = [j.error, j.hint].filter(Boolean).join(': ') || `HTTP ${res.status}`;
    }
  } catch (err) {
    S.pairOnceError = err.message;
  }
}

// Settings, Pair a browser: the bot makes a one-time code (POST /api/pair/code), shown
// as a QR code and a link; it works once, for ten minutes.
async function pairOnce() {
  $('once-link').value = '';
  $('once-qr').width = 0;
  $('once-note').textContent = 'One moment...';
  $('pair-once').showModal();
  try {
    const out = await call('POST', '/pair/code', {});
    QR.draw($('once-qr'), out.qr, 4);
    $('once-link').value = out.link;
    $('once-note').textContent = `It works once, until ${when(out.expires)}. Never send this link through chat or mail.`;
  } catch (e) {
    $('once-note').textContent = `Could not start: ${e.message}`;
  }
}

// Settings, Paired browsers: each browser paired with a one-time code, with Remove. The browsers paired with the
// long-lived token are one row: the bot cannot tell them apart, and a new token in the file signs every browser out.
async function pairedList() {
  const box = $('paired-list');
  if (!$('paired').open) $('paired').showModal();
  try {
    const out = await call('GET', '/pair/devices');
    box.replaceChildren(...out.devices.map((d) => h('li', { 'data-device': d.id },
      h('span', {}, `${d.label}${d.this ? ' (this browser)' : ''}, paired ${when(d.created, true)} from ${d.via}, last seen ${when(d.seen, true)}`),
      (S.me.code_paired && !d.this) ? null : h('button', { type: 'button', class: 'btn small plain', onclick: () => pairedRemove(d) }, 'Remove'))));
    if (!out.devices.length) box.append(h('li', { class: 'empty' }, 'No browser is paired with a one-time code.'));
    if (out.token) box.append(h('li', { class: 'empty' }, `Browsers that signed in with the sign-in code from the file show as one: ${B.product} cannot tell them apart. To sign all of them out, and every browser above, put a new code in that file on ${B.product}'s computer (${out.token_file}).`));
  } catch (e) {
    box.replaceChildren(h('li', { class: 'error' }, e.message));
  }
}

async function pairedRemove(d) {
  if (!confirm(`Remove ${d.label}? It is signed out of ${B.product} at once.`)) return;
  try { await call('POST', '/pair/devices/remove', { device: d.id }); } catch (e) { toast(e.message); }
  if (d.this) location.reload(); else pairedList();
}

async function pair(e) {
  e.preventDefault();
  const token = $('pair-token').value.trim();
  if (!token) return;
  $('pair-error').textContent = '';
  try {
    const res = await fetch(apiUrl('/pair'), {
      method: 'POST', credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ token }),
    });
    if (!res.ok) throw new Error(res.status === 401 || res.status === 400 ? 'That code does not match.' : `HTTP ${res.status}`);
    $('pair').hidden = true;
    $('pair-token').value = '';
    boot();
  } catch (err) {
    $('pair-error').textContent = err.message;
  }
}

// What to say when the bot does not answer, in words a phone's owner can
// act on. Without a pairing in this
// browser's storage the app only knows its own address, which is reachable
// on the owner's network alone; on iOS the home-screen app and Safari keep
// separate storage, so a phone set up in one is not set up in the other.
async function unreachableNote(e) {
  if (T.relay) {
    const host = new URL(T.rec.relay).host;
    if (e instanceof RelayError) return `Could not reach ${B.product}: ${e.message}`;
    if (!(e instanceof TypeError)) return ''; // the bot answered (a phone awaiting approval): the call said it
    // The call itself failed on the network. A plain GET on the relay tells
    // whether this phone reaches the relay at all, or only the call broke.
    if (S.cspBlocked) return `This copy of the app may not reach ${S.cspBlocked}. Open the app on your own network once to refresh it.`;
    const up = await fetch(`${T.rec.relay}/`, { mode: 'no-cors', cache: 'no-store', credentials: 'omit' }).then(() => true, () => false);
    return up
      ? `The away-from-home connection (${host}) answers, but the call to ${B.product} failed (${e.message}). Trying again.`
      : `This phone cannot reach the away-from-home connection (${host}). Check that it is online (Wi-Fi or cellular), then try again.`;
  }
  if (!(await loadPairing())) {
    if (S.pairingError) return `This phone cannot read its saved setup (${S.pairingError}). Close the app fully and open it again.`;
    return `${B.product} is reachable only on your own network from here. To use it anywhere, open this same app on that network `
      + 'and tap Settings in the menu, then Devices, then "Set up this phone".'
      + (phoneHere() && !standalone() ? ' The home-screen app and the browser each need their own setup.' : '');
  }
  return `Could not reach ${B.product}: ${e.message}`;
}

// A call the page's own security policy refused: the note names it, since
// the browser reports such a call only as a failed load.
document.addEventListener('securitypolicyviolation', (e) => { S.cspBlocked = e.blockedURI || e.violatedDirective; });

// What the menu offers on the path in use: set at start, and again when the app moves to the other path (followPath).
function ownerRows() {
  // Adding a device happens where the API answers (the tailnet or this machine), and a computer from
  // the owner's own phone through the relay too, when the bot lets it (owner_routes, handoff).
  const routes = ownerRoutes(), shown = settingsShown();
  $('pair-phone').hidden = !(routes === 'handoff' ? Boolean(S.me.handoff) : routes === 'all' && Boolean(S.me.relay));
  $('pair-once-open').hidden = T.relay || routes !== 'all' || !S.me.pair_codes; // the owner's own copy only
  $('paired-open').hidden = $('pair-once-open').hidden && !S.me.code_paired; // a browser paired with a code sees the list, to remove itself
  $('go-notify').hidden = !S.me.push;
  $('notify-kinds').hidden = T.relay || !shown.notify; // the bot saves settings only from the owner's own copy
  $('go-routing').hidden = T.relay || !shown.routing;
  $('go-home').hidden = T.relay || !shown.home; // saved only from the owner's own copy
  $('go-transcripts').hidden = T.relay || !((S.me && S.me.settings) || []).includes('transcripts'); // the owner's own copy
  $('go-week').hidden = !((S.me && S.me.settings) || []).includes('week'); // only reads: any copy may show it
  $('go-closed').hidden = !((S.me && S.me.settings) || []).includes('closed'); // any copy reads it; only the owner's own changes it
  $('passkey-row').hidden = true;
  if (!T.relay && shown.passkey && window.PublicKeyCredential) call('GET', '/settings/passkey').then(passkeyRow, () => {});
  $('open-settings').hidden = false;
  $('debug-row').hidden = T.relay || !((S.me && S.me.settings) || []).includes('debug'); // saved only from the owner's own copy
  for (const k of ['details', 'quick']) $(`${k}-row`).hidden = T.relay || !((S.me && S.me.settings) || []).includes(k); // the owner's own copy
}

async function boot() {
  if (S.halted) return;
  try {
    await pickTransport();
    S.me = await call('GET', '/me');
    if (Array.isArray(S.me.passkeys) && S.me.passkeys.length) S.keyOrigins = S.me.passkeys.map((k) => k.origin); // what the bot remembers (keysAway)
    useBrand(S.me.brand); // a bot from before the brand sends none, and the names stay the engine's
    flushDiag().catch(() => {}); // what this browser saw while it could not connect
    // A copy of the app from the relay runs the chat only once its code checks.
    if (relayCopy()) {
      if (!(await checkBundle())) return;
      homeScreenLink(true);
    }
  } catch (e) {
    // No bot behind this address and no pairing: the website's copy of the app, waiting for a code.
    const relays = !T.relay && e.status === 404 && !(await loadPairing()) && !S.pairingError ? await hostedRelays() : null;
    if (relays) return showSetup(relays);
    setLive('down');
    if ($('pair').hidden) {
      const why = await unreachableNote(e);
      if (why) toast(why);
      if (why && T.relay) relayNote(why); // the toast fades; the note stays while boot retries
      diagNote({ what: 'boot', why, relay: Boolean(T.relay), pairing: Boolean(await loadPairing()),
        pairingError: S.pairingError || '', idb: await idbProbe(), err: e.message });
    }
    if (T.relay) setTimeout(boot, Math.min(30000, 1000 * 2 ** S.retry++));
    return;
  }
  // Whether replies show their details: read before the first thread is drawn (a device away from home reads it too).
  if (((S.me && S.me.settings) || []).includes('details')) await loadShowDetails().catch(() => {});
  const es = connect();
  // Wait for the stream before the first reads, so no event falls between them.
  await Promise.race([es.ready, new Promise((resolve) => { setTimeout(resolve, 3000); })]);
  try {
    await loadChannels(() => toast('Reconnecting...'));
  } catch (e) {
    toast(`Could not load your projects: ${e.message}`);
    $('messages').replaceChildren(...failed(`Could not load your projects: ${e.message}`, boot));
    return;
  }
  S.ready = true;
  document.body.classList.toggle('no-home', !homeOn()); // a bot without Home: the conversation takes the screen
  placeToday();
  shape();
  S.queue.splice(0).forEach(([t, d, s]) => apply(t, d, s));
  renderChannels();
  route();
  loadRequests(); // the cards Home's items open in place
  const dg = S.channels.find((c) => c.kind === 'digest' && !c.archived && !c.hidden);
  if (dg && homeOn()) loadThreads(dg.id); // To read
  if (S.push === undefined) { S.push = null; initPush().catch(() => {}); }
  ownerRows();
  PATH.ui = Boolean(T.relay);
  pathNote();
  PATH.tries = 0; // on the relay: the first try of the owner's network goes now that the chat runs
  watchDirect();
  welcomeOnce();
  if (!T.relay) checkBundle().then((v) => v && homeScreenLink(true)).catch(() => {}); // the bot's own copy: checked meanwhile
  else if (!relayCopy()) { // the bot's own copy off the tailnet: a new release comes through the relay
    updateOverRelay().catch((e) => { diagNote({ what: 'update', err: e.message }); flushDiag().catch(() => {}); });
  }
}

async function init() {
  watchPress();
  try { useBrand(JSON.parse(localStorage.getItem(BRAND_KEY)), false); } catch { /* the engine's names until /api/me */ }
  // An image that fails loads once more a moment later; a logo hides while it fails (the name, never a broken image).
  ['error', 'load'].forEach((t) => document.addEventListener(t, ({ type, target: img }) => {
    if (img.tagName !== 'IMG') return;
    if (img.classList.contains('logo')) img.hidden = type === 'error';
    if (type === 'error' && !img.dataset.again) { img.dataset.again = '1'; setTimeout(() => img.setAttribute('src', img.getAttribute('src')), 1500); }
  }, true));
  if ($('logo').complete && !$('logo').naturalWidth) $('logo').dispatchEvent(new Event('error'));
  window.addEventListener('hashchange', () => { S.leaving = ''; if (!S.halted) route(); }); // a stopped app renders nothing
  trayPull();
  rowSwipe();
  $('today-close').addEventListener('click', closeToday);
  $('thread-list').addEventListener('scroll', () => {
    if (todayVisible()) S.todayScroll = $('thread-list').scrollTop;
  }, { passive: true });
  $('today-tray').addEventListener('close', () => {
    if ($('today-tray').open) return;
    $('today-peek').setAttribute('aria-expanded', 'false');
    if (!S.item) readSoon();
  });
  WIDE.addEventListener('change', () => { placeToday(); shape(); });
  // The channel's rows: a tap on a row opens its thread, save on its own buttons, links and fields, or a selection.
  $('messages').addEventListener('click', (e) => {
    const row = !inThread() && e.target.closest('.trow');
    if (!row || e.target.closest('a, button, input, select, textarea, summary, pre, .card, .msg-act') || String(getSelection() || '')) return;
    goTo(hashFor(row.dataset.channel || S.channel, row.dataset.thread));
  });
  $('messages').addEventListener('scroll', () => { if (!S.halted && !inThread() && $('messages').scrollTop < 200) olderRows(); }, { passive: true });
  $('to-channel').addEventListener('click', () => goBack(backHash()));
  $('talk-find').addEventListener('click', () => talkFind(!$('thread').classList.contains('searching')));
  $('talk-q').addEventListener('input', () => { drawRows(); talkSearchSoon(); });
  $('talk-q').addEventListener('keydown', (e) => { if (e.key === 'Escape') { e.preventDefault(); talkFind(false); $('talk-find').focus(); } });
  $('all-rooms').addEventListener('click', () => openExplorer());
  $('give-file').addEventListener('click', () => $('give-input').click());
  $('give-input').addEventListener('change', (e) => { give(e.target.files); e.target.value = ''; });
  $('tag').addEventListener('click', tagPick);
  $('thread-state').addEventListener('click', () => { if (Date.now() - shown.at >= FLIP_GUARD_MS) setState(S.channel, S.thread); });
  $('to-claude').addEventListener('click', toClaude);
  $('light-nav').addEventListener('click', openStatus);
  // A link into the app goes through goTo, not the browser, so the composer moves with the hash.
  document.addEventListener('click', (e) => {
    const a = !e.defaultPrevented && !e.button && !(e.ctrlKey || e.metaKey || e.shiftKey || e.altKey) && e.target.closest?.('a[href^="#/"]');
    if (a) { e.preventDefault(); goTo(a.getAttribute('href')); }
  });
  $('composer').addEventListener('submit', (e) => { e.preventDefault(); send(); });
  // An item's thread: its box tells Tacitus what to do with the item; Back returns to the conversation's list.
  $('item-box').addEventListener('submit', (e) => { e.preventDefault(); itemSend(); });
  $('item-text').addEventListener('keydown', (e) => { if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) { e.preventDefault(); itemSend(); } });
  $('item-text').addEventListener('input', () => { S.homeNotes[S.item] = $('item-text').value; growItem(); });
  $('item-back').addEventListener('click', itemBack);
  $('text').addEventListener('keydown', (e) => {
    if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) { e.preventDefault(); send(); }
  });
  $('text').addEventListener('input', () => { grow(); saveDraft(); });
  $('attach').addEventListener('click', () => $('file').click());
  $('file').addEventListener('change', () => {
    const files = [...$('file').files];
    $('file').value = '';
    attach(files);
  });
  // A pasted file or image waits with the others; pasted words stay words.
  $('text').addEventListener('paste', (e) => {
    const files = [...((e.clipboardData && e.clipboardData.files) || [])];
    if (files.length && !S.editing) { e.preventDefault(); attach(files); }
  });
  dropFiles();
  $('pair-form').addEventListener('submit', pair);
  window.addEventListener('beforeinstallprompt', (e) => { e.preventDefault(); installHint(e); });
  window.addEventListener('appinstalled', () => installHint(null));
  ['install-btn', 'install-go'].forEach((id) => $(id).addEventListener('click', () => { const p = installPrompt; installHint(null); p?.prompt(); }));
  $('install-close').addEventListener('click', () => {
    installHidden = Date.now();
    try { localStorage.setItem(INSTALL_KEY, String(installHidden)); } catch { /* hidden for this visit */ }
    installHint();
  });
  installHint();
  if (window.visualViewport) ['resize', 'scroll'].forEach((t) => visualViewport.addEventListener(t, fitViewport));
  // A fold or a rotation settles its sizes over a few hundred milliseconds: fit again after each.
  const refit = () => { fitViewport(); [250, 600].forEach((ms) => setTimeout(fitViewport, ms)); };
  ['resize', 'orientationchange', 'pageshow', 'focus'].forEach((t) => window.addEventListener(t, refit));
  ['focusin', 'focusout'].forEach((t) => document.addEventListener(t, () => [50, 300, 700].forEach((ms) => setTimeout(fitViewport, ms)))); // the keyboard moves for a while
  // A window left at the keyboard's height after the field blurs (a home-screen
  // app on an older iOS): one forced layout brings it back, the thread's place kept.
  document.addEventListener('focusout', () => setTimeout(() => {
    const vv = window.visualViewport;
    if (S.halted || editing() || full.w !== window.innerWidth || !full.h || window.innerHeight >= full.h - 4) return;
    if (vv && vv.height < window.innerHeight - 1) return; // the keyboard is still there
    const box = $('messages'), at = box.scrollTop;
    document.body.style.display = 'none';
    void document.body.offsetHeight;
    document.body.style.display = '';
    box.scrollTop = at;
    fitViewport();
  }, 600));
  document.addEventListener('visibilitychange', () => { if (!document.hidden) fitViewport(); });
  fitViewport();
  // The thread holds its newest message in view while its pane shrinks (the keyboard opening).
  let stuck = true;
  $('messages').addEventListener('scroll', () => { stuck = nearBottom(); }, { passive: true });
  new ResizeObserver(() => { if (stuck && !S.halted) toBottom(); }).observe($('messages'));
  document.addEventListener('touchstart', () => {}, { passive: true }); // iOS applies :active only then
  $('phone-relay').addEventListener('click', () => pairPhone('relay'));
  ['here', 'phone', 'computer'].forEach((w) => $(`way-${w}`).addEventListener('click', () => showWay(w)));
  $('handoff-approve').addEventListener('click', () => phoneAct('approve', S.waiting));
  $('handoff-cards').addEventListener('change', (e) => { CARDS[e.target.checked ? 'add' : 'delete'](S.waiting.id); listPhones(); });
  $('setup-form').addEventListener('submit', setUp);
  settingsMenu();
  teaching();
  roomMenus();
  ownerActions();
  $('relay-note').addEventListener('click', () => { relayNote.held = false; relayNote(''); });
  $('status-direct').addEventListener('click', async () => {
    if (PATH.status === 401) { $('status').close(); signInDirect(); return; }
    await tryDirect(true);
    drawStatus();
    $('status-direct-note').textContent = awayHere() && PATH.status !== 401 ? pathWhy() : '';
  });
  $('settings-direct').addEventListener('click', () => { $('settings').close(); if (PATH.status === 401) signInDirect(); else tryDirect(true); });
  $('pair-later').addEventListener('click', signInLater);
  pathEvents();
  $('app-update-go').addEventListener('click', () => location.reload());
  document.addEventListener('visibilitychange', closeWhenHidden);
  document.addEventListener('visibilitychange', checkStream);
  window.addEventListener('online', checkStream);
  // A phone back on the screen looks for a release made while it was away.
  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState !== 'visible' || Date.now() - S.lookedAt < LOOK_MS) return;
    S.lookedAt = Date.now();
    lookAgain().catch(() => {});
  });
  popovers();
  dialogs();
  stripMoves();
  // Back on the screen: the thread in view is read, and every count comes from the bot again.
  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState === 'visible' && !S.halted && S.ready) { redraw(); readSoon(); recount(); recentSoon(); if (todayVisible()) enterHome(); else loadHome(); }
  });
  if ('serviceWorker' in navigator) {
    navigator.serviceWorker.register(`${BASE}/sw.js`, { scope: `${BASE}/` }).catch(() => {});
    // sw.js names a tapped notification's url when it cannot navigate this window.
    navigator.serviceWorker.addEventListener('message', (e) => {
      if (e.data && e.data.refused) refuseApp(String(e.data.refused), true);
      const to = ownRoute(String((e.data && e.data.open) || ''));
      if (to) goTo(to);
    });
  }
  const pairing = /^#(tr[12])=([A-Za-z0-9_-]+)$/.exec(location.hash);
  if (pairing) await pairFromLink(pairing[1], pairing[2]);
  const once = /^#tp=([A-Za-z0-9_-]{16,128})$/.exec(location.hash);
  if (once) await pairWithCode(once[1]);
  boot();
}

init();

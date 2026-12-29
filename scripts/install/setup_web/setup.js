// Tacitus setup page: one install phase per screen (docs/setup-web.md).
// Text is always set as text; nothing here parses HTML.
'use strict';

(function () {
  const $ = (id) => document.getElementById(id);
  // all: the full list (More questions); else the first-run questions only,
  // each later one keeping its default (setup_questions.py LATER).
  const S = { token: '', phases: [], values: {}, context: {}, finish: [], idx: 0, busy: false, all: false };
  const list = () => (S.all ? S.phases : S.phases.filter((p) => p.first_run));
  const shown = (ph) => (S.all ? ph.questions : ph.questions.filter((q) => !q.later));

  function readToken() {
    const m = /(?:^|[#&])t=([A-Za-z0-9_-]+)/.exec(location.hash);
    if (m) {
      try { sessionStorage.setItem('setup-token', m[1]); } catch (e) { /* storage off */ }
      history.replaceState(null, '', location.pathname + location.search);
      return m[1];
    }
    try { return sessionStorage.getItem('setup-token') || ''; } catch (e) { return ''; }
  }

  async function api(method, path, body) {
    const opts = { method, cache: 'no-store', headers: { 'X-Setup-Token': S.token } };
    if (body !== undefined) {
      opts.headers['Content-Type'] = 'application/json';
      opts.body = JSON.stringify(body);
    }
    let r;
    try {
      r = await fetch('api/' + path, opts);
    } catch (e) {
      return { ok: false, status: 0, data: { error: 'The setup server does not answer. Is it still running?' } };
    }
    let data = {};
    try { data = await r.json(); } catch (e) { data = { error: 'The server sent no answer.' }; }
    return { ok: r.ok, status: r.status, data };
  }

  function el(tag, attrs, ...kids) {
    const n = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs || {})) {
      if (v === undefined || v === null || v === false || v === '') continue;
      if (k === 'class') n.className = v;
      else if (k === 'text') n.textContent = v;
      else n.setAttribute(k, v === true ? '' : String(v));
    }
    for (const kid of kids) if (kid !== null && kid !== undefined) n.append(kid);
    return n;
  }

  function status(text, bad) {
    $('status').textContent = text || '';
    $('status').classList.toggle('bad', !!bad);
  }

  function busy(on) {
    S.busy = on;
    $('next').disabled = on;
    $('prev').disabled = on;
  }

  // -- loading ----------------------------------------------------------

  async function load(what) {
    const [p, a] = await Promise.all([
      what.phases ? api('GET', 'phases') : null,
      api('GET', 'answers'),
    ]);
    for (const r of [p, a]) {
      if (r && !r.ok) { status(r.data.error || 'The server refused.', true); return false; }
    }
    if (p) {
      S.phases = p.data.phases;
      S.finish = p.data.finish;
      S.context = p.data.context;
    }
    S.values = a.data.values;
    return true;
  }

  // -- a phase ----------------------------------------------------------

  // A pick is "kind:address" (setup_accounts.py); the mail is read from
  // the mail-account answer, else the first pick (setup_questions.mail_pick).
  const kindOf = (v) => String(v || '').split(':')[0];
  const picks = (vals) => [].concat(vals.accounts || []);
  const mailPick = (vals) => (picks(vals).includes(vals['mail-account']) ? vals['mail-account'] : picks(vals)[0]);

  function holds(cond, vals) {
    return [].concat(cond || []).every((c) => {
      const got = vals[c.key];
      if ('is' in c) return got === c.is;
      if ('in' in c) return c.in.includes(got);
      if ('not_in' in c) return !c.not_in.includes(got);
      if ('has' in c) return [].concat(got || []).some((v) => kindOf(v) === c.has);
      if ('mail' in c) return kindOf(mailPick(vals)) === c.mail;
      if ('picks_over' in c) return [].concat(got || []).length > c.picks_over;
      return true;
    });
  }

  // The accounts list: one box per account this computer knows, a row to
  // add one, and the Mac's line with its button when Mail and Calendar
  // were not read.
  function accountsField(q, id, v) {
    const set = el('fieldset', { class: 'choices accounts' }, el('legend', { class: 'label', text: q.label }));
    const on = [].concat(v || []);
    for (const o of q.options) {
      const box = el('input', { type: 'checkbox', name: id, value: o.value, disabled: !o.pickable });
      box.checked = o.pickable && on.includes(o.value);
      set.append(el('label', { class: 'choice' + (o.pickable ? '' : ' off') }, box,
        el('span', { text: o.label + (o.where ? ` (${o.where})` : '') + (o.note ? `. ${o.note}` : '') })));
    }
    const extra = on.find((p) => !q.options.some((o) => o.value === p)) || '';
    const kind = el('select', { id: id + '-kind', 'aria-label': 'Kind of account' },
      ...q.kinds.map((k) => el('option', { value: k.value, text: k.label })));
    kind.value = kindOf(extra) || q.kinds[0].value;
    const addr = el('input', { id: id + '-add', type: 'text', inputmode: 'email', autocomplete: 'off',
      autocapitalize: 'off', spellcheck: 'false', placeholder: 'Another account: you@example.edu',
      'aria-label': 'Another account' });
    addr.value = extra.split(':').slice(1).join(':');
    set.append(el('div', { class: 'add' }, kind, addr), el('p', { class: 'help', text: q.more }));
    if (q.mac) {
      set.append(el('p', { class: 'help', text: q.mac.say }));
      if (q.mac.can_ask && q.mac.before) set.append(el('p', { class: 'help', text: q.mac.before }));
      if (q.mac.can_ask) {
        const b = el('button', { type: 'button', class: 'link', text: "Look in this Mac's Mail and Calendar (macOS asks on this Mac's screen)" });
        b.addEventListener('click', () => askMac(q));
        set.append(b);
      }
    }
    return set;
  }

  function readAccounts(q) {
    const id = 'f-' + q.key;
    const on = [...$('fields').querySelectorAll(`input[name="${id}"]:checked`)].map((b) => b.value);
    const addr = $(id + '-add').value.trim();
    return addr ? [...on, `${$(id + '-kind').value}:${addr}`] : on;
  }

  async function askMac(q) {
    if (S.busy) return;
    const ph = list()[S.idx];
    for (const x of shown(ph)) S.values[x.key] = x.kind === 'accounts' ? readAccounts(x) : readField(x);
    busy(true);
    status("Waiting for your answer on this Mac's screen...");
    const r = await api('POST', 'accounts/mac', {});
    busy(false);
    if (!r.ok) { status(r.data.error || 'The Mac was not read.', true); return; }
    Object.assign(q, r.data);
    status('');
    showPhase();
  }

  // A choice made from the picks (choices_from) gets them as its radios.
  function pickRadios(q, row, vals) {
    const id = 'f-' + q.key;
    const want = picks(vals).join('|');
    if (row.dataset.picks === want) return;
    row.dataset.picks = want;
    const was = (row.querySelector('input:checked') || {}).value || S.values[q.key];
    const labels = Object.fromEntries((list()[S.idx].questions.find((x) => x.kind === 'accounts') || { options: [] })
      .options.map((o) => [o.value, o.label]));
    const set = row.querySelector('fieldset');
    set.replaceChildren(set.querySelector('legend'), ...picks(vals).map((p) => {
      const r = el('input', { type: 'radio', name: id, value: p });
      r.checked = p === was;
      return el('label', { class: 'choice' }, r, el('span', { text: labels[p] || p }));
    }));
    if (!set.querySelector('input:checked') && set.querySelector('input')) set.querySelector('input').checked = true;
  }

  function fill(label, vals) {
    return label.replace(/\{([a-z0-9-]+)\}/g, (_, k) => String(vals[k] || '...'));
  }

  function field(q) {
    const id = 'f-' + q.key;
    const v = S.values[q.key];
    const row = el('div', { class: 'field', 'data-key': q.key });
    if (q.notice) {
      row.append(el('div', { class: 'notice', role: 'note' },
        ...q.notice.split('\n').map((p) => el('p', { text: p }))));
    }
    // Why the question is asked and how the answer helps, then its help.
    const why = q.why ? [el('p', { class: 'why' }, el('strong', { text: 'Why: ' }), el('span', { text: q.why }))] : [];
    const help = [...why, ...[...(q.help || []), q.hint, q.kind === 'list' ? 'Separate them with commas.' : '']
      .filter(Boolean).map((t) => el('p', { class: 'help', text: t }))];
    if (q.later) help.push(el('p', { class: 'later', text: q.later.text }));
    if (q.kind === 'yesno') {
      const box = el('input', { type: 'checkbox', id, name: id });
      box.checked = v === true;
      row.append(...help, el('label', { class: 'check' }, box, el('span', { class: 'label', text: q.label })));
    } else if (q.kind === 'accounts') {
      row.append(...help, accountsField(q, id, v));
    } else if (q.kind === 'choice') {
      const set = el('fieldset', { class: 'choices' }, el('legend', { class: 'label', text: q.label }));
      for (const c of q.choices) {
        const r = el('input', { type: 'radio', name: id, value: c.value });
        r.checked = v === c.value;
        set.append(el('label', { class: 'choice' }, r, el('span', { text: c.label })));
      }
      row.append(...help, set);
    } else {
      const mode = { email: 'email', emails: 'email', url: 'url' }[q.check] || (q.kind === 'int' ? 'numeric' : '');
      const input = el('input', {
        id, name: id, type: q.kind === 'secret' ? 'password' : (q.kind === 'time' ? 'time' : 'text'),
        inputmode: mode, autocomplete: q.kind === 'secret' ? 'new-password' : 'off',
        autocapitalize: 'off', spellcheck: 'false',
        placeholder: q.kind === 'secret' ? 'Not shown again; type it to set it' : q.example,
      });
      input.value = Array.isArray(v) ? v.join(', ') : (v === undefined || v === null ? '' : String(v));
      row.append(el('label', { class: 'label', for: id, text: q.label + (q.required ? ' (required)' : '') }),
        ...help, input);
    }
    row.append(el('p', { class: 'err', id: id + '-err', hidden: true }));
    return row;
  }

  function readField(q) {
    if (q.kind === 'accounts') return readAccounts(q);
    const item = $('phase').elements.namedItem('f-' + q.key);
    if (!item) return '';
    if (q.kind === 'yesno') return item.checked;
    return item.value;
  }

  // Shows the questions whose condition holds for the answers above them,
  // the way the server walks the phase; returns those answers.
  function refresh() {
    const ph = list()[S.idx];
    const vals = {};
    for (const q of shown(ph)) {
      const row = $('fields').querySelector(`[data-key="${q.key}"]`);
      row.hidden = !holds(q.when, vals);
      if (q.choices_from && !row.hidden) pickRadios(q, row, vals);
      const label = row.querySelector('.label');
      if (label && (q.variants || q.label.includes('{'))) {
        // The first variant whose condition holds names the question.
        const v = (q.variants || []).find((x) => holds(x.when, vals));
        label.textContent = fill(v ? v.label : q.label, vals)
          + (label.tagName === 'LABEL' && q.required ? ' (required)' : '');
      }
      if (!row.hidden) vals[q.key] = readField(q);
    }
    return vals;
  }

  function showPhase() {
    const ph = list()[S.idx];
    $('phase').hidden = false;
    $('finish').hidden = true;
    $('title').textContent = ph.title;
    $('intro').replaceChildren(...ph.intro.map((t) => el('p', { text: t })));
    if (ph.why) {
      $('intro').append(el('p', { class: 'why' }, el('strong', { text: 'Why this step: ' }), el('span', { text: ph.why })));
    }
    if (ph.id === 'profile' && S.context.acknowledged_on) {
      $('intro').append(el('p', { text: `You accepted the notice on ${S.context.acknowledged_on}.` }));
    }
    $('fields').replaceChildren(...shown(ph).map(field));
    $('phase-error').hidden = true;
    refresh();
    $('step').textContent = `Step ${S.idx + 1} of ${list().length + 1}`;
    $('prev').hidden = S.idx === 0;
    $('next').textContent = S.idx === list().length - 1 ? 'Finish' : 'Next';
    moreLink();
    window.scrollTo(0, 0);
  }

  // The link between the first-run questions and the full list.
  function moreLink() {
    const later = S.phases.reduce((n, p) => n + p.questions.filter((q) => q.later).length, 0);
    $('more').hidden = !later;
    $('more').textContent = S.all ? 'Only the first-run questions'
      : `More questions: the full list (${later} more, each with its default now)`;
  }

  function toggleMore() {
    if (S.busy) return;
    const here = S.idx < list().length ? list()[S.idx].id : null;
    S.all = !S.all;
    const ids = list().map((p) => p.id);
    if (here && ids.includes(here)) S.idx = ids.indexOf(here);
    else if (S.all) S.idx = Math.max(0, S.phases.findIndex((p) => !p.first_run));
    else S.idx = Math.min(S.idx, ids.length - 1);
    status('');
    showPhase();
  }

  function showErrors(errors, message) {
    let first = null;
    const loose = [];
    for (const [key, text] of Object.entries(errors || {})) {
      const slot = $(`f-${key}-err`);
      if (!slot) { loose.push(text); continue; }
      slot.textContent = text;
      slot.hidden = false;
      slot.parentElement.classList.add('invalid');
      first = first || slot.parentElement;
    }
    if (loose.length || !first) {
      $('phase-error').textContent = [message, ...loose].filter(Boolean).join(' ');
      $('phase-error').hidden = false;
    }
    (first || $('phase-error')).scrollIntoView({ block: 'center' });
    const input = first && first.querySelector('input');
    if (input) input.focus({ preventScroll: true });
  }

  async function next() {
    if (S.busy) return;
    if (S.idx >= list().length) { await done(); return; }
    const ph = list()[S.idx];
    const answers = refresh();
    for (const n of $('fields').querySelectorAll('.err')) n.hidden = true;
    for (const n of $('fields').querySelectorAll('.invalid')) n.classList.remove('invalid');
    $('phase-error').hidden = true;
    busy(true);
    status([answers['mail-account'] || answers.accounts || ''].flat().some((a) => a.startsWith('mac:')) ? "Saving. If macOS asks a question, answer it on this Mac's screen..." : 'Saving...');
    const r = await api('POST', 'answers', { phase: ph.id, answers });
    busy(false);
    if (!r.ok) {
      status('');
      showErrors(r.data.errors, r.data.error);
      return;
    }
    const saved = (r.data.saved || []).map((p) => p.split('/').pop());
    // The profile, the kind of work, the chat platform and the mailbox
    // decide what the later screens ask.
    if (!(await load({ phases: ['profile', 'identity', 'chat', 'auth'].includes(ph.id) }))) return;
    status([saved.length ? `Saved ${saved.join(', ')}.` : 'Saved.', ...r.data.damaged, ...r.data.kept].join(' '));
    const id = ph.id;
    S.idx = list().findIndex((p) => p.id === id) + 1;
    if (S.idx < list().length) showPhase(); else await finish();
  }

  function prev() {
    if (S.busy || S.idx === 0) return;
    S.idx -= 1;
    status('');
    showPhase();
  }

  // -- the end ----------------------------------------------------------

  async function finish() {
    $('phase').hidden = true;
    $('finish').hidden = false;
    $('step').textContent = `Step ${list().length + 1} of ${list().length + 1}`;
    $('prev').hidden = false;
    $('next').textContent = 'Done';
    moreLink();
    window.scrollTo(0, 0);
    busy(true);
    const r = await api('POST', 'answers', { phase: 'state', answers: {} });
    // The steps follow the answers (the profile, the Outlook method).
    const loaded = r.ok && await load({ phases: true });
    busy(false);
    if (!r.ok) { status(r.data.error, true); return; }
    if (r.data.damaged.length) status(r.data.damaged.join(' '));
    if (!loaded) return;
    $('steps').replaceChildren(...S.finish.map((s) => el('li', {},
      el('h3', { text: s.title }),
      s.why ? el('p', { class: 'why' }, el('strong', { text: 'Why: ' }), el('span', { text: s.why })) : null,
      s.items ? el('ul', {}, ...s.items.map((t) => el('li', { text: t }))) : null, el('p', { text: s.text }),
      ...s.commands.map((c) => el('pre', { class: 'cmd' }, el('code', { text: c }))))));
    await doctor();
  }

  async function doctor() {
    if (S.busy) return;
    busy(true);
    $('again').disabled = true;
    $('rows').replaceChildren();
    $('summary').textContent = 'Running the checklist...';
    const r = await api('POST', 'doctor', {});
    busy(false);
    $('again').disabled = false;
    if (!r.ok) { $('summary').textContent = r.data.error || 'The checklist did not run.'; return; }
    const d = r.data;
    $('summary').textContent = `${d.pass} ok, ${d.warn} to look at, ${d.fail} to fix` + (d.info ? `, ${d.info} left at their defaults` : '');
    const mark = { PASS: 'ok', INFO: 'ok', WARN: 'warn', FAIL: 'fail' };
    // What to fix first: the FAIL rows, then the warnings, in the doctor's order.
    const rank = { FAIL: 0, WARN: 1, INFO: 2, PASS: 3 };
    const rows = d.results.slice().sort((a, b) => (rank[a.status] ?? 1) - (rank[b.status] ?? 1));
    $('rows').replaceChildren(...rows.map((row) => el('li', { class: 'row ' + (mark[row.status] || 'warn') },
      el('span', { class: 'mark', text: row.status === 'INFO' ? 'info' : mark[row.status] || row.status }),
      el('span', { class: 'name', text: row.name }),
      row.detail ? el('span', { class: 'detail', text: row.detail }) : null,
      (row.status === 'WARN' || row.status === 'FAIL') && row.fix ? el('span', { class: 'fix', text: 'Fix: ' + row.fix }) : null)));
  }

  async function done() {
    busy(true);
    const r = await api('POST', 'done', {});
    busy(false);
    if (!r.ok) { status(r.data.error, true); return; }
    try { sessionStorage.removeItem('setup-token'); } catch (e) { /* storage off */ }
    status('');
    $('finish').hidden = true;
    $('nav').hidden = true;
    $('more').hidden = true;
    $('step').textContent = '';
    $('bye').hidden = false;
  }

  function back() {
    if (S.idx >= list().length) { S.idx = list().length - 1; status(''); showPhase(); } else prev();
  }

  async function start() {
    $('next').addEventListener('click', next);
    $('prev').addEventListener('click', back);
    $('again').addEventListener('click', doctor);
    $('more').addEventListener('click', toggleMore);
    $('phase').addEventListener('submit', (e) => { e.preventDefault(); next(); });
    $('phase').addEventListener('input', refresh);
    $('phase').addEventListener('change', refresh);
    S.token = readToken();
    if (!S.token) {
      status('Open the address the terminal printed, with its #t= part.', true);
      $('nav').hidden = true;
      return;
    }
    busy(true);
    status('Loading...');
    const ok = await load({ phases: true });
    busy(false);
    if (!ok) { $('nav').hidden = true; return; }
    status('');
    showPhase();
  }

  start();
})();

const state = {
  view: 'switches',
  filter: 'all',
  switches: [],
  channels: [],
  events: [],
  counts: {},
  serverOffset: 0,
  pickedChannels: new Set(),
};

const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => Array.from(el.querySelectorAll(s));

function esc(s) {
  return String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}

function icons() {
  if (window.lucide) window.lucide.createIcons();
}

function toast(msg, isErr = false) {
  const el = document.createElement('div');
  el.className = 'toast' + (isErr ? ' err' : '');
  el.textContent = msg;
  $('#toast').appendChild(el);
  setTimeout(() => el.remove(), 3600);
}

async function api(path, opts = {}) {
  const res = await fetch(path, {
    ...opts,
    headers: { 'Content-Type': 'application/json', ...(opts.headers || {}) },
  });
  if (res.status === 401) { window.location = '/login'; throw new Error('unauthorized'); }
  const data = await res.json().catch(() => ({}));
  if (!res.ok && !data.error) data.error = 'HTTP ' + res.status;
  return { status: res.status, ...data, _rawOk: res.ok };
}

function now() { return Date.now() / 1000 + state.serverOffset; }

function fmtDur(sec) {
  sec = Math.max(0, Math.floor(sec));
  const d = Math.floor(sec / 86400), h = Math.floor(sec % 86400 / 3600), m = Math.floor(sec % 3600 / 60), s = sec % 60;
  const pad = n => String(n).padStart(2, '0');
  if (d > 0) return `${d}d ${pad(h)}:${pad(m)}`;
  return (h > 0 ? pad(h) + ':' : '') + pad(m) + ':' + pad(s);
}

function fmtDurLong(sec) {
  sec = Math.max(0, Math.round(sec));
  const h = Math.floor(sec / 3600), m = Math.floor(sec % 3600 / 60);
  if (h >= 24) return `${Math.floor(h / 24)}d ${h % 24}h`;
  if (h > 0) return `${h}h ${m}m`;
  if (m > 0) return `${m}m`;
  return `${sec}s`;
}

function fmtAgo(ts) {
  const diff = Math.floor(now() - ts);
  if (diff < 5) return 'just now';
  if (diff < 60) return `${diff}s ago`;
  if (diff < 3600) return `${Math.floor(diff / 60)}m ago`;
  if (diff < 86400) return `${Math.floor(diff / 3600)}h ago`;
  return `${Math.floor(diff / 86400)}d ago`;
}

function fmtDate(ts) {
  return new Date(ts * 1000).toISOString().replace('T', ' ').slice(5, 16) + ' UTC';
}

async function loadOverview(quiet = false) {
  let data;
  try {
    data = await api('/api/overview');
  } catch (e) {
    if (!quiet) toast('connection lost', true);
    return;
  }
  if (!data.switches) return;
  state.serverOffset = data.now - Date.now() / 1000;
  state.switches = data.switches;
  state.counts = data.counts || {};
  state.events = data.events || [];
  renderStats();
  renderSwitches();
  renderEvents();
}

function renderStats() {
  const c = state.counts;
  const items = [
    ['total switches', state.switches.length, ''],
    ['armed', c.armed || 0, 'c-armed'],
    ['in grace', c.grace || 0, 'c-grace'],
    ['triggered', c.triggered || 0, 'c-triggered'],
    ['paused', c.paused || 0, 'c-paused'],
  ];
  $('#stats').innerHTML = items.map(([label, val, cls]) =>
    `<div class="stat"><div class="stat-label">${label}</div><div class="stat-val ${cls}">${val}</div></div>`
  ).join('');
}

function switchCardHtml(s) {
  const chCount = (s.channel_ids || []).length;
  return `
  <article class="card st-${s.state}" data-card="${s.id}" data-state="${s.state}">
    <div class="card-top">
      <div class="card-name" data-detail="${s.id}" title="open details">${esc(s.name)}</div>
      <span class="badge ${s.state}" data-badge="${s.id}">${s.state}</span>
    </div>
    <div class="timer" data-timer="${s.id}">--:--</div>
    <div class="timer-label" data-label="${s.id}"></div>
    <div class="bar"><div class="bar-fill" data-bar="${s.id}" style="width:0%"></div></div>
    <div class="card-actions">
      <button class="btn primary" data-act="checkin" data-id="${s.id}"><i data-lucide="check"></i>check in</button>
      <button class="btn" data-act="pause" data-id="${s.id}" title="${s.state === 'paused' ? 'resume' : 'pause'}">
        <i data-lucide="${s.state === 'paused' ? 'play' : 'pause'}"></i>
      </button>
      <button class="btn" data-act="test" data-id="${s.id}" title="send test alert"><i data-lucide="send"></i></button>
      <button class="btn" data-act="edit" data-id="${s.id}" title="edit"><i data-lucide="settings-2"></i></button>
    </div>
    ${s.note ? `<div class="card-note">${esc(s.note)}</div>` : ''}
    <div class="mono dim" style="font-size:10px; margin-top:10px; display:flex; justify-content:space-between">
      <span>every ${fmtDurLong(s.interval_seconds)}${s.grace_seconds ? ' · grace ' + fmtDurLong(s.grace_seconds) : ''}</span>
      <span>${chCount} ch</span>
    </div>
  </article>`;
}

function renderSwitches() {
  const list = state.switches.filter(s => state.filter === 'all' || s.state === state.filter);
  const box = $('#switchesContainer');
  if (!list.length) {
    const isAny = state.switches.length === 0;
    box.innerHTML = `<div class="empty">
      <h3>${isAny ? 'no switches yet' : 'nothing in this state'}</h3>
      <div>${isAny ? 'create a dead man\'s switch: set a deadline, write the message to send when it fires, and keep checking in.' : 'switch the filter above to see other timers.'}</div>
    </div>`;
  } else {
    box.innerHTML = `<div class="grid">${list.map(switchCardHtml).join('')}</div>`;
  }
  icons();
  updateTimers();
}

function updateTimers() {
  const tNow = now();
  for (const s of state.switches) {
    const el = document.querySelector(`[data-timer="${s.id}"]`);
    if (!el) continue;
    const card = el.closest('.card');
    const label = document.querySelector(`[data-label="${s.id}"]`);
    const bar = document.querySelector(`[data-bar="${s.id}"]`);
    const badge = document.querySelector(`[data-badge="${s.id}"]`);
    const graceEnd = s.next_due_at + s.grace_seconds;
    if (s.state === 'paused') {
      el.textContent = fmtDur(s.paused_remaining || 0);
      label.textContent = `paused · resumes with ${fmtDur(s.paused_remaining || 0)} remaining`;
      bar.style.width = '0%';
      continue;
    }
    if (s.state === 'triggered') {
      const since = tNow - (s.triggered_at || s.next_due_at);
      el.textContent = 'TRIGGERED';
      el.style.color = 'var(--danger)';
      label.textContent = s.acked_at
        ? `fired ${fmtAgo(s.triggered_at || s.next_due_at)} · acknowledged ${fmtAgo(s.acked_at)}`
        : `fired ${fmtAgo(s.triggered_at || s.next_due_at)} · alerting (${fmtDurLong(since)} ago)`;
      bar.style.width = '100%';
    } else if (s.state === 'grace' || (tNow >= s.next_due_at && s.grace_seconds > 0)) {
      const rem = Math.max(0, graceEnd - tNow);
      el.textContent = fmtDur(rem);
      el.style.color = 'var(--warn)';
      label.textContent = 'grace period left before alerts fire';
      bar.style.width = Math.min(100, Math.max(0, (1 - rem / (s.grace_seconds || 1)) * 100)) + '%';
    } else {
      const rem = Math.max(0, s.next_due_at - tNow);
      el.textContent = fmtDur(rem);
      el.style.color = '';
      label.textContent = `last check-in ${fmtAgo(s.last_checkin_at)}`;
      bar.style.width = Math.min(100, Math.max(0, (1 - rem / s.interval_seconds) * 100)) + '%';
    }
  }
}

function renderEvents() {
  const box = $('#eventsContainer');
  if (!state.events.length) {
    box.innerHTML = `<div class="empty"><h3>quiet for now</h3><div>check-ins, grace periods and alerts will appear here.</div></div>`;
    return;
  }
  box.innerHTML = `<div class="feed">${state.events.map(e => `
    <div class="ev">
      <span class="dim mono">${fmtDate(e.created_at).slice(6)}</span>
      <span class="ev-type ${esc(e.type)}">${esc(e.type)}</span>
      <span class="muted">${esc(e.switch_name || '—')}</span>
      <span class="ev-detail muted">${esc(e.detail || '')}</span>
    </div>`).join('')}</div>`;
}

async function loadChannels() {
  const data = await api('/api/channels');
  if (Array.isArray(data)) state.channels = data;
  renderChannels();
}

function renderChannels() {
  const box = $('#channelsContainer');
  if (!state.channels.length) {
    box.innerHTML = `<div class="empty">
      <h3>no channels configured</h3>
      <div>add a webhook (discord, slack, anything), a telegram bot, or an ntfy topic to receive alerts.</div>
    </div>`;
  } else {
    box.innerHTML = `<div class="list">${state.channels.map(c => `
      <div class="row">
        <div style="display:flex; align-items:center; gap:10px">
          <span class="tag">${esc(c.kind)}</span>
          <strong>${esc(c.name)}</strong>
          <span class="muted mono" style="font-size:11px">${esc(channelSummary(c))}</span>
        </div>
        <div style="display:flex; gap:6px">
          <button class="btn sm" data-ctest="${c.id}">test</button>
          <button class="btn sm" data-cedit="${c.id}">edit</button>
          <button class="btn sm danger" data-cdel="${c.id}">delete</button>
        </div>
      </div>`).join('')}</div>`;
  }
  icons();
}

function channelSummary(c) {
  if (c.kind === 'webhook') return c.config.url || '';
  if (c.kind === 'telegram') return 'chat ' + (c.config.chat_id || '?');
  if (c.kind === 'ntfy') return (c.config.server || 'https://ntfy.sh') + '/' + (c.config.topic || '');
  return '';
}

function switchView(view) {
  state.view = view;
  $$('#topnav .navbtn[data-view]').forEach(b => b.classList.toggle('active', b.dataset.view === view));
  ['switches', 'channels', 'events', 'settings'].forEach(v => {
    $(`#view-${v}`).style.display = v === view ? '' : 'none';
  });
  if (view === 'channels') loadChannels();
  if (view === 'events' || view === 'switches') loadOverview(true);
}

// ---------------- modal helpers ----------------

function openModal(html, wide = false) {
  const box = $('#modalBox');
  box.classList.toggle('wide', wide);
  box.innerHTML = html;
  $('#modalOverlay').classList.add('open');
  icons();
}

function closeModal() {
  $('#modalOverlay').classList.remove('open');
  $('#modalBox').innerHTML = '';
}

$('#modalOverlay').addEventListener('click', e => { if (e.target.id === 'modalOverlay') closeModal(); });
document.addEventListener('keydown', e => { if (e.key === 'Escape') closeModal(); });

// ---------------- switch form / detail ----------------

function durInputs(prefix, seconds) {
  const d = Math.floor(seconds / 86400), h = Math.floor(seconds % 86400 / 3600), m = Math.floor(seconds % 3600 / 60);
  return `<div style="display:grid; grid-template-columns:1fr 1fr 1fr; gap:8px">
    <div><input class="inp" type="number" min="0" max="365" id="${prefix}d" value="${d}"><div class="hint">days</div></div>
    <div><input class="inp" type="number" min="0" max="23" id="${prefix}h" value="${h}"><div class="hint">hours</div></div>
    <div><input class="inp" type="number" min="0" max="59" id="${prefix}m" value="${m}"><div class="hint">minutes</div></div>
  </div>`;
}

function readDur(prefix) {
  const d = Number($(`#${prefix}d`).value || 0), h = Number($(`#${prefix}h`).value || 0), m = Number($(`#${prefix}m`).value || 0);
  return d * 86400 + h * 3600 + m * 60;
}

function openSwitchForm(sw = null) {
  state.pickedChannels = new Set(sw ? sw.channel_ids : state.channels.map(c => c.id));
  const title = sw ? 'edit switch' : 'new dead man\'s switch';
  openModal(`
    <div class="modal-head">
      <div class="modal-title">${title}</div>
      <button class="xbtn" onclick="closeModal()">×</button>
    </div>
    <form id="switchForm">
      <label class="lbl">name</label>
      <input class="inp" id="swName" maxlength="80" required value="${esc(sw ? sw.name : '')}" placeholder="e.g. daily proof of life">
      <label class="lbl">check-in interval</label>
      ${durInputs('swInt', sw ? sw.interval_seconds : 86400)}
      <div class="hint">minimum 10 minutes is recommended; technical minimum 10s for testing</div>
      <div class="form-row" style="margin-top:8px">
        <div>
          <label class="lbl">grace period</label>
          ${durInputs('swGr', sw ? sw.grace_seconds : 3600)}
        </div>
        <div>
          <label class="lbl">reminder repeat</label>
          ${durInputs('swRm', sw ? sw.remind_seconds : 21600)}
        </div>
      </div>
      <label class="lbl">message to send when triggered</label>
      <textarea class="inp" id="swMsg" placeholder="if this fired, something happened to me. last known context: ...">${esc(sw ? sw.message : '')}</textarea>
      <label class="lbl">private note (visible on your dashboard only)</label>
      <input class="inp" id="swNote" maxlength="500" value="${esc(sw ? sw.note : '')}" placeholder="optional context for yourself">
      <label class="lbl">delivery channels</label>
      <div class="chan-picks" id="swChans"></div>
      <div class="hint" style="margin-top:4px"><a href="#" id="manageChLink" class="ac">manage channels</a> (telegram bot token / webhook url)</div>
      <div style="display:flex; gap:8px; margin-top:20px">
        <button class="btn primary" type="submit" style="flex:1">${sw ? 'save changes' : 'arm switch'}</button>
        <button class="btn" type="button" onclick="closeModal()">cancel</button>
      </div>
    </form>
  `);
  renderChanPicks();
  $('#manageChLink').onclick = e => { e.preventDefault(); closeModal(); switchView('channels'); };
  $('#switchForm').onsubmit = async e => {
    e.preventDefault();
    const interval_seconds = readDur('swInt');
    if (interval_seconds < 10) { toast('interval must be at least 10 seconds', true); return; }
    const body = {
      name: $('#swName').value,
      message: $('#swMsg').value,
      note: $('#swNote').value,
      interval_seconds,
      grace_seconds: readDur('swGr'),
      remind_seconds: readDur('swRm'),
      channel_ids: Array.from(state.pickedChannels),
    };
    const res = await api(sw ? `/api/switches/${sw.id}` : '/api/switches', {
      method: sw ? 'PATCH' : 'POST',
      body: JSON.stringify(body),
    });
    if (res.error || !res.ok) { toast(res.error || 'failed to save', true); return; }
    closeModal();
    toast(sw ? 'switch updated' : 'switch armed');
    loadOverview(true);
  };
}

function renderChanPicks() {
  const box = $('#swChans');
  if (!box) return;
  if (!state.channels.length) {
    box.innerHTML = `<span class="dim" style="font-size:12px">no channels yet — alerts will only be visible on the status page until you add one</span>`;
    return;
  }
  box.innerHTML = state.channels.map(c => `<div class="chan-pick ${state.pickedChannels.has(c.id) ? 'on' : ''}" data-pick="${c.id}">${esc(c.name)} <span class="dim">${esc(c.kind)}</span></div>`).join('');
  $$('[data-pick]', box).forEach(el => {
    el.onclick = () => {
      const id = Number(el.dataset.pick);
      if (state.pickedChannels.has(id)) state.pickedChannels.delete(id); else state.pickedChannels.add(id);
      el.classList.toggle('on', state.pickedChannels.has(id));
    };
  });
}

async function openSwitchDetail(id) {
  const s = await api(`/api/switches/${id}`);
  if (!s || s.error) { toast('not found', true); return; }
  openModal(`
    <div class="modal-head">
      <div class="modal-title">${esc(s.name)}</div>
      <button class="xbtn" onclick="closeModal()">×</button>
    </div>
    <div class="kv">
      <span class="muted">state</span><span><span class="badge ${s.state}">${s.state}</span></span>
      <span class="muted">interval</span><span class="mono">${fmtDurLong(s.interval_seconds)} · grace ${fmtDurLong(s.grace_seconds)}</span>
      <span class="muted">last check-in</span><span class="mono">${fmtDate(s.last_checkin_at)}</span>
      ${s.message ? `<span class="muted">alert text</span><span>${esc(s.message)}</span>` : ''}
    </div>
    <label class="lbl">check-in link (give to yourself / cron / phone shortcut)</label>
    <div class="copybox"><input readonly value="${esc(s.checkin_url)}"><button class="btn sm" data-copy="${esc(s.checkin_url)}">copy</button></div>
    <label class="lbl">public status page (read-only, for trusted people)</label>
    <div class="copybox"><input readonly value="${esc(s.status_url)}"><button class="btn sm" data-copy="${esc(s.status_url)}">copy</button></div>
    <div class="hint">POST to the same check-in url via <code>/api/public/${esc(s.checkin_token)}/checkin</code> works without login.</div>

    <div style="display:flex; gap:6px; flex-wrap:wrap; margin:16px 0 20px">
      <button class="btn" id="dCheckin"><i data-lucide="check"></i>check in now</button>
      ${s.state === 'triggered' ? `<button class="btn" id="dAck"><i data-lucide="bell-off"></i>${s.acked_at ? 'acknowledged' : 'acknowledge (silence reminders)'}</button>` : ''}
      <button class="btn" id="dTest">send test alert</button>
      <button class="btn" id="dEdit">edit</button>
      <button class="btn" id="dRotate">rotate secret links</button>
      <button class="btn danger" id="dDelete">delete</button>
    </div>

    <div class="section-title" style="font-size:13px; margin-bottom:8px">recent deliveries</div>
    ${s.deliveries.length ? `<div class="feed" style="margin-bottom:16px">${s.deliveries.map(d => `
      <div class="row" style="padding:8px 12px">
        <span class="tag" style="color:${d.status === 'success' ? 'var(--ac)' : d.status === 'failed' ? 'var(--danger)' : 'var(--warn)'}">${d.status}</span>
        <span style="flex:1">${esc(d.channel_name)} <span class="dim">(${esc(d.event_type)})</span></span>
        <span class="mono dim" style="font-size:11px">${d.attempts} try · ${d.http_status || '-'}</span>
      </div>`).join('')}</div>` : `<div class="dim" style="font-size:12px; margin-bottom:16px">no deliveries yet</div>`}

    <div class="section-title" style="font-size:13px; margin-bottom:8px">event history</div>
    <div class="feed">${s.events.map(e => `<div class="ev"><span class="dim mono">${fmtDate(e.created_at).slice(6)}</span><span class="ev-type ${esc(e.type)}">${esc(e.type)}</span><span></span><span class="ev-detail muted">${esc(e.detail || '')}</span></div>`).join('')}</div>
  `, true);

  $$('[data-copy]').forEach(b => b.onclick = () => {
    navigator.clipboard.writeText(b.dataset.copy).then(() => toast('link copied')).catch(() => toast('copy failed', true));
  });
  $('#dCheckin').onclick = () => doCheckin(id);
  $('#dTest').onclick = () => doTest(id);
  $('#dEdit').onclick = async () => { await loadChannels(); closeModal(); openSwitchForm(s); };
  const ack = $('#dAck');
  if (ack) ack.onclick = async () => {
    await api(`/api/switches/${id}/ack`, { method: 'POST', body: '{}' });
    toast('reminders silenced until next check-in');
    loadOverview(true); closeModal();
  };
  $('#dRotate').onclick = async () => {
    await api(`/api/switches/${id}/rotate`, { method: 'POST', body: '{}' });
    toast('secret links rotated');
    openSwitchDetail(id); loadOverview(true);
  };
  $('#dDelete').onclick = async () => {
    if (!confirm(`delete switch "${s.name}" permanently?`)) return;
    await api(`/api/switches/${id}`, { method: 'DELETE' });
    closeModal(); toast('switch deleted'); loadOverview(true);
  };
}

async function doCheckin(id) {
  const res = await api(`/api/switches/${id}/checkin`, { method: 'POST', body: '{}' });
  if (!res.ok) { toast(res.error || 'check-in failed', true); return; }
  toast('checked in — timer reset');
  closeModal();
  loadOverview(true);
}

async function doTest(id) {
  toast('sending test alert…');
  const res = await api(`/api/switches/${id}/test`, { method: 'POST', body: '{}' });
  if (!res.results || !res.results.length) { toast('no channels attached to this switch', true); return; }
  const okCount = res.results.filter(r => r.status === 'success').length;
  toast(`test delivered: ${okCount}/${res.results.length} succeeded`, okCount !== res.results.length);
  loadOverview(true);
}

// ---------------- channel form ----------------

function openChannelForm(ch = null) {
  const kind = ch ? ch.kind : 'webhook';
  const cfg = ch ? ch.config : {};
  openModal(`
    <div class="modal-head">
      <div class="modal-title">${ch ? 'edit channel' : 'add delivery channel'}</div>
      <button class="xbtn" onclick="closeModal()">×</button>
    </div>
    <form id="chanForm">
      <label class="lbl">name</label>
      <input class="inp" id="chName" required maxlength="80" value="${esc(ch ? ch.name : '')}" placeholder="e.g. my telegram DM, discord webhook">
      <label class="lbl">type</label>
      <select class="inp" id="chKind" ${ch ? 'disabled' : ''}>
        <option value="webhook" ${kind === 'webhook' ? 'selected' : ''}>webhook (POST JSON)</option>
        <option value="telegram" ${kind === 'telegram' ? 'selected' : ''}>telegram bot message</option>
        <option value="ntfy" ${kind === 'ntfy' ? 'selected' : ''}>ntfy.sh push notification</option>
      </select>
      <div id="chFields"></div>
      <label class="lbl">custom message template (optional)</label>
      <input class="inp mono" id="chTpl" style="font-size:11px" placeholder="{event}: {name} — {message} ({status_url})" value="${esc(cfg.template || '')}">
      <div class="hint">placeholders: {name}, {event}, {message}, {note}, {checkin_url}, {status_url}</div>
      <div style="display:flex; gap:8px; margin-top:20px">
        <button class="btn primary" type="submit">${ch ? 'save channel' : 'create channel'}</button>
        <button class="btn" type="button" onclick="closeModal()">cancel</button>
      </div>
    </form>
  `);
  const renderFields = () => {
    const k = $('#chKind').value;
    const box = $('#chFields');
    if (k === 'webhook') {
      box.innerHTML = `
        <label class="lbl">webhook url</label>
        <input class="inp" id="cfUrl" required value="${esc(cfg.url || '')}" placeholder="https://discord.com/api/webhooks/...">
        <div class="hint">sends JSON <code>{"source":"deadswitch","text":"..."}</code> (plus <code>content</code> so discord webhooks also work out of the box)</div>`;
    } else if (k === 'telegram') {
      box.innerHTML = `
        <label class="lbl">bot token ${ch && cfg.has_bot_token ? '(saved: ' + esc(cfg.bot_token_masked) + ' — leave blank to keep)' : ''}</label>
        <input class="inp" id="cfToken" ${ch ? '' : 'required'} placeholder="1234567890:AAH..." value="">
        <label class="lbl">chat id</label>
        <input class="inp" id="cfChat" required value="${esc(cfg.chat_id || '')}" placeholder="1622502294">`;
    } else {
      box.innerHTML = `
        <label class="lbl">ntfy server</label>
        <input class="inp" id="cfServer" value="${esc(cfg.server || 'https://ntfy.sh')}">
        <label class="lbl">topic</label>
        <input class="inp" id="cfTopic" required value="${esc(cfg.topic || '')}" placeholder="my-secret-deadswitch-topic">`;
    }
  };
  renderFields();
  $('#chKind').onchange = renderFields;

  $('#chanForm').onsubmit = async e => {
    e.preventDefault();
    const k = $('#chKind').value;
    const config = {};
    if (k === 'webhook') {
      config.url = $('#cfUrl').value.trim();
      // auto-map discord webhooks to content key so they work without thinking

    } else if (k === 'telegram') {
      const tok = $('#cfToken').value.trim();
      if (tok) config.bot_token = tok;
      config.chat_id = $('#cfChat').value.trim();
    } else {
      config.server = $('#cfServer').value.trim();
      config.topic = $('#cfTopic').value.trim();
    }
    const tpl = $('#chTpl').value.trim();
    if (tpl) config.template = tpl;
    const body = { name: $('#chName').value, kind: k, config };
    const res = await api(ch ? `/api/channels/${ch.id}` : '/api/channels', {
      method: ch ? 'PATCH' : 'POST',
      body: JSON.stringify(body),
    });
    if (!res.ok || res.error) { toast(res.error || 'failed to save channel', true); return; }
    closeModal();
    toast('channel saved');
    loadChannels().then(() => loadOverview(true));
  };
}



// ---------------- global event wiring ----------------

$$('#topnav .navbtn[data-view]').forEach(b => b.addEventListener('click', () => switchView(b.dataset.view)));
$('#logoutBtn').addEventListener('click', async () => {
  await fetch('/logout', { method: 'POST' });
  window.location = '/login';
});
$('#newSwitchBtn').addEventListener('click', async () => { await loadChannels(); openSwitchForm(); });
$('#newChannelBtn').addEventListener('click', () => openChannelForm());

$$('#filters .chip').forEach(c => c.addEventListener('click', () => {
  state.filter = c.dataset.filter;
  $$('#filters .chip').forEach(x => x.classList.toggle('active', x === c));
  renderSwitches();
}));

$('#switchesContainer').addEventListener('click', async e => {
  const btn = e.target.closest('[data-act]');
  if (btn) {
    const id = Number(btn.dataset.id), act = btn.dataset.act;
    if (act === 'checkin') doCheckin(id);
    else if (act === 'pause') {
      await api(`/api/switches/${id}/pause`, { method: 'POST', body: '{}' });
      loadOverview(true);
    } else if (act === 'test') doTest(id);
    else if (act === 'edit') {
      const s = state.switches.find(x => x.id === id);
      await loadChannels();
      if (s) openSwitchForm(s);
    }
    return;
  }
  const d = e.target.closest('[data-detail]');
  if (d) openSwitchDetail(Number(d.dataset.detail));
});

$('#channelsContainer').addEventListener('click', async e => {
  const t = e.target.closest('button');
  if (!t) return;
  if (t.dataset.ctest) {
    const id = t.dataset.ctest;
    t.textContent = 'sending…';
    const res = await api(`/api/channels/${id}/test`, { method: 'POST', body: '{}' });
    toast(res.ok ? 'test message delivered' : 'delivery failed: ' + (res.response || 'error'), !res.ok);
    loadChannels();
  } else if (t.dataset.cedit) {
    const ch = state.channels.find(x => x.id === Number(t.dataset.cedit));
    if (ch) openChannelForm(ch);
  } else if (t.dataset.cdel) {
    if (!confirm('delete this channel? switches using it will lose this delivery target.')) return;
    await api(`/api/channels/${t.dataset.cdel}`, { method: 'DELETE' });
    toast('channel deleted');
    loadChannels();
  }
});

$('#passForm').addEventListener('submit', async e => {
  e.preventDefault();
  const fd = new FormData(e.target);
  const res = await api('/api/password', {
    method: 'POST',
    body: JSON.stringify({ current: fd.get('current'), password: fd.get('password') }),
  });
  if (!res.ok || res.error) { toast(res.error || 'failed', true); return; }
  e.target.reset();
  toast('password updated');
});

loadChannels();
loadOverview();
setInterval(() => { if (!document.hidden) loadOverview(true); }, 5000);
setInterval(updateTimers, 1000);

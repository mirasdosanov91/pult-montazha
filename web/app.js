'use strict';
const $ = s => document.querySelector(s);
const CHUNK = 8 * 1024 * 1024;
const esc = s => String(s).replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const mb = n => n >= 1024 ** 3 ? (n / 1024 ** 3).toFixed(1) + ' ГБ' : (n / 1024 ** 2).toFixed(0) + ' МБ';
const ago = t => { const s = Math.max(0, Date.now() / 1000 - t); return s < 60 ? 'только что' : s < 3600 ? Math.floor(s / 60) + ' мин назад' : s < 86400 ? Math.floor(s / 3600) + ' ч назад' : new Date(t * 1000).toLocaleDateString('ru-RU'); };
const sleep = ms => new Promise(r => setTimeout(r, ms));

async function api(path, opts = {}) {
  const r = await fetch(path, { credentials: 'same-origin', ...opts });
  if (r.status === 401) { lock(); throw new Error('401'); }
  if (!r.ok) throw new Error((await r.json().catch(() => ({}))).error || r.status);
  return r.json();
}
function lock() { $('#locked').hidden = false; document.querySelectorAll('.tab').forEach(t => t.hidden = true); }
function net(ok) { $('#net').className = 'dot ' + (ok ? 'ok' : 'bad'); }

// ---------- вкладки
function show(tab) {
  document.querySelectorAll('.tab').forEach(t => t.hidden = t.id !== tab);
  document.querySelectorAll('nav button').forEach(b => b.classList.toggle('on', b.dataset.tab === tab));
  history.replaceState(null, '', '#' + tab);
  if (tab === 'dos' && !$('#dos iframe')) {
    const f = document.createElement('iframe');
    f.src = '/dos/'; f.title = 'Дос'; f.allow = 'microphone; autoplay';
    $('#dos').append(f);
  }
  refresh(tab);
}
document.querySelectorAll('nav button').forEach(b => b.onclick = () => show(b.dataset.tab));

// ---------- отправка
const queue = [];
let busy = false, wake = null;
$('#files').onchange = e => {
  const label = $('#label').value.trim();
  for (const f of e.target.files) {
    const item = { file: f, label, done: 0, state: 'ждёт', el: document.createElement('li') };
    queue.push(item); $('#queue').prepend(item.el); draw(item);
  }
  e.target.value = '';
  run();
};
function draw(it) {
  const pct = it.file.size ? Math.floor(it.done / it.file.size * 100) : 0;
  it.el.innerHTML = `<div class="row"><span class="name">${esc(it.file.name)}</span><span class="meta">${mb(it.file.size)}</span></div>
    <div class="row"><span class="st ${it.state === 'на ПК' ? 'done' : it.err ? 'err' : 'run'}">${esc(it.state)}</span><span class="meta">${pct}%</span></div>
    <div class="bar"><i style="width:${pct}%"></i></div>${it.dest ? `<div class="meta">${esc(it.dest)}</div>` : ''}`;
}
async function run() {
  if (busy) return; busy = true;
  try { wake = await navigator.wakeLock?.request('screen'); } catch { wake = null; }
  for (const it of queue) if (it.state !== 'на ПК') await send(it);
  try { await wake?.release(); } catch {}
  busy = false;
}
async function send(it) {
  let tries = 0;
  while (true) {
    try {
      it.err = false; it.state = 'загружается'; draw(it);
      const init = await api('/api/upload/init', { method: 'POST', headers: { 'content-type': 'application/json' },
        body: JSON.stringify({ name: it.file.name, size: it.file.size, label: it.label }) });
      let off = init.offset;
      while (off < it.file.size) {
        const chunk = it.file.slice(off, Math.min(off + CHUNK, it.file.size));
        const r = await api(`/api/upload/${init.id}?offset=${off}`, { method: 'PUT', body: chunk });
        off = r.offset; it.done = off; draw(it); net(true); tries = 0;
      }
      const fin = await api(`/api/upload/${init.id}/finish`, { method: 'POST' });
      it.state = 'на ПК'; it.dest = `исходники\\${fin.folder}\\${fin.name}`; it.done = it.file.size; draw(it);
      return;
    } catch (e) {
      if (String(e.message) === '401') return;
      net(false); it.err = true; tries++;
      it.state = `нет связи, повтор через ${Math.min(30, 2 ** tries)} с`; draw(it);
      await sleep(Math.min(30, 2 ** tries) * 1000);
    }
  }
}

// ---------- задания: одна строка о работе и только сбои
const DONE = ['done', 'finished', 'complete', 'completed', 'ok', 'success'], FAIL = ['error', 'failed', 'fail'];
const STALE = 3600, DAY = 86400;  // час без новостей — задание прервано; сбои показываем за сутки
async function jobs() {
  const list = await api('/api/jobs'); net(true);
  const now = Date.now() / 1000;
  const fails = list.filter(j => FAIL.includes(j.state) && now - j.updated < DAY).slice(0, 5);
  const work = list.filter(j => !DONE.includes(j.state) && !FAIL.includes(j.state) && !['cancelled', 'unknown'].includes(j.state) && now - j.updated < STALE);
  const last = Math.max(0, ...list.filter(j => DONE.includes(j.state)).map(j => j.updated));
  const p = work[0]?.progress;
  const pct = typeof p === 'number' ? Math.min(100, Math.round(p <= 1 ? p * 100 : p)) : null;
  const top = work.length
    ? `<li><div class="row"><span class="name">Идёт работа</span><span class="st run">${pct === null ? '' : pct + '%'}</span></div>
      <div class="meta">Начато: ${ago(Math.min(...work.map(j => j.started)))}</div>${pct === null ? '' : `<div class="bar"><i style="width:${pct}%"></i></div>`}</li>`
    : `<li><div class="row"><span class="name">Сейчас ничего не считается</span></div>
      <div class="meta">${last ? 'Последняя работа: ' + ago(last) : 'Заданий пока не было'}</div></li>`;
  $('#jobs-list').innerHTML = top + (fails.length ? `<li class="meta">Сбои за сутки. Если ролик не пришёл, напишите Claude.</li>` : '') + fails.map(j =>
    `<li><div class="row"><span class="name st err">Сбой</span><span class="meta">${ago(j.updated)}</span></div>
      <div class="meta">${esc(j.error || j.step || 'без описания')}</div></li>`).join('');
}

// ---------- готовые
async function ready() {
  const list = await api('/api/ready'); net(true);
  $('#ready-list').innerHTML = list.length ? list.map((f, i) => {
    const url = '/api/ready/' + encodeURIComponent(f.name);
    return `<li><div class="row"><span class="name">${esc(f.name)}</span><span class="meta">${mb(f.size)}</span></div>
      <div class="meta">${ago(f.mtime)}</div>
      ${f.video ? `<video src="${url}#t=0.5" preload="metadata" controls playsinline></video>` : `<img src="${url}" style="width:100%;border-radius:10px;margin-top:10px">`}
      <div class="btns"><button data-save="${i}">Сохранить в Фото</button><a href="${url}?dl=1">Скачать</a></div></li>`;
  }).join('') : '<li class="meta">Готовых роликов пока нет</li>';
  document.querySelectorAll('[data-save]').forEach(b => b.onclick = () => save(list[b.dataset.save], b));
}
async function save(f, btn) {
  const url = '/api/ready/' + encodeURIComponent(f.name);
  try {
    btn.textContent = 'Загружаю…';
    const blob = await (await fetch(url, { credentials: 'same-origin' })).blob();
    const file = new File([blob], f.name, { type: blob.type || (f.video ? 'video/mp4' : 'image/png') });
    if (navigator.canShare?.({ files: [file] })) { await navigator.share({ files: [file] }); }
    else location.href = url + '?dl=1';
  } catch (e) { if (e.name !== 'AbortError') alert('Не получилось: ' + e.message); }
  btn.textContent = 'Сохранить в Фото';
}

// ---------- ПК и уведомления
async function laptop() {
  const h = await api('/api/health'); net(true);
  const g = h.gpu;
  $('#laptop-info').innerHTML = `<div><span>Связь</span><b>есть</b></div>
    <div><span>Свободно на диске</span><b>${mb(h.disk_free)}</b></div>
    ${g ? `<div><span>Видеокарта</span><b>${g.util}% · ${g.temp}°C</b></div><div><span>Память видеокарты</span><b>${(g.mem_used / 1024).toFixed(1)} / ${(g.mem_total / 1024).toFixed(1)} ГБ</b></div>` : ''}
    <div><span>Версия пульта</span><b>${esc(h.version)}</b></div>`;
  const standalone = navigator.standalone || matchMedia('(display-mode: standalone)').matches;
  $('#push-hint').textContent = !standalone ? 'Уведомления работают, когда пульт открыт с иконки на главном экране: Поделиться → «На экран „Домой“».'
    : Notification?.permission === 'granted' ? 'Уведомления включены.' : '';
}
function b64u(s) { const p = '='.repeat((4 - s.length % 4) % 4); const r = atob((s + p).replace(/-/g, '+').replace(/_/g, '/')); return Uint8Array.from(r, c => c.charCodeAt(0)); }
$('#push-btn').onclick = async () => {
  try {
    if (!('serviceWorker' in navigator) || !('PushManager' in window)) throw new Error('откройте пульт с иконки на главном экране');
    if (await Notification.requestPermission() !== 'granted') throw new Error('уведомления запрещены в настройках');
    const reg = await navigator.serviceWorker.ready;
    const { key } = await api('/api/push/key');
    const sub = await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: b64u(key) });
    await api('/api/push/subscribe', { method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify(sub) });
    await api('/api/push/test', { method: 'POST' });
    $('#push-hint').textContent = 'Готово — пришло пробное уведомление.';
  } catch (e) { $('#push-hint').textContent = 'Не получилось: ' + e.message; }
};

// ---------- обновление
async function refresh(tab) {
  try {
    if (tab === 'jobs') await jobs();
    if (tab === 'ready') await ready();
    if (tab === 'laptop') await laptop();
  } catch (e) { if (e.message !== '401') net(false); }
}
setInterval(() => { const t = location.hash.slice(1); if (t === 'jobs' || t === 'laptop') refresh(t); }, 5000);
addEventListener('hashchange', () => { const t = location.hash.slice(1); if (t && $('#locked').hidden && document.getElementById(t)?.classList.contains('tab')) show(t); });
document.addEventListener('visibilitychange', () => { if (!document.hidden) { refresh(location.hash.slice(1)); if (queue.length) run(); } });

if ('serviceWorker' in navigator) navigator.serviceWorker.register('/sw.js');
api('/api/me').then(() => { net(true); show(['send', 'jobs', 'ready', 'dos', 'laptop'].includes(location.hash.slice(1)) ? location.hash.slice(1) : 'send'); })
  .catch(e => { if (e.message !== '401') net(false); });

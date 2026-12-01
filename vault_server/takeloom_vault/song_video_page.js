/* The song video mixer (web.py's song_video_page; song_video.py).

A player on top, whose clock is the song's audio. Its picture is one
camera (that camera's small copy on the song's clock, made when the page
first opens) or the timeline: the cuts as they stand, stitched on the
vault (Make preview). Under it the timeline, and below that the steps:

1. Footage: watch each camera and mark where it can't be used; set up the
   sources (which, how much of the time each, framing, split screens).
2. Pacing: how often to cut, for the whole song and per section.
3. Featuring: parts that go to one instrument, or to one source.
4. Timeline & render: the cuts are made on the vault from 1-3 (made again
   whenever those change), can be switched by hand, previewed, rendered.

Everything is saved as it changes (the song's edit.json). */
(function () {
'use strict';
const C = SV, P = C.plan || {}, $ = (id) => document.getElementById(id);
const S = {  // what the timeline is made from, as saved
  sources: C.sources,
  shares: P.shares && P.shares.length === C.sources.length ? P.shares.slice() : C.sources.map(() => 1),
  every: P.every || C.every,
  unusable: P.unusable || [], paces: P.paces || [], features: P.features || [],
};
let cuts = P.cuts || null;
let rendering = C.status;  // the render's last status

// --- helpers ---

function el(tag, props, ...kids) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(props || {})) {
    if (k === 'style') e.style.cssText = v; else if (k.startsWith('on')) e.addEventListener(k.slice(2), v); else e[k] = v;
  }
  for (const k of kids) if (k != null) e.append(k);
  return e;
}
const color = (i) => C.colors[i % C.colors.length];
const pct = (t) => (100 * t / C.total) + '%';
function fmt(t, tenths) {
  t = Math.max(0, t || 0);
  const m = Math.floor(t / 60), s = t - m * 60;
  return m + ':' + (tenths ? s.toFixed(1).padStart(4, '0') : String(Math.floor(s)).padStart(2, '0'));
}
function parseTime(text) {
  let t = 0;
  for (const part of String(text).trim().split(':')) {
    if (part === '' || isNaN(+part)) return NaN;
    t = t * 60 + +part;
  }
  return t;
}
function post(url, body) {
  return fetch(url, {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body || {})})
    .then((r) => r.json().then((j) => { if (!r.ok) throw new Error(j.error || r.statusText); return j; }));
}
const media = (rel) => '/media/' + rel.split('/').map(encodeURIComponent).join('/');
const srcTitle = (s) => s.cells.map((c) => C.cameras[c.camera]).join(' + ');
const titles = () => S.sources.map(srcTitle);
const camName = (i) => 'Cam ' + (i + 1);
// A source as the player names it: its instrument and camera number(s).
const shortTitle = (s) => s.cells.map((c) => takeLabel(C.groups[c.camera]) + ' · ' + camName(c.camera)).join(' + ');
const srcOn = (i) => S.sources[i].on !== false;
const takeLabel = (key) => (C.takes.find((t) => t.key === key) || {label: key}).label;
const settings = () => ({sources: S.sources, shares: S.shares, every: S.every, unusable: S.unusable,
                         paces: S.paces, features: S.features});
const planBody = () => Object.assign(settings(), {cuts: cuts});

// --- saving, and making the timeline ---

let fillTimer = null, fillSeq = 0, saveTimer = null;
function fillNote(text) { $('sv-fill').textContent = text; }
// Footage, pacing or featuring changed: make the timeline again (on the vault, which saves it).
function settingsChanged() {
  clearTimeout(fillTimer);
  fillNote('Making the timeline…');
  fillTimer = setTimeout(refill, 300);
}
function refill() {
  const my = ++fillSeq;
  clearTimeout(saveTimer);
  post(C.api.fill, settings()).then((j) => {
    if (my !== fillSeq) return;
    cuts = j.cuts;
    fillNote('');
    cutsChanged();
  }, (e) => { if (my === fillSeq) fillNote("Couldn't make the timeline: " + e.message); });
}
// Something changed that doesn't change the cuts (a stretch switched by hand, a source's framing): save it.
function save() {
  if (!cuts) return;
  clearTimeout(saveTimer);
  saveTimer = setTimeout(() => post(C.api.plan, planBody()).catch((e) => fillNote("Couldn't save: " + e.message)), 500);
}
function cutsChanged() { drawCuts(); programStale(); renderState(rendering); }

// --- the player ---

const video = $('sv-video'), audio = $('sv-audio'), wait = $('sv-wait');
let showing = 0;            // a camera's index, or 'program'
let copies = null, copyMsg = 'Getting the cameras ready to watch…';
let program = null, stale = true, buildSeq = 0;

function show(what) { showing = what; drawShows(); load(); }
function load() {
  let url = null, msg = '';
  if (showing === 'program') {
    url = program;
    msg = cuts ? 'The timeline as one video: click Make preview.' : 'Making the timeline…';
  } else if (!copies) {
    msg = copyMsg;
  } else {
    url = copies[showing];
    msg = "Couldn't make a copy of this camera to watch (see the vault's log).";
  }
  wait.textContent = url ? '' : msg;
  if (!url) { video.removeAttribute('src'); video.dataset.url = ''; video.load(); return; }
  if (video.dataset.url === url) return;
  video.dataset.url = url;
  video.src = media(url);
  video.addEventListener('loadedmetadata', () => {
    video.currentTime = audio.currentTime;
    if (!audio.paused) video.play().catch(() => {});
  }, {once: true});
}
function loadCopies() {
  post(C.api['camera-copies']).then((j) => {
    if (j.state === 'making') {
      copyMsg = `Getting the cameras ready to watch (${j.done} of ${j.total})…`;
      if (showing !== 'program') load();
      setTimeout(loadCopies, 3000);
      return;
    }
    copies = j.urls;
    if (showing !== 'program') load();
  }, (e) => { copyMsg = "Couldn't get the cameras ready to watch: " + e.message; if (showing !== 'program') load(); });
}
function status(text) { $('sv-status').textContent = text; }
function programStale() {
  stale = true;
  buildSeq++;
  status(program ? 'The preview is out of date.' : '');
  drawShows();
}
function build() {
  if (!cuts) return;
  const my = ++buildSeq;
  $('sv-build').disabled = true;
  status('Making the preview…');
  post(C.api.preview, planBody()).then((j) => {
    if (my !== buildSeq) return;
    if (j.state === 'making') {
      status(`Getting the sources ready for the preview (${j.done} of ${j.total})…`);
      setTimeout(() => { if (my === buildSeq) build(); }, 3000);
      return;
    }
    program = j.url;
    stale = false;
    status('');
    show('program');
  }, (e) => {
    if (my !== buildSeq) return;
    status("Couldn't make the preview: " + e.message);
    $('sv-build').disabled = false;
  });
}
function drawShows() {
  // The edit, then each instrument's cameras, named by number (the keys
  // that show them); the full name is on hover.
  const box = $('sv-shows'), b = $('sv-build');
  box.innerHTML = '';
  box.append(el('div', {className: 'sv-group'}, el('div', {className: 'small muted', textContent: 'The edit'}),
    el('div', {}, el('button', {className: 'cam' + (showing === 'program' ? ' on' : ''),
                                textContent: 'Timeline' + (program && stale ? ' (out of date)' : ''),
                                title: 'The cuts as they stand (key 0)', onclick: () => show('program')}), ' ', b)));
  const groups = new Map();
  C.cameras.forEach((title, i) => {
    if (!groups.has(C.groups[i])) groups.set(C.groups[i], []);
    groups.get(C.groups[i]).push(el('button', {
      className: 'cam' + (showing === i ? ' on' : ''), style: 'border-color:' + color(i), textContent: camName(i),
      title: title + (i < 9 ? ` (key ${i + 1})` : ''), onclick: () => show(i)}));
  });
  // In the mix's order, with the instruments that have no footage (heard, never seen).
  for (const t of C.takes) {
    const buttons = groups.get(t.key);
    groups.delete(t.key);
    box.append(el('div', {className: 'sv-group'}, el('div', {className: 'small muted', textContent: t.label}),
      buttons ? el('div', {className: 'sv-cams'}, ...buttons)
              : el('div', {className: 'small muted', style: 'padding:.2em 0', textContent: 'No footage',
                           title: 'Heard in the mix, but its take has no video'})));
  }
  for (const [key, buttons] of groups) {  // (a camera of a take not in the mix: shouldn't happen)
    box.append(el('div', {className: 'sv-group'}, el('div', {className: 'small muted', textContent: takeLabel(key)}),
                  el('div', {className: 'sv-cams'}, ...buttons)));
  }
  b.textContent = program ? 'Update preview' : 'Make preview';
  b.disabled = !cuts || (!!program && !stale);
}
function seek(t) {
  audio.currentTime = Math.max(0, Math.min(C.total, t));
  if (video.getAttribute('src') && video.readyState >= 1) video.currentTime = audio.currentTime;
}
function toggle() { if (audio.paused) audio.play().catch(() => {}); else audio.pause(); }
function sourceAt(t) {
  if (!cuts || !cuts.length) return null;
  let lo = 0, hi = cuts.length - 1;
  while (lo < hi) { const m = (lo + hi + 1) >> 1; if (cuts[m][0] <= t) lo = m; else hi = m - 1; }
  return cuts[lo][1];
}
let dragging = false;
function tick() {
  const T = audio.currentTime;
  if (!dragging) $('sv-seek').value = Math.round(1000 * T / C.total);
  $('sv-time').textContent = fmt(T) + ' / ' + fmt(C.total);
  $('sv-play').textContent = audio.paused ? '▶' : '❚❚';
  // The picture follows the sound.
  if (video.getAttribute('src') && video.readyState >= 1 && !video.seeking) {
    const off = Math.abs(video.currentTime - T);
    if (audio.paused) {
      if (!video.paused) video.pause();
      if (off > 0.05) video.currentTime = T;
    } else {
      if (video.paused) video.play().catch(() => {});
      if (off > 0.3) video.currentTime = T;
    }
  }
  const s = sourceAt(T);
  $('sv-now').textContent = s == null ? '' : 'now ' + shortTitle(S.sources[s]) + (cuts ? ` · ${cuts.length} shots` : '');
  for (const ph of document.querySelectorAll('.sv-lane .ph')) ph.style.left = pct(T);
  requestAnimationFrame(tick);
}
$('sv-play').onclick = toggle;
$('sv-build').onclick = build;
$('sv-seek').addEventListener('input', (e) => { dragging = true; seek(e.target.value / 1000 * C.total); });
$('sv-seek').addEventListener('change', () => { dragging = false; });
document.addEventListener('keydown', (e) => {
  if (e.target.closest('input, select, textarea') || e.metaKey || e.ctrlKey || e.altKey) return;
  if (e.key === ' ') { e.preventDefault(); toggle(); }
  else if (e.key === 'ArrowLeft') seek(audio.currentTime - 5);
  else if (e.key === 'ArrowRight') seek(audio.currentTime + 5);
  else if (e.key === '0') show('program');
  else if (/^[1-9]$/.test(e.key) && +e.key <= C.cameras.length) show(+e.key - 1);
  else if (e.key === 'Escape') select(null, null);
  else return;
  e.preventDefault();
});

// --- the timeline under the player ---

function drawCuts() {
  const bar = $('sv-cuts');
  bar.innerHTML = '';
  if (cuts) {
    const names = titles();
    cuts.forEach((c, i) => {
      const end = i + 1 < cuts.length ? cuts[i + 1][0] : C.total;
      bar.append(el('div', {
        className: 'cut', style: `left:${pct(c[0])};width:${pct(end - c[0])};background:${color(c[1])}`,
        title: names[c[1]] + '  ' + fmt(c[0], true) + '–' + fmt(end, true) + ' (click to switch it)',
        onclick: () => {
          let k = c[1];
          do { k = (k + 1) % S.sources.length; } while (!srcOn(k) && k !== c[1]);
          c[1] = k;
          cutsChanged();
          save();
          seek(c[0] + 0.01);
        },
      }));
    });
  }
  bar.append(el('div', {className: 'ph'}));
  drawShows();
}

// --- lanes of marked stretches (unusable footage, paces, featured parts) ---
//
// A lane shows the [start, end, ...] ranges of `o.list` that `o.keep`
// keeps; dragging across it adds one (o.make), clicking one selects it for
// changing in the panel under it, clicking elsewhere seeks there.

let selected = null;  // {lane, r}
const lanes = [];
function select(lane, r) {
  const old = selected && selected.lane;
  selected = r ? {lane, r} : null;
  if (old && old !== lane) old.draw();
  if (lane) lane.draw();
}
function Lane(box, o) {
  const bar = el('div', {className: 'sv-lane edit'}), panel = el('div', {className: 'sv-panel'});
  const add = el('button', {textContent: '+ At the playhead', style: 'font-size:.8em;margin-top:.3em',
    title: o.addTitle || 'Mark from here; set where it ends in the box that opens', onclick: () => {
      const a = Math.min(audio.currentTime, C.total - 1), r = o.make(round(a), round(Math.min(C.total, a + (o.length || 10))));
      o.list.push(r);
      select(lane, r);
      o.changed();
    }});
  box.append(bar, el('div', {}, add), panel);
  const lane = {draw, bar};
  const round = (t) => Math.round(t * 10) / 10;
  const tAt = (e) => {
    const b = bar.getBoundingClientRect();
    return Math.max(0, Math.min(C.total, (e.clientX - b.left) / b.width * C.total));
  };
  function draw() {
    bar.innerHTML = '';
    for (const [a, b] of (o.shade || [])) bar.append(el('div', {className: 'shade', style: `left:${pct(a)};width:${pct(b - a)}`}));
    for (const r of o.list.filter(o.keep || (() => true))) {
      const d = el('div', {className: 'r' + (selected && selected.r === r ? ' sel' : ''), textContent: o.label(r),
                           title: o.label(r) + '  ' + fmt(r[0], true) + '–' + fmt(r[1], true),
                           style: `left:${pct(r[0])};width:${pct(r[1] - r[0])};background:${o.color(r)}`});
      d._r = r;
      bar.append(d);
    }
    bar.append(el('div', {className: 'ph', style: 'left:' + pct(audio.currentTime)}));
    drawPanel();
  }
  function drawPanel() {
    panel.innerHTML = '';
    if (!selected || selected.lane !== lane) return;
    const r = selected.r;
    function edge(k) {
      const input = el('input', {className: 't', value: fmt(r[k], true), onchange: () => {
        const t = parseTime(input.value);
        if (isFinite(t) && (k === 0 ? t < r[1] - 0.2 : t > r[0] + 0.2)) { r[k] = round(Math.max(0, Math.min(C.total, t))); o.changed(); }
        draw();
      }});
      const here = el('button', {textContent: 'Playhead', title: 'Set to where the player is', onclick: () => {
        const t = round(audio.currentTime);
        if (k === 0 ? t < r[1] - 0.2 : t > r[0] + 0.2) { r[k] = t; o.changed(); draw(); }
      }});
      return [input, here];
    }
    panel.append('From', ...edge(0), 'to', ...edge(1));
    if (o.extra) panel.append(...o.extra(r, () => { draw(); o.changed(); }));
    panel.append(
      el('button', {textContent: '▶ Play it', onclick: () => { seek(r[0]); audio.play().catch(() => {}); }}),
      el('button', {className: 'danger', textContent: 'Delete', onclick: () => {
        o.list.splice(o.list.indexOf(r), 1);
        selected = null;
        draw();
        o.changed();
      }}),
      el('button', {textContent: 'Done', onclick: () => select(null, null) || draw()}));
  }
  bar.addEventListener('pointerdown', (e) => {
    if (e.button !== 0) return;
    const t0 = tAt(e), x0 = e.clientX, hit = e.target._r;
    let tmp = null;
    bar.setPointerCapture(e.pointerId);
    const move = (ev) => {
      if (!tmp && Math.abs(ev.clientX - x0) > 4) { tmp = el('div', {className: 'r tmp'}); tmp.style.background = o.color(null); bar.append(tmp); }
      if (tmp) { const t = tAt(ev); tmp.style.left = pct(Math.min(t, t0)); tmp.style.width = pct(Math.abs(t - t0)); }
    };
    const up = (ev) => {
      bar.removeEventListener('pointermove', move);
      bar.removeEventListener('pointerup', up);
      bar.removeEventListener('pointercancel', up);
      if (tmp) {
        tmp.remove();
        const t = tAt(ev), a = round(Math.min(t, t0)), b = round(Math.max(t, t0));
        if (b - a >= 0.3) { const r = o.make(a, b); o.list.push(r); select(lane, r); o.changed(); }
      } else if (hit) {
        select(lane, hit);
      } else {
        seek(t0);
      }
    };
    bar.addEventListener('pointermove', move);
    bar.addEventListener('pointerup', up);
    bar.addEventListener('pointercancel', up);
  });
  lanes.push(lane);
  draw();
  return lane;
}

// --- 1. footage ---

C.cameras.forEach((title, i) => {
  const [first, last] = C.spans[i], shade = [];
  if (first > 0.25) shade.push([0, Math.min(first, C.total)]);
  if (last < C.total - 0.25) shade.push([Math.max(0, last), C.total]);
  const row = el('div', {className: 'sv-row'});
  const none = first >= C.total || last <= 0;
  row.append(el('div', {className: 'head'},
    el('button', {className: 'cam', style: 'border-color:' + color(i), textContent: (i < 9 ? (i + 1) + ' ' : '') + title,
                  title: 'Watch it', onclick: () => show(i)}),
    el('span', {className: 'small muted', textContent: none ? 'no picture during the song'
      : (first > 0.25 ? 'starts at ' + fmt(first) : '') + (first > 0.25 && last < C.total - 0.25 ? ', ' : '')
        + (last < C.total - 0.25 ? 'stops at ' + fmt(last) : '')})));
  $('sv-cams').append(row);
  Lane(row, {list: S.unusable, keep: (r) => r[2] === i, make: (a, b) => [a, b, i], shade,
             color: () => '#c44f6d', label: () => 'Unusable', changed: settingsChanged,
             addTitle: 'Mark it unusable from here; set where that ends in the box that opens'});
});

// The sources: which, how much, framing, split screens.
let srcEditing = -1;
function srcDesc(s) {
  if (s.layout !== 'single') return C.layouts[s.layout].name;
  const z = s.cells[0].zoom;
  return z > 1 ? 'Zoom ' + z.toFixed(2).replace(/\.?0+$/, '') + '×' : 'Whole picture';
}
function swatch(i) {
  return el('span', {className: 'pill', style: `background:${color(i)};color:#fff`, textContent: titles()[i]});
}
function sourcesChanged() { drawSources(); drawShows(); drawCuts(); featureLane.draw(); }
function srcList() {
  const t = $('sv-sources');
  t.innerHTML = '<tr><th>Use</th><th>Source</th><th>Share of the time</th><th>Framing</th><th></th></tr>';
  S.sources.forEach((s, i) => {
    const r = t.insertRow(), on = srcOn(i);
    r.insertCell().append(el('input', {type: 'checkbox', checked: on, title: 'Use this source in the video', onchange: (e) => {
      s.on = e.target.checked;
      if (s.on && !(S.shares[i] > 0)) S.shares[i] = 1;
      sourcesChanged();
      settingsChanged();
    }}));
    r.insertCell().append(swatch(i));
    r.insertCell().append(el('input', {type: 'number', min: '0', max: '10', step: '1', value: S.shares[i], disabled: !on,
      style: 'width:4em', onchange: (e) => { S.shares[i] = Math.max(0, +e.target.value || 0); settingsChanged(); }}));
    r.insertCell().append(el('button', {textContent: srcDesc(s) + ' …', onclick: () => srcEdit(i)}));
    const d = r.insertCell();
    if (s.layout !== 'single') d.append(el('button', {textContent: 'Remove', onclick: () => srcRemove(i)}));
    if (!on) r.style.opacity = '.5';
    if (i === srcEditing) r.style.outline = '2px solid var(--line)';
  });
}
const drawSources = srcList;
function srcRemove(i) {
  S.sources.splice(i, 1);
  S.shares.splice(i, 1);
  for (let k = S.features.length - 1; k >= 0; k--) {
    const f = S.features[k][2];
    if (f.source === i) S.features.splice(k, 1); else if (f.source > i) f.source--;
  }
  if (selected && selected.lane === featureLane && !S.features.includes(selected.r)) selected = null;
  if (cuts) for (const c of cuts) if (c[1] >= i) c[1] = c[1] === i ? 0 : c[1] - 1;
  if (srcEditing === i) srcClose(); else if (srcEditing > i) srcEditing--;
  sourcesChanged();
  settingsChanged();
}
function srcAdd() {
  const layout = $('src-layout').value, n = C.layouts[layout].cells.length, seen = {}, first = [], rest = [];
  C.groups.forEach((g, c) => { (seen[g] ? rest : first).push(c); seen[g] = 1; });
  const pool = first.concat(rest), cells = [];
  for (let k = 0; k < n; k++) cells.push({camera: pool[k % pool.length], zoom: 1, x: 0.5, y: 0.5});
  S.sources.push({layout, cells, on: true});
  S.shares.push(1);
  srcEdit(S.sources.length - 1);
  sourcesChanged();
  settingsChanged();
}
// Framing changed: the cuts stay, the preview's out of date.
function framed() { sourcesChanged(); programStale(); save(); }
function srcClose() { srcEditing = -1; $('src-edit').innerHTML = ''; drawSources(); }
function srcEdit(i) {
  srcEditing = i;
  drawSources();
  const s = S.sources[i], p = $('src-edit');
  p.innerHTML = '';
  p.append(el('p', {}, el('b', {textContent: 'Framing: ' + srcTitle(s)}), ' ',
    el('span', {className: 'muted small', textContent: s.layout === 'single'
      ? 'Zoom in, then drag on the picture to choose what shows.'
      : 'Pick a camera for each part, zoom in, and drag on each picture to choose what shows in its part.'})));
  if (s.layout !== 'single') {
    const ls = el('select', {onchange: () => {
      s.layout = ls.value;
      const n = C.layouts[s.layout].cells.length;
      while (s.cells.length < n) s.cells.push({camera: s.cells.length % C.cameras.length, zoom: 1, x: 0.5, y: 0.5});
      s.cells.length = n;
      settingsChanged();
      framed();
      srcEdit(i);
    }});
    for (const k of Object.keys(C.layouts)) if (k !== 'single') ls.append(el('option', {value: k, textContent: C.layouts[k].name}));
    ls.value = s.layout;
    p.append(el('p', {}, 'Layout ', ls));
  }
  const wrap = el('div', {style: 'display:flex;flex-wrap:wrap;gap:1.2em;align-items:flex-start'});
  s.cells.forEach((c, k) => wrap.append(srcCell(s, c, k)));
  p.append(wrap, el('p', {}, el('button', {textContent: 'Done', onclick: srcClose})));
}
function srcCell(s, c, k) {
  const L = C.layouts[s.layout].cells[k], A = (L[2] * 16) / (L[3] * 9), box = el('div');
  const img = el('img', {draggable: false, style: 'display:block;width:100%;min-height:4em;user-select:none'});
  const url = () => C.frame + '&camera=' + c.camera + '&t=' + audio.currentTime.toFixed(1);
  if (s.layout !== 'single') {
    const cs = el('select', {onchange: () => { c.camera = +cs.value; img.src = url(); settingsChanged(); framed(); }});
    C.cameras.forEach((t, j) => cs.append(el('option', {value: j, textContent: t})));
    cs.value = c.camera;
    const where = ['Left', 'Right', 'Top', 'Bottom', 'Middle', 'Top left', 'Top right', 'Bottom left', 'Bottom right'][
      {side: [0, 1], stack: [2, 3], three: [0, 4, 1], grid: [5, 6, 7, 8]}[s.layout][k]];
    box.append(el('div', {className: 'small'}, where + ' ', cs));
  }
  const fr = el('div', {style: 'position:relative;width:min(360px,90vw);overflow:hidden;background:#000;cursor:move;touch-action:none;margin:.3em 0'});
  const rect = el('div', {style: 'position:absolute;border:2px solid #fff;box-shadow:0 0 0 9999px rgba(0,0,0,.55);pointer-events:none;box-sizing:border-box'});
  fr.append(img, rect);
  box.append(fr);
  function geo() {
    const iw = img.naturalWidth || 16, ih = img.naturalHeight || 9;
    if (s.layout === 'single' && c.zoom <= 1) return {iw, ih, w: iw, h: ih};
    const bw = Math.min(iw, ih * A);
    return {iw, ih, w: bw / c.zoom, h: bw / A / c.zoom};
  }
  function draw() {
    const g = geo();
    rect.style.left = (g.iw - g.w) * c.x / g.iw * 100 + '%';
    rect.style.top = (g.ih - g.h) * c.y / g.ih * 100 + '%';
    rect.style.width = g.w / g.iw * 100 + '%';
    rect.style.height = g.h / g.ih * 100 + '%';
  }
  function move(e) {
    const g = geo(), b = fr.getBoundingClientRect(), cx = (e.clientX - b.left) / b.width * g.iw, cy = (e.clientY - b.top) / b.height * g.ih;
    c.x = g.iw > g.w + 0.5 ? Math.round(1000 * Math.min(1, Math.max(0, (cx - g.w / 2) / (g.iw - g.w)))) / 1000 : 0.5;
    c.y = g.ih > g.h + 0.5 ? Math.round(1000 * Math.min(1, Math.max(0, (cy - g.h / 2) / (g.ih - g.h)))) / 1000 : 0.5;
    draw();
  }
  let down = false;
  fr.onpointerdown = (e) => { down = true; fr.setPointerCapture(e.pointerId); move(e); };
  fr.onpointermove = (e) => { if (down) move(e); };
  fr.onpointerup = fr.onpointercancel = () => { if (down) { down = false; framed(); } };
  img.onload = draw;
  img.onerror = () => { img.alt = "Couldn't get a picture from this camera"; };
  img.src = url();
  const zl = el('span'), zt = () => { zl.textContent = ' ' + (+c.zoom).toFixed(2) + '×'; };
  const z = el('input', {type: 'range', min: '1', max: String(C.maxZoom), step: '0.05', value: c.zoom, style: 'vertical-align:middle',
                         oninput: () => { c.zoom = +z.value; zt(); draw(); }, onchange: framed});
  zt();
  box.append(el('div', {className: 'small'}, 'Zoom ', z, zl, ' ', el('button', {textContent: 'Reset', onclick: () => {
    c.zoom = 1; c.x = 0.5; c.y = 0.5; z.value = 1; zt(); draw(); framed();
  }})));
  return box;
}
$('src-add').onclick = srcAdd;
srcList();

// --- 2. pacing ---

const every = $('sv-every');
every.min = C.minEvery; every.max = C.maxEvery; every.value = S.every;
every.onchange = () => {
  const v = +every.value;
  if (v >= C.minEvery && v <= C.maxEvery) { S.every = v; settingsChanged(); } else every.value = S.every;
};
Lane($('sv-paces'), {
  list: S.paces, make: (a, b) => [a, b, S.every], length: 20, color: () => '#2e9d4f',
  label: (r) => r ? 'every ' + r[2] + ' s' : '', changed: settingsChanged,
  addTitle: 'Start a section here; set where it ends in the box that opens',
  extra: (r, changed) => [el('span', {textContent: 'cut every'}), el('input', {
    type: 'number', min: C.minEvery, max: C.maxEvery, step: '0.5', value: r[2], style: 'width:4.5em',
    onchange: (e) => { const v = +e.target.value; if (v >= C.minEvery && v <= C.maxEvery) { r[2] = v; changed(); } }}), 's'],
});

// --- 3. featuring ---

function defaultTarget() {
  if (showing !== 'program') return {take: C.groups[showing]};
  const t = C.takes.find((t) => t.video);
  return t ? {take: t.key} : {source: 0};
}
function targetLabel(f) { return 'source' in f ? titles()[f.source] : takeLabel(f.take); }
function targetColor(f) {
  if ('source' in f) return color(f.source);
  const cam = C.groups.indexOf(f.take);
  return color(cam < 0 ? 0 : cam);
}
const featureLane = Lane($('sv-features'), {
  list: S.features, make: (a, b) => [a, b, defaultTarget()], length: 15,
  color: (r) => r ? targetColor(r[2]) : '#888', label: (r) => r ? targetLabel(r[2]) : '', changed: settingsChanged,
  addTitle: 'Feature something from here; set where it ends, and what, in the box that opens',
  extra: (r, changed) => {
    const sel = el('select', {onchange: () => {
      const [kind, v] = sel.value.split(/:(.*)/s);
      r[2] = kind === 'source' ? {source: +v} : {take: v};
      changed();
    }});
    const takes = el('optgroup', {label: 'Instrument (cutting between its cameras)'});
    for (const t of C.takes.filter((t) => t.video)) takes.append(el('option', {value: 'take:' + t.key, textContent: t.label}));
    const shots = el('optgroup', {label: 'One source (the whole time)'});
    titles().forEach((t, i) => { if (srcOn(i)) shots.append(el('option', {value: 'source:' + i, textContent: t})); });
    sel.append(takes, shots);
    sel.value = 'source' in r[2] ? 'source:' + r[2].source : 'take:' + r[2].take;
    return [el('span', {textContent: 'featuring'}), sel];
  },
});

// --- 4. timeline & render ---

$('sv-remake').onclick = refill;
function renderState(s) {
  rendering = s;
  const st = $('sv-render-status'), btn = $('sv-render');
  btn.disabled = !C.available || !cuts || s.state === 'queued' || s.state === 'rendering';
  st.textContent = !C.available ? "This vault can't render (it needs ffmpeg with libx264)."
    : s.state === 'queued' ? 'Waiting to render…'
    : s.state === 'rendering' ? 'Rendering… ' + Math.round(100 * (s.progress || 0)) + '%'
    : s.state === 'failed' ? 'Render failed: ' + (s.error || '')
    : s.state === 'done' ? 'Rendered.' : '';
  if (s.state === 'done') {
    $('sv-final').innerHTML = '';
    $('sv-final').append('Final video: ', el('a', {href: C.final + '?' + Date.now(), textContent: C.final.split('/').pop()}));
    $('sv-next').innerHTML = C.next;
  }
  if (s.state === 'queued' || s.state === 'rendering') {
    setTimeout(() => fetch(C.api['edit-status']).then((r) => r.json()).then(renderState), 2000);
  }
}
$('sv-render').onclick = () => {
  clearTimeout(saveTimer);
  post(C.api.edit, planBody()).then(renderState, (e) => renderState({state: 'failed', error: e.message}));
};

// --- the steps ---

const steps = [...document.querySelectorAll('.sv-step')];
function step(n) {
  n = Math.max(0, Math.min(steps.length - 1, n));
  steps.forEach((s, i) => s.classList.toggle('on', i === n));
  [...$('sv-tabs').children].forEach((b, i) => b.classList.toggle('on', i === n));
  history.replaceState(null, '', '#step' + (n + 1));
}
steps.forEach((s, i) => {
  $('sv-tabs').append(el('button', {textContent: (i + 1) + '. ' + s.dataset.step, onclick: () => step(i)}));
  if (i + 1 < steps.length) {
    s.append(el('p', {className: 'sv-nav'}, el('button', {className: 'ok', textContent: 'Next: ' + steps[i + 1].dataset.step + ' →',
      onclick: () => { step(i + 1); $('sv-tabs').scrollIntoView({behavior: 'smooth'}); }})));
  }
});
step((+(/^#step(\d)$/.exec(location.hash) || [])[1] || 1) - 1);

drawCuts();
renderState(C.status);
show(0);
loadCopies();
if (!cuts) refill();
requestAnimationFrame(tick);
})();

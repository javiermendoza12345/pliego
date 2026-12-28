const $ = (s, r = document) => r.querySelector(s);
const main = $('#main');
let tools = [], tray = [], pending = null;

// ---------- small helpers ----------
function h(tag, props = {}, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) {
    if (v == null || v === false) continue;
    if (k.startsWith('on')) el.addEventListener(k.slice(2), v);
    else if (k === 'style') el.style.cssText = v;
    else if (k === 'value' || k === 'checked') el[k] = v;
    else el.setAttribute(k, v === true ? '' : v);
  }
  el.append(...kids.flat().filter(k => k != null && k !== false));
  return el;
}
const button = (text, onclick, cls = 'btn', extra = {}) => h('button', {type: 'button', class: cls, onclick, ...extra}, text);
const size = n => n < 1024 ? `${n} B` : n < 1048576 ? `${(n / 1024).toFixed(0)} KB` : `${(n / 1048576).toFixed(1)} MB`;
function toast(text) {
  const t = $('#toast'); t.textContent = text; t.classList.add('on');
  clearTimeout(toast.t); toast.t = setTimeout(() => t.classList.remove('on'), 4500);
}
async function api(url, options = {}) {
  if (options.json) options = {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(options.json)};
  let r;
  try { r = await fetch(url, options); } catch { throw Error('El servidor no responde. Comprueba que Pliego siga abierto.'); }
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw Error(typeof data.detail === 'string' ? data.detail : 'La operación no se pudo completar.');
  return data;
}
async function upload(file) {
  const body = new FormData(); body.append('file', file, file.name);
  return api('/api/files', {method: 'POST', body});
}
const ext = name => (name.match(/\.[^.]+$/)?.[0] || '').toLowerCase();
const accepts = (tool, list) => list.every(f => tool.accept.includes(ext(f.name)));
function pick(accept, multiple = true) {
  return new Promise(done => {
    const p = $('#picker'); p.accept = accept.join(','); p.multiple = multiple; p.value = '';
    p.onchange = () => done([...p.files]); p.click();
  });
}
async function addFiles(list, accept, after) {
  const good = list.filter(f => accept.includes(ext(f.name)));
  if (good.length < list.length) toast(`Se omitieron ${list.length - good.length} archivo(s) de otro tipo.`);
  for (const f of good) {
    toast(`Añadiendo ${f.name}…`);
    try { tray.push(await upload(f)); } catch (e) { toast(e.message); return after(); }
  }
  $('#toast').classList.remove('on');
  after();
}
function dropZone(accept, after, slim, text = 'Suelta aquí tus archivos') {
  const zone = h('div', {class: 'drop' + (slim ? ' slim' : '')}, h('span', {}, text),
    button('Elegir archivos', async () => addFiles(await pick(accept), accept, after)));
  zone.ondragover = e => { if (e.dataTransfer.types.includes('Files')) { e.preventDefault(); zone.classList.add('over'); } };
  zone.ondragleave = () => zone.classList.remove('over');
  zone.ondrop = e => { e.preventDefault(); zone.classList.remove('over'); addFiles([...e.dataTransfer.files], accept, after); };
  return zone;
}

// ---------- option fields ----------
function optionFields(tool, values = {}) {
  const inputs = {}, rows = {}, box = h('div', {class: 'field', style: 'gap:16px'});
  const refresh = () => tool.fields.forEach(f => {
    if (f.when) rows[f.key].hidden = inputs[f.when[0]].value !== f.when[1];
  });
  for (const f of tool.fields) {
    const id = `opt-${tool.id}-${f.key}-${Math.random().toString(36).slice(2, 7)}`, value = values[f.key] ?? f.default;
    let el;
    if (f.type === 'select') { el = h('select', {id}, f.options.map(([v, t]) => h('option', {value: v}, t))); el.value = value; }
    else if (f.type === 'checkbox') el = h('input', {id, type: 'checkbox', checked: value});
    else if (f.type === 'file') {
      el = h('input', {id, type: 'file', accept: f.hint});
    } else el = h('input', {id, type: f.type, value, step: f.type === 'number' ? 'any' : null, autocomplete: f.type === 'password' ? 'new-password' : 'off'});
    el.addEventListener('change', refresh);
    inputs[f.key] = el;
    rows[f.key] = f.type === 'checkbox' ? h('div', {class: 'field check'}, el, h('label', {for: id}, f.label))
      : h('div', {class: 'field'}, h('label', {for: id}, f.label), el, f.hint && f.type !== 'file' && h('small', {}, f.hint));
    box.append(rows[f.key]);
  }
  refresh();
  return {box, async read(withFiles = true) {
    const out = {};
    for (const f of tool.fields) {
      const el = inputs[f.key];
      if (f.type === 'checkbox') out[f.key] = el.checked;
      else if (f.type === 'file') { if (withFiles && el.files[0] && !rows[f.key].hidden) out[f.key] = (await upload(el.files[0])).id; }
      else out[f.key] = el.value;
    }
    return out;
  }};
}

// ---------- run ----------
async function execute(steps, files, slot, goButton) {
  const label = goButton.textContent, t0 = Date.now();
  const status = h('span', {}, 'Empezando…'), clock = h('small'), stop = button('Cancelar', null, 'btn', {disabled: true});
  goButton.disabled = true; goButton.textContent = 'Trabajando…';
  slot.replaceChildren(h('div', {class: 'result running'}, h('div', {class: 'row'}, status, clock, stop)));
  const timer = setInterval(() => clock.textContent = `${Math.round((Date.now() - t0) / 1000)} s`, 500);
  try {
    const {job} = await api('/api/run', {json: {steps, files: files.map(f => f.id)}});
    stop.disabled = false;
    stop.onclick = async () => { stop.disabled = true; status.textContent = 'Cancelando…'; try { await api('/api/jobs/' + job, {method: 'DELETE'}); } catch (e) { toast(e.message); } };
    let state;
    do {
      await new Promise(r => setTimeout(r, 350)); state = await api('/api/jobs/' + job);
      if (!stop.disabled) status.textContent = state.progress || 'Trabajando…';
    } while (state.state === 'running');
    if (state.state === 'cancelled') { slot.replaceChildren(h('div', {class: 'result'}, h('p', {class: 'plain'}, 'Trabajo cancelado. Tus archivos siguen aquí.'))); return; }
    if (state.state === 'error') throw Error(state.detail);
    showResult(state, files, slot, steps.at(-1).tool);
  } catch (e) {
    slot.replaceChildren(h('div', {class: 'result', role: 'alert'}, h('p', {class: 'error'}, e.message)));
  } finally { clearInterval(timer); goButton.disabled = false; goButton.textContent = label; }
  slot.scrollIntoView({block: 'nearest'});
}
const NEXT = ['compress', 'sign', 'protect', 'page_numbers', 'ocr', 'merge', 'clean_hidden'];
function showResult({files, note}, before, slot, last) {
  const a = before.reduce((s, f) => s + f.size, 0), b = files.reduce((s, f) => s + f.size, 0);
  const follow = id => { tray = files; pending = true; location.hash = id; };
  const usable = tools.filter(t => t.id !== last && t.accept.length && accepts(t, files) && files.length >= t.min);
  const quick = NEXT.map(id => usable.find(t => t.id === id)).filter(Boolean).slice(0, 4), rest = usable.filter(t => !quick.includes(t));
  slot.replaceChildren(h('div', {class: 'result'},
    h('h2', {}, files.length > 1 ? `Listo: ${files.length} archivos` : 'Listo'),
    h('p', {}, before.length ? `Antes ${size(a)}, ahora ${size(b)}.` : size(b)),
    h('ul', {class: 'files'}, files.slice(0, 50).map(f => h('li', {}, h('b', {title: f.name}, f.name), h('small', {}, size(f.size)),
      h('a', {class: 'btn', href: `/api/files/${f.id}/download`, download: f.name}, 'Descargar')))),
    files.length > 1 && h('p', {}, h('a', {class: 'btn go', href: '/api/zip?ids=' + files.map(f => f.id).join(',')}, 'Descargar todo en ZIP')),
    note && h('div', {class: 'note'}, note),
    usable.length > 0 && h('div', {class: 'row next'}, h('span', {}, 'Continuar con'), quick.map(t => button(t.name, () => follow(t.id))),
      rest.length > 0 && h('select', {'aria-label': 'Continuar con otra herramienta', onchange: e => e.target.value && follow(e.target.value)},
        h('option', {value: ''}, 'Otra…'), rest.map(t => h('option', {value: t.id}, t.name))))));
}

// ---------- pages ----------
function renderNav(filter = '') {
  const plain = s => s.toLowerCase().normalize('NFD').replace(/\p{M}/gu, '');
  const found = tools.filter(t => plain(t.name + ' ' + t.text).includes(plain(filter)));
  const groups = Map.groupBy ? Map.groupBy(found, t => t.group) : found.reduce((m, t) => m.set(t.group, [...(m.get(t.group) || []), t]), new Map());
  $('#nav').replaceChildren(...[...groups].flatMap(([g, list]) => [h('h2', {}, g),
    ...list.map(t => h('a', {href: '#' + t.id, 'aria-current': location.hash === '#' + t.id ? 'page' : null}, t.name))]));
  if (!found.length) $('#nav').append(h('p', {}, 'Ninguna herramienta coincide.'));
}
function home() {
  const all = [...new Set(tools.flatMap(t => t.accept))];
  const draw = () => {
    const list = tray.length ? tools.filter(t => t.accept.length && accepts(t, tray) && tray.length >= t.min) : tools;
    const groups = [...new Set(list.map(t => t.group))];
    main.replaceChildren(h('div', {class: 'home'},
      h('h1', {}, tray.length ? '¿Qué quieres hacer con esto?' : 'Pon un documento sobre la mesa'),
      h('p', {class: 'lead'}, 'Todo se procesa en este equipo. Sin límites de tamaño, de número de archivos ni de usos.'),
      dropZone(all, draw, tray.length > 0, tray.length ? 'Añade más' : 'Suelta un archivo y te muestro lo que puedes hacer con él'),
      tray.length ? fileList(draw) : null,
      h('div', {class: 'choices'}, groups.map(g => h('section', {}, h('h2', {}, g), list.filter(t => t.group === g)
        .map(t => h('button', {type: 'button', title: t.text, onclick: () => { pending = true; location.hash = t.id; }}, t.name)))))));
  };
  draw();
}
function fileList(redraw) {
  const move = (i, d) => { const [f] = tray.splice(i, 1); tray.splice(i + d, 0, f); redraw(); };
  return h('ul', {class: 'files'}, tray.map((f, i) => h('li', {},
    ext(f.name) === '.pdf' && h('img', {src: `/api/files/${f.id}/page/0?w=80`, alt: '', onerror: e => e.target.remove()}),
    h('b', {title: f.name}, f.name), h('small', {}, size(f.size)),
    i > 0 && button('↑', () => move(i, -1), 'icon', {'aria-label': `Subir ${f.name}`}),
    i < tray.length - 1 && button('↓', () => move(i, 1), 'icon', {'aria-label': `Bajar ${f.name}`}),
    button('✕', () => { tray.splice(i, 1); redraw(); }, 'icon', {'aria-label': `Quitar ${f.name}`}))));
}
function toolPage(tool) {
  const options = optionFields(tool), slot = h('div', {'aria-live': 'polite'}), left = h('div'), visual = h('div');
  let extra = () => ({}), version = 0;
  const go = button({edit: 'Guardar cambios', forms: 'Guardar formulario', organize: 'Guardar orden', bookmarks: 'Guardar marcadores'}[tool.id] || tool.name, async () => {
    try { await execute([{tool: tool.id, options: {...await options.read(), ...extra()}}], tray, slot, go); } catch (e) { toast(e.message); }
  }, 'btn go');
  const redraw = async () => {
    const mine = ++version;
    slot.replaceChildren(); extra = () => ({}); visual.replaceChildren();
    left.replaceChildren(dropZone(tool.accept, redraw, tray.length > 0, tool.accept.length > 1 ? `Suelta aquí: ${tool.accept.join(' ')}` : undefined),
      tool.view === 'camera' ? h('p', {}, button('Usar la cámara', () => camera(redraw))) : '', tray.length ? fileList(redraw) : '', visual, slot);
    go.disabled = tray.length < tool.min;
    if (!tray.length || !tool.view || tool.view === 'camera') return;
    try {
      const infos = await Promise.all(tray.map(f => api(`/api/files/${f.id}/info`)));
      if (mine !== version) return;
      if (infos.some(i => i.locked)) throw Error('Hay un PDF con contraseña. Quítala antes con «Desbloquear».');
      extra = tool.view === 'organize' ? organizer(visual, infos) : tool.view === 'bookmarks' ? outline(visual, tray[0], infos[0]) : editor(visual, tool.view, tray[0], infos[0].pages);
    } catch (e) { if (mine === version) { visual.replaceChildren(h('p', {class: 'error'}, e.message)); go.disabled = true; } }
  };
  main.replaceChildren(h('h1', {}, tool.name), h('p', {class: 'lead'}, tool.text), h('div', {class: 'work'}, left, h('div', {class: 'side'}, options.box, go)));
  redraw();
}

// ---------- page organiser ----------
function organizer(root, infos) {
  let plan = infos.flatMap((d, f) => d.pages.map((_, p) => ({f, p, rot: 0}))), from = null;
  const grid = h('div', {class: 'pages'});
  const shift = (i, d) => { const [s] = plan.splice(i, 1); plan.splice(i + d, 0, s); draw(); };
  const draw = () => grid.replaceChildren(...plan.map((s, i) => {
    const el = h('div', {class: 'sheet', draggable: 'true'},
      h('div', {class: 'thumb'}, s.blank ? 'En blanco' : h('img', {src: `/api/files/${tray[s.f].id}/page/${s.p}?w=240`, loading: 'lazy', alt: `Página ${s.p + 1}`, draggable: 'false', style: `transform:rotate(${s.rot}deg)`})),
      h('div', {}, s.blank ? 'Nueva' : `${infos.length > 1 ? 'Doc. ' + (s.f + 1) + ', ' : ''}pág. ${s.p + 1}`),
      h('div', {}, i > 0 && button('←', () => shift(i, -1), 'icon', {'aria-label': 'Mover antes'}),
        !s.blank && button('⟳', () => { s.rot = (s.rot + 90) % 360; draw(); }, 'icon', {'aria-label': 'Girar'}),
        button('⧉', () => { plan.splice(i, 0, {...s}); draw(); }, 'icon', {'aria-label': 'Duplicar'}),
        button('✕', () => { plan.splice(i, 1); draw(); }, 'icon', {'aria-label': 'Eliminar'}),
        i < plan.length - 1 && button('→', () => shift(i, 1), 'icon', {'aria-label': 'Mover después'})));
    el.ondragstart = e => { from = i; e.dataTransfer.effectAllowed = 'move'; };
    el.ondragover = e => { if (from != null) { e.preventDefault(); el.classList.add('target'); } };
    el.ondragleave = () => el.classList.remove('target');
    el.ondrop = e => { e.preventDefault(); if (from == null) return; const [s] = plan.splice(from, 1); plan.splice(from < i ? i - 1 : i, 0, s); from = null; draw(); };
    el.ondragend = () => { from = null; };
    return el;
  }));
  root.append(h('div', {class: 'row'}, button('Añadir página en blanco', () => { plan.push({blank: true}); draw(); }), button('Invertir orden', () => { plan.reverse(); draw(); })), grid);
  draw();
  return () => ({plan});
}

// ---------- bookmarks ----------
function outline(root, file, info) {
  const total = info.pages.length, rows = info.toc.map(([level, title, page], src) => ({level, title, page, src}));
  const list = h('ol', {class: 'outline'}), preview = h('img', {class: 'peek', alt: ''});
  const look = page => { if (page >= 1 && page <= total) { preview.src = `/api/files/${file.id}/page/${page - 1}?w=420`; preview.alt = `Página ${page}`; } };
  const shift = (i, d) => { const [r] = rows.splice(i, 1); rows.splice(i + d, 0, r); draw(); };
  const deepest = i => i ? rows[i - 1].level + 1 : 1;
  const draw = focus => {
    rows.forEach((r, i) => r.level = Math.min(r.level, deepest(i)));
    list.replaceChildren(...rows.map((r, i) => h('li', {style: `margin-left:${(r.level - 1) * 26}px`},
      h('input', {value: r.title, placeholder: 'Título', 'aria-label': `Título del marcador ${i + 1}`, oninput: e => r.title = e.target.value, onfocus: () => look(r.page)}),
      h('input', {type: 'number', min: 1, max: total, value: r.page, 'aria-label': `Página del marcador ${i + 1}`, oninput: e => { r.page = +e.target.value; look(r.page); }, onfocus: () => look(r.page)}),
      button('⇤', () => { r.level--; draw(); }, 'icon', {'aria-label': 'Subir de nivel', disabled: r.level === 1}),
      button('⇥', () => { r.level++; draw(); }, 'icon', {'aria-label': 'Bajar de nivel', disabled: r.level >= deepest(i)}),
      button('↑', () => shift(i, -1), 'icon', {'aria-label': 'Mover arriba', disabled: i === 0}),
      button('↓', () => shift(i, 1), 'icon', {'aria-label': 'Mover abajo', disabled: i === rows.length - 1}),
      button('✕', () => { rows.splice(i, 1); draw(); }, 'icon', {'aria-label': `Eliminar ${r.title}`}))));
    if (!rows.length) list.append(h('p', {class: 'lead'}, 'Este PDF no tiene marcadores todavía.'));
    if (focus) list.lastElementChild.querySelector('input').focus();
  };
  root.append(h('div', {class: 'row'}, button('Añadir marcador', () => { const last = rows.at(-1); rows.push({level: last?.level || 1, title: '', page: last?.page || 1}); draw(true); }),
    h('span', {class: 'soft'}, `El documento tiene ${total} página(s).`)), h('div', {class: 'twin'}, list, preview));
  draw(); look(rows[0]?.page || 1);
  return () => ({rows});
}

// ---------- visual editor ----------
const MODES = {
  edit: [['pointer', 'Mover'], ['change', 'Cambiar texto'], ['text', 'Texto'], ['ink', 'Lápiz'], ['highlight', 'Resaltar'], ['line', 'Línea'], ['rect', 'Rectángulo'], ['oval', 'Elipse'], ['white', 'Tapar'], ['image', 'Imagen']],
  sign: [['pointer', 'Mover'], ['signature', 'Añadir firma'], ['text', 'Texto o fecha']],
  redact: [['redact', 'Marcar zona'], ['pointer', 'Mover']],
  crop: [['crop', 'Dibujar área']],
  forms: [['pointer', 'Rellenar'], ['field_text', 'Campo de texto'], ['field_check', 'Casilla'], ['field_list', 'Lista']]
};
function editor(root, view, file, pages) {
  let page = 0, zoom = 1, mode = MODES[view][0][0], items = [], selected = null, stamp = null, content = {lines: [], fields: []}, turn = 0;
  const values = {}, color = h('input', {type: 'color', value: view === 'redact' ? '#000000' : view === 'edit' ? '#c0392b' : '#12343b', 'aria-label': 'Color'});
  const stroke = h('input', {type: 'number', value: 2, min: 1, max: 40, style: 'width:70px', 'aria-label': 'Grosor'});
  const font = h('input', {type: 'number', value: 14, min: 4, max: 200, style: 'width:70px', 'aria-label': 'Tamaño de letra'});
  const bar = h('div', {class: 'row tools'}), scroll = h('div', {class: 'scroll'}), stage = h('div', {class: 'stage'});
  const label = h('span'), props = h('div', {class: 'row tools'});
  scroll.append(stage);
  const bars = () => {
    bar.replaceChildren(...MODES[view].map(([id, text]) => button(text, () => choose(id), 'btn', {'aria-pressed': String(mode === id)})),
      ...(view === 'edit' || view === 'sign' ? [color, h('label', {class: 'row'}, 'Letra', font)] : []), ...(view === 'edit' ? [h('label', {class: 'row'}, 'Trazo', stroke)] : []));
  };
  async function choose(id) {
    mode = id; selected = null;
    if (id === 'image') {
      const [f] = await pick(['.png', '.jpg', '.jpeg', '.webp'], false);
      if (f) stamp = await imageData(f); else mode = 'pointer';
    } else if (id === 'signature') { stamp = await signatureDialog(); if (!stamp) mode = 'pointer'; }
    if (stamp && (id === 'image' || id === 'signature')) toast('Haz clic en la página donde quieras colocarla.');
    bars(); draw();
  }
  const width = () => Math.min(900, Math.max(280, scroll.clientWidth - 28)) * zoom, scale = () => width() / pages[page][0];
  const point = e => { const r = stage.getBoundingClientRect(), k = scale(); return [Math.min(Math.max((e.clientX - r.left) / k, 0), pages[page][0]), Math.min(Math.max((e.clientY - r.top) / k, 0), pages[page][1])]; };
  const base = (type, x, y, w, h2) => ({type, page, x, y, w, h: h2, color: color.value, stroke: +stroke.value || 2});
  function paint(it) {
    const k = scale(), el = h('div', {class: 'item' + (it === selected ? ' sel' : ''), style: `left:${it.x * k}px;top:${it.y * k}px;width:${it.w * k}px;height:${it.h * k}px;color:${it.color}`});
    if (['text', 'replace'].includes(it.type)) {
      el.textContent = it.text || (it.type === 'text' ? 'Escribe el texto abajo' : '');
      el.style.fontSize = it.size * k + 'px'; el.style.fontWeight = it.bold ? 700 : 400;
      el.style.fontFamily = {serif: 'serif', mono: 'monospace'}[it.font] || 'Arial,sans-serif';
      if (it.type === 'replace') { el.style.background = '#fff'; el.style.whiteSpace = 'pre'; el.style.width = 'max-content'; el.style.minWidth = it.w * k + 'px'; }
    } else if (it.type === 'image') el.append(h('img', {src: it.data, alt: ''}));
    else if (it.type === 'rect' || it.type === 'crop') el.style.border = `${Math.max(1, (it.type === 'crop' ? 2 / k : it.stroke) * k)}px solid ${it.color}`;
    else if (it.type === 'oval') { el.style.border = `${it.stroke * k}px solid ${it.color}`; el.style.borderRadius = '50%'; }
    else if (it.type === 'white') { el.style.background = '#fff'; el.style.outline = '1px dashed #9aa'; }
    else if (it.type === 'redact') el.style.background = it.color;
    else if (it.type === 'highlight') { el.style.background = it.color; el.style.opacity = .35; }
    else if (it.type.startsWith('field_')) { el.style.border = '1px solid #17696d'; el.style.background = '#f0b23c55'; el.style.fontSize = '11px'; el.textContent = it.name; }
    else {
      const NS = 'http://www.w3.org/2000/svg', svg = document.createElementNS(NS, 'svg'), line = document.createElementNS(NS, 'polyline');
      line.setAttribute('points', it.points.map(p => `${(p[0] - it.x) * k},${(p[1] - it.y) * k}`).join(' '));
      for (const [a, v] of Object.entries({fill: 'none', stroke: it.color, 'stroke-width': it.stroke * k, 'stroke-linecap': 'round', 'stroke-linejoin': 'round'})) line.setAttribute(a, v);
      svg.append(line); el.append(svg);
    }
    if (it.type === 'crop') el.style.boxShadow = '0 0 0 9999px #12343b66';
    if (it === selected && !['ink', 'line', 'replace'].includes(it.type)) el.append(h('span', {class: 'grip'}));
    el.onpointerdown = e => {
      if (mode !== 'pointer' && it.type !== 'crop' && !(mode === 'change' && it.type === 'replace')) return;
      if (it.type === 'crop' && !e.target.classList.contains('grip')) return;
      e.stopPropagation(); e.preventDefault(); selected = it;
      const [sx, sy] = point(e), o = structuredClone(it), grip = e.target.classList.contains('grip');
      drag(e, ([x, y]) => {
        if (it.type === 'replace') return;
        const dx = x - sx, dy = y - sy;
        if (grip) { it.w = Math.max(6, o.w + dx); it.h = it.type === 'image' ? it.w * o.h / o.w : Math.max(6, o.h + dy); }
        else { it.x = o.x + dx; it.y = o.y + dy; if (it.points) it.points = o.points.map(p => [p[0] + dx, p[1] + dy]); }
      });
      draw();
    };
    return el;
  }
  function drag(e, moved, ended) {
    const move = ev => { moved(point(ev)); draw(false); };
    const up = () => { removeEventListener('pointermove', move); removeEventListener('pointerup', up); removeEventListener('pointercancel', up); ended?.(); draw(); };
    addEventListener('pointermove', move); addEventListener('pointerup', up); addEventListener('pointercancel', up);
  }
  stage.onpointerdown = e => {
    if (e.button || e.target.closest('.formfield')) return;
    const [x, y] = point(e);
    if (mode === 'pointer' || mode === 'change') { selected = null; return draw(); }
    e.preventDefault(); document.activeElement?.blur();
    let it;
    if (mode === 'text') { it = {...base('text', x, y, Math.min(220, pages[page][0] - x), font.value * 1.6), text: '', size: +font.value || 14}; items.push(it); return finish(it); }
    if (mode === 'image' || mode === 'signature') { if (!stamp) return; const w = mode === 'image' ? 200 : 160; it = {...base('image', x, y, w, w * stamp.ratio), data: stamp.data}; items.push(it); return finish(it); }
    it = base(mode, x, y, 0, 0);
    if (mode === 'ink' || mode === 'line') it.points = [[x, y]];
    if (mode.startsWith('field_')) it.name = `campo_${items.length + 1}`;
    if (mode === 'crop') { items = []; it.color = '#17696d'; }
    items.push(it);
    drag(e, ([a, b]) => {
      if (it.points) {
        if (mode === 'line') it.points[1] = [a, b]; else it.points.push([a, b]);
        const xs = it.points.map(p => p[0]), ys = it.points.map(p => p[1]);
        it.x = Math.min(...xs); it.y = Math.min(...ys); it.w = Math.max(...xs) - it.x; it.h = Math.max(...ys) - it.y;
      } else { it.x = Math.min(x, a); it.y = Math.min(y, b); it.w = Math.abs(a - x); it.h = Math.abs(b - y); }
    }, () => {
      if (it.w < 4 && it.h < 4) items.splice(items.indexOf(it), 1);
      else if (mode.startsWith('field_')) finish(it);
    });
  };
  function finish(it) { selected = it; mode = 'pointer'; bars(); draw(); $('textarea,input', props)?.focus(); }
  function formField(f) {
    const k = scale(), [x0, y0, x1, y1] = f.box, now = values[f.id] ?? f.value, style = `left:${x0 * k}px;top:${y0 * k}px;width:${(x1 - x0) * k}px;height:${(y1 - y0) * k}px;font-size:${Math.min(14, (y1 - y0) * .65) * k}px`;
    const attrs = {class: 'formfield', style, 'aria-label': f.name, title: f.name};
    if (f.type === 'CheckBox' || f.type === 'RadioButton') return h('input', {...attrs, type: 'checkbox', checked: now === true || (typeof now === 'string' && !['', 'Off'].includes(now)), onchange: e => {
      if (f.type === 'RadioButton') { content.fields.filter(o => o.name === f.name).forEach(o => values[o.id] = false); }
      values[f.id] = e.target.checked; draw(); }});
    if (f.choices?.length) { const s = h('select', {...attrs, onchange: e => values[f.id] = e.target.value}, h('option', {value: ''}, ''), f.choices.map(c => Array.isArray(c) ? h('option', {value: c[0]}, c[1]) : h('option', {value: c}, c))); s.value = now || ''; return s; }
    if (f.type !== 'Text') return null;
    return h(f.multiline ? 'textarea' : 'input', {...attrs, value: now || '', oninput: e => values[f.id] = e.target.value});
  }
  function draw(withProps = true) {
    const k = scale();
    stage.style.width = width() + 'px'; stage.style.height = pages[page][1] * k + 'px';
    stage.style.cursor = mode === 'pointer' ? 'default' : 'crosshair';
    const src = `/api/files/${file.id}/page/${page}?w=${Math.round(width() * Math.min(2, devicePixelRatio))}`;
    let img = $(':scope>img', stage);
    if (!img || img.getAttribute('src') !== src) img = h('img', {src, alt: `Página ${page + 1}`});
    const lines = mode !== 'change' ? [] : content.lines.map(l => h('div', {class: 'line', title: 'Cambiar este texto', style: `left:${l.box[0] * k}px;top:${l.box[1] * k}px;width:${(l.box[2] - l.box[0]) * k}px;height:${(l.box[3] - l.box[1]) * k}px`,
      onpointerdown: e => {
        e.stopPropagation(); e.preventDefault();
        let it = items.find(i => i.line === l);
        if (!it) { it = {type: 'replace', page, line: l, x: l.box[0], y: l.box[1], w: l.box[2] - l.box[0], h: l.box[3] - l.box[1], text: l.text, size: l.size, bold: l.bold, font: l.font, color: l.color}; items.push(it); }
        selected = it; draw(); $('textarea', props)?.focus();
      }}));
    stage.replaceChildren(img, ...lines, ...(view === 'forms' ? content.fields.map(formField).filter(Boolean) : []), ...items.filter(i => i.page === page).map(paint));
    if (withProps) drawProps();
  }
  function drawProps() {
    const it = selected, kids = [];
    if (it) {
      if (['text', 'replace'].includes(it.type)) kids.push(
        h('textarea', {rows: 2, style: 'flex:1 1 260px', 'aria-label': 'Texto', placeholder: 'Escribe el texto', value: it.text, oninput: e => { it.text = e.target.value; if (it.type === 'text') it.h = Math.max(it.h, it.text.split('\n').length * it.size * 1.3); draw(false); }}),
        h('input', {type: 'number', style: 'width:70px', 'aria-label': 'Tamaño', value: Math.round(it.size * 10) / 10, oninput: e => { it.size = +e.target.value || it.size; draw(false); }}),
        button('Negrita', e => { it.bold = !it.bold; draw(); }, 'btn', {'aria-pressed': String(!!it.bold)}));
      if (it.type.startsWith('field_')) kids.push(h('input', {'aria-label': 'Nombre del campo', value: it.name, oninput: e => { it.name = e.target.value; draw(false); }}));
      if (it.type === 'field_list') kids.push(h('input', {placeholder: 'Opciones separadas por comas', value: it.choices || '', oninput: e => it.choices = e.target.value}));
      if (!['image', 'crop'].includes(it.type) && !it.type.startsWith('field_')) kids.push(h('input', {type: 'color', value: it.color, 'aria-label': 'Color del elemento', oninput: e => { it.color = e.target.value; draw(false); }}));
      kids.push(button('Eliminar', () => { items.splice(items.indexOf(it), 1); selected = null; draw(); }));
    }
    props.replaceChildren(...kids);
  }
  async function open(n) {
    page = Math.min(Math.max(n, 0), pages.length - 1); selected = null; content = {lines: [], fields: []};
    label.textContent = `Página ${page + 1} de ${pages.length}`;
    draw();
    if (view === 'edit' || view === 'forms') {
      const mine = ++turn;
      try { const c = content_cache[page] ??= await api(`/api/files/${file.id}/content/${page}`); if (mine === turn) { content = c; draw(); } } catch (e) { toast(e.message); }
    }
  }
  const content_cache = {};
  const pager = h('div', {class: 'row tools'}, button('Anterior', () => open(page - 1)), label, button('Siguiente', () => open(page + 1)),
    button('−', () => { zoom = Math.max(.5, zoom / 1.25); draw(); }, 'btn', {'aria-label': 'Alejar'}), button('+', () => { zoom = Math.min(3, zoom * 1.25); draw(); }, 'btn', {'aria-label': 'Acercar'}),
    button('Deshacer último', () => { const last = items.pop(); if (last === selected) selected = null; draw(); }));
  if (tray.length > 1) root.append(h('p', {class: 'lead'}, view === 'crop' ? 'El recorte se aplicará a todos los archivos.' : view === 'redact' ? 'Las zonas marcadas valen para el primer archivo. Las palabras se buscan en todos.' : 'Se usará el primer archivo de la lista.'));
  root.append(bar, props, scroll, pager);
  bars(); open(0);
  return () => {
    if (view === 'crop') {
      const c = items[0]; if (!c) return {};
      const [w, h2] = pages[c.page];
      return {box: {page: c.page, x: c.x / w, y: c.y / h2, w: c.w / w, h: c.h / h2}};
    }
    return {items: items.map(({line, ...it}) => it), ...(view === 'forms' ? {values} : {})};
  };
}

// ---------- dialogs ----------
function imageData(file) {
  return new Promise((ok, bad) => {
    const img = new Image(), url = URL.createObjectURL(file);
    img.onload = () => {
      const k = Math.min(1, 1800 / Math.max(img.width, img.height)), c = h('canvas', {width: Math.round(img.width * k), height: Math.round(img.height * k)});
      c.getContext('2d').drawImage(img, 0, 0, c.width, c.height); URL.revokeObjectURL(url);
      ok({data: c.toDataURL('image/png'), ratio: c.height / c.width});
    };
    img.onerror = () => bad(Error('No se pudo leer la imagen.'));
    img.src = url;
  });
}
function trimmed(canvas) {
  const {width: w, height: hh} = canvas, d = canvas.getContext('2d').getImageData(0, 0, w, hh).data;
  let a = w, b = hh, c = -1, e = -1;
  for (let y = 0; y < hh; y++) for (let x = 0; x < w; x++) if (d[(y * w + x) * 4 + 3]) { a = Math.min(a, x); b = Math.min(b, y); c = Math.max(c, x); e = Math.max(e, y); }
  if (c < 0) return null;
  const out = h('canvas', {width: c - a + 9, height: e - b + 9});
  out.getContext('2d').drawImage(canvas, a - 4, b - 4, out.width, out.height, 0, 0, out.width, out.height);
  return {data: out.toDataURL('image/png'), ratio: out.height / out.width};
}
function signatureDialog() {
  return new Promise(done => {
    const pad = h('canvas', {class: 'pad', width: 1100, height: 400, 'aria-label': 'Área para dibujar la firma'}), g = pad.getContext('2d');
    const name = h('input', {placeholder: 'O escribe tu nombre', 'aria-label': 'Nombre para la firma'}), ink = h('input', {type: 'color', value: '#1b2f6b', 'aria-label': 'Color de tinta'});
    let down = false, result = null;
    const at = e => { const r = pad.getBoundingClientRect(); return [(e.clientX - r.left) * pad.width / r.width, (e.clientY - r.top) * pad.height / r.height]; };
    pad.onpointerdown = e => { down = true; pad.setPointerCapture(e.pointerId); g.strokeStyle = ink.value; g.lineWidth = 6; g.lineCap = g.lineJoin = 'round'; g.beginPath(); g.moveTo(...at(e)); };
    pad.onpointermove = e => { if (down) { g.lineTo(...at(e)); g.stroke(); } };
    pad.onpointerup = pad.onpointercancel = () => down = false;
    const clear = () => g.clearRect(0, 0, pad.width, pad.height);
    name.oninput = () => { clear(); g.fillStyle = ink.value; g.font = '150px "Segoe Script","Brush Script MT",cursive'; g.textBaseline = 'middle'; g.fillText(name.value, 40, 200, 1020); };
    const box = h('dialog', {}, h('h2', {}, 'Tu firma'), pad, h('div', {class: 'row', style: 'margin:12px 0'}, ink, name, button('Limpiar', () => { clear(); name.value = ''; }),
      button('Subir imagen', async () => { const [f] = await pick(['.png', '.jpg', '.jpeg', '.webp'], false); if (f) { try { result = await imageData(f); box.close(); } catch (e) { toast(e.message); } } })),
      h('div', {class: 'row'}, button('Usar esta firma', () => { result = trimmed(pad); if (result) box.close(); else toast('Dibuja o escribe tu firma primero.'); }, 'btn go'), button('Cancelar', () => box.close())));
    box.onclose = () => { box.remove(); done(result); };
    document.body.append(box); box.showModal();
  });
}
async function camera(after) {
  let stream;
  try { stream = await navigator.mediaDevices.getUserMedia({video: {width: {ideal: 2560}, height: {ideal: 1920}, facingMode: 'environment'}}); }
  catch { return toast('No se pudo abrir la cámara. Revisa el permiso del navegador.'); }
  const video = h('video', {autoplay: true, playsinline: true}); video.srcObject = stream;
  let n = 0;
  const box = h('dialog', {}, h('h2', {}, 'Escanear'), video, h('div', {class: 'row', style: 'margin-top:12px'},
    button('Capturar página', () => {
      const c = h('canvas', {width: video.videoWidth, height: video.videoHeight}); c.getContext('2d').drawImage(video, 0, 0);
      c.toBlob(async b => { try { tray.push(await upload(new File([b], `pagina_${tray.length + 1}.jpg`))); toast(`${++n} página(s) capturada(s)`); } catch (e) { toast(e.message); } }, 'image/jpeg', .93);
    }, 'btn go'), button('Terminar', () => box.close())));
  box.onclose = () => { stream.getTracks().forEach(t => t.stop()); box.remove(); after(); };
  document.body.append(box); box.showModal();
}

// ---------- workflows ----------
async function flowsPage() {
  let saved = [], steps = [], reads = [];
  try { saved = await api('/api/flows'); } catch (e) { toast(e.message); }
  const usable = tools.filter(t => (!t.view || t.view === 'camera') && t.min === 1 || t.id === 'merge');
  const list = h('ol', {class: 'steps'}), slot = h('div'), files = h('div'), store = h('div'), name = h('input', {placeholder: 'Nombre del flujo', 'aria-label': 'Nombre del flujo'});
  const add = h('select', {'aria-label': 'Añadir paso', onchange: async e => { await sync(); steps.push({tool: e.target.value, options: {}}); e.target.value = ''; drawSteps(); }});
  const sync = async (withFiles = false) => { for (const [i, r] of reads.entries()) steps[i].options = await r.read(withFiles); };
  const drawSteps = () => {
    reads = steps.map(s => optionFields(tools.find(t => t.id === s.tool), s.options));
    list.replaceChildren(...steps.map((s, i) => h('li', {}, h('fieldset', {}, h('legend', {}, tools.find(t => t.id === s.tool).name), reads[i].box,
      h('div', {}, button('Quitar paso', async () => { await sync(); steps.splice(i, 1); drawSteps(); }))))));
    const first = steps.length === 0;
    add.replaceChildren(h('option', {value: ''}, first ? 'Elige el primer paso…' : 'Añadir otro paso…'), ...usable.filter(t => first || t.accept.includes('.pdf')).map(t => h('option', {value: t.id}, t.name)));
    drawFiles();
  };
  const drawFiles = () => {
    const accept = steps.length ? tools.find(t => t.id === steps[0].tool).accept : ['.pdf'];
    files.replaceChildren(dropZone(accept, drawFiles, tray.length > 0), tray.length ? fileList(drawFiles) : '');
    go.disabled = !steps.length || !tray.length;
  };
  const drawStore = () => store.replaceChildren(...(saved.length ? saved.map(f => h('div', {class: 'row', style: 'margin-bottom:8px'},
    button(f.name, () => { steps = structuredClone(f.steps); name.value = f.name; drawSteps(); }), button('✕', async () => { saved = await api('/api/flows/' + encodeURIComponent(f.name), {method: 'DELETE'}); drawStore(); }, 'icon', {'aria-label': `Eliminar ${f.name}`}))) : [h('p', {class: 'lead'}, 'Aún no has guardado ninguno.')]));
  const go = button('Ejecutar flujo', async () => { try { await sync(true); await execute(steps, tray, slot, go); } catch (e) { toast(e.message); } }, 'btn go');
  main.replaceChildren(h('h1', {}, 'Flujos automáticos'), h('p', {class: 'lead'}, 'Encadena herramientas y aplícalas de una vez a todos los archivos que quieras.'),
    h('div', {class: 'work'}, h('div', {}, list, add, h('div', {style: 'margin-top:20px'}, files), slot),
      h('div', {class: 'side'}, go, name, button('Guardar flujo', async () => { try { await sync(); saved = await api('/api/flows', {json: {name: name.value, steps}}); drawStore(); toast('Flujo guardado. Las contraseñas no se guardan.'); } catch (e) { toast(e.message); } }), h('h2', {style: 'font-size:1rem;margin:8px 0 0'}, 'Guardados'), store)));
  drawSteps(); drawStore();
}

// ---------- watched folders ----------
async function foldersPage() {
  let flows, state;
  try { [flows, state] = await Promise.all([api('/api/flows'), api('/api/watch')]); } catch (e) { return main.replaceChildren(h('p', {class: 'error'}, e.message)); }
  const folder = h('input', {placeholder: 'C:\\Documentos\\Por procesar', 'aria-label': 'Carpeta'});
  const flow = h('select', {'aria-label': 'Flujo'}, flows.map(f => h('option', {value: f.name}, f.name)));
  const list = h('div', {'aria-live': 'polite'}), attempt = async work => { try { await work(); draw(); } catch (e) { toast(e.message); } };
  const draw = () => list.replaceChildren(
    h('h2', {class: 'part'}, 'En vigilancia'),
    state.folders.length ? h('ul', {class: 'files'}, state.folders.map(w => h('li', {}, h('b', {title: w.folder}, w.folder), h('small', {class: w.found ? '' : 'error'}, w.found ? w.flow : 'No se encuentra la carpeta'),
      button('Dejar de vigilar', () => attempt(async () => { state = await api('/api/watch/remove', {json: {folder: w.folder}}); }))))) : h('p', {class: 'lead'}, 'Todavía no hay ninguna carpeta.'),
    h('h2', {class: 'part'}, 'Actividad'), state.busy && h('p', {}, `Procesando ${state.busy}…`) || '',
    state.history.length ? h('ul', {class: 'files'}, state.history.map(x => h('li', {}, h('small', {}, x.time), h('b', {title: x.file}, x.file), h('small', {class: x.error ? 'error' : ''}, x.error || `Listo: ${x.made.join(', ')}`)))) : h('p', {class: 'lead'}, 'Los archivos nuevos aparecerán aquí.'));
  main.replaceChildren(h('h1', {}, 'Carpetas vigiladas'),
    h('p', {class: 'lead'}, 'Deja un archivo en la carpeta y se le aplica el flujo que elijas. El resultado va a la subcarpeta «Pliego - Listos». El original no se toca, y lo que ya estaba en la carpeta tampoco. Funciona mientras Pliego esté abierto, aunque cierres esta ventana.'),
    flows.length ? h('div', {class: 'watchform'}, h('label', {class: 'field'}, 'Carpeta', h('span', {class: 'row'}, folder, button('Elegir…', () => attempt(async () => { folder.value = (await api('/api/pick-folder', {method: 'POST'})).folder || folder.value; })))),
      h('label', {class: 'field'}, 'Flujo', flow), button('Vigilar carpeta', () => attempt(async () => { state = await api('/api/watch', {json: {folder: folder.value, flow: flow.value}}); folder.value = ''; toast('Carpeta en vigilancia.'); }), 'btn go'))
      : h('p', {}, 'Primero guarda un flujo en ', h('a', {href: '#flujos'}, 'Flujos automáticos'), '.'), list);
  draw();
  const timer = setInterval(async () => {
    if (!list.isConnected) return clearInterval(timer);
    try { const now = await api('/api/watch'); if (JSON.stringify(now) !== JSON.stringify(state)) { state = now; draw(); } } catch { /* The next attempt will tell. */ }
  }, 2000);
}

// ---------- start ----------
function route() {
  const id = location.hash.slice(1), tool = tools.find(t => t.id === id);
  if (tool && (!pending || !accepts(tool, tray))) tray = [];
  if (!tool && !pending) tray = [];
  pending = null;
  document.title = tool ? `${tool.name} | Pliego` : 'Pliego';
  renderNav($('#search').value);
  tool ? toolPage(tool) : id === 'flujos' ? flowsPage() : id === 'carpetas' ? foldersPage() : home();
  scrollTo(0, 0);
}
$('#search').oninput = e => renderNav(e.target.value);
$('#forget').onclick = async () => { try { await api('/api/files', {method: 'DELETE'}); tray = []; route(); toast('Archivos temporales borrados.'); } catch (e) { toast(e.message); } };
$('#quit').onclick = async () => {
  if (!confirm('¿Cerrar Pliego? Se borran los archivos temporales y se detienen las carpetas vigiladas.')) return;
  try { await api('/api/quit', {method: 'POST'}); document.body.replaceChildren(h('p', {class: 'bye'}, 'Pliego está cerrado. Ya puedes cerrar esta ventana.')); } catch (e) { toast(e.message); }
};
addEventListener('hashchange', route);
addEventListener('dragover', e => e.preventDefault()); addEventListener('drop', e => e.preventDefault());
try { tools = (await api('/api/tools')).tools; route(); } catch (e) { main.replaceChildren(h('p', {class: 'error'}, e.message)); }

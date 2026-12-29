// Answers the interface's /api/ requests inside the page. Documents never leave the browser.
(() => {
  const base = new URL('.', location.href).href, files = new Map(), jobs = new Map(), calls = new Map();
  let worker, sent = new Set(), count = 0, current = null, tools, signatures = [], reader = null;
  const id = () => crypto.randomUUID().replaceAll('-', ''), extension = n => (n.match(/\.[^.]+$/)?.[0] || '').toLowerCase();
  const fail = (status, detail) => { throw Object.assign(Error(detail), {status}); };
  const pathOf = key => `/work/in-${key}/source${extension(files.get(key).name)}`;
  const lookup = key => files.get(key) || fail(404, 'El archivo ya no está disponible. Vuelve a añadirlo.');
  function register(name, blob) {
    const key = id(); files.set(key, {name, blob}); return {id: key, name, size: blob.size};
  }

  // ---------- engine ----------
  // Previews also need the engine, and there is no job on screen to say what the page is waiting for.
  function waiting(text) {
    let note = document.getElementById('waiting');
    if (!note) { note = document.createElement('div'); note.id = 'waiting'; note.setAttribute('role', 'status'); document.body.append(note); }
    note.textContent = text; note.hidden = !text;
  }
  const EXHAUSTED = 'El navegador no pudo con este trabajo. Prueba con menos archivos o más pequeños, o usa Pliego para Windows.';
  function boot() {
    // Started from a blob so that it inherits this page's security policy.
    const url = URL.createObjectURL(new Blob([`importScripts(${JSON.stringify(base + 'worker.js')})`], {type: 'text/javascript'}));
    worker = new Worker(url); sent = new Set();
    worker.onmessage = ({data}) => {
      if (!data.id) { if (current) current.progress = data.progress; else waiting(data.progress); return; }
      waiting('');
      const c = calls.get(data.id); calls.delete(data.id);
      if (data.detail) console.warn(data.detail);
      if (data.broken) { c?.reject(Object.assign(Error(EXHAUSTED), {status: 422})); return restart(); }
      if (data.unready) {
        worker.terminate(); worker = null;
        const lost = [...calls.values()]; calls.clear();
        [c, ...lost].forEach(x => x?.reject(Object.assign(Error(data.error), {status: 422}))); return;
      }
      if (c) 'error' in data ? c.reject(Object.assign(Error(data.error), {status: 422})) : c.resolve(data.value);
    };
    worker.onerror = e => { e.preventDefault(); restart(Error(EXHAUSTED)); };
  }
  function post(c) {
    const fresh = c.keys.filter(k => files.has(k) && !sent.has(k)); fresh.forEach(k => sent.add(k));
    worker.postMessage({id: c.id, action: c.action, args: c.args, base, blobs: fresh.map(k => [pathOf(k), files.get(k).blob])});
  }
  function ask(action, args = {}, keys = [], job = null) {
    if (!worker) boot();
    return new Promise((resolve, reject) => { const c = {id: ++count, action, args, keys, job, resolve, reject}; calls.set(c.id, c); post(c); });
  }
  function restart(reason, job) {
    // Python cannot be interrupted, so the worker is replaced and the other requests are sent again.
    worker.terminate(); waiting('');
    for (const c of calls.values()) if (job ? c.job === job : reason) { calls.delete(c.id); c.reject(reason); }
    boot(); calls.forEach(post);
  }

  // ---------- text recognition ----------
  const TESSERACT = 'https://cdn.jsdelivr.net/npm/tesseract.js@5.1.1/dist/', CORE = 'https://cdn.jsdelivr.net/npm/tesseract.js-core@5.1.1';
  async function recognise(job, keys, images) {
    if (!window.Tesseract) await new Promise((done, stop) => {
      const s = document.createElement('script'); s.src = TESSERACT + 'tesseract.min.js'; s.integrity = 'sha384-GJqSu7vueQ9qN0E9yLPb3Wtpd7OrgK8KmYzC8T1IysG1bcvxvIO4qtYR/D3A991F'; s.crossOrigin = 'anonymous';
      s.onload = done; s.onerror = () => stop(Error('No se pudo descargar el reconocedor de texto. Revisa tu conexión.')); document.head.append(s);
    });
    job.progress = 'Preparando el reconocedor de texto (la primera vez descarga unos 10 MB)…';
    reader ??= await Tesseract.createWorker(['spa', 'eng'], 1, {workerPath: TESSERACT + 'worker.min.js', corePath: CORE});
    const texts = {};
    for (const [i, key] of keys.entries()) {
      if (job.state !== 'running') throw Error('cancelled');
      job.progress = `Reconociendo página ${i + 1} de ${keys.length}`;
      const {data} = await reader.recognize(new Blob([images[i]], {type: 'image/png'}));
      texts[key] = data.lines.filter(l => l.confidence > 30 && l.text.trim()).map(l => ({box: [l.bbox.x0, l.bbox.y0, l.bbox.x1, l.bbox.y1], text: l.text.trim()}));
    }
    return texts;
  }

  // ---------- jobs ----------
  async function execute(key, job, steps, keys) {
    try {
      const list = keys.map(k => [pathOf(k), files.get(k).name]), extra = steps.flatMap(s => s.files);
      let answer;
      for (let round = 0; round < 25; round++) {
        current = job;
        answer = await ask('run', {job: key, steps, files: list}, [...keys, ...extra], key);
        if (!answer.wanted) break;
        await ask('learn', {texts: await recognise(job, answer.wanted, answer.images)}, [], key);
      }
      if (job.state !== 'running') return;
      if (answer.error) Object.assign(job, {state: 'error', detail: answer.error});
      else Object.assign(job, {files: answer.files.map(f => register(f.name, new Blob([f.data], {type: TYPES[extension(f.name)] || ''}))), note: answer.note, state: 'done'});
    } catch (e) { if (job.state === 'running') Object.assign(job, {state: 'error', detail: e.message}); }
  }
  const TYPES = {'.pdf': 'application/pdf', '.png': 'image/png', '.jpg': 'image/jpeg', '.jpeg': 'image/jpeg', '.txt': 'text/plain', '.md': 'text/markdown'};
  const flows = () => { try { return JSON.parse(localStorage.getItem('pliego-flows')) || []; } catch { return []; } };
  const keep = list => { localStorage.setItem('pliego-flows', JSON.stringify(list)); return list; };

  async function answer(method, path, query, body) {
    const [, , area, key, what, page] = path.split('/');
    if (area === 'tools') return {tools: tools ??= await (await real('tools.json')).json()};
    if (area === 'files') {
      if (method === 'POST') { const f = body.get('file'); return register(f.name.replace(/[\\/:*?"<>|\x00-\x1f]/g, '_').slice(-150) || 'archivo', f); }
      if (method === 'DELETE') { files.clear(); sent.clear(); jobs.clear(); if (worker) await ask('forget'); return {ok: true}; }
      const f = lookup(key);
      if (what === 'download') return f;
      if (what === 'info') return f.info ??= await ask('info', {path: pathOf(key)}, [key]);
      if (what === 'content') return ask('content', {path: pathOf(key), page: +page}, [key]);
      if (what === 'page') return {blob: new Blob([await ask('page', {path: pathOf(key), page: +page, width: +query.get('w') || 220}, [key])], {type: 'image/png'})};
    }
    if (area === 'zip') {
      const keys = query.get('ids').split(','); keys.forEach(lookup);
      return {name: 'pliego.zip', blob: new Blob([await ask('zip', {items: keys.map(k => [pathOf(k), files.get(k).name])}, keys)], {type: 'application/zip'})};
    }
    if (area === 'run') {
      const keys = body.files; keys.forEach(lookup);
      const steps = body.steps.map(s => {
        const tool = tools.find(t => t.id === s.tool) || fail(400, 'Herramienta desconocida.');
        const options = {...Object.fromEntries(tool.fields.map(f => [f.key, f.default])), ...s.options}, used = [];
        for (const f of tool.fields) if (f.type === 'file' && options[f.key]) { lookup(options[f.key]); used.push(options[f.key]); options[f.key] = pathOf(options[f.key]); }
        return {tool: s.tool, options, files: used};
      });
      const first = tools.find(t => t.id === steps[0].tool);
      if (keys.length < first.min) fail(400, `Esta herramienta necesita al menos ${first.min} archivo(s).`);
      if (keys.some(k => !first.accept.includes(extension(files.get(k).name)))) fail(400, 'Alguno de los archivos no es del tipo que admite esta herramienta.');
      const job = id(), state = {state: 'running', progress: ''}; jobs.set(job, state); execute(job, state, steps, keys); return {job};
    }
    if (area === 'jobs') {
      const job = jobs.get(key) || fail(404, 'El trabajo ya no existe.');
      if (method === 'DELETE' && job.state === 'running') { job.state = 'cancelled'; restart(Error('cancelled'), key); }
      return job;
    }
    if (area === 'flows') {
      const name = decodeURIComponent(key || '') || String(body?.name || '').trim().slice(0, 60);
      if (method === 'GET') return flows();
      if (method === 'DELETE') return keep(flows().filter(f => f.name !== name));
      if (!name) fail(400, 'Ponle un nombre al flujo.');
      if (!body.steps?.length) fail(400, 'Añade al menos un paso.');
      // Passwords and files are never stored.
      const steps = body.steps.map(s => ({tool: s.tool, options: Object.fromEntries(Object.entries(s.options || {}).filter(([k]) => tools.find(t => t.id === s.tool).fields.some(f => f.key === k && !['password', 'file'].includes(f.type))))}));
      return keep([...flows().filter(f => f.name !== name), {name, steps}]);
    }
    if (area === 'signatures') {
      // Kept in memory only: a browser cannot protect them as Windows does.
      if (method === 'POST') signatures.push({...body, id: id()});
      if (method === 'DELETE') signatures = signatures.filter(s => s.id !== key);
      return [...signatures];
    }
    fail(404, 'No disponible en la versión web.');
  }

  // ---------- the interface keeps using ordinary addresses ----------
  const real = window.fetch.bind(window), local = u => typeof u === 'string' && u.startsWith('/api/');
  const reply = (u, o = {}) => { const url = new URL(u, 'http://x'); return answer(o.method || 'GET', url.pathname, url.searchParams, typeof o.body === 'string' ? JSON.parse(o.body) : o.body); };
  window.fetch = async (u, o) => {
    if (!local(u)) return real(u, o);
    try { return new Response(JSON.stringify(await reply(u, o)), {headers: {'Content-Type': 'application/json'}}); }
    catch (e) { return new Response(JSON.stringify({detail: e.message}), {status: e.status || 500}); }
  };
  const src = Object.getOwnPropertyDescriptor(HTMLImageElement.prototype, 'src'), set = HTMLImageElement.prototype.setAttribute, asked = new WeakMap();
  async function show(img, address) {
    asked.set(img, address);
    try {
      const {blob} = await reply(address), url = URL.createObjectURL(blob);
      if (asked.get(img) !== address) return URL.revokeObjectURL(url);
      img.addEventListener('load', () => URL.revokeObjectURL(url), {once: true}); src.set.call(img, url);
    } catch { if (asked.get(img) === address) img.dispatchEvent(new Event('error')); }
  }
  Object.defineProperty(HTMLImageElement.prototype, 'src', {...src, set(v) { local(v) ? show(this, v) : (asked.delete(this), src.set.call(this, v)); }});
  HTMLImageElement.prototype.setAttribute = function (k, v) { k === 'src' ? this.src = v : set.call(this, k, v); };
  document.addEventListener('click', async e => {
    const link = e.target.closest?.('a[href^="/api/"]');
    if (!link) return;
    e.preventDefault();
    try {
      const {blob, name} = await reply(link.getAttribute('href')), a = document.createElement('a');
      a.href = URL.createObjectURL(blob); a.download = name; a.click(); setTimeout(() => URL.revokeObjectURL(a.href), 60000);
    } catch (x) { alert(x.message); }
  }, true);
})();

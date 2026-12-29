// Runs Pliego's Python engine away from the page, so the interface never freezes.
let py, ready, libraries, started = false;
const loaded = new Set(), tell = data => postMessage(data);

const OFFLINE = 'No se pudo descargar una parte del motor. Revisa tu conexión y repite.';
const offline = e => { throw Object.assign(Error(OFFLINE), {plain: true, cause: e}); };
async function fetchChecked(url, sha256) {
  const r = await fetch(url, sha256 ? {integrity: 'sha256-' + btoa(String.fromCharCode(...sha256.match(/../g).map(x => parseInt(x, 16))))} : {}).catch(offline);
  if (!r.ok) offline(r.status);
  return r.arrayBuffer();
}
async function need(groups) {
  const missing = [...new Set(groups)].filter(g => !loaded.has(g));
  if (!missing.length) return;
  tell({progress: 'Descargando lo que necesita esta herramienta (solo la primera vez)…'});
  const wheels = [...new Set(missing.flatMap(g => libraries.groups[g].wheels))], native = [...new Set(missing.flatMap(g => libraries.groups[g].pyodide))];
  for (const name of native) await isolated(() => py.loadPackage(name, {messageCallback() {}, errorCallback: offline}).catch(offline));
  for (const [name, data] of await Promise.all(wheels.map(async w => [w, await fetchChecked(libraries.wheels[w].url, libraries.wheels[w].sha256)]))) {
    if (libraries.wheels[name].native) await installNative(name, data);
    else py.unpackArchive(data, 'wheel');
  }
  py.runPython('import importlib; importlib.invalidate_caches()');
  missing.forEach(g => loaded.add(g));
}
async function isolated(load) {
  // MuPDF, Pillow and OpenCV each carry their own libjpeg. Pyodide keeps one table with the addresses of everybody's
  // functions where the first library wins, so the others would call MuPDF's copy, which is not compatible, and crash.
  // Each package keeps what it found while loading; what it added is removed so that the next one finds its own.
  const table = py._module.GOT, before = new Set(Object.keys(table));
  await load();
  for (const symbol of Object.keys(table)) if (!before.has(symbol)) delete table[symbol];
}
async function installNative(name, data) {
  // loadPackage also prepares the compiled parts of a wheel. It takes an address, so a local one is given.
  const file = libraries.wheels[name].url.split('/').pop(), real = self.fetch;
  self.fetch = (u, o) => String(u?.url ?? u).endsWith(file) ? Promise.resolve(new Response(data)) : real(u, o);
  try { await isolated(() => py.loadPackage(libraries.wheels[name].url, {messageCallback() {}, checkIntegrity: false})); } finally { self.fetch = real; }
}
async function start(base) {
  tell({progress: 'Preparando el motor (solo la primera vez tarda más)…'});
  libraries = await (await fetch(base + 'libraries.json')).json();
  importScripts(libraries.pyodide + 'pyodide.js');
  const engine = fetchChecked(base + 'engine.zip');
  py = await loadPyodide({indexURL: libraries.pyodide});
  await need(['base']);
  py.FS.mkdirTree('/app'); py.unpackArchive(await engine, 'zip', {extractDir: '/app'});
  py.runPython('import sys; sys.path.insert(0, "/app"); import browser');
  started = true;
}
const call = (name, ...args) => {
  const f = py.runPython(`import browser; browser.${name}`), out = f(...args); f.destroy(); return out;
};
const bytes = proxy => { const b = proxy.getBuffer('u8'), copy = b.data.slice(); b.release(); proxy.destroy(); return copy; };
function shown(action, ...args) {
  const target = py.runPython(`from engine import viewing; viewing.${action}`), pair = call('shown', target, ...args), [error, value] = [pair.get(0), pair.get(1)];
  target.destroy(); pair.destroy();
  if (error) throw Object.assign(Error(error), {plain: true});
  return value;
}
const actions = {
  info: ({path}) => { const v = shown('info', path); return v.toJs({dict_converter: Object.fromEntries}); },
  content: ({path, page}) => { const v = shown('content', path, page); return v.toJs({dict_converter: Object.fromEntries}); },
  page: ({path, page, width}) => bytes(shown('page_png', path, page, width)),
  async run({job, steps, files}) {
    await need(steps.flatMap(s => libraries.tools[s.tool] || []));
    tell({progress: 'Trabajando…'});
    const answer = JSON.parse(call('run', job, JSON.stringify(steps), JSON.stringify(files), text => tell({progress: text})));
    if (answer.wanted) answer.images = answer.wanted.map(key => { const d = py.runPython('import browser; browser.wanted'), v = d.get(key); d.destroy(); return bytes(v); });
    if (answer.files) answer.files = answer.files.map(([path, name]) => ({name, data: py.FS.readFile(path)}));
    if (!answer.wanted) call('shutil.rmtree', '/work/' + job, true);
    return answer;
  },
  learn: ({texts}) => { call('learn', JSON.stringify(texts)); },
  zip: ({items}) => bytes(call('bundle', JSON.stringify(items))),
  forget: () => { py.runPython('import browser, shutil\nfor p in browser.WORK.iterdir(): shutil.rmtree(p, ignore_errors=True)\nbrowser.known.clear()'); },
};
// One thing at a time: the PDF library cannot work on two at once.
let last = Promise.resolve();
onmessage = ({data: {id, action, args, blobs, base}}) => {
  last = last.then(async () => {
    try {
      await (ready ??= start(base));
      for (const [path, blob] of blobs) {
        py.FS.mkdirTree(path.replace(/\/[^/]+$/, ''));
        py.FS.writeFile(path, new Uint8Array(await blob.arrayBuffer()));
      }
      tell({id, value: await actions[action](args)});
    } catch (e) {
      // Nothing works without the engine: the next attempt needs a clean worker.
      if (!started) return tell({id, error: OFFLINE, unready: true, detail: String(e.stack || e)});
      // A crash inside the compiled code leaves Python unusable, so the page must start another worker.
      const broken = e instanceof WebAssembly.RuntimeError || /fatally failed|memory access|out of memory|unreachable/i.test(String(e));
      if (broken) return tell({id, broken, detail: String(e.stack || e)});
      tell({id, error: e.plain ? e.message : 'No se pudo completar esta operación en el navegador.', detail: e.plain ? '' : String(e.stack || e)});
    }
  });
};

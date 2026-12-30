// Processo principale: finestra, database, avvio del motore Python e ponte con l'interfaccia.
const { app, BrowserWindow, ipcMain, dialog, shell } = require('electron')
const { spawn } = require('node:child_process')
const path = require('node:path')
const fs = require('node:fs')
const os = require('node:os')
const readline = require('node:readline')
const { Store, DEFAULTS } = require('./db')
const { createTelegram } = require('./telegram')

const IS_WIN = process.platform === 'win32'
// prove in sviluppo: STREAM_TO_SHORTS_USER_DATA (database e config) e STREAM_TO_SHORTS_DATA_DIR (video e libreria) tengono
// lontani i dati veri dell'app. Vanno impostati prima di 'ready'.
if (process.env.STREAM_TO_SHORTS_USER_DATA) app.setPath('userData', path.resolve(process.env.STREAM_TO_SHORTS_USER_DATA))
// database and settings live in the 'Stream to Shorts' folder of the user's application data
else app.setPath('userData', path.join(app.getPath('appData'), 'Stream to Shorts'))
let win, store
let monitor = null
// thinking: il regista sta lavorando (thinkingRun = il processo, thinkingSince/directorMoments per la stima)
// discovering: run della ricerca delle live finite (null = ferma)
const state = { monitor: 'stopped', streamers: {}, jobs: {}, vods: {}, log: [], library: { sources: [], ideas: [] },
  thinking: false, thinkingRun: null, thinkingSince: 0, directorMoments: 0, making: {}, discovering: null,
  // virality: punteggi 0-100 di idee e video (engine/virality.py); search: ultima ricerca nella libreria
  virality: { ideas: {}, clips: {} }, search: { q: '', results: [], running: false, cost: null, error: null },
  // spazio: ultimo resoconto (engine/storage.py), avvisi del motore, spostamento della cartella dei dati
  storage: null, disk: null, move: null }

// ---------------------------------------------------------------- percorsi

function rootDir() {
  // in sviluppo: la cartella del repository. Nell'app installata il motore Python (con il suo .venv, alcuni GB)
  // resta nel repository: il percorso e' scritto in Resources/engine-root.txt al momento della build.
  if (!app.isPackaged) return path.resolve(__dirname, '..', '..')
  try {
    const p = fs.readFileSync(path.join(process.resourcesPath, 'engine-root.txt'), 'utf8').trim()
    if (p && fs.existsSync(path.join(p, 'engine', 'engine.py'))) return p
  } catch {}
  return process.resourcesPath
}
function iconPath() {
  return app.isPackaged ? path.join(process.resourcesPath, 'icon.png') : path.join(rootDir(), 'assets', 'icon.png')
}
function engineDir() { return path.join(rootDir(), 'engine') }
function pythonBin() {
  const venv = path.join(rootDir(), '.venv')
  return IS_WIN ? path.join(venv, 'Scripts', 'python.exe') : path.join(venv, 'bin', 'python')
}
// cartella dei dati su un disco esterno (SSD) scollegato: non si crea una cartella finta al suo posto
function volumeMissing(d) {
  const abs = path.resolve(d)
  if (IS_WIN) { const root = path.parse(abs).root; return root && !fs.existsSync(root) ? root : null }
  const m = abs.match(/^\/Volumes\/[^/]+/)
  return m && !fs.existsSync(m[0]) ? m[0] : null
}
function dataDir() {
  const d = store.settings().data_dir || defaultDataDir()
  const miss = volumeMissing(d)
  if (miss) throw new Error(`The data disk is not connected (${miss}): connect it or choose another folder in Storage.`)
  fs.mkdirSync(d, { recursive: true })
  return d
}
function dataDirSafe() { try { return { dir: dataDir(), error: null } } catch (e) { return { dir: store.settings().data_dir, error: e.message } } }
function envWithPath() {
  const extra = IS_WIN ? [] : ['/opt/homebrew/bin', '/usr/local/bin', path.join(os.homedir(), '.local', 'bin')]
  const binDir = path.dirname(pythonBin())
  return { ...process.env, PYTHONUNBUFFERED: '1', PYTHONIOENCODING: 'utf-8', PYTHONUTF8: '1',
    PATH: [binDir, ...extra, process.env.PATH].join(path.delimiter) }
}

// ---------------------------------------------------------------- controlli sui dati che arrivano dall'interfaccia

const ID_RE = /^[\w.\-]{1,160}$/
// giochi riconosciuti (cfg "game" e "game" per streamer)
const GAMES = ['auto', 'gta5_rp', 'gta6']
function checkId(id) {
  if (typeof id !== 'string' || !ID_RE.test(id) || id.includes('..')) throw new Error('Invalid identifier')
  return id
}
function defaultDataDir() {
  if (process.env.STREAM_TO_SHORTS_DATA_DIR) return path.resolve(process.env.STREAM_TO_SHORTS_DATA_DIR)
  return path.join(os.homedir(), IS_WIN ? 'Videos' : 'Movies', 'Stream to Shorts')
}
function isInside(root, p) {
  const rel = path.relative(path.resolve(root), path.resolve(p))
  return rel === '' || (!!rel && !rel.startsWith('..') && !path.isAbsolute(rel))
}
function inData(p) {
  // un percorso ricevuto (o letto dal database) deve stare nella cartella dei dati
  if (typeof p !== 'string' || !p) throw new Error('Missing path')
  const roots = [dataDir(), defaultDataDir()]
  let real = p
  try { real = fs.realpathSync(p) } catch {}
  if (!roots.some(r => isInside(r, p) && isInside(fs.existsSync(r) ? fs.realpathSync(r) : r, real))) throw new Error('Path outside the data folder')
  return p
}
function cleanName(s) {
  // nomi liberi (streamer): niente separatori di cartella ne' '..'
  return String(s || '').replace(/[\\/:*?"<>|\x00-\x1f]/g, ' ').replace(/\.\.+/g, '.').trim().slice(0, 60)
}
function clipById(id) {
  checkId(id)
  const c = store.clips().find(x => x.id === id)
  if (!c) throw new Error('Video not found')
  inData(c.dir)
  return c
}
const safe = (fn) => async (...a) => { try { return await fn(...a) } catch (e) { return { ok: false, error: e.message } } }
function writeConfig() {
  const s = store.settings()
  // game per streamer: solo se scelto (vuoto = vale il "game" generale)
  const cfg = { ...s, streamers: store.streamers().filter(x => x.enabled)
    .map(x => ({ name: x.name, url: x.url, ...(GAMES.includes(x.game) ? { game: x.game } : {}) })) }
  delete cfg.telegram_token   // il token del bot resta nel database dell'app: al motore non serve
  if (!cfg.postforme.caption) cfg.postforme.caption = '{streamer} #gaming #clips'
  const f = path.join(app.getPath('userData'), 'config.json')
  fs.writeFileSync(f, JSON.stringify(cfg, null, 1))
  return f
}

// ---------------------------------------------------------------- motore

let telegram = null
function send(ev) { if (win && !win.isDestroyed()) win.webContents.send('event', ev) }

function pushLog(level, msg) {
  state.log.push({ ts: Date.now() / 1000, level, msg })
  if (state.log.length > 400) state.log.shift()
}

function busyKinds() { return new Set([...runs.values()].map(r => r.kind)) }

function fixIdeas(ideas) {
  // un'idea resta 'making' nel file se il processo che la montava si e' chiuso male (o l'app e' stata chiusa):
  // se nessun processo la sta montando davvero, torna tra le proposte
  if (!Array.isArray(ideas)) return ideas
  const ingesting = busyKinds().has('ingest')
  return ideas.map(i => i.status === 'making' && !state.making[i.id] && !ingesting ? { ...i, status: 'proposed' } : i)
}
function fixSources(sources) {
  // una live rimasta "analisi" senza un processo che la sta analizzando e' stata interrotta (annullata o app chiusa)
  if (!Array.isArray(sources)) return []
  const k = busyKinds()
  const busy = k.has('ingest') || k.has('discover') || k.has('monitor')
  return sources.map(s => s.status === 'analisi' && !busy ? { ...s, status: 'interrotta' } : s)
}

// messaggi di avviso del motore quando un blocco non viene analizzato (ripiego se manca l'evento block_error)
const SKIP_RE = [
  [/^(.*): block (\S+) skipped: (.*)$/s, m => ({ stage: 'scelta momenti', block: m[2], error: m[3] })],
  [/^moment check skipped \((.*)\)$/s, m => ({ stage: 'verifica', block: '', error: m[1] })],
]
function addSkipped(r, src, item) {
  const v = src && state.vods[src]
  if (!v) return
  v.skipped = [...(v.skipped || []), { ...item, error: String(item.error || '').slice(0, 300) }].slice(-50)
}
function batchVods(vodId) { return vodId ? Object.values(state.vods).filter(v => v.batch === vodId) : [] }

function handleEvent(ev, ctx = {}) {
  ev.event = ev.event || ev.type
  const r = ctx.run ? runs.get(ctx.run) : null
  switch (ev.event) {
    case 'log':
      pushLog(ev.level, ev.msg)
      if (r && ev.level === 'warning' && !r.structuredSkips && typeof ev.msg === 'string') {
        for (const [re, f] of SKIP_RE) { const m = ev.msg.match(re); if (m) { addSkipped(r, r.curSrc, f(m)); break } }
      }
      if (typeof ev.msg === 'string') {
        const m = ev.msg.match(/^Director: (\d+) moments sent/)
        if (m) state.directorMoments = +m[1]
      }
      break
    case 'block_error':
      // evento strutturato (se il motore lo manda): {stage, src, sid, streamer, block, error}
      if (r) r.structuredSkips = true
      addSkipped(r, ev.src || r?.curSrc, { stage: ev.stage, block: ev.block || '', error: ev.error || '' })
      break
    case 'blocks_failed': {
      // {stage: 'scout'|'verifica', failed, total, reason}: blocchi che Claude non ha analizzato
      if (r) r.structuredSkips = true
      const v = state.vods[ev.src || r?.curSrc]
      if (v) v.blocksFailed = { ...(v.blocksFailed || {}), [ev.stage === 'verifica' ? 'verifica' : 'scout']: { failed: +ev.failed || 0, total: +ev.total || 0, reason: String(ev.reason || '').slice(0, 300) } }
      break
    }
    case 'quality': {
      // {funny_chat, funny_audio}: quali segnali di risata sono stati usati in questa analisi
      const v = state.vods[ev.src || r?.curSrc]
      if (v) v.quality = { funny_chat: !!ev.funny_chat, funny_audio: !!ev.funny_audio }
      break
    }
    case 'status': state.streamers = ev.streamers; break
    case 'storage': state.storage = ev; break
    case 'cleaned':
      if (ev.freed) pushLog('info', `Storage: freed ${fmtGB(ev.freed)} (${CLEAN_LABELS[ev.what] || ev.what})`)
      break
    case 'disk':
      state.disk = { ...ev, ts: Date.now() / 1000 }
      if (ev.state === 'cleaned') pushLog('info', `Storage: automatically freed ${fmtGB(ev.freed)} of unneeded files (${fmtGB(ev.free)} free)`)
      else pushLog('warning', `Disk almost full: ${fmtGB(ev.free)} free. ${ev.state === 'critical' ? 'Recordings stopped' : 'New recordings and downloads paused'} until you free up space (Storage in the menu).`)
      break
    case 'move': state.move = { ...(state.move || {}), ...ev, running: ev.stage !== 'done' }; break
    case 'candidate_skipped': pushLog('warning', `${ev.streamer}: moment skipped (${ev.reason})`); break
    case 'monitor': state.monitor = ev.state; break
    case 'recording': pushLog('info', `${ev.streamer}: recording ${ev.state === 'started' ? 'started' : 'finished'}`); break
    case 'candidate': pushLog('info', `${ev.streamer}: strong moment at ${Math.round(ev.at)}s (${ev.reasons.join(', ')})`); break
    case 'job':
      state.jobs[ev.id] = { ...(state.jobs[ev.id] || { started: Date.now() / 1000 }), ...ev, run: ctx.run }
      if (ev.stage === 'errore') pushLog('error', `Clip ${ev.id}: ${ev.error}`)
      // durante un'aggiunta di live: dopo il regista si monta
      else for (const v of batchVods(ctx.vodId)) if (['momenti', 'regista'].includes(v.stage)) v.stage = 'montaggio'
      break
    case 'clip':
      store.upsertClip(ev)
      setImmediate(refreshVirality)
      delete state.jobs[ev.id]
      if (ctx.rerender) pushLog('info', `Video re-edited: "${ev.plan?.title}"`)
      else pushLog('info', `New video ready: "${ev.plan?.title}" (${ev.streamer}, rating ${ev.plan?.viral_score})`)
      break
    case 'rerender_done': delete state.jobs[ev.id]; break
    case 'critique': {
      const c = ev.critique || {}
      const n = Array.isArray(c.problemi) ? c.problemi.length : 0
      pushLog('info', `Edit review (${ev.id}): ${n ? `${n} problem${n === 1 ? '' : 's'}` : 'no problems'}${Array.isArray(c.corretto) && c.corretto.length ? ` · fixed: ${c.corretto.join('; ')}` : ''}`)
      break
    }
    case 'meme_added': pushLog('info', `Meme added: ${ev.meme?.id || ''}${ev.meme?.tags?.length ? ` (${ev.meme.tags.slice(0, 4).join(', ')})` : ''}`); break
    case 'meme_removed': pushLog('info', `Meme deleted: ${ev.id || ''}`); break
    case 'memes': ev.memes = cleanMemes(ev.memes); break
    case 'warning': pushLog('warning', ev.msg || 'Warning'); break
    case 'discarded':
      delete state.jobs[ev.id]
      pushLog('info', `Rejected (rating ${ev.score}): ${ev.why}`)
      break
    case 'vod': {
      const key = ev.src || null
      if (ev.stage === 'fatto') { for (const v of batchVods(ctx.vodId)) if (!['errore', 'annullato'].includes(v.stage)) v.stage = 'finito'; break }
      if (key) {
        const old = state.vods[key] || { started: Date.now() / 1000 }
        // il progresso complessivo non torna indietro (ogni fase riparte da 0)
        state.vods[key] = { ...old, batch: ctx.vodId || old.batch, run: ctx.run, ...ev, stageSince: ev.stage !== old.stage ? Date.now() / 1000 : old.stageSince }
        if (r) { r.curSrc = key; if (ev.sid) r.sids.add(ev.sid) }
      }
      break
    }
    case 'discover': {
      const f = ev.found || []
      pushLog('info', f.length ? `Finished streams found: ${f.map(v => `${v.streamer} (${Math.round(v.duration / 360) / 10} h)`).join(', ')} — downloading them` : 'No new finished streams in the last 24 hours')
      break
    }
    case 'library': state.library = { sources: fixSources(ev.sources), ideas: fixIdeas(ev.ideas) || [] }; break
    case 'ideas':
      if (ev.ideas) state.library.ideas = fixIdeas(ev.ideas)
      if (ev.stage === 'thinking') {
        state.thinking = true; state.thinkingRun = ctx.run; state.thinkingSince = Date.now() / 1000
        if (Number.isFinite(ev.moments)) state.directorMoments = ev.moments
        for (const v of batchVods(ctx.vodId)) if (v.stage === 'momenti') { v.stage = 'regista'; v.stageSince = Date.now() / 1000 }
      }
      if (ev.new != null) {
        if (state.thinkingSince && state.directorMoments) learnDirector(Date.now() / 1000 - state.thinkingSince, state.directorMoments)
        state.thinking = false; state.thinkingRun = null; state.thinkingSince = 0
        pushLog('info', `The director suggested ${ev.new} new ideas`)
      }
      break
    case 'virality':
      state.virality = { ideas: ev.ideas || {}, clips: ev.clips || {} }
      // video nuovi sopra la soglia (Impostazioni > Telegram): arrivano sul telefono
      try { telegram?.onScores(state.virality.clips, store.clips()) } catch (e) { pushLog('error', `Telegram: ${e.message}`) }
      break
    case 'search_results':
      state.search = { ...state.search, q: ev.q || state.search.q, results: Array.isArray(ev.results) ? ev.results : [], cost: ev.cost ?? null, error: ev.error || null }
      break
    case 'error': pushLog('error', ev.msg); break
    case 'preview': case 'previews':
      // anteprime delle inquadrature (engine/preview.py): solo file dentro <clip>/previews
      if (ctx.previewDir) {
        const ok = (f) => typeof f === 'string' && isInside(ctx.previewDir, f) && /\.jpg$/i.test(f)
        if (ev.event === 'preview' && !ok(ev.file)) delete ev.file
        if (ev.event === 'previews') ev.items = (Array.isArray(ev.items) ? ev.items : []).map(x => (x && x.file && !ok(x.file) ? { ...x, file: undefined } : x))
      }
      break
  }
  send({ ...ev, ...ctx })
}

// tempo del regista: si ricorda i secondi per momento dell'ultima volta (per la stima nella pagina Idee)
function learnDirector(secs, moments) {
  if (!(secs > 5 && moments > 0)) return
  const prev = store.settings()._director_rate || {}
  const rate = secs / moments
  const avg = prev.rate ? prev.rate * 0.6 + rate * 0.4 : rate
  try { store.saveSettings({ _director_rate: { rate: Math.round(avg * 100) / 100, last: Math.round(secs), moments } }) } catch {}
}

// processi del motore ancora vivi: run -> { p, kind, started, cancelled, group, ... }
const runs = new Map()
let runSeq = 0
// si possono annullare dall'interfaccia (il monitor ha il suo Ferma). Il rimontaggio scrive final.next.mp4 e prende
// il posto di final.mp4 solo a render finito: annullarlo lascia il video di prima intatto
const CANCELLABLE = new Set(['ingest', 'discover', 'ideas', 'make', 'compile', 'rerender'])

function killTree(p, sig = 'SIGTERM', group = true) {
  // ferma il processo e tutti i suoi figli (ffmpeg, whisper, claude, yt-dlp)
  const pid = p?.pid
  if (!Number.isInteger(pid) || pid <= 1) return
  try {
    if (IS_WIN) spawn('taskkill', ['/pid', String(pid), '/T', '/F'], { windowsHide: true })
    else if (group) process.kill(-pid, sig)      // gruppo di processi (spawn con detached: true)
    else p.kill(sig)
  } catch {}
}

function cancelRun(run) {
  if (typeof run !== 'string' || !/^r\d+$/.test(run)) throw new Error('Invalid job')
  const r = runs.get(run)
  if (!r) return { ok: true, gone: true }
  if (!CANCELLABLE.has(r.kind)) throw new Error('This job cannot be cancelled')
  if (r.cancelled) return { ok: true }
  r.cancelled = true
  pushLog('info', `Cancelled: ${RUN_LABELS[r.kind] || r.kind}`)
  killTree(r.p, 'SIGTERM', r.group)
  // chi non si ferma con le buone (o figli rimasti nel gruppo) dopo 4 secondi viene chiuso a forza
  if (!IS_WIN) setTimeout(() => killTree(r.p, 'SIGKILL', r.group), 4000)
  send({ event: 'cancelling', run })
  return { ok: true }
}
const RUN_LABELS = { ingest: 'stream analysis', discover: 'search for finished streams', ideas: 'director (ideas)', make: 'video edit', compile: 'ranking', rerender: 'video re-edit' }

function markSourcesCancelled(sids) {
  // la live interrotta non resta "in analisi": source.json passa a errore (come quando il motore fallisce)
  for (const sid of sids) {
    try {
      checkId(sid)
      const f = path.join(dataDir(), 'library', 'sources', sid, 'source.json')
      if (!fs.existsSync(f)) continue
      const s = JSON.parse(fs.readFileSync(f, 'utf8'))
      if (s.status === 'pronta') continue
      s.status = 'errore'; s.error = 'annullata'
      fs.writeFileSync(f + '.tmp', JSON.stringify(s, null, 1)); fs.renameSync(f + '.tmp', f)
    } catch (e) { pushLog('debug', `source ${sid}: ${e.message}`) }
  }
}

function runEngine(args, ctx = {}, onDone = () => {}, script = 'engine.py') {
  // avvia engine.py: gli eventi JSON passano a handleEvent; onDone(code, info) arriva una sola volta,
  // anche se il processo non parte (python mancante) invece di far cadere l'app
  const run = `r${++runSeq}`
  const kind = ctx.kind || args[0] || script.replace(/\.py$/, '')
  ctx = { ...ctx, run }
  const info = { last: null, error: null, stderr: '', cancelled: false }
  const rec = { p: null, kind, started: Date.now() / 1000, cancelled: false, group: false, sids: new Set(), curSrc: null }
  let finished = false
  const done = (code) => {
    if (finished) return
    finished = true
    runs.delete(run)
    const cancelled = info.cancelled = rec.cancelled
    // i lavori di questo processo ancora aperti non resteranno "in lavorazione" per sempre
    for (const j of Object.values(state.jobs)) if (j.run === run && j.stage !== 'errore') {
      if (cancelled) { j.stage = 'annullato'; j.error = null }
      else if (code === 0) delete state.jobs[j.id]
      else { j.stage = 'errore'; j.error = info.error || lastLine(info.stderr) || 'the process stopped'; pushLog('error', `Clip ${j.id}: ${j.error}`) }
    }
    for (const v of Object.values(state.vods)) if (v.run === run || (ctx.vodId && v.batch === ctx.vodId)) {
      if (cancelled && !['finito', 'errore'].includes(v.stage)) { v.stage = 'annullato'; v.progress = 0 }
    }
    if (state.thinkingRun === run) { state.thinking = false; state.thinkingRun = null; state.thinkingSince = 0 }
    if (cancelled) markSourcesCancelled(rec.sids)
    else if (code !== 0 && !info.error && info.stderr) pushLog('error', `${args[0] || script}: ${lastLine(info.stderr)}`)
    if (!IS_WIN && rec.group && !cancelled) killTree(rec.p, 'SIGTERM', true)   // figli rimasti orfani nel gruppo
    send({ event: 'run', cmd: args[0] || script, code, run, cancelled })
    try { onDone(code, info) } catch (e) { pushLog('error', e.message) }
  }
  const py = pythonBin()
  let p
  try {
    if (!fs.existsSync(py)) throw new Error(`Engine Python not found (${py}). Run the setup script.`)
    if (state.move?.running && args[0] !== 'move-data') throw new Error('The data is being moved: try again shortly')
    // tutto tranne il monitor parte in un gruppo di processi suo: Annulla chiude anche ffmpeg, whisper, claude…
    // (il monitor si ferma con SIGTERM al solo Python, che chiude da se' le registrazioni)
    rec.group = !IS_WIN && kind !== 'monitor'
    p = spawn(py, ['-u', path.join(engineDir(), script), ...args, '--config', writeConfig(), '--data', dataDir()],
      { env: envWithPath(), cwd: engineDir(), windowsHide: true, detached: rec.group })
  } catch (e) {
    p = { pid: 0, run, kill() {}, on() { return this } }
    info.error = e.message
    handleEvent({ event: 'error', msg: e.message }, ctx)
    setImmediate(() => done(-1))
    return p
  }
  p.run = run
  rec.p = p
  runs.set(run, rec)
  p.on('error', e => {
    info.error = `The engine could not start: ${e.message}`
    handleEvent({ event: 'error', msg: info.error }, ctx)
    done(-1)
  })
  readline.createInterface({ input: p.stdout }).on('line', line => {
    let ev
    try { ev = JSON.parse(line) } catch { if (line.trim()) pushLog('debug', line); return }
    try {
      handleEvent(ev, ctx)
      if (ev.event === 'error') info.error = ev.msg
      else if (ev.event !== 'log') info.last = ev
    } catch (e) { pushLog('debug', `unhandled event: ${e.message}`) }
  })
  readline.createInterface({ input: p.stderr }).on('line', line => {
    info.stderr = (info.stderr + line + '\n').slice(-4000)
    if (line.trim() && !/FP16|warnings.warn/.test(line)) pushLog('debug', line)
  })
  p.on('close', code => done(code ?? -1))
  return p
}
function lastLine(s) { return (s || '').trim().split('\n').filter(Boolean).slice(-1)[0]?.slice(0, 400) || '' }

function runOnce(args, { timeout = 0, ctx = {}, script = 'engine.py' } = {}) {
  // comando breve: ritorna l'ultimo evento significativo (o l'errore)
  return new Promise(resolve => {
    let timer = null
    const p = runEngine(args, ctx, (code, info) => {
      clearTimeout(timer)
      if (info.cancelled) return resolve({ ok: false, cancelled: true, error: 'Cancelled' })
      resolve(code === 0 ? { ok: true, ev: info.last } : { ok: false, error: info.error || info.stderr.slice(-600) || `the engine stopped (code ${code})` })
    }, script)
    if (timeout) timer = setTimeout(() => killTree(p, 'SIGTERM', runs.get(p.run)?.group), timeout)
  })
}

function startMonitor() {
  if (monitor) return
  if (!store.streamers().some(s => s.enabled)) throw new Error('Add at least one streamer')
  state.monitor = 'starting'
  monitor = runEngine(['monitor'], { kind: 'monitor' }, () => { monitor = null; state.monitor = 'stopped'; state.streamers = {}; send({ event: 'monitor', state: 'stopped' }) })
}
function stopMonitor() {
  if (!monitor) return
  // su Windows SIGTERM non arriva a Python: si chiude tutto l'albero (streamlink e ffmpeg compresi)
  if (IS_WIN) spawn('taskkill', ['/pid', String(monitor.pid), '/T', '/F'], { windowsHide: true })
  else monitor.kill('SIGTERM')
}

let vodSeq = 0
function startIngest(list) {
  // list = [{src, streamer}]: le live entrano in libreria, poi il regista pensa le idee e crea subito le migliori
  const vodId = `batch${++vodSeq}`
  const now = Date.now() / 1000
  for (const x of list) state.vods[x.src] = { src: x.src, streamer: x.streamer, stage: 'avvio', progress: 0, batch: vodId, started: now, stageSince: now, local: !/^https?:\/\//.test(x.src) }
  const p = runEngine(['ingest', '--sources', JSON.stringify(list)], { vodId, kind: 'ingest' }, (code, info) => {
    for (const v of batchVods(vodId)) if (!['errore', 'annullato'].includes(v.stage)) {
      v.stage = code === 0 ? 'finito' : 'errore'; if (code) v.error = info.error || 'the process stopped (see Activity)'
    }
    refreshLibrary()
    send({ event: 'vod' })
  })
  for (const x of list) state.vods[x.src].run = p.run
  return vodId
}
function refreshLibrary() { return runOnce(['library']).then(r => { refreshVirality(); return r }) }

// punteggio virale (0-100, con i motivi) di tutte le idee e i video: script a parte, legge solo i JSON della cartella dati.
// Uno alla volta; se arriva una richiesta mentre gira, si rifa' una volta sola alla fine.
let viralityRun = null, viralityAgain = false
function refreshVirality() {
  if (viralityRun) { viralityAgain = true; return }
  viralityRun = runOnce([], { ctx: { kind: 'virality' }, script: 'virality.py', timeout: 60000 }).finally(() => {
    viralityRun = null
    if (viralityAgain) { viralityAgain = false; refreshVirality() }
  })
}

// ricerca nella libreria con una frase (engine/search.py): filtro locale + una chiamata a Claude
function searchLibrary(q) {
  q = String(q || '').replace(/\s+/g, ' ').trim().slice(0, 200)
  if (!q) throw new Error('Write what to look for')
  if (state.search.running) return { ok: false, error: 'A search is already running' }
  state.search = { q, results: [], running: true, cost: null, error: null }
  return runOnce(['--limit', '10', '--q=' + q], { ctx: { kind: 'search' }, script: 'search.py', timeout: 300000 }).then(r => {
    const ev = r.ok && r.ev?.event === 'search_results' ? r.ev : null
    state.search = { q, results: ev?.results || [], running: false, cost: ev?.cost ?? null, error: ev ? null : (r.error || 'search failed') }
    send({ event: 'search_done' })
    return { ok: !!ev, ...state.search }
  })
}

// "Crea video da qui": il tratto trovato diventa un'idea 'single' in ideas.json e si monta con la strada normale (make --idea)
function makeFromSearch(r) {
  if (!r || typeof r !== 'object') throw new Error('Invalid result')
  const sid = checkId(String(r.sid || ''))
  const f = path.join(dataDir(), 'library', 'sources', sid, 'source.json')
  if (!fs.existsSync(f)) throw new Error('This stream is no longer in the library')
  const src = JSON.parse(fs.readFileSync(f, 'utf8'))
  const dur = Number(src.duration) || 0
  let a = Math.max(0, Number(r.start) || 0), b = Math.min(dur || Infinity, Number(r.end) || a + 30)
  if (!(b > a)) throw new Error('Invalid segment')
  if (b - a > 60) b = a + 60
  const known = (src.moments || []).find(m => m.id === r.moment)
  const clean = (x, n) => String(x || '').replace(/[\x00-\x1f]/g, ' ').trim().slice(0, n)
  const title = clean(r.title, 60) || `${src.streamer}: ${clean(r.why, 50)}`
  const tag = String(src.streamer || '').toLowerCase().replace(/[^a-z0-9_]/g, '')
  const id = `idea_${Date.now()}_cerca`
  const idea = {
    format: 'single', title, header: title.toUpperCase().split(/\s+/).slice(0, 6).join(' '),
    caption: `${title} #gta #gtarp${tag ? ' #' + tag : ''} #shorts`, score: Math.max(1, Math.min(10, Math.round(Number(r.score) || 6))),
    why: clean(r.why, 300) || 'Found with the search', intro_voice: title, outro_voice: '',
    items: [{ moment: known ? known.id : `${sid}:cerca_${Math.round(a)}`, start: a, end: b, zoom: (a + b) / 2, label: '', voice: '', streamer: src.streamer }],
    id, status: 'proposed', created: Date.now() / 1000, language: src.language || undefined, origin: 'search', query: clean(state.search.q, 200),
  }
  const fi = path.join(dataDir(), 'library', 'ideas.json')
  const ideas = fs.existsSync(fi) ? JSON.parse(fs.readFileSync(fi, 'utf8')) : []
  ideas.push(idea)
  fs.writeFileSync(fi + '.tmp', JSON.stringify(ideas, null, 1)); fs.renameSync(fi + '.tmp', fi)
  state.library.ideas = ideas
  makeIdea(id)
  refreshVirality()
  return { ok: true, id }
}
// live finite nelle ultime 24 ore degli streamer seguiti: le trova, le scarica e le mette in libreria
function discoverVods(manual = false) {
  const s = store.settings()
  if (state.discovering || (!manual && s.auto_vods === false) || !store.streamers().some(x => x.enabled)) return false
  pushLog('info', 'Looking for streams finished in the last 24 hours…')
  const p = runEngine([], { kind: 'discover' }, () => { state.discovering = null; refreshLibrary(); send({ event: 'vod' }) }, 'discover.py')
  state.discovering = p.run && runs.has(p.run) ? p.run : null
  return !!state.discovering
}
function thinkIdeas() {
  if (state.thinking) return
  state.thinking = true
  state.thinkingSince = Date.now() / 1000
  const p = runEngine(['ideas'], {}, () => { state.thinking = false; state.thinkingRun = null; state.thinkingSince = 0; refreshLibrary() })
  if (runs.has(p.run)) state.thinkingRun = p.run
}
function makeIdea(id, auto = false) {
  checkId(id)
  if (state.making[id]) return
  state.making[id] = 'starting'
  // auto: creazione automatica, se dopo il montaggio vale meno di 7 si scarta (engine run_make auto=True)
  const p = runEngine(['make', '--idea', id, ...(auto ? ['--auto'] : [])], {}, () => { delete state.making[id]; refreshLibrary() })
  if (runs.has(p.run)) state.making[id] = p.run
}

// ogni tot ore (Impostazioni > Creazione automatica) crea da sola la migliore idea proposta sopra la soglia (70/100).
// Una alla volta; un'idea gia' scartata in automatico (sotto il 7 dopo il montaggio) non si riprova.
function autoBestIdea() {
  const s = store.settings()
  const h = Number(s.auto_best_hours) || 0
  const now = Date.now() / 1000
  if (h <= 0 || now - (Number(s.auto_best_last) || 0) < h * 3600 || Object.keys(state.making).length) return
  const vir = state.virality?.ideas || {}
  const min = Math.max(70, Number(s.auto_best_min) || 70)
  const best = (state.library?.ideas || [])
    .filter(i => i.status === 'proposed' && (vir[i.id]?.score || 0) >= min && !vir[i.id]?.below_bar && !/automatic/.test(i.error || ''))
    .sort((a, b) => vir[b.id].score - vir[a.id].score)[0]
  if (!best) return
  store.saveSettings({ auto_best_last: now })
  pushLog('info', `Automatic creation: the best idea is "${best.title}" (${vir[best.id].score}/100)`)
  try { makeIdea(best.id, true) } catch (e) { pushLog('error', `Automatic creation: ${e.message}`) }
}

function setIdeaStatus(id, status) {
  checkId(id)
  if (!['proposed', 'rejected', 'made'].includes(status)) throw new Error('Invalid status')
  const f = path.join(dataDir(), 'library', 'ideas.json')
  if (!fs.existsSync(f)) return
  const ideas = JSON.parse(fs.readFileSync(f, 'utf8'))
  for (const i of ideas) if (i.id === id) i.status = status
  fs.writeFileSync(f + '.tmp', JSON.stringify(ideas, null, 1)); fs.renameSync(f + '.tmp', f)
  state.library.ideas = ideas
}

// ---------------------------------------------------------------- spazio su disco

const GB = 1024 ** 3
function fmtGB(b) { b = +b || 0; return b >= GB ? `${(b / GB).toFixed(1)} GB` : `${Math.round(b / 1024 ** 2)} MB` }
const CLEAN_LABELS = { junk: 'unneeded files', raw: 'source videos of old clips', library: 'unused sources',
  failed: 'streams that cannot be recovered', pending: 'interrupted streams waiting', rejected: 'rejected videos' }
function diskFree() {
  const d = dataDirSafe()
  if (d.error) return { error: d.error }
  try { const s = fs.statfsSync(d.dir); return { free: s.bavail * s.bsize, total: s.blocks * s.bsize, dir: d.dir } } catch (e) { return { error: e.message } }
}
function dirBytes(p) {
  let n = 0
  try {
    for (const e of fs.readdirSync(p, { withFileTypes: true })) {
      const f = path.join(p, e.name)
      if (e.isDirectory()) n += dirBytes(f); else if (e.isFile()) { try { n += fs.statSync(f).size } catch {} }
    }
  } catch {}
  return n
}
// video scartati: cartelle delle clip con stato "rejected" che stanno davvero nella cartella dei dati
function rejectedClips() {
  const root = path.join(dataDir(), 'clips')
  return store.clips().filter(c => c.status === 'rejected' && c.dir && isInside(root, c.dir) && path.resolve(c.dir) !== path.resolve(root))
}
async function storageReport() {
  const r = await runOnce(['storage'], { timeout: 120000 })
  if (!r.ok) return r
  const rej = rejectedClips()
  state.storage = { ...r.ev, cats: { ...r.ev.cats, rejected: { bytes: rej.reduce((n, c) => n + dirBytes(c.dir), 0), count: rej.length } } }
  return { ok: true, report: state.storage }
}
async function storageClean(what) {
  if (!(what in CLEAN_LABELS)) throw new Error('Invalid category')
  const rep = state.storage || (await storageReport()).report
  const cat = rep?.cats?.[what] || {}
  const rej = what === 'rejected' ? rejectedClips() : []
  if (what === 'rejected' && !rej.length) return { ok: true, freed: 0 }
  const detail = {
    junk: 'Empty recording pieces, half-finished joins and temporary files. It does not touch videos, sources or running streams.',
    raw: `The source video (raw.mp4) of clips older than ${rep?.cats?.raw?.days ?? 3} days. The finished videos stay, but those clips can no longer be changed or re-edited.`,
    library: `The library sources not used in the last ${rep?.cats?.library?.hours ?? 6} hours (those with suggested ideas stay). They would be deleted anyway after 24 hours.`,
    failed: 'The recorded streams that failed to enter the library several times. They will be lost.',
    pending: 'The interrupted streams waiting to enter the library the next time automatic clipping starts. They will be lost and will not become videos.',
    rejected: `${rej.length} videos you rejected, with their files. They also disappear from the "Rejected" list.`,
  }[what]
  const r = await dialog.showMessageBox(win, {
    type: what === 'junk' ? 'question' : 'warning', buttons: ['Delete', 'Cancel'], defaultId: what === 'junk' ? 0 : 1, cancelId: 1,
    message: `Delete ${CLEAN_LABELS[what]} (${fmtGB(cat.bytes)})?`, detail: detail + '\n\nThis cannot be undone.' })
  if (r.response !== 0) return { ok: false, cancelled: true }
  const args = ['clean', '--what', what]
  if (what === 'rejected') args.push('--ids', JSON.stringify(rej.map(c => path.basename(c.dir))))
  const res = await runOnce(args, { timeout: 600000 })
  if (!res.ok) return res
  if (what === 'rejected') store.deleteClips(rej.map(c => c.id))
  if (what === 'library') refreshLibrary()
  await storageReport()
  return { ok: true, freed: res.ev?.freed ?? null }
}
// cancella insieme i video scelti nella pagina Video (file e riga nel database), dopo una conferma
async function deleteClipsBatch(ids) {
  const root = path.join(dataDir(), 'clips')
  const want = new Set((Array.isArray(ids) ? ids : []).map(String))
  const list = store.clips().filter(c => want.has(String(c.id)) && !rerendering[c.id] && c.dir && isInside(root, c.dir)
    && path.resolve(c.dir) !== path.resolve(root))
  if (!list.length) return { ok: false, error: 'No videos to delete (those being re-edited stay)' }
  const bytes = list.reduce((n, c) => n + dirBytes(c.dir), 0)
  const pub = list.filter(c => c.status === 'published').length
  const r = await dialog.showMessageBox(win, { type: 'warning', buttons: ['Delete', 'Cancel'], defaultId: 1, cancelId: 1,
    message: `Delete ${list.length} videos (${fmtGB(bytes)})?`,
    detail: `They disappear from the app and the disk, with their files.${pub ? ` ${pub} are already published: they stay on the social networks.` : ''}\n\nThis cannot be undone.` })
  if (r.response !== 0) return { ok: false, cancelled: true }
  const res = await runOnce(['clean', '--what', 'rejected', '--ids', JSON.stringify(list.map(c => path.basename(c.dir)))], { timeout: 600000 })
  if (!res.ok) return res
  store.deleteClips(list.map(c => c.id))
  pushLog('info', `Deleted ${list.length} videos (${fmtGB(bytes)})`)
  return { ok: true, count: list.length, freed: bytes }
}
const waitFor = (fn, ms) => new Promise(res => { const t0 = Date.now(); const i = setInterval(() => { if (fn() || Date.now() - t0 > ms) { clearInterval(i); res(fn()) } }, 300) })
// sceglie una cartella nuova per i dati (anche su un SSD esterno): sposta tutto li', oppure la usa e basta
async function pickDataDir() {
  if (state.move?.running) throw new Error('A move is already running')
  const r = await dialog.showOpenDialog(win, { title: 'Where to keep videos, library and recordings', buttonLabel: 'Choose',
    properties: ['openDirectory', 'createDirectory'] })
  if (r.canceled || !r.filePaths[0]) return { ok: false, cancelled: true }
  const picked = r.filePaths[0]
  const target = path.basename(picked) === 'Stream to Shorts' ? picked : path.join(picked, 'Stream to Shorts')
  const cur = dataDirSafe()
  if (cur.dir && path.resolve(target) === path.resolve(cur.dir)) throw new Error('The data is already in this folder')
  if (cur.dir && (isInside(cur.dir, target) || isInside(target, cur.dir))) throw new Error('The new folder cannot be inside the current one (or the other way round)')
  if (fs.existsSync(path.join(target, '.stream-to-shorts-moving')))
    throw new Error(`In ${target} there is a move left halfway: delete that folder and try again`)
  const hasData = fs.existsSync(target) && fs.readdirSync(target).some(f => f !== '.DS_Store')
  const used = cur.error ? 0 : dirBytes(cur.dir)
  let free = null
  try { const sf = fs.statfsSync(fs.existsSync(target) ? target : picked); free = sf.bavail * sf.bsize } catch {}
  const canMove = !cur.error && !hasData
  const buttons = canMove ? ['Move the data', 'Use the empty folder', 'Cancel'] : ['Use this folder', 'Cancel']
  const ans = await dialog.showMessageBox(win, {
    type: 'question', buttons, defaultId: 0, cancelId: buttons.length - 1,
    message: canMove ? 'Move the data to the new folder?' : 'Use this folder for the data?',
    detail: (canMove
      ? `From: ${cur.dir}\nTo: ${target}\n\n${fmtGB(used)} of videos, library and recordings${free != null ? ` (the new disk has ${fmtGB(free)} free)` : ''}. ` +
        'Automatic clipping stops during the move and starts again afterwards. "Use the empty folder" leaves the old data where it is and starts from scratch.'
      : hasData ? `In ${target} there is already Stream to Shorts data: the app will use it.` : `The app will use ${target}.`) +
      '\n\nIf it is an external SSD, it must stay connected while the app records or edits.' })
  if (ans.response === buttons.length - 1) return { ok: false, cancelled: true }
  if (!(canMove && ans.response === 0)) {
    fs.mkdirSync(target, { recursive: true })
    store.saveSettings({ data_dir: target })
    pushLog('info', `Data folder: ${target}`)
    refreshLibrary()
    return { ok: true, path: target, moved: false }
  }
  // sullo stesso disco lo spostamento e' un cambio di nome: non serve spazio in piu'
  let sameDisk = false
  try { let q = target; while (!fs.existsSync(q)) q = path.dirname(q); sameDisk = fs.statSync(q).dev === fs.statSync(cur.dir).dev } catch {}
  if (!sameDisk && free != null && free < used + GB) throw new Error(`Not enough space on the new disk: needed ${fmtGB(used + GB)}, free ${fmtGB(free)}`)
  const busy = [...runs.values()].filter(x => x.kind !== 'monitor')
  if (busy.length) throw new Error('Wait for the running jobs to finish (or cancel them) before moving the data')
  const wasMonitor = !!monitor
  if (monitor) { stopMonitor(); await waitFor(() => !monitor, 60000) }
  if (monitor) throw new Error('Automatic clipping did not stop: try again')
  let realFrom = null
  try { realFrom = fs.realpathSync(cur.dir) } catch {}
  state.move = { running: true, stage: 'prepare', progress: 0, from: cur.dir, target }
  const res = await runOnce(['move-data', '--to', target])
  if (res.ok && res.ev?.path) {
    store.saveSettings({ data_dir: res.ev.path })
    let n = store.rewriteClipPaths(path.resolve(cur.dir), res.ev.path)
    if (realFrom && realFrom !== path.resolve(cur.dir)) n += store.rewriteClipPaths(realFrom, res.ev.path)
    state.move = { running: false, done: true, target: res.ev.path }
    pushLog('info', `Data moved to ${res.ev.path} (${n} videos updated)`)
    refreshLibrary()
    storageReport().catch(() => {})
  } else {
    state.move = { running: false, error: res.error || 'move failed' }
    pushLog('error', `Moving the data: ${state.move.error}`)
  }
  if (wasMonitor) { try { startMonitor() } catch {} }
  return res.ok ? { ok: true, path: res.ev?.path, moved: true } : { ok: false, error: state.move.error }
}

// ---------------------------------------------------------------- IPC

// opzioni di "Montaggio" accettate per un rerender: tutto il resto viene ignorato
const OVERRIDES = {
  narration: ['off', 'intro', 'full'],
  style: ['story', 'reaction'],
  layout: ['auto', 'cutout', 'split', 'scene'],      // scene = Libera: disposizione dell'editor stile OBS (overrides.scene)
  mix: ['leggero', 'normale'],
  track: ['auto', 'on', 'off', 'cinematic'],      // "Segui l'azione" (reframe che segue il soggetto)
}
const SWITCHES = ['cold_open', 'replay', 'names', 'memes', 'emoji']
// scena Libera: {game, cam|null, front, cut} con riquadri [x, y, w, h] in pixel del video finale; null se non valida
function cleanScene(sc) {
  if (!sc || typeof sc !== 'object') return null
  const box = b => Array.isArray(b) && b.length === 4 && b.every(v => Number.isFinite(Number(v))) ? b.map(v => Math.round(Number(v))) : null
  const g = box(sc.game), c = box(sc.cam)
  if (!g || g[2] < 40 || g[3] < 40) return null
  return { game: g, cam: c && c[2] >= 40 && c[3] >= 40 ? c : null, front: sc.front === 'game' ? 'game' : 'cam', cut: !!(sc.cut && c) }
}
function cleanOverrides(o) {
  const out = {}
  if (!o || typeof o !== 'object') return out
  for (const [k, vals] of Object.entries(OVERRIDES)) if (vals.includes(o[k])) out[k] = o[k]
  for (const k of ['voice_db', 'sfx_db', 'music_db']) {
    const n = Number(o[k])
    if (o[k] !== undefined && Number.isFinite(n)) out[k] = Math.max(-12, Math.min(6, Math.round(n)))
  }
  if (typeof o.sfx === 'boolean') out.sfx = o.sfx
  // interruttori degli effetti del montaggio (false = spento): apertura sul momento, replay, etichette, meme, emoji
  for (const k of SWITCHES) if (typeof o[k] === 'boolean') out[k] = o[k]
  // ritocchi a mano dell'editor (null = torna automatico)
  if (o.segments === null) out.segments = null
  else if (Array.isArray(o.segments)) {
    const segs = o.segments.slice(0, 40).map(x => Array.isArray(x) ? [Number(x[0]), Number(x[1])] : [NaN, NaN])
      .filter(([a, b]) => Number.isFinite(a) && Number.isFinite(b) && a >= 0 && b - a >= 0.3)
      .map(([a, b]) => [Math.round(a * 1000) / 1000, Math.round(b * 1000) / 1000])
    if (segs.length) out.segments = segs
  }
  if (o.captions === null) out.captions = null
  else if (Array.isArray(o.captions)) {
    out.captions = o.captions.slice(0, 5000).filter(e => e && Number.isFinite(Number(e.s))).map(e => {
      const x = { s: Math.round(Number(e.s) * 1000) / 1000 }
      if (Number.isInteger(e.i) && e.i >= 0) x.i = e.i
      if (typeof e.from === 'string') x.from = e.from.slice(0, 80)
      if (typeof e.w === 'string') x.w = e.w.replace(/\s+/g, ' ').trim().slice(0, 40)
      if (e.spk === 0 || e.spk === 1) x.spk = e.spk
      return x
    }).filter(x => 'w' in x || 'spk' in x)
  }
  // scena Libera (editor stile OBS): riquadri in pixel del video finale 1080x1920, anche in parte fuori
  if (o.scene === null) out.scene = null
  else { const sc = cleanScene(o.scene); if (sc) out.scene = sc }
  for (const k of ['cam_box', 'game_box']) {
    if (o[k] === null) out[k] = null
    else if (Array.isArray(o[k]) && o[k].length === 4 && o[k].every(v => Number.isFinite(Number(v)))) {
      const [x, y, w, h] = o[k].map(v => Math.round(Number(v)))
      if (w >= 16 && h >= 16 && x >= -4 && y >= -4 && x + w <= 8200 && y + h <= 8200) out[k] = [Math.max(0, x), Math.max(0, y), w, h]
    }
  }
  return out
}
const rerendering = {}
function rerenderClip(id, overrides, title) {
  const c = clipById(id)
  if (rerendering[id]) return Promise.resolve({ ok: false, error: 'This video is already being re-edited' })
  const args = ['rerender', '--clip', c.dir, '--overrides', JSON.stringify(cleanOverrides(overrides))]
  if (typeof title === 'string' && title.trim() && title.trim() !== c.title) args.push('--title', title.trim().slice(0, 200))
  rerendering[id] = true
  state.jobs[id] = { id, streamer: c.streamer, stage: 'rimontaggio', started: Date.now() / 1000 }
  return runOnce(args, { ctx: { rerender: id, kind: 'rerender' } }).then(r => {
    delete rerendering[id]
    if (r.ok || r.cancelled) delete state.jobs[id]      // annullato: resta il video di prima, niente da segnalare
    if (r.cancelled) for (const f of ['final.next.mp4', 'final.next.jpg']) try { fs.rmSync(path.join(c.dir, f), { force: true }) } catch {}
    return { ...r, clips: store.clips() }
  })
}

// ---------------------------------------------------------------- editor della clip (tagli, sottotitoli, riquadri)

function editInfo(id) {
  const c = clipById(id)
  return runOnce(['editinfo', '--clip', c.dir], { timeout: 60000 }).then(r => {
    if (!r.ok) return r
    const ev = r.ev || {}
    if (ev.event !== 'editinfo') return { ok: false, error: 'invalid answer from the engine' }
    const { event, ...rest } = ev
    return { ok: true, ...rest }
  })
}

function ffmpeg(args, timeout = 120000) {
  return new Promise((resolve, reject) => {
    const p = spawn('ffmpeg', ['-hide_banner', '-v', 'error', '-y', ...args], { env: envWithPath(), windowsHide: true })
    let err = ''
    const t = setTimeout(() => { try { p.kill('SIGKILL') } catch {} }, timeout)
    p.stderr.on('data', d => { err = (err + d).slice(-2000) })
    p.on('error', e => { clearTimeout(t); reject(e) })
    p.on('close', code => { clearTimeout(t); code === 0 ? resolve() : reject(new Error(err.trim().split('\n').pop() || `ffmpeg code ${code}`)) })
  })
}

const stripJobs = {}
function filmstrip(id, durArg) {
  // una sola passata di ffmpeg su tutto raw.mp4, un fotogramma ogni `step` secondi, in <clip>/thumbs/: i tratti
  // scelgono i loro ~10 fotogrammi per tempo, cosi' la cache resta buona qualunque taglio si faccia
  const c = clipById(id)
  const raw = path.join(c.dir, 'raw.mp4')
  if (!fs.existsSync(raw)) return Promise.resolve({ ok: false, error: 'Source video not found' })
  const dir = path.join(c.dir, 'thumbs')
  const meta = path.join(dir, 'strip.json')
  const key = `${fs.statSync(raw).size}:${Math.round(fs.statSync(raw).mtimeMs)}`
  try {
    const m = JSON.parse(fs.readFileSync(meta, 'utf8'))
    if (m.key === key && m.count > 0 && fs.existsSync(path.join(dir, m.files[m.count - 1]))) return Promise.resolve({ ok: true, ...m, dir })
  } catch {}
  if (stripJobs[id]) return stripJobs[id]
  const dur = Number(durArg) > 0 ? Number(durArg) : 0
  const step = Math.max(0.5, Math.round((dur || 60) / 240 * 10) / 10)
  fs.rmSync(dir, { recursive: true, force: true })
  fs.mkdirSync(dir, { recursive: true })
  stripJobs[id] = ffmpeg(['-i', raw, '-an', '-vf', `fps=1/${step},scale=-2:96`, '-q:v', '6', path.join(dir, 'f_%04d.jpg')], 300000).then(() => {
    const files = fs.readdirSync(dir).filter(f => /^f_\d+\.jpg$/.test(f)).sort()
    // il fotogramma k (da 0) e' l'istante k * step (fps=1/step, arrotondamento al piu' vicino)
    const m = { key, step, count: files.length, files }
    fs.writeFileSync(meta, JSON.stringify(m))
    return { ok: true, ...m, dir }
  }).catch(e => ({ ok: false, error: e.message })).finally(() => { delete stripJobs[id] })
  return stripJobs[id]
}

function sourceFrame(id, t) {
  // un fotogramma grande della sorgente all'istante t (per disegnare i riquadri di webcam e gioco)
  const c = clipById(id)
  const raw = path.join(c.dir, 'raw.mp4')
  t = Math.max(0, Number(t) || 0)
  const dir = path.join(c.dir, 'thumbs')
  fs.mkdirSync(dir, { recursive: true })
  const out = path.join(dir, `frame_${Math.round(t * 10)}.jpg`)
  if (fs.existsSync(out)) return Promise.resolve({ ok: true, file: out })
  return ffmpeg(['-ss', t.toFixed(2), '-i', raw, '-frames:v', '1', '-vf', 'scale=960:-2', '-q:v', '4', out], 60000)
    .then(() => ({ ok: true, file: out })).catch(e => ({ ok: false, error: e.message }))
}
function clipInfo(id) {
  // parametri di montaggio salvati nel clip.json (per riempire il pannello Montaggio)
  const c = clipById(id)
  const f = path.join(c.dir, 'clip.json')
  let rec = {}
  try { rec = JSON.parse(fs.readFileSync(inData(f), 'utf8')) } catch {}
  const plan = rec.plan || {}
  return {
    ok: true, style: rec.style || plan.style || null, layout: rec.layout || c.layout || null,
    voice: rec.voice || null, narration: rec.narration || null, mix: rec.mix || rec.audio_profile || null,
    sfx: Array.isArray(rec.sfx) ? rec.sfx.length : rec.sfx ?? null,
    hook_voice: plan.hook_voice || '', outro_voice: plan.outro_voice || '',
    overrides: rec.overrides || null, rerendering: !!rerendering[id],
    scene: rec.scene ? cleanScene(rec.scene) : null,       // scena Libera usata dal render (se il motore la scrive)
    raw_removed: !!rec.raw_removed && !rec.parts_spec && !fs.existsSync(path.join(c.dir, 'raw.mp4')),
    critique: cleanCritique(rec.critique),
    cost_usd: Number.isFinite(Number(rec.cost_usd)) && rec.cost_usd !== null ? Number(rec.cost_usd) : null,
    claude_calls: Number.isFinite(Number(rec.claude_calls)) ? Number(rec.claude_calls) : null,
    // effetti che il piano usa davvero (un interruttore senza il suo effetto non cambia niente)
    effects: {
      cold_open: !!plan.cold_open, replay: !!plan.replay, names: Array.isArray(plan.names) && plan.names.length > 0,
      memes: !!plan.meme, emoji: Array.isArray(plan.emoji) && plan.emoji.length > 0,
    },
  }
}

// critica del montaggio salvata dal motore (engine.run_critic): solo testi brevi e numeri
function cleanCritique(c) {
  if (!c || typeof c !== 'object') return null
  const txt = (v, n = 300) => typeof v === 'string' ? v.replace(/\s+/g, ' ').trim().slice(0, n) : ''
  const strs = (a, n = 8) => (Array.isArray(a) ? a : []).filter(x => typeof x === 'string').slice(0, n).map(x => txt(x, 200))
  const ck = c.controlli && typeof c.controlli === 'object' ? c.controlli : {}
  const ld = ck.loudness && typeof ck.loudness === 'object' ? ck.loudness : {}
  return {
    funziona: txt(c.funziona), da_tenere: txt(c.da_tenere),
    problemi: (Array.isArray(c.problemi) ? c.problemi : []).filter(p => p && typeof p === 'object' && txt(p.cosa)).slice(0, 3)
      .map(p => ({ t: Number.isFinite(Number(p.t)) ? Number(p.t) : null, cosa: txt(p.cosa, 200), correzione: txt(p.correzione, 200) })),
    corretto: strs(c.corretto, 4),
    controlli: strs(ck.problemi), controlli_dopo: Array.isArray(c.controlli_dopo) ? strs(c.controlli_dopo) : null,
    lufs: Number.isFinite(Number(ld.I)) && ld.I !== null ? Number(ld.I) : null,
    errore_correzione: txt(c.errore_correzione, 200) || null,
    t: Number.isFinite(Number(c.t)) ? Number(c.t) : null,
  }
}

// ---------------------------------------------------------------- meme (engine/memes.py, cartella <data>/memes)

const MEME_ID = /^[a-z0-9][a-z0-9_-]{0,80}$/i
function memesRoot() { return path.join(dataDir(), 'memes') }
function cleanMemes(list) {
  // solo file dentro <data>/memes: l'interfaccia li mostra come anteprima
  const root = memesRoot()
  return (Array.isArray(list) ? list : []).filter(m => m && typeof m.id === 'string' && MEME_ID.test(m.id)).map(m => ({
    id: m.id, tags: (Array.isArray(m.tags) ? m.tags : []).filter(x => typeof x === 'string').slice(0, 12).map(x => x.slice(0, 40)),
    emozione: typeof m.emozione === 'string' ? m.emozione.slice(0, 60) : '',
    testo: typeof m.testo === 'string' ? m.testo.slice(0, 200) : '',
    durata_utile: Number.isFinite(Number(m.durata_utile)) && m.durata_utile !== null ? Number(m.durata_utile) : null,
    path: typeof m.path === 'string' && isInside(root, m.path) && fs.existsSync(m.path) ? m.path : null,
  }))
}
function listMemes() {
  return runOnce(['meme-list'], { timeout: 60000 }).then(r => r.ok && r.ev?.event === 'memes'
    ? { ok: true, memes: cleanMemes(r.ev.memes), dir: memesRoot() } : { ok: false, error: r.error || 'meme list not available' })
}
let memeAdding = false
async function addMemes() {
  if (memeAdding) return { ok: false, error: 'Memes are already being added' }
  const r = await dialog.showOpenDialog(win, { title: 'Add memes (short videos, 10 seconds at most)', buttonLabel: 'Add',
    properties: ['openFile', 'multiSelections'], filters: [{ name: 'Videos', extensions: ['mp4', 'mov', 'webm', 'mkv', 'gif', 'm4v'] }] })
  if (r.canceled || !r.filePaths.length) return { ok: false, cancelled: true }
  memeAdding = true
  const errors = []
  let added = 0
  try {
    // uno alla volta: ognuno fa una chiamata breve a Claude per le etichette
    for (const f of r.filePaths.slice(0, 20)) {
      const x = await runOnce(['meme-add', '--file', f], { timeout: 240000, ctx: { kind: 'meme' } })
      if (x.ok) added++
      else errors.push(`${path.basename(f)}: ${x.error || 'failed'}`)
    }
  } finally { memeAdding = false }
  const l = await listMemes()
  return { ok: added > 0 || !errors.length, added, errors, memes: l.memes || [] }
}
async function removeMeme(id) {
  if (typeof id !== 'string' || !MEME_ID.test(id)) throw new Error('Invalid meme')
  const ans = await dialog.showMessageBox(win, { type: 'warning', buttons: ['Delete', 'Cancel'], defaultId: 1, cancelId: 1,
    message: `Delete the meme "${id}"?`, detail: 'The file is deleted from the memes folder. Videos already edited stay as they are.' })
  if (ans.response !== 0) return { ok: false, cancelled: true }
  const r = await runOnce(['meme-remove', '--id', id], { timeout: 60000 })
  if (!r.ok) return { ok: false, error: r.error }
  return { ok: true, memes: cleanMemes(r.ev?.event === 'memes' ? r.ev.memes : []) }
}

// ---------------------------------------------------------------- anteprime delle inquadrature (engine/preview.py)

const previewRuns = {}
function previewClip(id, layouts, cachedOnly, style) {
  // un fotogramma della clip in ogni inquadratura, col vero editor (cache in <clip>/previews, si rifa' da sola
  // quando cambia il codice delle inquadrature). Avanza con eventi 'preview' {preview: id, layout, file, actual}
  const c = clipById(id)
  const st = OVERRIDES.style.includes(style) ? style : null
  const key = `${id}:${cachedOnly ? 'c' : 'r'}:${st || ''}`
  if (previewRuns[key]) return previewRuns[key]
  let rec = {}
  try { rec = JSON.parse(fs.readFileSync(path.join(c.dir, 'clip.json'), 'utf8')) } catch {}
  if (rec.parts_spec || rec.kind) return Promise.resolve({ ok: false, unavailable: 'multi', error: 'This video has several parts: previews are not available, look at the layouts.' })
  if (!fs.existsSync(path.join(c.dir, 'raw.mp4'))) return Promise.resolve({ ok: false, unavailable: 'raw', error: 'The source video of this clip was deleted: only the layouts are left.' })
  const list = (Array.isArray(layouts) ? layouts : OVERRIDES.layout).filter(l => OVERRIDES.layout.includes(l))
  if (!list.length) return Promise.resolve({ ok: false, error: 'No framing chosen' })
  const dir = path.join(c.dir, 'previews')
  const args = ['--clip', c.dir, '--layouts', [...new Set(list)].join(',')]
  if (cachedOnly) args.push('--cached-only')
  if (st) args.push('--style', st)
  previewRuns[key] = runOnce(args, { script: 'preview.py', timeout: cachedOnly ? 60000 : 900000, ctx: { kind: 'preview', preview: id, previewDir: dir } })
    .then(r => {
      const ev = r.ev || {}
      if (ev.event === 'preview_fatal') return { ok: false, error: ev.msg || 'Previews not available' }
      if (!r.ok) return { ok: false, error: r.error || 'The previews failed' }
      if (ev.event !== 'previews') return { ok: false, error: 'invalid answer from the engine' }
      const items = (ev.items || []).filter(x => x && OVERRIDES.layout.includes(x.layout)).map(x => ({
        layout: x.layout, actual: OVERRIDES.layout.includes(x.actual) ? x.actual : null, error: x.error ? String(x.error).slice(0, 300) : null,
        file: typeof x.file === 'string' && isInside(dir, x.file) && fs.existsSync(x.file) ? x.file : null,
        v: typeof x.file === 'string' ? path.basename(x.file) : '',
      }))
      return { ok: true, items, t: ev.t }
    })
    .finally(() => { delete previewRuns[key] })
  return previewRuns[key]
}

function registerIpc() {
  ipcMain.handle('state', () => ({ ...state, settings: store.settings(), streamerList: store.streamers(), clips: store.clips(), dataDir: dataDirSafe().dir, dataError: dataDirSafe().error, rerendering,
    runs: Object.fromEntries([...runs].map(([id, r]) => [id, { kind: r.kind, started: r.started, cancelled: r.cancelled, cancellable: CANCELLABLE.has(r.kind) }])) }))
  ipcMain.handle('settings:save', (_, patch) => {
    const p = {}
    for (const [k, v] of Object.entries(patch || {})) if (k in DEFAULTS && k !== 'game') p[k] = v
    // "game" e' accettato anche se il valore predefinito non c'e' ancora in DEFAULTS
    if (patch && 'game' in patch) p.game = GAMES.includes(patch.game) ? patch.game : 'auto'
    // inquadratura e scena Libera predefinite: solo valori validi; Libera senza una scena torna Auto
    if ('scene' in p) p.scene = p.scene ? cleanScene(p.scene) : null
    if ('layout' in p && !OVERRIDES.layout.includes(p.layout)) delete p.layout
    const cur = store.settings()
    if ((p.layout ?? cur.layout) === 'scene' && !('scene' in p ? p.scene : cur.scene)) p.layout = 'auto'
    return store.saveSettings(p)
  })
  ipcMain.handle('streamers:add', (_, name, url) => {
    url = String(url || '').trim()
    if (!/^https?:\/\/\S+$/.test(url)) throw new Error('Invalid channel link')
    return store.addStreamer(cleanName(name) || 'streamer', url)
  })
  ipcMain.handle('streamers:remove', (_, id) => store.removeStreamer(Number(id)))
  ipcMain.handle('streamers:toggle', (_, id, on) => store.toggleStreamer(Number(id), !!on))
  ipcMain.handle('streamers:game', (_, id, game) => store.setStreamerGame(Number(id), GAMES.includes(game) ? game : null))
  // Telegram: trova la chat (dopo un messaggio al bot), messaggio di prova, invio dei video gia' pronti sopra la soglia
  ipcMain.handle('telegram:findChat', safe(async (_, token) => ({ ok: true, ...(await telegram.findChat(String(token || '').trim())) })))
  ipcMain.handle('telegram:test', safe(async (_, token, chat) => telegram.test(String(token || '').trim(), String(chat || '').trim())))
  ipcMain.handle('telegram:sendExisting', safe(async () => ({ ok: true, queued: telegram.onScores(state.virality?.clips || {}, store.clips(), true) })))
  // monitor_on: la registrazione riparte da sola alla prossima apertura dell'app; solo "Ferma" la spegne davvero
  ipcMain.handle('monitor:start', () => { try { startMonitor(); store.saveSettings({ monitor_on: true }); return { ok: true } } catch (e) { return { ok: false, error: e.message } } })
  ipcMain.handle('monitor:stop', () => { stopMonitor(); store.saveSettings({ monitor_on: false }); return { ok: true } })
  const cleanList = (list) => (Array.isArray(list) ? list : [])
    .filter(x => x && typeof x.src === 'string' && x.src.trim())
    .map(x => ({ src: x.src.trim(), streamer: cleanName(x.streamer) || 'streamer' }))
  ipcMain.handle('vod:start', (_, src, streamer) => { const l = cleanList([{ src, streamer }]); return l.length ? startIngest(l) : null })
  ipcMain.handle('lib:ingest', (_, list) => { const l = cleanList(list); return l.length ? startIngest(l) : null })
  ipcMain.handle('lib:refresh', () => refreshLibrary())
  ipcMain.handle('lib:discover', () => discoverVods(true))
  ipcMain.handle('lib:search', safe((_, q) => searchLibrary(q)))
  ipcMain.handle('lib:searchMake', safe((_, r) => makeFromSearch(r)))
  ipcMain.handle('ideas:think', () => thinkIdeas())
  ipcMain.handle('idea:make', safe((_, id) => makeIdea(id)))
  ipcMain.handle('idea:status', safe((_, id, status) => setIdeaStatus(id, status)))
  ipcMain.handle('vod:pick', async () => {
    const r = await dialog.showOpenDialog(win, { properties: ['openFile', 'multiSelections'], filters: [{ name: 'Videos', extensions: ['mp4', 'mkv', 'mov', 'ts', 'flv', 'webm'] }] })
    return r.canceled ? null : r.filePaths
  })
  ipcMain.handle('clip:update', (_, id, patch) => {
    clipById(id)
    const p = {}
    if (['review', 'published', 'rejected'].includes(patch?.status)) p.status = patch.status
    if (typeof patch?.caption === 'string') p.caption = patch.caption
    if (typeof patch?.title === 'string') p.title = patch.title
    store.updateClip(id, p)
    return store.clips()
  })
  ipcMain.handle('clip:info', safe((_, id) => clipInfo(id)))
  ipcMain.handle('clip:previews', safe((_, id, layouts, cachedOnly, style) => previewClip(id, layouts, !!cachedOnly, style)))
  // editor: editInfo(id) -> { ok, editable, raw, w, h, fps, raw_duration, plan_segments, words, overrides, facecam, layout }
  ipcMain.handle('clip:editinfo', safe((_, id) => editInfo(id)))
  // filmstrip(id, duration) -> { ok, dir, step, files }   frame(id, t) -> { ok, file }
  ipcMain.handle('clip:filmstrip', safe((_, id, dur) => filmstrip(id, dur)))
  ipcMain.handle('clip:frame', safe((_, id, t) => sourceFrame(id, t)))
  // rerender(id, overrides, title?): overrides = { narration, style, layout, mix, voice_db, sfx_db, music_db, sfx }
  ipcMain.handle('clip:rerender', safe((_, id, overrides, title) => {
    if (typeof overrides === 'string') { title = overrides; overrides = {} } // vecchia firma rerender(id, title)
    return rerenderClip(id, overrides, title)
  }))
  ipcMain.handle('clip:publish', safe(async (_, id, caption) => {
    const c = clipById(id)
    caption = String(caption ?? c.caption ?? '')
    store.updateClip(id, { caption })
    const r = await runOnce(['publish', '--clip', c.dir, '--caption', caption])
    if (r.ok) store.updateClip(id, { status: 'published', published: JSON.stringify(r.ev?.result || {}) })
    return { ...r, clips: store.clips() }
  }))
  ipcMain.handle('clip:compile', safe((_, ids) => {
    ids = (Array.isArray(ids) ? ids : []).filter(x => typeof x === 'string' && ID_RE.test(x))
    const dirs = store.clips().filter(c => ids.includes(c.id)).map(c => inData(c.dir))
    if (dirs.length < 2) throw new Error('At least 2 videos are needed')
    runEngine(['compile', '--clips', JSON.stringify(dirs)])
    return { ok: true }
  }))
  ipcMain.handle('clip:reveal', safe((_, file) => shell.showItemInFolder(inData(file))))
  ipcMain.handle('job:dismiss', (_, id) => {
    if (typeof id === 'string' && ['errore', 'annullato'].includes(state.jobs[id]?.stage)) delete state.jobs[id]
    return { ok: true }
  })
  // job:cancel(runId): ferma il processo (e i suoi figli) di un'analisi, del regista, di un montaggio o della ricerca live
  ipcMain.handle('job:cancel', safe((_, run) => cancelRun(run)))
  ipcMain.handle('vod:dismiss', (_, src) => {
    if (typeof src === 'string' && ['finito', 'errore', 'annullato'].includes(state.vods[src]?.stage)) delete state.vods[src]
    return { ok: true }
  })
  ipcMain.handle('sys:health', () => sysHealth())
  ipcMain.handle('accounts', () => runOnce(['accounts'], { timeout: 90000 }))
  ipcMain.handle('voices', () => runOnce(['voices'], { timeout: 90000 }))
  ipcMain.handle('check', () => runOnce(['check'], { timeout: 120000 }))
  ipcMain.handle('open:data', () => shell.openPath(dataDir()))
  ipcMain.handle('storage:report', safe(() => storageReport()))
  ipcMain.handle('storage:clean', safe((_, what) => storageClean(what)))
  ipcMain.handle('clips:delete', safe((_, ids) => deleteClipsBatch(ids)))
  ipcMain.handle('storage:pick', safe(() => pickDataDir()))
  ipcMain.handle('whisper:download', safe(() => downloadWhisperModel()))
  // meme: listMemes() -> { ok, memes, dir }; addMemes() apre la scelta dei file; removeMeme(id) chiede conferma
  ipcMain.handle('memes:list', safe(() => listMemes()))
  ipcMain.handle('memes:add', safe(() => addMemes()))
  ipcMain.handle('memes:remove', safe((_, id) => removeMeme(id)))
}

// ---------------------------------------------------------------- controlli di qualita' (cosa manca per i risultati migliori)

function findOnPath(bin) {
  const dirs = [...envWithPath().PATH.split(path.delimiter), ...(IS_WIN ? [] : ['/opt/homebrew/bin', '/usr/local/bin'])]
  const names = IS_WIN ? [bin + '.exe', bin] : [bin]
  for (const d of dirs) for (const n of names) {
    try { const f = path.join(d, n); if (d && fs.statSync(f).isFile()) return f } catch {}
  }
  return null
}
function globDir(dir, re, minSize = 0) {
  try { return fs.readdirSync(dir).filter(f => re.test(f)).map(f => path.join(dir, f)).filter(f => fs.statSync(f).size > minSize) } catch { return [] }
}
function sysHealth() {
  const models = path.join(engineDir(), 'models')
  const s = store.settings()
  const custom = String(s.whisper_cpp_model || '').replace(/^~(?=$|[\\/])/, os.homedir())
  const ggml = [...globDir(models, /^ggml-.*\.bin$/, 10e6), ...(custom && fs.existsSync(custom) ? [custom] : [])]
  const cli = findOnPath('whisper-cli')
  const panns = path.join(os.homedir(), 'panns_data')
  const laugh = [...globDir(models, /^Cnn14_DecisionLevelMax.*\.pth$/i, 1e6), ...globDir(panns, /^Cnn14.*\.pth$/i, 1e6)]
  const tdl = path.join(engineDir(), 'bin', IS_WIN ? 'TwitchDownloaderCLI.exe' : 'TwitchDownloaderCLI')
  const voiceRef = path.join(rootDir(), 'voices', 'mine', 'ref.wav')
  const voicePy = path.join(rootDir(), '.venv-voice', IS_WIN ? 'Scripts' : 'bin', IS_WIN ? 'python.exe' : 'python')
  const out = {
    whisper: { cli: !!cli, cliPath: cli, model: ggml.length > 0, modelPath: ggml[0] || null },
    laugh: { ok: laugh.length > 0, path: laugh[0] || null },
    voice: { ref: fs.existsSync(voiceRef), venv: fs.existsSync(voicePy), wanted: s.voice === 'clone' },
    chat: { ok: fs.existsSync(tdl), path: tdl },
  }
  out.warnings = []
  const disk = diskFree()
  out.disk = disk
  if (disk.error) out.warnings.push({ id: 'disk', title: 'Data disk not connected', text: disk.error, action: 'storage' })
  else if (disk.free != null && disk.free < (+s.min_free_gb || 20) * GB)
    out.warnings.push({ id: 'disk', title: 'Disk almost full',
      text: `${fmtGB(disk.free)} free (threshold ${+s.min_free_gb || 20} GB): new recordings and downloads are paused. Free up space or move the data to an external SSD.`,
      action: 'storage' })
  if (!out.whisper.cli || !out.whisper.model)
    out.warnings.push({ id: 'whisper', title: 'Slow transcription',
      text: !out.whisper.cli ? 'whisper-cli is not installed (Mac: brew install whisper-cpp): openai-whisper is used, much slower.'
        : 'The whisper.cpp model is missing (engine/models/ggml-*.bin): openai-whisper is used, much slower.',
      action: out.whisper.cli ? 'whisper-model' : null })
  if (!out.laugh.ok)
    out.warnings.push({ id: 'laugh', title: 'No laugh detection',
      text: 'The laugh model is missing (Cnn14 in engine/models or ~/panns_data): moments are found only from volume and words.' })
  if (!out.chat.ok)
    out.warnings.push({ id: 'chat', title: 'No Twitch chat',
      text: 'TwitchDownloaderCLI is missing in engine/bin: without the chat of finished streams, laughs are less reliable.' })
  if (out.voice.wanted && (!out.voice.ref || !out.voice.venv))
    out.warnings.push({ id: 'voice', title: 'Cloned voice not ready',
      text: `${!out.voice.ref ? 'voices/mine/ref.wav is missing' : 'The .venv-voice environment is missing'}: the narrator switches to the male voice.` })
  return out
}

// ---------------------------------------------------------------- modello di trascrizione veloce (whisper.cpp)

const WHISPER_MODEL = { file: 'ggml-large-v3-turbo-q5_0.bin',
  url: 'https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-large-v3-turbo-q5_0.bin' }
let whisperDownloading = false

// Scarica il modello in engine/models solo dopo il consenso esplicito (circa 550 MB). Il motore lo usa da solo
// (auto_whisper_cpp) se whisper-cli e' installato.
async function downloadWhisperModel() {
  const dir = path.join(engineDir(), 'models')
  const dest = path.join(dir, WHISPER_MODEL.file)
  if (fs.existsSync(dest) && fs.statSync(dest).size > 10e6) return { ok: true, path: dest, already: true }
  if (whisperDownloading) return { ok: false, error: 'download already running' }
  const r = await dialog.showMessageBox(win, {
    type: 'question', buttons: ['Download', 'Cancel'], defaultId: 0, cancelId: 1,
    message: 'Download the fast transcription model?',
    detail: `${WHISPER_MODEL.file} (about 550 MB) from the official whisper.cpp repository on Hugging Face, into ${dir}. ` +
      'whisper-cli must be installed (Mac: brew install whisper-cpp).',
  })
  if (r.response !== 0) return { ok: false, error: 'annullato' }
  whisperDownloading = true
  const part = dest + '.part'
  try {
    fs.mkdirSync(dir, { recursive: true })
    const res = await fetch(WHISPER_MODEL.url)
    if (!res.ok || !res.body) throw new Error(`HTTP ${res.status}`)
    const total = Number(res.headers.get('content-length')) || 0
    const out = fs.createWriteStream(part)
    let got = 0, step = 0
    pushLog('info', `Downloading ${WHISPER_MODEL.file}${total ? ` (${Math.round(total / 1e6)} MB)` : ''}`)
    for await (const chunk of res.body) {
      if (!out.write(chunk)) await new Promise(ok => out.once('drain', ok))
      got += chunk.length
      if (total && got / total >= (step + 1) / 10) { step = Math.floor(10 * got / total); pushLog('info', `Transcription model: ${step * 10}%`) }
    }
    await new Promise((ok, ko) => out.end(err => err ? ko(err) : ok()))
    if (total && got !== total) throw new Error(`incomplete download (${got}/${total} byte)`)
    fs.renameSync(part, dest)
    pushLog('info', `Transcription model ready: ${dest}`)
    return { ok: true, path: dest }
  } catch (e) {
    try { fs.unlinkSync(part) } catch {}
    pushLog('error', `Download of the transcription model failed: ${e.message}`)
    return { ok: false, error: e.message }
  } finally {
    whisperDownloading = false
  }
}

// ---------------------------------------------------------------- avvio

app.whenReady().then(() => {
  store = new Store(path.join(app.getPath('userData'), 'clipper.db'))
  telegram = createTelegram({ userData: app.getPath('userData'), settings: () => store.settings(), ffmpeg, log: pushLog,
    clipFile: (c) => { try { inData(c.dir); return c.file && fs.existsSync(c.file) ? c.file : path.join(c.dir, 'final.mp4') } catch { return null } } })
  if (process.platform === 'darwin' && !app.isPackaged && app.dock) { try { app.dock.setIcon(iconPath()) } catch {} }
  registerIpc()
  win = new BrowserWindow({
    width: 1320, height: 860, minWidth: 980, minHeight: 640,
    backgroundColor: '#0c0c10', title: 'Stream to Shorts', icon: iconPath(),
    titleBarStyle: process.platform === 'darwin' ? 'hiddenInset' : 'default',
    webPreferences: { preload: path.join(__dirname, 'preload.js'), contextIsolation: true, sandbox: false },
  })
  win.loadFile(path.join(__dirname, '..', 'dist', 'index.html'))
  // libreria: elenco all'avvio e pulizia ogni ora (contenuti non usati da 24 ore)
  refreshLibrary()
  setInterval(refreshLibrary, 60 * 60 * 1000)
  setTimeout(() => discoverVods(), 90 * 1000)
  setInterval(() => discoverVods(), 3 * 60 * 60 * 1000)
  setInterval(autoBestIdea, 5 * 60 * 1000)
  // registrazione accesa quando l'app e' stata chiusa (o aggiornata): riparte da sola
  if (store.settings().monitor_on) setTimeout(() => { try { startMonitor(); pushLog('info', 'Stream recording restarted by itself') } catch (e) { pushLog('warning', `Recording not restarted: ${e.message}`) } }, 3000)
})

app.on('window-all-closed', () => { stopMonitor(); app.quit() })
// i processi in un gruppo loro (detached) non si chiudono da soli con l'app: si fermano qui
app.on('will-quit', () => { for (const r of runs.values()) if (r.group) killTree(r.p, 'SIGTERM', true) })

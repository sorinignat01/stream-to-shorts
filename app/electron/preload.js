const { contextBridge, ipcRenderer } = require('electron')

const call = (ch) => (...a) => ipcRenderer.invoke(ch, ...a)

contextBridge.exposeInMainWorld('api', {
  state: call('state'),
  saveSettings: call('settings:save'),
  // Telegram: telegramFindChat(token) -> { ok, id, name }; telegramTest(token, chat) -> { ok }; telegramSendExisting() -> { ok, queued }
  telegramFindChat: call('telegram:findChat'),
  telegramTest: call('telegram:test'),
  telegramSendExisting: call('telegram:sendExisting'),
  addStreamer: call('streamers:add'),
  removeStreamer: call('streamers:remove'),
  toggleStreamer: call('streamers:toggle'),
  startMonitor: call('monitor:start'),
  stopMonitor: call('monitor:stop'),
  startVod: call('vod:start'),
  pickVideo: call('vod:pick'),
  ingest: call('lib:ingest'),
  refreshLibrary: call('lib:refresh'),
  discoverVods: call('lib:discover'),
  // search(q) -> { ok, q, results: [{ sid, streamer, start, end, why, title, score, moment, thumb? }], cost, error? }
  search: call('lib:search'),
  // searchMake(result) -> { ok, id?, error? }: il tratto trovato diventa un'idea e si monta subito
  searchMake: call('lib:searchMake'),
  thinkIdeas: call('ideas:think'),
  makeIdea: call('idea:make'),
  setIdeaStatus: call('idea:status'),
  updateClip: call('clip:update'),
  // rerender(id, overrides, title?) -> { ok, error?, clips }
  rerender: call('clip:rerender'),
  // clipInfo(id) -> { ok, style, layout, ..., overrides, critique, cost_usd, claude_calls, effects: { cold_open, replay, names, memes, emoji } }
  clipInfo: call('clip:info'),
  // previews(id, layouts?, cachedOnly?, style?) -> { ok, items: [{ layout, actual, file, v, error }], t, unavailable?, error? }
  // un fotogramma della clip in ogni inquadratura (engine/preview.py); avanza con eventi { event: 'preview', preview: id, layout, file }
  previews: call('clip:previews'),
  // editor della clip: editInfo(id) -> { ok, editable, raw, w, h, raw_duration, plan_segments, words: [{i,s,e,w,spk}], overrides }
  editInfo: call('clip:editinfo'),
  // filmstrip(id, durata) -> { ok, dir, step, files }: un fotogramma ogni `step` s del video sorgente (cache in <clip>/thumbs)
  filmstrip: call('clip:filmstrip'),
  // sourceFrame(id, t) -> { ok, file }: fotogramma grande della sorgente per i riquadri
  sourceFrame: call('clip:frame'),
  dismissJob: call('job:dismiss'),
  // cancelJob(runId) -> { ok, error? }: ferma analisi, regista, montaggio o ricerca live (processo e figli)
  cancelJob: call('job:cancel'),
  dismissVod: call('vod:dismiss'),
  // health() -> { whisper, laugh, voice, warnings: [{ id, title, text, action? }] }
  health: call('sys:health'),
  setStreamerGame: call('streamers:game'),
  publish: call('clip:publish'),
  reveal: call('clip:reveal'),
  compile: call('clip:compile'),
  accounts: call('accounts'),
  voices: call('voices'),
  check: call('check'),
  openData: call('open:data'),
  // spazio: storageReport() -> { ok, report }; storageClean(cat) -> { ok, freed? } (chiede conferma);
  // pickDataDir() -> { ok, path, moved } sceglie (e se vuoi sposta qui) la cartella dei dati, anche su un SSD
  storageReport: call('storage:report'),
  storageClean: call('storage:clean'),
  // deleteClips(ids) -> { ok, count, freed } | { ok: false, cancelled }: chiede conferma e cancella i video scelti
  deleteClips: call('clips:delete'),
  pickDataDir: call('storage:pick'),
  // scarica il modello whisper.cpp veloce (chiede conferma) -> { ok, path?, already?, error? }
  downloadWhisperModel: call('whisper:download'),
  // meme (cartella <data>/memes): listMemes() -> { ok, memes: [{ id, tags, emozione, testo, durata_utile, path }], dir };
  // addMemes() apre la scelta dei file e li importa (etichette da Claude) -> { ok, added, errors, memes };
  // removeMeme(id) chiede conferma e cancella il file -> { ok, memes }
  listMemes: call('memes:list'),
  addMemes: call('memes:add'),
  removeMeme: call('memes:remove'),
  onEvent: (fn) => {
    const h = (_, ev) => fn(ev)
    ipcRenderer.on('event', h)
    return () => ipcRenderer.removeListener('event', h)
  },
  fileUrl: (p, v) => {
    const u = p.replace(/\\/g, '/')
    return 'file://' + (u.startsWith('/') ? '' : '/') + encodeURI(u).replace(/#/g, '%23').replace(/\?/g, '%3F') + (v ? `?v=${v}` : '')
  },
})

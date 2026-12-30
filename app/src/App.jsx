import { useEffect, useState, useCallback, useRef } from 'react'
import logo from './logo.png'
import { SC_W, SC_H, SC_MIN, SAFE_TOP, SAFE_BOTTOM, SAFE_RIGHT, COL_CX, clone, sceneTextSlots, snapBox, resizeBox, clampBox } from './sceneLayout.js'

const api = window.api
const fmtT = (s) => { s = Math.max(0, Math.round(s || 0)); const h = Math.floor(s / 3600), m = Math.floor(s % 3600 / 60), x = s % 60; return h ? `${h}:${String(m).padStart(2, '0')}:${String(x).padStart(2, '0')}` : `${m}:${String(x).padStart(2, '0')}` }
const ago = (ts) => { const d = Date.now() / 1000 - ts; return d < 60 ? 'just now' : d < 3600 ? `${Math.floor(d / 60)} min ago` : d < 86400 ? `${Math.floor(d / 3600)} h ago` : new Date(ts * 1000).toLocaleDateString('en-GB') }

// 'clip' e 'single' sono video singoli; gli altri formati (classifica, versus…) mettono insieme piu' momenti
const isMulti = (k) => !!k && !['single', 'clip'].includes(k)

const NAV = [
  ['video', 'Videos', 'M4 5h16v14H4z M10 9l5 3-5 3z'],
  ['vod', 'Sources', 'M4 4h4v16H4z M10 4h4v16h-4z M16 5l4 1-3 14-4-1z'],
  ['ideas', 'Ideas', 'M9 18h6 M10 21h4 M12 3a6 6 0 0 0-4 10.5c.6.6 1 1.4 1 2.5h6c0-1.1.4-1.9 1-2.5A6 6 0 0 0 12 3z'],
  ['log', 'Activity', 'M4 6h16 M4 12h16 M4 18h10'],
  ['storage', 'Storage', 'M4 7c0-1.7 3.6-3 8-3s8 1.3 8 3-3.6 3-8 3-8-1.3-8-3z M4 7v10c0 1.7 3.6 3 8 3s8-1.3 8-3V7 M4 12c0 1.7 3.6 3 8 3s8-1.3 8-3'],
  ['settings', 'Settings', 'M12 15a3 3 0 1 0 0-6 3 3 0 0 0 0 6z M19 12l2-1-2-4-2 1-2-1V5h-4v2l-2 1-2-1-2 4 2 1v0l-2 1 2 4 2-1 2 1v2h4v-2l2-1 2 1 2-4z'],
]

function Icon({ d, size = 18 }) {
  return <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round"><path d={d} /></svg>
}

const I = {
  alert: 'M12 8v5 M12 16.5v.5 M10.3 3.9 2.6 17.5A2 2 0 0 0 4.3 20.5h15.4a2 2 0 0 0 1.7-3L13.7 3.9a2 2 0 0 0-3.4 0z',
  check: 'M5 12.5l4.5 4.5L19 7.5',
  plus: 'M12 5v14 M5 12h14',
  spark: 'M12 3l1.8 5.2L19 10l-5.2 1.8L12 17l-1.8-5.2L5 10l5.2-1.8z M19 16l.7 2 2 .7-2 .7-.7 2-.7-2-2-.7 2-.7z',
  film: 'M4 5h16v14H4z M4 9h16 M4 15h16 M8 5v4 M16 5v4 M8 15v4 M16 15v4',
  sliders: 'M4 6h10 M18 6h2 M16 4v4 M4 12h4 M12 12h8 M10 10v4 M4 18h12 M20 18h0 M18 16v4',
}

export default function App() {
  const [st, setSt] = useState(null)
  const [page, setPage] = useState('video')
  const [open, setOpen] = useState(null)
  const [toasts, setToasts] = useState([])
  const refresh = useCallback(() => api.state().then(setSt), [])
  const toast = useCallback((t) => {
    const id = Math.random()
    setToasts(x => [...x.filter(y => y.text !== t.text).slice(-3), { ...t, id }])
    setTimeout(() => setToasts(x => x.filter(y => y.id !== id)), t.err ? 9000 : 5000)
  }, [])

  useEffect(() => {
    refresh()
    const off = api.onEvent((ev) => {
      refresh()
      if (ev.event === 'clip' && !ev.rerender) toast({ text: `Video ready: “${ev.plan?.title || ev.id}”`, go: 'video' })
      else if (ev.event === 'job' && ev.stage === 'errore') toast({ err: true, text: `Video failed: ${ev.error || 'errore'}`, go: 'log' })
      else if (ev.event === 'error' && ev.msg) toast({ err: true, text: ev.msg, go: 'log' })
      else if (ev.event === 'run' && ev.cancelled) toast({ text: 'Job cancelled', go: 'log' })
    })
    const t = setInterval(refresh, 4000)
    const go = (e) => setPage(e.detail)          // avvisi con un pulsante che porta a un'altra pagina
    window.addEventListener('goto', go)
    return () => { off(); clearInterval(t); window.removeEventListener('goto', go) }
  }, [refresh, toast])

  if (!st) return <div className="boot"><img className="logo big" src={logo} alt="" /><span>Stream to Shorts</span></div>
  const jobs = Object.values(st.jobs).sort((a, b) => (b.stage === 'errore') - (a.stage === 'errore') || (b.started || 0) - (a.started || 0))
  const toReview = st.clips.filter(c => c.status === 'review').length
  const running = st.monitor === 'running' || st.monitor === 'starting'
  const proposed = (st.library?.ideas || []).filter(i => i.status === 'proposed').length

  return (
    <div className="shell">
      <aside className="side">
        <div className="brand"><img className="logo" src={logo} alt="" /><div><b>Stream to Shorts</b><small>viral clips from live streams</small></div></div>
        <nav>
          {NAV.map(([id, label, d]) => (
            <button key={id} className={page === id ? 'on' : ''} onClick={() => setPage(id)}>
              <Icon d={d} /> <span>{label}</span>
              {id === 'video' && toReview > 0 && <em className="badge">{toReview}</em>}
              {id === 'ideas' && proposed > 0 && <em className="badge">{proposed}</em>}
              {id === 'vod' && running && <em className="dot live" />}
              {id === 'storage' && (st.dataError || st.disk?.state === 'low' || st.disk?.state === 'critical') && <em className="badge warn">!</em>}
            </button>
          ))}
        </nav>
        {jobs.length > 0 && (
          <div className="jobs">
            <h4>In progress <small>{jobs.filter(j => !DONE_JOB.includes(j.stage)).length || ''}</small></h4>
            {jobs.slice(0, 6).map(j => DONE_JOB.includes(j.stage) ? (
              <div key={j.id} className={'job' + (j.stage === 'errore' ? ' err' : ' off')} title={j.error || ''}>
                {j.stage === 'errore' ? <span className="ico-err">!</span> : <span className="ico-off">–</span>}
                <div><b>{j.streamer || j.id.split('_')[1]}</b><small>{j.stage === 'errore' ? j.error || 'errore' : 'annullato'}</small></div>
                <button className="x sm" title="Hide" onClick={() => api.dismissJob(j.id).then(refresh)}>×</button>
              </div>
            ) : (
              <div key={j.id} className="job">
                <span className="spin" /> <div><b>{j.streamer || j.id.split('_')[1]}</b><small>{jobStage(j.stage)}{j.at != null ? ` · ${fmtT(j.at)}` : ''}{j.started ? ` · ${fmtT(Date.now() / 1000 - j.started)}` : ''}</small></div>
                {canCancel(st, j.run) && <CancelBtn st={st} run={j.run} refresh={refresh} small />}
              </div>
            ))}
            {jobs.length > 6 && <small className="more">and {jobs.length - 6}…</small>}
          </div>
        )}
      </aside>
      <main className="main">
        {page === 'video' && <VideoPage st={st} onOpen={setOpen} go={setPage} refresh={refresh} />}
        {page === 'vod' && <LibraryPage st={st} refresh={refresh} goIdeas={() => setPage('ideas')} />}
        {page === 'ideas' && <IdeasPage st={st} refresh={refresh} goVideo={() => setPage('video')} goSources={() => setPage('vod')} />}
        {page === 'log' && <LogPage st={st} refresh={refresh} />}
        {page === 'storage' && <StoragePage st={st} refresh={refresh} />}
        {page === 'settings' && <SettingsPage st={st} refresh={refresh} />}
      </main>
      {open && <ClipModal key={open} st={st} clip={st.clips.find(c => c.id === open)} onClose={() => setOpen(null)} refresh={refresh} />}
      {toasts.length > 0 && (
        <div className="toasts">
          {toasts.map(t => (
            <button key={t.id} className={'toast' + (t.err ? ' err' : '')} onClick={() => { if (t.go) setPage(t.go); setToasts(x => x.filter(y => y.id !== t.id)) }}>
              <Icon d={t.err ? I.alert : I.check} size={16} /><span>{t.text}</span>
            </button>
          ))}
        </div>
      )}
    </div>
  )
}

// ------------------------------------------------------------ Video

function Empty({ icon, title, text, children }) {
  return (
    <div className="empty">
      <div className="empty-ico"><Icon d={icon} size={26} /></div>
      {title && <b>{title}</b>}
      {text && <p>{text}</p>}
      {children && <div className="row center">{children}</div>}
    </div>
  )
}

// ------------------------------------------------------------ lavori: annulla, fasi, avanzamento

const DONE_JOB = ['errore', 'annullato']
const canCancel = (st, run) => !!run && !!st.runs?.[run]?.cancellable
const JOB_STAGES = { taglio: 'Cutting the moment', ascolto: 'Transcribing', 'montaggio (Claude)': 'Claude is writing the edit', render: 'Rendering the video',
  rimontaggio: 'Re-editing', classifica: 'Building the ranking', critica: 'Reviewing the edit', 'render (correzione)': 'Re-editing with the fix',
  annullato: 'Cancelled', errore: 'Error' }
const jobStage = (k) => JOB_STAGES[k] || FORMATS[k] || k || ''

function CancelBtn({ st, run, refresh, small, label = 'Cancel' }) {
  const [ask, setAsk] = useState(false)
  const [busy, setBusy] = useState(false)
  const r = st.runs?.[run]
  if (!r) return null
  if (r.cancelled || busy) return <button className={'ghost' + (small ? ' xs' : '')} disabled><span className="spin sm" />Cancelling…</button>
  if (!ask) return <button className={'ghost' + (small ? ' xs' : '')} title="Stops the job and all its processes" onClick={() => setAsk(true)}>{label}</button>
  return (
    <span className="confirm">
      {!small && <small>Stop the job?</small>}
      <button className={'danger' + (small ? ' xs' : '')} onClick={async () => { setBusy(true); await api.cancelJob(run); refresh() }}>Yes, stop</button>
      <button className={'ghost' + (small ? ' xs' : '')} onClick={() => setAsk(false)}>No</button>
    </span>
  )
}

// fasi di un'aggiunta di live (nomi esatti degli eventi "vod" di engine.py) e il loro peso sull'avanzamento totale
const STAGES = { avvio: 'Starting', download: 'Downloading the stream', ascolto: 'Transcribing the stream', 'scelta momenti': 'Claude is looking for moments',
  verifica: 'Checking the moments on the video', momenti: 'Moments in the library', regista: 'The director is thinking of ideas', montaggio: 'Editing the videos',
  finito: 'Done', fatto: 'Done', errore: 'Error', annullato: 'Cancelled', interrotta: 'Interrupted' }
const PHASES = [['download', 10], ['ascolto', 30], ['scelta momenti', 25], ['verifica', 15], ['regista', 12], ['montaggio', 8]]
const FINAL = ['finito', 'errore', 'annullato']
const maxPct = new Map()
function directorEta(st) {
  // stima del regista: secondi per momento imparati dall'ultima volta (o 2 s), piu' l'avvio
  const n = st.directorMoments || 0
  const rate = st.settings?._director_rate?.rate || 2
  return n ? Math.round(20 + n * rate) : 0
}
function overall(v, st) {
  // avanzamento complessivo pesato sulle fasi; dentro una fase senza percentuale (trascrizione, regista) avanza
  // piano con il tempo (stima) senza mai arrivare in fondo
  if (v.stage === 'finito') return 100
  const ph = PHASES.filter(([k]) => !(k === 'download' && v.local))
  const tot = ph.reduce((a, [, w]) => a + w, 0)
  const key = v.stage === 'momenti' ? 'regista' : v.stage
  const i = ph.findIndex(([k]) => k === key)
  if (i < 0) return maxPct.get(v.src) || 0
  const before = ph.slice(0, i).reduce((a, [, w]) => a + w, 0)
  const since = Date.now() / 1000 - (v.stageSince || v.started || Date.now() / 1000)
  let within = v.stage === 'momenti' ? 0 : (v.progress || 0) / 100
  if (!v.progress && v.stage === 'ascolto' && v.duration) within = 0.9 * (1 - Math.exp(-since / (v.duration * 0.12)))
  if (!v.progress && v.stage === 'regista') { const eta = directorEta(st) || 120; within = Math.min(0.9, since / eta) }
  const pct = Math.round(100 * (before + ph[i][1] * Math.min(1, within)) / tot)
  const m = Math.max(maxPct.get(v.src) || 0, pct)
  maxPct.set(v.src, m)
  return m
}
function stageDetail(v) {
  if (v.stage === 'scelta momenti' || v.stage === 'verifica' || v.stage === 'download') return v.progress ? `${Math.round(v.progress)}%` : ''
  return ''
}
function Skipped({ list, v }) {
  // blocchi che Claude non ha analizzato (errore o tempo scaduto): il motore li salta, qui si vede quanti e perche'.
  // Con l'evento blocks_failed del motore: "N di M blocchi non analizzati"; senza, dai suoi avvisi nel log.
  const [open, setOpen] = useState(false)
  const bf = v?.blocksFailed
  const q = v?.quality
  const note = q && q.funny_chat === false ? <small className="qnote">no chat: laughs are less reliable</small> : null
  if (bf && Object.values(bf).some(x => x.failed > 0)) return (
    <div className="skipped">
      {Object.entries(bf).filter(([, x]) => x.failed > 0).map(([k, x]) => (
        <div key={k}><span className="link warn"><Icon d={I.alert} size={14} /> {x.failed} of {x.total} blocks not analysed{k === 'verifica' ? ' during the check' : ''}</span>
          {x.reason && <small className="why1" title={x.reason}>{x.reason}</small>}</div>
      ))}
      {note}
    </div>
  )
  if (!list?.length) return note ? <div className="skipped">{note}</div> : null
  const scout = list.filter(x => x.stage !== 'verifica').length, ver = list.length - scout
  const why = [...new Set(list.map(x => x.error).filter(Boolean))]
  return (
    <div className="skipped">
      <button className="link warn" onClick={() => setOpen(x => !x)}>
        <Icon d={I.alert} size={14} /> {list.length} {list.length === 1 ? 'block not analysed' : 'blocks not analysed'}
        {scout && ver ? ` (${scout} in the search, ${ver} in the check)` : ver ? ' during the check' : ''}{open ? ' ▴' : ' ▾'}
      </button>
      {!open && why[0] && <small className="why1">{why[0]}</small>}
      {open && <ul>{list.map((x, k) => <li key={k}><b>{x.stage === 'verifica' ? 'check' : `block ${x.block || '?'}`}</b> {x.error}</li>)}</ul>}
    </div>
  )
}

function VodCard({ v, st, refresh }) {
  const pct = overall(v, st)
  const fin = FINAL.includes(v.stage)
  const det = stageDetail(v)
  const indet = !fin && (v.stage === 'avvio' || (!v.progress && ['download', 'scelta momenti', 'verifica'].includes(v.stage)))
  return (
    <div className="panel vod">
      <div className="row between">
        <div style={{ minWidth: 0 }}><b>{v.streamer}</b><small className="src">{v.src}</small></div>
        <div className="row" style={{ flex: 'none', alignItems: 'center' }}>
          <span className={'pill ' + (v.stage === 'errore' ? 'red' : v.stage === 'finito' ? 'green' : v.stage === 'annullato' ? 'mute' : '')}>{STAGES[v.stage] || v.stage}</span>
          {!fin && canCancel(st, v.run) && <CancelBtn st={st} run={v.run} refresh={refresh} />}
          {fin && <button className="x sm" title="Hide" onClick={() => api.dismissVod(v.src).then(refresh)}>×</button>}
        </div>
      </div>
      <div className={'bar' + (v.stage === 'errore' ? ' red' : '') + (v.stage === 'annullato' ? ' off' : '')}><i style={{ width: `${v.stage === 'errore' ? 100 : v.stage === 'annullato' ? maxPct.get(v.src) || 0 : pct}%` }} />{indet && <s />}</div>
      <small>{[
        !fin && `Total ${pct}%${det ? ` (step ${det})` : ''}`,
        v.duration && `Duration ${fmtT(v.duration)}`,
        !fin && v.block && `block ${v.block}`,
        v.found != null && `${v.found} moments found`,
        v.error,
        !fin && v.started && `da ${fmtT(Date.now() / 1000 - v.started)}`,
      ].filter(Boolean).join(' · ')}</small>
      <Skipped list={v.skipped} v={v} />
    </div>
  )
}

function DirectorBox({ st, refresh }) {
  const [, tick] = useState(0)
  useEffect(() => { const t = setInterval(() => tick(x => x + 1), 1000); return () => clearInterval(t) }, [])
  const since = st.thinkingSince ? Date.now() / 1000 - st.thinkingSince : 0
  const eta = directorEta(st)
  const n = st.directorMoments
  const pct = eta ? Math.min(95, Math.round(100 * since / eta)) : 0
  return (
    <div className="thinking">
      <span className="spin" />
      <div style={{ flex: 1, minWidth: 0 }}>
        <b>The director is going through the library…</b>
        <small>
          {since ? `Running for ${fmtT(since)}` : 'Starting'}
          {eta ? (since < eta ? ` · estimated ${fmtT(eta)}${n ? ` for ${n} moments` : ''} (~${fmtT(eta - since)})` : ` · taking longer than expected (estimate ${fmtT(eta)})`) : ' · looks for themes, characters and stories in the checked moments'}
        </small>
        {eta > 0 && <div className="bar thin"><i style={{ width: `${pct}%` }} /></div>}
      </div>
      {canCancel(st, st.thinkingRun) && <CancelBtn st={st} run={st.thinkingRun} refresh={refresh} />}
    </div>
  )
}

function HealthBanner({ only }) {
  const [h, setH] = useState(null)
  const [msg, setMsg] = useState('')
  const load = () => api.health?.().then(setH).catch(() => {})
  useEffect(() => { load() }, [])
  const list = (h?.warnings || []).filter(w => !only || only.includes(w.id))
  if (!list.length) return null
  const dl = async () => {
    setMsg('Download in progress (see Activity)…')
    const r = await api.downloadWhisperModel()
    setMsg(r?.ok ? 'Model ready.' : r?.error === 'annullato' ? '' : `Failed: ${r?.error || 'errore'}`)
    load()
  }
  return (
    <div className="health">
      <Icon d={I.alert} size={16} />
      <div>
        <b>{list.every(w => w.id === 'disk') ? 'Disk space' : 'Reduced quality'}</b>
        {list.map(w => <p key={w.id}><em>{w.title}.</em> {w.text}{w.action === 'whisper-model' && <> <button className="link" onClick={dl}>Download the model</button></>}
          {w.action === 'storage' && !only?.includes('disk-only') && <> <button className="link" onClick={() => window.dispatchEvent(new CustomEvent('goto', { detail: 'storage' }))}>Open Storage</button></>}</p>)}
        {msg && <p className="ok">{msg}</p>}
      </div>
    </div>
  )
}

function VideoPage({ st, onOpen, go, refresh }) {
  const [tab, setTab] = useState('review')
  const [who, setWho] = useState('')
  const [byScore, setByScore] = useState(false)
  const vir = st.virality?.clips || {}
  const streamers = [...new Set(st.clips.map(c => c.streamer))]
  const list = sortByViral(st.clips.filter(c => c.status === tab && (!who || c.streamer === who)), vir, byScore)
  const counts = { review: 0, published: 0, rejected: 0 }
  st.clips.forEach(c => { counts[c.status] = (counts[c.status] || 0) + 1 })
  const [pick, setPick] = useState(null) // null = modalità normale, Set = scelta dei video per la classifica
  const [note, setNote] = useState('')
  const toggle = (id) => setPick(p => { const n = new Set(p); n.has(id) ? n.delete(id) : n.add(id); return n })
  const compile = async () => {
    await api.compile([...pick]); setPick(null)
    setNote('The ranking is being made: you will find it here in a few minutes.')
  }
  // selezione per cancellare piu' video insieme
  const [del, setDel] = useState(null)          // null = no, Set = video scelti da eliminare
  const [delBusy, setDelBusy] = useState(false)
  const toggleDel = (id) => setDel(p => { const n = new Set(p); n.has(id) ? n.delete(id) : n.add(id); return n })
  const selectWhere = (fn) => setDel(new Set(list.filter(fn).map(c => c.id)))
  const low = (c) => (vir[c.id]?.score ?? c.score * 10) < 70
  const old = (c) => Date.now() / 1000 - (c.created || 0) > 3 * 86400
  const removeSel = async () => {
    setDelBusy(true)
    try {
      const r = await api.deleteClips([...del])
      if (r?.ok) { setDel(null); setNote(`Deleted ${r.count} video.`) } else if (!r?.cancelled) setNote(r?.error || 'The videos could not be deleted.')
    } finally { setDelBusy(false); refresh?.() }
  }
  return (
    <>
      <header className="head">
        <div><h1>Videos</h1><p>Every video is already edited: narrated hook, title, 9:16 reframe, captions. Watch it, adjust the title and publish.</p></div>
        <div className="row">
          {del
            ? <><button className="ghost" onClick={() => setDel(null)}>Cancel</button>
                <button className="danger" disabled={!del.size || delBusy} onClick={removeSel}>{delBusy ? <><span className="spin sm" /> Deleting…</> : `Delete (${del.size})`}</button></>
            : pick ? null
            : <button className="ghost" onClick={() => { setDel(new Set()); setNote('') }} title="Pick several videos and delete them together">Select</button>}
          {del ? null : pick
            ? <><button className="ghost" onClick={() => setPick(null)}>Cancel</button>
                <button className="primary" disabled={pick.size < 2} onClick={compile}>Create ranking ({pick.size})</button></>
            : <button className="ghost" onClick={() => { setPick(new Set()); setNote('') }} title="Joins the best moments in a narrated 'Top 5' video: the format YouTube accepts most easily">Create ranking</button>}
          <button className="ghost" onClick={() => api.openData()}>Open folder</button>
        </div>
      </header>
      {del && <div className="selbar">
        <span>{del.size} selected of {list.length}</span>
        <button className="ghost xs" onClick={() => selectWhere(() => true)}>All</button>
        <button className="ghost xs" onClick={() => setDel(new Set())}>None</button>
        <button className="ghost xs" onClick={() => selectWhere(low)}>Below 70</button>
        <button className="ghost xs" onClick={() => selectWhere(old)}>Older than 3 days</button>
        <button className="ghost xs" onClick={() => setDel(p => new Set(list.filter(c => !p.has(c.id)).map(c => c.id)))}>Invert</button>
      </div>}
      {pick && <div className="msg ok">Pick 2 to 5 videos: Claude ranks them, writes the narrator's lines and edits them into one ranking.</div>}
      {note && <div className="msg ok">{note}</div>}
      <div className="tabs">
        {[['review', 'To review'], ['published', 'Published'], ['rejected', 'Rejected']].map(([k, l]) => (
          <button key={k} className={tab === k ? 'on' : ''} onClick={() => setTab(k)}>{l} <small>{counts[k] || 0}</small></button>
        ))}
        <SortToggle on={byScore} set={setByScore} />
        {streamers.length > 1 && (
          <select value={who} onChange={e => setWho(e.target.value)}>
            <option value="">All streamers</option>
            {streamers.map(s => <option key={s}>{s}</option>)}
          </select>
        )}
      </div>
      {list.length === 0 ? (
        tab === 'review' ? (
          <Empty icon={NAV[0][2]} title="No videos to review"
            text={Object.keys(st.jobs).length ? 'Some videos are in progress: they appear here as soon as they are ready.' : 'Add a finished stream or start the automatic monitor: the best moments arrive here already edited.'}>
            <button className="primary" onClick={() => go('vod')}>Add a stream</button>
            <button className="ghost" onClick={() => go('ideas')}>See the ideas</button>
          </Empty>
        ) : <Empty icon={NAV[0][2]} title={tab === 'published' ? 'Nothing published yet' : 'No rejected videos'}
              text={tab === 'published' ? 'The videos you approve end up here.' : 'The videos you reject stay here, and you can always put them back to review.'} />
      ) : (
        <div className="grid">
          {list.map(c => (
            <button key={c.id} className={'card' + (pick?.has(c.id) || del?.has(c.id) ? ' picked' : '') + (pick && isMulti(c.kind) ? ' dim' : '')}
              onClick={() => del ? toggleDel(c.id) : pick ? (!isMulti(c.kind) && toggle(c.id)) : onOpen(c.id)}>
              <ViralBadge v={vir[c.id]} />
              <div className="thumb">
                {c.thumb ? <img src={api.fileUrl(c.thumb, Math.round(c.duration * 1000))} /> : <div className="noimg" />}
                <span className="score" data-s={c.score >= 8 ? 'hi' : c.score >= 6 ? 'mid' : 'lo'}>{c.score}/10</span>
                {isMulti(c.kind) && <span className="kind">{(FORMATS[c.kind] || c.kind).toUpperCase()}</span>}
                {pick && !isMulti(c.kind) && <span className="tick">{pick.has(c.id) ? '✓' : ''}</span>}
                {del && <span className="tick">{del.has(c.id) ? '✓' : ''}</span>}
                <span className="dur">{fmtT(c.duration)}</span>
              </div>
              <div className="meta"><b>{c.title}</b><small>{c.streamer} · {ago(c.created)}</small></div>
            </button>
          ))}
        </div>
      )}
    </>
  )
}

const LAYOUT_NAMES = { split: 'facecam + gameplay', cutout: 'cut-out streamer', face: 'full-screen face', blur: 'gameplay on a blurred background', full: 'full-screen gameplay' }
const M_NARR = [['off', 'None', 'Stream audio only'], ['intro', 'Hook', 'One line at the start'], ['full', 'Full', 'Also during and at the end']]
const M_STYLE = [['story', 'Story', 'Narrator, title and music'], ['reaction', 'Reaction', 'Straight cut to the reaction, no music']]
const M_MIX = [['leggero', 'Light', 'Voice and effects below the streamer'], ['normale', 'Normal', 'Voice and effects more present']]
// "Segui l'azione": il ritaglio del gameplay segue il soggetto (overrides.track; solo inquadrature Pieno e Diviso)
const M_TRACK = [['auto', 'Automatic'], ['on', 'Yes'], ['off', 'No'], ['cinematic', 'Cinematic']]

// ------------------------------------------------------------ Inquadrature: schemi, anteprime, zone delle piattaforme
// Schemi su una tela 1080x1920 come il video. Misure prese dalle costanti di engine/editor.py (SAFE_*, stack_geometry,
// cutout_geometry, blur_geometry): sono indicative, l'anteprima vera (engine/preview.py) usa il codice del montaggio.
const LAYOUT_INFO = {
  auto: { name: 'Auto', line: 'Chooses from the action', long: 'Wide action (driving, chases, shootouts, groups): full-width webcam on top and the game below (Split). Tight action on one or two characters (dialogue, cutscenes): full-screen game with the streamer cut out on the left (Cutout). No webcam: full-screen game.' },
  split: { name: 'Split', line: 'Webcam on top, game below', long: 'Full-width webcam in the top third, the game below down to the bottom, the title on the line between them.' },
  cutout: { name: 'Cutout', line: 'Full game, streamer on the left', long: 'The game fills the screen; the streamer (or avatar) is cut out, without background, on the left at mid height, smaller.' },
  scene: { name: 'Free', line: 'You arrange it, as in OBS', long: 'Drag and resize the game and webcam on the canvas below, as in OBS; you can save it as the scene for all new videos.' },
  full: { name: 'Full', line: 'Full-screen game', long: 'No webcam: the game cropped vertically to full screen, and the crop follows the action.' },
}
const LAYOUT_ORDER = ['auto', 'split', 'cutout', 'scene']
// zone coperte dall'interfaccia (x, y, w, h su 1080x1920) e zona sicura usata dal montaggio
const ZONES = {
  tiktok: [[0, 0, 1080, 240, 'Following / For You'], [0, 1260, 1080, 660, 'Name, description, music'], [900, 840, 180, 420, 'Buttons']],
  shorts: [[0, 0, 1080, 288, 'Search and menu'], [0, 1248, 1080, 672, 'Title, channel, subscribe'], [888, 900, 192, 348, 'Buttons']],
}
const SAFE_BOX = [32, 288, 856, 960]
const ZONE_MODES = [['off', 'No'], ['tiktok', 'TikTok'], ['shorts', 'Shorts'], ['both', 'All']]

function Person({ x, y, w, h, fill = '#ff3d7f' }) {
  // testa e spalle stilizzate dentro al riquadro
  const cx = x + w / 2, r = Math.min(w, h) * 0.2
  return <g opacity=".9">
    <circle cx={cx} cy={y + h * 0.42} r={r} fill={fill} />
    <path d={`M${cx - r * 2.1} ${y + h} Q${cx - r * 2} ${y + h * 0.66} ${cx} ${y + h * 0.66} Q${cx + r * 2} ${y + h * 0.66} ${cx + r * 2.1} ${y + h} Z`} fill={fill} />
  </g>
}

function LayoutSchema({ k, labels = false, zones = true, scene = null }) {
  const t = (x, y, s, size = 54) => labels && <text x={x} y={y} textAnchor="middle" fontSize={size} fontWeight="800" fill="#fff" style={{ paintOrder: 'stroke' }} stroke="rgba(0,0,0,.55)" strokeWidth="10">{s}</text>
  const game = (x, y, w, h) => <g>
    <rect x={x} y={y} width={w} height={h} fill="#1f6b52" />
    <path d={`M${x} ${y + h * 0.62} L${x + w * 0.3} ${y + h * 0.5} L${x + w * 0.55} ${y + h * 0.58} L${x + w} ${y + h * 0.45} L${x + w} ${y + h} L${x} ${y + h} Z`} fill="#2ecc8f" opacity=".55" />
    {t(x + w / 2, y + h * 0.36, 'GAME', Math.min(90, w / 6))}
  </g>
  const cam = (x, y, w, h, frame = true) => <g>
    <rect x={x} y={y} width={w} height={h} fill={frame ? '#3a2030' : 'none'} stroke={frame ? '#ff3d7f' : 'none'} strokeWidth="8" />
    <Person x={x} y={y} w={w} h={h} />
    {t(x + w / 2, y + 70, 'WEBCAM', Math.min(60, w / 6))}
  </g>
  const blurBg = <rect x="0" y="0" width="1080" height="1920" fill="url(#blurbg)" />
  const title = (y = 300) => <g><rect x="150" y={y} width="620" height="110" rx="26" fill="#fff" />{t(460, y + 76, 'TITLE', 56)}</g>
  const caps = (y) => <g><rect x="190" y={y} width="540" height="76" rx="14" fill="#ffe600" />{labels && <text x="460" y={y + 56} textAnchor="middle" fontSize="50" fontWeight="800" fill="#111">CAPTIONS</text>}</g>
  let body
  if (k === 'split' || k === 'auto') body = <>{cam(0, 0, 1080, 620)}{game(0, 620, 1080, 1300)}{title(560)}{caps(1053)}</>
  else if (k === 'cutout') body = <>{game(0, 0, 1080, 1920)}<Person x={24} y={750} w={440} h={420} fill="#ff3d7f" />{t(244, 880, 'STREAMER', 44)}{title(278)}{caps(1110)}</>
  else if (k === 'scene') {
    // la scena dell'utente (o quella d'esempio), con titolo e sottotitoli dove li mette il montaggio (fuori dallo streamer)
    const sc = scene?.game ? scene : { game: [0, 0, 1080, 1920], cam: [40, 300, 440, 330], front: 'cam' }
    const sl = sceneTextSlots(sc, [0, 0, 16, 9], 'Example title')
    const box = (key) => sc[key] && (key === 'game' ? game(...sc.game) : sc.cut ? <Person x={sl.face[0]} y={sl.face[1]} w={sl.face[2]} h={sl.face[3]} /> : cam(...sc.cam))
    body = <>{(sc.front === 'game' ? ['cam', 'game'] : ['game', 'cam']).map(key => <g key={key}>{box(key)}</g>)}{title(sl.topY + 10)}{caps(sl.capY + 92)}</>
  }
  else if (k === 'blur') body = <>{blurBg}{game(0, 360, 1080, 860)}{title(240)}{caps(1140)}</>
  else if (k === 'full') body = <>{game(0, 0, 1080, 1920)}{title()}{caps(1140)}</>
  else body = <>{cam(0, 0, 1080, 1920, false)}<rect width="1080" height="1920" fill="#3a2030" opacity=".35" />{title()}{caps(1110)}</>
  return (
    <svg className="lschema" viewBox="0 0 1080 1920" preserveAspectRatio="xMidYMid meet">
      <defs>
        <linearGradient id="blurbg" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stopColor="#24303a" /><stop offset=".5" stopColor="#2c4a40" /><stop offset="1" stopColor="#1e2a33" /></linearGradient>
        <pattern id="hatch" width="40" height="40" patternUnits="userSpaceOnUse" patternTransform="rotate(45)"><rect width="40" height="40" fill="rgba(255,90,90,.18)" /><rect width="14" height="40" fill="rgba(255,90,90,.35)" /></pattern>
      </defs>
      <rect width="1080" height="1920" fill="#0c0c10" />
      {k === 'face' && <rect width="1080" height="1920" fill="#3a2030" />}
      {body}
      {zones && <g>{[[0, 0, 1080, 288], [0, 1248, 1080, 672], [888, 840, 192, 408]].map(([x, y, w, h], i) => <rect key={i} x={x} y={y} width={w} height={h} fill="url(#hatch)" />)}</g>}
      {k === 'auto' && <g><rect x="700" y="1450" width="330" height="150" rx="30" fill="#ff3d7f" /><text x="865" y="1555" textAnchor="middle" fontSize="88" fontWeight="900" fill="#fff">AUTO</text></g>}
    </svg>
  )
}

function ZonesOverlay({ mode }) {
  if (!mode || mode === 'off') return null
  const sets = mode === 'both' ? ['tiktok', 'shorts'] : [mode]
  return (
    <svg className="zones" viewBox="0 0 1080 1920" preserveAspectRatio="xMidYMid meet" aria-hidden="true">
      <defs><pattern id="zhatch" width="36" height="36" patternUnits="userSpaceOnUse" patternTransform="rotate(45)"><rect width="36" height="36" fill="rgba(255,60,60,.16)" /><rect width="10" height="36" fill="rgba(255,60,60,.32)" /></pattern></defs>
      {sets.map(s => ZONES[s].map(([x, y, w, h, l], i) => (
        <g key={s + i}>
          <rect x={x} y={y} width={w} height={h} fill="url(#zhatch)" stroke={s === 'tiktok' ? '#3fe6f0' : '#ff5a5a'} strokeWidth="4" strokeDasharray={s === 'tiktok' ? '18 12' : 'none'} />
          {mode !== 'both' && <text x={w > 400 ? x + w / 2 : x + w / 2} y={w > 400 ? y + Math.min(h / 2, 120) + 14 : y + h / 2} textAnchor="middle" fontSize={w > 400 ? 44 : 30}
            fontWeight="800" fill="#fff" stroke="rgba(0,0,0,.7)" strokeWidth="8" style={{ paintOrder: 'stroke' }}
            transform={w > 400 ? undefined : `rotate(-90 ${x + w / 2} ${y + h / 2})`}>{l}</text>}
        </g>
      )))}
      <rect x={SAFE_BOX[0]} y={SAFE_BOX[1]} width={SAFE_BOX[2]} height={SAFE_BOX[3]} fill="none" stroke="#2ecc8f" strokeWidth="5" strokeDasharray="22 14" />
      <text x={SAFE_BOX[0] + 16} y={SAFE_BOX[1] + 46} fontSize="36" fontWeight="800" fill="#2ecc8f" stroke="rgba(0,0,0,.7)" strokeWidth="7" style={{ paintOrder: 'stroke' }}>safe area</text>
    </svg>
  )
}

function LayoutCards({ value, onChange, disabled, current, pv, onPeek, scene }) {
  const it = pv?.items || {}
  return (
    <div className="lcards">
      {LAYOUT_ORDER.map(k => {
        const p = it[k] || {}
        const inf = LAYOUT_INFO[k]
        const becomes = p.actual && p.actual !== k ? LAYOUT_INFO[p.actual]?.name : null
        return (
          <button key={k} type="button" className={'lcard' + (value === k ? ' on' : '')} disabled={disabled}
            title={inf.long} onClick={() => { onChange(k); onPeek(k) }}>
            <span className="lthumb">
              {p.file ? <img src={api.fileUrl(p.file, p.v)} alt="" /> : <LayoutSchema k={k} scene={k === 'scene' ? scene : null} />}
              {p.busy && <span className="lbusy"><span className="spin sm" /></span>}
              {p.file && <span className="ltag">preview</span>}
            </span>
            <b>{inf.name}</b>
            <small>{k === 'auto' && becomes ? `here: ${becomes}` : becomes ? `here it becomes ${becomes}` : p.error ? 'preview failed' : k === 'auto' && current ? `now: ${LAYOUT_INFO[current]?.name || current}` : inf.line}</small>
          </button>
        )
      })}
    </div>
  )
}

function Seg({ value, options, onChange, disabled }) {
  return (
    <div className={'seg' + (disabled ? ' off' : '')}>
      {options.map(([v, l, t]) => <button key={v} type="button" title={t} disabled={disabled} className={value === v ? 'on' : ''} onClick={() => onChange(v)}>{l}</button>)}
    </div>
  )
}

function Db({ label, value, onChange, disabled }) {
  const pct = ((value + 12) / 18) * 100
  return (
    <div className={'db' + (disabled ? ' off' : '')}>
      <span>{label}</span>
      <input type="range" min="-12" max="6" step="1" value={value} disabled={disabled} style={{ '--p': `${pct}%` }}
        onChange={e => onChange(+e.target.value)} onDoubleClick={() => onChange(0)} title="Double click: back to 0 dB" />
      <output className={value ? 'set' : ''}>{value > 0 ? '+' : ''}{value} dB</output>
    </div>
  )
}

// ------------------------------------------------------------ Editor della clip: tagli, sottotitoli, riquadri

const MIN_SEG = 0.5
const r2 = (x) => Math.round(x * 100) / 100
const fmtS = (s) => { s = Math.max(0, s || 0); const m = Math.floor(s / 60); return `${m}:${(s - m * 60).toFixed(1).padStart(4, '0')}` }
const sameJSON = (a, b) => JSON.stringify(a) === JSON.stringify(b)
const inSegs = (t, segs) => segs.some(([a, b]) => t >= a && t <= b)
function outTime(t, segs) {         // istante della sorgente -> tempo del video montato (come map_time del motore)
  let acc = 0
  for (const [a, b] of segs) { if (t >= a && t <= b) return acc + t - a; acc += b - a }
  return null
}
function segLimits(segs, i, dur) {  // spazio libero intorno al tratto i: i tratti non si sovrappongono
  const [a, b] = segs[i]
  let lo = 0, hi = dur
  segs.forEach(([x, y], j) => { if (j === i) return; if (y <= a + 1e-3) lo = Math.max(lo, y); if (x >= b - 1e-3) hi = Math.min(hi, x) })
  return [lo, hi]
}
function moveEdge(segs, i, side, val, dur) {
  const [lo, hi] = segLimits(segs, i, dur)
  return segs.map((s, j) => {
    if (j !== i) return s
    let [a, b] = s
    if (side === 0) a = Math.min(Math.max(lo, val), b - MIN_SEG)
    else b = Math.max(Math.min(hi, val), a + MIN_SEG)
    return [r2(a), r2(b)]
  })
}
// riquadro con lo stesso centro, rapporto `aspect`, dentro al fotogramma (come fit_box del motore)
function fitBox(box, aspect, iw, ih) {
  if (!Array.isArray(box) || box.length !== 4) return null
  let [x, y, w, h] = box.map(Number)
  if (!(w > 0 && h > 0)) return null
  const cx = x + w / 2, cy = y + h / 2
  if (!aspect) aspect = Math.min(2.5, Math.max(0.4, w / h))      // rapporto libero (webcam del Diviso)
  if (w / h > aspect) w = h * aspect; else h = w / aspect
  const s = Math.min(1, iw / w, ih / h); w *= s; h *= s
  x = Math.min(Math.max(0, cx - w / 2), iw - w); y = Math.min(Math.max(0, cy - h / 2), ih - h)
  return [Math.round(x), Math.round(y), Math.round(w), Math.round(h)]
}

function Timeline({ segs, setSegs, plan, dur, strip, ph, onPlay, onStop, playing, disabled }) {
  const ref = useRef(null)
  const [cw, setCw] = useState(600)
  const [drag, setDrag] = useState(null)
  useEffect(() => {
    if (!ref.current) return
    const ro = new ResizeObserver(([e]) => setCw(e.contentRect.width))
    ro.observe(ref.current)
    return () => ro.disconnect()
  }, [])
  const total = segs.reduce((n, [a, b]) => n + b - a, 0)
  const pps = drag ? drag.pps : Math.max(4, (cw - 8 * (segs.length - 1)) / Math.max(1, total))
  useEffect(() => {
    if (!drag) return
    const move = e => setSegs(s => moveEdge(s, drag.i, drag.side, drag.orig + (e.clientX - drag.x) / drag.pps, dur))
    const up = () => setDrag(null)
    window.addEventListener('mousemove', move); window.addEventListener('mouseup', up)
    return () => { window.removeEventListener('mousemove', move); window.removeEventListener('mouseup', up) }
  }, [drag, dur, setSegs])
  const grab = (i, side) => e => { if (disabled) return; e.preventDefault(); e.stopPropagation(); onStop(); setDrag({ i, side, x: e.clientX, orig: segs[i][side], pps }) }
  const nudge = (i, side, d) => setSegs(s => moveEdge(s, i, side, s[i][side] + d, dur))
  const swap = (i, j) => setSegs(s => { const n = [...s]; [n[i], n[j]] = [n[j], n[i]]; return n })
  const frames = (a, b) => {
    if (!strip?.files?.length) return []
    const n = 10
    return Array.from({ length: n }, (_, k) => {
      const t = a + (k + 0.5) * (b - a) / n
      return strip.files[Math.min(strip.files.length - 1, Math.max(0, Math.round(t / strip.step)))]
    })
  }
  return (
    <div className="tl">
      <div className="tl-head">
        <b>Cuts</b><small>{segs.length} {segs.length === 1 ? 'segment' : 'segments'} · {fmtS(total)} edited · source {fmtS(dur)}</small>
        <span className="grow" />
        {playing ? <button className="ghost xs" onClick={onStop}>■ Stop</button>
          : <button className="ghost xs" onClick={() => onPlay(0)} title="Plays the segments in order from the source, without re-editing">▶ Preview cuts</button>}
        {!sameJSON(segs, plan) && <button className="ghost xs" disabled={disabled} onClick={() => setSegs(plan)}>Reset</button>}
      </div>
      <div className="tl-track" ref={ref}>
        {segs.map(([a, b], i) => (
          <div key={i} className={'tl-seg' + (ph?.i === i ? ' on' : '') + (drag?.i === i ? ' drag' : '')} style={{ width: Math.max(64, (b - a) * pps) }}>
            <div className="tl-strip" onClick={() => !disabled && onPlay(i, true)} title="Click: preview this segment">
              {frames(a, b).map((f, k) => <i key={k} style={f ? { backgroundImage: `url("${api.fileUrl(strip.dir + '/' + f)}")` } : undefined} />)}
              {!strip && <span className="tl-load"><span className="spin sm" /></span>}
              {ph?.i === i && <em className="tl-ph" style={{ left: `${Math.min(100, Math.max(0, (ph.t - a) / (b - a) * 100))}%` }} />}
            </div>
            <span className="tl-num">{i + 1}</span>
            <span className="tl-h l" onMouseDown={grab(i, 0)} title="Drag: start of the segment" />
            <span className="tl-h r" onMouseDown={grab(i, 1)} title="Drag: end of the segment" />
          </div>
        ))}
      </div>
      <div className="tl-rows">
        {segs.map(([a, b], i) => (
          <div key={i} className={'tl-row' + (ph?.i === i ? ' on' : '')}>
            <span className="tl-n">{i + 1}</span>
            <span className="tl-nud">
              <button disabled={disabled} onClick={() => nudge(i, 0, -0.5)} title="Start 0.5 s earlier">−</button>
              <code>{fmtS(a)}</code>
              <button disabled={disabled} onClick={() => nudge(i, 0, 0.5)} title="Start 0.5 s later">+</button>
            </span>
            <span className="tl-arrow">→</span>
            <span className="tl-nud">
              <button disabled={disabled} onClick={() => nudge(i, 1, -0.5)} title="End 0.5 s earlier">−</button>
              <code>{fmtS(b)}</code>
              <button disabled={disabled} onClick={() => nudge(i, 1, 0.5)} title="End 0.5 s later">+</button>
            </span>
            <small>{(b - a).toFixed(1)} s</small>
            <span className="grow" />
            <button className="ic" onClick={() => onPlay(i, true)} title="Preview the segment">▶</button>
            {segs.length > 1 && <>
              <button className="ic" disabled={disabled || i === 0} onClick={() => swap(i, i - 1)} title="Move earlier">↑</button>
              <button className="ic" disabled={disabled || i === segs.length - 1} onClick={() => swap(i, i + 1)} title="Move later">↓</button>
              <button className="ic del" disabled={disabled} onClick={() => setSegs(s => s.filter((_, j) => j !== i))} title="Remove the segment">✕</button>
            </>}
          </div>
        ))}
      </div>
    </div>
  )
}

function captionLines(words) {
  const lines = []
  let cur = []
  for (const w of words) {
    const prev = cur[cur.length - 1]
    if (prev && (w.s - prev.e > 0.7 || cur.length >= 8 || /[.!?]$/.test(prev.w))) { lines.push(cur); cur = [] }
    cur.push(w)
  }
  if (cur.length) lines.push(cur)
  return lines
}

function CaptionEditor({ words, edits, setEdits, segs, onSeek, disabled }) {
  const [sel, setSel] = useState(null)
  const [val, setVal] = useState('')
  const eff = (w) => ({ ...w, ...(edits[w.i] || {}) })
  const setEdit = (i, patch) => setEdits(e => {
    const w = words[i], n = { ...(e[i] || {}), ...patch }
    if (n.w !== undefined && n.w === w.w) delete n.w
    if (n.spk !== undefined && n.spk === w.spk) delete n.spk
    const out = { ...e }
    if (Object.keys(n).length) out[i] = n; else delete out[i]
    return out
  })
  const open = (i) => { if (disabled) return; setSel(i); setVal(eff(words[i]).w); onSeek(words[i].s) }
  const commit = (next) => {
    if (sel == null) return
    const t = val.replace(/\s+/g, '')    // una parola resta una parola: i tempi sono i suoi
    setEdit(sel, { w: t || words[sel].w })
    const ok = next != null && next >= 0 && next < words.length
    setSel(ok ? next : null)
    if (ok) { setVal(eff(words[next]).w); onSeek(words[next].s) }
  }
  const n = Object.keys(edits).length
  if (!words.length) return <p className="hint">This video has no transcribed words.</p>
  return (
    <div className="caps">
      <div className="caps-head">
        <span className="leg"><i className="y" />streamer</span><span className="leg"><i className="c" />other voice</span>
        <small>Click a word to correct it: the timing stays the same. Faded = outside the cuts.</small>
        <span className="grow" />
        {n > 0 && <button className="ghost xs" disabled={disabled} onClick={() => { setEdits({}); setSel(null) }}>Reset {n}</button>}
      </div>
      <div className="caps-lines">
        {captionLines(words).map((line, li) => {
          const ot = outTime(line[0].s, segs)
          return (
            <div key={li} className="cline">
              <code className="ct">{ot == null ? '—' : fmtS(ot)}</code>
              <div className="cwords">
                {line.map(w => {
                  const e = eff(w), changed = !!edits[w.i]
                  if (sel === w.i) return (
                    <span key={w.i} className="cw edit">
                      <input autoFocus value={val} size={Math.max(3, val.length + 1)} onChange={x => setVal(x.target.value)}
                        onKeyDown={x => {
                          if (x.key === 'Enter') { x.preventDefault(); commit() }
                          else if (x.key === 'Tab') { x.preventDefault(); commit(sel + (x.shiftKey ? -1 : 1)) }
                          else if (x.key === 'Escape') { x.preventDefault(); x.stopPropagation(); setSel(null) }
                        }} onBlur={() => commit()} />
                      <button className={'sw y' + (e.spk === 0 ? ' on' : '')} onMouseDown={x => x.preventDefault()} onClick={() => setEdit(w.i, { spk: 0 })} title="Streamer (yellow)" />
                      <button className={'sw c' + (e.spk === 1 ? ' on' : '')} onMouseDown={x => x.preventDefault()} onClick={() => setEdit(w.i, { spk: 1 })} title="Other voice (cyan)" />
                    </span>
                  )
                  return (
                    <button key={w.i} className={'cw' + (e.spk ? ' c' : ' y') + (changed ? ' ch' : '') + (inSegs(w.s, segs) ? '' : ' out')}
                      title={changed ? `before: ${w.w}${edits[w.i].spk !== undefined ? ' · colour changed' : ''}` : `${fmtS(w.s)} in the source`}
                      onClick={() => open(w.i)} onContextMenu={x => { x.preventDefault(); if (!disabled) setEdit(w.i, { spk: e.spk ? 0 : 1 }) }}>{e.w}</button>
                  )
                })}
              </div>
            </div>
          )
        })}
      </div>
      <p className="mhint" style={{ margin: '8px 0 0' }}>Right click a word to change its colour. Enter confirms, Tab goes to the next word, Esc leaves it as it was.</p>
    </div>
  )
}

// ---------------------------------------------------------------- Scena (editor stile OBS)
// Tela 1080x1920 come il video: le "fonti" Gioco e Webcam si trascinano e si ridimensionano dove vuoi (anche in parte
// fuori), si agganciano ai bordi, al centro, alla zona sicura e all'altra fonte. Il motore (layout 'scene', clean_scene)
// le mette esattamente qui, sopra lo stesso gioco sfocato. Cosa si vede DENTRO ogni fonte si sceglie in "Riquadri".
// La geometria (aggancio, maniglie, posto di titolo e sottotitoli) sta in sceneLayout.js.
const SCENE_PRESETS = [
  ['Split', 'Webcam on top, game below', { cam: [0, 0, 1080, 620], game: [0, 620, 1080, 1300], front: 'cam', cut: false }],
  ['Cutout', 'Full game, streamer cut out on the left', { game: [0, 0, 1080, 1920], cam: [24, 640, 520, 620], front: 'cam', cut: true }],
  ['Full + webcam below', 'Full-screen game, webcam at the bottom', { game: [0, 0, 1080, 1920], cam: [130, 1300, 820, 620], front: 'cam', cut: false }],
  ['Webcam in the corner', 'Full-screen game, small webcam at the top', { game: [0, 0, 1080, 1920], cam: [40, 300, 440, 330], front: 'cam', cut: false }],
  ['Game in the centre', 'Webcam on top, 16:9 game in the centre', { cam: [140, 230, 800, 450], game: [0, 720, 1080, 608], front: 'cam', cut: false }],
]
function sceneFromLayout(layout) {
  return clone(SCENE_PRESETS[layout === 'cutout' ? 1 : 0][2])
}
function coverCrop([x, y, w, h], aspect, up = 0.5) {
  if (w / h > aspect) { const nw = h * aspect; return [x + (w - nw) / 2, y, nw, h] }
  const nh = w / aspect; return [x, y + (h - nh) * up, w, nh]
}

// ---- annulla / rifai: una voce per gesto (trascinamento, pulsante); frecce e campi numerici si fondono in una voce
function useSceneHistory(sc, setScene) {
  const past = useRef([]), future = useRef([]), last = useRef({ tag: null, at: 0 })
  const [, bump] = useState(0)
  const commit = useCallback((next, prev, tag = null) => {
    if (JSON.stringify(next) === JSON.stringify(prev)) return
    const now = Date.now()
    if (!(tag && last.current.tag === tag && now - last.current.at < 800)) { past.current = [...past.current.slice(-49), prev]; future.current = [] }
    last.current = { tag, at: now }
    setScene(next); bump(x => x + 1)
  }, [setScene])
  const undo = useCallback(() => { const p = past.current.pop(); if (!p) return; future.current.push(sc); last.current = { tag: null, at: 0 }; setScene(p); bump(x => x + 1) }, [sc, setScene])
  const redo = useCallback(() => { const n = future.current.pop(); if (!n) return; past.current.push(sc); last.current = { tag: null, at: 0 }; setScene(n); bump(x => x + 1) }, [sc, setScene])
  return { commit, undo, redo, canUndo: past.current.length > 0, canRedo: future.current.length > 0 }
}

// campo numerico: si scrive liberamente, il valore passa alla scena con Invio o uscendo dal campo
function NumField({ label, title, value, min, onCommit, disabled }) {
  const [draft, setDraft] = useState(null)
  const done = () => {
    if (draft === null) return
    const v = Number(draft); setDraft(null)
    if (draft.trim() !== '' && Number.isFinite(v)) onCommit(min != null ? Math.max(min, v) : v)
  }
  return (
    <label className="sfld" title={title}><span>{label}</span>
      <input type="number" step="2" value={draft ?? Math.round(value)} disabled={disabled}
        onChange={e => setDraft(e.target.value)} onBlur={done}
        onKeyDown={e => { if (e.key === 'Enter') { e.preventDefault(); done() } else if (e.key === 'Escape') { e.stopPropagation(); setDraft(null) } }} />
    </label>
  )
}
function BoxFields({ box, onChange, disabled }) {
  const f = (i, l, t) => <NumField key={i} label={l} title={t} value={box[i]} min={i >= 2 ? SC_MIN : null} disabled={disabled}
    onCommit={v => { const nb = [...box]; nb[i] = v; onChange(clampBox(nb), 'num' + i) }} />
  return <div className="sflds">{f(0, 'X', 'From the left (video px)')}{f(1, 'Y', "From the top (video px)")}{f(2, 'L', 'Width')}{f(3, 'A', 'Height')}</div>
}

const H8 = ['nw', 'n', 'ne', 'e', 'se', 's', 'sw', 'w']
// confronto di due scene che non dipende dall'ordine delle chiavi
const sceneKey = s => s ? JSON.stringify([s.game, s.cam || null, s.front === 'game' ? 'game' : 'cam', !!(s.cut && s.cam)]) : 'null'

function SceneEditor({ id, info, segs = [], scene, setScene, cam, game, layout, disabled, defScene, startScene, refresh, title = '' }) {
  const [frame, setFrame] = useState(null)
  const [t, setT] = useState(() => r2((segs[0]?.[0] || 0) + 1))
  const [tq, setTq] = useState(t)                       // fotogramma chiesto al motore: lo slider aspetta 250 ms
  const [sel, setSel] = useState('cam')
  const [drag, setDrag] = useState(null)
  const [live, setLive] = useState(null)                // scena durante il trascinamento (ClipModal non si ridisegna)
  const [guides, setGuides] = useState({ gx: [], gy: [] })
  const [zones, setZones] = useState(true)
  const [texts, setTexts] = useState(true)
  const [lock, setLock] = useState(false)
  const rootRef = useRef(null), stageRef = useRef(null), liveRef = useRef(null), raf = useRef(0)
  const iw = info?.w || 1920, ih = info?.h || 1080
  const sc = scene || defScene || startScene || sceneFromLayout(layout)
  const view = live || sc
  const camSrc = cam || info?.facecam || (info ? null : [0, 0, iw, ih])   // senza sorgente: la webcam si dispone lo stesso
  const { commit, undo, redo, canUndo, canRedo } = useSceneHistory(sc, setScene)
  const apply = (next, tag) => { if (!disabled) commit(next, sc, tag) }

  useEffect(() => { const h = setTimeout(() => setTq(t), 250); return () => clearTimeout(h) }, [t])
  useEffect(() => { if (!info) return; let on = true; api.sourceFrame(id, tq).then(r => on && r?.ok && setFrame(r.file)); return () => { on = false } }, [id, tq, !!info])
  useEffect(() => () => cancelAnimationFrame(raf.current), [])

  useEffect(() => {
    if (!drag) return
    const move = e => {
      const dx = (e.clientX - drag.x) / drag.scale, dy = (e.clientY - drag.y) / drag.scale
      const m = drag.mode, lk = lock || e.shiftKey          // Maiuscolo o lucchetto: tiene la forma (come OBS)
      let b = m === 'move' ? [drag.box[0] + dx, drag.box[1] + dy, drag.box[2], drag.box[3]] : resizeBox(drag.box, m, dx, dy, lk)
      let g = { gx: [], gy: [] }
      if (!e.altKey && !(lk && m !== 'move')) { const s = snapBox(b, drag.other, m, 8 / drag.scale); b = s.box; g = s }   // Alt: niente aggancio
      const next = { ...drag.sc, [drag.key]: clampBox(b) }
      liveRef.current = next
      cancelAnimationFrame(raf.current)
      raf.current = requestAnimationFrame(() => { setLive(next); setGuides({ gx: g.gx, gy: g.gy }) })
    }
    const end = keep => {
      cancelAnimationFrame(raf.current)
      if (keep && liveRef.current) commit(liveRef.current, drag.sc)
      liveRef.current = null; setLive(null); setGuides({ gx: [], gy: [] }); setDrag(null)
    }
    const up = () => end(true)
    const esc = e => { if (e.key === 'Escape') { e.stopPropagation(); e.preventDefault(); end(false) } }   // Esc: annulla il gesto, non chiude la finestra
    window.addEventListener('mousemove', move); window.addEventListener('mouseup', up); window.addEventListener('keydown', esc, true)
    return () => { window.removeEventListener('mousemove', move); window.removeEventListener('mouseup', up); window.removeEventListener('keydown', esc, true) }
  }, [drag, lock, commit])

  const start = (key, mode) => e => {
    if (disabled || !stageRef.current || e.button !== 0 || !sc[key]) return
    e.preventDefault(); e.stopPropagation(); setSel(key)
    rootRef.current?.focus({ preventScroll: true })      // senza, preventDefault toglie il fuoco: frecce e Cmd+Z non arrivano
    setDrag({ key, mode, x: e.clientX, y: e.clientY, box: sc[key], other: sc[key === 'cam' ? 'game' : 'cam'], sc, scale: stageRef.current.clientWidth / SC_W })
  }
  const srcAspect = k => { const s = k === 'cam' ? camSrc : (game || [0, 0, iw, ih]); return s && s[3] ? s[2] / s[3] : 16 / 9 }
  const fit = k => {         // il gioco riempie la tela; la webcam a tutta larghezza con la forma della sorgente
    if (k === 'game') return apply({ ...sc, game: [0, 0, SC_W, SC_H] })
    apply({ ...sc, cam: clampBox([0, sc.cam?.[1] ?? 0, SC_W, SC_W / srcAspect('cam')]) })
  }
  const setBox = (k, b, tag) => apply({ ...sc, [k]: b }, tag)
  const onKey = e => {
    if (e.target.tagName === 'INPUT' || drag) return
    const mod = e.metaKey || e.ctrlKey
    if (mod && e.key.toLowerCase() === 'z') { e.preventDefault(); if (!disabled) e.shiftKey ? redo() : undo(); return }
    if (mod && e.key.toLowerCase() === 'y') { e.preventDefault(); if (!disabled) redo(); return }
    if (disabled || !sel || !sc[sel] || !['ArrowLeft', 'ArrowRight', 'ArrowUp', 'ArrowDown'].includes(e.key)) return
    e.preventDefault()
    const d = e.shiftKey ? 20 : 2, [x, y, w, h] = sc[sel]
    const nb = { ArrowLeft: [x - d, y], ArrowRight: [x + d, y], ArrowUp: [x, y - d], ArrowDown: [x, y + d] }[e.key]
    setBox(sel, clampBox([nb[0], nb[1], w, h]), 'nudge')
  }

  const pct = b => ({ left: `${b[0] / SC_W * 100}%`, top: `${b[1] / SC_H * 100}%`, width: `${b[2] / SC_W * 100}%`, height: `${b[3] / SC_H * 100}%` })
  const pctIn = (r, b) => ({ left: `${(r[0] - b[0]) / b[2] * 100}%`, top: `${(r[1] - b[1]) / b[3] * 100}%`, width: `${r[2] / b[2] * 100}%`, height: `${r[3] / b[3] * 100}%` })
  const fill = (b, src, up) => {
    // la fonte mostra il pezzo della sorgente che la riempie (come fara' il motore: cover_crop)
    if (!frame || !src || !info) return {}
    const [sx, sy, sw] = coverCrop(src, b[2] / b[3], up), k = b[2] / sw
    return { backgroundImage: `url("${api.fileUrl(frame)}")`, backgroundSize: `${iw * k / b[2] * 100}% auto`,
      backgroundPosition: `${sx * k / (iw * k - b[2] || 1) * 100}% ${sy * k / (ih * k - b[3] || 1) * 100}%` }
  }
  const order = view.front === 'game' ? ['cam', 'game'] : ['game', 'cam']
  const SRC = { game: { label: 'Game', src: game || [0, 0, iw, ih], up: 0.5 }, cam: { label: 'Webcam', src: camSrc, up: 0.35 } }
  const slots = sceneTextSlots(view.cam && camSrc ? view : { ...view, cam: null }, camSrc, title)
  const hasTitle = slots.topH > 4
  const isDef = !!defScene && sceneKey(defScene) === sceneKey(sc)
  const selBox = sel && view[sel] && (sel !== 'cam' || camSrc) ? view[sel] : null
  return (
    <div className="scene" tabIndex={0} ref={rootRef} onKeyDown={onKey}>
      <div className="scene-stage-wrap">
        <div className="scene-stage" ref={stageRef} onMouseDown={() => setSel(null)}>
          <div className="scene-clip">
            {frame && <img className="scene-bg" src={api.fileUrl(frame)} alt="" draggable={false} />}
            {order.map(k => view[k] && (k !== 'cam' || camSrc) && (
              <div key={k} className={'sbox ' + k + (sel === k ? ' sel' : '') + (k === 'cam' && view.cut ? ' cut' : '')}
                style={{ ...pct(view[k]), ...(k === 'cam' && view.cut ? {} : fill(view[k], SRC[k].src, SRC[k].up)), zIndex: order.indexOf(k) + 1 }}
                onMouseDown={start(k, 'move')} onDoubleClick={() => fit(k)}>
                {k === 'cam' && view.cut && slots.face && <div className="scut" style={{ ...pctIn(slots.face, view.cam), ...fill(slots.face, camSrc, 0.35) }} />}
                <span>{SRC[k].label}</span>
              </div>
            ))}
            {texts && <>
              {hasTitle && <div className={'stext title' + (slots.titleOk ? '' : ' bad')} style={pct(slots.titleBox)}>{title.trim()}</div>}
              <div className={'stext caps' + (slots.capOk ? '' : ' bad')} style={pct(slots.capBox)}>CAPTIONS</div>
            </>}
            {zones && <div className="scene-zones">
              <div style={{ top: 0, height: `${SAFE_TOP / SC_H * 100}%` }} /><div style={{ top: `${SAFE_BOTTOM / SC_H * 100}%`, bottom: 0 }} />
              <div className="r" style={{ left: `${SAFE_RIGHT / SC_W * 100}%`, top: `${840 / SC_H * 100}%`, height: `${(SAFE_BOTTOM - 840) / SC_H * 100}%` }} />
            </div>}
          </div>
          {guides.gx.map(x => <i key={'x' + x} className="sguide v" style={{ left: `${x / SC_W * 100}%` }} />)}
          {guides.gy.map(y => <i key={'y' + y} className="sguide h" style={{ top: `${y / SC_H * 100}%` }} />)}
          {selBox && <div className="sframe" style={pct(selBox)}>
            {!disabled && H8.map(h => <i key={h} className={'h ' + h} onMouseDown={start(sel, h)} />)}
            <code>{Math.round(selBox[2])}×{Math.round(selBox[3])}</code>
          </div>}
        </div>
      </div>
      <div className="scene-side">
        <small className="mhint">As in OBS: drag the sources, the handles change the size (Shift or “Lock shape” keeps the shape, Alt turns off snapping), double click fits to the canvas, arrows move 2 px (Shift 20), Cmd+Z undoes, Esc cancels the drag.</small>
        {texts && (!slots.titleOk || !slots.capOk) && <p className="mhint warnbox">
          {!slots.titleOk && 'The title would cover the streamer\'s face. '}{!slots.capOk && 'The captions would cover the streamer. '}Move or shrink the webcam.</p>}
        <div className="row" style={{ gap: 6 }}>
          <button className="ghost xs" disabled={disabled || !canUndo} onClick={undo} title="Cmd+Z">Cancel</button>
          <button className="ghost xs" disabled={disabled || !canRedo} onClick={redo} title="Shift+Cmd+Z">Redo</button>
        </div>
        <div className="scene-src">
          <b>Sources</b>
          {[...order].reverse().map(k => (
            <button key={k} className={'ssrc ' + k + (sel === k ? ' on' : '')} onClick={() => setSel(k)} disabled={k === 'cam' && !camSrc}>
              <i />{SRC[k].label}{k === 'cam' && sc.cut && sc.cam ? ' · cut out' : ''}{k === 'cam' && !camSrc ? ' · not found' : ''}{k === 'cam' && camSrc && !sc.cam ? ' · hidden' : ''}
              {sc[k] && <code>{sc[k][2]}×{sc[k][3]}</code>}
            </button>
          ))}
          {sel && sc[sel] && <>
            <BoxFields key={sel} box={sc[sel]} disabled={disabled} onChange={(b, tag) => setBox(sel, b, tag)} />
            <div className="row" style={{ gap: 6, flexWrap: 'wrap' }}>
              <button className="ghost xs" disabled={disabled} onClick={() => { const b = sc[sel]; setBox(sel, clampBox([(SC_W - b[2]) / 2, b[1], b[2], b[3]])) }}>Centre ↔</button>
              <button className="ghost xs" disabled={disabled} onClick={() => { const b = sc[sel]; setBox(sel, clampBox([b[0], (SC_H - b[3]) / 2, b[2], b[3]])) }}>Centre ↕</button>
              <button className="ghost xs" disabled={disabled} title="On the axis of the safe area (slightly to the left, away from the buttons), the same as title and captions" onClick={() => { const b = sc[sel]; setBox(sel, clampBox([COL_CX - b[2] / 2, b[1], b[2], b[3]])) }}>Centre in the safe area</button>
              <button className="ghost xs" disabled={disabled} title="Removes the crop: the source takes its original shape" onClick={() => { const b = sc[sel]; setBox(sel, clampBox([b[0], b[1], b[2], b[2] / srcAspect(sel)])) }}>Source shape</button>
              <button className="ghost xs" disabled={disabled} title="Game: the whole canvas. Webcam: full width with its original shape" onClick={() => fit(sel)}>Fit to canvas</button>
              <button className={'ghost xs' + (lock ? ' on' : '')} onClick={() => setLock(v => !v)} title="Keeps the shape while you resize (like Shift)">{lock ? 'Shape locked' : 'Lock shape'}</button>
            </div>
          </>}
          <div className="row" style={{ gap: 6, marginTop: 6, flexWrap: 'wrap' }}>
            <button className="ghost xs" disabled={disabled} onClick={() => apply({ ...sc, front: sc.front === 'game' ? 'cam' : 'game' })}>Swap top/bottom</button>
            {camSrc && <button className="ghost xs" disabled={disabled} onClick={() => apply(sc.cam ? { ...sc, cam: null, cut: false } : { ...sc, cam: [40, 300, 440, 330] })}>{sc.cam ? 'Hide webcam' : 'Show webcam'}</button>}
          </div>
          <label className="scene-cut" title="Removes the background behind the streamer: only the person (or avatar) stays over the game">
            <input type="checkbox" checked={!!sc.cut} disabled={disabled || !sc.cam} onChange={e => apply({ ...sc, cut: e.target.checked })} />
            <span><b>Cut out the webcam</b><small>{sc.cut ? 'Only the streamer, whole, resting at the bottom of the source (the outline here is approximate)' : 'The whole webcam in its box'}</small></span>
          </label>
        </div>
        <div className="scene-src">
          <b>Templates</b>
          <div className="scene-presets">
            {SCENE_PRESETS.map(([n, d, p]) => <button key={n} className="ghost xs" title={d} disabled={disabled} onClick={() => apply(clone(p))}>{n}</button>)}
          </div>
        </div>
        {info && <label className="crop-t">frame <input type="range" min="0" max={Math.max(0, (info.raw_duration || 1) - 0.1)} step="0.5" value={t} onChange={e => setT(+e.target.value)} /> <code>{fmtS(t)}</code></label>}
        <label className="crop-t" title="White: the title. Yellow: the captions area. They move by themselves so they do not cover the streamer; approximate, the edit decides the real position"><input type="checkbox" checked={texts} onChange={e => setTexts(e.target.checked)} /> where title and captions go (approximate)</label>
        <label className="crop-t"><input type="checkbox" checked={zones} onChange={e => setZones(e.target.checked)} /> areas covered by TikTok/Shorts</label>
        <p className="mhint">Press <b>Re-edit</b> to make this video again with this arrangement.{info ? '' : ' (Multi-part video: no preview frame, only the boxes.)'}</p>
        <div className="scene-src">
          <b>Default</b>
          <button className="ghost xs" disabled={disabled || isDef} onClick={async () => { await api.saveSettings({ layout: 'scene', scene: sc }); refresh?.() }}>
            {isDef ? 'This is already the scene for new videos' : 'Use this scene for all new videos'}</button>
          {defScene && <button className="ghost xs" disabled={disabled} onClick={async () => { await api.saveSettings({ layout: 'auto', scene: null }); refresh?.() }}>Remove the default scene (back to Auto)</button>}
          <small className="mhint">{defScene ? (isDef ? 'All new videos use this scene.' : 'New videos use another scene, the one saved before.') : 'Finished videos do not change until you re-edit them.'}</small>
        </div>
      </div>
    </div>
  )
}

function CropEditor({ id, info, layout, style, segs, cam, setCam, game, setGame, disabled }) {
  const [frame, setFrame] = useState(null)
  const [t, setT] = useState(() => r2((segs[0]?.[0] || 0) + 1))
  const [drag, setDrag] = useState(null)
  const imgRef = useRef(null)
  const iw = info.w, ih = info.h
  // come manual_layout/manual_game_crop del motore: Volto 9:16; Diviso = webcam col suo rapporto (tra 2:5 e 5:2), gioco 16:9
  // forma libera: il motore taglia il pezzo scelto per riempire la sua fonte (cover_crop / manual_game_crop)
  const camAspect = null
  const gameAspect = null
  useEffect(() => { let on = true; api.sourceFrame(id, t).then(r => on && r?.ok && setFrame(r.file)); return () => { on = false } }, [id, t])
  useEffect(() => {
    if (!drag) return
    const move = e => {
      const s = drag.scale, dx = (e.clientX - drag.x) / s, dy = (e.clientY - drag.y) / s
      let [x, y, w, h] = drag.box
      if (drag.mode === 'move') { x = Math.min(Math.max(0, x + dx), iw - w); y = Math.min(Math.max(0, y + dy), ih - h) }
      else if (!drag.aspect) { w = Math.max(40, Math.min(w + dx, iw - x, (ih - y) * 2.5)); h = Math.max(40, Math.min(h + dy, ih - y, w / 0.4)); w = Math.min(w, h * 2.5) }
      else { w = Math.max(40, Math.min(w + dx, iw - x, (ih - y) * drag.aspect)); h = w / drag.aspect }
      drag.set([Math.round(x), Math.round(y), Math.round(w), Math.round(h)])
    }
    const up = () => setDrag(null)
    window.addEventListener('mousemove', move); window.addEventListener('mouseup', up)
    return () => { window.removeEventListener('mousemove', move); window.removeEventListener('mouseup', up) }
  }, [drag, iw, ih])
  const autoCam = fitBox(info.facecam, camAspect, iw, ih) || fitBox([iw * 0.05, ih * 0.05, iw * 0.25, ih * 0.3], camAspect, iw, ih)
  const autoGame = fitBox([0, 0, iw, ih], gameAspect, iw, ih)
  const boxes = [['cam', fitBox(cam, camAspect, iw, ih) || autoCam, camAspect, !!cam, setCam, 'Webcam']]
  boxes.push(['game', fitBox(game, gameAspect, iw, ih) || autoGame, gameAspect, !!game, setGame, 'Game'])
  const start = (b, aspect, set, mode) => e => {
    if (disabled || !imgRef.current) return
    e.preventDefault(); e.stopPropagation()
    setDrag({ mode, x: e.clientX, y: e.clientY, box: b, aspect, set, scale: imgRef.current.clientWidth / iw })
  }
  return (
    <div className="crop">
      <div className="crop-head">
        <small>Drag the boxes on the source frame; the bottom right corner changes the size (the part you pick fills its source in the video: what is left over is cut).</small>
        <label className="crop-t">frame <input type="range" min="0" max={Math.max(0, (info.raw_duration || 1) - 0.1)} step="0.5" value={t} onChange={e => setT(+e.target.value)} /> <code>{fmtS(t)}</code></label>
      </div>
      <div className="crop-stage">
        {frame ? <img ref={imgRef} src={api.fileUrl(frame)} alt="" draggable={false} /> : <div className="skel" ref={imgRef} style={{ aspectRatio: `${iw} / ${ih}` }} />}
        {boxes.map(([k, b, aspect, manual, set, label]) => (
          <div key={k} className={'cbox ' + k + (manual ? ' manual' : '')} onMouseDown={start(b, aspect, set, 'move')}
            style={{ left: `${b[0] / iw * 100}%`, top: `${b[1] / ih * 100}%`, width: `${b[2] / iw * 100}%`, height: `${b[3] / ih * 100}%` }}>
            <span>{label}{manual ? '' : ' · auto'}</span>
            <i onMouseDown={start(b, aspect, set, 'size')} />
          </div>
        ))}
      </div>
      <div className="row" style={{ marginTop: 8, gap: 8 }}>
        {boxes.map(([k, , , manual, set, label]) => manual && <button key={k} className="ghost xs" disabled={disabled} onClick={() => set(null)}>{label}: back to automatic</button>)}
      </div>
    </div>
  )
}

function ClipEditor({ clip, ed, setEd, style, layout, disabled, st, refresh }) {
  const { info } = ed
  const vref = useRef(null)
  const segsRef = useRef(ed.segs)
  segsRef.current = ed.segs
  const playRef = useRef(null)
  const [ph, setPh] = useState(null)
  const [tab, setTab] = useState('caps')
  const [strip, setStrip] = useState(null)
  useEffect(() => { let on = true; api.filmstrip(clip.id, info.raw_duration).then(r => on && r?.ok && setStrip(r)); return () => { on = false } }, [clip.id])
  const stop = useCallback(() => { playRef.current = null; setPh(null); vref.current?.pause() }, [])
  useEffect(() => () => { playRef.current = null }, [])
  const tickPlay = () => {
    const p = playRef.current, v = vref.current
    if (!p || !v) return
    const segs = segsRef.current, i = p.order[p.k]
    if (!segs[i]) return stop()
    if (v.currentTime >= segs[i][1] - 0.02) {
      p.k += 1
      if (p.k >= p.order.length) { stop(); v.currentTime = segs[i][1]; return }
      v.currentTime = segs[p.order[p.k]][0]
    }
    setPh({ i: p.order[p.k], t: v.currentTime })
    requestAnimationFrame(tickPlay)
  }
  const play = (from, only) => {
    const v = vref.current, segs = segsRef.current
    if (!v || !segs[from]) return
    const order = only ? [from] : segs.map((_, i) => i).slice(from)
    playRef.current = { order, k: 0 }
    v.currentTime = segs[order[0]][0]
    v.play().catch(() => {})
    requestAnimationFrame(tickPlay)
  }
  const seek = (t) => { const v = vref.current; if (!v) return; playRef.current = null; setPh(null); v.pause(); v.currentTime = t }
  const set = useCallback((k) => (fn) => setEd(e => ({ ...e, [k]: typeof fn === 'function' ? fn(e[k]) : fn })), [setEd])
  const setSegs = useCallback(set('segs'), [set])
  const nEd = Object.keys(ed.edits).length
  return (
    <div className="editor">
      <div className="src">
        <video ref={vref} src={api.fileUrl(info.raw)} preload="auto" playsInline controls
          onPause={() => { if (playRef.current) { playRef.current = null; setPh(null) } }} />
        <span className="src-tag">source</span>
      </div>
      <Timeline segs={ed.segs} setSegs={setSegs} plan={ed.plan} dur={info.raw_duration} strip={strip} ph={ph}
        playing={!!ph} onPlay={play} onStop={stop} disabled={disabled} />
      <div className="etabs">
        <button className={tab === 'caps' ? 'on' : ''} onClick={() => setTab('caps')}>Captions{nEd ? ` · ${nEd} edit${nEd === 1 ? '' : 's'}` : ''}</button>
        <button className={tab === 'crop' ? 'on' : ''} onClick={() => setTab('crop')}>Boxes{ed.cam || ed.game ? ' · manual' : ''}</button>
      </div>
      {tab === 'caps'
        ? <CaptionEditor words={info.words || []} edits={ed.edits} setEdits={set('edits')} segs={ed.segs} onSeek={seek} disabled={disabled} />
        : <CropEditor id={clip.id} info={info} layout={layout} style={style} segs={ed.segs} cam={ed.cam} setCam={set('cam')} game={ed.game} setGame={set('game')} disabled={disabled} />}
    </div>
  )
}

// stato dell'editor <- dati del motore (gli overrides salvati ripartono da dove li hai lasciati)
function edFromInfo(info) {
  const o = info.overrides || {}
  const words = info.words || []
  const plan = (info.plan_segments || []).map(([a, b]) => [r2(a), r2(b)])
  const edits = {}
  for (const c of o.captions || []) {
    const w = words.find(x => x.i === c.i && Math.abs(x.s - c.s) < 0.03) || words.find(x => Math.abs(x.s - c.s) < 0.03 && (c.from == null || x.w === c.from))
    if (!w) continue
    const e = {}
    if (typeof c.w === 'string' && c.w !== w.w) e.w = c.w
    if ((c.spk === 0 || c.spk === 1) && c.spk !== w.spk) e.spk = c.spk
    if (Object.keys(e).length) edits[w.i] = e
  }
  return { info, plan, segs: o.segments ? o.segments.map(([a, b]) => [r2(a), r2(b)]) : plan, edits, cam: o.cam_box || null, game: o.game_box || null }
}
const edKey = (ed) => ed ? JSON.stringify([ed.segs, ed.edits, ed.cam, ed.game]) : ''
// interruttori degli effetti del montaggio (overrides del motore: false = spento)
const M_FX = [
  ['cold_open', 'Open on the moment', 'The video starts with a second of the reaction, then goes back to the start'],
  ['replay', 'Slow-motion replay', 'Shows the physical gag again in slow motion, once'],
  ['names', 'Character labels', 'The character\'s name on their first line (RP)'],
  ['memes', 'Memes', 'A short cutaway to a meme from your library'],
  ['emoji', 'Emoji', 'An emoji on strong words, at most one every 5 seconds'],
]
function FxSwitches({ m, set, effects, disabled }) {
  return (
    <div className="fx">
      <div className="lhead"><span>Edit effects</span></div>
      {M_FX.map(([k, label, hint]) => {
        const has = !!effects?.[k]
        return (
          <label key={k} className={'fxrow' + (has ? '' : ' off')} title={has ? hint : `${hint}. Claude did not use it in this video: the switch changes nothing.`}>
            <span><b>{label}</b><small>{has ? hint : 'not used in this video'}</small></span>
            <span className="switch"><input type="checkbox" checked={m[k] !== false} disabled={disabled || !has} onChange={e => set(k, e.target.checked)} /><i /></span>
          </label>
        )
      })}
    </div>
  )
}

function CritiqueBox({ c, rerendered, onSeek }) {
  const [open, setOpen] = useState(true)
  if (!c) return (
    <div className="critique empty"><b>Edit review</b><small>This video has no review yet: new videos get one after the render.</small></div>
  )
  const probs = c.problemi || []
  const auto = c.controlli_dopo || c.controlli || []
  return (
    <div className="critique">
      <button type="button" className="crit-head" onClick={() => setOpen(x => !x)}>
        <b>Edit review</b>
        <span className={'chip ' + (probs.length ? 'low' : 'ok')}>{probs.length ? `${probs.length} problem${probs.length === 1 ? '' : 's'}` : 'holds up'}</span>
        {c.corretto?.length > 0 && <span className="chip ok">fixed automatically</span>}
        <i className={'caret' + (open ? ' on' : '')}>›</i>
      </button>
      {open && <>
        {c.funziona && <p className="crit-ok"><b>What works</b>{c.funziona}</p>}
        {probs.length > 0 && <ol className="crit-list">
          {probs.map((p, i) => <li key={i}>
            {p.t != null && <button type="button" className="crit-t" title="Go to this point of the video" onClick={() => onSeek?.(p.t)}>{fmtS(p.t)}</button>}
            <span>{p.cosa}{p.correzione && <small>→ {p.correzione}</small>}</span>
          </li>)}
        </ol>}
        {c.da_tenere && <p className="crit-keep"><b>Keep</b>{c.da_tenere}</p>}
        {c.corretto?.length > 0 && <p className="crit-fix"><b>Fixed automatically</b>{c.corretto.join(' · ')}</p>}
        {c.errore_correzione && <p className="crit-fix err"><b>Fix failed</b>{c.errore_correzione}</p>}
        {auto.length > 0 && <p className="crit-auto"><b>Automatic checks</b>{auto.join(' · ')}</p>}
        {!auto.length && c.lufs != null && <p className="crit-auto"><b>Automatic checks</b>volume {c.lufs.toFixed(1)} LUFS, no black frames or long silences</p>}
        {rerendered && <p className="mhint wide">The review is about the first edit: it is not done again after a manual re-edit.</p>}
      </>}
    </div>
  )
}

function edOverrides(ed) {
  if (!ed) return {}
  const words = ed.info.words || []
  const caps = Object.entries(ed.edits).map(([i, e]) => { const w = words[+i]; return w && { i: w.i, s: w.s, from: w.w, ...e } }).filter(Boolean)
  return { segments: sameJSON(ed.segs, ed.plan) ? null : ed.segs, captions: caps.length ? caps : null, cam_box: ed.cam || null, game_box: ed.game || null }
}

function ClipModal({ st, clip, onClose, refresh }) {
  const [title, setTitle] = useState(clip?.title || '')
  const [caption, setCaption] = useState(clip?.caption || '')
  const [busy, setBusy] = useState('')
  const [msg, setMsg] = useState(null)
  const [ver, setVer] = useState(() => Date.now())
  const [info, setInfo] = useState(null)
  const [base, setBase] = useState(null)   // montaggio con cui è stato fatto il video
  const [m, setM] = useState(null)         // montaggio scelto adesso
  const [t0, setT0] = useState(0)
  const [whyOpen, setWhyOpen] = useState(false)
  const [ed, setEd] = useState(null)        // editor: tagli, sottotitoli, riquadri
  const [edBase, setEdBase] = useState('')
  const [editing, setEditing] = useState(false)
  const [edBusy, setEdBusy] = useState(false)
  const [pv, setPv] = useState({ items: {}, running: false, error: null, unavailable: null })   // anteprime delle inquadrature
  const [peek, setPeek] = useState(null)     // inquadratura mostrata grande al posto del video
  const [sceneInfo, setSceneInfo] = useState(undefined)   // sorgente per l'editor Scena (null: video a piu' parti)
  const [zones, setZones] = useState('off')  // zone coperte da TikTok/Shorts sopra al video
  const vidRef = useRef(null)
  const seek = (t) => { const v = vidRef.current; if (v) { setPeek(null); v.currentTime = Math.max(0, t - 0.5); v.play?.().catch(() => {}) } }
  const [, tick] = useState(0)
  useEffect(() => { const k = e => e.key === 'Escape' && onClose(); window.addEventListener('keydown', k); return () => window.removeEventListener('keydown', k) }, [onClose])
  useEffect(() => {
    if (!clip) return
    const s = st.settings
    let live = true          // le anteprime arrivate tardi non finiscono su un'altra clip
    api.clipInfo(clip.id).then(r => {
      const i = r?.ok ? r : {}
      const o = i.overrides || {}
      const b = {
        narration: o.narration || i.narration || (i.voice === 'off' || s.voice === 'off' ? 'off' : s.narration || 'intro'),
        style: o.style || (['story', 'reaction'].includes(i.style) ? i.style : 'story'),
        // senza inquadratura scelta a mano: quella con cui e' stato fatto (Libera dalle impostazioni resta Libera)
        layout: o.layout || (i.layout === 'scene' ? 'scene' : 'auto'),
        track: M_TRACK.some(([v]) => v === o.track) ? o.track : 'auto',
        mix: o.mix || (['leggero', 'normale'].includes(i.mix) ? i.mix : s.mix || 'leggero'),
        voice_db: o.voice_db ?? 0, sfx_db: o.sfx_db ?? 0, music_db: o.music_db ?? 0,
        sfx: o.sfx ?? (s.sfx !== false),
        // effetti del montaggio: accesi se non spenti a mano (i meme seguono l'impostazione generale)
        cold_open: o.cold_open ?? true, replay: o.replay ?? true, names: o.names ?? true,
        memes: o.memes ?? (s.memes !== false), emoji: o.emoji ?? true,
        scene: o.scene || i.scene || null,
      }
      setInfo(i); setBase(b); setM(b)
      // anteprime gia' pronte (nessun render): si vedono subito nelle schede
      if (!isMulti(clip.kind) && !i.raw_removed) api.previews(clip.id, null, true).then(r => {
        if (!live) return
        if (r?.ok) setPv(x => ({ ...x, items: { ...x.items, ...Object.fromEntries(r.items.filter(y => y.file).map(y => [y.layout, y])) } }))
        else if (r?.unavailable) setPv(x => ({ ...x, unavailable: r.error }))
      })
    })
    setPv({ items: {}, running: false, error: null, unavailable: null }); setPeek(null)
    return () => { live = false }
  }, [clip?.id])
  useEffect(() => {
    if (!clip) return
    // avanzamento delle anteprime: un evento per inquadratura
    return api.onEvent(ev => {
      if (ev.preview !== clip.id || !ev.layout) return
      if (ev.event === 'preview_start') setPv(x => ({ ...x, items: { ...x.items, [ev.layout]: { ...(x.items[ev.layout] || {}), busy: true, error: null } } }))
      else if (ev.event === 'preview' && ev.file) setPv(x => ({ ...x, items: { ...x.items, [ev.layout]: { layout: ev.layout, file: ev.file, v: ev.file.split(/[\\/]/).pop(), actual: ev.actual } } }))
      else if (ev.event === 'preview_error') setPv(x => ({ ...x, items: { ...x.items, [ev.layout]: { ...(x.items[ev.layout] || {}), busy: false, error: ev.error || 'errore' } } }))
    })
  }, [clip?.id])
  useEffect(() => {      // editor Scena: la sorgente per i fotogrammi (i video a piu' parti non l'hanno)
    if (!clip || m?.layout !== 'scene' || sceneInfo !== undefined) return
    if (isMulti(clip.kind)) { setSceneInfo(null); return }
    api.editInfo(clip.id).then(r => setSceneInfo(r?.ok && r.editable ? r : null))
  }, [clip?.id, m?.layout, sceneInfo])
  // stabile: l'editor Scena non si ridisegna tutto a ogni render del pannello (deve stare prima di "if (!clip)")
  const setScene = useCallback(v => setM(x => ({ ...x, scene: typeof v === 'function' ? v(x.scene) : v })), [])
  const rendering = busy === 'render' || !!st.rerendering?.[clip?.id]
  useEffect(() => { if (!rendering) return; const t = setInterval(() => tick(x => x + 1), 1000); return () => clearInterval(t) }, [rendering])
  if (!clip) return null

  const multi = isMulti(clip.kind)
  const set = (k, v) => setM(x => ({ ...x, [k]: v }))
  const edDirty = !!ed && edKey(ed) !== edBase
  const normM = o => o && (o.layout === 'scene' ? o : { ...o, scene: null })   // la scena conta solo con Libera
  const dirty = (m && base && JSON.stringify(normM(m)) !== JSON.stringify(normM(base))) || (!multi && title.trim() !== clip.title) || edDirty
  const job = st.jobs[clip.id]
  const loadEditor = async () => {
    const r = await api.editInfo(clip.id)
    if (!r?.ok) { setMsg({ ok: false, t: r?.error || 'The source video could not be read.' }); return null }
    if (!r.editable) { setMsg({ ok: false, t: r.raw_removed ? 'The source video of this clip was deleted to free space: it can no longer be edited.' : 'This video has no single source to edit (multi-part video or old version).' }); return null }
    const e = edFromInfo(r)
    setEd(e); setEdBase(edKey(e))
    return e
  }
  const openEditor = async () => {
    if (editing) { setEditing(false); return }
    if (!ed) { setEdBusy(true); const e = await loadEditor(); setEdBusy(false); if (!e) return }
    setEditing(true)
  }
  const montaggioOverrides = () => {
    // tutto il montaggio scelto; l'inquadratura solo se scelta (o salvata) a mano: un video fatto con l'inquadratura
    // delle impostazioni (Diviso, Sagoma, la scena Libera predefinita) non diventa Auto a ogni Rimonta
    const p = { ...(m || {}) }
    const saved = info?.overrides || {}
    const sceneChanged = sceneKey(m?.scene) !== sceneKey(base?.scene)
    const madeLibera = base?.layout === 'scene' && !!base?.scene      // fatto in Libera: resta con la sua scena
    if (!saved.layout && !madeLibera && m?.layout === base?.layout && !(m?.layout === 'scene' && sceneChanged)) { delete p.layout; delete p.scene }
    else if (p.layout !== 'scene' || !p.scene) delete p.scene     // Libera senza scena sua: il motore usa la predefinita
    return p
  }
  const rerender = async () => {
    setBusy('render'); setMsg(null); setT0(Date.now()); setPeek(null)
    const r = await api.rerender(clip.id, { ...montaggioOverrides(), ...edOverrides(ed) }, title)
    setBusy(''); refresh()
    if (r.ok) {
      setVer(Date.now()); setBase(m); setMsg({ ok: true, t: 'Video re-edited: you are watching it.' })
      if (sceneInfo) api.editInfo(clip.id).then(x => x?.ok && x.editable && setSceneInfo(x))   // riquadri dell'editor Scena aggiornati
      api.clipInfo(clip.id).then(x => x?.ok && setInfo(x))       // overrides salvati aggiornati
      if (ed) loadEditor()
    } else if (r.cancelled) setMsg({ ok: true, t: 'Re-edit cancelled: the previous video is unchanged.' })
    else setMsg({ ok: false, t: r.error || 'The re-edit failed.' })
  }
  const publish = async () => {
    setBusy('publish'); setMsg(null)
    const r = await api.publish(clip.id, caption)
    setBusy(''); refresh()
    setMsg(r.ok ? { ok: true, t: 'Sent to Post for Me: publishing on the chosen accounts.' } : { ok: false, t: r.error })
  }
  const runPreviews = async () => {
    setPv(x => ({ ...x, running: true, error: null }))
    const r = await api.previews(clip.id, null, false, m?.style && base && m.style !== base.style ? m.style : undefined)
    setPv(x => {
      if (!r?.ok) return { ...x, running: false, error: r?.unavailable ? null : (r?.error || 'The previews failed.'), unavailable: r?.unavailable ? r.error : x.unavailable,
        items: Object.fromEntries(Object.entries(x.items).map(([k, v]) => [k, { ...v, busy: false }])) }
      const items = { ...x.items }
      for (const y of r.items) items[y.layout] = y.file ? y : { ...(items[y.layout] || {}), busy: false, error: y.error || 'errore' }
      const bad = r.items.filter(y => !y.file).length
      return { ...x, running: false, items, error: bad ? `${bad} preview${bad === 1 ? '' : 's'} failed: hover over the card to see which.` : null }
    })
  }
  const setStatus = async (status) => { await api.updateClip(clip.id, { status, caption }); refresh(); onClose() }
  const secs = t0 ? (Date.now() - t0) / 1000 : job?.started ? Date.now() / 1000 - job.started : 0
  const elapsed = secs ? fmtT(secs) : ''
  // avanzamento stimato sul tempo dell'ultimo rimontaggio di questo video (il render non dice a che punto e')
  const pct = rendering && job?.expected > 0 ? Math.min(95, Math.round(secs / job.expected * 100)) : null

  return (
    <div className="overlay" onMouseDown={e => e.target === e.currentTarget && onClose()}>
      <div className={'modal' + (editing && ed ? ' editing' : '')}>
        <div className="player">
          <video key={ver} ref={vidRef} src={api.fileUrl(clip.file, ver)} controls autoPlay playsInline />
          {peek && <div className="peek">
            {pv.items[peek]?.file ? <img src={api.fileUrl(pv.items[peek].file, pv.items[peek].v)} alt="" /> : <LayoutSchema k={peek} labels zones={zones === 'off'} />}
            <div className="peek-bar">
              <span><b>{LAYOUT_INFO[peek].name}</b><small>{pv.items[peek]?.file ? 'real frame of this clip, not edited yet' : 'approximate layout'}</small></span>
              <button type="button" onClick={() => setPeek(null)}>Back to the video</button>
            </div>
          </div>}
          <ZonesOverlay mode={zones} />
          <div className="zone-tg" title="Shows what the TikTok and YouTube Shorts buttons and text cover">
            <span>Platform areas</span>
            <Seg value={zones} options={ZONE_MODES} onChange={setZones} />
          </div>
          {rendering && <div className="rendering"><span className="spin lg" /><b>Re-editing the video…</b><small>{job?.stage && job.stage !== 'rimontaggio' ? jobStage(job.stage) : 'cuts, voice, captions, mix'}{elapsed ? ` · ${elapsed}` : ''}{pct != null ? ` · about ${pct}%` : ''}</small><small>The previous video stays until the new one is ready.</small></div>}
        </div>
        {editing && ed && <ClipEditor clip={clip} ed={ed} setEd={setEd} style={m?.style} layout={m?.layout} disabled={rendering} st={st} refresh={refresh} />}
        <div className="side-form">
          <div className="row between">
            <span className="pill">{clip.streamer}</span>
            <button className="x" onClick={onClose} title="Close (Esc)">×</button>
          </div>
          <div className="why"><span className="score big" data-s={clip.score >= 8 ? 'hi' : clip.score >= 6 ? 'mid' : 'lo'}>{clip.score}/10</span><p className={whyOpen ? '' : 'clamp'} title={whyOpen ? '' : 'Click to read it all'} onClick={() => setWhyOpen(x => !x)}>{clip.why}</p></div>
          {st.virality?.clips?.[clip.id] && <ViralWhy v={st.virality.clips[clip.id]} />}
          {multi
            ? <><label>{FORMATS[clip.kind] || clip.kind}</label><p className="hint" style={{ marginTop: 0 }}>{clip.title}</p></>
            : <><label>Title on the video</label>
              <input value={title} onChange={e => setTitle(e.target.value)} /></>}

          {(
            <section className="montaggio">
              <div className="row between">
                <h4><Icon d={I.sliders} size={15} /> Edit</h4>
                {dirty && !rendering && <span className="tag">changed</span>}
              </div>
              {!multi && info && <CritiqueBox c={info.critique} rerendered={!!info.overrides && Object.keys(info.overrides).length > 0} onSeek={seek} />}
              {!multi && <button className={'edit-open' + (editing ? ' on' : '')} disabled={edBusy} onClick={openEditor}>
                {edBusy ? <span className="spin sm" /> : <Icon d={I.film} size={15} />}
                <span><b>{editing ? 'Close editor' : 'Editor'}</b><small>cuts, captions, boxes{edDirty ? ' · changed' : ''}</small></span>
              </button>}
              {!m ? <div className="skel" style={{ height: 180 }} /> : <>
                <div className="mrow"><span>Narrator</span><Seg value={m.narration} options={M_NARR} onChange={v => set('narration', v)} disabled={rendering} /></div>
                {info?.hook_voice && m.narration !== 'off' && <p className="voiceline">🎙 “{info.hook_voice}”</p>}
                <div className="mrow"><span>Style</span><Seg value={m.style} options={M_STYLE} onChange={v => set('style', v)} disabled={rendering} /></div>
                <div className="lhead">
                  <span>Framing</span>
                  {!multi && !info?.raw_removed && !pv.unavailable && <button type="button" className="ghost sm" disabled={pv.running} onClick={runPreviews}
                    title="Edits half a second of this clip in every framing (without voice or music) to see how it looks">
                    {pv.running ? <><span className="spin sm" /> Preparing the previews… {Object.values(pv.items).filter(x => x.file && !x.busy).length}/{LAYOUT_ORDER.filter(k => k !== 'scene').length}</> : Object.values(pv.items).some(x => x.file) ? 'Refresh previews' : 'Show previews'}
                  </button>}
                </div>
                <LayoutCards value={m.layout} onChange={v => setM(x => ({ ...x, layout: v,
                  // Libera: la scena gia' scelta, poi quella del video, poi la predefinita; fuori da Libera torna quella salvata
                  scene: v !== 'scene' ? (base?.scene ?? null)
                    : x.scene || base?.scene || (base?.layout === 'scene' ? null : st.settings.scene ? clone(st.settings.scene) : sceneFromLayout(clip.layout)) }))}
                  disabled={rendering} current={clip.layout} pv={pv} onPeek={k => k !== 'scene' && setPeek(k)}
                  scene={m.layout === 'scene' ? (m.scene || st.settings.scene) : st.settings.scene} />
                {m.layout === 'scene' && <SceneEditor id={clip.id} info={sceneInfo || null} segs={sceneInfo?.plan_segments} scene={m.scene}
                  setScene={setScene} cam={sceneInfo?.overrides?.cam_box} game={sceneInfo?.overrides?.game_box} title={multi ? '' : title}
                  layout={clip.layout} disabled={rendering} defScene={st.settings.layout === 'scene' ? st.settings.scene : null} startScene={st.settings.scene} refresh={refresh} />}
                <p className="lexplain"><b>{LAYOUT_INFO[m.layout]?.name}</b> · {LAYOUT_INFO[m.layout]?.long}</p>
                <div className="llegend"><span><i className="c-cam" />webcam</span><span><i className="c-game" />game</span><span><i className="c-cap" />captions</span><span><i className="c-zone" />covered by TikTok/Shorts</span></div>
                {(multi || info?.raw_removed || pv.unavailable) && <p className="mhint wide">{pv.unavailable || (multi ? 'Multi-part video: there are no previews, only the layouts.' : 'The source video was deleted: only the layouts are left.')}</p>}
                {pv.error && <p className="mhint wide err">{pv.error}</p>}
                {!multi && <div className="mrow"><span>Follow the action</span>
                  <select value={m.track} disabled={rendering} title="The gameplay crop follows the subject (Full and Split framings)" onChange={e => set('track', e.target.value)}>
                    {M_TRACK.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
                  </select></div>}
                <div className="mrow"><span>Mix</span><Seg value={m.mix} options={M_MIX} onChange={v => set('mix', v)} disabled={rendering} /></div>
                <div className="mixer">
                  <Db label="Voice" value={m.voice_db} onChange={v => set('voice_db', v)} disabled={rendering || m.narration === 'off'} />
                  <Db label="Effects" value={m.sfx_db} onChange={v => set('sfx_db', v)} disabled={rendering || !m.sfx} />
                  <Db label="Music" value={m.music_db} onChange={v => set('music_db', v)} disabled={rendering || m.style === 'reaction'} />
                </div>
                <div className="mrow"><span>Sound effects</span>
                  <label className="switch"><input type="checkbox" checked={m.sfx} disabled={rendering} onChange={e => set('sfx', e.target.checked)} /><i /></label>
                </div>
                {!multi && <FxSwitches m={m} set={set} effects={info?.effects} disabled={rendering} />}
                {rendering && <div className={'bar' + (pct == null ? ' busy' : '')}><i style={pct != null ? { width: `${pct}%` } : undefined} /></div>}
                <div className="row" style={{ marginTop: 12 }}>
                  <button className="primary grow" disabled={rendering || !!busy || !dirty || info?.raw_removed} title={info?.raw_removed ? 'The source video was deleted to free space' : undefined} onClick={rerender}>
                    {rendering ? <><span className="spin sm" /> Re-editing…{elapsed ? ` ${elapsed}` : ''}{pct != null ? ` · ${pct}%` : ''}</> : 'Re-edit'}
                  </button>
                  {rendering && canCancel(st, job?.run) && <CancelBtn st={st} run={job.run} refresh={refresh} />}
                  {dirty && !rendering && <button className="ghost" onClick={() => { setM(base); setTitle(clip.title); if (ed) { const e = edFromInfo(ed.info); setEd(e); setEdBase(edKey(e)) } }}>Discard changes</button>}
                </div>
                <p className="mhint">The volume is relative to the chosen mix. It takes about a minute.</p>
              </>}
            </section>
          )}

          <label>Post text</label>
          <textarea rows={5} value={caption} onChange={e => setCaption(e.target.value)} />
          <div className="facts">
            <span>{fmtT(clip.duration)}</span><span>{LAYOUT_NAMES[clip.layout] || clip.layout}</span>
            {clip.language ? <span>language: {clip.language}</span> : null}
            {clip.peak ? <span>from the stream at {fmtT(clip.peak)}</span> : null}
            {info?.cost_usd != null && <span title={info.claude_calls != null ? `${info.claude_calls} Claude calls (edit, review…)` : 'Cost of the Claude calls'}>Claude cost ${info.cost_usd.toFixed(3)}</span>}
          </div>
          {msg && <div className={'msg ' + (msg.ok ? 'ok' : 'err')}>{msg.t}</div>}
          <div className="actions">
            {clip.status !== 'published' && <button className="primary" disabled={!!busy || rendering} onClick={publish}>{busy === 'publish' ? 'Publishing…' : 'Approve and publish'}</button>}
            {clip.status === 'review' && <button className="ghost" onClick={() => setStatus('rejected')}>Reject</button>}
            {clip.status === 'rejected' && <button className="ghost" onClick={() => setStatus('review')}>Put back to review</button>}
            {clip.status === 'review' && <button className="ghost" onClick={() => setStatus('published')} title="If you published it by hand">Mark as published</button>}
            <button className="link" onClick={() => api.reveal(clip.file)}>Show file</button>
          </div>
        </div>
      </div>
    </div>
  )
}

// ------------------------------------------------------------ Libreria (fonti)

const GAMES = [['auto', 'Automatic'], ['gta5_rp', 'GTA V RP'], ['gta6', 'GTA VI']]
const FORMATS = { single: 'Single', ranking: 'Ranking', compilation: 'Every time…', versus: 'Versus', storytime: 'Story', character: 'Character', classifica: 'Ranking' }
const left = (ts) => { const s = ts - Date.now() / 1000; if (s <= 0) return 'about to be deleted'; const h = Math.floor(s / 3600), m = Math.floor(s % 3600 / 60); return h ? `${h} h ${m} min` : `${m} min` }

// ------------------------------------------------------------ Punteggio virale (0-100) e ricerca

const viralLevel = (n, v) => v?.level || (n >= 70 ? 'hi' : n >= 60 ? 'mid' : 'lo')
function sortByViral(list, vir, on) {
  if (!on) return list
  return list.map((x, k) => [x, k]).sort((a, b) => (vir[b[0].id]?.score ?? -1) - (vir[a[0].id]?.score ?? -1) || a[1] - b[1]).map(x => x[0])
}
function SortToggle({ on, set }) {
  return <button className={'sort' + (on ? ' on' : '')} onClick={() => set(x => !x)} title="Sort by viral score (0-100)">{on ? '✓ ' : ''}Sort by score</button>
}
const PART_NAMES = { claude: 'Claude\'s rating', chat: 'Laughs in chat', hook: 'Hook', duration: 'Length', laugh: 'Audible laughs', verified: 'Checked', gag: 'Running gag', loud: 'Volume', tetto: 'Cap' }
function ViralWhy({ v }) {
  return (
    <div className="vwhy">
      <b>Viral score <span className="vbadge static" data-v={viralLevel(v.score, v)}>{v.score}</span></b>
      <ul>{(v.why || []).map((w, k) => <li key={k}>{w}</li>)}</ul>
      <small>{Object.entries(v.parts || {}).map(([k, p]) => `${PART_NAMES[k] || k} ${Math.round(p)}`).join(' · ')}</small>
    </div>
  )
}
function ViralBadge({ v, inline }) {
  if (!v) return null
  return (
    <span className={'vbadge' + (inline ? ' inline' : '')} data-v={viralLevel(v.score, v)} tabIndex={0}>
      {v.score}
      <span className="vpop" role="tooltip"><ViralWhy v={v} /></span>
    </span>
  )
}

function SearchPanel({ st, refresh, goIdeas }) {
  const s = st.search || {}
  const [q, setQ] = useState(s.q || '')
  const [made, setMade] = useState({})
  const [err, setErr] = useState(null)
  const go = async (e) => {
    e?.preventDefault()
    if (!q.trim() || s.running) return
    setErr(null); setMade({})
    const p = api.search(q.trim())
    setTimeout(refresh, 100)
    const r = await p
    if (!r?.ok) setErr(r?.error || 'Search failed')
    refresh()
  }
  const make = async (r, k) => {
    setMade(m => ({ ...m, [k]: 'busy' }))
    const res = await api.searchMake(r)
    setMade(m => ({ ...m, [k]: res?.ok ? 'ok' : (res?.error || 'failed') }))
    refresh()
  }
  const hasLib = (st.library?.sources || []).length > 0
  return (
    <div className="panel search">
      <h3>Search the library</h3>
      <form className="row" onSubmit={go}>
        <input placeholder="e.g. find when he gets arrested · all the chases" value={q} onChange={e => setQ(e.target.value)} disabled={!hasLib} />
        <button className="primary" disabled={!q.trim() || s.running || !hasLib}>{s.running ? <><span className="spin sm" /> Searching…</> : 'Search'}</button>
      </form>
      {(err || s.error) && <p className="err-t">{err || s.error}</p>}
      {!s.running && s.q && !s.error && (
        <p className="hint">{s.results?.length ? `${s.results.length} results for “${s.q}”` : `No moments found for “${s.q}”`}{s.cost != null ? ` · cost $${Number(s.cost).toFixed(3)}` : ''}</p>
      )}
      {!!s.results?.length && (
        <div className="sres">
          {s.results.map((r, k) => (
            <div key={`${r.sid}_${r.start}`} className="sr">
              {r.thumb ? <img src={api.fileUrl(r.thumb)} alt="" /> : <div className="noimg" />}
              <div className="sr-body">
                <div className="row between"><b>{r.title || r.why}</b><span className="score static" data-s={r.score >= 8 ? 'hi' : r.score >= 6 ? 'mid' : 'lo'}>{r.score}/10</span></div>
                <small>{r.streamer} · {fmtT(r.start)}–{fmtT(r.end)}</small>
                <p>{r.why}</p>
                <div className="row">
                  {made[k] === 'ok' ? <><span className="ok-t">Idea created, editing it now</span><button className="link" onClick={goIdeas}>Go to the ideas →</button></>
                    : <button className="ghost" disabled={made[k] === 'busy'} onClick={() => make(r, k)}>{made[k] === 'busy' ? 'Starting…' : 'Make a video from here'}</button>}
                  {made[k] && !['ok', 'busy'].includes(made[k]) && <span className="err-t">{made[k]}</span>}
                </div>
              </div>
            </div>
          ))}
        </div>
      )}
      {!s.q && <p className="hint">Write what you are looking for in your own words: Claude reads the transcripts and moments of every stream in the library and tells you where it happens.</p>}
    </div>
  )
}

function LibraryPage({ st, refresh, goIdeas }) {
  const [rows, setRows] = useState([{ src: '', name: '' }])
  const [adding, setAdding] = useState(false)
  const lib = st.library || { sources: [], ideas: [] }
  const vods = Object.values(st.vods).filter(v => v.stage !== 'finito' || Date.now() / 1000 - v.started < 3600).sort((a, b) => b.started - a.started)
  const setRow = (i, k, v) => setRows(r => r.map((x, j) => j === i ? { ...x, [k]: v } : x))
  const pick = async () => {
    const files = await api.pickVideo()
    if (!files) return
    setRows(r => [...r.filter(x => x.src), ...files.map(f => ({ src: f, name: '' }))])
  }
  const start = async () => {
    const list = rows.filter(r => r.src.trim()).map(r => ({ src: r.src.trim(), streamer: (r.name || guessName(r.src) || 'streamer').trim() }))
    if (!list.length || adding) return
    setAdding(true)
    try { await api.ingest(list); setRows([{ src: '', name: '' }]) } finally { setAdding(false); refresh() }
  }
  const ttl = st.settings.library_ttl_hours || 24
  return (
    <>
      <header className="head"><div><h1>Sources</h1><p>All the material comes from here: the streamers it follows by itself when they go live and the streams you give it. Each stream is listened to, its moments are checked by watching the video, and the director thinks of new ideas. Content not used in any video for {ttl} hours is deleted.</p></div></header>
      <SearchPanel st={st} refresh={refresh} goIdeas={goIdeas} />
      <AutoPanel st={st} refresh={refresh} />
      <DiscoverPanel st={st} refresh={refresh} />
      <div className="panel">
        <h3>Add finished streams</h3>
        <label>Twitch / YouTube / Kick links or files on the computer, also from several streamers together</label>
        {rows.map((r, i) => (
          <div className="row" key={i}>
            <input placeholder="https://www.twitch.tv/videos/…" value={r.src} onChange={e => setRow(i, 'src', e.target.value)} />
            <input className="short" placeholder={guessName(r.src) || 'streamer'} value={r.name} onChange={e => setRow(i, 'name', e.target.value)} />
            {rows.length > 1 && <button className="x" onClick={() => setRows(rs => rs.filter((_, j) => j !== i))}>×</button>}
          </div>
        ))}
        <div className="row">
          <button className="ghost" onClick={() => setRows(r => [...r, { src: '', name: '' }])}>+ Another stream</button>
          <button className="ghost" onClick={pick}>Choose file…</button>
          <span style={{ flex: 1 }} />
          <button className="primary" disabled={adding || !rows.some(r => r.src.trim())} onClick={start}>{adding ? 'Starting…' : 'Add and make the videos'}</button>
        </div>
        <p className="hint">After listening, the director suggests ideas and edits the strongest ones right away; the others stay in "Ideas" for when you want them.</p>
      </div>
      {vods.map(v => <VodCard key={v.src} v={v} st={st} refresh={refresh} />)}
      <h3 className="sub">In the library <small>{lib.sources.length}</small></h3>
      {lib.sources.length === 0 ? <Empty icon={NAV[1][2]} title="The library is empty" text="Paste the link of a finished stream above (or choose a file): all of it is listened to and the best moments end up here." /> : (
        <div className="list">
          {lib.sources.map(s => (
            <div key={s.sid} className="item">
              <div><b>{s.streamer}</b><small>{fmtT(s.duration)} · {s.language || '?'} · added {ago(s.added)}{s.status === 'analisi' ? ' · being analysed' : s.status === 'interrotta' ? ' · analysis interrupted' : s.status === 'errore' ? <span className="err-t"> · {s.error === 'annullata' ? 'analysis cancelled' : `not analysed${s.error ? `: ${s.error}` : ''}`}</span> : ''}</small></div>
              <div className="stats"><span><b>{s.moments}</b> moments</span><span><b>{s.used}</b> used</span>
                <span className={s.expires - Date.now() / 1000 < 6 * 3600 ? 'warn' : ''} title="Starts again every time one of its moments ends up in a video">expires in {left(s.expires)}</span></div>
            </div>
          ))}
          <div className="row" style={{ marginTop: 10 }}><button className="ghost" onClick={goIdeas}>Go to the ideas →</button></div>
        </div>
      )}
    </>
  )
}

// ------------------------------------------------------------ Idee del regista

function IdeasPage({ st, refresh, goVideo, goSources }) {
  const [tab, setTab] = useState('proposed')
  const [byScore, setByScore] = useState(false)
  const vir = st.virality?.ideas || {}
  const ideas = (st.library?.ideas || []).slice().reverse()
  const list = sortByViral(ideas.filter(i => tab === 'proposed' ? ['proposed', 'making'].includes(i.status) : i.status === tab), vir, byScore)
  const counts = {}
  ideas.forEach(i => { const k = i.status === 'making' ? 'proposed' : i.status; counts[k] = (counts[k] || 0) + 1 })
  const hasSources = (st.library?.sources || []).some(s => s.moments > 0)
  return (
    <>
      <header className="head">
        <div><h1>Ideas</h1><p>The director looks at the whole library and finds the topics by itself: a recurring theme, a character, a story, the funniest thing. Choose which ones to make.</p></div>
        <button className="primary" disabled={st.thinking || !hasSources} onClick={async () => { await api.thinkIdeas(); refresh() }}>{st.thinking ? 'Thinking…' : 'Think of new ideas'}</button>
      </header>
      <div className="tabs">
        {[['proposed', 'Suggested'], ['made', 'Made'], ['rejected', 'Rejected']].map(([k, l]) => (
          <button key={k} className={tab === k ? 'on' : ''} onClick={() => setTab(k)}>{l} <small>{counts[k] || 0}</small></button>
        ))}
        <SortToggle on={byScore} set={setByScore} />
      </div>
      {st.thinking && tab === 'proposed' && <DirectorBox st={st} refresh={refresh} />}
      {st.thinking && tab === 'proposed' && list.length === 0 ? (
        <div className="ideas">{[0, 1, 2].map(k => <div key={k} className="idea skel" style={{ height: 210 }} />)}</div>
      ) : list.length === 0 ? (
        !hasSources
          ? <Empty icon={NAV[2][2]} title="Nothing to work with yet" text="Ideas come from the streams in the library. Add one and the director starts working by itself.">
              <button className="primary" onClick={goSources}>Go to the sources</button>
            </Empty>
          : <Empty icon={NAV[2][2]} title={tab === 'proposed' ? 'No ideas waiting' : tab === 'made' ? 'No ideas made yet' : 'No rejected ideas'}
              text={tab === 'proposed' ? 'Press "Think of new ideas": the director reads the whole library again.' : null}>
              {tab === 'proposed' && <button className="primary" disabled={st.thinking} onClick={async () => { await api.thinkIdeas(); refresh() }}>Think of new ideas</button>}
            </Empty>
      ) : (
        <div className="ideas">
          {list.map(i => {
            const busy = i.status === 'making' || st.making?.[i.id]
            return (
              <div key={i.id} className={'idea' + (busy ? ' busy' : '')}>
                <div className="row between">
                  <span className="kind static">{FORMATS[i.format] || i.format}{i.origin === 'search' ? ' · from the search' : ''}</span>
                  <span className="row" style={{ gap: 6 }}>
                    <span className="score" data-s={i.score >= 8 ? 'hi' : i.score >= 6 ? 'mid' : 'lo'} title="Director's rating">{i.score}/10</span>
                    <ViralBadge v={vir[i.id]} inline />
                  </span>
                </div>
                <b className="t">{i.title}</b>
                <p className="why">{i.why}</p>
                {i.intro_voice && <p className="voice">🎙 “{i.intro_voice}”</p>}
                <ol>
                  {i.items.map((it, k) => <li key={k}><b>{it.label || it.streamer}</b> <small>{it.streamer} · {fmtT(it.start)}–{fmtT(it.end)}</small>{it.voice ? <em>“{it.voice}”</em> : null}</li>)}
                </ol>
                <div className="row">
                  {tab === 'proposed' && <button className="primary" disabled={busy} onClick={async () => { const v = vir[i.id]; if (v?.below_bar && !confirm(`This idea is worth ${v.score}/100: below 7. Make it anyway?`)) return; await api.makeIdea(i.id); refresh() }}>{busy ? <><span className="spin sm" /> Editing…</> : 'Make video'}</button>}
                  {tab === 'proposed' && busy && canCancel(st, st.making?.[i.id]) && <CancelBtn st={st} run={st.making[i.id]} refresh={refresh} />}
                  {tab === 'proposed' && !busy && <button className="ghost" onClick={async () => { await api.setIdeaStatus(i.id, 'rejected'); refresh() }}>Reject</button>}
                  {tab === 'rejected' && <button className="ghost" onClick={async () => { await api.setIdeaStatus(i.id, 'proposed'); refresh() }}>Put back in the suggestions</button>}
                  {tab === 'made' && <button className="link" onClick={goVideo}>Go to the videos →</button>}
                </div>
              </div>
            )
          })}
        </div>
      )}
    </>
  )
}

function guessName(src) {
  const m = (src || '').match(/(?:twitch\.tv|kick\.com|youtube\.com\/@)\/?([A-Za-z0-9_]+)/)
  if (m && m[1] !== 'videos') return m[1].toLowerCase()
  const f = (src || '').split(/[\\/]/).pop()
  return f && !src.startsWith('http') ? f.replace(/\.[^.]+$/, '').slice(0, 24) : ''
}

// ------------------------------------------------------------ Live automatico

function DiscoverPanel({ st, refresh }) {
  const s = st.settings
  const [busy, setBusy] = useState(false)
  const [note, setNote] = useState('')
  const save = async (patch) => { await api.saveSettings(patch); refresh() }
  const run = st.discovering
  const hasStreamers = st.streamerList.some(x => x.enabled)
  const now = async () => {
    setBusy(true); setNote('')
    const ok = await api.discoverVods()
    if (!ok) setNote(hasStreamers ? 'A search is already running.' : 'Add (and enable) at least one streamer above.')
    setBusy(false); refresh()
  }
  const on = s.auto_vods !== false
  return (
    <div className="panel">
      <div className="row" style={{ alignItems: 'center' }}>
        <h3 style={{ margin: 0, flex: 1 }}>Streams finished in the last 24 hours</h3>
        <label className="switch"><input type="checkbox" checked={on} onChange={e => save({ auto_vods: e.target.checked })} /><i /></label>
      </div>
      <p className="hint">Every 3 hours it checks the archive of the followed streamers: streams that just finished are downloaded in 1080p, listened to and turned into videos. Streams still running are already recorded by the monitor.</p>
      <div className="row">
        <label style={{ flex: 1 }}>Maximum hours to download for each stream
          <input type="number" min="1" max="12" value={s.auto_vod_max_hours ?? 3} onChange={e => save({ auto_vod_max_hours: Math.max(1, Math.min(12, +e.target.value || 3)) })} />
        </label>
        <label style={{ flex: 1 }}>Maximum streams at a time
          <input type="number" min="1" max="10" value={s.auto_vod_max ?? 3} onChange={e => save({ auto_vod_max: Math.max(1, Math.min(10, +e.target.value || 3)) })} />
        </label>
        <label style={{ flex: 2 }}>Only if the title contains (empty = all)
          <input placeholder="gta, rp, nopixel" defaultValue={(s.auto_vod_keywords || []).join(', ')} onBlur={e => save({ auto_vod_keywords: e.target.value.split(',').map(x => x.trim()).filter(Boolean) })} />
        </label>
      </div>
      <p className="hint">Long streams (often 8–12 hours) are not downloaded whole: over the limit, 1-hour parts spread along the stream are taken.</p>
      {note && <div className="msg err">{note}</div>}
      <div className="row" style={{ alignItems: 'center' }}>
        {run ? <small className="hint" style={{ margin: 0, flex: 1 }}><span className="spin sm" />Looking for finished streams{st.runs?.[run]?.started ? ` · for ${fmtT(Date.now() / 1000 - st.runs[run].started)}` : ''}…</small> : <span style={{ flex: 1 }} />}
        {run ? <CancelBtn st={st} run={run} refresh={refresh} />
          : <button className="ghost" disabled={busy || !hasStreamers} title={hasStreamers ? '' : 'No active streamers'} onClick={now}>{busy ? 'Searching…' : 'Search now'}</button>}
      </div>
    </div>
  )
}

function AutoPanel({ st, refresh }) {
  const [name, setName] = useState('')
  const [url, setUrl] = useState('')
  const [err, setErr] = useState('')
  const [busy, setBusy] = useState('')
  const [del, setDel] = useState(null)   // id dello streamer da confermare prima di rimuoverlo
  const running = st.monitor === 'running' || st.monitor === 'starting'
  const add = async () => {
    if (!url.trim() || busy) return
    const u = url.trim().startsWith('http') ? url.trim() : `https://www.twitch.tv/${url.trim()}`
    setBusy('add')
    try { await api.addStreamer(name || guessName(u) || u, u); setName(''); setUrl(''); setErr('') } catch (e) { setErr(String(e.message || e).replace(/^Error invoking remote method '[^']+': (Error: )?/, '')) }
    setBusy(''); refresh()
  }
  const toggle = async () => {
    setErr(''); setBusy('monitor')
    const r = running ? await api.stopMonitor() : await api.startMonitor()
    if (!r.ok) setErr(r.error)
    setBusy(''); refresh()
  }
  return (
    <div className="panel">
      <div className="row between">
        <div><h3 style={{ margin: 0 }}>Streamers to follow automatically</h3>
          <p className="hint" style={{ margin: '4px 0 0' }}>Every {st.settings.poll_minutes} min it checks who is live and records. During the stream it edits the strong moments right away (volume, Twitch chat); when the stream ends, the recording goes into the library.</p></div>
        <button className={running ? 'danger' : 'primary'} disabled={busy === 'monitor' || st.monitor === 'starting'} onClick={toggle}>{st.monitor === 'starting' ? 'Starting…' : running ? 'Stop' : 'Start'}</button>
      </div>
      {err && <div className="msg err">{err}</div>}
      <div className="streamers">
        {st.streamerList.length === 0 && <p className="hint">No streamers. Add one below.</p>}
        {st.streamerList.map(s => {
          const live = st.streamers[s.name]
          const state = !running ? 'off' : live?.recording ? 'rec' : live?.live ? 'live' : live ? 'offline' : 'wait'
          return (
            <div key={s.id} className={'streamer ' + (s.enabled ? '' : 'disabled')}>
              <span className={'dot ' + state} />
              <div><b>{s.name}</b><small>{s.url}</small></div>
              <span className="state">{{ off: 'monitor off', rec: 'recording', live: 'live', offline: 'offline', wait: 'checking…' }[state]}</span>
              <select className="game" value={s.game || ''} title="Game of this streamer" onChange={e => api.setStreamerGame(s.id, e.target.value || null).then(refresh)}>
                <option value="">Game: general</option>
                {GAMES.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
              </select>
              <label className="switch"><input type="checkbox" checked={!!s.enabled} onChange={e => api.toggleStreamer(s.id, e.target.checked).then(refresh)} /><i /></label>
              {del === s.id
                ? <span className="confirm"><small>Remove?</small>
                    <button className="danger xs" onClick={() => { setDel(null); api.removeStreamer(s.id).then(refresh) }}>Remove</button>
                    <button className="ghost xs" onClick={() => setDel(null)}>No</button></span>
                : <button className="x" title="Remove" onClick={() => setDel(s.id)}>×</button>}
            </div>
          )
        })}
      </div>
      <div className="row add">
        <input placeholder="Channel link (twitch.tv/…, kick.com/…, youtube.com/@…/live)" value={url} onChange={e => setUrl(e.target.value)} onKeyDown={e => e.key === 'Enter' && add()} />
        <input className="short" placeholder="Name" value={name} onChange={e => setName(e.target.value)} />
        <button className="ghost" disabled={!url.trim() || busy === 'add'} onClick={add}>{busy === 'add' ? 'Adding…' : 'Add'}</button>
      </div>
      {running && <p className="hint">Changes to the list apply from the next start.</p>}
    </div>
  )
}

// ------------------------------------------------------------ Attività

function LogPage({ st, refresh }) {
  const [debug, setDebug] = useState(false)
  const [only, setOnly] = useState('all')
  const errors = st.log.filter(l => l.level === 'error')
  const rows = st.log.filter(l => (only === 'errors' ? l.level === 'error' : debug || l.level !== 'debug')).slice().reverse()
  const failed = Object.values(st.jobs).filter(j => DONE_JOB.includes(j.stage))
  const running = Object.values(st.jobs).filter(j => !DONE_JOB.includes(j.stage))
  const vods = Object.values(st.vods).filter(v => !FINAL.includes(v.stage))
  const runs = st.runs || {}
  const runFor = (kind) => Object.entries(runs).filter(([, r]) => r.kind === kind)
  return (
    <>
      <header className="head"><div><h1>Activity</h1><p>What the engine is doing, in real time. Errors stay visible until you hide them.</p></div>
        <label className="check"><input type="checkbox" checked={debug} onChange={e => setDebug(e.target.checked)} /> technical details</label></header>
      <HealthBanner />
      {(running.length > 0 || failed.length > 0 || vods.length > 0 || st.thinking || st.discovering) && (
        <div className="jobcards">
          {vods.map(v => (
            <div key={v.src} className="jobcard wide"><span className="spin" />
              <div><b>Analysis · {v.streamer}</b><small>{STAGES[v.stage] || v.stage} · total {overall(v, st)}%{v.started ? ` · for ${fmtT(Date.now() / 1000 - v.started)}` : ''}</small>
                <Skipped list={v.skipped} v={v} /></div>
              {canCancel(st, v.run) && <CancelBtn st={st} run={v.run} refresh={refresh} small />}
            </div>
          ))}
          {st.thinking && (
            <div className="jobcard"><span className="spin" />
              <div><b>Director</b><small>{st.thinkingSince ? `for ${fmtT(Date.now() / 1000 - st.thinkingSince)}` : 'starting'}{directorEta(st) ? ` · estimate ${fmtT(directorEta(st))}` : ''}</small></div>
              {canCancel(st, st.thinkingRun) && <CancelBtn st={st} run={st.thinkingRun} refresh={refresh} small />}
            </div>
          )}
          {runFor('discover').map(([id, r]) => (
            <div key={id} className="jobcard"><span className="spin" />
              <div><b>Search for finished streams</b><small>for {fmtT(Date.now() / 1000 - r.started)}</small></div>
              <CancelBtn st={st} run={id} refresh={refresh} small />
            </div>
          ))}
          {running.map(j => (
            <div key={j.id} className="jobcard"><span className="spin" /><div><b>{j.streamer || j.id}</b><small>{jobStage(j.stage)}{j.started ? ` · for ${fmtT(Date.now() / 1000 - j.started)}` : ''}</small></div>
              {canCancel(st, j.run) && <CancelBtn st={st} run={j.run} refresh={refresh} small />}</div>
          ))}
          {failed.map(j => (
            <div key={j.id} className={'jobcard ' + (j.stage === 'errore' ? 'err' : 'off')}>{j.stage === 'errore' ? <span className="ico-err">!</span> : <span className="ico-off">–</span>}
              <div><b>{j.streamer || j.id}</b><small>{j.stage === 'errore' ? j.error || 'errore' : 'Cancelled'}</small></div>
              <button className="x sm" title="Hide" onClick={() => api.dismissJob(j.id).then(refresh)}>×</button></div>
          ))}
        </div>
      )}
      <div className="tabs">
        <button className={only === 'all' ? 'on' : ''} onClick={() => setOnly('all')}>All</button>
        <button className={only === 'errors' ? 'on' : ''} onClick={() => setOnly('errors')}>Errors <small>{errors.length}</small></button>
      </div>
      <div className="panel log">
        {rows.length === 0 && <p className="hint" style={{ margin: 0 }}>{only === 'errors' ? 'No errors. All good.' : 'Nothing yet: when the engine works, you see every step here.'}</p>}
        {rows.map((l, i) => (
          <div key={i} className={'line ' + l.level}>
            <time>{new Date(l.ts * 1000).toLocaleTimeString('en-GB')}</time>
            {l.level === 'error' && <em>ERROR</em>}{l.level === 'warning' && <em>WARNING</em>}
            <span>{l.msg}</span>
          </div>
        ))}
      </div>
    </>
  )
}

// ------------------------------------------------------------ Impostazioni

// Telegram: un bot creato dall'utente con @BotFather; l'app gli fa mandare sul telefono i video con punteggio virale oltre la soglia
function TelegramPanel({ s, set }) {
  const [busy, setBusy] = useState('')
  const [msg, setMsg] = useState(null)
  const token = (s.telegram_token || '').trim()
  const run = async (what, fn) => {
    setBusy(what); setMsg(null)
    try { const r = await fn(); if (r && r.ok === false) setMsg({ err: true, text: r.error }); return r }
    catch (e) { setMsg({ err: true, text: e.message }) } finally { setBusy('') }
  }
  const findChat = () => run('chat', async () => {
    const r = await api.telegramFindChat(token)
    if (r.ok) { set('telegram_chat_id', r.id); set('telegram_chat_name', r.name); setMsg({ text: `Chat found: ${r.name}. Press Save.` }) }
    return r
  })
  const test = () => run('test', async () => {
    const r = await api.telegramTest(token, s.telegram_chat_id)
    if (r.ok) setMsg({ text: 'Test message sent: check Telegram.' })
    return r
  })
  const sendOld = () => run('old', async () => {
    await api.saveSettings({ telegram_on: s.telegram_on, telegram_token: s.telegram_token, telegram_chat_id: s.telegram_chat_id, telegram_min_score: s.telegram_min_score })
    const r = await api.telegramSendExisting()
    if (r.ok) setMsg({ text: r.queued ? `${r.queued} videos being sent.` : 'No videos to send above the threshold (or already sent).' })
    return r
  })
  return (
    <div className="panel form">
      <h3>Telegram</h3>
      <Field label="Send the videos to Telegram" hint={`Every new video with a viral score above ${s.telegram_min_score ?? 70}/100 arrives in your chat with the bot. Each video arrives only once.`}>
        <label className="switch"><input type="checkbox" checked={!!s.telegram_on}
          onChange={e => { set('telegram_on', e.target.checked); if (e.target.checked && !s.telegram_since) set('telegram_since', Date.now() / 1000) }} /><i /></label>
      </Field>
      <Field label="Bot token" hint="On Telegram open @BotFather, write /newbot and follow the steps: at the end it gives you the token. Paste it here.">
        <input type="password" value={s.telegram_token || ''} onChange={e => set('telegram_token', e.target.value)} />
      </Field>
      <Field label="Chat" hint="Open your bot on Telegram and send it any message (e.g. /start), then press Find chat.">
        <div>
          <div className="row">
            <button className="ghost" disabled={!token || !!busy} onClick={findChat}>{busy === 'chat' ? 'Searching…' : 'Find chat'}</button>
            <button className="ghost" disabled={!token || !s.telegram_chat_id || !!busy} onClick={test}>{busy === 'test' ? 'Sending…' : 'Test'}</button>
            {s.telegram_chat_id && <small>{s.telegram_chat_name || s.telegram_chat_id}</small>}
          </div>
        </div>
      </Field>
      <Field label="Minimum score (0-100)" hint="Videos with a viral score above this number are sent.">
        <input type="number" min="0" max="99" value={s.telegram_min_score ?? 70} onChange={e => set('telegram_min_score', +e.target.value)} />
      </Field>
      <Field label="Videos already made" hint="When you turn it on, only new videos are sent. This also sends the ones already made above the threshold.">
        <button className="ghost" disabled={!s.telegram_on || !token || !s.telegram_chat_id || !!busy} onClick={sendOld}>{busy === 'old' ? 'Queueing…' : 'Send the existing ones too'}</button>
      </Field>
      {msg && <div className={`msg${msg.err ? ' err' : ''}`}>{msg.text}</div>}
    </div>
  )
}

function SettingsPage({ st, refresh }) {
  const [s, setS] = useState(st.settings)
  const [saved, setSaved] = useState(false)
  const [saving, setSaving] = useState(false)
  const [accounts, setAccounts] = useState(null)
  const [accErr, setAccErr] = useState('')
  const set = (k, v) => { setS(x => ({ ...x, [k]: v })); setSaved(false) }
  const setPf = (k, v) => set('postforme', { ...s.postforme, [k]: v })
  // salva solo cio' che e' cambiato in questa pagina: una scena salvata intanto dall'editor Scena non viene sovrascritta
  const init = useRef(st.settings)
  const save = async () => {
    setSaving(true)
    try {
      const patch = Object.fromEntries(Object.entries(s).filter(([k, v]) => JSON.stringify(v) !== JSON.stringify(init.current?.[k])))
      if ('layout' in patch && patch.layout === 'scene' && !('scene' in patch)) patch.scene = st.settings.scene ?? s.scene
      if (Object.keys(patch).length) await api.saveSettings(patch)
      init.current = s; setSaved(true)
    } finally { setSaving(false); refresh() }
  }
  const [loading, setLoading] = useState('')
  const loadAccounts = async () => {
    setAccErr(''); setLoading('acc'); await api.saveSettings({ postforme: s.postforme })
    const r = await api.accounts()
    setLoading('')
    if (r.ok) setAccounts(r.ev?.accounts || []); else setAccErr(r.error)
  }
  const ids = s.postforme.social_account_ids || []
  const el = s.elevenlabs || { api_key: '', voice_id: '', model: 'eleven_multilingual_v2' }
  const setEl = (k, v) => set('elevenlabs', { ...el, [k]: v })
  const [voices, setVoices] = useState(null)
  const [vErr, setVErr] = useState('')
  const loadVoices = async () => {
    setVErr(''); setLoading('voices'); await api.saveSettings({ elevenlabs: el })
    const r = await api.voices()
    setLoading('')
    if (r.ok) setVoices(r.ev?.voices || []); else setVErr(r.error)
  }
  const cur = voices?.find(v => v.id === el.voice_id)
  return (
    <>
      <header className="head sticky"><div><h1>Settings</h1><p>Saved in the app's local database.</p></div>
        <button className="primary" disabled={saving} onClick={save}>{saving ? 'Saving…' : saved ? 'Saved ✓' : 'Save'}</button></header>
      <HealthBanner />

      <div className="panel form">
        <h3>Publishing (Post for Me)</h3>
        <Field label="API key" hint="From app.postforme.dev → API Keys. About $10/month for 1000 posts.">
          <input type="password" value={s.postforme.api_key} onChange={e => setPf('api_key', e.target.value)} />
        </Field>
        <Field label="Social accounts" hint="Where to publish when you press Approve.">
          <div>
            <button className="ghost" disabled={!!loading || !s.postforme.api_key} title={s.postforme.api_key ? '' : 'Enter the API key first'} onClick={loadAccounts}>{loading === 'acc' ? 'Loading…' : 'Load connected accounts'}</button>
            {accounts && accounts.length === 0 && <small>No accounts connected on Post for Me.</small>}
            {accErr && <div className="msg err">{accErr}</div>}
            {accounts && accounts.map(a => (
              <label key={a.id} className="check"><input type="checkbox" checked={ids.includes(a.id)}
                onChange={e => setPf('social_account_ids', e.target.checked ? [...ids, a.id] : ids.filter(x => x !== a.id))} /> {a.platform} · {a.username}</label>
            ))}
            {!accounts && ids.length > 0 && <small>{ids.length} accounts chosen</small>}
          </div>
        </Field>
      </div>

      <TelegramPanel s={s} set={set} />

      <div className="panel form">
        <h3>Narrator voice (ElevenLabs)</h3>
        <Field label="API key" hint="From elevenlabs.io → Developers → API Keys. If it is missing, or ElevenLabs does not answer, the free Kokoro voice is used.">
          <input type="password" value={el.api_key} onChange={e => setEl('api_key', e.target.value)} />
        </Field>
        <Field label="Voice" hint="Choose a voice from your ElevenLabs library (cloned ones too). Pick a multilingual one if your streams are not in English.">
          <div>
            <div className="row">
              <button className="ghost" disabled={!el.api_key || !!loading} onClick={loadVoices}>{loading === 'voices' ? 'Loading…' : 'Load my voices'}</button>
              {!voices && el.voice_id && <small>chosen: {el.voice_name || el.voice_id}</small>}
            </div>
            {vErr && <div className="msg err">{vErr}</div>}
            {voices && <select value={el.voice_id} onChange={e => { const v = voices.find(x => x.id === e.target.value); set('elevenlabs', { ...el, voice_id: e.target.value, voice_name: v?.name || '' }) }}>
              <option value="">— choose —</option>
              {voices.map(v => <option key={v.id} value={v.id}>{v.name}{v.labels?.gender ? ` · ${v.labels.gender}` : ''}{v.labels?.accent ? ` · ${v.labels.accent}` : ''}</option>)}
            </select>}
            {cur?.preview && <audio key={cur.id} src={cur.preview} controls style={{ marginTop: 8, width: '100%' }} />}
          </div>
        </Field>
        <Field label="Model" hint="Multilingual v2: the most natural. v3: more expressive. Flash: faster and cheaper.">
          <select value={el.model} onChange={e => setEl('model', e.target.value)}>
            <option value="eleven_multilingual_v2">Multilingual v2</option><option value="eleven_v3">Eleven v3</option><option value="eleven_flash_v2_5">Flash v2.5</option>
          </select>
        </Field>
      </div>

      <div className="panel form">
        <h3>Editing</h3>
        <Field label="Claude model" hint="Opus chooses better, Sonnet is faster.">
          <select value={s.claude_model} onChange={e => set('claude_model', e.target.value)}><option value="opus">Opus</option><option value="sonnet">Sonnet</option></select>
        </Field>
        <Field label="Language of titles, posts and voice" hint="Automatic: the same language spoken in the stream.">
          <select value={s.content_language} onChange={e => set('content_language', e.target.value)}>
            <option value="auto">Automatic (stream language)</option>
            {['Italian', 'English', 'Spanish', 'French', 'Portuguese', 'German', 'Japanese'].map(l => <option key={l} value={l}>{{ Italian: 'Italian', English: 'English', Spanish: 'Spanish', French: 'French', Portuguese: 'Portuguese', German: 'German', Japanese: 'Japanese' }[l]}</option>)}
          </select>
        </Field>
        <Field label="Game" hint="Which game is in the streams: it changes how Claude reads the moments. Automatic works it out by itself; each streamer can have their own (in Sources).">
          <select value={s.game || 'auto'} onChange={e => set('game', e.target.value)}>
            {GAMES.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
          </select>
        </Field>
        <Field label="Game / label" hint="The game name used in titles, posts and hashtags. On roleplay servers leave GTA RP: #gta6 is used only if you write GTA 6.">
          <input value={s.game_label ?? 'GTA RP'} onChange={e => set('game_label', e.target.value)} placeholder="GTA RP" />
        </Field>
        <Field label="Credit the streamer" hint="Adds “Credit: @streamer” to the post text and a small line on the video for the first 2 seconds.">
          <label className="switch"><input type="checkbox" checked={s.credit !== false} onChange={e => set('credit', e.target.checked)} /><i /></label>
        </Field>
        <Field label="Narrator voice" hint="Comments on the hook and closes the video: it makes the clip original content (YouTube penalises clips that are only cut). “My voice” uses your cloned voice (local, free); if it is not available it switches to the male voice.">
          <select value={s.voice} onChange={e => set('voice', e.target.value)}>
            <option value="clone">My voice</option><option value="male">Male</option><option value="female">Female</option><option value="off">None</option>
          </select>
        </Field>
        <Field label="How much the narrator talks" hint="Only at the start: a short hook, then the streamers talk (in rankings it only says 'Number 3…').">
          <select value={s.narration || 'intro'} onChange={e => set('narration', e.target.value)}>
            <option value="intro">Only at the start (recommended)</option><option value="full">Also on every part and at the end</option>
          </select>
        </Field>
        <Field label="Voice/effects volume" hint="Light: narrator and effects stay below the streamer's voice, which is always clear. Normal: more present.">
          <select value={s.mix || 'leggero'} onChange={e => set('mix', e.target.value)}>
            <option value="leggero">Light (recommended)</option><option value="normale">Normal</option>
          </select>
        </Field>
        <Field label="Meme sound effects" hint="Whooshes on cuts, pops on text and more, chosen by Claude for the right moments. The catalog starts empty: add your own sounds with scripts/build_sfx.py.">
          <label className="switch"><input type="checkbox" checked={s.sfx !== false} onChange={e => set('sfx', e.target.checked)} /><i /></label>
        </Field>
        <Field label="Edit review" hint="After the render Claude watches the finished video and finds up to 3 problems; if one can be fixed automatically (the ending, a zoom, one effect too many) it re-edits once. It costs one more call for each video.">
          <label className="switch"><input type="checkbox" checked={s.critic !== false} onChange={e => set('critic', e.target.checked)} /><i /></label>
        </Field>
        <Field label="Memes" hint="Claude can use a meme from your library (below) as a reaction cutaway, only when it adds something. You can also turn it off video by video.">
          <label className="switch"><input type="checkbox" checked={s.memes !== false} onChange={e => set('memes', e.target.checked)} /><i /></label>
        </Field>
        <Field label="Background music" hint="A quiet track under narrated videos (not in the reaction style).">
          <select value={s.music || 'auto'} onChange={e => set('music', e.target.value)}><option value="auto">Yes</option><option value="off">No</option></select>
        </Field>
        <Field label="Automatic creation" hint="After you add streams, it makes the ideas with at least this rating right away (the others stay in Ideas).">
          <div className="row"><input type="number" min="7" max="10" value={s.auto_make_score} onChange={e => set('auto_make_score', +e.target.value)} />
            <small>max</small><input type="number" min="0" max="10" value={s.auto_make_max} onChange={e => set('auto_make_max', +e.target.value)} /><small>videos</small></div>
        </Field>
        <Field label="Make the best idea every (hours)" hint="From time to time it picks the best suggested idea with a viral score of at least 70/100 and makes it. If it is worth less than 7 after editing, it is rejected. 0 = off.">
          <input type="number" min="0" max="48" value={s.auto_best_hours ?? 3} onChange={e => set('auto_best_hours', +e.target.value)} />
        </Field>
        <Field label="Time in the library (hours)" hint="A stream not used in any video for this long is deleted (0 = never).">
          <input type="number" min="0" value={s.library_ttl_hours} onChange={e => set('library_ttl_hours', +e.target.value)} />
        </Field>
        <Field label="Minimum rating" hint="Below this viral rating the video is rejected.">
          <input type="number" min="7" max="10" value={s.min_viral_score} onChange={e => set('min_viral_score', +e.target.value)} />
        </Field>
        <Field label="Vertical framing">
          <select value={s.layout} onChange={e => set('layout', e.target.value)}>
            <option value="auto">Auto (chooses Split or Cutout from the action)</option>
            <option value="split">Split: webcam above, gameplay below</option><option value="cutout">Cutout: full gameplay, streamer cut out on the left</option>
            <option value="scene" disabled={!(st.settings.scene || s.scene)}>Free: my scene{st.settings.scene || s.scene ? '' : ' (create it from a video: Edit › Framing › Free)'}</option>
          </select>
        </Field>
        <Field label="Transcription model" hint="small is fine; medium is more accurate but slower.">
          <select value={s.whisper_model} onChange={e => set('whisper_model', e.target.value)}>{['base', 'small', 'medium'].map(m => <option key={m}>{m}</option>)}</select>
        </Field>
        <Field label="whisper.cpp model (optional)" hint="Path to a ggml-*.bin file: transcribes long streams much faster.">
          <input value={s.whisper_cpp_model} onChange={e => set('whisper_cpp_model', e.target.value)} placeholder="~/models/ggml-small.bin" />
        </Field>
        <WhisperDownload />
      </div>

      <MemeLibrary on={s.memes !== false} />

      <div className="panel form">
        <h3>Automatic live clipping</h3>
        <Field label="Check every (minutes)"><input type="number" value={s.poll_minutes} onChange={e => set('poll_minutes', +e.target.value)} /></Field>
        <Field label="Recording blocks (minutes)"><input type="number" value={s.chunk_minutes} onChange={e => set('chunk_minutes', +e.target.value)} /></Field>
        <Field label="Seconds before the peak"><input type="number" value={s.pre_roll_seconds} onChange={e => set('pre_roll_seconds', +e.target.value)} /></Field>
        <Field label="Seconds after the peak"><input type="number" value={s.post_roll_seconds} onChange={e => set('post_roll_seconds', +e.target.value)} /></Field>
        <Field label="Sensitivity" hint="Lower = more candidates (more work for Claude).">
          <input type="number" step="0.5" value={s.score_threshold} onChange={e => set('score_threshold', +e.target.value)} />
        </Field>
        <Field label="Recording quality" hint="You need 1080p for sharp vertical videos: from 720p the 9:16 crop looks blurry.">
          <input value={s.quality} onChange={e => set('quality', e.target.value)} placeholder="1080p60,1080p,best" />
        </Field>
        <Field label="Video folder" hint={`Now: ${st.dataDir}`}>
          <button className="ghost" onClick={() => window.dispatchEvent(new CustomEvent('goto', { detail: 'storage' }))}>Change it in Storage…</button>
        </Field>
      </div>
    </>
  )
}

// ---------------------------------------------------------------- Spazio: quanto occupa, pulizia, cartella dei dati

const fmtGB = (b) => { b = +b || 0; return b >= 1024 ** 3 ? `${(b / 1024 ** 3).toFixed(1)} GB` : `${Math.round(b / 1024 ** 2)} MB` }
const CLEAN_ROWS = [
  ['junk', 'Unneeded files', 'Empty recording pieces, half-finished joins, temporary files. Always safe.'],
  ['rejected', 'Rejected videos', 'The videos you rejected, with their files.'],
  ['raw', 'Sources of old clips', (c) => `The source video of clips older than ${c?.days ?? 3} days: the finished video stays, but you can no longer change or re-edit it.`],
  ['library', 'Unused sources', (c) => `Streams in the library not used for ${c?.hours ?? 6} hours (after 24 hours they are deleted anyway).`],
  ['failed', 'Streams that cannot be recovered', 'Recordings that failed to enter the library several times.'],
  ['pending', 'Interrupted streams waiting', 'Recordings stopped halfway: they enter the library the next time automatic clipping starts. If you delete them they will not become videos.'],
]
const REC_STATE = { active: 'recording', pending: 'waiting', failed: 'recovery failed', fragment: 'empty piece', ingested: 'already in the library' }

function StoragePage({ st, refresh }) {
  const [busy, setBusy] = useState('')
  const [msg, setMsg] = useState(null)
  const [s, setS] = useState(st.settings)
  const [dirty, setDirty] = useState(false)
  const rep = st.storage
  const load = async () => {
    setBusy('report')
    const r = await api.storageReport()
    setBusy('')
    const cur = await api.state().catch(() => null)
    if (!r?.ok && !cur?.dataError) setMsg({ err: true, text: r?.error || 'Report failed' })
    else if (r?.ok) setMsg(m => (m?.err ? null : m))
    refresh()
  }
  useEffect(() => { load() }, [])
  const clean = async (what) => {
    setBusy(what); setMsg(null)
    const r = await api.storageClean(what)
    setBusy('')
    if (r?.ok) setMsg({ text: r.freed != null ? `Freed ${fmtGB(r.freed)}.` : 'Done.' })
    else if (!r?.cancelled) setMsg({ err: true, text: r?.error || 'Cleanup failed' })
    refresh()
  }
  const pick = async () => {
    setBusy('move'); setMsg(null)
    const r = await api.pickDataDir()
    setBusy('')
    if (r?.ok) { setMsg({ text: r.moved ? `Data moved to ${r.path}.` : `The app now uses ${r.path}.` }); load() }
    else if (!r?.cancelled) setMsg({ err: true, text: r?.error || 'Failed' })
    refresh()
  }
  const set = (k, v) => { setS(x => ({ ...x, [k]: v })); setDirty(true) }
  const saveRules = async () => {
    const keys = ['min_free_gb', 'critical_free_gb', 'auto_clean', 'auto_clean_raw', 'raw_keep_days', 'library_keep_hours', 'max_recordings']
    await api.saveSettings(Object.fromEntries(keys.map(k => [k, s[k]])))
    setDirty(false); refresh(); load()
  }
  const g = rep?.groups || {}
  const total = rep?.total || 0, free = rep?.free ?? null
  const used = total && free != null ? total - free : 0
  const pct = (b) => total ? Math.max(0, Math.min(100, b * 100 / total)) : 0
  const ours = (g.recordings || 0) + (g.library || 0) + (g.clips || 0) + (g.other || 0)
  const level = st.dataError ? 'critical' : rep?.critical ? 'critical' : rep?.low ? 'low' : 'ok'
  const mv = st.move
  return (
    <>
      <header className="head sticky"><div><h1>Storage</h1><p>Where videos, library and recordings are, and how much space they take.</p></div>
        <button className="ghost" disabled={!!busy} onClick={load}>{busy === 'report' ? <><span className="spin sm" /> Measuring…</> : 'Refresh'}</button></header>
      {st.dataError && <div className="health"><Icon d={I.alert} size={16} /><div><b>Data disk not connected</b><p>{st.dataError}</p></div></div>}
      {msg && <div className={'note ' + (msg.err ? 'err' : 'ok')}>{msg.text}</div>}

      <div className="panel disk">
        <div className="disk-top">
          <div><b className="big">{free != null ? fmtGB(free) : '—'}</b> <span className="mute">free{total ? ` su ${fmtGB(total)}` : ''}</span></div>
          <span className={'chip ' + level}>{level === 'ok' ? 'Space is fine' : level === 'low' ? 'Almost full: recordings paused' : 'Full: recordings stopped'}</span>
        </div>
        <div className="diskbar" title={`Used ${fmtGB(used)}`}>
          <i className="rec" style={{ width: pct(g.recordings || 0) + '%' }} />
          <i className="lib" style={{ width: pct(g.library || 0) + '%' }} />
          <i className="clp" style={{ width: pct(g.clips || 0) + '%' }} />
          <i className="oth" style={{ width: pct(Math.max(0, used - ours)) + '%' }} />
          {rep && <s style={{ left: pct(total - (rep.min_free || 0)) + '%' }} title={`Threshold: ${fmtGB(rep.min_free)} free`} />}
        </div>
        <div className="legend">
          <span><i className="rec" />Stream recordings <b>{fmtGB(g.recordings)}</b></span>
          <span><i className="lib" />Library <b>{fmtGB(g.library)}</b></span>
          <span><i className="clp" />Videos <b>{fmtGB(g.clips)}</b>{g.clips_raw ? <small> (sources {fmtGB(g.clips_raw)})</small> : null}</span>
          <span><i className="oth" />Rest of the disk <b>{fmtGB(Math.max(0, used - ours))}</b></span>
        </div>
      </div>

      <div className="panel">
        <h3>Free up space</h3>
        <div className="cleanlist">
          {CLEAN_ROWS.map(([k, label, text]) => {
            const c = rep?.cats?.[k] || { bytes: 0, count: 0 }
            return (
              <div key={k} className="cleanrow">
                <div><b>{label}</b><small>{typeof text === 'function' ? text(c) : text}</small></div>
                <span className="size">{rep ? fmtGB(c.bytes) : '…'}<small>{c.count ? `${c.count} element${c.count === 1 ? 'o' : 'i'}` : ''}</small></span>
                <button className={k === 'junk' ? 'primary' : 'ghost'} disabled={!!busy || !c.count || !!st.dataError} onClick={() => clean(k)}>
                  {busy === k ? <><span className="spin sm" /> Deleting…</> : 'Delete'}</button>
              </div>
            )
          })}
        </div>
        {rep?.recordings?.length > 0 && (
          <details className="recs"><summary>Stream recordings ({rep.recordings.length})</summary>
            <table><tbody>{rep.recordings.slice().sort((a, b) => b.size - a.size).map(r => (
              <tr key={r.streamer + r.name}><td>{r.streamer}</td><td className="mute">{r.name}</td><td>{REC_STATE[r.state] || r.state}</td><td className="num">{fmtGB(r.size)}</td></tr>
            ))}</tbody></table>
          </details>
        )}
      </div>

      <div className="panel form">
        <h3>Data folder</h3>
        <Field label="Now" hint={st.dataDir}>
          <div className="row">
            <button className="ghost" disabled={!!st.dataError} onClick={() => api.openData()}>Show in folder</button>
            <button className="primary" disabled={!!busy || mv?.running} onClick={pick}>{busy === 'move' || mv?.running ? <><span className="spin sm" /> Moving…</> : 'Change folder…'}</button>
          </div>
        </Field>
        <p className="mute small">Choose a folder on an external SSD to keep videos, library and recordings there: the app moves everything (video paths too) and then works from there. The SSD must stay connected while automatic clipping records; if you unplug it, the app stops and tells you instead of filling the internal disk.</p>
        {mv?.running && (
          <div className="moving">
            <div className="bar"><i style={{ width: (mv.progress || 0) + '%' }} /></div>
            <small>{mv.stage === 'copy' ? `Copying ${mv.progress || 0}% (${fmtGB(mv.done)} of ${fmtGB(mv.total)})` : mv.stage === 'cleanup' ? 'Removing the files from the old folder…' : mv.stage === 'paths' ? 'Updating the paths…' : 'Preparing…'}</small>
          </div>
        )}
        {mv?.error && <p className="err small">Move failed: {mv.error}. The data stayed in the previous folder.</p>}
      </div>

      <div className="panel form">
        <h3>Automatic rules <button className="primary sm" disabled={!dirty} onClick={saveRules}>{dirty ? 'Save' : 'Saved'}</button></h3>
        <Field label="Minimum free space (GB)" hint="Below this threshold no new recordings, stream downloads or edits start. A 1080p60 stream takes about 3–5 GB an hour.">
          <input type="number" min="2" max="500" value={s.min_free_gb} onChange={e => set('min_free_gb', +e.target.value)} />
        </Field>
        <Field label="Critical space (GB)" hint="Below this threshold running recordings stop (the recorded pieces stay and are recovered later).">
          <input type="number" min="1" max="100" value={s.critical_free_gb} onChange={e => set('critical_free_gb', +e.target.value)} />
        </Field>
        <Field label="Automatic cleanup" hint="When space drops below the threshold the program does not stop: it removes by itself, in this order, unneeded files, unused streams in the library (never those of a suggested idea) and the source videos of the oldest clips (the finished video stays, but that clip can no longer be re-edited).">
          <label className="switch"><input type="checkbox" checked={s.auto_clean !== false} onChange={e => set('auto_clean', e.target.checked)} /><i /></label>
        </Field>
        <Field label="Keep clip sources (days)" hint="The editor needs them to re-edit a video.">
          <input type="number" min="0" max="365" value={s.raw_keep_days} onChange={e => set('raw_keep_days', +e.target.value)} />
        </Field>
        <Field label="Sources unused for (hours)" hint="For the «Unused sources» button above.">
          <input type="number" min="0" max="168" value={s.library_keep_hours} onChange={e => set('library_keep_hours', +e.target.value)} />
        </Field>
        <Field label="Recordings at the same time" hint="How many streams to record together at most (0 = all). Each 1080p60 stream writes about 1 MB per second.">
          <input type="number" min="0" max="20" value={s.max_recordings} onChange={e => set('max_recordings', +e.target.value)} />
        </Field>
      </div>
    </>
  )
}

// meme della libreria (<data>/memes): li sceglie l'utente, Claude li etichetta all'import
function MemeLibrary({ on }) {
  const [list, setList] = useState(null)
  const [busy, setBusy] = useState(false)
  const [msg, setMsg] = useState(null)
  const load = () => api.listMemes().then(r => { if (r?.ok) setList(r.memes); else { setList([]); setMsg({ ok: false, t: r?.error || 'The memes could not be read.' }) } })
  useEffect(() => { load() }, [])
  const add = async () => {
    setBusy(true); setMsg(null)
    const r = await api.addMemes()
    setBusy(false)
    if (r?.cancelled) return
    if (r?.memes) setList(r.memes)
    const errs = r?.errors || []
    if (r?.added) setMsg({ ok: !errs.length, t: `${r.added === 1 ? '1 meme added' : `Added ${r.added} meme`}${errs.length ? `. Not added: ${errs.join('; ')}` : '.'}` })
    else setMsg({ ok: false, t: errs.join('\n') || r?.error || 'No memes added.' })
  }
  const remove = async (id) => {
    const r = await api.removeMeme(id)
    if (r?.ok) setList(r.memes)
    else if (!r?.cancelled) setMsg({ ok: false, t: r?.error || 'The meme could not be deleted.' })
  }
  return (
    <div className="panel">
      <h3>Memes <button className="ghost sm" disabled={busy} onClick={add}>{busy ? <><span className="spin sm" /> Adding and tagging…</> : 'Add memes'}</button></h3>
      <p className="hint">Short videos (10 seconds at most) that you download yourself. They are copied to the memes folder and Claude tags them (emotion, text, useful length) with a short call. Use only clips you are allowed to use.{on ? '' : ' Memes are off now: Claude does not use them until you turn on the switch above.'}</p>
      <div className="msg warnbox">Scenes from films and TV series can trigger YouTube's Content ID (claims or blocked videos). You choose what to import: short memes and reactions without protected music are safer.</div>
      {msg && <div className={'msg ' + (msg.ok ? 'ok' : 'err')}>{msg.t}</div>}
      {list === null ? <div className="skel" style={{ height: 120, marginTop: 12 }} />
        : !list.length ? <p className="hint">No memes yet: press “Add memes”.</p>
          : <div className="meme-grid">
            {list.map(m => <div key={m.id} className="meme-card">
              {m.path ? <video src={api.fileUrl(m.path)} muted loop playsInline preload="metadata"
                onMouseEnter={e => e.currentTarget.play().catch(() => {})} onMouseLeave={e => { e.currentTarget.pause(); e.currentTarget.currentTime = 0 }} />
                : <div className="meme-missing">missing file</div>}
              <div className="meme-body">
                <div className="row between"><b title={m.id}>{m.id}</b>{m.durata_utile != null && <small>{m.durata_utile.toFixed(1)} s</small>}</div>
                {m.emozione && <small className="meme-emo">{m.emozione}</small>}
                {m.testo && <small className="meme-txt">“{m.testo}”</small>}
                <div className="meme-tags">{m.tags.map(t => <span key={t}>{t}</span>)}</div>
                <button className="danger xs" onClick={() => remove(m.id)}>Delete</button>
              </div>
            </div>)}
          </div>}
    </div>
  )
}

function WhisperDownload() {
  const [msg, setMsg] = useState('')
  const [busy, setBusy] = useState(false)
  const go = async () => {
    setBusy(true); setMsg('Download in progress (see Activity)…')
    const r = await api.downloadWhisperModel()
    setBusy(false)
    setMsg(r?.ok ? (r.already ? 'The model is already there.' : 'Model ready: it will be used from the next transcription.') : (r?.error === 'annullato' ? '' : `Failed: ${r?.error || 'errore'}`))
  }
  return (
    <Field label="Fast transcription" hint={msg || 'Download the whisper.cpp large-v3-turbo model (about 550 MB, only once): long streams are transcribed much faster. whisper-cli must be installed.'}>
      <button className="ghost" disabled={busy} onClick={go}>Download the fast transcription model</button>
    </Field>
  )
}

function Field({ label, hint, children }) {
  return <div className="field"><div><b>{label}</b>{hint && <small>{hint}</small>}</div><div>{children}</div></div>
}

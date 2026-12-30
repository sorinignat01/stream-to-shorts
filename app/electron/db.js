// Database SQLite (node:sqlite, integrato in Electron: nessun modulo nativo da ricompilare).
const { DatabaseSync } = require('node:sqlite')
const path = require('path')

const DEFAULTS = {
  poll_minutes: 2,
  quality: '1080p60,1080p,best',
  chunk_minutes: 10,
  delete_old_chunks: true,
  pre_roll_seconds: 40,
  post_roll_seconds: 25,
  min_gap_seconds: 90,
  max_clips_per_chunk: 3,
  score_threshold: 4.0,
  chat_lag_seconds: 5,
  chat_keywords: ['LUL', 'LMAO', 'KEKW', 'OMEGALUL', 'ICANT', 'LOL', 'HAHA', 'XD', '😂', '🤣', '💀', 'W', 'POG', 'CLIP', 'CLIP IT', 'NO WAY', 'WTF', 'OMG'],
  weights: { audio: 1.0, chat: 1.2, keywords: 1.0 },
  claude_model: 'opus',
  content_language: 'auto',
  voice: 'clone',
  auto_vods: true,
  auto_vod_hours: 24,
  auto_vod_max_hours: 3,
  auto_vod_max: 3,
  auto_vod_keywords: [],
  voice_speed: 1.12,
  auto_ranking: true,
  min_viral_score: 7,
  whisper_model: 'small',
  whisper_cpp_model: '',
  transcribe_language: '',
  layout: 'auto',
  scene: null,        // scena Libera predefinita (editor stile OBS): usata quando layout = 'scene'
  sfx: true,
  // critica del montaggio dopo il render (engine/review.py, una chiamata Claude in piu' e al massimo un rimontaggio)
  critic: true,
  // Telegram (bot di BotFather): manda sul telefono i video con punteggio virale oltre la soglia (0-100)
  telegram_on: false,
  telegram_token: '',
  telegram_chat_id: '',
  telegram_chat_name: '',
  telegram_min_score: 70,
  telegram_since: 0,
  // meme importati dall'utente (cartella <data>/memes) come stacchi di reazione
  memes: true,
  narration: 'intro',
  music: 'auto',
  mix: 'leggero',
  game: 'auto',
  game_label: 'GTA RP',
  credit: true,
  library_ttl_hours: 24,
  max_ideas_per_run: 8,
  auto_make_score: 8,
  auto_make_max: 3,
  // ogni tot ore crea da sola la migliore idea proposta con punteggio virale almeno auto_best_min (0 ore = spento)
  auto_best_hours: 3,
  auto_best_min: 70,
  auto_best_last: 0,
  postforme: { api_key: '', social_account_ids: [], caption: '' },
  elevenlabs: { api_key: '', voice_id: '', voice_name: '', model: 'eleven_multilingual_v2' },
  data_dir: '',
  // spazio su disco (engine/storage.py): sotto min_free_gb niente nuove registrazioni o download e pulizia dei file
  // inutili; sotto critical_free_gb le registrazioni si fermano (i blocchi restano e si recuperano dopo)
  min_free_gb: 20,
  critical_free_gb: 5,
  auto_clean: true,
  auto_clean_raw: false,
  raw_keep_days: 3,
  library_keep_hours: 6,
  max_recordings: 0,
  monitor_on: false,
}

class Store {
  constructor(file) {
    this.db = new DatabaseSync(file)
    this.db.exec(`
      PRAGMA journal_mode = WAL;
      CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT);
      CREATE TABLE IF NOT EXISTS streamers (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, url TEXT NOT NULL, enabled INTEGER DEFAULT 1);
      CREATE TABLE IF NOT EXISTS clips (
        id TEXT PRIMARY KEY, streamer TEXT, dir TEXT, file TEXT, thumb TEXT, title TEXT, caption TEXT,
        score INTEGER, why TEXT, duration REAL, layout TEXT, source TEXT, peak REAL,
        status TEXT DEFAULT 'review', created REAL, published TEXT);
    `)
    // colonne aggiunte dopo la prima versione
    for (const col of ['kind TEXT', 'language TEXT']) {
      try { this.db.exec(`ALTER TABLE clips ADD COLUMN ${col}`) } catch {}
    }
    // gioco per streamer (facoltativo: NULL = vale l'impostazione generale "game")
    try { this.db.exec('ALTER TABLE streamers ADD COLUMN game TEXT') } catch {}
    // una volta sola: chi aveva ancora la vecchia qualita' predefinita (720p) passa a 1080p, serve per verticali nitidi
    try {
      const r = this.db.prepare('SELECT value FROM settings WHERE key = ?').get('quality')
      if (r && JSON.parse(r.value) === '720p60,720p,480p,best')
        this.db.prepare('UPDATE settings SET value = ? WHERE key = ?').run(JSON.stringify(DEFAULTS.quality), 'quality')
    } catch {}
  }

  settings() {
    const out = structuredClone(DEFAULTS)
    for (const r of this.db.prepare('SELECT key, value FROM settings').all()) out[r.key] = JSON.parse(r.value)
    return out
  }

  saveSettings(patch) {
    const st = this.db.prepare('INSERT INTO settings (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value')
    for (const [k, v] of Object.entries(patch)) st.run(k, JSON.stringify(v))
    return this.settings()
  }

  streamers() { return this.db.prepare('SELECT * FROM streamers ORDER BY name').all() }
  addStreamer(name, url) { this.db.prepare('INSERT INTO streamers (name, url) VALUES (?, ?)').run(name, url); return this.streamers() }
  removeStreamer(id) { this.db.prepare('DELETE FROM streamers WHERE id = ?').run(id); return this.streamers() }
  toggleStreamer(id, enabled) { this.db.prepare('UPDATE streamers SET enabled = ? WHERE id = ?').run(enabled ? 1 : 0, id); return this.streamers() }
  setStreamerGame(id, game) { this.db.prepare('UPDATE streamers SET game = ? WHERE id = ?').run(game || null, id); return this.streamers() }

  clips() { return this.db.prepare('SELECT * FROM clips ORDER BY created DESC').all() }

  upsertClip(c) {
    this.db.prepare(`INSERT INTO clips (id, streamer, dir, file, thumb, title, caption, score, why, duration, layout, source, peak, created, kind, language)
      VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
      ON CONFLICT(id) DO UPDATE SET file=excluded.file, thumb=excluded.thumb, title=excluded.title,
        duration=excluded.duration, layout=excluded.layout, language=excluded.language`)
      .run(c.id, c.streamer, c.dir, c.file, c.thumb, c.plan.title, c.plan.caption, c.plan.viral_score, c.plan.why,
        c.duration, c.layout, c.source || '', c.peak || 0, c.created || Date.now() / 1000, c.kind || 'clip', c.language || '')
  }

  deleteClips(ids) {
    const st = this.db.prepare('DELETE FROM clips WHERE id = ?')
    for (const id of ids) st.run(id)
  }

  // dopo lo spostamento della cartella dei dati: i percorsi delle clip puntano alla cartella nuova
  rewriteClipPaths(oldRoot, newRoot) {
    const under = (p) => typeof p === 'string' && (p === oldRoot || p.startsWith(oldRoot + path.sep))
    let n = 0
    for (const c of this.clips()) {
      const patch = {}
      for (const k of ['dir', 'file', 'thumb', 'source']) if (under(c[k])) patch[k] = newRoot + c[k].slice(oldRoot.length)
      if (Object.keys(patch).length) { this.updateClip(c.id, patch); n++ }
    }
    return n
  }

  updateClip(id, patch) {
    const keys = Object.keys(patch)
    if (!keys.length) return
    this.db.prepare(`UPDATE clips SET ${keys.map(k => `${k} = ?`).join(', ')} WHERE id = ?`).run(...keys.map(k => patch[k]), id)
  }
}

module.exports = { Store, DEFAULTS }

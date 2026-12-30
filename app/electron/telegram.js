// Telegram: manda sul telefono i video con punteggio virale sopra la soglia (bot di BotFather, API ufficiale dei bot).
// Niente MCP: chiamate HTTPS dirette a api.telegram.org con il token che l'utente incolla nelle Impostazioni.
// I video gia' mandati si ricordano in <userData>/telegram-sent.json (un video non arriva mai due volte).
const fs = require('fs')
const path = require('path')

const API = 'https://api.telegram.org'
const MAX_BYTES = 49 * 1024 * 1024        // limite dei bot per i file: 50 MB (oltre si ricomprime al massimo che ci sta)

function createTelegram({ userData, settings, clipFile, ffmpeg, log }) {
  const sentFile = path.join(userData, 'telegram-sent.json')
  let sent = {}
  try { sent = JSON.parse(fs.readFileSync(sentFile, 'utf8')) || {} } catch {}
  const saveSent = () => { try { fs.writeFileSync(sentFile, JSON.stringify(sent)) } catch {} }
  const queue = []
  let busy = false

  async function call(token, method, body) {
    const r = await fetch(`${API}/bot${token}/${method}`, body instanceof FormData ? { method: 'POST', body }
      : { method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify(body || {}) })
    const j = await r.json().catch(() => ({}))
    if (!j.ok) throw new Error(j.description || `Telegram: error ${r.status}`)
    return j.result
  }

  // la chat dell'utente: l'ultima che ha scritto al bot (serve prima un messaggio qualsiasi al bot, es. /start)
  async function findChat(token) {
    const ups = await call(token, 'getUpdates', { limit: 50 })
    const msg = [...ups].reverse().map(u => u.message || u.edited_message || u.channel_post).find(m => m && m.chat)
    if (!msg) throw new Error('No messages found: write any message to your bot on Telegram and try again')
    const c = msg.chat
    return { id: String(c.id), name: c.title || [c.first_name, c.last_name].filter(Boolean).join(' ') || c.username || String(c.id) }
  }

  async function test(token, chat) {
    await call(token, 'sendMessage', { chat_id: chat, text: 'Stream to Shorts connected ✅ I will send you videos with a viral score above the threshold here.' })
    return { ok: true }
  }

  // video troppo grande per un bot: copia ricompressa sotto i 49 MB (stessa risoluzione, bitrate calcolato sulla durata)
  async function fitFile(file, durationS) {
    const size = fs.statSync(file).size
    if (size <= MAX_BYTES) return { file, tmp: null }
    const dur = Math.max(5, Number(durationS) || 60)
    const kbps = Math.max(800, Math.floor((MAX_BYTES * 8 / 1000) / dur * 0.92) - 128)
    const out = path.join(userData, `telegram-${Date.now()}.mp4`)
    await ffmpeg(['-y', '-i', file, '-c:v', 'libx264', '-preset', 'veryfast', '-b:v', `${kbps}k`, '-maxrate', `${kbps}k`,
      '-bufsize', `${kbps * 2}k`, '-c:a', 'aac', '-b:a', '128k', '-movflags', '+faststart', out], 600000)
    return { file: out, tmp: out }
  }

  // nome leggibile del file: streamer_titolo.mp4
  const fileName = (clip) => `${[clip.streamer, clip.title].filter(Boolean).join('_').replace(/[^\p{L}\p{N}]+/gu, '_').replace(/^_+|_+$/g, '').slice(0, 80) || 'video'}.mp4`

  async function sendClip(clip, score) {
    const s = settings()
    const f = clipFile(clip)
    if (!f || !fs.existsSync(f)) throw new Error('video file not found')
    const { file, tmp } = await fitFile(f, clip.duration)
    try {
      const fd = new FormData()
      fd.append('chat_id', String(s.telegram_chat_id))
      // come file (documento): Telegram non lo ricomprime, arriva identico all'mp4 montato
      fd.append('disable_content_type_detection', 'true')
      const blob = await fs.openAsBlob(file, { type: 'video/mp4' })
      fd.append('document', blob, fileName(clip))
      await call(s.telegram_token, 'sendDocument', fd)
      // subito dopo il video, due messaggi: 1) il punteggio, 2) il testo del post (da solo, si copia con un tocco)
      const title = String(clip.title || clip.plan?.title || '').slice(0, 200)
      await call(s.telegram_token, 'sendMessage', { chat_id: s.telegram_chat_id,
        text: `🔥 Viral score: ${score}/100${clip.streamer ? `\n${clip.streamer}` : ''}${title ? `\n${title}` : ''}` })
      const post = String(clip.caption || clip.plan?.caption || '').trim()
      if (post) await call(s.telegram_token, 'sendMessage', { chat_id: s.telegram_chat_id, text: post.slice(0, 4096) })
    } finally {
      if (tmp) try { fs.rmSync(tmp, { force: true }) } catch {}
    }
  }

  async function pump() {
    if (busy) return
    busy = true
    try {
      while (queue.length) {
        const { clip, score } = queue.shift()
        try {
          await sendClip(clip, score)
          sent[clip.id] = Date.now() / 1000
          saveSent()
          log('info', `Telegram: sent "${clip.title || clip.id}" (${score}/100)`)
        } catch (e) {
          log('error', `Telegram: sending ${clip.id} failed: ${e.message}`)
        }
      }
    } finally { busy = false }
  }

  // da chiamare quando arrivano i punteggi virali: mette in coda i video nuovi sopra la soglia.
  // all=true: anche i video creati prima di accendere Telegram (pulsante "Manda anche quelli gia' pronti")
  function onScores(clipScores, clips, all = false) {
    const s = settings()
    if (!s.telegram_on || !s.telegram_token || !s.telegram_chat_id) return 0
    const min = Number.isFinite(Number(s.telegram_min_score)) ? Number(s.telegram_min_score) : 70
    const since = Number(s.telegram_since) || 0
    let n = 0
    for (const c of clips) {
      const sc = clipScores?.[c.id]?.score
      if (!(Number(sc) >= min) || sent[c.id] || queue.some(q => q.clip.id === c.id)) continue
      if (!all && (Number(c.created) || 0) < since) continue
      if (c.status === 'discarded') continue
      queue.push({ clip: c, score: Math.round(sc) }); n++
    }
    if (n) pump()
    return n
  }

  return { findChat, test, onScores }
}

module.exports = { createTelegram }

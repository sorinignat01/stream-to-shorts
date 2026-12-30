// ---------------------------------------------------------------- scena Libera: geometria pura (niente React)
// Usata dall'editor Scena (App.jsx). Si prova anche da sola con node (nessuna dipendenza).

export const SC_W = 1080, SC_H = 1920, SC_MIN = 60
// specchio delle costanti di engine/editor.py (SAFE_*, COL_*, TEXT_W, CAP_BAND, SAFE_CAP_Y, TITLE_Y): tenerle uguali
export const SAFE_TOP = 288, SAFE_BOTTOM = 1248, SAFE_RIGHT = 888, COL_X0 = 32
export const COL_CX = Math.floor((COL_X0 + SAFE_RIGHT) / 2)            // 460
export const TEXT_W = 760                                               // sottotitoli: 80..840
export const CAP_BAND = 130
export const SAFE_CAP_Y = SAFE_BOTTOM - CAP_BAND / 2 - 130              // 1053 (dispari: non arrotondarlo)
export const TITLE_Y = SAFE_TOP - 10                                    // 278
// righe con inchiostro dentro i PNG del motore (misurate sulle immagini vere)
export const TITLE_INK = 10            // top.png: 10 px vuoti sopra e sotto il riquadro bianco
export const CAP_INK = [55, 230]       // parola dei sottotitoli (anche col "pop" e le lettere che scendono)
export const CAP_WORD = [65, 195]      // fascia della parola normale (quella che si disegna sulla tela)
const KEEP_PAD = 14, TEXT_GAP = 16

export const even = (v) => Math.round(v / 2) * 2
export const clone = (o) => JSON.parse(JSON.stringify(o))

// ---- titolo: stima di make_title_png (corpo ~68, riga 80, al massimo 2 righe, +46 di riquadro, +20 di margini)
export function titleSize(title) {
  const t = String(title || '').replace(/\s+/g, ' ').trim()
  if (!t) return { h: 0, w: 0, lines: 0 }
  const lines = t.length > 22 ? 2 : 1
  const per = Math.ceil(t.length / lines)
  return { h: lines * 80 + 66, w: Math.min(SAFE_RIGHT - COL_X0, per * 37 + 70), lines }
}

// ---- dove sta davvero lo streamer sulla tela: scontornato = intero dentro la fonte, appoggiato in basso (come render())
export function sceneFace(sc, camSrc) {
  if (!sc?.cam) return null
  let [x, y, w, h] = sc.cam
  if (sc.cut && camSrc && camSrc[2] > 0 && camSrc[3] > 0) {
    const s = Math.min(w / camSrc[2], h / camSrc[3]), floor2 = v => Math.floor(v / 2) * 2   // come cam_view(cut=True)
    const cw = Math.max(2, floor2(camSrc[2] * s)), ch = Math.max(2, floor2(camSrc[3] * s))
    x += Math.floor((w - cw) / 2); y += h - ch; w = cw; h = ch
  }
  return [x, y, w, h]
}

// riquadro da lasciare libero dalle scritte -> [x0, y0, x1, y1, kind], tagliato sulla tela; null se resta fuori
function keepBox(x, y, w, h, kind, pad = KEEP_PAD) {
  const x0 = Math.max(0, Math.trunc(x) - pad), y0 = Math.max(0, Math.trunc(y) - pad)
  const x1 = Math.min(SC_W, Math.trunc(x + w) + pad), y1 = Math.min(SC_H, Math.trunc(y + h) + pad)
  return x1 > x0 && y1 > y0 ? [x0, y0, x1, y1, kind] : null
}

// ---- zone da non coprire con le scritte: SPECCHIO di scene_keep() in engine/editor.py.
// Scontornata = lo streamer disegnato ('hard', senza il 20% basso che sfuma); altrimenti tutta la fonte della webcam
// ('soft', meglio non coprirla) + il volto ('hard', mai coperto se c'e' un altro posto; qui stimato nella parte alta
// centrale della webcam, il motore usa il volto trovato). Con il gioco davanti non conta cio' che il gioco copre del tutto.
export function sceneKeep(sc, camSrc) {
  const r = sceneFace(sc, camSrc)
  if (!r) return []
  const [x, y, w, h] = r
  let out = sc.cut ? [keepBox(x, y, w, Math.floor(h * 0.8), 'hard')]
    : [keepBox(x, y, w, h, 'soft'), keepBox(x + 0.18 * w, y + 0.06 * h, 0.64 * w, 0.66 * h, 'hard')]
  out = out.filter(Boolean)
  if (sc.front === 'game' && sc.game) {
    const [gx, gy, gw, gh] = sc.game, m = KEEP_PAD
    out = out.filter(k => !(k[0] >= gx - m && k[1] >= gy - m && k[2] <= gx + gw + m && k[3] <= gy + gh + m))
  }
  return out
}

const area = (r, x0, y0, x1, y1) => {
  const w = Math.min(r[2], x1) - Math.max(r[0], x0), h = Math.min(r[3], y1) - Math.max(r[1], y0)
  return w > 0 && h > 0 ? w * h : 0
}
function cost(keep, x, y0, y1) {
  let hard = 0, soft = 0
  for (const r of keep) { const a = area(r, x[0], y0, x[1], y1); if (r[4] === 'hard') hard += a; else soft += a }
  return [hard, soft]
}
const less = (a, b) => { for (let i = 0; i < a.length; i++) if (a[i] !== b[i]) return a[i] < b[i]; return false }

// ---- titolo e sottotitoli insieme, fuori dalle zone keep e dentro le zone sicure di TikTok/Shorts.
// Ordine: nessuna zona 'hard' coperta, poi meno 'soft', poi il minimo spostamento dalle posizioni predefinite.
// I sottotitoli restano sempre sotto al titolo. SPECCHIO della regola del motore (render(), layout 'scene').
export function placeTexts(keep, topH, { topPref = TITLE_Y, capPref = SAFE_CAP_Y, titleW = SAFE_RIGHT - COL_X0, step = 2 } = {}) {
  if (!keep.length) return { topY: topPref, capY: capPref, titleOk: true, capOk: true, moved: false }
  const tx = [COL_CX - titleW / 2, COL_CX + titleW / 2], cx = [COL_CX - TEXT_W / 2, COL_CX + TEXT_W / 2]
  const hasTitle = topH > 4
  const cLo = SAFE_TOP - CAP_INK[0], cHi = SAFE_CAP_Y
  const cys = []
  for (let y = cLo + (cLo % 2); y <= cHi; y += step) cys.push(y)
  if (!cys.includes(capPref)) { cys.push(capPref); cys.sort((a, b) => a - b) }
  const ck = cys.map(y => [...cost(keep, cx, y + CAP_INK[0], y + CAP_INK[1]), Math.abs(y - capPref)])
  const suf = new Array(cys.length)          // migliore sottotitolo con y >= cys[i]
  for (let i = cys.length - 1; i >= 0; i--) suf[i] = i === cys.length - 1 || less(ck[i], ck[suf[i + 1]]) ? i : suf[i + 1]
  const tys = []
  if (hasTitle) { for (let y = TITLE_Y; y <= SAFE_BOTTOM - topH; y += step) tys.push(y); if (!tys.includes(topPref)) tys.push(topPref) }
  else tys.push(topPref)
  let best = null
  for (const ty of tys) {
    let th = 0, ts = 0, need = cLo
    if (hasTitle) { [th, ts] = cost(keep, tx, ty + TITLE_INK, ty + topH - TITLE_INK); need = ty + topH - TITLE_INK + TEXT_GAP - CAP_INK[0] }
    let lo = 0, hi = cys.length
    while (lo < hi) { const md = (lo + hi) >> 1; if (cys[md] < need) lo = md + 1; else hi = md }
    if (lo >= cys.length) continue
    const j = suf[lo], c = ck[j]
    const k = [th + c[0], ts + c[1], Math.abs(ty - topPref) + c[2]]
    if (!best || less(k, best.k)) best = { k, ty, cy: cys[j], th, ch: c[0] }
  }
  if (!best) return { topY: topPref, capY: capPref, titleOk: false, capOk: false, moved: false }
  return { topY: best.ty, capY: best.cy, titleOk: best.th === 0, capOk: best.ch === 0, moved: best.ty !== topPref || best.cy !== capPref }
}

// ---- per l'editor: dove finiranno titolo e sottotitoli con questa scena (indicativo, finche' il motore non lo dice)
export function sceneTextSlots(sc, camSrc, title) {
  const ts = titleSize(title), topH = ts.h || 2
  const keep = sceneKeep(sc, camSrc)
  const p = placeTexts(keep, topH, { titleW: ts.w || 400 })
  const tw = ts.w || 400
  return {
    ...p, topH, keep,
    titleBox: [COL_CX - tw / 2, p.topY + TITLE_INK, tw, Math.max(2, topH - 2 * TITLE_INK)],
    capBox: [COL_CX - 270, p.capY + CAP_WORD[0], 540, CAP_WORD[1] - CAP_WORD[0]],
    face: sceneFace(sc, camSrc),
  }
}

// ---- aggancio con linee guida visibili (soglia in pixel della tela, gia' convertita da quelli dello schermo)
export function snapBox(b, other, mode, thr) {
  const xs = [0, SC_W / 2, SC_W, COL_X0, COL_CX, SAFE_RIGHT], ys = [0, SC_H / 2, SC_H, SAFE_TOP, SAFE_BOTTOM]
  if (other) { xs.push(other[0], other[0] + other[2] / 2, other[0] + other[2]); ys.push(other[1], other[1] + other[3] / 2, other[1] + other[3]) }
  let [x, y, w, h] = b
  const gx = [], gy = []
  const best = (pts, cands) => { let d = thr + 1e-6, r = null; for (const v of pts) for (const c of cands) if (Math.abs(c - v) < d) { d = Math.abs(c - v); r = { off: c - v, at: c } } return r }
  if (mode === 'move') {
    const sx = best([x, x + w / 2, x + w], xs); if (sx) { x += sx.off; gx.push(sx.at) }
    const sy = best([y, y + h / 2, y + h], ys); if (sy) { y += sy.off; gy.push(sy.at) }
  } else {
    if (mode.includes('w')) { const s = best([x], xs); if (s && w - s.off >= SC_MIN) { x += s.off; w -= s.off; gx.push(s.at) } }
    if (mode.includes('e')) { const s = best([x + w], xs); if (s && w + s.off >= SC_MIN) { w += s.off; gx.push(s.at) } }
    if (mode.includes('n')) { const s = best([y], ys); if (s && h - s.off >= SC_MIN) { y += s.off; h -= s.off; gy.push(s.at) } }
    if (mode.includes('s')) { const s = best([y + h], ys); if (s && h + s.off >= SC_MIN) { h += s.off; gy.push(s.at) } }
  }
  return { box: [x, y, w, h], gx, gy }
}

// ---- ridimensiona da una maniglia: il lato/spigolo opposto resta fermo; con lock tiene la forma (anche sui lati)
export function resizeBox(box, m, dx, dy, lock) {
  const [bx, by, bw, bh] = box, a = bw / bh
  let w = bw + (m.includes('e') ? dx : m.includes('w') ? -dx : 0)
  let h = bh + (m.includes('s') ? dy : m.includes('n') ? -dy : 0)
  w = Math.max(SC_MIN, w); h = Math.max(SC_MIN, h)
  if (lock) {
    if (m === 'n' || m === 's') w = h * a
    else if (m === 'e' || m === 'w') h = w / a
    else if (w / h > a) h = w / a
    else w = h * a
    if (w < SC_MIN) { w = SC_MIN; h = w / a }
    if (h < SC_MIN) { h = SC_MIN; w = h * a }
  }
  const x = m.includes('w') ? bx + bw - w : (m === 'n' || m === 's') ? bx + (bw - w) / 2 : bx
  const y = m.includes('n') ? by + bh - h : (m === 'e' || m === 'w') ? by + (bh - h) / 2 : by
  return [x, y, w, h]
}

// dentro la tela almeno per SC_MIN px, misure pari e al massimo 2 volte la tela (oltre il motore lavora a vuoto)
export const clampBox = ([x, y, w, h]) => {
  w = Math.min(Math.max(w, SC_MIN), 2 * SC_W); h = Math.min(Math.max(h, SC_MIN), 2 * SC_H)
  return [Math.min(Math.max(x, -w + SC_MIN), SC_W - SC_MIN), Math.min(Math.max(y, -h + SC_MIN), SC_H - SC_MIN), w, h].map(even)
}

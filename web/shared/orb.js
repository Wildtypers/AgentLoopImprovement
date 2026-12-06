// <canvas> orb: a soft, living blob. Its color is the current emotion, it swells with the voice,
// and its motion shows the mode: idle (breathing), listening, thinking (orbiting sparks), speaking.
//
//   const orb = new Orb(canvas, () => voiceLevel())
//   orb.color = '#ffcc00'; orb.mode = 'speaking'

const hexToRgb = (hex) => [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16))
const rgba = ([r, g, b], a) => `rgba(${r | 0},${g | 0},${b | 0},${a})`
const mix = (a, b, t) => a.map((v, i) => v + (b[i] - v) * t)
const WHITE = [255, 255, 255]

export class Orb {
    constructor(canvas, getLevel = () => 0) {
        this.canvas = canvas
        this.g = canvas.getContext('2d')
        this.getLevel = getLevel
        this.rgb = hexToRgb('#8f9ac2')
        this.target = this.rgb
        this.mode = 'idle'
        this.dim = false // true: step back (the other agent is talking)
        this.level = 0
        this.fade = 1
        this.phase = Math.random() * 100
        this.calm = matchMedia('(prefers-reduced-motion: reduce)').matches
        requestAnimationFrame(this.frame)
    }

    set color(hex) { this.target = hexToRgb(hex) }

    frame = (now) => {
        requestAnimationFrame(this.frame)
        const { canvas, g } = this
        const dpr = devicePixelRatio || 1
        const w = canvas.clientWidth * dpr, h = canvas.clientHeight * dpr
        if (!w || !h) return
        if (canvas.width !== w || canvas.height !== h) { canvas.width = w; canvas.height = h }

        const t = this.calm ? 0 : now / 1000 + this.phase
        this.rgb = mix(this.rgb, this.target, 0.06)
        this.level += (this.getLevel() - this.level) * 0.3
        this.fade += ((this.dim ? 0.45 : 1) - this.fade) * 0.08
        const thinking = this.mode === 'thinking'
        const lv = this.level
        const R = Math.min(w, h) * 0.27 * (1 + lv * 0.12) * (0.92 + 0.08 * this.fade)
        const edge = Math.min(w, h) / 2 // the halo must fade out before the canvas edge
        const cx = w / 2, cy = h / 2

        g.clearRect(0, 0, w, h)
        g.globalCompositeOperation = 'screen'

        // the halo
        const halo = g.createRadialGradient(cx, cy, R * 0.5, cx, cy, edge)
        halo.addColorStop(0, rgba(this.rgb, (0.22 + lv * 0.2) * this.fade))
        halo.addColorStop(0.5, rgba(this.rgb, 0.06 * this.fade))
        halo.addColorStop(1, rgba(this.rgb, 0))
        g.fillStyle = halo
        g.fillRect(0, 0, w, h)

        // three wobbling layers
        const amp = 0.025 + lv * 0.2 + (thinking ? 0.05 : 0) + (this.mode === 'idle' ? 0 : 0.01)
        const speed = thinking ? 2.2 : 0.8 + lv * 2
        for (let k = 0; k < 3; k++) {
            g.beginPath()
            for (let i = 0; i <= 96; i++) {
                const a = (i / 96) * Math.PI * 2
                const wobble = Math.sin(a * 3 + t * speed + k * 2.1) * 0.5
                    + Math.sin(a * 5 - t * speed * 1.3 + k) * 0.3
                    + Math.sin(a * 2 + t * 0.7 + k * 4) * 0.2
                const r = R * (0.86 + k * 0.05) * (1 + amp * wobble)
                const x = cx + Math.cos(a) * r, y = cy + Math.sin(a) * r
                i ? g.lineTo(x, y) : g.moveTo(x, y)
            }
            const ox = Math.cos(t * 0.6 + k * 2) * R * 0.25, oy = Math.sin(t * 0.5 + k * 2) * R * 0.25
            const fill = g.createRadialGradient(cx + ox, cy + oy, 0, cx, cy, R * 1.1)
            fill.addColorStop(0, rgba(mix(this.rgb, WHITE, 0.45), 0.42 * this.fade))
            fill.addColorStop(0.55, rgba(this.rgb, 0.24 * this.fade))
            fill.addColorStop(1, rgba(this.rgb, 0.05 * this.fade))
            g.fillStyle = fill
            g.fill()
            if (k === 2) { // a thin glassy rim on the outer layer
                g.strokeStyle = rgba(mix(this.rgb, WHITE, 0.3), 0.35 * this.fade)
                g.lineWidth = Math.max(1, R * 0.012)
                g.stroke()
            }
        }

        // thinking: sparks orbit the orb
        if (thinking) {
            for (let i = 0; i < 7; i++) {
                const a = t * 2.4 + (i / 7) * Math.PI * 2
                const r = R * (1.22 + 0.06 * Math.sin(t * 3 + i))
                g.fillStyle = rgba(mix(this.rgb, WHITE, 0.5), 0.9 - i * 0.1)
                g.beginPath()
                g.arc(cx + Math.cos(a) * r, cy + Math.sin(a) * r, R * 0.035 * (1 - i * 0.09), 0, Math.PI * 2)
                g.fill()
            }
        }

        // listening: a ring that follows your voice
        if (this.mode === 'listening') {
            g.strokeStyle = rgba(this.rgb, 0.25 + lv)
            g.lineWidth = Math.max(1, R * 0.02)
            g.beginPath()
            g.arc(cx, cy, R * (1.18 + lv * 0.35), 0, Math.PI * 2)
            g.stroke()
        }
        g.globalCompositeOperation = 'source-over'
    }
}

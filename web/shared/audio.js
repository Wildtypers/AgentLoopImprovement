// The connection to the server: one WebSocket (/ws) carries everything.
//
//   up:   your mic as binary PCM16 16 kHz (if `mic` is on), and JSON commands via send()
//   down: the agents' voices as binary PCM16 24 kHz (played here), and JSON events (to on('event'))
//
// No UI in this file. Levels for the orbs: micLevel() and voiceLevel(), both 0..1.

const MIC_RATE = 16000
const VOICE_RATE = 24000
const JITTER = 0.06 // start audio this far in the future after a gap, so network jitter doesn't click

let ctx, socket, mic, voiceGain, voiceMeter, micMeter
let nextTime = 0
const playing = new Set()
const handlers = { event: [], close: [] }

export const on = (kind, fn) => handlers[kind].push(fn)
const emit = (kind, value) => handlers[kind].forEach((fn) => fn(value))

// Runs on the audio thread: averages the mic down to 16 kHz and posts 20 ms Int16 frames.
const WORKLET = `
class MicToPcm extends AudioWorkletProcessor {
  constructor() { super(); this.ratio = sampleRate / ${MIC_RATE}; this.pos = 0; this.sum = 0; this.n = 0
    this.frame = new Int16Array(320); this.len = 0 }
  process([input]) {
    const ch = input[0]; if (!ch) return true
    for (let i = 0; i < ch.length; i++) {
      this.sum += ch[i]; this.n++; if (++this.pos < this.ratio) continue
      this.pos -= this.ratio
      const s = Math.max(-1, Math.min(1, this.sum / this.n)); this.sum = 0; this.n = 0
      this.frame[this.len++] = s * 32767
      if (this.len === 320) { const out = this.frame.slice(); this.port.postMessage(out.buffer, [out.buffer]); this.len = 0 }
    }
    return true
  }
}
registerProcessor('mic-to-pcm', MicToPcm)`

export async function connect({ withMic = true } = {}) {
    ctx = new AudioContext()
    voiceGain = ctx.createGain()
    voiceMeter = meter(voiceGain)
    voiceGain.connect(ctx.destination)
    nextTime = 0
    if (withMic) {
        const stream = await navigator.mediaDevices.getUserMedia({
            audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true },
        })
        const url = URL.createObjectURL(new Blob([WORKLET], { type: 'text/javascript' }))
        await ctx.audioWorklet.addModule(url)
        const source = ctx.createMediaStreamSource(stream)
        const worklet = new AudioWorkletNode(ctx, 'mic-to-pcm')
        worklet.port.onmessage = (e) => socket?.readyState === 1 && socket.send(e.data)
        source.connect(worklet)
        micMeter = meter(source)
        mic = { stream, worklet }
    }
    ctx.resume().catch(() => {}) // browsers only allow sound after a click: call resume() from one
    socket = await new Promise((resolve, reject) => {
        const ws = new WebSocket(`${location.protocol === 'https:' ? 'wss' : 'ws'}://${location.host}/ws`)
        ws.binaryType = 'arraybuffer'
        ws.onopen = () => resolve(ws)
        ws.onerror = () => reject(new Error("Couldn't reach the server. Is it running?"))
        ws.onmessage = ({ data }) => {
            if (typeof data !== 'string') return play(new Int16Array(data))
            const event = JSON.parse(data)
            if (event.type === 'flush') stopAudio()
            emit('event', event)
        }
        ws.onclose = (e) => { if (socket === ws) { socket = null; emit('close', e.reason) } }
    })
}

export function disconnect() {
    const ws = socket
    socket = null
    ws?.close()
    mic?.stream.getTracks().forEach((t) => t.stop())
    mic = micMeter = null
    stopAudio()
    ctx?.close()
}

export const resume = () => ctx?.resume()

export const send = (type, data = {}) => socket?.readyState === 1 && socket.send(JSON.stringify({ type, ...data }))

// -- playback: chunks scheduled back to back --------------------------------------------------------

function play(pcm) {
    const buffer = ctx.createBuffer(1, pcm.length, VOICE_RATE)
    const out = buffer.getChannelData(0)
    for (let i = 0; i < pcm.length; i++) out[i] = pcm[i] / 32768
    const node = ctx.createBufferSource()
    node.buffer = buffer
    node.connect(voiceGain)
    nextTime = Math.max(nextTime, ctx.currentTime + JITTER)
    node.start(nextTime)
    nextTime += buffer.duration
    playing.add(node)
    node.onended = () => playing.delete(node)
}

function stopAudio() {
    playing.forEach((node) => { node.onended = null; try { node.stop() } catch {} })
    playing.clear()
    nextTime = 0
}

// -- levels -----------------------------------------------------------------------------------------

function meter(node) {
    const analyser = ctx.createAnalyser()
    analyser.fftSize = 512
    node.connect(analyser)
    return analyser
}

const buf = new Float32Array(512)
function level(analyser) {
    if (!analyser) return 0
    analyser.getFloatTimeDomainData(buf)
    let sum = 0
    for (const x of buf) sum += x * x
    return Math.min(1, Math.sqrt(sum / buf.length) * 6)
}

export const micLevel = () => level(micMeter)
export const voiceLevel = () => (playing.size ? level(voiceMeter) : 0)

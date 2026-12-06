// The agent-to-agent page: two orbs, one per agent. Events from the server (agent_to_agent.py,
// kit/speaker.py) light up the agent who is thinking or talking, its mood, and the pipeline.

import * as audio from '../shared/audio.js'
import { Orb } from '../shared/orb.js'
import { mood, NEUTRAL } from '../shared/look.js'
import { $, icon, Pipeline, Ribbon, moodChip, dialChips, showStatus, toast } from '../shared/ui.js'

const COLORS = ['#13ef93', '#a78bfa'] // one per agent
const state = { running: false, speaker: null, turns: 0, agents: [] }
const agents = {} // name -> {el, orb, color, side}

const pipe = new Pipeline($('#pipe'), [
    { id: 'brain', icon: 'brain', label: 'LLM' },
    { id: 'steer', icon: 'steer', label: 'Steering TTS' },
    { id: 'voice', icon: 'voice', label: 'Playback' },
])
let ribbon

$('#go').innerHTML = icon('play')
$('#direct button').innerHTML = icon('send')
$('.clap').innerHTML = icon('clapper')

// Connect right away (no mic needed), so the page can show who's on stage before you press play.
audio.connect({ withMic: false }).catch((e) => toast(e.message))
audio.on('close', (reason) => { toast(reason || 'Lost the server. Is it still running?'); setRunning(false) })

$('#topic-form').onsubmit = (e) => {
    e.preventDefault()
    audio.resume()
    if (state.running) return audio.send('stop')
    audio.send('start', { topic: $('#topic').value.trim() || $('#topic').placeholder })
    resetStage()
    setRunning(true)
}

$('#direct').onsubmit = (e) => {
    e.preventDefault()
    const text = $('#direction').value.trim()
    if (text) audio.send('text', { text })
    $('#direction').value = ''
}

function setRunning(on) {
    state.running = on
    $('#topic-form').classList.toggle('live', on)
    $('#go').innerHTML = icon(on ? 'stop' : 'play')
    $('#go').title = on ? 'Stop' : 'Start'
    $('#topic').disabled = on
    $('#direct').hidden = !on
    $('#hint').textContent = on ? 'direct the scene any time' : 'pick a topic · press play · 🎧'
    if (!on) {
        pipe.off('brain', 'steer', 'voice')
        Object.values(agents).forEach((a) => { a.orb.mode = 'idle'; a.orb.dim = false; a.el.classList.remove('quiet') })
        $('#turns i.now')?.classList.remove('now')
    }
}

function resetStage() {
    $('#turns').innerHTML = Array.from({ length: state.turns }, (_, i) => `<i style="--c:${COLORS[i % 2]}"></i>`).join('')
    ribbon = new Ribbon($('#ribbon'), state.agents.map((a, i) => ({ name: a.name, color: COLORS[i] })))
    $('#caption').textContent = ''
    Object.values(agents).forEach((a) => moodChip(a.el.querySelector('.mood'), NEUTRAL))
}

function caption(name, text) {
    const a = agents[name]
    $('#caption').innerHTML = `<span class="who" style="color:${a.color}">${name}</span>`
    $('#caption').append(text)
    $('#caption').className = 'caption'
}

const HANDLERS = {
    ready({ steering, llm, agents: list, topic, turns }) {
        showStatus({ steering, llm })
        $('#topic').placeholder = topic
        pipe.label('brain', llm)
        if (!steering) pipe.label('steer', 'Flux TTS')
        state.agents = list
        state.turns = turns
        list.forEach((a, i) => {
            const el = document.querySelector(`.agent[data-side="${i}"]`)
            el.style.setProperty('--c', COLORS[i])
            el.querySelector('.name').innerHTML = `${a.name} <small>${a.voice.replace(/^flux-|-en$/g, '')}</small>`
            dialChips(el.querySelector('.base'), a.base)
            agents[a.name] ||= { el, color: COLORS[i], side: i, orb: new Orb(el.querySelector('.orb'), () => (state.speaker === a.name ? audio.voiceLevel() : 0)) }
        })
        resetStage()
    },

    thinking({ agent }) {
        pipe.on('brain', agents[agent].color)
        if (state.speaker !== agent) agents[agent].orb.mode = 'thinking'
    },
    llm_first({ ms }) { pipe.stat('brain', `${ms} ms`) },
    llm_done({ agent }) {
        pipe.off('brain')
        if (state.speaker !== agent) agents[agent].orb.mode = 'idle'
    },
    sentence({ dials }) {
        const m = mood(dials)
        pipe.pulse('steer', m.color)
        pipe.badge('steer', m.emoji, m.color)
    },
    tts({ agent }) { pipe.on('steer', agents[agent].color) },
    tts_audio({ ms }) {
        pipe.off('steer')
        pipe.pulse('voice')
        pipe.stat('steer', `${ms} ms`)
    },
    speak({ agent, text, dials }) {
        const m = mood(dials)
        const a = agents[agent]
        state.speaker = agent
        for (const [name, other] of Object.entries(agents)) {
            const me = name === agent
            other.orb.dim = !me
            other.el.classList.toggle('quiet', !me)
        }
        a.orb.mode = 'speaking'
        a.orb.color = m.color
        document.documentElement.style.setProperty('--mood', m.color)
        moodChip(a.el.querySelector('.mood'), m)
        caption(agent, text)
        ribbon.add(agent, dials, text)
        pipe.on('voice', m.color)
        $('#turns i:not(.done)')?.classList.add('now') // the turn you're hearing
    },
    turn_done({ agent }) {
        agents[agent].orb.mode = 'idle'
        if (state.speaker === agent) state.speaker = null
        pipe.off('voice')
        const dot = $('#turns i.now')
        dot?.classList.replace('now', 'done')
    },
    note({ text }) { toast(`🎬 “${text}”`, 'info') },
    finished() { setRunning(false); $('#caption').classList.add('faded') },
    stopped() { setRunning(false) },
    error({ message }) { toast(message) },
}

audio.on('event', (event) => HANDLERS[event.type]?.(event))

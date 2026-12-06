// The voice agent page. Every event from the server (voice_agent.py, kit/speaker.py) lights
// something up: the pipeline node doing the work, the orb, the mood chip, the ribbon.

import * as audio from '../shared/audio.js'
import { Orb } from '../shared/orb.js'
import { mood, NEUTRAL } from '../shared/look.js'
import { $, icon, Pipeline, Ribbon, moodChip, dialChips, showStatus, toast } from '../shared/ui.js'

const USER_COLOR = '#cfe3ff'
const state = { live: false, typing: false, bargeIn: false, speaking: false, name: 'Agent', heardAt: 0, waitingFirstWord: false }
const talkHint = () => (state.bargeIn ? 'just talk · interrupt any time' : `just talk · let ${state.name} finish`)

const orb = new Orb($('#orb'), () => (state.speaking ? audio.voiceLevel() : audio.micLevel()))
const pipe = new Pipeline($('#pipe'), [
    { id: 'ear', icon: 'ear', label: 'Flux STT' },
    { id: 'brain', icon: 'brain', label: 'LLM' },
    { id: 'steer', icon: 'steer', label: 'Steering TTS' },
    { id: 'voice', icon: 'voice', label: 'Playback' },
])
let ribbon // made once we know the agent's name

$('#call').innerHTML = icon('mic')
$('#kbd').innerHTML = icon('keyboard')
$('#typing button').innerHTML = icon('send')
moodChip($('#mood'), NEUTRAL)

// -- the call ----------------------------------------------------------------------------------------

$('#call').onclick = async () => {
    if (state.live) return hangUp()
    $('#call').classList.remove('idle')
    let typing = false
    try {
        await audio.connect({ withMic: true })
    } catch (e) {
        audio.disconnect()
        if (!['NotAllowedError', 'NotFoundError'].includes(e.name)) {
            $('#call').classList.add('idle')
            return toast(e.message)
        }
        typing = true // no mic: you can still type
        try { await audio.connect({ withMic: false }) } catch (e2) { $('#call').classList.add('idle'); return toast(e2.message) }
        toast('No microphone, so type instead.', 'info')
    }
    state.live = true
    state.typing = typing
    $('#call').classList.add('live')
    $('#call').innerHTML = icon('stop')
    $('#kbd').disabled = false
    $('#hint').textContent = typing ? 'type below · press enter' : talkHint()
    orb.mode = 'listening'
    if (typing) $('#kbd').click()
}

function hangUp() {
    audio.disconnect()
    state.live = state.speaking = false
    $('#call').classList.remove('live')
    $('#call').classList.add('idle')
    $('#call').innerHTML = icon('mic')
    $('#kbd').disabled = true
    $('#typing').hidden = true
    $('#hint').textContent = 'tap to talk'
    pipe.off('ear', 'brain', 'steer', 'voice')
    orb.mode = 'idle'
}

audio.on('close', (reason) => { if (state.live) { hangUp(); if (reason) toast(reason) } })

$('#kbd').onclick = () => {
    $('#typing').hidden = !$('#typing').hidden
    $('#kbd').classList.toggle('on', !$('#typing').hidden)
    if (!$('#typing').hidden) $('#typed').focus()
}
$('#typing').onsubmit = (e) => {
    e.preventDefault()
    const text = $('#typed').value.trim()
    if (text) audio.send('text', { text })
    $('#typed').value = ''
}

// -- what the server tells us ------------------------------------------------------------------------

function caption(text, who) {
    const el = $('#caption')
    el.textContent = text
    el.className = `caption ${who}`
}

const HANDLERS = {
    ready({ steering, llm, barge_in, agents: [agent] }) {
        state.name = agent.name
        state.bargeIn = !!barge_in
        if (state.live && !state.typing) $('#hint').textContent = talkHint()
        showStatus({ steering, llm })
        $('#typed').placeholder = `Type to ${agent.name}…`
        pipe.label('brain', llm)
        if (!steering) pipe.label('steer', 'Flux TTS')
        ribbon ||= new Ribbon($('#ribbon'), [{ name: agent.name, color: 'var(--accent)' }])
        dialChips($('#base'), agent.base)
    },

    // you
    user_start() {
        pipe.on('ear', USER_COLOR)
        orb.mode = 'listening'
        caption('…', 'user')
    },
    user_partial({ text }) { caption(text, 'user') },
    user_end({ text }) {
        caption(text, 'user')
        pipe.off('ear')
        pipe.pulse('brain', USER_COLOR)
        state.heardAt = performance.now()
        state.waitingFirstWord = true
    },
    interrupted() {
        ribbon?.cut()
        state.speaking = false
        pipe.off('brain', 'steer', 'voice')
    },

    // the agent
    thinking() {
        pipe.on('brain')
        orb.mode = 'thinking'
    },
    llm_first({ ms }) { pipe.stat('brain', `${ms} ms`) },
    llm_done() { pipe.off('brain') },
    sentence({ dials }) {
        const m = mood(dials)
        pipe.pulse('steer', m.color)
        pipe.badge('steer', m.emoji, m.color)
    },
    tts() { pipe.on('steer') },
    tts_audio({ ms }) {
        pipe.off('steer')
        pipe.pulse('voice')
        pipe.stat('steer', `${ms} ms`)
    },
    speak({ text, dials }) {
        const m = mood(dials)
        state.speaking = true
        orb.mode = 'speaking'
        orb.color = m.color
        document.documentElement.style.setProperty('--mood', m.color)
        moodChip($('#mood'), m)
        caption(text, 'agent')
        ribbon.add(state.name, dials, text)
        pipe.on('voice', m.color)
        if (state.waitingFirstWord) {
            state.waitingFirstWord = false
            pipe.stat('voice', `⚡ ${((performance.now() - state.heardAt) / 1000).toFixed(2)} s`)
        }
    },
    turn_done() {
        state.speaking = false
        pipe.off('voice')
        orb.mode = 'listening'
        $('#caption').classList.add('faded')
    },

    error({ message }) { toast(message) },
}

audio.on('event', (event) => HANDLERS[event.type]?.(event))

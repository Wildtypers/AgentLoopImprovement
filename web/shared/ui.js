// Small UI pieces both pages use: the pipeline, the emotion ribbon, the mood chip and a toast.

import { look, pretty } from './look.js'

export const $ = (selector) => document.querySelector(selector)

export const ICONS = {
    ear: '<path d="M12 3a3 3 0 0 0-3 3v6a3 3 0 0 0 6 0V6a3 3 0 0 0-3-3z"/><path d="M5.5 11a6.5 6.5 0 0 0 13 0M12 17.5V21"/>',
    brain: '<path d="M11 3.5l1.9 4.9 4.9 1.9-4.9 1.9L11 17.1l-1.9-4.9-4.9-1.9 4.9-1.9z"/><path d="M18.5 14.5l.8 2.1 2.1.8-2.1.8-.8 2.1-.8-2.1-2.1-.8 2.1-.8z"/>',
    steer: '<path d="M4 6h9M17 6h3M4 12h3M11 12h9M4 18h11M19 18h1"/><circle cx="15" cy="6" r="2"/><circle cx="9" cy="12" r="2"/><circle cx="17" cy="18" r="2"/>',
    voice: '<path d="M4 9.5v5h3.5L13 19V5L7.5 9.5z"/><path d="M16.5 8.5a5 5 0 0 1 0 7M19.2 5.8a8.8 8.8 0 0 1 0 12.4"/>',
    mic: '<path d="M12 3a3 3 0 0 0-3 3v6a3 3 0 0 0 6 0V6a3 3 0 0 0-3-3z"/><path d="M5.5 11a6.5 6.5 0 0 0 13 0M12 17.5V21"/>',
    stop: '<rect x="6.5" y="6.5" width="11" height="11" rx="2.5"/>',
    play: '<path d="M8 5.5v13l10.5-6.5z"/>',
    keyboard: '<rect x="3" y="6" width="18" height="12" rx="2.5"/><path d="M7 10h.01M10.5 10h.01M14 10h.01M17.5 10h.01M8 14h8"/>',
    send: '<path d="M5 12h13M13 6.5l5.5 5.5-5.5 5.5"/>',
    clapper: '<path d="M4 9h16v10a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1z"/><path d="M4 9l1.6-4.2 14.2 2.4L20 9M9 5.5l2 3.5M14 6.3l2 3.4"/>',
}

export const icon = (name, cls = '') =>
    `<svg class="icon ${cls}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round">${ICONS[name]}</svg>`

// -- the pipeline: nodes that light up, and packets that fly between them ---------------------------

export class Pipeline {
    // stages: [{id, icon, label}]
    constructor(el, stages) {
        this.el = el
        el.classList.add('pipe')
        el.innerHTML = stages.map((s, i) => `
            ${i ? `<div class="link" data-to="${s.id}"><span class="wire"></span></div>` : ''}
            <div class="node" data-id="${s.id}">
                <div class="disc">${icon(s.icon)}<span class="badge"></span></div>
                <div class="label">${s.label}</div>
                <div class="stat"></div>
            </div>`).join('')
    }

    node(id) { return this.el.querySelector(`.node[data-id="${id}"]`) }

    on(id, color) {
        const n = this.node(id)
        n.classList.add('on')
        if (color) n.style.setProperty('--c', color)
    }

    off(...ids) { ids.forEach((id) => this.node(id).classList.remove('on')) }

    label(id, text) { this.node(id).querySelector('.label').textContent = text }

    stat(id, text) {
        const s = this.node(id).querySelector('.stat')
        s.textContent = text
        s.classList.remove('fresh'); void s.offsetWidth; s.classList.add('fresh')
    }

    // A short-lived emoji inside a node (the steering node shows each sentence's emotion).
    badge(id, emoji, color) {
        const b = this.node(id).querySelector('.badge')
        b.textContent = emoji
        b.style.setProperty('--c', color)
        b.classList.remove('pop'); void b.offsetWidth; b.classList.add('pop')
    }

    // A packet flying into node `to` from the one before it.
    pulse(to, color = '#13ef93') {
        const link = this.el.querySelector(`.link[data-to="${to}"]`)
        if (!link) return
        const p = document.createElement('i')
        p.className = 'packet'
        p.style.setProperty('--c', color)
        link.appendChild(p)
        p.addEventListener('animationend', () => p.remove())
    }
}

// -- the ribbon: one colored tile per spoken sentence, so you see the mood over time --------------

export class Ribbon {
    // lanes: [{name, color}]; one row each
    constructor(el, lanes) {
        el.classList.add('ribbon')
        el.innerHTML = lanes.map((l) => `<div class="lane" data-lane="${l.name}">
            <span class="who" style="--c:${l.color}">${l.name}</span><div class="tiles"></div></div>`).join('')
        this.el = el
    }

    add(lane, dials, text) {
        const tiles = this.el.querySelector(`.lane[data-lane="${lane}"] .tiles`)
        const [first] = Object.entries(dials)
        const m = first ? look(...first) : look('neutral')
        const tile = document.createElement('span')
        tile.className = 'tile'
        tile.style.setProperty('--c', m.color)
        tile.style.flexGrow = Math.max(1, Math.min(4, text.length / 25))
        tile.innerHTML = `<b>${m.emoji}</b>`
        tile.title = `${m.emoji} ${pretty(m.name)}${m.gain ? ' ' + m.gain : ''}\n“${text}”`
        tiles.appendChild(tile)
        while (tiles.children.length > 40) tiles.firstChild.remove()
        this.last = tile
        return tile
    }

    // The last tile was cut short (barge-in).
    cut() { this.last?.classList.add('cut') }
}

// The two pills top right: is steering on, and which LLM.
export function showStatus({ steering, llm, note }) {
    $('#steer-dot').className = `dot ${steering ? 'on' : 'warn'}`
    $('#steer-label').textContent = steering ? 'steering on' : 'steering off'
    $('#steer-label').parentElement.title = steering ? 'Steering: emotions change how the voice sounds' : `Plain voices: ${note || 'steering is off'}`
    $('#llm').textContent = llm
}

fetch('/status').then((r) => r.json()).then(showStatus).catch(() => {})

// -- chips -----------------------------------------------------------------------------------------

export function moodChip(el, m) {
    el.style.setProperty('--c', m.color)
    el.innerHTML = `<span class="emoji">${m.emoji}</span><span class="mname">${pretty(m.name)}</span>
        <span class="gain"><i style="width:${Math.round((m.gain || 0) * 100)}%"></i></span>`
    el.classList.remove('pop'); void el.offsetWidth; el.classList.add('pop')
}

export function dialChips(el, dials) {
    el.innerHTML = Object.entries(dials).map(([name, gain]) => {
        const m = look(name, gain)
        return `<span class="chip" title="${name} ${gain}">${m.emoji} ${pretty(name)}</span>`
    }).join('')
}

let toastTimer
export function toast(text, kind = 'error') {
    const el = $('#toast')
    el.textContent = text
    el.className = `show ${kind}`
    clearTimeout(toastTimer)
    toastTimer = setTimeout(() => el.classList.remove('show'), 4500)
}

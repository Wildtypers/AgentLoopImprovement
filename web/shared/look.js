// How each steering dial looks: an emoji and a color. Unknown dials get a neutral look.

const EMOTIONS = {
    affectionate: ['🥰', '#ff7eb6'], aggressive: ['😠', '#ff4d4d'], amazed: ['🤩', '#ffd43b'],
    angry: ['😡', '#ff3b3b'], angry_wow: ['🤬', '#ff2d55'], apologetic: ['🙏', '#8fa8ff'],
    confident: ['😎', '#13ef93'], curious: ['🤔', '#3ddcff'], elated: ['🥳', '#ffb020'],
    enthusiastic: ['🙌', '#ff9f1c'], enunciate: ['🗣️', '#c3f73a'], excited: ['⚡', '#ffcc00'],
    flirtatious: ['😉', '#ff6ac1'], frustrated: ['😤', '#ff6b3d'], humorous: ['😄', '#ffd166'],
    joyful: ['😊', '#ffe066'], laugh_wow: ['😂', '#ffb347'], panicked: ['😱', '#c77dff'],
    playful_animated: ['🤪', '#ff8fab'], playful_chill: ['😌', '#7ae7c7'], sad: ['😢', '#5b7cfa'],
    sarcastic: ['🙄', '#a3e635'], serene: ['🧘', '#6ee7b7'], serene_wow: ['🌊', '#38bdf8'],
    skeptical: ['🤨', '#94d82d'], sympathetic: ['🤗', '#f9a8d4'], terrified: ['😨', '#9d4edd'],
    tired: ['😴', '#7c8db5'], whisper: ['🤫', '#b4a7ff'], whisper_wow: ['🌙', '#9b8cff'],
}

const OTHERS = {
    accent_australia: '🇦🇺', accent_england: '🏴󠁧󠁢󠁥󠁮󠁧󠁿', accent_hongkong: '🇭🇰', accent_india: '🇮🇳',
    accent_ireland: '🇮🇪', accent_malaysia: '🇲🇾', accent_newzealand: '🇳🇿', accent_philippines: '🇵🇭',
    accent_scotland: '🏴󠁧󠁢󠁳󠁣󠁴󠁿', accent_singapore: '🇸🇬', accent_southafrica: '🇿🇦', accent_wales: '🏴󠁧󠁢󠁷󠁬󠁳󠁿',
    accent_westindies: '🌴', auctioneer: '🔨', chipmunks: '🐿️', cowboy: '🤠', deep_authoritative: '🎙️',
    dr_evil: '😈', dr_strangelove: '🧪', drunk: '🍺', drunk_cowboy: '🥃', golf_announcer: '⛳',
    horse_announcer: '🏇', nervous: '😬', old_timey_radio: '📻', out_of_breath: '🏃', phone: '📞',
    plugged_nose: '🤧', stadium_announcer: '🏟️', underwater: '🫧',
}

export const NEUTRAL = { name: 'neutral', emoji: '◯', color: '#8f9ac2', gain: 0 }

// {name, emoji, color, gain} for a dial.
export function look(name, gain = 1) {
    if (EMOTIONS[name]) return { name, emoji: EMOTIONS[name][0], color: EMOTIONS[name][1], gain }
    if (OTHERS[name]) return { name, emoji: OTHERS[name], color: '#e8e8f0', gain }
    return { ...NEUTRAL, name, gain }
}

export const isEmotion = (name) => name in EMOTIONS

// The emotion in a dials object ({sad: 0.6, accent_ireland: 0.7} -> sad), or NEUTRAL.
export function mood(dials = {}) {
    const name = Object.keys(dials).find(isEmotion)
    return name ? look(name, dials[name]) : NEUTRAL
}

export const pretty = (name) => name.replace(/^accent_/, '').replace(/_/g, ' ')

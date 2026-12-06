'use strict';

const byId = (id) => document.getElementById(id);
const form = byId('composer');
const input = byId('message');
const submit = byId('send');
const reset = byId('reset');
const reconnect = byId('reconnect');
const micButton = byId('microphone');
const spoken = byId('spoken-replies');
const player = byId('player');
const chat = byId('chat');
const welcome = byId('welcome');
const notice = byId('notice');
const partial = byId('partial');
const connection = byId('connection');
const feedback = byId('order-feedback');
const orderResult = byId('order-result');
const orderOutcome = byId('order-outcome');
const suggestions = [...document.querySelectorAll('.suggestion')];
const feedbackButtons = [...feedback.querySelectorAll('[data-feedback]')];
const outcomeLabels = {
  satisfied: 'Customer satisfied',
  dissatisfied: 'Customer dissatisfied',
  unrated: 'No satisfaction feedback recorded',
};
const directorSources = {rule: 'Rule-based review', llm: 'Model review', external: 'External review'};
const directorFields = {pace: 'Pace', voice: 'Voice', upsell_level: 'Upsell level'};
const dash = '—';
const percentage = new Intl.NumberFormat('en-US', {style: 'percent', maximumFractionDigits: 1});
const reviewDate = new Intl.DateTimeFormat(undefined, {month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit'});
const silentWave = 'UklGRiYAAABXQVZFZm10IBAAAAABAAEAgD4AAAB9AAACABAAZGF0YQIAAAAAAA==';
const silentFrame = new Int16Array(320).buffer;

let socket;
let connected = false;
let modelAvailable = false;
let micAvailable = false;
let audioAvailable = false;
let busy = false;
let resetting = false;
let playing = false;
let audioReady;
let soundVersion = 0;
let speakingBubble;
let latestReply;
let capture;
let micActive = false;
let micStopping = false;
let micVersion = 0;
let acousticTailUntil = 0;
let loadedProfile;
let directorSnapshot;
let directorRequest;
let directorTimer;
let directorRevision = 0;
let directorUnavailable = false;
let lastSteering;
let orderPhase = 'ordering';

function showNotice(message) {
  notice.textContent = message;
  notice.hidden = !message;
}

function showPartial(text = '') {
  partial.textContent = text;
  partial.hidden = !text;
}

function paintControls() {
  const closed = orderPhase === 'closed';
  const ready = connected && modelAvailable && !resetting && !closed;
  form.hidden = closed;
  input.disabled = !ready;
  submit.disabled = !ready || busy;
  suggestions.forEach((button) => { button.disabled = submit.disabled; });
  feedback.hidden = orderPhase !== 'feedback';
  feedbackButtons.forEach((button) => { button.disabled = submit.disabled; });
  orderResult.hidden = !closed;
  micButton.hidden = closed;
  micButton.disabled = !ready || !micAvailable || micStopping;
  micButton.setAttribute('aria-pressed', String(micActive));
  micButton.textContent = micStopping ? 'Stopping microphone…'
    : micActive ? 'Stop microphone' : capture ? 'Cancel microphone' : 'Use microphone';
  spoken.disabled = !connected || !audioAvailable;
  reset.disabled = !connected || resetting;
  reset.textContent = closed ? 'New order' : 'Start over';

  let state = 'Ready. Type a message or use the microphone.';
  if (!connected) state = connection.dataset.state === 'connecting' ? 'Connecting to the live agent…' : 'Connection closed.';
  else if (!modelAvailable) state = 'A language model key is required to start chatting.';
  else if (resetting) state = 'Starting a fresh conversation…';
  else if (playing) state = 'The café agent is speaking.';
  else if (closed) state = 'Conversation ended.';
  else if (busy) state = 'The café agent is responding…';
  else if (orderPhase === 'feedback') state = 'Waiting for your feedback.';
  else if (micActive) state = 'Listening for your turn.';
  else if (capture) state = 'Starting the microphone…';
  else if (!micAvailable) state = 'Ready. Type a message.';
  const turnStatus = byId('turn-status');
  if (turnStatus.textContent !== state) turnStatus.textContent = state;
}

function showOrder(order) {
  const {phase = 'ordering', outcome} = order || {};
  if (!['ordering', 'feedback', 'closed'].includes(phase)) return;
  const previous = orderPhase;
  orderPhase = phase;
  if (phase === 'closed') {
    const focused = document.activeElement;
    const focusRemoved = form.contains(focused) || feedback.contains(focused) || focused === micButton;
    const result = Object.hasOwn(outcomeLabels, outcome) ? outcome : 'unrated';
    orderResult.dataset.outcome = result;
    orderOutcome.textContent = outcomeLabels[result];
    if (previous !== 'closed') {
      stopMic(false);
      if (focusRemoved && !reset.disabled) reset.focus();
    }
  }
}

function setConnection(text, state) {
  connection.textContent = text;
  connection.dataset.state = state;
}

function send(message) {
  if (socket?.readyState !== WebSocket.OPEN) return false;
  socket.send(JSON.stringify(message));
  return true;
}

function element(tag, text, className) {
  const node = document.createElement(tag);
  node.textContent = text;
  if (className) node.className = className;
  return node;
}

function appendMessage(role, text, dials) {
  if (typeof text !== 'string' || !text.trim()) return;
  welcome.hidden = true;
  const bubble = element('div', '', `message ${role}`);
  bubble.append(
    element('p', role === 'user' ? 'You' : 'Café agent', 'message-label'),
    element('p', text, 'message-text'),
  );
  const chips = element('div', '', 'dials');
  for (const [name, gain] of Object.entries(dials || {})) {
    if (typeof gain === 'number' && Number.isFinite(gain) && gain > 0) {
      chips.append(element('span', `${name.replaceAll('_', ' ')} ${gain.toFixed(2)}`));
    }
  }
  if (chips.childElementCount) bubble.append(chips);
  chat.append(bubble);
  chat.scrollTop = chat.scrollHeight;
  return bubble;
}

function formatPace(value) {
  return Number.isFinite(value) ? `${value.toFixed(2)}×` : dash;
}

function formatPercent(value) {
  return Number.isFinite(value) ? percentage.format(value) : dash;
}

function formatDials(dials) {
  return Object.entries(dials || {})
    .filter(([, gain]) => Number.isFinite(gain))
    .map(([name, gain]) => `${name.replaceAll('_', ' ')} ${gain.toFixed(2)}`)
    .join(', ');
}

function optionalText(id, text) {
  const node = byId(id);
  const value = text || '';
  if (node.textContent !== value) node.textContent = value;
  node.hidden = !value;
}

function isSameProfile(left, right) {
  if (!left || !right) return false;
  if (left.id !== undefined && right.id !== undefined) return left.id === right.id;
  return left.version === right.version;
}

function paintProfile() {
  const active = directorSnapshot?.active_profile;
  const profile = active?.profile || loadedProfile?.profile;
  byId('profile-version').textContent = profile ? `v${profile.version}` : dash;
  byId('profile-source').textContent = active ? 'Active in database'
    : loadedProfile?.source === 'database' ? 'Loaded from database'
      : profile ? 'Initial profile' : 'Waiting for profile';
  byId('profile-voice').textContent = profile?.voice || dash;
  byId('profile-pace').textContent = formatPace(profile?.pace);
  byId('profile-upsell').textContent = formatPercent(profile?.upsell_level);
  for (const [field, dials] of [['base', profile?.base_dials], ['emotions', profile?.emotion_weights]]) {
    const text = formatDials(dials);
    byId(`profile-${field}`).textContent = text;
    byId(`profile-${field}-row`).hidden = !text;
  }

  const previous = lastSteering || (loadedProfile && {id: loadedProfile.id, version: loadedProfile.profile.version});
  const pending = active && previous && !isSameProfile({id: active.id, version: profile.version}, previous);
  optionalText('profile-change', pending ? `v${profile.version} is ready for the next reply.` : '');
}

function showProfile({type, profile, profile_source: source, profile_id: id}) {
  if (!profile) return;
  loadedProfile = {profile, source, id};
  if (type === 'profile') {
    const active = directorSnapshot?.active_profile;
    if (!active || !isSameProfile({id: active.id, version: active.profile.version}, {id, version: profile.version})) {
      directorSnapshot = null;
      directorRevision++;
      paintDirector();
      void refreshDirector();
      return;
    }
  }
  paintProfile();
}

function formatAdjustment(field, value) {
  if (field === 'pace') return formatPace(value);
  if (field === 'upsell_level') return formatPercent(value);
  if (Number.isFinite(value)) return value.toFixed(2);
  return typeof value === 'string' && value ? value : dash;
}

function paintDirector() {
  const decision = directorSnapshot?.decision;
  byId('director-decision').hidden = !decision;
  optionalText('director-status', directorUnavailable ? 'The saved review is temporarily unavailable.'
    : !directorSnapshot ? 'Checking for a saved review…'
      : !decision ? 'A review appears here after a trial publishes a steering profile.' : '');
  if (decision) {
    const savedAt = new Date(decision.created_at || NaN);
    const metadata = [directorSources[decision.source] || 'Saved review'];
    if (decision.id != null) metadata.push(`#${decision.id}`);
    if (!Number.isNaN(savedAt.valueOf())) metadata.push(reviewDate.format(savedAt));
    byId('decision-source').textContent = metadata.join(' · ');
    const trial = decision.trial;
    const metrics = [];
    if (trial?.day != null) metrics.push(`Day ${trial.day}`);
    if (Number.isFinite(trial?.n_orders)) metrics.push(`${trial.n_orders} ${trial.n_orders === 1 ? 'order' : 'orders'}`);
    if (Number.isFinite(trial?.mean_sat)) metrics.push(`${formatPercent(trial.mean_sat)} satisfaction`);
    if (Number.isFinite(trial?.objective)) metrics.push(`${trial.objective.toFixed(3)} objective`);
    optionalText('decision-trial', metrics.join(' · '));
    optionalText('decision-rationale', decision.rationale);

    const changes = (Array.isArray(decision.changes) ? decision.changes : []).map(({field, dial, before, after}) => {
      const row = element('div', '');
      const label = (dial || directorFields[field] || field || 'Steering setting').replaceAll('_', ' ');
      row.append(element('dt', label), element('dd', `${formatAdjustment(field, before)} → ${formatAdjustment(field, after)}`));
      return row;
    });
    const adjustments = byId('decision-changes');
    adjustments.replaceChildren(...changes);
    adjustments.hidden = !changes.length;

    const validation = [];
    if (decision.validation?.clamped > 0) validation.push(`${decision.validation.clamped} limited`);
    if (decision.validation?.dropped > 0) validation.push(`${decision.validation.dropped} dropped`);
    optionalText('decision-validation', validation.length ? `${validation.join(' · ')} during validation`
      : !changes.length ? 'Kept the prior steering settings.' : '');
    optionalText('decision-fallback', decision.fallback ? `Used trial #${decision.fallback.trial_id} as the baseline.` : '');
    optionalText('decision-effect', decision.expected_effect);
    optionalText('decision-error', decision.reviewer_error);
  }
  paintProfile();
}

async function refreshDirector() {
  if (directorRequest) return;
  const revision = directorRevision;
  const controller = new AbortController();
  directorRequest = controller;
  const timeout = window.setTimeout(() => controller.abort(), 5_000);
  try {
    const response = await fetch('/api/live/director', {cache: 'no-store', signal: controller.signal});
    if (!response.ok) throw new Error('Director snapshot unavailable');
    const snapshot = await response.json();
    if (revision === directorRevision) {
      directorSnapshot = snapshot;
      directorUnavailable = false;
      paintDirector();
    }
  } catch {
    if (revision === directorRevision) {
      directorUnavailable = true;
      paintDirector();
    }
  } finally {
    window.clearTimeout(timeout);
    directorRequest = null;
  }
}

function paintLastSteering() {
  byId('last-steering-empty').hidden = !!lastSteering;
  byId('last-steering').hidden = !lastSteering;
  if (lastSteering) {
    const {version, voice, pace, upsell, dials, audio, done} = lastSteering;
    byId('last-steering-version').textContent = version == null ? dash : `v${version}`;
    byId('last-steering-voice').textContent = audio?.audio_voice || voice || dash;
    byId('last-steering-pace').textContent = formatPace(pace);
    byId('last-steering-upsell').textContent = formatPercent(upsell);
    byId('last-steering-dials').textContent = formatDials(dials) || 'Default';
    byId('last-steering-audio').textContent = audio?.audio_steered ? 'Deepgram steering'
      : audio ? `Deepgram · ${formatPace(audio.audio_pace)} playback`
        : done ? 'Text only' : 'Reply ready';
    byId('last-audio-dials-row').hidden = !audio?.audio_dials;
    byId('last-audio-dials').textContent = formatDials(audio?.audio_dials) || 'Default';
  }
  paintProfile();
}

function finishAudio() {
  if (!playing) return;
  playing = false;
  acousticTailUntil = performance.now() + 550;
  if (speakingBubble) delete speakingBubble.dataset.speaking;
  speakingBubble = null;
  paintControls();
}

function stopAudio() {
  soundVersion++;
  if (!playing) return;
  player.pause();
  player.removeAttribute('src');
  finishAudio();
}

function primeAudio() {
  if (!audioAvailable || !spoken.checked || audioReady) return;
  player.src = `data:audio/wav;base64,${silentWave}`;
  audioReady = player.play().then(() => true, () => {
    audioReady = undefined;
    if (spoken.checked) showNotice('The browser blocked sound. Turn spoken replies on again to retry.');
    return false;
  });
}

async function playAudio(event) {
  if (!spoken.checked || !event.audio || !audioReady) return;
  const version = ++soundVersion;
  if (!await audioReady || soundVersion !== version || !spoken.checked) return;
  const pace = typeof event.audio_pace === 'number' && event.audio_pace > 0 ? event.audio_pace : 1;
  player.src = `data:audio/wav;base64,${event.audio}`;
  player.preservesPitch = true;
  player.defaultPlaybackRate = player.playbackRate = pace;
  playing = true;
  speakingBubble = latestReply;
  if (speakingBubble) speakingBubble.dataset.speaking = 'true';
  paintControls();
  try {
    await player.play();
  } catch {
    if (soundVersion === version) {
      finishAudio();
      showNotice('This reply could not be played. You can read it in the conversation.');
    }
  }
}

function stopMic(notify = true) {
  const old = capture;
  micVersion++;
  capture = null;
  micActive = false;
  micStopping = Boolean(notify && old?.requested && send({type: 'mic', enabled: false}));
  if (old) {
    if (old.worklet) old.worklet.port.onmessage = null;
    old.stream?.getTracks().forEach((track) => track.stop());
    old.source?.disconnect();
    old.worklet?.disconnect();
    old.context.close().catch(() => {});
  }
  showPartial();
  paintControls();
}

async function startMic() {
  if (!navigator.mediaDevices?.getUserMedia || typeof AudioWorkletNode === 'undefined') {
    showNotice('Microphone access is unavailable in this browser. You can type a message.');
    return;
  }
  showNotice('');
  primeAudio();
  const version = ++micVersion;
  let current;
  try {
    const context = new AudioContext();
    current = {context, requested: false};
    capture = current;
    paintControls();
    const resuming = context.resume();
    const requesting = navigator.mediaDevices.getUserMedia({
      audio: {echoCancellation: true, noiseSuppression: true, autoGainControl: true},
    }).then((stream) => {
      if (version !== micVersion) stream.getTracks().forEach((track) => track.stop());
      else current.stream = stream;
    });
    await Promise.all([resuming, requesting]);
    if (version !== micVersion) return;
    await context.audioWorklet.addModule('/assets/live-mic.js');
    if (version !== micVersion) return;
    const source = context.createMediaStreamSource(current.stream);
    const worklet = new AudioWorkletNode(context, 'cafe-mic', {channelCount: 1});
    current.source = source;
    current.worklet = worklet;
    worklet.port.onmessage = ({data}) => {
      if (!micActive || version !== micVersion || socket?.readyState !== WebSocket.OPEN || socket.bufferedAmount > 32000) return;
      const quiet = busy || playing || resetting || performance.now() < acousticTailUntil;
      socket.send(quiet ? silentFrame : data);
    };
    source.connect(worklet);
    worklet.connect(context.destination);
    current.requested = send({type: 'mic', enabled: true, audio: spoken.checked});
    if (!current.requested) stopMic(false);
  } catch {
    if (version !== micVersion) return;
    stopMic(false);
    showNotice('The microphone could not start. You can type a message.');
  }
}

function sendText(text) {
  const message = text.trim();
  if (!message || !connected || !modelAvailable || busy || resetting || orderPhase === 'closed') return;
  showNotice('');
  stopAudio();
  primeAudio();
  if (send({type: 'text', text: message, audio: spoken.checked && audioAvailable})) {
    input.value = '';
    busy = true;
    paintControls();
  }
}

function handleEvent(event) {
  if (resetting && event.type === 'order' && event.phase !== 'ordering') return;
  if (resetting && !['ready', 'profile', 'reset', 'error', 'mic', 'model', 'order'].includes(event.type)) return;
  if (event.type === 'ready' || event.type === 'model') byId('model').textContent = event.model || '—';
  switch (event.type) {
    case 'ready':
      connected = true;
      modelAvailable = event.llm_available;
      micAvailable = event.mic_available;
      audioAvailable = event.audio_available;
      setConnection('Connected', 'online');
      reconnect.hidden = true;
      showProfile(event);
      showOrder(event.order);
      break;
    case 'order':
      showOrder(event);
      break;
    case 'profile':
      showProfile(event);
      break;
    case 'mic':
      if (!event.enabled || orderPhase === 'closed') stopMic(false);
      else if (capture) micActive = true;
      break;
    case 'partial':
      if (micActive) showPartial(event.text);
      break;
    case 'user':
      showPartial();
      appendMessage('user', event.text);
      busy = true;
      break;
    case 'thinking':
      busy = true;
      break;
    case 'reply': {
      latestReply = appendMessage('agent', event.text, event.dials);
      const steering = event.steering || {};
      lastSteering = {
        id: steering.profile_id,
        version: event.profile_version,
        voice: steering.voice,
        pace: steering.pace,
        upsell: steering.upsell_level,
        dials: event.dials,
      };
      paintLastSteering();
      break;
    }
    case 'audio':
      if (lastSteering) {
        lastSteering.audio = event;
        paintLastSteering();
      }
      void playAudio(event);
      break;
    case 'done':
      busy = false;
      if (lastSteering && !lastSteering.done) {
        lastSteering.done = true;
        paintLastSteering();
      }
      break;
    case 'reset':
      busy = resetting = false;
      showOrder(event.order);
      latestReply = null;
      lastSteering = null;
      paintLastSteering();
      chat.replaceChildren(welcome);
      welcome.hidden = false;
      break;
    case 'error':
      showNotice(event.message || 'The live café could not finish that turn.');
      if (event.scope === 'mic') stopMic(false);
      if (event.scope === 'input') {
        busy = resetting = false;
      }
      break;
  }
  paintControls();
  if (event.type === 'reset' && document.activeElement === reset && !input.disabled) input.focus();
}

function connect() {
  if (directorTimer === undefined) {
    directorTimer = window.setInterval(refreshDirector, 2_500);
    void refreshDirector();
  }
  setConnection('Connecting', 'connecting');
  reconnect.hidden = true;
  showNotice('');
  paintControls();
  const url = new URL('/ws/live', window.location.href);
  url.protocol = url.protocol === 'https:' ? 'wss:' : 'ws:';
  const current = new WebSocket(url);
  socket = current;
  current.addEventListener('message', ({data}) => {
    if (socket === current) handleEvent(JSON.parse(data));
  });
  current.addEventListener('close', () => {
    if (socket !== current) return;
    connected = busy = resetting = false;
    stopMic(false);
    stopAudio();
    setConnection('Disconnected', 'offline');
    reconnect.hidden = false;
    paintControls();
  });
}

form.addEventListener('submit', (event) => {
  event.preventDefault();
  sendText(input.value);
});
suggestions.forEach((button) => button.addEventListener('click', () => sendText(button.textContent)));
feedbackButtons.forEach((button) => button.addEventListener('click', () => {
  if (orderPhase === 'feedback') sendText(button.dataset.feedback);
}));
micButton.addEventListener('click', () => capture ? stopMic() : void startMic());
spoken.addEventListener('change', () => {
  if (spoken.checked) primeAudio();
  else stopAudio();
  if (capture?.requested) send({type: 'mic', enabled: true, audio: spoken.checked});
});
player.addEventListener('ended', finishAudio);
player.addEventListener('error', () => {
  if (!playing) return;
  finishAudio();
  showNotice('This reply could not be played. You can read it in the conversation.');
});
reset.addEventListener('click', () => {
  if (!send({type: 'reset'})) return;
  resetting = true;
  stopAudio();
  showPartial();
  showNotice('');
  input.value = '';
  paintControls();
});
reconnect.addEventListener('click', connect);
window.addEventListener('pagehide', () => {
  window.clearInterval(directorTimer);
  directorTimer = undefined;
  directorRequest?.abort();
  stopMic(false);
  stopAudio();
  socket?.close();
});

connect();

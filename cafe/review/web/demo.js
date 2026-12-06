'use strict';

const form = document.getElementById('controls');
const customerControl = document.getElementById('scenario');
const drinkControl = document.getElementById('drink');
const reviewerControl = document.getElementById('reviewer');
const dialogueControl = document.getElementById('dialogue');
const playbackControl = document.getElementById('playback');
const audioPlayer = document.getElementById('audio-player');
const audioNotice = document.getElementById('audio-notice');
const runButton = document.getElementById('run');
const status = document.getElementById('connection');
const architecture = document.getElementById('architecture');
const architectureStatus = document.getElementById('architecture-status');
const architectureSteps = Array.from(architecture?.querySelectorAll('[data-step]') || []);
const error = document.getElementById('error');
const comparison = document.getElementById('comparison');
const scoreGuide = document.getElementById('score-guide');
const scoreScroll = document.getElementById('score-scroll');
const scoreRows = document.getElementById('trial-scores');
const trialProgress = document.getElementById('trial-progress');
const summary = document.getElementById('summary');
const review = document.getElementById('review');
const reviewBody = document.getElementById('review-body');
const reviewSelection = document.getElementById('review-selection');
const stages = {baseline: document.getElementById('baseline'), winner: document.getElementById('winner')};
const scoredTrials = new Map();
const money = new Intl.NumberFormat('en-US', {style: 'currency', currency: 'USD'});
const percent = new Intl.NumberFormat('en-US', {style: 'percent', maximumFractionDigits: 1});
const silentWave = 'UklGRiYAAABXQVZFZm10IBAAAAABAAEAgD4AAAB9AAACABAAZGF0YQIAAAAAAA==';

let socket;
let connecting = false;
let ready = false;
let running = false;
let configured = false;
let ran = false;
let scenarios = [];
let satisfactionFloor;
let eventQueue = Promise.resolve();
let generation = 0;
let audioReady;
let settleAudio;

function element(tag, text, className) {
  const node = document.createElement(tag);
  if (text != null) node.textContent = text;
  if (className) node.className = className;
  return node;
}

function displayName(name) {
  if (name === 'upsell_level') return 'Upsell rate';
  return name.replaceAll('_', ' ').replace(/^./, (letter) => letter.toUpperCase());
}

function profileSettings(profile) {
  const settings = [`Pace ${profile.pace.toFixed(2)}×`, `Upsell rate ${percent.format(profile.upsell_level)}`];
  for (const [name, gain] of Object.entries({...profile.emotion_weights, ...profile.base_dials})) {
    if (gain !== 0) settings.push(`${displayName(name)} ${gain.toFixed(2)}`);
  }
  return settings;
}

function setStatus(text, state) {
  status.textContent = text;
  status.dataset.state = state;
}

function setArchitectureStage(stage, message) {
  if (!architecture || !architectureStatus) return;
  if (architecture.dataset.stage === stage && architectureStatus.textContent === message) return;

  architecture.dataset.stage = stage;
  architectureStatus.textContent = message;
  const currentStep = {score: 'director', replay: 'agent'}[stage] || stage;
  const active = architectureSteps.findIndex((step) => step.dataset.step === currentStep);
  architectureSteps.forEach((step, index) => {
    step.removeAttribute('aria-current');
    if (stage === 'complete') step.dataset.state = 'complete';
    else if (index === active) {
      step.dataset.state = 'active';
      step.setAttribute('aria-current', 'step');
    } else if (index < active || stage === 'replay') step.dataset.state = 'seen';
    else delete step.dataset.state;
  });
}

function controls() {
  customerControl.disabled = drinkControl.disabled = running || !configured;
  reviewerControl.disabled = dialogueControl.disabled = playbackControl.disabled = running;
  runButton.disabled = running || connecting;
  let label = ran ? 'Run again' : 'Run simulation';
  if (running) label = 'Simulation running';
  else if (connecting) label = 'Connecting…';
  else if (!configured) label = 'Retry connection';
  runButton.replaceChildren(label);
  if (!running && !connecting && configured) {
    const arrow = element('span', '→');
    arrow.setAttribute('aria-hidden', 'true');
    runButton.append(arrow);
  }
}

function fillOptions(select, items, label) {
  const current = select.value;
  select.replaceChildren(...items.map((item) => {
    const option = element('option', label(item));
    option.value = item.id;
    return option;
  }));
  if (items.some((item) => item.id === current)) select.value = current;
}

function updateDescription() {
  const selected = scenarios.find((item) => item.id === customerControl.value);
  document.getElementById('scenario-description').textContent = selected?.description || '';
}

function updateDialogueDescription() {
  document.getElementById('dialogue-description').hidden = dialogueControl.value !== 'llm';
}

function stopPlayback() {
  generation += 1;
  settleAudio?.();
  audioPlayer.pause();
  audioPlayer.removeAttribute('src');
  audioReady = undefined;
  eventQueue = Promise.resolve();
}

function warnAudio(message) {
  audioNotice.textContent = message;
  audioNotice.hidden = false;
}

function primePlayback() {
  audioNotice.hidden = true;
  if (playbackControl.value !== 'deepgram') return;
  // A silent WAV unlocks this element during the trusted form submission.
  const current = generation;
  audioPlayer.src = `data:audio/wav;base64,${silentWave}`;
  audioReady = audioPlayer.play().then(() => true, () => {
    if (generation === current) warnAudio('The browser blocked audio playback. The transcript is available below.');
    return false;
  });
}

async function playUtterance(event, message, current) {
  if (event.audio_error) warnAudio(event.audio_error);
  if (!event.audio || !await audioReady || generation !== current) return;

  await new Promise((resolve) => {
    function finish() {
      audioPlayer.removeEventListener('ended', finish);
      audioPlayer.removeEventListener('error', failClip);
      delete message.dataset.speaking;
      if (settleAudio === finish) settleAudio = undefined;
      resolve();
    }

    function failClip() {
      warnAudio('This line could not be played. Its text is available below.');
      finish();
    }

    const pace = event.audio_pace ?? 1;
    audioPlayer.src = `data:audio/wav;base64,${event.audio}`;
    audioPlayer.defaultPlaybackRate = audioPlayer.playbackRate = pace;
    audioPlayer.preservesPitch = true;
    message.dataset.speaking = 'true';
    settleAudio = finish;
    audioPlayer.addEventListener('ended', finish);
    audioPlayer.addEventListener('error', failClip);
    audioPlayer.play().catch(() => {
      if (settleAudio === finish) failClip();
    });
  });
}

function resetStage() {
  setArchitectureStage('customer', 'Preparing the baseline trial');
  scoredTrials.clear();
  scoreRows.replaceChildren();
  scoreScroll.hidden = true;
  comparison.hidden = false;
  trialProgress.textContent = 'Starting the baseline trial…';
  for (const [slot, stage] of Object.entries(stages)) {
    stage.dataset.state = 'waiting';
    stage.querySelector('[data-profile]').hidden = true;
    stage.querySelector('[data-settings]').hidden = true;
    stage.querySelector('[data-dialogue-notice]').hidden = true;
    stage.querySelector('[data-chat]').replaceChildren(element('p', slot === 'baseline'
      ? 'Starting the baseline order.' : 'Waiting for the selected profile.', 'empty'));
    stage.querySelector('[data-result]').hidden = true;
  }
  review.dataset.state = 'waiting';
  reviewBody.replaceChildren(element('p', 'The Director reviews the baseline outcomes after the Café subagent serves the order.', 'empty'));
  clearSelection();
  summary.hidden = true;
}

function startTrial({slot, day, profile, orders_per_day: ordersPerTrial}) {
  const stage = stages[slot];
  stage.dataset.state = 'running';
  const profileBadge = stage.querySelector('[data-profile]');
  profileBadge.textContent = `Profile v${profile.version}`;
  profileBadge.hidden = false;
  const settings = stage.querySelector('[data-settings]');
  settings.replaceChildren(...profileSettings(profile).map((setting) => element('span', setting, 'setting')));
  settings.hidden = false;
  if (dialogueControl.value === 'rule') showDialogue({slot, source: 'rule'});
  stage.querySelector('[data-chat]').replaceChildren();
  if (slot === 'baseline') {
    setArchitectureStage('customer', `Baseline running · ${ordersPerTrial} matched orders`);
    scoreGuide.textContent = `Each trial uses the same ${ordersPerTrial} simulated orders. The objective balances profit and satisfaction. Trials that reach ${percent.format(satisfactionFloor)} satisfaction rank first.`;
    trialProgress.textContent = 'Showing the baseline conversation…';
    setStatus('Baseline running', 'active');
  } else {
    setArchitectureStage('director', day === 1
      ? 'Director kept the starting profile'
      : `Director applied profile v${profile.version} to the Café subagent`);
    const selection = scoredTrials.get(day);
    showSelection(scoredTrials.get(1), selection);
    review.dataset.state = 'complete';
    const {row} = selection;
    row.dataset.selected = 'true';
    const link = element('a', 'Selected order', 'selected-trial');
    link.href = '#winner';
    row.cells[0].append(link);
    trialProgress.textContent = day === 1
      ? 'Showing the Café subagent with its starting profile.'
      : `Showing the Café subagent with the Director’s selected profile from trial ${day}.`;
    setStatus('Selected order', 'active');
  }
}

function showDialogue({slot, source, message}) {
  const stage = stages[slot];
  const settings = stage.querySelector('[data-settings]');
  let badge = settings.querySelector('[data-dialogue-source]');
  if (!badge) {
    badge = element('span', undefined, 'setting');
    settings.append(badge);
  }
  badge.dataset.dialogueSource = source;
  badge.textContent = source === 'llm' ? 'AI-rephrased dialogue' : 'Scripted dialogue';
  const notice = stage.querySelector('[data-dialogue-notice]');
  notice.textContent = message || '';
  notice.hidden = !message;
}

function addUtterance({slot, speaker, text, dials, audio_voice: voice}) {
  const chat = stages[slot].querySelector('[data-chat]');
  const nearBottom = chat.scrollHeight - chat.scrollTop - chat.clientHeight < 45;
  const customer = speaker === 'customer';
  if (!customer) {
    if (slot === 'baseline') setArchitectureStage('agent', 'Café subagent serves with the starting profile');
    else setArchitectureStage('replay', 'Café subagent serves again with the selected profile');
  }
  const message = element('div', undefined, customer ? 'message customer' : 'message');
  const heading = element('div', undefined, 'speaker-row');
  heading.append(element('span', customer ? 'Customer' : 'Café subagent', 'speaker'));
  if (voice) heading.append(element('span', voice, 'voice'));
  message.append(heading, element('p', text));
  const activeDials = Object.entries(dials || {}).filter(([, gain]) => gain > 0);
  if (activeDials.length) {
    const chips = element('div', undefined, 'message-dials');
    for (const [name, gain] of activeDials) {
      chips.append(element('span', `${displayName(name)} ${gain.toFixed(2)}`, 'dial'));
    }
    message.append(chips);
  }
  chat.append(message);
  if (nearBottom) chat.scrollTop = chat.scrollHeight;
  return message;
}

function showResult({slot, order, summary: trial, completed_orders: completed}) {
  const stage = stages[slot];
  stage.dataset.state = 'complete';
  const result = stage.querySelector('[data-result]');
  const title = order.completed ? `Order completed${order.rating == null ? '' : ` · ${order.rating}/5 rating`}` : 'Customer walked out';
  const outcome = element('p', title, order.completed ? 'outcome' : 'outcome walkout');
  const quote = order.review_text ? element('p', `“${order.review_text}”`, 'customer-review') : null;
  const metrics = element('dl', undefined, 'metrics');
  for (const [label, value] of [
    ['Orders completed', `${completed}/${trial.n_orders}`],
    ['Mean satisfaction', percent.format(trial.mean_sat)],
    ['Profit / order', money.format(trial.mean_profit)],
    ['Objective score', trial.objective.toFixed(3)],
  ]) {
    const metric = element('div');
    metric.append(element('dt', label), element('dd', value));
    metrics.append(metric);
  }
  result.replaceChildren(outcome);
  if (quote) result.append(quote);
  result.append(metrics);
  result.hidden = false;
  if (slot === 'baseline') {
    setArchitectureStage('score', 'Director received the baseline outcomes');
    review.dataset.state = 'running';
    trialProgress.textContent = 'Director reviewing the baseline profile…';
    setStatus('Reviewing baseline', 'active');
    const evidence = `${completed}/${trial.n_orders} orders completed · ${percent.format(trial.mean_sat)} satisfaction`;
    reviewBody.replaceChildren(element('p', `Baseline evidence · ${evidence}`, 'review-evidence'));
  }
}

function changeList(previous, next) {
  const rows = [];
  function add(name, before, after) {
    const format = name === 'upsell_level' ? percent.format : (value) => `${value.toFixed(2)}${name === 'pace' ? '×' : ''}`;
    if (before !== after) rows.push([displayName(name), `${format(before)} → ${format(after)}`]);
  }
  for (const field of ['pace', 'upsell_level']) add(field, previous[field], next[field]);
  for (const field of ['base_dials', 'emotion_weights']) {
    const before = previous[field];
    const after = next[field];
    const names = new Set([...Object.keys(before), ...Object.keys(after)]);
    for (const name of names) add(name, before[name] ?? 0, after[name] ?? 0);
  }
  return rows;
}

function changeDetails(rows) {
  const details = element('ul', undefined, 'changes');
  for (const [label, value] of rows) {
    const line = element('li');
    line.append(element('strong', label), element('span', value));
    details.append(line);
  }
  return details;
}

function clearSelection() {
  if (!reviewSelection) return;
  reviewSelection.hidden = true;
  reviewSelection.replaceChildren();
}

function showSelection(baseline, selection) {
  if (!reviewSelection) return;
  const from = baseline.profile;
  const to = selection.profile;
  reviewSelection.replaceChildren(element('h3', baseline === selection
    ? 'Starting profile retained'
    : 'Applied to the Café subagent', 'review-title'));
  if (baseline === selection) {
    reviewSelection.append(element('p', `Profile v${from.version} had the best result.`, 'selection-profile'));
  } else {
    reviewSelection.append(element('p', `Profile v${from.version} → v${to.version}`, 'selection-profile'));
    const changes = changeList(from, to);
    if (changes.length) reviewSelection.append(changeDetails(changes));
  }

  const impact = element('dl', undefined, 'selection-impact');
  for (const [label, before, after] of [
    ['Orders completed', `${baseline.completed}/${baseline.score.n_orders}`, `${selection.completed}/${selection.score.n_orders}`],
    ['Mean satisfaction', percent.format(baseline.score.mean_sat), percent.format(selection.score.mean_sat)],
  ]) {
    const metric = element('div');
    metric.append(element('dt', label), element('dd', before === after ? after : `${before} → ${after}`));
    impact.append(metric);
  }
  reviewSelection.append(impact);
  reviewSelection.hidden = false;
}

function showTrialScore({day, round, base_day: baseDay, label, profile, summary: score, completed_orders: completed}) {
  const row = element('tr');
  row.id = `score-trial-${day}`;
  row.tabIndex = -1;
  const heading = element('th');
  heading.scope = 'row';
  heading.append(
    element('span', label, 'trial-label'),
    element('span', `${round ? `Round ${round} · ` : ''}Trial ${day} · Profile v${profile.version}`, 'trial-meta'),
  );

  const settings = element('td', undefined, 'trial-settings');
  const base = scoredTrials.get(baseDay);
  if (base) {
    settings.append(element('span', `From trial ${baseDay}`, 'trial-meta'));
    for (const [name, change] of changeList(base.profile, profile)) {
      settings.append(element('span', `${name} ${change}`));
    }
  } else {
    settings.append(...profileSettings(profile).map((setting) => element('span', setting)));
  }

  const satisfaction = element('td', percent.format(score.mean_sat));
  if (!score.valid) satisfaction.append(element('span', 'Below target', 'below-target'));
  row.append(heading, settings,
    element('td', `${completed}/${score.n_orders}`), satisfaction,
    element('td', money.format(score.mean_profit)), element('td', score.objective.toFixed(3), 'objective-score'),
  );
  scoredTrials.set(day, {profile, row, score, completed});
  scoreRows.append(row);
  scoreScroll.hidden = false;

  if (round) {
    setArchitectureStage('director', `Round ${round} · Comparing steering profiles`);
    trialProgress.textContent = `Round ${round} · Trial ${day} scored · ${label}`;
    setStatus(`Round ${round}`, 'active');
  }
}

function showReview({source, rationale, expected_effect: expected, previous_profile: previous,
  profile, reviewer_error: reviewerError}) {
  setArchitectureStage('director', 'Baseline reviewed · Testing adjustments');
  const entry = element('div');
  const sourceLabel = {rule: 'Local rules', external: 'External reviewer', llm: 'LLM reviewer'}[source] || 'Reviewer';
  entry.append(element('p', `Initial proposal · ${sourceLabel}`, 'review-source'));
  if (rationale) entry.append(element('p', rationale, 'review-text'));
  const rows = changeList(previous, profile);
  if (rows.length) {
    entry.append(changeDetails(rows));
  } else {
    entry.append(element('p', 'The reviewer suggested keeping the baseline settings.', 'review-text'));
  }
  if (expected && source !== 'rule') entry.append(element('p', expected, 'expected-effect'));
  if (reviewerError) entry.append(element('p', reviewerError, 'review-warning'));
  reviewBody.append(entry);
}

function finish({winner_day: winnerDay, trials_run: trialsRun, rounds_run: roundsRun, stop_reason: stopReason}) {
  running = false;
  ready = false;
  ran = true;
  controls();
  setStatus('Search complete', 'complete');
  const decision = winnerDay === 1 ? 'Starting profile retained' : `Director selected trial ${winnerDay} of ${trialsRun}`;
  setArchitectureStage('complete', decision);
  const {profile, row, score} = scoredTrials.get(winnerDay);
  const selection = winnerDay === 1 ? 'Retained the baseline' : `Selected trial ${winnerDay}`;
  const target = score.valid ? '' : ' Every trial was below the satisfaction target.';
  const link = element('a', 'View selected trial');
  link.href = `#${row.id}`;
  summary.replaceChildren(`${selection} (profile v${profile.version}) with an objective score of ${score.objective.toFixed(3)}.${target} `, link);
  const rounds = roundsRun ? ` over ${roundsRun} ${roundsRun === 1 ? 'round' : 'rounds'}` : '';
  const reason = stopReason === 'round_limit' ? 'The search reached its round limit.' : 'The last round found no improvement.';
  trialProgress.textContent = `Scored ${trialsRun} ${trialsRun === 1 ? 'trial' : 'trials'}${rounds}. ${reason}`;
  summary.hidden = false;
}

function fail(message) {
  stopPlayback();
  running = false;
  connecting = false;
  ready = false;
  controls();
  setStatus('Connection issue', 'error');
  setArchitectureStage('error', 'Simulation interrupted');
  clearSelection();
  error.textContent = message;
  error.hidden = false;
}

function sendStart() {
  socket.send(JSON.stringify({type: 'start', scenario: customerControl.value, drink: drinkControl.value,
    review_mode: reviewerControl.value, dialogue_mode: dialogueControl.value,
    audio: playbackControl.value === 'deepgram'}));
}

function configure(event) {
  connecting = false;
  ready = configured = true;
  scenarios = event.scenarios;
  satisfactionFloor = event.satisfaction_floor;
  fillOptions(customerControl, event.scenarios, (item) => item.label);
  fillOptions(drinkControl, event.drinks, (item) => `${item.label} · ${money.format(item.price)}`);
  document.getElementById('reviewer-field').hidden = !event.external_available;
  if (!event.external_available) reviewerControl.value = 'rule';
  document.getElementById('dialogue-field').hidden = !event.llm_available;
  if (!event.llm_available) dialogueControl.value = 'rule';
  document.getElementById('playback-field').hidden = false;
  const deepgram = playbackControl.querySelector('option[value="deepgram"]');
  deepgram.disabled = !event.audio_available;
  deepgram.textContent = event.audio_available ? 'Deepgram voices' : 'Deepgram voices (key required)';
  if (!event.audio_available) playbackControl.value = 'text';
  updateDescription();
  updateDialogueDescription();
  controls();
  if (running) sendStart();
  else {
    setArchitectureStage('idle', 'Ready for a simulation');
    setStatus('Ready', 'waiting');
  }
}

function connect() {
  connecting = true;
  ready = false;
  setStatus('Connecting', 'waiting');
  controls();
  const endpoint = new URL('/ws/demo', window.location.href);
  endpoint.protocol = endpoint.protocol === 'https:' ? 'wss:' : 'ws:';
  const connection = new WebSocket(endpoint);
  socket = connection;
  let receivedConclusion = false;
  connection.addEventListener('message', ({data}) => {
    if (socket !== connection) return;
    const event = JSON.parse(data);
    if (event.type === 'ready') {
      if (!Number.isFinite(event.satisfaction_floor)) {
        receivedConclusion = true;
        configured = false;
        fail('Restart the café server, then refresh this page to load the updated simulation.');
        connection.close();
        return;
      }
      configure(event);
      return;
    }
    if (event.type === 'finished' || event.type === 'error') receivedConclusion = true;
    const current = generation;
    eventQueue = eventQueue.then(async () => {
      if (socket !== connection || current !== generation) return;
      switch (event.type) {
        case 'trial': startTrial(event); break;
        case 'trial_score': showTrialScore(event); break;
        case 'dialogue': showDialogue(event); break;
        case 'utterance': await playUtterance(event, addUtterance(event), current); break;
        case 'result': showResult(event); break;
        case 'review': showReview(event); break;
        case 'finished': finish(event); break;
        case 'error': fail(event.message || 'The simulation could not complete. Try running it again.'); break;
      }
    }).catch(() => {
      if (socket === connection && current === generation) fail('The demo could not display a response. Try running it again.');
    });
  });
  connection.addEventListener('close', () => {
    if (socket !== connection) return;
    ready = false;
    if (!receivedConclusion && (running || connecting)) {
      fail('The demo server disconnected. Try again while the café server is running.');
    }
  });
}

form.addEventListener('submit', (event) => {
  event.preventDefault();
  if (running || connecting) return;
  error.hidden = true;
  if (!configured) {
    connect();
    return;
  }
  running = true;
  stopPlayback();
  primePlayback();
  resetStage();
  controls();
  if (ready && socket.readyState === WebSocket.OPEN) sendStart();
  else connect();
});
customerControl.addEventListener('change', updateDescription);
dialogueControl.addEventListener('change', updateDialogueDescription);
connect();

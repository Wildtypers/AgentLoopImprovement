const $ = (id) => document.getElementById(id);
const dash = '—';
const interval = 2500;
const count = new Intl.NumberFormat();
const currency = new Intl.NumberFormat(undefined, {style: 'currency', currency: 'USD'});
const percent = new Intl.NumberFormat(undefined, {style: 'percent', maximumFractionDigits: 1});
const time = new Intl.DateTimeFormat(undefined, {hour: 'numeric', minute: '2-digit', second: '2-digit'});
const dateTime = new Intl.DateTimeFormat(undefined, {month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit'});
const tables = [...$('tabs').querySelectorAll('button')];

let state;
let table = 'trials';
let selected = null;
let tableSignature;
let detailSignature;

function element(tag, value, className) {
  const item = document.createElement(tag);
  if (className) item.className = className;
  if (value !== undefined) item.textContent = value;
  return item;
}

function text(id, value) {
  if ($(id).textContent !== value) $(id).textContent = value;
}

function number(value, format) {
  return Number.isFinite(value) ? format(value) : dash;
}

function fixed(value, digits = 2) { return number(value, (v) => v.toFixed(digits)); }
function money(value) { return number(value, (v) => currency.format(v)); }
function percentage(value) { return number(value, (v) => percent.format(v)); }
function whole(value) { return number(value, (v) => count.format(v)); }
function id(value) { return number(value, (v) => `#${v}`); }
function version(value) { return number(value, (v) => `v${v}`); }

function timestamp(value, format = dateTime) {
  if (!value) return '';
  // SQLite CURRENT_TIMESTAMP uses UTC and omits the timezone suffix.
  const normalized = /^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d$/.test(value) ? `${value.replace(' ', 'T')}Z` : value;
  const date = new Date(normalized);
  return Number.isNaN(date.valueOf()) ? '' : format.format(date);
}

function pill(label, tone) {
  const item = element('span', label, 'pill');
  item.dataset.tone = tone;
  return item;
}

function profileById(id) { return state.weight_versions.find((row) => row.id === id)?.profile; }

function trialStatus(row) {
  if (!row.closed_at) return pill('Open', 'accent');
  return row.valid ? pill('Valid', 'green') : pill('Below floor', 'amber');
}

function profileStatus(status) {
  const tone = {active: 'green', rejected: 'red'}[status] || '';
  const label = {active: 'Active', retired: 'Retired', rejected: 'Rejected'}[status] || status || dash;
  return pill(label, tone);
}

function orderStatus(row) {
  return row.completed ? pill('Completed', 'green') : pill('Walkout', 'amber');
}

function decision(row) {
  return row.accepted ? pill('Applied', 'green') : pill('No change', '');
}

function reviewer(source) {
  return {rule: 'Rule reviewer', llm: 'LLM reviewer', external: 'External reviewer'}[source] || dash;
}

const columns = {
  trials: [
    ['ID', (row) => id(row.id)], ['Day', (row) => whole(row.day)],
    ['Profile ID', (row) => id(row.weight_version_id)], ['Orders', (row) => whole(row.n_orders)],
    ['Profit / order', (row) => money(row.mean_profit)], ['Satisfaction', (row) => percentage(row.mean_sat)],
    ['Objective', (row) => row.closed_at ? fixed(row.objective, 3) : dash], ['Status', trialStatus],
  ],
  orders: [
    ['ID', (row) => id(row.id)], ['Day', (row) => whole(row.day)],
    ['Profile ID', (row) => id(row.weight_version_id)], ['Status', orderStatus],
    ['Profit', (row) => money(row.profit)], ['Satisfaction', (row) => percentage(row.sat)],
    ['Customer review', (row) => row.review_text || dash, 'order-review'],
  ],
  weight_versions: [
    ['ID', (row) => id(row.id)], ['Version', (row) => version(row.profile.version)], ['Status', (row) => profileStatus(row.status)],
    ['Voice', (row) => row.profile.voice || dash], ['Pace', (row) => fixed(row.profile.pace)],
    ['Upsell', (row) => percentage(row.profile.upsell_level)], ['Review ID', (row) => id(row.review_id)],
  ],
  reviews: [
    ['ID', (row) => id(row.id)], ['Day', (row) => whole(row.day)],
    ['Source', (row) => reviewer(row.proposal.source)], ['Decision', decision],
    ['Profile ID', (row) => id(row.result_version_id)], ['Recorded at', (row) => timestamp(row.created_at) || dash],
  ],
};

function renderOverview() {
  const {overview, status} = state;
  const {latest_trial: latest, active_profile: active, last_closed_trial: closed} = overview;
  const trial = status.trial_id != null
    ? state.trials.find((entry) => entry.id === status.trial_id)
    : latest;
  const day = status.day ?? trial?.day;
  const recorded = trial?.n_orders ?? status.orders_completed ?? 0;
  const target = status.orders_per_day;
  const phase = status.phase || (trial ? (trial.closed_at ? 'complete' : 'running') : 'starting');
  const labels = {
    starting: ['Starting', 'accent', 'Preparing the trial.'],
    running: ['In progress', 'accent', 'Completed orders are written to SQLite as they arrive.'],
    waiting: ['Scheduled', 'accent', 'Waiting for the next scheduled update.'],
    reviewing: ['Reviewing', 'amber', status.review_mode === 'external'
      ? 'The review agent is consulting the configured external reviewer.'
      : 'The review agent is evaluating this trial.'],
    complete: ['Complete', 'green', 'Trial results and review decisions are saved.'],
    error: ['Paused', 'red', status.error || 'The runner stopped before completion.'],
  };
  const [label, tone, message] = labels[phase] || labels.starting;
  const nextUpdate = timestamp(status.next_update_at, time);
  const end = timestamp(status.day_ends_at, dateTime);
  text('database-name', state.database);
  text('day-title', day ? `Day ${day}` : 'Current trial');
  text('phase', label);
  $('phase').dataset.tone = tone;
  text('order-progress', target ? `${whole(recorded)} / ${whole(target)} orders` : `${whole(recorded)} orders`);
  $('progress').max = target || Math.max(1, recorded);
  $('progress').value = recorded;
  text('day-message', message);
  if (phase === 'complete' || phase === 'error') text('schedule', '');
  else if (nextUpdate && phase === 'waiting') text('schedule', `Review starts ${end || nextUpdate}`);
  else if (nextUpdate) text('schedule', `Next order ${nextUpdate}${end ? ` · Trial ends ${end}` : ''}`);
  else text('schedule', end ? `Trial ends ${end}` : '');
  text('active-profile', version(active?.profile.version));
  text('profile-setting', active ? `Pace ${fixed(active.profile.pace)} · Upsell ${percentage(active.profile.upsell_level)}` : 'Waiting for initial profile');
  text('mean-sat', percentage(trial?.mean_sat));
  text('mean-profit', money(trial?.mean_profit));
  for (const item of document.querySelectorAll('.metric-trial')) {
    item.textContent = trial?.n_orders ? `Day ${trial.day} · ${whole(trial.n_orders)} orders` : 'Waiting for orders';
  }
  text('objective', fixed(closed?.objective, 3));
  text('objective-trial', closed ? `Day ${closed.day} · ${closed.valid ? 'valid trial' : 'below satisfaction floor'}` : 'Available after trial closes');
}

function searchable(value) { return value instanceof HTMLElement ? value.textContent : String(value); }

function renderTable() {
  if (!state) return;
  for (const tab of tables) tab.querySelector('span').textContent = whole(state.counts[tab.dataset.table]);
  const rows = state[table];
  const query = $('filter').value.trim().toLowerCase();
  const signature = JSON.stringify([table, rows, state.counts[table], query, selected]);
  if (signature === tableSignature) return;
  tableSignature = signature;

  const focus = document.activeElement?.closest('.row-detail');
  const focusId = focus?.dataset.row;
  const head = element('tr');
  const schema = columns[table];
  for (const [label] of [...schema, ['Details']]) {
    const cell = element('th', label);
    cell.scope = 'col';
    head.append(cell);
  }
  $('table-head').replaceChildren(head);

  const body = document.createDocumentFragment();
  let shown = 0;
  let restoreFocus;
  for (const row of rows) {
    const values = schema.map(([, get]) => get(row));
    if (query && !values.some((value) => searchable(value).toLowerCase().includes(query))) continue;
    shown += 1;
    const tr = element('tr');
    const isSelected = selected?.table === table && selected.id === row.id;
    tr.dataset.selected = isSelected;
    for (const [index, value] of values.entries()) {
      const cell = element('td', undefined, schema[index][2]);
      cell.append(value);
      tr.append(cell);
    }
    const action = element('td');
    const button = element('button', 'View', 'row-detail');
    button.type = 'button';
    button.dataset.row = row.id;
    button.setAttribute('aria-label', `View details for record ${row.id}`);
    button.setAttribute('aria-pressed', isSelected);
    if (button.dataset.row === focusId) restoreFocus = button;
    action.append(button);
    tr.append(action);
    body.append(tr);
  }
  $('table-body').replaceChildren(body);
  restoreFocus?.focus({preventScroll: true});
  $('empty').hidden = shown > 0;
  text('empty', query ? 'No loaded records match this filter.' : 'There are no records in this table yet.');
  const total = state.counts[table];
  text('row-count', total > rows.length
    ? `Showing ${whole(shown)} of ${whole(total)} · newest ${whole(state.limit)} loaded`
    : `${whole(shown)} ${shown === 1 ? 'row' : 'rows'}${query ? ` of ${whole(total)}` : ''}`);
}

function section(label, content) {
  const node = element('div', undefined, 'detail-section');
  node.append(element('h3', label), content instanceof Node ? content : element('p', content));
  return node;
}

function list(items) {
  const ul = element('ul');
  for (const item of items) ul.append(element('li', item));
  return ul;
}

function line(...content) {
  const node = element('p', undefined, 'detail-line');
  node.append(...content);
  return node;
}

function steering(profile) {
  const settings = [];
  if (Number.isFinite(profile.pace)) settings.push(`Pace ${fixed(profile.pace)}`);
  if (Number.isFinite(profile.upsell_level)) settings.push(`Upsell ${percentage(profile.upsell_level)}`);
  const dials = {...profile.base_dials, ...profile.emotion_weights};
  for (const [name, value] of Object.entries(dials)) if (value) settings.push(`${name} ${fixed(value)}`);
  return settings;
}

function describeChanges(before, after) {
  const changes = [];
  for (const [key, label] of Object.entries({pace: 'Pace', upsell_level: 'Upsell'})) {
    if (before[key] !== after[key]) changes.push(`${label} ${fixed(before[key])} → ${fixed(after[key])}`);
  }
  for (const group of ['base_dials', 'emotion_weights']) {
    const original = before[group] || {};
    const updated = after[group] || {};
    for (const name of new Set([...Object.keys(original), ...Object.keys(updated)])) {
      if ((original[name] ?? 0) !== (updated[name] ?? 0)) changes.push(`${name} ${fixed(original[name] ?? 0)} → ${fixed(updated[name] ?? 0)}`);
    }
  }
  return changes;
}

function reviewDetail(row) {
  const {proposal, validated} = row;
  const trial = state.trials.find((entry) => entry.id === row.trial_id);
  const before = profileById(trial?.weight_version_id);
  const after = validated.profile || profileById(row.result_version_id);
  const changes = before && after ? describeChanges(before, after) : [];
  const content = [line(`Day ${row.day} · Review ${id(row.id)}`, decision(row))];
  content.push(section('Decision source', reviewer(proposal.source)));
  if (proposal.reviewer_error) content.push(section('Reviewer status', proposal.reviewer_error));
  if (row.rationale) content.push(section('Rationale', row.rationale));
  if (proposal.expected_effect) content.push(section('Expected effect', proposal.expected_effect));
  if (row.result_version_id != null) {
    const profileLabel = after?.version == null ? id(row.result_version_id) : `${version(after.version)} · ${id(row.result_version_id)}`;
    content.push(section('Resulting profile', profileLabel));
  }
  if (changes.length) content.push(section('Applied changes', list(changes)));
  else if (after && row.accepted) content.push(section('Resulting settings', list(steering(after))));
  if (validated.fallback) content.push(section('Best trial reused', `${id(validated.fallback.trial_id)} · objective ${fixed(validated.fallback.objective, 3)}`));
  const reportLines = [];
  for (const entry of validated.dropped || []) reportLines.push(`${entry.field}: ${entry.reason}`);
  for (const entry of validated.clamped || []) reportLines.push(`${entry.field}: adjusted to ${entry.value} (${entry.reason})`);
  if (reportLines.length) content.push(section('Validation', list(reportLines)));
  const raw = element('details');
  raw.append(element('summary', 'Proposal and validation record'), element('pre', JSON.stringify({changes: proposal.changes, validated}, null, 2)));
  content.push(element('div', undefined, 'detail-section'));
  content.at(-1).append(raw);
  return content;
}

function renderDetail() {
  if (!state) return;
  const selectedRow = selected && state[selected.table].find((row) => row.id === selected.id);
  const type = selectedRow ? selected.table : 'reviews';
  const row = selectedRow || state.reviews[0];
  const signature = JSON.stringify([type, row, Boolean(selectedRow), state.counts.weight_versions]);
  if (signature === detailSignature) return;
  detailSignature = signature;
  const titles = {trials: 'Trial record', orders: 'Order record', weight_versions: 'Profile record', reviews: 'Review record'};
  text('detail-title', selectedRow ? titles[type] : 'Latest review');
  $('latest-review').hidden = !selectedRow;
  let details;
  if (!row) details = [element('p', 'The review agent will post its decision here after the first trial closes.', 'muted')];
  else if (type === 'reviews') details = reviewDetail(row);
  else if (type === 'weight_versions') details = [
    line(`${version(row.profile.version)} · Profile ${id(row.id)}`, profileStatus(row.status)),
    section('Voice', row.profile.voice || dash), section('Steering settings', list(steering(row.profile))),
    section('Review ID', id(row.review_id)), section('Created at', timestamp(row.created_at) || dash),
  ];
  else if (type === 'orders') details = [
    line(`Order ${id(row.id)} · Day ${row.day}`, orderStatus(row)),
    section('Customer review', row.review_text || 'No review was recorded.'),
    section('Rating', row.rating == null ? dash : `${whole(row.rating)} / 5`),
    section('Recorded under', `Trial ${id(row.trial_id)} · Profile ${id(row.weight_version_id)}`),
    section('Conversation', `${whole(row.turns)} turns · Customer ${id(row.persona_id)}`),
  ];
  else details = [
    line(`Day ${row.day} · Trial ${id(row.id)}`, trialStatus(row)),
    section('Profile ID', id(row.weight_version_id)), section('Data source', row.source || dash),
    section('Closed at', timestamp(row.closed_at) || 'Trial is open.'),
  ];
  $('detail-body').replaceChildren(...details);
}

function selectTab(next, focus = false) {
  table = next.dataset.table;
  for (const tab of tables) {
    const active = tab === next;
    tab.setAttribute('aria-selected', active);
    tab.tabIndex = active ? 0 : -1;
  }
  $('record-panel').setAttribute('aria-labelledby', next.id);
  $('filter').value = '';
  if (focus) next.focus();
  renderTable();
}

$('tabs').addEventListener('click', (event) => {
  const tab = event.target.closest('button');
  if (tab) selectTab(tab);
});

$('tabs').addEventListener('keydown', (event) => {
  const index = tables.indexOf(event.target);
  if (index < 0) return;
  const targets = {ArrowLeft: index - 1, ArrowRight: index + 1, Home: 0, End: tables.length - 1};
  if (!(event.key in targets)) return;
  event.preventDefault();
  selectTab(tables[(targets[event.key] + tables.length) % tables.length], true);
});

$('filter').addEventListener('input', renderTable);
$('table-body').addEventListener('click', (event) => {
  const button = event.target.closest('button[data-row]');
  if (!button) return;
  selected = {table, id: Number(button.dataset.row)};
  renderTable();
  renderDetail();
  if (window.matchMedia('(max-width: 900px)').matches) $('record-detail').scrollIntoView({block: 'nearest'});
});

$('latest-review').addEventListener('click', () => {
  selected = null;
  renderTable();
  renderDetail();
  $('detail-title').focus();
});

async function refresh() {
  try {
    const response = await fetch('/api/state', {cache: 'no-store', signal: AbortSignal.timeout(8000)});
    if (!response.ok) throw new Error('Database unavailable');
    state = await response.json();
    renderOverview();
    renderTable();
    renderDetail();
    $('connection-dot').dataset.state = 'live';
    text('connection', 'Connected');
  } catch {
    $('connection-dot').dataset.state = 'error';
    text('connection', 'Reconnecting');
  } finally {
    window.setTimeout(refresh, interval);
  }
}

refresh();

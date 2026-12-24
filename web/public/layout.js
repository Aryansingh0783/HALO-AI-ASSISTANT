export { $, all } from './dom.js'
export const safe = (v) =>
  String(v ?? '')
    .replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c])
    .replace(/[\u2013\u2014]/g, '-')
export const icon = (name, cls = '') =>
  `<svg class="ico ${cls}" aria-hidden="true"><use href="#i-${name}"/></svg>`
export const button = (id, name, title, cls = '') =>
  `<button type="${id === 'go' ? 'submit' : 'button'}" class="icon-button ${cls}"  data-action="${id}" title="${safe(title)}" aria-label="${safe(title)}">${icon(name)}</button>`
export const option = (k, v) => `<option value="${safe(k)}">${safe(v)}</option>`
export const select = (id, values, title, cls = '') =>
  `<span class="choice ${cls}"><select id="${id}" aria-label="${safe(title)}">${Object.entries(values)
    .map(([k, v]) => option(k, v))
    .join('')}</select>${icon('caret-down')}</span>`
export const sw = (key, title, desc) =>
  `<label class="switch-row"><span><strong>${title}</strong><small>${desc}</small></span><input type="checkbox" id="${key}" role="switch"><span class="switch"></span></label>`
export const providers = {
  local: 'Local model',
  anthropic: 'Anthropic API',
  openai: 'OpenAI API',
  compatible: 'Compatible API',
}
export const voices = {
  jarvis: 'Jarvis · On this PC',
  text: 'Text only',
}
export const modes = { drive: 'Safety', full: 'Full control', background: 'Read only' }
export const modeName = (mode) => modes[mode] || 'Choose'
export const clockNames = {
  capture: 'Capture',
  ax_scan: 'Screen text',
  decision: 'Decision',
  safety: 'Safety',
  dispatch: 'Dispatch',
  feedback: 'Feedback',
}
export const tabs = {
  session: ['waveform', 'Session'],
  voice: ['microphone', 'Voice'],
  research: ['globe-hemisphere-west', 'Research'],
  studio: ['image-square', 'Studio'],
  plans: ['calendar-check', 'Plans'],
  memory: ['stack', 'Memory'],
  code: ['code', 'Code'],
  connections: ['plugs', 'Connections'],
}

// The Jarvis mark. The window and tray icons draw the same shape in theme.py.
export const core = (name = '') =>
  `<svg class="core ${name}" viewBox="0 0 48 48" aria-hidden="true"><circle class="core-ring" cx="24" cy="24" r="18" pathLength="360"/><circle class="core-dot" cx="24" cy="24" r="7.5"/></svg>`
const mark = core('brand')
const modeHint = {
  drive: 'Ask before sensitive actions',
  full: 'Do what you ask in any window, without approval. Also buying, sending and deleting',
  background: 'Look and answer, but change nothing',
}
const mode = `<div class="modes" role="group" aria-label="Control mode">${Object.entries(modes)
  .map(
    ([k, v]) =>
      `<button type="button" data-mode="${k}" title="${modeHint[k]}" aria-pressed="${k === 'drive'}">${v}</button>`,
  )
  .join('')}</div>`
const stop = `<button hidden type="button" class="stop" data-action="stop" title="Stop immediately. Press Escape." aria-label="Stop Esc">${icon('stop-circle')}Stop <kbd>Esc</kbd></button>`
const mic = button('mic', 'microphone', 'Start voice', 'mic')
const mute = `<button type="button" class="icon-button mute" data-action="mute" aria-label="Mute microphone" title="Mute microphone" hidden>${icon('microphone')}</button>`
const status = `<span class="led" aria-hidden="true"></span><span class="status" role="status">Ready</span>`
const voiceTime = `<span role="timer" class="call-time" hidden aria-label="Call duration"></span>`
const wave = `<canvas class="wave" aria-hidden="true"></canvas>`
const voiceMenu = `<button type="button" class="voice-menu" data-action="choose-voice" aria-haspopup="dialog" title="Change voice"><span class="voice-label">Text only</span>${icon('caret-down')}</button>`
const clocks = `<div class="clock-board">${Object.entries(clockNames)
  .map(
    ([k, v]) =>
      `<div class="clock" data-clock="${k}"><div class="clock-meta"><span>${v}</span><b>···</b></div><div class="rail"><i></i></div></div>`,
  )
  .join('')}</div>`
const illustration = { database: 'sphere', stack: 'notes', 'image-square': 'hills' }
const empty = (symbol, title, body) => {
  const art = illustration[symbol]
  return `<div class="empty">${art ? `<img src="./${art}.svg" loading="lazy" alt="" class="sketch">` : icon(symbol)}<b>${title}</b><p>${body}</p></div>`
}
const field = (prompt) =>
  `<input id="goal" spellcheck="false" autocorrect="off" autocapitalize="off" autocomplete="off" maxlength="4000" aria-label="Command" placeholder="${prompt}" required>`
const widgetField = `<textarea id="goal" rows="1" spellcheck="false" autocorrect="off" autocapitalize="off" autocomplete="off" maxlength="4000" aria-label="Command" placeholder="Ask anything" required></textarea>`
const resume = `<button type="button" data-action="resume" class="resume" hidden>Resume</button>`
const chatModel = `<button class="chat-model" data-action="pick-model" type="button" aria-haspopup="dialog" hidden><span>Model</span>${icon('caret-down')}</button>`
const chatToolbar = `<div class="chat-toolbar">
  <button type="button" class="new-chat" data-action="new-chat">${icon('plus')}<span>New chat</span></button>
  ${select('chat-picker', { '': 'Current chat' }, 'Chat history')}
  ${button('clear-chat', 'trash', 'Clear this chat', 'clear-chat')}
</div>`
// The same small mark opens the conversation at rest and the controls during a call.
const iris = `<span class="iris" aria-hidden="true">${core()}</span>`
export function widget() {
  return `<div class="instrument bar">
  <h1 class="screen-reader">Floating controls</h1>
  <form id="composer" class="composer">
    <button type="button" class="bar-only cursor-button" data-grab data-action="fold" title="Drag to move · Click to collapse" aria-label="Collapse to cursor">${iris}</button>
    ${widgetField}
    ${button('history', 'chat-circle-text', 'Open conversation', 'bar-only bar-history')}
    <button class="bar-only quick-model" type="button" data-action="model-controls"><span>Model</span><small></small></button>
    <button class="bar-only quick-mode" type="button" data-action="controls" title="Change mode, model or voice"><span>Safety</span>${icon('caret-down')}</button>
    ${mic}${button('go', 'arrow-up', 'Run task', 'go')}</form>
  <button class="rest-entry" type="button" data-grab data-action="compose" aria-label="Control computer" title="Type a command or drag to move">Control computer</button>
  <button class="rest-mic" type="button" data-action="rest-mic" aria-label="Talk now">${icon('microphone')}</button>
  <button class="rest-fold" type="button" data-action="fold-rest" aria-label="Minimize to cursor">${icon('x')}</button>
  <div class="welcome-line" hidden>
    <div><b>How should Jarvis act?</b><p>Safety asks before sensitive actions. Read only can look and answer, but changes nothing.</p></div>
    <div><button type="button" data-action="start-readonly">Use Read only</button><button type="button" data-action="keep-drive">Use Safety</button></div>
  </div>
  <div id="widget-banner" class="widget-banner" hidden></div>
  <div id="widget-drawer" class="widget-drawer" hidden>
    ${chatToolbar}
    <div id="widget-feed" class="widget-feed" role="log" aria-live="polite" aria-label="Conversation and actions" tabindex="0"></div>
  </div>
  <div class="widget-options">
    ${mode}
    <div class="model-line">
      <div><small>Execution model</small>${select('widget-planner', providers, 'Execution model')}</div>
      <div><small id="widget-voice-label" role="status">Voice</small>${select('widget-voice', voices, 'Voice service')}</div>
    </div>
    <div class="width-setting"><label for="bar-width">Bar width</label><input id="bar-width" type="range" min="316" max="640" step="4" value="424"><output for="bar-width">424</output><button type="button" data-action="reset-place">Reset position &amp; size</button></div>
  </div>
  <button type="button" class="task-mark" data-grab data-action="task-controls" title="Show controls" aria-label="Show controls">${iris}<img class="live-fire" alt="" src="./firecrawl.png"></button>
  <div class="widget-strip lower">
    <span class="handle panel-only" data-grab title="Drag to move">${icon('dots-six-vertical')}</span>
    <button class="panel-only console-link" data-action="console" title="Open console" aria-label="Open console">${icon('squares-four')}<span>Console</span></button>
    <div class="mini-status"><span class="live-service" hidden></span>${status}${voiceTime}<button class="summary-open" data-grab type="button" data-action="show-conversation" aria-label="Show conversation"></button></div>
    ${chatModel}
    ${wave}<button type="button" class="hold-talk" hidden aria-pressed="false" title="Hold to talk for up to 30 seconds. Release to mute.">Hold to talk</button><div class="compact-timing" hidden></div><button class="latency panel-only" type="button" title="View timing for this step" disabled><span>Ready</span><span class="segments" hidden></span></button>
    ${mute + button('toggle-feed', 'chat-circle-text', 'Toggle conversation and actions', 'panel-only feed-toggle') + button('desktop-access', 'monitor', 'Desktop setup', 'panel-only widget-access') + button('connections', 'plugs-connected', 'Connections', 'panel-only widget-connections') + button('minimize', 'caret-down', 'Minimize controls', 'panel-only') + button('hide', 'x', 'Hide controls', 'panel-only')}
    ${resume}${stop}
    ${button('mic', 'phone-disconnect', 'End voice session', 'mini-only mini-end')}
    ${button('compose', 'plus', 'New request', 'mini-only new-request')}
  </div>
  <div id="notice" role="status" hidden></div>
  <dialog id="dialog"></dialog>
</div>`
}
export function overlay() {
  return `<h1 class="screen-reader">Current target</h1><div class="reticle"><i></i><i></i><i></i><i></i><span></span></div><div class="label" hidden></div>`
}
export function confirm() {
  const onceHint = 'This approves only this action, only once.'
  return `<section class="confirm-card" role="alertdialog" aria-labelledby="action-title" aria-describedby="review-context reason risk-score">
  <div class="review-heading">${icon('shield-warning')} Review action <button data-action="details" type="button" class="details" aria-expanded="false" aria-controls="review-context">Details</button><span class="timer" role="timer"></span></div>
  <h1 id="action-title">Waiting for a target</h1>
  <div id="review-context" role="region" aria-label="Action details"></div>
  <div class="risk"><span id="reason">Check the request before continuing.</span><b id="risk-score"></b></div>
  <div class="review-actions"><button data-action="cancel" class="soft" disabled>Cancel</button><button data-action="approve" class="primary" title="${onceHint}" aria-description="${onceHint}" disabled>Approve once ${icon('arrow-right')}</button></div>
</section>`
}
export const fireIcon = '<img class="fire-icon" src="./firecrawl.png" alt="">'
const times = (n) => (n === 1 ? 'once' : n + ' times')
// Which models actually answered this request, from the backend's own record.
export const modelUse = (trace) => {
  if (!trace || typeof trace !== 'object') return ''
  return trace.executor_calls ? `Model asked ${times(trace.executor_calls)}` : 'Model not asked'
}
const modelUseDetail = (trace) =>
  [...(trace?.skipped || []).map((s) => 'Skipped ' + s), ...(trace?.fallbacks || []).map((s) => 'Fell back, ' + s), ...(trace?.blocked || []).map((s) => 'Refused, ' + s)]
    .slice(0, 6)
    .join('. ')
export const routeNote = (via, trace) => {
  const use = modelUse(trace)
  const detail = use ? modelUseDetail(trace) : ''
  return `<small class="route-note"${detail ? ` title="${safe(detail)}"` : ''}>${via.startsWith('Firecrawl') ? fireIcon : ''}${safe(via)}${use ? `<span class="model-use"> · ${safe(use)}</span>` : ''}</small>`
}
const nav = (id) =>
  `<button data-tab="${id}">${icon(tabs[id][0])}<span>${tabs[id][1]}</span></button>`
const header = (label, hint, extra = '') =>
  `<header class="section-head"><div><h1>${label}</h1><p>${hint}</p></div>${extra}</header>`

const modelNeeded = `<section class="intro" id="model-needed" aria-label="Model setup" hidden>
    <div class="intro-row">${icon('brain')}<div><strong>Set up a model</strong><p id="model-hint"></p></div><button class="primary" data-tab="connections" data-destination="planner">Choose a model</button></div>
</section>`
const setup = `<section class="intro" id="setup" hidden>
    <div class="intro-head"><h2>Quick setup</h2><button class="quiet" data-tab="connections" data-destination="check">Check Jarvis</button><button class="quiet" data-tab="connections">Choose a model ${icon('arrow-right')}</button><button data-action="skip" class="quiet">Skip for now</button></div>
    <div class="intro-row">${icon('monitor')}<div><strong>Control this computer</strong><p id="access-hint"></p></div><div class="button-row" id="access-steps"></div></div>
    <div class="intro-row">${icon('eye')}<div><strong>Look, but change nothing</strong><p>Read only blocks every action that changes something. You can still ask, read and search. Switch back at any time.</p></div><button class="primary" data-action="start-readonly">Use Read only</button></div>
</section>`
const starters = `<div class="starters">
  <h2>Try a task</h2>
  <button data-starter="Play lofi beats on YouTube"><span>${icon('play')}</span><b>Play music or a video</b><small>YouTube or Spotify</small>${icon('arrow-up-left')}</button>
  <button data-starter="studio"><span>${icon('image-square')}</span><b>Create an image</b><small>Studio</small>${icon('arrow-right')}</button>
  <button data-starter="What time is it?"><span>${icon('lightning')}</span><b>Ask for the time</b><small>Works offline</small>${icon('arrow-up-left')}</button>
  <button data-starter="research"><span>${icon('globe-hemisphere-west')}</span><b>Turn a web page into a table</b><small>Research</small>${icon('arrow-right')}</button>
  <button data-starter="memory"><span>${icon('notebook')}</span><b>Save a note for later</b><small>Memory</small>${icon('arrow-right')}</button>
</div>`
function session() {
  return `<section class="page" id="session" aria-label="Current session">
  <div class="voice-stage">
    <div class="welcome">
      <div class="state">${status}${voiceTime}</div>
      <h1 id="session-name">Welcome.</h1>
      <h1 class="voice-room-title">Voice <em>session</em></h1>
      <button type="button" class="voice-screen-link screen-link" data-tab="connections" data-destination="permissions">${icon('monitor')}<span></span></button>
      <div id="mode-hint">I’ll ask before sensitive actions.</div>
    </div>
    <div class="sound">${wave}
      <div class="voice-channel voice-input"><span>${icon('microphone')}Mic input</span><canvas class="input-wave" aria-hidden="true"></canvas></div>
      <div class="voice-switch"><div class="talk">${core('halo')}${mic}${mute}</div>
        ${voiceMenu}</div>
      <div class="voice-channel voice-output"><span>${icon('speaker-high')}Jarvis output</span><canvas class="output-wave" aria-hidden="true"></canvas></div>
    </div>
  </div>
  <aside class="voice-tools" aria-labelledby="voice-tools-title">
    <header>${icon('wrench')}<h2 id="voice-tools-title">Tool calls</h2><span id="voice-tool-count" hidden></span></header>
    <div id="voice-tool-list" role="log" aria-label="Voice tool calls"></div>
  </aside>
  <div class="session-chat">${chatToolbar}${chatModel}</div>
  <form id="composer" class="composer">
     ${field('What would you like to do?')}
     <div class="command-footer">${mode}<button type="button" data-tab="connections" data-destination="permissions" class="screen-link">${icon('monitor')}<span id="model-state">Screen off</span></button>${resume}</div>
     <button class="go" title="Run task" data-action="go" aria-label="Run task">${icon('arrow-up')}</button>
  </form>
  <div class="inline-answer" id="answer" hidden></div>
  <div id="plan" hidden></div>
  ${modelNeeded}
  ${setup}
  <div class="desk-grid">
   <div class="primary-column">
    ${starters}
    <div class="timeline" hidden>
      <div class="log-head"><div class="log-tabs"><button class="tab active" data-log="actions">Activity</button><button class="tab" data-log="history">History</button><button class="tab" data-log="speech">Transcript</button></div>
      <span id="voice-receipts" role="status" hidden></span>
      <div class="button-row">${button('details-pane', 'pulse', 'Step details', 'inspect-toggle') + button('replay', 'play', 'Replay visible steps without controlling the desktop') + button('jsonl', 'download-simple', 'Export action log') + button('clear', 'trash', 'Clear local activity')}</div></div>
      <div id="actions"></div><div id="conversation" hidden></div><div id="speech" hidden></div>
    </div>
   </div>
   <aside class="telemetry" hidden>
     <div class="panel-head"><h2>Step timing</h2><div class="meter"><b id="total">···</b><span>ms</span></div></div>
     <div class="meter-caption" id="elapsed-hint"></div>
     ${clocks}
     <div id="detail" hidden></div>
   </aside>
  </div>
</section>`
}
function research() {
  return `<section class="page" id="research" hidden>
  ${header('Research', 'Search the web or collect structured rows from public pages.', `<button type="button" class="badge" data-tab="connections" data-destination="keys" title="Manage Firecrawl access">${fireIcon}<span id="fire-status">Firecrawl</span>${icon('caret-right')}</button>`)}
  <section id="research-summary" class="panel form-panel" aria-labelledby="research-summary-heading" hidden>
    <h2 id="research-summary-heading">Firecrawl summary</h2><p></p>
  </section>
  <form id="lookup" class="panel form-panel"><label for="query">Query or public URL</label>
   <textarea id="query" rows="3" maxlength="4000" placeholder="Compare the pricing tiers on a public website" required></textarea>
   <label id="columns-wrap">Columns <span class="hint">Optional · Separate field names with commas. Source is always included.</span><input id="columns" placeholder="Plan, monthly price, included minutes" maxlength="640" autocomplete="off" spellcheck="false"></label>
   <div class="button-row">${select('research-mode', { auto: 'Automatic', search: 'Search', scrape: 'Scrape page', extract: 'Extract fields', dataset: 'Build dataset' }, 'Research mode')}
   <label for="limit" class="inline">Page limit</label><input type="number" id="limit" min="1" max="20" value="5">
   <button class="primary push" type="submit">${icon('magnifying-glass')} Research</button></div></form>
  <div id="results">${empty('database', 'Bring a few sources together', 'Enter a topic or URL. You can export the results as a spreadsheet or JSON.')}</div>
</section>`
}
function studio() {
  return `<section class="page" id="studio" hidden>
  ${header('Studio', 'Generate a new image or work on a local file.', `<div class="button-row"><button class="soft" data-action="import">${icon('upload-simple')} Import</button><input hidden type="file" id="image-file" accept="image/png,image/jpeg,image/webp"><button class="primary" data-action="save-png">${icon('download-simple')} PNG</button></div>`)}
  <div class="studio-grid"><div class="studio-left">
   <div class="stage"><canvas id="canvas" width="1280" height="720"></canvas><div id="stage-empty">${empty('image-square', 'Blank canvas', 'Import a photo or describe an image to start.')}</div><div id="busy" hidden><div class="render-progress"><span class="render-orbit" aria-hidden="true"></span><strong>Nano Banana 3</strong><span id="render-clock"></span></div></div></div>
   <div class="tools"><div class="button-row">${button('pin', 'map-pin', 'Place a pin') + button('circle', 'circle', 'Circle an area') + button('undo', 'arrow-counter-clockwise', 'Undo last change') + button('compare', 'circle-half', 'Compare two versions') + button('reset', 'trash', 'Clear canvas')}</div><div id="versions"></div></div>
   <form id="render" class="panel form-panel"><label for="prompt">Nano Banana 3</label>
     <textarea required id="prompt" rows="3" maxlength="5000" placeholder="Describe an image or an edit to this canvas"></textarea>
     <div class="button-row">${select('ratio', { '16:9': '16:9', '1:1': '1:1', '9:16': '9:16', '4:5': '4:5' }, 'Aspect ratio') + select('resolution', { '1K': '1K', '4K': '4K' }, 'Resolution')}
       <button class="primary push" type="submit">Generate ${icon('arrow-right')}</button></div>
   </form>
   </div><aside class="panel adjustments"><h2>Adjustments</h2>
    ${['Exposure', 'Contrast', 'Saturation', 'Warmth', 'Vignette'].map((x) => `<label>${x}<output>0</output><input aria-label="${x}" class="grade" type="range" min="-75" max="75" value="0" data-filter="${x.toLowerCase()}"></label>`).join('')}
    <label for="title-text">Text layer</label><input id="title-text" placeholder="Add a headline" maxlength="100">
    <button class="soft" data-action="add-title">${icon('plus')} Add text</button><p class="hint">Click the canvas to move the latest text layer.</p>
   </aside>
  </div>
</section>`
}
const planKinds = { reminder: 'Reminder', alarm: 'Alarm', timer: 'Timer', briefing: 'Daily briefing' }
function plans() {
  return `<section class="page" id="plans" hidden>
  ${header('Plans', 'What Jarvis tells you by itself, while it is running.')}
  <div class="plan-columns">
  <div>
    <h2>Reminders</h2>
    <form class="panel form-panel" id="new-plan">
      <div class="field-grid"><label>Kind${select('plan-kind', planKinds, 'Kind')}</label><label>When<input id="plan-when" maxlength="100" placeholder="tomorrow at 7 pm" autocomplete="off" required></label></div>
      <label id="plan-about-wrap">About<input id="plan-about" maxlength="300" placeholder="Call the dentist" autocomplete="off"></label>
      <div class="button-row"><span class="hint">Also: in 20 minutes, every weekday at 8</span><button class="primary push">Add</button></div>
    </form>
    <div id="reminder-list"></div>
  </div>
  <div>
    <h2>To-do</h2>
    <form class="panel form-panel" id="new-todo"><label for="todo-item">New item</label><div class="button-row"><input id="todo-item" maxlength="300" placeholder="Buy milk" autocomplete="off" required><button class="primary">Add</button></div></form>
    <div id="todo-list"></div>
  </div>
  </div>
</section>`
}
function memory() {
  return `<section class="page" id="memory" hidden>
  ${header('Memory', 'Notes saved on this device.', `<button class="soft" data-action="export-notes">${icon('download-simple')} Export</button>`)}
  <div class="search-row">${icon('magnifying-glass')}<input id="find-note" placeholder="Search notes" aria-label="Search notes"></div>
  <form class="panel form-panel" id="notes"><label for="fact">Remember a fact</label><textarea rows="2" id="fact" placeholder="What would you like to remember?" required></textarea>
    <div class="button-row"><span class="hint" id="memory-mode">Stored on this device</span><button class="primary push">Save memory</button></div></form>
  <div id="saved"></div>
</section>`
}
function codePanel() {
  return `<section class="page" id="code" hidden>
  ${header('Code', 'Draft a change with your model. Your original file stays untouched.', `<button class="soft" data-action="open-code">${icon('folder-open')} Open file</button><input hidden type="file" id="source-file">`)}
  <form id="code-job" class="panel form-panel">
    <div class="button-row"><label for="source-code" id="source-name">Source snippet</label><span class="hint push" id="source-size">Optional · 24 KB limit</span></div>
    <textarea id="source-code" autocapitalize="off" autocomplete="off" autocorrect="off" spellcheck="false" rows="6" placeholder="Paste a function or select a text file"></textarea>
    <label for="code-goal">Requested change</label>
    <textarea id="code-goal" rows="2" maxlength="4000" placeholder="Add input validation and show me what changed" required></textarea>
    <div class="button-row"><span class="hint" id="code-provider"></span><button type="button" data-action="clear-code" class="quiet push">Clear</button><button class="primary" id="propose">Draft change ${icon('arrow-right')}</button></div>
  </form>
  <div class="panel code-result" hidden>
    <div class="panel-head"><h2 id="proposal-heading">Proposed change</h2><div class="button-row"><button class="soft" data-action="toggle-diff">View diff</button><button class="soft" data-action="export-code">${icon('download-simple')} Save copy</button></div></div>
    <pre id="proposal" tabindex="0"></pre>
  </div>
</section>`
}

function voiceChooser() {
  const descriptions = {
    jarvis: 'Private speech on this PC. No key needed.',
    text: 'Keep the microphone off',
  }
  return `<dialog id="voice-chooser" aria-labelledby="chooser-title">
    <div class="panel-head"><h2 id="chooser-title">Choose a voice service</h2>${button('dismiss-voice', 'x', 'Close voice choices')}</div>
    <div class="voice-list">${Object.entries(voices)
      .map(
        ([id, name]) =>
          `<button data-service="${id}" aria-pressed="false">${id === 'text' ? icon('keyboard', 'station-print') : `<img alt="" class="station-print" loading="lazy" width="46" height="46" src="./instrument-${id}.svg">`}<span><b>${name}</b><small>${descriptions[id]}</small></span>${icon('check')}</button>`,
      )
      .join('')}</div>
    <button class="quiet" data-action="voice-settings">${icon('sliders-horizontal')} Voice settings</button>
  </dialog>`
}
export function consoleView() {
  return `<div class="desktop">
  <nav aria-label="Workspace"><div class="logo">${mark}<b>Jarvis</b></div><div class="nav-items">
    ${nav('session')}
    ${nav('voice')}
    <div class="nav-group">Tools</div>
    ${['plans', 'memory', 'research', 'studio', 'code'].map(nav).join('')}</div>
    <div class="aside-foot">${nav('connections')}</div>
  </nav>
  <article>
    <header class="app-head">
      <div class="voice-brand">${mark}<b>Jarvis</b></div>
      <div class="vessel">${icon('stack-simple')}${select('vessel', providers, 'Active execution model', 'bare')}</div><span class="divider"></span><button class="reflex-link" data-tab="connections" data-destination="planner">${icon('lightning')}<span>Model targeting</span></button><span class="push"></span><button class="link camera-link" data-tab="connections" data-destination="gestures" title="Jarvis is watching for hand gestures" hidden>${icon('video-camera')}<span>Camera on</span></button><button class="link float-launch" data-action="widget">${icon('cursor')} Command bar <kbd id="hotkey" aria-hidden="true">Ctrl Alt Space</kbd></button>${stop}
      <div class="voice-window-controls">
        <button type="button" data-action="minimize-voice">${icon('minus')}Minimize</button>
        <button type="button" data-tab="session">${icon('arrow-left')}Back to Session</button>
      </div>
    </header>
    <div id="scroll">${session() + research() + studio() + plans() + memory() + codePanel()}<section id="connections" class="page" hidden></section></div>
  </article>
  <div id="notice" role="status" hidden></div>
  <dialog id="dialog"></dialog>
  ${voiceChooser()}
</div>`
}
export { empty, header }

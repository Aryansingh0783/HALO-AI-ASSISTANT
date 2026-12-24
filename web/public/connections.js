import { setupChecks, setupDialog } from './check-setup.js'
import { MicCheck } from './mic-check.js'
import { handView } from './hand.js'
import { setupPanel, setupView } from './setup.js'
import { providerForm, providerPanel } from './providers.js'
import { $, all, icon, safe, option, select, sw, header, voices, fireIcon } from './layout.js'

const services = {
  google: 'Google AI',
  firecrawl: 'Firecrawl',
  anthropic: 'Anthropic',
  openai: 'OpenAI',
  compatible: 'Compatible API',
  local: 'Local server',
}
const themes = { system: 'Match system', light: 'Light', dark: 'Dark' }
const sections = {
  setup: 'Set-up',
  planner: 'Execution',
  voice: 'Voice',
  gestures: 'Gestures',
  permissions: 'Desktop access',
  keys: 'API keys',
  integrations: 'Integrations',
}
const field = (key, title, hint = '', more = '') =>
  `<label>${title}<input id="${key}" placeholder="${hint}" autocomplete="off" ${more}></label>`
const consent = () => `<div class="group"><h2>Desktop access</h2>
<p class="hint" id="screen-call-hint" hidden>End the call before saving. Start a new call after saving to use these settings.</p>
${sw('screen', 'Read the active window', 'Allow your model to see the window title, text and control labels, and a picture of the screen when you ask about it. Nothing is saved, and private browsing windows are left out.')}
</div>
<div class="group"><h2>What Halo may do</h2><p class="hint">Restart, shut down and typing always ask first.</p>
<div class="provider-line"><span><strong>Apps, folders and talk key</strong><small>Choose what Halo may open and which key you hold to talk.</small></span><button class="soft" type="button" data-action="open-settings">Open</button></div>
</div>
<div class="group"><h2>System permissions</h2><p class="hint">Voice needs the microphone. Windows asks for no other permission.</p>
<div class="provider-line"><span><strong>Microphone</strong><small id="permission-microphone">Checking</small></span><button class="soft" data-permission="microphone" type="button">Open settings ${icon('arrow-square-out')}</button></div>
</div>`
const moves = [
  ['thumbs-up', 'Thumbs up', 'Halo listens to one sentence.'],
  ['hand-fist', 'Fist', 'Stops everything, ends a call and puts the command bar away.'],
  ['hand-swipe-left', 'Swipe left', 'Next page of this window.'],
  ['hand-swipe-right', 'Swipe right', 'Previous page of this window.'],
]
const gestures = () => `<div class="group"><h2>Hand gestures</h2>
${sw('gestures', 'Watch for hand gestures', 'Uses the default camera of Windows while Halo runs. Pictures are looked at on this PC and forgotten at once.')}
<div class="provider-line" id="hand-models" hidden><span><strong>Hand tracking files</strong><small>Two files, 8 MB together, from huggingface.co. Needed once.</small></span><button class="soft" type="button" data-action="hand-models">${icon('download-simple')} Download</button></div>
</div>
<div class="group gesture-view"><div class="hand-view"><canvas id="hand" width="480" height="270" aria-hidden="true"></canvas></div>
<div><p id="camera-state" role="status"></p><button class="quiet" data-permission="camera" id="camera-settings" type="button" hidden>Open settings ${icon('arrow-square-out')}</button>
<dl class="moves">${moves.map(([symbol, name, does]) => `<div>${icon(symbol)}<dt>${name}</dt><dd>${does}</dd></div>`).join('')}</dl>
<p class="hint">Hold a thumbs up or fist for about a second. A gesture never approves an action.</p></div></div>`
function form() {
  return `${header('Connections', 'Choose what runs tasks, answers questions and searches the web.', `<div class="button-row"><button type="button" data-action="check-setup" class="soft">${icon('pulse')} Check Halo</button><button data-action="refresh" class="soft">${icon('arrow-clockwise')} Refresh</button></div>`)}
    <div class="config-tabs" aria-label="Connection settings" role="tablist">${Object.entries(sections)
      .map(
        ([name, label]) =>
          `<button class="tab" id="choose-${name}" role="tab" aria-controls="settings-${name}" data-panel="${name}">${label}</button>`,
      )
      .join('')}</div>
    <form id="preferences" aria-label="Connection preferences"><div class="group-wrap">
    <div data-section="setup" hidden>${setupPanel()}</div>
    <div data-section="planner">${providerForm()}</div>
    <div data-section="voice" hidden>
       <div class="group voice-setup">
       <aside class="voice-portrait"><img width="230" height="119" alt="" id="voice-print" loading="lazy">
         <h2 id="voice-title"></h2>
         <p id="voice-description"></p>
         <span id="audio-capabilities"></span>
       </aside>
       <div class="voice-fields">
       <div class="field-grid"><label>Service${select('voice', voices, 'Voice service')}</label><label>Microphone${select('mic', { '': 'Windows default' }, 'Microphone')}</label></div>
        <div class="mic-check" id="mic-check">
          <div class="button-row">
            <button type="button" id="check-input" class="soft" aria-describedby="check-hint">Test mic</button>
            <span class="mic-level" role="meter" aria-label="Microphone level" aria-valuenow="0" aria-valuemin="0" aria-valuemax="100"><span></span></span>
            <button type="button" class="quiet" data-permission="microphone" id="mic-settings" hidden>Open settings ${icon('arrow-square-out')}</button>
          </div>
          <p class="hint" role="status" id="check-hint"></p>
        </div>
        <div id="mic-options">${sw('wake_word', 'Listen for “Hey Halo”', 'Start talking without a click or key. Speech without those words is checked on this PC and forgotten at once.')}${sw('start_muted', 'Start calls muted', 'Hold to talk in the floating bar, or unmute for continuous speech.')}</div>
        <p class="hint" id="text-hint" hidden>Type a command or use dictation in the command field.</p>
       </div>
      </div>
    </div>
    <div data-section="gestures" hidden>${gestures()}</div>
    <div data-section="permissions" hidden>${consent()}</div>
    <div data-section="keys" hidden>
      <div class="group"><h2>API keys</h2><p class="hint">Keys are stored in Windows Credential Manager. Saved keys are never displayed.</p><p class="hint" id="bound-key"></p>
        ${Object.entries(services)
          .map(
            ([key, title]) =>
              `<div class="provider-line"><span><strong>${key === 'firecrawl' ? fireIcon : ''}${title}</strong><small id="key-${key}"></small></span><button class="soft" data-key="${key}" type="button">Manage key</button></div>`,
          )
          .join('')}
      </div>
    </div>
    <div data-section="integrations" hidden>
      <div class="group"><h2>Appearance</h2><div class="field-grid"><label>Theme${select('theme', themes, 'Theme')}</label></div></div>
      <div class="group"><h2>Local profile</h2><div class="field-grid">${field('display_name', 'Display name', 'Optional', 'maxlength="32"') + field('timezone', 'Time zone', 'local', 'maxlength="64"')}</div><p class="hint">Use local for the system time zone, or enter an IANA name such as Europe/London.</p></div><div class="group"><h2>Weather</h2><div class="field-grid">${field('weather_city', 'City', 'Such as Paris, or Paris, Texas', 'maxlength="80"')}</div><p class="hint">Leave it empty to keep the weather off. The name of the city goes to open-meteo.com when you ask for the weather or a briefing. Device only turns it off too.</p></div><div class="group"><h2>Application</h2><div class="button-row"><button class="quiet" type="button" data-action="licenses">Interface licenses</button><button type="button" class="soft danger push" data-action="quit">Quit Halo</button></div></div>
    </div>
    </div><footer class="save-bar"><span class="hint" id="save-hint">Changes apply when you save.</span><div class="button-row"><button type="button" class="quiet" id="discard-settings" data-action="discard" hidden>Discard</button><button class="primary">Save settings ${icon('check')}</button></div></footer>
    </form>`
}
export function connections({ send, save, refresh, current, notify, protect }) {
  const root = $('#connections')
  root.innerHTML = form() + setupDialog()
  const checkButton = $('#check-input')
  const meter = $('.mic-level')
  const hint = $('#check-hint')
  const check = new MicCheck(send, ({ message, active, level, failed }) => {
    const percent = Math.round(level * 100)
    meter.firstElementChild.style.width = percent + '%'
    meter.setAttribute('aria-valuenow', String(percent))
    if (checkButton.getAttribute('aria-pressed') !== String(active)) {
      checkButton.textContent = active ? 'Stop test' : 'Test mic'
      checkButton.setAttribute('aria-pressed', String(active))
    }
    $('#mic-settings').hidden = !failed
    const text = message || defaultHint
    if (hint.textContent !== text) hint.textContent = text
  })
  const defaultHint = 'Check the input level for 8 seconds. No recording or voice call.'
  function resetCheck() {
    check.stop()
    $('#mic-settings').hidden = true
    hint.textContent = defaultHint
  }
  checkButton.onclick = (event) => {
    if (!event.isTrusted || document.hidden || activePanel !== 'voice') return
    if (check.active) return check.stop()
    if (document.body.classList.contains('live')) {
      hint.textContent = 'End the current voice call before testing.'
      return
    }
    // Python tests the saved microphone, so a new choice has to be saved first.
    if ($('#mic').value !== current().prefs.mic) {
      hint.textContent = 'Save settings to test this microphone.'
      return
    }
    void check.start()
  }
  window.addEventListener('pagehide', () => check.stop())
  window.addEventListener('blur', () => check.stop())
  document.addEventListener('visibilitychange', () => { if (document.hidden) check.stop() })
  const portraits = {
    halo: ['On this PC', 'Speech recognition and the voice run on this computer. No key needed.'],
    text: ['Text only', 'Use the keyboard. The microphone stays off.'],
  }
  let dirty = false,
    baseline = null,
    activePanel = 'planner',
    version = null
  const hand = handView($('#hand'))
  const parts = setupView({ send, notify, refresh })
  const provider = providerPanel({ current, send, values, changed })
  for (const x of all('[data-section]')) {
    x.id = 'settings-' + x.dataset.section
    x.setAttribute('role', 'tabpanel')
    x.setAttribute('aria-labelledby', 'choose-' + x.dataset.section)
    x.tabIndex = -1
  }
  const panel = (name = activePanel, focus = true) => {
    if (!(name in sections)) return
    resetCheck()
    activePanel = name
    const target = $('#settings-' + name)
    // Reattach the form after a native hide/show. This refreshes the accessibility
    // subtree in the hosted webview while keeping unsaved inputs and listeners.
    const form = $('#preferences')
    if (focus && form) {
      form.remove()
      root.appendChild(form)
    }
    for (const x of all('[data-section]')) x.hidden = x !== target
    for (const x of all('.config-tabs [data-panel]')) {
      const selected = x.dataset.panel === name
      x.classList.toggle('active', selected)
      x.setAttribute('aria-selected', String(selected))
      x.tabIndex = selected ? 0 : -1
    }
    watchHand(name === 'gestures' && !root.hidden)
    $('#preferences .save-bar').hidden = name === 'setup' && !dirty
    if (name === 'setup') parts.load().catch((e) => notify(e, true))
    if (focus) target.focus({ preventScroll: true })
    $('#scroll').scrollTop = 0
  }
  let watching = false
  function watchHand(on) {
    if (on === watching) return
    watching = on
    hand.show(null)
    void send('watch_hand', { on }).catch(() => {})
  }
  const diagnostics = setupChecks({ current, send, panel, refresh, notify })
  panel('planner', false)
  $('.config-tabs').onkeydown = (e) => {
    if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(e.key)) return
    e.preventDefault()
    const keys = Object.keys(sections)
    const i = keys.indexOf(activePanel)
    const next =
      keys[
        e.key === 'Home'
          ? 0
          : e.key === 'End'
            ? keys.length - 1
            : (i + keys.length + (e.key === 'ArrowRight' ? 1 : -1)) % keys.length
      ]
    panel(next, false)
    $('#choose-' + next).focus()
  }
  const change = () => {
    const voice = $('#voice').value
    const portrait = portraits[voice] || portraits.text
    $('#voice-title').textContent = portrait[0]
    $('#voice-description').textContent = portrait[1]
    $('#voice-print').src = './instrument-' + (Object.hasOwn(portraits, voice) ? voice : 'text') + '.svg'
    const badge = $('#audio-capabilities')
    badge.textContent = voice === 'text' ? 'Microphone off' : 'Private speech'
    badge.dataset.ready = voice === 'text' ? 'off' : 'true'
    $('#text-hint').hidden = voice !== 'text'
    $('#mic').disabled = voice === 'text'
    $('#mic-options').hidden = voice === 'text'
    $('#mic-check').hidden = voice === 'text'
    if (voice === 'text') resetCheck()
    if (!hint.textContent) hint.textContent = defaultHint
    provider.update(dirty)
  }
  const render = (s = current(), force = false) => {
    if (!s?.prefs) return
    diagnostics.paint()
    const source = {
      vault: 'Windows Credential Manager',
      environment: 'Process environment',
    }
    for (const name in services)
      $('#key-' + name).textContent = s.keys[name] ? source[s.sources?.[name]] || 'Key available' : 'No key'
    $('#bound-key').textContent =
      'Compatible API keys are bound to the saved address ' + s.prefs.compatible_url
    if (s.keys.local)
      $('#key-local').textContent = s.local_key_tested
        ? 'Tested this session for ' + s.local_key_url
        : (source[s.sources?.local] || 'Key available') + ' · Test it before use'
    $('#permission-microphone').textContent = s.permissions?.microphone ? 'Available' : 'Off'
    refreshMics(s.microphones)
    camera(s.camera)
    if (!force && dirty) {
      if (version && s.settings_id !== version) {
        // Take over what changed elsewhere, such as the mode or a newly connected
        // model. Only a field that was edited here as well is a conflict.
        const same = (a, b) => JSON.stringify(a) === JSON.stringify(b)
        const draft = values()
        const moved = Object.keys(s.prefs).filter((k) => formField(k) && !same(s.prefs[k], baseline[k]))
        const conflict = moved.some((k) => !same(draft[k], baseline[k]) && !same(draft[k], s.prefs[k]))
        if (!conflict) {
          for (const k of moved) fill(k, s.prefs[k])
          version = s.settings_id
          baseline = s.prefs
          if (!edited().length) return render(s, true)
          change()
        }
        $('#save-hint').textContent = conflict
          ? 'Settings changed. Discard this draft to reload.'
          : 'Unsaved changes'
      }
      return
    }
    version = s.settings_id
    baseline = s.prefs
    for (const [k, v] of Object.entries(s.prefs)) fill(k, v)
    dirty = false
    $('#discard-settings').hidden = true
    $('#save-hint').textContent = 'Changes apply when you save.'
    change()
  }
  function camera(state) {
    if (!state) return
    const text = {
      off: 'The camera is off.',
      starting: 'Starting the camera.',
      on: 'The camera is on. Show your hand.',
    }
    $('.camera-link').hidden = !['on', 'dark'].includes(state.state)
    if (state.state !== 'on') hand.show(null)
    $('#hand-models').hidden = state.ready
    $('#gestures').disabled = !state.ready
    $('#camera-settings').hidden = state.state !== 'error'
    $('#camera-state').textContent = state.message || text[state.state]
  }
  function fill(k, v) {
    const el = formField(k)
    if (!el) return
    if (el.type === 'checkbox') el.checked = v
    else {
      if (el.tagName === 'SELECT' && v && !Array.from(el.options).some((o) => o.value === v))
        el.insertAdjacentHTML(
          'beforeend',
          option(v, k === 'mic' ? v : 'Previously selected'),
        )
      el.value = v
    }
  }
  function formField(key) {
    const el = $('#' + (key === 'vessel' ? 'planner' : key))
    return el && root.contains(el) ? el : null
  }
  // The names of the fields whose draft differs from the saved settings.
  function edited() {
    const saved = current().prefs
    const draft = values()
    return Object.keys(saved).filter((k) => JSON.stringify(draft[k]) !== JSON.stringify(saved[k]))
  }
  function values() {
    const next = { ...current().prefs }
    for (const key in current().prefs) {
      const el = formField(key)
      if (el)
        next[key] =
          el.type === 'checkbox' ? el.checked : el.type === 'number' ? el.valueAsNumber : el.value.trim()
    }
    return next
  }
  async function commit(onboarded = true) {
    resetCheck()
    if (!$('#preferences').reportValidity()) throw Error('Please check your settings.')
    const v = values()
    if (v.timezone && v.timezone !== 'local') {
      try {
        new Intl.DateTimeFormat([], { timeZone: v.timezone })
      } catch {
        throw Error('Enter a valid time zone or use local.')
      }
    } else v.timezone = 'local'
    $('#preferences').inert = true
    try {
      await save({ ...v, onboarded: onboarded || v.onboarded }, version)
      render(current(), true)
    } finally {
      $('#preferences').inert = false
    }
  }
  // Opening Connections shows the newest state of keys and microphones.
  async function probe() {
    await refresh()
    render()
  }
  function refreshMics(names = []) {
    const field = $('#mic')
    const prev = field.value
    const key = JSON.stringify(names)
    if (field.dataset.names === key) return
    field.dataset.names = key
    field.innerHTML = option('', 'Windows default') + names.map((name) => option(name, name)).join('')
    if (prev && !names.includes(prev)) field.insertAdjacentHTML('beforeend', option(prev, prev))
    field.value = prev
  }
  // Keep a pasted key in its field until it is stored. A busy call, a refused
  // credential prompt or a stopped server would otherwise lose it.
  function credentialForm(submit, remove) {
    const dialog = $('#dialog')
    const form = $('#credential')
    const input = form.querySelector('input')
    const status = form.querySelector('[role=status]')
    const run = async (task, waiting) => {
      const actions = [form.querySelector('.primary'), $('#remove-key')]
      for (const b of actions) b.disabled = true
      input.readOnly = true
      status.textContent = waiting
      try {
        const done = await task()
        await refresh()
        if (form.isConnected) dialog.close()
        notify(done)
      } catch (error) {
        if (!form.isConnected) return notify(error, true)
        status.textContent = String(error?.message || error)
        for (const b of actions) b.disabled = false
        input.readOnly = false
        input.focus()
      }
    }
    form.onsubmit = (e) => {
      e.preventDefault()
      if (!input.readOnly) void run(() => submit(input.value.trim()), 'Checking…')
    }
    $('#remove-key').onclick = () => void run(remove, 'Removing…')
    $('#cancel-key').onclick = () => dialog.close()
    dialog.onclose = () => {
      input.value = ''
      dialog.replaceChildren()
    }
    dialog.showModal()
  }
  function editLocalKey() {
    if (
      $('#local_url').value.trim() !== current().prefs.local_url ||
      $('#local_protocol').value !== current().prefs.local_protocol
    ) {
      notify('Save the local address before testing its key.', true)
      return
    }
    const expected = current().settings_id
    const dialog = $('#dialog')
    dialog.innerHTML = `<form id="credential"><h2>Local server key</h2><p class="hint">Test key sends the key to ${safe(current().local_key_url)} with redirects off. Only test a server you trust. Leave empty to use the saved key. Test again after restarting Halo.</p><input type="password" autocomplete="off" maxlength="2048" placeholder="Paste key" aria-label="Local server key"><p class="dialog-detail" role="status"></p><div class="button-row"><button class="quiet danger" type="button" id="remove-key">Remove key</button><button type="button" class="soft push" id="cancel-key">Cancel</button><button class="primary">Test key</button></div></form>`
    const update = (action, value = '') => send('local_key', { action, value, expected })
    credentialForm(
      (value) => update('test', value).then(() => 'Key tested for this session'),
      () => update('forget').then(() => 'Local key removed'),
    )
  }
  function editKey(name) {
    if (name === 'local') return editLocalKey()
    if (
      name === 'compatible' &&
      ($('#compatible_url').value.trim() !== current().prefs.compatible_url ||
        $('#compatible_protocol').value !== current().prefs.compatible_protocol)
    ) {
      notify('Save the endpoint before managing its key.', true)
      return
    }
    const expected = current().settings_id
    const dialog = $('#dialog')
    dialog.innerHTML = `<form id="credential"><h2>${services[name]} key</h2><p class="hint">Use a separate key for each service. Your existing key stays hidden.</p>${name === 'compatible' ? '<p class="hint">For ' + safe(current().prefs.compatible_url) + '</p>' : ''}<input type="password" required autocomplete="off" maxlength="2048" placeholder="Paste key" aria-label="New API key"><p class="dialog-detail" role="status"></p><div class="button-row"><button class="quiet danger" type="button" id="remove-key">Remove saved key</button><button type="button" class="soft push" id="cancel-key">Cancel</button><button class="primary">Save key</button></div></form>`
    const update = (value) => send('key', { name, value, expected })
    credentialForm(
      (value) => update(value).then((saved) => saved?.notice || 'Key saved'),
      () => update('').then(() => 'Key removed'),
    )
  }
  function changed() {
    dirty = true
    change()
    $('#discard-settings').hidden = false
    $('#save-hint').textContent = 'Unsaved changes'
  }
  $('#preferences').oninput = (e) => {
    if (['mic', 'voice'].includes(e.target.id)) resetCheck()
    provider.input(e.target)
    changed()
  }
  $('#preferences').onsubmit = (e) => {
    e.preventDefault()
    protect(e.submitter, async () => {
      await commit()
      notify('Settings saved')
    })
  }
  root.onclick = (e) => {
    const el = e.target.closest('button')
    if (!el) return
    if (el === checkButton) return
    check.stop()
    const { panel: name, key, permission, action } = el.dataset
    if (name) return panel(name)
    if (action === 'check-setup' && e.isTrusted) return protect(el, diagnostics.open)
    if (action === 'licenses')
      return protect(el, async () => {
        const { files } = await import('ui:licenses')
        const dialog = $('#dialog')
        if (dialog.open || !el.isConnected || root.hidden) return
        dialog.innerHTML = `<form method="dialog"><div class="panel-head"><h2>Interface licenses</h2><button class="soft" autofocus>Done</button></div><div class="license-list">${files.map((file) => `<details><summary>${safe(file.name)} <small>${safe(file.version)}</small></summary><pre>${safe(file.terms)}</pre></details>`).join('')}</div></form>`
        dialog.onclose = () => dialog.replaceChildren()
        dialog.showModal()
      })
    if (el.matches('[data-preset]') || ['models', 'probe'].includes(action)) {
      e.preventDefault()
      return protect(el, () => provider.action(el))
    }
    if (key) return editKey(key)
    if (el.dataset.setup) return void protect(el, () => parts.act(el.dataset.setup))
    if (!permission && !action) return
    e.preventDefault()
    protect(el, async () => {
      if (action === 'discard') {
        render(current(), true)
        provider.update(true)
        await probe()
        notify('Saved settings restored')
      }
      if (action === 'open-settings') await send('open_settings')
      if (action === 'hand-models') {
        await send('setup_get', { part: 'hands' })
        notify('Hand tracking is ready. Turn it on and save.')
      }
      if (permission) await send('permission', { kind: permission })
      if (action === 'refresh') {
        await send('reload_keys', { expected: current().settings_id })
        await probe()
        if (!$('[data-section=setup]').hidden) await parts.load()
        notify('Connection status updated')
      }
      if (action === 'quit') await send('quit')
    })
  }
  return {
    render,
    probe,
    panel,
    checkSetup: diagnostics.open,
    micTest(event) {
      check.receive(event)
      diagnostics.micTest(event)
    },
    camera,
    hand: hand.show,
    download: parts.moved,
    leave() {
      watchHand(false)
      this.stopPreview()
    },
    stopPreview() {
      diagnostics.stop()
      check.stop()
    },
    dirty: () => dirty,
  }
}

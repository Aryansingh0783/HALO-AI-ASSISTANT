import { $, icon, modes, providers } from './layout.js'
import { MicCheck } from './mic-check.js'

const results = {
  passed: 'Passed',
  failed: 'No usable reply. Check the saved model and connection.',
  silent: 'No sound detected. Check the input in Voice.',
  heard: 'Sound detected',
  mic_error: 'Check microphone access and the input in Voice.',
  checking: 'Checking…',
}

const row = (key, label, symbol, button = '') =>
  `<div class="setup-row">${icon(symbol)}<div><strong>${label}</strong><small id="result-${key}" role="status"></small></div>${
    button ? `<button type="button" class="soft" data-check="${key}">${button}</button>` : ''
  }</div>`

export const setupDialog = () => `<dialog id="check-setup" aria-labelledby="setup-title">
  <div class="panel-head"><h2 id="setup-title">Check Jarvis</h2><button class="soft" autofocus data-check="close">Done</button></div>
  <p class="hint" id="setup-info"></p>
  ${row('access', 'Desktop control', 'cursor-click', 'Desktop access')}
  ${row('mic', 'Microphone', 'microphone', 'Test mic')}
  <div class="check-provider"><strong id="check-model"></strong>
  <p class="hint" id="setup-billing"></p></div>
  ${row('text', 'Text reply', 'chat-circle-text', 'Test text')}
  <div class="button-row check-actions">
    <button class="soft" data-check="practice">Practice approval</button>
    <button class="quiet" data-check="summary" aria-expanded="false" aria-controls="setup-summary">Preview summary</button>
  </div>
  <div id="practice-card" hidden></div>
  <div id="setup-summary" hidden><pre tabindex="0"></pre><button class="soft" data-check="copy">Copy summary</button></div>
</dialog>`

// No arbitrary provider names, errors, addresses, paths or window content in a report.
export function setupSummary(s, checks) {
  const { prefs, permissions } = s
  const version = /^\d+\.\d+\.\d+$/.test(s.app_version) ? s.app_version : ''
  const provider = Object.hasOwn(providers, prefs.vessel) ? providers[prefs.vessel] : 'unknown'
  const lines = [
    `Jarvis ${version}`.trim(),
    `${Object.hasOwn(modes, s.mode) ? modes[s.mode] : 'Unknown mode'} · ${provider}`,
    'Sharing · ' + sharing(prefs),
    'Microphone access · ' + (permissions?.microphone ? 'available' : 'off'),
  ]
  for (const key of ['mic', 'text']) {
    const value = checks[key]
    lines.push(key + ' test · ' + (Object.hasOwn(results, value) ? value : 'untested'))
  }
  return lines.join('\n')
}
const sharing = (prefs) => (prefs.screen ? 'Text only' : 'Off')

export function setupChecks({ current, send, panel, refresh, notify }) {
  const dialog = $('#check-setup')
  const button = (key) => dialog.querySelector('[data-check="' + key + '"]')
  const summary = $('#setup-summary')
  const practice = $('#practice-card')
  let checks = {},
    busy = '',
    serial = 0,
    revision,
    heard = false
  const mic = new MicCheck(send, ({ active, message, level, failed }) => {
    if (!dialog.open) return
    heard ||= level >= 0.05
    checks.mic = active ? 'checking' : failed ? 'mic_error' : heard ? 'heard' : 'silent'
    busy = active ? 'mic' : ''
    paint()
    if (active) $('#result-mic').textContent = message
  })
  function paint() {
    if (!dialog.open) return
    const s = current()
    if (revision !== s.settings_id) {
      dialog.close()
      notify('Settings changed. Reopen Check Jarvis.')
      return
    }
    const { prefs } = s
    const label = (key, text, good) => {
      const node = $('#result-' + key)
      const value = checks[key]
      node.textContent = results[value] || text
      node.dataset.tone = value
        ? ['passed', 'heard'].includes(value)
          ? 'good'
          : value === 'checking'
            ? ''
            : 'bad'
        : good
          ? 'good'
          : ''
    }
    label('access', 'Ready · Screen reading ' + (prefs.screen ? 'on' : 'off'), true)
    label('mic', 'Speak for 8 seconds. Local test only.')
    button('mic').textContent = busy === 'mic' ? 'Stop test' : 'Test mic'
    const name = providers[prefs.vessel] || 'Saved connection'
    $('#check-model').textContent = name + (prefs.local_only ? ' · Device only' : '')
    $('#setup-billing').textContent =
      'The text test uses your saved execution model. No screen content is sent.' +
      (prefs.vessel === 'local'
        ? ' Check whether your server forwards requests.'
        : ' Provider charges may apply.')
    label('text', 'Check for a short reply.')
    for (const key of ['text', 'mic']) {
      button(key).disabled = !!busy && !(busy === 'mic' && key === 'mic')
    }
    summary.querySelector('pre').textContent = setupSummary(s, checks)
    button('copy').textContent = 'Copy summary'
  }
  function stop() {
    serial++
    mic.stop()
    busy = ''
    if (dialog.open) dialog.close()
  }
  window.addEventListener('blur', () => mic.stop())
  window.addEventListener('pagehide', stop)
  document.addEventListener('visibilitychange', () => {
    if (document.hidden) stop()
  })
  dialog.onclose = () => {
    if (dialog.open) return
    stop()
    practice.replaceChildren()
    summary.querySelector('pre').textContent = ''
  }
  dialog.onclick = async (event) => {
    const el = event.target.closest('button[data-check]')
    if (!el || !event.isTrusted || !dialog.open || document.hidden || el.disabled) return
    const key = el.dataset.check
    if (key === 'close') return dialog.close()
    if (key === 'access') {
      dialog.close()
      return panel('permissions')
    }
    if (key === 'summary') {
      summary.hidden = !summary.hidden
      button(key).setAttribute('aria-expanded', String(!summary.hidden))
      if (!summary.hidden) summary.scrollIntoView({ block: 'nearest' })
      return
    }
    if (key === 'copy') {
      try {
        await navigator.clipboard.writeText(summary.querySelector('pre').textContent)
        el.textContent = 'Copied'
      } catch {
        el.textContent = 'Select the summary to copy'
      }
      return
    }
    if (key === 'practice') {
      practice.hidden = false
      practice.innerHTML =
        '<strong>Simulation · Add a star to a sample note?</strong><p class="hint">This changes only the example below. It does not test system access.</p><div class="button-row"><span id="practice-result" role="status">☆ Sample note</span><button data-check="deny" class="soft">Cancel</button><button data-check="allow" class="primary">Approve once</button></div>'
      button('deny').focus()
      practice.scrollIntoView({ block: 'nearest' })
      return
    }
    if (key === 'deny' || key === 'allow') {
      $('#practice-result').textContent = key === 'deny' ? '☆ Cancelled. No change.' : '★ Star added once.'
      button('allow').disabled = button('deny').disabled = true
      button('practice').focus({ preventScroll: true })
      return
    }
    if (busy === 'mic' && key === 'mic') return mic.stop()
    if (busy || !['mic', 'text'].includes(key)) return
    if (document.body.classList.contains('live')) return notify('End the call before testing.', true)
    if (key === 'mic') {
      heard = false
      return mic.start()
    }
    const ticket = ++serial
    busy = key
    checks[key] = 'checking'
    paint()
    if (!dialog.open) return
    try {
      await send('test_provider', { draft: current().prefs })
      if (serial === ticket) checks[key] = 'passed'
    } catch {
      // The provider's own words stay out of this dialog and its summary.
      if (serial === ticket) checks[key] = 'failed'
    } finally {
      if (serial === ticket) {
        busy = ''
        paint()
      }
    }
  }
  return {
    stop,
    paint,
    micTest: (event) => mic.receive(event),
    async open() {
      if (dialog.open) return
      const token = ++serial
      await refresh()
      if (token !== serial || $('#connections').hidden || document.hidden) return
      revision = current().settings_id
      checks = {}
      $('#setup-info').textContent = 'Using saved settings. Choose which checks to run.'
      summary.hidden = practice.hidden = true
      button('summary').setAttribute('aria-expanded', 'false')
      dialog.showModal()
      paint()
    },
  }
}

import { $, icon, safe, sw } from './layout.js'

const gb = (bytes) => (bytes / 1e9).toFixed(bytes < 1e10 ? 1 : 0) + ' GB'
const size = (bytes) => (bytes < 1e9 ? Math.round(bytes / 1e6) + ' MB' : gb(bytes))
const row = (part, symbol, title) =>
  `<div class="part" id="part-${part}">${icon(symbol)}<div><strong>${title}</strong><small role="status">Checking</small><progress max="100" value="0" hidden aria-label="${title}"></progress></div><button class="soft" type="button" data-setup="${part}" hidden></button></div>`

export const setupPanel = () => `<div class="group"><h2>What Halo needs</h2>
${row('speech', 'waveform', 'Speech')}
${row('model', 'cpu', 'Local AI')}
${row('vision', 'eye', 'Screen vision')}
${row('hands', 'hand-palm', 'Hand gestures')}
<p class="hint">Downloads come from huggingface.co and ollama.com and are checked. A download that stops goes on where it ended.</p></div>
<div class="group"><h2>This PC</h2><p id="pc-advice" class="pc-advice"></p><dl class="pc" id="pc"></dl></div>
<div class="group"><h2>Care</h2>
<div id="autostart-row" hidden>${sw('autostart', 'Start with Windows', 'Halo starts in the tray, without opening a window.')}</div>
<div class="provider-line"><span><strong>Repair</strong><small>Compares every downloaded file with its checksum and removes damaged ones.</small></span><button class="soft" type="button" data-setup="repair">Check files</button></div>
</div>`

export function setupView({ send, notify, refresh }) {
  let state = null
  let serial = 0
  const busy = {}

  function part(name, text, tone, label) {
    const root = $('#part-' + name)
    root.dataset.tone = tone
    root.querySelector('small').textContent = text
    const button = root.querySelector('button')
    button.hidden = !label
    button.textContent = label || ''
    const bar = root.querySelector('progress')
    bar.hidden = !busy[name]
    if (busy[name]) bar.value = busy[name][1] ? (100 * busy[name][0]) / busy[name][1] : 0
  }
  function paint() {
    if (!state) return
    const loading = (name) => {
      const load = busy[name]
      if (!load) return false
      const [done, total] = load
      part(name, total ? `${size(done)} of ${size(total)}` : 'Starting the download', 'busy', 'Pause')
      return true
    }
    if (!loading('speech'))
      state.speech.ready
        ? part('speech', 'Ready. Halo can hear and speak.', 'good')
        : part('speech', 'Needed to hear you and to speak.', 'todo', `Download ${size(state.speech.size)}`)
    if (!loading('hands'))
      state.hands.ready
        ? part('hands', 'Ready. Turn them on in Gestures.', 'good')
        : part('hands', 'Optional. For control by hand in front of the camera.', '', `Download ${size(state.hands.size)}`)
    if (!loading('model')) {
      const { used, installed, running, ready, name, size: bytes } = state.model
      if (!used) part('model', 'Not needed with the model that you chose in Execution.', '')
      else if (!installed) part('model', 'Needs Ollama, a free program that runs AI on this PC.', 'todo', 'Get Ollama')
      else if (!running) part('model', 'Ollama is installed but not running.', 'todo', 'Start Ollama')
      else if (ready) part('model', `Ready with ${name}. Requests stay on this PC.`, 'good')
      else part('model', `Understands what you ask, without the internet: ${name}.`, 'todo', `Download ${size(bytes)}`)
    }
    if (!loading('vision')) {
      const { ready, size: bytes } = state.vision
      if (!state.model.used) part('vision', 'Not needed. The model that you chose in Execution looks itself, if it can.', '')
      else if (!state.model.running) part('vision', 'Needs Ollama to be running.', '')
      else if (ready) part('vision', 'Ready. Ask "what\'s on my screen?"', 'good')
      else part('vision', 'Optional. Lets Halo see pictures, videos and games on the screen.', '', bytes ? `Download ${size(bytes)}` : 'Download')
    }
    const { memory, gpu, gpu_memory, free, advice } = state.pc
    $('#pc-advice').textContent = advice
    $('#pc').innerHTML = [
      ['Memory', `${memory} GB`],
      ['Graphics', gpu ? `${gpu}, ${gpu_memory} GB` : 'No separate card found'],
      ['Free disk space', `${free} GB`],
    ]
      .map(([name, value]) => `<div><dt>${name}</dt><dd>${safe(value)}</dd></div>`)
      .join('')
    $('#autostart-row').hidden = state.autostart === null
    $('#autostart').checked = !!state.autostart
  }
  async function load() {
    const ticket = ++serial
    const next = await send('setup')
    if (ticket !== serial) return
    state = next
    for (const name of Object.keys(busy)) if (!state.busy[name]) delete busy[name]
    Object.assign(busy, state.busy)
    paint()
  }
  async function get(name) {
    busy[name] = [0, 0]
    paint()
    try {
      const { message } = await send('setup_get', { part: name, model: name === 'model' ? state.model.name : '' })
      notify(message)
      await refresh()
    } finally {
      delete busy[name]
      await load()
    }
  }
  async function act(name) {
    if (name === 'repair') {
      const { message } = await send('setup_repair')
      notify(message)
      return load()
    }
    if (!state) return
    if (busy[name]) return send('setup_stop', { part: name })
    if (name === 'model' && !state.model.installed) {
      await send('ollama_site')
      return notify('Install Ollama, then press Refresh here.')
    }
    if (name === 'model' && !state.model.running) {
      await send('setup_ollama')
      return load()
    }
    // Not awaited, so that the page stays usable meanwhile.
    void get(name).catch((error) => notify(error, true))
  }
  $('#autostart').onchange = (event) => {
    event.stopPropagation()
    const { checked } = event.target
    send('autostart', { on: checked }).catch((error) => {
      event.target.checked = !checked
      notify(error, true)
    })
  }
  $('#autostart').oninput = (event) => event.stopPropagation()
  return {
    load,
    act,
    moved({ part: name, done, total }) {
      if (!busy[name]) return
      busy[name] = [done, total]
      paint()
    },
  }
}

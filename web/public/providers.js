import { $, all, icon, option, select, sw, providers, voices, fireIcon } from './layout.js'

const protocols = {
  local: { ollama: 'Ollama native', chat: 'Chat Completions' },
  compatible: { chat: 'Chat Completions' },
}
const descriptions = {
  openai: 'Uses the OpenAI API with your OpenAI key.',
  anthropic: 'Uses the Messages API with your Anthropic key.',
  local: 'Use Ollama, LM Studio or another OpenAI-style server on this computer. Add a key in API keys if the server asks for one.',
  compatible: 'This HTTPS endpoint receives your requests. Its key is tied to the saved API base.',
}
const model = (name, hint) =>
  `<label class="model-field">Model ID<input id="${name}_model" spellcheck="false" autocomplete="off" maxlength="180" placeholder="${hint}"></label>`
function endpoint(name) {
  const local = name === 'local'
  return `<div id="${name === 'local' ? 'local' : 'remote'}-setup" class="server-setup" data-config="${name}" hidden>
    <div class="field-grid"><label>${local ? 'Loopback API address' : 'HTTPS API address'}<input id="${name}_url" spellcheck="false" autocomplete="off" maxlength="1024"></label>
    <label>Protocol${select(name + '_protocol', protocols[name], 'API protocol')}</label></div>
    <div class="field-grid">${model(name, 'Enter a model ID')}<div class="server-actions">${local ? `<button type="button" class="quiet" data-preset="ollama">Ollama</button><button type="button" class="quiet" data-preset="studio">LM Studio</button>` : `<button type="button" class="quiet" data-preset="router">OpenRouter</button><button type="button" class="quiet" data-panel="keys" data-jump>API keys</button>`}</div></div>
  </div>`
}
export const providerForm = () => `<div class="group planner-settings">
  <div class="panel-head"><h2>Execution model</h2><span class="plan-kind" id="planner-billing"></span></div>
  <p class="hint">Runs multi-step tasks and answers questions. Simple commands run directly. Web research uses Firecrawl.</p>
  <div class="button-row planner-controls"><div class="plan-choice"><span id="plan-symbol"></span>${select('planner', providers, 'Select an execution model')}</div>
    <button type="button" data-action="probe" class="soft" title="Test connection" aria-label="Test connection">${icon('pulse')} Test</button>
  </div>
  <div class="planner-info"><p class="hint" id="planner-hint"></p><button class="quiet" type="button" data-panel="keys" data-jump id="planner-key">API keys ${icon('arrow-right')}</button></div>
  <div class="test-report" id="probe-result" role="status" hidden></div>
  <div class="planner-model">
  ${endpoint('local') + endpoint('compatible')}
  ${['openai', 'anthropic'].map((name) => `<div class="model-config" data-config="${name}" hidden>${model(name, 'Enter model ID')}</div>`).join('')}
  <button type="button" data-action="models" class="quiet" hidden>${icon('list')} List models</button>
  </div>
  <div id="model-list" hidden><label>Available models${select('discovered-models', {}, 'Available models')}</label></div>
  <div class="connection-path" role="group" aria-label="Services for this configuration">
    <span>${icon('crosshair')}<span id="target-info"></span></span>
    <button type="button" class="quiet" data-panel="voice" data-jump>${icon('waveform')}<span id="voice-info"></span></button>
    <button type="button" class="quiet" data-panel="keys" data-jump>${fireIcon}<span id="research-info"></span></button>
  </div>
</div>
<div class="group privacy-control">
  <h2>Connection policy</h2>
  ${sw('local_only', 'Device only', 'Use a local model and local memory. Blocks cloud requests from the app. Check that your model server also runs locally.')}
</div>`

export function providerPanel({ current, send, values, changed }) {
  let request = 0
  const writeStatus = (text, tone = 'neutral') => {
    const el = $('#probe-result')
    el.hidden = !text
    el.dataset.tone = tone
    el.textContent = text
  }
  const update = (invalidate = false) => {
    const { prefs, keys } = current() || {}
    if (!prefs) return
    const chosen = $('#planner').value
    $('#plan-symbol').innerHTML = icon(
      { local: 'monitor', compatible: 'plugs-connected' }[chosen] || 'stack-simple',
    )
    $('.planner-settings').dataset.family = chosen
    for (const node of all('[data-config]')) node.hidden = node.dataset.config !== chosen
    const locked = $('#local_only').checked
    $('#planner').disabled = locked
    $('#target-info').textContent = 'Model targeting'
    $('#voice-info').textContent = voices[$('#voice').value]
    $('#research-info').textContent = locked ? 'Cloud off' : keys.firecrawl ? 'Firecrawl' : 'Connect research'
    $('#planner-hint').textContent = descriptions[chosen]
    $('#planner-billing').textContent =
      { local: 'Loopback', compatible: 'Custom endpoint' }[chosen] || 'API billing'
    $('#planner-key').hidden = chosen === 'compatible'
    $('[data-action="models"]').hidden = false
    if (invalidate) {
      request++
      $('#model-list').hidden = true
      writeStatus('')
    }
  }
  async function check(list) {
    const draft = values()
    const req = ++request
    const name = providers[draft.vessel]
    writeStatus(list ? 'Looking up models…' : 'Waiting for ' + name + '…')
    try {
      const data = await send(list ? 'list_models' : 'test_provider', { draft })
      if (req !== request) return
      if (list) {
        const options = data.models || []
        $('#discovered-models').innerHTML =
          option('', 'Choose a model') + options.map((v) => option(v, v)).join('')
        $('#model-list').hidden = false
        $('#discovered-models').focus()
        writeStatus(options.length + ' available · Choose a model below.', 'good')
      } else {
        writeStatus(name + ' replied in ' + Number(data.ms).toLocaleString() + ' ms.', 'good')
      }
    } catch (e) {
      if (req === request) writeStatus(String(e), 'bad')
    }
  }
  async function action(el) {
    const { preset, action } = el.dataset
    if (action === 'probe' || action === 'models') return check(action === 'models')
    if (preset) {
      const target = preset === 'router' ? 'compatible' : 'local'
      const [url, protocol] = {
        ollama: ['http://127.0.0.1:11434', 'ollama'],
        studio: ['http://127.0.0.1:1234/v1', 'chat'],
        router: ['https://openrouter.ai/api/v1', 'chat'],
      }[preset]
      $('#' + target + '_url').value = url
      $('#' + target + '_protocol').value = protocol
      changed()
    }
  }
  function input(el) {
    if (el.id === 'local_only' && el.checked) $('#planner').value = 'local'
    if (el.id === 'discovered-models' && el.value) {
      $('#' + $('#planner').value + '_model').value = el.value
    }
  }
  return { update, input, action }
}

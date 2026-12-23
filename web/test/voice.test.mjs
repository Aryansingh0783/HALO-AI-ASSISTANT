import test from 'node:test'
import assert from 'node:assert/strict'
import { Conversation } from '../public/audio.js'
import { MicCheck } from '../public/mic-check.js'
import { voiceLine, reviseSpeech } from '../public/voice-receipts.js'

const prefs = { voice: 'jarvis', start_muted: false }
const settle = () => new Promise((resolve) => setImmediate(resolve))
async function call(options = {}) {
  const sent = [],
    shown = [],
    texts = []
  const voice = new Conversation(
    async (op, data) => {
      sent.push([op, data])
      return options.reply?.(op, data)
    },
    (status, text) => {
      if (status) shown.push(status)
      if (text) texts.push(text)
    },
  )
  if (options.start !== false) await voice.start({ ...prefs, ...options.prefs })
  return { voice, sent, shown, texts }
}

test('A call opens through Python and shows what Python reports', async () => {
  const { voice, sent, shown } = await call()
  assert.deepEqual(sent, [['voice_open', { id: voice.id, service: 'jarvis', muted: false }]])
  assert(voice.ready)
  for (const mode of ['thinking', 'speaking', 'listening']) voice.receive({ type: 'mode', mode, id: voice.id })
  assert.deepEqual(shown, ['Starting microphone', 'Listening', 'Thinking', 'Speaking', 'Listening'])
  voice.receive({ type: 'mode', mode: 'speaking', id: 'another call' })
  assert.equal(shown.at(-1), 'Listening')
  const { id } = voice
  await voice.end('Call ended')
  assert.deepEqual(sent.at(-1), ['voice_close', { id }])
  assert(!voice.open && !voice.ready && !voice.id)
  assert.equal(shown.at(-1), 'Call ended')
  await voice.end()
  assert.equal(sent.length, 2)
})

test('Text only never opens the microphone', async () => {
  const { voice, sent } = await call({ prefs: { voice: 'text' } })
  assert(!voice.open)
  assert.deepEqual(sent, [])
})

test('A refused start leaves no open call', async () => {
  const { voice, sent } = await call({ start: false, reply: (op) => op === 'voice_open' && Promise.reject('No microphone') })
  await assert.rejects(voice.start(prefs), (error) => error === 'No microphone')
  assert(!voice.open)
  assert.equal(sent.at(-1)[0], 'voice_close')
})

test('A call that was cancelled while opening is closed again', async () => {
  let open
  const { voice, sent } = await call({ start: false, reply: (op) => op === 'voice_open' && new Promise((resolve) => (open = resolve)) })
  const starting = voice.start(prefs)
  await voice.toggleMute()
  assert(!voice.open)
  open()
  await starting
  assert(!voice.ready)
  assert.deepEqual(sent.map(([op]) => op), ['voice_open', 'voice_close', 'voice_close'])
})

test('Hold to talk unmutes on press and mutes on release, in that order', async () => {
  const { voice, sent, shown } = await call({ prefs: { start_muted: true } })
  assert(voice.muted)
  assert.equal(shown.at(-1), 'Muted')
  assert(voice.beginTalk())
  assert(!voice.beginTalk())
  voice.releaseTalk()
  voice.releaseTalk()
  await settle()
  assert.deepEqual(sent.slice(1).map(([op, data]) => [op, data.kind, data.value]), [
    ['voice_input', 'mute', '0'],
    ['voice_input', 'mute', '1'],
  ])
  assert(voice.muted)
  await voice.toggleMute()
  assert(!voice.beginTalk(), 'an open microphone needs no hold')
  await voice.end()
})

test('Space interrupts a reply, and otherwise mutes', async () => {
  const { voice, sent } = await call()
  voice.receive({ type: 'mode', mode: 'speaking', id: voice.id })
  voice.receive({ type: 'requested_stop' })
  assert.deepEqual(sent.at(-1)[1], { id: voice.id, kind: 'interrupt', value: '' })
  assert(!voice.muted)
  voice.stopSpeaking()
  assert(voice.muted)
  voice.stopSpeaking()
  assert(voice.muted, 'Space never opens a muted microphone')
  await voice.end()
})

test('A failed mute ends the call, because the microphone state is unknown', async () => {
  const { voice, shown } = await call({ reply: (op) => op === 'voice_input' && Promise.reject('Lost') })
  await assert.rejects(voice.toggleMute(), (error) => error === 'Lost')
  assert(!voice.open)
  assert.equal(shown.at(-1), 'Microphone stopped')
})

test('Meters show the newest levels, hide a muted microphone and rest after a call', async () => {
  const { voice } = await call()
  assert.deepEqual(voice.visualLevels(), { input: 0, output: 0 })
  voice.meter({ input: 0.4, output: 0.2, mic_bands: [9], reply_bands: [7] })
  assert.deepEqual(voice.visualLevels(), { input: 0.4, output: 0.2 })
  assert.deepEqual(voice.visualSpectra(), { mic: [9], reply: [7] })
  await voice.toggleMute()
  assert.equal(voice.visualLevels().input, 0)
  assert.equal(voice.visualSpectra().mic, undefined)
  await voice.end()
  assert.deepEqual(voice.visualLevels(), { input: 0, output: 0 })
})

test('A call that Python ends says why', async () => {
  const { voice, shown, texts } = await call()
  voice.receive({ type: 'text', role: 'user', text: 'What time is it?', final: true, id: voice.id })
  assert.equal(texts[0].text, 'What time is it?')
  voice.receive({ type: 'ended', message: 'The microphone was unplugged.' })
  assert.equal(shown.at(-1), 'The microphone was unplugged.')
  assert(!voice.open)
})

test('The microphone test follows only the test that it started', async () => {
  const sent = [],
    shown = []
  const check = new MicCheck(async (...args) => sent.push(args), (state) => shown.push(state))
  check.receive({ active: true, level: 0.5 })
  assert.deepEqual(shown, [])
  await check.start()
  check.receive({ active: true, level: 0.5 })
  assert.equal(shown.at(-1).level, 0.5)
  check.receive({ active: false, level: 0, message: 'Sound detected.' })
  assert.deepEqual(shown.at(-1), { active: false, level: 0, message: 'Sound detected.', failed: false })
  check.stop()
  assert.deepEqual(sent, [['mic_test', { action: 'start' }]])
  await check.start()
  check.stop()
  assert.deepEqual(sent.at(-1), ['mic_test', { action: 'stop' }])

  const refused = new MicCheck(() => Promise.reject('No microphone'), (state) => shown.push(state))
  await refused.start()
  assert.deepEqual(shown.at(-1), { active: false, level: 0, message: 'No microphone', failed: true })
})

test('Transcript text and failed calls cannot impersonate a confirmed write', () => {
  const stored = { type: 'tool', name: 'save_memory', ok: true, receipt: 'saved' }
  const text = voiceLine({ ...stored, type: 'text', text: 'Saved to Memory', role: 'tool', tone: 'success' })
  assert.equal(text.role, 'agent')
  assert(!text.tone && !text.glyph)
  assert.equal(voiceLine({ ...stored, ok: 'false' }).tone, 'stopped')
  assert.equal(voiceLine({ ...stored, ok: false }).text, 'Save to Memory stopped')
  assert.equal(voiceLine({ ...stored, name: '__proto__' }).tone, 'note')
  assert.equal(voiceLine({ ...stored, name: '__proto__' }).text, 'Tool returned a result')
  assert.equal(voiceLine(stored).text, 'Saved to Memory')
  assert.equal(voiceLine({ ...stored, name: 'open_app', receipt: undefined }).text, 'Open app done')
  assert.match(voiceLine({ ...stored, ok: false, receipt: 'approval_declined' }).text, /declined/)
})

test('A phrase that is sent again replaces its earlier version', () => {
  const items = [{ role: 'user', segment: 'a', session: 1, text: 'What', final: false }]
  assert(reviseSpeech(items, { role: 'user', segment: 'a', text: 'What time', final: true }, 1))
  assert.equal(items[0].text, 'What time')
  assert(!reviseSpeech(items, { role: 'user', text: 'What', final: true }, 1))
})

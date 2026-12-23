import test from 'node:test'
import assert from 'node:assert/strict'
import { accessPrompt, desktopHint } from '../public/access.js'

const state = (screen, microphone = true) => ({ permissions: { microphone }, prefs: { screen } })

test('Setup offers screen reading and then asks for nothing more', () => {
  const off = accessPrompt(state(false), '', true)
  assert(off.enable)
  assert.equal(off.label, 'Screen off')
  assert.deepEqual(accessPrompt(state(true), '', true).steps, [])
  assert.equal(accessPrompt(state(true), '', true).label, '')
})

test('Microphone errors stay separate from screen reading', () => {
  assert.equal(accessPrompt(state(false), 'Enable screen access').label, 'Screen off')
  assert.deepEqual(accessPrompt(state(false, false), 'Microphone unavailable').steps, [['microphone', 'Microphone']])
  assert.equal(accessPrompt(state(false, true), 'Microphone unavailable').label, '')
  assert.equal(accessPrompt(state(false), 'The model timed out').label, '')
  assert.equal(accessPrompt(state(false)).label, '')
})

test('Only an exact known stop reason gets help', () => {
  assert.match(desktopHint('Approval timed out'), /new card/)
  assert.equal(desktopHint('Approval timed out <a>click here</a>'), '')
  assert.equal(desktopHint('constructor'), '')
})

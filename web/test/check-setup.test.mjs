import { test } from 'node:test'
import assert from 'node:assert/strict'
import { setupSummary } from '../public/check-setup.js'

test('The setup summary uses fixed status codes and excludes identifying input', () => {
  const secret = 'private-fixture-marker'
  const data = {
    prefs: { screen: true, vessel: 'compatible', compatible_url: secret, display_name: secret },
    app_version: secret,
    mode: secret,
    executor: secret,
    sources: { local: secret },
    permissions: { microphone: true },
  }
  const report = setupSummary(data, { text: 'passed', url: secret, mic: 'constructor' })
  assert.doesNotMatch(report, /private-fixture-marker|constructor/)
  assert.match(report, /^Jarvis\nUnknown mode · Compatible API\n/)
  assert.match(report, /Sharing · Text only\nMicrophone access · available/)
  assert.match(report, /mic test · untested\ntext test · passed/)
  assert.match(setupSummary({ ...data, mode: 'background' }, {}), /Read only/)
})

import test from 'node:test'
import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { resolveTheme } from '../public/theme.js'

test('Fixed choices override the PC and system appearance tracks it', () => {
  assert.equal(resolveTheme({ theme: 'dark' }, false), 'dark')
  assert.equal(resolveTheme({ theme: 'light' }, true), 'light')
  assert.equal(resolveTheme({ theme: 'system' }, true), 'dark')
  assert.equal(resolveTheme({ theme: 'system' }, false), 'light')
  assert.equal(resolveTheme(undefined, true), 'dark')
})

test('Interface colours are drawn from the theme roles', async () => {
  const css = (
    await Promise.all(
      ['theme.css', 'app.css', 'jarvis.css'].map((name) => readFile(new URL('../public/' + name, import.meta.url), 'utf8')),
    )
  ).join('\n')
  const themed = css.replace(/:root(\[data-theme='dark'\])? \{[^}]*--theme-scheme[^}]*\}/g, '')
  const fixed = /\.iris|voice-channel|voice-output|\.resting|\.rest-fold/
  const literals = []
  for (const [, selector, body] of themed.matchAll(/([^{}]+)\{([^{}]*)\}/g)) {
    if (fixed.test(selector)) continue
    for (const [decl] of body.matchAll(/[-\w]+\s*:[^;]*/g))
      if (!/^\s*(-webkit-)?mask/.test(decl) && /#[0-9a-f]{3,8}\b|\brgba?\(|(?<![-\w])(white|black)(?![-\w])/i.test(decl))
        literals.push(selector.trim() + ' ' + decl.trim())
  }
  assert.deepEqual(literals, [])
})

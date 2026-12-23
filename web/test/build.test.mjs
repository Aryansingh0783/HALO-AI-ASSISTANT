import { test } from 'node:test'
import assert from 'node:assert/strict'
import { execFile } from 'node:child_process'
import { mkdtemp, readdir, readFile, rm } from 'node:fs/promises'
import { join } from 'node:path'
import { tmpdir } from 'node:os'
import { fileURLToPath } from 'node:url'
import { promisify } from 'node:util'

const run = promisify(execFile)
const script = fileURLToPath(new URL('../scripts/build.mjs', import.meta.url))
const shipped = fileURLToPath(new URL('../../src/jarvis/ui/web/page/', import.meta.url))
const text = (name) => /\.(js|css|html|svg)$/.test(name)
async function contents(dir) {
  const names = (await readdir(dir)).sort()
  return Promise.all(
    names.map(async (name) => {
      const data = await readFile(join(dir, name))
      // Git can change the line endings of a checkout.
      return [name, text(name) ? data.toString().replaceAll('\r\n', '\n') : data.toString('base64')]
    }),
  )
}

test('The shipped page is the build of these sources, with nothing old in it', async (t) => {
  const stage = await mkdtemp(join(tmpdir(), 'page-'))
  t.after(() => rm(stage, { recursive: true, force: true }))
  await run(process.execPath, [script, '--stage', stage])
  const fresh = await contents(join(stage, 'dist'))
  assert.deepEqual(await contents(shipped), fresh)
  await assert.rejects(run(process.execPath, [script, '--stage', stage]), /EEXIST/)
})

test('The page loads only its own files, in the right order', async () => {
  const html = await readFile(join(shipped, 'index.html'), 'utf8')
  assert.match(html, /<title>Jarvis<\/title>/)
  assert.match(html, /src="\.\/qwebchannel\.js"><\/script><script type="module" src="\.\/app\.js">/)
  assert.doesNotMatch(html, /(src|href)="(https?:)?\/\//)
})

test('No text of a removed part is left in the page', async () => {
  for (const [name, source] of await contents(shipped)) {
    // The licence part has to name Hover.
    if (!/\.(js|html)$/.test(name) || source.includes('Prompt Advisers')) continue
    const found = source.match(/\bHover\b|YOLO|\bfish|gemini|codex|claude|tauri|omarchy|Decision 2|getUserMedia/gi) || []
    // ":hover" is a CSS state.
    assert.deepEqual(found.filter((word) => word !== 'hover'), [], name)
  }
})

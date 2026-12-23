import { notices, thirdPartyNotices } from './notices.mjs'
import { illustrations } from './illustrations.mjs'
import { build, transform } from 'esbuild'
import { copyFile, mkdir, readdir, readFile, rm, writeFile } from 'node:fs/promises'
import { basename, join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
process.chdir(fileURLToPath(new URL('..', import.meta.url)))
const isolated = process.argv[2] === '--stage'
if (process.argv.length !== (isolated ? 4 : 2))
  throw new Error('Use build.mjs [--stage <empty parent directory>]')
// The page ships with the Python package, so users need no Node.
const dist = isolated ? resolve(process.argv[3], 'dist') : resolve('../src/jarvis/ui/web/page')
await mkdir(dist, { recursive: !isolated })
// A checkout on Windows can hold other line endings. The result must not differ.
const text = async (file) => (await readFile(file, 'utf8')).replaceAll('\r\n', '\n')
const written = new Set()
const target = (name) => {
  written.add(name)
  return join(dist, name)
}
const icons =
  'waveform arrow-up-left phone-disconnect crosshair cursor-click cursor check-circle check caret-down caret-right arrow-up arrow-right arrow-square-out sliders-horizontal dots-six-vertical x stop-circle stop pause play power microphone microphone-slash notebook brain plugs-connected plugs globe-hemisphere-west globe magnifying-glass stack stack-simple database download-simple upload-simple image-square image shield-check shield-warning warning-circle lock-key eye list plus minus copy trash lightning folder-open monitor arrow-clockwise arrow-counter-clockwise circle circle-half squares-four map-pin code timer pulse chat-circle-text chats-circle speaker-high wrench user keyboard compass arrow-left files'
    .toLowerCase()
    .split(' ')
const collection = {}
for (const name of icons) {
  collection[name] = await text(
    resolve('node_modules/@phosphor-icons/core/assets/regular', name + '.svg'),
  )
}
// Fail the build when the interface references an icon the sprite lacks.
// A missing symbol renders as an empty box and is easy to ship unnoticed.
{
  const used = new Set()
  for (const file of await readdir('public')) {
    if (!/\.(js|html)$/.test(file)) continue
    const source = await readFile(resolve('public', file), 'utf8')
    for (const m of source.matchAll(/\bicon\(\s*['"]([a-z][a-z0-9-]*)['"]/g)) used.add(m[1])
    for (const m of source.matchAll(/#i-([a-z][a-z0-9-]*)/g)) used.add(m[1])
    for (const m of source.matchAll(/\bicon:\s*['"]([a-z][a-z0-9-]*)['"]/g)) used.add(m[1])
  }
  const missing = [...used].filter((name) => !(name in collection)).sort()
  if (missing.length) throw new Error('Icons used by the interface but missing from the sprite: ' + missing.join(', '))
}
const svg = await text('scripts/brand.svg')
const entries = Object.entries(collection)
  .map(
    ([name, s]) =>
      '<symbol id="i-' +
      name +
      '" viewBox="0 0 256 256">' +
      s.slice(s.indexOf('>') + 1, s.lastIndexOf('</svg>')) +
      '</symbol>',
  )
  .join('')
const html = (await text('public/index.html')).replace(
  '<body>',
  '<body><svg class="symbols" aria-hidden="true" width="0" height="0">' + entries + '</svg>',
)
await writeFile(target('index.html'), html)
await writeFile(target('brand.svg'), svg)
await copyFile('public/firecrawl.png', target('firecrawl.png'))
for (const [name, source] of Object.entries(illustrations)) {
  if (/NaN|undefined|Infinity/.test(source)) throw Error('Invalid artwork in ' + name)
  await writeFile(target(name + '.svg'), source)
}
for (const folder of ['geist', 'geist-mono'])
  await copyFile(
    'node_modules/@fontsource-variable/' + folder + '/files/' + folder + '-latin-wght-normal.woff2',
    target(folder + '.woff2'),
  )
for (const face of ['normal', 'italic'])
  await copyFile(
    'node_modules/@fontsource-variable/newsreader/files/newsreader-latin-standard-' + face + '.woff2',
    target('display-' + face + '.woff2'),
  )
const theme = await text('public/theme.css')
async function stylesheet(source, destination) {
  const styles = await text(source)
  const css = await transform(theme + styles, {
    loader: 'css',
    minify: true,
    target: ['chrome120'],
  })
  await writeFile(destination, css.code)
}
await stylesheet('public/app.css', target('app.css'))

const bundle = await build({
  metafile: true,
  plugins: [notices()],
  entryPoints: { app: 'public/app.js' },
  // The page keeps Hover's imports. Python answers them instead of Tauri.
  alias: {
    '@tauri-apps/api/core': './public/host.js',
    '@tauri-apps/api/event': './public/host.js',
  },
  outdir: dist,
  bundle: true,
  minify: true,
  splitting: true,
  legalComments: 'none',
  charset: 'ascii',
  target: ['chrome120'],
  platform: 'browser',
  format: 'esm',
  chunkNames: 'part-[hash]',
})
for (const file of Object.keys(bundle.metafile.outputs)) written.add(basename(file))
if (!isolated) {
  // Old parts must not ship with the app.
  for (const name of await readdir(dist))
    if (!written.has(name)) await rm(join(dist, name), { recursive: true })
  await writeFile('../THIRD_PARTY_NOTICES.md', await thirdPartyNotices())
}
console.log('Built the page')

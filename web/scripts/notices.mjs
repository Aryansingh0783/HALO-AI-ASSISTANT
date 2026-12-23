// Load the license text from the versions actually shipped in the webview.
import { readFile } from 'node:fs/promises'
import { resolve } from 'node:path'

const packages = [
  'diff',
  'dompurify',
  'markdown-it',
  'entities',
  'linkify-it',
  'mdurl',
  'punycode.js',
  'uc.micro',
  '@phosphor-icons/core',
  '@fontsource-variable/geist',
  '@fontsource-variable/geist-mono',
  '@fontsource-variable/newsreader',
]

async function licenseTerms(name, file) {
  let terms = (await readFile(resolve('node_modules', name, file), 'utf8')).replaceAll('\r\n', '\n').trim()
  if (name.startsWith('@fontsource-variable/')) {
    // Both faces have the same owner. Retain the attribution once and
    // the complete OFL without the font index's project links.
    const [index, ...license] = terms.split('\n')
    const owners = [...new Set(index.match(/Copyright \d{4} The [a-z ]+ Project Authors/gi))]
    if (owners.length !== 1 || !terms.includes('SIL Open Font License'))
      throw Error('Check font attribution for ' + name)
    terms = [owners[0], ...license].join('\n')
  }
  return terms
}

async function licenses() {
  const hover = (await readFile(resolve('LICENSE'), 'utf8')).replaceAll('\r\n', '\n').trim()
  const files = await Promise.all(
    packages.map(async (name) => {
      const meta = JSON.parse(await readFile(resolve('node_modules', name, 'package.json'), 'utf8'))
      const file = { 'punycode.js': 'LICENSE-MIT.txt', 'uc.micro': 'LICENSE.txt' }[name] || 'LICENSE'
      return { name, version: meta.version, license: meta.license, terms: await licenseTerms(name, file) }
    }),
  )
  return [{ name: 'Hover', version: '0.9.10', license: 'MIT', terms: hover }, ...files]
}

const uses = {
  Hover: 'The layout, look, motion and most of the code of the interface.',
  '@phosphor-icons/core': 'Icons.',
  '@fontsource-variable/geist': 'Font Geist.',
  '@fontsource-variable/geist-mono': 'Font Geist Mono.',
  '@fontsource-variable/newsreader': 'Font Newsreader.',
}

export async function thirdPartyNotices() {
  const parts = (await licenses()).map(
    ({ name, version, license, terms }) =>
      `## ${name} ${version} (${license})\n\n${uses[name] ? uses[name] + '\n\n' : ''}\`\`\`text\n${terms}\n\`\`\`\n`,
  )
  return `# Third-party notices

These parts are inside the built page in \`src/jarvis/ui/web/page\`. \`npm run build\` in \`web\` writes
this file. The Firecrawl logo belongs to Firecrawl and marks the use of its service.

${parts.join('\n')}`
}

export function notices() {
  return {
    name: 'interface-notices',
    setup(builder) {
      builder.onResolve({ filter: /^ui:licenses$/ }, () => ({ namespace: 'licenses', path: 'ui' }))
      builder.onLoad({ filter: /.*/, namespace: 'licenses' }, async () => {
        const files = await licenses()
        return { contents: JSON.stringify({ files }), loader: 'json' }
      })
    },
  }
}

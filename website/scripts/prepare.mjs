import { cpSync, mkdirSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

const here = fileURLToPath(new URL('..', import.meta.url))
const stable = process.env.STABLE_TAG || 'v1.0.39'
if (!/^v\d+\.\d+\.\d+$/.test(stable)) throw Error('Invalid STABLE_TAG')
const legacy = stable === 'v1.0.39'
const repo = 'https://github.com/digglepress/bumble-cd'
const output = resolve(here, '.content')
const read = (path) => readFileSync(path, 'utf8').replaceAll('\r', '')
const write = (path, body) => writeFileSync(resolve(output, path), body)

rmSync(output, { force: true, recursive: true })
// Only the current build's generated channels belong in the image.
for (const channel of ['stable', 'preview']) {
  rmSync(resolve(here, 'static/shots', channel), { force: true, recursive: true })
}
mkdirSync(resolve(output, 'preview'), { recursive: true })
for (const icon of ['bumblecd.png', 'bumblecd-icon.svg']) {
  cpSync(resolve(here, '../static', icon), resolve(here, 'static', icon))
}

const sidebars = {}
const versions = []
for (const preview of [false, true]) {
  // A new release carries its own guides, navigation and screenshots in the tag.
  const root =
    !preview && !legacy && process.env.STABLE_ROOT ? resolve(process.env.STABLE_ROOT, 'website') : here
  const prefix = preview ? 'preview/' : ''
  const channel = preview ? 'preview' : 'stable'
  const ref = preview ? 'development' : stable
  const old = !preview && legacy
  const categories = JSON.parse(read(resolve(root, 'content.json')))
  const shots = old ? resolve(here, 'static/shots', stable) : resolve(root, '../.github/screenshots')
  if (!old) cpSync(shots, resolve(here, 'static/shots', channel), { recursive: true })

  const navigation = []
  for (const [label, slugs] of Object.entries(categories)) {
    const cluster = label === 'Cluster operations'
    if (old && cluster) continue
    const items = []
    for (const slug of slugs) {
      const file = (cluster ? 'cluster/' : 'docs/') + slug + '.mdx'
      const [heading, ...lines] = read(resolve(root, file)).split('\n')
      const title = heading.slice(2)
      const route = prefix + (slug === 'index' ? '' : slug + '/')
      const screenshots = old ? stable : channel
      let content = lines
        .join('\n')
        .replaceAll('{ref}', ref)
        .replaceAll('<Shot ', '<Shot revision="' + screenshots + '" ')
      if (preview) {
        content = content
          .replace(/\]\(\/docs\/(?!preview\/)/g, '](/docs/preview/')
          .replace('## Install the latest release', '## Install the development checkout')
          .replace(
            'curl -fsSL ' + repo + '/releases/latest/download/install.sh | sudo bash',
            [
              'sudo git clone --branch development --single-branch ' + repo + '.git /opt/bumblecd',
              'cd /opt/bumblecd',
              'sudo bash deploy/install.sh',
            ].join('\n'),
          )
          .replace(
            'The installer downloads the release bundle and digest-pinned image, prepares',
            'The installer builds from your checkout, prepares',
          )
      }
      if (old) {
        // Keep the historical image, CLI spelling and certificate identity intact.
        content = content
          .replaceAll('BUMBLECD_', 'WAGGLE_')
          .replaceAll('bumblecd', 'waggle')
          .replaceAll('BumbleCD', 'Waggle')
          .replaceAll('digglepress/bumble-cd/.github/workflows', 'digglepress/waggle/.github/workflows')
          .replaceAll('`digglepress/bumble-cd`', '`digglepress/waggle`')
          .replaceAll('--branch development', '--branch ' + stable)
        if (slug === 'testing')
          content = content.split('| Focused command')[0].replace(', and cluster operations', '')
      }
      versions.push({ preview, route, title, file, id: prefix + slug, content })
      items.push(prefix + slug)
    }
    navigation.push({ type: 'category', label, items, collapsed: label !== 'Getting started' })
  }
  sidebars[channel] = navigation
}
// A new topic may only exist on one branch. Switch to the other channel's
// index instead of linking to a missing page.
const routes = new Set(versions.map(({ route }) => route))
for (const { preview, route, title, file, id, content } of versions) {
  const other = preview ? route.slice('preview/'.length) : 'preview/' + route
  const alternate = routes.has(other) ? other : preview ? '' : 'preview/'
  const frontmatter = [
    '---',
    'title: ' + JSON.stringify(title),
    'slug: /' + route,
    'custom_edit_url: ' + repo + '/edit/development/website/' + file,
    '---',
    '',
    '<Channel preview={' + preview + '} alternate="/docs/' + alternate + '" />',
    '',
  ]
  write(id + '.mdx', frontmatter.join('\n') + content)
}
write('sidebar.json', JSON.stringify(sidebars, null, 2))

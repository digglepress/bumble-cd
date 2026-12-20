import { test } from 'node:test'
import assert from 'node:assert/strict'
import { existsSync, readFileSync, readdirSync } from 'node:fs'
import { resolve } from 'node:path'
const source = (path) => readFileSync(resolve('.content', path), 'utf8')

test('every generated guide has its own output, correct channel and full screenshots', () => {
  for (const prefix of ['', 'preview/']) {
    const docs = readdirSync('.content/' + prefix).filter((p) => p.endsWith('.mdx'))
    assert.ok(docs.length >= 27)
    for (const file of docs) {
      const body = source(prefix + file)
      assert.ok(body.includes('preview={' + !!prefix + '}'))
      assert.ok(!body.includes('{ref}'))
      const route = body.match(/^slug: (.*)$/m)[1]
      assert.ok(existsSync('build/docs' + route + 'index.html'), route)
      for (const [, revision, name] of body.matchAll(/<Shot revision="([^"]+)" name="([^"]+)"/g)) {
        for (const mode of ['light', 'dark']) {
          const image = readFileSync('build/shots/' + revision + '/' + name + '-' + mode + '.png')
          assert.ok(image.readUInt32BE(16) >= 1920)
          assert.ok(image.readUInt32BE(20) >= 1080)
        }
      }
    }
  }
  assert.ok(existsSync('build/pagefind/pagefind.js'))
})
test('installers and cluster features follow the selected release', () => {
  const tag = process.env.STABLE_TAG || 'v1.0.39'
  const command = 'curl -fsSL https://github.com/digglepress/bumble-cd/releases/latest/download/install.sh | sudo bash'
  assert.equal(source('install.mdx').split('\n').find((line) => line.startsWith('curl ')), command)
  assert.match(source('preview/install.mdx'), /git clone --branch development/)
  assert.match(source('preview/health.mdx'), /Monitor only/)
  if (tag === 'v1.0.39') {
    assert.match(source('install.mdx'), /\/opt\/waggle/)
    assert.doesNotMatch(source('installer.mdx'), /BUMBLECD_/)
    assert.ok(!existsSync('.content/health.mdx'))
  }
})

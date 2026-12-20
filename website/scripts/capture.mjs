// Usage: node scripts/capture.mjs <built checkout> <preview|v1.0.39>
import { spawn } from 'node:child_process'
import { randomUUID } from 'node:crypto'
import { mkdir } from 'node:fs/promises'
import { createRequire } from 'node:module'
import { resolve } from 'node:path'
import { setTimeout as wait } from 'node:timers/promises'
import { fileURLToPath } from 'node:url'

const { chromium } = createRequire(new URL('../../frontend/package.json', import.meta.url))('playwright')
const [root, revision] = process.argv.slice(2)
if (!root || !/^(preview|v\d+\.\d+\.\d+)$/.test(revision))
  throw Error('Supply the checkout and its release tag or preview')
const preview = revision === 'preview'
const output = fileURLToPath(
  new URL(preview ? '../../.github/screenshots/' : '../static/shots/' + revision + '/', import.meta.url),
)
const password = randomUUID()
const port = 18200 + Math.floor(Math.random() * 1000)
const address = 'http://127.0.0.1:' + port
const demo = spawn(
  process.env.PYTHON || 'python',
  [fileURLToPath(new URL('demo.py', import.meta.url)), resolve(root), revision, String(port)],
  {
    env: { ...process.env, DEMO_PASSWORD: password },
    stdio: ['ignore', 'ignore', 'pipe'],
  },
)
demo.stderr.on('data', (data) => {
  if (!data.toString().includes(' HTTP/1.1" 200')) process.stderr.write(data)
})
let browser
try {
  for (let i = 0; i < 120; i++) {
    if (demo.exitCode !== null) throw Error('Fixture failed')
    if (
      await fetch(address + '/readyz')
        .then((r) => r.ok)
        .catch(() => false)
    )
      break
    await wait(300)
    if (i === 119) throw Error('Fixture not ready')
  }
  await mkdir(output, { recursive: true })
  browser = await chromium.launch()
  for (const theme of ['light', 'dark']) {
    const page = await browser.newPage({
      baseURL: address,
      viewport: { width: 1440, height: 900 },
      deviceScaleFactor: 1.5,
      reducedMotion: 'reduce',
      colorScheme: theme,
    })
    page.setDefaultTimeout(10000)
    await page.addInitScript((value) => {
      for (const key of ['waggle_theme', 'bumblecd_theme']) localStorage.setItem(key, value)
    }, theme)
    const shot = async (name) => {
      await page.evaluate(() => document.fonts.ready)
      await page.waitForLoadState('networkidle')
      await page.evaluate(() => {
        document.activeElement.blur()
        window.scrollTo(0, 0)
      })
      const body = await page.locator('body').innerText()
      if (
        body.includes(password) ||
        /could not load|page not found|something went wrong|couldn’t load|^Loading/i.test(body) ||
        body.length < 160
      )
        throw Error('Check ' + name + ' at ' + page.url() + ' ' + body.slice(-160))
      console.log(theme, name, body.split('\n').slice(-2).join(' ').slice(-60))
      await page.screenshot({
        path: output + name + '-' + theme + '.png',
        fullPage: true,
        animations: 'disabled',
      })
    }
    await page.goto('/login/')
    await page.locator('[name=username]').fill('demo')
    await page.locator('[name=password]').fill(password)
    await page.getByRole('button', { name: 'Sign in' }).click()
    await page.getByRole('heading', { name: 'Dashboard', exact: true }).waitFor()
    await shot('dashboard')
    for (const [name, path] of Object.entries({
      environment: '/apps/environments/1/',
      'database-catalog': '/apps/environments/1/new/',
      'service-overview': '/apps/1/',
      'database-backups': '/apps/2/backups/',
      domains: '/apps/1/domains/',
      integrations: '/apps/integrations/',
      team: '/team/',
      servers: '/servers/',
      ...(preview ? { monitoring: '/apps/1/monitoring/', jobs: '/apps/1/jobs/' } : {}),
    })) {
      await page.goto(path)
      await shot(name)
    }
    const name = 'Storefront ' + theme
    const button = (name) => page.getByRole('button', { name, exact: true })
    const link = (name) => page.getByRole('link', { name, exact: true })
    await page.goto('/apps/4/')
    await link('Save as Stack').click()
    await page.getByLabel('Stack name').fill(name)
    await page.getByLabel('Version notes').fill('Web server defaults')
    await button('Save Stack').click()
    await link('Create services').click()
    await button('Configure services').click()
    await page.getByLabel('Project').selectOption({ label: 'Storefront' })
    await page.getByLabel('Environment').first().selectOption({ label: 'Staging' })
    await page.getByLabel('Service name').fill('catalog')
    await button('Duplicate').click()
    await page.getByLabel('Service name').last().fill('invoices')
    await page.getByLabel('Deploy after creation').uncheck()
    await button('Generate plan').click()
    await button('Continue to apply').waitFor()
    await shot('stack-plan')
    await page.close()
  }
} finally {
  demo.kill()
  await browser?.close()
}

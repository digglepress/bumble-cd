import { defineConfig } from '@playwright/test'
const external = process.env.TEST_SITE_URL
const baseURL = external || 'http://127.0.0.1:4178'
export default defineConfig({
  testDir: 'tests',
  testMatch: '**/*.spec.ts',
  use: { baseURL, trace: 'retain-on-failure' },
  workers: 2,
  webServer: external
    ? undefined
    : {
        command: 'npm run serve -- --host 127.0.0.1 --port 4178',
        url: baseURL,
        timeout: 60000,
      },
})

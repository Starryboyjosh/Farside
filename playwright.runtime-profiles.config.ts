import { defineConfig, devices } from '@playwright/test'

const runtimeUrl = process.env.FARSIDE_RUNTIME_URL ?? 'http://127.0.0.1:13000'

export default defineConfig({
  testDir: './e2e',
  testMatch: '**/runtime_profiles.e2e.ts',
  fullyParallel: false,
  forbidOnly: !!process.env.CI,
  retries: 0,
  reporter: 'line',
  use: {
    ...devices['Desktop Chrome'],
    baseURL: runtimeUrl,
    browserName: 'chromium',
    trace: 'retain-on-failure',
  },
})

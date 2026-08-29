import { defineConfig } from '@playwright/test';

export default defineConfig({
  testDir: './e2e',
  fullyParallel: false,
  workers: 1,
  use: {
    baseURL: 'http://127.0.0.1:18765',
    browserName: 'chromium',
    trace: 'retain-on-failure',
    screenshot: 'only-on-failure',
  },
  webServer: {
    command: 'python3 e2e/server.py',
    url: 'http://127.0.0.1:18765/api/bootstrap',
    timeout: 120_000,
    reuseExistingServer: false,
  },
});

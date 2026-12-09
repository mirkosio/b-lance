import { defineConfig, devices } from '@playwright/test';

const PORT = Number(process.env.E2E_PORT || 8040);
const PYTHON = process.env.PYTHON_BIN || 'python3';

export default defineConfig({
  testDir: './tests',
  timeout: 30_000,
  fullyParallel: false,
  workers: 1,
  retries: process.env.CI ? 1 : 0,
  reporter: 'list',
  use: {
    baseURL: `http://127.0.0.1:${PORT}`,
    trace: 'retain-on-failure',
    launchOptions: process.env.CHROME_PATH
      ? { executablePath: process.env.CHROME_PATH }
      : {},
  },
  webServer: {
    // Database usa-e-getta a ogni giro: i test non toccano mai quello di sviluppo.
    command:
      `rm -f /tmp/blance-e2e.db && cd .. && PYTHONPATH=. ` +
      `DATABASE_URL=sqlite:////tmp/blance-e2e.db SECRET_KEY=e2e-only BLANCE_FX_LIVE=0 ` +
      `${PYTHON} -m uvicorn app.main:app --host 127.0.0.1 --port ${PORT}`,
    url: `http://127.0.0.1:${PORT}/health`,
    reuseExistingServer: !process.env.CI,
    timeout: 60_000,
  },
  projects: [
    { name: 'chromium', use: { ...devices['Desktop Chrome'] } },
  ],
});

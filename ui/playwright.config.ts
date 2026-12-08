import { defineConfig } from '@playwright/test';

// Lokal mit PW_CHANNEL=chrome (System-Chrome); in CI wird Chromium von Playwright installiert.
export default defineConfig({
  testDir: 'e2e',
  webServer: {
    // --host: fest auf IPv4, sonst bindet vite auf Runnern mit ::1 nur IPv6 und der Check auf
    // 127.0.0.1 läuft in den Timeout.
    command: 'npm run build && npx vite preview --host 127.0.0.1 --port 4173 --strictPort',
    url: 'http://127.0.0.1:4173',
    reuseExistingServer: !process.env.CI
  },
  use: {
    baseURL: 'http://127.0.0.1:4173',
    channel: process.env.PW_CHANNEL || undefined
  }
});

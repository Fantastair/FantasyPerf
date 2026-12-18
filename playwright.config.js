import { defineConfig } from "@playwright/test";
const built = process.env.FANTASYPERF_DIST === "1";
export default defineConfig({
  testDir: "./test/browser",
  timeout: 30000,
  fullyParallel: false,
  workers: 1,
  projects: [
    { name: "chromium", use: { browserName: "chromium" } },
    { name: "firefox", use: { browserName: "firefox" } },
    { name: "webkit", use: { browserName: "webkit" } },
  ],
  use: {
    baseURL: "http://127.0.0.1:5173",
    viewport: { width: 1440, height: 1000 },
    headless: true,
  },
  webServer: {
    command: built ? "cd dist && node ../scripts/serve.mjs" : "npm run dev",
    url: "http://127.0.0.1:5173",
    reuseExistingServer: !built,
  },
  reporter: "list",
});

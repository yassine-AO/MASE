import { defineConfig } from "@playwright/test";
export default defineConfig({
  testDir: "./tests",
  use: {
    baseURL: "http://localhost:5173",
    channel: process.env.CHROME_CHANNEL || undefined,
  },
  webServer: {
    reuseExistingServer: process.env.MASE_REUSE_VITE === "1",
    command: "npm run dev -- --strictPort",
    url: "http://localhost:5173",
  },
});

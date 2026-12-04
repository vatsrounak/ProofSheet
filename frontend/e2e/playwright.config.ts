import { defineConfig } from "@playwright/test";

export default defineConfig({
  testDir: ".",
  testMatch: "*.e2e.ts",
  timeout: 120_000,
  workers: 1,
  reporter: "list",
  use: {
    baseURL: process.env.PROOFSHEET_URL ?? "http://127.0.0.1:8000",
    headless: true,
    acceptDownloads: true,
  },
});

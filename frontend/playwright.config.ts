import { defineConfig, devices } from "@playwright/test";
import path from "path";

const localChromium =
  process.env.CHROMIUM_EXECUTABLE_PATH ||
  (process.env.LOCALAPPDATA
    ? path.join(
        process.env.LOCALAPPDATA,
        "ms-playwright",
        "chromium-1243",
        "chrome-win64",
        "chrome.exe"
      )
    : undefined);

export default defineConfig({
  testDir: "./e2e",
  outputDir: "./test-results/p55d/artifacts",
  timeout: 60000,
  expect: {
    timeout: 10000,
  },
  fullyParallel: false,
  workers: 1,
  reporter: [
    ["list"],
    ["json", { outputFile: "./test-results/p55d/results.json" }],
    ["html", { outputFolder: "./test-results/p55d/html-report", open: "never" }],
  ],
  use: {
    baseURL: process.env.NEXT_PUBLIC_APP_URL || "http://localhost:3000",
    trace: "on",
    screenshot: "on",
    video: "off",
  },
  projects: [
    {
      name: "chromium",
      use: {
        ...devices["Desktop Chrome"],
        launchOptions: localChromium ? { executablePath: localChromium } : {},
      },
    },
  ],
});

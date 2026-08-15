import { defineConfig } from "vitest/config";

export default defineConfig({
  test: {
    include: ["frontend-tests/**/*.test.js"],
    environment: "jsdom",
    setupFiles: ["frontend-tests/setup.js"],
    coverage: {
      provider: "v8",
      include: ["app/static/app.js"],
      thresholds: { statements: 90, lines: 90, functions: 90, branches: 85 },
    },
  },
});

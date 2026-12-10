import path from "node:path";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

export default defineConfig({
  plugins: [react()],
  resolve: { alias: { "@": path.resolve(import.meta.dirname, "src") } },
  test: {
    // jest-dom must share this run's `expect`, or its matchers are not registered.
    server: { deps: { inline: [/@testing-library\/jest-dom/] } },
    environment: "jsdom",
    // Typing a sentence with userEvent takes seconds under coverage on a loaded machine.
    testTimeout: 15000,
    include: ["src/**/*.test.{ts,tsx}"],
    setupFiles: ["./vitest.setup.ts"],
    coverage: {
      provider: "v8",
      include: ["src/**/*.{ts,tsx}"],
      exclude: [
        "src/**/*.test.{ts,tsx}",
        // The root layout renders <html>, which a component test cannot mount.
        "src/app/layout.tsx",
        // Thin wrappers over Radix, and server-only page shells with no logic of their own.
        "src/components/ui/**",
        "src/app/**/page.tsx",
        // React Flow needs a real layout engine and the worker needs a real Worker: Playwright
        // (e2e/map.spec.ts) covers both.
        "src/components/map/map-canvas.tsx",
        "src/lib/map/layout.worker.ts",
      ],
      thresholds: { lines: 80, functions: 80, branches: 80, statements: 80 },
    },
  },
});

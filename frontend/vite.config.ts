import { fileURLToPath } from "node:url";
import { defineConfig } from "vitest/config";
import react from "@vitejs/plugin-react";
import { snapshotServerPlugin } from "./dev/snapshotServerPlugin";

const frontendRoot = fileURLToPath(new URL(".", import.meta.url));
// Recorded dev snapshots live under `<repo>/var/dev/snapshots/`, outside the
// Vite workspace, so the dev server's file allow-list includes exactly that
// directory. The snapshot plugin resolves the recording itself and never
// depends on `fs.allow`.
const snapshotsRoot = fileURLToPath(new URL("../var/dev/snapshots/", import.meta.url));

// The frontend is served by FastAPI at / in production, so all API calls are
// same-origin. In development Vite proxies /api to the local backend.
export default defineConfig({
  plugins: [react(), snapshotServerPlugin()],
  server: {
    host: "127.0.0.1",
    port: 5173,
    fs: {
      allow: [frontendRoot, snapshotsRoot],
    },
    proxy: {
      "/api": {
        target: "http://127.0.0.1:8787",
        changeOrigin: false,
      },
    },
  },
  build: {
    outDir: "dist",
    sourcemap: false,
    rollupOptions: {
      output: {
        manualChunks: {
          react: ["react", "react-dom", "react-router-dom"],
          charts: ["lightweight-charts"],
        },
      },
    },
  },
  test: {
    environment: "jsdom",
    globals: true,
    setupFiles: ["./src/test/setup.ts"],
    css: false,
    restoreMocks: true,
    // Playwright specs live in e2e/ and need the real browser runtime. The
    // `dev/` glob covers the snapshot middleware's pure-resolver tests.
    include: ["src/**/*.{test,spec}.{ts,tsx}", "dev/**/*.{test,spec}.{ts,tsx}"],
  },
});

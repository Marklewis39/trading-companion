/// <reference types="vitest/config" />
import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// Dev only: /v1 is proxied to the demo core (python -m app.api.devserver). In the Tauri app the core's port and
// token come from the sidecar handshake instead.
const core = process.env.TC_CORE ?? "http://127.0.0.1:8765";

export default defineConfig({
  plugins: [react()],
  server: {
    host: "localhost",
    port: 5173,
    strictPort: true,
    proxy: { "/v1": { target: core, ws: true, changeOrigin: true } },
  },
  // 20 s: the test that walks through every dashboard screen needs over 5 s when all files run at once
  test: { environment: "jsdom", globals: true, testTimeout: 20_000 },
});

import { resolve } from "node:path";
import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// T24: the browser extension, built from the same components as the panel into dist-extension/.
const here = (path: string) => resolve(import.meta.dirname, path);

export default defineConfig({
  root: here("extension"),
  base: "./",
  plugins: [react()],
  build: {
    outDir: here("dist-extension"),
    emptyOutDir: true,
    modulePreload: { polyfill: false },
    rollupOptions: {
      input: { sidepanel: here("extension/sidepanel.html"), background: here("extension/background.ts") },
      output: { entryFileNames: "[name].js", chunkFileNames: "assets/[name]-[hash].js", assetFileNames: "assets/[name]-[hash][extname]" },
    },
  },
});

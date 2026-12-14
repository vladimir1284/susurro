import { defineConfig } from "vitest/config";
import { svelte } from "@sveltejs/vite-plugin-svelte";
import tailwindcss from "@tailwindcss/vite";

// The compiled console is committed in ../console (spec 09, D2) and served by the core.
export default defineConfig({
  base: "./",
  plugins: [tailwindcss(), svelte()],
  build: {
    outDir: "../console-next",
    emptyOutDir: true,
    sourcemap: false,
    target: ["es2022", "safari15"],
  },
  server: {
    proxy: { "/console": { target: "ws://127.0.0.1:8723", ws: true } },
  },
  test: { include: ["src/**/*.test.ts"], environment: "node" },
});

import { svelte } from "@sveltejs/vite-plugin-svelte";
import { defineConfig } from "vite";

// The built interface goes into the Python package, which serves it to the window.
export default defineConfig({
  plugins: [svelte()],
  base: "./",
  build: {
    outDir: "../src/meitapo/app/static",
    emptyOutDir: true,
    target: "es2023",
    chunkSizeWarningLimit: 1200,
    // Every asset is a file the page loads from 'self': a small one inlined as a data: URI
    // (the default below 4 KB) is refused by the content policy, font-src 'self'.
    assetsInlineLimit: 0,
  },
});

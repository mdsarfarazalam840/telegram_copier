import { defineConfig } from 'vite';

// Relative base so the same build works on GitHub Pages (project site under
// /telegram_copier/) and on a local preview server.
export default defineConfig({
  base: './',
  build: { outDir: 'dist', emptyOutDir: true },
});

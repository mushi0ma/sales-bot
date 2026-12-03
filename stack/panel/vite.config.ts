// The operator panel: a static app under /panel/ of the Chatwoot domain, so its calls to Chatwoot's API (/api, /auth,
// /cable, /rails) are same-origin. `npm run dev` with PANEL_DEV_TARGET=https://<domain> proxies them to the real
// Chatwoot; /panel/?demo runs on built-in sample data with no server at all.
import { defineConfig } from 'vite';
import preact from '@preact/preset-vite';

const target = process.env.PANEL_DEV_TARGET;
const proxied = (ws = false) => ({ target, changeOrigin: true, ws, headers: target ? { origin: target } : {} });

export default defineConfig({
  base: '/panel/',
  plugins: [preact()],
  server: target
    ? { proxy: { '/api': proxied(), '/auth': proxied(), '/rails': proxied(), '/cable': proxied(true) } }
    : {},
  build: { outDir: 'dist', sourcemap: false },
});

import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';

const root = fileURLToPath(new URL('./frontend/', import.meta.url));
const projectRoot = path.resolve(fileURLToPath(new URL('./', import.meta.url)));
const apiTarget = process.env.MUSIFY_API_TARGET || 'http://127.0.0.1:8080';

const MIME = {
  '.js': 'text/javascript; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.png': 'image/png',
  '.jpg': 'image/jpeg',
  '.jpeg': 'image/jpeg',
  '.svg': 'image/svg+xml',
  '.webmanifest': 'application/manifest+json',
  '.json': 'application/json',
  '.ico': 'image/x-icon',
  '.woff': 'font/woff',
  '.woff2': 'font/woff2',
  '.ttf': 'font/ttf'
};

function legacyRootAssets() {
  return {
    name: 'legacy-root-assets',
    configureServer(server) {
      server.middlewares.use((req, res, next) => {
        if (!req.url) return next();
        let urlPath;
        try {
          urlPath = decodeURIComponent(req.url.split('?')[0]);
        } catch {
          return next();
        }
        const allowed =
          /^\/(?:js|css|appimages)\//.test(urlPath) ||
          urlPath === '/manifest.webmanifest' ||
          urlPath === '/sw.js';
        if (!allowed) return next();
        const filePath = path.resolve(projectRoot, urlPath.slice(1));
        if (!filePath.startsWith(projectRoot + path.sep)) return next();
        fs.stat(filePath, (err, stat) => {
          if (err || !stat.isFile()) return next();
          res.setHeader('Content-Type', MIME[path.extname(filePath).toLowerCase()] || 'application/octet-stream');
          res.setHeader('Cache-Control', 'no-cache');
          fs.createReadStream(filePath).pipe(res);
        });
      });
    }
  };
}

function uiKitLast() {
  return {
    name: 'ui-kit-last',
    apply: 'build',
    enforce: 'post',
    generateBundle(_options, bundle) {
      const kitFiles = new Set();
      for (const [name, item] of Object.entries(bundle)) {
        if (item.type !== 'asset' || !name.endsWith('.css')) continue;
        const source = typeof item.source === 'string' ? item.source : Buffer.from(item.source).toString('utf8');
        if (source.includes('--ui-primary-soft')) kitFiles.add(name);
      }
      if (!kitFiles.size) return;
      for (const [name, item] of Object.entries(bundle)) {
        if (item.type !== 'asset' || !name.endsWith('.html')) continue;
        let html = typeof item.source === 'string' ? item.source : Buffer.from(item.source).toString('utf8');
        const kitTags = [];
        html = html.replace(/<link\b[^>]*rel="stylesheet"[^>]*>/g, tag => {
          const href = tag.match(/href="([^"]+)"/)?.[1] || '';
          if ([...kitFiles].some(file => href.endsWith('/' + file))) {
            kitTags.push(tag);
            return '';
          }
          return tag;
        });
        if (!kitTags.length) continue;
        item.source = html.replace('</head>', kitTags.join('') + '</head>');
      }
    }
  };
}

export default defineConfig({
  root,
  base: '/',
  plugins: [react(), legacyRootAssets(), uiKitLast()],
  server: {
    fs: { allow: [projectRoot] },
    proxy: {
      '/api': apiTarget,
      '/auth': apiTarget
    }
  },
  build: {
    outDir: fileURLToPath(new URL('./dist/', import.meta.url)),
    emptyOutDir: true,
    rollupOptions: {
      input: {
        index: fileURLToPath(new URL('./frontend/index.html', import.meta.url)),
        popout: fileURLToPath(new URL('./frontend/popout.html', import.meta.url)),
        status: fileURLToPath(new URL('./frontend/status.html', import.meta.url)),
        notfound: fileURLToPath(new URL('./frontend/404.html', import.meta.url))
      },
      output: {
        entryFileNames: 'assets/[name].js',
        chunkFileNames: 'assets/[name].js',
        assetFileNames: 'assets/[name][extname]'
      }
    }
  }
});

// Bundles the Worker and the page into one module: node build.mjs [outfile]
import { build } from 'esbuild';
import { readFile } from 'node:fs/promises';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
const dir = path.dirname(fileURLToPath(import.meta.url));
const text = { name: 'text', setup(b) {
  b.onResolve({ filter: /\?text$/ }, a => ({ path: path.resolve(a.resolveDir, a.path.slice(0, -5)), namespace: 'text' }));
  b.onLoad({ filter: /.*/, namespace: 'text' }, async a => ({ contents: await readFile(a.path, 'utf8'), loader: 'text' }));
} };
await build({ entryPoints: [path.join(dir, 'worker.js')], outfile: process.argv[2] || path.join(dir, 'dist/worker.js'), bundle: true, format: 'esm', target: 'es2022',
  minify: true, charset: 'utf8', external: ['cloudflare:workers'], loader: { '.png': 'binary' }, plugins: [text] });

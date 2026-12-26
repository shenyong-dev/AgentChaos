import { build } from 'vite'
import vue from '@vitejs/plugin-vue'
import { mkdir, writeFile } from 'node:fs/promises'
import { resolve } from 'node:path'

// Build the same page as a portable HTML file, without the app shell or API client.
const root = resolve(import.meta.dirname, '..')
const dir = resolve(root, '../.local/offline-demo')
const result = await build({
  root, configFile: false, publicDir: false, plugins: [vue()],
  define: { 'process.env.NODE_ENV': '"production"' },
  build: {
    write: false, minify: true, cssCodeSplit: false,
    lib: { entry: resolve(import.meta.dirname, 'replay-entry.js'), formats: ['iife'], name: 'AgentChaosReplay' }
  }
})
const assets = result[0].output
const script = assets.find(item => item.type === 'chunk').code.replaceAll(/<\/script/gi, '<\\/script')
const styles = assets.find(item => item.fileName.endsWith('.css')).source
const html = `<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; img-src data:; font-src data:">
<title>AgentChaos 多场景证据回放</title><style>${styles}</style>
<body><div id="app"></div><script>${script}</script></body></html>`
await mkdir(dir, { recursive: true })
await writeFile(resolve(dir, 'AgentChaos.html'), html)
console.log('Created .local/offline-demo/AgentChaos.html')

import { defineConfig, loadEnv } from 'vite'
import vue from '@vitejs/plugin-vue'

export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, import.meta.dirname, ['AC_API_PROXY_TARGET', 'API_PROXY_TARGET'])
  const apiProxyTarget = process.env.AC_API_PROXY_TARGET || process.env.API_PROXY_TARGET
    || env.AC_API_PROXY_TARGET || env.API_PROXY_TARGET || 'http://127.0.0.1:8000'

  return {
    plugins: [vue()],
    server: {
      port: 5173,
      proxy: {
        '/api': { target: apiProxyTarget },
        '/docs': { target: apiProxyTarget },
        '/openapi.json': { target: apiProxyTarget },
      },
    },
  }
})

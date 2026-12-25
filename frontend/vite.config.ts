import { fileURLToPath } from 'node:url'
import { defineConfig } from 'vite'
import { svelte } from '@sveltejs/vite-plugin-svelte'
import tailwindcss from '@tailwindcss/vite'

export default defineConfig(({ mode }) => {
  const demo = mode === 'demo'
  return {
    plugins: [tailwindcss(), svelte()],
    base: demo ? '/twitch-tts-app/' : '/',
    publicDir: demo ? 'demo-public' : false,
    resolve: demo
      ? {
          alias: [
            {
              find: /^\.\/api$/,
              replacement: fileURLToPath(new URL('./src/lib/demo/api.ts', import.meta.url)),
            },
          ],
        }
      : undefined,
    build: {
      outDir: demo ? 'dist-demo' : '../tts_app/web_dist',
      emptyOutDir: true,
      target: 'es2022',
      rollupOptions: {
        input: {
          main: fileURLToPath(new URL('./index.html', import.meta.url)),
          dock: fileURLToPath(new URL('./dock.html', import.meta.url)),
        },
      },
    },
    server: {
      port: 5173,
      proxy: {
        '/api': 'http://127.0.0.1:52741',
        '/overlay': 'http://127.0.0.1:52741',
        '^/dock$': 'http://127.0.0.1:52741',
      },
    },
  }
})

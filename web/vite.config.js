import { fileURLToPath, URL } from 'node:url'
import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'

// 构建产物直接落到 FastAPI 托管的静态目录，省掉一步拷贝。
export default defineConfig({
  plugins: [vue()],
  resolve: {
    alias: { '@': fileURLToPath(new URL('./src', import.meta.url)) },
  },
  build: {
    outDir: '../app/admin/static',
    emptyOutDir: true,
    rollupOptions: {
      output: {
        manualChunks(id) {
          if (id.includes('/node_modules/')) return 'vendor'
        },
      },
    },
    chunkSizeWarningLimit: 1200,
  },
  server: {
    port: 5273,
    proxy: {
      // 开发时直接连本机的机器人进程
      '/api': { target: 'http://127.0.0.1:18080', changeOrigin: true },
      '/health': { target: 'http://127.0.0.1:18080', changeOrigin: true },
    },
  },
})

import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'

// El build va directamente a donde FastAPI monta los estaticos, de modo que
// en produccion (el NAS) solo hay un servicio escuchando.
// Mismo puerto que `make serve` (API_PORT). Solo afecta al modo desarrollo:
// en produccion el frontend lo sirve la propia API.
const API = process.env.API_URL || 'http://localhost:8002'

export default defineConfig({
  plugins: [vue()],
  base: './',
  build: {
    outDir: '../src/labrag/static',
    emptyOutDir: true,
  },
  server: {
    port: 5173,
    proxy: Object.fromEntries(
      ['/search', '/documents', '/health'].map((ruta) => [
        ruta,
        { target: API, changeOrigin: true },
      ]),
    ),
  },
})

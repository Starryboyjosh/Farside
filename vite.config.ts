import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

export default defineConfig({
  plugins: [react()],
  server: {
    host: '127.0.0.1',
    port: 5174,
  },
  build: {
    target: 'es2022',
    sourcemap: true,
    license: { fileName: 'third-party-licenses.txt' },
  },
})

import react from '@vitejs/plugin-react'
import { defineConfig } from 'vitest/config'

export default defineConfig({
  plugins: [react()],
  server: { proxy: { '/api': 'http://localhost:8000' } },
  test: {
    restoreMocks: true,
    environment: 'jsdom',
    setupFiles: ['./src/test/setup.ts'],
  },
})

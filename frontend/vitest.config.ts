import { fileURLToPath, URL } from 'node:url'
import { defineConfig } from 'vitest/config'

/**
 * 单测配置（与 vite.config.ts 分开，避免 vue-tsc -b 不认识 test 字段）
 *
 * environment 用 jsdom：markdown.ts 里整套引用角标逻辑都建立在
 * document.createTreeWalker / DOMPurify 之上，没有 DOM 就只能测空壳。
 */
export default defineConfig({
  resolve: {
    alias: {
      '@': fileURLToPath(new URL('./src', import.meta.url)),
    },
  },
  test: {
    environment: 'jsdom',
    include: ['src/**/*.test.ts'],
    reporters: 'verbose',
  },
})

// Endereço da API atual (Back-end/main.py). O Next repassa /api/* para lá, então o navegador
// fala só com o próprio frontend e não há problema de CORS.
import { deploymentRewrites } from './lib/deployment-config.mjs'

/** @type {import('next').NextConfig} */
const nextConfig = {
  // Gera um servidor enxuto em .next/standalone, usado pela imagem Docker
  ...(process.env.VERCEL === '1' ? {} : { output: 'standalone' }),
  // O padrão do proxy é 30 s; o Ollama em CPU (Docker) pode demorar mais que isso
  experimental: { proxyTimeout: 120_000 },
  async rewrites() {
    return deploymentRewrites()
  },
}

export default nextConfig

// Endereço da API atual (Back-end/main.py). O Next repassa /api/* para lá, então o navegador
// fala só com o próprio frontend e não há problema de CORS.
import { deploymentRewrites } from './lib/deployment-config.mjs'

/** @type {import('next').NextConfig} */
const nextConfig = {
  poweredByHeader: false,
  async headers() {
    return [{
      source: '/:path*',
      headers: [
        { key: 'X-Content-Type-Options', value: 'nosniff' },
        { key: 'X-Frame-Options', value: 'DENY' },
        { key: 'Referrer-Policy', value: 'strict-origin-when-cross-origin' },
        { key: 'Permissions-Policy', value: 'camera=(), geolocation=(), microphone=(self)' },
      ],
    }];
  },
  // Gera um servidor enxuto em .next/standalone, usado pela imagem Docker
  ...(process.env.VERCEL === '1' ? {} : { output: 'standalone' }),
  // O padrão do proxy é 30 s; o Ollama em CPU (Docker) pode demorar mais que isso
  experimental: { proxyTimeout: 120_000 },
  async rewrites() {
    return deploymentRewrites()
  },
}

export default nextConfig

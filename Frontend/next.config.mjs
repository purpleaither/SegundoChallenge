// Endereço da API atual (Back-end/main.py). O Next repassa /api/* para lá, então o navegador
// fala só com o próprio frontend e não há problema de CORS.
import { deploymentBackends } from './lib/deployment-config.mjs'
const { BACKEND_URL, STT_URL, TTS_URL } = deploymentBackends()

/** @type {import('next').NextConfig} */
const nextConfig = {
  // Gera um servidor enxuto em .next/standalone, usado pela imagem Docker
  ...(process.env.VERCEL === '1' ? {} : { output: 'standalone' }),
  // O padrão do proxy é 30 s; o Ollama em CPU (Docker) pode demorar mais que isso
  experimental: { proxyTimeout: 120_000 },
  async rewrites() {
    return [
      { source: '/api/stt/:path*', destination: `${STT_URL}/api/stt/:path*` },
      { source: '/api/tts/:path*', destination: `${TTS_URL}/api/tts/:path*` },
      { source: '/api/:path*', destination: `${BACKEND_URL}/api/:path*` },
    ]
  },
}

export default nextConfig

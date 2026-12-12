const defaults = {
  BACKEND_URL: 'http://127.0.0.1:8000',
  STT_URL: 'http://127.0.0.1:8002',
  TTS_URL: 'http://127.0.0.1:8001',
};

/** Native Services owns /api routing; the standalone frontend uses HTTPS proxies. */
export function deploymentRewrites(env = process.env) {
  if (env.GUIA_DEPLOYMENT_MODE === 'services') return [];
  const { BACKEND_URL, STT_URL, STT_FINAL_URL, TTS_URL } = deploymentBackends(env);
  // POST /api/stt and /api/tts are handled by same-origin Route Handlers.
  // Use the fallback only after local handlers have been resolved.
  return { fallback: [
    { source: '/api/stt/health', destination: `${STT_URL}/api/stt/health` },
    { source: '/api/stt/final/health', destination: `${STT_FINAL_URL}/api/stt/health` },
    { source: '/api/tts/health', destination: `${TTS_URL}/api/tts/health` },
    { source: '/api/:path*', destination: `${BACKEND_URL}/api/:path*` },
  ] };
}

/** Resolve server-only proxies; a cloud deployment must never target this computer. */
export function deploymentBackends(env = process.env) {
  const cloud = env.VERCEL === '1';
  const missing = Object.keys(defaults).filter(key => cloud && !env[key]?.trim());
  if (missing.length) {
    throw new Error(`Configure na Vercel antes do build: ${missing.join(', ')}. Use os endereços HTTPS dos serviços publicados.`);
  }
  const backends = Object.fromEntries(Object.entries({ ...defaults, STT_FINAL_URL: env.STT_URL?.trim() || defaults.STT_URL }).map(([key, fallback]) => {
    let url;
    try { url = new URL(env[key]?.trim() || fallback); } catch {
      throw new Error(`${key} deve ser uma URL válida do serviço.`);
    }
    if (!['http:', 'https:'].includes(url.protocol) || url.username || url.password || url.search || url.hash) {
      throw new Error(`${key} deve ser uma URL HTTP/HTTPS, sem credenciais, query ou fragmento.`);
    }
    const local = /^(localhost|127(?:\.\d+){3}|0\.0\.0\.0|\[::1\])$/i.test(url.hostname);
    if (cloud && (url.protocol !== 'https:' || local)) {
      throw new Error(`${key} precisa apontar para um serviço HTTPS publicado, não localhost.`);
    }
    return [key, url.toString().replace(/\/$/, '')];
  }));
  return backends;
}

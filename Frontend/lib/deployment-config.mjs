const defaults = {
  BACKEND_URL: 'http://127.0.0.1:8000',
  STT_URL: 'http://127.0.0.1:8002',
  TTS_URL: 'http://127.0.0.1:8001',
};

/** Resolve server-only proxies; a cloud deployment must never target this computer. */
export function deploymentBackends(env = process.env) {
  const cloud = env.VERCEL === '1';
  const missing = Object.keys(defaults).filter(key => cloud && !env[key]?.trim());
  if (missing.length) {
    throw new Error(`Configure na Vercel antes do build: ${missing.join(', ')}. Use os endereços HTTPS dos serviços publicados.`);
  }
  return Object.fromEntries(Object.entries(defaults).map(([key, fallback]) => {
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
}

import { deploymentBackends } from './deployment-config.mjs';

// Keep browser requests on the frontend origin; never send a redirect or user audio to another origin.
const limits = { stt: 4 * 1024 * 1024, tts: 16 * 1024 };
const types = {
  stt: new Set(['audio/webm', 'audio/mp4', 'audio/ogg', 'audio/wav', 'audio/x-wav']),
  tts: new Set(['application/json']),
};
const privateHeaders = { 'Cache-Control': 'no-store, private', 'X-Content-Type-Options': 'nosniff' };
const errorResponse = (detail, status) => Response.json({ detail }, { status, headers: privateHeaders });

/**
 * @param {Request} request
 * @param {'stt'|'tts'} kind
 * @param {typeof fetch} upstreamFetch
 * @param {NodeJS.ProcessEnv} env
 */
export async function proxyVoice(request, kind, upstreamFetch = fetch, env = process.env) {
  if (request.method !== 'POST') return errorResponse('Método não permitido.', 405);
  const contentType = request.headers.get('content-type') || '';
  if (!types[kind].has(contentType.split(';')[0].trim().toLowerCase())) {
    return errorResponse('Formato não suportado.', 415);
  }
  const limit = limits[kind];
  if (Number(request.headers.get('content-length')) > limit) return errorResponse('Conteúdo muito grande.', 413);
  try {
    const { STT_URL, STT_FINAL_URL, TTS_URL } = deploymentBackends(env);
    const preview = kind === 'stt' && new URL(request.url).searchParams.get('preview') === 'true';
    const base = kind === 'stt' ? (preview ? STT_URL : STT_FINAL_URL) : TTS_URL;
    const target = new URL(base + '/api/' + kind);
    if (preview) {
      target.searchParams.set('preview', 'true');
    }
    const body = await request.arrayBuffer();
    if (!body.byteLength) return errorResponse('Conteúdo vazio.', 422);
    if (body.byteLength > limit) return errorResponse('Conteúdo muito grande.', 413);
    const deadline = AbortSignal.timeout(kind === 'stt' ? 50_000 : 18_000);
    const signal = AbortSignal.any([request.signal, deadline]);
    const upstream = await upstreamFetch(target, {
      method: 'POST', headers: { 'Content-Type': contentType },
      body, signal, cache: 'no-store', redirect: 'manual',
    });
    // The service is expected to answer directly. Do not expose its Location to browsers.
    if (upstream.status >= 300 && upstream.status < 400) {
      return errorResponse('Serviço de áudio retornou um redirecionamento inesperado.', 502);
    }
    if (!upstream.ok) {
      const headers = new Headers(privateHeaders);
      const retry = upstream.headers.get('retry-after');
      if (retry) headers.set('Retry-After', retry);
      const message = upstream.status === 429 ? 'Serviço de áudio ocupado. Tente novamente.'
        : 'Serviço de áudio não conseguiu processar a solicitação.';
      return Response.json({ detail: message }, { status: upstream.status, headers });
    }
    const media = (upstream.headers.get('content-type') || '').toLowerCase();
    if (kind === 'stt' && !media.includes('application/json') ||
        kind === 'tts' && !media.includes('audio/wav')) {
      return errorResponse('Serviço de áudio retornou um formato inválido.', 502);
    }
    const result = await upstream.arrayBuffer();
    if (!result.byteLength || result.byteLength > 4 * 1024 * 1024) {
      return errorResponse('Resposta de áudio inválida.', 502);
    }
    return new Response(result, {
      status: upstream.status,
      headers: { ...privateHeaders, 'Content-Type': media },
    });
  } catch (error) {
    const timeout = error instanceof Error && error.name === 'TimeoutError';
    return errorResponse(timeout ? 'O serviço de áudio demorou demais.' : 'Serviço de áudio indisponível.', timeout ? 504 : 502);
  }
}

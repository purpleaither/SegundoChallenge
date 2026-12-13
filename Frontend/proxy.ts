import { randomBytes } from 'node:crypto';
import { NextResponse, type NextRequest } from 'next/server';

const vlibras = 'https://vlibras.gov.br https://*.vlibras.gov.br';
const vlibrasCdn = 'https://cdn.jsdelivr.net/gh/spbgovbr-vlibras/';

export function proxy(request: NextRequest) {
  const nonce = randomBytes(16).toString('base64');
  const development = process.env.NODE_ENV === 'development';
  const csp = [
    "default-src 'self'",
    `script-src 'self' ${vlibras} 'nonce-${nonce}' 'strict-dynamic'${development ? " 'unsafe-eval'" : ''}`,
    "script-src-attr 'none'",
    `style-src 'self' 'unsafe-inline' ${vlibras} https://cdn.jsdelivr.net`,
    `img-src 'self' data: blob: ${vlibras} ${vlibrasCdn}`,
    `font-src 'self' data: ${vlibras} https://cdn.jsdelivr.net`,
    `connect-src 'self' ${vlibras} https://cdn.jsdelivr.net${development ? ' ws: wss:' : ''}`,
    `media-src 'self' blob: ${vlibras} ${vlibrasCdn}`,
    "worker-src 'self' blob:",
    `frame-src https://vlibras.gov.br/app/unity/ ${vlibrasCdn}`,
    "frame-ancestors 'none'",
    "object-src 'none'",
    "base-uri 'none'",
    "form-action 'self'",
  ].join('; ');

  const headers = new Headers(request.headers);
  headers.set('x-nonce', nonce);
  headers.set('Content-Security-Policy', csp);
  const response = NextResponse.next({ request: { headers } });
  response.headers.set('Content-Security-Policy', csp);
  return response;
}

export const config = {
  matcher: ['/((?!api(?:/|$)|_next/|favicon\\.ico|icon\\.svg|vlibras-symbol\\.svg).*)'],
};

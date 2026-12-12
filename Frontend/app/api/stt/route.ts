import { proxyVoice } from '@/lib/voice-proxy.mjs';

export const runtime = 'nodejs';
export const maxDuration = 60;

export function POST(request: Request) {
  return proxyVoice(request, 'stt');
}

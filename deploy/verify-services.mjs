// Executa chamadas reais. Não usar dados pessoais no texto de teste.
// node deploy/verify-services.mjs https://api.example.com [--chat]
const base = new URL(process.argv[2]);
if (base.protocol !== 'https:' || base.username || base.password || base.search || base.hash) {
  throw new Error('Informe uma URL HTTPS pública sem credenciais.');
}
const headers = process.env.VERCEL_AUTOMATION_BYPASS_SECRET
  ? { 'x-vercel-protection-bypass': process.env.VERCEL_AUTOMATION_BYPASS_SECRET }
  : {};

async function call(path, options = {}) {
  const response = await fetch(new URL(path, base), {
    ...options,
    headers: { ...headers, ...options.headers },
    signal: AbortSignal.timeout(240_000),
  });
  if (!response.ok) throw new Error(`${path}: HTTP ${response.status}`);
  return response;
}

for (const path of ['/api/health', '/api/tts/health', '/api/stt/health']) {
  const body = await (await call(path)).json();
  if (body.status !== 'ok') throw new Error(`${path}: serviço não está pronto.`);
  console.log(`${path}: pronto${body.engine ? ` (${body.engine})` : ''}`);
}

const text = 'Como faço para atualizar o Cadastro Único?';
const speech = await call('/api/tts', {
  method: 'POST',
  headers: { 'Content-Type': 'application/json' },
  body: JSON.stringify({ text }),
});
const wav = Buffer.from(await speech.arrayBuffer());
if (wav.length <= 44 || wav.toString('ascii', 0, 4) !== 'RIFF' || wav.toString('ascii', 8, 12) !== 'WAVE') {
  throw new Error('Piper não retornou áudio WAV válido.');
}
console.log(`Piper: WAV recebido (${wav.length} bytes).`);

const transcription = await (await call('/api/stt', {
  method: 'POST', headers: { 'Content-Type': 'audio/wav' }, body: wav,
})).json();
const normalized = transcription.text?.normalize('NFD').replace(/\p{M}/gu, '').toLowerCase();
if (!normalized?.includes('cadastro unico')) throw new Error('A transcrição não preservou o assunto Cadastro Único.');
console.log(`Whisper: ${transcription.text}`);

if (process.argv.includes('--chat')) {
  const answer = await (await call('/api/orientar', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ question: transcription.text }),
  })).json();
  if (!answer.answer?.trim() || answer.status === 'erro_api') throw new Error('O agente não concluiu a orientação.');
  console.log(`Agente: ${answer.status}; ${answer.sources?.length ?? 0} fontes.`);
  if (!answer.sources?.length) throw new Error('A orientação sobre Cadastro Único não apresentou fontes.');
}

console.log('Fluxo real de voz validado.');

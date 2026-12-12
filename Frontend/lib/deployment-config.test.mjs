import assert from 'node:assert/strict';
import test from 'node:test';
import { deploymentBackends, deploymentRewrites } from './deployment-config.mjs';
const published = { VERCEL: '1', BACKEND_URL: 'https://api.example.com/', STT_URL: 'https://stt.example.com', TTS_URL: 'https://tts.example.com' };
test('native Services handles API routing without localhost or external proxies', () => {
  assert.deepEqual(deploymentRewrites({ VERCEL: '1', GUIA_DEPLOYMENT_MODE: 'services' }), []);
  assert.deepEqual(deploymentRewrites(published), { fallback: [
    { source: '/api/stt/health', destination: 'https://stt.example.com/api/stt/health' },
    { source: '/api/stt/final/health', destination: 'https://stt.example.com/api/stt/health' },
    { source: '/api/tts/health', destination: 'https://tts.example.com/api/tts/health' },
    { source: '/api/:path*', destination: 'https://api.example.com/api/:path*' },
  ] });
  assert.throws(() => deploymentRewrites({ VERCEL: '1' }), /BACKEND_URL/);
});
test('keeps the existing local Docker/dev defaults', () => {
  assert.deepEqual(deploymentBackends({}), { BACKEND_URL: 'http://127.0.0.1:8000', STT_URL: 'http://127.0.0.1:8002', STT_FINAL_URL: 'http://127.0.0.1:8002', TTS_URL: 'http://127.0.0.1:8001' });
  assert.equal(deploymentBackends({ BACKEND_URL: 'http://backend:8000/' }).BACKEND_URL, 'http://backend:8000');
});
test('requires every cloud service and preserves URL prefixes', () => {
  assert.throws(() => deploymentBackends({ VERCEL: '1' }), /BACKEND_URL, STT_URL, TTS_URL/);
  assert.equal(deploymentBackends(published).BACKEND_URL, 'https://api.example.com');
  assert.equal(deploymentBackends({ ...published, BACKEND_URL: 'https://example.com/backend/' }).BACKEND_URL, 'https://example.com/backend');
});
test('rejects localhost, invalid protocols and credential-bearing cloud URLs', () => {
  for (const value of ['http://127.0.0.1:8000', 'https://localhost', 'https://[::1]', 'ftp://api.example.com', 'https://user:secret@api.example.com', 'https://api.example.com?key=secret', 'not-a-url']) {
    assert.throws(() => deploymentBackends({ ...published, BACKEND_URL: value }));
  }
});

test('supports an independent HTTPS final service with no browser-controlled destination',()=>{
 const env={...published, STT_FINAL_URL:'https://medium.example.com/'};
 assert.equal(deploymentBackends(env).STT_FINAL_URL,'https://medium.example.com');
 assert.equal(deploymentRewrites(env).fallback[1].destination,'https://medium.example.com/api/stt/health');
 assert.throws(()=>deploymentBackends({...env,STT_FINAL_URL:'http://127.0.0.1:8003'}));
});

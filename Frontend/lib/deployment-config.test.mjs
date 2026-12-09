import assert from 'node:assert/strict';
import test from 'node:test';
import { deploymentBackends } from './deployment-config.mjs';
const published = { VERCEL: '1', BACKEND_URL: 'https://api.example.com/', STT_URL: 'https://stt.example.com', TTS_URL: 'https://tts.example.com' };
test('keeps the existing local Docker/dev defaults', () => {
  assert.deepEqual(deploymentBackends({}), { BACKEND_URL: 'http://127.0.0.1:8000', STT_URL: 'http://127.0.0.1:8002', TTS_URL: 'http://127.0.0.1:8001' });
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

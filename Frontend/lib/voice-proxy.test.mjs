import assert from 'node:assert/strict';
import test from 'node:test';
import { proxyVoice } from './voice-proxy.mjs';

const env = { VERCEL:'1', BACKEND_URL:'https://api.example.com', STT_URL:'https://stt.example.com', TTS_URL:'https://tts.example.com' };
const post = (path, body, contentType) => new Request('https://frontend.example.com/api/' + path, { method:'POST', body, headers:{'Content-Type':contentType} });
test('forwards the exact audio bytes and preview query, without a browser redirect', async () => {
  const response = await proxyVoice(post('stt?preview=true&target=evil.example', new Uint8Array([82,73,70,70]), 'audio/wav'), 'stt', async (url, init) => {
    assert.equal(url.toString(), 'https://stt.example.com/api/stt?preview=true');
    assert.deepEqual([...new Uint8Array(init.body)], [82,73,70,70]);
    assert.equal(init.redirect, 'manual');
    assert.equal(init.headers['Content-Type'], 'audio/wav');
    return Response.json({text:'Tarifa Social'});
  }, env);
  assert.equal(response.status, 200);
  assert.equal(response.headers.get('location'), null);
  assert.match(response.headers.get('cache-control'), /no-store/);
  assert.equal((await response.json()).text, 'Tarifa Social');
});
test('returns binary TTS response on the original domain', async () => {
  const response = await proxyVoice(post('tts', '{"text":"Olá"}', 'application/json'), 'tts', async (url, init) => {
    assert.equal(url.toString(), 'https://tts.example.com/api/tts');
    assert.equal(new TextDecoder().decode(init.body), '{"text":"Olá"}');
    return new Response(new Uint8Array([82,73,70,70]),{headers:{'Content-Type':'audio/wav'}});
  },env);
  assert.equal(response.status,200);
  assert.equal(response.headers.get('content-type'),'audio/wav');
  assert.deepEqual([...new Uint8Array(await response.arrayBuffer())],[82,73,70,70]);
});
test('rejects redirects, invalid media and invalid configuration', async () => {
  const response = await proxyVoice(post('tts','{"text":"Olá"}','application/json'),'tts',async()=>new Response(null,{status:307,headers:{Location:'https://other.example'}}),env);
  assert.equal(response.status,502);
  assert.equal(response.headers.get('location'),null);
  assert.equal((await proxyVoice(post('stt','x','text/plain'),'stt',()=>{throw Error('must not call')},env)).status,415);
  assert.equal((await proxyVoice(post('tts','x','application/json'),'tts',async()=>new Response('html'),env)).status,502);
  assert.equal((await proxyVoice(post('tts','x','application/json'),'tts',()=>{throw Error('must not call')},{VERCEL:'1'})).status,502);
});
test('preserves busy status and retry header without exposing upstream body',async()=>{
  const response=await proxyVoice(post('stt','RIFF','audio/wav'),'stt',async()=>new Response('internal',{status:429,headers:{'Retry-After':'1'}}),env);
  assert.equal(response.status,429);
  assert.equal(response.headers.get('retry-after'),'1');
  assert.doesNotMatch(await response.text(),/internal/);
});

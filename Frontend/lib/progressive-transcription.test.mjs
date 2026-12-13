import assert from 'node:assert/strict';
import test from 'node:test';
import { readFileSync } from 'node:fs';
import vm from 'node:vm';
import { ProgressiveTranscriber, pcmWav, mergeTranscriptOverlap, TranscriptionRequestError } from './server-voice-input.ts';
const tick=()=>new Promise(r=>setImmediate(r));
test('WAV snapshots have correct sample rate, clipping and lengths',async()=>{
 const blob=pcmWav([new Float32Array([-2,0,2,0.5])],16000,3),view=new DataView(await blob.arrayBuffer());
 assert.equal(blob.type,'audio/wav');assert.equal(blob.size,50);assert.equal(view.getUint32(24,true),16000);assert.equal(view.getUint32(40,true),6);
 assert.equal(view.getInt16(44,true),-32768);assert.equal(view.getInt16(48,true),32767);
});
const samples=seconds=>new Float32Array(Math.round(16000*seconds));
const seconds=blob=>(blob.size-44)/32000;

test('merges overlapping words without duplicating text, including accents and punctuation',()=>{
 assert.equal(mergeTranscriptOverlap('Quero saber sobre a Tarifa Social.', 'tarifa social de energia'), 'Quero saber sobre a Tarifa Social. de energia');
 assert.equal(mergeTranscriptOverlap('Preciso de orientação', 'ORIENTACAO para a inscrição'), 'Preciso de orientação para a inscrição');
 assert.equal(mergeTranscriptOverlap('Primeira frase.', 'Outra frase.'), 'Primeira frase. Outra frase.');
});
test('cumulative snapshots serialize requests and replace provisional text without duplication',async()=>{
 const requests=[],updates=[];
 const p=new ProgressiveTranscriber(16000,text=>updates.push(text),(blob,signal,preview)=>new Promise(resolve=>requests.push({blob,resolve,signal,preview})));
 p.push(samples(.9));assert.equal(requests.length,0);
 p.push(samples(.1));assert.equal(requests.length,1);
 assert.equal(seconds(requests[0].blob),1);
 p.push(samples(1.5));assert.equal(requests.length,1);
 requests[0].resolve('Quero saber');await tick();assert.equal(requests.length,2);
 assert.equal(seconds(requests[1].blob),2.5);
 requests[1].resolve('Quero saber sobre a tarifa');await tick();
 p.push(samples(1.49));assert.equal(requests.length,2);
 p.push(samples(.01));assert.equal(requests.length,3);
 assert.equal(seconds(requests[2].blob),4);
 requests[2].resolve('Quero saber sobre a tarifa social de energia');await tick();
 assert.equal(updates.at(-1),'Quero saber sobre a tarifa social de energia');
 p.push(samples(.4));const final=p.finish();await tick();
 assert.equal(requests.length,4);assert.equal(requests[3].preview,false);assert.equal(seconds(requests[3].blob),4.4);
 requests[3].resolve('Quero saber sobre a Tarifa Social de Energia.');assert.equal(await final,'Quero saber sobre a Tarifa Social de Energia.');
 p.cancel();
});
test('finalization always revises complete audio',async()=>{
 const calls=[];
 const p=new ProgressiveTranscriber(16000,()=>{},async(blob,signal,preview)=>{calls.push({preview,duration:seconds(blob)});return 'Pronto';});
 p.push(samples(1.6));await tick();assert.equal(await p.finish(),'Pronto');
 assert.deepEqual(calls,[{preview:true,duration:1.6},{preview:false,duration:1.6}]);p.cancel();
});
test('transient preview failure recovers without switching to final',async()=>{
 const calls=[],updates=[];
 const p=new ProgressiveTranscriber(16000,text=>updates.push(text),async(blob,signal,preview)=>{
   calls.push(preview);if(calls.length===1)throw new TranscriptionRequestError('ocupado',429);return 'Texto reconhecido';
 });
 p.push(samples(1.6));await tick();p.push(samples(2));await tick();
 assert.deepEqual(calls,[true,true]);assert.equal(updates.at(-1),'Texto reconhecido');assert.equal(await p.finish(),'Texto reconhecido');p.cancel();
});
test('preserves recognized text with explicit partial result when finalization fails',async()=>{
 const updates=[];
 const p=new ProgressiveTranscriber(16000,text=>updates.push(text),async(blob,signal,preview)=>{if(!preview)throw Error('offline');return 'Texto parcial';});
 p.push(samples(1.6));await tick();p.push(samples(.3));
 assert.equal(await p.finish(),'Texto parcial');assert.equal(p.isPartial,true);p.cancel();
});
test('retries final busy response and preserves trailing speech',async()=>{
 let finalCalls=0;
 const p=new ProgressiveTranscriber(16000,()=>{},async(blob,signal,preview)=>{
   if(preview)return 'Quero';if(++finalCalls===1)throw new TranscriptionRequestError('ocupado',429);return 'Quero ajuda';
 });
 p.push(samples(1.6));await tick();p.push(samples(.3));assert.equal(await p.finish(),'Quero ajuda');assert.equal(finalCalls,2);p.cancel();
});
test('keeps text if final response is silent',async()=>{
 let calls=0;const p=new ProgressiveTranscriber(16000,()=>{},async()=>++calls===1?'Texto':'');
 p.push(samples(1.6));await tick();assert.equal(await p.finish(),'Texto');assert.equal(p.isPartial,true);p.cancel();
});
test('long recordings remain within WAV proxy size and preserve all audio',async()=>{
 const calls=[];const p=new ProgressiveTranscriber(48000,()=>{},async(blob,signal,preview)=>{calls.push({bytes:blob.size,preview});return 'Texto';});
 p.push(new Float32Array(48000*60));await tick();await p.finish();
 assert.deepEqual(calls.map(x=>x.bytes),[1920044,1920044]);assert.equal(calls[1].preview,false);p.cancel();
});
test('cancelled request never modifies the text, empty recording rejects',async()=>{
 let resolve;const updates=[];const p=new ProgressiveTranscriber(16000,text=>updates.push(text),()=>new Promise(r=>resolve=r));
 p.push(samples(1.6));p.cancel();resolve('ignorar');await tick();assert.deepEqual(updates,[]);
 const empty=new ProgressiveTranscriber(16000,()=>{});await assert.rejects(empty.finish(),/Não há áudio/);empty.cancel();
});
test('worklet mixes channels and flushes the last partial buffer exactly once',()=>{
 let Processor;const messages=[];
 class Base{constructor(){this.port={postMessage:message=>messages.push(message)};}}
 vm.runInNewContext(readFileSync(new URL('../public/voice-capture.worklet.js',import.meta.url),'utf8'),{AudioWorkletProcessor:Base,Float32Array,registerProcessor:(_,ctor)=>Processor=ctor});
 const p=new Processor();p.process([[new Float32Array([1,0.5]),new Float32Array([-1,0.5])]]);p.port.onmessage({data:'flush'});
 assert.equal(messages[0].samples.length,2);assert.deepEqual([...messages[0].samples],[0,0.5]);assert.equal(messages[1].type,'flushed');p.process([[new Float32Array([1])]]);assert.equal(messages.length,2);
});

test('empty early preview retries after one additional second and preserves the full prefix',async()=>{
 const durations=[],updates=[];
 const p=new ProgressiveTranscriber(16000,text=>updates.push(text),async(blob,signal,preview)=>{
   durations.push(seconds(blob));return durations.length===1?'':'Primeiras palavras';
 });
 p.push(samples(1));await tick();
 assert.deepEqual(updates,[]);
 p.push(samples(.9));await tick();assert.deepEqual(durations,[1]);
 p.push(samples(.1));await tick();assert.deepEqual(durations,[1,2]);
 assert.deepEqual(updates,['Primeiras palavras']);p.cancel();
});

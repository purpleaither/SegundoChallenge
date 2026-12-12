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
test('updates while recording, revises the current window, serializes calls and bounds snapshots',async()=>{
 const requests=[],updates=[];
 const p=new ProgressiveTranscriber(16000,text=>updates.push(text),(blob,signal,preview)=>new Promise(resolve=>requests.push({blob,resolve,signal,preview})));
 p.push(samples(1.6));assert.equal(requests.length,1);
 p.push(samples(1.6));assert.equal(requests.length,1);
 requests[0].resolve('Quero saber');await tick();assert.equal(updates.at(-1),'Quero saber');assert.equal(requests.length,2);
 requests[1].resolve('Quero saber sobre a tarifa');await tick();
 p.push(samples(1.6));assert.equal(requests.length,3);
 requests[2].resolve('Quero saber sobre a tarifa social');await tick();
 p.push(samples(1.6));assert.equal(requests.length,4);
 assert.ok(seconds(requests[3].blob)<seconds(requests[2].blob));
 requests[3].resolve('tarifa social de energia');await tick();
 assert.equal(updates.at(-1),'Quero saber sobre a tarifa social de energia');
 p.push(samples(0.4));const final=p.finish();await tick();
 assert.equal(requests.length,5);assert.equal(requests[4].preview,false);
 requests[4].resolve('tarifa social de energia elétrica');assert.equal(await final,'Quero saber sobre a tarifa social de energia elétrica');
 assert.ok(requests.every(r=>seconds(r.blob)<=5.6+0.001));p.cancel();
});
test('does not reprocess an already complete preview on stop',async()=>{
 let calls=0;
 const p=new ProgressiveTranscriber(16000,()=>{},async()=>{calls++;return 'Pronto';});
 p.push(samples(1.6));await tick();
 assert.equal(await p.finish(),'Pronto');assert.equal(calls,1);assert.equal(p.isPartial,false);p.cancel();
});
test('transient preview failure recovers while still recording',async()=>{
 const requests=[],updates=[];
 const p=new ProgressiveTranscriber(16000,text=>updates.push(text),async(blob,signal,preview)=>{
   requests.push({size:blob.size,preview});if(requests.length===1)throw new TranscriptionRequestError('ocupado',429);return 'Texto reconhecido';
 });
 p.push(samples(1.6));await tick();assert.equal(requests.length,1);
 p.push(samples(1.6));await tick();assert.equal(requests.length,2);
 assert.equal(updates.at(-1),'Texto reconhecido');
 assert.equal(await p.finish(),'Texto reconhecido');p.cancel();
});
test('falls back to final endpoint for a failing preview backend',async()=>{
 const flags=[];
 const p=new ProgressiveTranscriber(16000,()=>{},async(blob,signal,preview)=>{
   flags.push(preview);if(preview)throw new TranscriptionRequestError('falha',500);return 'Tarifa social';
 });
 p.push(samples(1.6));await tick();assert.deepEqual(flags,[true,false]);
 p.push(samples(1.6));await tick();assert.deepEqual(flags,[true,false,false]);
 assert.equal(await p.finish(),'Tarifa social');p.cancel();
});
test('preserves recognized text with an explicit partial result when finalization fails',async()=>{
 const updates=[];
 const p=new ProgressiveTranscriber(16000,text=>updates.push(text),async(blob,signal,preview)=>{
   if(!preview)throw Error('offline');return 'Texto parcial';
 });
 p.push(samples(1.6));await tick();p.push(samples(0.3));
 assert.equal(await p.finish(),'Texto parcial');assert.equal(p.isPartial,true);
 assert.equal(updates.at(-1),'Texto parcial');p.cancel();
});
test('retries temporary final busy response and processes trailing speech',async()=>{
 let finalCalls=0;
 const p=new ProgressiveTranscriber(16000,()=>{},async(blob,signal,preview)=>{
   if(preview)return 'Quero';if(++finalCalls===1)throw new TranscriptionRequestError('ocupado',429);return 'Quero ajuda';
 });
 p.push(samples(1.6));await tick();p.push(samples(0.3));
 assert.equal(await p.finish(),'Quero ajuda');assert.equal(finalCalls,2);assert.equal(p.isPartial,false);p.cancel();
});
test('keeps partial text if a later response contains only silence',async()=>{
 let calls=0;
 const p=new ProgressiveTranscriber(16000,()=>{},async()=>++calls===1?'Texto':'');
 p.push(samples(1.6));await tick();p.push(samples(0.3));
 assert.equal(await p.finish(),'Texto');assert.equal(p.isPartial,false);p.cancel();
});
test('processes a long recording in bounded windows, including a short last window',async()=>{
 const lengths=[],updates=[];let n=0;
 const p=new ProgressiveTranscriber(16000,text=>updates.push(text),async(blob)=>{
   lengths.push(seconds(blob));return 'Trecho'+(++n);
 });
 p.push(samples(17));await tick();await p.finish();
 assert.ok(lengths.length>=4);assert.ok(lengths.every(s=>s<=5.6+0.001));
 assert.ok(updates.at(-1).includes('Trecho1'));assert.equal(p.isPartial,false);p.cancel();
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

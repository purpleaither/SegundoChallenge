// Teste de produção: sem interceptar /api/stt, sem texto simulado.
const { chromium } = require('playwright');
const fs = require('node:fs/promises');
const assert = require('node:assert/strict');
const origin = process.env.DITADO_ORIGIN || 'http://127.0.0.1:3100/';
const firstTextLimitMs = Number(process.env.DITADO_FIRST_TEXT_LIMIT_MS || 6000);
assert.ok(Number.isFinite(firstTextLimitMs) && firstTextLimitMs > 0 && firstTextLimitMs <= 12000);
const recordingSamples = firstTextLimitMs > 6000 ? 24 : 12;
(async()=>{
 const evidence={requests:[],samples:[],errors:[]};
 await fs.mkdir('evidencias-ditado',{recursive:true});
 const browser=await chromium.launch({args:['--use-fake-ui-for-media-stream','--use-fake-device-for-media-stream','--use-file-for-fake-audio-capture=/tmp/ditado-microfone.wav']});
 let context;
 let failed;
 try {
   context=await browser.newContext({viewport:{width:412,height:915},isMobile:true,hasTouch:true,permissions:['microphone']});
   const page=await context.newPage();
   const begun=new Map();
   let start=0;
   const stt=r=>r.method()==='POST'&&new URL(r.url()).pathname.startsWith('/api/stt');
   page.on('request',r=>{if(stt(r)){begun.set(r,Date.now());console.log('STT request',r.url(),Date.now()-start);}});
   page.on('response',async r=>{
     if(!stt(r.request()))return;
     const item={url:r.url(),status:r.status(),elapsedMs:Date.now()-(begun.get(r.request())||Date.now()),location:r.headers()['location']||null};
     evidence.requests.push(item);
     try{item.body=(await r.text()).slice(0,600);}catch{}
     console.log('STT response',JSON.stringify(item));
   });
   page.on('requestfailed',r=>{if(stt(r)){const error={url:r.url(),error:r.failure()?.errorText};evidence.errors.push(error);console.log('STT failed',JSON.stringify(error));}});
   page.on('pageerror',e=>{evidence.errors.push(e.message);console.log('Page error',e.message);});
   await page.goto(origin,{waitUntil:'domcontentloaded'});
   const field=page.locator('#home-question');
   const record=page.getByRole('button',{name:'Gravar pergunta por áudio',exact:true});
   await record.waitFor();
   // Observe the actual DOM value every 40 ms starting from the click, rather
   // than rounding the first visible result up to a one-second sample.
   await page.evaluate(()=>{
     document.addEventListener('click',event=>{
       const button=event.target.closest('button');
       if(button?.getAttribute('aria-label')!=='Gravar pergunta por áudio')return;
       const started=performance.now();
       window.__ditadoEvidence={firstTextMs:null,firstText:null,firstSendEnabledMs:null,updates:[]};
       let previous='';
       const timer=setInterval(()=>{
         const field=document.querySelector('#home-question');
         const value=field?.value||'';
         const data=window.__ditadoEvidence;
         const elapsed=Math.round(performance.now()-started);
         if(value.trim() && value!==previous){
           previous=value;
           data.updates.push({ms:elapsed,text:value});
           if(data.firstTextMs===null){data.firstTextMs=elapsed;data.firstText=value;}
         }
         const send=document.querySelector('button[aria-label="Iniciar conversa"]');
         if(value.trim() && send && !send.disabled && data.firstSendEnabledMs===null)data.firstSendEnabledMs=elapsed;
         if(elapsed>60000)clearInterval(timer);
       },40);
       window.__stopDitadoEvidence=()=>clearInterval(timer);
     },{capture:true,once:true});
   });
   start=Date.now();
   await record.click({timeout:15000});
   await page.getByRole('button',{name:'Parar gravação',exact:true}).waitFor({timeout:15000});
   for(let i=0;i<recordingSamples;i++){
     await page.waitForTimeout(1000);
     const item={ms:Date.now()-start,text:await field.inputValue(),sendEnabled:await page.getByRole('button',{name:'Iniciar conversa',exact:true}).isEnabled()};
     evidence.samples.push(item);console.log('HOME',JSON.stringify(item));
     if(item.text.trim()&&!evidence.firstTextScreenshot){
       evidence.firstTextScreenshot=true;
       await page.screenshot({path:'evidencias-ditado/primeiro-texto.png'});
     }
   }
   Object.assign(evidence,await page.evaluate(()=>window.__ditadoEvidence||{}));
   await page.screenshot({path:'evidencias-ditado/durante-gravacao.png'});
   await page.getByRole('button',{name:'Parar gravação',exact:true}).click();
   // The first-text limit still applies during speech. Wait for any genuine
   // pending final inference before judging the complete transcript.
   await page.waitForFunction(() => {
     const button = document.querySelector('button[aria-label="Gravar pergunta por áudio"]');
     return button && !button.disabled && !document.querySelector('#home-question')?.readOnly;
   }, {}, {timeout:45000});
   evidence.afterStop=await field.inputValue();
   await page.evaluate(()=>window.__stopDitadoEvidence?.());
   await page.screenshot({path:'evidencias-ditado/apos-parar.png'});
   assert.ok(evidence.firstTextMs!=null,'A caixa inicial permaneceu vazia durante a gravação.');
   assert.ok(evidence.firstTextMs<=firstTextLimitMs, 'Texto inicial não apareceu em até '+firstTextLimitMs/1000+' segundos.');
   assert.ok(evidence.firstSendEnabledMs!=null,'Envio indisponível com texto reconhecido.');
   assert.ok(evidence.firstSendEnabledMs-evidence.firstTextMs<=200,'Envio não foi habilitado junto com o texto.');
   assert.ok(evidence.requests.some(r=>r.status===200&&r.url.includes('preview=true')),'Nenhuma prévia real aprovada.');
   const normalized=([...(evidence.updates||[]).map(x=>x.text),evidence.afterStop]).join(' ').normalize('NFD').replace(/\p{M}/gu,'').toLowerCase();
   assert.ok(normalized.includes('energia') && (normalized.includes('tarifa')||normalized.includes('social')),'Transcrição no navegador não preservou os termos do assunto.');
   console.log('Primeiro texto real',evidence.firstTextMs,'ms; envio',evidence.firstSendEnabledMs,'ms');
 } catch(e){failed=e; evidence.failure=e.message;}
 finally{await context?.close();await browser.close();await fs.writeFile('evidencias-ditado/resultado.json',JSON.stringify(evidence,null,2));console.log(JSON.stringify(evidence,null,2));}
 if(failed)throw failed;
})().catch(e=>{console.error(e);process.exitCode=1;});

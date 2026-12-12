// Teste de produção: sem interceptar /api/stt, sem texto simulado.
const { chromium } = require('playwright');
const fs = require('node:fs/promises');
const assert = require('node:assert/strict');
const origin = 'https://segundochallenge.vercel.app/';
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
   start=Date.now();
   await record.click({timeout:15000});
   await page.getByRole('button',{name:'Parar gravação',exact:true}).waitFor({timeout:15000});
   for(let i=0;i<12;i++){
     await page.waitForTimeout(1000);
     const item={ms:Date.now()-start,text:await field.inputValue(),sendEnabled:await page.getByRole('button',{name:'Iniciar conversa',exact:true}).isEnabled()};
     evidence.samples.push(item);console.log('HOME',JSON.stringify(item));
     if(item.text.trim()&&evidence.firstTextMs==null){
       evidence.firstTextMs=item.ms;
       await page.screenshot({path:'evidencias-ditado/primeiro-texto.png'});
     }
   }
   await page.screenshot({path:'evidencias-ditado/durante-gravacao.png'});
   await page.getByRole('button',{name:'Parar gravação',exact:true}).click();
   await page.waitForTimeout(4000);
   evidence.afterStop=await field.inputValue();
   await page.screenshot({path:'evidencias-ditado/apos-parar.png'});
   assert.ok(evidence.firstTextMs!=null,'A caixa inicial permaneceu vazia durante a gravação.');
   assert.ok(evidence.firstTextMs<=6000,'Texto inicial não apareceu em até 6 segundos.');
   assert.ok(evidence.samples.some(x=>x.text.trim()&&x.sendEnabled),'Envio indisponível com texto reconhecido.');
 } catch(e){failed=e; evidence.failure=e.message;}
 finally{await context?.close();await browser.close();await fs.writeFile('evidencias-ditado/resultado.json',JSON.stringify(evidence,null,2));console.log(JSON.stringify(evidence,null,2));}
 if(failed)throw failed;
})().catch(e=>{console.error(e);process.exitCode=1;});

// UI regression with a synthetic microphone and intentionally delayed STT.
// The real Whisper inference is independently exercised by the CI whisper job.
const { chromium } = require('playwright');
const assert = require('node:assert/strict');
const origin = process.env.TEST_FRONTEND_URL || 'http://127.0.0.1:3100';
const recognized = 'Preciso de orientação sobre benefícios';
const edited = 'Preciso de orientação sobre moradia';
async function run(browser, mode) {
  const context = await browser.newContext({permissions:['microphone']});
  const page = await context.newPage();
  let calls = 0;
  let pending = [];
  let submitted;
  const delayed = [];
  try {
    await page.route('**/api/stt**', async route => {
      if (route.request().method() !== 'POST') return route.continue();
      calls++;
      if (calls === 1) return route.fulfill({json:{text:recognized,language:'pt-BR'}});
      pending.push(route);
      await new Promise(resolve => delayed.push(resolve));
      await route.fulfill({json:{text:'Resultado tardio não pode sobrescrever a mensagem',language:'pt-BR'}}).catch(()=>{});
    });
    await page.route('**/api/orientar', async route => {
      submitted = route.request().postDataJSON().question;
      await route.fulfill({json:{answer:'Orientação de teste.',benefits:[],notice:'',sources:[],support_message:null,speech_text:'Orientação de teste.',status:'sucesso',execution_pattern:'padrao'}});
    });
    await page.goto(origin, {waitUntil:'domcontentloaded'});
    const field = page.getByPlaceholder('Escreva sua dúvida aqui').first();
    const send = page.getByRole('button',{name:'Iniciar conversa',exact:true});
    await page.getByRole('button',{name:'Gravar pergunta por áudio',exact:true}).click({timeout:15000});
    await page.waitForFunction(expected => document.querySelector('#home-question')?.value === expected, recognized, {timeout:20000});
    assert.equal(await send.isEnabled(),true,'O envio deve estar disponível durante a gravação.');
    // Hold the second response, proving that sending never waits for final inference.
    const end=Date.now()+15000;
    while(!pending.length&&Date.now()<end) await new Promise(r=>setTimeout(r,50));
    assert.ok(pending.length>0,'Uma requisição de transcrição deve estar pendente.');
    if (mode==='stop-edit') {
      await page.getByRole('button',{name:'Parar gravação',exact:true}).click();
      await field.fill(edited,{timeout:1500});
      assert.equal(await field.inputValue(),edited);
      assert.equal(await send.isEnabled(),true,'A finalização não pode bloquear o envio.');
    }
    const request = page.waitForRequest(r=>r.method()==='POST'&&new URL(r.url()).pathname==='/api/orientar',{timeout:3000});
    await send.click({timeout:1500});
    await request;
    assert.equal(submitted,mode==='stop-edit'?edited:recognized,'A mensagem enviada deve ser o texto escolhido.');
    delayed.splice(0).forEach(resolve=>resolve());
    const chatField=page.getByPlaceholder('Escreva sua dúvida aqui').first();
    await chatField.waitFor();
    await page.waitForTimeout(300);
    assert.equal(await chatField.inputValue(),'','Resultados atrasados não devem restaurar o campo após o envio.');
    console.log('PASS',mode,'envio sem aguardar STT pendente');
  } finally {
    delayed.splice(0).forEach(resolve=>resolve());
    await context.close();
  }
}
(async()=>{
  const browser=await chromium.launch({args:['--use-fake-ui-for-media-stream','--use-fake-device-for-media-stream']});
  try { await run(browser,'live-send');await run(browser,'stop-edit'); }
  finally { await browser.close(); }
})().catch(error=>{console.error(error);process.exitCode=1;});

const { chromium } = require('playwright');
const fs = require('node:fs/promises');
const path = require('node:path');
const scenario = process.env.DEMO_SCENARIO;
const pause = page => page.waitForTimeout(1800);

(async () => {
  await fs.mkdir('recording', { recursive: true });
  const browser = await chromium.launch({ args: scenario === 'audio' ? [
    '--use-fake-ui-for-media-stream', '--use-fake-device-for-media-stream',
    `--use-file-for-fake-audio-capture=${path.resolve('/tmp/pergunta.wav')}`,
  ] : [] });
  const context = await browser.newContext({ viewport: { width: 1440, height: 900 },
    recordVideo: { dir: 'recording', size: { width: 1440, height: 900 } },
    permissions: scenario === 'audio' ? ['microphone'] : [], reducedMotion: 'reduce' });
  const page = await context.newPage();
  const evidence = { scenario, syntheticMicrophone: scenario === 'audio', steps: [] };
  let failure;
  async function step(name, fn) {
    await fn(); evidence.steps.push(name); await pause(page);
    await page.screenshot({ path: `recording/${evidence.steps.length}.png` });
  }
  try {
    await page.goto('https://segundochallenge.vercel.app/', { waitUntil: 'domcontentloaded' });
    await page.getByPlaceholder('Escreva sua dúvida aqui').first().waitFor();
    await pause(page);
    if (scenario === 'acessibilidade') {
      await step('Navegação por teclado e atalho de conteúdo', async () => {
        await page.keyboard.press('Tab');
        await page.getByRole('link', { name: 'Ir para o conteúdo' }).waitFor({ state: 'visible' });
        await pause(page); await page.keyboard.press('Enter');
        for (let i = 0; i < 3; i++) { await page.keyboard.press('Tab'); await page.waitForTimeout(700); }
      });
      const open = () => page.getByRole('button', { name: 'Abrir ferramentas de acessibilidade' }).click();
      const close = () => page.keyboard.press('Escape');
      await step('Aumentar texto para 120%', async () => {
        await open();
        await page.getByRole('button', { name: 'Aumentar texto', exact: true }).click({ clickCount: 1 });
        await page.getByRole('button', { name: 'Aumentar texto', exact: true }).click();
        await pause(page); await close();
      });
      await step('Alto contraste preto e amarelo', async () => {
        await open(); await page.getByRole('switch', { name: 'Alto contraste' }).click(); await close();
        await page.waitForFunction(() => document.documentElement.dataset.highContrast === 'true');
      });
      await step('Links destacados e espaçamento', async () => {
        await open(); await page.getByRole('switch', { name: 'Destacar links' }).click();
        await page.getByRole('switch', { name: 'Aumentar espaçamento' }).click(); await close();
      });
      await step('Preferências persistem ao recarregar', async () => {
        await page.reload({ waitUntil: 'domcontentloaded' });
        await page.waitForFunction(() => document.documentElement.dataset.highContrast === 'true' && document.documentElement.dataset.textSpacing === 'true');
      });
      await step('Restaurar padrão e modo noturno', async () => {
        await open(); await page.getByRole('button', { name: 'Restaurar padrão' }).click(); await close();
        await page.getByRole('button', { name: 'Ativar modo noturno' }).click();
        await pause(page); await page.getByRole('button', { name: 'Desativar modo noturno' }).click();
      });
      await step('Abrir ferramenta Libras', async () => {
        const button = page.locator('#vlibras-button');
        await button.waitFor({ timeout: 30000 }); await button.click(); await page.waitForTimeout(8000);
      });
    } else if (scenario === 'audio') {
      await fs.writeFile('recording/LEIA-ME.txt', 'Microfone alimentado com fala sintética em português para automação. STT, chatbot e TTS usam os serviços reais, sem respostas simuladas. O MP4 registra a tela sem áudio do navegador; resposta.wav contém a fala gerada pelo Piper. Falhas ficam registradas em resultado.json.');
      await step('Gravar pergunta com microfone de teste', async () => {
        await page.getByRole('button', { name: 'Gravar pergunta por áudio' }).click();
        await page.waitForTimeout(9000);
        await page.getByRole('button', { name: 'Parar gravação' }).click();
      });
      await step('Revisar transcrição real do Whisper', async () => {
        await page.getByRole('button', { name: 'Gravar pergunta por áudio' }).waitFor({ timeout: 95000 });
        const value = await page.getByPlaceholder('Escreva sua dúvida aqui').first().inputValue();
        evidence.transcription = value;
        if (!value.trim()) throw new Error('STT não produziu texto; não substituir por texto digitado.');
      });
      await step('Enviar transcrição e receber orientação', async () => {
        const pending = page.waitForResponse(r => r.url().includes('/api/orientar') && r.request().method() === 'POST', { timeout: 125000 });
        await page.getByRole('button', { name: 'Iniciar conversa', exact: true }).click();
        const response = await pending; evidence.chat = { httpStatus: response.status(), ...await response.json() };
        if (!response.ok()) throw new Error(`Chat HTTP ${response.status()}`);
        await page.locator('.messages[aria-busy="false"]').waitFor({ timeout: 90000 });
      });
      await step('Ouvir resposta com Piper', async () => {
        const pending = page.waitForResponse(r => new URL(r.url()).pathname === '/api/tts' && r.request().method() === 'POST', { timeout: 90000 });
        await page.getByRole('button', { name: /^Ouvir resposta/ }).first().click();
        const response = await pending;
        evidence.ttsStatus = response.status();
        if (!response.ok()) throw new Error(`TTS HTTP ${response.status()}`);
        await fs.writeFile('recording/resposta.wav', await response.body());
        await page.getByRole('button', { name: /^Pausar resposta/ }).first().waitFor({ timeout: 20000 });
      });
      await step('Pausar, continuar, repetir e parar', async () => {
        await page.getByRole('button', { name: /^Pausar resposta/ }).first().click(); await pause(page);
        await page.getByRole('button', { name: /^Continuar resposta/ }).first().click(); await pause(page);
        await page.getByRole('button', { name: /^Repetir resposta/ }).first().click(); await pause(page);
        await page.getByRole('button', { name: /^Parar leitura da resposta/ }).first().click();
      });
    } else throw new Error('Cenário inválido');
  } catch (error) {
    failure = error; evidence.error = error.message;
    await page.screenshot({ path: 'recording/failure.png', fullPage: true }).catch(() => {});
  } finally {
    await fs.writeFile('recording/resultado.json', JSON.stringify(evidence, null, 2));
    await context.close(); await browser.close();
  }
  if (failure) throw failure;
})().catch(error => { console.error(error); process.exitCode = 1; });

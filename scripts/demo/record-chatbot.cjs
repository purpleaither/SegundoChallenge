const { chromium } = require('playwright');
const fs = require('node:fs/promises');

(async () => {
  await fs.mkdir('recording', { recursive: true });
  const browser = await chromium.launch();
  const context = await browser.newContext({
    viewport: { width: 1440, height: 900 },
    recordVideo: { dir: 'recording', size: { width: 1440, height: 900 } },
    reducedMotion: 'reduce',
  });
  const page = await context.newPage();
  let failure;
  try {
    await page.goto('https://segundochallenge.vercel.app/', { waitUntil: 'domcontentloaded' });
    const input = page.getByPlaceholder('Escreva sua dúvida aqui').first();
    await input.waitFor();
    await page.waitForTimeout(2000);
    await input.pressSequentially('Como solicitar a Tarifa Social de Energia?', { delay: 75 });
    const responsePromise = page.waitForResponse(r => r.url().includes('/api/orientar') && r.request().method() === 'POST', { timeout: 125000 });
    await page.getByRole('button', { name: 'Iniciar conversa', exact: true }).click();
    const response = await responsePromise;
    const result = await response.json();
    await fs.writeFile('recording/response.json', JSON.stringify({ httpStatus: response.status(), ...result }, null, 2));
    if (!response.ok()) throw new Error(`Chat retornou HTTP ${response.status()}`);
    await page.locator('.messages[aria-busy="false"]').waitFor({ timeout: 90000 });
    await page.waitForTimeout(3000);
    await page.screenshot({ path: 'recording/chatbot.png', fullPage: true });
    await page.locator('.chat-scroll').evaluate(el => el.scrollTo({ top: 0, behavior: 'smooth' }));
    await page.waitForTimeout(4000);
    console.log(`Resposta recebida: ${result.status ?? 'sem status'}`);
  } catch (error) {
    failure = error;
    await page.screenshot({ path: 'recording/failure.png', fullPage: true }).catch(() => {});
  } finally {
    await context.close();
    await browser.close();
  }
  if (failure) throw failure;
})().catch(error => { console.error(error); process.exitCode = 1; });

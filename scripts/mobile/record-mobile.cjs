const { chromium } = require('playwright');
const fs = require('node:fs/promises');

(async () => {
  await fs.mkdir('recording', { recursive: true });
  const browser = await chromium.launch();
  const viewport = { width: 430, height: 932 };
  const context = await browser.newContext({ viewport, isMobile: true, hasTouch: true,
    deviceScaleFactor: 1, recordVideo: { dir: 'recording', size: viewport } });
  const page = await context.newPage();
  const result = { device: 'Celular emulado no Chromium', viewport, steps: [] };
  let failure;
  const pause = () => page.waitForTimeout(2200);
  async function capture(name) {
    await pause();
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth > innerWidth + 1);
    result.steps.push({ name, horizontalOverflow: overflow });
    await page.screenshot({ path: `recording/${result.steps.length}.png` });
  }
  try {
    await page.goto('https://segundochallenge.vercel.app/', { waitUntil: 'domcontentloaded' });
    await page.getByPlaceholder('Escreva sua dúvida aqui').first().waitFor();
    await capture('Início no celular');
    await page.locator('.home-scroll').evaluate(el => el.scrollTo({ top: el.scrollHeight, behavior: 'smooth' }));
    await capture('Assuntos e cards');
    const navigation = page.getByRole('navigation', { name: 'Navegação principal' });
    await navigation.getByRole('button', { name: 'Sobre', exact: true }).tap();
    await capture('Sobre');
    await page.getByRole('button', { name: 'Abrir ferramentas de acessibilidade' }).tap();
    await page.getByRole('button', { name: 'Aumentar texto', exact: true }).tap();
    await page.getByRole('switch', { name: 'Alto contraste' }).tap();
    await capture('Painel de acessibilidade');
    await page.getByRole('button', { name: 'Fechar acessibilidade' }).tap();
    await capture('Texto ampliado e contraste no celular');
    await page.getByRole('button', { name: 'Abrir ferramentas de acessibilidade' }).tap();
    await page.getByRole('button', { name: 'Restaurar padrão' }).tap();
    await page.getByRole('button', { name: 'Fechar acessibilidade' }).tap();
    await navigation.getByRole('button', { name: 'Conversa', exact: true }).tap();
    await capture('Conversa e campo de escrever');
    const input = page.getByPlaceholder('Escreva sua dúvida aqui');
    await input.fill('Como solicitar a Tarifa Social de Energia?');
    await capture('Pergunta pronta para enviar');
    const pending = page.waitForResponse(r => r.url().includes('/api/orientar') && r.request().method() === 'POST', { timeout: 125000 });
    await page.getByRole('button', { name: 'Enviar mensagem', exact: true }).tap();
    const response = await pending;
    result.chat = { httpStatus: response.status(), ...await response.json() };
    if (!response.ok()) throw new Error(`Chat HTTP ${response.status()}`);
    await page.locator('.messages[aria-busy="false"]').waitFor({ timeout: 90000 });
    await page.locator('.chat-scroll').evaluate(el => el.scrollTo({ top: 0, behavior: 'smooth' }));
    await capture('Resposta real no celular');
    await page.locator('.chat-scroll').evaluate(el => el.scrollTo({ top: el.scrollHeight, behavior: 'smooth' }));
    await capture('Final da resposta e fontes');
  } catch (error) {
    failure = error; result.error = error.message;
    await page.screenshot({ path: 'recording/failure.png', fullPage: true }).catch(() => {});
  } finally {
    await fs.writeFile('recording/resultado.json', JSON.stringify(result, null, 2));
    await context.close(); await browser.close();
  }
  if (failure) throw failure;
})().catch(error => { console.error(error); process.exitCode = 1; });

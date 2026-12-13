const { chromium, firefox, webkit } = require('playwright');
const AxeBuilder = require('@axe-core/playwright').default;
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const origin = 'http://127.0.0.1:3100';
const output = process.env.EVIDENCE_DIR || 'evidencias-governanca/acessibilidade';
const results = [];
const tags = ['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa', 'wcag22a', 'wcag22aa'];
const checksPerViewport = 10;
const viewports = [{ width: 1280, height: 900 }, { width: 390, height: 844 }];
const manual = [
  'NVDA, VoiceOver e TalkBack: ordem e compreensão da leitura, regiões dinâmicas e anúncios.',
  'Zoom de 200% e reflow a 320 pixels CSS, inclusive teclado virtual e conteúdo multilinha.',
  'Contraste sobre gradientes e todos os itens de atenção do axe-core.',
  'Qualidade do áudio e comportamento com microfone físico e permissões do dispositivo.',
  'VLibras oficial: abertura, navegação, tradução e qualidade linguística em Libras.',
];

fs.mkdirSync(output, { recursive: true });
const save = () => {
  const counts = Object.fromEntries(['passed', 'failed', 'not_run'].map(status =>
    [status, results.filter(result => result.status === status)
      .reduce((total, result) => total + (result.unexecutedChecks || 1), 0)]));
  fs.writeFileSync(path.join(output, 'results.json'), JSON.stringify({ counts, results, manual }, null, 2));
};

async function useKeyboard(page, target) {
  for (let tab = 0; tab < 50; tab++) {
    await page.keyboard.press('Tab');
    if (await target.evaluate(el => el === document.activeElement)) {
      assert.equal(await target.evaluate(el => {
        const style = getComputedStyle(el);
        return el.matches(':focus-visible') &&
          ((style.outlineStyle !== 'none' && parseFloat(style.outlineWidth) > 0) || style.boxShadow !== 'none');
      }), true, 'indicador de foco visível');
      await page.keyboard.press('Enter');
      return;
    }
  }
  assert.fail('controle não alcançado por Tab');
}

async function auditViewport(browserName, browser, viewport) {
  const context = await browser.newContext({ viewport, serviceWorkers: 'block' });
  const page = await context.newPage();
  page.setDefaultTimeout(9000);
  const record = row => { results.push({ browser: browserName, width: viewport.width, ...row }); save(); };
  const checks = [];
  const test = (name, run, evidence = 'interface_local') => checks.push({ name, run, evidence });
  const trigger = page.getByRole('button', { name: 'Abrir ferramentas de acessibilidade' });
  const dialog = page.getByRole('dialog', { name: 'Acessibilidade' });
  let widgetRequests = 0;
  let speechRequests = 0;

  await page.route('**/*', route => {
    const url = new URL(route.request().url());
    if (url.origin === origin) return route.continue();
    if (url.href === 'https://vlibras.gov.br/app/vlibras-plugin.js') {
      widgetRequests += 1;
      return route.fulfill({ contentType: 'application/javascript', body: `
        const host = document.createElement('div');
        host.id = 'vlibras-access-wrapper';
        const root = host.attachShadow({ mode: 'open' });
        root.innerHTML = '<div id="vlibras-access"><button id="vlibras-button" aria-label="VLibras de teste"></button></div>';
        document.body.append(host);
      ` });
    }
    return route.abort();
  });
  await page.route('**/api/orientar', route => route.fulfill({ json: {
    answer: 'Orientação de teste: consulte a fonte oficial e procure o CRAS.',
    benefits: [], sources: [{ id: 'teste', title: 'Fonte oficial de teste', url: 'https://www.gov.br/' }],
    notice: '', support_message: null, speech_text: 'Orientação de teste.',
    status: 'sucesso', execution_pattern: 'padrao',
  } }));
  await page.route('**/api/tts', route => {
    speechRequests += 1;
    return route.fulfill({ status: 503, json: { detail: 'Serviço de teste indisponível.' } });
  });

  async function home() {
    await page.goto(origin, { waitUntil: 'load' });
    await page.waitForFunction(() => document.documentElement.hasAttribute('data-night-mode'));
  }

  async function scan() {
    const result = await new AxeBuilder({ page }).withTags(tags).analyze();
    const violations = result.violations.map(v => ({
      id: v.id, impact: v.impact, description: v.description, helpUrl: v.helpUrl,
      nodes: v.nodes.map(n => ({ target: n.target, failureSummary: n.failureSummary })),
    }));
    return {
      status: violations.some(v => ['critical', 'serious'].includes(v.impact)) ? 'failed' : 'passed',
      violations, incomplete: result.incomplete.map(v => ({ id: v.id, nodes: v.nodes.length })),
      passedRules: result.passes.length,
    };
  }

  async function noOverflow() {
    assert.equal(await page.evaluate(() =>
      document.documentElement.scrollWidth <= document.documentElement.clientWidth + 1
    ), true, 'rolagem horizontal');
  }

  test('home-axe', async () => { await home(); return scan(); });
  test('home-reflow-and-skip-link', async () => {
    await home();
    await page.keyboard.press('Tab');
    const skip = page.getByRole('link', { name: 'Ir para o conteúdo' });
    assert.equal(await skip.evaluate(el => document.activeElement === el && el.matches(':focus-visible')), true);
    await page.keyboard.press('Enter');
    assert.equal(await page.locator('#main-content').evaluate(el => document.activeElement === el), true);
    await noOverflow();
  });
  test('dialog-axe', async () => {
    await home();
    await useKeyboard(page, trigger);
    await dialog.waitFor();
    return scan();
  });
  test('preferences-keyboard-trap-and-persistence', async () => {
    await home();
    await useKeyboard(page, page.getByRole('button', { name: 'Ativar modo noturno' }));
    await useKeyboard(page, trigger);
    await dialog.waitFor();
    const first = await page.evaluate(() => document.activeElement.getAttribute('aria-label'));
    assert.equal(first, 'Fechar acessibilidade');
    const increase = dialog.getByRole('button', { name: 'Aumentar texto' });
    await useKeyboard(page, increase);
    for (let i = 1; i < 5; i++) await page.keyboard.press('Enter');
    for (const name of ['Alto contraste', 'Destacar links', 'Aumentar espaçamento', 'Reduzir movimento']) {
      const control = dialog.getByRole('switch', { name });
      await useKeyboard(page, control);
      assert.equal(await control.getAttribute('aria-checked'), 'true', name);
    }
    for (const key of ['Tab', 'Shift+Tab']) {
      for (let i = 0; i < 15; i++) {
        await page.keyboard.press(key);
        assert.equal(await dialog.evaluate(el => el.contains(document.activeElement)), true, 'foco dentro do painel');
      }
    }
    await page.keyboard.press('Escape');
    await dialog.waitFor({ state: 'hidden' });
    assert.equal(await trigger.evaluate(el => el === document.activeElement), true, 'foco restaurado');
    await page.reload({ waitUntil: 'load' });
    await page.waitForFunction(() => {
      const root = document.documentElement;
      return ['highContrast', 'highlightLinks', 'reduceMotion', 'textSpacing', 'nightMode']
        .every(key => root.dataset[key] === 'true') && root.style.getPropertyValue('--text-scale') === '1.5';
    });
    await noOverflow();
  });
  test('home-150-night-contrast-axe', async () => { await home(); return scan(); });
  test('dialog-150-night-contrast-axe', async () => {
    await home();
    await useKeyboard(page, trigger);
    await dialog.waitFor();
    const report = await scan();
    await useKeyboard(page, dialog.getByRole('button', { name: 'Restaurar padrão' }));
    await page.waitForFunction(() => document.documentElement.style.getPropertyValue('--text-scale') === '1');
    return report;
  });
  test('about-axe-and-reflow', async () => {
    await home();
    await useKeyboard(page, page.getByRole('button', { name: 'Sobre', exact: true }).filter({ visible: true }));
    await page.getByRole('heading', { name: /sobre o guia social/i }).waitFor();
    await noOverflow();
    return scan();
  });
  test('chat-axe-and-reflow', async () => {
    await home();
    await page.locator('#home-question').fill('Como solicitar informações sobre benefícios?');
    await useKeyboard(page, page.getByRole('button', { name: 'Iniciar conversa', exact: true }));
    await page.getByRole('log', { name: 'Mensagens da conversa' }).waitFor();
    await page.getByText('Orientação de teste:', { exact: false }).first().waitFor();
    await noOverflow();
    return scan();
  }, 'resposta_api_mock');
  test('voice-controls', async () => {
    const recordButton = page.getByRole('button', { name: 'Gravar pergunta por áudio' });
    await recordButton.waitFor();
    assert.equal(await recordButton.getAttribute('aria-pressed'), 'false');
    const listen = page.getByRole('button', { name: /ouvir resposta/i }).last();
    await useKeyboard(page, listen);
    await page.waitForFunction(() => document.body.innerText.includes('Não foi possível'));
    assert.equal(speechRequests, 1);
  }, 'tts_mock_erro');
  test('vlibras-loader-and-high-contrast', async () => {
    await home();
    const widget = page.locator('#vlibras-access-wrapper').locator('#guia-vlibras-style');
    await widget.waitFor({ state: 'attached' });
    assert.ok(widgetRequests >= 1);
    await useKeyboard(page, trigger);
    await useKeyboard(page, dialog.getByRole('switch', { name: 'Alto contraste' }));
    await page.waitForFunction(() => document.querySelector('#vlibras-access-wrapper')?.shadowRoot
      ?.querySelector('#guia-vlibras-style')?.textContent.includes('#ffed00'));
  }, 'widget_mock');

  try {
    for (const { name, run, evidence } of checks) {
      try {
        record({ test: name, evidence, status: 'passed', ...await run() });
      } catch (error) {
        record({ test: name, evidence, status: 'failed', error: String(error) });
      }
    }
  } finally {
    await page.screenshot({ path: path.join(output, `${browserName}-${viewport.width}.png`), fullPage: true }).catch(() => {});
    await context.close();
  }
}

(async () => {
  for (const [name, engine] of Object.entries({ chromium, firefox, webkit })) {
    let browser;
    try {
      browser = await engine.launch();
    } catch (error) {
      results.push({ browser: name, status: 'not_run', category: 'environment',
        unexecutedChecks: checksPerViewport * viewports.length, error: String(error) });
      save();
      continue;
    }
    try {
      for (const viewport of viewports) await auditViewport(name, browser, viewport);
    } finally {
      await browser.close();
    }
  }
  save();
  console.log(JSON.stringify(results.map(({ browser, width, test, status, error }) =>
    ({ browser, width, test, status, error })), null, 2));
  process.exitCode = results.some(r => r.status === 'failed') ? 1 : results.some(r => r.status === 'not_run') ? 2 : 0;
})().catch(error => { console.error(error); save(); process.exitCode = 2; });

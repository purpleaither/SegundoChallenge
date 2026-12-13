const { chromium } = require('playwright');
const AxeBuilder = require('@axe-core/playwright').default;
const assert = require('node:assert/strict');
const fs = require('node:fs');
const origin = 'http://127.0.0.1:3100';
const output = process.env.EVIDENCE_DIR || 'evidencias-governanca/acessibilidade';
const rows = [];
fs.mkdirSync(output, { recursive: true });
const save = () => fs.writeFileSync(output + '/results.json', JSON.stringify(rows, null, 2));

(async () => {
  const browser = await chromium.launch({ headless: true });
  try {
    for (const viewport of [{ width: 1280, height: 900 }, { width: 390, height: 844 }]) {
      const context = await browser.newContext({ viewport });
      const page = await context.newPage();
      // Preserve the real application, but prevent external analytics/widgets from
      // making this deterministic audit depend on a third-party service.
      await page.route('**/*', route => {
        const url = new URL(route.request().url());
        return url.origin === origin ? route.continue() : route.abort();
      });
      await page.route('**/api/orientar', route => route.fulfill({ json: {
        answer: 'Orientação de teste: consulte a fonte oficial e procure o CRAS.',
        benefits: [], sources: [{ id: 'teste', title: 'Fonte oficial de teste', url: 'https://www.gov.br/' }],
        notice: '', support_message: null, speech_text: 'Orientação de teste.',
        status: 'sucesso', execution_pattern: 'padrao'
      }}));
      const scan = async (name) => {
        const result = await new AxeBuilder({ page }).withTags(['wcag2a','wcag2aa','wcag21a','wcag21aa','wcag22aa']).analyze();
        rows.push({ width: viewport.width, state: name, violations: result.violations.map(v => ({
          id: v.id, impact: v.impact, description: v.description, helpUrl: v.helpUrl,
          nodes: v.nodes.map(n => ({ target: n.target, failureSummary: n.failureSummary }))
        })), incomplete: result.incomplete.map(v => ({ id: v.id, nodes: v.nodes.length })) });
        save();
      };
      try {
        await page.goto(origin, { waitUntil: 'networkidle' });
        const trigger = page.getByRole('button', { name: 'Abrir ferramentas de acessibilidade' });
        await trigger.waitFor();
        await scan('home');
        await trigger.focus();
        await page.keyboard.press('Enter');
        const dialog = page.getByRole('dialog', { name: 'Acessibilidade' });
        await dialog.waitFor();
        await scan('dialog');
        for (let i = 0; i < 5; i++) await dialog.getByRole('button', { name: 'Aumentar texto' }).click();
        await page.waitForFunction(() => document.documentElement.style.getPropertyValue('--text-scale') === '1.5');
        for (const name of ['Alto contraste', 'Destacar links', 'Aumentar espaçamento', 'Reduzir movimento']) {
          const control = dialog.getByRole('switch', { name });
          await control.click();
          assert.equal(await control.getAttribute('aria-checked'), 'true', name);
        }
        // Focus stays inside the modal while navigating via Tab.
        for (let i = 0; i < 20; i++) {
          await page.keyboard.press('Tab');
          assert.equal(await dialog.evaluate(el => el.contains(document.activeElement)), true, 'focus trap');
        }
        await scan('dialog-150-contrast');
        await page.keyboard.press('Escape');
        await dialog.waitFor({ state: 'hidden' });
        assert.equal(await trigger.evaluate(el => el === document.activeElement), true, 'focus restored');
        await scan('home-150-contrast');
        await page.reload({ waitUntil: 'networkidle' });
        await page.waitForFunction(() => document.documentElement.dataset.highContrast === 'true' &&
          document.documentElement.style.getPropertyValue('--text-scale') === '1.5');
        await trigger.click();
        await dialog.getByRole('button', { name: 'Restaurar padrão' }).click();
        await page.waitForFunction(() => document.documentElement.dataset.highContrast === 'false' &&
          document.documentElement.style.getPropertyValue('--text-scale') === '1');
        await page.keyboard.press('Escape');
        await dialog.waitFor({ state: 'hidden' });
        await page.locator('#home-question').fill('Como solicitar informações sobre benefícios?');
        await page.getByRole('button', { name: 'Iniciar conversa', exact: true }).click();
        await page.getByRole('log', { name: 'Mensagens da conversa' }).waitFor();
        await page.getByText('Orientação de teste:', { exact: false }).first().waitFor({ timeout: 30000 });
        await scan('chat-mocked-response');
        rows.push({ width: viewport.width, keyboard_preferences: 'passed', vlibras: 'manual_external_widget_not_loaded' });
      } catch (err) {
        rows.push({ width: viewport.width, functional_error: String(err) });
      } finally {
        await page.screenshot({ path: output + '/viewport-' + viewport.width + '.png', fullPage: true }).catch(() => {});
        save();
        await context.close();
      }
    }
  } finally { await browser.close(); }
  const failed = rows.some(r => r.functional_error || (r.violations || []).some(v => ['critical','serious'].includes(v.impact)));
  console.log(JSON.stringify(rows, null, 2));
  process.exitCode = failed ? 1 : 0;
})().catch(err => { console.error(err); save(); process.exitCode = 1; });

import { test, expect } from '@playwright/test';

// Errori JavaScript di una pagina: un E2E deve fallire anche se il markup
// c'è ma lo script si rompe. Le eccezioni non gestite sono separate dai
// messaggi di console, che possono includere avvisi del browser.
function collectErrors(page) {
  const consoleErrors = [];
  const pageErrors = [];
  page.on('console', (message) => {
    if (message.type() === 'error') consoleErrors.push(message.text());
  });
  page.on('pageerror', (error) => pageErrors.push(String(error)));
  return { consoleErrors, pageErrors };
}

test('home pubblica: titolo, skip link e nessun errore JS', async ({ page }) => {
  const errors = collectErrors(page);
  const response = await page.goto('/');
  expect(response.status()).toBe(200);
  await expect(page.locator('h1').first()).toBeVisible();
  await expect(page.locator('a.skip-link')).toHaveCount(1);
  expect(errors.consoleErrors).toEqual([]);
  expect(errors.pageErrors).toEqual([]);
});

test('le pagine pubbliche principali rispondono', async ({ page }) => {
  for (const path of ['/faq', '/about', '/demo', '/privacy', '/android', '/login', '/register']) {
    const response = await page.goto(path);
    expect(response.status(), path).toBe(200);
    await expect(page.locator('main'), path).toBeVisible();
  }
});

test('a 499px consenso e bottom nav restano entrambi cliccabili', async ({ page }) => {
  await page.setViewportSize({ width: 499, height: 772 });
  await page.goto('/faq');
  const links = page.locator('.bottomnav.guest-nav a');
  const count = await links.count();
  expect(count).toBeGreaterThan(0);
  for (let i = 0; i < count; i += 1) {
    const reachable = await links.nth(i).evaluate((el) => {
      const box = el.getBoundingClientRect();
      const hit = document.elementFromPoint(
        box.left + box.width / 2,
        box.top + box.height / 2,
      );
      return !!hit && (hit === el || el.contains(hit));
    });
    expect(reachable, `link ${i} coperto`).toBe(true);
  }
  // Dopo la scelta del consenso la navigazione resta al suo posto.
  await page.getByRole('button', { name: 'No, grazie' }).click();
  await expect(page.locator('#consent-bar')).toBeHidden();
  await expect(links.first()).toBeVisible();
});

test('registrazione, gruppo e spesa: il flusso arriva in pagina', async ({ page }) => {
  const errors = collectErrors(page);
  const email = `e2e-${Date.now()}@example.com`;
  await page.goto('/register');
  await page.fill('#register-name', 'E2E');
  await page.fill('#register-email', email);
  await page.fill('#register-password', 'secret123');
  await page.locator('button.btn.block[type=submit]').click();
  await page.waitForURL((url) => !url.pathname.startsWith('/register'));

  // L'id utente non è stabile tra un run e l'altro: si chiede al server.
  const me = await (await page.request.get('/api/me')).json();
  const userId = me.user.id;

  await page.goto('/groups/new');
  await page.fill('#group-name', 'Viaggio E2E');
  await page.locator('button.btn.block[type=submit]').click();
  await page.waitForURL(/\/groups\/\d+/);
  const groupId = page.url().match(/\/groups\/(\d+)/)[1];

  const created = await page.request.post(`/api/groups/${groupId}/expenses`, {
    data: {
      description: 'Cena E2E',
      amount: '12.50',
      paid_by: userId,
      members: [userId],
      split_method: 'even',
    },
  });
  expect(created.status()).toBe(200);

  await page.reload();
  await expect(page.getByText('Cena E2E').first()).toBeVisible();
  await expect(page.getByText('12,50 €').first()).toBeVisible();
  expect(errors.pageErrors).toEqual([]);
});

test('il riepilogo condiviso è leggibile senza account e senza email', async ({ page, browser }) => {
  const email = `share-${Date.now()}@example.com`;
  await page.goto('/register');
  await page.fill('#register-name', 'Condiviso');
  await page.fill('#register-email', email);
  await page.fill('#register-password', 'secret123');
  await page.locator('button.btn.block[type=submit]').click();
  await page.waitForURL((url) => !url.pathname.startsWith('/register'));
  await page.goto('/groups/new');
  await page.fill('#group-name', 'Gruppo condiviso');
  await page.locator('button.btn.block[type=submit]').click();
  await page.waitForURL(/\/groups\/\d+/);
  const groupId = page.url().match(/\/groups\/(\d+)/)[1];
  expect((await page.request.post(`/groups/${groupId}/share`)).status()).toBe(200);
  const html = await (await page.request.get(`/groups/${groupId}`)).text();
  const token = html.match(/\/s\/([A-Za-z0-9_-]+)/)[1];

  const anonymous = await browser.newContext();
  const visitor = await anonymous.newPage();
  const response = await visitor.goto(`/s/${token}`);
  expect(response.status()).toBe(200);
  await expect(visitor.getByText('Gruppo condiviso').first()).toBeVisible();
  expect(await visitor.content()).not.toContain(email);
  await anonymous.close();
});

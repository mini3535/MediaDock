// Browser interactions on a temporary server only. Credentials are read through stdin.
const { chromium } = require('playwright');
const { readFileSync } = require('node:fs');
const assert = require('node:assert/strict');
const [origin, email, password] = JSON.parse(readFileSync(0, 'utf8'));
const { randomUUID } = require('node:crypto');

(async () => {
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_BIN || undefined,
    args: ['--no-proxy-server'] });
  const errors = [];
  try {
    const context = await browser.newContext({ ignoreHTTPSErrors: true, permissions: ['clipboard-read', 'clipboard-write'], viewport: { width: 1280, height: 860 } });
    const page = await context.newPage();
    page.setDefaultTimeout(8000);
    page.on('pageerror', (error) => errors.push(error.message));
    const id = (name) => page.locator('#' + name);
    const press = (name) => id(name).click();
    const wait = (name) => id(name).waitFor({ state: 'visible' });
    async function check(name) {
      await page.evaluate(() => document.fonts.ready);
      const width = await page.evaluate(() => [document.documentElement.scrollWidth, innerWidth]);
      assert.ok(width[0] <= width[1], name + ' overflowed at ' + width[1]);
      if (process.env.UI_OUTPUT) await page.screenshot({ path: process.env.UI_OUTPUT + '/' + name + '.png', fullPage: true, mask: [id('invite-password')] });
    }
    async function login(name, secret) {
      await id('username').fill(name);
      await id('password').fill(secret);
      await id('login-form').locator('button').click();
    }
    await page.goto(origin);
    await wait('login');
    await check('login');
    await login(email, password);
    await wait('admin-members');
    await id('member-username').fill('xiaolin');
    await id('member-form').locator('summary').click();
    await id('member-quota').fill('5');
    await id('member-form').locator('button[type=submit]').click();
    await wait('invitation');
    const initial = await id('invite-password').inputValue();
    assert.ok(initial.length >= 12);
    await press('copy-invite');
    const text = await page.evaluate(() => navigator.clipboard.readText());
    assert.ok(text.includes(origin) && text.includes('xiaolin') && !text.includes(initial));
    await press('copy-password');
    assert.ok(await page.evaluate(() => navigator.clipboard.readText()) === initial);
    await page.evaluate(() => navigator.clipboard.writeText(''));
    await id('members').getByText('xiaolin').waitFor();
    await check('members');
    await press('dismiss-invite');
    await id('members').locator('li').filter({ hasText: 'xiaolin' }).getByText('期限与额度').click();
    await id('edit-quota').fill('6');
    await press('edit-submit');
    await id('members').getByText(/6 次/).waitFor();
    await id('member-search').fill('nomatch');
    await page.getByText(/没有匹配的成员/).waitFor();
    await id('member-search').fill('xia');
    await id('members').getByText('xiaolin').waitFor();
    await page.setViewportSize({ width: 390, height: 830 });
    await check('members-mobile');
    await press('service-tab');
    await id('metrics').getByText('正在处理').waitFor();
    await check('status-mobile');
    await press('logout');
    await login('xiaolin', initial);
    await wait('settings');
    assert.ok(await id('member-tools').isHidden());
    const next = randomUUID();
    await id('current-password').fill(initial);
    await id('new-password').fill(next);
    await id('confirm-password').fill(next);
    await id('password-form').locator('button').click();
    await login('xiaolin', next);
    await wait('member-tools');
    await id('url').fill('分享 https://youtu.be/demo 一起来看 https://v.kuaishou.com/example/');
    await wait('link-choice');
    await id('link-select').selectOption('0');
    await press('preview');
    await id('jobs').getByText('下载此格式').waitFor();
    await check('preview-mobile');
    await id('jobs').getByText('下载此格式').click();
    await id('jobs').getByText('保存 MP4').waitFor();
    const download = page.waitForEvent('download');
    await id('jobs').getByText('保存 MP4').click();
    assert.ok((await download).suggestedFilename().endsWith('.mp4'));
    await id('url').fill('https://youtu.be/unavailable');
    await press('download');
    await id('jobs').getByText('重新尝试').waitFor();
    assert.match(await id('job-status').textContent(), /连接视频平台失败/);
    assert.equal(await id('url').inputValue(), 'https://youtu.be/unavailable');
    await page.setViewportSize({ width: 1200, height: 850 });
    await check('member-tasks');
    await id('jobs').getByText('重新尝试').click();
    await id('jobs').getByText('重新尝试').nth(1).waitFor();
    await id('url').fill('https://youtu.be/slow');
    await press('download');
    await id('jobs').getByText(/还需约/).waitFor();
    await check('progress');
    await id('jobs').getByText('取消', { exact: true }).click();
    await id('jobs').getByText('已取消', { exact: true }).waitFor();
    assert.deepEqual(errors, []);
    console.log('Browser passed admin, invitation, first password, search, limits, dashboard, preview, download, failure, retry and cancellation.');
  } finally { await browser.close(); }
})().catch((error) => { console.error(error); process.exitCode = 1; });

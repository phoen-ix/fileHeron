import {
  THE_ADMIN,
  browserOf,
  expect,
  given,
  mailed,
  test,
  toast,
} from './lib';

/* German has two forms of address. The instance has a default that the admin
 * sets, and a person may choose their own (promotion analysis D-003). What is
 * handed over here is a SETTING: one person changes it, and others read the
 * result on their own screens and in their own mail. */

test('U36 the admin lets the instance say "du": a visitor reads it, and a person who chose "Sie" keeps it in pages and mail', async ({
  page,
  browser,
}) => {
  const sender = await given.user('employee', 'absender');
  const formal = await given.user('client', 'siezt');

  // The person who prefers "Sie" says so in her own account.
  const hers = await browserOf(browser, formal);
  await hers.goto('/account');
  const profile = hers.locator('#profile');
  await profile.getByRole('button', { name: 'Deutsch (Sie)' }).click();
  await expect(profile.getByText('Wird für E-Mails an Sie und die Sprache der Oberfläche verwendet.')).toBeVisible();

  const adminPage = await browserOf(browser, THE_ADMIN);
  await adminPage.goto('/admin/settings/branding');
  const informally = adminPage.locator('[id="tunable-branding.informal_default"]');
  const save = adminPage.locator('form', { has: informally }).getByRole('button', { name: 'Save' });
  await expect(informally).not.toBeChecked();
  try {
    // A visitor reads German formally while the instance says so ...
    await page.goto('/login');
    await page.getByRole('button', { name: 'Deutsch' }).click();
    await expect(page.getByPlaceholder('Ihr Passwort')).toBeVisible();

    // ... and informally once the admin has switched it.
    await informally.check();
    await save.click();
    await expect(toast(adminPage, 'Advanced settings saved.')).toBeVisible();
    await page.reload();
    await expect(page.locator('html')).toHaveAttribute('lang', 'de');
    await expect(page.getByPlaceholder('Dein Passwort')).toBeVisible();
    await expect(page.getByPlaceholder('Ihr Passwort')).toHaveCount(0);

    // Her own choice stands against the instance's: her pages ...
    await hers.reload();
    await expect(profile.getByText('Wird für E-Mails an Sie und die Sprache der Oberfläche verwendet.')).toBeVisible();
    await expect(profile.getByRole('button', { name: 'Deutsch (Sie)' })).toHaveAttribute('aria-pressed', 'true');

    // ... and the mail she gets when someone sends her files.
    await given.share(sender, { users: [formal.id], subject: 'Vertrag', files: { 'vertrag.txt': 'x' } });
    await mailed(formal.email, /hat Ihnen 1 Datei gesendet/);
  } finally {
    // Put back only what this journey changed: an untouched form has nothing to save.
    await adminPage.goto('/admin/settings/branding');
    if (await informally.isChecked()) {
      await informally.uncheck();
      await save.click();
      await expect(toast(adminPage, 'Advanced settings saved.')).toBeVisible();
    }
    await adminPage.context().close();
    await hers.context().close();
  }
});

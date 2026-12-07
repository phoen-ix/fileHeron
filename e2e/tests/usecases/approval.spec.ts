import {
  THE_ADMIN,
  browserOf,
  confirm,
  download,
  expect,
  given,
  mailed,
  pathOf,
  signIn,
  test,
  toast,
  uid,
} from './lib';

/* Share approval, after the first decision (COVERAGE.c.md, U29-U31): a public
 * link only an admin may attach, an approval refused because the share's
 * expiry passed while it waited, and files added later that the approver
 * discards. Each follows the hand-over to the person it comes back to. Share
 * approval is switched on for each test and put back (through the API -
 * cleaning up is not the use case). */

const APPROVAL = '/api/admin/settings/share-approval';

async function underApproval(use: () => Promise<void>): Promise<void> {
  const before = await given.settings(APPROVAL, {
    enabled: true,
    approver_mode: 'admins_only',
    scope: 'outbound',
    exempt_approvers: true,
    allow_content_review: true,
  });
  try {
    await use();
  } finally {
    await given.settingsBack(APPROVAL, before);
  }
}

test("U29 a public link only an admin may attach: the admin attaches it on the sender's page, the sender hands it on, is told of its downloads, and revokes it", async ({
  page,
  browser,
}) => {
  test.setTimeout(120_000);
  await underApproval(async () => {
    const sender = await given.user('employee', 'wantslink');
    const recipient = await given.user('client', 'approvedfor');
    await given.connected(sender, recipient);
    const subject = `Approved without a link ${uid()}`;
    const share = await given.approvedShare(sender, {
      users: [recipient.id],
      subject,
      files: { 'brochure.txt': 'the brochure' },
    });

    // Approved without a link, it may not get one from its sender.
    await signIn(page, sender);
    await page.goto(`/share/${share.id}`);
    const panel = page.locator('.public-link-panel');
    await panel.getByRole('button', { name: 'Create public link' }).click();
    await expect(panel.getByRole('alert')).toContainText('Ask an admin to attach one.');

    // The sender sends the admin this page's address; the admin attaches the
    // link there, its downloads to be mailed to the sender.
    const adminPage = await browserOf(browser, THE_ADMIN);
    await adminPage.goto(pathOf(page.url()));
    const theirPanel = adminPage.locator('.public-link-panel');
    await theirPanel.getByLabel("Email the share's sender on each download").check();
    await theirPanel.getByRole('button', { name: 'Create public link' }).click();
    await expect(toast(adminPage, 'Public link created.')).toBeVisible();

    // The sender finds it on their page and hands it on.
    await page.reload();
    const url = (await panel.locator('pre.url').innerText()).trim();
    const guest = await browserOf(browser);
    await guest.goto(pathOf(url));
    const row = guest.locator('.file-row', { hasText: 'brochure.txt' });
    expect((await download(guest, row.getByRole('button', { name: 'Download' }))).text).toBe('the brochure');

    // The download is the sender's news, not the admin's who made the link.
    await mailed(sender.email, new RegExp(`downloaded a file from the public link to your share "${subject}"`));
    await page.reload();
    const bell = page.getByRole('button', { name: 'Notifications' });
    await bell.click();
    await expect(page.getByText('Public link downloaded: brochure.txt').first()).toBeVisible();
    await bell.click();

    // And it is the sender's to take back.
    await panel.getByRole('button', { name: 'Revoke link' }).click();
    await confirm(page);
    await expect(toast(page, 'Public link revoked.')).toBeVisible();
    await guest.reload();
    await expect(guest.getByRole('heading', { level: 1, name: 'This link has been revoked.' })).toBeVisible();
    await guest.context().close();
    await adminPage.context().close();
  });
});

test('U30 a held share whose expiry passed: the approver is told to ask its sender, who extends it, and then it is approved', async ({
  page,
  browser,
}) => {
  test.setTimeout(120_000);
  await underApproval(async () => {
    const sender = await given.user('employee', 'waitedlong');
    const recipient = await given.user('client', 'waitsfor');
    await given.connected(sender, recipient);
    const subject = `Approved too late ${uid()}`;
    const share = await given.heldPastExpiry(sender, {
      users: [recipient.id],
      subject,
      files: { 'offer.txt': 'the offer' },
    });

    const adminPage = await browserOf(browser, THE_ADMIN);
    await adminPage.goto('/approvals');
    await adminPage.locator('li.queue-row', { hasText: subject }).getByRole('link', { name: 'Review' }).click();
    await adminPage.getByRole('button', { name: 'Approve', exact: true }).click();
    await expect(
      toast(adminPage, "This share's expiry has passed. Its sender must extend it before it can be approved."),
    ).toBeVisible();

    // The sender extends it on their page while it is still held.
    await signIn(page, sender);
    await page.goto(`/share/${share.id}`);
    await expect(page.getByText('This share is awaiting approval.')).toBeVisible();
    await page.locator('.fh-kv', { hasText: 'Expires' }).getByRole('button', { name: 'Edit' }).click();
    await page.getByRole('button', { name: '30 days' }).click();
    await page.getByRole('button', { name: 'Save' }).click();
    await expect(toast(page, 'Expiry updated.')).toBeVisible();

    // The approver tries again, and the share reaches its recipient.
    await adminPage.reload();
    await adminPage.getByRole('button', { name: 'Approve', exact: true }).click();
    await expect(adminPage.getByText('Share approved.')).toBeVisible();
    const theirs = await browserOf(browser, recipient);
    await theirs.goto('/inbox');
    await theirs.getByText(subject).click();
    expect((await download(theirs, theirs.getByRole('button', { name: 'Download', exact: true }))).text).toBe(
      'the offer',
    );
    await theirs.context().close();
    await adminPage.context().close();
  });
});

test('U31 files added to an approved share and discarded with a reason: their sender reads the reason, and they are gone', async ({
  page,
  browser,
}) => {
  test.setTimeout(120_000);
  await underApproval(async () => {
    const sender = await given.user('employee', 'addslater');
    const recipient = await given.user('client', 'getsthefirst');
    await given.connected(sender, recipient);
    const subject = `Added after approval ${uid()}`;
    const share = await given.approvedShare(sender, {
      users: [recipient.id],
      subject,
      files: { 'first.txt': 'first' },
    });
    await given.addedFiles(sender, share.id, { 'second.txt': 'not for them' });

    const adminPage = await browserOf(browser, THE_ADMIN);
    await adminPage.goto('/approvals');
    await adminPage.locator('li.queue-row', { hasText: subject }).getByRole('link', { name: 'Review' }).click();
    await expect(adminPage.getByText(/1 file was added after this share was approved/)).toBeVisible();
    await adminPage.getByRole('button', { name: 'Discard added files' }).click();
    const reason = `Not meant for this client ${uid()}`;
    await adminPage.getByLabel('Reason').fill(reason);
    await adminPage.getByRole('button', { name: 'Delete added files' }).click();
    await expect(toast(adminPage, 'Added files discarded.')).toBeVisible();

    // Their sender is told why, and their share holds only what was approved.
    await mailed(sender.email, new RegExp(`Reason: ${reason}`));
    await signIn(page, sender);
    await page.goto(`/share/${share.id}`);
    await expect(page.getByRole('heading', { level: 1, name: subject })).toBeVisible();
    await expect(page.locator('.file-row', { hasText: 'first.txt' })).toBeVisible();
    await expect(page.getByText('second.txt')).toHaveCount(0);
    await adminPage.context().close();
  });
});

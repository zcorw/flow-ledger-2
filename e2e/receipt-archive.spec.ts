import AxeBuilder from '@axe-core/playwright';
import { expect, test } from '@playwright/test';
import type { StoredReceipt, ReceiptDraftValues } from '../frontend/src/features/receipts/api';

test('archived receipt opens its private original and carries the link only after explicit expense confirmation', async ({ page }) => {
  const setup = await (await page.request.get('/api/v1/setup/status')).json();
  if (setup.requires_setup) await page.request.post('/api/v1/setup/bootstrap', { data: {
    bootstrapToken: 'e2e-bootstrap-token', displayName: 'Synthetic owner', email: 'e2e@example.com', password: 'e2e-password-456',
  } });
  await page.request.post('/api/v1/auth/login', { data: { email: 'e2e@example.com', password: 'e2e-password-456' } });
  const id = 'e4f82d1a-00d4-40d3-a25c-302f55d1f331';
  const accountId = '7bf09de6-c2ef-4645-9b3d-a16b194d95fc';
  const receipt: StoredReceipt = { id, createdAt: '2026-11-17T00:00:00Z', status: 'recognized', mimeType: 'image/png', byteLength: 68,
    category: 'transport', accountId,
    sha256: 'synthetic', expenseId: null, amount: '1234', expenseDate: '2026-11-17', currencyCode: 'JPY', merchant: '合成归档商户', warnings: [], failureCode: '' };
  // UI transport fixtures only. Server tests separately verify actual binary persistence and ownership.
  await page.route('**/api/v1/expenses/accounts', route => route.fulfill({ json: [
    { id: 'other', name: '资产账户', institution_name: '甲银行', is_active: true, can_be_payment_account: true },
    { id: accountId, name: '资产账户', institution_name: '乙银行', is_active: true, can_be_payment_account: true },
  ] }));
  await page.route('**/api/v1/receipts?*', route => route.fulfill({ json: { items: [receipt], total: 1 } }));
  const png = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+j6V0AAAAASUVORK5CYII=', 'base64');
  await page.route(`**/api/v1/receipts/${id}/image`, route => route.fulfill({ body: png, contentType: 'image/png' }));
  let saved: Record<string, unknown> | undefined;
  await page.route('**/api/v1/expenses', async route => {
    if (route.request().method() !== 'POST') return route.continue();
    saved = route.request().postDataJSON() as Record<string, unknown>;
    await route.fulfill({ status: 201, json: { ...saved, id: 'synthetic-expense' } });
  });
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto('/receipts');
  await expect(page.getByText('合成归档商户')).toBeVisible();
  await page.getByRole('button', { name: '查看原图', exact: true }).click();
  const image = page.getByRole('img', { name: '单据原图', exact: true });
  await expect(image).toBeVisible();
  await expect.poll(() => image.evaluate((element: HTMLImageElement) => element.complete && element.naturalWidth > 0)).toBe(true);
  await page.getByRole('button', { name: '关闭', exact: true }).click();
  await page.getByRole('link', { name: '记录开销' }).click();
  const unedited = page.getByRole('dialog', { name: '记录开销' });
  await expect(unedited.getByLabel('消费分类')).toContainText('交通');
  await expect(unedited.getByLabel('支付账户（可选）')).toContainText('乙银行 · 资产账户');
  await expect(unedited.getByRole('button', { name: '确认保存', exact: true })).toBeDisabled();
  await page.goto('/receipts');
  await page.route('**/api/v1/receipts/drafts', async route => {
    const payload = route.request().postDataJSON();
    receipt.draftValues = payload.values as ReceiptDraftValues; receipt.draftRevision = 1;
    await route.fulfill({ json: { revision: 1, values: receipt.draftValues } });
  });
  await page.getByRole('button', { name: '编辑草稿', exact: true }).click();
  const draftDialog = page.getByRole('dialog', { name: '编辑单据草稿' });
  await expect(draftDialog.getByLabel('分类', { exact: true })).toContainText('交通');
  await expect(draftDialog.getByLabel('账户', { exact: true })).toContainText('乙银行 · 资产账户');
  await draftDialog.getByLabel('商户', { exact: true }).fill('草稿商户');
  await draftDialog.getByLabel('金额', { exact: true }).fill('5678');
  await draftDialog.getByLabel('分类', { exact: true }).click();
  await page.getByRole('option', { name: '餐饮', exact: true }).click();
  await draftDialog.getByRole('button', { name: '保存草稿', exact: true }).click();
  await expect(draftDialog).not.toBeVisible();
  await expect(page.getByText('草稿商户', { exact: true })).toBeVisible();
  expect(saved).toBeUndefined();
  await page.getByRole('link', { name: '记录开销' }).click();
  const dialog = page.getByRole('dialog', { name: '记录开销' });
  await expect(dialog).toBeVisible();
  await expect(dialog.getByLabel('商户（可选）')).toHaveValue('草稿商户');
  await expect(dialog.getByLabel('消费分类')).toContainText('餐饮');
  await expect(dialog.getByLabel('支付账户（可选）')).toContainText('乙银行 · 资产账户');
  await expect(dialog.getByRole('button', { name: '确认保存', exact: true })).toBeDisabled();
  expect(saved).toBeUndefined();
  await dialog.getByRole('checkbox').check();
  await dialog.getByRole('button', { name: '确认保存', exact: true }).click();
  await expect(dialog).not.toBeVisible();
  expect(saved?.receiptId).toBe(id); expect(saved?.source).toBe('receipt_ocr');
  expect(saved?.amount).toBe('5678');
  expect(saved?.accountId).toBe(accountId);
  expect(saved?.category).toBe('food');
});

test('receipt archive filters failed/unlinked receipts, protects linked receipts, and supports single and batch delete', async ({ page }) => {
  const setup = await (await page.request.get('/api/v1/setup/status')).json();
  if (setup.requires_setup) {
    await page.request.post('/api/v1/setup/bootstrap', {
      data: {
        bootstrapToken: 'e2e-bootstrap-token',
        displayName: 'Synthetic owner',
        email: 'e2e@example.com',
        password: 'e2e-password-456',
      },
    });
  }
  await page.request.post('/api/v1/auth/login', {
    data: { email: 'e2e@example.com', password: 'e2e-password-456' },
  });

  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto('/receipts');

  const png = Buffer.from(
    await page.evaluate(() => {
      const canvas = document.createElement('canvas');
      canvas.width = 40;
      canvas.height = 80;
      const context = canvas.getContext('2d')!;
      context.fillStyle = '#fff';
      context.fillRect(0, 0, 40, 80);
      return canvas.toDataURL('image/png').split(',')[1];
    }),
    'base64',
  );

  const uploadFailedReceipt = async () => {
    const res = await page.request.post('/api/v1/expenses/receipt-recognition', {
      headers: { 'Content-Type': 'image/png', 'X-Receipt-Upload': '1' },
      data: png,
    });
    expect(res.status()).toBe(503);
    const body = await res.json();
    const receiptId = body.error.details.find(
      (item: { receiptId?: string }) => item.receiptId,
    )?.receiptId as string | undefined;
    expect(receiptId).toBeTruthy();
    return receiptId!;
  };

  const linkedId = await uploadFailedReceipt();
  const singleDeleteId = await uploadFailedReceipt();
  const batchId1 = await uploadFailedReceipt();
  const batchId2 = await uploadFailedReceipt();

  const linkedDraft = await page.request.post('/api/v1/receipts/drafts', {
    data: {
      receiptId: linkedId,
      expectedRevision: 0,
      requestKey: crypto.randomUUID(),
      values: {
        amount: '500',
        expenseDate: '2026-11-17',
        currencyCode: 'JPY',
        merchant: '合成已入账单据',
      },
    },
  });
  expect(linkedDraft.status()).toBe(200);

  const expenseRes = await page.request.post('/api/v1/expenses', {
    data: {
      expenseDate: '2026-11-17',
      amount: '500',
      currencyCode: 'JPY',
      category: 'food',
      merchant: '合成已入账单据',
      receiptId: linkedId,
      requestKey: crypto.randomUUID(),
      source: 'receipt_ocr',
    },
  });
  expect(expenseRes.status()).toBe(201);

  const singleDraft = await page.request.post('/api/v1/receipts/drafts', {
    data: {
      receiptId: singleDeleteId,
      expectedRevision: 0,
      requestKey: crypto.randomUUID(),
      values: {
        amount: '300',
        expenseDate: '2026-11-17',
        currencyCode: 'JPY',
        merchant: '合成待单删失败单据',
      },
    },
  });
  expect(singleDraft.status()).toBe(200);

  await page.reload();
  await expect(page.getByText('合成已入账单据', { exact: true })).toBeVisible();
  await expect(page.getByText('合成待单删失败单据', { exact: true })).toBeVisible();
  await expect(page.getByText('失败原因：识别服务尚未配置').first()).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);

  const axe = await new AxeBuilder({ page }).withTags(['wcag2a', 'wcag2aa']).analyze();
  expect(axe.violations.filter((item) => ['serious', 'critical'].includes(item.impact ?? ''))).toEqual([]);

  // Linked receipt cannot be selected or deleted.
  await expect(page.getByRole('checkbox', { name: /选择单据 合成已入账单据/ })).toBeDisabled();
  await expect(page.getByRole('button', { name: /删除单据 合成已入账单据/ })).toHaveCount(0);

  // Filter to failed receipts and single-delete one receipt.
  await page.getByLabel('单据筛选').click();
  await page.getByRole('option', { name: '识别失败', exact: true }).click();
  await expect(page.getByText('合成待单删失败单据', { exact: true })).toBeVisible();

  await page.getByRole('button', { name: /删除单据 合成待单删失败单据/ }).click();
  const confirmDialog = page.getByRole('dialog');
  await expect(confirmDialog.getByText('删除这张单据？')).toBeVisible();
  await confirmDialog.getByRole('button', { name: '确认删除', exact: true }).click();
  await expect(page.getByText('单据已删除')).toBeVisible();
  expect((await page.request.get('/api/v1/receipts/' + singleDeleteId)).status()).toBe(404);

  // Filter to unlinked receipts, select all on current page, and batch delete remaining two.
  await page.getByLabel('单据筛选').click();
  await page.getByRole('option', { name: '未入账', exact: true }).click();
  await expect(page.getByText('合成已入账单据', { exact: true })).toHaveCount(0);

  await page.getByRole('checkbox', { name: /全选当前页可删单据/ }).check();
  await page.getByRole('button', { name: /批量删除（\d+）/ }).click();
  await expect(page.getByRole('dialog')).toBeVisible();
  await page.getByRole('dialog').getByRole('button', { name: '确认删除', exact: true }).click();
  await expect(page.getByText(/已删除 \d+ 张单据/)).toBeVisible();

  expect((await page.request.get('/api/v1/receipts/' + batchId1)).status()).toBe(404);
  expect((await page.request.get('/api/v1/receipts/' + batchId2)).status()).toBe(404);
  expect((await page.request.get('/api/v1/receipts/' + linkedId)).status()).toBe(200);
  expect((await page.request.delete('/api/v1/receipts/' + linkedId)).status()).toBe(409);

  await page.getByLabel('单据筛选').click();
  await page.getByRole('option', { name: '已关联开销', exact: true }).click();
  await expect(page.getByText('合成已入账单据', { exact: true })).toBeVisible();
});

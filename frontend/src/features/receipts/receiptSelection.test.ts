import { describe, expect, it } from 'vitest';
import type { StoredReceipt } from './api';
import {
  canDeleteReceipt,
  receiptDisplayLabel,
  receiptFailureLabel,
  receiptStatusLabel,
  reconcileSelectedIds,
  selectableReceiptIds,
  toggleReceiptSelection,
  toggleSelectAllCurrentPage,
} from './receiptSelection';

function makeReceipt(overrides: Partial<StoredReceipt> = {}): StoredReceipt {
  return {
    id: 'receipt-1',
    createdAt: '2026-11-17T00:00:00Z',
    status: 'recognized',
    mimeType: 'image/png',
    byteLength: 100,
    sha256: 'abc',
    expenseId: null,
    amount: '1200',
    expenseDate: '2026-11-17',
    currencyCode: 'JPY',
    merchant: '测试商户',
    warnings: [],
    failureCode: '',
    ...overrides,
  };
}

describe('receiptSelection helpers', () => {
  it('excludes linked receipts from selectable IDs and reconciles stale selections', () => {
    const failed = makeReceipt({ id: 'r-failed', status: 'failed', merchant: '', amount: '' });
    const recognizing = makeReceipt({ id: 'r-stuck', status: 'recognizing' });
    const linked = makeReceipt({ id: 'r-linked', expenseId: 'exp-1' });
    const items = [failed, recognizing, linked];

    expect(canDeleteReceipt(failed)).toBe(true);
    expect(canDeleteReceipt(recognizing)).toBe(true);
    expect(canDeleteReceipt(linked)).toBe(false);
    expect(selectableReceiptIds(items)).toEqual(['r-failed', 'r-stuck']);
    expect(reconcileSelectedIds(['r-failed', 'r-linked', 'r-gone'], items)).toEqual(['r-failed']);
  });

  it('toggles single items and select-all across current page unlinked receipts', () => {
    const items = [
      makeReceipt({ id: 'r-1' }),
      makeReceipt({ id: 'r-2', status: 'failed' }),
      makeReceipt({ id: 'r-3', expenseId: 'exp-1' }),
    ];

    expect(toggleReceiptSelection([], 'r-1')).toEqual(['r-1']);
    expect(toggleReceiptSelection(['r-1', 'r-2'], 'r-1')).toEqual(['r-2']);

    expect(toggleSelectAllCurrentPage([], items)).toEqual(['r-1', 'r-2']);
    expect(toggleSelectAllCurrentPage(['r-1'], items)).toEqual(['r-1', 'r-2']);
    expect(toggleSelectAllCurrentPage(['r-1', 'r-2'], items)).toEqual([]);
    expect(toggleSelectAllCurrentPage([], [makeReceipt({ id: 'r-3', expenseId: 'exp-1' })])).toEqual([]);
  });

  it('formats status, failure reasons, and accessible display labels', () => {
    expect(receiptStatusLabel(makeReceipt({ expenseId: 'exp-1' }))).toBe('已关联开销');
    expect(
      receiptStatusLabel(
        makeReceipt({
          draftValues: {
            amount: '10',
            expenseDate: '2026-11-17',
            currencyCode: 'CNY',
            merchant: '草稿店',
            category: '',
            accountId: '',
            accountName: '',
            note: '',
          },
        }),
      ),
    ).toBe('草稿 · 未入账');
    expect(receiptStatusLabel(makeReceipt({ status: 'failed' }))).toBe('识别失败 · 原图已保存');
    expect(receiptStatusLabel(makeReceipt({ status: 'recognizing' }))).toBe('识别中');

    expect(receiptFailureLabel('RECEIPT_TIMEOUT')).toBe('识别超时');
    expect(receiptFailureLabel('CUSTOM_CODE')).toBe('CUSTOM_CODE');

    const failedNoMerchant = makeReceipt({
      status: 'failed',
      merchant: '',
      amount: '',
      currencyCode: '',
    });
    expect(receiptDisplayLabel(failedNoMerchant)).toContain('识别失败 · 原图已保存');
    expect(receiptDisplayLabel(makeReceipt())).toContain('测试商户');
  });
});

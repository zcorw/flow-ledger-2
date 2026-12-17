import { API_BASE_URL, apiRequest } from '../../api/client';
import type { Category } from '../expenses/api';

export type ReceiptDraftValues = {
  amount: string; expenseDate: string; currencyCode: string; merchant: string;
  category: Category | ''; accountId: string; accountName: string; note: string;
};

export type StoredReceipt = {
  id: string; createdAt: string; status: 'recognizing' | 'recognized' | 'failed';
  mimeType: string; byteLength: number; sha256: string; expenseId: string | null;
  amount: string; expenseDate: string; currencyCode: string; merchant: string;
  category?: Category | ''; accountId?: string;
  warnings: string[]; failureCode: string;
  draftValues?: ReceiptDraftValues | null; draftRevision?: number;
};

export type ReceiptFilter = 'all' | 'unlinked' | 'failed' | 'drafts' | 'linked';

export type BatchDeleteReceiptsResult = {
  deletedCount: number;
  deletedIds: string[];
};

export const listReceipts = (page: number, filter: ReceiptFilter = 'all', q = '') => {
  const params = new URLSearchParams({ offset: String(page * 25), limit: '25', q });
  if (filter === 'drafts') params.set('drafts', 'true');
  else if (filter === 'unlinked') params.set('linked', 'false');
  else if (filter === 'failed') params.set('status', 'failed');
  else if (filter === 'linked') params.set('linked', 'true');
  return apiRequest<{ items: StoredReceipt[]; total: number }>(`/receipts?${params}`);
};

export const saveReceiptDraft = (receipt: StoredReceipt, values: ReceiptDraftValues, requestKey: string) =>
  apiRequest<{ revision: number; values: ReceiptDraftValues }>('/receipts/drafts', {
    method: 'POST',
    body: JSON.stringify({ receiptId: receipt.id, expectedRevision: receipt.draftRevision ?? 0, requestKey, values }),
  });

export const deleteReceipt = (id: string) =>
  apiRequest<void>(`/receipts/${encodeURIComponent(id)}`, { method: 'DELETE' });

export const batchDeleteReceipts = (receiptIds: string[]) =>
  apiRequest<BatchDeleteReceiptsResult>('/receipts/batch-delete', {
    method: 'POST',
    body: JSON.stringify({ receiptIds }),
  });

export const receiptImageUrl = (id: string) => `${API_BASE_URL}/receipts/${encodeURIComponent(id)}/image`;

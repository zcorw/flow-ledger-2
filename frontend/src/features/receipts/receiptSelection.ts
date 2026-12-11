import { formatExpenseAmount } from '../expenses/receiptParser';
import type { StoredReceipt } from './api';

const failureReasonLabels: Record<string, string> = {
  RECEIPT_NOT_CONFIGURED: '识别服务尚未配置',
  RECEIPT_BUSY: '识别服务正忙',
  RECEIPT_PROVIDER_CONFIG: '识别服务密钥或模型配置无效',
  RECEIPT_PROVIDER_LIMIT: '识别额度或速率受限',
  RECEIPT_PROVIDER_ERROR: '识别服务暂不可用',
  RECEIPT_INVALID_RESULT: '识别结果无效',
  RECEIPT_TIMEOUT: '识别超时',
  RECEIPT_CONNECTION: '无法连接识别服务',
  RECEIPT_NOT_FOUND: '未识别到有效票据',
  RECEIPT_REFUSED: '图片无法识别',
  RECEIPT_INTERRUPTED: '识别过程意外中断',
};

export function canDeleteReceipt(item: StoredReceipt): boolean {
  return !item.expenseId;
}

export function selectableReceiptIds(items: StoredReceipt[]): string[] {
  return items.filter(canDeleteReceipt).map((item) => item.id);
}

export function reconcileSelectedIds(selectedIds: string[], items: StoredReceipt[]): string[] {
  const selectable = new Set(selectableReceiptIds(items));
  return selectedIds.filter((id) => selectable.has(id));
}

export function toggleReceiptSelection(selectedIds: string[], receiptId: string): string[] {
  return selectedIds.includes(receiptId)
    ? selectedIds.filter((id) => id !== receiptId)
    : [...selectedIds, receiptId];
}

export function toggleSelectAllCurrentPage(selectedIds: string[], items: StoredReceipt[]): string[] {
  const selectable = selectableReceiptIds(items);
  if (selectable.length === 0) return [];
  const selected = new Set(selectedIds);
  const allSelected = selectable.every((id) => selected.has(id));
  return allSelected ? [] : selectable;
}

export function receiptStatusLabel(item: StoredReceipt): string {
  if (item.expenseId) return '已关联开销';
  if (item.draftValues) return '草稿 · 未入账';
  if (item.status === 'recognized') return '已识别 · 未入账';
  if (item.status === 'failed') return '识别失败 · 原图已保存';
  return '识别中';
}

export function receiptFailureLabel(failureCode: string): string {
  return failureReasonLabels[failureCode] ?? failureCode;
}

export function receiptDisplayLabel(item: StoredReceipt): string {
  const values = item.draftValues ?? item;
  const amountText = values.amount
    ? `${values.currencyCode} ${formatExpenseAmount(values.amount)}`.trim()
    : '';
  const main = values.merchant || amountText || receiptStatusLabel(item);
  return `${main}（${new Date(item.createdAt).toLocaleString()}）`;
}

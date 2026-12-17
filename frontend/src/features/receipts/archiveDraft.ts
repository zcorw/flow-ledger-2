import type { ExpenseFields } from '../expenses/api';
import type { ReceiptDraftValues, StoredReceipt } from './api';

export function receiptReviewValues(receipt: StoredReceipt): ReceiptDraftValues {
  // A saved draft also owns explicit clears. Never refill it from recognition.
  return receipt.draftValues ?? {
    amount: receipt.amount, expenseDate: receipt.expenseDate, currencyCode: receipt.currencyCode,
    merchant: receipt.merchant, category: receipt.category ?? '', accountId: receipt.accountId ?? '',
    accountName: '', note: '',
  };
}

export function archiveDraft(receipt: StoredReceipt): ExpenseFields {
  const values = receiptReviewValues(receipt);
  return { receiptId: receipt.id, amount: values.amount, expenseDate: values.expenseDate,
    currencyCode: values.currencyCode, merchant: values.merchant,
    category: receipt.draftValues ? values.category : values.category || 'uncategorized',
    accountId: values.accountId || null, note: values.note };
}

import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { ApiClientError } from '../../api/client';
import {
  batchDeleteReceipts,
  deleteReceipt,
  listReceipts,
  type StoredReceipt,
} from './api';
import { ReceiptsPage } from './ReceiptsPage';

vi.mock('./api', async () => {
  const actual = await vi.importActual<typeof import('./api')>('./api');
  return {
    ...actual,
    listReceipts: vi.fn(),
    deleteReceipt: vi.fn(),
    batchDeleteReceipts: vi.fn(),
  };
});

const clients: QueryClient[] = [];

function renderPage() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  clients.push(client);
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={['/receipts']}>
        <ReceiptsPage />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

function receipt(overrides: Partial<StoredReceipt> = {}): StoredReceipt {
  return {
    id: 'r-1',
    createdAt: '2026-11-17T01:00:00Z',
    status: 'recognized',
    mimeType: 'image/png',
    byteLength: 68,
    sha256: 'synthetic',
    expenseId: null,
    amount: '1234',
    expenseDate: '2026-11-17',
    currencyCode: 'JPY',
    merchant: '默认商户',
    warnings: [],
    failureCode: '',
    ...overrides,
  };
}

beforeEach(() => {
  vi.mocked(listReceipts).mockResolvedValue({ items: [], total: 0 });
  vi.mocked(deleteReceipt).mockResolvedValue(undefined);
  vi.mocked(batchDeleteReceipts).mockResolvedValue({ deletedCount: 0, deletedIds: [] });
});

afterEach(() => {
  cleanup();
  clients.splice(0).forEach((client) => client.clear());
  vi.resetAllMocks();
});

describe('ReceiptsPage filtering and deletion', () => {
  it('supports filtering, disabling linked selection, select-all current page, and batch delete', async () => {
    const failed = receipt({
      id: 'r-failed',
      status: 'failed',
      amount: '',
      currencyCode: '',
      expenseDate: '',
      merchant: '',
      failureCode: 'RECEIPT_TIMEOUT',
    });
    const unlinked = receipt({ id: 'r-unlinked', merchant: '未入账商户' });
    const linked = receipt({ id: 'r-linked', merchant: '已入账商户', expenseId: 'exp-1' });
    vi.mocked(listReceipts).mockResolvedValue({ items: [failed, unlinked, linked], total: 3 });
    vi.mocked(batchDeleteReceipts).mockResolvedValue({
      deletedCount: 2,
      deletedIds: ['r-failed', 'r-unlinked'],
    });

    renderPage();

    expect(await screen.findByText('未入账商户')).toBeVisible();
    expect(screen.getByText('失败原因：识别超时')).toBeVisible();

    const linkedCheckbox = screen.getByRole('checkbox', { name: /选择单据 已入账商户/ });
    expect(linkedCheckbox).toBeDisabled();
    expect(screen.queryByRole('button', { name: /删除单据 已入账商户/ })).not.toBeInTheDocument();

    // Select all current page deletable receipts (excludes linked).
    const selectAll = screen.getByRole('checkbox', { name: /全选当前页可删单据（0\/2）/ });
    fireEvent.click(selectAll);
    const batchBtn = screen.getByRole('button', { name: '批量删除（2）' });
    expect(batchBtn).toBeEnabled();

    fireEvent.click(batchBtn);
    const dialog = await screen.findByRole('dialog');
    expect(within(dialog).getByText('删除选中的 2 张单据？')).toBeVisible();
    fireEvent.click(within(dialog).getByRole('button', { name: '确认删除' }));

    await waitFor(() =>
      expect(batchDeleteReceipts).toHaveBeenCalledWith(['r-failed', 'r-unlinked']),
    );
    expect(await screen.findByText('已删除 2 张单据')).toBeVisible();

    // Switching filter clears selection and queries server with new filter.
    fireEvent.mouseDown(screen.getByLabelText('单据筛选'));
    fireEvent.click(await screen.findByRole('option', { name: '识别失败' }));
    await waitFor(() => expect(listReceipts).toHaveBeenCalledWith(0, 'failed', ''));
  });

  it('supports single delete and surfaces conflict error while refreshing list', async () => {
    const item = receipt({ id: 'r-single', merchant: '待删单据' });
    vi.mocked(listReceipts).mockResolvedValue({ items: [item], total: 1 });
    vi.mocked(deleteReceipt).mockRejectedValueOnce(
      new ApiClientError(409, 'RECEIPT_ALREADY_LINKED', '该单据已关联开销，不能删除'),
    );

    renderPage();

    fireEvent.click(await screen.findByRole('button', { name: /删除单据 待删单据/ }));
    const dialog = await screen.findByRole('dialog');
    fireEvent.click(within(dialog).getByRole('button', { name: '确认删除' }));

    expect(await within(dialog).findByText('该单据已关联开销，不能删除')).toBeVisible();
    expect(listReceipts).toHaveBeenCalledTimes(2);

    vi.mocked(deleteReceipt).mockResolvedValueOnce(undefined);
    fireEvent.click(within(dialog).getByRole('button', { name: '确认删除' }));
    await waitFor(() => expect(deleteReceipt).toHaveBeenCalledTimes(2));
    expect(await screen.findByText('单据已删除')).toBeVisible();
  });

  it('steps back a page after deleting the only item on page 2', async () => {
    const page1Items = Array.from({ length: 25 }, (_, i) =>
      receipt({ id: `p1-${i}`, merchant: `商户-${i}` }),
    );
    const page2Item = receipt({ id: 'p2-0', merchant: '第二页单据' });

    vi.mocked(listReceipts).mockImplementation(async (page) =>
      page === 0
        ? { items: page1Items, total: 26 }
        : { items: [page2Item], total: 26 },
    );

    renderPage();
    fireEvent.click(await screen.findByRole('button', { name: 'Go to page 2' }));
    expect(await screen.findByText('第二页单据')).toBeVisible();

    vi.mocked(listReceipts).mockResolvedValue({ items: page1Items, total: 25 });
    fireEvent.click(screen.getByRole('button', { name: /删除单据 第二页单据/ }));
    const dialog = await screen.findByRole('dialog');
    fireEvent.click(within(dialog).getByRole('button', { name: '确认删除' }));

    await waitFor(() => expect(deleteReceipt).toHaveBeenCalledWith('p2-0'));
    await waitFor(() => expect(listReceipts).toHaveBeenCalledWith(0, 'all', ''));
  });
});

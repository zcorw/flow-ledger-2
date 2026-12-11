import {
  Alert,
  Box,
  Button,
  Card,
  CardContent,
  Checkbox,
  Chip,
  CircularProgress,
  Dialog,
  DialogActions,
  DialogContent,
  DialogTitle,
  FormControlLabel,
  MenuItem,
  Pagination,
  Paper,
  Stack,
  TextField,
  Typography,
} from '@mui/material';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useState } from 'react';
import { Link as RouterLink } from 'react-router-dom';
import { ApiClientError } from '../../api/client';
import { formatExpenseAmount } from '../expenses/receiptParser';
import {
  batchDeleteReceipts,
  deleteReceipt,
  listReceipts,
  type ReceiptFilter,
  type StoredReceipt,
} from './api';
import { ReceiptDraftDialog } from './ReceiptDraftDialog';
import { ReceiptImage } from './ReceiptImage';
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

type DeleteConfirmTarget = {
  mode: 'single' | 'batch';
  items: StoredReceipt[];
} | null;

const errorMessage = (error: unknown) =>
  error instanceof Error ? error.message : '删除失败，请稍后重试';

export function ReceiptsPage() {
  const queryClient = useQueryClient();
  const [page, setPage] = useState(0);
  const [imageId, setImageId] = useState<string | null>(null);
  const [editing, setEditing] = useState<StoredReceipt | null>(null);
  const [filter, setFilter] = useState<ReceiptFilter>('all');
  const [search, setSearch] = useState('');
  const [selectedIds, setSelectedIds] = useState<string[]>([]);
  const [confirmTarget, setConfirmTarget] = useState<DeleteConfirmTarget>(null);
  const [notice, setNotice] = useState('');

  const listing = useQuery({
    queryKey: ['receipts', page, filter, search],
    queryFn: () => listReceipts(page, filter, search),
    refetchInterval: (query) =>
      query.state.data?.items.some((item) => item.status === 'recognizing') ? 5000 : false,
  });

  const items = listing.data?.items ?? [];
  const selectableIds = selectableReceiptIds(items);
  const activeSelectedIds = reconcileSelectedIds(selectedIds, items);
  const selectedReceipts = items.filter((item) => activeSelectedIds.includes(item.id));
  const allCurrentSelected =
    selectableIds.length > 0 && activeSelectedIds.length === selectableIds.length;
  const someCurrentSelected =
    activeSelectedIds.length > 0 && activeSelectedIds.length < selectableIds.length;

  const deleteMutation = useMutation({
    mutationFn: async (target: NonNullable<DeleteConfirmTarget>) => {
      if (target.mode === 'single') {
        await deleteReceipt(target.items[0].id);
        return { deletedIds: [target.items[0].id] };
      }
      return batchDeleteReceipts(target.items.map((item) => item.id));
    },
    onSuccess: async (result, target) => {
      const removed = new Set(result.deletedIds);
      setSelectedIds((current) => current.filter((id) => !removed.has(id)));
      setConfirmTarget(null);
      setNotice(
        target.mode === 'single'
          ? '单据已删除'
          : `已删除 ${result.deletedIds.length} 张单据`,
      );
      if (items.length <= result.deletedIds.length && page > 0) {
        setPage((current) => Math.max(0, current - 1));
      }
      await queryClient.invalidateQueries({ queryKey: ['receipts'] });
    },
    onError: (error) => {
      if (
        error instanceof ApiClientError &&
        (error.code === 'RECEIPT_ALREADY_LINKED' || error.code === 'RECEIPT_NOT_FOUND')
      ) {
        void queryClient.invalidateQueries({ queryKey: ['receipts'] });
      }
    },
  });

  const openConfirm = (mode: 'single' | 'batch', targets: StoredReceipt[]) => {
    if (targets.length === 0) return;
    deleteMutation.reset();
    setConfirmTarget({ mode, items: targets });
  };

  const closeConfirm = () => {
    if (!deleteMutation.isPending) {
      deleteMutation.reset();
      setConfirmTarget(null);
    }
  };

  const emptyMessage =
    filter === 'all' && !search ? '暂无保存的单据。' : '当前筛选条件下没有单据。';

  return (
    <Stack spacing={2.5}>
      <Button component={RouterLink} to="/expenses" sx={{ alignSelf: 'flex-start' }}>
        返回每日开销
      </Button>
      <Box>
        <Typography component="h1" variant="h4">
          识别单据
        </Typography>
        <Typography color="text.secondary" sx={{ mt: 1 }}>
          查看拍摄原图及识别结果。识别单据不会自动记账；未关联开销的单据可单条或批量删除。
        </Typography>
      </Box>
      {notice && (
        <Alert severity="success" onClose={() => setNotice('')}>
          {notice}
        </Alert>
      )}
      <Stack direction={{ xs: 'column', sm: 'row' }} spacing={2}>
        <TextField
          label="搜索商户"
          value={search}
          onChange={(event) => {
            setSearch(event.target.value);
            setPage(0);
            setSelectedIds([]);
          }}
          slotProps={{ htmlInput: { maxLength: 150 } }}
          sx={{ flex: 1 }}
        />
        <TextField
          select
          label="单据筛选"
          value={filter}
          onChange={(event) => {
            setFilter(event.target.value as ReceiptFilter);
            setPage(0);
            setSelectedIds([]);
          }}
          sx={{ minWidth: { sm: 180 } }}
        >
          <MenuItem value="all">全部单据</MenuItem>
          <MenuItem value="unlinked">未入账</MenuItem>
          <MenuItem value="failed">识别失败</MenuItem>
          <MenuItem value="drafts">未入账草稿</MenuItem>
          <MenuItem value="linked">已关联开销</MenuItem>
        </TextField>
      </Stack>

      {listing.isLoading && <CircularProgress aria-label="正在加载单据" />}
      {listing.isError && (
        <Alert severity="error" action={<Button onClick={() => void listing.refetch()}>重试</Button>}>
          单据加载失败
        </Alert>
      )}
      {listing.data?.total === 0 && <Typography color="text.secondary">{emptyMessage}</Typography>}
      {listing.data && listing.data.total > 0 && items.length === 0 && page > 0 && (
        <Alert
          severity="info"
          action={
            <Button
              onClick={() =>
                setPage(Math.max(0, Math.ceil((listing.data?.total ?? 0) / 25) - 1))
              }
            >
              回到最后一页
            </Button>
          }
        >
          当前页单据已移除
        </Alert>
      )}

      {items.length > 0 && (
        <Paper variant="outlined" sx={{ p: 1.5 }}>
          <Stack
            direction={{ xs: 'column', sm: 'row' }}
            spacing={1.5}
            sx={{ justifyContent: 'space-between', alignItems: { sm: 'center' } }}
          >
            <FormControlLabel
              control={
                <Checkbox
                  checked={allCurrentSelected}
                  indeterminate={someCurrentSelected}
                  disabled={selectableIds.length === 0 || deleteMutation.isPending}
                  onChange={() =>
                    setSelectedIds((current) => toggleSelectAllCurrentPage(current, items))
                  }
                />
              }
              label={
                selectableIds.length > 0
                  ? `全选当前页可删单据（${activeSelectedIds.length}/${selectableIds.length}）`
                  : '当前页无可删除单据'
              }
            />
            <Stack direction="row" spacing={1} useFlexGap sx={{ flexWrap: 'wrap' }}>
              {activeSelectedIds.length > 0 && (
                <Button
                  size="small"
                  disabled={deleteMutation.isPending}
                  onClick={() => setSelectedIds([])}
                >
                  取消选择
                </Button>
              )}
              <Button
                size="small"
                variant={activeSelectedIds.length > 0 ? 'contained' : 'outlined'}
                color="error"
                disabled={activeSelectedIds.length === 0 || deleteMutation.isPending}
                onClick={() => openConfirm('batch', selectedReceipts)}
              >
                {activeSelectedIds.length > 0
                  ? `批量删除（${activeSelectedIds.length}）`
                  : '批量删除'}
              </Button>
            </Stack>
          </Stack>
        </Paper>
      )}

      {items.map((item) => {
        const values = item.draftValues ?? item;
        const deletable = canDeleteReceipt(item);
        const checked = activeSelectedIds.includes(item.id);
        const summaryLabel = receiptDisplayLabel(item);
        return (
          <Card
            key={item.id}
            variant={checked ? 'outlined' : undefined}
            sx={checked ? { borderColor: 'primary.main' } : undefined}
          >
            <CardContent>
              <Stack spacing={1.5}>
                <Stack
                  direction="row"
                  spacing={1}
                  sx={{ justifyContent: 'space-between', alignItems: 'flex-start', gap: 1.5 }}
                >
                  <Stack direction="row" spacing={1} sx={{ alignItems: 'center', minWidth: 0 }}>
                    <Checkbox
                      checked={checked}
                      disabled={!deletable || deleteMutation.isPending}
                      onChange={() =>
                        setSelectedIds((current) => toggleReceiptSelection(current, item.id))
                      }
                      slotProps={{ input: { 'aria-label': `选择单据 ${summaryLabel}` } }}
                      sx={{ ml: -1 }}
                    />
                    <Typography variant="h6" sx={{ overflowWrap: 'anywhere' }}>
                      {values.amount
                        ? `${values.currencyCode} ${formatExpenseAmount(values.amount)}`.trim()
                        : ''}
                    </Typography>
                  </Stack>
                  <Chip
                    size="small"
                    color={item.expenseId ? 'success' : item.status === 'failed' ? 'error' : 'default'}
                    variant={item.expenseId || item.status === 'failed' ? 'outlined' : 'filled'}
                    label={receiptStatusLabel(item)}
                  />
                </Stack>
                {values.merchant && (
                  <Typography sx={{ overflowWrap: 'anywhere' }}>{values.merchant}</Typography>
                )}
                {values.expenseDate && <Typography>{values.expenseDate}</Typography>}
                {item.status === 'failed' && item.failureCode && (
                  <Typography variant="caption" color="error">
                    失败原因：{receiptFailureLabel(item.failureCode)}
                  </Typography>
                )}
                <Typography variant="caption" color="text.secondary">
                  上传时间：{new Date(item.createdAt).toLocaleString()}
                  {!deletable ? ' · 已关联开销，不可删除' : ''}
                </Typography>
                <Stack direction="row" spacing={1} useFlexGap sx={{ flexWrap: 'wrap' }}>
                  <Button variant="outlined" onClick={() => setImageId(item.id)}>
                    查看原图
                  </Button>
                  {!item.expenseId && (
                    <Button onClick={() => setEditing(item)}>
                      {item.draftValues ? '继续编辑草稿' : '编辑草稿'}
                    </Button>
                  )}
                  {(item.status === 'recognized' || item.draftValues) && !item.expenseId && (
                    <Button component={RouterLink} to="/expenses" state={{ receipt: item }}>
                      记录开销
                    </Button>
                  )}
                  {deletable && (
                    <Button
                      color="error"
                      disabled={deleteMutation.isPending}
                      aria-label={`删除单据 ${summaryLabel}`}
                      onClick={() => openConfirm('single', [item])}
                    >
                      删除
                    </Button>
                  )}
                </Stack>
              </Stack>
            </CardContent>
          </Card>
        );
      })}

      {(listing.data?.total ?? 0) > 25 && (
        <Pagination
          page={page + 1}
          count={Math.ceil((listing.data?.total ?? 0) / 25)}
          onChange={(_, value) => {
            setPage(value - 1);
            setSelectedIds([]);
          }}
        />
      )}

      <Dialog
        open={Boolean(confirmTarget)}
        onClose={closeConfirm}
        fullWidth
        maxWidth="xs"
        aria-labelledby="delete-receipt-dialog-title"
      >
        <DialogTitle id="delete-receipt-dialog-title">
          {confirmTarget?.mode === 'batch'
            ? `删除选中的 ${confirmTarget.items.length} 张单据？`
            : '删除这张单据？'}
        </DialogTitle>
        <DialogContent>
          <Stack spacing={1.5}>
            <Typography color="text.secondary">
              删除后将永久移除已保存的单据原图、识别结果及草稿，无法恢复。已关联开销的单据不会被删除。
            </Typography>
            {confirmTarget?.items.slice(0, 5).map((item) => (
              <Typography key={item.id} variant="body2" sx={{ overflowWrap: 'anywhere' }}>
                • {receiptDisplayLabel(item)}
              </Typography>
            ))}
            {confirmTarget && confirmTarget.items.length > 5 && (
              <Typography variant="caption" color="text.secondary">
                ……等共 {confirmTarget.items.length} 张未入账单据
              </Typography>
            )}
            {deleteMutation.isError && (
              <Alert severity="error">{errorMessage(deleteMutation.error)}</Alert>
            )}
          </Stack>
        </DialogContent>
        <DialogActions>
          <Button disabled={deleteMutation.isPending} onClick={closeConfirm}>
            取消
          </Button>
          <Button
            color="error"
            variant="contained"
            disabled={deleteMutation.isPending}
            onClick={() => confirmTarget && deleteMutation.mutate(confirmTarget)}
          >
            {deleteMutation.isPending ? '删除中…' : '确认删除'}
          </Button>
        </DialogActions>
      </Dialog>

      {imageId && <ReceiptImage key={imageId} id={imageId} onClose={() => setImageId(null)} />}
      {editing && (
        <ReceiptDraftDialog key={editing.id} receipt={editing} onClose={() => setEditing(null)} />
      )}
    </Stack>
  );
}

import { Alert, Box, Card, CardContent, Chip, Skeleton, Stack, Typography } from '@mui/material';
import { lazy, Suspense, useMemo } from 'react';
import { categories, type ExpenseList } from './api';
import { formatExpenseAmount } from './receiptParser';
import { buildCategoryPieData, buildDailyLineOption } from './summaryCharts';

const EChart = lazy(() => import('../dashboard/EChart').then((mod) => ({ default: mod.EChart })));

const baseMoney = (amount: string, code: string) =>
  `${code} ${formatExpenseAmount(amount, 'base')}`;

export function ExpenseSummaryCharts({ data }: { data: ExpenseList }) {
  const baseCurrency = data.base_total.currency;
  const dailyCurrencies = useMemo(
    () => Array.from(new Set(data.by_day.map((row) => row.currency))),
    [data.by_day],
  );
  const dailyOption = useMemo(
    () => buildDailyLineOption(data.by_day, baseCurrency),
    [data.by_day, baseCurrency],
  );
  const categoryData = useMemo(
    () => buildCategoryPieData(data.by_category),
    [data.by_category],
  );

  return (
    <Box sx={{ display: 'grid', gridTemplateColumns: { xs: '1fr', md: '1fr 1fr' }, gap: 2 }}>
      <Card component="section" aria-label="按日汇总">
        <CardContent>
          <Stack
            direction="row"
            spacing={1}
            sx={{ justifyContent: 'space-between', alignItems: 'baseline', mb: 1 }}
          >
            <Typography component="h2" variant="subtitle1" sx={{ fontWeight: 700 }}>
              按日汇总
            </Typography>
            <Typography variant="caption" color="text.secondary">
              {dailyCurrencies.length === 1
                ? `${dailyCurrencies[0]} 折线趋势`
                : '多币种原币折线趋势'}
            </Typography>
          </Stack>
          <Suspense fallback={<Skeleton variant="rounded" height={260} />}>
            <EChart option={dailyOption} label="按日汇总折线图" height={260} />
          </Suspense>
        </CardContent>
      </Card>

      <Card component="section" aria-label={`按分类汇总（${baseCurrency}）`}>
        <CardContent>
          <Stack
            direction="row"
            spacing={1}
            sx={{ justifyContent: 'space-between', alignItems: 'baseline', mb: 1 }}
          >
            <Typography component="h2" variant="subtitle1" sx={{ fontWeight: 700 }}>
              按分类汇总（{baseCurrency}）
            </Typography>
            <Typography variant="caption" color="text.secondary">
              基础币种占比
            </Typography>
          </Stack>
          {categoryData.slices.length > 0 && (
            <>
              <Suspense fallback={<Skeleton variant="rounded" height={260} />}>
                <EChart
                  option={categoryData.option}
                  label={`按分类汇总（${baseCurrency}）饼状图`}
                  height={260}
                />
              </Suspense>
              <Stack
                direction="row"
                spacing={1}
                useFlexGap
                sx={{ mt: 1.5, flexWrap: 'wrap' }}
              >
                {categoryData.slices.map((slice) => (
                  <Chip
                    key={slice.category}
                    size="small"
                    variant="outlined"
                    label={`${slice.name} ${baseMoney(slice.amount, slice.currency)}`}
                    sx={{ fontVariantNumeric: 'tabular-nums' }}
                  />
                ))}
              </Stack>
            </>
          )}
          {categoryData.missingRateRows.length > 0 && (
            <Alert severity="warning" sx={{ mt: categoryData.slices.length > 0 ? 1.5 : 0 }}>
              {categoryData.missingRateRows.map((row) => categories[row.category]).join('、')}
              ：缺少汇率
            </Alert>
          )}
        </CardContent>
      </Card>
    </Box>
  );
}

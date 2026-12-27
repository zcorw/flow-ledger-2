import type { EChartsCoreOption } from 'echarts/core';
import { categories, type Category, type ExpenseList } from './api';
import { formatExpenseAmount } from './receiptParser';

const CHART_PALETTE = [
  '#278a73',
  '#3b7ea1',
  '#d98a3c',
  '#8b6bb1',
  '#c76358',
  '#4f8f81',
  '#6c8c3d',
  '#b56a8d',
];

export type CategorySlice = {
  category: Category;
  name: string;
  currency: string;
  amount: string;
  value: number;
};

export function buildDailyLineOption(
  byDay: ExpenseList['by_day'],
  baseCurrency: string,
): EChartsCoreOption {
  const dates = Array.from(new Set(byDay.map((row) => row.date))).sort((a, b) =>
    a.localeCompare(b),
  );
  const currencies = Array.from(new Set(byDay.map((row) => row.currency))).sort((a, b) => {
    if (a === baseCurrency) return -1;
    if (b === baseCurrency) return 1;
    return a.localeCompare(b);
  });

  const amountMap = new Map<string, string>();
  for (const row of byDay) {
    amountMap.set(`${row.currency}|${row.date}`, row.amount);
  }

  const singleCurrency = currencies.length <= 1;

  return {
    color: CHART_PALETTE,
    tooltip: {
      trigger: 'axis',
      valueFormatter: (value: unknown) => formatExpenseAmount(String(value ?? 0)),
    },
    legend: singleCurrency ? { show: false } : { bottom: 0, type: 'scroll' },
    grid: {
      left: 16,
      right: 20,
      top: 20,
      bottom: singleCurrency ? 24 : 42,
      containLabel: true,
    },
    xAxis: {
      type: 'category',
      data: dates,
      boundaryGap: dates.length <= 1,
    },
    yAxis: {
      type: 'value',
    },
    series: currencies.map((currency) => ({
      name: currency,
      type: 'line',
      smooth: 0.25,
      showSymbol: dates.length <= 31,
      areaStyle: singleCurrency ? { opacity: 0.12 } : undefined,
      data: dates.map((date) => Number(amountMap.get(`${currency}|${date}`) ?? 0)),
    })),
  } as EChartsCoreOption;
}

export function buildCategoryPieData(byCategory: ExpenseList['by_category']) {
  const slices: CategorySlice[] = [];
  const missingRateRows: ExpenseList['by_category'] = [];

  for (const row of byCategory) {
    if (row.amount === null) {
      missingRateRows.push(row);
      continue;
    }
    const numeric = Number(row.amount);
    if (numeric > 0) {
      slices.push({
        category: row.category,
        name: categories[row.category],
        currency: row.currency,
        amount: row.amount,
        value: numeric,
      });
    }
  }

  slices.sort((a, b) => b.value - a.value);
  const currency = slices[0]?.currency ?? byCategory[0]?.currency ?? 'CNY';

  const option = {
    color: CHART_PALETTE,
    tooltip: {
      trigger: 'item',
      formatter: (params: { name?: string; value?: unknown; percent?: number }) => {
        const formatted = formatExpenseAmount(String(params.value ?? 0), 'base');
        const pct = typeof params.percent === 'number' ? ` (${params.percent}%)` : '';
        return `${params.name ?? ''}<br/>${currency} ${formatted}${pct}`;
      },
    },
    legend: {
      bottom: 0,
      type: 'scroll',
    },
    series: [
      {
        name: '按分类汇总',
        type: 'pie',
        radius: ['42%', '68%'],
        center: ['50%', '45%'],
        avoidLabelOverlap: true,
        label: { show: false },
        emphasis: {
          label: { show: true, fontWeight: 'bold' },
        },
        data: slices.map((item) => ({
          name: item.name,
          value: item.value,
        })),
      },
    ],
  } as EChartsCoreOption;

  return { slices, missingRateRows, option };
}

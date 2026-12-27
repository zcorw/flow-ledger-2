import { describe, expect, it } from 'vitest';
import { buildCategoryPieData, buildDailyLineOption } from './summaryCharts';

describe('buildDailyLineOption', () => {
  it('sorts dates chronologically and builds one line series per currency with base currency first', () => {
    const option = buildDailyLineOption(
      [
        { date: '2026-12-03', currency: 'JPY', amount: '1200' },
        { date: '2026-12-01', currency: 'CNY', amount: '35.5' },
        { date: '2026-12-03', currency: 'CNY', amount: '20' },
      ],
      'CNY',
    ) as {
      xAxis: { data: string[] };
      legend: { show?: boolean };
      series: { name: string; type: string; data: number[] }[];
    };

    expect(option.xAxis.data).toEqual(['2026-12-01', '2026-12-03']);
    expect(option.legend.show).not.toBe(false);
    expect(option.series).toHaveLength(2);
    expect(option.series[0]).toMatchObject({ name: 'CNY', type: 'line', data: [35.5, 20] });
    expect(option.series[1]).toMatchObject({ name: 'JPY', type: 'line', data: [0, 1200] });
  });

  it('hides legend and enables subtle area fill for a single currency', () => {
    const option = buildDailyLineOption(
      [{ date: '2026-12-05', currency: 'JPY', amount: '800' }],
      'CNY',
    ) as {
      legend: { show?: boolean };
      series: { name: string; areaStyle?: { opacity: number } }[];
    };

    expect(option.legend.show).toBe(false);
    expect(option.series[0]?.areaStyle?.opacity).toBeGreaterThan(0);
  });
});

describe('buildCategoryPieData', () => {
  it('sorts valid categories descending and separates missing-rate categories', () => {
    const result = buildCategoryPieData([
      { category: 'transport', currency: 'CNY', amount: '25.00' },
      { category: 'food', currency: 'CNY', amount: '120.50' },
      { category: 'travel', currency: 'CNY', amount: null },
    ]);

    expect(result.slices.map((item) => [item.name, item.value])).toEqual([
      ['餐饮', 120.5],
      ['交通', 25],
    ]);
    expect(result.missingRateRows).toEqual([{ category: 'travel', currency: 'CNY', amount: null }]);

    const option = result.option as {
      series: { type: string; data: { name: string; value: number }[] }[];
    };
    expect(option.series[0]?.type).toBe('pie');
    expect(option.series[0]?.data).toEqual([
      { name: '餐饮', value: 120.5 },
      { name: '交通', value: 25 },
    ]);
  });
});

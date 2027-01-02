import { useEffect, useMemo, useRef, useState } from 'react';
import type { PointerEvent } from 'react';
import ChinaGridMap, { type GridMapDatum } from './ChinaGridMap';
import CustomSelect from './CustomSelect';
import PriceForecastPanel from './PriceForecastPanel';
import { fetchJson } from './net';

type StorageRankItem = {
  rank: number | null;
  area_code: string;
  province_code: string;
  name: string;
  status: 'ok' | 'no_curve';
  valid_days: number;
  rt_days: number;
  first_date: string | null;
  last_date: string | null;
  avg_da_price: number | null;
  avg_spread: number | null;
  max_spread: number | null;
  negative_hours: number;
  negative_charge_share: number;
  total_profit: number | null;
  daily_profit: number | null;
  annual_profit_per_mw: number | null;
  annual_net_cash: number | null;
  tou_total_profit: number | null;
  vs_tou_gain: number | null;
  rt_oracle_total_profit: number | null;
  rt_extra_potential: number | null;
  avg_daily_cycles: number | null;
  total_discharge_mwh: number;
  capex: number;
  om_year: number;
  payback_years: number | null;
};

type StorageRankResponse = {
  generated_at: string;
  params: {
    days: number;
    power_mw: number;
    capacity_mwh: number;
    duration_hours: number;
    round_trip_eff: number;
    max_cycles: number;
    degradation_cost: number;
    capex_per_kwh: number;
    om_rate: number;
    market: 'day_ahead' | 'real_time';
  };
  window: { first_date: string | null; last_date: string | null; total_days: number };
  summary: {
    total_areas: number;
    active_areas: number;
    top_area: string | null;
    top_area_code: string | null;
    top_annual_profit_per_mw: number | null;
    top_payback_years: number | null;
    avg_annual_profit_per_mw: number | null;
    avg_spread: number | null;
  };
  items: StorageRankItem[];
  top_detail?: StorageDetailResponse;
};

type StorageDailyPoint = {
  date: string;
  da_avg: number;
  rt_avg: number | null;
  spread: number;
  neg_hours: number;
  profit: number;
  tou_profit: number;
  rt_oracle_profit: number | null;
  cycles: number;
  discharge_mwh: number;
};

type StorageDayDetail = {
  date: string;
  market_used: 'day_ahead' | 'real_time';
  day_ahead: number[];
  real_time: (number | null)[];
  charge: number[];
  discharge: number[];
  soc: number[];
  profit: number;
  gross: number;
  degradation: number;
  discharge_mwh: number;
  cycles: number;
  spread: number;
};

type StorageDetailResponse = {
  area_code: string;
  name: string;
  summary: StorageRankItem;
  daily: StorageDailyPoint[];
  day_detail: StorageDayDetail | null;
};

const PRESETS = [
  { label: '1MW / 2MWh (2h)', power_mw: 1, capacity_mwh: 2 },
  { label: '10MW / 20MWh (2h)', power_mw: 10, capacity_mwh: 20 },
  { label: '10MW / 40MWh (4h)', power_mw: 10, capacity_mwh: 40 },
  { label: '50MW / 200MWh (4h)', power_mw: 50, capacity_mwh: 200 },
];

const WINDOWS = [
  { days: 7, label: '近 7 天' },
  { days: 30, label: '近 30 天' },
  { days: 90, label: '近 90 天' },
  { days: 0, label: '全部留存' },
];

const money = (v: number | null | undefined) =>
  v == null ? '—' : Math.abs(v) >= 10000 ? `${(v / 10000).toFixed(2)} 万` : v.toFixed(0);
const signedMoney = (v: number | null | undefined) => (v == null ? '—' : `${v > 0 ? '+' : ''}${money(v)}`);
const wanPerMw = (v: number | null | undefined) => (v == null ? '—' : `${(v / 10000).toFixed(1)}`);
const paybackText = (v: number | null | undefined) => (v == null ? '无法回本' : v > 50 ? '>50 年' : `${v.toFixed(1)} 年`);
const slotTime = (i: number) => {
  const m = i * 15;
  return `${String(Math.floor(m / 60)).padStart(2, '0')}:${String(m % 60).padStart(2, '0')}`;
};

const rankCache = new Map<string, StorageRankResponse>();
const detailCache = new Map<string, { ts: number; data: StorageDetailResponse }>();
const DETAIL_CACHE_FRESH_MS = 60_000;

function StorageDayChart({ detail, powerMw }: { detail: StorageDayDetail; powerMw: number }) {
  const [hover, setHover] = useState<number | null>(null);
  const values = [...detail.day_ahead, ...detail.real_time].filter((v): v is number => v != null);
  const loRaw = values.length ? Math.min(0, ...values) : 0;
  const hiRaw = values.length ? Math.max(...values) : 500;
  const pad = Math.max((hiRaw - loRaw) * 0.08, 10);
  const lo = Math.floor((loRaw - pad) / 50) * 50;
  const hi = Math.ceil((hiRaw + pad) / 50) * 50;
  const x = (i: number) => ((i + 0.5) / 96) * 100;
  const y = (v: number) => 100 - ((v - lo) / Math.max(hi - lo, 1)) * 100;
  const path = (arr: (number | null)[]) => {
    let d = '';
    let open = false;
    arr.forEach((v, i) => {
      if (v == null) {
        open = false;
        return;
      }
      d += `${open ? 'L' : 'M'}${x(i).toFixed(2)},${y(v).toFixed(2)} `;
      open = true;
    });
    return d.trim();
  };
  const peak = Math.max(powerMw * 0.25, 1e-6);
  const pick = (e: PointerEvent<HTMLDivElement>) => {
    const r = e.currentTarget.getBoundingClientRect();
    setHover(Math.min(95, Math.max(0, Math.floor(((e.clientX - r.left) / r.width) * 96))));
  };
  const events = { onPointerMove: pick, onPointerDown: pick, onPointerLeave: () => setHover(null) };
  const guide = hover != null && <span className="price-guide" style={{ left: `${x(hover)}%` }} />;

  return (
    <>
      <div className="price-legend">
        <span>
          <i style={{ background: '#165dff' }} />
          日前电价
        </span>
        {detail.real_time.some((v) => v != null) && (
          <span>
            <i style={{ background: '#ff7d00' }} />
            实时电价
          </span>
        )}
        <span>
          <i style={{ background: '#14c9c9' }} />
          充电功率
        </span>
        <span>
          <i style={{ background: '#f53f3f' }} />
          放电功率
        </span>
        <em>
          当日净收益 {money(detail.profit)} 元 · 等效循环 {detail.cycles.toFixed(2)} 次 · 放电 {detail.discharge_mwh.toFixed(1)} MWh
        </em>
      </div>

      <div className="vpp-chart">
        <div className="price-chart-y">
          {[hi, (hi + lo) / 2, lo].map((t) => (
            <span key={t} style={{ top: `${y(t)}%` }}>
              {t}
            </span>
          ))}
        </div>
        <div className="price-chart-plot vpp-prices" {...events}>
          <svg viewBox="0 0 100 100" preserveAspectRatio="none" role="img" aria-label="单日现货电价与充放电调度">
            {[hi, (hi + lo) / 2, lo].map((t) => (
              <path key={t} d={`M0 ${y(t)}H100`} className={t === 0 ? 'price-zero' : 'price-grid'} vectorEffect="non-scaling-stroke" />
            ))}
            <path d={path(detail.real_time)} stroke="#ff7d00" className="price-line" vectorEffect="non-scaling-stroke" />
            <path d={path(detail.day_ahead)} stroke="#165dff" className="price-line" vectorEffect="non-scaling-stroke" />
          </svg>
          {guide}
          {hover != null && (
            <div
              className="price-tip"
              style={{
                left: `${x(hover)}%`,
                transform: `translateX(${hover > 70 ? '-100%' : hover < 25 ? '0' : '-50%'})`,
              }}
            >
              <strong>
                {slotTime(hover)}–{slotTime(hover + 1)}
              </strong>
              <span>
                日前 {detail.day_ahead[hover]?.toFixed(1) ?? '—'} · 实时 {detail.real_time[hover]?.toFixed(1) ?? '—'} 元/MWh
              </span>
              <span>
                {detail.charge[hover] > 0
                  ? `充电 ${(detail.charge[hover] * 4).toFixed(2)} MW`
                  : detail.discharge[hover] > 0
                    ? `放电 ${(detail.discharge[hover] * 4).toFixed(2)} MW`
                    : '静默'}{' '}
                · SOC {(detail.soc[hover] * 100).toFixed(0)}%
              </span>
            </div>
          )}
        </div>

        <div className="vpp-axis-label">功率</div>
        <div className="price-chart-plot vpp-power" {...events}>
          <svg viewBox="0 0 100 100" preserveAspectRatio="none" role="img" aria-label="储能充放电功率">
            {detail.charge.map((c, i) =>
              c > 0 ? <rect key={`c${i}`} x={(i / 96) * 100} width={(100 / 96) * 0.85} y={50} height={(c / peak) * 50} fill="#14c9c9" /> : null,
            )}
            {detail.discharge.map((d, i) =>
              d > 0 ? (
                <rect key={`d${i}`} x={(i / 96) * 100} width={(100 / 96) * 0.85} y={50 - (d / peak) * 50} height={(d / peak) * 50} fill="#f53f3f" />
              ) : null,
            )}
            <path d="M0 50H100" className="price-zero" vectorEffect="non-scaling-stroke" />
          </svg>
          {guide}
        </div>

        <div className="vpp-axis-label">SOC</div>
        <div className="price-chart-plot vpp-soc" {...events}>
          <svg viewBox="0 0 100 100" preserveAspectRatio="none" role="img" aria-label="电池荷电状态曲线">
            <path d="M0 100H100" className="price-grid" vectorEffect="non-scaling-stroke" />
            <path
              d={`M0,95 ` + detail.soc.map((s, i) => `L${((i + 1) / 96) * 100},${(100 - s * 100).toFixed(2)}`).join(' ')}
              stroke="#165dff"
              className="price-line"
              vectorEffect="non-scaling-stroke"
            />
          </svg>
          {guide}
        </div>

        <div className="price-chart-x">
          {[0, 3, 6, 9, 12, 15, 18, 21, 24].map((h) => (
            <span key={h} className={h % 6 ? 'minor' : ''} style={{ left: `${(h / 24) * 100}%` }}>
              {String(h).padStart(2, '0')}:00
            </span>
          ))}
        </div>
      </div>
    </>
  );
}

function StorageDailyBars({
  daily,
  selectedDate,
  onSelectDate,
}: {
  daily: StorageDailyPoint[];
  selectedDate: string;
  onSelectDate: (d: string) => void;
}) {
  const [hover, setHover] = useState<number | null>(null);
  if (!daily.length) return null;
  const vals = daily.map((d) => d.profit);
  const rawLo = Math.min(0, ...vals);
  const rawHi = Math.max(10, ...vals);
  const span = Math.max(20, rawHi - rawLo);
  const lo = rawLo - span * 0.08;
  const hi = rawHi + span * 0.12;
  const y = (v: number) => 100 - ((v - lo) / (hi - lo)) * 100;
  const y0 = y(0);
  const n = daily.length;
  const pick = (e: PointerEvent<HTMLDivElement>) => {
    const r = e.currentTarget.getBoundingClientRect();
    setHover(Math.min(n - 1, Math.max(0, Math.floor(((e.clientX - r.left) / r.width) * n))));
  };
  const pt = hover != null ? daily[hover] : null;

  return (
    <div className="vpp-cum-wrap">
      <div className="price-legend">
        <span>
          <i style={{ background: '#165dff' }} />
          每日套利净收益（点击柱子切换下方 96 点调度图）
        </span>
        <em>共 {daily.length} 个完整交易日</em>
      </div>
      <div className="vpp-cumulative">
        <div className="price-chart-y">
          {[hi, 0, lo]
            .filter((v, i, a) => i === 0 || Math.abs(v - a[i - 1]) > span * 0.18)
            .map((t, idx) => (
              <span key={idx} style={{ top: `${y(t)}%` }}>
                {money(t)}
              </span>
            ))}
        </div>
        <div
          className="price-chart-plot"
          onPointerMove={pick}
          onPointerDown={pick}
          onPointerLeave={() => setHover(null)}
          onClick={() => {
            if (pt) onSelectDate(pt.date);
          }}
        >
          <svg viewBox="0 0 100 100" preserveAspectRatio="none" role="img" aria-label="单省逐日套利收益">
            <path d={`M0 ${y0}H100`} className="price-zero" vectorEffect="non-scaling-stroke" />
            {daily.map((d, i) => {
              const bx = ((i + 0.18) / n) * 100;
              const bw = (0.64 / n) * 100;
              const isSel = d.date === selectedDate;
              const isHov = i === hover;
              const top = d.profit >= 0 ? y(d.profit) : y0;
              const h = Math.max(1, Math.abs(y(d.profit) - y0));
              const fill = d.profit >= 0 ? (isSel || isHov ? '#0e42d2' : '#165dff') : '#f53f3f';
              return (
                <g key={d.date}>
                  {(isSel || isHov) && <rect x={(i / n) * 100} y={0} width={100 / n} height={100} fill="rgba(22,93,255,.08)" />}
                  <rect x={bx} y={top} width={bw} height={h} fill={fill} />
                </g>
              );
            })}
          </svg>
          {pt && hover != null && (
            <div
              className="price-tip"
              style={{
                left: `${((hover + 0.5) / n) * 100}%`,
                transform: `translateX(${hover > n * 0.65 ? '-100%' : hover < n * 0.25 ? '0' : '-50%'})`,
              }}
            >
              <strong>{pt.date}（点击查看 96 点调度）</strong>
              <span>套利净收益：{money(pt.profit)} 元（vs 固定午充晚放 {signedMoney(pt.profit - pt.tou_profit)}）</span>
              <span>
                日前峰谷差：{pt.spread.toFixed(1)} 元/MWh · 循环 {pt.cycles.toFixed(2)} 次
              </span>
            </div>
          )}
        </div>
        <div className="vpp-range">
          <span>{daily[0].date}</span>
          <span>共 {daily.length} 天</span>
          <span>{daily[daily.length - 1].date}</span>
        </div>
      </div>
    </div>
  );
}

export default function StorageRankPanel() {
  const [days, setDays] = useState(30);
  const [powerMw, setPowerMw] = useState(10);
  const [capacityMwh, setCapacityMwh] = useState(20);
  const [effPct, setEffPct] = useState(85);
  const [maxCycles, setMaxCycles] = useState(1);
  const [degradation, setDegradation] = useState(50);
  const [capex, setCapex] = useState(800);
  const [market, setMarket] = useState<'day_ahead' | 'real_time'>('day_ahead');
  const [viewMode, setViewMode] = useState<'table' | 'map'>('table');
  const [sortBy, setSortBy] = useState<'annual' | 'spread' | 'payback' | 'neg'>('annual');

  // 防抖后的请求参数，避免输入数字时频繁触发计算
  const [queryParams, setQueryParams] = useState(() => ({
    days: 30,
    powerMw: 10,
    capacityMwh: 20,
    effPct: 85,
    maxCycles: 1,
    degradation: 50,
    capex: 800,
    market: 'day_ahead' as 'day_ahead' | 'real_time',
  }));
  useEffect(() => {
    const timer = window.setTimeout(() => {
      setQueryParams({
        days,
        powerMw: Math.max(0.1, Math.min(1000, powerMw || 10)),
        capacityMwh: Math.max(0.1, Math.min(4000, capacityMwh || 20)),
        effPct: Math.max(50, Math.min(98, effPct || 85)),
        maxCycles: Math.max(0.2, Math.min(3, maxCycles || 1)),
        degradation: Math.max(0, Math.min(1000, degradation || 0)),
        capex: Math.max(100, Math.min(5000, capex || 800)),
        market,
      });
    }, 240);
    return () => window.clearTimeout(timer);
  }, [days, powerMw, capacityMwh, effPct, maxCycles, degradation, capex, market]);

  const qs = useMemo(() => {
    const p = new URLSearchParams({
      days: String(queryParams.days),
      power_mw: String(queryParams.powerMw),
      capacity_mwh: String(queryParams.capacityMwh),
      round_trip_eff: (queryParams.effPct / 100).toFixed(4),
      max_cycles: String(queryParams.maxCycles),
      degradation_cost: String(queryParams.degradation),
      capex_per_kwh: String(queryParams.capex),
      market: queryParams.market,
    });
    return p.toString();
  }, [queryParams]);

  const [data, setData] = useState<StorageRankResponse | null>(() => rankCache.get(qs) ?? null);
  const [loading, setLoading] = useState(() => !rankCache.has(qs));
  const [error, setError] = useState('');
  const [retryTick, setRetryTick] = useState(0);

  const [selectedCode, setSelectedCode] = useState<string>('');
  const [selectedDate, setSelectedDate] = useState<string>('');
  const [panelMode, setPanelMode] = useState<'history' | 'tomorrow'>('history');
  const [detail, setDetail] = useState<StorageDetailResponse | null>(null);
  const [detailLoading, setDetailLoading] = useState(false);
  const detailCardRef = useRef<HTMLElement>(null);

  useEffect(() => {
    const seedTopDetail = (res: StorageRankResponse) => {
      const top = res.top_detail;
      if (!top) return;
      const now = Date.now();
      const baseKey = `${qs}&area_code=${encodeURIComponent(top.area_code)}`;
      detailCache.set(baseKey, { ts: now, data: top });
      if (top.day_detail?.date) {
        detailCache.set(`${baseKey}&date=${top.day_detail.date}`, { ts: now, data: top });
      }
    };
    const cached = rankCache.get(qs);
    if (cached) {
      setData(cached);
      seedTopDetail(cached);
      setLoading(false);
    } else {
      setLoading(true);
    }
    setError('');
    const abort = new AbortController();
    fetchJson<StorageRankResponse>(`/api/price/storage-rank?${qs}&include_top_detail=1`, { signal: abort.signal, timeout: 30000 })
      .then((res) => {
        rankCache.set(qs, res);
        seedTopDetail(res);
        setData(res);
        setSelectedCode((prev) => {
          if (prev && res.items.some((i) => i.area_code === prev && i.status === 'ok')) return prev;
          return res.summary.top_area_code || res.items.find((i) => i.status === 'ok')?.area_code || '';
        });
      })
      .catch((e) => {
        if (!abort.signal.aborted) setError(e instanceof Error ? e.message : '29 省套利榜读取失败');
      })
      .finally(() => {
        if (!abort.signal.aborted) setLoading(false);
      });
    return () => abort.abort();
  }, [qs, retryTick]);

  useEffect(() => {
    if (!selectedCode) {
      setDetail(null);
      return;
    }
    const detailQs = `${qs}&area_code=${encodeURIComponent(selectedCode)}${selectedDate ? `&date=${selectedDate}` : ''}`;
    const cached = detailCache.get(detailQs);
    if (cached) {
      setDetail(cached.data);
      setDetailLoading(false);
      if (Date.now() - cached.ts < DETAIL_CACHE_FRESH_MS) {
        return;
      }
    } else {
      setDetailLoading(true);
    }
    const abort = new AbortController();
    fetchJson<StorageDetailResponse>(`/api/price/storage-detail?${detailQs}`, { signal: abort.signal, timeout: 20000 })
      .then((res) => {
        const now = Date.now();
        detailCache.set(detailQs, { ts: now, data: res });
        if (res.day_detail?.date) {
          detailCache.set(`${qs}&area_code=${encodeURIComponent(selectedCode)}&date=${res.day_detail.date}`, {
            ts: now,
            data: res,
          });
        }
        setDetail(res);
      })
      .catch(() => {})
      .finally(() => {
        if (!abort.signal.aborted) setDetailLoading(false);
      });
    return () => abort.abort();
  }, [selectedCode, selectedDate, qs]);

  const sortedItems = useMemo(() => {
    const list = [...(data?.items ?? [])];
    list.sort((a, b) => {
      if (a.status !== b.status) return a.status === 'ok' ? -1 : 1;
      if (sortBy === 'spread') return (b.avg_spread ?? -1e9) - (a.avg_spread ?? -1e9);
      if (sortBy === 'payback') return (a.payback_years ?? 1e9) - (b.payback_years ?? 1e9);
      if (sortBy === 'neg') return (b.negative_charge_share ?? 0) - (a.negative_charge_share ?? 0);
      return (b.annual_profit_per_mw ?? -1e18) - (a.annual_profit_per_mw ?? -1e18);
    });
    return list;
  }, [data, sortBy]);

  const topAnnual = useMemo(
    () => Math.max(1, ...sortedItems.map((i) => Math.max(0, i.annual_profit_per_mw ?? 0))),
    [sortedItems],
  );

  const mapValues = useMemo(() => {
    const map: Record<string, GridMapDatum> = {};
    for (const item of sortedItems) {
      if (item.status !== 'ok' || item.annual_profit_per_mw == null) continue;
      const existing = map[item.province_code];
      const valWan = item.annual_profit_per_mw / 10000;
      if (!existing || (existing.value ?? -1e9) < valWan) {
        map[item.province_code] = {
          value: valWan,
          displayValue: `${valWan.toFixed(1)} 万元/MW·年`,
          label: item.name,
          sub: `峰谷差 ${item.avg_spread?.toFixed(0) ?? '—'} 元/MWh · 纯现货回本 ${paybackText(item.payback_years)}`,
          areaCode: item.area_code,
        };
      }
    }
    return map;
  }, [sortedItems]);

  const selectProvince = (code: string, scroll = false) => {
    setSelectedCode(code);
    setSelectedDate('');
    if (scroll) {
      window.setTimeout(() => detailCardRef.current?.scrollIntoView({ behavior: 'smooth', block: 'nearest' }), 50);
    }
  };

  const exportCsv = () => {
    if (!sortedItems.length) return;
    const headers = [
      'rank',
      'area_code',
      'name',
      'valid_days',
      'avg_da_price_yuan_mwh',
      'avg_spread_yuan_mwh',
      'annual_profit_wan_per_mw',
      'window_net_profit_yuan',
      'vs_tou_gain_yuan',
      'rt_extra_potential_yuan',
      'avg_daily_cycles',
      'negative_charge_pct',
      'payback_years_spot_only',
    ];
    const rows = sortedItems.map((i, idx) =>
      [
        i.status === 'ok' ? idx + 1 : '',
        i.area_code,
        i.name,
        i.valid_days,
        i.avg_da_price ?? '',
        i.avg_spread ?? '',
        i.annual_profit_per_mw != null ? (i.annual_profit_per_mw / 10000).toFixed(2) : '',
        i.total_profit ?? '',
        i.vs_tou_gain ?? '',
        i.rt_extra_potential ?? '',
        i.avg_daily_cycles ?? '',
        (i.negative_charge_share * 100).toFixed(1),
        i.payback_years ?? '',
      ].join(','),
    );
    const blob = new Blob(['\uFEFF' + [headers.join(','), ...rows].join('\n')], { type: 'text/csv;charset=utf-8;' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = `qingchuan_29provinces_storage_${queryParams.powerMw}mw_${queryParams.capacityMwh}mwh_${queryParams.days || 'all'}d.csv`;
    a.click();
    URL.revokeObjectURL(url);
  };

  const selectedProvinceCode = sortedItems.find((i) => i.area_code === selectedCode)?.province_code;

  return (
    <div className="storage-rank-wrap">
      <section className="price-card vpp-demo-bar" aria-label="29省储能套利参数配置">
        <div className="vpp-demo-bar-head">
          <div className="vpp-demo-title">
            <span className="vpp-demo-badge">全国 29 省现货实测</span>
            <strong>独立储能现货套利测算器 &amp; 明日实战充放电计划</strong>
          </div>
          <div className="vpp-switch" role="tablist" aria-label="储能测算模式">
            <button type="button" role="tab" aria-selected={panelMode === 'history'} className={panelMode === 'history' ? 'active' : ''} onClick={() => setPanelMode('history')}>
              历史实盘套利榜
            </button>
            <button type="button" role="tab" aria-selected={panelMode === 'tomorrow'} className={panelMode === 'tomorrow' ? 'active' : ''} onClick={() => setPanelMode('tomorrow')}>
              明日预测实战计划（P10/P50/P90）
            </button>
          </div>
        </div>

        <div className="vpp-demo-controls">
          <div className="vpp-demo-group">
            <span className="vpp-demo-label">常用规模</span>
            <div className="vpp-switch">
              {PRESETS.map((p) => (
                <button
                  key={p.label}
                  type="button"
                  className={powerMw === p.power_mw && capacityMwh === p.capacity_mwh ? 'active' : ''}
                  onClick={() => {
                    setPowerMw(p.power_mw);
                    setCapacityMwh(p.capacity_mwh);
                  }}
                >
                  {p.label}
                </button>
              ))}
            </div>
          </div>

          {panelMode === 'history' && (
            <>
              <div className="vpp-demo-group">
                <span className="vpp-demo-label">统计窗口</span>
                <div className="vpp-switch">
                  {WINDOWS.map((w) => (
                    <button key={w.days} type="button" className={days === w.days ? 'active' : ''} onClick={() => setDays(w.days)}>
                      {w.label}
                    </button>
                  ))}
                </div>
              </div>

              <div className="vpp-demo-group">
                <span className="vpp-demo-label">结算基准</span>
                <div className="vpp-switch">
                  <button type="button" className={market === 'day_ahead' ? 'active' : ''} onClick={() => setMarket('day_ahead')}>
                    日前出清优化（可执行）
                  </button>
                  <button type="button" className={market === 'real_time' ? 'active' : ''} onClick={() => setMarket('real_time')}>
                    实时先知上限（波动空间）
                  </button>
                </div>
              </div>
            </>
          )}
        </div>

        <div className={`storage-param-grid ${panelMode === 'tomorrow' ? 'is-tomorrow' : ''}`}>
          <label>
            <span>功率 (MW)</span>
            <input type="number" min={0.1} max={1000} step={0.5} value={powerMw} onChange={(e) => setPowerMw(Number(e.target.value))} />
          </label>
          <label>
            <span>容量 (MWh)</span>
            <input type="number" min={0.1} max={4000} step={1} value={capacityMwh} onChange={(e) => setCapacityMwh(Number(e.target.value))} />
          </label>
          <label>
            <span>往返效率 (%)</span>
            <input type="number" min={50} max={98} step={1} value={effPct} onChange={(e) => setEffPct(Number(e.target.value))} />
          </label>
          {panelMode === 'history' && (
            <label>
              <span>日最大循环 (次)</span>
              <input type="number" min={0.5} max={3} step={0.5} value={maxCycles} onChange={(e) => setMaxCycles(Number(e.target.value))} />
            </label>
          )}
          <label>
            <span>度电损耗 (元/MWh)</span>
            <input type="number" min={0} max={500} step={10} value={degradation} onChange={(e) => setDegradation(Number(e.target.value))} />
          </label>
          {panelMode === 'history' && (
            <label>
              <span>EPC 造价 (元/kWh)</span>
              <input type="number" min={200} max={3000} step={50} value={capex} onChange={(e) => setCapex(Number(e.target.value))} />
            </label>
          )}
        </div>
      </section>

      {panelMode === 'tomorrow' ? (
        <PriceForecastPanel
          defaultAreaCode={selectedCode || '320000000000'}
          powerMw={queryParams.powerMw}
          capacityMwh={queryParams.capacityMwh}
          roundTripEff={queryParams.effPct / 100}
          degradationCost={queryParams.degradation}
        />
      ) : (
        <>
          {error && (
            <div className="price-error">
              <span>{error}</span>
              <button type="button" onClick={() => setRetryTick((t) => t + 1)}>
                重试
              </button>
            </div>
          )}

          {!data && loading ? (
            <div className="price-empty">正在求解全国 29 省储能现货套利最优策略…</div>
          ) : (
            data && (
          <div style={{ opacity: loading ? 0.65 : 1, transition: 'opacity .15s ease' }}>
            <dl className="price-stats vpp-stats vpp-hero-stats">
              <div>
                <dt>纯现货套利榜首</dt>
                <dd className="best">
                  {data.summary.top_area || '—'}
                  <small>{wanPerMw(data.summary.top_annual_profit_per_mw)} 万元/MW·年</small>
                </dd>
              </div>
              <div>
                <dt>全国均值年化收益</dt>
                <dd>
                  {wanPerMw(data.summary.avg_annual_profit_per_mw)}
                  <small>万元/MW·年（{data.params.duration_hours}h 储能）</small>
                </dd>
              </div>
              <div>
                <dt>榜首纯现货静态回本</dt>
                <dd>
                  {paybackText(data.summary.top_payback_years)}
                  <small>不含容量电价 · 投资 {money(queryParams.capacityMwh * 1000 * queryParams.capex)} 元</small>
                </dd>
              </div>
              <div>
                <dt>全国平均日前峰谷差</dt>
                <dd>
                  {data.summary.avg_spread != null ? data.summary.avg_spread.toFixed(1) : '—'}
                  <small>元/MWh</small>
                </dd>
              </div>
              <div>
                <dt>有效测算覆盖</dt>
                <dd className="text">
                  {data.summary.active_areas} / {data.summary.total_areas} 省
                  <small>
                    {data.window.first_date ? `${data.window.first_date} 至 ${data.window.last_date}` : '暂无曲线样本'}
                  </small>
                </dd>
              </div>
            </dl>

            <section className="price-card">
              <div className="price-section-head">
                <div>
                  <h2>全国 29 省独立储能现货套利收益榜</h2>
                  <p className="vpp-strategy-hint">
                    按 {queryParams.powerMw}MW / {queryParams.capacityMwh}MWh（{data.params.duration_hours}h，往返效率 {queryParams.effPct}%）实时测算 · 点击省份查看逐日曲线与 96 点调度
                  </p>
                </div>
                <div className="vpp-switch">
                  <button type="button" className={viewMode === 'table' ? 'active' : ''} onClick={() => setViewMode('table')}>
                    排行榜表格
                  </button>
                  <button type="button" className={viewMode === 'map' ? 'active' : ''} onClick={() => setViewMode('map')}>
                    全国地图分布
                  </button>
                  <button type="button" onClick={exportCsv}>
                    导出 CSV
                  </button>
                </div>
              </div>

              {viewMode === 'map' ? (
                <ChinaGridMap
                  title="各省独立储能纯现货年化套利收益分布（点击省份查看明细）"
                  unit="万元/MW·年"
                  palette="blue"
                  values={mapValues}
                  selectedProvinceCode={selectedProvinceCode}
                  onSelect={(areaCode) => selectProvince(areaCode, true)}
                />
              ) : (
                <>
                  <div className="vpp-range-bar" style={{ marginBottom: 12 }}>
                    <span className="vpp-range-label">排序维度</span>
                    <div className="vpp-switch">
                      {(
                        [
                          ['annual', '年化收益 / MW'],
                          ['spread', '日前峰谷价差'],
                          ['payback', '静态回本最快'],
                          ['neg', '负价充电占比'],
                        ] as const
                      ).map(([id, label]) => (
                        <button key={id} type="button" className={sortBy === id ? 'active' : ''} onClick={() => setSortBy(id)}>
                          {label}
                        </button>
                      ))}
                    </div>
                    {loading && <span className="vpp-computing-tip">重算中…</span>}
                  </div>

                  <div className="price-table-wrap">
                    <table className="price-table vpp-table storage-rank-table">
                      <thead>
                        <tr>
                          <th>#</th>
                          <th>省份 / 电网</th>
                          <th>样本天</th>
                          <th>日前峰谷差</th>
                          <th className="bar-col">年化净收益（万/MW·年）</th>
                          <th>窗口净收益</th>
                          <th title="对比固定午充晚放（无算法）的净收益差额">较午充晚放</th>
                          <th title="实时先知上限相对日前最优的额外空间">实时波动潜力</th>
                          <th>日均循环</th>
                          <th>负价充电</th>
                          <th>纯现货回本</th>
                        </tr>
                      </thead>
                      <tbody>
                        {sortedItems.map((item, idx) => {
                          const ok = item.status === 'ok';
                          const selected = ok && item.area_code === selectedCode;
                          const pct = ok ? Math.max(3, Math.min(100, (Math.max(0, item.annual_profit_per_mw ?? 0) / topAnnual) * 100)) : 0;
                          return (
                            <tr
                              key={item.area_code}
                              className={`${selected ? 'selected' : ''} ${ok ? 'storage-row-click' : 'storage-row-muted'}`}
                              onClick={() => {
                                if (ok) selectProvince(item.area_code, true);
                              }}
                            >
                              <td>{ok ? idx + 1 : '—'}</td>
                              <td>
                                {ok ? (
                                  <button type="button" onClick={() => selectProvince(item.area_code, true)}>
                                    {item.name}
                                  </button>
                                ) : (
                                  <span>{item.name}</span>
                                )}
                              </td>
                              <td>{ok ? `${item.valid_days} 天` : '暂无曲线'}</td>
                              <td>{item.avg_spread != null ? `${item.avg_spread.toFixed(1)}` : '—'}</td>
                              <td className="bar-col">
                                {ok ? (
                                  <div>
                                    <span className="price-bar">
                                      <i className={(item.annual_profit_per_mw ?? 0) < 0 ? 'negative' : ''} style={{ width: `${pct}%` }} />
                                    </span>
                                    <b>{wanPerMw(item.annual_profit_per_mw)}</b>
                                  </div>
                                ) : (
                                  '—'
                                )}
                              </td>
                              <td className={(item.total_profit ?? 0) < 0 ? 'negative' : ''}>{money(item.total_profit)}</td>
                              <td className={(item.vs_tou_gain ?? 0) >= 0 ? 'best' : 'negative'}>{signedMoney(item.vs_tou_gain)}</td>
                              <td>{item.rt_extra_potential != null ? signedMoney(item.rt_extra_potential) : '—'}</td>
                              <td>{item.avg_daily_cycles != null ? `${item.avg_daily_cycles.toFixed(2)} 次` : '—'}</td>
                              <td>{ok ? `${(item.negative_charge_share * 100).toFixed(0)}%` : '—'}</td>
                              <td>{ok ? paybackText(item.payback_years) : '—'}</td>
                            </tr>
                          );
                        })}
                      </tbody>
                    </table>
                  </div>
                </>
              )}
            </section>

            {selectedCode && (
              <section className="price-card" ref={detailCardRef}>
                <div className="price-section-head">
                  <div>
                    <h2>
                      {detail?.name || '单省'} 储能套利拆解
                      {detail?.day_detail ? ` · ${detail.day_detail.date}` : ''}
                    </h2>
                    <p className="vpp-strategy-hint">
                      对比「固定午充晚放」与「日前最优套利」逐日收益表现，点击下方柱状图任意交易日查看 96 点充放电与 SOC 调度曲线
                    </p>
                  </div>
                  {detail?.daily && detail.daily.length > 0 && (
                    <div className="vpp-switch">
                      <CustomSelect
                        size="sm"
                        searchable
                        searchPlaceholder="搜索日期…"
                        ariaLabel="选择单日调度日期"
                        align="right"
                        menuMinWidth={210}
                        value={detail.day_detail?.date || ''}
                        onChange={setSelectedDate}
                        options={[...detail.daily].reverse().map((d) => ({
                          value: d.date,
                          label: d.date,
                          meta: `${money(d.profit)} 元`,
                        }))}
                      />
                    </div>
                  )}
                </div>

                {detailLoading && !detail ? (
                  <div className="price-chart-empty">正在求解单省逐日调度明细…</div>
                ) : detail ? (
                  <>
                    <div className="vpp-benchmark">
                      <div>
                        <span>1. 固定午充晚放（无算法基线）</span>
                        <strong className={(detail.summary.tou_total_profit ?? 0) < 0 ? 'negative' : ''}>
                          {money(detail.summary.tou_total_profit)} 元
                        </strong>
                        <small>同 {detail.summary.valid_days} 天窗口累计净收益</small>
                      </div>
                      <div>
                        <span>2. 日前出清最优套利（可执行）</span>
                        <strong className="best">{money(detail.summary.total_profit)} 元</strong>
                        <small>
                          {detail.summary.vs_tou_gain == null
                            ? '较午充晚放 —'
                            : Math.abs(detail.summary.vs_tou_gain) < 0.5
                            ? '与午充晚放持平'
                            : `较午充晚放${detail.summary.vs_tou_gain > 0 ? '多赚' : '少赚'} ${money(Math.abs(detail.summary.vs_tou_gain))} 元`}{' '}
                          · 年化 {wanPerMw(detail.summary.annual_profit_per_mw)} 万/MW
                        </small>
                      </div>
                      <div>
                        <span>3. 实时市场事后先知上限</span>
                        <strong>{detail.summary.rt_oracle_total_profit != null ? `${money(detail.summary.rt_oracle_total_profit)} 元` : '暂无完整实时曲线'}</strong>
                        <small>
                          {detail.summary.rt_extra_potential != null
                            ? `实时波动额外空间 ${signedMoney(detail.summary.rt_extra_potential)} 元（${detail.summary.rt_days} 天完整实时价）`
                            : '该省近窗口暂无 96 点完整实时价'}
                        </small>
                      </div>
                    </div>

                    <StorageDailyBars
                      daily={detail.daily}
                      selectedDate={detail.day_detail?.date || ''}
                      onSelectDate={setSelectedDate}
                    />

                    {detail.day_detail && (
                      <div style={{ marginTop: 18 }}>
                        <StorageDayChart detail={detail.day_detail} powerMw={queryParams.powerMw} />
                      </div>
                    )}
                  </>
                ) : (
                  <div className="price-chart-empty">暂无该省分时电价明细</div>
                )}
              </section>
            )}

            <p className="price-source">
              测算口径：纯电能量现货套利（已扣往返效率损与电池度电损耗；静态回本按年化毛现金流扣 2% 年运维费估算，暂未计入各省容量电价、辅助服务及过网费政策）。各省 24 点/5 分钟原始曲线已按时长加权统一对齐为 96 点。数据仅供参考，不构成投资建议。
            </p>
          </div>
        )
      )}
        </>
      )}
    </div>
  );
}

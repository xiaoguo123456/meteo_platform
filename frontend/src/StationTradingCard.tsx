import { useEffect, useMemo, useState } from 'react';
import type { PointerEvent } from 'react';
import { fetchJson } from './net';

type TradingHour = {
  hour: number;
  time: string;
  p10_mw: number | null;
  p50_mw: number | null;
  p90_mw: number | null;
  spread_mw: number;
  models: Record<string, number | null>;
  price_da: number | null;
  price_rt: number | null;
  price_p10: number | null;
  price_p90: number | null;
  neg_prob_pct: number | null;
  is_negative: boolean;
};

type StationTradingResponse = {
  station: {
    id: string;
    name: string;
    short_name: string;
    province: string;
    city: string;
    type: 'wind' | 'solar';
    capacity_mw: number;
  };
  date: string;
  models_available: string[];
  divergence: {
    max_hour: number;
    max_time: string;
    max_spread_mw: number;
    max_spread_pct: number;
  };
  market: {
    status: 'ok' | 'unavailable' | 'unmapped';
    area_code: string | null;
    area_name: string | null;
    source: 'actual' | 'forecast' | null;
    source_label: string | null;
  };
  revenue: {
    energy_mwh: number;
    revenue_yuan: number;
    revenue_wan: number;
    revenue_p10_wan: number | null;
    revenue_p90_wan: number | null;
    weighted_price: number | null;
    market_avg_price: number;
    capture_rate_pct: number | null;
    negative_hours: number;
    negative_risk_hours: number;
    negative_energy_mwh: number;
    avoidable_loss_yuan: number;
    avoidable_loss_wan: number;
    negative_windows: string[];
    peak_revenue_hour: number | null;
  } | null;
  hourly: TradingHour[];
};

const MODEL_META: readonly [string, string, string][] = [
  ['ifs', 'IFS', '#165dff'],
  ['aifs', 'AIFS', '#722ed1'],
  ['gfs', 'GFS', '#0fc6c2'],
  ['grapes', 'GRAPES', '#00b42a'],
];

const tradingCache = new Map<string, StationTradingResponse>();

function buildPath(values: (number | null)[], xOf: (i: number) => number, yOf: (v: number) => number): string {
  let d = '';
  let started = false;
  values.forEach((v, idx) => {
    if (v == null || !Number.isFinite(v)) {
      started = false;
      return;
    }
    d += `${started ? 'L' : 'M'}${xOf(idx).toFixed(2)},${yOf(v).toFixed(2)} `;
    started = true;
  });
  return d.trim();
}

export default function StationTradingCard({
  stationId,
  date,
}: {
  stationId: string;
  date: string;
}) {
  const reqKey = `${stationId}|${date}`;
  const [data, setData] = useState<StationTradingResponse | null>(() => tradingCache.get(reqKey) ?? null);
  const [loading, setLoading] = useState(() => !tradingCache.has(reqKey));
  const [error, setError] = useState('');
  const [showPrice, setShowPrice] = useState(true);
  const [hover, setHover] = useState<number | null>(null);
  const [retry, setRetry] = useState(0);

  useEffect(() => {
    if (!stationId || !date) return;
    const abort = new AbortController();
    const cached = tradingCache.get(reqKey);
    if (cached) {
      setData(cached);
      setLoading(false);
    } else {
      setLoading(true);
    }
    setError('');
    setHover(null);
    fetchJson<StationTradingResponse>(
      `/api/site-forecast/trading?station_id=${encodeURIComponent(stationId)}&date=${encodeURIComponent(date)}`,
      { signal: abort.signal, timeout: 25000, retries: 1 },
    )
      .then((res) => {
        if (abort.signal.aborted) return;
        if (tradingCache.size >= 64) tradingCache.clear();
        tradingCache.set(reqKey, res);
        setData(res);
      })
      .catch((e) => {
        if (!abort.signal.aborted) setError(e instanceof Error ? e.message : '四模型联动读取失败');
      })
      .finally(() => {
        if (!abort.signal.aborted) setLoading(false);
      });
    return () => abort.abort();
  }, [reqKey, stationId, date, retry]);

  const hours = data?.hourly ?? [];
  const hasPrice = Boolean(data?.market.status === 'ok' && hours.some((h) => h.price_da != null));
  const priceVisible = showPrice && hasPrice;

  const powerMax = useMemo(() => {
    const vals = hours.flatMap((h) => [
      h.p90_mw ?? 0,
      ...Object.values(h.models).map((v) => v ?? 0),
    ]);
    const mx = Math.max(0.5, ...vals);
    return mx * 1.1;
  }, [hours]);

  const priceRange = useMemo(() => {
    if (!priceVisible) return { lo: 0, hi: 500 };
    const vals = hours.map((h) => h.price_da).filter((v): v is number => v != null);
    if (!vals.length) return { lo: 0, hi: 500 };
    const loRaw = Math.min(0, ...vals);
    const hiRaw = Math.max(100, ...vals);
    const pad = Math.max((hiRaw - loRaw) * 0.12, 20);
    return { lo: Math.floor((loRaw - pad) / 50) * 50, hi: Math.ceil((hiRaw + pad) / 50) * 50 };
  }, [hours, priceVisible]);

  const xOf = (h: number) => ((h + 0.5) / 24) * 100;
  const yPower = (mw: number) => 92 - (Math.max(0, mw) / Math.max(powerMax, 0.1)) * 80;
  const yPrice = (pr: number) => {
    const span = Math.max(priceRange.hi - priceRange.lo, 1);
    return 92 - ((pr - priceRange.lo) / span) * 80;
  };

  const bandPath = useMemo(() => {
    const valid = hours.filter((h) => h.p10_mw != null && h.p90_mw != null);
    if (valid.length < 2) return '';
    const upper = valid.map((h, i) => `${i === 0 ? 'M' : 'L'}${xOf(h.hour).toFixed(2)},${yPower(h.p90_mw!).toFixed(2)}`).join(' ');
    const lower = [...valid].reverse().map((h) => `L${xOf(h.hour).toFixed(2)},${yPower(h.p10_mw!).toFixed(2)}`).join(' ');
    return `${upper} ${lower} Z`;
  }, [hours, powerMax]);

  const p50Path = useMemo(() => buildPath(hours.map((h) => h.p50_mw), xOf, yPower), [hours, powerMax]);
  const pricePath = useMemo(
    () => (priceVisible ? buildPath(hours.map((h) => h.price_da), xOf, yPrice) : ''),
    [hours, priceVisible, priceRange],
  );
  const modelPaths = useMemo(
    () =>
      MODEL_META.filter(([id]) => data?.models_available.includes(id)).map(([id, label, color]) => ({
        id,
        label,
        color,
        path: buildPath(hours.map((h) => h.models[id] ?? null), xOf, yPower),
      })),
    [data?.models_available, hours, powerMax],
  );

  const onMove = (e: PointerEvent<HTMLDivElement>) => {
    const rect = e.currentTarget.getBoundingClientRect();
    const idx = Math.min(23, Math.max(0, Math.floor(((e.clientX - rect.left) / rect.width) * 24)));
    setHover(idx);
  };

  const active = hover != null ? hours[hover] ?? null : null;
  const rev = data?.revenue ?? null;
  const p50TotalMwh = useMemo(
    () => hours.reduce((acc, h) => acc + (h.p50_mw ?? 0), 0),
    [hours],
  );
  const exportUrl = `/api/site-forecast/export-96?station_id=${encodeURIComponent(stationId)}&date=${encodeURIComponent(date)}`;

  return (
    <article className="station-card station-trading-card">
      <div className="station-card-head">
        <div className="st-head-left">
          <span className="station-card-kicker">MULTI-MODEL &amp; SPOT PRICE</span>
          <div className="st-title-row">
            <h2>四模型融合与本省电价联动</h2>
            {data?.market.area_name && (
              <span className={`st-market-badge ${data.market.source ?? 'muted'}`}>
                {data.market.area_name}
                {data.market.source_label ? ` · ${data.market.source_label}` : ' · 暂无该日电价'}
              </span>
            )}
            {data && data.market.status === 'unmapped' && (
              <span className="st-market-badge muted">暂未接入现货区</span>
            )}
          </div>
        </div>
        <div className="st-head-actions">
          {hasPrice && (
            <button
              type="button"
              className={`st-toggle-btn${showPrice ? ' active' : ''}`}
              aria-pressed={showPrice}
              onClick={() => setShowPrice((v) => !v)}
            >
              叠加电价
            </button>
          )}
          <a className="st-export-btn" href={exportUrl} download>
            导出 96 点 CSV
          </a>
        </div>
      </div>

      {error && (
        <div className="st-status error">
          <span>{error}</span>
          <button type="button" onClick={() => setRetry((v) => v + 1)}>重试</button>
        </div>
      )}
      {!error && loading && !data && <div className="st-status">正在融合四套数值模式与本省电价…</div>}

      {data && (
        <>
          {rev ? (
            <div className="st-kpi-grid">
              <div>
                <span>融合发电量</span>
                <strong>{rev.energy_mwh.toFixed(1)} <small>MWh</small></strong>
                <em>最大分歧 {data.divergence.max_time} ({data.divergence.max_spread_mw.toFixed(1)} MW)</em>
              </div>
              <div>
                <span>预计现货电费</span>
                <strong>{rev.revenue_wan.toFixed(2)} <small>万元</small></strong>
                <em>
                  {rev.revenue_p10_wan != null && rev.revenue_p90_wan != null
                    ? `区间 ${rev.revenue_p10_wan.toFixed(2)}–${rev.revenue_p90_wan.toFixed(2)} 万`
                    : `加权 ${rev.weighted_price != null ? rev.weighted_price.toFixed(1) : '—'} 元/MWh`}
                </em>
              </div>
              <div>
                <span>场站捕价率</span>
                <strong className={rev.capture_rate_pct != null && rev.capture_rate_pct < 80 ? 'warn' : ''}>
                  {rev.capture_rate_pct != null ? `${rev.capture_rate_pct.toFixed(1)}%` : '—'}
                </strong>
                <em>市场均价 {rev.market_avg_price.toFixed(1)} 元/MWh</em>
              </div>
              <div>
                <span>负价止损测算</span>
                {rev.negative_hours > 0 ? (
                  <>
                    <strong className="neg">可止损 {rev.avoidable_loss_wan.toFixed(2)} <small>万</small></strong>
                    <em>{rev.negative_windows.join(' / ')} · {rev.negative_energy_mwh.toFixed(0)} MWh</em>
                  </>
                ) : rev.negative_risk_hours > 0 ? (
                  <>
                    <strong className="warn">风险 {rev.negative_risk_hours} <small>小时</small></strong>
                    <em>{rev.negative_windows.join(' / ')}</em>
                  </>
                ) : (
                  <>
                    <strong>0 <small>小时</small></strong>
                    <em>当日无负电价</em>
                  </>
                )}
              </div>
            </div>
          ) : (
            <div className="st-kpi-grid compact">
              <div>
                <span>融合发电量 (P50)</span>
                <strong>{p50TotalMwh.toFixed(1)} <small>MWh</small></strong>
                <em>{data.date} · {data.models_available.length} 模式融合</em>
              </div>
              <div>
                <span>最大四模型分歧</span>
                <strong>{data.divergence.max_spread_mw.toFixed(1)} <small>MW</small></strong>
                <em>{data.divergence.max_time} · 占装机 {data.divergence.max_spread_pct.toFixed(0)}%</em>
              </div>
            </div>
          )}

          <div className="st-chart-bar">
            <div className="st-legend">
              <span><i style={{ background: '#165dff' }} />融合 P50</span>
              {modelPaths.map((m) => (
                <span key={m.id}><i className="dashed" style={{ background: m.color }} />{m.label}</span>
              ))}
              {priceVisible && <span><i style={{ background: '#ff7d00' }} />本省电价</span>}
            </div>
            {active && (
              <div className="st-readout">
                <b>{active.time}</b>
                <span>P50 <b>{active.p50_mw != null ? `${active.p50_mw.toFixed(1)} MW` : '—'}</b></span>
                <span>分歧 {active.spread_mw.toFixed(1)} MW</span>
                {priceVisible && active.price_da != null && (
                  <span className={active.is_negative ? 'neg' : ''}>
                    电价 <b>{active.price_da.toFixed(1)}</b> 元/MWh
                  </span>
                )}
              </div>
            )}
          </div>

          <div className={`st-chart-shell${priceVisible ? '' : ' no-price'}`}>
            <div className="st-y-axis left">
              <span>{powerMax.toFixed(0)}</span>
              <span>{(powerMax / 2).toFixed(0)}</span>
              <span>0 MW</span>
            </div>
            <div
              className="st-svg-wrap"
              onPointerMove={onMove}
              onPointerDown={onMove}
              onPointerLeave={() => setHover(null)}
            >
              <svg viewBox="0 0 100 100" preserveAspectRatio="none" aria-label="四模型融合功率与本省电价">
                {priceVisible && hours.map((h) => {
                  const negHighlight = h.is_negative || (h.neg_prob_pct != null && h.neg_prob_pct >= 30);
                  if (!negHighlight) return null;
                  return (
                    <rect
                      key={`neg-${h.hour}`}
                      x={(h.hour / 24) * 100}
                      y={10}
                      width={100 / 24}
                      height={82}
                      fill={h.is_negative ? 'rgba(245, 63, 63, 0.13)' : 'rgba(255, 125, 0, 0.10)'}
                    />
                  );
                })}
                <path d="M0 92H100" stroke="#e5e6eb" vectorEffect="non-scaling-stroke" />
                <path d="M0 52H100M0 12H100" stroke="#f2f3f5" strokeDasharray="2 3" vectorEffect="non-scaling-stroke" />
                {priceVisible && priceRange.lo < 0 && priceRange.hi > 0 && (
                  <line
                    x1={0}
                    x2={100}
                    y1={yPrice(0)}
                    y2={yPrice(0)}
                    stroke="rgba(245, 63, 63, 0.45)"
                    strokeWidth={0.7}
                    strokeDasharray="2 2"
                    vectorEffect="non-scaling-stroke"
                  />
                )}
                {bandPath && <path d={bandPath} fill="rgba(22, 93, 255, 0.12)" />}
                {modelPaths.map((m) => (
                  <path
                    key={m.id}
                    d={m.path}
                    fill="none"
                    stroke={m.color}
                    strokeOpacity={0.55}
                    strokeWidth={1.1}
                    strokeDasharray="2.5 2"
                    vectorEffect="non-scaling-stroke"
                  />
                ))}
                {p50Path && (
                  <path d={p50Path} fill="none" stroke="#165dff" strokeWidth={2.2} vectorEffect="non-scaling-stroke" />
                )}
                {pricePath && (
                  <path d={pricePath} fill="none" stroke="#ff7d00" strokeWidth={1.9} vectorEffect="non-scaling-stroke" />
                )}
              </svg>
              {hover != null && <span className="station-chart-guide" style={{ left: `${xOf(hover)}%` }} />}
            </div>
            {priceVisible && (
              <div className="st-y-axis right">
                <span>{priceRange.hi}</span>
                <span>{Math.round((priceRange.hi + priceRange.lo) / 2)}</span>
                <span>{priceRange.lo} 元</span>
              </div>
            )}
          </div>
          <div className={`st-x-axis${priceVisible ? '' : ' no-price'}`}>
            {[0, 4, 8, 12, 16, 20, 24].map((h) => (
              <span key={h}>{String(h).padStart(2, '0')}:00</span>
            ))}
          </div>
        </>
      )}
    </article>
  );
}

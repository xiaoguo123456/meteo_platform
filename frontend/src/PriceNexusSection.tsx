import { useEffect, useMemo, useState } from 'react';
import type { PointerEvent } from 'react';
import ChinaGridMap, { type GridMapDatum } from './ChinaGridMap';
import { fetchJson } from './net';

export type PriceSlot = { start: number; end: number; label: string; day_ahead: number | null; real_time: number | null };
export type PriceProvince = {
  area_code: string;
  name: string;
  basis: 'end' | 'start';
  points: number;
  resolution: number[];
  fetched_at: string;
  slots: PriceSlot[];
};

type NexusHour = {
  hour: number;
  time: string;
  wind_mw: number;
  solar_mw: number;
  total_mw: number;
  renewable_cf: number;
  wind_speed_100m: number | null;
  ghi: number | null;
  cloud_cover: number | null;
  temperature: number | null;
};

type NexusResponse = {
  area_code: string;
  name: string;
  date: string;
  model: string;
  weather_status: 'ok' | 'unavailable';
  weather_error: string;
  grid: {
    province: string;
    load_city: string;
    station_count: number;
    wind_capacity_mw: number;
    solar_capacity_mw: number;
    total_capacity_mw: number;
  };
  price_slots: PriceSlot[];
  hourly: NexusHour[];
  correlation_power_price: number | null;
  insights: string[];
};

type RadarItem = {
  area_code: string;
  province_code: string;
  name: string;
  load_city: string;
  valley_risk: 'high' | 'medium' | 'low';
  valley_score: number;
  peak_risk: 'high' | 'medium' | 'low';
  peak_score: number;
  midday_cf: number;
  evening_drop_cf: number;
  midday_ghi: number;
  temp_min: number | null;
  temp_max: number | null;
  hist_neg_days: number;
  hist_avg_spread: number | null;
  reason: string;
};

type RadarResponse = {
  target_date: string;
  model: string;
  generated_at: string;
  high_valley_count: number;
  high_peak_count: number;
  items: RadarItem[];
};

type CompareSeries = {
  area_code: string;
  name: string;
  day_ahead: (number | null)[];
  real_time: (number | null)[];
  stats: {
    da_avg: number | null;
    rt_avg: number | null;
    da_max: number | null;
    da_min: number | null;
    spread: number | null;
    neg_hours: number;
  };
};

type CompareResponse = {
  date: string;
  series: CompareSeries[];
  max_inter_province_spread: number | null;
  max_inter_province_time: string | null;
};

const COMPARE_COLORS = ['#165dff', '#ff7d00', '#00b42a', '#722ed1', '#f53f3f', '#14c9c9'];
const MODELS = [
  ['ifs', 'ECMWF IFS'],
  ['aifs', 'ECMWF AIFS'],
  ['gfs', 'NOAA GFS'],
  ['grapes', 'CMA GRAPES'],
] as const;

const nexusCache = new Map<string, NexusResponse>();
let radarCache: RadarResponse | null = null;

function fmtPrice(v: number | null | undefined) {
  return v == null ? '—' : v.toFixed(1);
}

function niceTicks(lo: number, hi: number, count = 4) {
  if (hi - lo < 1e-6) hi = lo + 100;
  const raw = (hi - lo) / count;
  const unit = 10 ** Math.floor(Math.log10(Math.max(raw, 1e-6)));
  const step = [1, 2, 2.5, 5, 10].map((m) => m * unit).find((s) => s >= raw) ?? unit * 10;
  const ticks: number[] = [];
  for (let v = Math.floor(lo / step) * step; ; v += step) {
    ticks.push(Math.round(v * 100) / 100);
    if (v >= hi - step * 0.001) break;
  }
  return ticks;
}

export function NexusTracks({
  province,
  date,
  hoverMinute,
  onHoverMinute,
}: {
  province: PriceProvince;
  date: string;
  hoverMinute: number | null;
  onHoverMinute: (minute: number | null) => void;
}) {
  const [model, setModel] = useState<'ifs' | 'aifs' | 'gfs' | 'grapes'>('ifs');
  const key = `${province.area_code}|${date}|${model}`;
  const [data, setData] = useState<NexusResponse | null>(() => nexusCache.get(key) ?? null);
  const [loading, setLoading] = useState(() => !nexusCache.has(key));
  const [error, setError] = useState('');

  useEffect(() => {
    const cached = nexusCache.get(key);
    if (cached) {
      setData(cached);
      setLoading(false);
    } else {
      setLoading(true);
    }
    setError('');
    const abort = new AbortController();
    fetchJson<NexusResponse>(
      `/api/price/nexus?area_code=${encodeURIComponent(province.area_code)}&date=${encodeURIComponent(date)}&model=${model}`,
      { signal: abort.signal, timeout: 25000, retries: 1 },
    )
      .then((res) => {
        nexusCache.set(key, res);
        setData(res);
      })
      .catch((e) => {
        if (!abort.signal.aborted) setError(e instanceof Error ? e.message : '气象与出力联动数据暂不可用');
      })
      .finally(() => {
        if (!abort.signal.aborted) setLoading(false);
      });
    return () => abort.abort();
  }, [key, province.area_code, date, model]);

  const hourly = data?.hourly ?? [];
  const xHour = (h: number) => ((h + 0.5) / 24) * 100;
  const hoverPct = hoverMinute != null ? Math.max(0, Math.min(100, (hoverMinute / 1440) * 100)) : null;
  const hoveredHourIdx = hoverMinute != null ? Math.min(23, Math.max(0, Math.floor(hoverMinute / 60))) : null;
  const hoveredHour = hoveredHourIdx != null ? hourly[hoveredHourIdx] ?? null : null;

  const hoveredPriceSlot = useMemo(() => {
    if (hoverMinute == null || !province.slots.length) return null;
    let best = province.slots[0];
    for (const s of province.slots) {
      if (Math.abs(s.end - hoverMinute) < Math.abs(best.end - hoverMinute)) best = s;
    }
    return best;
  }, [hoverMinute, province.slots]);

  const pickMinute = (e: PointerEvent<HTMLDivElement>) => {
    const r = e.currentTarget.getBoundingClientRect();
    const m = Math.max(0, Math.min(1440, ((e.clientX - r.left) / r.width) * 1440));
    onHoverMinute(m);
  };
  const trackEvents = { onPointerMove: pickMinute, onPointerDown: pickMinute, onPointerLeave: () => onHoverMinute(null) };

  const powerMax = useMemo(() => {
    const m = Math.max(10, ...hourly.map((h) => h.total_mw));
    return Math.ceil(m / 100) * 100;
  }, [hourly]);

  const windArea = useMemo(() => {
    if (!hourly.length) return '';
    const top = hourly.map((h, i) => `${i ? 'L' : 'M'}${xHour(h.hour).toFixed(2)},${(100 - (h.wind_mw / powerMax) * 100).toFixed(2)}`).join(' ');
    return `${top} L${xHour(hourly[hourly.length - 1].hour).toFixed(2)},100 L${xHour(hourly[0].hour).toFixed(2)},100 Z`;
  }, [hourly, powerMax]);

  const totalArea = useMemo(() => {
    if (!hourly.length) return '';
    const upper = hourly.map((h, i) => `${i ? 'L' : 'M'}${xHour(h.hour).toFixed(2)},${(100 - (h.total_mw / powerMax) * 100).toFixed(2)}`).join(' ');
    const lower = [...hourly].reverse().map((h) => `L${xHour(h.hour).toFixed(2)},${(100 - (h.wind_mw / powerMax) * 100).toFixed(2)}`).join(' ');
    return `${upper} ${lower} Z`;
  }, [hourly, powerMax]);

  const totalLine = useMemo(
    () => hourly.map((h, i) => `${i ? 'L' : 'M'}${xHour(h.hour).toFixed(2)},${(100 - (h.total_mw / powerMax) * 100).toFixed(2)}`).join(' '),
    [hourly, powerMax],
  );

  // 轨 3：各气象要素各自归一化至 0–100 纵轴，悬浮实时读取真实物理量
  const meteoPath = (extractor: (h: NexusHour) => number | null, floorZero = false) => {
    const vals = hourly.map(extractor).filter((v): v is number => v != null);
    if (!vals.length) return '';
    const lo = floorZero ? 0 : Math.min(...vals);
    const hi = Math.max(lo + 1, ...vals);
    let d = '';
    let open = false;
    hourly.forEach((h) => {
      const v = extractor(h);
      if (v == null) {
        open = false;
        return;
      }
      const y = 92 - ((v - lo) / (hi - lo)) * 84;
      d += `${open ? 'L' : 'M'}${xHour(h.hour).toFixed(2)},${y.toFixed(2)} `;
      open = true;
    });
    return d.trim();
  };

  const tempRange = useMemo(() => {
    const ts = hourly.map((h) => h.temperature).filter((v): v is number => v != null);
    return ts.length ? { min: Math.min(...ts), max: Math.max(...ts) } : null;
  }, [hourly]);
  const windMax = useMemo(() => {
    const ws = hourly.map((h) => h.wind_speed_100m).filter((v): v is number => v != null);
    return ws.length ? Math.max(...ws) : null;
  }, [hourly]);
  const ghiMax = useMemo(() => {
    const gs = hourly.map((h) => h.ghi).filter((v): v is number => v != null);
    return gs.length ? Math.max(...gs) : null;
  }, [hourly]);

  return (
    <div className="nexus-wrap">
      <div className="nexus-head">
        <div className="nexus-title-row">
          <h3>同轴联动 · 省域风光出力与气象驱动</h3>
          {data?.grid && (
            <span className="nexus-meta-chip">
              {data.grid.station_count.toLocaleString('zh-CN')} 场站 · 风电 {(data.grid.wind_capacity_mw / 1000).toFixed(1)} GW + 光伏{' '}
              {(data.grid.solar_capacity_mw / 1000).toFixed(1)} GW · 负荷中心：{data.grid.load_city}
            </span>
          )}
          {data?.correlation_power_price != null && (
            <span className={`nexus-corr-badge ${data.correlation_power_price <= -0.4 ? 'neg' : ''}`}>
              出力×电价相关性 r = {data.correlation_power_price >= 0 ? '+' : ''}
              {data.correlation_power_price.toFixed(2)}
            </span>
          )}
        </div>
        <div className="nexus-model-tabs" role="group" aria-label="联动气象模型">
          {MODELS.map(([id, label]) => (
            <button key={id} type="button" className={model === id ? 'active' : ''} onClick={() => setModel(id)}>
              {label}
            </button>
          ))}
        </div>
      </div>

      {/* 三轨实时同步读数条 */}
      {hoverMinute != null && (hoveredPriceSlot || hoveredHour) && (
        <div className="nexus-sync-bar" role="status">
          <strong>
            {hoveredPriceSlot
              ? `${String(Math.floor(hoveredPriceSlot.start / 60)).padStart(2, '0')}:${String(hoveredPriceSlot.start % 60).padStart(2, '0')}–${hoveredPriceSlot.label}`
              : hoveredHour?.time}
          </strong>
          {hoveredPriceSlot && (
            <span>
              日前 <b>{fmtPrice(hoveredPriceSlot.day_ahead)}</b> / 实时 <b>{fmtPrice(hoveredPriceSlot.real_time)}</b> 元/MWh
            </span>
          )}
          {hoveredHour && (
            <>
              <span>
                风光出力 <b>{hoveredHour.total_mw.toFixed(0)} MW</b>（风 {hoveredHour.wind_mw.toFixed(0)} + 光 {hoveredHour.solar_mw.toFixed(0)} · 占比{' '}
                {hoveredHour.renewable_cf.toFixed(0)}%）
              </span>
              <span>
                100m风速 <b>{hoveredHour.wind_speed_100m != null ? `${hoveredHour.wind_speed_100m} m/s` : '—'}</b> · GHI{' '}
                <b>{hoveredHour.ghi != null ? `${Math.round(hoveredHour.ghi)} W/m²` : '—'}</b> · {data?.grid.load_city || '负荷中心'}{' '}
                <b>{hoveredHour.temperature != null ? `${hoveredHour.temperature}°C` : '—'}</b>
              </span>
            </>
          )}
        </div>
      )}

      {loading && !data ? (
        <div className="nexus-empty">正在对齐该省新能源场站出力与气象数据…</div>
      ) : error || !hourly.length ? (
        <div className="nexus-empty">{error || data?.weather_error || '该交易日暂未匹配到气象与出力序列'}</div>
      ) : (
        <div style={{ opacity: loading ? 0.6 : 1, transition: 'opacity .15s ease' }}>
          {/* 轨 2：省域风电 + 光伏出力堆叠 */}
          <div className="nexus-track-block">
            <div className="nexus-track-legend">
              <strong>轨 2 · 省域风光预测出力</strong>
              <span>
                <i style={{ background: '#ffb400' }} />
                光伏出力
              </span>
              <span>
                <i style={{ background: '#14c9c9' }} />
                风电出力
              </span>
              <em>峰值 {Math.max(...hourly.map((h) => h.total_mw)).toFixed(0)} MW</em>
            </div>
            <div className="nexus-track-grid">
              <div className="price-chart-y">
                <span style={{ top: '0%' }}>{powerMax >= 1000 ? `${(powerMax / 1000).toFixed(1)}GW` : `${powerMax}`}</span>
                <span style={{ top: '50%' }}>{powerMax >= 1000 ? `${(powerMax / 2000).toFixed(1)}GW` : `${Math.round(powerMax / 2)}`}</span>
                <span style={{ top: '100%' }}>0</span>
              </div>
              <div className="price-chart-plot nexus-plot" {...trackEvents}>
                <svg viewBox="0 0 100 100" preserveAspectRatio="none" aria-label="省域风电与光伏出力堆叠曲线">
                  <path d="M0 0H100M0 50H100M0 100H100" className="price-grid" vectorEffect="non-scaling-stroke" />
                  <path d={windArea} fill="rgba(20, 201, 201, 0.35)" />
                  <path d={totalArea} fill="rgba(255, 180, 0, 0.38)" />
                  <path d={totalLine} stroke="#165dff" strokeWidth={1.6} fill="none" vectorEffect="non-scaling-stroke" />
                </svg>
                {hoverPct != null && <span className="price-guide" style={{ left: `${hoverPct}%` }} />}
              </div>
            </div>
          </div>

          {/* 轨 3：关键气象驱动要素 */}
          <div className="nexus-track-block">
            <div className="nexus-track-legend">
              <strong>轨 3 · 关键气象驱动</strong>
              <span>
                <i style={{ background: '#f53f3f' }} />
                {data?.grid.load_city || '负荷中心'}气温
                {tempRange ? ` (${tempRange.min.toFixed(0)}°–${tempRange.max.toFixed(0)}°C)` : ''}
              </span>
              <span>
                <i style={{ background: '#14c9c9' }} />
                100m 风速{windMax != null ? ` (峰 ${windMax.toFixed(1)} m/s)` : ''}
              </span>
              <span>
                <i style={{ background: '#ff7d00' }} />
                短波辐射 GHI{ghiMax != null ? ` (峰 ${Math.round(ghiMax)} W/m²)` : ''}
              </span>
              <em>模型：{data?.model?.toUpperCase()}</em>
            </div>
            <div className="nexus-track-grid">
              <div className="price-chart-y">
                <span style={{ top: '12%' }}>高</span>
                <span style={{ top: '52%' }}>中</span>
                <span style={{ top: '92%' }}>低</span>
              </div>
              <div className="price-chart-plot nexus-plot nexus-plot-sm" {...trackEvents}>
                <svg viewBox="0 0 100 100" preserveAspectRatio="none" aria-label="气温风速与辐射趋势">
                  <path d="M0 12H100M0 52H100M0 92H100" className="price-grid" vectorEffect="non-scaling-stroke" />
                  <path d={meteoPath((h) => h.ghi, true)} stroke="#ff7d00" className="price-line" vectorEffect="non-scaling-stroke" />
                  <path d={meteoPath((h) => h.wind_speed_100m, true)} stroke="#14c9c9" className="price-line" vectorEffect="non-scaling-stroke" />
                  <path d={meteoPath((h) => h.temperature, false)} stroke="#f53f3f" className="price-line" vectorEffect="non-scaling-stroke" />
                </svg>
                {hoverPct != null && <span className="price-guide" style={{ left: `${hoverPct}%` }} />}
              </div>
              <div className="price-chart-x">
                {[0, 3, 6, 9, 12, 15, 18, 21, 24].map((h) => (
                  <span key={h} className={h % 6 ? 'minor' : ''} style={{ left: `${(h / 24) * 100}%` }}>
                    {String(h).padStart(2, '0')}:00
                  </span>
                ))}
              </div>
            </div>
          </div>

          {/* 规则归因摘要 */}
          {data?.insights && data.insights.length > 0 && (
            <div className="nexus-insights">
              <span className="nexus-insights-tag">当日气象 × 电价归因</span>
              <ul>
                {data.insights.map((line, i) => (
                  <li key={i}>{line}</li>
                ))}
              </ul>
            </div>
          )}
        </div>
      )}
    </div>
  );
}

export function RiskRadarCard({
  curveCodes,
  onSelectArea,
}: {
  curveCodes: Set<string>;
  onSelectArea: (areaCode: string) => void;
}) {
  const [data, setData] = useState<RadarResponse | null>(() => radarCache);
  const [loading, setLoading] = useState(() => !radarCache);
  const [error, setError] = useState('');
  const [showAll, setShowAll] = useState(false);

  useEffect(() => {
    if (radarCache) return;
    const abort = new AbortController();
    fetchJson<RadarResponse>('/api/price/risk-radar', { signal: abort.signal, timeout: 30000 })
      .then((res) => {
        radarCache = res;
        setData(res);
      })
      .catch((e) => {
        if (!abort.signal.aborted) setError(e instanceof Error ? e.message : '明日风险雷达暂不可用');
      })
      .finally(() => {
        if (!abort.signal.aborted) setLoading(false);
      });
    return () => abort.abort();
  }, []);

  const visibleItems = useMemo(() => {
    if (!data) return [];
    if (showAll) return data.items;
    const flagged = data.items.filter((i) => i.valley_risk !== 'low' || i.peak_risk !== 'low');
    return (flagged.length ? flagged : data.items).slice(0, 8);
  }, [data, showAll]);

  const badgeLabel = (level: 'high' | 'medium' | 'low') => (level === 'high' ? '高' : level === 'medium' ? '中' : '低');

  return (
    <section className="price-card">
      <div className="price-section-head">
        <div>
          <h2>明日高 / 负电价风险雷达{data?.target_date ? ` · ${data.target_date}` : ''}</h2>
          <span>结合未来 24h 省域风光大发/骤降窗口、负荷中心气温极值与近 14 天现货价格弹性综合预警</span>
        </div>
        {data && (
          <div className="radar-head-actions">
            <span className="radar-stat-pill valley">深谷/负价高风险 {data.high_valley_count} 省</span>
            <span className="radar-stat-pill peak">晚峰冲高高风险 {data.high_peak_count} 省</span>
            <button type="button" className="price-note-action" onClick={() => setShowAll((v) => !v)}>
              {showAll ? '只看重点省份' : `展开全部 ${data.items.length} 省`}
            </button>
          </div>
        )}
      </div>

      {loading && !data ? (
        <div className="nexus-empty">正在扫描全国 29 省明日风光出力与气温负荷风险…</div>
      ) : error ? (
        <div className="nexus-empty">{error}</div>
      ) : (
        <div className="radar-grid">
          {visibleItems.map((item) => {
            const clickable = curveCodes.has(item.area_code);
            return (
              <div
                key={item.area_code}
                className={`radar-item ${clickable ? 'clickable' : ''}`}
                onClick={() => {
                  if (clickable) onSelectArea(item.area_code);
                }}
              >
                <div className="radar-item-head">
                  <strong>{item.name}</strong>
                  <div className="radar-badges">
                    <span className={`radar-badge valley-${item.valley_risk}`}>深谷/负价 · {badgeLabel(item.valley_risk)}</span>
                    <span className={`radar-badge peak-${item.peak_risk}`}>晚峰冲高 · {badgeLabel(item.peak_risk)}</span>
                  </div>
                </div>
                <div className="radar-metrics">
                  <span>
                    午间风光占比 <b>{item.midday_cf.toFixed(0)}%</b>
                  </span>
                  <span>
                    晚峰回落 <b>-{item.evening_drop_cf.toFixed(0)}%</b>
                  </span>
                  <span>
                    {item.load_city} <b>{item.temp_min != null && item.temp_max != null ? `${Math.round(item.temp_min)}°/${Math.round(item.temp_max)}°C` : '—'}</b>
                  </span>
                </div>
                <p className="radar-reason">{item.reason}</p>
              </div>
            );
          })}
        </div>
      )}
    </section>
  );
}

export function CompareAndMapView({
  provinces,
  date,
  onSelectProvinceForDetail,
}: {
  provinces: PriceProvince[];
  date: string;
  onSelectProvinceForDetail: (areaCode: string) => void;
}) {
  const [mapMetric, setMapMetric] = useState<'avg' | 'spread' | 'neg'>('spread');
  const [marketKind, setMarketKind] = useState<'day_ahead' | 'real_time'>('day_ahead');
  const [picked, setPicked] = useState<string[]>(() => {
    const preferred = ['320000000000', '370000000000', '440000000000', '140000000000'];
    const avail = provinces.map((p) => p.area_code);
    const chosen = preferred.filter((c) => avail.includes(c));
    return chosen.length >= 2 ? chosen.slice(0, 3) : avail.slice(0, 3);
  });
  const [compareData, setCompareData] = useState<CompareResponse | null>(null);
  const [hoverIdx, setHoverIdx] = useState<number | null>(null);

  useEffect(() => {
    const avail = new Set(provinces.map((p) => p.area_code));
    setPicked((prev) => {
      const kept = prev.filter((c) => avail.has(c));
      if (kept.length >= 1) return kept;
      return provinces.slice(0, 3).map((p) => p.area_code);
    });
  }, [provinces]);

  const areasParam = picked.join(',');
  useEffect(() => {
    if (!areasParam) {
      setCompareData(null);
      return;
    }
    const abort = new AbortController();
    fetchJson<CompareResponse>(`/api/price/compare?areas=${encodeURIComponent(areasParam)}&date=${encodeURIComponent(date)}`, {
      signal: abort.signal,
      timeout: 15000,
    })
      .then(setCompareData)
      .catch(() => {});
    return () => abort.abort();
  }, [areasParam, date]);

  const toggleProvince = (code: string) => {
    setPicked((prev) => {
      if (prev.includes(code)) return prev.length > 1 ? prev.filter((c) => c !== code) : prev;
      return prev.length >= 6 ? [...prev.slice(1), code] : [...prev, code];
    });
  };

  // 全国电价地图数据
  const mapValues = useMemo(() => {
    const result: Record<string, GridMapDatum> = {};
    for (const p of provinces) {
      const known = p.slots.filter((s) => s.day_ahead != null);
      if (!known.length) continue;
      let sumW = 0;
      let sumV = 0;
      let mn = Infinity;
      let mx = -Infinity;
      let negMin = 0;
      for (const s of known) {
        const w = s.end - s.start;
        const v = s.day_ahead!;
        sumV += v * w;
        sumW += w;
        if (v < mn) mn = v;
        if (v > mx) mx = v;
        if (v < 0) negMin += w;
      }
      const avg = sumW ? sumV / sumW : 0;
      const spread = mx - mn;
      const negHours = negMin / 60;
      const val = mapMetric === 'avg' ? avg : mapMetric === 'spread' ? spread : negHours;
      const provCode = p.area_code.slice(0, 6);
      const displayValue =
        mapMetric === 'avg'
          ? `日前均价 ${avg.toFixed(1)} 元/MWh`
          : mapMetric === 'spread'
            ? `峰谷价差 ${spread.toFixed(1)} 元/MWh`
            : `负价时长 ${negHours.toFixed(2)} 小时`;
      result[provCode] = {
        value: val,
        displayValue,
        label: p.name,
        sub: `最高 ${mx.toFixed(0)} / 最低 ${mn.toFixed(0)} 元/MWh · 点击进入三轨分析`,
        areaCode: p.area_code,
      };
    }
    return result;
  }, [provinces, mapMetric]);

  const series = compareData?.series ?? [];
  const allVals = series.flatMap((s) => s[marketKind]).filter((v): v is number => v != null);
  const ticks = allVals.length ? niceTicks(Math.min(0, ...allVals), Math.max(...allVals)) : [0, 100, 200, 300, 400];
  const lo = ticks[0];
  const hi = ticks[ticks.length - 1];
  const range = Math.max(hi - lo, 1);
  const x = (i: number) => ((i + 0.5) / 96) * 100;
  const y = (v: number) => 100 - ((v - lo) / range) * 100;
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
  const pickSlot = (e: PointerEvent<HTMLDivElement>) => {
    const r = e.currentTarget.getBoundingClientRect();
    setHoverIdx(Math.min(95, Math.max(0, Math.floor(((e.clientX - r.left) / r.width) * 96))));
  };
  const slotLabel = (i: number) => {
    const m = (i + 1) * 15;
    return `${String(Math.floor(m / 60)).padStart(2, '0')}:${String(m % 60).padStart(2, '0')}`;
  };

  return (
    <>
      <section className="price-card">
        <div className="price-section-head">
          <div>
            <h2>全国电力现货地图 · {date}</h2>
            <span>点击任意有曲线省份直接切换至单省三轨联动复盘视图</span>
          </div>
          <div className="nexus-model-tabs" role="group" aria-label="地图填色指标">
            {(
              [
                ['spread', '日前峰谷价差'],
                ['avg', '日前日均价'],
                ['neg', '负电价时长'],
              ] as const
            ).map(([id, label]) => (
              <button key={id} type="button" className={mapMetric === id ? 'active' : ''} onClick={() => setMapMetric(id)}>
                {label}
              </button>
            ))}
          </div>
        </div>
        <ChinaGridMap
          title={mapMetric === 'spread' ? '各省日前峰谷价差分布' : mapMetric === 'avg' ? '各省日前日均价分布' : '各省日前负电价时长分布'}
          unit={mapMetric === 'neg' ? '小时' : '元/MWh'}
          palette={mapMetric === 'neg' ? 'amber' : 'blue'}
          values={mapValues}
          onSelect={(areaCode) => onSelectProvinceForDetail(areaCode)}
        />
      </section>

      <section className="price-card">
        <div className="price-section-head">
          <div>
            <h2>跨省分时电价同图对比（最多 6 省）</h2>
            <span>
              {compareData?.max_inter_province_spread != null
                ? `所选省份同刻最大跨省价差 ${compareData.max_inter_province_spread.toFixed(1)} 元/MWh（出现于 ${compareData.max_inter_province_time}）`
                : '点选下方省份标签叠加对比 96 点分时曲线'}
            </span>
          </div>
          <div className="nexus-model-tabs">
            <button type="button" className={marketKind === 'day_ahead' ? 'active' : ''} onClick={() => setMarketKind('day_ahead')}>
              日前电价
            </button>
            <button type="button" className={marketKind === 'real_time' ? 'active' : ''} onClick={() => setMarketKind('real_time')}>
              实时电价
            </button>
          </div>
        </div>

        <div className="compare-chips">
          {provinces.map((p) => {
            const idx = picked.indexOf(p.area_code);
            const active = idx >= 0;
            return (
              <button
                key={p.area_code}
                type="button"
                className={`compare-chip ${active ? 'active' : ''}`}
                style={active ? { borderColor: COMPARE_COLORS[idx % COMPARE_COLORS.length], color: COMPARE_COLORS[idx % COMPARE_COLORS.length] } : undefined}
                onClick={() => toggleProvince(p.area_code)}
              >
                {active && <i style={{ background: COMPARE_COLORS[idx % COMPARE_COLORS.length] }} />}
                {p.name}
              </button>
            );
          })}
        </div>

        {allVals.length > 0 ? (
          <>
            <div className="price-legend">
              {series.map((s, idx) => (
                <span key={s.area_code}>
                  <i style={{ background: COMPARE_COLORS[idx % COMPARE_COLORS.length] }} />
                  {s.name}
                </span>
              ))}
              <em>统一 96 点（15 分钟）对齐 · 元/MWh</em>
            </div>
            <div className="price-chart">
              <div className="price-chart-y">
                {ticks.map((t) => (
                  <span key={t} style={{ top: `${y(t)}%` }}>
                    {t}
                  </span>
                ))}
              </div>
              <div className="price-chart-plot" onPointerMove={pickSlot} onPointerDown={pickSlot} onPointerLeave={() => setHoverIdx(null)}>
                <svg viewBox="0 0 100 100" preserveAspectRatio="none" aria-label="跨省现货电价叠加对比曲线">
                  {ticks.map((t) => (
                    <path key={t} d={`M0 ${y(t)}H100`} className={t === 0 ? 'price-zero' : 'price-grid'} vectorEffect="non-scaling-stroke" />
                  ))}
                  {series.map((s, idx) => (
                    <path
                      key={s.area_code}
                      d={path(s[marketKind])}
                      stroke={COMPARE_COLORS[idx % COMPARE_COLORS.length]}
                      className="price-line"
                      vectorEffect="non-scaling-stroke"
                    />
                  ))}
                </svg>
                {hoverIdx != null && (
                  <>
                    <span className="price-guide" style={{ left: `${x(hoverIdx)}%` }} />
                    <div
                      className="price-tip"
                      style={{
                        left: `${x(hoverIdx)}%`,
                        transform: `translateX(${hoverIdx > 72 ? '-100%' : hoverIdx < 24 ? '0' : '-50%'})`,
                      }}
                    >
                      <strong>{slotLabel(hoverIdx)}</strong>
                      {series.map((s, idx) => (
                        <span key={s.area_code}>
                          <i style={{ background: COMPARE_COLORS[idx % COMPARE_COLORS.length] }} />
                          {s.name} {fmtPrice(s[marketKind][hoverIdx])}
                        </span>
                      ))}
                    </div>
                  </>
                )}
              </div>
              <div className="price-chart-x">
                {[0, 3, 6, 9, 12, 15, 18, 21, 24].map((h) => (
                  <span key={h} className={h % 6 ? 'minor' : ''} style={{ left: `${(h / 24) * 100}%` }}>
                    {String(h).padStart(2, '0')}:00
                  </span>
                ))}
              </div>
            </div>

            <div className="price-table-wrap" style={{ marginTop: 18 }}>
              <table className="price-table">
                <thead>
                  <tr>
                    <th>省份</th>
                    <th>日前均价</th>
                    <th>实时均价</th>
                    <th>日前峰谷差</th>
                    <th>日前最高</th>
                    <th>日前最低</th>
                    <th>负价时长</th>
                  </tr>
                </thead>
                <tbody>
                  {series.map((s, idx) => (
                    <tr key={s.area_code} className="has-curve" onClick={() => onSelectProvinceForDetail(s.area_code)}>
                      <td>
                        <span className="compare-dot-inline" style={{ background: COMPARE_COLORS[idx % COMPARE_COLORS.length] }} />
                        {s.name}
                      </td>
                      <td>{fmtPrice(s.stats.da_avg)}</td>
                      <td>{fmtPrice(s.stats.rt_avg)}</td>
                      <td>{fmtPrice(s.stats.spread)}</td>
                      <td>{fmtPrice(s.stats.da_max)}</td>
                      <td>{fmtPrice(s.stats.da_min)}</td>
                      <td>{s.stats.neg_hours} 小时</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </>
        ) : (
          <div className="price-chart-empty">所选省份当日暂无该口径分时曲线</div>
        )}
      </section>
    </>
  );
}

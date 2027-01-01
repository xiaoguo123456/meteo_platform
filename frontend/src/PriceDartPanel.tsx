import { useEffect, useMemo, useState } from 'react';
import CustomSelect from './CustomSelect';
import { fetchJson } from './net';
import { formatSignedNumber } from './netExchangeFormat';

type DartHour = {
  hour: number;
  time: string;
  mean_da: number;
  mean_rt: number;
  mean_dart: number;
  median_dart: number;
  p10_dart: number;
  p90_dart: number;
  rt_higher_pct: number;
  samples: number;
};

type DartMatrixRow = {
  date: string;
  weekday: string;
  is_rest_day: boolean;
  mean_da: number;
  mean_rt: number;
  mean_dart: number;
  max_pos_dart: number;
  max_neg_dart: number;
  hourly_dart: number[];
};

type DartRegime = {
  label: string;
  days: number;
  mean_dart: number;
  abs_mean_dart: number;
  rt_higher_pct: number;
  midday_dart: number;
  evening_dart: number;
};

type DartAreaOption = {
  area_code: string;
  name: string;
  paired_days: number;
};

type DartResponse = {
  generated_at: string;
  area_code: string;
  name: string;
  days_requested: number;
  total_paired_days: number;
  paired_days: number;
  first_date: string | null;
  last_date: string | null;
  has_data: boolean;
  summary: {
    mean_dart: number;
    median_dart: number;
    abs_mean_dart: number;
    rt_higher_pct: number;
    p10_dart: number;
    p90_dart: number;
    max_pos_hour: { hour: number; time: string; mean_dart: number; rt_higher_pct: number };
    max_neg_hour: { hour: number; time: string; mean_dart: number; rt_higher_pct: number };
  } | null;
  hourly: DartHour[];
  matrix: DartMatrixRow[];
  regimes: DartRegime[];
  available_areas: DartAreaOption[];
};

const WINDOWS = [
  { days: 7, label: '7天' },
  { days: 14, label: '14天' },
  { days: 30, label: '30天' },
  { days: 60, label: '60天' },
  { days: 0, label: '全部' },
] as const;

const signed = (v: number | null | undefined, d = 1) => formatSignedNumber(v, d);

const dartTone = (v: number) => (v > 0.5 ? 'dart-pos' : v < -0.5 ? 'dart-neg' : 'dart-flat');

function cellBg(val: number, cap: number): string {
  const ratio = Math.min(1, Math.abs(val) / Math.max(cap, 20));
  if (Math.abs(val) < 1) return '#f7f8fa';
  if (val > 0) {
    const a = (0.12 + ratio * 0.68).toFixed(2);
    return `rgba(245, 63, 63, ${a})`;
  }
  const a = (0.12 + ratio * 0.68).toFixed(2);
  return `rgba(15, 198, 194, ${a})`;
}

const dartCache = new Map<string, DartResponse>();

export default function PriceDartPanel({
  defaultAreaCode = '320000000000',
  onInspectDay,
}: {
  defaultAreaCode?: string;
  onInspectDay?: (areaCode: string, date: string) => void;
}) {
  const [areaCode, setAreaCode] = useState(defaultAreaCode || '320000000000');
  const [days, setDays] = useState<number>(30);
  const [hoverHour, setHoverHour] = useState<number | null>(null);
  const [hoverCell, setHoverCell] = useState<{ date: string; weekday: string; hour: number; val: number; da: number; rt: number } | null>(null);
  const [retry, setRetry] = useState(0);

  const reqKey = `${areaCode}|${days}`;
  const [data, setData] = useState<DartResponse | null>(() => dartCache.get(reqKey) ?? null);
  const [loading, setLoading] = useState(() => !dartCache.has(reqKey));
  const [error, setError] = useState('');

  useEffect(() => {
    if (defaultAreaCode && defaultAreaCode !== areaCode) {
      setAreaCode(defaultAreaCode);
    }
  }, [defaultAreaCode]);

  useEffect(() => {
    const abort = new AbortController();
    const cached = dartCache.get(reqKey);
    if (cached) {
      setData(cached);
      setLoading(false);
    } else {
      setLoading(true);
    }
    setError('');
    setHoverHour(null);
    setHoverCell(null);
    fetchJson<DartResponse>(`/api/price/dart?area_code=${encodeURIComponent(areaCode)}&days=${days}`, {
      signal: abort.signal,
      timeout: 15000,
    })
      .then((res) => {
        if (abort.signal.aborted) return;
        if (dartCache.size >= 64) dartCache.clear();
        dartCache.set(reqKey, res);
        setData(res);
      })
      .catch((e) => {
        if (!abort.signal.aborted) setError((e as Error).message);
      })
      .finally(() => {
        if (!abort.signal.aborted) setLoading(false);
      });
    return () => abort.abort();
  }, [reqKey, areaCode, days, retry]);

  const maxAbsHourly = useMemo(() => {
    if (!data?.hourly?.length) return 50;
    return Math.max(25, ...data.hourly.map((h) => Math.abs(h.mean_dart)));
  }, [data]);

  const matrixScale = useMemo(() => {
    if (!data?.matrix?.length) return 80;
    const all = data.matrix.flatMap((r) => r.hourly_dart.map((v) => Math.abs(v))).sort((a, b) => a - b);
    const p92 = all[Math.floor(all.length * 0.92)] ?? 80;
    return Math.max(30, p92);
  }, [data]);

  const areaOptions = useMemo(() => {
    const opts = (data?.available_areas ?? []).map((a) => ({
      value: a.area_code,
      label: `${a.name} (${a.paired_days}天)`,
    }));
    if (data && !opts.some((o) => o.value === data.area_code)) {
      opts.unshift({ value: data.area_code, label: `${data.name} (无实时)` });
    }
    return opts;
  }, [data]);

  const activeHour = hoverHour != null ? data?.hourly[hoverHour] ?? null : null;

  return (
    <div className="dart-root">
      <section className="price-card">
        <div className="dart-toolbar">
          <div className="dart-title-group">
            <h2>{data?.name ?? 'DART 价差'} · 实时 − 日前</h2>
            {data?.has_data && data.first_date && data.last_date && (
              <span className="dart-range-tag">
                {data.first_date} — {data.last_date}
                {days === 0 || data.paired_days !== days ? ` · ${data.paired_days} 天` : ''}
              </span>
            )}
          </div>
          <div className="dart-controls">
            <div className="nexus-model-tabs" role="group" aria-label="统计窗口">
              {WINDOWS.map((w) => (
                <button
                  key={w.days}
                  type="button"
                  className={days === w.days ? 'active' : ''}
                  onClick={() => setDays(w.days)}
                >
                  {w.label}
                </button>
              ))}
            </div>
            {areaOptions.length > 0 && (
              <CustomSelect
                size="sm"
                searchable
                searchPlaceholder="切换交易区…"
                ariaLabel="选择交易区"
                value={areaCode}
                onChange={setAreaCode}
                options={areaOptions}
              />
            )}
          </div>
        </div>

        {error && (
          <div className="price-error">
            <span>{error}</span>
            <button type="button" onClick={() => setRetry((r) => r + 1)}>重试</button>
          </div>
        )}
        {!error && loading && !data && <div className="price-empty">正在统计 DART 价差…</div>}

        {data && !data.has_data && (
          <div className="dart-empty-state">
            <p>{data.name} 暂无完整的实时与日前配对曲线。</p>
            {data.available_areas.length > 0 && (
              <div className="dart-quick-areas">
                {data.available_areas.slice(0, 8).map((a) => (
                  <button
                    key={a.area_code}
                    type="button"
                    className="dart-quick-btn"
                    onClick={() => setAreaCode(a.area_code)}
                  >
                    {a.name} <span>{a.paired_days}天</span>
                  </button>
                ))}
              </div>
            )}
          </div>
        )}

        {data?.has_data && data.summary && (
          <>
            <dl className="price-stats dart-kpis">
              <div>
                <dt>全天均值 DART</dt>
                <dd className={dartTone(data.summary.mean_dart)}>
                  <span>
                    {signed(data.summary.mean_dart)}
                    <em className="dart-kpi-unit">元/MWh</em>
                  </span>
                  <small>中位 {signed(data.summary.median_dart)} 元</small>
                </dd>
              </div>
              <div>
                <dt>实时高于日前占比</dt>
                <dd>
                  <span>{data.summary.rt_higher_pct.toFixed(1)}%</span>
                  <small>平均绝对偏离 {data.summary.abs_mean_dart.toFixed(1)} 元</small>
                </dd>
              </div>
              <div>
                <dt>实时溢价最高时段</dt>
                <dd className="dart-pos">
                  <span>{data.summary.max_pos_hour.time}</span>
                  <small>
                    {signed(data.summary.max_pos_hour.mean_dart)} 元 · 胜率 {data.summary.max_pos_hour.rt_higher_pct.toFixed(0)}%
                  </small>
                </dd>
              </div>
              <div>
                <dt>实时折价最高时段</dt>
                <dd className="dart-neg">
                  <span>{data.summary.max_neg_hour.time}</span>
                  <small>
                    {signed(data.summary.max_neg_hour.mean_dart)} 元 · 胜率 {data.summary.max_neg_hour.rt_higher_pct.toFixed(0)}%
                  </small>
                </dd>
              </div>
            </dl>

            <div className="dart-chart-head">
              <strong>24 小时分时 DART 与胜率</strong>
              {activeHour ? (
                <div className="dart-readout">
                  <b>{activeHour.time}</b>
                  <span>日前 {activeHour.mean_da.toFixed(1)}</span>
                  <span>实时 {activeHour.mean_rt.toFixed(1)}</span>
                  <span className={dartTone(activeHour.mean_dart)}>均值 {signed(activeHour.mean_dart)} 元</span>
                  <span>P10–P90 [{signed(activeHour.p10_dart, 0)}, {signed(activeHour.p90_dart, 0)}]</span>
                  <span>RT&gt;DA {activeHour.rt_higher_pct.toFixed(0)}%</span>
                </div>
              ) : (
                <div className="dart-legend">
                  <span><i className="pos" />RT &gt; DA</span>
                  <span><i className="neg" />RT &lt; DA</span>
                </div>
              )}
            </div>

            <div className="dart-bars-wrap" onMouseLeave={() => setHoverHour(null)}>
              <div className="dart-zero-line" aria-hidden="true" />
              <div className="dart-bars-grid">
                {data.hourly.map((h) => {
                  const pct = Math.min(100, (Math.abs(h.mean_dart) / maxAbsHourly) * 100);
                  const isPos = h.mean_dart >= 0;
                  const isActive = hoverHour === h.hour;
                  return (
                    <button
                      key={h.hour}
                      type="button"
                      className={`dart-bar-col${isActive ? ' active' : ''}`}
                      onMouseEnter={() => setHoverHour(h.hour)}
                      onFocus={() => setHoverHour(h.hour)}
                      aria-label={`${h.time} 均值 ${signed(h.mean_dart)} 元，实时高于日前 ${h.rt_higher_pct.toFixed(0)}%`}
                    >
                      <span className="dart-bar-half top">
                        {isPos && <i className="bar-pos" style={{ height: `${Math.max(pct, 3)}%` }} />}
                      </span>
                      <span className="dart-bar-half bottom">
                        {!isPos && <i className="bar-neg" style={{ height: `${Math.max(pct, 3)}%` }} />}
                      </span>
                      <span className="dart-bar-hour">{String(h.hour).padStart(2, '0')}</span>
                      <span
                        className={`dart-bar-win ${h.rt_higher_pct >= 60 ? 'hi' : h.rt_higher_pct <= 40 ? 'lo' : ''}`}
                        title="实时高于日前占比 (RT>DA)"
                      >
                        {Math.round(h.rt_higher_pct)}%
                      </span>
                    </button>
                  );
                })}
              </div>
            </div>
          </>
        )}
      </section>

      {data?.has_data && data.regimes.length > 0 && (
        <section className="price-card">
          <div className="price-section-head">
            <h2>情景分组 DART 偏向</h2>
          </div>
          <div className="dart-regime-grid">
            {data.regimes.map((r) => (
              <div key={r.label} className="dart-regime-card">
                <div className="dart-regime-head">
                  <strong>{r.label}</strong>
                  <span>{r.days} 天</span>
                </div>
                <div className="dart-regime-metrics">
                  <div>
                    <span>全天均值</span>
                    <b className={dartTone(r.mean_dart)}>{signed(r.mean_dart)}</b>
                  </div>
                  <div>
                    <span>午间 11–14h</span>
                    <b className={dartTone(r.midday_dart)}>{signed(r.midday_dart)}</b>
                  </div>
                  <div>
                    <span>晚峰 17–20h</span>
                    <b className={dartTone(r.evening_dart)}>{signed(r.evening_dart)}</b>
                  </div>
                  <div>
                    <span>RT&gt;DA</span>
                    <b>{r.rt_higher_pct.toFixed(0)}%</b>
                  </div>
                </div>
              </div>
            ))}
          </div>
        </section>
      )}

      {data?.has_data && data.matrix.length > 0 && (
        <section className="price-card">
          <div className="dart-chart-head">
            <strong>近 {data.matrix.length} 日分时热力矩阵（元/MWh）</strong>
            {hoverCell ? (
              <div className="dart-readout">
                <b>{hoverCell.date} {hoverCell.weekday} {String(hoverCell.hour).padStart(2, '0')}:00</b>
                <span className={dartTone(hoverCell.val)}>DART {signed(hoverCell.val)} 元</span>
                <span>日均 DA {hoverCell.da.toFixed(0)} / RT {hoverCell.rt.toFixed(0)}</span>
              </div>
            ) : (
              <div className="dart-legend">
                <span><i className="neg" />实时偏低</span>
                <span><i className="pos" />实时偏高</span>
              </div>
            )}
          </div>
          <div className="dart-matrix-wrap" onMouseLeave={() => setHoverCell(null)}>
            <table className="dart-matrix-table">
              <thead>
                <tr>
                  <th className="sticky-col">交易日</th>
                  {Array.from({ length: 24 }, (_, h) => (
                    <th key={h}>{String(h).padStart(2, '0')}</th>
                  ))}
                  <th>日均</th>
                </tr>
              </thead>
              <tbody>
                {data.matrix.map((row) => (
                  <tr
                    key={row.date}
                    className={onInspectDay ? 'clickable' : undefined}
                    onClick={onInspectDay ? () => onInspectDay(data.area_code, row.date) : undefined}
                  >
                    <td className="sticky-col">
                      <b>{row.date.slice(5)}</b>
                      <span className={row.is_rest_day ? 'rest' : ''}>{row.weekday}</span>
                    </td>
                    {row.hourly_dart.map((v, h) => (
                      <td
                        key={h}
                        className="dart-cell"
                        style={{ backgroundColor: cellBg(v, matrixScale) }}
                        onMouseEnter={() =>
                          setHoverCell({
                            date: row.date,
                            weekday: row.weekday,
                            hour: h,
                            val: v,
                            da: row.mean_da,
                            rt: row.mean_rt,
                          })
                        }
                      />
                    ))}
                    <td className={`dart-day-avg ${dartTone(row.mean_dart)}`}>{signed(row.mean_dart, 0)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
      )}
    </div>
  );
}

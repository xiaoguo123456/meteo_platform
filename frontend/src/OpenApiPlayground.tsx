import { useEffect, useMemo, useState } from 'react';
import OpenApiChart, { seriesColor, type ChartSeries } from './OpenApiChart';
import type { OpenApiCatalog } from './OpenApiPage';

interface Props {
  catalog: OpenApiCatalog;
}

interface ForecastResponse {
  latitude: number;
  longitude: number;
  elevation?: number;
  timezone?: string;
  hourly?: Record<string, any>;
  hourly_units?: Record<string, string>;
}

type QueryMode = 'forecast' | 'archive' | 'ensemble';

const BAR_VARS = new Set(['precipitation', 'rain', 'snowfall']);
const MAX_FORECAST_DAYS = 14;

function isoDateOffset(offsetDays: number): string {
  const d = new Date(Date.now() + offsetDays * 86400_000);
  const y = d.getFullYear();
  const m = String(d.getMonth() + 1).padStart(2, '0');
  const day = String(d.getDate()).padStart(2, '0');
  return `${y}-${m}-${day}`;
}

function quantile(sorted: number[], p: number): number {
  if (sorted.length === 0) return NaN;
  const pos = (sorted.length - 1) * p;
  const base = Math.floor(pos);
  const rest = pos - base;
  return sorted[base + 1] !== undefined ? sorted[base] + rest * (sorted[base + 1] - sorted[base]) : sorted[base];
}

export default function OpenApiPlayground({ catalog }: Props) {
  const [queryMode, setQueryMode] = useState<QueryMode>('forecast');
  const [lat, setLat] = useState('31.98');
  const [lon, setLon] = useState('121.09');
  const allModels = useMemo(() => catalog.models.map((m) => m.id), [catalog.models]);
  const [selectedVars, setSelectedVars] = useState<string[]>([
    'temperature_2m',
    'wind_speed_100m',
    'shortwave_radiation',
    'precipitation',
  ]);

  // 历史实况参数
  const [archiveModel, setArchiveModel] = useState<'jma_jaxa_himawari' | 'era5_seamless'>('jma_jaxa_himawari');
  const [startDate, setStartDate] = useState(() => isoDateOffset(-3));
  const [endDate, setEndDate] = useState(() => isoDateOffset(-1));

  // 集合预报参数
  const [ensembleModel, setEnsembleModel] = useState<'ecmwf_ifs025' | 'gfs_seamless' | 'icon_seamless'>('ecmwf_ifs025');

  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [result, setResult] = useState<ForecastResponse | null>(null);

  const varMetaMap = useMemo(() => {
    const map: Record<string, { label: string; unit: string }> = {};
    for (const grp of catalog.variable_groups) {
      for (const item of grp.items) {
        map[item.id] = { label: item.label, unit: item.unit };
      }
    }
    return map;
  }, [catalog]);

  const modelNameMap = useMemo(() => {
    const map: Record<string, string> = {};
    for (const m of catalog.models) map[m.id] = m.name;
    return map;
  }, [catalog]);

  const buildRequestUrl = (mode: QueryMode, vars: string[], arcModel = archiveModel) => {
    const qs = new URLSearchParams();
    qs.set('latitude', lat.trim() || '31.98');
    qs.set('longitude', lon.trim() || '121.09');
    qs.set('timezone', 'Asia/Shanghai');

    if (mode === 'archive') {
      qs.set('start_date', startDate);
      qs.set('end_date', endDate);
      qs.set('models', arcModel);
      qs.set('hourly', vars.join(','));
      return `/api/open-api/playground/archive?${qs.toString()}`;
    }
    if (mode === 'ensemble') {
      qs.set('models', ensembleModel);
      qs.set('hourly', vars.join(','));
      qs.set('forecast_days', '10');
      return `/api/open-api/playground/ensemble?${qs.toString()}`;
    }
    if (allModels.length) qs.set('models', allModels.join(','));
    if (vars.length) qs.set('hourly', vars.join(','));
    qs.set('forecast_days', String(MAX_FORECAST_DAYS));
    return `/api/open-api/playground/forecast?${qs.toString()}`;
  };

  const runQuery = async (overrideUrl?: string) => {
    const url = overrideUrl ?? buildRequestUrl(queryMode, selectedVars);
    setLoading(true);
    setError('');
    try {
      const resp = await fetch(url, { cache: 'no-store' });
      const body = await resp.json().catch(() => ({}));
      if (!resp.ok) {
        setError(body.detail || body.reason || `请求失败 (${resp.status})`);
        setResult(null);
        return;
      }
      setResult(body);
    } catch (e) {
      setError(e instanceof Error ? e.message : '网络请求失败');
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void runQuery();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const switchMode = (next: QueryMode) => {
    setQueryMode(next);
    let nextVars = selectedVars;
    if (next === 'archive' && archiveModel === 'jma_jaxa_himawari') {
      nextVars = ['shortwave_radiation', 'direct_radiation', 'diffuse_radiation'];
      setSelectedVars(nextVars);
    } else if (next === 'ensemble') {
      nextVars = ['temperature_2m', 'wind_speed_100m', 'shortwave_radiation'];
      setSelectedVars(nextVars);
    } else if (next === 'forecast' && selectedVars.every((v) => v.includes('radiation'))) {
      nextVars = ['temperature_2m', 'wind_speed_100m', 'shortwave_radiation', 'precipitation'];
      setSelectedVars(nextVars);
    }
    void runQuery(buildRequestUrl(next, nextVars));
  };

  const handleCoordPaste = (val: string) => {
    const parts = val.split(/[,，\s]+/).map((s) => s.trim()).filter(Boolean);
    if (parts.length === 2 && !Number.isNaN(Number(parts[0])) && !Number.isNaN(Number(parts[1]))) {
      const a = Number(parts[0]);
      const b = Number(parts[1]);
      if (Math.abs(a) <= 90 && Math.abs(b) > 90) {
        setLat(String(a));
        setLon(String(b));
      } else if (Math.abs(b) <= 90 && Math.abs(a) > 90) {
        setLat(String(b));
        setLon(String(a));
      } else {
        setLat(parts[0]);
        setLon(parts[1]);
      }
      return true;
    }
    return false;
  };

  const toggleVar = (id: string) => {
    setSelectedVars((prev) => {
      if (prev.includes(id)) {
        return prev.length > 1 ? prev.filter((x) => x !== id) : prev;
      }
      return [...prev, id];
    });
  };

  const chartBlocks = useMemo(() => {
    const hourly = result?.hourly;
    const units = result?.hourly_units || {};
    if (!hourly || !Array.isArray(hourly.time)) return [];
    const times: string[] = hourly.time;

    const blocks: { varId: string; title: string; unit: string; barMode: boolean; series: ChartSeries[] }[] = [];

    if (queryMode === 'ensemble') {
      const hourlyKeys = Object.keys(hourly);
      for (const v of selectedVars) {
        const memberKeys = hourlyKeys.filter((k) => k === v || k.startsWith(`${v}_member`));
        if (memberKeys.length === 0) continue;
        const meanArr: (number | null)[] = [];
        const p90Arr: (number | null)[] = [];
        const p10Arr: (number | null)[] = [];
        const maxArr: (number | null)[] = [];
        const minArr: (number | null)[] = [];

        for (let i = 0; i < times.length; i++) {
          const vals: number[] = [];
          for (const mk of memberKeys) {
            const val = hourly[mk]?.[i];
            if (typeof val === 'number' && Number.isFinite(val)) vals.push(val);
          }
          if (!vals.length) {
            meanArr.push(null);
            p90Arr.push(null);
            p10Arr.push(null);
            maxArr.push(null);
            minArr.push(null);
            continue;
          }
          vals.sort((a, b) => a - b);
          meanArr.push(vals.reduce((s, x) => s + x, 0) / vals.length);
          p90Arr.push(quantile(vals, 0.9));
          p10Arr.push(quantile(vals, 0.1));
          maxArr.push(vals[vals.length - 1]);
          minArr.push(vals[0]);
        }

        const unit = units[v] || units[memberKeys[0]] || varMetaMap[v]?.unit || '';
        blocks.push({
          varId: v,
          title: `${varMetaMap[v]?.label || v}（${memberKeys.length} 成员集合）`,
          unit,
          barMode: false,
          series: [
            { id: `${v}_mean`, label: '集合均值', color: '#165DFF', values: meanArr },
            { id: `${v}_p90`, label: 'P90 上界', color: '#FF7D00', values: p90Arr },
            { id: `${v}_p10`, label: 'P10 下界', color: '#00B42A', values: p10Arr },
            { id: `${v}_max`, label: '极值最大', color: '#F53F3F', values: maxArr },
            { id: `${v}_min`, label: '极值最小', color: '#722ED1', values: minArr },
          ],
        });
      }
      return blocks;
    }

    if (queryMode === 'archive') {
      const labelName = archiveModel === 'jma_jaxa_himawari' ? '葵花卫星实况' : 'ERA5 历史再分析';
      for (const v of selectedVars) {
        const rawArr = hourly[v] ?? hourly[`${v}_${archiveModel}`];
        if (Array.isArray(rawArr)) {
          const unit = units[v] || units[`${v}_${archiveModel}`] || varMetaMap[v]?.unit || '';
          blocks.push({
            varId: v,
            title: varMetaMap[v]?.label || v,
            unit,
            barMode: BAR_VARS.has(v),
            series: [{ id: `${v}_arc`, label: labelName, color: '#165DFF', values: rawArr }],
          });
        }
      }
      return blocks;
    }

    // 数值预报：默认全部模型同屏对比
    for (const v of selectedVars) {
      const series: ChartSeries[] = [];
      allModels.forEach((m, mIdx) => {
        const keyWithModel = `${v}_${m}`;
        const rawArr = hourly[keyWithModel] ?? (allModels.length === 1 ? hourly[v] : undefined);
        if (Array.isArray(rawArr)) {
          series.push({
            id: `${v}_${m}`,
            label: modelNameMap[m] || m,
            color: seriesColor(mIdx),
            values: rawArr,
          });
        }
      });
      if (series.length > 0) {
        const unit = units[v] || units[`${v}_${allModels[0]}`] || varMetaMap[v]?.unit || '';
        blocks.push({
          varId: v,
          title: varMetaMap[v]?.label || v,
          unit,
          barMode: BAR_VARS.has(v),
          series,
        });
      }
    }
    return blocks;
  }, [result, selectedVars, allModels, modelNameMap, varMetaMap, queryMode, archiveModel]);

  const primaryKpi = useMemo(() => {
    const first = chartBlocks[0];
    const times: string[] = result?.hourly?.time || [];
    if (!first || !first.series[0]) return null;
    const vals = first.series[0].values;
    let mx = -Infinity;
    let mn = Infinity;
    let mxTime = '';
    let sum = 0;
    let cnt = 0;
    vals.forEach((v, i) => {
      if (v !== null && Number.isFinite(v)) {
        if (v > mx) {
          mx = v;
          mxTime = times[i] || '';
        }
        if (v < mn) mn = v;
        sum += v;
        cnt += 1;
      }
    });
    if (!cnt) return null;
    return {
      label: first.title,
      unit: first.unit,
      max: mx,
      min: mn,
      mean: sum / cnt,
      mxTime: mxTime.replace('T', ' ').slice(5, 16),
      hours: times.length,
    };
  }, [chartBlocks, result]);

  const hourlyTimes: string[] = result?.hourly?.time || [];

  return (
    <div className="oa-pg-layout">
      {/* 左侧参数面板 */}
      <aside className="oa-card oa-pg-sidebar">
        <div className="oa-pg-section">
          <div className="oa-tab-group" style={{ width: '100%', display: 'grid', gridTemplateColumns: 'repeat(3, 1fr)' }}>
            <button type="button" className={`oa-tab-btn ${queryMode === 'forecast' ? 'active' : ''}`} onClick={() => switchMode('forecast')}>
              数值预报
            </button>
            <button type="button" className={`oa-tab-btn ${queryMode === 'archive' ? 'active' : ''}`} onClick={() => switchMode('archive')}>
              历史实况
            </button>
            <button type="button" className={`oa-tab-btn ${queryMode === 'ensemble' ? 'active' : ''}`} onClick={() => switchMode('ensemble')}>
              集合预报
            </button>
          </div>
        </div>

        <div className="oa-pg-section">
          <div className="oa-label">经纬度</div>
          <div className="oa-coord-grid">
            <div>
              <span className="oa-model-meta">纬度</span>
              <input
                className="oa-input oa-num"
                value={lat}
                onChange={(e) => {
                  if (!handleCoordPaste(e.target.value)) setLat(e.target.value);
                }}
                placeholder="31.98"
              />
            </div>
            <div>
              <span className="oa-model-meta">经度</span>
              <input
                className="oa-input oa-num"
                value={lon}
                onChange={(e) => {
                  if (!handleCoordPaste(e.target.value)) setLon(e.target.value);
                }}
                placeholder="121.09"
              />
            </div>
          </div>
          <div className="oa-chip-row">
            {catalog.quick_locations.map((loc) => (
              <button
                key={loc.id}
                type="button"
                className={`oa-chip ${Number(lat) === loc.latitude && Number(lon) === loc.longitude ? 'active' : ''}`}
                onClick={() => {
                  setLat(String(loc.latitude));
                  setLon(String(loc.longitude));
                }}
              >
                {loc.name.split(' · ')[0]}
              </button>
            ))}
          </div>
        </div>

        {queryMode === 'archive' && (
          <div className="oa-pg-section">
            <div className="oa-label">历史数据源与日期</div>
            <select
              className="oa-select"
              value={archiveModel}
              onChange={(e) => {
                const m = e.target.value as 'jma_jaxa_himawari' | 'era5_seamless';
                setArchiveModel(m);
                if (m === 'jma_jaxa_himawari') {
                  setSelectedVars(['shortwave_radiation', 'direct_radiation', 'diffuse_radiation']);
                }
              }}
            >
              <option value="jma_jaxa_himawari">葵花卫星辐射实况 (Himawari)</option>
              <option value="era5_seamless">ERA5 历史再分析</option>
            </select>
            <div className="oa-coord-grid">
              <div>
                <span className="oa-model-meta">开始日期</span>
                <input type="date" className="oa-input oa-num" value={startDate} onChange={(e) => setStartDate(e.target.value)} />
              </div>
              <div>
                <span className="oa-model-meta">结束日期</span>
                <input type="date" className="oa-input oa-num" value={endDate} onChange={(e) => setEndDate(e.target.value)} />
              </div>
            </div>
          </div>
        )}

        {queryMode === 'ensemble' && (
          <div className="oa-pg-section">
            <div className="oa-label">集合预报模型</div>
            <select
              className="oa-select"
              value={ensembleModel}
              onChange={(e) => setEnsembleModel(e.target.value as 'ecmwf_ifs025' | 'gfs_seamless' | 'icon_seamless')}
            >
              <option value="ecmwf_ifs025">ECMWF IFS 集合 (51 成员)</option>
              <option value="gfs_seamless">NOAA GFS 集合 (31 成员)</option>
              <option value="icon_seamless">DWD ICON 集合 (40 成员)</option>
            </select>
          </div>
        )}

        <div className="oa-pg-section">
          <div className="oa-label">逐时气象要素（已选 {selectedVars.length} 项）</div>
          {catalog.variable_groups.map((grp) => (
            <div key={grp.id} className="oa-var-group">
              <div className="oa-var-group-title">{grp.label}</div>
              <div className="oa-var-list">
                {grp.items.map((item) => (
                  <button
                    key={item.id}
                    type="button"
                    className={`oa-var-pill ${selectedVars.includes(item.id) ? 'active' : ''}`}
                    onClick={() => toggleVar(item.id)}
                  >
                    {item.label}
                  </button>
                ))}
              </div>
            </div>
          ))}
        </div>

        <button className="oa-btn oa-btn-primary" style={{ width: '100%', height: 38 }} disabled={loading} onClick={() => void runQuery()}>
          {loading ? '正在查询…' : '查询并生成曲线'}
        </button>
      </aside>

      {/* 右侧可视化曲线区 */}
      <section className="oa-pg-main">
        {error && <div className="oa-alert-err">{error}</div>}

        {primaryKpi && (
          <div className="oa-kpi-grid">
            <div className="oa-kpi-card">
              <span className="oa-kpi-label">{primaryKpi.label} · 峰值</span>
              <span className="oa-kpi-val oa-num">
                {primaryKpi.max.toFixed(1)} <small style={{ fontSize: 13, fontWeight: 500, color: '#86909C' }}>{primaryKpi.unit}</small>
              </span>
              <span className="oa-kpi-sub oa-num">出现于 {primaryKpi.mxTime}</span>
            </div>
            <div className="oa-kpi-card">
              <span className="oa-kpi-label">{primaryKpi.label} · 谷值</span>
              <span className="oa-kpi-val oa-num">
                {primaryKpi.min.toFixed(1)} <small style={{ fontSize: 13, fontWeight: 500, color: '#86909C' }}>{primaryKpi.unit}</small>
              </span>
              <span className="oa-kpi-sub">区间最低</span>
            </div>
            <div className="oa-kpi-card">
              <span className="oa-kpi-label">{primaryKpi.label} · 均值</span>
              <span className="oa-kpi-val oa-num">
                {primaryKpi.mean.toFixed(1)} <small style={{ fontSize: 13, fontWeight: 500, color: '#86909C' }}>{primaryKpi.unit}</small>
              </span>
              <span className="oa-kpi-sub oa-num">共 {primaryKpi.hours} 个逐时点</span>
            </div>
            <div className="oa-kpi-card">
              <span className="oa-kpi-label">匹配网格点 / 海拔</span>
              <span className="oa-kpi-val oa-num" style={{ fontSize: 18 }}>
                {result?.latitude?.toFixed(2)}°N, {result?.longitude?.toFixed(2)}°E
              </span>
              <span className="oa-kpi-sub oa-num">
                海拔 {result?.elevation !== undefined ? `${Math.round(result.elevation)} m` : '—'} · {result?.timezone || 'Asia/Shanghai'}
              </span>
            </div>
          </div>
        )}

        <div className="oa-chart-stack">
          {chartBlocks.length === 0 && !loading && (
            <div className="oa-card" style={{ textAlign: 'center', color: '#86909C', padding: 48 }}>
              点击左侧「查询并生成曲线」查看气象曲线
            </div>
          )}
          {chartBlocks.map((blk) => (
            <OpenApiChart
              key={blk.varId}
              title={blk.title}
              unit={blk.unit}
              times={hourlyTimes}
              series={blk.series}
              barMode={blk.barMode}
            />
          ))}
        </div>
      </section>
    </div>
  );
}

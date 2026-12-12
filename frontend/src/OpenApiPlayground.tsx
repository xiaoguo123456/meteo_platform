import { useEffect, useMemo, useState } from 'react';
import OpenApiChart, { seriesColor, type ChartSeries } from './OpenApiChart';
import type { OpenApiCatalog } from './OpenApiPage';

interface Props {
  catalog: OpenApiCatalog;
  onGoKeys: () => void;
}

interface ForecastResponse {
  latitude: number;
  longitude: number;
  elevation?: number;
  timezone?: string;
  hourly?: Record<string, any>;
  hourly_units?: Record<string, string>;
}

const BAR_VARS = new Set(['precipitation', 'rain', 'snowfall']);

export default function OpenApiPlayground({ catalog, onGoKeys }: Props) {
  const [lat, setLat] = useState('31.98');
  const [lon, setLon] = useState('121.09');
  const [selectedModels, setSelectedModels] = useState<string[]>(['ecmwf_ifs025']);
  const [selectedVars, setSelectedVars] = useState<string[]>([
    'temperature_2m',
    'wind_speed_100m',
    'shortwave_radiation',
    'precipitation',
  ]);
  const [activePreset, setActivePreset] = useState<string>('');
  const [days, setDays] = useState<number>(3);
  const [windUnit, setWindUnit] = useState<string>('ms');

  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [result, setResult] = useState<ForecastResponse | null>(null);
  const [meta, setMeta] = useState<{ status: number; latency: string; cache: string } | null>(null);

  const [viewTab, setViewTab] = useState<'chart' | 'table' | 'json'>('chart');
  const [showCode, setShowCode] = useState(false);
  const [codeLang, setCodeLang] = useState<'curl' | 'python' | 'js' | 'cli'>('curl');
  const [copied, setCopied] = useState('');

  const origin = typeof window !== 'undefined' ? window.location.origin : 'https://your-domain.com';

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

  const queryParams = useMemo(() => {
    const qs = new URLSearchParams();
    qs.set('latitude', lat.trim() || '31.98');
    qs.set('longitude', lon.trim() || '121.09');
    if (selectedModels.length) qs.set('models', selectedModels.join(','));
    if (selectedVars.length) qs.set('hourly', selectedVars.join(','));
    qs.set('forecast_days', String(days));
    qs.set('timezone', 'Asia/Shanghai');
    if (windUnit !== 'ms') qs.set('wind_speed_unit', windUnit);
    return qs.toString();
  }, [lat, lon, selectedModels, selectedVars, days, windUnit]);

  const publicApiUrl = `${origin}/api/v1/meteo/forecast?${queryParams}`;

  const runQuery = async (overrideParams?: string) => {
    const qs = overrideParams ?? queryParams;
    setLoading(true);
    setError('');
    const t0 = performance.now();
    try {
      const resp = await fetch(`/api/open-api/playground/forecast?${qs}`, { cache: 'no-store' });
      const body = await resp.json().catch(() => ({}));
      const latency = resp.headers.get('X-Latency-Ms') || String(Math.round(performance.now() - t0));
      const cache = resp.headers.get('X-Cache') || 'MISS';
      setMeta({ status: resp.status, latency, cache });
      if (!resp.ok) {
        setError(body.detail || body.reason || `请求失败 (${resp.status})`);
        return;
      }
      setResult(body);
    } catch (e) {
      setError(e instanceof Error ? e.message : '网络请求失败');
    } finally {
      setLoading(false);
    }
  };

  // 首次进入自动查询默认坐标，立刻出曲线
  useEffect(() => {
    void runQuery();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const handleCoordPaste = (val: string) => {
    // 支持直接粘贴 "31.98, 121.09" 自动拆分经纬度
    const parts = val.split(/[,，\s]+/).map((s) => s.trim()).filter(Boolean);
    if (parts.length === 2 && !Number.isNaN(Number(parts[0])) && !Number.isNaN(Number(parts[1]))) {
      const a = Number(parts[0]);
      const b = Number(parts[1]);
      // 中国区常见情况：纬度 15~55，经度 70~140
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

  const toggleModel = (id: string) => {
    setSelectedModels((prev) => {
      if (prev.includes(id)) {
        return prev.length > 1 ? prev.filter((x) => x !== id) : prev;
      }
      return [...prev, id];
    });
  };

  const toggleVar = (id: string) => {
    setActivePreset('');
    setSelectedVars((prev) => {
      if (prev.includes(id)) {
        return prev.length > 1 ? prev.filter((x) => x !== id) : prev;
      }
      return [...prev, id];
    });
  };

  const applyPreset = (presetId: string) => {
    const p = catalog.presets.find((x) => x.id === presetId);
    if (!p) return;
    setActivePreset(presetId);
    setSelectedVars(p.hourly);
    if (p.default_models?.length) setSelectedModels(p.default_models);
  };

  // 将 Open-Meteo 响应拆分为每个要素一张独立子图（支持多模型叠加）
  const chartBlocks = useMemo(() => {
    const hourly = result?.hourly;
    const units = result?.hourly_units || {};
    if (!hourly || !Array.isArray(hourly.time)) return [];
    const times: string[] = hourly.time;

    const blocks: { varId: string; title: string; unit: string; barMode: boolean; series: ChartSeries[] }[] = [];
    for (const v of selectedVars) {
      const series: ChartSeries[] = [];
      selectedModels.forEach((m, mIdx) => {
        const keyWithModel = `${v}_${m}`;
        const rawArr = hourly[keyWithModel] ?? (selectedModels.length === 1 ? hourly[v] : undefined);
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
        const unit = units[v] || units[`${v}_${selectedModels[0]}`] || varMetaMap[v]?.unit || '';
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
  }, [result, selectedVars, selectedModels, modelNameMap, varMetaMap]);

  // 顶部 KPI：取第一个选中要素的主模型统计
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

  const codeSnippets = useMemo(() => {
    const curl = `curl -sS "${publicApiUrl}" \\\n  -H "Authorization: Bearer <YOUR_API_KEY>"`;
    const python = `import requests\n\nresp = requests.get(\n    "${origin}/api/v1/meteo/forecast",\n    headers={"Authorization": "Bearer <YOUR_API_KEY>"},\n    params={\n        "latitude": ${lat || '31.98'},\n        "longitude": ${lon || '121.09'},\n        "models": "${selectedModels.join(',')}",\n        "hourly": "${selectedVars.join(',')}",\n        "forecast_days": ${days},\n        "timezone": "Asia/Shanghai",\n    },\n    timeout=20,\n)\ndata = resp.json()\nprint(data["hourly"]["time"][:5])`;
    const js = `const res = await fetch("${publicApiUrl}", {\n  headers: { Authorization: "Bearer <YOUR_API_KEY>" },\n});\nconst data = await res.json();\nconsole.log(data.hourly);`;
    const cli = `qc-meteo forecast \\\n  --lat ${lat || '31.98'} --lon ${lon || '121.09'} \\\n  --model "${selectedModels.join(',')}" \\\n  --hourly "${selectedVars.join(',')}" \\\n  --days ${days} --format csv --output forecast.csv`;
    return { curl, python, js, cli };
  }, [publicApiUrl, origin, lat, lon, selectedModels, selectedVars, days]);

  const copyText = async (label: string, text: string) => {
    try {
      await navigator.clipboard.writeText(text);
      setCopied(label);
      setTimeout(() => setCopied(''), 1800);
    } catch {
      /* ignore */
    }
  };

  const exportCsv = () => {
    const hourly = result?.hourly;
    if (!hourly || !Array.isArray(hourly.time)) return;
    const keys = ['time', ...Object.keys(hourly).filter((k) => k !== 'time')];
    const lines = [keys.join(',')];
    for (let i = 0; i < hourly.time.length; i++) {
      lines.push(keys.map((k) => hourly[k]?.[i] ?? '').join(','));
    }
    const blob = new Blob([lines.join('\n')], { type: 'text/csv;charset=utf-8' });
    const a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = `meteo_${lat}_${lon}_${days}d.csv`;
    a.click();
    URL.revokeObjectURL(a.href);
  };

  const exportJson = () => {
    if (!result) return;
    const blob = new Blob([JSON.stringify(result, null, 2)], { type: 'application/json;charset=utf-8' });
    const a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = `meteo_${lat}_${lon}_${days}d.json`;
    a.click();
    URL.revokeObjectURL(a.href);
  };

  const hourlyTimes: string[] = result?.hourly?.time || [];
  const tableColumns = useMemo(() => {
    if (!result?.hourly) return [];
    return Object.keys(result.hourly).filter((k) => k !== 'time').slice(0, 8);
  }, [result]);

  return (
    <div className="oa-pg-layout">
      {/* 左侧参数控制面板 */}
      <aside className="oa-card oa-pg-sidebar">
        <div className="oa-pg-section">
          <div className="oa-label">目标坐标（支持直接粘贴 "纬度, 经度"）</div>
          <div className="oa-coord-grid">
            <div>
              <span className="oa-model-meta">纬度 Latitude</span>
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
              <span className="oa-model-meta">经度 Longitude</span>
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

        <div className="oa-pg-section">
          <div className="oa-label">数值预报模型（可多选叠加对比）</div>
          <div className="oa-model-grid">
            {catalog.models.map((m) => (
              <button
                key={m.id}
                type="button"
                className={`oa-model-item ${selectedModels.includes(m.id) ? 'active' : ''}`}
                onClick={() => toggleModel(m.id)}
              >
                <span className="oa-model-name">{m.name}</span>
                <span className="oa-model-meta">{m.resolution}</span>
              </button>
            ))}
          </div>
        </div>

        <div className="oa-pg-section">
          <div className="oa-label">场景一键预设</div>
          <div className="oa-chip-row">
            {catalog.presets.map((p) => (
              <button
                key={p.id}
                type="button"
                className={`oa-chip ${activePreset === p.id ? 'active' : ''}`}
                onClick={() => applyPreset(p.id)}
                title={p.description}
              >
                {p.label}
              </button>
            ))}
          </div>
        </div>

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

        <div className="oa-pg-section">
          <div className="oa-coord-grid">
            <div>
              <span className="oa-label">预报天数</span>
              <select className="oa-select" value={days} onChange={(e) => setDays(Number(e.target.value))}>
                <option value={1}>未来 1 天 (24h)</option>
                <option value={3}>未来 3 天 (72h)</option>
                <option value={7}>未来 7 天 (168h)</option>
                <option value={10}>未来 10 天 (240h)</option>
              </select>
            </div>
            <div>
              <span className="oa-label">风速单位</span>
              <select className="oa-select" value={windUnit} onChange={(e) => setWindUnit(e.target.value)}>
                <option value="ms">m/s（米/秒）</option>
                <option value="kmh">km/h（千米/时）</option>
              </select>
            </div>
          </div>
        </div>

        <button className="oa-btn oa-btn-primary" style={{ width: '100%', height: 38 }} disabled={loading} onClick={() => void runQuery()}>
          {loading ? '正在拉取自部署 Open-Meteo…' : '查询并生成曲线'}
        </button>
      </aside>

      {/* 右侧可视化与代码区 */}
      <section className="oa-pg-main">
        {/* 请求预览条 */}
        <div className="oa-url-bar">
          <span className="oa-method-badge">GET</span>
          <span className="oa-url-text" title={publicApiUrl}>{publicApiUrl}</span>
          {meta && (
            <>
              <span className={`oa-tag ${meta.status < 300 ? 'oa-tag-green' : 'oa-tag-red'} oa-num`}>{meta.status}</span>
              <span className="oa-tag oa-num">{meta.latency} ms</span>
              <span className={`oa-tag ${meta.cache === 'HIT' ? 'oa-tag-blue' : ''}`}>{meta.cache}</span>
            </>
          )}
          <div className="oa-url-actions">
            <button className="oa-btn oa-btn-sm" onClick={() => void copyText('url', publicApiUrl)}>
              {copied === 'url' ? '已复制' : '复制 URL'}
            </button>
            <button className="oa-btn oa-btn-sm" onClick={() => setShowCode((v) => !v)}>
              {showCode ? '收起代码' : '调用代码'}
            </button>
            <button className="oa-btn oa-btn-sm oa-btn-primary" onClick={onGoKeys}>
              获取 API Key
            </button>
          </div>
        </div>

        {showCode && (
          <div className="oa-card">
            <div className="oa-code-tabs">
              <div className="oa-tab-group">
                {([
                  ['curl', 'cURL'],
                  ['python', 'Python'],
                  ['js', 'JavaScript'],
                  ['cli', 'qc-meteo CLI'],
                ] as const).map(([k, label]) => (
                  <button
                    key={k}
                    type="button"
                    className={`oa-tab-btn ${codeLang === k ? 'active' : ''}`}
                    onClick={() => setCodeLang(k)}
                  >
                    {label}
                  </button>
                ))}
              </div>
              <button className="oa-btn oa-btn-sm" onClick={() => void copyText('code', codeSnippets[codeLang])}>
                {copied === 'code' ? '已复制代码' : '复制代码'}
              </button>
            </div>
            <pre className="oa-code-block">{codeSnippets[codeLang]}</pre>
          </div>
        )}

        {error && <div className="oa-alert-err">{error}</div>}

        {/* 关键指标 KPI 条 */}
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
              <span className="oa-kpi-sub">未来 {days} 天区间最低</span>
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

        {/* 视图切换与导出工具栏 */}
        <div className="oa-card" style={{ padding: '12px 16px' }}>
          <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 12, flexWrap: 'wrap' }}>
            <div className="oa-tab-group">
              <button type="button" className={`oa-tab-btn ${viewTab === 'chart' ? 'active' : ''}`} onClick={() => setViewTab('chart')}>
                交互曲线 ({chartBlocks.length})
              </button>
              <button type="button" className={`oa-tab-btn ${viewTab === 'table' ? 'active' : ''}`} onClick={() => setViewTab('table')}>
                逐时数据表
              </button>
              <button type="button" className={`oa-tab-btn ${viewTab === 'json' ? 'active' : ''}`} onClick={() => setViewTab('json')}>
                Raw JSON
              </button>
            </div>
            <div style={{ display: 'flex', gap: 8 }}>
              <button className="oa-btn oa-btn-sm" disabled={!result} onClick={exportCsv}>
                导出 CSV
              </button>
              <button className="oa-btn oa-btn-sm" disabled={!result} onClick={exportJson}>
                导出 JSON
              </button>
            </div>
          </div>
        </div>

        {/* 主结果区 */}
        {viewTab === 'chart' && (
          <div className="oa-chart-stack">
            {chartBlocks.length === 0 && !loading && (
              <div className="oa-card" style={{ textAlign: 'center', color: '#86909C', padding: 48 }}>
                点击左侧「查询并生成曲线」获取自部署 Open-Meteo 实时数据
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
        )}

        {viewTab === 'table' && result?.hourly && (
          <div className="oa-card" style={{ padding: 0, overflow: 'hidden' }}>
            <div className="oa-table-wrap" style={{ maxHeight: 540 }}>
              <table className="oa-table">
                <thead>
                  <tr>
                    <th>时间 (北京时间)</th>
                    {tableColumns.map((col) => (
                      <th key={col}>{col}</th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {hourlyTimes.slice(0, 120).map((ts, idx) => (
                    <tr key={ts}>
                      <td className="oa-num" style={{ whiteSpace: 'nowrap' }}>{ts.replace('T', ' ')}</td>
                      {tableColumns.map((col) => {
                        const v = result.hourly?.[col]?.[idx];
                        return (
                          <td key={col} className="oa-num">
                            {v !== null && v !== undefined ? v : '—'}
                          </td>
                        );
                      })}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        )}

        {viewTab === 'json' && result && (
          <div className="oa-card">
            <pre className="oa-code-block" style={{ maxHeight: 540 }}>
              {JSON.stringify(result, null, 2)}
            </pre>
          </div>
        )}
      </section>
    </div>
  );
}

import { useEffect, useMemo, useRef, useState } from 'react';
import OpenApiChart, { seriesColor, type ChartSeries } from './OpenApiChart';
import type { OpenApiCatalog } from './OpenApiPage';
import { fetchJson } from './net';

interface Props {
  catalog: OpenApiCatalog;
  email?: string | null;
  userToken?: string | null;
  onRequireLogin?: () => void;
  onGoAi?: () => void;
}

interface ForecastResponse {
  latitude: number;
  longitude: number;
  elevation?: number;
  timezone?: string;
  run_time?: string;
  members?: number;
  ready_steps?: number;
  total_steps?: number;
  hourly?: Record<string, any>;
  hourly_units?: Record<string, string>;
  summary?: Record<string, { mean: (number | null)[]; p10: (number | null)[]; p50: (number | null)[]; p90: (number | null)[]; min: (number | null)[]; max: (number | null)[] }>;
}

interface CityMatch {
  id: string;
  adcode: string;
  name: string;
  city: string;
  province: string;
  pinyin: string;
  latitude: number;
  longitude: number;
  display_name: string;
}

interface WarningItem {
  id: string;
  adcode: string;
  province: string;
  issuer: string;
  title: string;
  type: string;
  level: string;
  level_en: string;
  severity: number;
  issue_time: string;
  description?: string;
  defense_guide?: string;
  source_url?: string;
}

interface WarningsResponse {
  source: string;
  updated_at: string | null;
  total_active: number;
  matched: number;
  location?: CityMatch | null;
  summary: {
    by_level: { red: number; orange: number; yellow: number; blue: number };
    top_provinces: { province: string; count: number }[];
    top_types: { type: string; count: number }[];
  };
  warnings: WarningItem[];
}

interface CityWeatherResponse {
  location: {
    name: string;
    display_name: string;
    adcode?: string | null;
    latitude: number;
    longitude: number;
    elevation?: number | null;
    timezone?: string;
  };
  model: string;
  updated_at: string;
  warnings?: WarningItem[];
  now: {
    time: string;
    temp: number | null;
    feels_like: number | null;
    text: string;
    humidity: number | null;
    wind_speed: number | null;
    wind_dir: string;
    wind_scale: string;
    pressure: number | null;
    cloud: number | null;
    precipitation: number | null;
  };
  daily: {
    date: string;
    text: string;
    temp_max: number | null;
    temp_min: number | null;
    precipitation: number | null;
    wind_dir: string;
    wind_scale: string;
    sunrise?: string | null;
    sunset?: string | null;
  }[];
  hourly: {
    time: string;
    temp: number | null;
    text: string;
    wind_speed: number | null;
    precipitation: number | null;
  }[];
  indices: { id: string; name: string; level: string; advice: string }[];
}

type QueryMode = 'weather' | 'warnings' | 'forecast' | 'archive' | 'ensemble';

const ENSEMBLE_VARS = ['temperature_2m', 'wind_speed_100m', 'shortwave_radiation', 'precipitation'];

const BAR_VARS = new Set(['precipitation', 'rain', 'snowfall']);
const MAX_FORECAST_DAYS = 14;

function isoDateOffset(offsetDays: number): string {
  const d = new Date(Date.now() + offsetDays * 86400_000);
  const y = d.getFullYear();
  const m = String(d.getMonth() + 1).padStart(2, '0');
  const day = String(d.getDate()).padStart(2, '0');
  return `${y}-${m}-${day}`;
}

function hasAnyValidValue(arr: unknown): boolean {
  return Array.isArray(arr) && arr.some((v) => typeof v === 'number' && Number.isFinite(v));
}

const DEFAULT_MOBILE_CITY: CityMatch = {
  id: '101010100',
  adcode: '110000',
  name: '北京',
  city: '北京市',
  province: '北京市',
  pinyin: 'Beijing',
  latitude: 39.904,
  longitude: 116.407,
  display_name: '北京市 · 北京',
};

function isMobileViewport(): boolean {
  return typeof window !== 'undefined' && window.innerWidth <= 740;
}

function resolveInitialMode(): QueryMode {
  const valid: QueryMode[] = ['weather', 'warnings', 'forecast', 'archive', 'ensemble'];
  const hashQs = location.hash.includes('?') ? new URLSearchParams(location.hash.split('?')[1]) : null;
  const searchQs = new URLSearchParams(location.search);
  const raw = (hashQs?.get('tab') || searchQs.get('tab') || '').trim().toLowerCase() as QueryMode;
  if (valid.includes(raw)) return raw;
  return isMobileViewport() ? 'weather' : 'forecast';
}

export default function OpenApiPlayground({ catalog, email, userToken, onRequireLogin, onGoAi }: Props) {
  const initialModeRef = useRef<QueryMode | null>(null);
  if (initialModeRef.current === null) {
    initialModeRef.current = resolveInitialMode();
  }
  const initialMobileWeather = initialModeRef.current === 'weather' && isMobileViewport();
  const [queryMode, setQueryMode] = useState<QueryMode>(initialModeRef.current);
  const [lat, setLat] = useState(initialMobileWeather ? String(DEFAULT_MOBILE_CITY.latitude) : '31.98');
  const [lon, setLon] = useState(initialMobileWeather ? String(DEFAULT_MOBILE_CITY.longitude) : '121.09');
  const [cityQuery, setCityQuery] = useState('');
  const [searchCityQuery, setSearchCityQuery] = useState('');
  const cityComposingRef = useRef(false);
  const [cityHits, setCityHits] = useState<CityMatch[]>([]);
  const [selectedCity, setSelectedCity] = useState<CityMatch | null>(initialMobileWeather ? DEFAULT_MOBILE_CITY : null);
  const [mobileSidebarOpen, setMobileSidebarOpen] = useState(false);
  const [codeTab, setCodeTab] = useState<'curl' | 'python' | 'mcp' | 'json'>('curl');
  const [copiedCode, setCopiedCode] = useState('');
  const allModels = useMemo(() => catalog.models.map((m) => m.id), [catalog.models]);
  const [selectedVars, setSelectedVars] = useState<string[]>([
    'temperature_2m',
    'wind_speed_100m',
    'shortwave_radiation',
    'precipitation',
  ]);

  // ERA5 历史再分析约有 5 天发布延迟，默认查 12 天前 ~ 6 天前确保立即可出曲线
  const [startDate, setStartDate] = useState(() => isoDateOffset(-12));
  const [endDate, setEndDate] = useState(() => isoDateOffset(-6));

  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [result, setResult] = useState<ForecastResponse | null>(null);
  const [weatherResult, setWeatherResult] = useState<CityWeatherResponse | null>(null);
  const [warningsResult, setWarningsResult] = useState<WarningsResponse | null>(null);
  const [warnLevel, setWarnLevel] = useState<string>('');
  const [warnType, setWarnType] = useState<string>('');
  const [warnScopeAll, setWarnScopeAll] = useState<boolean>(true);

  const queryAbortRef = useRef<AbortController | null>(null);
  const lastQueryRef = useRef<{ url?: string; mode?: QueryMode }>({});

  useEffect(() => {
    const q = searchCityQuery.trim();
    if (!q) {
      setCityHits([]);
      return;
    }
    const abort = new AbortController();
    const timer = setTimeout(async () => {
      try {
        const data = await fetchJson<{ cities?: CityMatch[] }>(
          `/api/open-api/playground/cities?q=${encodeURIComponent(q)}&limit=8`,
          { signal: abort.signal, timeout: 8000, retries: 1 },
        );
        if (!abort.signal.aborted) {
          setCityHits(data?.cities || []);
        }
      } catch {
        /* ignore */
      }
    }, 280);
    return () => {
      clearTimeout(timer);
      abort.abort();
    };
  }, [searchCityQuery]);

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

  const buildRequestUrl = (
    mode: QueryMode,
    vars: string[],
    nextLat = lat,
    nextLon = lon,
    cityOverride: CityMatch | null | undefined = selectedCity,
    warnOpts?: { level?: string; type?: string; all?: boolean },
  ) => {
    const qs = new URLSearchParams();

    if (mode === 'warnings') {
      const useAll = warnOpts?.all ?? warnScopeAll;
      const lv = warnOpts?.level ?? warnLevel;
      const tp = warnOpts?.type ?? warnType;
      if (!useAll) {
        if (cityOverride?.adcode) {
          qs.set('adcode', cityOverride.adcode);
        } else {
          qs.set('latitude', nextLat.trim() || '31.98');
          qs.set('longitude', nextLon.trim() || '121.09');
        }
      }
      if (lv) qs.set('level', lv);
      if (tp) qs.set('type', tp);
      qs.set('limit', '60');
      return `/api/open-api/playground/warnings?${qs.toString()}`;
    }

    qs.set('timezone', 'Asia/Shanghai');

    if (mode === 'weather') {
      if (cityOverride?.adcode) {
        qs.set('adcode', cityOverride.adcode);
      } else {
        qs.set('latitude', nextLat.trim() || '31.98');
        qs.set('longitude', nextLon.trim() || '121.09');
      }
      qs.set('days', '7');
      qs.set('hours', '24');
      return `/api/open-api/playground/weather?${qs.toString()}`;
    }

    qs.set('latitude', nextLat.trim() || '31.98');
    qs.set('longitude', nextLon.trim() || '121.09');

    if (mode === 'archive') {
      qs.set('start_date', startDate);
      qs.set('end_date', endDate);
      qs.set('models', 'era5_seamless');
      qs.set('hourly', vars.join(','));
      return `/api/open-api/playground/archive?${qs.toString()}`;
    }
    if (mode === 'ensemble') {
      const ensVars = vars.filter((v) => ENSEMBLE_VARS.includes(v));
      qs.set('hourly', (ensVars.length ? ensVars : ENSEMBLE_VARS).join(','));
      qs.set('forecast_days', '7');
      return `/api/open-api/playground/ensemble?${qs.toString()}`;
    }
    if (allModels.length) qs.set('models', allModels.join(','));
    if (vars.length) qs.set('hourly', vars.join(','));
    qs.set('forecast_days', String(MAX_FORECAST_DAYS));
    return `/api/open-api/playground/forecast?${qs.toString()}`;
  };

  const runQuery = async (overrideUrl?: string, modeForReq?: QueryMode) => {
    const activeMode = modeForReq ?? queryMode;
    const url = overrideUrl ?? buildRequestUrl(activeMode, selectedVars);
    queryAbortRef.current?.abort();
    const abort = new AbortController();
    queryAbortRef.current = abort;
    lastQueryRef.current = { url, mode: activeMode };
    setLoading(true);
    setError('');
    try {
      const body = await fetchJson(url, {
        signal: abort.signal,
        cache: 'no-store',
        timeout: activeMode === 'archive' ? 65000 : 25000,
        retries: activeMode === 'archive' ? 1 : 2,
      });
      if (abort.signal.aborted) return;
      if (activeMode === 'weather') {
        setWeatherResult(body);
      } else if (activeMode === 'warnings') {
        setWarningsResult(body);
      } else {
        setResult(body);
      }
    } catch (e) {
      if (abort.signal.aborted) return;
      setError(e instanceof Error ? e.message : '网络请求失败');
      if (activeMode === 'weather') setWeatherResult(null);
      else if (activeMode === 'warnings') setWarningsResult(null);
      else setResult(null);
    } finally {
      if (!abort.signal.aborted) setLoading(false);
    }
  };

  useEffect(() => {
    void runQuery();
    return () => {
      queryAbortRef.current?.abort();
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const switchMode = (next: QueryMode) => {
    setQueryMode(next);
    let nextVars = selectedVars;
    if (next === 'ensemble') {
      const valid = selectedVars.filter((v) => ENSEMBLE_VARS.includes(v));
      nextVars = valid.length ? valid : ['temperature_2m', 'wind_speed_100m', 'shortwave_radiation'];
      setSelectedVars(nextVars);
    }
    void runQuery(buildRequestUrl(next, nextVars), next);
  };

  const switchModeRef = useRef(switchMode);
  switchModeRef.current = switchMode;

  useEffect(() => {
    const onHashChange = () => {
      if (!location.hash.startsWith('#api-playground')) return;
      const next = resolveInitialMode();
      if (next !== lastQueryRef.current.mode) {
        switchModeRef.current(next);
      }
    };
    addEventListener('hashchange', onHashChange);
    return () => removeEventListener('hashchange', onHashChange);
  }, []);

  const pickCity = (c: CityMatch) => {
    setSelectedCity(c);
    setCityQuery('');
    setCityHits([]);
    const nextLat = String(c.latitude);
    const nextLon = String(c.longitude);
    setLat(nextLat);
    setLon(nextLon);
    if (queryMode === 'warnings') {
      setWarnScopeAll(false);
      void runQuery(buildRequestUrl('warnings', selectedVars, nextLat, nextLon, c, { all: false }), 'warnings');
    } else {
      void runQuery(buildRequestUrl(queryMode, selectedVars, nextLat, nextLon, c), queryMode);
    }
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

    const blocks: { varId: string; title: string; unit: string; barMode: boolean; series: ChartSeries[] }[] = [];

    if (queryMode === 'ensemble' && result?.summary) {
      const memberCount = result.members || 51;
      for (const v of selectedVars) {
        const s = result.summary[v];
        if (!s || !hasAnyValidValue(s.mean)) continue;
        const unit = units[v] || varMetaMap[v]?.unit || '';
        blocks.push({
          varId: v,
          title: `${varMetaMap[v]?.label || v}（ECMWF ${memberCount} 成员集合）`,
          unit,
          barMode: false,
          series: [
            { id: `${v}_mean`, label: '集合均值', color: '#165DFF', values: s.mean },
            { id: `${v}_p90`, label: 'P90 上界', color: '#FF7D00', values: s.p90 },
            { id: `${v}_p10`, label: 'P10 下界', color: '#00B42A', values: s.p10 },
            { id: `${v}_max`, label: '极值最大', color: '#F53F3F', values: s.max },
            { id: `${v}_min`, label: '极值最小', color: '#722ED1', values: s.min },
          ],
        });
      }
      return blocks;
    }

    if (queryMode === 'archive') {
      for (const v of selectedVars) {
        const rawArr = hourly[v] ?? hourly[`${v}_era5_seamless`];
        if (hasAnyValidValue(rawArr)) {
          const unit = units[v] || units[`${v}_era5_seamless`] || varMetaMap[v]?.unit || '';
          blocks.push({
            varId: v,
            title: varMetaMap[v]?.label || v,
            unit,
            barMode: BAR_VARS.has(v),
            series: [{ id: `${v}_era5`, label: 'ERA5 历史再分析', color: '#165DFF', values: rawArr }],
          });
        }
      }
      return blocks;
    }

    // 数值预报：自动过滤全 null 的模型序列，仅展示有实数的模型
    for (const v of selectedVars) {
      const series: ChartSeries[] = [];
      allModels.forEach((m, mIdx) => {
        const keyWithModel = `${v}_${m}`;
        const rawArr = hourly[keyWithModel] ?? (allModels.length === 1 ? hourly[v] : undefined);
        if (hasAnyValidValue(rawArr)) {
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
  }, [result, selectedVars, allModels, modelNameMap, varMetaMap, queryMode]);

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

  const origin = typeof window !== 'undefined' ? window.location.origin : 'https://meteo.weishenai.cn';
  const prodRequest = useMemo(() => {
    const pgUrl = buildRequestUrl(queryMode, selectedVars);
    const [pgPath, rawQs = ''] = pgUrl.split('?');
    const endpointPath = pgPath.replace('/api/open-api/playground/', '/api/v1/meteo/');
    const sp = new URLSearchParams(rawQs);
    const paramsObj: Record<string, string> = {};
    sp.forEach((v, k) => {
      paramsObj[k] = v;
    });
    const fullUrl = `${origin}${endpointPath}${rawQs ? `?${rawQs}` : ''}`;
    const tokenVal = userToken || 'qc_live_YOUR_TOKEN';

    const curlArgs = Object.entries(paramsObj)
      .map(([k, v]) => (/[^\x20-\x7e]/.test(v) ? `  --data-urlencode "${k}=${v}"` : `  -d "${k}=${v}"`))
      .join(' \\\n');
    const curlSnippet = `curl -sG "${origin}${endpointPath}" \\\n${curlArgs ? `${curlArgs} \\\n` : ''}  -H "Authorization: Bearer ${tokenVal}"`;

    const pyParams = JSON.stringify(paramsObj, null, 4).replace(/\n/g, '\n    ');
    const pySnippet = `import requests\n\nresp = requests.get(\n    "${origin}${endpointPath}",\n    headers={"Authorization": "Bearer ${tokenVal}"},\n    params=${pyParams},\n    timeout=25,\n)\ndata = resp.json()\nprint(data)`;

    let mcpTool = 'get_weather_forecast';
    let mcpArgs: Record<string, unknown> = {
      latitude: Number(lat) || 31.98,
      longitude: Number(lon) || 121.09,
      models: allModels.join(','),
      hourly: selectedVars.join(','),
      forecast_days: 7,
    };
    if (queryMode === 'weather') {
      mcpTool = 'get_city_weather';
      mcpArgs = selectedCity?.name
        ? { city: selectedCity.name, days: 7, hours: 24 }
        : { latitude: Number(lat) || 31.98, longitude: Number(lon) || 121.09, days: 7, hours: 24 };
    } else if (queryMode === 'warnings') {
      mcpTool = 'get_weather_warnings';
      mcpArgs = warnScopeAll
        ? { ...(warnLevel ? { level: warnLevel } : {}), ...(warnType ? { type: warnType } : {}), limit: 20 }
        : { ...(selectedCity?.adcode ? { adcode: selectedCity.adcode } : { city: selectedCity?.name || '北京' }), detail: true };
    } else if (queryMode === 'forecast' && allModels.length > 1) {
      mcpTool = 'compare_nwp_models';
      mcpArgs = {
        latitude: Number(lat) || 31.98,
        longitude: Number(lon) || 121.09,
        variable: selectedVars[0] || 'temperature_2m',
        forecast_days: 7,
      };
    }
    const mcpPayload = JSON.stringify(
      { jsonrpc: '2.0', id: 1, method: 'tools/call', params: { name: mcpTool, arguments: mcpArgs } },
      null,
      2,
    );
    const mcpSnippet = `# Remote MCP (${origin}/api/mcp) · 工具：${mcpTool}\ncurl -sX POST "${origin}/api/mcp" \\\n  -H "Content-Type: application/json" \\\n  -H "Authorization: Bearer ${tokenVal}" \\\n  -d '${mcpPayload}'`;

    const activePayload = queryMode === 'weather' ? weatherResult : queryMode === 'warnings' ? warningsResult : result;
    const jsonPreview = activePayload ? JSON.stringify(activePayload, null, 2).slice(0, 4000) : '// 点击查询后显示返回 JSON 预览';
    return { fullUrl, curlSnippet, pySnippet, mcpSnippet, jsonPreview, activePayload };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [queryMode, selectedVars, lat, lon, selectedCity, startDate, endDate, warnLevel, warnType, warnScopeAll, userToken, weatherResult, warningsResult, result]);

  const copySnippet = async (id: string, text: string) => {
    try {
      await navigator.clipboard.writeText(text);
      setCopiedCode(id);
      setTimeout(() => setCopiedCode(''), 1800);
    } catch {
      /* ignore */
    }
  };

  const canExportCsv =
    (queryMode === 'weather' && Boolean(weatherResult?.hourly?.length || weatherResult?.daily?.length)) ||
    ((queryMode === 'forecast' || queryMode === 'archive' || queryMode === 'ensemble') && Boolean(result?.hourly?.time?.length));

  const exportCsv = () => {
    let csvText = '';
    if (queryMode === 'weather' && weatherResult) {
      const rows = weatherResult.hourly.length ? weatherResult.hourly : [];
      if (rows.length) {
        const headers = ['time', 'temp', 'feels_like', 'text', 'humidity', 'wind_speed', 'wind_dir', 'wind_scale', 'precipitation', 'cloud'];
        csvText = [
          headers.join(','),
          ...rows.map((r) => headers.map((h) => JSON.stringify((r as Record<string, unknown>)[h] ?? '')).join(',')),
        ].join('\n');
      }
    } else if (result?.hourly?.time?.length) {
      const times: string[] = result.hourly.time;
      const keys = ['time', ...Object.keys(result.hourly).filter((k) => k !== 'time')];
      csvText = [
        keys.join(','),
        ...times.map((_, i) => keys.map((k) => result.hourly?.[k]?.[i] ?? '').join(',')),
      ].join('\n');
    }
    if (!csvText) return;
    const blob = new Blob(['\uFEFF' + csvText], { type: 'text/csv;charset=utf-8;' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = `qingchuan_${queryMode}_${selectedCity?.name || `${lat}_${lon}`}.csv`;
    a.click();
    URL.revokeObjectURL(url);
  };

  return (
    <div className="oa-pg-layout">
      <button
        type="button"
        className="oa-pg-mobile-toggle"
        onClick={() => setMobileSidebarOpen((v) => !v)}
      >
        <span>
          查询位置：{selectedCity ? selectedCity.display_name : `${lat}°N, ${lon}°E`}
        </span>
        <span style={{ color: '#165DFF', fontSize: 12.5 }}>
          {mobileSidebarOpen ? '收起参数 ▲' : '切换城市 / 调参 ▼'}
        </span>
      </button>

      {/* 左侧参数面板 */}
      <aside className={`oa-card oa-pg-sidebar ${mobileSidebarOpen ? '' : 'mobile-collapsed'}`}>
        <div className="oa-pg-section">
          <div className="oa-label">
            城市搜索 / 经纬度
            {selectedCity && (
              <span style={{ fontWeight: 500, color: '#165DFF', marginLeft: 6, fontSize: 12 }}>
                {selectedCity.display_name}
              </span>
            )}
          </div>
          <div className="oa-city-search">
            <input
              className="oa-input"
              value={cityQuery}
              onCompositionStart={() => {
                cityComposingRef.current = true;
              }}
              onCompositionEnd={(e) => {
                cityComposingRef.current = false;
                const val = e.currentTarget.value;
                setCityQuery(val);
                setSearchCityQuery(val);
              }}
              onChange={(e) => {
                const val = e.target.value;
                setCityQuery(val);
                if (!cityComposingRef.current) setSearchCityQuery(val);
              }}
              placeholder="搜全国 3,577 省市区县，如 朝阳、南京、酒泉…"
            />
            {cityHits.length > 0 && (
              <div className="oa-city-dropdown">
                {cityHits.map((c) => (
                  <button key={c.id} type="button" className="oa-city-opt" onClick={() => pickCity(c)}>
                    <span>{c.display_name}</span>
                    <span className="oa-city-opt-sub oa-num">{c.adcode}</span>
                  </button>
                ))}
              </div>
            )}
          </div>
          <div className="oa-coord-grid">
            <div>
              <span className="oa-model-meta">纬度</span>
              <input
                className="oa-input oa-num"
                value={lat}
                onChange={(e) => {
                  setSelectedCity(null);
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
                  setSelectedCity(null);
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
                  setSelectedCity(null);
                  const nextLat = String(loc.latitude);
                  const nextLon = String(loc.longitude);
                  setLat(nextLat);
                  setLon(nextLon);
                  void runQuery(buildRequestUrl(queryMode, selectedVars, nextLat, nextLon, null), queryMode);
                }}
              >
                {loc.name.split(' · ')[0]}
              </button>
            ))}
          </div>
        </div>

        {queryMode === 'archive' && (
          <div className="oa-pg-section">
            <div className="oa-label">历史日期区间（ERA5 约有 5 天延迟）</div>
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
            <div className="oa-label">ECMWF IFS 51 成员（中国区 0.25°）</div>
            <div style={{ fontSize: 12, color: '#4E5969', lineHeight: 1.6 }}>
              自主直连 ECMWF Open Data（CC-BY-4.0），支持 2m 气温、100m 风速、总短波辐射、降水量。
              {result?.run_time && (
                <div className="oa-num" style={{ marginTop: 4, color: '#165DFF' }}>
                  起报：{result.run_time.replace('T', ' ').slice(0, 16)} UTC · {result.ready_steps}/{result.total_steps} 时次
                </div>
              )}
            </div>
          </div>
        )}

        {queryMode === 'warnings' && (
          <div className="oa-pg-section">
            <div className="oa-label">预警筛选</div>
            <div className="oa-chip-row" style={{ marginBottom: 10 }}>
              <button
                type="button"
                className={`oa-chip ${warnScopeAll ? 'active' : ''}`}
                onClick={() => {
                  setWarnScopeAll(true);
                  void runQuery(buildRequestUrl('warnings', selectedVars, lat, lon, selectedCity, { all: true }), 'warnings');
                }}
              >
                全国全部
              </button>
              <button
                type="button"
                className={`oa-chip ${!warnScopeAll ? 'active' : ''}`}
                onClick={() => {
                  setWarnScopeAll(false);
                  void runQuery(buildRequestUrl('warnings', selectedVars, lat, lon, selectedCity, { all: false }), 'warnings');
                }}
              >
                仅当前城市/坐标
              </button>
            </div>
            <div className="oa-var-group">
              <div className="oa-var-group-title">预警等级</div>
              <div className="oa-var-list">
                {[
                  ['', '全部'],
                  ['red', '红色'],
                  ['orange', '橙色'],
                  ['yellow', '黄色'],
                  ['blue', '蓝色'],
                ].map(([code, label]) => (
                  <button
                    key={code || 'all'}
                    type="button"
                    className={`oa-var-pill ${warnLevel === code ? 'active' : ''}`}
                    onClick={() => {
                      setWarnLevel(code);
                      void runQuery(buildRequestUrl('warnings', selectedVars, lat, lon, selectedCity, { level: code }), 'warnings');
                    }}
                  >
                    {label}
                  </button>
                ))}
              </div>
            </div>
            {warningsResult?.summary?.top_types?.length ? (
              <div className="oa-var-group" style={{ marginTop: 10 }}>
                <div className="oa-var-group-title">高频灾种</div>
                <div className="oa-var-list">
                  <button
                    type="button"
                    className={`oa-var-pill ${warnType === '' ? 'active' : ''}`}
                    onClick={() => {
                      setWarnType('');
                      void runQuery(buildRequestUrl('warnings', selectedVars, lat, lon, selectedCity, { type: '' }), 'warnings');
                    }}
                  >
                    全部
                  </button>
                  {warningsResult.summary.top_types.slice(0, 8).map((t) => (
                    <button
                      key={t.type}
                      type="button"
                      className={`oa-var-pill ${warnType === t.type ? 'active' : ''}`}
                      onClick={() => {
                        setWarnType(t.type);
                        void runQuery(buildRequestUrl('warnings', selectedVars, lat, lon, selectedCity, { type: t.type }), 'warnings');
                      }}
                    >
                      {t.type} ({t.count})
                    </button>
                  ))}
                </div>
              </div>
            ) : null}
          </div>
        )}

        {queryMode !== 'weather' && queryMode !== 'warnings' && (
          <div className="oa-pg-section">
            <div className="oa-label">逐时气象要素（已选 {selectedVars.length} 项）</div>
            {catalog.variable_groups.map((grp) => {
              const items = queryMode === 'ensemble' ? grp.items.filter((it) => ENSEMBLE_VARS.includes(it.id)) : grp.items;
              if (!items.length) return null;
              return (
                <div key={grp.id} className="oa-var-group">
                  <div className="oa-var-group-title">{grp.label}</div>
                  <div className="oa-var-list">
                    {items.map((item) => (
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
              );
            })}
          </div>
        )}

        <button className="oa-btn oa-btn-primary" style={{ width: '100%', height: 38 }} disabled={loading} onClick={() => void runQuery()}>
          {loading ? '正在查询…' : queryMode === 'weather' ? '查询城市天气' : queryMode === 'warnings' ? '刷新气象预警' : '查询并生成曲线'}
        </button>
      </aside>

      {/* 右侧可视化区 */}
      <section className="oa-pg-main">
        <div className="oa-pg-modebar">
          <div className="oa-pg-tabs" role="tablist" aria-label="接口类型">
            {(
              [
                ['forecast', '数值预报'],
                ['weather', '城市天气'],
                ['warnings', '气象预警'],
                ['archive', '历史数据'],
                ['ensemble', '集合预报'],
              ] as [QueryMode, string][]
            ).map(([id, label]) => (
              <button
                key={id}
                type="button"
                role="tab"
                aria-selected={queryMode === id}
                className={`oa-pg-tab ${queryMode === id ? 'active' : ''}`}
                onClick={() => switchMode(id)}
              >
                {label}
              </button>
            ))}
          </div>
          <span className="oa-pg-endpoint-badge">
            GET /api/v1/meteo/{queryMode}
          </span>
        </div>

        {error && (
          <div className="oa-alert-err">
            <span>{error}</span>
            <button
              type="button"
              className="oa-btn oa-btn-sm"
              onClick={() => void runQuery(lastQueryRef.current.url, lastQueryRef.current.mode)}
            >
              重试
            </button>
          </div>
        )}

        {queryMode === 'warnings' ? (
          <div className="oa-chart-stack" style={{ opacity: loading ? 0.58 : 1, transition: 'opacity 0.18s ease' }}>
            {warningsResult ? (
              <>
                <div className="oa-kpi-grid">
                  <div className="oa-kpi-card">
                    <span className="oa-kpi-label">全国当前生效</span>
                    <span className="oa-kpi-val oa-num">{warningsResult.total_active}</span>
                    <span className="oa-kpi-sub">匹配结果 {warningsResult.matched} 条</span>
                  </div>
                  <div className="oa-kpi-card">
                    <span className="oa-kpi-label">红色 / 橙色高危</span>
                    <span className="oa-kpi-val oa-num" style={{ color: '#CB2634' }}>
                      {warningsResult.summary.by_level.red} / {warningsResult.summary.by_level.orange}
                    </span>
                    <span className="oa-kpi-sub">红 {warningsResult.summary.by_level.red} · 橙 {warningsResult.summary.by_level.orange}</span>
                  </div>
                  <div className="oa-kpi-card">
                    <span className="oa-kpi-label">黄色预警</span>
                    <span className="oa-kpi-val oa-num" style={{ color: '#B27B00' }}>
                      {warningsResult.summary.by_level.yellow}
                    </span>
                    <span className="oa-kpi-sub">全国生效黄色信号</span>
                  </div>
                  <div className="oa-kpi-card">
                    <span className="oa-kpi-label">蓝色预警</span>
                    <span className="oa-kpi-val oa-num" style={{ color: '#165DFF' }}>
                      {warningsResult.summary.by_level.blue}
                    </span>
                    <span className="oa-kpi-sub">来源：{warningsResult.source}</span>
                  </div>
                </div>

                {warningsResult.warnings.length > 0 ? (
                  <div className="oa-warn-strip-list">
                    {warningsResult.warnings.map((w) => (
                      <div key={w.id} className={`oa-warn-card lv-${w.level_en || 'blue'}`}>
                        <div className="oa-warn-head">
                          <div className="oa-warn-title-row">
                            <span className={`oa-warn-badge lv-${w.level_en || 'blue'}`}>
                              {w.type} · {w.level}
                            </span>
                            <span className="oa-warn-title">{w.title}</span>
                          </div>
                          <span className="oa-warn-meta">
                            {w.issue_time.replace('T', ' ').slice(0, 16)}
                            {w.adcode ? ` · adcode ${w.adcode}` : ''}
                          </span>
                        </div>
                        {w.description && <div className="oa-warn-desc">{w.description}</div>}
                        {w.defense_guide && <div className="oa-warn-guide">防御指南：{w.defense_guide}</div>}
                      </div>
                    ))}
                  </div>
                ) : (
                  <div className="oa-card" style={{ textAlign: 'center', color: '#86909C', padding: 48 }}>
                    当前筛选条件下暂无生效气象预警
                  </div>
                )}
              </>
            ) : (
              !loading && (
                <div className="oa-card" style={{ textAlign: 'center', color: '#86909C', padding: 48 }}>
                  点击左侧「刷新气象预警」查看全国实时气象预警
                </div>
              )
            )}
          </div>
        ) : queryMode === 'weather' ? (
          <div className="oa-chart-stack" style={{ opacity: loading ? 0.58 : 1, transition: 'opacity 0.18s ease' }}>
            {weatherResult ? (
              <>
                {weatherResult.warnings && weatherResult.warnings.length > 0 && (
                  <div className="oa-warn-strip-list">
                    {weatherResult.warnings.map((w) => (
                      <div key={w.id} className={`oa-warn-card lv-${w.level_en || 'blue'}`}>
                        <div className="oa-warn-head">
                          <div className="oa-warn-title-row">
                            <span className={`oa-warn-badge lv-${w.level_en || 'blue'}`}>
                              {w.type} · {w.level}预警
                            </span>
                            <span className="oa-warn-title">{w.title}</span>
                          </div>
                          <span className="oa-warn-meta">{w.issue_time.replace('T', ' ').slice(0, 16)}</span>
                        </div>
                        {w.description && <div className="oa-warn-desc">{w.description}</div>}
                      </div>
                    ))}
                  </div>
                )}

                <div className="oa-weather-hero">
                  <div className="oa-weather-now-left">
                    <div className="oa-weather-city">
                      <span>{weatherResult.location.display_name}</span>
                      {weatherResult.location.adcode && (
                        <span className="oa-tag oa-tag-blue oa-num">adcode {weatherResult.location.adcode}</span>
                      )}
                    </div>
                    <div className="oa-weather-temp-row">
                      <span className="oa-weather-temp">
                        {weatherResult.now.temp !== null ? `${weatherResult.now.temp}°` : '—'}
                      </span>
                      <span className="oa-weather-cond">{weatherResult.now.text}</span>
                    </div>
                  </div>
                  <div className="oa-weather-meta-grid">
                    <div className="oa-weather-meta-item">
                      <span>体感温度</span>
                      <strong>{weatherResult.now.feels_like !== null ? `${weatherResult.now.feels_like} °C` : '—'}</strong>
                    </div>
                    <div className="oa-weather-meta-item">
                      <span>风向风力</span>
                      <strong>
                        {weatherResult.now.wind_dir} {weatherResult.now.wind_scale}
                      </strong>
                    </div>
                    <div className="oa-weather-meta-item">
                      <span>相对湿度</span>
                      <strong>{weatherResult.now.humidity !== null ? `${weatherResult.now.humidity}%` : '—'}</strong>
                    </div>
                    <div className="oa-weather-meta-item">
                      <span>气压 / 云量</span>
                      <strong>
                        {weatherResult.now.pressure !== null ? `${Math.round(weatherResult.now.pressure)} hPa` : '—'} ·{' '}
                        {weatherResult.now.cloud !== null ? `${weatherResult.now.cloud}%` : '—'}
                      </strong>
                    </div>
                  </div>
                </div>

                <div className="oa-weather-daily-grid">
                  {weatherResult.daily.map((d, idx) => (
                    <div key={d.date} className={`oa-weather-day-card ${idx === 0 ? 'today' : ''}`}>
                      <span className="oa-weather-day-date">{idx === 0 ? '今天' : d.date.slice(5)}</span>
                      <span className="oa-weather-day-text">{d.text}</span>
                      <span className="oa-weather-day-temp">
                        {d.temp_min ?? '—'}° / {d.temp_max ?? '—'}°
                      </span>
                      <span className="oa-weather-day-sub">
                        {d.wind_dir} {d.wind_scale}
                      </span>
                      <span className="oa-weather-day-sub">
                        {d.sunrise || '—'} - {d.sunset || '—'}
                      </span>
                    </div>
                  ))}
                </div>

                {weatherResult.hourly.length > 1 && (
                  <OpenApiChart
                    title="未来 24 小时气温趋势"
                    unit="°C"
                    times={weatherResult.hourly.map((h) => h.time)}
                    series={[
                      {
                        id: 'temp',
                        label: '气温',
                        color: '#165DFF',
                        values: weatherResult.hourly.map((h) => h.temp),
                      },
                    ]}
                  />
                )}

                <div className="oa-weather-indices">
                  {weatherResult.indices.map((idx) => (
                    <div key={idx.id} className="oa-weather-idx-card">
                      <div className="oa-weather-idx-head">
                        <span>{idx.name}指数</span>
                        <span className="oa-weather-idx-level">{idx.level}</span>
                      </div>
                      <div className="oa-weather-idx-advice">{idx.advice}</div>
                    </div>
                  ))}
                </div>
              </>
            ) : (
              !loading && (
                <div className="oa-card" style={{ textAlign: 'center', color: '#86909C', padding: 48 }}>
                  搜索城市或输入经纬度后点击「查询城市天气」
                </div>
              )
            )}
          </div>
        ) : (
          <>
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

            <div
              className="oa-chart-stack"
              style={{ opacity: loading ? 0.58 : 1, transition: 'opacity 0.18s ease' }}
            >
              {chartBlocks.length === 0 && !loading && (
                <div className="oa-card" style={{ textAlign: 'center', color: '#86909C', padding: 48 }}>
                  {result ? '当前日期区间或要素暂无有效数据，请调整日期（ERA5 需 5 天前）或要素后重试' : '点击左侧「查询并生成曲线」查看气象曲线'}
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
          </>
        )}

        {/* 当前查询生产代码 & CSV 导出 & Token 转化闭环 */}
        <div className="oa-card oa-pg-code-card">
          <div className="oa-card-head" style={{ marginBottom: 10 }}>
            <div>
              <h3 className="oa-card-title">一键复制本次查询代码</h3>
              <p className="oa-card-sub">
                {userToken
                  ? '已自动填入你的专属 API Token，复制到终端或脚本即可直接运行。'
                  : '在线调试免登录；程序/脚本调用只需 3 秒注册领取免费专属 Token。'}
              </p>
            </div>
            <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
              {canExportCsv && (
                <button type="button" className="oa-btn oa-btn-sm" onClick={exportCsv}>
                  导出 CSV
                </button>
              )}
              {!email && onRequireLogin ? (
                <button type="button" className="oa-btn oa-btn-primary oa-btn-sm" onClick={onRequireLogin}>
                  3 秒免费领 Token
                </button>
              ) : (
                onGoAi && (
                  <button type="button" className="oa-btn oa-btn-sm" onClick={onGoAi}>
                    MCP / AI 接入
                  </button>
                )
              )}
            </div>
          </div>

          <div className="oa-pg-url-bar">
            <span className="oa-tag oa-tag-blue">GET</span>
            <code>{prodRequest.fullUrl}</code>
          </div>

          <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 10, marginBottom: 8, flexWrap: 'wrap' }}>
            <div className="oa-seg-tabs" role="tablist" aria-label="代码语言">
              {(
                [
                  ['curl', 'cURL'],
                  ['python', 'Python'],
                  ['mcp', 'Remote MCP'],
                  ['json', '响应 JSON'],
                ] as ['curl' | 'python' | 'mcp' | 'json', string][]
              ).map(([id, label]) => (
                <button
                  key={id}
                  type="button"
                  role="tab"
                  aria-selected={codeTab === id}
                  className={`oa-seg-tab ${codeTab === id ? 'active' : ''}`}
                  onClick={() => setCodeTab(id)}
                >
                  {label}
                </button>
              ))}
            </div>
            <button
              type="button"
              className="oa-btn oa-btn-sm"
              onClick={() =>
                void copySnippet(
                  codeTab,
                  codeTab === 'curl'
                    ? prodRequest.curlSnippet
                    : codeTab === 'python'
                      ? prodRequest.pySnippet
                      : codeTab === 'mcp'
                        ? prodRequest.mcpSnippet
                        : prodRequest.jsonPreview,
                )
              }
            >
              {copiedCode === codeTab
                ? '已复制'
                : `复制 ${codeTab === 'curl' ? 'cURL' : codeTab === 'python' ? 'Python' : codeTab === 'mcp' ? 'MCP' : 'JSON'}`}
            </button>
          </div>

          <pre className="oa-code-block" style={{ maxHeight: 260, overflowY: 'auto', fontSize: 12 }}>
            {codeTab === 'curl'
              ? prodRequest.curlSnippet
              : codeTab === 'python'
                ? prodRequest.pySnippet
                : codeTab === 'mcp'
                  ? prodRequest.mcpSnippet
                  : prodRequest.jsonPreview}
          </pre>
        </div>
      </section>
    </div>
  );
}

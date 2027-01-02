import { useEffect, useMemo, useRef, useState } from 'react';
import CompositeMeteogram, { type CompositeSeries } from './CompositeMeteogram';
import { findCurrentHourIndex } from './compositeMeteogramMath';
import NowcastBarChart, { type NowcastPointPayload } from './NowcastBarChart';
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
    pressure?: number | null;
    humidity?: number | null;
  }[];
  indices: { id: string; name: string; level: string; advice: string }[];
}

interface SpotPriceSlot {
  start: number;
  end: number;
  label: string;
  day_ahead: number | null;
  real_time: number | null;
}

interface SpotPriceProvince {
  area_code: string;
  name: string;
  points: number;
  fetched_at?: string | null;
  summary: {
    day_ahead_avg: number | null;
    day_ahead_min: number | null;
    day_ahead_max: number | null;
    day_ahead_spread: number | null;
    day_ahead_peak_time: string | null;
    day_ahead_valley_time: string | null;
    real_time_avg: number | null;
    real_time_min: number | null;
    real_time_max: number | null;
    real_time_spread: number | null;
    rt_minus_da_avg: number | null;
  };
  slots?: SpotPriceSlot[];
}

interface SpotPriceResponse {
  date: string;
  unit: string;
  is_today?: boolean;
  province_count: number;
  provinces: SpotPriceProvince[];
  averages?: {
    area_code: string;
    area_name: string;
    day_ahead: number | null;
    real_time: number | null;
  }[];
}

interface PowerStationItem {
  id: string;
  name: string;
  short_name?: string;
  province?: string;
  city?: string;
  type: 'wind' | 'solar' | string;
  capacity_kw: number;
  latitude: number;
  longitude: number;
}

interface PowerForecastResponse {
  mode: 'regional_outlook' | 'station' | 'station_multi_model';
  generated_at?: string;
  hours?: number;
  station_count?: number;
  totals?: {
    capacity_kw?: number;
    capacity_mw?: number;
    current_mw?: number;
    peak_mw?: number;
    next_ramp_mw?: number;
    confidence?: number;
    series?: { time: string; p10_kw: number; p50_kw: number; p90_kw: number; ramp_kw: number; confidence: number }[];
  };
  alerts?: { region?: string; station_name?: string; time?: string; direction?: string; ramp_mw?: number; message?: string; severity?: string }[];
  regions?: {
    region: string;
    station_count: number;
    capacity_kw: number;
    capacity_mw?: number;
    series?: { time: string; p10_kw: number; p50_kw: number; p90_kw: number; ramp_kw: number; confidence: number }[];
  }[];
  station?: PowerStationItem;
  model?: string;
  model_name?: string;
  current?: { time?: string; power_kw?: number | null; wind_speed?: number | null; radiation?: number | null };
  hourly?: { time: string; power_kw: number | null; wind_speed?: number | null; radiation?: number | null }[];
  days?: { date: string; power_peak_kw?: number | null; energy_kwh?: number | null }[];
  models?: string[];
  forecasts?: Record<
    string,
    {
      model?: string;
      model_name?: string;
      current?: { time?: string; power_kw?: number | null };
      hourly?: { time: string; power_kw: number | null }[];
    }
  >;
}

type QueryMode = 'weather' | 'nowcast' | 'warnings' | 'forecast' | 'archive' | 'ensemble' | 'spot-price' | 'power-forecast';

const SPOT_QUICK_PROVINCES = ['江苏', '山东', '山西', '广东', '甘肃', '浙江', '蒙东', '四川', ''];
const POWER_REGIONS = ['', '西北', '华北', '东北', '华东', '华中', '华南', '西南'];
const POWER_QUICK_STATIONS = [
  { id: 'zhangbei-wind', label: '张北风电' },
  { id: 'ningxia-solar', label: '宁夏中卫光伏' },
  { id: 'nantong-solar', label: '南通通州光伏' },
  { id: 'jiuquan-wind', label: '酒泉风电' },
];
const POWER_MODELS = [
  ['ifs', 'ECMWF IFS'],
  ['aifs', 'ECMWF AIFS'],
  ['gfs', 'NOAA GFS'],
  ['grapes', 'CMA GRAPES'],
  ['all', '四模型对比'],
] as const;

const ENSEMBLE_VARS = ['temperature_2m', 'wind_speed_100m', 'shortwave_radiation', 'precipitation'];

const BAR_VARS = new Set(['precipitation', 'rain', 'snowfall']);
const NON_NEGATIVE_VAR_RE =
  /^(wind_speed|wind_gusts|precipitation|rain|snowfall|cloud_cover|relative_humidity|shortwave_radiation|direct_radiation|diffuse_radiation|direct_normal_irradiance|global_tilted_irradiance|terrestrial_radiation|visibility|uv_index|cape|snow_depth|soil_moisture)/;
const COMPOSITE_VAR_COLORS: Record<string, string> = {
  temperature_2m: '#F53F3F',
  apparent_temperature: '#FF7D00',
  dew_point_2m: '#F7BA1E',
  wind_speed_10m: '#0FC6C2',
  wind_speed_80m: '#0FC6C2',
  wind_speed_100m: '#0FC6C2',
  wind_gusts_10m: '#00B42A',
  precipitation: '#165DFF',
  rain: '#165DFF',
  snowfall: '#3491FA',
  surface_pressure: '#4E5969',
  pressure_msl: '#4E5969',
  relative_humidity_2m: '#722ED1',
  shortwave_radiation: '#FF7D00',
  direct_radiation: '#F7BA1E',
  cloud_cover: '#86909C',
};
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
  const valid: QueryMode[] = ['weather', 'nowcast', 'warnings', 'forecast', 'archive', 'ensemble', 'spot-price', 'power-forecast'];
  const hashQs = location.hash.includes('?') ? new URLSearchParams(location.hash.split('?')[1]) : null;
  const searchQs = new URLSearchParams(location.search);
  const raw = (hashQs?.get('tab') || searchQs.get('tab') || '').trim().toLowerCase();
  if (raw === 'spot' || raw === 'price') return 'spot-price';
  if (raw === 'power' || raw === 'outlook') return 'power-forecast';
  if (raw === 'precip' || raw === 'rain') return 'nowcast';
  if (valid.includes(raw as QueryMode)) return raw as QueryMode;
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
  const [nowcastResult, setNowcastResult] = useState<NowcastPointPayload | null>(null);
  const [warningsResult, setWarningsResult] = useState<WarningsResponse | null>(null);
  const [spotResult, setSpotResult] = useState<SpotPriceResponse | null>(null);
  const [powerResult, setPowerResult] = useState<PowerForecastResponse | null>(null);

  const [spotProvince, setSpotProvince] = useState<string>('江苏');
  const [spotDate, setSpotDate] = useState<string>('');
  const [activeSpotCode, setActiveSpotCode] = useState<string>('');

  const [powerScope, setPowerScope] = useState<'region' | 'station'>('region');
  const [powerRegion, setPowerRegion] = useState<string>('');
  const [powerHours, setPowerHours] = useState<number>(24);
  const [powerStationId, setPowerStationId] = useState<string>('zhangbei-wind');
  const [powerStationLabel, setPowerStationLabel] = useState<string>('张北风电');
  const [powerModel, setPowerModel] = useState<string>('ifs');
  const [stationSearchInput, setStationSearchInput] = useState<string>('');
  const [stationSearchQuery, setStationSearchQuery] = useState<string>('');
  const stationComposingRef = useRef(false);
  const [stationHits, setStationHits] = useState<PowerStationItem[]>([]);

  const [warnLevel, setWarnLevel] = useState<string>('');
  const [warnType, setWarnType] = useState<string>('');
  const [warnScopeAll, setWarnScopeAll] = useState<boolean>(true);
  const [chartLayout, setChartLayout] = useState<'composite' | 'split'>('split');
  const [compositeModel, setCompositeModel] = useState<string>('');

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

  useEffect(() => {
    const q = stationSearchQuery.trim();
    if (!q) {
      setStationHits([]);
      return;
    }
    const abort = new AbortController();
    const timer = setTimeout(async () => {
      try {
        const data = await fetchJson<{ stations?: PowerStationItem[] }>(
          `/api/v1/meteo/stations?q=${encodeURIComponent(q)}&limit=8`,
          { signal: abort.signal, timeout: 8000, retries: 1 },
        );
        if (!abort.signal.aborted) {
          setStationHits(data?.stations || []);
        }
      } catch {
        /* ignore */
      }
    }, 280);
    return () => {
      clearTimeout(timer);
      abort.abort();
    };
  }, [stationSearchQuery]);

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
    energyOpts?: {
      spotProvince?: string;
      spotDate?: string;
      powerScope?: 'region' | 'station';
      powerRegion?: string;
      powerHours?: number;
      powerStationId?: string;
      powerModel?: string;
    },
  ) => {
    const qs = new URLSearchParams();

    if (mode === 'spot-price') {
      const prov = energyOpts?.spotProvince !== undefined ? energyOpts.spotProvince : spotProvince;
      const dt = energyOpts?.spotDate !== undefined ? energyOpts.spotDate : spotDate;
      if (prov.trim()) qs.set('province', prov.trim());
      if (dt.trim()) qs.set('date', dt.trim());
      const qstr = qs.toString();
      return `/api/open-api/playground/spot-price${qstr ? `?${qstr}` : ''}`;
    }

    if (mode === 'power-forecast') {
      const scope = energyOpts?.powerScope ?? powerScope;
      if (scope === 'station') {
        const sid = (energyOpts?.powerStationId ?? powerStationId).trim() || 'zhangbei-wind';
        const mod = energyOpts?.powerModel ?? powerModel;
        qs.set('station_id', sid);
        qs.set('model', mod);
      } else {
        const reg = energyOpts?.powerRegion !== undefined ? energyOpts.powerRegion : powerRegion;
        const hrs = energyOpts?.powerHours ?? powerHours;
        qs.set('hours', String(hrs));
        if (reg.trim()) qs.set('region', reg.trim());
      }
      return `/api/open-api/playground/power-forecast?${qs.toString()}`;
    }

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

    if (mode === 'nowcast') {
      if (cityOverride?.adcode) {
        qs.set('adcode', cityOverride.adcode);
      } else {
        qs.set('latitude', nextLat.trim() || '31.98');
        qs.set('longitude', nextLon.trim() || '121.09');
      }
      return `/api/open-api/playground/nowcast?${qs.toString()}`;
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
      qs.set('hours', '48');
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
      } else if (activeMode === 'nowcast') {
        setNowcastResult(body);
      } else if (activeMode === 'warnings') {
        setWarningsResult(body);
      } else if (activeMode === 'spot-price') {
        setSpotResult(body);
        const firstCode = body?.provinces?.[0]?.area_code || '';
        setActiveSpotCode(firstCode);
      } else if (activeMode === 'power-forecast') {
        setPowerResult(body);
      } else {
        setResult(body);
      }
    } catch (e) {
      if (abort.signal.aborted) return;
      setError(e instanceof Error ? e.message : '网络请求失败');
      if (activeMode === 'weather') setWeatherResult(null);
      else if (activeMode === 'nowcast') setNowcastResult(null);
      else if (activeMode === 'warnings') setWarningsResult(null);
      else if (activeMode === 'spot-price') setSpotResult(null);
      else if (activeMode === 'power-forecast') setPowerResult(null);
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

  const forecastNowIndex = useMemo(
    () => (queryMode === 'forecast' ? findCurrentHourIndex(hourlyTimes) : null),
    [queryMode, hourlyTimes],
  );

  const compositeModels = useMemo(() => {
    if (queryMode !== 'forecast') return [];
    const ids: string[] = [];
    for (const m of allModels) {
      if (chartBlocks.some((blk) => blk.series.some((s) => s.id === `${blk.varId}_${m}`))) {
        ids.push(m);
      }
    }
    return ids;
  }, [queryMode, allModels, chartBlocks]);

  const activeCompositeModel = useMemo(() => {
    if (queryMode !== 'forecast') return '';
    if (compositeModel && compositeModels.includes(compositeModel)) return compositeModel;
    return compositeModels[0] || '';
  }, [queryMode, compositeModel, compositeModels]);

  const compositeSeries = useMemo<CompositeSeries[]>(() => {
    if (queryMode !== 'forecast' && queryMode !== 'archive') return [];
    const out: CompositeSeries[] = [];
    chartBlocks.forEach((blk, idx) => {
      const target =
        queryMode === 'forecast' && activeCompositeModel
          ? blk.series.find((s) => s.id === `${blk.varId}_${activeCompositeModel}`) || blk.series[0]
          : blk.series[0];
      if (!target) return;
      out.push({
        id: blk.varId,
        label: blk.title,
        unit: blk.unit,
        color: COMPOSITE_VAR_COLORS[blk.varId] || seriesColor(idx),
        values: target.values,
        kind: blk.barMode ? 'bar' : 'line',
        minZero: NON_NEGATIVE_VAR_RE.test(blk.varId),
        digits: blk.barMode ? 2 : 1,
      });
    });
    return out;
  }, [queryMode, chartBlocks, activeCompositeModel]);

  const weatherCompositeSeries = useMemo<CompositeSeries[]>(() => {
    const hrs = weatherResult?.hourly || [];
    if (hrs.length < 2) return [];
    const list: CompositeSeries[] = [
      {
        id: 'temp',
        label: '气温',
        unit: '°C',
        color: '#F53F3F',
        values: hrs.map((h) => h.temp),
        kind: 'line',
        digits: 1,
      },
      {
        id: 'wind_speed',
        label: '风速',
        unit: 'm/s',
        color: '#0FC6C2',
        values: hrs.map((h) => h.wind_speed),
        kind: 'line',
        minZero: true,
        digits: 1,
      },
      {
        id: 'precipitation',
        label: '降水',
        unit: 'mm',
        color: '#165DFF',
        values: hrs.map((h) => h.precipitation),
        kind: 'bar',
        minZero: true,
        digits: 2,
      },
    ];
    if (hrs.some((h) => h.pressure != null && Number.isFinite(h.pressure))) {
      list.push({
        id: 'pressure',
        label: '气压',
        unit: 'hPa',
        color: '#4E5969',
        values: hrs.map((h) => h.pressure ?? null),
        kind: 'line',
        digits: 1,
      });
    }
    if (hrs.some((h) => h.humidity != null && Number.isFinite(h.humidity))) {
      list.push({
        id: 'humidity',
        label: '湿度',
        unit: '%',
        color: '#722ED1',
        values: hrs.map((h) => h.humidity ?? null),
        kind: 'line',
        minZero: true,
        digits: 0,
        defaultHidden: true,
      });
    }
    return list;
  }, [weatherResult]);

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
    } else if (queryMode === 'nowcast') {
      mcpTool = 'get_precipitation_nowcast';
      mcpArgs = selectedCity?.adcode
        ? { adcode: selectedCity.adcode }
        : selectedCity?.name
          ? { city: selectedCity.name }
          : { latitude: Number(lat) || 31.98, longitude: Number(lon) || 121.09 };
    } else if (queryMode === 'warnings') {
      mcpTool = 'get_weather_warnings';
      mcpArgs = warnScopeAll
        ? { ...(warnLevel ? { level: warnLevel } : {}), ...(warnType ? { type: warnType } : {}), limit: 20 }
        : { ...(selectedCity?.adcode ? { adcode: selectedCity.adcode } : { city: selectedCity?.name || '北京' }), detail: true };
    } else if (queryMode === 'spot-price') {
      mcpTool = 'get_spot_price';
      mcpArgs = {
        ...(spotProvince.trim() ? { province: spotProvince.trim() } : {}),
        ...(spotDate.trim() ? { date: spotDate.trim() } : {}),
      };
    } else if (queryMode === 'power-forecast') {
      mcpTool = 'get_power_forecast';
      mcpArgs =
        powerScope === 'station'
          ? { station_id: powerStationId.trim() || 'zhangbei-wind', model: powerModel }
          : { hours: powerHours, ...(powerRegion.trim() ? { region: powerRegion.trim() } : {}) };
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

    const activePayload =
      queryMode === 'weather'
        ? weatherResult
        : queryMode === 'nowcast'
          ? nowcastResult
          : queryMode === 'warnings'
            ? warningsResult
            : queryMode === 'spot-price'
              ? spotResult
              : queryMode === 'power-forecast'
                ? powerResult
                : result;
    const jsonPreview = activePayload ? JSON.stringify(activePayload, null, 2).slice(0, 4000) : '// 点击查询后显示返回 JSON 预览';
    return { fullUrl, curlSnippet, pySnippet, mcpSnippet, jsonPreview, activePayload };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [
    queryMode,
    selectedVars,
    lat,
    lon,
    selectedCity,
    startDate,
    endDate,
    warnLevel,
    warnType,
    warnScopeAll,
    spotProvince,
    spotDate,
    powerScope,
    powerRegion,
    powerHours,
    powerStationId,
    powerModel,
    userToken,
    weatherResult,
    nowcastResult,
    warningsResult,
    spotResult,
    powerResult,
    result,
  ]);

  const copySnippet = async (id: string, text: string) => {
    try {
      await navigator.clipboard.writeText(text);
      setCopiedCode(id);
      setTimeout(() => setCopiedCode(''), 1800);
    } catch {
      /* ignore */
    }
  };

  const activeSpotProvince = useMemo(() => {
    const list = spotResult?.provinces || [];
    if (!list.length) return null;
    return list.find((p) => p.area_code === activeSpotCode) || list[0];
  }, [spotResult, activeSpotCode]);

  const canExportCsv =
    (queryMode === 'weather' && Boolean(weatherResult?.hourly?.length || weatherResult?.daily?.length)) ||
    (queryMode === 'nowcast' && Boolean(nowcastResult?.minutely?.length)) ||
    (queryMode === 'spot-price' && Boolean(activeSpotProvince?.slots?.length)) ||
    (queryMode === 'power-forecast' &&
      Boolean(
        powerResult?.totals?.series?.length ||
          powerResult?.hourly?.length ||
          (powerResult?.forecasts && Object.keys(powerResult.forecasts).length),
      )) ||
    ((queryMode === 'forecast' || queryMode === 'archive' || queryMode === 'ensemble') && Boolean(result?.hourly?.time?.length));

  const exportCsv = () => {
    let csvText = '';
    let suffix = selectedCity?.name || `${lat}_${lon}`;
    if (queryMode === 'weather' && weatherResult) {
      const rows = weatherResult.hourly.length ? weatherResult.hourly : [];
      if (rows.length) {
        const headers = ['time', 'temp', 'feels_like', 'text', 'humidity', 'wind_speed', 'wind_dir', 'wind_scale', 'precipitation', 'cloud'];
        csvText = [
          headers.join(','),
          ...rows.map((r) => headers.map((h) => JSON.stringify((r as Record<string, unknown>)[h] ?? '')).join(',')),
        ].join('\n');
      }
    } else if (queryMode === 'nowcast' && nowcastResult?.minutely?.length) {
      csvText = [
        'minute,time,rain_rate_mm_h',
        ...nowcastResult.minutely.map((m) => `${m.minute},${m.time},${m.rain_rate_mm_h}`),
      ].join('\n');
    } else if (queryMode === 'spot-price' && activeSpotProvince?.slots?.length) {
      suffix = `${activeSpotProvince.name}_${spotResult?.date || 'latest'}`;
      csvText = [
        'time,day_ahead_yuan_mwh,real_time_yuan_mwh',
        ...activeSpotProvince.slots.map((s) => `${s.label},${s.day_ahead ?? ''},${s.real_time ?? ''}`),
      ].join('\n');
    } else if (queryMode === 'power-forecast' && powerResult) {
      if (powerResult.mode === 'regional_outlook' && powerResult.totals?.series?.length) {
        suffix = powerRegion || 'china';
        csvText = [
          'time,p10_mw,p50_mw,p90_mw,ramp_mw,confidence',
          ...powerResult.totals.series.map(
            (pt) =>
              `${pt.time},${(pt.p10_kw / 1000).toFixed(2)},${(pt.p50_kw / 1000).toFixed(2)},${(pt.p90_kw / 1000).toFixed(2)},${(pt.ramp_kw / 1000).toFixed(2)},${pt.confidence}`,
          ),
        ].join('\n');
      } else if (powerResult.mode === 'station' && powerResult.hourly?.length) {
        suffix = `${powerStationId}_${powerModel}`;
        csvText = [
          'time,power_mw,wind_speed_ms,radiation_wm2',
          ...powerResult.hourly.map(
            (pt) => `${pt.time},${pt.power_kw != null ? (pt.power_kw / 1000).toFixed(3) : ''},${pt.wind_speed ?? ''},${pt.radiation ?? ''}`,
          ),
        ].join('\n');
      } else if (powerResult.mode === 'station_multi_model' && powerResult.forecasts) {
        suffix = `${powerStationId}_all_models`;
        const modelKeys = Object.keys(powerResult.forecasts);
        const baseTimes = powerResult.forecasts[modelKeys[0]]?.hourly?.map((h) => h.time) || [];
        csvText = [
          ['time', ...modelKeys.map((m) => `${m}_power_mw`)].join(','),
          ...baseTimes.map((t, i) =>
            [
              t,
              ...modelKeys.map((m) => {
                const kw = powerResult.forecasts?.[m]?.hourly?.[i]?.power_kw;
                return kw != null ? (kw / 1000).toFixed(3) : '';
              }),
            ].join(','),
          ),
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
    a.download = `qingchuan_${queryMode}_${suffix}.csv`;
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
          {queryMode === 'spot-price'
            ? `现货电价：${spotProvince || '全部 29 省'}${spotDate ? ` · ${spotDate}` : ''}`
            : queryMode === 'power-forecast'
              ? `功率预测：${powerScope === 'station' ? powerStationLabel : powerRegion || '全国态势'}`
              : `查询位置：${selectedCity ? selectedCity.display_name : `${lat}°N, ${lon}°E`}`}
        </span>
        <span style={{ color: '#165DFF', fontSize: 12.5 }}>
          {mobileSidebarOpen ? '收起参数 ▲' : '切换参数 ▼'}
        </span>
      </button>

      {/* 左侧参数面板 */}
      <aside className={`oa-card oa-pg-sidebar ${mobileSidebarOpen ? '' : 'mobile-collapsed'}`}>
        {queryMode === 'spot-price' ? (
          <>
            <div className="oa-pg-section">
              <div className="oa-label">省份 / 区域电网筛选</div>
              <input
                className="oa-input"
                value={spotProvince}
                onChange={(e) => setSpotProvince(e.target.value)}
                placeholder="如 江苏、山东、广东（留空查全部 29 省）"
              />
              <div className="oa-chip-row" style={{ marginTop: 8 }}>
                {SPOT_QUICK_PROVINCES.map((p) => (
                  <button
                    key={p || 'all'}
                    type="button"
                    className={`oa-chip ${spotProvince === p ? 'active' : ''}`}
                    onClick={() => {
                      setSpotProvince(p);
                      void runQuery(buildRequestUrl('spot-price', selectedVars, lat, lon, selectedCity, undefined, { spotProvince: p }), 'spot-price');
                    }}
                  >
                    {p || '全部 29 省'}
                  </button>
                ))}
              </div>
            </div>
            <div className="oa-pg-section">
              <div className="oa-label">交易日期（留空默认最新出清日）</div>
              <div style={{ display: 'flex', gap: 6 }}>
                <input type="date" className="oa-input oa-num" value={spotDate} onChange={(e) => setSpotDate(e.target.value)} />
                {spotDate && (
                  <button
                    type="button"
                    className="oa-btn oa-btn-sm"
                    onClick={() => {
                      setSpotDate('');
                      void runQuery(buildRequestUrl('spot-price', selectedVars, lat, lon, selectedCity, undefined, { spotDate: '' }), 'spot-price');
                    }}
                  >
                    最新
                  </button>
                )}
              </div>
            </div>
          </>
        ) : queryMode === 'power-forecast' ? (
          <>
            <div className="oa-pg-section">
              <div className="oa-label">功率预测维度</div>
              <div className="oa-chip-row">
                <button
                  type="button"
                  className={`oa-chip ${powerScope === 'region' ? 'active' : ''}`}
                  onClick={() => {
                    setPowerScope('region');
                    void runQuery(buildRequestUrl('power-forecast', selectedVars, lat, lon, selectedCity, undefined, { powerScope: 'region' }), 'power-forecast');
                  }}
                >
                  全国 / 区域态势
                </button>
                <button
                  type="button"
                  className={`oa-chip ${powerScope === 'station' ? 'active' : ''}`}
                  onClick={() => {
                    setPowerScope('station');
                    void runQuery(buildRequestUrl('power-forecast', selectedVars, lat, lon, selectedCity, undefined, { powerScope: 'station' }), 'power-forecast');
                  }}
                >
                  单站 14 天预测
                </button>
              </div>
            </div>
            {powerScope === 'region' ? (
              <>
                <div className="oa-pg-section">
                  <div className="oa-label">
                    大区筛选（
                    {powerResult?.station_count && !powerRegion
                      ? `覆盖 ${powerResult.station_count.toLocaleString('zh-CN')} 场站`
                      : '覆盖全量新能源场站'}
                    ）
                  </div>
                  <div className="oa-var-list">
                    {POWER_REGIONS.map((r) => (
                      <button
                        key={r || 'all'}
                        type="button"
                        className={`oa-var-pill ${powerRegion === r ? 'active' : ''}`}
                        onClick={() => {
                          setPowerRegion(r);
                          void runQuery(buildRequestUrl('power-forecast', selectedVars, lat, lon, selectedCity, undefined, { powerScope: 'region', powerRegion: r }), 'power-forecast');
                        }}
                      >
                        {r || '全国'}
                      </button>
                    ))}
                  </div>
                </div>
                <div className="oa-pg-section">
                  <div className="oa-label">预报时效</div>
                  <div className="oa-chip-row">
                    {[24, 48].map((h) => (
                      <button
                        key={h}
                        type="button"
                        className={`oa-chip ${powerHours === h ? 'active' : ''}`}
                        onClick={() => {
                          setPowerHours(h);
                          void runQuery(buildRequestUrl('power-forecast', selectedVars, lat, lon, selectedCity, undefined, { powerScope: 'region', powerHours: h }), 'power-forecast');
                        }}
                      >
                        未来 {h} 小时
                      </button>
                    ))}
                  </div>
                </div>
              </>
            ) : (
              <>
                <div className="oa-pg-section">
                  <div className="oa-label">
                    检索风电 / 光伏场站
                    {powerStationLabel && <span style={{ color: '#165DFF', fontWeight: 500, marginLeft: 6, fontSize: 12 }}>{powerStationLabel}</span>}
                  </div>
                  <div className="oa-city-search">
                    <input
                      className="oa-input"
                      value={stationSearchInput}
                      onCompositionStart={() => {
                        stationComposingRef.current = true;
                      }}
                      onCompositionEnd={(e) => {
                        stationComposingRef.current = false;
                        const val = e.currentTarget.value;
                        setStationSearchInput(val);
                        setStationSearchQuery(val);
                      }}
                      onChange={(e) => {
                        const val = e.target.value;
                        setStationSearchInput(val);
                        if (!stationComposingRef.current) setStationSearchQuery(val);
                      }}
                      placeholder="搜全国新能源场站，如 张北、酒泉、中卫…"
                    />
                    {stationHits.length > 0 && (
                      <div className="oa-city-dropdown">
                        {stationHits.map((st) => (
                          <button
                            key={st.id}
                            type="button"
                            className="oa-city-opt"
                            onClick={() => {
                              setPowerStationId(st.id);
                              setPowerStationLabel(st.short_name || st.name);
                              setStationSearchInput('');
                              setStationHits([]);
                              void runQuery(
                                buildRequestUrl('power-forecast', selectedVars, lat, lon, selectedCity, undefined, {
                                  powerScope: 'station',
                                  powerStationId: st.id,
                                }),
                                'power-forecast',
                              );
                            }}
                          >
                            <span>{st.short_name || st.name}</span>
                            <span className="oa-city-opt-sub oa-num">
                              {st.type === 'solar' ? '光伏' : '风电'} {(st.capacity_kw / 1000).toFixed(0)}MW
                            </span>
                          </button>
                        ))}
                      </div>
                    )}
                  </div>
                  <div className="oa-chip-row" style={{ marginTop: 8 }}>
                    {POWER_QUICK_STATIONS.map((st) => (
                      <button
                        key={st.id}
                        type="button"
                        className={`oa-chip ${powerStationId === st.id ? 'active' : ''}`}
                        onClick={() => {
                          setPowerStationId(st.id);
                          setPowerStationLabel(st.label);
                          void runQuery(
                            buildRequestUrl('power-forecast', selectedVars, lat, lon, selectedCity, undefined, {
                              powerScope: 'station',
                              powerStationId: st.id,
                            }),
                            'power-forecast',
                          );
                        }}
                      >
                        {st.label}
                      </button>
                    ))}
                  </div>
                </div>
                <div className="oa-pg-section">
                  <div className="oa-label">驱动气象模型</div>
                  <div className="oa-var-list">
                    {POWER_MODELS.map(([id, label]) => (
                      <button
                        key={id}
                        type="button"
                        className={`oa-var-pill ${powerModel === id ? 'active' : ''}`}
                        onClick={() => {
                          setPowerModel(id);
                          void runQuery(
                            buildRequestUrl('power-forecast', selectedVars, lat, lon, selectedCity, undefined, {
                              powerScope: 'station',
                              powerModel: id,
                            }),
                            'power-forecast',
                          );
                        }}
                      >
                        {label}
                      </button>
                    ))}
                  </div>
                </div>
              </>
            )}
          </>
        ) : (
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
        )}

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

        {queryMode !== 'weather' && queryMode !== 'nowcast' && queryMode !== 'warnings' && queryMode !== 'spot-price' && queryMode !== 'power-forecast' && (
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
          {loading
            ? '正在查询…'
            : queryMode === 'weather'
              ? '查询城市天气'
              : queryMode === 'nowcast'
                ? '查询短临降水'
                : queryMode === 'warnings'
                  ? '刷新气象预警'
                  : queryMode === 'spot-price'
                    ? '查询现货电价'
                    : queryMode === 'power-forecast'
                      ? '查询功率预测'
                      : '查询并生成曲线'}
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
                ['nowcast', '短临降水'],
                ['warnings', '气象预警'],
                ['archive', '历史数据'],
                ['ensemble', '集合预报'],
                ['spot-price', '现货电价'],
                ['power-forecast', '功率预测'],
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

        {queryMode === 'spot-price' ? (
          <div className="oa-chart-stack" style={{ opacity: loading ? 0.58 : 1, transition: 'opacity 0.18s ease' }}>
            {spotResult && activeSpotProvince ? (
              <>
                {spotResult.provinces.length > 1 && (
                  <div className="oa-card" style={{ padding: '12px 16px' }}>
                    <div className="oa-label" style={{ marginBottom: 8 }}>
                      已返回 {spotResult.province_count} 个省/区（交易日 {spotResult.date}，点击切换曲线）
                    </div>
                    <div className="oa-chip-row">
                      {spotResult.provinces.map((p) => (
                        <button
                          key={p.area_code}
                          type="button"
                          className={`oa-chip ${activeSpotProvince.area_code === p.area_code ? 'active' : ''}`}
                          onClick={() => setActiveSpotCode(p.area_code)}
                        >
                          {p.name}
                        </button>
                      ))}
                    </div>
                  </div>
                )}

                <div className="oa-kpi-grid">
                  <div className="oa-kpi-card">
                    <span className="oa-kpi-label">{activeSpotProvince.name} · 日前均价</span>
                    <span className="oa-kpi-val oa-num">
                      {activeSpotProvince.summary.day_ahead_avg != null ? activeSpotProvince.summary.day_ahead_avg.toFixed(1) : '—'}{' '}
                      <small style={{ fontSize: 12, color: '#86909C' }}>{spotResult.unit}</small>
                    </span>
                    <span className="oa-kpi-sub oa-num">交易日 {spotResult.date}</span>
                  </div>
                  <div className="oa-kpi-card">
                    <span className="oa-kpi-label">日前峰谷价差</span>
                    <span className="oa-kpi-val oa-num" style={{ color: '#FF7D00' }}>
                      {activeSpotProvince.summary.day_ahead_spread != null ? activeSpotProvince.summary.day_ahead_spread.toFixed(1) : '—'}{' '}
                      <small style={{ fontSize: 12, color: '#86909C' }}>{spotResult.unit}</small>
                    </span>
                    <span className="oa-kpi-sub oa-num">
                      峰 {activeSpotProvince.summary.day_ahead_peak_time || '—'} · 谷 {activeSpotProvince.summary.day_ahead_valley_time || '—'}
                    </span>
                  </div>
                  <div className="oa-kpi-card">
                    <span className="oa-kpi-label">实时均价</span>
                    <span className="oa-kpi-val oa-num">
                      {activeSpotProvince.summary.real_time_avg != null ? activeSpotProvince.summary.real_time_avg.toFixed(1) : '—'}{' '}
                      <small style={{ fontSize: 12, color: '#86909C' }}>{spotResult.unit}</small>
                    </span>
                    <span className="oa-kpi-sub oa-num">
                      实时-日前：{activeSpotProvince.summary.rt_minus_da_avg != null ? `${activeSpotProvince.summary.rt_minus_da_avg >= 0 ? '+' : ''}${activeSpotProvince.summary.rt_minus_da_avg}` : '—'}
                    </span>
                  </div>
                  <div className="oa-kpi-card">
                    <span className="oa-kpi-label">日前最高 / 最低</span>
                    <span className="oa-kpi-val oa-num" style={{ fontSize: 18 }}>
                      {activeSpotProvince.summary.day_ahead_max != null ? activeSpotProvince.summary.day_ahead_max.toFixed(0) : '—'} /{' '}
                      {activeSpotProvince.summary.day_ahead_min != null ? activeSpotProvince.summary.day_ahead_min.toFixed(0) : '—'}
                    </span>
                    <span className="oa-kpi-sub oa-num">共 {activeSpotProvince.points} 个出清时段</span>
                  </div>
                </div>

                {activeSpotProvince.slots && activeSpotProvince.slots.length > 0 ? (
                  <OpenApiChart
                    title={`${activeSpotProvince.name} 电力现货出清曲线（${spotResult.date}）`}
                    unit={spotResult.unit}
                    times={activeSpotProvince.slots.map((s) => `${spotResult.date}T${s.label}`)}
                    series={[
                      {
                        id: 'spot_da',
                        label: '日前出清价',
                        color: '#165DFF',
                        values: activeSpotProvince.slots.map((s) => s.day_ahead),
                      },
                      ...(activeSpotProvince.slots.some((s) => s.real_time !== null)
                        ? [
                            {
                              id: 'spot_rt',
                              label: '实时出清价',
                              color: '#FF7D00',
                              values: activeSpotProvince.slots.map((s) => s.real_time),
                            },
                          ]
                        : []),
                    ]}
                  />
                ) : (
                  <div className="oa-card" style={{ textAlign: 'center', color: '#86909C', padding: 36 }}>
                    该省份当日仅有日均价记录，暂无分时出清曲线
                  </div>
                )}
              </>
            ) : (
              !loading && (
                <div className="oa-card" style={{ textAlign: 'center', color: '#86909C', padding: 48 }}>
                  选择省份或日期后点击「查询现货电价」查看 29 省出清电价曲线
                </div>
              )
            )}
          </div>
        ) : queryMode === 'power-forecast' ? (
          <div className="oa-chart-stack" style={{ opacity: loading ? 0.58 : 1, transition: 'opacity 0.18s ease' }}>
            {powerResult ? (
              powerResult.mode === 'regional_outlook' ? (
                <>
                  <div className="oa-kpi-grid">
                    <div className="oa-kpi-card">
                      <span className="oa-kpi-label">{powerRegion || '全国'}纳入装机</span>
                      <span className="oa-kpi-val oa-num">
                        {powerResult.totals?.capacity_mw != null ? (powerResult.totals.capacity_mw / 1000).toFixed(1) : '—'}{' '}
                        <small style={{ fontSize: 12, color: '#86909C' }}>GW</small>
                      </span>
                      <span className="oa-kpi-sub oa-num">{powerResult.station_count?.toLocaleString('zh-CN') || 0} 个场站</span>
                    </div>
                    <div className="oa-kpi-card">
                      <span className="oa-kpi-label">当前 P50 出力</span>
                      <span className="oa-kpi-val oa-num">
                        {powerResult.totals?.current_mw != null ? powerResult.totals.current_mw.toLocaleString('zh-CN') : '—'}{' '}
                        <small style={{ fontSize: 12, color: '#86909C' }}>MW</small>
                      </span>
                      <span className="oa-kpi-sub oa-num">未来 {powerResult.hours || 24} 小时</span>
                    </div>
                    <div className="oa-kpi-card">
                      <span className="oa-kpi-label">区间峰值出力</span>
                      <span className="oa-kpi-val oa-num">
                        {powerResult.totals?.peak_mw != null ? powerResult.totals.peak_mw.toLocaleString('zh-CN') : '—'}{' '}
                        <small style={{ fontSize: 12, color: '#86909C' }}>MW</small>
                      </span>
                      <span className="oa-kpi-sub oa-num">
                        下一小时爬坡 {powerResult.totals?.next_ramp_mw != null ? `${powerResult.totals.next_ramp_mw >= 0 ? '+' : ''}${powerResult.totals.next_ramp_mw} MW` : '—'}
                      </span>
                    </div>
                    <div className="oa-kpi-card">
                      <span className="oa-kpi-label">四模型集合一致性</span>
                      <span className="oa-kpi-val oa-num" style={{ color: '#00B42A' }}>
                        {powerResult.totals?.confidence ?? '—'}%
                      </span>
                      <span className="oa-kpi-sub">爬坡预警 {powerResult.alerts?.length || 0} 条</span>
                    </div>
                  </div>

                  {(() => {
                    const targetSeries =
                      powerRegion && powerResult.regions?.[0]?.series?.length
                        ? powerResult.regions[0].series
                        : powerResult.totals?.series || [];
                    if (!targetSeries.length) return null;
                    return (
                      <OpenApiChart
                        title={`${powerRegion || '全国'}新能源四模型集合功率预测（P10 / P50 / P90）`}
                        unit="MW"
                        times={targetSeries.map((pt) => pt.time)}
                        minZero
                        series={[
                          { id: 'pf_p50', label: 'P50 中心预测', color: '#165DFF', values: targetSeries.map((pt) => Number((pt.p50_kw / 1000).toFixed(1))) },
                          { id: 'pf_p90', label: 'P90 上界', color: '#FF7D00', values: targetSeries.map((pt) => Number((pt.p90_kw / 1000).toFixed(1))) },
                          { id: 'pf_p10', label: 'P10 下界', color: '#00B42A', values: targetSeries.map((pt) => Number((pt.p10_kw / 1000).toFixed(1))) },
                        ]}
                      />
                    );
                  })()}

                  {powerResult.alerts && powerResult.alerts.length > 0 && (
                    <div className="oa-card">
                      <div className="oa-card-head" style={{ marginBottom: 10 }}>
                        <h3 className="oa-card-title">未来 6 小时区域爬坡预警</h3>
                      </div>
                      <div style={{ display: 'grid', gap: 8 }}>
                        {powerResult.alerts.slice(0, 6).map((a, idx) => (
                          <div key={idx} className="oa-pg-url-bar" style={{ marginBottom: 0, justifyContent: 'space-between' }}>
                            <span>
                              <strong>{a.station_name || a.region}</strong> · {a.message}
                            </span>
                            <span className="oa-num" style={{ color: '#86909C', fontSize: 12 }}>
                              {(a.time || '').replace('T', ' ').slice(5, 16)}
                            </span>
                          </div>
                        ))}
                      </div>
                    </div>
                  )}
                </>
              ) : (
                <>
                  <div className="oa-kpi-grid">
                    <div className="oa-kpi-card">
                      <span className="oa-kpi-label">场站名称</span>
                      <span className="oa-kpi-val" style={{ fontSize: 16 }}>
                        {powerResult.station?.short_name || powerResult.station?.name || powerStationId}
                      </span>
                      <span className="oa-kpi-sub">
                        {powerResult.station?.province || ''} · {powerResult.station?.type === 'solar' ? '光伏' : '风电'}
                      </span>
                    </div>
                    <div className="oa-kpi-card">
                      <span className="oa-kpi-label">装机容量</span>
                      <span className="oa-kpi-val oa-num">
                        {powerResult.station?.capacity_kw != null ? (powerResult.station.capacity_kw / 1000).toFixed(1) : '—'}{' '}
                        <small style={{ fontSize: 12, color: '#86909C' }}>MW</small>
                      </span>
                      <span className="oa-kpi-sub oa-num">
                        {powerResult.station?.latitude?.toFixed(2)}°N, {powerResult.station?.longitude?.toFixed(2)}°E
                      </span>
                    </div>
                    <div className="oa-kpi-card">
                      <span className="oa-kpi-label">当前预测出力</span>
                      <span className="oa-kpi-val oa-num">
                        {(() => {
                          const kw =
                            powerResult.current?.power_kw ??
                            (powerResult.forecasts ? Object.values(powerResult.forecasts)[0]?.current?.power_kw : null);
                          return kw != null ? (kw / 1000).toFixed(1) : '—';
                        })()}{' '}
                        <small style={{ fontSize: 12, color: '#86909C' }}>MW</small>
                      </span>
                      <span className="oa-kpi-sub">{powerResult.mode === 'station_multi_model' ? '四模型同台对比' : powerResult.model_name || powerModel.toUpperCase()}</span>
                    </div>
                    <div className="oa-kpi-card">
                      <span className="oa-kpi-label">单站逐时跨度</span>
                      <span className="oa-kpi-val oa-num">14 天</span>
                      <span className="oa-kpi-sub">过去 7 天回溯 + 未来 7 天预测</span>
                    </div>
                  </div>

                  {powerResult.mode === 'station' && powerResult.hourly && powerResult.hourly.length > 0 && (
                    <OpenApiChart
                      title={`${powerResult.station?.short_name || powerResult.station?.name || powerStationId} · 逐时功率预测（${powerResult.model_name || powerModel.toUpperCase()}）`}
                      unit="MW"
                      times={powerResult.hourly.map((h) => h.time)}
                      minZero
                      series={[
                        {
                          id: 'st_power',
                          label: '预测出力',
                          color: '#165DFF',
                          values: powerResult.hourly.map((h) => (h.power_kw != null ? Number((h.power_kw / 1000).toFixed(2)) : null)),
                        },
                      ]}
                    />
                  )}

                  {powerResult.mode === 'station_multi_model' && powerResult.forecasts && (() => {
                    const keys = Object.keys(powerResult.forecasts);
                    const base = powerResult.forecasts[keys[0]]?.hourly || [];
                    if (!base.length) return null;
                    return (
                      <OpenApiChart
                        title={`${powerResult.station?.short_name || powerResult.station?.name || powerStationId} · 四模型功率对比`}
                        unit="MW"
                        times={base.map((h) => h.time)}
                        minZero
                        series={keys.map((m, idx) => ({
                          id: `st_${m}`,
                          label: powerResult.forecasts?.[m]?.model_name || m.toUpperCase(),
                          color: seriesColor(idx),
                          values: (powerResult.forecasts?.[m]?.hourly || []).map((h) =>
                            h.power_kw != null ? Number((h.power_kw / 1000).toFixed(2)) : null,
                          ),
                        }))}
                      />
                    );
                  })()}
                </>
              )
            ) : (
              !loading && (
                <div className="oa-card" style={{ textAlign: 'center', color: '#86909C', padding: 48 }}>
                  选择全国/区域态势或搜索任意风电/光伏场站，点击「查询功率预测」
                </div>
              )
            )}
          </div>
        ) : queryMode === 'warnings' ? (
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

                {weatherResult.hourly.length > 1 && weatherCompositeSeries.length > 0 && (
                  <CompositeMeteogram
                    title={`未来 ${weatherResult.hourly.length} 小时综合气象趋势`}
                    times={weatherResult.hourly.map((h) => h.time)}
                    series={weatherCompositeSeries}
                    showNowLine={false}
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
        ) : queryMode === 'nowcast' ? (
          <div className="oa-chart-stack" style={{ opacity: loading ? 0.58 : 1, transition: 'opacity 0.18s ease' }}>
            {nowcastResult ? (
              <>
                <div className="oa-kpi-grid">
                  <div className="oa-kpi-card">
                    <span className="oa-kpi-label">当前雨强</span>
                    <span className="oa-kpi-val oa-num">
                      {(nowcastResult.current.is_raining ? nowcastResult.current.rain_rate_mm_h : 0).toFixed(1)}{' '}
                      <small style={{ fontSize: 12, color: '#86909C' }}>mm/h</small>
                    </span>
                    <span className="oa-kpi-sub">{nowcastResult.current.level}</span>
                  </div>
                  <div className="oa-kpi-card">
                    <span className="oa-kpi-label">未来 2h 峰值</span>
                    <span className="oa-kpi-val oa-num">
                      {(nowcastResult.stats_2h.peak_mm_h >= 0.1 ? nowcastResult.stats_2h.peak_mm_h : 0).toFixed(1)}{' '}
                      <small style={{ fontSize: 12, color: '#86909C' }}>mm/h</small>
                    </span>
                    <span className="oa-kpi-sub oa-num">
                      {nowcastResult.stats_2h.peak_in_minutes != null ? `约 ${nowcastResult.stats_2h.peak_in_minutes} 分钟后` : '未来 2 小时无明显降水'}
                    </span>
                  </div>
                  <div className="oa-kpi-card">
                    <span className="oa-kpi-label">未来 2h 累计</span>
                    <span className="oa-kpi-val oa-num">
                      {nowcastResult.stats_2h.accumulated_mm.toFixed(1)}{' '}
                      <small style={{ fontSize: 12, color: '#86909C' }}>mm</small>
                    </span>
                    <span className="oa-kpi-sub oa-num">网格 {nowcastResult.resolution_km} km</span>
                  </div>
                  <div className="oa-kpi-card">
                    <span className="oa-kpi-label">目标位置</span>
                    <span className="oa-kpi-val" style={{ fontSize: 16 }}>
                      {nowcastResult.location?.display_name || `${nowcastResult.latitude.toFixed(2)}°N, ${nowcastResult.longitude.toFixed(2)}°E`}
                    </span>
                    <span className="oa-kpi-sub oa-num">
                      {nowcastResult.obs_time
                        ? `基准 ${new Intl.DateTimeFormat('zh-CN', { timeZone: 'Asia/Shanghai', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hour12: false }).format(new Date(nowcastResult.obs_time))}`
                        : '东亚短临网格'}
                    </span>
                  </div>
                </div>

                <div className="oa-card">
                  <NowcastBarChart data={nowcastResult} />
                </div>

                {nowcastResult.hourly_48h && nowcastResult.hourly_48h.length > 1 && (
                  <OpenApiChart
                    title="未来 48 小时逐时降水融合趋势"
                    unit="mm/h"
                    times={nowcastResult.hourly_48h.map((h) =>
                      new Intl.DateTimeFormat('sv-SE', {
                        timeZone: 'Asia/Shanghai',
                        year: 'numeric',
                        month: '2-digit',
                        day: '2-digit',
                        hour: '2-digit',
                        minute: '2-digit',
                        hour12: false,
                      }).format(new Date(h.time)),
                    )}
                    barMode
                    minZero
                    series={[
                      {
                        id: 'nowcast_48h',
                        label: '融合雨强',
                        color: '#165DFF',
                        values: nowcastResult.hourly_48h.map((h) => h.rain_rate_mm_h),
                      },
                    ]}
                  />
                )}
              </>
            ) : (
              !loading && (
                <div className="oa-card" style={{ textAlign: 'center', color: '#86909C', padding: 48 }}>
                  搜索城市或输入东亚经纬度后点击「查询短临降水」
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

            {(queryMode === 'forecast' || queryMode === 'archive') && compositeSeries.length >= 2 && (
              <div className="oa-chart-toolbar">
                <div className="oa-seg-tabs" role="tablist" aria-label="图表视图">
                  <button
                    type="button"
                    role="tab"
                    aria-selected={chartLayout === 'composite'}
                    className={`oa-seg-tab ${chartLayout === 'composite' ? 'active' : ''}`}
                    onClick={() => setChartLayout('composite')}
                  >
                    综合视图
                  </button>
                  <button
                    type="button"
                    role="tab"
                    aria-selected={chartLayout === 'split'}
                    className={`oa-seg-tab ${chartLayout === 'split' ? 'active' : ''}`}
                    onClick={() => setChartLayout('split')}
                  >
                    分要素
                  </button>
                </div>
                {chartLayout === 'composite' && queryMode === 'forecast' && compositeModels.length > 1 && (
                  <div className="oa-chart-model-pills" role="group" aria-label="综合视图模型">
                    {compositeModels.map((m) => (
                      <button
                        key={m}
                        type="button"
                        className={`oa-chart-model-pill ${activeCompositeModel === m ? 'active' : ''}`}
                        aria-pressed={activeCompositeModel === m}
                        onClick={() => setCompositeModel(m)}
                      >
                        {modelNameMap[m] || m}
                      </button>
                    ))}
                  </div>
                )}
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
              {(queryMode === 'forecast' || queryMode === 'archive') &&
              chartLayout === 'composite' &&
              compositeSeries.length >= 2 ? (
                <CompositeMeteogram
                  title={
                    queryMode === 'archive'
                      ? '多要素历史综合趋势'
                      : `${modelNameMap[activeCompositeModel] || activeCompositeModel || '数值预报'} · 多要素综合趋势`
                  }
                  times={hourlyTimes}
                  series={compositeSeries}
                  showNowLine={queryMode === 'forecast'}
                />
              ) : (
                chartBlocks.map((blk) => (
                  <OpenApiChart
                    key={blk.varId}
                    title={blk.title}
                    unit={blk.unit}
                    times={hourlyTimes}
                    series={blk.series}
                    barMode={blk.barMode}
                    minZero={NON_NEGATIVE_VAR_RE.test(blk.varId)}
                    nowIndex={forecastNowIndex}
                  />
                ))
              )}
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

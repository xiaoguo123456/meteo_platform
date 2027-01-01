import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { fetchJson } from './net';
import NowcastBarChart, { type NowcastPointPayload } from './NowcastBarChart';
import type { OpenApiTab } from './OpenApiPage';
import { buildGridIntegrationSnippets, buildTileIntegrationSnippets } from './openApiRegistry';
import {
  DEFAULT_CENTER,
  EAST_ASIA_BOUNDS,
  TILE_SIZE,
  computeVisibleTiles,
  formatTileTimeCn,
  lonLatToViewportPx,
  lonLatToWorldPx,
  worldPxToLonLat,
} from './tileMapMath';

interface Props {
  userToken: string | null;
  onRequireLogin: () => void;
  onNavigateTab: (tab: OpenApiTab, hashQuery?: string) => void;
}

interface TileCatalogModel {
  id: string;
  name: string;
  resolution: string;
  kind: 'forecast' | 'observation' | 'nowcast';
  is_default: boolean;
  max_zoom: number;
  layers: string[];
  state: string;
  run_time: string | null;
  run_key: string | null;
  frame_count: number;
}

interface TileLegendStop {
  value: number;
  rgba: [number, number, number, number];
  hex: string;
}

interface TileLegend {
  layer: string;
  label: string;
  group: string;
  unit: string;
  level: string;
  kind: 'scalar' | 'vector' | 'satellite';
  min: number;
  max: number;
  supported_models: string[];
  stops: TileLegendStop[];
}

interface TileCatalogResponse {
  default_model: string;
  models: TileCatalogModel[];
  layers: TileLegend[];
}

interface TileMetaResponse {
  model: string;
  model_name: string;
  resolution: string;
  layer: string;
  layer_label: string;
  run_key: string;
  run_time: string;
  default_ts: string;
  frame_count: number;
  times: { ts: string; iso: string; phase?: 'obs' | 'nowcast' | 'blend' | 'nwp' }[];
  bounds: [number, number, number, number];
  min_zoom: number;
  max_zoom: number;
  attribution: string;
  tile_url_template: string;
  playground_tile_url_template: string;
  legend: TileLegend;
}

interface CoastlineFeatureCollection {
  type: 'FeatureCollection';
  features: {
    type: 'Feature';
    geometry: {
      type: 'LineString' | 'MultiLineString';
      coordinates: number[][] | number[][][];
    };
  }[];
}

interface DemoLayerItem {
  id: string;
  label: string;
  unit: string;
  group: '基础气象图层' | '新能源专项' | '卫星实况';
  defaultModel: string;
  supportedModels: string[];
}

type CachedTileEntry = { status: 'ok'; url: string } | { status: 'empty' };

const MAX_TILE_CACHE_ENTRIES = 1200;
const TILE_FETCH_CONCURRENCY = 8;
const PREFETCH_CONCURRENCY = 4;
const PREFETCH_LOOKAHEAD_PLAYING = 3;
const PREFETCH_LOOKAHEAD_IDLE = 1;

function playbackFrameIntervalMs(modelId: string | undefined): number {
  if (modelId === 'nowcast') return 320;
  if (modelId === 'himawari9') return 380;
  return 520;
}

async function createDecodedTileUrl(blob: Blob): Promise<string> {
  const objUrl = URL.createObjectURL(blob);
  if (typeof Image !== 'undefined') {
    const img = new Image();
    img.decoding = 'async';
    img.src = objUrl;
    if (typeof img.decode === 'function') {
      try {
        await img.decode();
      } catch {
        /* ignore decode errors in headless/older browsers */
      }
    }
  }
  return objUrl;
}

const DEMO_LAYERS: DemoLayerItem[] = [
  { id: 'precip_nowcast', label: '短临降水', unit: 'mm/h', group: '基础气象图层', defaultModel: 'nowcast', supportedModels: ['nowcast'] },
  { id: 'temperature', label: '2m 气温', unit: '°C', group: '基础气象图层', defaultModel: 'auto', supportedModels: ['ifs01', 'grapes', 'ifs025', 'aifs'] },
  { id: 'wind', label: '10m 风速', unit: 'm/s', group: '基础气象图层', defaultModel: 'auto', supportedModels: ['ifs01', 'grapes', 'ifs025', 'aifs'] },
  { id: 'precipitation', label: '时段降水', unit: 'mm', group: '基础气象图层', defaultModel: 'auto', supportedModels: ['ifs01', 'grapes', 'ifs025', 'aifs'] },
  { id: 'humidity', label: '2m 相对湿度', unit: '%', group: '基础气象图层', defaultModel: 'auto', supportedModels: ['ifs01', 'grapes', 'ifs025', 'aifs'] },
  { id: 'pressure', label: '海平面气压', unit: 'hPa', group: '基础气象图层', defaultModel: 'auto', supportedModels: ['ifs01', 'grapes', 'ifs025', 'aifs'] },
  { id: 'cloud', label: '总云量', unit: '%', group: '基础气象图层', defaultModel: 'auto', supportedModels: ['ifs01', 'grapes', 'ifs025', 'aifs'] },
  { id: 'wind_100m', label: '100m 轮毂风速', unit: 'm/s', group: '新能源专项', defaultModel: 'ifs01', supportedModels: ['ifs01'] },
  { id: 'radiation', label: '短波辐射 GHI', unit: 'W/m²', group: '新能源专项', defaultModel: 'ifs01', supportedModels: ['ifs01'] },
  { id: 'sat_truecolor', label: '葵花-9 真彩色', unit: 'RGB', group: '卫星实况', defaultModel: 'himawari9', supportedModels: ['himawari9'] },
  { id: 'sat_infrared', label: '葵花-9 红外 B13', unit: 'TBB', group: '卫星实况', defaultModel: 'himawari9', supportedModels: ['himawari9'] },
];

const DEMO_GROUPS: DemoLayerItem['group'][] = ['基础气象图层', '新能源专项', '卫星实况'];

const MODEL_SHORT_LABELS: Record<string, string> = {
  nowcast: '短临融合 4km',
  ifs01: 'ECMWF 9km',
  grapes: 'GRAPES 13km',
  ifs025: 'ECMWF 25km',
  aifs: 'AIFS 15天',
  himawari9: '葵花-9',
};

const PHASE_LABELS: Record<string, string> = {
  obs: '实况',
  nowcast: '5m外推',
  blend: '融合',
  nwp: '数值',
};

const REFERENCE_CITIES: { name: string; lon: number; lat: number }[] = [
  { name: '北京', lon: 116.41, lat: 39.9 },
  { name: '上海', lon: 121.47, lat: 31.23 },
  { name: '广州', lon: 113.26, lat: 23.13 },
  { name: '成都', lon: 104.07, lat: 30.67 },
  { name: '哈尔滨', lon: 126.63, lat: 45.75 },
  { name: '拉萨', lon: 91.11, lat: 29.65 },
  { name: '乌鲁木齐', lon: 87.62, lat: 43.83 },
  { name: '台北', lon: 121.56, lat: 25.03 },
  { name: '东京', lon: 139.69, lat: 35.69 },
  { name: '首尔', lon: 126.98, lat: 37.57 },
];

function readInitialQuery(): { model: string; layer: string } {
  if (typeof window === 'undefined') return { model: 'auto', layer: 'temperature' };
  const q = new URLSearchParams(window.location.hash.split('?')[1] || '');
  const rawLayer = q.get('layer') || 'temperature';
  const layerItem = DEMO_LAYERS.find((item) => item.id === rawLayer) ?? DEMO_LAYERS[0];
  const rawModel = q.get('model') || layerItem.defaultModel;
  const validModel =
    rawModel === 'auto' || layerItem.supportedModels.includes(rawModel)
      ? rawModel
      : layerItem.defaultModel;
  return { model: validModel, layer: layerItem.id };
}

function waitAbortable(ms: number, signal: AbortSignal): Promise<void> {
  return new Promise((resolve, reject) => {
    if (signal.aborted) {
      reject(new DOMException('Aborted', 'AbortError'));
      return;
    }
    const timer = window.setTimeout(() => {
      signal.removeEventListener('abort', onAbort);
      resolve();
    }, ms);
    const onAbort = () => {
      window.clearTimeout(timer);
      reject(new DOMException('Aborted', 'AbortError'));
    };
    signal.addEventListener('abort', onAbort, { once: true });
  });
}

let cachedCoastlines: CoastlineFeatureCollection | null = null;

export default function OpenApiTileDemo({ userToken, onRequireLogin, onNavigateTab }: Props) {
  const initial = useMemo(readInitialQuery, []);
  const [layer, setLayer] = useState(initial.layer);
  const [model, setModel] = useState(initial.model);
  const [catalog, setCatalog] = useState<TileCatalogResponse | null>(null);
  const [meta, setMeta] = useState<TileMetaResponse | null>(null);
  const [metaLoading, setMetaLoading] = useState(true);
  const [metaError, setMetaError] = useState('');
  const [frameIndex, setFrameIndex] = useState(0);
  const [sliderIndex, setSliderIndex] = useState(0);
  const [playing, setPlaying] = useState(false);

  const [center, setCenter] = useState<{ lon: number; lat: number }>({
    lon: DEFAULT_CENTER.lon,
    lat: DEFAULT_CENTER.lat,
  });
  const [zoom, setZoom] = useState<number>(DEFAULT_CENTER.zoom);
  const [opacity, setOpacity] = useState<number>(0.82);
  const [showGrid, setShowGrid] = useState<boolean>(false);
  const [pointerInfo, setPointerInfo] = useState<{ lon: number; lat: number; x: number; y: number } | null>(null);
  const [coastlines, setCoastlines] = useState<CoastlineFeatureCollection | null>(cachedCoastlines);

  // 受控瓦片缓存：精确区分 200（有图）与 204（空瓦片），429/网络波动不拉黑并自动退避重试
  const tileCacheRef = useRef<Map<string, CachedTileEntry>>(new Map());
  const inflightTilesRef = useRef<Map<string, Promise<boolean>>>(new Map());
  const protectedTileKeysRef = useRef<Set<string>>(new Set());
  const lastReadyFrameRef = useRef<{ scope: string; ts: string } | null>(null);
  const unmountedRef = useRef(false);
  const [tileVersion, setTileVersion] = useState(0);
  const [tileRetryNonce, setTileRetryNonce] = useState(0);
  const [tileWarning, setTileWarning] = useState('');
  const [tilesFetching, setTilesFetching] = useState(false);

  const [codeMode, setCodeMode] = useState<'visual' | 'data' | 'grid'>('visual');
  const [codeTab, setCodeTab] = useState<string>('amap');
  const [copied, setCopied] = useState<string>('');

  const viewportRef = useRef<HTMLDivElement>(null);
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const dragRef = useRef<{
    pointerId: number;
    startX: number;
    startY: number;
    startWorldX: number;
    startWorldY: number;
  } | null>(null);
  const [viewportSize, setViewportSize] = useState<{ w: number; h: number }>({ w: 860, h: 460 });
  const [dragging, setDragging] = useState(false);

  const [nowcastPin, setNowcastPin] = useState<{ lon: number; lat: number } | null>(null);
  const [nowcastPointData, setNowcastPointData] = useState<NowcastPointPayload | null>(null);
  const [nowcastPointLoading, setNowcastPointLoading] = useState(false);
  const [nowcastPointError, setNowcastPointError] = useState('');

  useEffect(() => {
    if (layer !== 'precip_nowcast') {
      setNowcastPin(null);
      setNowcastPointData(null);
      setNowcastPointError('');
    }
  }, [layer]);

  useEffect(() => {
    if (layer !== 'precip_nowcast' || !nowcastPin) return;
    const abort = new AbortController();
    setNowcastPointLoading(true);
    setNowcastPointError('');
    const qs = new URLSearchParams({
      latitude: nowcastPin.lat.toFixed(4),
      longitude: nowcastPin.lon.toFixed(4),
    });
    fetchJson<NowcastPointPayload>(`/api/open-api/playground/nowcast?${qs}`, {
      signal: abort.signal,
      timeout: 12000,
      retries: 1,
    })
      .then((res) => {
        if (!abort.signal.aborted) setNowcastPointData(res);
      })
      .catch((e) => {
        if (!abort.signal.aborted) {
          setNowcastPointData(null);
          setNowcastPointError(e instanceof Error ? e.message : '短临降水查询失败');
        }
      })
      .finally(() => {
        if (!abort.signal.aborted) setNowcastPointLoading(false);
      });
    return () => abort.abort();
  }, [layer, nowcastPin]);

  const origin = typeof window !== 'undefined' ? window.location.origin : 'https://meteo.weishenai.cn';
  const tokenStr = userToken || 'qc_live_YOUR_TOKEN';

  const currentLayerSpec = useMemo(
    () => DEMO_LAYERS.find((d) => d.id === layer) ?? DEMO_LAYERS[0],
    [layer],
  );

  // 组件卸载时释放所有 ObjectURL
  useEffect(() => {
    unmountedRef.current = false;
    const cache = tileCacheRef.current;
    const inflight = inflightTilesRef.current;
    return () => {
      unmountedRef.current = true;
      for (const entry of cache.values()) {
        if (entry.status === 'ok') URL.revokeObjectURL(entry.url);
      }
      cache.clear();
      inflight.clear();
    };
  }, []);

  const putTileCache = useCallback((key: string, entry: CachedTileEntry, notify = true) => {
    if (unmountedRef.current) {
      if (entry.status === 'ok') URL.revokeObjectURL(entry.url);
      return;
    }
    const cache = tileCacheRef.current;
    const prev = cache.get(key);
    if (prev && prev.status === 'ok' && (entry.status !== 'ok' || prev.url !== entry.url)) {
      URL.revokeObjectURL(prev.url);
    }
    cache.delete(key);
    cache.set(key, entry);
    if (cache.size > MAX_TILE_CACHE_ENTRIES) {
      const protectedKeys = protectedTileKeysRef.current;
      for (const oldestKey of cache.keys()) {
        if (cache.size <= MAX_TILE_CACHE_ENTRIES) break;
        if (protectedKeys.has(oldestKey)) continue;
        const oldest = cache.get(oldestKey);
        if (oldest && oldest.status === 'ok') URL.revokeObjectURL(oldest.url);
        cache.delete(oldestKey);
      }
    }
    if (notify) setTileVersion((v) => v + 1);
  }, []);

  // 拉取东亚瓦片目录
  useEffect(() => {
    const abort = new AbortController();
    fetchJson<TileCatalogResponse>('/api/open-api/playground/tile-catalog', {
      signal: abort.signal,
      timeout: 12000,
      retries: 1,
    })
      .then((res) => {
        if (!abort.signal.aborted) setCatalog(res);
      })
      .catch(() => {
        /* 目录可选，失败时直接依赖 /tile-meta */
      });
    return () => abort.abort();
  }, []);

  // 加载轻量级矢量海岸线（仅一次）
  useEffect(() => {
    if (coastlines) return;
    const abort = new AbortController();
    fetch('/coastline.geojson', { signal: abort.signal })
      .then((r) => (r.ok ? r.json() : null))
      .then((data: CoastlineFeatureCollection | null) => {
        if (!abort.signal.aborted && data?.features) {
          cachedCoastlines = data;
          setCoastlines(data);
        }
      })
      .catch(() => {
        /* 海岸线可选 */
      });
    return () => abort.abort();
  }, [coastlines]);

  // 监听视口尺寸变化
  useEffect(() => {
    const el = viewportRef.current;
    if (!el) return;
    const measure = () => {
      const rect = el.getBoundingClientRect();
      if (rect.width > 0 && rect.height > 0) {
        setViewportSize({ w: Math.round(rect.width), h: Math.round(rect.height) });
      }
    };
    measure();
    if (typeof ResizeObserver === 'undefined') return;
    const observer = new ResizeObserver(measure);
    observer.observe(el);
    return () => observer.disconnect();
  }, []);

  // 切换模型或图层时加载时间轴元数据
  const loadMeta = useCallback(
    async (targetModel: string, targetLayer: string, signal?: AbortSignal) => {
      setMetaLoading(true);
      setMetaError('');
      setTileWarning('');
      setPlaying(false);
      try {
        const qs = new URLSearchParams({ model: targetModel, layer: targetLayer });
        const data = await fetchJson<TileMetaResponse>(`/api/open-api/playground/tile-meta?${qs}`, {
          signal,
          timeout: 15000,
          retries: 1,
          cache: 'no-store',
        });
        if (signal?.aborted) return;
        setMeta(data);
        const defIdx = data.times.findIndex((t) => t.ts === data.default_ts);
        const nextIdx = defIdx >= 0 ? defIdx : 0;
        setFrameIndex(nextIdx);
        setSliderIndex(nextIdx);
        setZoom((z) => Math.min(z, data.max_zoom));
      } catch (e) {
        if (signal?.aborted) return;
        setMeta(null);
        setMetaError(e instanceof Error ? e.message : '瓦片元数据加载失败');
      } finally {
        if (!signal?.aborted) setMetaLoading(false);
      }
    },
    [],
  );

  useEffect(() => {
    const abort = new AbortController();
    void loadMeta(model, layer, abort.signal);
    return () => abort.abort();
  }, [model, layer, loadMeta]);

  // 拖动时间轴时去抖提交帧，避免每划过一格瞬发 15 个请求
  useEffect(() => {
    if (sliderIndex === frameIndex) return;
    const timer = window.setTimeout(() => {
      setFrameIndex(sliderIndex);
    }, 140);
    return () => window.clearTimeout(timer);
  }, [sliderIndex, frameIndex]);

  // 切换图层或模型并同步 hash query
  const selectLayer = (item: DemoLayerItem) => {
    setLayer(item.id);
    const nextModel = item.supportedModels.includes(model)
      ? model
      : item.defaultModel;
    setModel(nextModel);
    if (item.group === '卫星实况') {
      setCodeMode('visual');
    }
    if (typeof window !== 'undefined') {
      const qs = new URLSearchParams({ model: nextModel, layer: item.id });
      window.history.replaceState(null, '', `#api-demo?${qs}`);
    }
  };

  const selectModel = (nextModel: string) => {
    setModel(nextModel);
    if (typeof window !== 'undefined') {
      const qs = new URLSearchParams({ model: nextModel, layer });
      window.history.replaceState(null, '', `#api-demo?${qs}`);
    }
  };

  const activeFrame = meta?.times[frameIndex] ?? meta?.times[0] ?? null;
  const displayedFrame = meta?.times[sliderIndex] ?? activeFrame;
  const effectiveModel = meta?.model ?? (model === 'auto' ? 'ifs01' : model);
  const maxZoom = meta?.max_zoom ?? (currentLayerSpec.group === '卫星实况' ? 6 : 8);

  const visibleTiles = useMemo(
    () => computeVisibleTiles(center.lon, center.lat, zoom, viewportSize.w, viewportSize.h),
    [center.lon, center.lat, zoom, viewportSize.w, viewportSize.h],
  );

  const eastAsiaCoords = useMemo(
    () => visibleTiles.filter((t) => t.inEastAsia),
    [visibleTiles],
  );

  const eastAsiaTiles = useMemo(
    () =>
      !meta || !activeFrame
        ? []
        : eastAsiaCoords.map((t) => ({
            ...t,
            src: `/api/open-api/playground/tiles/${meta.model}/${meta.layer}/${meta.run_key}/${activeFrame.ts}/${t.z}/${t.x}/${t.y}.webp`,
          })),
    [meta, activeFrame, eastAsiaCoords],
  );

  // 可取消的限并发瓦片拉取器：支持复用预取在途请求、离屏解码，并区分 204 空瓦片与 429/弱网波动
  useEffect(() => {
    if (!eastAsiaTiles.length) {
      setTilesFetching(false);
      return;
    }
    const missing = eastAsiaTiles
      .map((t) => t.src)
      .filter((src) => !tileCacheRef.current.has(src));

    if (!missing.length) {
      setTilesFetching(false);
      setTileWarning('');
      return;
    }

    const abort = new AbortController();
    let cursor = 0;
    let failedCount = 0;
    let hitRateLimit = false;
    setTilesFetching(true);
    setTileWarning('');

    const fetchOne = async (src: string) => {
      if (tileCacheRef.current.has(src)) return;
      const inflight = inflightTilesRef.current.get(src);
      if (inflight) {
        await inflight;
        if (abort.signal.aborted) return;
        if (tileCacheRef.current.has(src)) {
          setTileVersion((v) => v + 1);
          return;
        }
      }

      for (let attempt = 0; attempt < 3; attempt += 1) {
        if (abort.signal.aborted) return;
        try {
          const resp = await fetch(src, { signal: abort.signal });
          if (abort.signal.aborted) return;
          if (resp.status === 204) {
            putTileCache(src, { status: 'empty' }, true);
            return;
          }
          if (resp.ok) {
            const blob = await resp.blob();
            if (abort.signal.aborted) return;
            const objUrl = await createDecodedTileUrl(blob);
            if (abort.signal.aborted) {
              putTileCache(src, { status: 'ok', url: objUrl }, false);
              return;
            }
            putTileCache(src, { status: 'ok', url: objUrl }, true);
            return;
          }
          if (resp.status === 429) {
            hitRateLimit = true;
            if (attempt < 2) {
              await waitAbortable(1400 * (attempt + 1), abort.signal);
              continue;
            }
            failedCount += 1;
            return;
          }
          if (resp.status >= 500 && attempt < 2) {
            await waitAbortable(700 * (attempt + 1), abort.signal);
            continue;
          }
          failedCount += 1;
          return;
        } catch (err) {
          if (abort.signal.aborted || (err instanceof DOMException && err.name === 'AbortError')) {
            return;
          }
          if (attempt < 2) {
            try {
              await waitAbortable(700 * (attempt + 1), abort.signal);
            } catch {
              return;
            }
            continue;
          }
          failedCount += 1;
          return;
        }
      }
    };

    const workerCount = Math.min(TILE_FETCH_CONCURRENCY, missing.length);
    const workers = Array.from({ length: workerCount }, async () => {
      while (!abort.signal.aborted && cursor < missing.length) {
        const idx = cursor;
        cursor += 1;
        await fetchOne(missing[idx]);
      }
    });

    void Promise.all(workers).finally(() => {
      if (abort.signal.aborted) return;
      setTilesFetching(false);
      if (failedCount > 0) {
        setTileWarning(
          hitRateLimit
            ? `有 ${failedCount} 块瓦片触发限流，请稍候点击重试`
            : `有 ${failedCount} 块瓦片加载失败，请点击重试`,
        );
      } else {
        setTileWarning('');
      }
    });

    return () => {
      abort.abort();
    };
  }, [eastAsiaTiles, putTileCache, tileRetryNonce]);

  const { settledCount, frameReady, allEmpty } = useMemo(() => {
    void tileVersion;
    if (!eastAsiaTiles.length) {
      return { settledCount: 0, frameReady: false, allEmpty: false };
    }
    let settled = 0;
    let empty = 0;
    for (const t of eastAsiaTiles) {
      const entry = tileCacheRef.current.get(t.src);
      if (entry) {
        settled += 1;
        if (entry.status === 'empty') empty += 1;
      }
    }
    const ready = settled === eastAsiaTiles.length;
    return {
      settledCount: settled,
      frameReady: ready,
      allEmpty: ready && empty === eastAsiaTiles.length,
    };
  }, [eastAsiaTiles, tileVersion]);

  // 双缓冲显示帧：切帧或拖动时间轴时保持上一完整帧不动，等新帧所有瓦片解码就绪后一次性切换
  const currentScope = meta ? `${meta.model}|${meta.layer}|${meta.run_key}` : '';
  if (meta && activeFrame && frameReady) {
    lastReadyFrameRef.current = { scope: currentScope, ts: activeFrame.ts };
  } else if (lastReadyFrameRef.current && lastReadyFrameRef.current.scope !== currentScope) {
    lastReadyFrameRef.current = null;
  }
  const renderTs =
    meta && activeFrame
      ? frameReady
        ? activeFrame.ts
        : lastReadyFrameRef.current?.scope === currentScope
          ? lastReadyFrameRef.current.ts
          : activeFrame.ts
      : null;

  const displayTiles = useMemo(
    () =>
      !meta || !renderTs
        ? []
        : eastAsiaCoords.map((t) => ({
            ...t,
            src: `/api/open-api/playground/tiles/${meta.model}/${meta.layer}/${meta.run_key}/${renderTs}/${t.z}/${t.x}/${t.y}.webp`,
          })),
    [meta, renderTs, eastAsiaCoords],
  );

  // 保护当前展示帧与目标帧的缓存键不被 LRU 回收，避免释放正在渲染的 ObjectURL
  const protectedKeys = new Set<string>();
  for (const t of eastAsiaTiles) protectedKeys.add(t.src);
  for (const t of displayTiles) protectedKeys.add(t.src);
  protectedTileKeysRef.current = protectedKeys;

  // 当前帧就绪后静默预取后续 1~3 帧（不触发额外重渲染，遇 429 自动停手）
  useEffect(() => {
    if (!frameReady || !meta || meta.times.length < 2 || !eastAsiaCoords.length || tileWarning) return;
    const lookahead = playing ? PREFETCH_LOOKAHEAD_PLAYING : PREFETCH_LOOKAHEAD_IDLE;
    const queue: string[] = [];
    for (let step = 1; step <= lookahead; step += 1) {
      const targetFrame = meta.times[(frameIndex + step) % meta.times.length];
      if (!targetFrame) continue;
      for (const t of eastAsiaCoords) {
        const src = `/api/open-api/playground/tiles/${meta.model}/${meta.layer}/${meta.run_key}/${targetFrame.ts}/${t.z}/${t.x}/${t.y}.webp`;
        if (!tileCacheRef.current.has(src) && !inflightTilesRef.current.has(src)) {
          queue.push(src);
        }
      }
    }
    if (!queue.length) return;

    let cancelled = false;
    let cursor = 0;

    const prefetchOne = (src: string): Promise<boolean> => {
      const existing = inflightTilesRef.current.get(src);
      if (existing) return existing;
      const promise = (async () => {
        try {
          const resp = await fetch(src);
          if (unmountedRef.current) return false;
          if (resp.status === 204) {
            putTileCache(src, { status: 'empty' }, false);
            return true;
          }
          if (resp.ok) {
            const blob = await resp.blob();
            if (unmountedRef.current) return false;
            const objUrl = await createDecodedTileUrl(blob);
            putTileCache(src, { status: 'ok', url: objUrl }, false);
            return true;
          }
          if (resp.status === 429) {
            cancelled = true;
          }
          return false;
        } catch {
          return false;
        } finally {
          inflightTilesRef.current.delete(src);
        }
      })();
      inflightTilesRef.current.set(src, promise);
      return promise;
    };

    const workerCount = Math.min(PREFETCH_CONCURRENCY, queue.length);
    for (let i = 0; i < workerCount; i += 1) {
      void (async () => {
        while (!cancelled && !unmountedRef.current && cursor < queue.length) {
          const idx = cursor;
          cursor += 1;
          await prefetchOne(queue[idx]);
        }
      })();
    }

    return () => {
      cancelled = true;
    };
  }, [frameReady, playing, meta, frameIndex, eastAsiaCoords, tileWarning, putTileCache]);

  // 等当前帧瓦片加载完成再推进下一帧（结合双缓冲与前瞻预取，兼顾丝滑播放与限流安全）
  useEffect(() => {
    if (!playing || !meta || meta.times.length < 2) return;
    if (tileWarning) {
      setPlaying(false);
      return;
    }
    const delay = frameReady ? playbackFrameIntervalMs(meta.model) : 4500;
    const timer = window.setTimeout(() => {
      const next = (frameIndex + 1) % meta.times.length;
      setFrameIndex(next);
      setSliderIndex(next);
    }, delay);
    return () => window.clearTimeout(timer);
  }, [playing, meta, frameIndex, frameReady, tileWarning]);

  // 绘制 Canvas 经纬网格、东亚覆盖框、矢量海岸线与可选瓦片网格
  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    const dpr = typeof window !== 'undefined' ? Math.min(window.devicePixelRatio || 1, 2) : 1;
    const w = viewportSize.w;
    const h = viewportSize.h;
    canvas.width = Math.max(1, Math.round(w * dpr));
    canvas.height = Math.max(1, Math.round(h * dpr));
    const ctx = canvas.getContext('2d');
    if (!ctx) return;

    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, w, h);

    // 1. 经纬参考线
    ctx.strokeStyle = 'rgba(148, 185, 232, 0.14)';
    ctx.lineWidth = 1;
    ctx.beginPath();
    for (let lon = 60; lon <= 150; lon += 15) {
      const [xTop, yTop] = lonLatToViewportPx(lon, 65, center.lon, center.lat, zoom, w, h);
      const [xBot, yBot] = lonLatToViewportPx(lon, -5, center.lon, center.lat, zoom, w, h);
      ctx.moveTo(xTop, yTop);
      ctx.lineTo(xBot, yBot);
    }
    for (let lat = 0; lat <= 60; lat += 15) {
      const [xL, yL] = lonLatToViewportPx(60, lat, center.lon, center.lat, zoom, w, h);
      const [xR, yR] = lonLatToViewportPx(155, lat, center.lon, center.lat, zoom, w, h);
      ctx.moveTo(xL, yL);
      ctx.lineTo(xR, yR);
    }
    ctx.stroke();

    // 2. 东亚服务边界框（65°E–150°E, 0°N–60°N）
    const [bx0, by0] = lonLatToViewportPx(EAST_ASIA_BOUNDS.west, EAST_ASIA_BOUNDS.north, center.lon, center.lat, zoom, w, h);
    const [bx1, by1] = lonLatToViewportPx(EAST_ASIA_BOUNDS.east, EAST_ASIA_BOUNDS.south, center.lon, center.lat, zoom, w, h);
    ctx.save();
    ctx.strokeStyle = 'rgba(96, 165, 250, 0.55)';
    ctx.lineWidth = 1.2;
    ctx.setLineDash([5, 4]);
    ctx.strokeRect(bx0, by0, bx1 - bx0, by1 - by0);
    ctx.restore();

    // 3. 矢量海岸线
    if (coastlines?.features?.length) {
      ctx.strokeStyle = 'rgba(226, 238, 252, 0.72)';
      ctx.lineWidth = zoom >= 5 ? 1.2 : 1;
      ctx.beginPath();
      const drawLine = (coords: number[][]) => {
        let prevX = 0;
        let started = false;
        for (let i = 0; i < coords.length; i += 1) {
          const pt = coords[i];
          const [px, py] = lonLatToViewportPx(pt[0], pt[1], center.lon, center.lat, zoom, w, h);
          if (!started || Math.abs(px - prevX) > w * 0.65) {
            ctx.moveTo(px, py);
            started = true;
          } else {
            ctx.lineTo(px, py);
          }
          prevX = px;
        }
      };
      for (const feat of coastlines.features) {
        const g = feat.geometry;
        if (!g) continue;
        if (g.type === 'LineString') {
          drawLine(g.coordinates as number[][]);
        } else if (g.type === 'MultiLineString') {
          for (const line of g.coordinates as number[][][]) {
            drawLine(line);
          }
        }
      }
      ctx.stroke();
    }

    // 4. 可选 XYZ 瓦片网格与行列号
    if (showGrid) {
      ctx.strokeStyle = 'rgba(148, 191, 255, 0.45)';
      ctx.lineWidth = 1;
      ctx.font = '11px ui-monospace, SFMono-Regular, Menlo, monospace';
      for (const t of visibleTiles) {
        ctx.strokeRect(t.left + 0.5, t.top + 0.5, TILE_SIZE, TILE_SIZE);
        ctx.fillStyle = t.inEastAsia ? 'rgba(15, 23, 42, 0.68)' : 'rgba(15, 23, 42, 0.42)';
        ctx.fillRect(t.left + 6, t.top + 6, 84, 18);
        ctx.fillStyle = t.inEastAsia ? '#E2EEFF' : '#94A3B8';
        ctx.fillText(`${t.z}/${t.x}/${t.y}`, t.left + 11, t.top + 19);
      }
    }
  }, [center.lon, center.lat, zoom, viewportSize.w, viewportSize.h, coastlines, showGrid, visibleTiles]);

  // 地图拖拽交互
  const handlePointerDown = (e: React.PointerEvent<HTMLDivElement>) => {
    if (e.button !== 0) return;
    if ((e.target as HTMLElement).closest('button, .oa-demo-nowcast-card, .oa-demo-zoom-ctrl')) return;
    const [wx, wy] = lonLatToWorldPx(center.lon, center.lat, zoom);
    dragRef.current = {
      pointerId: e.pointerId,
      startX: e.clientX,
      startY: e.clientY,
      startWorldX: wx,
      startWorldY: wy,
    };
    setDragging(true);
    e.currentTarget.setPointerCapture(e.pointerId);
  };

  const handlePointerMove = (e: React.PointerEvent<HTMLDivElement>) => {
    const rect = viewportRef.current?.getBoundingClientRect();
    if (rect) {
      const localX = e.clientX - rect.left;
      const localY = e.clientY - rect.top;
      const [cx, cy] = lonLatToWorldPx(center.lon, center.lat, zoom);
      const worldX = cx - viewportSize.w / 2 + localX;
      const worldY = cy - viewportSize.h / 2 + localY;
      const [lon, lat] = worldPxToLonLat(worldX, worldY, zoom);
      const n = 1 << zoom;
      const tx = Math.max(0, Math.min(n - 1, Math.floor(worldX / TILE_SIZE)));
      const ty = Math.max(0, Math.min(n - 1, Math.floor(worldY / TILE_SIZE)));
      setPointerInfo({ lon, lat, x: tx, y: ty });
    }

    const drag = dragRef.current;
    if (!drag || drag.pointerId !== e.pointerId) return;
    const dx = e.clientX - drag.startX;
    const dy = e.clientY - drag.startY;
    const [nextLon, nextLat] = worldPxToLonLat(drag.startWorldX - dx, drag.startWorldY - dy, zoom);
    setCenter({
      lon: Math.max(55, Math.min(160, nextLon)),
      lat: Math.max(-5, Math.min(64, nextLat)),
    });
  };

  const handlePointerUp = (e: React.PointerEvent<HTMLDivElement>) => {
    const drag = dragRef.current;
    if (drag?.pointerId === e.pointerId) {
      const moved = Math.hypot(e.clientX - drag.startX, e.clientY - drag.startY);
      dragRef.current = null;
      setDragging(false);
      if (
        e.type === 'pointerup' &&
        moved < 5 &&
        layer === 'precip_nowcast' &&
        !(e.target as HTMLElement | null)?.closest('button, .oa-demo-nowcast-card, .oa-demo-zoom-ctrl')
      ) {
        const rect = viewportRef.current?.getBoundingClientRect();
        if (rect) {
          const [cx, cy] = lonLatToWorldPx(center.lon, center.lat, zoom);
          const worldX = cx - viewportSize.w / 2 + (e.clientX - rect.left);
          const worldY = cy - viewportSize.h / 2 + (e.clientY - rect.top);
          const [lon, lat] = worldPxToLonLat(worldX, worldY, zoom);
          if (
            lon >= EAST_ASIA_BOUNDS.west &&
            lon <= EAST_ASIA_BOUNDS.east &&
            lat >= EAST_ASIA_BOUNDS.south &&
            lat <= EAST_ASIA_BOUNDS.north
          ) {
            setNowcastPin({ lon, lat });
          }
        }
      }
    }
  };

  const resetView = () => {
    setCenter({ lon: DEFAULT_CENTER.lon, lat: DEFAULT_CENTER.lat });
    setZoom(DEFAULT_CENTER.zoom);
  };

  const changeZoom = (delta: number) => {
    setZoom((z) => Math.max(3, Math.min(maxZoom, z + delta)));
  };

  const jumpToDaytime = () => {
    if (!meta) return;
    const idx = meta.times.findIndex((item) => /T0[36]:00/.test(item.iso));
    if (idx >= 0) {
      setPlaying(false);
      setFrameIndex(idx);
      setSliderIndex(idx);
    }
  };

  const cityMarkers = useMemo(() => {
    return REFERENCE_CITIES.map((c) => {
      const [x, y] = lonLatToViewportPx(c.lon, c.lat, center.lon, center.lat, zoom, viewportSize.w, viewportSize.h);
      return { ...c, x, y };
    }).filter((c) => c.x >= 20 && c.x <= viewportSize.w - 20 && c.y >= 20 && c.y <= viewportSize.h - 20);
  }, [center.lon, center.lat, zoom, viewportSize.w, viewportSize.h]);

  const nowcastPinPos = useMemo(() => {
    if (!nowcastPin) return null;
    const [x, y] = lonLatToViewportPx(nowcastPin.lon, nowcastPin.lat, center.lon, center.lat, zoom, viewportSize.w, viewportSize.h);
    if (x < 0 || x > viewportSize.w || y < 0 || y > viewportSize.h) return null;
    return { x, y };
  }, [nowcastPin, center.lon, center.lat, zoom, viewportSize.w, viewportSize.h]);

  const legendGradient = useMemo(() => {
    const stops = meta?.legend?.stops ?? [];
    if (stops.length < 2) return null;
    const min = meta!.legend.min;
    const span = Math.max(1e-6, meta!.legend.max - min);
    const parts = stops.map((s) => {
      const pct = Math.max(0, Math.min(100, ((s.value - min) / span) * 100));
      return `rgb(${s.rgba[0]},${s.rgba[1]},${s.rgba[2]}) ${pct.toFixed(1)}%`;
    });
    return `linear-gradient(90deg, ${parts.join(', ')})`;
  }, [meta]);

  const codeSnippets = useMemo(() => {
    const isSat = currentLayerSpec.group === '卫星实况';
    const ctx = {
      origin,
      token: tokenStr,
      model: effectiveModel,
      layer,
      runKey: meta?.run_key || 'latest',
      ts: activeFrame?.ts || 'latest',
    };
    if (!isSat && codeMode === 'grid') {
      return buildGridIntegrationSnippets(ctx);
    }
    return buildTileIntegrationSnippets({
      ...ctx,
      mode: isSat ? 'visual' : codeMode === 'data' ? 'data' : 'visual',
      ext: codeMode === 'data' && !isSat ? 'png' : 'webp',
    });
  }, [origin, tokenStr, effectiveModel, layer, meta?.run_key, activeFrame?.ts, codeMode, currentLayerSpec.group]);

  const activeSnippet = codeSnippets.find((s) => s.id === codeTab) ?? codeSnippets[0];

  const copyCode = async () => {
    try {
      await navigator.clipboard.writeText(activeSnippet.code);
      setCopied(activeSnippet.id);
      setTimeout(() => setCopied(''), 1600);
    } catch {
      /* ignore */
    }
  };

  const modelCatalogMap = useMemo(() => {
    const map: Record<string, TileCatalogModel> = {};
    for (const m of catalog?.models ?? []) map[m.id] = m;
    return map;
  }, [catalog]);

  return (
    <div className="oa-demo-layout">
      {/* 左侧示例分类库 */}
      <aside className="oa-demo-gallery" aria-label="东亚气象瓦片图层列表">
        {DEMO_GROUPS.map((group) => (
          <div key={group} className="oa-demo-group">
            <div className="oa-demo-group-title">{group}</div>
            <div className="oa-demo-group-list">
              {DEMO_LAYERS.filter((item) => item.group === group).map((item) => {
                const isActive = item.id === layer;
                return (
                  <button
                    key={item.id}
                    type="button"
                    className={`oa-demo-layer-btn ${isActive ? 'active' : ''}`}
                    aria-pressed={isActive}
                    onClick={() => selectLayer(item)}
                  >
                    <span className="oa-demo-layer-name">{item.label}</span>
                    <span className="oa-demo-layer-unit oa-num">{item.unit}</span>
                  </button>
                );
              })}
            </div>
          </div>
        ))}

        <div className="oa-demo-gallery-foot">
          <button
            type="button"
            className="oa-btn oa-btn-sm oa-btn-full"
            onClick={() => onNavigateTab('docs', 'doc=tiles-xyz')}
          >
            查看瓦片接口文档
          </button>
          <button
            type="button"
            className="oa-btn oa-btn-sm oa-btn-full"
            onClick={() => onNavigateTab('docs', 'doc=grid-raw')}
          >
            查看原始格点文档
          </button>
        </div>
      </aside>

      {/* 右侧交互地图 + 时间轴 + SDK 接入代码 */}
      <div className="oa-demo-stage">
        {/* 顶部控制栏 */}
        <div className="oa-demo-toolbar">
          <div className="oa-demo-models" role="group" aria-label="数据源切换">
            {currentLayerSpec.supportedModels.map((mid) => {
              const isSelected = effectiveModel === mid;
              const info = modelCatalogMap[mid];
              const isReady = info ? info.frame_count > 0 : true;
              return (
                <button
                  key={mid}
                  type="button"
                  className={`oa-chip ${isSelected ? 'active' : ''}`}
                  onClick={() => selectModel(mid)}
                >
                  <span className={`oa-status-dot ${isReady ? 'ready' : 'syncing'}`} aria-hidden="true" />
                  <span>{MODEL_SHORT_LABELS[mid] || mid}</span>
                </button>
              );
            })}
          </div>

          <div className="oa-demo-controls">
            <label className="oa-demo-opacity">
              <span>透明度</span>
              <input
                type="range"
                min={20}
                max={100}
                value={Math.round(opacity * 100)}
                onChange={(e) => setOpacity(Number(e.target.value) / 100)}
                aria-label="图层透明度"
              />
              <span className="oa-num">{Math.round(opacity * 100)}%</span>
            </label>
            <button
              type="button"
              className={`oa-btn oa-btn-sm ${showGrid ? 'oa-btn-primary' : ''}`}
              onClick={() => setShowGrid((v) => !v)}
            >
              瓦片网格
            </button>
            <button type="button" className="oa-btn oa-btn-sm" onClick={resetView}>
              重置视角
            </button>
          </div>
        </div>

        {/* 实时交互东亚瓦片地图 */}
        <div className="oa-demo-map-card">
          <div
            ref={viewportRef}
            className={`oa-demo-viewport ${dragging ? 'dragging' : ''}`}
            onPointerDown={handlePointerDown}
            onPointerMove={handlePointerMove}
            onPointerUp={handlePointerUp}
            onPointerCancel={handlePointerUp}
            onPointerLeave={() => setPointerInfo(null)}
            onDoubleClick={() => changeZoom(1)}
            role="application"
            aria-label="东亚气象瓦片交互地图"
          >
            {/* XYZ 实时气象瓦片层（双缓冲就绪切换 + 复用同坐标 img 节点消除闪烁） */}
            <div className="oa-demo-tile-layer" style={{ opacity }}>
              {displayTiles.map((t) => {
                const entry = tileCacheRef.current.get(t.src);
                if (!entry || entry.status !== 'ok') return null;
                return (
                  <img
                    key={`${t.z}/${t.x}/${t.y}`}
                    src={entry.url}
                    alt=""
                    draggable={false}
                    className="oa-demo-tile-img"
                    style={{
                      left: t.left,
                      top: t.top,
                      width: TILE_SIZE,
                      height: TILE_SIZE,
                    }}
                  />
                );
              })}
            </div>

            {/* 海岸线、经纬网与可选瓦片边界 Canvas */}
            <canvas ref={canvasRef} className="oa-demo-canvas" />

            {/* 城市参考坐标点 */}
            <div className="oa-demo-cities" aria-hidden="true">
              {cityMarkers.map((c) => (
                <div key={c.name} className="oa-demo-city" style={{ left: c.x, top: c.y }}>
                  <span className="oa-demo-city-dot" />
                  <span className="oa-demo-city-name">{c.name}</span>
                </div>
              ))}
            </div>

            {nowcastPinPos && (
              <div
                className="oa-demo-nowcast-pin"
                style={{ left: nowcastPinPos.x, top: nowcastPinPos.y }}
                aria-hidden="true"
              />
            )}

            {layer === 'precip_nowcast' && nowcastPin && (
              <div
                className="oa-demo-nowcast-card"
                role="region"
                aria-label="单点 2 小时分钟级降水"
                onPointerDown={(e) => e.stopPropagation()}
              >
                <div className="oa-demo-nowcast-head">
                  <span className="oa-num">
                    {nowcastPin.lat.toFixed(2)}°N, {nowcastPin.lon.toFixed(2)}°E
                  </span>
                  <button
                    type="button"
                    className="oa-demo-nowcast-close"
                    aria-label="关闭单点短临卡片"
                    onClick={() => setNowcastPin(null)}
                  >
                    ×
                  </button>
                </div>
                {nowcastPointLoading && !nowcastPointData && (
                  <div className="oa-demo-nowcast-status">正在查询分钟级降水…</div>
                )}
                {nowcastPointError && !nowcastPointLoading && (
                  <div className="oa-demo-nowcast-status">{nowcastPointError}</div>
                )}
                {nowcastPointData && <NowcastBarChart data={nowcastPointData} compact />}
              </div>
            )}

            {/* 左上角图层信息胶囊 */}
            <div className="oa-demo-hud-tl">
              <strong>{meta?.model_name || MODEL_SHORT_LABELS[effectiveModel] || effectiveModel}</strong>
              <span className="oa-demo-hud-sep">·</span>
              <span>{meta?.layer_label || currentLayerSpec.label}</span>
              {meta?.resolution && (
                <>
                  <span className="oa-demo-hud-sep">·</span>
                  <span className="oa-num">{meta.resolution}</span>
                </>
              )}
              {(metaLoading || tilesFetching) && (
                <span className="oa-demo-hud-badge oa-num">
                  {metaLoading ? '加载中…' : `瓦片 ${settledCount}/${eastAsiaTiles.length}`}
                </span>
              )}
            </div>

            {/* 右上角缩放控件 */}
            <div className="oa-demo-zoom-ctrl">
              <button
                type="button"
                className="oa-demo-zoom-btn"
                aria-label="放大"
                disabled={zoom >= maxZoom}
                onClick={() => changeZoom(1)}
              >
                +
              </button>
              <span className="oa-demo-zoom-level oa-num">Z{zoom}</span>
              <button
                type="button"
                className="oa-demo-zoom-btn"
                aria-label="缩小"
                disabled={zoom <= 3}
                onClick={() => changeZoom(-1)}
              >
                −
              </button>
            </div>

            {/* 左下角经纬度与瓦片坐标实时读数 */}
            <div className="oa-demo-hud-bl oa-num">
              {pointerInfo
                ? `${pointerInfo.lat.toFixed(2)}°N, ${pointerInfo.lon.toFixed(2)}°E · z${zoom}/${pointerInfo.x}/${pointerInfo.y}`
                : '东亚 65°E–150°E, 0°N–60°N · EPSG:3857'}
            </div>

            {/* 右下角色带图例 */}
            {legendGradient && meta && (
              <div className="oa-demo-legend">
                <div className="oa-demo-legend-bar" style={{ background: legendGradient }} />
                <div className="oa-demo-legend-ticks oa-num">
                  <span>{meta.legend.min}</span>
                  <span>{Number(((meta.legend.min + meta.legend.max) / 2).toFixed(1))}</span>
                  <span>
                    {meta.legend.max} {meta.legend.unit}
                  </span>
                </div>
              </div>
            )}

            {/* 瓦片局部限流/弱网重试提示 */}
            {tileWarning && !metaError && (
              <div className="oa-demo-empty-pill" role="status">
                <span>{tileWarning}</span>
                <button
                  type="button"
                  className="oa-demo-empty-btn"
                  onClick={() => {
                    setTileWarning('');
                    setTileRetryNonce((v) => v + 1);
                  }}
                >
                  重试
                </button>
              </div>
            )}

            {/* 空帧状态提示（仅当全部东亚瓦片确认为 204 空响应时触发） */}
            {!metaLoading && !metaError && !tileWarning && meta && activeFrame && allEmpty && (
              <div className="oa-demo-empty-pill" role="status">
                <span>
                  {meta.layer === 'radiation'
                    ? '当前时刻为东亚夜间（短波辐射 0 W/m²）'
                    : meta.layer === 'precip_nowcast'
                      ? '当前时刻东亚视野暂无降水回波'
                      : '当前视野该时刻无有效覆盖'}
                </span>
                {meta.layer === 'radiation' && (
                  <button type="button" className="oa-demo-empty-btn" onClick={jumpToDaytime}>
                    跳至白昼正午
                  </button>
                )}
              </div>
            )}

            {/* 错误 / 同步中提示遮罩 */}
            {metaError && !metaLoading && (
              <div className="oa-demo-error-banner" role="alert">
                <span>{metaError}</span>
                <div className="oa-demo-error-actions">
                  {model === 'ifs01' && currentLayerSpec.supportedModels.includes('grapes') && (
                    <button
                      type="button"
                      className="oa-btn oa-btn-primary oa-btn-sm"
                      onClick={() => selectModel('grapes')}
                    >
                      切换 GRAPES 13km
                    </button>
                  )}
                  <button
                    type="button"
                    className="oa-btn oa-btn-sm"
                    onClick={() => void loadMeta(model, layer)}
                  >
                    重试
                  </button>
                </div>
              </div>
            )}
          </div>

          {/* 底部时间轴播放器 */}
          <div className="oa-demo-timeline">
            <button
              type="button"
              className="oa-btn oa-btn-primary oa-btn-sm"
              disabled={!meta || meta.times.length < 2}
              onClick={() => setPlaying((p) => !p)}
              aria-label={playing ? '暂停时间轴' : '播放时间轴'}
            >
              {playing ? '暂停' : '播放'}
            </button>
            <input
              type="range"
              className="oa-demo-slider"
              min={0}
              max={Math.max(0, (meta?.times.length ?? 1) - 1)}
              value={Math.min(sliderIndex, Math.max(0, (meta?.times.length ?? 1) - 1))}
              disabled={!meta || meta.times.length < 2}
              onChange={(e) => {
                setPlaying(false);
                setSliderIndex(Number(e.target.value));
              }}
              onPointerUp={() => setFrameIndex(sliderIndex)}
              onKeyUp={() => setFrameIndex(sliderIndex)}
              aria-label="预报或观测时刻"
            />
            <div className="oa-demo-time-meta oa-num">
              <strong>{displayedFrame ? formatTileTimeCn(displayedFrame.iso) : '—'}</strong>
              {displayedFrame?.phase && (
                <span className={`oa-demo-phase-tag phase-${displayedFrame.phase}`}>
                  {PHASE_LABELS[displayedFrame.phase] || displayedFrame.phase}
                </span>
              )}
              <span className="oa-tag">
                {meta ? `${sliderIndex + 1} / ${meta.frame_count}` : '0 / 0'}
              </span>
              {meta?.run_time && (
                <span className="oa-demo-run-label">
                  {meta.model === 'himawari9'
                    ? '实况'
                    : meta.model === 'nowcast'
                      ? `实况基准 ${formatTileTimeCn(meta.run_time)}`
                      : `起报 ${formatTileTimeCn(meta.run_time)}`}
                </span>
              )}
            </div>
          </div>
        </div>

        {/* 同步联动接入代码卡片 */}
        <div className="oa-card">
          <div className="oa-code-tabs">
            <div className="oa-tab-group" role="tablist" aria-label="地图 SDK 接入代码">
              {codeSnippets.map((s) => (
                <button
                  key={s.id}
                  type="button"
                  role="tab"
                  aria-selected={activeSnippet.id === s.id}
                  className={`oa-tab-btn ${activeSnippet.id === s.id ? 'active' : ''}`}
                  onClick={() => setCodeTab(s.id)}
                >
                  {s.label}
                </button>
              ))}
            </div>
            <div className="oa-demo-code-actions">
              {currentLayerSpec.group !== '卫星实况' && (
                <div className="oa-seg-tabs" role="group" aria-label="输出模式">
                  <button
                    type="button"
                    className={`oa-seg-tab ${codeMode === 'visual' ? 'active' : ''}`}
                    onClick={() => setCodeMode('visual')}
                  >
                    彩色视觉 WebP
                  </button>
                  <button
                    type="button"
                    className={`oa-seg-tab ${codeMode === 'data' ? 'active' : ''}`}
                    onClick={() => setCodeMode('data')}
                  >
                    数值编码 PNG
                  </button>
                  <button
                    type="button"
                    className={`oa-seg-tab ${codeMode === 'grid' ? 'active' : ''}`}
                    onClick={() => setCodeMode('grid')}
                  >
                    原始格点 4326
                  </button>
                </div>
              )}
              {!userToken && (
                <button type="button" className="oa-btn oa-btn-sm" onClick={onRequireLogin}>
                  登录填入 Token
                </button>
              )}
              <button type="button" className="oa-btn oa-btn-primary oa-btn-sm" onClick={() => void copyCode()}>
                {copied === activeSnippet.id ? '已复制' : '复制代码'}
              </button>
            </div>
          </div>
          <pre className="oa-code-block">{activeSnippet.code}</pre>
        </div>
      </div>
    </div>
  );
}

import { useCallback, useEffect, useState } from 'react';
import { fetchJson } from './net';
import type { GridDispatchPayload } from './GridDispatchPanel';
import { validateForecast, type SpotForecastResponse } from './priceForecastData';
import { formatCstClock, type PanoramaModelId } from './energyPanoramaUtils';

function sameEntries<T>(a: Record<string, T> = {}, b: Record<string, T> = {}) {
  return Object.keys(a).length === Object.keys(b).length && Object.keys(a).every(k => a[k] === b[k]);
}

/** 以实际参与推演的批次比较。两次请求都回退到同一模式时仍可对照。 */
export function matchesDispatch(grid: GridDispatchPayload, price: SpotForecastResponse) {
  if (grid.model !== price.model || grid.generated_at !== price.dispatch_generated_at ||
    (grid.limit_version || '') !== (price.dispatch_limit_version || '') ||
    (grid.engine_version ?? null) !== (price.dispatch_engine_version ?? null) ||
    (grid.catalog_version ?? null) !== (price.dispatch_catalog_version ?? null)) return false;
  const a = grid.ensemble_meta, b = price.ensemble_meta;
  if (!a || !b) return !a && !b;
  const x = a.hourly_weights ?? [], y = b.hourly_weights ?? [];
  return sameEntries(a.source_times, b.source_times) && sameEntries(a.weights, b.weights) &&
    x.length === y.length && x.every((v, i) => sameEntries(v, y[i]));
}

export function panoramaUrl(url: string, revision: number, retryId: number) {
  const stamp = Math.max(revision, retryId);
  return stamp ? url + (url.includes('?') ? '&' : '?') + '_refresh=' + stamp : url;
}

/** 按查询键隔离请求，换模式或换时刻的当帧就移除旧值，避免旧请求晚到覆盖新图层。 */
export function usePanoramaData<T>(url: string | null, revision = 0, delay = 0, validate?: (data: T) => string) {
  const [retryId, setRetryId] = useState(0);
  const key = JSON.stringify([url, revision, retryId]);
  const [state, setState] = useState<{ key: string; data: T | null; error: string } | null>(null);
  useEffect(() => {
    if (!url) { setState(null); return; }
    const abort = new AbortController();
    const start = window.setTimeout(() => {
      fetchJson<T>(panoramaUrl(url, revision, retryId), { signal: abort.signal, timeout: 35000, retries: 1, cache: 'no-cache' }).then(data => {
        if (data == null) throw new Error('接口返回空内容');
        const issue = validate?.(data);
        if (issue) throw new Error(issue);
        if (!abort.signal.aborted) setState({ key, data, error: '' });
      }).catch(e => {
        if (!abort.signal.aborted) setState({ key, data: null, error: e instanceof Error ? e.message : '加载失败' });
      });
    }, delay);
    return () => { window.clearTimeout(start); abort.abort(); };
  }, [key, url, delay, revision, retryId, validate]);
  const replace = useCallback((data: T) => {
    setState(prev => prev?.key === key ? { key, data, error: '' } : prev);
  }, [key]);
  return {
    replace,
    data: state?.key === key ? state.data : null,
    error: state?.key === key ? state.error : '',
    retry: () => setRetryId(Date.now()),
  };
}

type PriceBatch = { dispatch: GridDispatchPayload; forecast: SpotForecastResponse };

export function validatePriceBatch(pair: PriceBatch, model: PanoramaModelId, day: string, current: GridDispatchPayload) {
  const { dispatch, forecast } = pair;
  if (!dispatch || !forecast || validateGrid(dispatch) || validateForecast(forecast)) return '同步数据不完整';
  if ((dispatch.model_requested || dispatch.model) !== model || !matchesDispatch(dispatch, forecast)) return '电价与调度批次不一致';
  if (Date.parse(dispatch.generated_at) < Date.parse(current.generated_at)) return '同步数据早于当前调度批次';
  if (forecast.target_date !== day || dispatch.times.filter(t => formatCstClock(t).dayKey === day).length !== 24)
    return '同步数据未覆盖所选交易日';
  return '';
}

/** 普通请求沿用轻量电价接口。仅在换批时取同源快照，校验通过后在同一次渲染中替换两份数据。 */
export function usePanoramaPrice(grid: GridDispatchPayload | null, replaceGrid: (grid: GridDispatchPayload) => void,
  model: PanoramaModelId, day: string | null, revision: number, replay: boolean) {
  const url = day && grid ? '/api/price/forecast?model=' + model + '&date=' + day : null;
  const price = usePanoramaData<SpotForecastResponse>(url, revision, 100, validateForecast);
  const mismatch = !!(grid && price.data && (price.data.target_date !== day || !matchesDispatch(grid, price.data)));
  const validate = useCallback((pair: PriceBatch) =>
    grid && day ? validatePriceBatch(pair, model, day, grid) : '缺少调度或交易日', [model, day, grid]);
  const sync = usePanoramaData<PriceBatch>(mismatch && !replay ? url + '&include_dispatch=true' : null, revision, 0, validate);
  const { replace: replacePrice } = price;
  useEffect(() => {
    if (!sync.data) return;
    replaceGrid(sync.data.dispatch);
    replacePrice(sync.data.forecast);
  }, [sync.data, replaceGrid, replacePrice]);
  if (!mismatch) return { data: price.data, error: price.error ? '该交易日的电价预测不可用' : '', retry: price.retry, syncing: false };
  if (replay) return { data: null, error: '快照中的电价与调度批次不一致', retry: price.retry, syncing: false };
  return { data: null, error: sync.error ? '电价与调度同步失败' : '', retry: sync.retry, syncing: !sync.error };
}

export function validateGrid(data: GridDispatchPayload) {
  const times = data.times;
  if (!Array.isArray(times) || !times.length || !Array.isArray(data.national?.series) ||
      !Array.isArray(data.nodes) || !data.nodes.length || !Array.isArray(data.corridors) || !data.corridors.length ||
      data.national.series.length !== times.length) return '调度数据不完整';
  if (!Number.isFinite(Date.parse(data.generated_at))) return '缺少调度生成时刻';
  if (times.some((t, i) => !Number.isFinite(Date.parse(t)) || Date.parse(data.national.series[i]?.time) !== Date.parse(t)
    || (i > 0 && Date.parse(t) - Date.parse(times[i - 1]) !== 3600000))) return '调度时刻缺失或错位';
  if (data.national.series.some(r => ![r.load_gw, r.re_avail_gw, r.re_actual_gw, r.re_curtail_gw, r.util_pct].every(Number.isFinite))) return '全国指标缺测';
  const valid = (values?: number[]) => Array.isArray(values) && values.length === times.length && values.every(Number.isFinite);
  if (data.nodes.some(n => !n?.node_id || !Number.isFinite(n.load_lat) || !Number.isFinite(n.load_lon))) return '节点标识或坐标缺失';
  if (data.nodes.some(n => !n.hourly || ![n.hourly.load_gw, n.hourly.net_export_gw, n.hourly.wind_actual_gw,
    n.hourly.solar_actual_gw, n.hourly.re_curtail_gw, n.hourly.re_actual_gw, n.hourly.re_avail_gw].every(valid))) return '节点时序不完整';
  if (data.province_net_gw && Object.values(data.province_net_gw).some(v => !valid(v))) return '省间送受时序不完整';
  const nodes = new Set(data.nodes.map(n => n.node_id));
  if (nodes.size !== data.nodes.length || new Set(data.corridors.map(c => c?.corridor_id)).size !== data.corridors.length) return '节点或通道重复';
  if (data.corridors.some(c => !c?.corridor_id || !nodes.has(c.from_node) || !nodes.has(c.to_node) || !valid(c.hourly_gw))) return '通道时序或端点不完整';
  return '';
}

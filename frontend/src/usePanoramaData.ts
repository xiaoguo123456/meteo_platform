import { useEffect, useState } from 'react';
import { fetchJson } from './net';
import type { GridDispatchPayload } from './GridDispatchPanel';
import type { SpotForecastResponse } from './priceForecastData';

function sameEntries<T>(a: Record<string, T> = {}, b: Record<string, T> = {}) {
  return Object.keys(a).length === Object.keys(b).length && Object.keys(a).every(k => a[k] === b[k]);
}

/** 以实际参与推演的批次比较。两次请求都回退到同一模式时仍可对照。 */
export function matchesDispatch(grid: GridDispatchPayload, price: SpotForecastResponse) {
  if (grid.model !== price.model || grid.generated_at !== price.dispatch_generated_at ||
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
  return {
    data: state?.key === key ? state.data : null,
    error: state?.key === key ? state.error : '',
    retry: () => setRetryId(Date.now()),
  };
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
  const nodes = new Set(data.nodes.map(n => n.node_id));
  if (nodes.size !== data.nodes.length || new Set(data.corridors.map(c => c?.corridor_id)).size !== data.corridors.length) return '节点或通道重复';
  if (data.corridors.some(c => !c?.corridor_id || !nodes.has(c.from_node) || !nodes.has(c.to_node) || !valid(c.hourly_gw))) return '通道时序或端点不完整';
  return '';
}

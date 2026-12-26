/**
 * 电力全景图右侧毛玻璃下钻详情抽屉：
 * 点击地图上任意节点 / 通道 / 省份 / 水电流域 / 水电站 / 核电基地 / 集中式场站 / 分布式区县，
 * 立即呈现该实体的 72h 调度曲线 / 明日电价置信带 / 水文径流 / 实时单站功率预报，并一键跳转至对应业务模块。
 */

import { useEffect, useMemo, useState } from 'react';
import type { DispatchCorridor, DispatchNode, GridDispatchPayload } from './GridDispatchPanel';
import { fetchJson } from './net';
import {
  basinAnomalyColor,
  formatCstClock,
  type PanoramaModelId,
  type SelectedEntity,
} from './energyPanoramaUtils';

type SiteForecastQuick = {
  model_name: string;
  current?: {
    time?: string | null;
    power_kw?: number | null;
    wind_speed?: number | null;
    radiation?: number | null;
    temperature?: number | null;
    cloud_cover?: number | null;
  };
  hourly?: Array<{
    time: string | null;
    power_kw: number | null;
    wind_speed: number | null;
    radiation: number | null;
  }>;
};

const REG_LABELS: Record<string, string> = {
  multi_year: '多年调节巨型水库',
  annual: '年调节大型水库',
  seasonal: '季调节水库',
  daily_ror: '日调节 / 径流式',
};

const WARN_LABELS: Record<number, { text: string; cls: string }> = {
  2: { text: '消纳红区（受限）', cls: 'ep-tag-red' },
  1: { text: '消纳黄区（预警）', cls: 'ep-tag-amber' },
  0: { text: '消纳绿区（裕度足）', cls: 'ep-tag-cyan' },
};

function MiniMultiChart({
  series,
  bars,
  highlightIdx,
  unit,
  zeroLine,
}: {
  series: Array<{ label: string; color: string; values: number[]; dashed?: boolean; fill?: string }>;
  bars?: { label: string; color: string; values: number[] };
  highlightIdx: number;
  unit: string;
  zeroLine?: boolean;
}) {
  const n = Math.max(2, ...series.map((s) => s.values.length), bars?.values.length || 0);
  const allVals = [
    ...series.flatMap((s) => s.values),
    ...(bars ? bars.values : []),
    ...(zeroLine ? [0] : []),
  ].filter((v) => Number.isFinite(v));
  const rawMin = allVals.length ? Math.min(...allVals) : 0;
  const rawMax = allVals.length ? Math.max(...allVals) : 1;
  const lo = zeroLine ? Math.min(rawMin, -Math.max(1, Math.abs(rawMax) * 0.2)) : Math.min(0, rawMin);
  const hi = Math.max(lo + 1, rawMax * 1.12);

  const W = 320;
  const H = 112;
  const padL = 6;
  const padR = 6;
  const padT = 8;
  const padB = 14;
  const pw = W - padL - padR;
  const ph = H - padT - padB;
  const xAt = (i: number) => padL + (i / Math.max(1, n - 1)) * pw;
  const yAt = (v: number) => padT + ph - ((v - lo) / (hi - lo)) * ph;
  const hx = xAt(Math.min(n - 1, Math.max(0, highlightIdx)));
  const y0 = yAt(0);

  return (
    <div className="ep-mini-chart">
      <svg viewBox={`0 0 ${W} ${H}`} className="ep-mini-svg" role="img" aria-label="趋势曲线">
        {[0.25, 0.5, 0.75].map((f) => (
          <line
            key={f}
            x1={padL}
            x2={W - padR}
            y1={padT + ph * f}
            y2={padT + ph * f}
            stroke="rgba(148, 163, 184, 0.14)"
            strokeDasharray="2 3"
          />
        ))}
        {zeroLine && (
          <line x1={padL} x2={W - padR} y1={y0} y2={y0} stroke="rgba(148, 163, 184, 0.38)" strokeWidth="1" />
        )}
        {bars &&
          bars.values.map((v, i) => {
            if (!Number.isFinite(v) || Math.abs(v) < 1e-3) return null;
            const x = xAt(i);
            const yTop = yAt(Math.max(0, v));
            const yBot = yAt(Math.min(0, v));
            const bw = Math.max(1.8, pw / n - 0.8);
            return (
              <rect
                key={i}
                x={x - bw / 2}
                y={yTop}
                width={bw}
                height={Math.max(1, yBot - yTop)}
                fill={bars.color}
                opacity={0.78}
              />
            );
          })}
        {series.map((s) => {
          const pts = s.values
            .map((v, i) => (Number.isFinite(v) ? `${xAt(i).toFixed(1)},${yAt(v).toFixed(1)}` : null))
            .filter(Boolean);
          if (pts.length < 2) return null;
          const d = `M${pts.join(' L')}`;
          const areaD = s.fill ? `${d} L${xAt(s.values.length - 1).toFixed(1)},${yAt(lo).toFixed(1)} L${xAt(0).toFixed(1)},${yAt(lo).toFixed(1)} Z` : null;
          return (
            <g key={s.label}>
              {areaD && <path d={areaD} fill={s.fill} />}
              <path
                d={d}
                fill="none"
                stroke={s.color}
                strokeWidth={s.dashed ? 1.25 : 1.9}
                strokeDasharray={s.dashed ? '3 3' : undefined}
              />
            </g>
          );
        })}
        <line x1={hx} x2={hx} y1={padT} y2={H - padB} stroke="#38bdf8" strokeWidth="1.2" strokeDasharray="2 2" />
        <text x={padL + 2} y={padT + 9} fill="#94a3b8" fontSize="9" fontFamily="var(--font-mono)">
          {hi.toFixed(hi >= 50 ? 0 : 1)} {unit}
        </text>
        <text x={padL + 2} y={H - 3} fill="#64748b" fontSize="8.5" fontFamily="var(--font-mono)">
          {lo.toFixed(Math.abs(lo) >= 50 ? 0 : 1)}
        </text>
      </svg>
      <div className="ep-mini-legend">
        {series.map((s) => (
          <span key={s.label}>
            <i style={{ background: s.color }} />
            {s.label}
          </span>
        ))}
        {bars && (
          <span>
            <i style={{ background: bars.color }} />
            {bars.label}
          </span>
        )}
      </div>
    </div>
  );
}

export default function EnergyPanoramaDrawer({
  entity,
  dispatch,
  hourIdx,
  hourOfDay,
  model,
  onClose,
  onSelectEntity,
  onOpenStation,
  onOpenPrice,
  onOpenVpp,
  onOpenOutlook,
}: {
  entity: SelectedEntity | null;
  dispatch: GridDispatchPayload | null;
  hourIdx: number;
  hourOfDay: number;
  model: PanoramaModelId;
  onClose: () => void;
  onSelectEntity: (next: SelectedEntity, fly?: { lon: number; lat: number; zoom?: number }) => void;
  onOpenStation: (stationId: string) => void;
  onOpenPrice: () => void;
  onOpenVpp: () => void;
  onOpenOutlook: () => void;
}) {
  const [siteForecast, setSiteForecast] = useState<SiteForecastQuick | null>(null);
  const [siteLoading, setSiteLoading] = useState(false);

  const activeStationId = entity?.kind === 'station' ? entity.station[0] : null;
  useEffect(() => {
    if (!activeStationId) {
      setSiteForecast(null);
      setSiteLoading(false);
      return;
    }
    const abort = new AbortController();
    setSiteLoading(true);
    setSiteForecast(null);
    const reqModel = model === 'ensemble' ? 'ifs' : model;
    fetchJson<SiteForecastQuick>(
      `/api/site-forecast?station_id=${encodeURIComponent(activeStationId)}&model=${reqModel}`,
      { signal: abort.signal, timeout: 14000, retries: 1 },
    )
      .then((res) => {
        if (!abort.signal.aborted) setSiteForecast(res);
      })
      .catch(() => {
        if (!abort.signal.aborted) setSiteForecast(null);
      })
      .finally(() => {
        if (!abort.signal.aborted) setSiteLoading(false);
      });
    return () => abort.abort();
  }, [activeStationId, model]);

  const nodeMap = useMemo(
    () => new Map<string, DispatchNode>((dispatch?.nodes || []).map((n) => [n.node_id, n])),
    [dispatch],
  );

  if (!entity) return null;

  const renderBody = () => {
    if (entity.kind === 'node') {
      const n = entity.node;
      const loadNow = n.hourly?.load_gw?.[hourIdx] ?? n.peak_load_gw;
      const netNow = n.hourly?.net_load_gw?.[hourIdx] ?? n.min_net_load_gw;
      const reNow = n.hourly?.re_actual_gw?.[hourIdx] ?? 0;
      const curtNow = n.hourly?.re_curtail_gw?.[hourIdx] ?? 0;
      const utilNow = n.hourly?.util_pct?.[hourIdx] ?? n.re_util_pct;
      const expNow = n.hourly?.net_export_gw?.[hourIdx] ?? 0;
      const linkedCorridors = (dispatch?.corridors || [])
        .filter((c) => c.from_node === n.node_id || c.to_node === n.node_id)
        .sort((a, b) => b.peak_loading_pct - a.peak_loading_pct)
        .slice(0, 6);

      return (
        <>
          <div className="ep-drawer-head">
            <div>
              <span className="ep-drawer-kicker">GRID DISPATCH NODE · {n.region}</span>
              <h3>{n.name}</h3>
            </div>
            <span className={`ep-tag ${n.risk_level === 'high' ? 'ep-tag-red' : n.risk_level === 'medium' ? 'ep-tag-amber' : 'ep-tag-cyan'}`}>
              {n.risk_level === 'high' ? '高弃电风险' : n.risk_level === 'medium' ? '关注消纳' : '运行平稳'}
            </span>
          </div>

          <div className="ep-kpi-grid">
            <div className="ep-kpi-box">
              <span>当前负荷 / 净负荷</span>
              <strong>{loadNow.toFixed(1)} / {netNow.toFixed(1)} GW</strong>
            </div>
            <div className="ep-kpi-box">
              <span>当前风光实发</span>
              <strong className="cyan">{reNow.toFixed(1)} GW</strong>
            </div>
            <div className="ep-kpi-box">
              <span>当前弃电 / 消纳率</span>
              <strong className={curtNow >= 0.5 ? 'red' : ''}>{curtNow.toFixed(2)} GW · {utilNow.toFixed(1)}%</strong>
            </div>
            <div className="ep-kpi-box">
              <span>当前净外送 (+送/-受)</span>
              <strong className={expNow >= 0 ? 'emerald' : 'amber'}>{expNow >= 0 ? '+' : ''}{expNow.toFixed(1)} GW</strong>
            </div>
          </div>

          <div className="ep-meta-strip">
            <span>风电装机 <b>{n.wind_cap_gw.toFixed(1)} GW</b></span>
            <span>光伏装机 <b>{n.solar_cap_gw.toFixed(1)} GW</b></span>
            <span>72h 累计弃电 <b>{n.re_curtail_gwh.toFixed(1)} GWh</b></span>
            <span>红区分布式 <b>{n.dpv_red_share_pct.toFixed(0)}%</b></span>
          </div>

          <div className="ep-section-title">未来 72h 负荷 · 风光出力 · 弃电趋势</div>
          <MiniMultiChart
            highlightIdx={hourIdx}
            unit="GW"
            series={[
              { label: '总负荷', color: '#94a3b8', values: n.hourly?.load_gw || [], dashed: true },
              { label: '净负荷', color: '#38bdf8', values: n.hourly?.net_load_gw || [] },
              { label: '风光实发', color: '#fbbf24', values: n.hourly?.re_actual_gw || [], fill: 'rgba(251, 191, 36, 0.12)' },
            ]}
            bars={{ label: '弃电', color: '#f43f5e', values: n.hourly?.re_curtail_gw || [] }}
          />

          {linkedCorridors.length > 0 && (
            <>
              <div className="ep-section-title">关联送受通道（点击查看潮流）</div>
              <div className="ep-link-list">
                {linkedCorridors.map((c: DispatchCorridor) => {
                  const flow = c.hourly_gw?.[hourIdx] ?? 0;
                  const ld = Math.min(110, (Math.abs(flow) / Math.max(0.2, c.eff_cap_gw || c.cap_gw)) * 100);
                  return (
                    <button
                      key={c.corridor_id}
                      type="button"
                      className="ep-link-row"
                      onClick={() => onSelectEntity({ kind: 'corridor', corridor: c })}
                    >
                      <div>
                        <b>{c.name}</b>
                        <small>{c.from_name} → {c.to_name}</small>
                      </div>
                      <span className={ld >= 88 ? 'red' : ld >= 70 ? 'amber' : 'cyan'}>
                        {flow >= 0 ? '+' : ''}{flow.toFixed(1)} GW · {ld.toFixed(0)}%
                      </span>
                    </button>
                  );
                })}
              </div>
            </>
          )}

          <div className="ep-drawer-actions">
            <button type="button" className="ep-btn-primary" onClick={onOpenPrice}>进入现货电价 →</button>
            <button type="button" className="ep-btn-ghost" onClick={onOpenOutlook}>新能源态势</button>
          </div>
        </>
      );
    }

    if (entity.kind === 'corridor') {
      const c = entity.corridor;
      const flowNow = c.hourly_gw?.[hourIdx] ?? 0;
      const effCap = Math.max(0.2, c.eff_cap_gw || c.cap_gw);
      const loadNow = Math.min(115, (Math.abs(flowNow) / effCap) * 100);
      const fromNode = nodeMap.get(c.from_node);
      const toNode = nodeMap.get(c.to_node);
      const kindLabel = c.kind === 'uhvdc' ? '特高压直流通道' : c.kind === 'intra_section' ? '省内送受瓶颈断面' : '省间交流联络线';

      return (
        <>
          <div className="ep-drawer-head">
            <div>
              <span className="ep-drawer-kicker">{kindLabel}</span>
              <h3>{c.name}</h3>
            </div>
            <span className={`ep-tag ${loadNow >= 88 ? 'ep-tag-red' : loadNow >= 70 ? 'ep-tag-amber' : 'ep-tag-cyan'}`}>
              负载 {loadNow.toFixed(0)}%
            </span>
          </div>

          <div className="ep-route-banner">
            <button
              type="button"
              onClick={() => fromNode && onSelectEntity({ kind: 'node', node: fromNode }, { lon: fromNode.load_lon, lat: fromNode.load_lat, zoom: 6.0 })}
            >
              <small>送端</small>
              <strong>{c.from_name}</strong>
            </button>
            <span className="ep-route-arrow">{flowNow >= 0 ? '━━▶' : '◀━━'}</span>
            <button
              type="button"
              onClick={() => toNode && onSelectEntity({ kind: 'node', node: toNode }, { lon: toNode.load_lon, lat: toNode.load_lat, zoom: 6.0 })}
            >
              <small>受端</small>
              <strong>{c.to_name}</strong>
            </button>
          </div>

          <div className="ep-kpi-grid">
            <div className="ep-kpi-box">
              <span>当前输送潮流</span>
              <strong className={loadNow >= 88 ? 'red' : 'cyan'}>{flowNow >= 0 ? '+' : ''}{flowNow.toFixed(2)} GW</strong>
            </div>
            <div className="ep-kpi-box">
              <span>额定 / 有效限额</span>
              <strong>{c.cap_gw.toFixed(1)} / {effCap.toFixed(1)} GW</strong>
            </div>
            <div className="ep-kpi-box">
              <span>72h 峰值负载</span>
              <strong className={c.peak_loading_pct >= 88 ? 'red' : 'amber'}>{c.peak_loading_pct.toFixed(0)}% ({c.peak_gw.toFixed(1)} GW)</strong>
            </div>
            <div className="ep-kpi-box">
              <span>拥堵时长 / 净送电量</span>
              <strong>{c.congested_hours} h · {c.net_gwh.toFixed(0)} GWh</strong>
            </div>
          </div>

          <div className="ep-section-title">未来 72h 通道双向潮流曲线（正=正向外送）</div>
          <MiniMultiChart
            highlightIdx={hourIdx}
            unit="GW"
            zeroLine
            series={[
              { label: '有效限额', color: '#f43f5e', values: c.hourly_gw.map(() => effCap), dashed: true },
              { label: '潮流 GW', color: '#22d3ee', values: c.hourly_gw, fill: 'rgba(34, 211, 238, 0.16)' },
            ]}
          />

          <div className="ep-drawer-actions">
            <button type="button" className="ep-btn-primary" onClick={onOpenOutlook}>查看通道拥堵排行 →</button>
            <button type="button" className="ep-btn-ghost" onClick={onOpenPrice}>现货电价</button>
          </div>
        </>
      );
    }

    if (entity.kind === 'province') {
      const f = entity.forecast;
      const plan = f
        ? f.storage_plan.recommended_mode === 'two_cycle'
          ? f.storage_plan.two_cycle
          : f.storage_plan.one_cycle
        : null;
      return (
        <>
          <div className="ep-drawer-head">
            <div>
              <span className="ep-drawer-kicker">PROVINCIAL SPOT & GRID · {f?.region || '省级电网'}</span>
              <h3>{entity.name}</h3>
            </div>
            {f && (
              <span className={`ep-tag ${f.curtail_risk === 'high' ? 'ep-tag-red' : f.curtail_risk === 'medium' ? 'ep-tag-amber' : 'ep-tag-cyan'}`}>
                {f.divergence.level === 'high' ? '四模式高分歧' : `消纳 ${f.re_util_pct.toFixed(1)}%`}
              </span>
            )}
          </div>

          {f ? (
            <>
              <div className="ep-kpi-grid">
                <div className="ep-kpi-box">
                  <span>明日 P50 均价</span>
                  <strong className="cyan">{f.summary.p50_avg.toFixed(1)} 元/MWh</strong>
                </div>
                <div className="ep-kpi-box">
                  <span>峰谷价差 (P50)</span>
                  <strong className="amber">{f.summary.p50_spread.toFixed(0)} 元/MWh</strong>
                </div>
                <div className="ep-kpi-box">
                  <span>深谷 / 负价最高概率</span>
                  <strong className={f.summary.max_neg_prob_pct >= 25 ? 'red' : ''}>
                    {f.summary.max_valley_prob_pct.toFixed(0)}% / {f.summary.max_neg_prob_pct.toFixed(0)}%
                  </strong>
                </div>
                <div className="ep-kpi-box">
                  <span>储能推荐收益 ({f.storage_plan.recommended_mode === 'two_cycle' ? '2充2放' : '1充1放'})</span>
                  <strong className="emerald">{plan ? `${plan.net_revenue_wan.toFixed(2)} 万元/日` : '—'}</strong>
                </div>
              </div>

              <div className="ep-section-title">明日 24h 日前电价 P10 / P50 / P90 预测 ({f.target_date})</div>
              <MiniMultiChart
                highlightIdx={hourOfDay}
                unit="元"
                zeroLine={f.summary.p50_min < 20}
                series={[
                  { label: 'P90 上界', color: '#f97316', values: f.hourly.map((h) => h.p90), dashed: true },
                  { label: 'P50 中位', color: '#38bdf8', values: f.hourly.map((h) => h.p50), fill: 'rgba(56, 189, 248, 0.14)' },
                  { label: 'P10 下界', color: '#2dd4bf', values: f.hourly.map((h) => h.p10), dashed: true },
                ]}
              />

              {plan && (plan.charge_windows.length > 0 || plan.discharge_windows.length > 0) && (
                <div className="ep-storage-box">
                  <div>
                    <small>最优充电窗口</small>
                    <b>{plan.charge_windows.map((w) => `${w.start}–${w.end}`).join(' · ') || '观望'}</b>
                  </div>
                  <div>
                    <small>最优放电窗口</small>
                    <b>{plan.discharge_windows.map((w) => `${w.start}–${w.end}`).join(' · ') || '观望'}</b>
                  </div>
                </div>
              )}
            </>
          ) : (
            <p className="ep-empty-note">该省份暂未接入省级现货电价曲线，可点击下方调度节点查看实时风光负荷潮流。</p>
          )}

          {entity.nodes.length > 0 && (
            <>
              <div className="ep-section-title">省内调度节点</div>
              <div className="ep-chip-list">
                {entity.nodes.map((n) => (
                  <button
                    key={n.node_id}
                    type="button"
                    className="ep-chip-btn"
                    onClick={() => onSelectEntity({ kind: 'node', node: n }, { lon: n.load_lon, lat: n.load_lat, zoom: 6.4 })}
                  >
                    {n.name} · 消纳 {n.re_util_pct.toFixed(1)}%
                  </button>
                ))}
              </div>
            </>
          )}

          <div className="ep-drawer-actions">
            <button type="button" className="ep-btn-primary" onClick={onOpenPrice}>打开现货电价预测 →</button>
            <button type="button" className="ep-btn-ghost" onClick={onOpenVpp}>虚拟电厂套利</button>
          </div>
        </>
      );
    }

    if (entity.kind === 'basin') {
      const b = entity.basin;
      const color = basinAnomalyColor(b.anomaly_pct);
      return (
        <>
          <div className="ep-drawer-head">
            <div>
              <span className="ep-drawer-kicker">90M-DEM WATERSHED HYDROLOGY · {b.region_label}</span>
              <h3>{b.name}流域</h3>
            </div>
            <span className="ep-tag" style={{ borderColor: color, color }}>
              {b.status} ({b.anomaly_pct >= 0 ? '+' : ''}{b.anomaly_pct.toFixed(1)}%)
            </span>
          </div>

          <div className="ep-kpi-grid">
            <div className="ep-kpi-box">
              <span>当前 / 十年均流量</span>
              <strong className="cyan">{b.discharge_m3s.toFixed(0)} / {b.clim_m3s.toFixed(0)} m³/s</strong>
            </div>
            <div className="ep-kpi-box">
              <span>梯级水电装机 / 库容</span>
              <strong>{b.major_installed_gw.toFixed(1)} GW · {(b.reg_storage_100m3 ?? 0).toFixed(0)} 亿m³</strong>
            </div>
            <div className="ep-kpi-box">
              <span>未来 72h 降雨 / 融雪</span>
              <strong className="emerald">{(b.rain_72h_mm ?? 0).toFixed(1)} / {(b.snowmelt_72h_mm ?? 0).toFixed(1)} mm</strong>
            </div>
            <div className="ep-kpi-box">
              <span>流域均海拔 / 积雪带</span>
              <strong>{(b.elev_mean_m ?? 0).toFixed(0)} m · {(b.snow_zone_share_pct ?? 0).toFixed(0)}%</strong>
            </div>
          </div>

          {b.hourly_q_m3s && b.hourly_q_m3s.length >= 2 && (
            <>
              <div className="ep-section-title">未来 72h DEM 分布式水文汇流预测</div>
              <MiniMultiChart
                highlightIdx={hourIdx}
                unit="m³/s"
                series={[
                  { label: '十年同期均值', color: '#64748b', values: b.hourly_q_m3s.map(() => b.clim_m3s), dashed: true },
                  { label: '融合预报流量', color, values: b.hourly_q_m3s, fill: 'rgba(56, 189, 248, 0.14)' },
                ]}
              />
            </>
          )}

          <div className="ep-drawer-actions">
            <button type="button" className="ep-btn-primary" onClick={onOpenOutlook}>查看 18 流域 DEM 详情 →</button>
          </div>
        </>
      );
    }

    if (entity.kind === 'station') {
      const [id, name, typeCode, lon, lat, capMw, province] = entity.station;
      const isWind = typeCode === 0;
      const hourly72 = (siteForecast?.hourly || []).slice(0, 72);
      const powerSeries = hourly72.map((h) => (h.power_kw != null ? h.power_kw / 1000 : 0));
      const meteoSeries = hourly72.map((h) => (isWind ? h.wind_speed ?? 0 : (h.radiation ?? 0) / 100));
      const curMw = siteForecast?.current?.power_kw != null ? siteForecast.current.power_kw / 1000 : null;

      return (
        <>
          <div className="ep-drawer-head">
            <div>
              <span className="ep-drawer-kicker">{isWind ? 'CONCENTRATED WIND FARM' : 'UTILITY SOLAR PLANT'} · {province || '中国'}</span>
              <h3>{name}</h3>
            </div>
            <span className={`ep-tag ${isWind ? 'ep-tag-cyan' : 'ep-tag-amber'}`}>
              {isWind ? '集中式风电' : '集中式光伏'} · {capMw.toFixed(0)} MW
            </span>
          </div>

          <div className="ep-kpi-grid">
            <div className="ep-kpi-box">
              <span>装机容量</span>
              <strong className={isWind ? 'cyan' : 'amber'}>{capMw.toFixed(1)} MW</strong>
            </div>
            <div className="ep-kpi-box">
              <span>当前预测出力</span>
              <strong>{curMw != null ? `${curMw.toFixed(1)} MW` : siteLoading ? '计算中…' : '—'}</strong>
            </div>
            <div className="ep-kpi-box">
              <span>经纬度坐标</span>
              <strong>{lat.toFixed(3)}°N, {lon.toFixed(3)}°E</strong>
            </div>
            <div className="ep-kpi-box">
              <span>实况气象</span>
              <strong>
                {siteForecast?.current
                  ? isWind
                    ? `${(siteForecast.current.wind_speed ?? 0).toFixed(1)} m/s · ${(siteForecast.current.temperature ?? 0).toFixed(0)}°C`
                    : `${(siteForecast.current.radiation ?? 0).toFixed(0)} W/m² · 云 ${(siteForecast.current.cloud_cover ?? 0).toFixed(0)}%`
                  : siteLoading
                    ? '拉取中…'
                    : '—'}
              </strong>
            </div>
          </div>

          <div className="ep-section-title">实时单站 72h 物理功率预测（{siteForecast?.model_name || model.toUpperCase()}）</div>
          {siteLoading ? (
            <div className="ep-chart-loading">正在调用实时单站物理预报模型…</div>
          ) : powerSeries.length >= 2 ? (
            <MiniMultiChart
              highlightIdx={Math.min(hourIdx, powerSeries.length - 1)}
              unit="MW"
              series={[
                {
                  label: '预测功率 MW',
                  color: isWind ? '#22d3ee' : '#fbbf24',
                  values: powerSeries,
                  fill: isWind ? 'rgba(34, 211, 238, 0.16)' : 'rgba(251, 191, 36, 0.16)',
                },
                {
                  label: isWind ? '风速 m/s' : '辐照 ×100 W/m²',
                  color: '#94a3b8',
                  values: meteoSeries,
                  dashed: true,
                },
              ]}
            />
          ) : (
            <p className="ep-empty-note">点击下方按钮进入完整 14 天多模型单站预测视图。</p>
          )}

          <div className="ep-drawer-actions">
            <button type="button" className="ep-btn-primary" onClick={() => onOpenStation(id)}>
              打开单站 14 天多模型预测 →
            </button>
          </div>
        </>
      );
    }

    if (entity.kind === 'county') {
      const [adcode, county, province, lon, lat, dpvMw, warnCode] = entity.county;
      const warn = WARN_LABELS[warnCode] || WARN_LABELS[0];
      return (
        <>
          <div className="ep-drawer-head">
            <div>
              <span className="ep-drawer-kicker">COUNTY DISTRIBUTED PV · {adcode}</span>
              <h3>{province} · {county}</h3>
            </div>
            <span className={`ep-tag ${warn.cls}`}>{warn.text}</span>
          </div>
          <div className="ep-kpi-grid">
            <div className="ep-kpi-box">
              <span>县域分布式光伏装机</span>
              <strong className="rose">{dpvMw.toFixed(1)} MW</strong>
            </div>
            <div className="ep-kpi-box">
              <span>承载力预警等级</span>
              <strong>{warn.text}</strong>
            </div>
            <div className="ep-kpi-box">
              <span>县域重心坐标</span>
              <strong>{lat.toFixed(3)}°N, {lon.toFixed(3)}°E</strong>
            </div>
            <div className="ep-kpi-box">
              <span>出力建模方式</span>
              <strong>县中心气象 + POA 物理转化</strong>
            </div>
          </div>
          <div className="ep-drawer-actions">
            <button type="button" className="ep-btn-primary" onClick={onOpenOutlook}>查看全国分布式聚合态势 →</button>
          </div>
        </>
      );
    }

    if (entity.kind === 'hydro') {
      const [, name, basinId, nodeId, province, lon, lat, gw, regulation, headM] = entity.hydro;
      const parentBasin = dispatch?.hydro_nuclear?.basins.find((b) => b.basin_id === basinId);
      const parentNode = nodeMap.get(nodeId);
      return (
        <>
          <div className="ep-drawer-head">
            <div>
              <span className="ep-drawer-kicker">CASCADE HYDRO PLANT · {province}</span>
              <h3>{name}</h3>
            </div>
            <span className="ep-tag ep-tag-cyan">{gw.toFixed(2)} GW</span>
          </div>
          <div className="ep-kpi-grid">
            <div className="ep-kpi-box">
              <span>装机容量</span>
              <strong className="cyan">{gw.toFixed(2)} GW</strong>
            </div>
            <div className="ep-kpi-box">
              <span>调节能力</span>
              <strong>{REG_LABELS[regulation] || regulation}</strong>
            </div>
            <div className="ep-kpi-box">
              <span>设计运行净水头</span>
              <strong>{headM > 0 ? `${headM.toFixed(0)} m` : '梯级综合'}</strong>
            </div>
            <div className="ep-kpi-box">
              <span>坝址坐标</span>
              <strong>{lat.toFixed(3)}°N, {lon.toFixed(3)}°E</strong>
            </div>
          </div>
          <div className="ep-chip-list">
            {parentBasin && (
              <button
                type="button"
                className="ep-chip-btn"
                onClick={() => onSelectEntity({ kind: 'basin', basin: parentBasin })}
              >
                所属流域：{parentBasin.name} ({parentBasin.status})
              </button>
            )}
            {parentNode && (
              <button
                type="button"
                className="ep-chip-btn"
                onClick={() => onSelectEntity({ kind: 'node', node: parentNode }, { lon: parentNode.load_lon, lat: parentNode.load_lat, zoom: 6.2 })}
              >
                接入节点：{parentNode.name}
              </button>
            )}
          </div>
          <div className="ep-drawer-actions">
            <button type="button" className="ep-btn-primary" onClick={onOpenOutlook}>进入水电调度分析 →</button>
          </div>
        </>
      );
    }

    // nuclear
    const [, name, nodeId, province, lon, lat, gw, units, tech] = entity.nuclear;
    const parentNode = nodeMap.get(nodeId);
    return (
      <>
        <div className="ep-drawer-head">
          <div>
            <span className="ep-drawer-kicker">COASTAL NUCLEAR BASELOAD · {province}</span>
            <h3>{name}</h3>
          </div>
          <span className="ep-tag ep-tag-emerald">{gw.toFixed(2)} GW · {units} 台</span>
        </div>
        <div className="ep-kpi-grid">
          <div className="ep-kpi-box">
            <span>在运总装机</span>
            <strong className="emerald">{gw.toFixed(2)} GW</strong>
          </div>
          <div className="ep-kpi-box">
            <span>机组数 / 堆型技术</span>
            <strong>{units} 台 · {tech}</strong>
          </div>
          <div className="ep-kpi-box">
            <span>沿海厂址坐标</span>
            <strong>{lat.toFixed(3)}°N, {lon.toFixed(3)}°E</strong>
          </div>
          <div className="ep-kpi-box">
            <span>基荷调度特性</span>
            <strong>刚性基荷 · 计入春秋换料大修</strong>
          </div>
        </div>
        {parentNode && (
          <div className="ep-chip-list">
            <button
              type="button"
              className="ep-chip-btn"
              onClick={() => onSelectEntity({ kind: 'node', node: parentNode }, { lon: parentNode.load_lon, lat: parentNode.load_lat, zoom: 6.4 })}
            >
              接入节点：{parentNode.name}
            </button>
          </div>
        )}
        <div className="ep-drawer-actions">
          <button type="button" className="ep-btn-primary" onClick={onOpenPrice}>查看所在省现货电价 →</button>
        </div>
      </>
    );
  };

  const clock = formatCstClock(dispatch?.times?.[hourIdx]);

  return (
    <aside className="ep-drawer" aria-label="地图实体详情抽屉">
      <div className="ep-drawer-top">
        <span className="ep-drawer-clock">{clock.dateLabel} {clock.timeLabel} CST</span>
        <button type="button" className="ep-drawer-close" onClick={onClose} aria-label="关闭详情抽屉">×</button>
      </div>
      <div className="ep-drawer-body">{renderBody()}</div>
    </aside>
  );
}

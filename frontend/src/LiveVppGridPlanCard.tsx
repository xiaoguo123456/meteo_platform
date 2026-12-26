import { useEffect, useState } from 'react';
import { fetchJson } from './net';

type LiveVppGridPlan = {
  generated_at: string;
  target_date: string;
  area_code: string;
  area_name: string;
  region: string;
  model: string;
  calibration_mode: string;
  ensemble_meta?: {
    available_models: string[];
    weights: Record<string, number>;
    weight_source: string;
  } | null;
  price_summary: {
    p50_avg: number;
    p50_min: number;
    p50_min_hour: number;
    p50_max: number;
    p50_max_hour: number;
    p50_spread: number;
    max_valley_prob_pct: number;
    max_peak_prob_pct: number;
  };
  divergence?: {
    level: 'high' | 'medium' | 'low';
    divergence_index_pct: number;
    max_nl_spread_gw: number;
    peak_hour: number;
  };
  grid_signal: {
    curtail_gwh: number;
    curtail_hours: number;
    re_util_pct: number;
    evening_net_load_ramp_gw: number;
    curtail_risk: 'high' | 'medium' | 'low';
    bottleneck_note: string;
    related_corridors: {
      corridor_id: string;
      name: string;
      peak_loading_pct: number;
      congested_hours: number;
    }[];
  };
  schedule: {
    charge_windows: { start: string; end: string; hours: number; energy_mwh: number }[];
    discharge_windows: { start: string; end: string; hours: number; energy_mwh: number }[];
    charge_mwh: number;
    discharge_mwh: number;
    expected_profit_yuan: number;
    conservative_profit_yuan: number;
    upside_profit_yuan: number;
  };
};

const QUICK_AREAS: readonly [string, string][] = [
  ['320000000000', '江苏'],
  ['370000000000', '山东'],
  ['140000000000', '山西'],
  ['440000000000', '广东'],
  ['620000000000', '甘肃'],
  ['150000000000', '蒙西'],
  ['330000000000', '浙江'],
  ['510000000000', '四川'],
];

const fmtWins = (wins: { start: string; end: string }[]) =>
  wins.length ? wins.map((w) => `${w.start}–${w.end}`).join(' / ') : '暂不动作';

const fmtMoney = (v: number) => (Math.abs(v) >= 10000 ? `${(v / 10000).toFixed(2)} 万` : `${v.toFixed(0)} 元`);

export default function LiveVppGridPlanCard({
  apiUrl,
  plantLabel,
}: {
  apiUrl: string;
  plantLabel: string;
}) {
  const [areaCode, setAreaCode] = useState<string>('320000000000');
  const [data, setData] = useState<LiveVppGridPlan | null>(null);
  const [loading, setLoading] = useState<boolean>(true);
  const [error, setError] = useState<string>('');

  useEffect(() => {
    const abort = new AbortController();
    setLoading(true);
    setError('');
    const sep = apiUrl.includes('?') ? '&' : '?';
    fetchJson<LiveVppGridPlan>(`${apiUrl}${sep}area_code=${areaCode}&model=ensemble`, {
      signal: abort.signal,
      timeout: 25000,
    })
      .then((res) => setData(res))
      .catch((e) => {
        if (!abort.signal.aborted) setError((e as Error).message);
      })
      .finally(() => {
        if (!abort.signal.aborted) setLoading(false);
      });
    return () => abort.abort();
  }, [apiUrl, areaCode]);

  return (
    <section className="price-card pf-vpp-live-card" style={{ opacity: loading && data ? 0.72 : 1, transition: 'opacity .15s ease' }}>
      <div className="price-section-head">
        <div>
          <span className="pf-kicker">LIVE GRID PHYSICS × QUANTITATIVE P10/P50/P90 · 明日实盘申报直连</span>
          <h2>
            明日（{data?.target_date || 'D+1'}）物理电网联动 VPP 申报预案 · {plantLabel}
          </h2>
          <p className="vpp-strategy-hint">
            直接接入全国 38 节点动态消纳调度 + 四模式融合 P10/P50/P90 定量电价预测，按当前电厂真实参数（含效率/折旧/政策费率）实时求解明日最优充放电计划
          </p>
        </div>
        <div className="vpp-switch" role="group" aria-label="切换联动电网省份">
          {QUICK_AREAS.map(([code, name]) => (
            <button
              key={code}
              type="button"
              className={areaCode === code ? 'active' : ''}
              onClick={() => setAreaCode(code)}
            >
              {name}
            </button>
          ))}
        </div>
      </div>

      {error && <div className="price-error"><span>{error}</span></div>}
      {!data && loading ? (
        <div className="price-chart-empty">正在耦合 38 节点物理电网与四模式定量电价预测求解明日申报预案…</div>
      ) : data && (
        <>
          <dl className="price-stats vpp-stats pf-vpp-kpis">
            <div>
              <dt>明日预测峰谷价差 (P50)</dt>
              <dd className="spread">
                {data.price_summary.p50_spread.toFixed(1)}
                <small>
                  {data.price_summary.p50_min.toFixed(0)}({String(data.price_summary.p50_min_hour).padStart(2, '0')}时) → {data.price_summary.p50_max.toFixed(0)}({String(data.price_summary.p50_max_hour).padStart(2, '0')}时) 元
                </small>
              </dd>
            </div>
            <div>
              <dt>建议充电时段</dt>
              <dd className="text">
                {fmtWins(data.schedule.charge_windows)}
                <small>计划充电 {data.schedule.charge_mwh.toFixed(2)} MWh</small>
              </dd>
            </div>
            <div>
              <dt>建议放电时段</dt>
              <dd className="text">
                {fmtWins(data.schedule.discharge_windows)}
                <small>计划放电 {data.schedule.discharge_mwh.toFixed(2)} MWh</small>
              </dd>
            </div>
            <div>
              <dt>明日预期净收益 (P50)</dt>
              <dd className={data.schedule.expected_profit_yuan >= 0 ? 'best' : 'negative'}>
                {fmtMoney(data.schedule.expected_profit_yuan)}
                <small>
                  保守 {fmtMoney(data.schedule.conservative_profit_yuan)} ～ 乐观 {fmtMoney(data.schedule.upside_profit_yuan)}
                </small>
              </dd>
            </div>
            <div>
              <dt>38 节点电网物理信号</dt>
              <dd className="text">
                利用率 {data.grid_signal.re_util_pct.toFixed(1)}%
                <small>
                  弃电 {data.grid_signal.curtail_gwh.toFixed(1)} GWh · 晚峰爬坡 {data.grid_signal.evening_net_load_ramp_gw.toFixed(1)} GW
                </small>
              </dd>
            </div>
          </dl>

          <div className="pf-vpp-signals">
            <span>
              <b>驱动模型</b>：{(data.ensemble_meta?.available_models || [data.model]).map((m) => m.toUpperCase()).join(' + ')}
            </span>
            {data.divergence && (
              <span>
                <b>四模式分歧</b>：{data.divergence.divergence_index_pct.toFixed(1)}%（{data.divergence.max_nl_spread_gw.toFixed(1)} GW）
              </span>
            )}
            {data.grid_signal.related_corridors.length > 0 && (
              <span>
                <b>关联断面</b>：
                {data.grid_signal.related_corridors
                  .map((c) => `${c.name} 峰值 ${c.peak_loading_pct.toFixed(0)}%`)
                  .join('；')}
              </span>
            )}
            {data.grid_signal.bottleneck_note && (
              <span><b>省内提示</b>：{data.grid_signal.bottleneck_note}</span>
            )}
          </div>
        </>
      )}
    </section>
  );
}

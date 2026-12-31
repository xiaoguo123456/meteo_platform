import { useEffect, useRef, useState } from 'react';
import { fetchJson } from './net';
import './price.css';

type BriefingAiStrategy = {
  headline: string;
  bullets: { tag: string; text: string }[];
  external_events: { title: string; url: string; impact: string }[];
  model_used?: string;
  updated_at?: string;
};

type BriefingPayload = {
  generated_at: string;
  target_date: string;
  model: string;
  headline: string;
  ai_strategy?: BriefingAiStrategy | null;
  markdown: string;
  ensemble_meta?: {
    available_models: string[];
    weights: Record<string, number>;
    weight_source: string;
  } | null;
  sections: {
    top_arbitrage: {
      area_code: string;
      name: string;
      region: string;
      recommendation: string;
      confidence: string;
      best_net_per_mwh: number;
      best_net_wan: number;
      p50_min: number;
      p50_max: number;
      p50_spread: number;
      charge_windows: string;
      discharge_windows: string;
    }[];
    deep_valley_watchlist: {
      area_code: string;
      name: string;
      max_valley_prob_pct: number;
      max_valley_hour: number;
      max_neg_prob_pct: number;
      p50_min: number;
      curtail_gwh: number;
    }[];
    high_peak_watchlist: {
      area_code: string;
      name: string;
      max_peak_prob_pct: number;
      max_peak_hour: number;
      p50_max: number;
      p90_max: number;
    }[];
    model_divergence_alerts: {
      area_code: string;
      name: string;
      level: string;
      divergence_index_pct: number;
      max_nl_spread_gw: number;
      peak_hour: number;
      avg_band_width: number;
    }[];
    corridor_congestion: {
      corridor_id: string;
      name: string;
      peak_loading_pct: number;
      congested_hours: number;
    }[];
    watershed_hydro_alerts: {
      basin_id: string;
      name: string;
      status: string;
      rain_snow_72h_mm: number;
      flood_wave_flag: boolean;
    }[];
    national_nuclear_gw: number | null;
    d1_verification_recap: {
      evaluated_dates: number;
      leader_model: string | null;
      leader_r: number | null;
      leader_arb_capture_pct: number | null;
      price_mae_median: number | null;
    };
  };
};

let briefingCache: BriefingPayload | null = null;

export default function TradingBriefingModal({
  open,
  onClose,
}: {
  open: boolean;
  onClose: () => void;
}) {
  const [data, setData] = useState<BriefingPayload | null>(() => briefingCache);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [showMd, setShowMd] = useState(false);
  const [copied, setCopied] = useState(false);

  const onCloseRef = useRef(onClose);
  onCloseRef.current = onClose;

  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') onCloseRef.current();
    };
    window.addEventListener('keydown', onKey);
    const abort = new AbortController();
    if (!briefingCache) setLoading(true);
    setError('');
    fetchJson<BriefingPayload>('/api/grid/briefing?model=ensemble', {
      signal: abort.signal,
      timeout: 25000,
    })
      .then((res) => {
        briefingCache = res;
        setData(res);
      })
      .catch((e) => {
        if (!abort.signal.aborted) setError((e as Error).message);
      })
      .finally(() => {
        if (!abort.signal.aborted) setLoading(false);
      });
    return () => {
      window.removeEventListener('keydown', onKey);
      abort.abort();
    };
  }, [open]);

  if (!open) return null;

  const copyMarkdown = async () => {
    if (!data?.markdown) return;
    try {
      await navigator.clipboard.writeText(data.markdown);
      setCopied(true);
      setTimeout(() => setCopied(false), 1800);
    } catch {
      /* ignore */
    }
  };

  return (
    <div className="pf-modal-backdrop" role="dialog" aria-modal="true" aria-label="每日盘前交易晨报" onClick={onClose}>
      <div className="pf-modal-panel" onClick={(e) => e.stopPropagation()}>
        <div className="pf-modal-head">
          <div>
            <span className="pf-kicker">DAILY 08:00 PRE-BIDDING BRIEFING · 飞书 / 钉钉 / 企业微信同源晨报</span>
            <h3>电力现货盘前交易晨报 {data ? `· 目标日 ${data.target_date}` : ''}</h3>
          </div>
          <div className="pf-modal-actions">
            <button type="button" className="pf-modal-btn" onClick={() => setShowMd((v) => !v)}>
              {showMd ? '卡片视图' : 'Markdown 原文'}
            </button>
            <button type="button" className="pf-modal-btn primary" onClick={() => void copyMarkdown()} disabled={!data}>
              {copied ? '已复制 Markdown' : '一键复制晨报'}
            </button>
            <button type="button" className="pf-modal-close" aria-label="关闭" onClick={onClose}>
              ×
            </button>
          </div>
        </div>

        <div className="pf-modal-body">
          {loading && !data && <div className="price-empty">正在汇集 29 省定量电价、四模式分歧与 90m-DEM 流域水情生成晨报…</div>}
          {error && <div className="price-error"><span>{error}</span></div>}

          {data && (
            showMd ? (
              <pre className="pf-md-pre">{data.markdown}</pre>
            ) : (
              <div className="pf-brief-grid">
                <div className="pf-brief-headline">
                  <strong>核心研判</strong>
                  <p>{data.headline}</p>
                  <small>
                    生成于 {data.generated_at} CST · 驱动模型：
                    {(data.ensemble_meta?.available_models || [data.model]).map((m) => m.toUpperCase()).join(' / ')}
                  </small>
                </div>

                {data.ai_strategy && (data.ai_strategy.headline || data.ai_strategy.bullets.length > 0) && (
                  <div className="pf-brief-ai">
                    <div className="pf-brief-ai-head">
                      <span className="pf-brief-ai-badge">AI 交易策略综述</span>
                      {data.ai_strategy.updated_at && <small>{data.ai_strategy.updated_at.slice(11, 16)} CST</small>}
                    </div>
                    {data.ai_strategy.headline && <p className="pf-brief-ai-lead">{data.ai_strategy.headline}</p>}
                    {data.ai_strategy.bullets.length > 0 && (
                      <ul className="pf-brief-ai-bullets">
                        {data.ai_strategy.bullets.map((b, i) => (
                          <li key={i}>
                            <span className="pf-brief-ai-tag">{b.tag}</span>
                            <span>{b.text}</span>
                          </li>
                        ))}
                      </ul>
                    )}
                    {data.ai_strategy.external_events.length > 0 && (
                      <div className="pf-brief-ai-events">
                        {data.ai_strategy.external_events.map((ev) => (
                          <a key={ev.url} href={ev.url} target="_blank" rel="noopener noreferrer">
                            <b>{ev.title}</b>
                            <span>{ev.impact}</span>
                          </a>
                        ))}
                      </div>
                    )}
                  </div>
                )}

                <div className="pf-brief-sec">
                  <h4>1. 明日储能套利 Top 5（10MW/20MWh）</h4>
                  <ul className="pf-brief-list">
                    {data.sections.top_arbitrage.slice(0, 5).map((p, idx) => (
                      <li key={p.area_code}>
                        <span>
                          <b>#{idx + 1} {p.name}</b> · {p.recommendation} · 充 {p.charge_windows} / 放 {p.discharge_windows}
                        </span>
                        <strong className="pf-hi-val">{p.best_net_per_mwh.toFixed(0)} 元/MWh ({p.best_net_wan.toFixed(2)}万)</strong>
                      </li>
                    ))}
                  </ul>
                </div>

                <div className="pf-brief-cols">
                  <div className="pf-brief-sec">
                    <h4>2. 深谷低价 (&lt;150 元) 重点预警</h4>
                    {data.sections.deep_valley_watchlist.length ? (
                      <ul className="pf-brief-list">
                        {data.sections.deep_valley_watchlist.slice(0, 5).map((p) => (
                          <li key={p.area_code}>
                            <span>
                              <b>{p.name}</b> ({String(p.max_valley_hour).padStart(2, '0')}:00 预计 {p.p50_min.toFixed(0)} 元)
                            </span>
                            <strong className="pf-hi-val">深谷 {p.max_valley_prob_pct.toFixed(0)}%</strong>
                          </li>
                        ))}
                      </ul>
                    ) : (
                      <p className="pf-brief-muted">明日暂无显著深谷风险省份。</p>
                    )}
                  </div>

                  <div className="pf-brief-sec">
                    <h4>3. 晚峰冲高 (≥500 元) 重点关注</h4>
                    {data.sections.high_peak_watchlist.length ? (
                      <ul className="pf-brief-list">
                        {data.sections.high_peak_watchlist.slice(0, 5).map((p) => (
                          <li key={p.area_code}>
                            <span>
                              <b>{p.name}</b> ({String(p.max_peak_hour).padStart(2, '0')}:00 预计 {p.p50_max.toFixed(0)} 元)
                            </span>
                            <strong className="pf-hi-pk">冲高 {p.max_peak_prob_pct.toFixed(0)}%</strong>
                          </li>
                        ))}
                      </ul>
                    ) : (
                      <p className="pf-brief-muted">明日晚峰整体温和。</p>
                    )}
                  </div>
                </div>

                <div className="pf-brief-cols">
                  <div className="pf-brief-sec">
                    <h4>4. 四模式天气分歧度（DART 风险）</h4>
                    {data.sections.model_divergence_alerts.length ? (
                      <ul className="pf-brief-list">
                        {data.sections.model_divergence_alerts.slice(0, 4).map((d) => (
                          <li key={d.area_code}>
                            <span>
                              <b>{d.name}</b> ({String(d.peak_hour).padStart(2, '0')}:00 净负荷分歧 {d.max_nl_spread_gw.toFixed(1)} GW)
                            </span>
                            <span className={`pf-tag pf-div-${d.level}`}>{d.divergence_index_pct.toFixed(1)}%</span>
                          </li>
                        ))}
                      </ul>
                    ) : (
                      <p className="pf-brief-muted">四套 NWP 气象模式趋势一致，确定性高。</p>
                    )}
                  </div>

                  <div className="pf-brief-sec">
                    <h4>5. 通道拥堵 &amp; 90m-DEM 流域水核电</h4>
                    <ul className="pf-brief-list">
                      {data.sections.corridor_congestion.slice(0, 2).map((c) => (
                        <li key={c.corridor_id}>
                          <span>通道 · <b>{c.name}</b></span>
                          <strong>负载 {c.peak_loading_pct.toFixed(0)}% ({c.congested_hours}h)</strong>
                        </li>
                      ))}
                      {data.sections.watershed_hydro_alerts.slice(0, 2).map((b) => (
                        <li key={b.basin_id}>
                          <span>流域 · <b>{b.name}</b> ({b.status})</span>
                          <span>72h 雨+雪融 {b.rain_snow_72h_mm.toFixed(0)}mm</span>
                        </li>
                      ))}
                      {data.sections.national_nuclear_gw != null && (
                        <li>
                          <span>沿海 20 座核电基地实时可用基荷</span>
                          <strong>{data.sections.national_nuclear_gw.toFixed(1)} GW</strong>
                        </li>
                      )}
                    </ul>
                  </div>
                </div>
              </div>
            )
          )}
        </div>
      </div>
    </div>
  );
}

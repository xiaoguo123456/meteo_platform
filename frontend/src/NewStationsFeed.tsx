import { useCallback, useEffect, useMemo, useState } from 'react';
import { gwFromMw } from './outlookPower';
import { fetchJson } from './net';
import './new-stations-feed.css';

export type StationSourceTrace = {
  source?: string;
  source_id?: string;
  source_url?: string;
  updated_at?: string;
  at?: string;
};

export type NewStationItem = {
  id: string;
  name: string;
  short_name: string;
  type: 'wind' | 'solar';
  capacity_kw: number;
  capacity_mw: number;
  latitude: number;
  longitude: number;
  province: string;
  city: string;
  district: string;
  owner_name: string;
  coord_precision: string;
  confidence: number;
  source: string;
  source_label: string;
  source_url: string;
  source_title: string;
  raw_excerpt: string;
  sources: StationSourceTrace[];
  added_day: string;
  created_at: string;
  updated_at: string;
};

export type NewStationDayGroup = {
  day: string;
  count: number;
  wind_count: number;
  solar_count: number;
  capacity_mw: number;
  items: NewStationItem[];
};

export type NewStationsFeedResponse = {
  summary: {
    today: string;
    today_count: number;
    today_capacity_mw: number;
    week_count: number;
    week_capacity_mw: number;
    total_synced_count: number;
    total_synced_capacity_mw: number;
    latest_sync_at: string | null;
  };
  by_day: NewStationDayGroup[];
  items: NewStationItem[];
};

type Props = {
  variant?: 'full' | 'compact';
  capacityUnit?: 'GW' | 'MW';
  onOpenStation?: (stationId: string) => void;
  initialData?: NewStationsFeedResponse | null;
  initialLoading?: boolean;
  onViewAll?: () => void;
};

const SOURCE_CODE_LABELS: Record<string, string> = {
  nea_jdlk: '国家能源局建档立卡名录',
  nea_license: '国家能源局发电业务许可',
  nea_backfill: '国家能源局发电业务许可',
  wind_tavily: '全网风电并网直采',
  news_grid: '行业并网快讯',
  osm: 'OpenStreetMap 实测地图',
  manual_llm: '官方公告 AI 收录',
  custom: '平台核验收录',
};

const PRECISION_META: Record<string, { label: string; tone: 'green' | 'blue' | 'gray' }> = {
  exact_plant: { label: '厂区实测坐标', tone: 'green' },
  manual_verified: { label: '核验坐标', tone: 'green' },
  baidu_poi: { label: '百度 POI 定位', tone: 'green' },
  baidu_town: { label: '乡镇级定位', tone: 'blue' },
  baidu_county: { label: '区县级定位', tone: 'blue' },
  county_adcode: { label: '国标县级定位', tone: 'blue' },
  unknown: { label: '已核验坐标', tone: 'gray' },
};

function sourceTone(code: string): 'official' | 'news' | 'osm' | 'other' {
  if (code === 'nea_jdlk' || code === 'nea_license' || code === 'nea_backfill') return 'official';
  if (code === 'news_grid' || code === 'wind_tavily') return 'news';
  if (code === 'osm') return 'osm';
  return 'other';
}

function isHttpUrl(url?: string | null): boolean {
  return Boolean(url && /^https?:\/\//i.test(url.trim()));
}

function urlHost(url?: string | null): string {
  if (!url) return '';
  try {
    return new URL(url).hostname;
  } catch {
    return '';
  }
}

function fmtDateTime(iso?: string | null): string {
  if (!iso) return '—';
  try {
    return new Intl.DateTimeFormat('zh-CN', {
      timeZone: 'Asia/Shanghai',
      year: 'numeric',
      month: '2-digit',
      day: '2-digit',
      hour: '2-digit',
      minute: '2-digit',
      hour12: false,
    })
      .format(new Date(iso))
      .replace(/\//g, '-');
  } catch {
    return iso.slice(0, 16);
  }
}

function fmtShortTime(iso?: string | null): string {
  if (!iso) return '—';
  try {
    return new Intl.DateTimeFormat('zh-CN', {
      timeZone: 'Asia/Shanghai',
      month: '2-digit',
      day: '2-digit',
      hour: '2-digit',
      minute: '2-digit',
      hour12: false,
    })
      .format(new Date(iso))
      .replace(/\//g, '-');
  } catch {
    return iso.slice(5, 16);
  }
}

function fmtDayHeading(day: string, today: string): string {
  if (day === today) return `今天 · ${day}`;
  try {
    const t0 = new Date(`${today}T00:00:00+08:00`).getTime();
    const d0 = new Date(`${day}T00:00:00+08:00`).getTime();
    const diffDays = Math.round((t0 - d0) / 86_400_000);
    if (diffDays === 1) return `昨天 · ${day}`;
    const wd = new Intl.DateTimeFormat('zh-CN', {
      weekday: 'short',
      timeZone: 'Asia/Shanghai',
    }).format(new Date(`${day}T00:00:00+08:00`));
    return `${day} · ${wd}`;
  } catch {
    return day;
  }
}

function formatMw(mw: number): string {
  if (!Number.isFinite(mw)) return '—';
  const abs = Math.abs(mw);
  const maxDigits = abs > 0 && abs < 1 ? 2 : abs >= 1000 ? 0 : 1;
  return mw.toLocaleString('zh-CN', {
    minimumFractionDigits: 0,
    maximumFractionDigits: maxDigits,
  });
}

function fmtCapacity(mw: number, unit: 'GW' | 'MW'): string {
  if (!Number.isFinite(mw)) return '—';
  if (unit === 'GW') return `${gwFromMw(mw)} GW`;
  return `${formatMw(mw)} MW`;
}

function fmtRegion(item: Pick<NewStationItem, 'province' | 'city' | 'district'>): string {
  const parts = [item.province, item.city, item.district].filter((v) => v && v.trim());
  const dedup: string[] = [];
  for (const p of parts) {
    if (!dedup.includes(p)) dedup.push(p);
  }
  return dedup.length ? dedup.join(' · ') : '中国大陆';
}

function StationDetailModal({
  station,
  capacityUnit,
  onClose,
  onOpenStation,
}: {
  station: NewStationItem;
  capacityUnit: 'GW' | 'MW';
  onClose: () => void;
  onOpenStation?: (stationId: string) => void;
}) {
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') onClose();
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [onClose]);

  const precision = PRECISION_META[station.coord_precision] ?? PRECISION_META.unknown;
  const tone = sourceTone(station.source);
  const validSourceUrl = isHttpUrl(station.source_url);
  const host = urlHost(station.source_url);
  const traces = (station.sources || []).filter((t) => t && (t.source || t.source_url));

  return (
    <div
      className="nsf-modal-backdrop"
      role="dialog"
      aria-modal="true"
      aria-labelledby="nsf-modal-title"
      onClick={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <div className="nsf-modal">
        <header className="nsf-modal-head">
          <div className="nsf-modal-title-wrap">
            <div className="nsf-modal-badges">
              <span className={`nsf-type-pill ${station.type}`}>
                {station.type === 'wind' ? '风电' : '光伏'}
              </span>
              <span className="nsf-cap-pill">{fmtCapacity(station.capacity_mw, capacityUnit)}</span>
              <span className={`nsf-src-pill ${tone}`}>{station.source_label}</span>
            </div>
            <h3 id="nsf-modal-title">{station.name}</h3>
            <p className="nsf-modal-sub">
              {fmtRegion(station)} · 收录于 {fmtDateTime(station.created_at)} 北京时间
            </p>
          </div>
          <button
            type="button"
            className="nsf-modal-close"
            onClick={onClose}
            aria-label="关闭场站详情弹窗"
          >
            ×
          </button>
        </header>

        <div className="nsf-modal-body">
          <section className="nsf-detail-section">
            <div className="nsf-section-label">场站基础参数</div>
            <div className="nsf-param-grid">
              <div className="nsf-param-box">
                <span>装机容量</span>
                <strong>
                  {capacityUnit === 'GW' ? gwFromMw(station.capacity_mw) : formatMw(station.capacity_mw)}{' '}
                  <small>{capacityUnit}</small>
                </strong>
                {capacityUnit === 'MW' && <em>{Math.round(station.capacity_kw).toLocaleString('zh-CN')} kW</em>}
              </div>
              <div className="nsf-param-box">
                <span>所属区域</span>
                <strong>{station.province || '—'}</strong>
                <em>{[station.city, station.district].filter(Boolean).join(' · ') || '行政区已核验'}</em>
              </div>
              <div className="nsf-param-box">
                <span>地理坐标 (WGS-84)</span>
                <strong className="nsf-mono">
                  {station.latitude.toFixed(4)}°N, {station.longitude.toFixed(4)}°E
                </strong>
                <em>
                  <span className={`nsf-prec-tag ${precision.tone}`}>{precision.label}</span>
                </em>
              </div>
              <div className="nsf-param-box">
                <span>业主 / 申报单位</span>
                <strong>{station.owner_name || '原文未披露'}</strong>
                <em>AI 核验置信度 {Math.round(station.confidence * 100)}%</em>
              </div>
            </div>
          </section>

          <section className="nsf-detail-section">
            <div className="nsf-section-label">信息源与原文出处</div>
            <div className="nsf-source-card">
              <div className="nsf-source-card-top">
                <span className={`nsf-src-pill ${tone}`}>{station.source_label}</span>
                <span className="nsf-source-day">播报日期：{station.added_day}</span>
              </div>
              <div className="nsf-source-title">
                {station.source_title || `${station.source_label}自动采集记录`}
              </div>
              {station.raw_excerpt && (
                <blockquote className="nsf-source-excerpt">{station.raw_excerpt}</blockquote>
              )}
              <div className="nsf-source-actions">
                {validSourceUrl ? (
                  <a
                    className="nsf-source-link"
                    href={station.source_url}
                    target="_blank"
                    rel="noopener noreferrer"
                  >
                    打开原始信息源 / 官方公告 ↗
                  </a>
                ) : (
                  <span className="nsf-source-nolink">该条记录暂无公开外链</span>
                )}
                {host && <span className="nsf-source-host">来源域名：{host}</span>}
              </div>
            </div>

            {traces.length > 0 && (
              <div className="nsf-trace-list">
                <div className="nsf-trace-head">多源核验溯源（{traces.length} 条）</div>
                {traces.map((t, idx) => {
                  const label = SOURCE_CODE_LABELS[t.source || ''] || t.source || '公开来源';
                  const linkOk = isHttpUrl(t.source_url);
                  const traceTs = t.updated_at || t.at;
                  return (
                    <div key={`${t.source || 's'}-${traceTs || idx}-${idx}`} className="nsf-trace-item">
                      <span className={`nsf-src-dot ${sourceTone(t.source || '')}`} />
                      <span className="nsf-trace-name">{label}</span>
                      <span className="nsf-trace-time">{fmtShortTime(traceTs)}</span>
                      {linkOk && (
                        <a
                          href={t.source_url}
                          target="_blank"
                          rel="noopener noreferrer"
                          className="nsf-trace-link"
                        >
                          查看出处 ↗
                        </a>
                      )}
                    </div>
                  );
                })}
              </div>
            )}
          </section>
        </div>

        <footer className="nsf-modal-foot">
          <button type="button" className="nsf-btn-secondary" onClick={onClose}>
            关闭
          </button>
          {onOpenStation && (
            <button
              type="button"
              className="nsf-btn-primary"
              onClick={() => {
                onClose();
                onOpenStation(station.id);
              }}
            >
              查看该场站气象与功率预测 →
            </button>
          )}
        </footer>
      </div>
    </div>
  );
}

export default function NewStationsFeed({
  variant = 'full',
  capacityUnit = 'MW',
  onOpenStation,
  initialData,
  initialLoading,
  onViewAll,
}: Props) {
  const controlled = initialData !== undefined;
  const [data, setData] = useState<NewStationsFeedResponse | null>(initialData ?? null);
  const [loading, setLoading] = useState(controlled ? Boolean(initialLoading) : true);
  const [error, setError] = useState('');
  const [typeFilter, setTypeFilter] = useState<'all' | 'wind' | 'solar'>('all');
  const [expanded, setExpanded] = useState(false);
  const [compactOpen, setCompactOpen] = useState(false);
  const [activeStation, setActiveStation] = useState<NewStationItem | null>(null);

  useEffect(() => {
    if (!controlled) return;
    setData(initialData ?? null);
    if (initialLoading !== undefined) setLoading(initialLoading);
  }, [controlled, initialData, initialLoading]);

  const loadFeed = useCallback(async (signal?: AbortSignal) => {
    setLoading(true);
    setError('');
    try {
      const body = await fetchJson<NewStationsFeedResponse>(
        '/api/stations/new-feed?days=30&limit=60',
        { signal, timeout: 15000, retries: 1 },
      );
      if (signal?.aborted) return;
      setData(body);
    } catch (e) {
      if (!signal?.aborted) {
        setError(e instanceof Error ? e.message : '每日新增场站播报读取失败');
      }
    } finally {
      if (!signal?.aborted) setLoading(false);
    }
  }, []);

  useEffect(() => {
    if (controlled) return;
    const abort = new AbortController();
    void loadFeed(abort.signal);
    return () => abort.abort();
  }, [controlled, loadFeed]);

  const filteredItems = useMemo(() => {
    const all = data?.items ?? [];
    if (typeFilter === 'all') return all;
    return all.filter((item) => item.type === typeFilter);
  }, [data, typeFilter]);

  const visibleLimit = expanded ? filteredItems.length : variant === 'compact' ? 6 : 8;

  const groupedVisible = useMemo(() => {
    const slice = filteredItems.slice(0, visibleLimit);
    const map = new Map<string, NewStationDayGroup>();
    for (const item of slice) {
      let grp = map.get(item.added_day);
      if (!grp) {
        grp = {
          day: item.added_day,
          count: 0,
          wind_count: 0,
          solar_count: 0,
          capacity_mw: 0,
          items: [],
        };
        map.set(item.added_day, grp);
      }
      grp.count += 1;
      if (item.type === 'wind') grp.wind_count += 1;
      else grp.solar_count += 1;
      grp.capacity_mw = Number((grp.capacity_mw + item.capacity_mw).toFixed(2));
      grp.items.push(item);
    }
    return Array.from(map.values()).sort((a, b) => (a.day < b.day ? 1 : -1));
  }, [filteredItems, visibleLimit]);

  const summary = data?.summary;
  const latestItem = data?.items?.[0] ?? null;

  const renderFeedBody = () => {
    if (loading && !data) {
      return <div className="nsf-state">正在同步每日新增场站播报…</div>;
    }
    if (error && !data) {
      return (
        <div className="nsf-state nsf-state-error">
          <span>{error}</span>
          <button type="button" onClick={() => void loadFeed()}>
            重试
          </button>
        </div>
      );
    }
    if (!filteredItems.length) {
      return (
        <div className="nsf-empty">
          {typeFilter !== 'all' && (data?.items?.length ?? 0) > 0 ? (
            <>
              当前筛选条件下暂无新增{typeFilter === 'wind' ? '风电' : '光伏'}场站，
              <button type="button" className="nsf-inline-link" onClick={() => setTypeFilter('all')}>
                查看全部类型
              </button>
            </>
          ) : (
            '系统每日北京时间 03:30 自动采集国家能源局发电业务许可、行业并网快讯与 OSM 实测数据，新收录的在运场站将在此实时播报。'
          )}
        </div>
      );
    }

    return (
      <>
        <div className="nsf-timeline">
          {groupedVisible.map((grp) => (
            <div key={grp.day} className="nsf-day-group">
              <div className="nsf-day-head">
                <span className="nsf-day-label">
                  {fmtDayHeading(grp.day, summary?.today || '')}
                </span>
                <span className="nsf-day-stats">
                  新增 <b>+{grp.count}</b> 座
                  {grp.wind_count > 0 && ` · 风电 ${grp.wind_count}`}
                  {grp.solar_count > 0 && ` · 光伏 ${grp.solar_count}`}
                  {` · ${fmtCapacity(grp.capacity_mw, capacityUnit)}`}
                </span>
              </div>
              <div className="nsf-list">
                {grp.items.map((item) => (
                  <button
                    key={item.id}
                    type="button"
                    className="nsf-row"
                    onClick={() => setActiveStation(item)}
                  >
                    <span className={`nsf-type-pill ${item.type}`}>
                      {item.type === 'wind' ? '风电' : '光伏'}
                    </span>
                    <span className="nsf-row-main">
                      <strong>{item.name}</strong>
                      <small>
                        {fmtRegion(item)}
                        {item.owner_name ? ` · ${item.owner_name}` : ''}
                        {item.source_title ? ` · 《${item.source_title}》` : ''}
                      </small>
                    </span>
                    <span className="nsf-row-cap">{fmtCapacity(item.capacity_mw, capacityUnit)}</span>
                    <span className={`nsf-src-pill ${sourceTone(item.source)}`}>
                      {item.source_label}
                    </span>
                    <span className="nsf-row-cta">详情与出处 ›</span>
                  </button>
                ))}
              </div>
            </div>
          ))}
        </div>

        {filteredItems.length > (variant === 'compact' ? 6 : 8) && (
          <div className="nsf-more-wrap">
            <button
              type="button"
              className="nsf-more-btn"
              onClick={() => setExpanded((v) => !v)}
            >
              {expanded
                ? '收起播报列表'
                : `展开全部 ${filteredItems.length} 条新增场站播报`}
            </button>
          </div>
        )}
      </>
    );
  };

  if (variant === 'compact') {
    return (
      <>
        <section className="nsf-compact" aria-label="每日新增场站播报">
          <div className="nsf-compact-bar">
            <div className="nsf-compact-left">
              <span className="nsf-live-dot" aria-hidden="true" />
              <span className="nsf-compact-title">每日新增场站播报</span>
              <span className="nsf-compact-pills">
                <span className={summary && summary.today_count > 0 ? 'highlight' : ''}>
                  今日 +{summary?.today_count ?? 0} 座
                </span>
                <span>近 7 日 +{summary?.week_count ?? 0} 座</span>
                <span>累计 +{summary?.total_synced_count ?? 0} 座</span>
              </span>
              {latestItem && (
                <button
                  type="button"
                  className="nsf-compact-latest"
                  onClick={() => setActiveStation(latestItem)}
                  title="点击查看最新收录场站的参数与信息源"
                >
                  <i className={latestItem.type} />
                  <span>
                    最新：{latestItem.name}（{fmtCapacity(latestItem.capacity_mw, capacityUnit)} ·{' '}
                    {latestItem.province || '中国'}）
                  </span>
                  <em>查看出处 ›</em>
                </button>
              )}
            </div>
            <button
              type="button"
              className={`nsf-compact-toggle ${!onViewAll && compactOpen ? 'open' : ''}`}
              aria-expanded={onViewAll ? undefined : compactOpen}
              onClick={() => (onViewAll ? onViewAll() : setCompactOpen((v) => !v))}
            >
              {onViewAll
                ? `全部播报${data?.items?.length ? ` (${data.items.length})` : ''} ▸`
                : compactOpen
                  ? '收起播报'
                  : `查看播报列表${data?.items?.length ? ` (${data.items.length})` : ''}`}
            </button>
          </div>

          {compactOpen && (
            <div className="nsf-compact-drawer">
              <div className="nsf-compact-drawer-head">
                <span className="nsf-compact-hint">
                  点击任意新增场站可查看坐标、装机、原始公告/报道链接，并一键切换至该场站功率预测
                </span>
                <div className="nsf-filter-pills" role="tablist" aria-label="按类型筛选">
                  {(['all', 'wind', 'solar'] as const).map((t) => (
                    <button
                      key={t}
                      type="button"
                      className={typeFilter === t ? 'active' : ''}
                      onClick={() => setTypeFilter(t)}
                    >
                      {t === 'all' ? '全部' : t === 'wind' ? '风电' : '光伏'}
                    </button>
                  ))}
                </div>
              </div>
              {renderFeedBody()}
            </div>
          )}
        </section>

        {activeStation && (
          <StationDetailModal
            capacityUnit={capacityUnit}
            station={activeStation}
            onClose={() => setActiveStation(null)}
            onOpenStation={onOpenStation}
          />
        )}
      </>
    );
  }

  return (
    <>
      <section className="outlook-card nsf-card" aria-label="每日新增场站播报">
        <div className="nsf-head">
          <div className="nsf-head-left">
            <span className="nsf-kicker">
              <i className="nsf-live-dot" aria-hidden="true" />
              DAILY STATION BROADCAST
            </span>
            <h2>每日新增场站播报</h2>
            <p className="nsf-subtitle">
              AI 每日自动采集国家能源局发电业务许可、行业并网快讯与 OSM 数据并完成坐标核验；点击任意条目可查看场站参数、原始信息源及功率预测
            </p>
          </div>
          <div className="nsf-head-right">
            <div className="nsf-summary-pills">
              <div className={summary && summary.today_count > 0 ? 'accent' : ''}>
                <span>今日新增</span>
                <strong>
                  +{summary?.today_count ?? 0} <small>座</small>
                </strong>
                <em>{fmtCapacity(summary?.today_capacity_mw ?? 0, capacityUnit)}</em>
              </div>
              <div>
                <span>近 7 日新增</span>
                <strong>
                  +{summary?.week_count ?? 0} <small>座</small>
                </strong>
                <em>{fmtCapacity(summary?.week_capacity_mw ?? 0, capacityUnit)}</em>
              </div>
              <div>
                <span>累计自动收录</span>
                <strong>
                  +{summary?.total_synced_count ?? 0} <small>座</small>
                </strong>
                <em>{fmtCapacity(summary?.total_synced_capacity_mw ?? 0, capacityUnit)}</em>
              </div>
            </div>
          </div>
        </div>

        <div className="nsf-toolbar">
          <div className="nsf-filter-pills" role="tablist" aria-label="按新能源类型筛选">
            {(['all', 'wind', 'solar'] as const).map((t) => (
              <button
                key={t}
                type="button"
                className={typeFilter === t ? 'active' : ''}
                onClick={() => setTypeFilter(t)}
              >
                {t === 'all' ? '全部类型' : t === 'wind' ? '风电' : '光伏'}
              </button>
            ))}
          </div>
          <div className="nsf-meta-right">
            {summary?.latest_sync_at && (
              <span>最近同步：{fmtShortTime(summary.latest_sync_at)} 北京时间</span>
            )}
            <span>共 {filteredItems.length} 条播报</span>
          </div>
        </div>

        {renderFeedBody()}
      </section>

      {activeStation && (
        <StationDetailModal
          capacityUnit={capacityUnit}
          station={activeStation}
          onClose={() => setActiveStation(null)}
          onOpenStation={onOpenStation}
        />
      )}
    </>
  );
}

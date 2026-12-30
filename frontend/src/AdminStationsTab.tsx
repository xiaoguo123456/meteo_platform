import { useCallback, useEffect, useRef, useState } from 'react';
import AdminStationsCatalogBrowser from './AdminStationsCatalogBrowser';
import CustomSelect from './CustomSelect';
import AdminPagination from './admin/AdminPagination';
import { fmtCompactNum, fmtDateTime, fmtLogTime } from './admin/types';
import { fetchJson, mutateJson } from './net';

type SyncRunRow = {
  id: number;
  source: string;
  trigger_mode: string;
  started_at: string;
  finished_at: string | null;
  status: string;
  docs_scanned: number;
  llm_calls: number;
  auto_merged: number;
  queued_review: number;
  skipped: number;
  message: string;
};

type SyncLogRow = {
  id: number;
  run_id: number;
  source: string;
  level: 'info' | 'ok' | 'skip' | 'warn' | 'error';
  message: string;
  created_at: string;
};

type LogFilter = 'all' | 'ok' | 'warn' | 'skip';

type CalibrationRow = {
  period: string;
  scope: string;
  wind_gw: number | null;
  solar_gw: number | null;
  distributed_solar_gw: number | null;
  source_url: string;
  source_title: string;
  updated_at: string;
};

type StationSyncOverview = {
  catalog: {
    total_stations: number;
    total_capacity_gw: number;
    wind_capacity_gw: number;
    solar_capacity_gw: number;
    synced_master_count: number;
    master_by_source: { source: string; count: number; capacity_gw: number }[];
  };
  candidates: {
    auto_merged?: number;
    excluded?: number;
    total?: number;
  };
  processed_documents: number;
  llm: {
    configured: boolean;
    model: string;
    env_default_model?: string;
    calls_today: number;
    calls_limit: number;
    tokens_today: number;
    tokens_limit: number;
  };
  baidu_geocoder_configured: boolean;
  tavily_pool?: {
    configured: boolean;
    total_keys: number;
    healthy_keys: number;
    exhausted_keys: number;
    calls_today: number;
    daily_limit: number;
  };
  sync_running: boolean;
  calibration: {
    period: string | null;
    national: CalibrationRow | null;
    provinces: CalibrationRow[];
  };
  distributed_pv?: {
    period: string;
    total_distributed_gw: number;
    household_gw: number;
    commercial_gw: number;
    province_count: number;
    county_count?: number;
    measured_county_count?: number;
    calibrated_county_count?: number;
    warning_county_count?: number;
    named_project_count?: number;
    named_project_mw?: number;
    exact_coord_project_count?: number;
    rooftop_prior_cities?: number;
  };
  recent_runs: SyncRunRow[];
};

type AuditRecordRow = {
  id: number;
  dedup_action: string;
  matched_station_id: string;
  matched_station_name: string;
  match_distance_km: number | null;
  name: string;
  type: 'wind' | 'solar';
  capacity_kw: number | null;
  province: string;
  city: string;
  district: string;
  location_hint: string;
  latitude: number | null;
  longitude: number | null;
  coord_precision: string;
  owner_name: string;
  project_status: string;
  source: string;
  source_id: string;
  source_url: string;
  source_title: string;
  raw_excerpt: string;
  llm_reason: string;
  confidence: number;
  review_status: 'auto_merged' | 'excluded' | 'approved' | 'rejected' | 'pending';
  created_at: string;
  reviewed_at: string | null;
};

type ModelsResp = {
  current: string;
  env_default: string;
  luna_models: string[];
  models: string[];
};

type AuditFilter = 'all' | 'auto_merged' | 'excluded';

const SOURCE_LABELS: Record<string, string> = {
  all: '全源同步',
  nea_jdlk: '建档立卡名录',
  wind_tavily: '风电缺口补扫',
  osm: 'OSM 增量',
  nea_license: '能源局许可',
  nea_backfill: '历史许可回溯',
  news_grid: '行业并网快讯',
  nea_stats: '能源局月报',
  distributed_county: '县级分布式承载力',
  manual_llm: 'AI 公告解析',
  custom: '人工录入',
  system: '系统',
};

const RUN_STATUS_META: Record<string, { label: string; badge: string }> = {
  ok: { label: '完成', badge: 'admin-badge-green' },
  running: { label: '运行中', badge: 'admin-badge-blue' },
  interrupted: { label: '已中断', badge: 'admin-badge-amber' },
  partial: { label: '配额熔断', badge: 'admin-badge-amber' },
  error: { label: '失败', badge: 'admin-badge-red' },
  skipped: { label: '已跳过', badge: 'admin-badge-gray' },
};

const PRECISION_LABELS: Record<string, { label: string; tone: string }> = {
  exact_plant: { label: '厂区坐标', tone: 'green' },
  manual_verified: { label: '核验坐标', tone: 'green' },
  baidu_poi: { label: '百度 POI', tone: 'green' },
  baidu_town: { label: '乡镇级', tone: 'blue' },
  baidu_county: { label: '区县级', tone: 'blue' },
  county_adcode: { label: '国标县级', tone: 'blue' },
  baidu_city: { label: '地市级（过粗）', tone: 'amber' },
  baidu_province: { label: '省级（过粗）', tone: 'red' },
  none: { label: '未定位', tone: 'red' },
  unknown: { label: '未知', tone: 'gray' },
};

export default function AdminStationsTab({
  refreshNonce = 0,
}: {
  refreshNonce?: number;
}) {
  const [overview, setOverview] = useState<StationSyncOverview | null>(null);
  const [statusFilter, setStatusFilter] = useState<AuditFilter>('all');
  const [candPage, setCandPage] = useState(1);
  const [candPageSize, setCandPageSize] = useState(20);
  const [candTotal, setCandTotal] = useState(0);
  const [candTotalPages, setCandTotalPages] = useState(1);
  const [records, setRecords] = useState<AuditRecordRow[]>([]);
  const [logs, setLogs] = useState<SyncLogRow[]>([]);
  const [logsOpen, setLogsOpen] = useState(true);
  const [logFilter, setLogFilter] = useState<LogFilter>('all');
  const logBoxRef = useRef<HTMLDivElement | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');

  // 手动触发同步状态
  const [syncBusy, setSyncBusy] = useState<string | null>(null);

  // 大模型列表探测与切换
  const [modelsOpen, setModelsOpen] = useState(false);
  const [modelsLoading, setModelsLoading] = useState(false);
  const [modelsInfo, setModelsInfo] = useState<ModelsResp | null>(null);
  const [selectedModel, setSelectedModel] = useState('');
  const [modelSaving, setModelSaving] = useState(false);
  const [modelTesting, setModelTesting] = useState(false);
  const [modelTestMsg, setModelTestMsg] = useState<{ ok: boolean; text: string } | null>(null);
  const [quotaCalls, setQuotaCalls] = useState('25000');
  const [quotaTokens, setQuotaTokens] = useState('100000000');
  const [quotaSaving, setQuotaSaving] = useState(false);

  const loadAbortRef = useRef<AbortController | null>(null);
  const loadInFlightRef = useRef(false);

  const loadAll = useCallback(
    async (silent = false) => {
      if (silent && loadInFlightRef.current) return;
      loadAbortRef.current?.abort();
      const abort = new AbortController();
      loadAbortRef.current = abort;
      loadInFlightRef.current = true;
      if (!silent) setLoading(true);
      try {
        const [ov, cand, logRes] = await Promise.all([
          fetchJson<StationSyncOverview>('/api/admin/stations/sync-overview', { cache: 'no-store', signal: abort.signal }),
          fetchJson<{ items: AuditRecordRow[]; total?: number; page?: number; total_pages?: number }>(
            `/api/admin/stations/candidates?status=${statusFilter}&page=${candPage}&page_size=${candPageSize}`,
            { cache: 'no-store', signal: abort.signal },
          ),
          fetchJson<{ items: SyncLogRow[] }>('/api/admin/stations/logs?limit=160', {
            cache: 'no-store',
            signal: abort.signal,
          }).catch(() => ({ items: [] })),
        ]);
        if (abort.signal.aborted) return;
        setOverview(ov);
        setRecords(cand.items || []);
        setCandTotal(cand.total ?? (cand.items || []).length);
        setCandTotalPages(cand.total_pages ?? 1);
        if (cand.page && cand.page !== candPage) setCandPage(cand.page);
        setLogs(logRes.items || []);
        setError('');
      } catch (e) {
        if (!abort.signal.aborted) {
          setError(e instanceof Error ? e.message : '加载场站同步数据失败');
        }
      } finally {
        if (loadAbortRef.current === abort) {
          loadInFlightRef.current = false;
        }
        if (!silent && !abort.signal.aborted) setLoading(false);
      }
    },
    [statusFilter, candPage, candPageSize],
  );

  useEffect(() => {
    void loadAll();
    return () => {
      loadAbortRef.current?.abort();
      loadInFlightRef.current = false;
    };
  }, [loadAll, refreshNonce]);

  useEffect(() => {
    if (!overview?.sync_running) return;
    const poll = () => {
      if (!document.hidden) void loadAll(true);
    };
    const timer = window.setInterval(poll, 3000);
    const onVis = () => {
      if (!document.hidden) void loadAll(true);
    };
    document.addEventListener('visibilitychange', onVis);
    return () => {
      window.clearInterval(timer);
      document.removeEventListener('visibilitychange', onVis);
    };
  }, [overview?.sync_running, loadAll]);

  const logAutoFollowRef = useRef(true);

  useEffect(() => {
    const el = logBoxRef.current;
    if (!el || !logsOpen) return;
    if (logAutoFollowRef.current) {
      el.scrollTop = el.scrollHeight;
    }
  }, [logs, logsOpen, logFilter]);

  const triggerSync = async (
    source:
      | 'all'
      | 'nea_jdlk'
      | 'wind_tavily'
      | 'osm'
      | 'nea_license'
      | 'nea_backfill'
      | 'news_grid'
      | 'nea_stats'
      | 'distributed_county',
  ) => {
    setSyncBusy(source);
    setError('');
    setNotice('');
    try {
      const res = await mutateJson<{ ok: boolean; message: string }>('/api/admin/stations/sync', {
        method: 'POST',
        body: { source },
        timeout: 20000,
      });
      setNotice(res.message || '同步任务已触发');
      await loadAll(true);
    } catch (e) {
      setError(e instanceof Error ? e.message : '触发同步失败');
    } finally {
      setSyncBusy(null);
    }
  };

  const handleOpenModels = async () => {
    if (modelsOpen) {
      setModelsOpen(false);
      return;
    }
    if (overview) {
      setQuotaCalls(String(overview.llm.calls_limit || 25000));
      setQuotaTokens(String(overview.llm.tokens_limit || 100000000));
    }
    setModelsOpen(true);
    setModelsLoading(true);
    setError('');
    try {
      const res = await fetchJson<ModelsResp>('/api/admin/stations/models', { cache: 'no-store' });
      setModelsInfo(res);
      setSelectedModel(res.current || '');
    } catch (e) {
      setError(e instanceof Error ? e.message : '拉取可用模型列表失败');
    } finally {
      setModelsLoading(false);
    }
  };

  const handleSaveQuota = async () => {
    const calls = Math.round(Number(quotaCalls));
    const tokens = Math.round(Number(quotaTokens));
    if (!Number.isFinite(calls) || calls < 10 || calls > 500_000) {
      setError('每日调用上限需在 10 ～ 500,000 次之间');
      return;
    }
    if (!Number.isFinite(tokens) || tokens < 50000 || tokens > 5_000_000_000) {
      setError('每日 Token 上限需在 50,000 ～ 5,000,000,000 之间');
      return;
    }
    setQuotaSaving(true);
    setError('');
    try {
      const res = await mutateJson<{ ok: boolean; daily_calls_limit: number; daily_tokens_limit: number }>(
        '/api/admin/stations/quota',
        {
          method: 'POST',
          body: { daily_calls_limit: calls, daily_tokens_limit: tokens },
          timeout: 15000,
        },
      );
      setNotice(`已更新每日配额上限：${res.daily_calls_limit} 次 / ${fmtCompactNum(res.daily_tokens_limit)} Token`);
      await loadAll(true);
    } catch (e) {
      setError(e instanceof Error ? e.message : '保存每日配额上限失败');
    } finally {
      setQuotaSaving(false);
    }
  };

  const handleSaveModel = async (targetModel: string) => {
    setModelSaving(true);
    setError('');
    try {
      const res = await mutateJson<{ ok: boolean; model: string }>('/api/admin/stations/model', {
        method: 'POST',
        body: { model: targetModel },
        timeout: 15000,
      });
      setNotice(`场站 AI 解析模型已切换为 ${res.model}`);
      setModelsOpen(false);
      await loadAll(true);
    } catch (e) {
      setError(e instanceof Error ? e.message : '切换模型失败');
    } finally {
      setModelSaving(false);
    }
  };

  const handleTestModel = async () => {
    const target = selectedModel.trim();
    if (!target) return;
    setModelTesting(true);
    setModelTestMsg(null);
    setError('');
    try {
      const res = await mutateJson<{
        ok: boolean;
        model: string;
        actual_model?: string;
        status_code: number;
        latency_ms: number;
        reply?: string;
        error?: string;
      }>('/api/admin/stations/model/test', {
        method: 'POST',
        body: { model: target },
        timeout: 25000,
      });
      if (res.ok) {
        setModelTestMsg({
          ok: true,
          text: `连通成功 (${res.latency_ms}ms) · 返回模型：${res.actual_model || res.model} · 回复：${res.reply || 'OK'}`,
        });
      } else {
        setModelTestMsg({
          ok: false,
          text: `调用失败 (HTTP ${res.status_code}, ${res.latency_ms}ms)：${res.error || '模型不可用'}`,
        });
      }
    } catch (e) {
      setModelTestMsg({ ok: false, text: e instanceof Error ? e.message : '测试失败' });
    } finally {
      setModelTesting(false);
    }
  };

  const autoMergedCount = overview?.candidates.auto_merged ?? 0;
  const excludedCount = overview?.candidates.excluded ?? 0;
  const totalRecordsCount = overview?.candidates.total ?? autoMergedCount + excludedCount;
  const natCal = overview?.calibration?.national;
  const distPv = overview?.distributed_pv;

  return (
    <div className="admin-stations-wrap">
      {error && <div className="admin-error">{error}</div>}
      {notice && <div className="admin-notice">{notice}</div>}

      {/* 顶部 4 格核心 KPI */}
      <div className="admin-kpi-grid admin-kpi-grid-4">
        <div className="admin-kpi">
          <span className="admin-kpi-label">全站目录在运场站</span>
          <span className="admin-kpi-val">
            {overview ? overview.catalog.total_stations.toLocaleString() : loading ? '…' : '—'}
          </span>
          <span className="admin-kpi-sub">
            {overview
              ? `${overview.catalog.total_capacity_gw} GW（风 ${overview.catalog.wind_capacity_gw} / 光 ${overview.catalog.solar_capacity_gw}）· 增量 +${overview.catalog.synced_master_count}`
              : '基座目录 + 多源增量热合并'}
          </span>
        </div>

        <div className="admin-kpi">
          <span className="admin-kpi-label">AI 全自动质检入库 / 排除</span>
          <span className="admin-kpi-val">
            {overview ? (
              <>
                <span style={{ color: '#009a29' }}>{autoMergedCount}</span>
                <span style={{ color: '#c9cdd4', margin: '0 6px', fontWeight: 400 }}>/</span>
                <span style={{ color: '#4e5969' }}>{excludedCount}</span>
              </>
            ) : (
              '—'
            )}
          </span>
          <span className="admin-kpi-sub">
            全自动零人工审核 · 累计处理公告 {overview?.processed_documents ?? 0} 篇
          </span>
        </div>

        <div className="admin-kpi">
          <span className="admin-kpi-label">大模型抽取今日配额</span>
          <span className="admin-kpi-val">
            {overview ? `${overview.llm.calls_today} / ${overview.llm.calls_limit}` : '—'}
          </span>
          <span className="admin-kpi-sub" style={{ flexWrap: 'wrap' }}>
            <span className={`admin-badge ${overview?.llm.configured ? 'admin-badge-green' : 'admin-badge-red'}`}>
              {overview?.llm.configured ? overview.llm.model || '已配置' : '未配置'}
            </span>
            {overview && (
              <span>
                Token {fmtCompactNum(overview.llm.tokens_today)} / {fmtCompactNum(overview.llm.tokens_limit)}
              </span>
            )}
            {overview?.llm.configured && (
              <button className="admin-link-btn" onClick={() => void handleOpenModels()}>
                {modelsOpen ? '收起设置' : '模型与配额'}
              </button>
            )}
          </span>
        </div>

        <div className="admin-kpi">
          <span className="admin-kpi-label">地理编码、Tavily 密钥池与分布式台账</span>
          <span className="admin-kpi-val" style={{ fontSize: 16, lineHeight: 1.5, display: 'flex', gap: 6, flexWrap: 'wrap' }}>
            <span
              className={`admin-badge ${
                overview?.baidu_geocoder_configured ? 'admin-badge-green' : 'admin-badge-red'
              }`}
            >
              {overview?.baidu_geocoder_configured ? '百度 AK 已连通' : '百度 AK 未配置'}
            </span>
            {overview?.tavily_pool && (
              <span
                className={`admin-badge ${
                  overview.tavily_pool.configured && overview.tavily_pool.healthy_keys > 0
                    ? 'admin-badge-blue'
                    : 'admin-badge-amber'
                }`}
                title={`今日已用 ${overview.tavily_pool.calls_today} / ${overview.tavily_pool.daily_limit} 次（自动轮询切 Key 防限流）`}
              >
                {overview.tavily_pool.configured
                  ? `Tavily 池 ${overview.tavily_pool.healthy_keys}/${overview.tavily_pool.total_keys}`
                  : 'Tavily 未配置'}
              </span>
            )}
          </span>
          <span className="admin-kpi-sub">
            {distPv
              ? (() => {
                  const aligned =
                    (distPv.measured_county_count ?? 0) + (distPv.calibrated_county_count ?? 0);
                  const namedCnt = distPv.named_project_count ?? 0;
                  return aligned > 0 || namedCnt > 0
                    ? `独立分布式 ${distPv.total_distributed_gw.toFixed(1)} GW · 承载力 ${aligned} 县 · 有名站 ${namedCnt.toLocaleString()} 座`
                    : `独立分布式光伏 ${distPv.total_distributed_gw.toFixed(1)} GW（${distPv.period} · ${distPv.province_count} 省）`;
                })()
              : natCal
                ? `能源局 ${natCal.period}：风 ${natCal.wind_gw ?? '—'} / 光 ${natCal.solar_gw ?? '—'} GW`
                : '每日北京时间 03:30 自动增量同步'}
          </span>
        </div>
      </div>

      {/* 按需展开的模型探测与每日配额设置栏 */}
      {modelsOpen && (
        <div className="admin-card admin-model-panel">
          <div className="admin-card-head" style={{ marginBottom: 10 }}>
            <h2 className="admin-card-title">大模型与每日配额设置</h2>
            <span className="admin-sub-val">
              默认环境变量模型：{modelsInfo?.env_default || overview?.llm.env_default_model || '—'}
            </span>
          </div>
          {modelsLoading ? (
            <div className="admin-sub-val">正在向网关查询可用模型…</div>
          ) : (
            <div className="admin-model-controls">
              {modelsInfo && modelsInfo.luna_models.length > 0 && (
                <div className="admin-ingest-chips">
                  <span className="admin-sub-val" style={{ alignSelf: 'center' }}>
                    Luna 系列：
                  </span>
                  {modelsInfo.luna_models.map((m) => (
                    <button
                      key={m}
                      className={`admin-metric-pill ${selectedModel === m ? 'active' : ''}`}
                      onClick={() => setSelectedModel(m)}
                    >
                      {m}
                    </button>
                  ))}
                </div>
              )}
              <div className="admin-row-actions">
                {modelsInfo && modelsInfo.models.length > 0 && (
                  <CustomSelect
                    ariaLabel="从网关可用模型中选择"
                    placeholder="从网关模型列表选择…"
                    searchable
                    searchPlaceholder="搜索模型名…"
                    menuMinWidth={240}
                    value={modelsInfo.models.includes(selectedModel) ? selectedModel : ''}
                    onChange={(v) => {
                      setSelectedModel(v);
                      setModelTestMsg(null);
                    }}
                    options={modelsInfo.models.map((m) => ({ value: m, label: m }))}
                  />
                )}
                <input
                  className="admin-input"
                  placeholder="或手动输入任意模型名（如 deepseek-flash）"
                  value={selectedModel}
                  onChange={(e) => {
                    setSelectedModel(e.target.value);
                    setModelTestMsg(null);
                  }}
                />
                <button
                  className="admin-btn"
                  disabled={modelTesting || !selectedModel.trim()}
                  onClick={() => void handleTestModel()}
                >
                  {modelTesting ? '测试中…' : '测试连通'}
                </button>
                <button
                  className="admin-btn admin-btn-primary"
                  disabled={modelSaving || !selectedModel.trim()}
                  onClick={() => void handleSaveModel(selectedModel.trim())}
                >
                  {modelSaving ? '保存中…' : '应用所选模型'}
                </button>
                <button
                  className="admin-btn"
                  disabled={modelSaving}
                  onClick={() => void handleSaveModel('')}
                >
                  恢复环境变量默认
                </button>
              </div>
              <div className="admin-row-actions" style={{ marginTop: 10 }}>
                <span className="admin-sub-val" style={{ alignSelf: 'center', whiteSpace: 'nowrap' }}>
                  每日调用上限（次）：
                </span>
                <input
                  className="admin-input"
                  type="number"
                  min={10}
                  max={500000}
                  step={500}
                  style={{ maxWidth: 140 }}
                  value={quotaCalls}
                  onChange={(e) => setQuotaCalls(e.target.value)}
                />
                <span className="admin-sub-val" style={{ alignSelf: 'center', whiteSpace: 'nowrap' }}>
                  每日 Token 上限：
                </span>
                <input
                  className="admin-input"
                  type="number"
                  min={50000}
                  max={5000000000}
                  step={1000000}
                  style={{ maxWidth: 170 }}
                  value={quotaTokens}
                  onChange={(e) => setQuotaTokens(e.target.value)}
                />
                <button
                  className="admin-btn admin-btn-primary"
                  disabled={quotaSaving}
                  onClick={() => void handleSaveQuota()}
                >
                  {quotaSaving ? '保存中…' : '保存配额上限'}
                </button>
              </div>
              {modelTestMsg && (
                <div className={modelTestMsg.ok ? 'admin-notice' : 'admin-error'}>
                  {modelTestMsg.text}
                </div>
              )}
            </div>
          )}
        </div>
      )}

      {/* 全量新能源场站与分布式台账多维检索（集中式风光 / 分布式有名场站 / 2,846 县域分配） */}
      <AdminStationsCatalogBrowser
        centralizedTotal={overview?.catalog.total_stations}
        dpvProjectsTotal={distPv?.named_project_count}
        dpvCountiesTotal={distPv?.county_count}
        refreshNonce={refreshNonce}
      />

      {/* 全宽：多源自动同步控制台 */}
      <div className="admin-card">
        <div className="admin-card-head">
          <h2 className="admin-card-title">多源自动同步控制台</h2>
          <span className={`admin-badge ${overview?.sync_running ? 'admin-badge-blue' : 'admin-badge-gray'}`}>
            {overview?.sync_running ? '同步执行中…' : '定时调度：每日 03:30'}
          </span>
        </div>

        <div className="admin-sync-actions">
          <button
            className="admin-btn admin-btn-primary"
            disabled={Boolean(syncBusy) || Boolean(overview?.sync_running)}
            onClick={() => void triggerSync('all')}
          >
            {syncBusy === 'all' ? '启动中…' : '立即全源同步'}
          </button>
          <button
            className="admin-btn"
            disabled={Boolean(syncBusy) || Boolean(overview?.sync_running)}
            onClick={() => void triggerSync('nea_jdlk')}
            title="零 LLM 消耗权威直采国家能源局月度《新增建档立卡》.docx/.doc 名录（含 6 位国标县码，严守集中式风光与分布式隔离）"
          >
            {syncBusy === 'nea_jdlk' ? '启动中…' : '建档立卡名录'}
          </button>
          <button
            className="admin-btn"
            disabled={Boolean(syncBusy) || Boolean(overview?.sync_running)}
            onClick={() => void triggerSync('wind_tavily')}
            title="使用 Tavily 11-Key 轮询池与垂直风电门户深翻定向补扫各省 2024–2026 并网陆上/海上风电场（仅收风电并做 40km 跨源防重）"
          >
            {syncBusy === 'wind_tavily' ? '启动中…' : '风电缺口补扫'}
          </button>
          <button
            className="admin-btn"
            disabled={Boolean(syncBusy) || Boolean(overview?.sync_running)}
            onClick={() => void triggerSync('nea_license')}
          >
            {syncBusy === 'nea_license' ? '启动中…' : '能源局许可'}
          </button>
          <button
            className="admin-btn"
            disabled={Boolean(syncBusy) || Boolean(overview?.sync_running)}
            onClick={() => void triggerSync('news_grid')}
          >
            {syncBusy === 'news_grid' ? '启动中…' : '并网快讯'}
          </button>
          <button
            className="admin-btn"
            disabled={Boolean(syncBusy) || Boolean(overview?.sync_running)}
            onClick={() => void triggerSync('nea_backfill')}
            title="按多页回溯全国 18 个能源监管局/办近期历史发电业务许可公告及 PDF/DOCX/XLS 附件（含 L1–L4 防重）"
          >
            {syncBusy === 'nea_backfill' ? '启动中…' : '历史许可回溯'}
          </button>
          <button
            className="admin-btn"
            disabled={Boolean(syncBusy) || Boolean(overview?.sync_running)}
            onClick={() => void triggerSync('osm')}
          >
            {syncBusy === 'osm' ? '启动中…' : 'OSM 增量'}
          </button>
          <button
            className="admin-btn"
            disabled={Boolean(syncBusy) || Boolean(overview?.sync_running)}
            onClick={() => void triggerSync('nea_stats')}
            title="同步国家能源局月度装机统计及 31 省独立分布式光伏装机台账"
          >
            {syncBusy === 'nea_stats' ? '启动中…' : '能源局月报/分布式'}
          </button>
          <button
            className="admin-btn"
            disabled={Boolean(syncBusy) || Boolean(overview?.sync_running)}
            onClick={() => void triggerSync('distributed_county')}
            title="全自动检索全国省/市/县分布式光伏红黄绿承载力与可开放容量公示，多模态 AI 抽表并落位至 6 位区划码（每日 03:30 自动同步）"
          >
            {syncBusy === 'distributed_county' ? '启动中…' : '县级分布式承载力'}
          </button>
        </div>

        <div className="admin-table-wrap">
          <table className="admin-table">
            <thead>
              <tr>
                <th>数据源</th>
                <th>状态</th>
                <th>扫描</th>
                <th>入库 / 排除</th>
                <th>说明</th>
                <th>时间</th>
              </tr>
            </thead>
            <tbody>
              {(overview?.recent_runs || []).length === 0 ? (
                <tr>
                  <td colSpan={6} className="admin-empty">
                    暂无同步日志，可点击上方按钮立即触发一次多源自动同步
                  </td>
                </tr>
              ) : (
                (overview?.recent_runs || []).slice(0, 10).map((run) => {
                  const statusMeta = RUN_STATUS_META[run.status] || {
                    label: run.status,
                    badge: 'admin-badge-gray',
                  };
                  return (
                    <tr key={run.id}>
                      <td>
                        <span>{SOURCE_LABELS[run.source] || run.source}</span>
                        <span className="admin-sub-val" style={{ marginLeft: 4 }}>
                          {run.trigger_mode === 'manual' ? '手动' : '定时'}
                        </span>
                      </td>
                      <td>
                        <span className={`admin-badge ${statusMeta.badge}`}>{statusMeta.label}</span>
                      </td>
                      <td>{run.docs_scanned}</td>
                      <td>
                        +{run.auto_merged} / {run.skipped + run.queued_review}
                      </td>
                      <td className="admin-cell-wrap" title={run.message}>
                        {run.message || '—'}
                      </td>
                      <td>{fmtDateTime(run.finished_at || run.started_at)}</td>
                    </tr>
                  );
                })
              )}
            </tbody>
          </table>
        </div>
      </div>

      {/* 全宽：实时同步日志终端面板 */}
      <div className="admin-card">
        <div className="admin-card-head">
          <div className="admin-log-toolbar">
            <h2 className="admin-card-title">实时同步日志</h2>
            {overview?.sync_running ? (
              <span className="admin-badge admin-badge-blue">
                <span className="admin-live-dot" />
                后台运行中 · 每 2.5 秒自动刷新
              </span>
            ) : (
              <span className="admin-badge admin-badge-gray">空闲 · 最近 {logs.length} 条</span>
            )}
          </div>
          <div className="admin-log-toolbar">
            <div className="admin-metric-pills">
              {(
                [
                  ['all', '全部'],
                  ['ok', '入库/完成'],
                  ['warn', '排除/告警'],
                  ['skip', '防重省流'],
                ] as [LogFilter, string][]
              ).map(([k, label]) => (
                <button
                  key={k}
                  className={`admin-metric-pill ${logFilter === k ? 'active' : ''}`}
                  onClick={() => setLogFilter(k)}
                >
                  {label}
                </button>
              ))}
            </div>
            <button className="admin-btn" onClick={() => void loadAll(true)}>
              刷新日志
            </button>
            <button className="admin-btn" onClick={() => setLogsOpen((v) => !v)}>
              {logsOpen ? '收起' : '展开'}
            </button>
          </div>
        </div>

        {logsOpen && (() => {
          const visibleLogs = logs.filter((entry) => {
            if (logFilter === 'all') return true;
            if (logFilter === 'ok') return entry.level === 'ok';
            if (logFilter === 'warn') return entry.level === 'warn' || entry.level === 'error';
            if (logFilter === 'skip') return entry.level === 'skip';
            return true;
          });
          return (
            <div
              ref={logBoxRef}
              className="admin-log-console"
              onScroll={(e) => {
                const el = e.currentTarget;
                logAutoFollowRef.current = el.scrollHeight - el.scrollTop - el.clientHeight < 60;
              }}
            >
              {visibleLogs.length === 0 ? (
                <div className="admin-log-empty">
                  {logs.length === 0
                    ? '暂无实时运行日志，点击上方任意同步按钮即可查看后台逐篇扫描、防重与入库明细'
                    : '当前筛选条件下暂无日志记录'}
                </div>
              ) : (
                visibleLogs.map((entry) => (
                  <div key={entry.id} className={`admin-log-line level-${entry.level}`}>
                    <span className="admin-log-time">{fmtLogTime(entry.created_at)}</span>
                    <span className="admin-log-src">[{SOURCE_LABELS[entry.source] || entry.source}]</span>
                    <span className="admin-log-msg">{entry.message}</span>
                  </div>
                ))
              )}
            </div>
          );
        })()}
      </div>

      {/* 底部全宽：只读自动入库与排除审计记录 */}
      <div className="admin-card">
        <div className="admin-card-head">
          <h2 className="admin-card-title">自动入库与排除记录（只读审计日志）</h2>
          <div className="admin-metric-pills">
            {(
              [
                ['all', `全部 (${totalRecordsCount})`],
                ['auto_merged', `已自动入库 (${autoMergedCount})`],
                ['excluded', `已自动排除 (${excludedCount})`],
              ] as [AuditFilter, string][]
            ).map(([k, label]) => (
              <button
                key={k}
                className={`admin-metric-pill ${statusFilter === k ? 'active' : ''}`}
                onClick={() => {
                  setStatusFilter(k);
                  setCandPage(1);
                }}
              >
                {label}
              </button>
            ))}
          </div>
        </div>

        <div className="admin-table-wrap">
          <table className="admin-table">
            <thead>
              <tr>
                <th>场站与来源</th>
                <th>装机容量</th>
                <th>行政区划与坐标 (WGS-84)</th>
                <th>自动判定结果与原因</th>
                <th>记录时间</th>
              </tr>
            </thead>
            <tbody>
              {records.length === 0 ? (
                <tr>
                  <td colSpan={5} className="admin-empty">
                    当前筛选下暂无自动入库或排除记录
                  </td>
                </tr>
              ) : (
                records.map((r) => {
                  const prec = PRECISION_LABELS[r.coord_precision] || PRECISION_LABELS.unknown;
                  const isMerged = r.review_status === 'auto_merged' || r.review_status === 'approved';
                  return (
                    <tr key={r.id}>
                      <td className="admin-cell-wrap" style={{ minWidth: 230, maxWidth: 340 }}>
                        <div className="admin-cand-head">
                          <span
                            className={`admin-badge ${
                              r.type === 'wind' ? 'admin-badge-blue' : 'admin-badge-amber'
                            }`}
                          >
                            {r.type === 'wind' ? '风电' : '光伏'}
                          </span>
                          <strong>{r.name}</strong>
                        </div>
                        <div className="admin-cand-meta">
                          <span>{SOURCE_LABELS[r.source] || r.source}</span>
                          {r.owner_name && <span>· {r.owner_name}</span>}
                          {r.source_url && (
                            <a
                              href={r.source_url}
                              target="_blank"
                              rel="noreferrer"
                              className="admin-link"
                            >
                              查看原文
                            </a>
                          )}
                        </div>
                        {r.raw_excerpt && <div className="admin-cand-excerpt">{r.raw_excerpt}</div>}
                      </td>

                      <td>
                        {r.capacity_kw ? (
                          <strong>{(r.capacity_kw / 1000).toFixed(1)} MW</strong>
                        ) : (
                          <span className="admin-badge admin-badge-gray">未标注</span>
                        )}
                        <div className="admin-sub-val">{r.project_status}</div>
                      </td>

                      <td className="admin-cell-wrap">
                        <div>
                          {[r.province, r.city, r.district].filter(Boolean).join(' ') || '未识别行政区'}
                        </div>
                        <div className="admin-cand-meta">
                          <span className={`admin-badge admin-badge-${prec.tone}`}>{prec.label}</span>
                          {r.latitude !== null && r.longitude !== null ? (
                            <span className="admin-attr-detail">
                              {r.latitude.toFixed(4)}, {r.longitude.toFixed(4)}
                            </span>
                          ) : (
                            <span className="admin-sub-val">无坐标</span>
                          )}
                        </div>
                      </td>

                      <td className="admin-cell-wrap" style={{ maxWidth: 340 }}>
                        <div className="admin-cand-head">
                          <span
                            className={`admin-badge ${
                              isMerged ? 'admin-badge-green' : 'admin-badge-gray'
                            }`}
                          >
                            {isMerged
                              ? r.dedup_action === 'update_capacity'
                                ? '已自动更新容量'
                                : '已自动入库'
                              : '已自动排除'}
                          </span>
                          <span className="admin-sub-val">
                            置信 {Math.round((r.confidence || 0) * 100)}%
                          </span>
                        </div>
                        {r.llm_reason && <div className="admin-cand-excerpt">{r.llm_reason}</div>}
                        {r.matched_station_name && (
                          <div className="admin-sub-val">
                            关联既有站：{r.matched_station_name}
                            {r.match_distance_km !== null ? ` (${r.match_distance_km}km)` : ''}
                          </div>
                        )}
                      </td>

                      <td>{fmtDateTime(r.reviewed_at || r.created_at)}</td>
                    </tr>
                  );
                })
              )}
            </tbody>
          </table>
        </div>

        <AdminPagination
          page={candPage}
          totalPages={candTotalPages}
          total={candTotal}
          pageSize={candPageSize}
          onPageChange={setCandPage}
          onPageSizeChange={(next) => {
            setCandPageSize(next);
            setCandPage(1);
          }}
          unitLabel="条记录"
          disabled={loading}
        />
      </div>
    </div>
  );
}

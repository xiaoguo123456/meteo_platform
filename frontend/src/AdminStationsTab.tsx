import { Fragment, useCallback, useEffect, useState } from 'react';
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
  candidates: Record<string, number>;
  processed_documents: number;
  llm: {
    configured: boolean;
    model: string;
    calls_today: number;
    calls_limit: number;
    tokens_today: number;
    tokens_limit: number;
  };
  baidu_geocoder_configured: boolean;
  sync_running: boolean;
  calibration: {
    period: string | null;
    national: CalibrationRow | null;
    provinces: CalibrationRow[];
  };
  recent_runs: SyncRunRow[];
};

type CandidateRow = {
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
  review_status: 'pending' | 'auto_merged' | 'approved' | 'rejected';
  created_at: string;
  reviewed_at: string | null;
};

type IngestResult = {
  ok: boolean;
  extracted_count: number;
  auto_merged: number;
  queued_review: number;
  skipped: number;
  items: {
    name: string;
    type: string;
    capacity_mw?: number | null;
    outcome: string;
    reason?: string;
  }[];
};

type CandidateStatusFilter = 'pending' | 'auto_merged' | 'approved' | 'rejected' | 'all';

type EditDraft = {
  name: string;
  type: 'wind' | 'solar';
  capacity_mw: string;
  province: string;
  city: string;
  district: string;
  latitude: string;
  longitude: string;
};

const SOURCE_LABELS: Record<string, string> = {
  all: '全源同步',
  osm: 'OSM 增量',
  nea_license: '能源局许可',
  nea_stats: '能源局月报',
  manual_llm: 'AI 手动解析',
  custom: '人工录入',
};

const PRECISION_LABELS: Record<string, { label: string; tone: string }> = {
  exact_plant: { label: '厂区坐标', tone: 'green' },
  manual_verified: { label: '人工核验', tone: 'green' },
  baidu_poi: { label: '百度 POI', tone: 'green' },
  baidu_town: { label: '乡镇级', tone: 'blue' },
  baidu_county: { label: '区县级', tone: 'amber' },
  none: { label: '待定位', tone: 'red' },
  unknown: { label: '未知', tone: 'gray' },
};

function fmtDateTime(iso?: string | null): string {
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
    return iso.slice(0, 16);
  }
}

function fmtCompactNum(n: number): string {
  if (n >= 1_000_000) return `${(n / 1_000_000).toFixed(2)}M`;
  if (n >= 1_000) return `${(n / 1_000).toFixed(1)}k`;
  return String(n);
}

export default function AdminStationsTab({
  refreshNonce = 0,
}: {
  refreshNonce?: number;
}) {
  const [overview, setOverview] = useState<StationSyncOverview | null>(null);
  const [statusFilter, setStatusFilter] = useState<CandidateStatusFilter>('pending');
  const [candidates, setCandidates] = useState<CandidateRow[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');

  // 手动触发同步状态
  const [syncBusy, setSyncBusy] = useState<string | null>(null);

  // 手动 AI 公告抽取表单
  const [ingestUrl, setIngestUrl] = useState('');
  const [ingestTitle, setIngestTitle] = useState('');
  const [ingestText, setIngestText] = useState('');
  const [autoApprove, setAutoApprove] = useState(false);
  const [ingestBusy, setIngestBusy] = useState(false);
  const [ingestResult, setIngestResult] = useState<IngestResult | null>(null);

  // 候选行内编辑与审核
  const [busyCandId, setBusyCandId] = useState<number | null>(null);
  const [editingId, setEditingId] = useState<number | null>(null);
  const [draft, setDraft] = useState<EditDraft | null>(null);

  const loadAll = useCallback(
    async (silent = false) => {
      if (!silent) setLoading(true);
      try {
        const [ov, cand] = await Promise.all([
          fetchJson<StationSyncOverview>('/api/admin/stations/sync-overview', { cache: 'no-store' }),
          fetchJson<{ items: CandidateRow[] }>(
            `/api/admin/stations/candidates?status=${statusFilter}&limit=80`,
            { cache: 'no-store' },
          ),
        ]);
        setOverview(ov);
        setCandidates(cand.items || []);
        setError('');
      } catch (e) {
        setError(e instanceof Error ? e.message : '加载场站同步数据失败');
      } finally {
        if (!silent) setLoading(false);
      }
    },
    [statusFilter],
  );

  useEffect(() => {
    void loadAll();
  }, [loadAll, refreshNonce]);

  // 当后台同步任务处于运行态时，每 4 秒静默刷新一次进度
  useEffect(() => {
    if (!overview?.sync_running) return;
    const timer = window.setInterval(() => {
      void loadAll(true);
    }, 4000);
    return () => window.clearInterval(timer);
  }, [overview?.sync_running, loadAll]);

  const triggerSync = async (source: 'all' | 'osm' | 'nea_license' | 'nea_stats') => {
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

  const handleIngest = async () => {
    if (!ingestUrl.trim() && ingestText.trim().length < 12) {
      setError('请粘贴公告/新闻正文（至少 12 个字）或填写公告网页链接');
      return;
    }
    setIngestBusy(true);
    setError('');
    setNotice('');
    setIngestResult(null);
    try {
      const res = await mutateJson<IngestResult>('/api/admin/stations/ingest', {
        method: 'POST',
        body: {
          title: ingestTitle.trim(),
          url: ingestUrl.trim(),
          text: ingestText.trim(),
          auto_approve: autoApprove,
        },
        timeout: 90000,
      });
      setIngestResult(res);
      setNotice(
        `抽取完成：识别 ${res.extracted_count} 座场站，自动入库 ${res.auto_merged}，进入待复核 ${res.queued_review}，重复跳过 ${res.skipped}`,
      );
      if (res.queued_review > 0) setStatusFilter('pending');
      await loadAll(true);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'AI 解析失败');
    } finally {
      setIngestBusy(false);
    }
  };

  const openEditor = (c: CandidateRow) => {
    setEditingId(c.id);
    setDraft({
      name: c.name,
      type: c.type,
      capacity_mw: c.capacity_kw ? String(Number((c.capacity_kw / 1000).toFixed(3))) : '',
      province: c.province || '',
      city: c.city || '',
      district: c.district || '',
      latitude: c.latitude !== null ? String(c.latitude) : '',
      longitude: c.longitude !== null ? String(c.longitude) : '',
    });
  };

  const handleQuickReview = async (c: CandidateRow, action: 'approve' | 'reject') => {
    if (action === 'approve') {
      const missingCap = !c.capacity_kw || c.capacity_kw <= 0;
      const missingCoord = c.latitude === null || c.longitude === null;
      if (missingCap || missingCoord) {
        openEditor(c);
        setError('该候选缺少容量或经纬度，请先在下方行内编辑补齐后再通过入库');
        return;
      }
    }
    setBusyCandId(c.id);
    setError('');
    try {
      await mutateJson(`/api/admin/stations/candidates/${c.id}/review`, {
        method: 'POST',
        body: { action },
        timeout: 20000,
      });
      setNotice(action === 'approve' ? `场站「${c.name}」已审核通过并热更新至全站目录` : `已驳回候选「${c.name}」`);
      if (editingId === c.id) {
        setEditingId(null);
        setDraft(null);
      }
      await loadAll(true);
    } catch (e) {
      setError(e instanceof Error ? e.message : '审核操作失败');
    } finally {
      setBusyCandId(null);
    }
  };

  const handleSaveAndApprove = async (c: CandidateRow) => {
    if (!draft) return;
    const capMw = Number(draft.capacity_mw);
    const lat = Number(draft.latitude);
    const lon = Number(draft.longitude);
    if (!draft.name.trim()) {
      setError('场站名称不能为空');
      return;
    }
    if (!Number.isFinite(capMw) || capMw <= 0) {
      setError('请输入有效的装机容量（MW）');
      return;
    }
    if (!Number.isFinite(lat) || !Number.isFinite(lon)) {
      setError('请输入合法的经纬度（WGS-84）');
      return;
    }
    setBusyCandId(c.id);
    setError('');
    try {
      await mutateJson(`/api/admin/stations/candidates/${c.id}/review`, {
        method: 'POST',
        body: {
          action: 'approve',
          name: draft.name.trim(),
          type: draft.type,
          capacity_kw: Math.round(capMw * 1000 * 10) / 10,
          province: draft.province.trim(),
          city: draft.city.trim(),
          district: draft.district.trim(),
          latitude: lat,
          longitude: lon,
          coord_precision: 'manual_verified',
        },
        timeout: 20000,
      });
      setNotice(`已修正并通过「${draft.name.trim()}」，站点目录与功率预测已即时生效`);
      setEditingId(null);
      setDraft(null);
      await loadAll(true);
    } catch (e) {
      setError(e instanceof Error ? e.message : '保存并审核失败');
    } finally {
      setBusyCandId(null);
    }
  };

  const pendingCount = overview?.candidates.pending ?? 0;
  const autoMergedCount = overview?.candidates.auto_merged ?? 0;
  const approvedCount = overview?.candidates.approved ?? 0;
  const rejectedCount = overview?.candidates.rejected ?? 0;
  const natCal = overview?.calibration?.national;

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
          <span className="admin-kpi-label">待人工复核候选</span>
          <span className="admin-kpi-val" style={{ color: pendingCount > 0 ? '#d97706' : '#1d2129' }}>
            {overview ? pendingCount : '—'}
          </span>
          <span className="admin-kpi-sub">
            自动入库 {autoMergedCount} · 已审核 {approvedCount} · 已处理公告 {overview?.processed_documents ?? 0} 篇
          </span>
        </div>

        <div className="admin-kpi">
          <span className="admin-kpi-label">大模型抽取今日配额</span>
          <span className="admin-kpi-val">
            {overview ? `${overview.llm.calls_today} / ${overview.llm.calls_limit}` : '—'}
          </span>
          <span className="admin-kpi-sub">
            <span className={`admin-badge ${overview?.llm.configured ? 'admin-badge-green' : 'admin-badge-red'}`}>
              {overview?.llm.configured ? overview.llm.model || '已配置' : '未配置'}
            </span>
            {overview && (
              <span>
                Token {fmtCompactNum(overview.llm.tokens_today)} / {fmtCompactNum(overview.llm.tokens_limit)}
              </span>
            )}
          </span>
        </div>

        <div className="admin-kpi">
          <span className="admin-kpi-label">百度地理编码 &amp; 能源局校准</span>
          <span className="admin-kpi-val" style={{ fontSize: 20, lineHeight: 1.4 }}>
            <span
              className={`admin-badge ${
                overview?.baidu_geocoder_configured ? 'admin-badge-green' : 'admin-badge-red'
              }`}
            >
              {overview?.baidu_geocoder_configured ? '百度 AK 已连通 (WGS-84 纠偏)' : '百度 AK 未配置'}
            </span>
          </span>
          <span className="admin-kpi-sub">
            {natCal
              ? `能源局 ${natCal.period}：风 ${natCal.wind_gw ?? '—'} / 光 ${natCal.solar_gw ?? '—'} GW`
              : '每日北京时间 03:30 自动增量同步'}
          </span>
        </div>
      </div>

      {/* 中部两列：左同步控制台，右 AI 公告一键解析 */}
      <div className="admin-grid-2">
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
              onClick={() => void triggerSync('osm')}
            >
              {syncBusy === 'osm' ? '启动中…' : 'OSM 增量'}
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
              onClick={() => void triggerSync('nea_stats')}
            >
              {syncBusy === 'nea_stats' ? '启动中…' : '能源局月报'}
            </button>
          </div>

          <div className="admin-table-wrap">
            <table className="admin-table">
              <thead>
                <tr>
                  <th>数据源</th>
                  <th>状态</th>
                  <th>扫描</th>
                  <th>入库/复核</th>
                  <th>说明</th>
                  <th>时间</th>
                </tr>
              </thead>
              <tbody>
                {(overview?.recent_runs || []).length === 0 ? (
                  <tr>
                    <td colSpan={6} className="admin-empty">
                      暂无同步日志，可点击上方按钮立即触发一次多源采集
                    </td>
                  </tr>
                ) : (
                  (overview?.recent_runs || []).slice(0, 10).map((run) => (
                    <tr key={run.id}>
                      <td>
                        <span>{SOURCE_LABELS[run.source] || run.source}</span>
                        <span className="admin-sub-val" style={{ marginLeft: 4 }}>
                          {run.trigger_mode === 'manual' ? '手动' : '定时'}
                        </span>
                      </td>
                      <td>
                        <span
                          className={`admin-badge ${
                            run.status === 'ok'
                              ? 'admin-badge-green'
                              : run.status === 'running'
                                ? 'admin-badge-blue'
                                : run.status === 'error'
                                  ? 'admin-badge-red'
                                  : 'admin-badge-gray'
                          }`}
                        >
                          {run.status}
                        </span>
                      </td>
                      <td>{run.docs_scanned}</td>
                      <td>
                        +{run.auto_merged} / {run.queued_review}
                      </td>
                      <td className="admin-cell-wrap" title={run.message}>
                        {run.message || '—'}
                      </td>
                      <td>{fmtDateTime(run.finished_at || run.started_at)}</td>
                    </tr>
                  ))
                )}
              </tbody>
            </table>
          </div>
        </div>

        <div className="admin-card">
          <div className="admin-card-head">
            <h2 className="admin-card-title">AI 公告 / 并网新闻一键抽取入库</h2>
            <span className="admin-sub-val">LLM 抽取 → 百度坐标纠偏 → 空间消歧</span>
          </div>

          <div className="admin-ingest-form">
            <div className="admin-ingest-row">
              <input
                className="admin-input"
                type="url"
                placeholder="公告或新闻网页链接（可选，留空则仅解析下方正文）"
                value={ingestUrl}
                onChange={(e) => setIngestUrl(e.target.value)}
              />
              <input
                className="admin-input"
                type="text"
                placeholder="公告标题（可选）"
                value={ingestTitle}
                onChange={(e) => setIngestTitle(e.target.value)}
              />
            </div>

            <textarea
              className="admin-textarea"
              rows={5}
              placeholder="直接粘贴国家/省级能源局发电业务许可公示表格、并网通稿或风光项目清单，系统会自动调用大模型提取风电/光伏场站名称、装机容量、所属省市县，并用百度地理编码转换 WGS-84 坐标与 1.78 万存量库自动去重…"
              value={ingestText}
              onChange={(e) => setIngestText(e.target.value)}
            />

            <div className="admin-ingest-foot">
              <label className="admin-check-label">
                <input
                  type="checkbox"
                  checked={autoApprove}
                  onChange={(e) => setAutoApprove(e.target.checked)}
                />
                <span>高置信项（≥1 MW 且定位精确）直接自动入库</span>
              </label>

              <button
                className="admin-btn admin-btn-primary"
                disabled={ingestBusy || !overview?.llm.configured}
                onClick={() => void handleIngest()}
              >
                {ingestBusy ? 'AI 解析与定位中…' : 'AI 抽取 + 百度定位'}
              </button>
            </div>

            {ingestResult && (
              <div className="admin-ingest-result">
                <div className="admin-ingest-summary">
                  识别 <strong>{ingestResult.extracted_count}</strong> 座 · 自动入库{' '}
                  <strong>{ingestResult.auto_merged}</strong> · 待复核{' '}
                  <strong>{ingestResult.queued_review}</strong> · 重复跳过{' '}
                  <strong>{ingestResult.skipped}</strong>
                </div>
                {ingestResult.items.length > 0 && (
                  <div className="admin-ingest-chips">
                    {ingestResult.items.map((it, idx) => (
                      <span
                        key={`${it.name}-${idx}`}
                        className={`admin-badge ${
                          it.outcome === 'auto_merged'
                            ? 'admin-badge-green'
                            : it.outcome === 'queued'
                              ? 'admin-badge-blue'
                              : 'admin-badge-gray'
                        }`}
                        title={it.reason || ''}
                      >
                        {it.type === 'wind' ? '风' : '光'} · {it.name}
                        {it.capacity_mw ? ` ${it.capacity_mw}MW` : ''}（
                        {it.outcome === 'auto_merged'
                          ? '已入库'
                          : it.outcome === 'queued'
                            ? '待复核'
                            : '重复跳过'}
                        ）
                      </span>
                    ))}
                  </div>
                )}
              </div>
            )}
          </div>
        </div>
      </div>

      {/* 底部全宽：候选场站审核队列 */}
      <div className="admin-card">
        <div className="admin-card-head">
          <h2 className="admin-card-title">候选场站审核队列</h2>
          <div className="admin-metric-pills">
            {(
              [
                ['pending', `待复核 (${pendingCount})`],
                ['auto_merged', `自动入库 (${autoMergedCount})`],
                ['approved', `人工通过 (${approvedCount})`],
                ['rejected', `已驳回 (${rejectedCount})`],
                ['all', '全部'],
              ] as [CandidateStatusFilter, string][]
            ).map(([k, label]) => (
              <button
                key={k}
                className={`admin-metric-pill ${statusFilter === k ? 'active' : ''}`}
                onClick={() => setStatusFilter(k)}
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
                <th>去重 / 置信度</th>
                <th>操作</th>
              </tr>
            </thead>
            <tbody>
              {candidates.length === 0 ? (
                <tr>
                  <td colSpan={5} className="admin-empty">
                    当前筛选下暂无候选场站记录
                  </td>
                </tr>
              ) : (
                candidates.map((c) => {
                  const prec = PRECISION_LABELS[c.coord_precision] || PRECISION_LABELS.unknown;
                  const isEditing = editingId === c.id && draft !== null;
                  return (
                    <Fragment key={c.id}>
                      <tr>
                        <td className="admin-cell-wrap" style={{ minWidth: 240, maxWidth: 360 }}>
                          <div className="admin-cand-head">
                            <span
                              className={`admin-badge ${
                                c.type === 'wind' ? 'admin-badge-blue' : 'admin-badge-amber'
                              }`}
                            >
                              {c.type === 'wind' ? '风电' : '光伏'}
                            </span>
                            <strong>{c.name}</strong>
                          </div>
                          <div className="admin-cand-meta">
                            <span>{SOURCE_LABELS[c.source] || c.source}</span>
                            {c.owner_name && <span>· {c.owner_name}</span>}
                            {c.source_url && (
                              <a
                                href={c.source_url}
                                target="_blank"
                                rel="noreferrer"
                                className="admin-link"
                              >
                                查看原文
                              </a>
                            )}
                          </div>
                          {(c.llm_reason || c.raw_excerpt) && (
                            <div className="admin-cand-excerpt">
                              {c.llm_reason || c.raw_excerpt}
                            </div>
                          )}
                        </td>

                        <td>
                          {c.capacity_kw ? (
                            <strong>{(c.capacity_kw / 1000).toFixed(1)} MW</strong>
                          ) : (
                            <span className="admin-badge admin-badge-red">待补容量</span>
                          )}
                          <div className="admin-sub-val">{c.project_status}</div>
                        </td>

                        <td className="admin-cell-wrap">
                          <div>
                            {[c.province, c.city, c.district].filter(Boolean).join(' ') || '未识别行政区'}
                          </div>
                          <div className="admin-cand-meta">
                            <span className={`admin-badge admin-badge-${prec.tone}`}>{prec.label}</span>
                            {c.latitude !== null && c.longitude !== null ? (
                              <span className="admin-attr-detail">
                                {c.latitude.toFixed(4)}, {c.longitude.toFixed(4)}
                              </span>
                            ) : (
                              <span className="admin-sub-val">无坐标</span>
                            )}
                          </div>
                        </td>

                        <td className="admin-cell-wrap">
                          <div>
                            <span
                              className={`admin-badge ${
                                c.dedup_action === 'update_capacity'
                                  ? 'admin-badge-amber'
                                  : 'admin-badge-blue'
                              }`}
                            >
                              {c.dedup_action === 'update_capacity' ? '扩建更新' : '新增场站'}
                            </span>
                            <span className="admin-sub-val" style={{ marginLeft: 6 }}>
                              置信 {Math.round((c.confidence || 0) * 100)}%
                            </span>
                          </div>
                          {c.matched_station_name && (
                            <div className="admin-sub-val">
                              邻近：{c.matched_station_name}
                              {c.match_distance_km !== null ? ` (${c.match_distance_km}km)` : ''}
                            </div>
                          )}
                        </td>

                        <td>
                          {c.review_status === 'pending' ? (
                            <div className="admin-row-actions">
                              <button
                                className="admin-btn admin-btn-primary admin-btn-xs"
                                disabled={busyCandId === c.id}
                                onClick={() => void handleQuickReview(c, 'approve')}
                              >
                                通过入库
                              </button>
                              <button
                                className="admin-btn admin-btn-xs"
                                disabled={busyCandId === c.id}
                                onClick={() => (isEditing ? setEditingId(null) : openEditor(c))}
                              >
                                {isEditing ? '收起' : '编辑'}
                              </button>
                              <button
                                className="admin-btn admin-btn-danger admin-btn-xs"
                                disabled={busyCandId === c.id}
                                onClick={() => void handleQuickReview(c, 'reject')}
                              >
                                驳回
                              </button>
                            </div>
                          ) : (
                            <div>
                              <span
                                className={`admin-badge ${
                                  c.review_status === 'rejected' ? 'admin-badge-gray' : 'admin-badge-green'
                                }`}
                              >
                                {c.review_status === 'auto_merged'
                                  ? '已自动入库'
                                  : c.review_status === 'approved'
                                    ? '已审核通过'
                                    : '已驳回'}
                              </span>
                              <div className="admin-sub-val">{fmtDateTime(c.reviewed_at || c.created_at)}</div>
                            </div>
                          )}
                        </td>
                      </tr>

                      {isEditing && draft && (
                        <tr key={`${c.id}-edit`} className="admin-edit-row">
                          <td colSpan={5}>
                            <div className="admin-edit-grid">
                              <label>
                                <span>场站名称</span>
                                <input
                                  className="admin-input"
                                  value={draft.name}
                                  onChange={(e) => setDraft({ ...draft, name: e.target.value })}
                                />
                              </label>
                              <label>
                                <span>类型</span>
                                <select
                                  className="admin-input"
                                  value={draft.type}
                                  onChange={(e) =>
                                    setDraft({ ...draft, type: e.target.value as 'wind' | 'solar' })
                                  }
                                >
                                  <option value="wind">风电</option>
                                  <option value="solar">光伏</option>
                                </select>
                              </label>
                              <label>
                                <span>装机容量 (MW)</span>
                                <input
                                  className="admin-input"
                                  type="number"
                                  step="0.1"
                                  value={draft.capacity_mw}
                                  onChange={(e) => setDraft({ ...draft, capacity_mw: e.target.value })}
                                />
                              </label>
                              <label>
                                <span>省份</span>
                                <input
                                  className="admin-input"
                                  value={draft.province}
                                  onChange={(e) => setDraft({ ...draft, province: e.target.value })}
                                />
                              </label>
                              <label>
                                <span>地市</span>
                                <input
                                  className="admin-input"
                                  value={draft.city}
                                  onChange={(e) => setDraft({ ...draft, city: e.target.value })}
                                />
                              </label>
                              <label>
                                <span>区县</span>
                                <input
                                  className="admin-input"
                                  value={draft.district}
                                  onChange={(e) => setDraft({ ...draft, district: e.target.value })}
                                />
                              </label>
                              <label>
                                <span>纬度 (WGS-84)</span>
                                <input
                                  className="admin-input"
                                  type="number"
                                  step="0.0001"
                                  value={draft.latitude}
                                  onChange={(e) => setDraft({ ...draft, latitude: e.target.value })}
                                />
                              </label>
                              <label>
                                <span>经度 (WGS-84)</span>
                                <input
                                  className="admin-input"
                                  type="number"
                                  step="0.0001"
                                  value={draft.longitude}
                                  onChange={(e) => setDraft({ ...draft, longitude: e.target.value })}
                                />
                              </label>
                            </div>
                            <div className="admin-edit-actions">
                              <button
                                className="admin-btn admin-btn-primary admin-btn-xs"
                                disabled={busyCandId === c.id}
                                onClick={() => void handleSaveAndApprove(c)}
                              >
                                保存修正并通过入库
                              </button>
                              <button
                                className="admin-btn admin-btn-xs"
                                onClick={() => {
                                  setEditingId(null);
                                  setDraft(null);
                                }}
                              >
                                取消
                              </button>
                            </div>
                          </td>
                        </tr>
                      )}
                    </Fragment>
                  );
                })
              )}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  );
}

import { useCallback, useEffect, useRef, useState } from 'react';
import { IconAlert, IconCopy, IconRefresh, IconSearch } from './admin/AdminIcons';
import { AdminConfirmModal, AdminModal } from './admin/AdminModal';
import { fmtBytes, fmtDateTime } from './admin/types';
import { fetchBlob, fetchJson, mutateJson } from './net';

type KnowledgeSubTab = 'articles' | 'structured' | 'sources' | 'runs';
type StructuredKind = 'metrics' | 'policies' | 'drivers';
type ArticleStatus = 'published' | 'filtered' | 'archived';
type ImportMode = 'files' | 'urls' | 'manual';

type CategoryItem = { id: string; label: string };

type BackfillStatus = {
  running: boolean;
  started_at: string;
  total: number;
  done: number;
  metrics: number;
  policies: number;
  drivers: number;
  errors: number;
};

type KnowledgeSchedule = {
  enabled: boolean;
  weekday: number;
  hour: number;
  minute: number;
  llm_filter_enabled: boolean;
  custom_include_keywords: string;
  custom_exclude_keywords: string;
  weread_cookie_configured: boolean;
  next_run_at?: string;
};

type KnowledgeOverview = {
  stats: {
    published: number;
    filtered: number;
    archived: number;
    starred: number;
    week_new: number;
    total_sources: number;
    active_auto_sources: number;
    by_category: { category: string; label: string; count: number }[];
    top_provinces: { province: string; count: number }[];
    structured?: {
      metrics: number;
      policies: number;
      drivers: number;
      total: number;
      verified: number;
      pending_articles: number;
    };
  };
  schedule: KnowledgeSchedule;
  sync_status: {
    running: boolean;
    source_id: string;
    trigger_mode: string;
    started_at: string;
    run_id: number | null;
  };
  backfill_status?: BackfillStatus;
  llm: { configured: boolean; model: string };
  tavily: { configured: boolean; healthy_keys: number; total_keys: number };
  categories: CategoryItem[];
  metric_types?: CategoryItem[];
  rule_dims?: CategoryItem[];
};

type StructuredMetric = {
  id: number;
  article_id: number;
  province: string;
  period: string;
  metric_type: string;
  metric_type_label: string;
  metric_label: string;
  power_type: string;
  value_num: number | null;
  value_text: string;
  unit: string;
  evidence: string;
  verified: boolean;
  created_at: string;
  article_title?: string;
  source_name?: string;
  published_at?: string;
  article_url?: string;
};

type StructuredPolicy = {
  id: number;
  article_id: number;
  province: string;
  policy_name: string;
  effective_date: string;
  rule_dim: string;
  rule_dim_label: string;
  change_summary: string;
  impact_target: string;
  evidence: string;
  verified: boolean;
  created_at: string;
  article_title?: string;
  source_name?: string;
  published_at?: string;
  article_url?: string;
};

type StructuredDriver = {
  id: number;
  article_id: number;
  province: string;
  period: string;
  meteo_factor: string;
  market_mechanism: string;
  strategy_hint: string;
  evidence: string;
  verified: boolean;
  created_at: string;
  article_title?: string;
  source_name?: string;
  published_at?: string;
  article_url?: string;
};

type StructuredBundle = {
  metrics: StructuredMetric[];
  policies: StructuredPolicy[];
  drivers: StructuredDriver[];
};

type StructuredListResponse<T> = {
  total: number;
  page: number;
  page_size: number;
  total_pages: number;
  provinces: string[];
  items: T[];
};

type KnowledgeSource = {
  id: string;
  name: string;
  wechat_name: string;
  channel_type: 'hybrid' | 'website' | 'rss' | 'tavily_wechat' | 'weread_mp' | 'manual';
  enabled: boolean;
  config: {
    website_urls: string[];
    tavily_queries: string[];
    rss_url: string;
    weread_book_id: string;
  };
  last_synced_at: string | null;
  last_error: string;
  published_count: number;
  filtered_count: number;
};

type KnowledgeArticle = {
  id: number;
  source_id: string;
  source_name: string;
  channel: string;
  title: string;
  url: string;
  author: string;
  published_at: string;
  category: string;
  category_label: string;
  provinces: string[];
  tags: string[];
  summary: string;
  key_points: string[];
  word_count: number;
  status: ArticleStatus;
  starred: boolean;
  relevance_score: number;
  filter_stage: string;
  filter_reason: string;
  admin_note: string;
  llm_model: string;
  created_at: string;
  updated_at: string;
  content_md?: string;
  content_text?: string;
  structured?: StructuredBundle;
};

type ArticleListResponse = {
  total: number;
  page: number;
  page_size: number;
  total_pages: number;
  items: KnowledgeArticle[];
};

type SyncRun = {
  id: number;
  source_id: string;
  trigger_mode: string;
  started_at: string;
  finished_at: string | null;
  status: string;
  scanned: number;
  kept: number;
  filtered: number;
  duplicates: number;
  errors: number;
  llm_calls: number;
  message: string;
};

const WEEKDAY_LABELS = ['周一', '周二', '周三', '周四', '周五', '周六', '周日'];

const CHANNEL_LABELS: Record<KnowledgeSource['channel_type'], string> = {
  hybrid: '混合采集',
  website: '官网直采',
  rss: 'RSS 订阅',
  tavily_wechat: '检索发现',
  weread_mp: '微信读书',
  manual: '本地导入',
};

const TRIGGER_LABELS: Record<string, string> = {
  scheduled: '周度定时',
  manual: '手动采集',
  import_files: '文件导入',
  import_urls: '网址抓取',
};

const CATEGORY_BADGE_CLASS: Record<string, string> = {
  power_forecast: 'admin-badge-blue',
  spot_trading: 'admin-badge-green',
  storage_vpp: 'admin-badge-purple',
  policy_rules: 'admin-badge-amber',
  other: 'admin-badge-gray',
};

function fileToBase64(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => {
      const result = typeof reader.result === 'string' ? reader.result : '';
      const idx = result.indexOf(',');
      resolve(idx >= 0 ? result.slice(idx + 1) : result);
    };
    reader.onerror = () => reject(new Error(`读取文件失败：${file.name}`));
    reader.readAsDataURL(file);
  });
}

function formatScheduleText(schedule?: KnowledgeSchedule): string {
  if (!schedule) return '—';
  if (!schedule.enabled) return '定时已暂停';
  const wd = WEEKDAY_LABELS[schedule.weekday] ?? '周一';
  const hh = String(schedule.hour).padStart(2, '0');
  const mm = String(schedule.minute).padStart(2, '0');
  return `每${wd} ${hh}:${mm}`;
}

function formatReadableBody(raw?: string): string {
  if (!raw) return '';
  const cleaned = raw
    .replace(/\[!\[[^\]]*\]\([^)]+\)\]\([^)]+\)/g, '')
    .replace(/!\[[^\]]*\]\([^)]+\)/g, '');
  const out: string[] = [];
  for (const rawLine of cleaned.split(/\r?\n/)) {
    const line = rawLine.trim();
    if (!line) {
      if (out.length > 0 && out[out.length - 1] !== '') out.push('');
      continue;
    }
    const links = [...line.matchAll(/\[([^\]]{1,40})\]\([^)]+\)/g)];
    const rest = line.replace(/\[[^\]]*\]\([^)]+\)/g, '').replace(/[\s*\-+|｜/·•>]+/g, '');
    if (links.length > 0 && !rest && (links.length >= 2 || (links[0]?.[1]?.length ?? 0) <= 12)) {
      continue;
    }
    const textLine = line.replace(/\[([^\]]+)\]\([^)]+\)/g, '$1').replace(/\s+/g, ' ').trim();
    if (!textLine) continue;
    out.push(textLine);
  }
  return out.join('\n').trim();
}

export default function AdminKnowledgeTab({ refreshNonce }: { refreshNonce: number }) {
  const [subTab, setSubTab] = useState<KnowledgeSubTab>('articles');
  const [overview, setOverview] = useState<KnowledgeOverview | null>(null);
  const [sources, setSources] = useState<KnowledgeSource[]>([]);
  const [runs, setRuns] = useState<SyncRun[]>([]);
  const [articlesData, setArticlesData] = useState<ArticleListResponse | null>(null);

  const [statusFilter, setStatusFilter] = useState<ArticleStatus>('published');
  const [categoryFilter, setCategoryFilter] = useState('');
  const [sourceFilter, setSourceFilter] = useState('');
  const [provinceFilter, setProvinceFilter] = useState('');
  const [starredOnly, setStarredOnly] = useState(false);
  const [searchInput, setSearchInput] = useState('');
  const [debouncedQuery, setDebouncedQuery] = useState('');
  const [page, setPage] = useState(1);

  const [loadingList, setLoadingList] = useState(false);
  const [syncing, setSyncing] = useState(false);
  const [exporting, setExporting] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');

  // 结构化台账状态
  const [ledgerKind, setLedgerKind] = useState<StructuredKind>('metrics');
  const [structProvince, setStructProvince] = useState('');
  const [structDim, setStructDim] = useState('');
  const [structVerifiedOnly, setStructVerifiedOnly] = useState(false);
  const [structSearchInput, setStructSearchInput] = useState('');
  const [debouncedStructQuery, setDebouncedStructQuery] = useState('');
  const [structPage, setStructPage] = useState(1);
  const [loadingStruct, setLoadingStruct] = useState(false);
  const [metricsData, setMetricsData] = useState<StructuredListResponse<StructuredMetric> | null>(null);
  const [policiesData, setPoliciesData] = useState<StructuredListResponse<StructuredPolicy> | null>(null);
  const [driversData, setDriversData] = useState<StructuredListResponse<StructuredDriver> | null>(null);
  const [backfilling, setBackfilling] = useState(false);
  const [backfillStatus, setBackfillStatus] = useState<BackfillStatus | null>(null);
  const [exportingCsv, setExportingCsv] = useState(false);

  // 文章详情弹窗
  const [readerOpen, setReaderOpen] = useState(false);
  const [readerLoading, setReaderLoading] = useState(false);
  const [activeArticle, setActiveArticle] = useState<KnowledgeArticle | null>(null);
  const [noteDraft, setNoteDraft] = useState('');
  const [savingNote, setSavingNote] = useState(false);
  const [reanalyzing, setReanalyzing] = useState(false);
  const [copiedId, setCopiedId] = useState<number | null>(null);
  const [deleteArticleTarget, setDeleteArticleTarget] = useState<KnowledgeArticle | null>(null);
  const [deletingArticle, setDeletingArticle] = useState(false);

  // 批量导入弹窗
  const [importOpen, setImportOpen] = useState(false);
  const [importMode, setImportMode] = useState<ImportMode>('files');
  const [importSourceId, setImportSourceId] = useState('auto');
  const [importBypass, setImportBypass] = useState(false);
  const [selectedFiles, setSelectedFiles] = useState<File[]>([]);
  const [urlsText, setUrlsText] = useState('');
  const [manualTitle, setManualTitle] = useState('');
  const [manualUrl, setManualUrl] = useState('');
  const [manualDate, setManualDate] = useState('');
  const [manualContent, setManualContent] = useState('');
  const [importing, setImporting] = useState(false);
  const [importResult, setImportResult] = useState('');
  const [importWarnings, setImportWarnings] = useState<string[]>([]);
  const fileInputRef = useRef<HTMLInputElement | null>(null);

  // 信息源编辑弹窗
  const [sourceModalOpen, setSourceModalOpen] = useState(false);
  const [editingSource, setEditingSource] = useState<KnowledgeSource | null>(null);
  const [srcName, setSrcName] = useState('');
  const [srcWechat, setSrcWechat] = useState('');
  const [srcChannel, setSrcChannel] = useState<KnowledgeSource['channel_type']>('hybrid');
  const [srcEnabled, setSrcEnabled] = useState(true);
  const [srcWebUrls, setSrcWebUrls] = useState('');
  const [srcQueries, setSrcQueries] = useState('');
  const [srcRssUrl, setSrcRssUrl] = useState('');
  const [srcWereadId, setSrcWereadId] = useState('');
  const [savingSource, setSavingSource] = useState(false);
  const [deleteSourceTarget, setDeleteSourceTarget] = useState<KnowledgeSource | null>(null);
  const [deletingSource, setDeletingSource] = useState(false);

  // 筛选与定时设置弹窗
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [cfgEnabled, setCfgEnabled] = useState(true);
  const [cfgWeekday, setCfgWeekday] = useState(0);
  const [cfgHour, setCfgHour] = useState(6);
  const [cfgMinute, setCfgMinute] = useState(30);
  const [cfgLlm, setCfgLlm] = useState(true);
  const [cfgInclude, setCfgInclude] = useState('');
  const [cfgExclude, setCfgExclude] = useState('');
  const [cfgWereadCookie, setCfgWereadCookie] = useState('');
  const [cfgClearCookie, setCfgClearCookie] = useState(false);
  const [savingSettings, setSavingSettings] = useState(false);

  useEffect(() => {
    const t = window.setTimeout(() => {
      setDebouncedQuery(searchInput.trim());
      setPage(1);
    }, 260);
    return () => window.clearTimeout(t);
  }, [searchInput]);

  useEffect(() => {
    const t = window.setTimeout(() => {
      setDebouncedStructQuery(structSearchInput.trim());
      setStructPage(1);
    }, 260);
    return () => window.clearTimeout(t);
  }, [structSearchInput]);

  const loadMeta = useCallback(async () => {
    try {
      const [ov, srcs, runRes] = await Promise.all([
        fetchJson<KnowledgeOverview>('/api/admin/knowledge/overview', { cache: 'no-store' }),
        fetchJson<{ items: KnowledgeSource[] }>('/api/admin/knowledge/sources', { cache: 'no-store' }),
        fetchJson<{ items: SyncRun[] }>('/api/admin/knowledge/runs?limit=30', { cache: 'no-store' }),
      ]);
      setOverview(ov);
      setSources(srcs.items || []);
      setRuns(runRes.items || []);
      setSyncing(Boolean(ov.sync_status?.running));
      setBackfilling(Boolean(ov.backfill_status?.running));
      if (ov.backfill_status) setBackfillStatus(ov.backfill_status);
    } catch (err) {
      setError(err instanceof Error ? err.message : '加载知识库概览失败');
    }
  }, []);

  const loadArticles = useCallback(async () => {
    setLoadingList(true);
    setError('');
    try {
      const qs = new URLSearchParams({
        status: statusFilter,
        page: String(page),
        page_size: '20',
      });
      if (categoryFilter) qs.set('category', categoryFilter);
      if (sourceFilter) qs.set('source_id', sourceFilter);
      if (provinceFilter) qs.set('province', provinceFilter);
      if (starredOnly) qs.set('starred', 'true');
      if (debouncedQuery) qs.set('q', debouncedQuery);
      const res = await fetchJson<ArticleListResponse>(`/api/admin/knowledge/articles?${qs}`, {
        cache: 'no-store',
      });
      setArticlesData(res);
      if (res.page !== page) setPage(res.page);
    } catch (err) {
      setError(err instanceof Error ? err.message : '加载文章列表失败');
    } finally {
      setLoadingList(false);
    }
  }, [statusFilter, categoryFilter, sourceFilter, provinceFilter, starredOnly, debouncedQuery, page]);

  const loadStructured = useCallback(async () => {
    setLoadingStruct(true);
    setError('');
    try {
      const qs = new URLSearchParams({
        page: String(structPage),
        page_size: '25',
      });
      if (structProvince) qs.set('province', structProvince);
      if (structVerifiedOnly) qs.set('verified', 'true');
      if (debouncedStructQuery) qs.set('q', debouncedStructQuery);
      if (ledgerKind === 'metrics') {
        if (structDim) qs.set('metric_type', structDim);
        const res = await fetchJson<StructuredListResponse<StructuredMetric>>(
          `/api/admin/knowledge/structured/metrics?${qs}`,
          { cache: 'no-store' },
        );
        setMetricsData(res);
        if (res.page !== structPage) setStructPage(res.page);
      } else if (ledgerKind === 'policies') {
        if (structDim) qs.set('rule_dim', structDim);
        const res = await fetchJson<StructuredListResponse<StructuredPolicy>>(
          `/api/admin/knowledge/structured/policies?${qs}`,
          { cache: 'no-store' },
        );
        setPoliciesData(res);
        if (res.page !== structPage) setStructPage(res.page);
      } else {
        const res = await fetchJson<StructuredListResponse<StructuredDriver>>(
          `/api/admin/knowledge/structured/drivers?${qs}`,
          { cache: 'no-store' },
        );
        setDriversData(res);
        if (res.page !== structPage) setStructPage(res.page);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : '加载结构化台账失败');
    } finally {
      setLoadingStruct(false);
    }
  }, [ledgerKind, structProvince, structDim, structVerifiedOnly, debouncedStructQuery, structPage]);

  useEffect(() => {
    void loadMeta();
  }, [loadMeta, refreshNonce]);

  useEffect(() => {
    void loadArticles();
  }, [loadArticles, refreshNonce]);

  useEffect(() => {
    if (subTab === 'structured') {
      void loadStructured();
    }
  }, [subTab, loadStructured, refreshNonce]);

  // 采集运行中时轮询状态，结束后自动刷新列表
  useEffect(() => {
    if (!syncing) return;
    const timer = window.setInterval(async () => {
      try {
        const res = await fetchJson<{ items: SyncRun[]; sync_status: KnowledgeOverview['sync_status'] }>(
          '/api/admin/knowledge/runs?limit=30',
          { cache: 'no-store' },
        );
        setRuns(res.items || []);
        if (!res.sync_status?.running) {
          setSyncing(false);
          void loadMeta();
          void loadArticles();
          if (subTab === 'structured') void loadStructured();
          const latest = res.items?.[0];
          if (latest?.message) setNotice(latest.message);
        }
      } catch {
        /* ignore transient poll error */
      }
    }, 3500);
    return () => window.clearInterval(timer);
  }, [syncing, subTab, loadMeta, loadArticles, loadStructured]);

  // 结构化补抽运行中时轮询进度
  useEffect(() => {
    if (!backfilling) return;
    const timer = window.setInterval(async () => {
      try {
        const ov = await fetchJson<KnowledgeOverview>('/api/admin/knowledge/overview', { cache: 'no-store' });
        setOverview(ov);
        if (ov.backfill_status) setBackfillStatus(ov.backfill_status);
        if (!ov.backfill_status?.running) {
          setBackfilling(false);
          void loadStructured();
          const bs = ov.backfill_status;
          if (bs) {
            setNotice(
              `补抽完成：指标 ${bs.metrics} 条，政策 ${bs.policies} 条，归因 ${bs.drivers} 条${bs.errors ? `（失败 ${bs.errors}）` : ''}`,
            );
          }
        }
      } catch {
        /* ignore transient poll error */
      }
    }, 3000);
    return () => window.clearInterval(timer);
  }, [backfilling, loadStructured]);

  const handleTriggerSync = async (sourceId = 'all') => {
    setError('');
    setNotice('');
    try {
      await mutateJson('/api/admin/knowledge/sync', {
        method: 'POST',
        body: { source_id: sourceId, wait: false },
      });
      setSyncing(true);
      setNotice(sourceId === 'all' ? '已启动全源采集任务' : '已启动单源采集任务');
      void loadMeta();
    } catch (err) {
      setError(err instanceof Error ? err.message : '启动采集失败');
    }
  };

  const handleTriggerBackfill = async () => {
    setError('');
    setNotice('');
    try {
      await mutateJson('/api/admin/knowledge/structured/backfill', {
        method: 'POST',
        body: { limit: 100, force: false, wait: false },
      });
      setBackfilling(true);
      setNotice('已启动存量文章结构化补抽');
      void loadMeta();
    } catch (err) {
      setError(err instanceof Error ? err.message : '启动补抽失败');
    }
  };

  const handleExportStructuredCsv = async () => {
    setExportingCsv(true);
    setError('');
    try {
      const qs = new URLSearchParams({ kind: ledgerKind, format: 'csv' });
      if (structProvince) qs.set('province', structProvince);
      if (structVerifiedOnly) qs.set('verified', 'true');
      if (debouncedStructQuery) qs.set('q', debouncedStructQuery);
      if (ledgerKind === 'metrics' && structDim) qs.set('metric_type', structDim);
      if (ledgerKind === 'policies' && structDim) qs.set('rule_dim', structDim);
      const { blob, headers } = await fetchBlob(`/api/admin/knowledge/structured/export?${qs}`, {
        cache: 'no-store',
        timeout: 45000,
      });
      const disp = headers.get('content-disposition') || '';
      const m = /filename="([^"]+)"/.exec(disp);
      const filename = m ? m[1] : `knowledge_${ledgerKind}.csv`;
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = filename;
      document.body.appendChild(a);
      a.click();
      a.remove();
      URL.revokeObjectURL(url);
    } catch (err) {
      setError(err instanceof Error ? err.message : '导出 CSV 失败');
    } finally {
      setExportingCsv(false);
    }
  };

  const handleToggleVerified = async (kind: StructuredKind, itemId: number, current: boolean) => {
    setError('');
    try {
      await mutateJson(`/api/admin/knowledge/structured/${kind}/${itemId}`, {
        method: 'PATCH',
        body: { verified: !current },
      });
      void loadStructured();
      void loadMeta();
    } catch (err) {
      setError(err instanceof Error ? err.message : '更新核验状态失败');
    }
  };

  const handleDeleteStructured = async (kind: StructuredKind, itemId: number) => {
    setError('');
    try {
      await mutateJson(`/api/admin/knowledge/structured/${kind}/${itemId}`, { method: 'DELETE' });
      void loadStructured();
      void loadMeta();
    } catch (err) {
      setError(err instanceof Error ? err.message : '删除台账记录失败');
    }
  };

  const handleExportZip = async () => {
    setExporting(true);
    setError('');
    try {
      const qs = new URLSearchParams({ format: 'zip', status: statusFilter });
      if (categoryFilter) qs.set('category', categoryFilter);
      if (sourceFilter) qs.set('source_id', sourceFilter);
      if (provinceFilter) qs.set('province', provinceFilter);
      if (debouncedQuery) qs.set('q', debouncedQuery);
      const { blob, headers } = await fetchBlob(`/api/admin/knowledge/export?${qs}`, {
        cache: 'no-store',
        timeout: 45000,
      });
      const disp = headers.get('content-disposition') || '';
      const m = /filename="([^"]+)"/.exec(disp);
      const filename = m ? m[1] : 'knowledge_export.zip';
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = filename;
      document.body.appendChild(a);
      a.click();
      a.remove();
      URL.revokeObjectURL(url);
    } catch (err) {
      setError(err instanceof Error ? err.message : '导出失败');
    } finally {
      setExporting(false);
    }
  };

  const openReaderById = async (articleId: number, fallbackTitle = '文章详情') => {
    setReaderOpen(true);
    setActiveArticle((prev) =>
      prev && prev.id === articleId
        ? prev
        : {
            id: articleId,
            source_id: '',
            source_name: '',
            channel: '',
            title: fallbackTitle,
            url: '',
            author: '',
            published_at: '',
            category: 'other',
            category_label: '综合研报',
            provinces: [],
            tags: [],
            summary: '',
            key_points: [],
            word_count: 0,
            status: 'published',
            starred: false,
            relevance_score: 0,
            filter_stage: 'llm',
            filter_reason: '',
            admin_note: '',
            llm_model: '',
            created_at: '',
            updated_at: '',
          },
    );
    setReaderLoading(true);
    try {
      const detail = await fetchJson<KnowledgeArticle>(`/api/admin/knowledge/articles/${articleId}`, {
        cache: 'no-store',
      });
      setActiveArticle(detail);
      setNoteDraft(detail.admin_note || '');
    } catch (err) {
      setError(err instanceof Error ? err.message : '加载文章正文失败');
    } finally {
      setReaderLoading(false);
    }
  };

  const openReader = async (article: KnowledgeArticle) => {
    setReaderOpen(true);
    setActiveArticle(article);
    setNoteDraft(article.admin_note || '');
    setReaderLoading(true);
    try {
      const detail = await fetchJson<KnowledgeArticle>(`/api/admin/knowledge/articles/${article.id}`, {
        cache: 'no-store',
      });
      setActiveArticle(detail);
      setNoteDraft(detail.admin_note || '');
    } catch (err) {
      setError(err instanceof Error ? err.message : '加载文章正文失败');
    } finally {
      setReaderLoading(false);
    }
  };

  const patchArticle = async (articleId: number, patch: Record<string, unknown>) => {
    setError('');
    try {
      const updated = await mutateJson<KnowledgeArticle>(`/api/admin/knowledge/articles/${articleId}`, {
        method: 'PATCH',
        body: patch,
      });
      if (activeArticle?.id === articleId) {
        setActiveArticle(updated);
        setNoteDraft(updated.admin_note || '');
      }
      void loadArticles();
      void loadMeta();
    } catch (err) {
      setError(err instanceof Error ? err.message : '更新文章失败');
    }
  };

  const handleSaveNote = async () => {
    if (!activeArticle) return;
    setSavingNote(true);
    try {
      await patchArticle(activeArticle.id, { admin_note: noteDraft });
      setNotice('批注已保存');
    } finally {
      setSavingNote(false);
    }
  };

  const handleReanalyze = async () => {
    if (!activeArticle) return;
    setReanalyzing(true);
    setError('');
    try {
      const updated = await mutateJson<KnowledgeArticle>(
        `/api/admin/knowledge/articles/${activeArticle.id}/reanalyze`,
        { method: 'POST', body: { apply_status: false }, timeout: 60000 },
      );
      setActiveArticle(updated);
      void loadArticles();
      void loadMeta();
      if (subTab === 'structured') void loadStructured();
      setNotice('已完成重新解析与结构化提取');
    } catch (err) {
      setError(err instanceof Error ? err.message : '重新解析失败');
    } finally {
      setReanalyzing(false);
    }
  };

  const handleConfirmDeleteArticle = async () => {
    if (!deleteArticleTarget) return;
    setDeletingArticle(true);
    try {
      await mutateJson(`/api/admin/knowledge/articles/${deleteArticleTarget.id}`, { method: 'DELETE' });
      if (activeArticle?.id === deleteArticleTarget.id) {
        setReaderOpen(false);
        setActiveArticle(null);
      }
      setDeleteArticleTarget(null);
      void loadArticles();
      void loadMeta();
      if (subTab === 'structured') void loadStructured();
    } catch (err) {
      setError(err instanceof Error ? err.message : '删除失败');
    } finally {
      setDeletingArticle(false);
    }
  };

  const openImportModal = () => {
    setImportResult('');
    setImportWarnings([]);
    setSelectedFiles([]);
    setUrlsText('');
    setManualTitle('');
    setManualUrl('');
    setManualDate('');
    setManualContent('');
    setImportSourceId('auto');
    setImportBypass(false);
    setImportOpen(true);
  };

  const handleRunImport = async () => {
    setImporting(true);
    setError('');
    setImportResult('');
    setImportWarnings([]);
    try {
      if (importMode === 'files') {
        if (selectedFiles.length === 0) {
          setError('请先选择待导入的文件');
          return;
        }
        const encoded = await Promise.all(
          selectedFiles.map(async (f) => ({
            filename: f.name,
            content_base64: await fileToBase64(f),
          })),
        );
        const res = await mutateJson<{
          scanned: number;
          kept: number;
          filtered: number;
          duplicates: number;
          warnings: string[];
        }>('/api/admin/knowledge/import/files', {
          method: 'POST',
          body: {
            source_id: importSourceId,
            bypass_filter: importBypass,
            files: encoded,
          },
          timeout: 120000,
        });
        setImportResult(
          `解析 ${res.scanned} 篇：收录 ${res.kept} 篇，过滤 ${res.filtered} 篇，去重 ${res.duplicates} 篇`,
        );
        setImportWarnings(res.warnings || []);
        setSelectedFiles([]);
        if (fileInputRef.current) fileInputRef.current.value = '';
      } else if (importMode === 'urls') {
        const urls = urlsText
          .split(/\r?\n/)
          .map((s) => s.trim())
          .filter(Boolean);
        if (urls.length === 0) {
          setError('请至少粘贴一个链接');
          return;
        }
        const res = await mutateJson<{
          scanned: number;
          kept: number;
          filtered: number;
          duplicates: number;
          errors: string[];
        }>('/api/admin/knowledge/import/urls', {
          method: 'POST',
          body: {
            urls,
            source_id: importSourceId,
            bypass_filter: importBypass,
          },
          timeout: 120000,
        });
        setImportResult(
          `抓取 ${res.scanned} 条：收录 ${res.kept} 篇，过滤 ${res.filtered} 篇，去重 ${res.duplicates} 篇`,
        );
        setImportWarnings(res.errors || []);
        if ((res.errors || []).length === 0) setUrlsText('');
      } else {
        if (!manualTitle.trim() || manualContent.trim().length < 10) {
          setError('请填写标题和至少 10 字的正文内容');
          return;
        }
        await mutateJson('/api/admin/knowledge/import/manual', {
          method: 'POST',
          body: {
            title: manualTitle.trim(),
            url: manualUrl.trim(),
            published_at: manualDate.trim(),
            content_md: manualContent.trim(),
            source_id: importSourceId === 'auto' ? 'local_import' : importSourceId,
            bypass_filter: true,
          },
          timeout: 60000,
        });
        setImportResult('已录入知识库');
        setManualTitle('');
        setManualUrl('');
        setManualContent('');
      }
      void loadMeta();
      void loadArticles();
    } catch (err) {
      setError(err instanceof Error ? err.message : '导入失败');
    } finally {
      setImporting(false);
    }
  };

  const openSourceModal = (src?: KnowledgeSource) => {
    if (src) {
      setEditingSource(src);
      setSrcName(src.name);
      setSrcWechat(src.wechat_name);
      setSrcChannel(src.channel_type);
      setSrcEnabled(src.enabled);
      setSrcWebUrls((src.config.website_urls || []).join('\n'));
      setSrcQueries((src.config.tavily_queries || []).join('\n'));
      setSrcRssUrl(src.config.rss_url || '');
      setSrcWereadId(src.config.weread_book_id || '');
    } else {
      setEditingSource(null);
      setSrcName('');
      setSrcWechat('');
      setSrcChannel('hybrid');
      setSrcEnabled(true);
      setSrcWebUrls('');
      setSrcQueries('');
      setSrcRssUrl('');
      setSrcWereadId('');
    }
    setSourceModalOpen(true);
  };

  const handleSaveSource = async () => {
    if (!srcName.trim()) {
      setError('请填写信息源名称');
      return;
    }
    setSavingSource(true);
    setError('');
    try {
      const payload = {
        name: srcName.trim(),
        wechat_name: srcWechat.trim(),
        channel_type: srcChannel,
        enabled: srcEnabled,
        config: {
          website_urls: srcWebUrls
            .split(/\r?\n/)
            .map((s) => s.trim())
            .filter(Boolean),
          tavily_queries: srcQueries
            .split(/\r?\n/)
            .map((s) => s.trim())
            .filter(Boolean),
          rss_url: srcRssUrl.trim(),
          weread_book_id: srcWereadId.trim(),
        },
      };
      if (editingSource) {
        await mutateJson(`/api/admin/knowledge/sources/${editingSource.id}`, {
          method: 'PATCH',
          body: payload,
        });
      } else {
        await mutateJson('/api/admin/knowledge/sources', {
          method: 'POST',
          body: payload,
        });
      }
      setSourceModalOpen(false);
      void loadMeta();
    } catch (err) {
      setError(err instanceof Error ? err.message : '保存信息源失败');
    } finally {
      setSavingSource(false);
    }
  };

  const handleToggleSource = async (src: KnowledgeSource) => {
    try {
      await mutateJson(`/api/admin/knowledge/sources/${src.id}`, {
        method: 'PATCH',
        body: { enabled: !src.enabled },
      });
      void loadMeta();
    } catch (err) {
      setError(err instanceof Error ? err.message : '切换状态失败');
    }
  };

  const handleConfirmDeleteSource = async () => {
    if (!deleteSourceTarget) return;
    setDeletingSource(true);
    try {
      await mutateJson(`/api/admin/knowledge/sources/${deleteSourceTarget.id}`, { method: 'DELETE' });
      setDeleteSourceTarget(null);
      void loadMeta();
    } catch (err) {
      setError(err instanceof Error ? err.message : '删除信息源失败');
    } finally {
      setDeletingSource(false);
    }
  };

  const openSettingsModal = () => {
    const s = overview?.schedule;
    setCfgEnabled(s?.enabled ?? true);
    setCfgWeekday(s?.weekday ?? 0);
    setCfgHour(s?.hour ?? 6);
    setCfgMinute(s?.minute ?? 30);
    setCfgLlm(s?.llm_filter_enabled ?? true);
    setCfgInclude(s?.custom_include_keywords ?? '');
    setCfgExclude(s?.custom_exclude_keywords ?? '');
    setCfgWereadCookie('');
    setCfgClearCookie(false);
    setSettingsOpen(true);
  };

  const handleSaveSettings = async () => {
    setSavingSettings(true);
    setError('');
    try {
      await mutateJson('/api/admin/knowledge/settings', {
        method: 'POST',
        body: {
          enabled: cfgEnabled,
          weekday: cfgWeekday,
          hour: cfgHour,
          minute: cfgMinute,
          llm_filter_enabled: cfgLlm,
          custom_include_keywords: cfgInclude,
          custom_exclude_keywords: cfgExclude,
          weread_cookie: cfgWereadCookie.trim() || undefined,
          clear_weread_cookie: cfgClearCookie,
        },
      });
      setSettingsOpen(false);
      setNotice('定时与筛选配置已更新');
      void loadMeta();
    } catch (err) {
      setError(err instanceof Error ? err.message : '保存配置失败');
    } finally {
      setSavingSettings(false);
    }
  };

  const copyContent = async (art: KnowledgeArticle) => {
    const txt = art.content_md || art.content_text || '';
    if (!txt) return;
    try {
      await navigator.clipboard.writeText(txt);
      setCopiedId(art.id);
      window.setTimeout(() => setCopiedId((prev) => (prev === art.id ? null : prev)), 1800);
    } catch {
      /* ignore */
    }
  };

  const stats = overview?.stats;
  const categories = overview?.categories || [];
  const metricTypes = overview?.metric_types || [];
  const ruleDims = overview?.rule_dims || [];
  const provinces = stats?.top_provinces || [];
  const items = articlesData?.items || [];
  const structuredStats = stats?.structured;
  const pendingExtract = structuredStats?.pending_articles ?? 0;
  const activeStructResp =
    ledgerKind === 'metrics' ? metricsData : ledgerKind === 'policies' ? policiesData : driversData;
  const structProvinces = activeStructResp?.provinces || [];

  return (
    <div className="admin-stations-wrap">
      {error && (
        <div className="admin-error" role="alert">
          <IconAlert size={16} />
          <span>{error}</span>
        </div>
      )}
      {notice && <div className="admin-notice">{notice}</div>}

      <div className="admin-kpi-grid admin-kpi-grid-4">
        <div
          className="admin-kpi admin-kb-kpi-click"
          onClick={() => {
            setSubTab('articles');
            setStatusFilter('published');
            setPage(1);
          }}
        >
          <span className="admin-kpi-label">已收录文章</span>
          <span className="admin-kpi-val">{stats?.published ?? 0}</span>
        </div>
        <div
          className="admin-kpi admin-kb-kpi-click"
          onClick={() => setSubTab('structured')}
        >
          <span className="admin-kpi-label">结构化台账</span>
          <span className="admin-kpi-val">{structuredStats?.total ?? 0}</span>
        </div>
        <div
          className="admin-kpi admin-kb-kpi-click"
          onClick={() => {
            setSubTab('articles');
            setStatusFilter('filtered');
            setPage(1);
          }}
        >
          <span className="admin-kpi-label">已过滤噪音</span>
          <span className="admin-kpi-val">{stats?.filtered ?? 0}</span>
        </div>
        <div
          className="admin-kpi admin-kb-kpi-click"
          onClick={() => setSubTab('sources')}
        >
          <span className="admin-kpi-label">自动采集源</span>
          <span className="admin-kpi-val">{stats?.active_auto_sources ?? 0}</span>
        </div>
      </div>

      <div className="admin-card">
        <div className="admin-kb-toolbar">
          <div className="admin-range" role="tablist" aria-label="知识库视图">
            <button
              type="button"
              role="tab"
              aria-selected={subTab === 'articles'}
              className={subTab === 'articles' ? 'active' : ''}
              onClick={() => setSubTab('articles')}
            >
              文章库
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={subTab === 'structured'}
              className={subTab === 'structured' ? 'active' : ''}
              onClick={() => setSubTab('structured')}
            >
              结构化台账 ({structuredStats?.total ?? 0})
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={subTab === 'sources'}
              className={subTab === 'sources' ? 'active' : ''}
              onClick={() => setSubTab('sources')}
            >
              信息源 ({sources.length})
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={subTab === 'runs'}
              className={subTab === 'runs' ? 'active' : ''}
              onClick={() => setSubTab('runs')}
            >
              采集记录
            </button>
          </div>

          <div className="admin-kb-actions">
            <span className={`admin-badge ${syncing ? 'admin-badge-blue' : 'admin-badge-gray'}`}>
              {syncing ? '采集中…' : formatScheduleText(overview?.schedule)}
            </span>
            <button
              type="button"
              className="admin-btn admin-btn-primary"
              disabled={syncing}
              onClick={() => void handleTriggerSync('all')}
            >
              <IconRefresh size={14} className={syncing ? 'admin-spin' : undefined} />
              {syncing ? '采集中' : '立即采集'}
            </button>
            <button type="button" className="admin-btn" onClick={openImportModal}>
              批量导入
            </button>
            <button type="button" className="admin-btn" onClick={openSettingsModal}>
              筛选与定时
            </button>
            <button type="button" className="admin-btn" disabled={exporting} onClick={() => void handleExportZip()}>
              {exporting ? '导出中…' : '导出 Markdown'}
            </button>
          </div>
        </div>

        {subTab === 'structured' && (
          <div className="admin-kb-panel">
            <div className="admin-kb-struct-bar">
              <div className="admin-range" role="tablist" aria-label="台账类型">
                <button
                  type="button"
                  role="tab"
                  aria-selected={ledgerKind === 'metrics'}
                  className={ledgerKind === 'metrics' ? 'active' : ''}
                  onClick={() => {
                    setLedgerKind('metrics');
                    setStructDim('');
                    setStructPage(1);
                  }}
                >
                  电价与收益指标 ({structuredStats?.metrics ?? 0})
                </button>
                <button
                  type="button"
                  role="tab"
                  aria-selected={ledgerKind === 'policies'}
                  className={ledgerKind === 'policies' ? 'active' : ''}
                  onClick={() => {
                    setLedgerKind('policies');
                    setStructDim('');
                    setStructPage(1);
                  }}
                >
                  政策规则变动 ({structuredStats?.policies ?? 0})
                </button>
                <button
                  type="button"
                  role="tab"
                  aria-selected={ledgerKind === 'drivers'}
                  className={ledgerKind === 'drivers' ? 'active' : ''}
                  onClick={() => {
                    setLedgerKind('drivers');
                    setStructDim('');
                    setStructPage(1);
                  }}
                >
                  气象×电价归因 ({structuredStats?.drivers ?? 0})
                </button>
              </div>

              <div className="admin-kb-actions">
                <button
                  type="button"
                  className="admin-btn admin-btn-primary"
                  disabled={backfilling || pendingExtract === 0}
                  onClick={() => void handleTriggerBackfill()}
                >
                  <IconRefresh size={14} className={backfilling ? 'admin-spin' : undefined} />
                  {backfilling
                    ? `补抽中 (${backfillStatus?.done ?? 0}/${backfillStatus?.total ?? 0})`
                    : pendingExtract > 0
                      ? `补抽存量 (${pendingExtract})`
                      : '补抽存量'}
                </button>
                <button
                  type="button"
                  className="admin-btn"
                  disabled={exportingCsv}
                  onClick={() => void handleExportStructuredCsv()}
                >
                  {exportingCsv ? '导出中…' : '导出 CSV'}
                </button>
              </div>
            </div>

            <div className="admin-ledger-filters">
              <div className="admin-search-box admin-ledger-search">
                <span className="admin-search-ico">
                  <IconSearch size={14} />
                </span>
                <input
                  type="search"
                  className="admin-input"
                  placeholder="搜索省份、指标、政策、气象因子或原文依据…"
                  value={structSearchInput}
                  onChange={(e) => setStructSearchInput(e.target.value)}
                />
              </div>

              {structProvinces.length > 0 && (
                <select
                  className="admin-input admin-kb-select"
                  aria-label="省份"
                  value={structProvince}
                  onChange={(e) => {
                    setStructProvince(e.target.value);
                    setStructPage(1);
                  }}
                >
                  <option value="">全部省份</option>
                  {structProvinces.map((p) => (
                    <option key={p} value={p}>
                      {p}
                    </option>
                  ))}
                </select>
              )}

              {ledgerKind === 'metrics' && metricTypes.length > 0 && (
                <select
                  className="admin-input admin-kb-select"
                  aria-label="指标分类"
                  value={structDim}
                  onChange={(e) => {
                    setStructDim(e.target.value);
                    setStructPage(1);
                  }}
                >
                  <option value="">全部指标</option>
                  {metricTypes.map((m) => (
                    <option key={m.id} value={m.id}>
                      {m.label}
                    </option>
                  ))}
                </select>
              )}

              {ledgerKind === 'policies' && ruleDims.length > 0 && (
                <select
                  className="admin-input admin-kb-select"
                  aria-label="规则维度"
                  value={structDim}
                  onChange={(e) => {
                    setStructDim(e.target.value);
                    setStructPage(1);
                  }}
                >
                  <option value="">全部维度</option>
                  {ruleDims.map((d) => (
                    <option key={d.id} value={d.id}>
                      {d.label}
                    </option>
                  ))}
                </select>
              )}

              <label className="admin-check-label">
                <input
                  type="checkbox"
                  checked={structVerifiedOnly}
                  onChange={(e) => {
                    setStructVerifiedOnly(e.target.checked);
                    setStructPage(1);
                  }}
                />
                仅已核验
              </label>
            </div>

            {ledgerKind === 'metrics' && (
              <div className="admin-table-wrap">
                <table className="admin-table">
                  <thead>
                    <tr>
                      <th>省份 / 周期</th>
                      <th>指标与电源</th>
                      <th>数值</th>
                      <th>原文依据</th>
                      <th>来源文章</th>
                      <th>操作</th>
                    </tr>
                  </thead>
                  <tbody>
                    {loadingStruct && !metricsData ? (
                      <tr>
                        <td colSpan={6} className="admin-empty">
                          加载中…
                        </td>
                      </tr>
                    ) : !metricsData || metricsData.items.length === 0 ? (
                      <tr>
                        <td colSpan={6} className="admin-empty">
                          暂无指标台账
                        </td>
                      </tr>
                    ) : (
                      metricsData.items.map((m) => (
                        <tr key={m.id}>
                          <td>
                            <span className="admin-kb-chip is-prov">{m.province}</span>
                            {m.period && <div className="admin-sub-val">{m.period}</div>}
                          </td>
                          <td className="admin-cell-wrap">
                            <div>
                              <strong>{m.metric_label}</strong>
                            </div>
                            <div className="admin-sub-val">
                              {m.metric_type_label} · {m.power_type}
                            </div>
                          </td>
                          <td>
                            <span className="admin-kb-metric-val">{m.value_text}</span>
                            {m.unit && <span className="admin-kb-metric-unit">{m.unit}</span>}
                          </td>
                          <td className="admin-cell-wrap">
                            <div className="admin-kb-evidence">{m.evidence || '—'}</div>
                          </td>
                          <td className="admin-cell-wrap">
                            <button
                              type="button"
                              className="admin-link-btn admin-kb-src-link"
                              onClick={() => void openReaderById(m.article_id, m.article_title)}
                            >
                              {m.article_title || `#${m.article_id}`}
                            </button>
                            <div className="admin-sub-val">
                              {m.source_name || '—'} · {m.published_at || '—'}
                            </div>
                          </td>
                          <td>
                            <div className="admin-row-actions">
                              <button
                                type="button"
                                className={`admin-kb-verify-btn ${m.verified ? 'is-verified' : ''}`}
                                onClick={() => void handleToggleVerified('metrics', m.id, m.verified)}
                              >
                                {m.verified ? '已核验' : '待核验'}
                              </button>
                              <button
                                type="button"
                                className="admin-link-btn admin-kb-danger-link"
                                onClick={() => void handleDeleteStructured('metrics', m.id)}
                              >
                                删除
                              </button>
                            </div>
                          </td>
                        </tr>
                      ))
                    )}
                  </tbody>
                </table>
              </div>
            )}

            {ledgerKind === 'policies' && (
              <div className="admin-table-wrap">
                <table className="admin-table">
                  <thead>
                    <tr>
                      <th>省份 / 维度</th>
                      <th>政策与生效时间</th>
                      <th>核心条款变动</th>
                      <th>影响对象</th>
                      <th>来源文章</th>
                      <th>操作</th>
                    </tr>
                  </thead>
                  <tbody>
                    {loadingStruct && !policiesData ? (
                      <tr>
                        <td colSpan={6} className="admin-empty">
                          加载中…
                        </td>
                      </tr>
                    ) : !policiesData || policiesData.items.length === 0 ? (
                      <tr>
                        <td colSpan={6} className="admin-empty">
                          暂无政策变动台账
                        </td>
                      </tr>
                    ) : (
                      policiesData.items.map((p) => (
                        <tr key={p.id}>
                          <td>
                            <span className="admin-kb-chip is-prov">{p.province}</span>
                            <div>
                              <span className="admin-badge admin-badge-amber">{p.rule_dim_label}</span>
                            </div>
                          </td>
                          <td className="admin-cell-wrap">
                            <strong>{p.policy_name || '—'}</strong>
                            {p.effective_date && <div className="admin-sub-val">{p.effective_date}</div>}
                          </td>
                          <td className="admin-cell-wrap">
                            <div>{p.change_summary}</div>
                            {p.evidence && <div className="admin-kb-evidence">{p.evidence}</div>}
                          </td>
                          <td className="admin-cell-wrap">{p.impact_target || '—'}</td>
                          <td className="admin-cell-wrap">
                            <button
                              type="button"
                              className="admin-link-btn admin-kb-src-link"
                              onClick={() => void openReaderById(p.article_id, p.article_title)}
                            >
                              {p.article_title || `#${p.article_id}`}
                            </button>
                            <div className="admin-sub-val">
                              {p.source_name || '—'} · {p.published_at || '—'}
                            </div>
                          </td>
                          <td>
                            <div className="admin-row-actions">
                              <button
                                type="button"
                                className={`admin-kb-verify-btn ${p.verified ? 'is-verified' : ''}`}
                                onClick={() => void handleToggleVerified('policies', p.id, p.verified)}
                              >
                                {p.verified ? '已核验' : '待核验'}
                              </button>
                              <button
                                type="button"
                                className="admin-link-btn admin-kb-danger-link"
                                onClick={() => void handleDeleteStructured('policies', p.id)}
                              >
                                删除
                              </button>
                            </div>
                          </td>
                        </tr>
                      ))
                    )}
                  </tbody>
                </table>
              </div>
            )}

            {ledgerKind === 'drivers' && (
              <div className="admin-table-wrap">
                <table className="admin-table">
                  <thead>
                    <tr>
                      <th>省份 / 时段</th>
                      <th>气象 / 物理因子</th>
                      <th>竞价空间与电价传导</th>
                      <th>策略启示</th>
                      <th>来源文章</th>
                      <th>操作</th>
                    </tr>
                  </thead>
                  <tbody>
                    {loadingStruct && !driversData ? (
                      <tr>
                        <td colSpan={6} className="admin-empty">
                          加载中…
                        </td>
                      </tr>
                    ) : !driversData || driversData.items.length === 0 ? (
                      <tr>
                        <td colSpan={6} className="admin-empty">
                          暂无归因案例
                        </td>
                      </tr>
                    ) : (
                      driversData.items.map((d) => (
                        <tr key={d.id}>
                          <td>
                            <span className="admin-kb-chip is-prov">{d.province}</span>
                            {d.period && <div className="admin-sub-val">{d.period}</div>}
                          </td>
                          <td className="admin-cell-wrap">
                            <strong>{d.meteo_factor}</strong>
                          </td>
                          <td className="admin-cell-wrap">
                            <div>{d.market_mechanism}</div>
                            {d.evidence && <div className="admin-kb-evidence">{d.evidence}</div>}
                          </td>
                          <td className="admin-cell-wrap">{d.strategy_hint || '—'}</td>
                          <td className="admin-cell-wrap">
                            <button
                              type="button"
                              className="admin-link-btn admin-kb-src-link"
                              onClick={() => void openReaderById(d.article_id, d.article_title)}
                            >
                              {d.article_title || `#${d.article_id}`}
                            </button>
                            <div className="admin-sub-val">
                              {d.source_name || '—'} · {d.published_at || '—'}
                            </div>
                          </td>
                          <td>
                            <div className="admin-row-actions">
                              <button
                                type="button"
                                className={`admin-kb-verify-btn ${d.verified ? 'is-verified' : ''}`}
                                onClick={() => void handleToggleVerified('drivers', d.id, d.verified)}
                              >
                                {d.verified ? '已核验' : '待核验'}
                              </button>
                              <button
                                type="button"
                                className="admin-link-btn admin-kb-danger-link"
                                onClick={() => void handleDeleteStructured('drivers', d.id)}
                              >
                                删除
                              </button>
                            </div>
                          </td>
                        </tr>
                      ))
                    )}
                  </tbody>
                </table>
              </div>
            )}

            {activeStructResp && activeStructResp.total > 0 && (
              <div className="admin-ledger-pager">
                <span className="admin-sub-val">
                  共 {activeStructResp.total} 条 · 第 {activeStructResp.page} / {activeStructResp.total_pages} 页
                </span>
                <div className="admin-pager-controls">
                  <button
                    type="button"
                    className="admin-pager-num"
                    disabled={structPage <= 1}
                    onClick={() => setStructPage((p) => Math.max(1, p - 1))}
                  >
                    上一页
                  </button>
                  <button
                    type="button"
                    className="admin-pager-num"
                    disabled={structPage >= activeStructResp.total_pages}
                    onClick={() => setStructPage((p) => Math.min(activeStructResp.total_pages, p + 1))}
                  >
                    下一页
                  </button>
                </div>
              </div>
            )}
          </div>
        )}

        {subTab === 'articles' && (
          <div className="admin-kb-panel">
            <div className="admin-ledger-filters">
              <div className="admin-range" role="group" aria-label="文章状态">
                {(
                  [
                    ['published', '已收录'],
                    ['filtered', '已过滤'],
                    ['archived', '已归档'],
                  ] as [ArticleStatus, string][]
                ).map(([st, label]) => (
                  <button
                    key={st}
                    type="button"
                    className={statusFilter === st ? 'active' : ''}
                    onClick={() => {
                      setStatusFilter(st);
                      setPage(1);
                    }}
                  >
                    {label}
                  </button>
                ))}
              </div>

              <div className="admin-search-box admin-ledger-search">
                <span className="admin-search-ico">
                  <IconSearch size={14} />
                </span>
                <input
                  type="search"
                  className="admin-input"
                  placeholder="搜索标题、摘要、标签或正文…"
                  value={searchInput}
                  onChange={(e) => setSearchInput(e.target.value)}
                />
              </div>

              <select
                className="admin-input admin-kb-select"
                aria-label="主题分类"
                value={categoryFilter}
                onChange={(e) => {
                  setCategoryFilter(e.target.value);
                  setPage(1);
                }}
              >
                <option value="">全部分类</option>
                {categories.map((c) => (
                  <option key={c.id} value={c.id}>
                    {c.label}
                  </option>
                ))}
              </select>

              <select
                className="admin-input admin-kb-select"
                aria-label="信息源"
                value={sourceFilter}
                onChange={(e) => {
                  setSourceFilter(e.target.value);
                  setPage(1);
                }}
              >
                <option value="">全部信息源</option>
                {sources.map((s) => (
                  <option key={s.id} value={s.id}>
                    {s.name}
                  </option>
                ))}
              </select>

              {provinces.length > 0 && (
                <select
                  className="admin-input admin-kb-select"
                  aria-label="省份"
                  value={provinceFilter}
                  onChange={(e) => {
                    setProvinceFilter(e.target.value);
                    setPage(1);
                  }}
                >
                  <option value="">全部省份</option>
                  {provinces.map((p) => (
                    <option key={p.province} value={p.province}>
                      {p.province} ({p.count})
                    </option>
                  ))}
                </select>
              )}

              <label className="admin-check-label">
                <input
                  type="checkbox"
                  checked={starredOnly}
                  onChange={(e) => {
                    setStarredOnly(e.target.checked);
                    setPage(1);
                  }}
                />
                仅星标
              </label>
            </div>

            <div className="admin-table-wrap">
              <table className="admin-table">
                <thead>
                  <tr>
                    <th>标题与摘要</th>
                    <th>分类</th>
                    <th>来源</th>
                    <th>相关度</th>
                    <th>日期</th>
                    <th>操作</th>
                  </tr>
                </thead>
                <tbody>
                  {loadingList && items.length === 0 ? (
                    <tr>
                      <td colSpan={6} className="admin-empty">
                        加载中…
                      </td>
                    </tr>
                  ) : items.length === 0 ? (
                    <tr>
                      <td colSpan={6} className="admin-empty">
                        暂无匹配文章
                      </td>
                    </tr>
                  ) : (
                    items.map((art) => (
                      <tr key={art.id}>
                        <td className="admin-kb-title-cell">
                          <div className="admin-cand-head">
                            <button
                              type="button"
                              className={`admin-kb-star ${art.starred ? 'is-starred' : ''}`}
                              aria-label={art.starred ? '取消星标' : '标星'}
                              onClick={() => void patchArticle(art.id, { starred: !art.starred })}
                            >
                              {art.starred ? '★' : '☆'}
                            </button>
                            <button
                              type="button"
                              className="admin-kb-title-btn"
                              onClick={() => void openReader(art)}
                            >
                              {art.title}
                            </button>
                          </div>
                          {art.status === 'filtered' && art.filter_reason && (
                            <div className="admin-kb-reject-line">{art.filter_reason}</div>
                          )}
                          {art.summary && <div className="admin-cand-excerpt">{art.summary}</div>}
                          {(art.provinces.length > 0 || art.tags.length > 0) && (
                            <div className="admin-kb-chips">
                              {art.provinces.slice(0, 3).map((p) => (
                                <span key={`p-${p}`} className="admin-kb-chip is-prov">
                                  {p}
                                </span>
                              ))}
                              {art.tags.slice(0, 4).map((t) => (
                                <span key={`t-${t}`} className="admin-kb-chip">
                                  {t}
                                </span>
                              ))}
                            </div>
                          )}
                        </td>
                        <td>
                          <span className={`admin-badge ${CATEGORY_BADGE_CLASS[art.category] || 'admin-badge-gray'}`}>
                            {art.category_label}
                          </span>
                        </td>
                        <td>{art.source_name}</td>
                        <td>
                          <span className="admin-kb-score">{Math.round(art.relevance_score)}</span>
                        </td>
                        <td className="admin-sub-val">{art.published_at || '—'}</td>
                        <td>
                          <div className="admin-row-actions">
                            <button type="button" className="admin-link-btn" onClick={() => void openReader(art)}>
                              阅读
                            </button>
                            {art.status !== 'published' ? (
                              <button
                                type="button"
                                className="admin-link-btn"
                                onClick={() => void patchArticle(art.id, { status: 'published' })}
                              >
                                恢复收录
                              </button>
                            ) : (
                              <button
                                type="button"
                                className="admin-link-btn"
                                onClick={() => void patchArticle(art.id, { status: 'archived' })}
                              >
                                归档
                              </button>
                            )}
                          </div>
                        </td>
                      </tr>
                    ))
                  )}
                </tbody>
              </table>
            </div>

            {articlesData && articlesData.total > 0 && (
              <div className="admin-ledger-pager">
                <span className="admin-sub-val">
                  共 {articlesData.total} 篇 · 第 {articlesData.page} / {articlesData.total_pages} 页
                </span>
                <div className="admin-pager-controls">
                  <button
                    type="button"
                    className="admin-pager-num"
                    disabled={page <= 1}
                    onClick={() => setPage((p) => Math.max(1, p - 1))}
                  >
                    上一页
                  </button>
                  <button
                    type="button"
                    className="admin-pager-num"
                    disabled={page >= articlesData.total_pages}
                    onClick={() => setPage((p) => Math.min(articlesData.total_pages, p + 1))}
                  >
                    下一页
                  </button>
                </div>
              </div>
            )}
          </div>
        )}

        {subTab === 'sources' && (
          <div className="admin-kb-panel">
            <div className="admin-kb-subbar">
              <button type="button" className="admin-btn admin-btn-primary" onClick={() => openSourceModal()}>
                新增信息源
              </button>
            </div>
            <div className="admin-table-wrap">
              <table className="admin-table">
                <thead>
                  <tr>
                    <th>名称 / 公众号</th>
                    <th>采集方式</th>
                    <th>收录 / 过滤</th>
                    <th>最近同步</th>
                    <th>状态</th>
                    <th>操作</th>
                  </tr>
                </thead>
                <tbody>
                  {sources.map((src) => (
                    <tr key={src.id}>
                      <td>
                        <strong>{src.name}</strong>
                        {src.wechat_name && src.wechat_name !== src.name && (
                          <div className="admin-sub-val">{src.wechat_name}</div>
                        )}
                      </td>
                      <td>
                        <span className="admin-badge admin-badge-gray">
                          {CHANNEL_LABELS[src.channel_type] || src.channel_type}
                        </span>
                      </td>
                      <td>
                        <span>{src.published_count}</span>
                        <span className="admin-sub-val"> / {src.filtered_count}</span>
                      </td>
                      <td className="admin-cell-wrap">
                        <div className="admin-sub-val">{fmtDateTime(src.last_synced_at)}</div>
                        {src.last_error && <div className="admin-kb-reject-line">{src.last_error}</div>}
                      </td>
                      <td>
                        <button
                          type="button"
                          className={`admin-btn admin-btn-xs ${src.enabled ? 'admin-btn-primary' : ''}`}
                          onClick={() => void handleToggleSource(src)}
                        >
                          {src.enabled ? '已启用' : '已停用'}
                        </button>
                      </td>
                      <td>
                        <div className="admin-row-actions">
                          {src.channel_type !== 'manual' && (
                            <button
                              type="button"
                              className="admin-link-btn"
                              disabled={syncing}
                              onClick={() => void handleTriggerSync(src.id)}
                            >
                              采集
                            </button>
                          )}
                          <button type="button" className="admin-link-btn" onClick={() => openSourceModal(src)}>
                            编辑
                          </button>
                          {src.id !== 'local_import' && (
                            <button
                              type="button"
                              className="admin-link-btn admin-kb-danger-link"
                              onClick={() => setDeleteSourceTarget(src)}
                            >
                              删除
                            </button>
                          )}
                        </div>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        )}

        {subTab === 'runs' && (
          <div className="admin-kb-panel">
            <div className="admin-table-wrap">
              <table className="admin-table">
                <thead>
                  <tr>
                    <th>开始时间</th>
                    <th>触发方式</th>
                    <th>状态</th>
                    <th>扫描 / 收录 / 过滤 / 去重</th>
                    <th>AI 调用</th>
                    <th>结果</th>
                  </tr>
                </thead>
                <tbody>
                  {runs.length === 0 ? (
                    <tr>
                      <td colSpan={6} className="admin-empty">
                        暂无采集记录
                      </td>
                    </tr>
                  ) : (
                    runs.map((r) => (
                      <tr key={r.id}>
                        <td className="admin-sub-val">{fmtDateTime(r.started_at)}</td>
                        <td>{TRIGGER_LABELS[r.trigger_mode] || r.trigger_mode}</td>
                        <td>
                          <span
                            className={`admin-badge ${
                              r.status === 'ok'
                                ? 'admin-badge-green'
                                : r.status === 'running'
                                  ? 'admin-badge-blue'
                                  : r.status === 'partial'
                                    ? 'admin-badge-amber'
                                    : 'admin-badge-gray'
                            }`}
                          >
                            {r.status}
                          </span>
                        </td>
                        <td>
                          {r.scanned} / <strong>{r.kept}</strong> / {r.filtered} / {r.duplicates}
                        </td>
                        <td>{r.llm_calls}</td>
                        <td className="admin-cell-wrap">{r.message || '—'}</td>
                      </tr>
                    ))
                  )}
                </tbody>
              </table>
            </div>
          </div>
        )}
      </div>

      {/* 文章阅读弹窗 */}
      <AdminModal
        open={readerOpen}
        title={activeArticle?.title || '文章详情'}
        subtitle={
          activeArticle
            ? `${activeArticle.source_name} · ${activeArticle.published_at || '—'} · ${activeArticle.word_count} 字`
            : undefined
        }
        width={800}
        onClose={() => setReaderOpen(false)}
        footer={
          activeArticle ? (
            <div className="admin-kb-modal-foot">
              <button
                type="button"
                className="admin-btn admin-btn-danger"
                onClick={() => setDeleteArticleTarget(activeArticle)}
              >
                删除
              </button>
              <div className="admin-kb-modal-foot-right">
                <button
                  type="button"
                  className="admin-btn"
                  disabled={reanalyzing}
                  onClick={() => void handleReanalyze()}
                >
                  {reanalyzing ? '解析中…' : '重新解析'}
                </button>
                {activeArticle.status !== 'published' ? (
                  <button
                    type="button"
                    className="admin-btn admin-btn-primary"
                    onClick={() => void patchArticle(activeArticle.id, { status: 'published' })}
                  >
                    恢复收录
                  </button>
                ) : (
                  <button
                    type="button"
                    className="admin-btn"
                    onClick={() => void patchArticle(activeArticle.id, { status: 'archived' })}
                  >
                    归档
                  </button>
                )}
              </div>
            </div>
          ) : undefined
        }
      >
        {activeArticle && (
          <div className="admin-modal-stack">
            <div className="admin-kb-reader-meta">
              <span className={`admin-badge ${CATEGORY_BADGE_CLASS[activeArticle.category] || 'admin-badge-gray'}`}>
                {activeArticle.category_label}
              </span>
              <span className="admin-badge admin-badge-gray">相关度 {Math.round(activeArticle.relevance_score)}</span>
              {activeArticle.provinces.map((p) => (
                <span key={p} className="admin-kb-chip is-prov">
                  {p}
                </span>
              ))}
              {activeArticle.tags.map((t) => (
                <span key={t} className="admin-kb-chip">
                  {t}
                </span>
              ))}
              {activeArticle.url && (
                <a
                  href={activeArticle.url}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="admin-link"
                >
                  查看原文
                </a>
              )}
            </div>

            {activeArticle.status === 'filtered' && activeArticle.filter_reason && (
              <div className="admin-error">{activeArticle.filter_reason}</div>
            )}

            {(activeArticle.summary || activeArticle.key_points.length > 0) && (
              <div className="admin-kb-summary-box">
                {activeArticle.summary && <p className="admin-kb-summary-text">{activeArticle.summary}</p>}
                {activeArticle.key_points.length > 0 && (
                  <ul className="admin-kb-keypoints">
                    {activeArticle.key_points.map((kp, i) => (
                      <li key={i}>{kp}</li>
                    ))}
                  </ul>
                )}
              </div>
            )}

            {activeArticle.structured &&
              (activeArticle.structured.metrics.length > 0 ||
                activeArticle.structured.policies.length > 0 ||
                activeArticle.structured.drivers.length > 0) && (
                <div className="admin-kb-struct-card">
                  {activeArticle.structured.metrics.length > 0 && (
                    <div className="admin-kb-struct-group">
                      <span className="admin-kb-struct-heading">电价与收益指标</span>
                      <ul className="admin-kb-struct-list">
                        {activeArticle.structured.metrics.map((m) => (
                          <li key={m.id} className="admin-kb-struct-item">
                            <span className="admin-kb-chip is-prov">{m.province}</span>
                            {m.period && <span className="admin-sub-val">{m.period}</span>}
                            <span>{m.metric_label}</span>
                            <span className="admin-kb-metric-val">
                              {m.value_text}
                              {m.unit && <span className="admin-kb-metric-unit">{m.unit}</span>}
                            </span>
                            <span className="admin-sub-val">{m.power_type}</span>
                          </li>
                        ))}
                      </ul>
                    </div>
                  )}

                  {activeArticle.structured.policies.length > 0 && (
                    <div className="admin-kb-struct-group">
                      <span className="admin-kb-struct-heading">政策规则变动</span>
                      <ul className="admin-kb-struct-list">
                        {activeArticle.structured.policies.map((p) => (
                          <li key={p.id} className="admin-kb-struct-item">
                            <span className="admin-kb-chip is-prov">{p.province}</span>
                            <span className="admin-badge admin-badge-amber">{p.rule_dim_label}</span>
                            {p.policy_name && <strong>{p.policy_name}</strong>}
                            <span>{p.change_summary}</span>
                          </li>
                        ))}
                      </ul>
                    </div>
                  )}

                  {activeArticle.structured.drivers.length > 0 && (
                    <div className="admin-kb-struct-group">
                      <span className="admin-kb-struct-heading">气象×电价归因</span>
                      <ul className="admin-kb-struct-list">
                        {activeArticle.structured.drivers.map((d) => (
                          <li key={d.id} className="admin-kb-struct-item">
                            <span className="admin-kb-chip is-prov">{d.province}</span>
                            {d.period && <span className="admin-sub-val">{d.period}</span>}
                            <strong>{d.meteo_factor}</strong>
                            <span className="admin-kb-struct-arrow">→</span>
                            <span>{d.market_mechanism}</span>
                          </li>
                        ))}
                      </ul>
                    </div>
                  )}
                </div>
              )}

            <div className="admin-kb-body-head">
              <span className="admin-field-label">正文内容</span>
              <button type="button" className="admin-btn admin-btn-xs" onClick={() => void copyContent(activeArticle)}>
                <IconCopy size={13} />
                {copiedId === activeArticle.id ? '已复制' : '复制正文'}
              </button>
            </div>
            <div className="admin-kb-reader-body">
              {readerLoading
                ? '加载正文中…'
                : formatReadableBody(activeArticle.content_md || activeArticle.content_text) || '暂无正文'}
            </div>

            <div className="admin-field">
              <span className="admin-field-label">内部批注</span>
              <div className="admin-kb-note-row">
                <textarea
                  className="admin-input admin-kb-textarea"
                  rows={2}
                  placeholder="记录团队研判或跟进事项…"
                  value={noteDraft}
                  onChange={(e) => setNoteDraft(e.target.value)}
                />
                <button
                  type="button"
                  className="admin-btn"
                  disabled={savingNote}
                  onClick={() => void handleSaveNote()}
                >
                  {savingNote ? '保存中…' : '保存批注'}
                </button>
              </div>
            </div>
          </div>
        )}
      </AdminModal>

      {/* 批量导入弹窗 */}
      <AdminModal
        open={importOpen}
        title="批量导入文章"
        width={600}
        onClose={() => (importing ? undefined : setImportOpen(false))}
        footer={
          <>
            <button type="button" className="admin-btn" disabled={importing} onClick={() => setImportOpen(false)}>
              关闭
            </button>
            <button
              type="button"
              className="admin-btn admin-btn-primary"
              disabled={importing}
              onClick={() => void handleRunImport()}
            >
              {importing ? '导入处理中…' : '开始导入'}
            </button>
          </>
        }
      >
        <div className="admin-modal-stack">
          <div className="admin-range" role="tablist">
            {(
              [
                ['files', '文件导入'],
                ['urls', '网址抓取'],
                ['manual', '手工录入'],
              ] as [ImportMode, string][]
            ).map(([m, label]) => (
              <button
                key={m}
                type="button"
                className={importMode === m ? 'active' : ''}
                onClick={() => {
                  setImportMode(m);
                  setImportResult('');
                  setImportWarnings([]);
                }}
              >
                {label}
              </button>
            ))}
          </div>

          <div className="admin-form-grid-2">
            <label className="admin-field">
              <span className="admin-field-label">归属信息源</span>
              <select
                className="admin-input admin-input-full"
                value={importSourceId}
                onChange={(e) => setImportSourceId(e.target.value)}
              >
                <option value="auto">自动匹配公众号</option>
                {sources.map((s) => (
                  <option key={s.id} value={s.id}>
                    {s.name}
                  </option>
                ))}
              </select>
            </label>
            {importMode !== 'manual' && (
              <div className="admin-field admin-kb-check-align">
                <label className="admin-check-label">
                  <input
                    type="checkbox"
                    checked={importBypass}
                    onChange={(e) => setImportBypass(e.target.checked)}
                  />
                  跳过过滤直接收录
                </label>
              </div>
            )}
          </div>

          {importMode === 'files' && (
            <div className="admin-field">
              <span className="admin-field-label">选择导出文件 (.zip / .md / .html / .json / .csv / .pdf)</span>
              <input
                ref={fileInputRef}
                type="file"
                multiple
                accept=".zip,.md,.markdown,.txt,.html,.htm,.json,.csv,.pdf"
                className="admin-kb-file-input"
                onChange={(e) => setSelectedFiles(Array.from(e.target.files || []))}
              />
              {selectedFiles.length > 0 && (
                <ul className="admin-kb-file-list">
                  {selectedFiles.map((f) => (
                    <li key={`${f.name}-${f.size}`}>
                      <span>{f.name}</span>
                      <span className="admin-sub-val">{fmtBytes(f.size)}</span>
                    </li>
                  ))}
                </ul>
              )}
            </div>
          )}

          {importMode === 'urls' && (
            <label className="admin-field">
              <span className="admin-field-label">文章网址（每行一条）</span>
              <textarea
                className="admin-input admin-kb-textarea"
                rows={6}
                placeholder="https://..."
                value={urlsText}
                onChange={(e) => setUrlsText(e.target.value)}
              />
            </label>
          )}

          {importMode === 'manual' && (
            <>
              <label className="admin-field">
                <span className="admin-field-label">文章标题</span>
                <input
                  type="text"
                  className="admin-input admin-input-full"
                  placeholder="输入标题…"
                  value={manualTitle}
                  onChange={(e) => setManualTitle(e.target.value)}
                />
              </label>
              <div className="admin-form-grid-2">
                <label className="admin-field">
                  <span className="admin-field-label">发布日期</span>
                  <input
                    type="date"
                    className="admin-input admin-input-full"
                    value={manualDate}
                    onChange={(e) => setManualDate(e.target.value)}
                  />
                </label>
                <label className="admin-field">
                  <span className="admin-field-label">原文链接（可选）</span>
                  <input
                    type="url"
                    className="admin-input admin-input-full"
                    placeholder="https://..."
                    value={manualUrl}
                    onChange={(e) => setManualUrl(e.target.value)}
                  />
                </label>
              </div>
              <label className="admin-field">
                <span className="admin-field-label">正文 (Markdown)</span>
                <textarea
                  className="admin-input admin-kb-textarea"
                  rows={8}
                  placeholder="粘贴文章正文…"
                  value={manualContent}
                  onChange={(e) => setManualContent(e.target.value)}
                />
              </label>
            </>
          )}

          {importResult && <div className="admin-notice">{importResult}</div>}
          {importWarnings.length > 0 && (
            <div className="admin-error">
              <div>{importWarnings.slice(0, 5).join('；')}</div>
            </div>
          )}
        </div>
      </AdminModal>

      {/* 信息源编辑弹窗 */}
      <AdminModal
        open={sourceModalOpen}
        title={editingSource ? '编辑信息源' : '新增信息源'}
        width={540}
        onClose={() => (savingSource ? undefined : setSourceModalOpen(false))}
        footer={
          <>
            <button type="button" className="admin-btn" disabled={savingSource} onClick={() => setSourceModalOpen(false)}>
              取消
            </button>
            <button
              type="button"
              className="admin-btn admin-btn-primary"
              disabled={savingSource}
              onClick={() => void handleSaveSource()}
            >
              {savingSource ? '保存中…' : '保存'}
            </button>
          </>
        }
      >
        <div className="admin-modal-stack">
          <div className="admin-form-grid-2">
            <label className="admin-field">
              <span className="admin-field-label">名称</span>
              <input
                type="text"
                className="admin-input admin-input-full"
                placeholder="如：大地量子"
                value={srcName}
                onChange={(e) => setSrcName(e.target.value)}
              />
            </label>
            <label className="admin-field">
              <span className="admin-field-label">公众号名称</span>
              <input
                type="text"
                className="admin-input admin-input-full"
                placeholder="如：大地量子"
                value={srcWechat}
                onChange={(e) => setSrcWechat(e.target.value)}
              />
            </label>
          </div>

          <div className="admin-form-grid-2">
            <label className="admin-field">
              <span className="admin-field-label">采集方式</span>
              <select
                className="admin-input admin-input-full"
                value={srcChannel}
                onChange={(e) => setSrcChannel(e.target.value as KnowledgeSource['channel_type'])}
              >
                {Object.entries(CHANNEL_LABELS).map(([k, v]) => (
                  <option key={k} value={k}>
                    {v}
                  </option>
                ))}
              </select>
            </label>
            <div className="admin-field admin-kb-check-align">
              <label className="admin-check-label">
                <input type="checkbox" checked={srcEnabled} onChange={(e) => setSrcEnabled(e.target.checked)} />
                参与每周自动采集
              </label>
            </div>
          </div>

          <label className="admin-field">
            <span className="admin-field-label">官网列表页（每行一个网址）</span>
            <textarea
              className="admin-input admin-kb-textarea"
              rows={2}
              placeholder="https://www.terraqt.com/"
              value={srcWebUrls}
              onChange={(e) => setSrcWebUrls(e.target.value)}
            />
          </label>

          <label className="admin-field">
            <span className="admin-field-label">检索关键词（每行一条）</span>
            <textarea
              className="admin-input admin-kb-textarea"
              rows={2}
              placeholder='"大地量子" 电力现货 OR 功率预测'
              value={srcQueries}
              onChange={(e) => setSrcQueries(e.target.value)}
            />
          </label>

          <div className="admin-form-grid-2">
            <label className="admin-field">
              <span className="admin-field-label">RSS 订阅地址（可选）</span>
              <input
                type="url"
                className="admin-input admin-input-full"
                placeholder="https://.../feed.xml"
                value={srcRssUrl}
                onChange={(e) => setSrcRssUrl(e.target.value)}
              />
            </label>
            <label className="admin-field">
              <span className="admin-field-label">微信读书 bookId（可选）</span>
              <input
                type="text"
                className="admin-input admin-input-full"
                placeholder="MP_WXS_..."
                value={srcWereadId}
                onChange={(e) => setSrcWereadId(e.target.value)}
              />
            </label>
          </div>
        </div>
      </AdminModal>

      {/* 筛选与定时设置弹窗 */}
      <AdminModal
        open={settingsOpen}
        title="筛选与周度定时"
        width={540}
        onClose={() => (savingSettings ? undefined : setSettingsOpen(false))}
        footer={
          <>
            <button type="button" className="admin-btn" disabled={savingSettings} onClick={() => setSettingsOpen(false)}>
              取消
            </button>
            <button
              type="button"
              className="admin-btn admin-btn-primary"
              disabled={savingSettings}
              onClick={() => void handleSaveSettings()}
            >
              {savingSettings ? '保存中…' : '保存配置'}
            </button>
          </>
        }
      >
        <div className="admin-modal-stack">
          <label className="admin-check-label">
            <input type="checkbox" checked={cfgEnabled} onChange={(e) => setCfgEnabled(e.target.checked)} />
            开启每周自动采集
          </label>

          <div className="admin-kb-schedule-row">
            <label className="admin-field">
              <span className="admin-field-label">星期</span>
              <select
                className="admin-input admin-input-full"
                value={cfgWeekday}
                onChange={(e) => setCfgWeekday(Number(e.target.value))}
              >
                {WEEKDAY_LABELS.map((w, idx) => (
                  <option key={w} value={idx}>
                    每{w}
                  </option>
                ))}
              </select>
            </label>
            <label className="admin-field">
              <span className="admin-field-label">小时 (北京时间)</span>
              <select
                className="admin-input admin-input-full"
                value={cfgHour}
                onChange={(e) => setCfgHour(Number(e.target.value))}
              >
                {Array.from({ length: 24 }, (_, h) => (
                  <option key={h} value={h}>
                    {String(h).padStart(2, '0')} 时
                  </option>
                ))}
              </select>
            </label>
            <label className="admin-field">
              <span className="admin-field-label">分钟</span>
              <select
                className="admin-input admin-input-full"
                value={cfgMinute}
                onChange={(e) => setCfgMinute(Number(e.target.value))}
              >
                {[0, 15, 30, 45].map((m) => (
                  <option key={m} value={m}>
                    {String(m).padStart(2, '0')} 分
                  </option>
                ))}
              </select>
            </label>
          </div>

          <div className="admin-kb-llm-row">
            <label className="admin-check-label">
              <input type="checkbox" checked={cfgLlm} onChange={(e) => setCfgLlm(e.target.checked)} />
              启用 AI 语义过滤与要点提炼
            </label>
            <span className={`admin-badge ${overview?.llm.configured ? 'admin-badge-green' : 'admin-badge-gray'}`}>
              {overview?.llm.configured ? overview.llm.model || '已配置模型' : '未配置模型'}
            </span>
          </div>

          <label className="admin-field">
            <span className="admin-field-label">自定义加分词</span>
            <input
              type="text"
              className="admin-input admin-input-full"
              placeholder="逗号分隔，如：四川现货, 竞价空间, 旷冥"
              value={cfgInclude}
              onChange={(e) => setCfgInclude(e.target.value)}
            />
          </label>

          <label className="admin-field">
            <span className="admin-field-label">自定义屏蔽词</span>
            <input
              type="text"
              className="admin-input admin-input-full"
              placeholder="逗号分隔，如：培训班, 招商, 周年庆"
              value={cfgExclude}
              onChange={(e) => setCfgExclude(e.target.value)}
            />
          </label>

          <div className="admin-field">
            <span className="admin-field-label">微信读书 Cookie（可选）</span>
            <div className="admin-kb-cookie-row">
              <input
                type="password"
                className="admin-input admin-input-full"
                placeholder={
                  overview?.schedule.weread_cookie_configured && !cfgClearCookie
                    ? '已配置，留空保持不变'
                    : '粘贴 Cookie'
                }
                value={cfgWereadCookie}
                onChange={(e) => {
                  setCfgWereadCookie(e.target.value);
                  setCfgClearCookie(false);
                }}
              />
              {overview?.schedule.weread_cookie_configured && !cfgClearCookie && (
                <button type="button" className="admin-btn" onClick={() => setCfgClearCookie(true)}>
                  清除
                </button>
              )}
            </div>
          </div>
        </div>
      </AdminModal>

      <AdminConfirmModal
        open={Boolean(deleteArticleTarget)}
        title="删除文章"
        description={`确认永久删除「${deleteArticleTarget?.title || ''}」？`}
        confirmLabel="删除"
        busy={deletingArticle}
        onConfirm={() => void handleConfirmDeleteArticle()}
        onClose={() => setDeleteArticleTarget(null)}
      />

      <AdminConfirmModal
        open={Boolean(deleteSourceTarget)}
        title="删除信息源"
        description={`确认删除信息源「${deleteSourceTarget?.name || ''}」？已收录文章将保留。`}
        confirmLabel="删除"
        busy={deletingSource}
        onConfirm={() => void handleConfirmDeleteSource()}
        onClose={() => setDeleteSourceTarget(null)}
      />
    </div>
  );
}

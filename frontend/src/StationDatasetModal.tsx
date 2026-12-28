import { useEffect, useMemo, useRef, useState } from 'react';
import CustomSelect from './CustomSelect';
import { fetchJson } from './net';
import './station-dataset-modal.css';

export type DatasetScopeId = 'all' | 'centralized' | 'distributed_projects' | 'distributed_counties';
export type DatasetFormatId = 'csv' | 'geojson' | 'json' | 'jsonl';

type FormatOption = {
  id: DatasetFormatId;
  label: string;
  ext: string;
  badge: string;
  description: string;
};

type DatasetOption = {
  id: DatasetScopeId;
  name: string;
  subtitle: string;
  recommended: boolean;
  record_count: number;
  files: string[];
  supports_province_filter: boolean;
  supports_type_filter: boolean;
};

type SourceSummary = {
  source: string;
  label: string;
  count: number;
};

type DatasetMetaPayload = {
  version: string;
  generated_at: string;
  latest_sync_at: string;
  crs: string;
  license_summary: string;
  daily_download_limit: number;
  includes_readme: boolean;
  provinces: string[];
  formats: FormatOption[];
  datasets: DatasetOption[];
  summary: {
    centralized_count: number;
    centralized_gw: number;
    wind_count: number;
    wind_gw: number;
    offshore_wind_count: number;
    solar_count: number;
    solar_gw: number;
    distributed_projects_count: number;
    distributed_projects_gw: number;
    distributed_projects_counties: number;
    distributed_province_count: number;
    distributed_county_count: number;
    distributed_total_gw: number;
    distributed_household_gw: number;
    distributed_commercial_gw: number;
    distributed_period: string;
    measured_county_count: number;
    calibrated_county_count: number;
    warning_county_count: number;
    pilot_county_count: number;
    province_count: number;
    sources: SourceSummary[];
  };
};

let metaCache: DatasetMetaPayload | null = null;

function parseDownloadFilename(contentDisposition: string | null, fallback: string): string {
  if (!contentDisposition) return fallback;
  const utf8Match = contentDisposition.match(/filename\*=UTF-8''([^;]+)/i);
  if (utf8Match?.[1]) {
    try {
      return decodeURIComponent(utf8Match[1].trim().replace(/^"|"$/g, ''));
    } catch {
      /* ignore */
    }
  }
  const plainMatch = contentDisposition.match(/filename="?([^";]+)"?/i);
  if (plainMatch?.[1]) return plainMatch[1].trim();
  return fallback;
}

function fmtNum(n: number | undefined | null): string {
  if (n == null || Number.isNaN(n)) return '—';
  return n.toLocaleString('zh-CN');
}

export default function StationDatasetModal({
  open,
  onClose,
  email,
  onRequireLogin,
  onAuthExpired,
  initialDataset = 'all',
  initialProvince = '',
  initialType = '',
}: {
  open: boolean;
  onClose: () => void;
  email?: string | null;
  onRequireLogin?: () => void;
  onAuthExpired?: () => void;
  initialDataset?: DatasetScopeId;
  initialProvince?: string;
  initialType?: '' | 'wind' | 'solar';
}) {
  const [meta, setMeta] = useState<DatasetMetaPayload | null>(() => metaCache);
  const [loadingMeta, setLoadingMeta] = useState(false);
  const [metaError, setMetaError] = useState('');

  const [dataset, setDataset] = useState<DatasetScopeId>(initialDataset);
  const [format, setFormat] = useState<DatasetFormatId>('csv');
  const [province, setProvince] = useState<string>(initialProvince);
  const [stationType, setStationType] = useState<'' | 'wind' | 'solar'>(initialType);

  const [showReadme, setShowReadme] = useState(false);
  const [readmeText, setReadmeText] = useState('');
  const [readmeLoading, setReadmeLoading] = useState(false);
  const [readmeError, setReadmeError] = useState('');

  const [downloading, setDownloading] = useState(false);
  const [downloadError, setDownloadError] = useState('');
  const [downloadSuccess, setDownloadSuccess] = useState('');
  const [justUnlocked, setJustUnlocked] = useState(false);

  const prevEmailRef = useRef<string | null | undefined>(email);

  // 打开弹窗时同步初始筛选并重置瞬时提示
  useEffect(() => {
    if (!open) return;
    setDataset(initialDataset);
    setProvince(initialProvince);
    setStationType(initialType);
    setDownloadError('');
    setDownloadSuccess('');
    setJustUnlocked(false);
  }, [open, initialDataset, initialProvince, initialType]);

  // 检测用户在弹窗打开期间刚完成登录，给出清晰解锁反馈
  useEffect(() => {
    if (open && !prevEmailRef.current && email) {
      setJustUnlocked(true);
      setDownloadError('');
    }
    prevEmailRef.current = email;
  }, [open, email]);

  // ESC 关闭（若登录弹窗正浮在上方，交由登录弹窗优先响应）
  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape' && !document.querySelector('.auth-modal-backdrop')) {
        onClose();
      }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [open, onClose]);

  // 加载数据集实时统计与元数据
  useEffect(() => {
    if (!open) return;
    const abort = new AbortController();
    if (!metaCache) setLoadingMeta(true);
    setMetaError('');
    fetchJson<DatasetMetaPayload>('/api/stations/dataset/meta', {
      signal: abort.signal,
      timeout: 20000,
      retries: 1,
    })
      .then((res) => {
        if (abort.signal.aborted || !res) return;
        metaCache = res;
        setMeta(res);
      })
      .catch((err) => {
        if (!abort.signal.aborted) {
          setMetaError(err instanceof Error ? err.message : '数据集概况加载失败');
        }
      })
      .finally(() => {
        if (!abort.signal.aborted) setLoadingMeta(false);
      });
    return () => abort.abort();
  }, [open]);

  // 按需加载与当前筛选一致的 README.md 预览
  useEffect(() => {
    if (!open || !showReadme) return;
    const abort = new AbortController();
    setReadmeLoading(true);
    setReadmeError('');
    const params = new URLSearchParams({ dataset, format });
    if (province) params.set('province', province);
    if (dataset === 'centralized' && stationType) params.set('type', stationType);
    fetch(`/api/stations/dataset/readme?${params.toString()}`, { signal: abort.signal })
      .then(async (resp) => {
        if (!resp.ok) throw new Error(`README 读取失败（HTTP ${resp.status}）`);
        return resp.text();
      })
      .then((txt) => {
        if (!abort.signal.aborted) setReadmeText(txt);
      })
      .catch((err) => {
        if (!abort.signal.aborted) {
          setReadmeError(err instanceof Error ? err.message : 'README 预览加载失败');
        }
      })
      .finally(() => {
        if (!abort.signal.aborted) setReadmeLoading(false);
      });
    return () => abort.abort();
  }, [open, showReadme, dataset, format, province, stationType]);

  const activeDatasetOption = useMemo(
    () => meta?.datasets.find((d) => d.id === dataset),
    [meta, dataset],
  );
  const activeFormatOption = useMemo(
    () => meta?.formats.find((f) => f.id === format),
    [meta, format],
  );

  const bundleFiles = useMemo(() => {
    const ext = activeFormatOption?.ext ?? format;
    const baseFiles = activeDatasetOption?.files ?? [
      'centralized_stations',
      'distributed_pv_projects',
      'distributed_pv_counties',
      'distributed_pv_provinces',
    ];
    return [...baseFiles.map((name) => `${name}.${ext}`), 'README.md', 'metadata.json'];
  }, [activeDatasetOption, activeFormatOption, format]);

  const readmeDownloadHref = useMemo(() => {
    const params = new URLSearchParams({ dataset, format, download: 'true' });
    if (province) params.set('province', province);
    if (dataset === 'centralized' && stationType) params.set('type', stationType);
    return `/api/stations/dataset/readme?${params.toString()}`;
  }, [dataset, format, province, stationType]);

  const provinceOptions = useMemo(
    () => [
      { value: '', label: '全国全部省份' },
      ...(meta?.provinces ?? []).map((p) => ({ value: p, label: p })),
    ],
    [meta],
  );

  if (!open) return null;

  const isLoggedIn = Boolean(email);
  const summary = meta?.summary;

  const handleDownload = async () => {
    if (!isLoggedIn) {
      onRequireLogin?.();
      return;
    }
    setDownloading(true);
    setDownloadError('');
    setDownloadSuccess('');
    setJustUnlocked(false);

    const params = new URLSearchParams({ dataset, format });
    if (province) params.set('province', province);
    if (dataset === 'centralized' && stationType) params.set('type', stationType);

    const controller = new AbortController();
    const timer = window.setTimeout(() => controller.abort(), 90000);
    try {
      const resp = await fetch(`/api/stations/dataset/download?${params.toString()}`, {
        method: 'GET',
        credentials: 'include',
        signal: controller.signal,
      });
      if (!resp.ok) {
        const errBody = await resp.json().catch(() => ({}));
        const msg =
          (typeof errBody?.detail === 'string' && errBody.detail) ||
          (resp.status === 401
            ? '登录状态已失效，请重新登录后下载全量数据集'
            : `下载失败（HTTP ${resp.status}）`);
        if (resp.status === 401) {
          onAuthExpired?.();
          onRequireLogin?.();
        }
        throw new Error(msg);
      }

      const blob = await resp.blob();
      const fallbackName = `qingchuan-renewable-stations-${dataset}-${format}-${meta?.version || 'latest'}.zip`;
      const filename = parseDownloadFilename(resp.headers.get('content-disposition'), fallbackName);
      const rowsHeader = resp.headers.get('x-dataset-rows');

      const blobUrl = URL.createObjectURL(blob);
      const link = document.createElement('a');
      link.href = blobUrl;
      link.download = filename;
      document.body.appendChild(link);
      link.click();
      link.remove();
      window.setTimeout(() => URL.revokeObjectURL(blobUrl), 15000);

      const rowsNote = rowsHeader ? `共 ${Number(rowsHeader).toLocaleString('zh-CN')} 条记录，` : '';
      setDownloadSuccess(`已开始下载 ${filename}（${rowsNote}内含数据文件 + README.md + metadata.json）`);
    } catch (err) {
      if ((err as DOMException)?.name === 'AbortError') {
        setDownloadError('打包下载超时，请稍后重试或按省份拆分下载');
      } else {
        setDownloadError(err instanceof Error ? err.message : '下载请求失败，请检查网络后重试');
      }
    } finally {
      window.clearTimeout(timer);
      setDownloading(false);
    }
  };

  return (
    <div
      className="sdm-backdrop"
      role="dialog"
      aria-modal="true"
      aria-labelledby="station-dataset-modal-title"
      onPointerDown={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <div className="sdm-panel">
        <header className="sdm-head">
          <div className="sdm-head-main">
            <div className="sdm-eyebrow-row">
              <span className="sdm-eyebrow">OPEN RENEWABLE DATASET</span>
              {meta?.version && <span className="sdm-version">快照 {meta.version}</span>}
              <span className="sdm-crs">{meta?.crs || 'WGS-84 (EPSG:4326)'}</span>
            </div>
            <h2 id="station-dataset-modal-title">新能源场站数据集下载</h2>
            <p className="sdm-subtitle">
              多源清洗、跨源去重并统一纠偏至 WGS-84 的全国风光场站与分布式光伏台账；每次下载自动打包附带{' '}
              <code>README.md</code> 说明文档。
            </p>
          </div>
          <button type="button" className="sdm-close" aria-label="关闭数据集下载弹窗" onClick={onClose}>
            ×
          </button>
        </header>

        <div className="sdm-body">
          {loadingMeta && !meta && (
            <div className="sdm-loading" aria-busy="true">
              <span />
              正在汇总当前全库场站数量、装机容量与分布式台账统计…
            </div>
          )}

          {metaError && !meta && (
            <div className="sdm-alert sdm-alert-error" role="alert">
              {metaError}
            </div>
          )}

          {summary && (
            <section className="sdm-section" aria-label="数据基本情况">
              <div className="sdm-section-head">
                <h3>数据基本情况</h3>
                <span className="sdm-section-note">
                  严格剔除自建测试站与示范站 · 集中式与分布式独立分表防重算
                </span>
              </div>

              <div className="sdm-kpis">
                <div className="sdm-kpi">
                  <span className="sdm-kpi-label">集中式风电 / 光伏场站</span>
                  <strong className="sdm-kpi-val">
                    {fmtNum(summary.centralized_count)} <small>座</small>
                  </strong>
                  <span className="sdm-kpi-sub">
                    总装机 <b>{summary.centralized_gw.toFixed(1)} GW</b> · 风电 {fmtNum(summary.wind_count)} / 光伏{' '}
                    {fmtNum(summary.solar_count)}
                    {summary.offshore_wind_count > 0 ? `（含海上风电 ${summary.offshore_wind_count} 座）` : ''}
                  </span>
                </div>

                <div className="sdm-kpi">
                  <span className="sdm-kpi-label">分布式有名精确坐标项目</span>
                  <strong className="sdm-kpi-val">
                    {fmtNum(summary.distributed_projects_count)} <small>座</small>
                  </strong>
                  <span className="sdm-kpi-sub">
                    总装机 <b>{summary.distributed_projects_gw.toFixed(2)} GW</b> · 覆盖{' '}
                    {fmtNum(summary.distributed_projects_counties)} 个区县
                  </span>
                </div>

                <div className="sdm-kpi">
                  <span className="sdm-kpi-label">全国县级分布式与承载力台账</span>
                  <strong className="sdm-kpi-val">
                    {fmtNum(summary.distributed_county_count)} <small>县</small>
                  </strong>
                  <span className="sdm-kpi-sub">
                    {summary.distributed_province_count} 省 <b>{summary.distributed_total_gw.toFixed(1)} GW</b>（
                    {summary.distributed_period} 官方口径 · 实测/校准{' '}
                    {summary.measured_county_count + summary.calibrated_county_count} 县）
                  </span>
                </div>
              </div>

              <div className="sdm-facts">
                <div className="sdm-fact-row">
                  <span>主要信源</span>
                  <div className="sdm-source-chips">
                    {summary.sources.slice(0, 6).map((item) => (
                      <span key={item.source} className="sdm-source-chip">
                        {item.label} <b>{fmtNum(item.count)}</b>
                      </span>
                    ))}
                  </div>
                </div>
                <div className="sdm-fact-row">
                  <span>质量字段</span>
                  <p>
                    完整保留 <code>coord_precision</code>（厂区/POI/乡镇/县级坐标精度分级）、
                    <code>data_source</code>（官方实测/承载力校准/降尺度口径）、<code>grid_warning</code>
                    （红黄绿承载力预警）与 <code>source_url</code>（原始公告溯源）。
                  </p>
                </div>
              </div>
            </section>
          )}

          <section className="sdm-section" aria-label="选择下载内容">
            <div className="sdm-section-head">
              <h3>1. 选择数据内容</h3>
              <span className="sdm-section-note">默认打包全套三类台账，也可按需单选或按省份筛选</span>
            </div>

            <div className="sdm-dataset-grid" role="radiogroup" aria-label="数据集范围">
              {(meta?.datasets ?? []).map((item) => {
                const active = dataset === item.id;
                return (
                  <button
                    key={item.id}
                    type="button"
                    role="radio"
                    aria-checked={active}
                    className={`sdm-choice-card ${active ? 'active' : ''}`}
                    onClick={() => {
                      setDataset(item.id);
                      if (item.id !== 'centralized') setStationType('');
                      setDownloadSuccess('');
                      setDownloadError('');
                    }}
                  >
                    <div className="sdm-choice-top">
                      <strong>{item.name}</strong>
                      {item.recommended && <span className="sdm-tag-brand">推荐</span>}
                    </div>
                    <p>{item.subtitle}</p>
                    <span className="sdm-choice-meta">{fmtNum(item.record_count)} 条全量记录</span>
                  </button>
                );
              })}
            </div>

            <div className="sdm-filter-row">
              <label className="sdm-filter-field">
                <span>省份范围（可选）</span>
                <CustomSelect
                  size="sm"
                  searchable
                  searchPlaceholder="搜索省份…"
                  highlightActive
                  ariaLabel="选择导出省份"
                  value={province}
                  onChange={(val) => {
                    setProvince(val);
                    setDownloadSuccess('');
                  }}
                  options={provinceOptions}
                />
              </label>

              {dataset === 'centralized' && (
                <label className="sdm-filter-field">
                  <span>电源类型（可选）</span>
                  <CustomSelect
                    size="sm"
                    highlightActive
                    ariaLabel="选择集中式场站类型"
                    value={stationType}
                    onChange={(val) => {
                      setStationType(val as '' | 'wind' | 'solar');
                      setDownloadSuccess('');
                    }}
                    options={[
                      { value: '', label: '全部（风电 + 光伏）' },
                      { value: 'wind', label: '仅风电场站' },
                      { value: 'solar', label: '仅光伏场站' },
                    ]}
                  />
                </label>
              )}
            </div>
          </section>

          <section className="sdm-section" aria-label="选择下载格式">
            <div className="sdm-section-head">
              <h3>2. 选择下载格式</h3>
              <span className="sdm-section-note">所有格式均按 ZIP 打包，确保数据文件与 README.md 一并保存</span>
            </div>

            <div className="sdm-format-grid" role="radiogroup" aria-label="下载格式">
              {(meta?.formats ?? []).map((fmt) => {
                const active = format === fmt.id;
                return (
                  <button
                    key={fmt.id}
                    type="button"
                    role="radio"
                    aria-checked={active}
                    className={`sdm-format-card ${active ? 'active' : ''}`}
                    onClick={() => {
                      setFormat(fmt.id);
                      setDownloadSuccess('');
                      setDownloadError('');
                    }}
                  >
                    <div className="sdm-format-top">
                      <strong>{fmt.label}</strong>
                      <span className="sdm-format-badge">{fmt.badge}</span>
                    </div>
                    <p>{fmt.description}</p>
                  </button>
                );
              })}
            </div>
          </section>

          <section className="sdm-section sdm-readme-card" aria-label="压缩包清单与 README 说明">
            <div className="sdm-readme-head">
              <div>
                <h3>随包附带文件清单（含 README.md）</h3>
                <p>
                  压缩包内置字段字典、坐标系与口径说明、Excel / Python / QGIS 打开示例及上游信源署名，方便后续查阅。
                </p>
              </div>
              <div className="sdm-readme-actions">
                <button
                  type="button"
                  className="sdm-ghost-btn"
                  onClick={() => setShowReadme((v) => !v)}
                >
                  {showReadme ? '收起 README 预览' : '预览 README.md'}
                </button>
                <a className="sdm-ghost-btn" href={readmeDownloadHref} download="README.md">
                  单独下载 README
                </a>
              </div>
            </div>

            <div className="sdm-file-pills">
              {bundleFiles.map((fname) => {
                const isDoc = fname === 'README.md' || fname === 'metadata.json';
                return (
                  <span key={fname} className={`sdm-file-pill ${isDoc ? 'is-doc' : ''}`}>
                    {fname}
                  </span>
                );
              })}
            </div>

            {showReadme && (
              <div className="sdm-readme-preview">
                {readmeLoading ? (
                  <div className="sdm-readme-status">正在生成当前配置对应的 README.md 预览…</div>
                ) : readmeError ? (
                  <div className="sdm-readme-status is-error">{readmeError}</div>
                ) : (
                  <pre>{readmeText}</pre>
                )}
              </div>
            )}
          </section>

          {justUnlocked && isLoggedIn && (
            <div className="sdm-alert sdm-alert-success" role="status">
              账号登录成功，已解锁全量数据集免费下载，点击右下角按钮即可开始下载。
            </div>
          )}

          {downloadSuccess && (
            <div className="sdm-alert sdm-alert-success" role="status">
              {downloadSuccess}
            </div>
          )}

          {downloadError && (
            <div className="sdm-alert sdm-alert-error" role="alert">
              {downloadError}
            </div>
          )}
        </div>

        <footer className="sdm-foot">
          <div className="sdm-foot-status">
            {isLoggedIn ? (
              <>
                <i className="sdm-dot is-ok" aria-hidden="true" />
                <span>
                  已登录 <b>{email}</b> · 免费下载全量（含 README.md，每日上限 {meta?.daily_download_limit ?? 30} 次）
                </span>
              </>
            ) : (
              <>
                <i className="sdm-dot is-lock" aria-hidden="true" />
                <span>登录账号即可免费下载全量数据集（免审核、即时生效，未登录可先预览/下载 README）</span>
              </>
            )}
          </div>
          <div className="sdm-foot-actions">
            <button type="button" className="sdm-btn-secondary" onClick={onClose}>
              取消
            </button>
            <button
              type="button"
              className="sdm-btn-primary"
              disabled={downloading || (loadingMeta && !meta)}
              onClick={() => void handleDownload()}
            >
              {downloading
                ? '正在打包下载…'
                : isLoggedIn
                  ? `下载全量 ${format.toUpperCase()} 包 (.zip)`
                  : '登录 / 注册后下载全量'}
            </button>
          </div>
        </footer>
      </div>
    </div>
  );
}

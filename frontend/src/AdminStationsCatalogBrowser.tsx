import { useCallback, useEffect, useState } from 'react';
import CustomSelect from './CustomSelect';
import { fetchJson } from './net';

type LedgerTab = 'centralized' | 'dpv_projects' | 'dpv_counties';

type CentralizedRow = {
  id: string;
  name: string;
  short_name: string;
  type: 'wind' | 'solar';
  capacity_mw: number;
  latitude: number | null;
  longitude: number | null;
  province: string;
  city: string;
  district: string;
  owner_name: string;
  status: string;
  source: string;
  source_url: string;
  source_title: string;
  coord_precision: string;
  updated_at: string;
};

type CentralizedResp = {
  total: number;
  page: number;
  page_size: number;
  total_pages: number;
  summary: {
    total_mw: number;
    total_gw: number;
    wind_count: number;
    solar_count: number;
    synced_count: number;
  };
  provinces: string[];
  sources: string[];
  items: CentralizedRow[];
};

type DpvProjectRow = {
  id: string;
  name: string;
  capacity_mw: number;
  latitude: number;
  longitude: number;
  adcode: string;
  province: string;
  city: string;
  county: string;
  category: string;
  coord_precision: string;
  owner_name: string;
  source: string;
  source_url: string;
  source_title: string;
  updated_at: string;
};

type DpvProjectsResp = {
  total: number;
  page: number;
  page_size: number;
  total_pages: number;
  summary: {
    total_mw: number;
    covered_counties: number;
  };
  provinces: string[];
  sources: string[];
  items: DpvProjectRow[];
};

type DpvCountyRow = {
  adcode: string;
  province: string;
  city: string;
  county: string;
  latitude: number;
  longitude: number;
  distributed_mw: number;
  household_mw: number;
  commercial_mw: number;
  is_pilot: boolean;
  rooftop_area_km2?: number | null;
  named_project_count: number;
  named_project_mw: number;
  residual_mw: number;
  grid_warning: string;
  open_capacity_mw: number | null;
  data_source: string;
  source_title?: string;
  source_url?: string;
  period?: string;
};

type DpvCountiesResp = {
  total: number;
  page: number;
  page_size: number;
  total_pages: number;
  summary: {
    total_mw: number;
    total_gw: number;
    household_mw: number;
    commercial_mw: number;
    measured_count: number;
    calibrated_count: number;
    downscaled_count: number;
    named_project_count: number;
    named_project_mw: number;
  };
  provinces: string[];
  items: DpvCountyRow[];
};

const SOURCE_LABELS: Record<string, string> = {
  gem: 'GEM 基座',
  wri: 'WRI 基座',
  gem_distributed: 'GEM 分布式核验',
  nea_jdlk: '建档立卡名录',
  wind_tavily: '全网风电并网直采',
  nea_license: '能源局许可',
  nea_backfill: '历史许可回溯',
  news_grid: '并网快讯',
  osm: 'OSM 增量',
  manual_llm: 'AI 公告解析',
  custom: '人工录入',
};

const CATEGORY_LABELS: Record<string, string> = {
  rooftop: '屋顶分布式',
  industrial_park: '工业园区',
  commercial: '工商业分布式',
  household_cluster: '整村/户用集群',
};

const PRECISION_LABELS: Record<string, string> = {
  exact_plant: '厂区坐标',
  manual_verified: '核验坐标',
  baidu_poi: '百度 POI',
  baidu_town: '乡镇级',
  baidu_county: '区县级',
  county_adcode: '国标县级',
  unknown: '基座坐标',
};

const DATA_SOURCE_META: Record<string, { label: string; cls: string }> = {
  official_measured: { label: '官方实测', cls: 'admin-badge-green' },
  grid_warning_calibrated: { label: '承载力校准', cls: 'admin-badge-blue' },
  nea_provincial_downscaled: { label: '屋顶/试点精算', cls: 'admin-badge-gray' },
};

const WARNING_META: Record<string, { label: string; cls: string }> = {
  red: { label: '红区受限', cls: 'admin-badge-red' },
  yellow: { label: '黄区预警', cls: 'admin-badge-amber' },
  green: { label: '绿区充裕', cls: 'admin-badge-green' },
};

function fmtMw(mw: number | null | undefined, digits = 1): string {
  if (mw == null || Number.isNaN(mw)) return '—';
  return mw.toFixed(digits);
}

export default function AdminStationsCatalogBrowser({
  centralizedTotal,
  dpvProjectsTotal,
  dpvCountiesTotal,
  refreshNonce = 0,
}: {
  centralizedTotal?: number;
  dpvProjectsTotal?: number;
  dpvCountiesTotal?: number;
  refreshNonce?: number;
}) {
  const [tab, setTab] = useState<LedgerTab>('centralized');
  const [pageSize, setPageSize] = useState<number>(25);

  // 集中式风光场站筛选状态
  const [cQuery, setCQuery] = useState('');
  const [cQueryDebounced, setCQueryDebounced] = useState('');
  const [cType, setCType] = useState('');
  const [cProvince, setCProvince] = useState('');
  const [cSource, setCSource] = useState('');
  const [cSort, setCSort] = useState('capacity_desc');
  const [cPage, setCPage] = useState(1);
  const [cData, setCData] = useState<CentralizedResp | null>(null);
  const [cLoading, setCLoading] = useState(false);

  // 分布式有名场站筛选状态
  const [pQuery, setPQuery] = useState('');
  const [pQueryDebounced, setPQueryDebounced] = useState('');
  const [pProvince, setPProvince] = useState('');
  const [pAdcode, setPAdcode] = useState('');
  const [pAdcodeLabel, setPAdcodeLabel] = useState('');
  const [pCategory, setPCategory] = useState('');
  const [pSource, setPSource] = useState('');
  const [pSort, setPSort] = useState('capacity_desc');
  const [pPage, setPPage] = useState(1);
  const [pData, setPData] = useState<DpvProjectsResp | null>(null);
  const [pLoading, setPLoading] = useState(false);

  // 分布式县域分配筛选状态
  const [ctQuery, setCtQuery] = useState('');
  const [ctQueryDebounced, setCtQueryDebounced] = useState('');
  const [ctProvince, setCtProvince] = useState('');
  const [ctDataSource, setCtDataSource] = useState('');
  const [ctWarning, setCtWarning] = useState('');
  const [ctPilotOnly, setCtPilotOnly] = useState(false);
  const [ctHasNamed, setCtHasNamed] = useState(false);
  const [ctSort, setCtSort] = useState('distributed_desc');
  const [ctPage, setCtPage] = useState(1);
  const [ctData, setCtData] = useState<DpvCountiesResp | null>(null);
  const [ctLoading, setCtLoading] = useState(false);

  const [errMsg, setErrMsg] = useState('');

  useEffect(() => {
    const t = window.setTimeout(() => {
      setCQueryDebounced(cQuery.trim());
      setCPage(1);
    }, 260);
    return () => window.clearTimeout(t);
  }, [cQuery]);

  useEffect(() => {
    const t = window.setTimeout(() => {
      setPQueryDebounced(pQuery.trim());
      setPPage(1);
    }, 260);
    return () => window.clearTimeout(t);
  }, [pQuery]);

  useEffect(() => {
    const t = window.setTimeout(() => {
      setCtQueryDebounced(ctQuery.trim());
      setCtPage(1);
    }, 260);
    return () => window.clearTimeout(t);
  }, [ctQuery]);

  // 加载集中式风光列表
  useEffect(() => {
    if (tab !== 'centralized') return;
    const abort = new AbortController();
    setCLoading(true);
    setErrMsg('');
    const params = new URLSearchParams({
      page: String(cPage),
      page_size: String(pageSize),
      sort: cSort,
    });
    if (cQueryDebounced) params.set('q', cQueryDebounced);
    if (cType) params.set('type', cType);
    if (cProvince) params.set('province', cProvince);
    if (cSource) params.set('source', cSource);
    fetchJson<CentralizedResp>(`/api/admin/stations/catalog?${params.toString()}`, {
      cache: 'no-store',
      signal: abort.signal,
    })
      .then((res) => {
        if (!abort.signal.aborted) setCData(res);
      })
      .catch((e) => {
        if (!abort.signal.aborted) setErrMsg(e instanceof Error ? e.message : '加载集中式场站列表失败');
      })
      .finally(() => {
        if (!abort.signal.aborted) setCLoading(false);
      });
    return () => abort.abort();
  }, [tab, cPage, pageSize, cSort, cQueryDebounced, cType, cProvince, cSource, refreshNonce]);

  // 加载分布式有名场站列表
  useEffect(() => {
    if (tab !== 'dpv_projects') return;
    const abort = new AbortController();
    setPLoading(true);
    setErrMsg('');
    const params = new URLSearchParams({
      page: String(pPage),
      page_size: String(pageSize),
      sort: pSort,
    });
    if (pQueryDebounced) params.set('q', pQueryDebounced);
    if (pProvince) params.set('province', pProvince);
    if (pAdcode) params.set('adcode', pAdcode);
    if (pCategory) params.set('category', pCategory);
    if (pSource) params.set('source', pSource);
    fetchJson<DpvProjectsResp>(`/api/admin/stations/distributed-projects?${params.toString()}`, {
      cache: 'no-store',
      signal: abort.signal,
    })
      .then((res) => {
        if (!abort.signal.aborted) setPData(res);
      })
      .catch((e) => {
        if (!abort.signal.aborted) setErrMsg(e instanceof Error ? e.message : '加载分布式有名场站失败');
      })
      .finally(() => {
        if (!abort.signal.aborted) setPLoading(false);
      });
    return () => abort.abort();
  }, [tab, pPage, pageSize, pSort, pQueryDebounced, pProvince, pAdcode, pCategory, pSource, refreshNonce]);

  // 加载分布式县域分配列表
  useEffect(() => {
    if (tab !== 'dpv_counties') return;
    const abort = new AbortController();
    setCtLoading(true);
    setErrMsg('');
    const params = new URLSearchParams({
      page: String(ctPage),
      page_size: String(pageSize),
      sort: ctSort,
    });
    if (ctQueryDebounced) params.set('q', ctQueryDebounced);
    if (ctProvince) params.set('province', ctProvince);
    if (ctDataSource) params.set('data_source', ctDataSource);
    if (ctWarning) params.set('grid_warning', ctWarning);
    if (ctPilotOnly) params.set('pilot_only', 'true');
    if (ctHasNamed) params.set('has_named', 'true');
    fetchJson<DpvCountiesResp>(`/api/admin/stations/distributed-counties?${params.toString()}`, {
      cache: 'no-store',
      signal: abort.signal,
    })
      .then((res) => {
        if (!abort.signal.aborted) setCtData(res);
      })
      .catch((e) => {
        if (!abort.signal.aborted) setErrMsg(e instanceof Error ? e.message : '加载县域分布式分配失败');
      })
      .finally(() => {
        if (!abort.signal.aborted) setCtLoading(false);
      });
    return () => abort.abort();
  }, [tab, ctPage, pageSize, ctSort, ctQueryDebounced, ctProvince, ctDataSource, ctWarning, ctPilotOnly, ctHasNamed, refreshNonce]);

  const openStationForecast = useCallback((stationId: string) => {
    try {
      sessionStorage.setItem('qc_jump_station_id', stationId);
    } catch {
      /* ignore */
    }
    window.location.hash = '#station';
  }, []);

  const jumpCountyToProjects = useCallback((county: DpvCountyRow) => {
    setPProvince(county.province);
    setPAdcode(county.adcode);
    setPAdcodeLabel(`${county.province} · ${county.county} (${county.adcode})`);
    setPQuery('');
    setPQueryDebounced('');
    setPCategory('');
    setPSource('');
    setPPage(1);
    setTab('dpv_projects');
  }, []);

  const curPage = tab === 'centralized' ? cPage : tab === 'dpv_projects' ? pPage : ctPage;
  const curTotalPages =
    tab === 'centralized'
      ? cData?.total_pages ?? 1
      : tab === 'dpv_projects'
        ? pData?.total_pages ?? 1
        : ctData?.total_pages ?? 1;
  const curTotal =
    tab === 'centralized'
      ? cData?.total ?? 0
      : tab === 'dpv_projects'
        ? pData?.total ?? 0
        : ctData?.total ?? 0;

  const setCurPage = (next: number) => {
    const clamped = Math.max(1, Math.min(next, curTotalPages));
    if (tab === 'centralized') setCPage(clamped);
    else if (tab === 'dpv_projects') setPPage(clamped);
    else setCtPage(clamped);
  };

  return (
    <div className="admin-card">
      <div className="admin-card-head">
        <div>
          <h2 className="admin-card-title">全量新能源场站与分布式台账检索</h2>
          <div className="admin-sub-val" style={{ marginTop: 2 }}>
            支持实时浏览、多维筛选与搜索集中式风光场站、独立分布式有名场站及全国 2,846 县域分配明细
          </div>
        </div>
        <div className="admin-metric-pills" role="tablist" aria-label="台账类型切换">
          <button
            type="button"
            role="tab"
            aria-selected={tab === 'centralized'}
            className={`admin-metric-pill ${tab === 'centralized' ? 'active' : ''}`}
            onClick={() => setTab('centralized')}
          >
            集中式风光 ({(centralizedTotal ?? cData?.total ?? 0).toLocaleString()})
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={tab === 'dpv_projects'}
            className={`admin-metric-pill ${tab === 'dpv_projects' ? 'active' : ''}`}
            onClick={() => setTab('dpv_projects')}
          >
            分布式有名场站 ({(dpvProjectsTotal ?? pData?.total ?? 0).toLocaleString()})
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={tab === 'dpv_counties'}
            className={`admin-metric-pill ${tab === 'dpv_counties' ? 'active' : ''}`}
            onClick={() => setTab('dpv_counties')}
          >
            分布式县域分配 ({(dpvCountiesTotal ?? ctData?.total ?? 2846).toLocaleString()})
          </button>
        </div>
      </div>

      {errMsg && <div className="admin-error" style={{ marginBottom: 10 }}>{errMsg}</div>}

      {/* Tab 1: 集中式风光场站 */}
      {tab === 'centralized' && (
        <>
          <div className="admin-ledger-filters">
            <input
              type="search"
              className="admin-input admin-ledger-search"
              placeholder="搜场站名称 / 省市县 / 业主 / 站点 ID…"
              value={cQuery}
              onChange={(e) => setCQuery(e.target.value)}
            />
            <CustomSelect
              ariaLabel="筛选场站类型"
              highlightActive
              value={cType}
              onChange={(v) => {
                setCType(v);
                setCPage(1);
              }}
              options={[
                { value: '', label: '风电 + 光伏' },
                { value: 'wind', label: '仅风电' },
                { value: 'solar', label: '仅光伏' },
              ]}
            />
            <CustomSelect
              ariaLabel="筛选省份"
              searchable
              searchPlaceholder="搜索省份…"
              highlightActive
              value={cProvince}
              onChange={(v) => {
                setCProvince(v);
                setCPage(1);
              }}
              options={[
                { value: '', label: '全部省份 (31)' },
                ...(cData?.provinces || []).map((p) => ({ value: p, label: p })),
              ]}
            />
            <CustomSelect
              ariaLabel="筛选数据来源"
              searchable={(cData?.sources?.length ?? 0) >= 6}
              searchPlaceholder="搜索来源…"
              highlightActive
              menuMinWidth={210}
              value={cSource}
              onChange={(v) => {
                setCSource(v);
                setCPage(1);
              }}
              options={[
                { value: '', label: '全部来源' },
                { value: 'synced', label: '仅多源增量入库（非基座）' },
                ...(cData?.sources || []).map((s) => ({
                  value: s,
                  label: SOURCE_LABELS[s] || s,
                })),
              ]}
            />
            <CustomSelect
              ariaLabel="排序方式"
              value={cSort}
              onChange={(v) => {
                setCSort(v);
                setCPage(1);
              }}
              options={[
                { value: 'capacity_desc', label: '装机从高到低' },
                { value: 'capacity_asc', label: '装机从低到高' },
                { value: 'updated_desc', label: '最新同步优先' },
                { value: 'name_asc', label: '名称 A-Z' },
              ]}
            />
            {(cQuery || cType || cProvince || cSource) && (
              <button
                type="button"
                className="admin-btn"
                onClick={() => {
                  setCQuery('');
                  setCQueryDebounced('');
                  setCType('');
                  setCProvince('');
                  setCSource('');
                  setCPage(1);
                }}
              >
                重置
              </button>
            )}
          </div>

          <div className="admin-ledger-summary">
            <span>
              当前筛选命中 <strong>{(cData?.total ?? 0).toLocaleString()}</strong> 座集中式场站 · 合计装机{' '}
              <strong>{cData ? `${cData.summary.total_gw} GW` : '—'}</strong>
              {cData && `（${cData.summary.total_mw.toLocaleString()} MW）`}
            </span>
            {cData && (
              <span className="admin-sub-val">
                风电 {cData.summary.wind_count.toLocaleString()} 座 · 光伏 {cData.summary.solar_count.toLocaleString()} 座 · 多源增量 +{cData.summary.synced_count.toLocaleString()} 座
              </span>
            )}
          </div>

          <div className="admin-table-wrap">
            <table className="admin-table">
              <thead>
                <tr>
                  <th>场站名称 / 类型 / ID</th>
                  <th>装机容量</th>
                  <th>行政区划与坐标 (WGS-84)</th>
                  <th>数据来源与溯源</th>
                  <th>操作</th>
                </tr>
              </thead>
              <tbody>
                {cLoading && !cData ? (
                  <tr>
                    <td colSpan={5} className="admin-empty">
                      正在检索集中式风光场站目录…
                    </td>
                  </tr>
                ) : (cData?.items || []).length === 0 ? (
                  <tr>
                    <td colSpan={5} className="admin-empty">
                      当前筛选条件下无匹配集中式场站
                    </td>
                  </tr>
                ) : (
                  (cData?.items || []).map((st) => (
                    <tr key={st.id}>
                      <td className="admin-cell-wrap" style={{ minWidth: 250, maxWidth: 380 }}>
                        <div className="admin-cand-head">
                          <span className={`admin-badge ${st.type === 'wind' ? 'admin-badge-blue' : 'admin-badge-amber'}`}>
                            {st.type === 'wind' ? '风电' : '光伏'}
                          </span>
                          <strong>{st.name}</strong>
                        </div>
                        <div className="admin-cand-meta">
                          <span className="admin-attr-detail">{st.id}</span>
                          {st.owner_name && <span>· {st.owner_name}</span>}
                        </div>
                      </td>
                      <td>
                        <strong>{fmtMw(st.capacity_mw)} MW</strong>
                      </td>
                      <td className="admin-cell-wrap">
                        <div>{[st.province, st.city, st.district].filter(Boolean).join(' · ') || '—'}</div>
                        <div className="admin-cand-meta">
                          <span className="admin-badge admin-badge-gray">
                            {PRECISION_LABELS[st.coord_precision] || st.coord_precision || '坐标'}
                          </span>
                          {st.latitude != null && st.longitude != null ? (
                            <span className="admin-attr-detail">
                              {st.latitude.toFixed(4)}°N, {st.longitude.toFixed(4)}°E
                            </span>
                          ) : (
                            <span className="admin-sub-val">无坐标</span>
                          )}
                        </div>
                      </td>
                      <td className="admin-cell-wrap" style={{ maxWidth: 260 }}>
                        <div className="admin-cand-head">
                          <span
                            className={`admin-badge ${
                              st.source === 'gem' || st.source === 'wri' ? 'admin-badge-gray' : 'admin-badge-green'
                            }`}
                          >
                            {SOURCE_LABELS[st.source] || st.source}
                          </span>
                          {st.source_url && (
                            <a
                              href={st.source_url}
                              target="_blank"
                              rel="noopener noreferrer"
                              className="admin-link"
                              title={st.source_title || st.source_url}
                            >
                              原文 ↗
                            </a>
                          )}
                        </div>
                        {st.source_title && (
                          <div className="admin-sub-val admin-truncate-1" title={st.source_title}>
                            {st.source_title}
                          </div>
                        )}
                      </td>
                      <td>
                        <button
                          type="button"
                          className="admin-link-btn"
                          onClick={() => openStationForecast(st.id)}
                        >
                          功率预测 ↗
                        </button>
                      </td>
                    </tr>
                  ))
                )}
              </tbody>
            </table>
          </div>
        </>
      )}

      {/* Tab 2: 分布式光伏有名场站 */}
      {tab === 'dpv_projects' && (
        <>
          <div className="admin-ledger-filters">
            <input
              type="search"
              className="admin-input admin-ledger-search"
              placeholder="搜分布式项目名称 / 厂区 / 区县 / 地市 / 区划码…"
              value={pQuery}
              onChange={(e) => setPQuery(e.target.value)}
            />
            <CustomSelect
              ariaLabel="筛选省份"
              searchable
              searchPlaceholder="搜索省份…"
              highlightActive
              value={pProvince}
              onChange={(v) => {
                setPProvince(v);
                setPAdcode('');
                setPAdcodeLabel('');
                setPPage(1);
              }}
              options={[
                { value: '', label: '全部省份' },
                ...(pData?.provinces || []).map((p) => ({ value: p, label: p })),
              ]}
            />
            <CustomSelect
              ariaLabel="筛选分布式类别"
              highlightActive
              value={pCategory}
              onChange={(v) => {
                setPCategory(v);
                setPPage(1);
              }}
              options={[
                { value: '', label: '全部类别' },
                { value: 'rooftop', label: '屋顶分布式' },
                { value: 'industrial_park', label: '工业园区' },
                { value: 'commercial', label: '工商业分布式' },
                { value: 'household_cluster', label: '整村/户用集群' },
              ]}
            />
            <CustomSelect
              ariaLabel="筛选数据来源"
              searchable={(pData?.sources?.length ?? 0) >= 6}
              searchPlaceholder="搜索来源…"
              highlightActive
              value={pSource}
              onChange={(v) => {
                setPSource(v);
                setPPage(1);
              }}
              options={[
                { value: '', label: '全部来源' },
                ...(pData?.sources || []).map((s) => ({
                  value: s,
                  label: SOURCE_LABELS[s] || s,
                })),
              ]}
            />
            <CustomSelect
              ariaLabel="排序方式"
              value={pSort}
              onChange={(v) => {
                setPSort(v);
                setPPage(1);
              }}
              options={[
                { value: 'capacity_desc', label: '装机从高到低' },
                { value: 'capacity_asc', label: '装机从低到高' },
                { value: 'updated_desc', label: '最新归档优先' },
                { value: 'name_asc', label: '名称 A-Z' },
              ]}
            />
            {(pQuery || pProvince || pAdcode || pCategory || pSource) && (
              <button
                type="button"
                className="admin-btn"
                onClick={() => {
                  setPQuery('');
                  setPQueryDebounced('');
                  setPProvince('');
                  setPAdcode('');
                  setPAdcodeLabel('');
                  setPCategory('');
                  setPSource('');
                  setPPage(1);
                }}
              >
                重置
              </button>
            )}
          </div>

          {pAdcode && (
            <div className="admin-ledger-chip-bar">
              <span className="admin-badge admin-badge-blue">
                已锁定区县：{pAdcodeLabel || pAdcode}
              </span>
              <button
                type="button"
                className="admin-link-btn"
                onClick={() => {
                  setPAdcode('');
                  setPAdcodeLabel('');
                  setPPage(1);
                }}
              >
                解除区县锁定 ×
              </button>
            </div>
          )}

          <div className="admin-ledger-summary">
            <span>
              当前筛选命中 <strong>{(pData?.total ?? 0).toLocaleString()}</strong> 座有名有坐标分布式光伏 · 合计装机{' '}
              <strong>{pData ? `${pData.summary.total_mw.toLocaleString()} MW` : '—'}</strong>
              {pData && `（${(pData.summary.total_mw / 1000).toFixed(2)} GW）`}
            </span>
            {pData && (
              <span className="admin-sub-val">
                覆盖 {pData.summary.covered_counties.toLocaleString()} 个区县 · 按自身精确坐标算出力（与集中式主库严格隔离）
              </span>
            )}
          </div>

          <div className="admin-table-wrap">
            <table className="admin-table">
              <thead>
                <tr>
                  <th>项目名称 / 类别</th>
                  <th>装机容量</th>
                  <th>归属省市县 / 区划码</th>
                  <th>精确坐标 (WGS-84)</th>
                  <th>来源与溯源</th>
                </tr>
              </thead>
              <tbody>
                {pLoading && !pData ? (
                  <tr>
                    <td colSpan={5} className="admin-empty">
                      正在检索独立分布式光伏有名场站…
                    </td>
                  </tr>
                ) : (pData?.items || []).length === 0 ? (
                  <tr>
                    <td colSpan={5} className="admin-empty">
                      当前筛选条件下无匹配分布式有名项目
                    </td>
                  </tr>
                ) : (
                  (pData?.items || []).map((proj) => (
                    <tr key={proj.id}>
                      <td className="admin-cell-wrap" style={{ minWidth: 260, maxWidth: 420 }}>
                        <div className="admin-cand-head">
                          <span className="admin-badge admin-badge-amber">
                            {CATEGORY_LABELS[proj.category] || proj.category}
                          </span>
                          <strong>{proj.name}</strong>
                        </div>
                        {proj.owner_name && <div className="admin-sub-val">业主：{proj.owner_name}</div>}
                      </td>
                      <td>
                        <strong>{fmtMw(proj.capacity_mw, 2)} MW</strong>
                      </td>
                      <td className="admin-cell-wrap">
                        <div>{[proj.province, proj.city, proj.county].filter(Boolean).join(' · ')}</div>
                        <div className="admin-sub-val">区划码 {proj.adcode || '—'}</div>
                      </td>
                      <td>
                        <div className="admin-attr-detail">
                          {proj.latitude.toFixed(4)}°N, {proj.longitude.toFixed(4)}°E
                        </div>
                        <div className="admin-sub-val">
                          {PRECISION_LABELS[proj.coord_precision] || proj.coord_precision}
                        </div>
                      </td>
                      <td className="admin-cell-wrap" style={{ maxWidth: 240 }}>
                        <div className="admin-cand-head">
                          <span className="admin-badge admin-badge-gray">
                            {SOURCE_LABELS[proj.source] || proj.source}
                          </span>
                          {proj.source_url && (
                            <a
                              href={proj.source_url}
                              target="_blank"
                              rel="noopener noreferrer"
                              className="admin-link"
                              title={proj.source_title || proj.source_url}
                            >
                              原文 ↗
                            </a>
                          )}
                        </div>
                      </td>
                    </tr>
                  ))
                )}
              </tbody>
            </table>
          </div>
        </>
      )}

      {/* Tab 3: 分布式县域分配（2,846 县） */}
      {tab === 'dpv_counties' && (
        <>
          <div className="admin-ledger-filters">
            <input
              type="search"
              className="admin-input admin-ledger-search"
              placeholder="搜区县 / 地市 / 省份 / 6位区划码…"
              value={ctQuery}
              onChange={(e) => setCtQuery(e.target.value)}
            />
            <CustomSelect
              ariaLabel="筛选省份"
              searchable
              searchPlaceholder="搜索省份…"
              highlightActive
              value={ctProvince}
              onChange={(v) => {
                setCtProvince(v);
                setCtPage(1);
              }}
              options={[
                { value: '', label: '全部省份 (31)' },
                ...(ctData?.provinces || []).map((p) => ({ value: p, label: p })),
              ]}
            />
            <CustomSelect
              ariaLabel="筛选数据口径"
              highlightActive
              value={ctDataSource}
              onChange={(v) => {
                setCtDataSource(v);
                setCtPage(1);
              }}
              options={[
                { value: '', label: '全部口径' },
                { value: 'official_measured', label: '仅官方实测装机' },
                { value: 'grid_warning_calibrated', label: '仅承载力红黄绿校准' },
                { value: 'nea_provincial_downscaled', label: '仅屋顶/试点精算' },
              ]}
            />
            <CustomSelect
              ariaLabel="筛选承载力预警等级"
              highlightActive
              value={ctWarning}
              onChange={(v) => {
                setCtWarning(v);
                setCtPage(1);
              }}
              options={[
                { value: '', label: '全部预警等级' },
                { value: 'any', label: '任意已公示红/黄/绿预警' },
                { value: 'red', label: '仅红区受限' },
                { value: 'yellow', label: '仅黄区预警' },
                { value: 'green', label: '仅绿区充裕' },
              ]}
            />
            <CustomSelect
              ariaLabel="排序方式"
              value={ctSort}
              onChange={(v) => {
                setCtSort(v);
                setCtPage(1);
              }}
              options={[
                { value: 'distributed_desc', label: '分布式总装机降序' },
                { value: 'named_desc', label: '有名场站容量降序' },
                { value: 'open_desc', label: '可开放容量从高到低' },
                { value: 'open_asc', label: '可开放容量从低到高' },
                { value: 'county_asc', label: '按省市县排序' },
              ]}
            />
            <label className="admin-check-label">
              <input
                type="checkbox"
                checked={ctPilotOnly}
                onChange={(e) => {
                  setCtPilotOnly(e.target.checked);
                  setCtPage(1);
                }}
              />
              <span>整县试点</span>
            </label>
            <label className="admin-check-label">
              <input
                type="checkbox"
                checked={ctHasNamed}
                onChange={(e) => {
                  setCtHasNamed(e.target.checked);
                  setCtPage(1);
                }}
              />
              <span>仅有有名站</span>
            </label>
            {(ctQuery || ctProvince || ctDataSource || ctWarning || ctPilotOnly || ctHasNamed) && (
              <button
                type="button"
                className="admin-btn"
                onClick={() => {
                  setCtQuery('');
                  setCtQueryDebounced('');
                  setCtProvince('');
                  setCtDataSource('');
                  setCtWarning('');
                  setCtPilotOnly(false);
                  setCtHasNamed(false);
                  setCtPage(1);
                }}
              >
                重置
              </button>
            )}
          </div>

          <div className="admin-ledger-summary">
            <span>
              当前筛选命中 <strong>{(ctData?.total ?? 0).toLocaleString()}</strong> 个区县 · 合计分布式{' '}
              <strong>{ctData ? `${ctData.summary.total_gw} GW` : '—'}</strong>
              {ctData &&
                `（工商 ${(ctData.summary.commercial_mw / 1000).toFixed(2)} / 户用 ${(ctData.summary.household_mw / 1000).toFixed(2)} GW）`}
            </span>
            {ctData && (
              <span className="admin-sub-val">
                官方实测 {ctData.summary.measured_count} 县 · 承载力校准 {ctData.summary.calibrated_count} 县 · 有名站{' '}
                {ctData.summary.named_project_count.toLocaleString()} 座（{ctData.summary.named_project_mw.toLocaleString()} MW）
              </span>
            )}
          </div>

          <div className="admin-table-wrap">
            <table className="admin-table">
              <thead>
                <tr>
                  <th>省 / 市 / 区县与区划码</th>
                  <th>分布式总装机</th>
                  <th>工商业 / 户用</th>
                  <th>有名站 / 其余户用及未建档</th>
                  <th>口径、红黄绿预警与可开放容量</th>
                </tr>
              </thead>
              <tbody>
                {ctLoading && !ctData ? (
                  <tr>
                    <td colSpan={5} className="admin-empty">
                      正在检索全国 2,846 县分布式光伏分配明细…
                    </td>
                  </tr>
                ) : (ctData?.items || []).length === 0 ? (
                  <tr>
                    <td colSpan={5} className="admin-empty">
                      当前筛选条件下无匹配区县
                    </td>
                  </tr>
                ) : (
                  (ctData?.items || []).map((c) => {
                    const dsMeta = DATA_SOURCE_META[c.data_source] || DATA_SOURCE_META.nea_provincial_downscaled;
                    const wMeta = c.grid_warning ? WARNING_META[c.grid_warning] : null;
                    return (
                      <tr key={c.adcode}>
                        <td className="admin-cell-wrap" style={{ minWidth: 230 }}>
                          <div className="admin-cand-head">
                            <strong>{c.county}</strong>
                            <span className="admin-sub-val">
                              {c.province.replace(/省|市|自治区|壮族|回族|维吾尔/g, '')} · {c.city.replace(/市$/, '')}
                            </span>
                            {c.is_pilot && <span className="admin-badge admin-badge-amber">整县试点</span>}
                          </div>
                          <div className="admin-cand-meta">
                            <span className="admin-attr-detail">
                              {c.adcode} · {c.latitude.toFixed(2)}°N, {c.longitude.toFixed(2)}°E
                            </span>
                            {c.rooftop_area_km2 ? <span>· 屋顶≈{c.rooftop_area_km2.toFixed(1)}km²</span> : null}
                          </div>
                        </td>
                        <td>
                          <strong>{fmtMw(c.distributed_mw)} MW</strong>
                        </td>
                        <td>
                          <span className="admin-sub-val">
                            工商 {fmtMw(c.commercial_mw)} / 户用 {fmtMw(c.household_mw)} MW
                          </span>
                        </td>
                        <td className="admin-cell-wrap">
                          {c.named_project_count > 0 ? (
                            <button
                              type="button"
                              className="admin-link-btn"
                              onClick={() => jumpCountyToProjects(c)}
                              title="点击跳转查看该县全部有名有坐标分布式场站"
                            >
                              {c.named_project_count} 座 ({fmtMw(c.named_project_mw)} MW) ▸
                            </button>
                          ) : (
                            <span className="admin-sub-val">0 座</span>
                          )}
                          <div
                            className="admin-sub-val"
                            title="= 该县分布式总装机 − 县内精确坐标有名站，代表其余户用及未建档散户屋顶（挂在县中心算出力，防止重复计算）"
                          >
                            其余未建档/户用 {fmtMw(c.residual_mw)} MW
                          </div>
                        </td>
                        <td className="admin-cell-wrap" style={{ minWidth: 240 }}>
                          <div className="admin-cand-head">
                            <span className={`admin-badge ${dsMeta.cls}`}>{dsMeta.label}</span>
                            {wMeta && <span className={`admin-badge ${wMeta.cls}`}>{wMeta.label}</span>}
                            {c.open_capacity_mw != null && (
                              <span className="admin-badge admin-badge-gray">
                                可开放 {c.open_capacity_mw >= 100 ? c.open_capacity_mw.toFixed(0) : c.open_capacity_mw.toFixed(1)} MW
                              </span>
                            )}
                            {c.source_url && c.data_source !== 'nea_provincial_downscaled' && (
                              <a
                                href={c.source_url}
                                target="_blank"
                                rel="noopener noreferrer"
                                className="admin-link"
                                title={c.source_title || '查看公示原文'}
                              >
                                {c.period || '原文'} ↗
                              </a>
                            )}
                          </div>
                        </td>
                      </tr>
                    );
                  })
                )}
              </tbody>
            </table>
          </div>
        </>
      )}

      {/* 统一底部分页栏 */}
      <div className="admin-ledger-pager">
        <div className="admin-sub-val">
          共 {curTotal.toLocaleString()} 条 · 第 {curPage} / {curTotalPages} 页
        </div>
        <div className="admin-pager-controls">
          <CustomSelect
            size="sm"
            ariaLabel="每页条数"
            align="right"
            menuMinWidth={116}
            value={String(pageSize)}
            onChange={(v) => {
              setPageSize(Number(v));
              setCPage(1);
              setPPage(1);
              setCtPage(1);
            }}
            options={[
              { value: '25', label: '25 条/页' },
              { value: '50', label: '50 条/页' },
              { value: '100', label: '100 条/页' },
            ]}
          />
          <button
            type="button"
            className="admin-btn"
            disabled={curPage <= 1}
            onClick={() => setCurPage(1)}
          >
            首页
          </button>
          <button
            type="button"
            className="admin-btn"
            disabled={curPage <= 1}
            onClick={() => setCurPage(curPage - 1)}
          >
            上一页
          </button>
          <button
            type="button"
            className="admin-btn"
            disabled={curPage >= curTotalPages}
            onClick={() => setCurPage(curPage + 1)}
          >
            下一页
          </button>
          <button
            type="button"
            className="admin-btn"
            disabled={curPage >= curTotalPages}
            onClick={() => setCurPage(curTotalPages)}
          >
            末页
          </button>
        </div>
      </div>
    </div>
  );
}

import { Fragment, useEffect, useMemo, useState } from 'react';
import { gwFromKw, gwFromMw } from './outlookPower';
import { fetchJson } from './net';

export type DistributedPvPoint = {
  time: string;
  p10_kw: number;
  p50_kw: number;
  p90_kw: number;
  ramp_kw: number;
  confidence: number;
};

export type DistributedPvProvince = {
  province: string;
  region: string;
  county_count?: number;
  pilot_county_count?: number;
  measured_county_count?: number;
  calibrated_county_count?: number;
  warning_county_count?: number;
  named_project_count?: number;
  named_project_mw?: number;
  distributed_pv_gw: number;
  household_pv_gw: number;
  commercial_pv_gw: number;
  centralized_pv_gw: number;
  total_pv_gw: number;
  distributed_share_pct: number;
  household_share_pct: number;
  ytd_new_distributed_gw: number;
  capacity_kw: number;
  current_kw: number;
  peak_kw: number;
  series: { time: string; p50_kw: number; confidence: number }[];
};

export type DistributedPvRegion = {
  region: string;
  province_count: number;
  capacity_kw: number;
  distributed_pv_gw: number;
  household_gw: number;
  commercial_gw: number;
  series: DistributedPvPoint[];
};

export type DistributedPvPayload = {
  period: string;
  source_title: string;
  source_url: string;
  isolated_from_centralized: boolean;
  spatial_mode?: string;
  province_count: number;
  county_count?: number;
  pilot_county_count?: number;
  measured_county_count?: number;
  calibrated_county_count?: number;
  warning_county_count?: number;
  named_project_count?: number;
  named_project_mw?: number;
  exact_coord_project_count?: number;
  named_covered_counties?: number;
  rooftop_prior_cities?: number;
  county_grid_cells?: number;
  capacity_kw: number;
  total_distributed_gw: number;
  household_gw: number;
  commercial_gw: number;
  household_share_pct: number;
  commercial_share_pct: number;
  distributed_share_of_pv_pct: number;
  ytd_new_distributed_gw: number;
  ytd_new_household_gw: number;
  ytd_new_commercial_gw: number;
  current_kw: number;
  next_ramp_kw: number;
  peak_kw: number;
  confidence: number;
  series: DistributedPvPoint[];
  regions: DistributedPvRegion[];
  provinces: DistributedPvProvince[];
};

type CountyRow = {
  adcode: string;
  province: string;
  city: string;
  county: string;
  region: string;
  latitude: number;
  longitude: number;
  distributed_mw: number;
  household_mw: number;
  commercial_mw: number;
  household_share_pct: number;
  is_pilot: boolean;
  rooftop_area_km2?: number | null;
  named_project_count?: number;
  named_project_mw?: number;
  exact_coord_project_count?: number;
  exact_coord_mw?: number;
  residual_mw?: number;
  grid_warning: string;
  open_capacity_mw: number | null;
  data_source: string;
  source_title?: string;
  source_url?: string;
  period?: string;
  current_mw: number | null;
  peak_mw: number | null;
};

type NamedDpvProject = {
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
  owner_name?: string;
  source: string;
  source_url?: string;
  source_title?: string;
};

type NamedProjectsResponse = {
  province: string;
  adcode: string;
  count: number;
  total_mw: number;
  items: NamedDpvProject[];
};

type CitySummary = {
  province: string;
  city: string;
  county_count: number;
  pilot_count: number;
  measured_count: number;
  calibrated_count?: number;
  named_project_count?: number;
  named_project_mw?: number;
  distributed_mw: number;
  household_mw: number;
  commercial_mw: number;
  current_mw: number | null;
  peak_mw: number | null;
};

type CountyResponse = {
  period: string;
  province: string;
  summary: {
    county_count: number;
    city_count: number;
    measured_county_count: number;
    calibrated_county_count?: number;
    warning_county_count?: number;
    downscaled_county_count: number;
    pilot_county_count: number;
    named_project_count?: number;
    named_project_mw?: number;
    distributed_mw: number;
    distributed_gw: number;
  };
  cities: CitySummary[];
  counties: CountyRow[];
};

const REGION_TABS = ['全部', '华东', '华北', '华中', '华南', '西南', '东北', '西北'];

const fmtGw = (gw: number | undefined, d = 2) => (gw == null ? '—' : gw.toFixed(d));
const shortProv = (name: string) => name.replace(/省|市|自治区|壮族|回族|维吾尔/g, '');

const warningLabel = (w: string) =>
  w === 'red' ? '红区受限' : w === 'yellow' ? '黄区预警' : w === 'green' ? '绿区充裕' : '';

const categoryLabel = (cat: string) =>
  cat === 'rooftop'
    ? '屋顶分布式'
    : cat === 'industrial_park'
      ? '工业园区'
      : cat === 'household_cluster'
        ? '整村/户用集群'
        : '工商业分布式';

const sourceLabelShort = (src: string) =>
  src === 'gem_distributed'
    ? 'GEM 核验库'
    : src === 'nea_jdlk'
      ? '建档立卡名录'
      : src === 'news_grid'
        ? '并网快讯'
        : src === 'nea_license' || src === 'nea_backfill'
          ? '能源局公告'
          : src === 'osm'
            ? 'OSM 坐标'
            : '自动采集';

export default function DistributedPvPanel({
  distributed,
  timeIndex,
  timeLabelText,
  onOpenDownload,
}: {
  distributed: DistributedPvPayload;
  timeIndex: number;
  timeLabelText: string;
  onOpenDownload?: (dataset: 'distributed_counties' | 'distributed_projects' | 'all') => void;
}) {
  const [regionFilter, setRegionFilter] = useState('全部');
  const [showAll, setShowAll] = useState(false);
  const [drillProvince, setDrillProvince] = useState<string>('');
  const [drillTab, setDrillTab] = useState<'counties' | 'projects'>('counties');
  const [countyCache, setCountyCache] = useState<Record<string, CountyResponse>>({});
  const [countyLoading, setCountyLoading] = useState(false);
  const [countyError, setCountyError] = useState('');
  const [cityFilter, setCityFilter] = useState('全部');
  const [countyQuery, setCountyQuery] = useState('');
  const [showAllCounties, setShowAllCounties] = useState(false);

  // 县级内联展开有名项目 & 省级有名项目表缓存
  const [expandedAdcode, setExpandedAdcode] = useState<string>('');
  const [countyProjectsCache, setCountyProjectsCache] = useState<Record<string, NamedProjectsResponse>>({});
  const [countyProjectsLoading, setCountyProjectsLoading] = useState<string>('');
  const [provProjectsCache, setProvProjectsCache] = useState<Record<string, NamedProjectsResponse>>({});
  const [provProjectsLoading, setProvProjectsLoading] = useState(false);

  const selectedPt = distributed.series[Math.min(timeIndex, Math.max(0, distributed.series.length - 1))];
  const filteredProvinces = useMemo(() => {
    return regionFilter === '全部'
      ? distributed.provinces
      : distributed.provinces.filter((p) => p.region === regionFilter);
  }, [distributed.provinces, regionFilter]);

  const visibleProvinces = showAll ? filteredProvinces : filteredProvinces.slice(0, 12);
  const maxDistGw = Math.max(...distributed.provinces.map((p) => p.distributed_pv_gw), 1);

  useEffect(() => {
    if (!drillProvince || countyCache[drillProvince]) return;
    const abort = new AbortController();
    setCountyLoading(true);
    setCountyError('');
    fetchJson<CountyResponse>(
      `/api/distributed-pv/counties?province=${encodeURIComponent(drillProvince)}`,
      { signal: abort.signal, timeout: 15000, retries: 1 },
    )
      .then((res) => {
        if (abort.signal.aborted || !res) return;
        setCountyCache((prev) => ({ ...prev, [drillProvince]: res }));
      })
      .catch((err) => {
        if (!abort.signal.aborted) {
          setCountyError(err instanceof Error ? err.message : '县级台账加载失败');
        }
      })
      .finally(() => {
        if (!abort.signal.aborted) setCountyLoading(false);
      });
    return () => abort.abort();
  }, [drillProvince, countyCache]);

  useEffect(() => {
    if (!drillProvince || drillTab !== 'projects' || provProjectsCache[drillProvince]) return;
    const abort = new AbortController();
    setProvProjectsLoading(true);
    fetchJson<NamedProjectsResponse>(
      `/api/distributed-pv/projects?province=${encodeURIComponent(drillProvince)}&limit=150`,
      { signal: abort.signal, timeout: 15000, retries: 1 },
    )
      .then((res) => {
        if (abort.signal.aborted || !res) return;
        setProvProjectsCache((prev) => ({ ...prev, [drillProvince]: res }));
      })
      .catch(() => {})
      .finally(() => {
        if (!abort.signal.aborted) setProvProjectsLoading(false);
      });
    return () => abort.abort();
  }, [drillProvince, drillTab, provProjectsCache]);

  const toggleCountyProjects = (adcode: string) => {
    if (expandedAdcode === adcode) {
      setExpandedAdcode('');
      return;
    }
    setExpandedAdcode(adcode);
    if (countyProjectsCache[adcode]) return;
    setCountyProjectsLoading(adcode);
    fetchJson<NamedProjectsResponse>(
      `/api/distributed-pv/projects?adcode=${encodeURIComponent(adcode)}&limit=60`,
      { timeout: 15000, retries: 1 },
    )
      .then((res) => {
        if (res) setCountyProjectsCache((prev) => ({ ...prev, [adcode]: res }));
      })
      .catch(() => {})
      .finally(() => {
        setCountyProjectsLoading((cur) => (cur === adcode ? '' : cur));
      });
  };

  const activeCountyData = drillProvince ? countyCache[drillProvince] : undefined;
  const activeProvProjects = drillProvince ? provProjectsCache[drillProvince] : undefined;

  const filteredCounties = useMemo(() => {
    const base = activeCountyData?.counties ?? [];
    const q = countyQuery.trim().toLowerCase();
    return base.filter((c) => {
      if (cityFilter !== '全部' && c.city !== cityFilter) return false;
      if (q && !c.county.toLowerCase().includes(q) && !c.city.toLowerCase().includes(q) && !c.adcode.includes(q)) {
        return false;
      }
      return true;
    });
  }, [activeCountyData, cityFilter, countyQuery]);

  const filteredProvProjects = useMemo(() => {
    const base = activeProvProjects?.items ?? [];
    const q = countyQuery.trim().toLowerCase();
    return base.filter((p) => {
      if (cityFilter !== '全部' && p.city !== cityFilter) return false;
      if (
        q &&
        !p.name.toLowerCase().includes(q) &&
        !p.county.toLowerCase().includes(q) &&
        !p.city.toLowerCase().includes(q)
      ) {
        return false;
      }
      return true;
    });
  }, [activeProvProjects, cityFilter, countyQuery]);

  const visibleCounties = showAllCounties ? filteredCounties : filteredCounties.slice(0, 20);
  const totalCounties = distributed.county_count ?? 2846;
  const countyGridCells = distributed.county_grid_cells ?? 2331;
  const totalCalibratedCounties =
    (distributed.measured_county_count ?? 0) + (distributed.calibrated_county_count ?? 0);
  const totalNamedProjects = distributed.named_project_count ?? 0;
  const totalNamedGw = gwFromMw(distributed.named_project_mw ?? 0);

  const openProvinceDrill = (provName: string) => {
    if (drillProvince === provName) {
      setDrillProvince('');
      return;
    }
    setDrillProvince(provName);
    setDrillTab('counties');
    setExpandedAdcode('');
    setCityFilter('全部');
    setCountyQuery('');
    setShowAllCounties(false);
    setCountyError('');
  };

  return (
    <section className="outlook-card dpv-card" aria-label="全国独立分布式光伏监测">
      <div className="outlook-card-head dpv-head">
        <div>
          <span className="outlook-card-kicker dpv-kicker">
            DISTRIBUTED PV · 独立县级台账与精确坐标项目库（不混入集中式场站库）
          </span>
          <h2>全国分布式光伏装机与 24h 县级出力预测</h2>
        </div>
        <div className="dpv-meta">
          <span className="dpv-period-badge">
            能源局 {distributed.period} 口径 · {distributed.province_count} 省 / {totalCounties.toLocaleString('zh-CN')} 县
            {totalCalibratedCounties > 0 && ` · AI 对齐 ${totalCalibratedCounties} 县承载力`}
            {totalNamedProjects > 0 && ` · 有名精确坐标 ${totalNamedProjects.toLocaleString('zh-CN')} 座`}
          </span>
          {onOpenDownload && (
            <button
              type="button"
              className="dpv-source-link"
              onClick={() => onOpenDownload('distributed_counties')}
            >
              下载分布式台账 ↓
            </button>
          )}
          {distributed.source_url && (
            <a
              className="dpv-source-link"
              href={distributed.source_url}
              target="_blank"
              rel="noopener noreferrer"
              title={distributed.source_title}
            >
              官方原表 ↗
            </a>
          )}
        </div>
      </div>

      <p className="dpv-desc">
        户用及工商业分布式光伏独立于集中式单站目录管理：系统在国家能源局 31 省权威总量硬约束下，融合全国 {distributed.rooftop_prior_cities ?? 351} 城卫星建筑屋顶面积先验、AI 四通道每日自动采集的地方政府/电网红黄绿承载力公示，以及 {totalNamedProjects.toLocaleString('zh-CN')} 座（{totalNamedGw} GW）有名有坐标工商业屋顶实证项目；有名场站按自身精确坐标算出力，其余户用及未建档屋顶（扣减有名站后）按县中心坐标承载（{countyGridCells.toLocaleString('zh-CN')} 个 0.25° 独立格点），绝不重算。点击任意省份可下钻查看区县与有名场站明细。
      </p>

      <div className="dpv-kpi-grid">
        <div className="dpv-kpi">
          <span>分布式光伏累计装机</span>
          <strong>
            {fmtGw(distributed.total_distributed_gw)} <small>GW</small>
          </strong>
          <em>占全国总光伏 {distributed.distributed_share_of_pv_pct}%</em>
        </div>
        <div className="dpv-kpi">
          <span>工商业分布式 / 户用光伏</span>
          <strong>
            {fmtGw(distributed.commercial_gw, 1)} / {fmtGw(distributed.household_gw, 1)}{' '}
            <small>GW</small>
          </strong>
          <em>
            工商业 {distributed.commercial_share_pct}% · 户用 {distributed.household_share_pct}%
          </em>
        </div>
        <div className="dpv-kpi">
          <span>有名有坐标工商业分布式</span>
          <strong>
            {totalNamedProjects > 0 ? totalNamedProjects.toLocaleString('zh-CN') : '—'}{' '}
            <small>座 / {totalNamedGw} GW</small>
          </strong>
          <em>
            覆盖 {distributed.named_covered_counties ?? 0} 县 · 2026 新增 +{fmtGw(distributed.ytd_new_distributed_gw)} GW
          </em>
        </div>
        <div className="dpv-kpi dpv-kpi-accent">
          <span>{timeLabelText} 分布式预测出力</span>
          <strong>
            {gwFromKw(selectedPt?.p50_kw ?? distributed.current_kw)} <small>GW</small>
          </strong>
          <em>
            24h 峰值 {gwFromKw(distributed.peak_kw)} GW · 精确场站 + {totalCounties.toLocaleString('zh-CN')} 县其余户用/未建档汇总
          </em>
        </div>
      </div>

      <div className="dpv-toolbar">
        <div className="dpv-region-tabs" role="tablist" aria-label="按大区筛选分布式光伏">
          {REGION_TABS.map((reg) => (
            <button
              key={reg}
              type="button"
              role="tab"
              aria-selected={regionFilter === reg}
              className={`dpv-tab ${regionFilter === reg ? 'active' : ''}`}
              onClick={() => {
                setRegionFilter(reg);
                setShowAll(false);
              }}
            >
              {reg}
            </button>
          ))}
        </div>
        <div className="dpv-legend">
          <span>
            <i className="dpv-dot-comm" />
            工商业分布式
          </span>
          <span>
            <i className="dpv-dot-house" />
            户用光伏
          </span>
        </div>
      </div>

      <div className="outlook-station-table-wrap dpv-table-wrap">
        <table className="outlook-station-table dpv-table">
          <thead>
            <tr>
              <th>排名</th>
              <th>省份 / 大区</th>
              <th>分布式装机</th>
              <th>工商业 / 户用结构</th>
              <th>占本省光伏</th>
              <th>2026 新增</th>
              <th>{timeLabelText} 出力</th>
              <th>24h 峰值</th>
              <th>县级下钻</th>
            </tr>
          </thead>
          <tbody>
            {visibleProvinces.map((p, idx) => {
              const pt = p.series[Math.min(timeIndex, Math.max(0, p.series.length - 1))];
              const curKw = pt?.p50_kw ?? p.current_kw;
              const barPct = Math.max(2, (p.distributed_pv_gw / maxDistGw) * 100);
              const commRatio = p.distributed_pv_gw > 0 ? (p.commercial_pv_gw / p.distributed_pv_gw) * 100 : 50;
              const isSelected = drillProvince === p.province;
              const provAligned = (p.measured_county_count ?? 0) + (p.calibrated_county_count ?? 0);
              const provNamed = p.named_project_count ?? 0;
              return (
                <tr
                  key={p.province}
                  className={`dpv-row-clickable ${isSelected ? 'dpv-row-selected' : ''}`}
                  onClick={() => openProvinceDrill(p.province)}
                >
                  <td className="dpv-rank">{String(idx + 1).padStart(2, '0')}</td>
                  <td>
                    <strong className="dpv-prov-name">{shortProv(p.province)}</strong>
                    <span className="dpv-reg-tag">{p.region}</span>
                    {provAligned > 0 && (
                      <span
                        className="dpv-prov-cal-tag"
                        title={`已通过官方公示 AI 自动对齐 ${provAligned} 个区县承载力/实测数据`}
                      >
                        承载力 {provAligned}县
                      </span>
                    )}
                    {provNamed > 0 && (
                      <span
                        className="dpv-prov-named-tag"
                        title={`已归档 ${provNamed} 座有名有坐标分布式光伏项目（共 ${gwFromMw(p.named_project_mw ?? 0)} GW）`}
                      >
                        有名站 {provNamed}
                      </span>
                    )}
                  </td>
                  <td>
                    <b className="outlook-table-number">{fmtGw(p.distributed_pv_gw)} GW</b>
                  </td>
                  <td className="dpv-bar-cell">
                    <div className="dpv-stack-track">
                      <div className="dpv-stack-bar" style={{ width: `${barPct.toFixed(1)}%` }}>
                        <i className="dpv-bar-comm" style={{ width: `${commRatio.toFixed(1)}%` }} />
                        <i className="dpv-bar-house" style={{ width: `${(100 - commRatio).toFixed(1)}%` }} />
                      </div>
                    </div>
                    <small className="dpv-sub-split">
                      工商 {fmtGw(p.commercial_pv_gw, 1)} / 户用 {fmtGw(p.household_pv_gw, 1)} GW
                    </small>
                  </td>
                  <td>
                    <span className="dpv-share-pill">{p.distributed_share_pct.toFixed(1)}%</span>
                  </td>
                  <td>
                    <span className="dpv-ytd">+{fmtGw(p.ytd_new_distributed_gw, 2)} GW</span>
                  </td>
                  <td>
                    <b className="outlook-table-number dpv-mw">{gwFromKw(curKw)} GW</b>
                  </td>
                  <td>
                    <span className="outlook-table-muted">{gwFromKw(p.peak_kw)} GW</span>
                  </td>
                  <td>
                    <button
                      type="button"
                      className={`dpv-drill-btn ${isSelected ? 'active' : ''}`}
                      onClick={(e) => {
                        e.stopPropagation();
                        openProvinceDrill(p.province);
                      }}
                    >
                      {isSelected ? '收起区县 ▾' : `${p.county_count ?? '查看'} 县 ▸`}
                    </button>
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>

      {drillProvince && (
        <div className="dpv-drill-panel" aria-label={`${drillProvince}县级分布式光伏明细`}>
          <div className="dpv-drill-head">
            <div className="dpv-drill-title-group">
              <span className="dpv-drill-crumb">
                全国 31 省 › <strong>{drillProvince}</strong>
                {activeCountyData && (
                  <>
                    {' '}
                    · {activeCountyData.summary.city_count} 地市 / {activeCountyData.summary.county_count} 区县 · 整县试点{' '}
                    {activeCountyData.summary.pilot_county_count} 个
                    {activeCountyData.summary.measured_county_count > 0 &&
                      ` · 官方实测 ${activeCountyData.summary.measured_county_count} 县`}
                    {(activeCountyData.summary.calibrated_county_count ?? 0) > 0 &&
                      ` · 承载力校准 ${activeCountyData.summary.calibrated_county_count} 县`}
                    {(activeCountyData.summary.named_project_count ?? 0) > 0 &&
                      ` · 有名站 ${activeCountyData.summary.named_project_count} 座`}
                  </>
                )}
              </span>
              <div className="dpv-drill-tabs" role="tablist" aria-label="下钻视图切换">
                <button
                  type="button"
                  role="tab"
                  aria-selected={drillTab === 'counties'}
                  className={`dpv-drill-tab ${drillTab === 'counties' ? 'active' : ''}`}
                  onClick={() => setDrillTab('counties')}
                >
                  区县台账 ({activeCountyData?.summary.county_count ?? '…'})
                </button>
                <button
                  type="button"
                  role="tab"
                  aria-selected={drillTab === 'projects'}
                  className={`dpv-drill-tab ${drillTab === 'projects' ? 'active' : ''}`}
                  onClick={() => setDrillTab('projects')}
                >
                  有名精确坐标场站 ({activeCountyData?.summary.named_project_count ?? 0})
                </button>
              </div>
            </div>
            <div className="dpv-drill-actions">
              <input
                type="search"
                className="dpv-search-input"
                placeholder={drillTab === 'counties' ? '搜区县 / 地市 / 区划码…' : '搜项目名称 / 厂区 / 区县…'}
                value={countyQuery}
                onChange={(e) => {
                  setCountyQuery(e.target.value);
                  setShowAllCounties(false);
                }}
              />
              <button
                type="button"
                className="dpv-drill-close"
                onClick={() => setDrillProvince('')}
              >
                关闭
              </button>
            </div>
          </div>

          {countyLoading && !activeCountyData && (
            <div className="dpv-drill-state">正在加载 {drillProvince} 县级分布式光伏台账与县中心预测出力…</div>
          )}
          {countyError && <div className="dpv-drill-state error">{countyError}</div>}

          {activeCountyData && (
            <>
              {activeCountyData.cities.length > 1 && (
                <div className="dpv-city-pills" role="tablist" aria-label="按地市筛选区县">
                  <button
                    type="button"
                    className={`dpv-city-pill ${cityFilter === '全部' ? 'active' : ''}`}
                    onClick={() => {
                      setCityFilter('全部');
                      setShowAllCounties(false);
                    }}
                  >
                    全部地市 ({activeCountyData.summary.county_count})
                  </button>
                  {activeCountyData.cities.map((ct) => (
                    <button
                      key={ct.city}
                      type="button"
                      className={`dpv-city-pill ${cityFilter === ct.city ? 'active' : ''}`}
                      onClick={() => {
                        setCityFilter(ct.city);
                        setShowAllCounties(false);
                      }}
                    >
                      {ct.city.replace(/市|地区|自治州|盟/g, '')}{' '}
                      <small>{gwFromMw(ct.distributed_mw)} GW</small>
                    </button>
                  ))}
                </div>
              )}

              {drillTab === 'counties' ? (
                <>
                  <div className="outlook-station-table-wrap dpv-table-wrap">
                    <table className="outlook-station-table dpv-table dpv-county-table">
                      <thead>
                        <tr>
                          <th>排名</th>
                          <th>区县 / 地市 / 县中心坐标</th>
                          <th>分布式装机</th>
                          <th>工商业 / 户用</th>
                          <th>实时预测出力</th>
                          <th>24h 峰值</th>
                          <th>口径、预警与可开放容量</th>
                        </tr>
                      </thead>
                      <tbody>
                        {visibleCounties.map((c, cIdx) => {
                          const warnTxt = warningLabel(c.grid_warning);
                          const isMeasured = c.data_source === 'official_measured';
                          const isCalibrated = c.data_source === 'grid_warning_calibrated';
                          const srcClass = isMeasured ? 'measured' : isCalibrated ? 'calibrated' : 'downscaled';
                          const srcLabel = isMeasured ? '官方实测' : isCalibrated ? '承载力校准' : '屋顶/试点精算';
                          const namedCnt = c.named_project_count ?? 0;
                          const isExpanded = expandedAdcode === c.adcode;
                          const subResp = countyProjectsCache[c.adcode];
                          return (
                            <Fragment key={c.adcode}>
                              <tr>
                                <td className="dpv-rank">{String(cIdx + 1).padStart(2, '0')}</td>
                                <td>
                                  <div className="dpv-county-title">
                                    <strong>{c.county}</strong>
                                    <span className="dpv-reg-tag">{c.city.replace(/市$/, '')}</span>
                                    {c.is_pilot && <span className="dpv-pilot-tag">整县试点</span>}
                                    {namedCnt > 0 && (
                                      <button
                                        type="button"
                                        className={`dpv-named-expand-btn ${isExpanded ? 'active' : ''}`}
                                        onClick={() => toggleCountyProjects(c.adcode)}
                                        title={`点击展开查看本县已归档的 ${namedCnt} 座有名有坐标工商业分布式光伏项目`}
                                      >
                                        {namedCnt} 座有名站 ({gwFromMw(c.named_project_mw ?? 0)} GW) {isExpanded ? '▴' : '▾'}
                                      </button>
                                    )}
                                  </div>
                                  <small className="dpv-coord-line">
                                    区划码 {c.adcode} · {c.latitude.toFixed(2)}°N, {c.longitude.toFixed(2)}°E
                                    {c.rooftop_area_km2 ? ` · 卫星屋顶 ≈${c.rooftop_area_km2.toFixed(1)} km²` : ''}
                                  </small>
                                </td>
                                <td>
                                  <b className="outlook-table-number">{gwFromMw(c.distributed_mw)} GW</b>
                                </td>
                                <td>
                                  <small className="dpv-sub-split">
                                    工商 {gwFromMw(c.commercial_mw)} / 户用 {gwFromMw(c.household_mw)} GW
                                  </small>
                                </td>
                                <td>
                                  <b className="outlook-table-number dpv-mw">{gwFromMw(c.current_mw)} GW</b>
                                </td>
                                <td>
                                  <span className="outlook-table-muted">{gwFromMw(c.peak_mw)} GW</span>
                                </td>
                                <td>
                                  <div className="dpv-badge-stack">
                                    <span className={`dpv-source-tag ${srcClass}`}>{srcLabel}</span>
                                    {warnTxt && (
                                      <span className={`dpv-warn-tag ${c.grid_warning}`}>{warnTxt}</span>
                                    )}
                                    {c.open_capacity_mw != null && (
                                      <span className="dpv-open-cap-tag">
                                        可开放 {gwFromMw(c.open_capacity_mw)} GW
                                      </span>
                                    )}
                                    {(isMeasured || isCalibrated) && c.source_url && (
                                      <a
                                        className="dpv-county-src-link"
                                        href={c.source_url}
                                        target="_blank"
                                        rel="noopener noreferrer"
                                        title={c.source_title || '查看官方承载力公示原文'}
                                      >
                                        {c.period || '公示'} ↗
                                      </a>
                                    )}
                                  </div>
                                </td>
                              </tr>
                              {isExpanded && (
                                <tr className="dpv-subprojects-row">
                                  <td colSpan={7}>
                                    <div className="dpv-subprojects-box">
                                      <div className="dpv-subprojects-head">
                                        <strong>
                                          {c.county} · 有名有坐标分布式光伏项目（独立于集中式主库，按自身坐标算出力，其余未建档/户用按县中心计算：{' '}
                                          {gwFromMw(c.residual_mw ?? Math.max(0, c.distributed_mw - (c.exact_coord_mw ?? 0)))} GW）
                                        </strong>
                                        <span>共 {subResp?.count ?? namedCnt} 座 · 合计 {gwFromMw(subResp?.total_mw ?? c.named_project_mw ?? 0)} GW</span>
                                      </div>
                                      {countyProjectsLoading === c.adcode && !subResp ? (
                                        <div className="dpv-drill-state">正在加载本县有名分布式项目列表…</div>
                                      ) : subResp && subResp.items.length > 0 ? (
                                        <div className="dpv-subprojects-list">
                                          {subResp.items.slice(0, 30).map((proj) => (
                                            <div key={proj.id} className="dpv-subproject-item">
                                              <div className="dpv-subproject-main">
                                                <span className="dpv-proj-cat-tag">{categoryLabel(proj.category)}</span>
                                                <strong title={proj.name}>{proj.name}</strong>
                                              </div>
                                              <div className="dpv-subproject-meta">
                                                <b>{gwFromMw(proj.capacity_mw)} GW</b>
                                                <span className="dpv-coord-inline">
                                                  {proj.latitude.toFixed(4)}°N, {proj.longitude.toFixed(4)}°E
                                                </span>
                                                {proj.source_url ? (
                                                  <a
                                                    className="dpv-county-src-link"
                                                    href={proj.source_url}
                                                    target="_blank"
                                                    rel="noopener noreferrer"
                                                    title={proj.source_title || proj.source}
                                                  >
                                                    {sourceLabelShort(proj.source)} ↗
                                                  </a>
                                                ) : (
                                                  <span className="dpv-coord-inline">{sourceLabelShort(proj.source)}</span>
                                                )}
                                              </div>
                                            </div>
                                          ))}
                                        </div>
                                      ) : (
                                        <div className="dpv-drill-state">暂无可展示的项目明细</div>
                                      )}
                                    </div>
                                  </td>
                                </tr>
                              )}
                            </Fragment>
                          );
                        })}
                        {visibleCounties.length === 0 && (
                          <tr>
                            <td colSpan={7} className="dpv-drill-state">
                              当前筛选条件下暂无匹配区县
                            </td>
                          </tr>
                        )}
                      </tbody>
                    </table>
                  </div>

                  {filteredCounties.length > 20 && (
                    <div className="dpv-expand-bar">
                      <button
                        type="button"
                        className="dpv-expand-btn"
                        onClick={() => setShowAllCounties((v) => !v)}
                      >
                        {showAllCounties
                          ? '收起至前 20 个区县'
                          : `展开查看该范围全部 ${filteredCounties.length} 个区县`}
                      </button>
                    </div>
                  )}
                </>
              ) : (
                <div className="outlook-station-table-wrap dpv-table-wrap">
                  {provProjectsLoading && !activeProvProjects ? (
                    <div className="dpv-drill-state">正在加载 {drillProvince} 有名有坐标分布式光伏项目…</div>
                  ) : (
                    <table className="outlook-station-table dpv-table dpv-proj-table">
                      <thead>
                        <tr>
                          <th>排名</th>
                          <th>项目名称 / 类别</th>
                          <th>所属市县</th>
                          <th>装机容量</th>
                          <th>精确坐标</th>
                          <th>信息来源</th>
                        </tr>
                      </thead>
                      <tbody>
                        {filteredProvProjects.slice(0, 60).map((proj, pIdx) => (
                          <tr key={proj.id}>
                            <td className="dpv-rank">{String(pIdx + 1).padStart(2, '0')}</td>
                            <td>
                              <div className="dpv-county-title">
                                <span className="dpv-proj-cat-tag">{categoryLabel(proj.category)}</span>
                                <strong>{proj.name}</strong>
                              </div>
                            </td>
                            <td>
                              <span className="dpv-sub-split">
                                {proj.city.replace(/市$/, '')} · {proj.county}
                              </span>
                            </td>
                            <td>
                              <b className="outlook-table-number">{gwFromMw(proj.capacity_mw)} GW</b>
                            </td>
                            <td>
                              <span className="dpv-coord-inline">
                                {proj.latitude.toFixed(4)}°N, {proj.longitude.toFixed(4)}°E
                              </span>
                            </td>
                            <td>
                              {proj.source_url ? (
                                <a
                                  className="dpv-county-src-link"
                                  href={proj.source_url}
                                  target="_blank"
                                  rel="noopener noreferrer"
                                  title={proj.source_title || proj.source}
                                >
                                  {sourceLabelShort(proj.source)} ↗
                                </a>
                              ) : (
                                <span className="dpv-coord-inline">{sourceLabelShort(proj.source)}</span>
                              )}
                            </td>
                          </tr>
                        ))}
                        {filteredProvProjects.length === 0 && (
                          <tr>
                            <td colSpan={6} className="dpv-drill-state">
                              {drillProvince}当前筛选条件下暂无已归档有名分布式项目
                            </td>
                          </tr>
                        )}
                      </tbody>
                    </table>
                  )}
                </div>
              )}
            </>
          )}
        </div>
      )}

      {filteredProvinces.length > 12 && (
        <div className="dpv-expand-bar">
          <button type="button" className="dpv-expand-btn" onClick={() => setShowAll((v) => !v)}>
            {showAll
              ? '收起至前 12 省'
              : `展开查看全部 ${filteredProvinces.length} 个省级行政区`}
          </button>
        </div>
      )}
    </section>
  );
}


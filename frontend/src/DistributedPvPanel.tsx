import { useMemo, useState } from 'react';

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
  province_count: number;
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

const REGION_TABS = ['全部', '华东', '华北', '华中', '华南', '西南', '东北', '西北'];

const fmtMw = (kw: number | undefined) => (kw == null ? '—' : (kw / 1000).toFixed(1));
const fmtGw = (gw: number | undefined, d = 2) => (gw == null ? '—' : gw.toFixed(d));

export default function DistributedPvPanel({
  distributed,
  timeIndex,
  timeLabelText,
}: {
  distributed: DistributedPvPayload;
  timeIndex: number;
  timeLabelText: string;
}) {
  const [regionFilter, setRegionFilter] = useState('全部');
  const [showAll, setShowAll] = useState(false);

  const selectedPt = distributed.series[Math.min(timeIndex, Math.max(0, distributed.series.length - 1))];
  const filteredProvinces = useMemo(() => {
    const base =
      regionFilter === '全部'
        ? distributed.provinces
        : distributed.provinces.filter((p) => p.region === regionFilter);
    return base;
  }, [distributed.provinces, regionFilter]);

  const visibleProvinces = showAll ? filteredProvinces : filteredProvinces.slice(0, 12);
  const maxDistGw = Math.max(...distributed.provinces.map((p) => p.distributed_pv_gw), 1);

  return (
    <section className="outlook-card dpv-card" aria-label="全国独立分布式光伏监测">
      <div className="outlook-card-head dpv-head">
        <div>
          <span className="outlook-card-kicker dpv-kicker">
            DISTRIBUTED PV · 独立台账（不混入集中式场站库）
          </span>
          <h2>全国分布式光伏装机与 24h 出力预测</h2>
        </div>
        <div className="dpv-meta">
          <span className="dpv-period-badge">
            能源局 {distributed.period} 口径 · {distributed.province_count} 省
          </span>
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
        6 MW 以下户用及工商业屋顶光伏免办发电业务许可，因此独立于集中式单站目录管理；基于国家能源局分省统计与四模型辐照度集合，补齐全国真实新能源发电与午间净负荷曲线。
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
          <span>2026 前三季度新增分布式</span>
          <strong>
            +{fmtGw(distributed.ytd_new_distributed_gw)} <small>GW</small>
          </strong>
          <em>
            户用 +{fmtGw(distributed.ytd_new_household_gw, 1)} · 工商业 +
            {fmtGw(distributed.ytd_new_commercial_gw, 1)} GW
          </em>
        </div>
        <div className="dpv-kpi dpv-kpi-accent">
          <span>{timeLabelText} 分布式预测出力</span>
          <strong>
            {fmtMw(selectedPt?.p50_kw ?? distributed.current_kw)} <small>MW</small>
          </strong>
          <em>24h 峰值 {fmtMw(distributed.peak_kw)} MW（0.92 屋顶倾角折算）</em>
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
            </tr>
          </thead>
          <tbody>
            {visibleProvinces.map((p, idx) => {
              const pt = p.series[Math.min(timeIndex, Math.max(0, p.series.length - 1))];
              const curKw = pt?.p50_kw ?? p.current_kw;
              const barPct = Math.max(2, (p.distributed_pv_gw / maxDistGw) * 100);
              const commRatio = p.distributed_pv_gw > 0 ? (p.commercial_pv_gw / p.distributed_pv_gw) * 100 : 50;
              return (
                <tr key={p.province}>
                  <td className="dpv-rank">{String(idx + 1).padStart(2, '0')}</td>
                  <td>
                    <strong className="dpv-prov-name">{p.province.replace(/省|市|自治区|壮族|回族|维吾尔/g, '')}</strong>
                    <span className="dpv-reg-tag">{p.region}</span>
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
                    <b className="outlook-table-number dpv-mw">{fmtMw(curKw)} MW</b>
                  </td>
                  <td>
                    <span className="outlook-table-muted">{fmtMw(p.peak_kw)} MW</span>
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>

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

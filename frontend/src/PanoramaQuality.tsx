import { useEffect, useRef } from 'react';
import { usePanoramaData } from './usePanoramaData';
import type { GridDispatchPayload } from './GridDispatchPanel';
import { fmt, shortTime } from './energyPanoramaUtils';
import { Icon, StateMessage } from './PanoramaUI';

type Verification = {
  summary: {
    evaluated_dates: number; evaluated_samples: number; price_samples?: number;
    price_mae_median: number | null; p10_p90_cov_median: number | null;
    r_net_load_median: number | null; peak_hour_mae: number | null;
  };
};

export default function PanoramaQuality({ grid, index, pricing, onClose, replayNote }: {
  replayNote?: string; grid: GridDispatchPayload; index: number; pricing: boolean; onClose: () => void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const report = usePanoramaData<Verification>('/api/grid/verification?' + new URLSearchParams({
    days: '30', model: grid.model, engine_version: grid.engine_version || 'current',
  }));
  const operations = grid.corridors.map(c => c.operations?.find(row => row.index === index));
  const limits = operations.filter((r, i) => grid.corridors[i].hourly_gw[index] < 0 ?
    r?.reverse_gw != null && !r.reverse_samples : r?.forward_gw != null && !r.forward_samples);
  const meta = grid.ensemble_meta;
  const sample = report.data?.summary;
  const atHour = meta?.hourly_weights?.[index];
  const models = atHour ? Object.keys(atHour) : meta?.available_models || [grid.model];
  const active = meta?.hourly_model_count?.[index] ?? models.length;
  const hydro = grid.hydro_nuclear;
  const quality = grid.weather_quality;
  const count = models.reduce((n, m) => n + ((quality?.by_model?.[m] ?? quality)?.nearest_points ?? 0), 0);
  const diagnostics = grid.dispatch_diagnostics;
  const reserve = models.filter(m => ((diagnostics?.by_model?.[m] ?? diagnostics)?.reserve_shortfall_gwh ?? 0) > 0);
  const reduced = models.filter(m => ((diagnostics?.by_model?.[m] ?? diagnostics)?.must_run_reduction_gwh ?? 0) > 0);
  useEffect(() => {
    const el = dialog.current!;
    el.showModal();
    return () => el.close();
  }, []);
  return <dialog ref={dialog} className="ep-quality" aria-labelledby="ep-quality-title" onCancel={onClose}
    onClick={e => { if (e.target === dialog.current) onClose(); }}>
    <section>
      <div className="ep-row"><h2 id="ep-quality-title">数据与精度</h2><button className="ep-icon" aria-label="关闭数据与精度" onClick={onClose}><Icon name="close" size={20}/></button></div>
      {replayNote && <p className="ep-warn">{replayNote}</p>}
      <h3>日前电价复盘 · 近 30 天</h3>
      {report.error ? <StateMessage retry={report.retry}>复盘加载失败</StateMessage> : !sample ? <StateMessage>正在读取复盘…</StateMessage> :
        <><div className="ep-quality-kpis">
          <div><span>已评估交易日</span><b>{sample.evaluated_dates} 天</b></div>
          <div><span>有效电价样本</span><b>{sample.price_samples ?? (sample.evaluated_samples === 0 ? 0 : '—')} 组</b></div>
          <div><span>平均绝对误差中位数</span><b>{sample.price_samples ? fmt(sample.price_mae_median) : '—'} 元/MWh</b></div>
          <div><span>预测区间覆盖率中位数</span><b>{sample.price_samples ? fmt(sample.p10_p90_cov_median) : '—'} %</b></div>
        </div>
        <p>{sample.price_samples ? '按交易区和交易日配对，区间取 P10 至 P90，统计日前 08:00 前锁定的预测。' : '尚无可核验的日前电价样本。'}负荷、风光出力和潮流为模型推演，缺少独立实测对照。</p></>}
      {pricing && <><h3>日前电价与储能</h3>
        <p>最大价差取同一小时可比交易区 P50 的最高值与最低值之差。无历史价的交易区不参与比较。冷启动估计在“全部报价”中单独标明。</p>
        <p>按 P50 分时电价优化充放电，计入效率和折旧。压力筛选将充电价向 P90、放电价向 P10 各移动 35%，只保留净收益仍为正的方案。未计实际成交差异。</p></>}
      <h3>调度推演 · {shortTime(grid.times[index])}</h3>
      <div className="ep-quality-kpis">
        <div><span>集中式风光场站</span><b>{grid.station_count.toLocaleString('zh-CN')} 座</b></div>
        <div><span>分布式光伏区县</span><b>{grid.county_count.toLocaleString('zh-CN')} 个</b></div>
        <div><span>代表气象点</span><b>{grid.grid_point_count} 个</b></div>
        <div><span>当前分时限额</span><b>{limits.length} / {grid.corridors.length} 条</b></div>
        <div><span>当前交易计划</span><b>{operations.filter(r => r?.plan_gw != null).length} / {grid.corridors.length} 条</b></div>
        <div><span>调度网络</span><b>{grid.nodes.length} 节点 · {grid.corridors.length} 通道</b></div>
      </div>
      <p>场站按装机与空间分组，代表点驱动风光功率。负荷按天气和时段估计，跨区交换按输电限额及线损优化。{grid.province_net_gw ? '省间送出按送端计量，受入扣除模型线损。' : '旧版快照按送端计量。'}{grid.capacity_alignment ? ` 装机按国家能源局 ${grid.capacity_alignment.period} 分省口径补齐缺口（风电 ${fmt(grid.capacity_alignment.aligned_wind_gw, 0)} GW / 集中光伏 ${fmt(grid.capacity_alignment.aligned_solar_cent_gw, 0)} GW / 分布式 ${fmt(grid.capacity_alignment.solar_dpv_gw, 0)} GW），调度纳入煤电多日开机承诺与爬坡、供热机组日内深调及区域非同步渗透率（SNSP）稳定上限。` : ''}</p>
      <h3>地图与统计口径</h3>
      <p>箭头指向受端。全国图优先显示送电功率较大的省间通道，每个受端省区选一条。受入来源按跨省流入总量计算，省内通道不参与。</p>
      <p>输电瓶颈从当前高载通道中筛选，要求该方向的限额具有正边际价值，融合时至少一半模式权重支持。逐条把非零限额提高 10%，重算整个预报时段。优先展示减少缺供、减少弃电的通道，其余按当前约束的边际价值排序。电量是全国模拟变化，不能相加。调度成本使用相对权重。</p>
      <p>省域颜色表示净送受，箭头指向受端，线宽表示输电功率。负载率按当时方向的有效限额计算，达到 70% 标为紧张，达到 90% 计为高载。零限额时不计入可评通道。缺少分时资料时按历史同小时或模型可用率估算限额。省区统计包含以本省为端点的高载通道，省内通道只计一次。灰色表示无可比数据或交易区与省界不一致。风光消纳视图色阶覆盖 ≤70% 至 100%，多节点拆分省区（新疆、甘肃、内蒙古、河北、江苏、广东）的省域数值为全省加权消纳率，送端基地约束可在悬浮提示或省区详情的“调度节点”中查看。</p>
      <p>地形晕渲采用 <a href="https://coastwatch.pfeg.noaa.gov/erddap/griddap/etopo180.html" target="_blank" rel="noreferrer">NOAA ETOPO1</a>（Amante 与 Eakins，2009）。连线示意节点间的电力交换。</p>
      <h3>{meta ? '多模型融合' : '气象来源'} · 该时刻 {active} 个模型</h3>
      <div className="ep-sources">{models.map(m => <div key={m}>
        <b>{m.toUpperCase()}</b>
        <span>生成于 {shortTime(meta?.source_times?.[m] || (!meta ? grid.generated_at : null))}</span>
        {meta && <span>{!atHour && '基础'}权重 {fmt((atHour || meta.weights)[m] * 100, 1)}%</span>}
      </div>)}</div>
      {meta && <p>{meta.weight_source === 'prior' ? '采用先验权重' : '按历史复盘调整权重'}，逐小时按可用模型重新分配。融合值为场景均值，不能直接用作设备充放电指令。</p>}
      {count > 0 && <p className="ep-warn">{count} 个模型气象点使用邻近点补齐。</p>}
      {reserve.length > 0 && <p className="ep-warn">{reserve.join('、').toUpperCase()} 场景期末储能低于目标储备。</p>}
      {reduced.length > 0 && <p className="ep-warn">{reduced.join('、').toUpperCase()} 场景常规电源出力曾低于最小运行目标。</p>}
      {hydro && <p>水情参考 {(meta?.hydrology_model || grid.model).toUpperCase()} 场景{hydro.runoff_is_baseline ? '，径流使用气候基线' : ''}。核电按月度可用率估计。</p>}
    </section>
  </dialog>;
}

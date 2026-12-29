import { useEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import type { GridDispatchPayload } from './GridDispatchPanel';
import type { MapLayers } from './EnergyPanoramaMap';
import {
  MAP_VIEWS, entityKey, entityName, formatCstClock, priceAt, queryPanoramaSearch, type AssetPoint, type FlowRow, type MapView,
  type ProvinceRow, type SearchCandidate,
} from './energyPanoramaUtils';
import { byNet, impactText, numberText, priceRanking, renewableRanking } from './panoramaInsights';
import { flowName } from './panoramaMapData';
import CustomSelect from './CustomSelect';
import { Icon, StateMessage } from './PanoramaUI';

export function Popup({ title, onClose, children }: {
  title: string; onClose: () => void; children: ReactNode;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const el = dialog.current!;
    el.showModal();
    el.querySelector('input')?.focus();
    return () => el.close();
  }, []);
  return <dialog ref={dialog} aria-label={title} className="ep-popup" onCancel={onClose}
    onClick={e => { if (e.target === dialog.current) onClose(); }}>
    <div>
      <div className="ep-row"><h2>{title}</h2>
        <button aria-label="关闭" className="ep-icon" onClick={onClose}><Icon name="close" size={20}/></button>
      </div>
      {children}
    </div>
  </dialog>;
}

type DirectoryItem = SearchCandidate & { value?: string };

function directory(view: MapView | 'routes', rows: ProvinceRow[], flows: FlowRow[], time: string, impactMode?: boolean): DirectoryItem[] {
  if (view === 'routes') return flows.map(f => ({
    entity: f.entity, badge: '通道', subtitle: flowName(f),
    value: impactMode && f.impact ? f.impact.label + (f.impact.energy != null ? '　' + impactText(f) + ' GWh' : '') :
      numberText(Math.abs(f.flow), 2) + ' GW　' + (f.inactive ? f.limitLabel : f.loading == null ? '负载未知' : numberText(f.loading) + '%'),
  }));
  if (view === 'price') {
    const ranked = priceRanking(rows, time).map(({ entity, value, market }) => ({
      entity, badge: '交易区', subtitle: market.name + (market.calibration_mode === 'online_ridge_supply_stack' ? '' : ' · 冷启动'),
      value: numberText(value) + ' 元/MWh',
    }));
    const missing = rows.flatMap(row => row.markets.filter(m => !priceAt(m, time)).map(m => ({
      entity: { ...row.entity, area: m.area_code }, badge: '交易区', subtitle: m.name, value: '暂无可比报价',
    })));
    return [...ranked, ...missing];
  }
  if (view === 'renewable') {
    const cut = rows.some(r => r.curtail > 0);
    const ranked = renewableRanking(rows, cut);
    return [...ranked, ...rows.filter(r => !ranked.includes(r))].map(r => {
      const sub = r.worstNode && r.util != null && r.worstNode.util < r.util - 0.5
        ? ' · ' + r.worstNode.node.name + ' ' + numberText(r.worstNode.util) + '%'
        : ' · ' + (cut ? '弃电' : '出力');
      return {
        entity: r.entity, badge: '省区', subtitle: r.short + sub,
        value: numberText(cut ? r.curtail : r.output, 2) + ' GW　' + (r.util == null ? '—' : numberText(r.util) + '%'),
      };
    });
  }
  return byNet(rows).map(r => ({ entity: r.entity, badge: '省区', subtitle: r.short,
    value: r.net === 0 ? '送受平衡' : (r.net > 0 ? '净送出 ' : '净受入 ') + numberText(Math.abs(r.net), 2) + ' GW' }));
}

export function PanoramaDirectory({ impactMode, search, view, grid, time, points, rows, flows, error, retry, onPick, onClose }: {
  impactMode?: boolean; search: boolean; view: MapView | 'routes'; grid: GridDispatchPayload; time: string; points: AssetPoint[];
  rows: ProvinceRow[]; flows: FlowRow[]; error: string; retry: () => void;
  onPick: (item: SearchCandidate) => void; onClose: () => void;
}) {
  const [query, setQuery] = useState('');
  const [cursor, setCursor] = useState(0);
  const results = useRef<HTMLDivElement>(null);
  const items = useMemo(() => {
    if (search && query.trim()) return queryPanoramaSearch(query, grid, points, 40) as DirectoryItem[];
    const q = query.trim().toLowerCase();
    return directory(search ? 'exchange' : view, rows, flows, time, impactMode)
      .filter(item => !q || (item.subtitle + entityName(item.entity)).toLowerCase().includes(q));
  }, [query, search, grid, points, view, rows, flows, time, impactMode]);
  useEffect(() => {
    results.current?.children[cursor]?.scrollIntoView({ block: 'nearest' });
  }, [cursor, items]);
  const title = search ? '搜索省区、通道、场站' : view === 'price' ? '全部报价' : view === 'routes' ? (impactMode ? '限额提高 10% · 本批 ' + grid.times.length + ' 小时' : '通道清单') : '全部省区';
  const prompt = view === 'routes' ? '搜索通道' : '搜索' + title.slice(2);
  return <Popup title={title} onClose={onClose}>
    <input type="search" value={query} role="combobox" aria-label={search ? '搜索省区、通道、节点、流域或场站' : prompt}
      aria-expanded="true" aria-controls="ep-results" aria-autocomplete="list" aria-activedescendant={items[cursor] ? 'ep-result-' + cursor : undefined}
      autoComplete="off" placeholder={search ? '输入省区、通道、节点、流域或场站名称' : prompt}
      onChange={e => { setQuery(e.target.value); setCursor(0); }}
      onKeyDown={e => {
        if (e.nativeEvent.isComposing) return;
        if (e.key === 'Enter' && items[cursor]) onPick(items[cursor]);
        if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
          e.preventDefault();
          setCursor(i => items.length ? (i + items.length + (e.key === 'ArrowDown' ? 1 : -1)) % items.length : 0);
        }
      }}/>
    <div className="ep-results" id="ep-results" ref={results} role="listbox">
      {items.map((item, i) => <button key={entityKey(item.entity) + i} id={'ep-result-' + i} role="option"
        aria-selected={i === cursor} onClick={() => onPick(item)} title={entityName(item.entity)}>
        {item.value ? <><span>{item.subtitle}</span><strong>{item.value}</strong></> :
          <><span>{entityName(item.entity)}</span><small>{item.badge} · {item.subtitle}</small></>}
      </button>)}
    </div>
    {search && error ? <StateMessage retry={retry}>场站台账加载失败</StateMessage> : !items.length &&
      <StateMessage>{search && !points.length ? '正在搜索场站…' : '未找到匹配项'}</StateMessage>}
  </Popup>;
}

export function Layers({ view, layers, overview, option, onChange, onView, children, time, days, onDay, stop }: {
  overview: boolean; option: string;
  view: MapView; layers: MapLayers; onChange: (layers: MapLayers) => void; onView: (view: MapView) => void;
  children: ReactNode; time: string; days: string[]; onDay: (day: string) => void; stop: () => void;
}) {
  const [open, setOpen] = useState(false);
  const host = useRef<HTMLDivElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const label = view === 'weather' || view === 'assets' ? MAP_VIEWS[view] : '图层';
  useEffect(() => { setOpen(false); }, [option, time]);
  useEffect(() => {
    if (!open) return;
    const close = (e: Event) => {
      const target = e.target as Element | null;
      if (target && (host.current?.contains(target) || target.closest?.('.qc-select-menu'))) return;
      setOpen(false);
    };
    const escape = (e: KeyboardEvent) => {
      if (e.key !== 'Escape') return;
      if (document.querySelector('.qc-select-menu')) return;
      e.preventDefault(); setOpen(false); trigger.current?.focus();
    };
    document.addEventListener('pointerdown', close);
    document.addEventListener('focusin', close);
    document.addEventListener('keydown', escape);
    return () => {
      document.removeEventListener('pointerdown', close);
      document.removeEventListener('focusin', close);
      document.removeEventListener('keydown', escape);
    };
  }, [open]);
  const checkbox = (key: keyof MapLayers, label: string) => <label>{label}
    <input type="checkbox" checked={layers[key]} onChange={e => onChange({ ...layers, [key]: e.target.checked })}/>
  </label>;
  return <div ref={host} className="ep-layer-host">
    <button ref={trigger} className="ep-layer-trigger" aria-expanded={open} aria-label="图层设置"
      title={label} onClick={() => { stop(); setOpen(!open); }}>
      <Icon name="models"/><span>{label}</span><Icon name="down" size={13}/>
    </button>
    {open && <div className="ep-layer-menu">
      {view === 'price' && days.length > 0 && <div className="ep-layer-select-row">
        <span>交易日</span>
        <CustomSelect
          size="sm"
          align="right"
          ariaLabel="交易日"
          searchable={days.length >= 8}
          searchPlaceholder="搜索日期…"
          menuMinWidth={136}
          value={formatCstClock(time).dayKey}
          onChange={onDay}
          options={days.map(d => ({ value: d, label: d }))}
        />
      </div>}
      {children}
      {view === 'exchange' && checkbox('routes', '输电通道')}
      {view === 'exchange' && checkbox('nodes', '调度节点')}
      {view !== 'weather' && checkbox('terrain', '地形阴影')}
      {overview && checkbox('labels', '更多地名')}
      {view === 'weather' && option !== 'basin' && checkbox('night', '昼夜阴影')}
      <div className="ep-layer-links">
        <button aria-pressed={view === 'assets'} onClick={() => { setOpen(false); onView('assets'); }}><Icon name="assets"/>电源分布</button>
        <button aria-pressed={view === 'weather'} onClick={() => { setOpen(false); onView('weather'); }}><Icon name="weather"/>气象水情</button>
      </div>
    </div>}
  </div>;
}

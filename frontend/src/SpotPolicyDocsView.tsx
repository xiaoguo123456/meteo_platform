import { useMemo, useState } from 'react';
import CardHeader from './components/CardHeader';
import type {
  NationalPolicyDoc,
  ProvinceRuleItem,
  ProvincialPolicyDoc,
} from './spotRulesCalc';

interface Props {
  nationalDocs: NationalPolicyDoc[];
  provinces: ProvinceRuleItem[];
  regions: string[];
  updatedAt: string;
  activeDocKey: string;
  onSelectDoc: (docKey: string) => void;
  onOpenCalc: (opts?: { areaCode?: string; calcTab?: '136' | '114' }) => void;
  onOpenPrice?: (areaCode: string) => void;
}

function fmtNum(v: number | null | undefined, digits = 1): string {
  if (v == null || !Number.isFinite(v)) return '—';
  return v.toFixed(digits);
}

function statusTagClass(code?: string): string {
  if (code === 'enacted') return 'rules-tag-formal';
  if (code === 'draft' || code === 'revising') return 'rules-tag-warn';
  return 'rules-tag-continuous';
}

function storageStatusText(status?: string): { label: string; cls: string } {
  if (status === 'enacted') return { label: '省级已印发', cls: 'rules-tag-formal' };
  if (status === 'draft') return { label: '省级征求意见', cls: 'rules-tag-warn' };
  return { label: '暂按国家 114 参考', cls: 'rules-tag-neutral' };
}

function fallbackProvincialDocs(prov: ProvinceRuleItem): ProvincialPolicyDoc[] {
  if (prov.policy_docs && prov.policy_docs.length > 0) return prov.policy_docs;
  return (prov.policy_refs ?? []).map((ref) => ({
    ref,
    title: ref,
    category: ref.includes('储能') || ref.includes('容量') ? '114 储能容量' : '政策依据',
    status: ref.includes('征求意见') ? '征求意见' : ref.includes('公示') ? '公开公示' : '正式印发',
    status_code: ref.includes('征求意见') ? 'draft' : ref.includes('公示') ? 'notice' : 'enacted',
  }));
}

export default function SpotPolicyDocsView({
  nationalDocs,
  provinces,
  regions,
  updatedAt,
  activeDocKey,
  onSelectDoc,
  onOpenCalc,
  onOpenPrice,
}: Props) {
  const [search, setSearch] = useState('');
  const [collapsedRegions, setCollapsedRegions] = useState<Record<string, boolean>>({});
  const [copiedId, setCopiedId] = useState('');
  const [rawCollapsed, setRawCollapsed] = useState(false);

  const kw = search.trim().toLowerCase();

  const filteredNational = useMemo(() => {
    if (!kw) return nationalDocs;
    return nationalDocs.filter((d) => {
      const hay = [
        d.short_title,
        d.title,
        d.doc_no,
        d.badge,
        d.summary,
        ...d.key_points.map((k) => `${k.tag} ${k.title} ${k.detail}`),
      ]
        .join(' ')
        .toLowerCase();
      return hay.includes(kw);
    });
  }, [nationalDocs, kw]);

  const groupedProvinces = useMemo(() => {
    const matches = kw
      ? provinces.filter((p) => {
          const refs = (p.policy_refs ?? []).join(' ');
          const hay = `${p.name} ${p.slug} ${p.region} ${p.grid_operator} ${p.mech_136.status_note} ${p.mech_136.stock_ratio_note} ${p.storage_114.policy_label} ${p.storage_114.note} ${p.two_rules.key_note} ${refs}`.toLowerCase();
          return hay.includes(kw);
        })
      : provinces;

    return regions
      .map((region) => ({
        region,
        items: matches.filter((p) => p.region === region),
      }))
      .filter((g) => g.items.length > 0);
  }, [provinces, regions, kw]);

  const activeNational = useMemo(() => {
    if (activeDocKey.startsWith('prov-')) return null;
    return nationalDocs.find((d) => d.id === activeDocKey) ?? (!activeDocKey ? nationalDocs[0] ?? null : null);
  }, [nationalDocs, activeDocKey]);

  const activeProvince = useMemo(() => {
    if (!activeDocKey.startsWith('prov-')) {
      return activeNational ? null : provinces[0] ?? null;
    }
    const slug = activeDocKey.slice(5);
    return provinces.find((p) => p.slug === slug || p.area_code === slug) ?? provinces[0] ?? null;
  }, [provinces, activeDocKey, activeNational]);

  const copyText = (id: string, text: string) => {
    if (!navigator.clipboard?.writeText) return;
    void navigator.clipboard.writeText(text).then(() => {
      setCopiedId(id);
      window.setTimeout(() => setCopiedId((prev) => (prev === id ? '' : prev)), 1600);
    });
  };

  const toggleRegion = (region: string) => {
    setCollapsedRegions((prev) => ({ ...prev, [region]: !prev[region] }));
  };

  const handleSelect = (key: string) => {
    setRawCollapsed(false);
    onSelectDoc(key);
  };

  const totalMatches = filteredNational.length + groupedProvinces.reduce((sum, g) => sum + g.items.length, 0);

  return (
    <div className="rules-docs-layout">
      <aside className="rules-docs-sidebar" aria-label="政策解读与原文目录">
        <div className="rules-docs-search">
          <input
            type="search"
            className="rules-docs-search-input"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            placeholder="搜索文号、省份或关键词…"
            aria-label="搜索政策文档"
          />
          {search && (
            <button
              type="button"
              className="rules-docs-search-clear"
              aria-label="清空搜索"
              onClick={() => setSearch('')}
            >
              ×
            </button>
          )}
        </div>

        <nav className="rules-docs-nav">
          {totalMatches === 0 ? (
            <div className="rules-docs-empty">未匹配到相关政策或省份</div>
          ) : (
            <>
              {filteredNational.length > 0 && (
                <div className="rules-docs-group">
                  <div className="rules-docs-group-title">
                    <span>国家顶层纲领</span>
                    <span className="rules-docs-group-count">{filteredNational.length}</span>
                  </div>
                  <div className="rules-docs-group-list">
                    {filteredNational.map((doc) => {
                      const isActive = activeNational?.id === doc.id;
                      return (
                        <button
                          key={doc.id}
                          type="button"
                          className={`rules-docs-item${isActive ? ' active' : ''}`}
                          aria-current={isActive ? 'page' : undefined}
                          onClick={() => handleSelect(doc.id)}
                        >
                          <span className="rules-docs-item-title">{doc.short_title}</span>
                          <span className="rules-docs-item-tag">
                            {doc.original_text_mode === 'full' ? '全文' : '节录'}
                          </span>
                        </button>
                      );
                    })}
                  </div>
                </div>
              )}

              {groupedProvinces.length > 0 && (
                <div className="rules-docs-region-section">
                  <div className="rules-docs-group-title">
                    <span>分省细则与政策依据</span>
                    <span className="rules-docs-group-count">
                      {groupedProvinces.reduce((sum, g) => sum + g.items.length, 0)} 省
                    </span>
                  </div>

                  {groupedProvinces.map(({ region, items }) => {
                    const collapsed = !kw && Boolean(collapsedRegions[region]);
                    return (
                      <div key={region} className="rules-docs-group">
                        <button
                          type="button"
                          className="rules-docs-region-head"
                          aria-expanded={!collapsed}
                          onClick={() => toggleRegion(region)}
                        >
                          <span>{region}</span>
                          <span className="rules-docs-region-right">
                            <span className="rules-docs-group-count">{items.length}</span>
                            <span className={`rules-docs-caret${collapsed ? ' collapsed' : ''}`} aria-hidden="true">
                              ▾
                            </span>
                          </span>
                        </button>
                        {!collapsed && (
                          <div className="rules-docs-group-list">
                            {items.map((p) => {
                              const docKey = `prov-${p.slug}`;
                              const isActive = activeProvince?.slug === p.slug;
                              const refCount = (p.policy_docs ?? p.policy_refs ?? []).length;
                              return (
                                <button
                                  key={p.area_code}
                                  type="button"
                                  className={`rules-docs-item${isActive ? ' active' : ''}`}
                                  aria-current={isActive ? 'page' : undefined}
                                  onClick={() => handleSelect(docKey)}
                                >
                                  <span className="rules-docs-item-title">{p.name}</span>
                                  <span className="rules-docs-item-meta">
                                    {p.spot.allows_negative && <span className="rules-docs-neg-dot" title="允许负电价" />}
                                    <span className="rules-docs-item-tag">{refCount} 份</span>
                                  </span>
                                </button>
                              );
                            })}
                          </div>
                        )}
                      </div>
                    );
                  })}
                </div>
              )}
            </>
          )}
        </nav>
      </aside>

      <article className="rules-docs-main">
        {activeNational && (
          <>
            <section className="rules-card">
              <div className="rules-doc-breadcrumb">
                <span>政策解读与原文库</span>
                <span>/</span>
                <span>国家顶层纲领</span>
                <span>/</span>
                <strong>{activeNational.badge}</strong>
              </div>

              <div className="rules-doc-head">
                <div className="rules-doc-title-wrap">
                  <h2 className="rules-doc-h2">{activeNational.title}</h2>
                  <div className="rules-doc-badges">
                    <span className={`rules-tag ${statusTagClass(activeNational.status_code)}`}>
                      {activeNational.status}
                    </span>
                    <span className="rules-tag rules-tag-neutral">
                      {activeNational.original_text_mode === 'full' ? '已收录完整正文' : '通知正文 + 核心条款'}
                    </span>
                  </div>
                </div>
                {activeNational.calc_tab && (
                  <button
                    type="button"
                    className="rules-doc-cta"
                    onClick={() => onOpenCalc({ calcTab: activeNational.calc_tab! })}
                  >
                    进入 {activeNational.calc_tab} 号文测算器 →
                  </button>
                )}
              </div>

              <p className="rules-doc-lead">{activeNational.summary}</p>

              <div className="rules-doc-meta-box">
                <div className="rules-doc-meta-main">
                  <span className="rules-doc-no-badge">文号</span>
                  <code className="rules-doc-no">{activeNational.doc_no}</code>
                  <div className="rules-doc-meta-actions">
                    <button
                      type="button"
                      className={`rules-row-btn${copiedId === `docno-${activeNational.id}` ? ' copied' : ''}`}
                      onClick={() => copyText(`docno-${activeNational.id}`, activeNational.doc_no)}
                    >
                      {copiedId === `docno-${activeNational.id}` ? '已复制' : '复制文号'}
                    </button>
                    {activeNational.official_links.map((link) => (
                      <a
                        key={link.url}
                        className="rules-ext-link"
                        href={link.url}
                        target="_blank"
                        rel="noreferrer"
                      >
                        {link.label} ↗
                      </a>
                    ))}
                  </div>
                </div>
                <div className="rules-doc-meta-foot">
                  <span className="rules-doc-meta-kv">
                    <em>发文机关</em>
                    <strong>{activeNational.issuer}</strong>
                  </span>
                  <span className="rules-doc-meta-kv">
                    <em>印发日期</em>
                    <strong className="mono">{activeNational.issued_date}</strong>
                  </span>
                  {activeNational.published_date && (
                    <span className="rules-doc-meta-kv">
                      <em>公开日期</em>
                      <strong className="mono">{activeNational.published_date}</strong>
                    </span>
                  )}
                </div>
              </div>
            </section>

            <section className="rules-card" aria-label="核心要点解读">
              <CardHeader
                kicker="KEY TAKEAWAYS"
                title="核心要点解读"
                meta={`共 ${activeNational.key_points.length} 项核心口径`}
              />
              <div className="rules-kp-list">
                {activeNational.key_points.map((kp, idx) => (
                  <div key={kp.title} className="rules-kp-item">
                    <div className="rules-kp-top">
                      <div className="rules-kp-title-row">
                        <span className="rules-kp-idx">{String(idx + 1).padStart(2, '0')}</span>
                        <span className="rules-tag rules-tag-continuous">{kp.tag}</span>
                        <h3>{kp.title}</h3>
                      </div>
                      <span className="rules-kp-clause">{kp.clause_ref}</span>
                    </div>
                    <p className="rules-kp-detail">{kp.detail}</p>
                    {kp.calc_link && (
                      <div className="rules-kp-calc">
                        <span>测算口径映射</span>
                        <strong>{kp.calc_link}</strong>
                      </div>
                    )}
                  </div>
                ))}
              </div>
            </section>

            <section className="rules-card" aria-label="原始政策文件">
              <CardHeader
                kicker="ORIGINAL DOCUMENT"
                title="原始政策文件"
                meta={activeNational.doc_no}
                actions={
                  <div className="rules-orig-actions">
                    <button
                      type="button"
                      className={`rules-row-btn${copiedId === `full-${activeNational.id}` ? ' copied' : ''}`}
                      onClick={() =>
                        copyText(
                          `full-${activeNational.id}`,
                          activeNational.original_sections
                            .map((s) => `${s.heading}\n${s.paragraphs.join('\n')}`)
                            .join('\n\n'),
                        )
                      }
                    >
                      {copiedId === `full-${activeNational.id}` ? '已复制全文' : '复制全文'}
                    </button>
                    <button
                      type="button"
                      className="rules-row-btn"
                      onClick={() => setRawCollapsed((v) => !v)}
                    >
                      {rawCollapsed ? '展开正文' : '收起正文'}
                    </button>
                  </div>
                }
              />

              {activeNational.original_note && (
                <div className="rules-orig-banner">
                  <span>{activeNational.original_note}</span>
                  {activeNational.official_links[0] && (
                    <a href={activeNational.official_links[0].url} target="_blank" rel="noreferrer">
                      查看官网页面 ↗
                    </a>
                  )}
                </div>
              )}

              {!rawCollapsed && (
                <div className="rules-orig-paper">
                  {activeNational.original_sections.map((sec) => (
                    <div key={sec.heading} className="rules-orig-section">
                      <h4>{sec.heading}</h4>
                      {sec.paragraphs.map((p, i) => (
                        <p key={`${sec.heading}-${i}`}>{p}</p>
                      ))}
                    </div>
                  ))}
                </div>
              )}
            </section>
          </>
        )}

        {activeProvince && (() => {
          const prov = activeProvince;
          const incSolar = prov.live.live_solar_mech ?? prov.mech_136.inc_solar_ref;
          const incWind = prov.live.live_wind_mech ?? prov.mech_136.inc_wind_ref;
          const stStatus = storageStatusText(prov.storage_114.policy_status);
          const docs = fallbackProvincialDocs(prov);
          const capSummary =
            prov.storage_114.policy_mode === 'discharge_energy'
              ? `${fmtNum(prov.storage_114.discharge_comp_yuan_mwh, 0)} 元/MWh 放电补偿`
              : `${fmtNum(prov.storage_114.capacity_base_yuan_kw_yr, 0)} 元/kW·年（${fmtNum(prov.storage_114.peak_hours, 0)}h）`;

          return (
            <>
              <section className="rules-card">
                <div className="rules-doc-breadcrumb">
                  <span>政策解读与原文库</span>
                  <span>/</span>
                  <span>{prov.region}</span>
                  <span>/</span>
                  <strong>{prov.name}</strong>
                </div>

                <div className="rules-doc-head">
                  <div className="rules-doc-title-wrap">
                    <h2 className="rules-doc-h2">{prov.name}电力现货与 136 / 114 号文政策解读</h2>
                    <div className="rules-doc-badges">
                      <span
                        className={`rules-tag ${
                          prov.spot.stage_code === 'formal' ? 'rules-tag-formal' : 'rules-tag-continuous'
                        }`}
                      >
                        {prov.spot.stage}
                      </span>
                      {prov.spot.allows_negative && <span className="rules-tag rules-tag-neg">允许负电价</span>}
                      <span className="rules-tag rules-tag-neutral">{prov.grid_operator}</span>
                      <span className="rules-tag rules-tag-neutral">口径 {updatedAt}</span>
                    </div>
                  </div>
                  <div className="rules-prov-actions">
                    <button
                      type="button"
                      className="rules-doc-cta"
                      onClick={() => onOpenCalc({ areaCode: prov.area_code })}
                    >
                      带入本省测算器 →
                    </button>
                    {onOpenPrice && (
                      <button
                        type="button"
                        className="rules-jump-btn"
                        onClick={() => onOpenPrice(prov.area_code)}
                      >
                        本省 96 点行情 →
                      </button>
                    )}
                  </div>
                </div>

                <div className="rules-doc-stats">
                  <div className="rules-doc-stat">
                    <span>出清限价</span>
                    <strong className={prov.spot.allows_negative ? 'mono neg' : 'mono'}>
                      {fmtNum(prov.spot.clear_floor, 0)} ~ {fmtNum(prov.spot.clear_ceiling, 0)} 元/MWh
                    </strong>
                  </div>
                  <div className="rules-doc-stat">
                    <span>136 存量 / 增量参考</span>
                    <strong className="mono">
                      {fmtNum(prov.mech_136.stock_price)} ·{' '}
                      {incSolar == null && incWind == null
                        ? '暂不竞价'
                        : `光 ${fmtNum(incSolar)} / 风 ${fmtNum(incWind)}`}
                    </strong>
                  </div>
                  <div className="rules-doc-stat">
                    <span>114 独立储能容量</span>
                    <strong className="mono">{capSummary}</strong>
                  </div>
                  <div className="rules-doc-stat">
                    <span>两个细则预测目标</span>
                    <strong className="mono">
                      短期 {fmtNum(prov.two_rules.short_term_target_pct, 0)}% / 超短期{' '}
                      {fmtNum(prov.two_rules.ultra_short_target_pct, 0)}%
                    </strong>
                  </div>
                </div>
              </section>

              <section className="rules-card" aria-label="核心要点解读">
                <CardHeader
                  kicker="POLICY BREAKDOWN"
                  title={`${prov.name}核心要点解读`}
                  meta="136 号文 · 114 号文 · 现货与两个细则"
                />

                <div className="rules-topic-list">
                  <div className="rules-topic-block">
                    <div className="rules-topic-head">
                      <div className="rules-topic-title">
                        <span className="rules-tag rules-tag-continuous">136 号文</span>
                        <h3>新能源可持续发展价格结算机制</h3>
                      </div>
                      <button
                        type="button"
                        className="rules-inline-link"
                        onClick={() => handleSelect('ndrc-136')}
                      >
                        对照国家 136 号文原文 →
                      </button>
                    </div>
                    <div className="rules-topic-specs">
                      <span>
                        煤电基准 <b>{fmtNum(prov.mech_136.coal_benchmark)} 元/MWh</b>
                      </span>
                      <span>
                        存量托底 <b>{fmtNum(prov.mech_136.stock_price)} 元/MWh</b>
                      </span>
                      <span>
                        竞价比例上限 <b>{prov.mech_136.inc_max_ratio_pct}%</b>
                      </span>
                      <span>
                        差价基准 <b>{prov.mech_136.diff_basis}</b>
                      </span>
                    </div>
                    <ul className="rules-topic-bullets">
                      <li>
                        <strong>存量衔接：</strong>
                        {prov.mech_136.stock_ratio_note}
                      </li>
                      <li>
                        <strong>执行期限：</strong>
                        {prov.mech_136.term_note}
                      </li>
                      <li>
                        <strong>竞价与执行进展：</strong>
                        {prov.mech_136.status_note}
                      </li>
                    </ul>
                  </div>

                  <div className="rules-topic-block">
                    <div className="rules-topic-head">
                      <div className="rules-topic-title">
                        <span className="rules-tag rules-tag-continuous">114 号文</span>
                        <h3>独立储能容量电价与结算政策</h3>
                        <span className={`rules-tag ${stStatus.cls}`}>{stStatus.label}</span>
                      </div>
                      <button
                        type="button"
                        className="rules-inline-link"
                        onClick={() => handleSelect('ndrc-114')}
                      >
                        对照国家 114 号文原文 →
                      </button>
                    </div>
                    <div className="rules-topic-specs">
                      <span>
                        政策口径 <b>{prov.storage_114.policy_label}</b>
                      </span>
                      <span>
                        2h / 4h 等效 <b>{fmtNum(prov.calc_defaults.storage.cap_2h_yuan_kw_yr)} / {fmtNum(prov.calc_defaults.storage.cap_4h_yuan_kw_yr)} 元/kW·年</b>
                      </span>
                      <span>
                        充电线损及系统运行费 <b>{fmtNum(prov.storage_114.charge_sys_fee_yuan_mwh)} 元/MWh</b>
                      </span>
                      <span>
                        输配电价 <b>{fmtNum(prov.storage_114.td_fee_yuan_mwh)} 元/MWh（{prov.storage_114.td_refund_on_discharge ? '充缴放退' : '不退减'}）</b>
                      </span>
                    </div>
                    <p className="rules-topic-text">{prov.storage_114.note}</p>
                  </div>

                  <div className="rules-topic-block">
                    <div className="rules-topic-head">
                      <div className="rules-topic-title">
                        <span className="rules-tag rules-tag-neutral">现货与两个细则</span>
                        <h3>市场出清机制与功率预测考核</h3>
                      </div>
                      <div className="rules-topic-links">
                        <button
                          type="button"
                          className="rules-inline-link"
                          onClick={() => handleSelect('ndrc-1217')}
                        >
                          1217 现货规则 →
                        </button>
                        <button
                          type="button"
                          className="rules-inline-link"
                          onClick={() => handleSelect('nea-411')}
                        >
                          411 辅助服务规则 →
                        </button>
                      </div>
                    </div>
                    <div className="rules-topic-specs">
                      <span>
                        定价模式 <b>{prov.spot.pricing_mode}</b>
                      </span>
                      <span>
                        日前截止 <b>{prov.spot.da_cutoff}</b>
                      </span>
                      <span>
                        申报限价 <b>{fmtNum(prov.spot.bid_floor, 0)} ~ {fmtNum(prov.spot.bid_ceiling, 0)} 元/MWh</b>
                      </span>
                      <span>
                        颗粒度 <b>{prov.spot.granularity}</b>
                      </span>
                    </div>
                    <p className="rules-topic-text">{prov.two_rules.key_note}</p>
                  </div>
                </div>
              </section>

              <section className="rules-card" aria-label="原始政策文档与依据">
                <CardHeader
                  kicker="ORIGINAL REFERENCES"
                  title={`${prov.name}原始政策依据与文档`}
                  meta={`共 ${docs.length} 份省级依据`}
                />

                <div className="rules-ref-list">
                  {docs.map((doc) => {
                    const cid = `ref-${prov.slug}-${doc.ref}`;
                    return (
                      <div key={doc.ref} className="rules-ref-item">
                        <div className="rules-ref-row">
                          <div className="rules-ref-info">
                            <div className="rules-ref-tags">
                              <span className="rules-tag rules-tag-neutral">{doc.category}</span>
                              <span className={`rules-tag ${statusTagClass(doc.status_code)}`}>{doc.status}</span>
                              <code className="rules-ref-code">{doc.ref}</code>
                            </div>
                            {doc.title && doc.title !== doc.ref && (
                              <div className="rules-ref-title">
                                {doc.title}
                                {doc.issuer && <span className="rules-ref-issuer"> · {doc.issuer}</span>}
                              </div>
                            )}
                          </div>
                          <div className="rules-ref-actions">
                            <button
                              type="button"
                              className={`rules-row-btn${copiedId === cid ? ' copied' : ''}`}
                              onClick={() => copyText(cid, doc.ref)}
                            >
                              {copiedId === cid ? '已复制' : '复制文号'}
                            </button>
                            {doc.url && (
                              <a
                                className="rules-ext-link"
                                href={doc.url}
                                target="_blank"
                                rel="noreferrer"
                              >
                                {doc.source_label || '官方原文'} ↗
                              </a>
                            )}
                            {doc.extra_links?.map((ext) => (
                              <a
                                key={ext.url}
                                className="rules-ext-link"
                                href={ext.url}
                                target="_blank"
                                rel="noreferrer"
                              >
                                {ext.label} ↗
                              </a>
                            ))}
                          </div>
                        </div>
                        {doc.excerpt && (
                          <blockquote className="rules-ref-excerpt">{doc.excerpt}</blockquote>
                        )}
                      </div>
                    );
                  })}
                </div>

                {nationalDocs.length > 0 && (
                  <div className="rules-related-nat">
                    <span className="rules-related-label">关联国家顶层原文</span>
                    <div className="rules-related-links">
                      {nationalDocs.map((nd) => (
                        <button
                          key={nd.id}
                          type="button"
                          className="rules-related-chip"
                          onClick={() => handleSelect(nd.id)}
                        >
                          <strong>{nd.badge}</strong>
                          <span>{nd.doc_no}</span>
                        </button>
                      ))}
                    </div>
                  </div>
                )}
              </section>
            </>
          );
        })()}
      </article>
    </div>
  );
}

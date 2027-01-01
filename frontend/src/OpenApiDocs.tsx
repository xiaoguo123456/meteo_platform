import { Fragment, useEffect, useMemo, useState } from 'react';
import type { OpenApiCatalog, OpenApiTab } from './OpenApiPage';
import {
  ALL_API_DOCS,
  API_PRODUCT_LINES,
  filterProductLines,
  findApiDocById,
  type ApiDocPage,
} from './openApiRegistry';

interface Props {
  catalog: OpenApiCatalog;
  userToken: string | null;
  onRequireLogin: () => void;
  onNavigateTab: (tab: OpenApiTab, hashQuery?: string) => void;
}

function readDocIdFromHash(): string {
  if (typeof window === 'undefined') return 'overview';
  const raw = window.location.hash.split('?')[1] || '';
  const id = new URLSearchParams(raw).get('doc');
  return findApiDocById(id).id;
}

function renderEndpointPath(path: string) {
  const segments = path.split('/');
  return segments.map((seg, segIdx) => {
    const tokens = seg.split(/(\{[^}]+\})/g);
    return (
      <Fragment key={`${segIdx}-${seg}`}>
        {segIdx > 0 && (
          <>
            /
            {segIdx > 1 && <wbr />}
          </>
        )}
        {tokens.map((tok, tokIdx) =>
          tok.startsWith('{') && tok.endsWith('}') ? (
            <span key={tokIdx} className="oa-endpoint-param">
              {tok}
            </span>
          ) : (
            <Fragment key={tokIdx}>{tok}</Fragment>
          ),
        )}
      </Fragment>
    );
  });
}

const ERROR_CODES: { code: string; tone: string; meaning: string; action: string }[] = [
  {
    code: '204',
    tone: 'oa-tag',
    meaning: '空瓦片 / 超出东亚覆盖区',
    action: '瓦片接口在东亚范围（65°E–150°E, 0°N–60°N）之外或无降水/晴空区域返回空响应，地图端透明跳过即可。',
  },
  {
    code: '400',
    tone: 'oa-tag-orange',
    meaning: '参数校验失败',
    action: '检查经纬度范围、模型/图层 ID、日期跨度或瓦片缩放层级（z ∈ [0, 8]）。',
  },
  {
    code: '401',
    tone: 'oa-tag-red',
    meaning: 'Token 缺失或已失效',
    action: '请确认 Authorization: Bearer / X-API-Key / ?apikey= 参数，或前往控制台查看最新 Token。',
  },
  {
    code: '403',
    tone: 'oa-tag-red',
    meaning: '域名不在白名单或密钥作用域不匹配',
    action: '前端瓦片专用 Key（qc_tile_*）仅可访问 /api/v1/meteo/tiles/* 与 /api/v1/meteo/grid/*，且请求 Origin / Referer 须命中控制台配置的域名白名单。',
  },
  {
    code: '404',
    tone: 'oa-tag-orange',
    meaning: '目标资源或批次不存在',
    action: '起报批次已滚动替换或参数未匹配，请先调用 /meta 重新拉取最新 run_key 与时间轴。',
  },
  {
    code: '429',
    tone: 'oa-tag-orange',
    meaning: '触发频率或日配额上限',
    action: '常规接口 120 次/分，气象瓦片 3,600 张/分，原始格点整幅 120 次/分（bbox 裁剪 30 次/分）；可按 X-RateLimit-* 退避重试。',
  },
  {
    code: '502 / 503',
    tone: 'oa-tag-red',
    meaning: '数据同步中或上游短暂波动',
    action: '新起报同步冷启动阶段可能短暂不可用，瓦片接口可传 model=auto 自动回退备用源。',
  },
];

export default function OpenApiDocs({ catalog, userToken, onRequireLogin, onNavigateTab }: Props) {
  const [activeDocId, setActiveDocId] = useState<string>(readDocIdFromHash);
  const [treeSearch, setTreeSearch] = useState('');
  const [dictSearch, setDictSearch] = useState('');
  const [collapsedGroups, setCollapsedGroups] = useState<Record<string, boolean>>({});
  const [codeTabId, setCodeTabId] = useState('');
  const [copied, setCopied] = useState('');

  const origin = typeof window !== 'undefined' ? window.location.origin : 'https://meteo.weishenai.cn';
  const tokenStr = userToken || 'qc_live_YOUR_TOKEN';

  useEffect(() => {
    const sync = () => {
      if (window.location.hash.split('?')[0] === '#api-docs') {
        setActiveDocId(readDocIdFromHash());
      }
    };
    window.addEventListener('hashchange', sync);
    return () => window.removeEventListener('hashchange', sync);
  }, []);

  const activeDoc: ApiDocPage = useMemo(() => findApiDocById(activeDocId), [activeDocId]);
  const activeProduct = useMemo(
    () => API_PRODUCT_LINES.find((p) => p.id === activeDoc.productId) ?? API_PRODUCT_LINES[0],
    [activeDoc.productId],
  );

  const filteredLines = useMemo(() => filterProductLines(treeSearch), [treeSearch]);

  const activeExampleTab = useMemo(() => {
    const list = activeDoc.examples ?? [];
    if (!list.length) return null;
    return list.find((e) => e.id === codeTabId) ?? list[0];
  }, [activeDoc, codeTabId]);

  const filteredVars = useMemo(() => {
    const q = dictSearch.trim().toLowerCase();
    const rows = catalog.variable_groups.flatMap((g) =>
      g.items.map((item) => ({ ...item, group: g.label })),
    );
    if (!q) return rows;
    return rows.filter(
      (r) =>
        r.id.toLowerCase().includes(q) ||
        r.label.toLowerCase().includes(q) ||
        r.group.toLowerCase().includes(q) ||
        r.scene.toLowerCase().includes(q),
    );
  }, [catalog, dictSearch]);

  const docIndex = useMemo(() => ALL_API_DOCS.findIndex((d) => d.id === activeDoc.id), [activeDoc.id]);
  const prevDoc = docIndex > 0 ? ALL_API_DOCS[docIndex - 1] : null;
  const nextDoc = docIndex >= 0 && docIndex < ALL_API_DOCS.length - 1 ? ALL_API_DOCS[docIndex + 1] : null;

  const selectDoc = (docId: string) => {
    const target = findApiDocById(docId);
    setActiveDocId(target.id);
    setCodeTabId(target.examples?.[0]?.id ?? '');
    if (typeof window !== 'undefined') {
      const nextHash = target.id === 'overview' ? '#api-docs' : `#api-docs?doc=${encodeURIComponent(target.id)}`;
      if (window.location.hash !== nextHash) {
        window.history.replaceState(null, '', nextHash);
      }
      window.scrollTo({ top: 0, behavior: 'smooth' });
    }
  };

  const toggleGroup = (productId: string) => {
    setCollapsedGroups((prev) => ({ ...prev, [productId]: !prev[productId] }));
  };

  const copy = async (id: string, text: string) => {
    try {
      await navigator.clipboard.writeText(text);
      setCopied(id);
      setTimeout(() => setCopied(''), 1600);
    } catch {
      /* ignore */
    }
  };

  const tocItems = useMemo(() => {
    const items: { id: string; label: string }[] = [];
    if (activeDoc.kind === 'overview') {
      items.push({ id: 'doc-sec-matrix', label: '产品能力矩阵' });
      items.push({ id: 'doc-sec-quickstart', label: '接入约定' });
      return items;
    }
    if (activeDoc.kind === 'dictionary') {
      items.push({ id: 'doc-sec-models', label: '数值预报模型' });
      items.push({ id: 'doc-sec-vars', label: '气象要素参数' });
      return items;
    }
    if (activeDoc.kind === 'errors') {
      items.push({ id: 'doc-sec-errors', label: 'HTTP 状态码' });
      return items;
    }
    items.push({ id: 'doc-sec-intro', label: '接口概览' });
    if (activeDoc.params?.length) items.push({ id: 'doc-sec-params', label: '请求参数' });
    if (activeDoc.responseFields?.length) items.push({ id: 'doc-sec-fields', label: '响应字段' });
    if (activeDoc.responseHeaders?.length) items.push({ id: 'doc-sec-headers', label: '关键响应头' });
    if (activeDoc.notes?.length) items.push({ id: 'doc-sec-notes', label: '技术说明' });
    if (activeDoc.examples?.length) items.push({ id: 'doc-sec-examples', label: '代码示例' });
    if (activeDoc.sampleResponse) items.push({ id: 'doc-sec-response', label: '响应示例' });
    return items;
  }, [activeDoc]);

  const scrollToAnchor = (id: string) => {
    document.getElementById(id)?.scrollIntoView({ behavior: 'smooth', block: 'start' });
  };

  const isSearching = treeSearch.trim().length > 0;

  return (
    <div className="oa-docs3-layout">
      {/* 左侧产品目录树 */}
      <aside className="oa-docs3-sidebar" aria-label="API 文档目录">
        <div className="oa-docs3-search">
          <input
            type="search"
            className="oa-input"
            value={treeSearch}
            onChange={(e) => setTreeSearch(e.target.value)}
            placeholder="搜索产品、接口或参数…"
            aria-label="搜索 API 文档"
          />
          {treeSearch && (
            <button
              type="button"
              className="oa-docs3-search-clear"
              aria-label="清空搜索"
              onClick={() => setTreeSearch('')}
            >
              ×
            </button>
          )}
        </div>

        <nav className="oa-docs3-tree">
          {filteredLines.length === 0 ? (
            <div className="oa-docs3-empty">未匹配到相关接口</div>
          ) : (
            filteredLines.map((line) => {
              const collapsed = !isSearching && Boolean(collapsedGroups[line.id]);
              return (
                <div key={line.id} className="oa-docs3-group">
                  <button
                    type="button"
                    className="oa-docs3-group-head"
                    aria-expanded={!collapsed}
                    onClick={() => toggleGroup(line.id)}
                  >
                    <span className="oa-docs3-group-name">
                      <span>{line.name}</span>
                      {line.badge && <span className="oa-docs3-badge-new">{line.badge}</span>}
                    </span>
                    <span className={`oa-docs3-caret ${collapsed ? 'collapsed' : ''}`} aria-hidden="true">
                      ▾
                    </span>
                  </button>
                  {!collapsed && (
                    <div className="oa-docs3-group-list">
                      {line.docs.map((doc) => {
                        const isActive = doc.id === activeDoc.id;
                        return (
                          <button
                            key={doc.id}
                            type="button"
                            className={`oa-docs3-item ${isActive ? 'active' : ''}`}
                            aria-current={isActive ? 'page' : undefined}
                            onClick={() => selectDoc(doc.id)}
                          >
                            <span className="oa-docs3-item-title">{doc.title}</span>
                            {doc.badge && <span className="oa-docs3-item-tag">{doc.badge}</span>}
                          </button>
                        );
                      })}
                    </div>
                  )}
                </div>
              );
            })
          )}
        </nav>

        <div className="oa-docs3-sidebar-foot">
          {userToken ? (
            <button
              type="button"
              className="oa-btn oa-btn-primary oa-btn-sm oa-btn-full"
              onClick={() => onNavigateTab('console')}
            >
              控制台 · 管理 Token
            </button>
          ) : (
            <button
              type="button"
              className="oa-btn oa-btn-primary oa-btn-sm oa-btn-full"
              onClick={onRequireLogin}
            >
              登录领取专属 Token
            </button>
          )}
        </div>
      </aside>

      {/* 中间正文区 */}
      <article className="oa-docs3-main">
        {activeDoc.kind === 'overview' && (
          <>
            <section id="doc-sec-matrix" className="oa-card">
              <div className="oa-card-head">
                <h2 className="oa-doc-h1">晴川观象开放平台 · 产品总览</h2>
                <div className="oa-doc-head-actions">
                  <button
                    type="button"
                    className="oa-btn oa-btn-primary oa-btn-sm"
                    onClick={() => onNavigateTab('demo')}
                  >
                    体验东亚瓦片地图
                  </button>
                  <a
                    className="oa-btn oa-btn-sm oa-link-btn"
                    href="/api/docs"
                    target="_blank"
                    rel="noreferrer"
                  >
                    Swagger
                  </a>
                  <a
                    className="oa-btn oa-btn-sm oa-link-btn"
                    href="/api/openapi.json"
                    target="_blank"
                    rel="noreferrer"
                  >
                    OpenAPI JSON
                  </a>
                </div>
              </div>
              <p className="oa-doc-lead">{activeDoc.summary}</p>

              <div className="oa-product-grid">
                {API_PRODUCT_LINES.filter((line) => line.id !== 'guide').map((line) => (
                  <div key={line.id} className="oa-product-card">
                    <div className="oa-product-card-top">
                      <div className="oa-product-card-title">
                        <strong>{line.name}</strong>
                        {line.badge && <span className="oa-docs3-badge-new">{line.badge}</span>}
                      </div>
                      <span className="oa-product-count oa-num">{line.docs.length} 篇文档</span>
                    </div>
                    <p className="oa-product-summary">{line.summary}</p>
                    <div className="oa-product-tags">
                      {line.highlights.map((h) => (
                        <span key={h} className="oa-tag">
                          {h}
                        </span>
                      ))}
                    </div>
                    <div className="oa-product-links">
                      {line.docs.slice(0, 3).map((d) => (
                        <button
                          key={d.id}
                          type="button"
                          className="oa-product-link-btn"
                          onClick={() => selectDoc(d.id)}
                        >
                          <span>{d.title}</span>
                          <span className="oa-product-link-arrow" aria-hidden="true">→</span>
                        </button>
                      ))}
                    </div>
                  </div>
                ))}
              </div>
            </section>

            <section id="doc-sec-quickstart" className="oa-card">
              <div className="oa-card-head">
                <h3 className="oa-card-title">通用接入约定</h3>
                <span className="oa-tag">Base URL: {origin}</span>
              </div>
              <div className="oa-table-wrap">
                <table className="oa-table">
                  <thead>
                    <tr>
                      <th>维度</th>
                      <th>规范说明</th>
                    </tr>
                  </thead>
                  <tbody>
                    <tr>
                      <td>认证方式</td>
                      <td>
                        支持 <code>Authorization: Bearer &lt;TOKEN&gt;</code>、<code>X-API-Key</code> 或瓦片 Query <code>?apikey=&lt;TOKEN&gt;</code>（前端站点推荐使用带域名白名单的瓦片专用 Key）
                      </td>
                    </tr>
                    <tr>
                      <td>数据格式</td>
                      <td>数据接口统一返回 UTF-8 JSON；瓦片接口返回 256×256 WebP / 无损数值 PNG（范围外 204）</td>
                    </tr>
                    <tr>
                      <td>频率配额</td>
                      <td>JSON 接口 120 次/分钟（200,000 次/日）；气象瓦片独立桶 3,600 张/分钟（200,000 张/日）</td>
                    </tr>
                    <tr>
                      <td>坐标系</td>
                      <td>单点坐标使用 WGS-84 经纬度；气象瓦片采用标准 EPSG:3857 Web Mercator XYZ</td>
                    </tr>
                  </tbody>
                </table>
              </div>
            </section>
          </>
        )}

        {activeDoc.kind === 'dictionary' && (
          <>
            <section id="doc-sec-models" className="oa-card">
              <div className="oa-card-head">
                <h2 className="oa-doc-h1">数值预报模型字典</h2>
              </div>
              <div className="oa-table-wrap">
                <table className="oa-table">
                  <thead>
                    <tr>
                      <th>模型 ID</th>
                      <th>简写别名</th>
                      <th>展示名称</th>
                      <th>空间分辨率</th>
                      <th>最长时效</th>
                      <th>说明</th>
                    </tr>
                  </thead>
                  <tbody>
                    <tr>
                      <td><code>ifs01</code></td>
                      <td><code>auto</code></td>
                      <td><strong>ECMWF IFS 9km（瓦片旗舰）</strong></td>
                      <td className="oa-num">0.1° (~9 km)</td>
                      <td className="oa-num">6 天</td>
                      <td>东亚高分辨率气象瓦片默认主源（65°E–150°E, 0°N–60°N），原生包含 100m 风速与短波辐射。</td>
                    </tr>
                    {catalog.models.map((m) => (
                      <tr key={m.id}>
                        <td><code>{m.id}</code></td>
                        <td><code>{m.alias}</code></td>
                        <td><strong>{m.name}</strong></td>
                        <td className="oa-num">{m.resolution}</td>
                        <td className="oa-num">{m.max_days} 天</td>
                        <td>{m.description}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </section>

            <section id="doc-sec-vars" className="oa-card">
              <div className="oa-card-head">
                <h3 className="oa-card-title">气象要素参数（hourly）</h3>
                <input
                  className="oa-input oa-dict-search"
                  value={dictSearch}
                  onChange={(e) => setDictSearch(e.target.value)}
                  placeholder="筛选参数 ID、名称或场景…"
                  aria-label="筛选气象要素"
                />
              </div>
              <div className="oa-table-wrap">
                <table className="oa-table">
                  <thead>
                    <tr>
                      <th>参数 ID</th>
                      <th>名称</th>
                      <th>单位</th>
                      <th>分组</th>
                      <th>场景</th>
                    </tr>
                  </thead>
                  <tbody>
                    {filteredVars.map((v) => (
                      <tr key={v.id}>
                        <td><code>{v.id}</code></td>
                        <td>{v.label}</td>
                        <td className="oa-num">{v.unit}</td>
                        <td>{v.group}</td>
                        <td><span className="oa-tag">{v.scene}</span></td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </section>
          </>
        )}

        {activeDoc.kind === 'errors' && (
          <section id="doc-sec-errors" className="oa-card">
            <div className="oa-card-head">
              <h2 className="oa-doc-h1">错误码参考</h2>
            </div>
            <p className="oa-doc-lead">{activeDoc.summary}</p>
            <div className="oa-table-wrap">
              <table className="oa-table">
                <thead>
                  <tr>
                    <th>HTTP 状态码</th>
                    <th>含义</th>
                    <th>处理建议</th>
                  </tr>
                </thead>
                <tbody>
                  {ERROR_CODES.map((row) => (
                    <tr key={row.code}>
                      <td>
                        <span className={`oa-tag ${row.tone} oa-num`}>{row.code}</span>
                      </td>
                      <td><strong>{row.meaning}</strong></td>
                      <td>{row.action}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </section>
        )}

        {(activeDoc.kind === 'endpoint' || activeDoc.kind === 'guide') && (
          <>
            <section id="doc-sec-intro" className="oa-card">
              <div className="oa-doc-breadcrumb">
                <span>开发文档</span>
                <span>/</span>
                <span>{activeProduct.name}</span>
                <span>/</span>
                <strong>{activeDoc.title}</strong>
              </div>
              <div className="oa-card-head">
                <h2 className="oa-doc-h1">
                  {activeDoc.title}
                  {activeDoc.badge && <span className="oa-tag oa-tag-blue">{activeDoc.badge}</span>}
                </h2>
                {activeDoc.actionLink && (
                  <button
                    type="button"
                    className="oa-btn oa-btn-primary oa-btn-sm"
                    onClick={() =>
                      onNavigateTab(activeDoc.actionLink!.targetTab, activeDoc.actionLink!.hashQuery)
                    }
                  >
                    {activeDoc.actionLink.label}
                  </button>
                )}
              </div>
              <p className="oa-doc-lead">{activeDoc.summary}</p>

              {activeDoc.path && (
                <div className="oa-endpoint-bar">
                  <div className="oa-endpoint-main">
                    <span
                      className={`oa-method-badge ${
                        (activeDoc.method || 'GET').toUpperCase() === 'POST' ? 'oa-method-post' : ''
                      }`}
                    >
                      {activeDoc.method || 'GET'}
                    </span>
                    <code className="oa-endpoint-path">{renderEndpointPath(activeDoc.path)}</code>
                    <button
                      type="button"
                      className={`oa-btn oa-btn-sm oa-endpoint-copy ${copied === 'ep-path' ? 'copied' : ''}`}
                      onClick={() => void copy('ep-path', `${origin}${activeDoc.path}`)}
                    >
                      {copied === 'ep-path' ? '已复制' : '复制地址'}
                    </button>
                  </div>
                  <div className="oa-endpoint-meta">
                    <div className="oa-endpoint-meta-item">
                      <span className="oa-endpoint-meta-label">认证</span>
                      <span className={`oa-tag ${activeDoc.auth === 'public' ? 'oa-tag-green' : 'oa-tag-blue'}`}>
                        {activeDoc.auth === 'public' ? '公开接口' : 'Token 认证'}
                      </span>
                    </div>
                    {activeDoc.rateLimit && (
                      <div className="oa-endpoint-meta-item oa-endpoint-meta-limit">
                        <span className="oa-endpoint-meta-label">限流</span>
                        <div className="oa-endpoint-limit oa-num">
                          {activeDoc.rateLimit.split(/\s*·\s*/).map((part) => (
                            <span key={part} className="oa-endpoint-limit-chip">
                              {part}
                            </span>
                          ))}
                        </div>
                      </div>
                    )}
                  </div>
                </div>
              )}
            </section>

            {activeDoc.params && activeDoc.params.length > 0 && (
              <section id="doc-sec-params" className="oa-card">
                <div className="oa-card-head">
                  <h3 className="oa-card-title">请求参数</h3>
                </div>
                <div className="oa-table-wrap">
                  <table className="oa-table">
                    <thead>
                      <tr>
                        <th>参数名</th>
                        <th>位置</th>
                        <th>类型</th>
                        <th>必填</th>
                        <th>默认值</th>
                        <th>说明</th>
                      </tr>
                    </thead>
                    <tbody>
                      {activeDoc.params.map((p) => (
                        <tr key={p.name}>
                          <td><code>{p.name}</code></td>
                          <td><span className="oa-tag">{p.location}</span></td>
                          <td><code>{p.type}</code></td>
                          <td>
                            <span className={`oa-tag ${p.required ? 'oa-tag-orange' : ''}`}>
                              {p.required ? '必填' : '可选'}
                            </span>
                          </td>
                          <td>{p.defaultVal ? <code>{p.defaultVal}</code> : '—'}</td>
                          <td>{p.description}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </section>
            )}

            {activeDoc.responseFields && activeDoc.responseFields.length > 0 && (
              <section id="doc-sec-fields" className="oa-card">
                <div className="oa-card-head">
                  <h3 className="oa-card-title">响应字段</h3>
                </div>
                <div className="oa-table-wrap">
                  <table className="oa-table">
                    <thead>
                      <tr>
                        <th>字段</th>
                        <th>类型</th>
                        <th>说明</th>
                      </tr>
                    </thead>
                    <tbody>
                      {activeDoc.responseFields.map((f) => (
                        <tr key={f.name}>
                          <td><code>{f.name}</code></td>
                          <td><code>{f.type}</code></td>
                          <td>{f.description}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </section>
            )}

            {activeDoc.responseHeaders && activeDoc.responseHeaders.length > 0 && (
              <section id="doc-sec-headers" className="oa-card">
                <div className="oa-card-head">
                  <h3 className="oa-card-title">关键响应头</h3>
                </div>
                <div className="oa-table-wrap">
                  <table className="oa-table">
                    <thead>
                      <tr>
                        <th>响应头</th>
                        <th>类型</th>
                        <th>说明</th>
                      </tr>
                    </thead>
                    <tbody>
                      {activeDoc.responseHeaders.map((h) => (
                        <tr key={h.name}>
                          <td><code>{h.name}</code></td>
                          <td><code>{h.type}</code></td>
                          <td>{h.description}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </section>
            )}

            {activeDoc.notes && activeDoc.notes.length > 0 && (
              <section id="doc-sec-notes" className="oa-card">
                {activeDoc.notes.map((n) => (
                  <div key={n.title} className="oa-doc-note-block">
                    <h3 className="oa-card-title">{n.title}</h3>
                    <ul className="oa-doc-note-list">
                      {n.items.map((item) => (
                        <li key={item}>{item}</li>
                      ))}
                    </ul>
                  </div>
                ))}
              </section>
            )}

            {activeDoc.examples && activeDoc.examples.length > 0 && activeExampleTab && (
              <section id="doc-sec-examples" className="oa-card">
                <div className="oa-code-tabs">
                  <div className="oa-tab-group" role="tablist" aria-label="代码示例语言">
                    {activeDoc.examples.map((ex) => (
                      <button
                        key={ex.id}
                        type="button"
                        role="tab"
                        aria-selected={activeExampleTab.id === ex.id}
                        className={`oa-tab-btn ${activeExampleTab.id === ex.id ? 'active' : ''}`}
                        onClick={() => setCodeTabId(ex.id)}
                      >
                        {ex.label}
                      </button>
                    ))}
                  </div>
                  <button
                    type="button"
                    className="oa-btn oa-btn-sm"
                    onClick={() => void copy(`ex-${activeDoc.id}-${activeExampleTab.id}`, activeExampleTab.code(origin, tokenStr))}
                  >
                    {copied === `ex-${activeDoc.id}-${activeExampleTab.id}` ? '已复制' : '复制代码'}
                  </button>
                </div>
                <pre className="oa-code-block">{activeExampleTab.code(origin, tokenStr)}</pre>
              </section>
            )}

            {activeDoc.sampleResponse && (
              <section id="doc-sec-response" className="oa-card">
                <div className="oa-card-head">
                  <h3 className="oa-card-title">响应示例</h3>
                  <button
                    type="button"
                    className="oa-btn oa-btn-sm"
                    onClick={() => void copy(`resp-${activeDoc.id}`, activeDoc.sampleResponse!)}
                  >
                    {copied === `resp-${activeDoc.id}` ? '已复制' : '复制 JSON'}
                  </button>
                </div>
                <pre className="oa-code-block">{activeDoc.sampleResponse}</pre>
              </section>
            )}
          </>
        )}

        {/* 底部上下篇导航 */}
        <div className="oa-doc-pager">
          {prevDoc ? (
            <button type="button" className="oa-doc-pager-btn" onClick={() => selectDoc(prevDoc.id)}>
              <span className="oa-doc-pager-dir">← 上一篇</span>
              <strong>{prevDoc.title}</strong>
            </button>
          ) : (
            <div />
          )}
          {nextDoc ? (
            <button
              type="button"
              className="oa-doc-pager-btn oa-doc-pager-next"
              onClick={() => selectDoc(nextDoc.id)}
            >
              <span className="oa-doc-pager-dir">下一篇 →</span>
              <strong>{nextDoc.title}</strong>
            </button>
          ) : (
            <div />
          )}
        </div>
      </article>

      {/* 右侧页内锚点 TOC */}
      <aside className="oa-docs3-toc" aria-label="本页目录">
        <div className="oa-docs3-toc-title">本页目录</div>
        <div className="oa-docs3-toc-list">
          {tocItems.map((item) => (
            <button
              key={item.id}
              type="button"
              className="oa-docs3-toc-btn"
              onClick={() => scrollToAnchor(item.id)}
            >
              {item.label}
            </button>
          ))}
        </div>
        <div className="oa-docs3-toc-links">
          <a href="/api/docs" target="_blank" rel="noreferrer">
            Swagger UI ↗
          </a>
          <a href="/api/openapi.json" target="_blank" rel="noreferrer">
            OpenAPI JSON ↗
          </a>
        </div>
      </aside>
    </div>
  );
}

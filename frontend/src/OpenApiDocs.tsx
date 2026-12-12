import { useMemo, useState } from 'react';
import type { OpenApiCatalog } from './OpenApiPage';

interface Props {
  catalog: OpenApiCatalog;
  userToken: string | null;
  onRequireLogin: () => void;
  onGoAi: () => void;
}

const SECTIONS = [
  { id: 'quickstart', label: '快速开始与兼容迁移' },
  { id: 'auth', label: '身份认证' },
  { id: 'endpoints', label: '接口参考' },
  { id: 'dictionary', label: '模型与要素字典' },
  { id: 'errors', label: '常见错误码' },
] as const;

export default function OpenApiDocs({ catalog, userToken, onRequireLogin, onGoAi }: Props) {
  const [active, setActive] = useState<string>('quickstart');
  const [search, setSearch] = useState('');
  const [copied, setCopied] = useState('');

  const origin = typeof window !== 'undefined' ? window.location.origin : 'https://your-domain.com';

  const copy = async (id: string, text: string) => {
    try {
      await navigator.clipboard.writeText(text);
      setCopied(id);
      setTimeout(() => setCopied(''), 1600);
    } catch {
      /* ignore */
    }
  };

  const filteredVars = useMemo(() => {
    const q = search.trim().toLowerCase();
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
  }, [catalog, search]);

  const scrollTo = (id: string) => {
    setActive(id);
    document.getElementById(`oa-doc-${id}`)?.scrollIntoView({ behavior: 'smooth', block: 'start' });
  };

  const tokenStr = userToken || 'qc_live_YOUR_TOKEN';
  const quickCurl = `curl -sS "${origin}/api/v1/meteo/forecast?latitude=31.98&longitude=121.09&models=ecmwf_ifs025&preset=solar_power&forecast_days=3" \\\n  -H "Authorization: Bearer ${tokenStr}"`;
  const migratePy = `# 原先调用官方 Open-Meteo：\n# url = "https://api.open-meteo.com/v1/forecast"\n\n# 迁移到晴川观象（只需改 URL + 加 Header，参数与返回结构 100% 兼容）：\nimport requests\n\nresp = requests.get(\n    "${origin}/api/v1/meteo/forecast",\n    headers={"Authorization": "Bearer ${tokenStr}"},\n    params={\n        "latitude": 31.98,\n        "longitude": 121.09,\n        "models": "ecmwf_ifs025,gfs_global",\n        "hourly": "temperature_2m,wind_speed_100m,shortwave_radiation",\n        "forecast_days": 3,\n        "timezone": "Asia/Shanghai",\n    },\n)\nprint(resp.json())`;

  return (
    <div className="oa-docs-layout">
      <nav className="oa-docs-nav" aria-label="文档目录">
        {SECTIONS.map((s) => (
          <button
            key={s.id}
            type="button"
            className={`oa-docs-nav-btn ${active === s.id ? 'active' : ''}`}
            onClick={() => scrollTo(s.id)}
          >
            {s.label}
          </button>
        ))}
        <div style={{ borderTop: '1px solid #F2F3F5', marginTop: 8, paddingTop: 10 }}>
          {userToken ? (
            <button className="oa-btn oa-btn-primary oa-btn-sm" style={{ width: '100%' }} onClick={onGoAi}>
              查看我的 Token / AI 接入
            </button>
          ) : (
            <button className="oa-btn oa-btn-primary oa-btn-sm" style={{ width: '100%' }} onClick={onRequireLogin}>
              登录获取专属 Token
            </button>
          )}
        </div>
      </nav>

      <div className="oa-docs-body">
        {/* 1. 快速开始 */}
        <section id="oa-doc-quickstart" className="oa-card">
          <div className="oa-card-head">
            <div>
              <h3 className="oa-card-title">快速开始与 Open-Meteo 兼容迁移</h3>
              <p className="oa-card-sub">
                基于平台自部署 Open-Meteo 引擎提供国内直连、多模型高速缓存与统一鉴权服务，参数与 JSON 响应格式完全兼容 Open-Meteo 官方规范。
              </p>
            </div>
            <span className="oa-tag oa-tag-blue">Base URL: {origin}/api/v1/meteo</span>
          </div>

          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 8 }}>
            <strong style={{ fontSize: 13 }}>1. 发起第一条请求（支持场景预设 preset）</strong>
            <button className="oa-btn oa-btn-sm" onClick={() => void copy('q1', quickCurl)}>
              {copied === 'q1' ? '已复制' : '复制'}
            </button>
          </div>
          <pre className="oa-code-block" style={{ marginBottom: 16 }}>{quickCurl}</pre>

          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 8 }}>
            <strong style={{ fontSize: 13 }}>2. 从 Open-Meteo 官方无缝迁移（Python）</strong>
            <button className="oa-btn oa-btn-sm" onClick={() => void copy('q2', migratePy)}>
              {copied === 'q2' ? '已复制' : '复制'}
            </button>
          </div>
          <pre className="oa-code-block">{migratePy}</pre>
        </section>

        {/* 2. 身份认证 */}
        <section id="oa-doc-auth" className="oa-card">
          <div className="oa-card-head">
            <div>
              <h3 className="oa-card-title">身份认证</h3>
              <p className="oa-card-sub">登录后自动分配唯一专属 Token，不限日调用次数，REST API、CLI 与 Remote MCP 共用同一 Token。</p>
            </div>
          </div>
          <div className="oa-table-wrap">
            <table className="oa-table">
              <thead>
                <tr>
                  <th>方式</th>
                  <th>示例</th>
                  <th>说明</th>
                </tr>
              </thead>
              <tbody>
                <tr>
                  <td><span className="oa-tag oa-tag-blue">推荐</span> Bearer Header</td>
                  <td><code>Authorization: Bearer {tokenStr}</code></td>
                  <td>最安全，不会出现在 URL 访问日志中</td>
                </tr>
                <tr>
                  <td>Query 参数</td>
                  <td><code>?apikey={tokenStr}</code></td>
                  <td>适合浏览器或旧版 Open-Meteo SDK 兼容</td>
                </tr>
                <tr>
                  <td>缓存响应头</td>
                  <td><code>X-Cache: HIT | MISS</code></td>
                  <td>相同坐标（0.001° 精度）与参数自动命中 10 分钟服务端缓存</td>
                </tr>
              </tbody>
            </table>
          </div>
        </section>

        {/* 3. 接口参考 */}
        <section id="oa-doc-endpoints" className="oa-card">
          <div className="oa-card-head">
            <div>
              <h3 className="oa-card-title">核心接口参考</h3>
              <p className="oa-card-sub">所有接口均返回 UTF-8 JSON，坐标会自动按 0.001° 归一化缓存 10 分钟以加速响应。</p>
            </div>
          </div>
          <div className="oa-table-wrap">
            <table className="oa-table">
              <thead>
                <tr>
                  <th>接口路径</th>
                  <th>鉴权</th>
                  <th>关键参数</th>
                  <th>用途</th>
                </tr>
              </thead>
              <tbody>
                <tr>
                  <td><code>GET /api/v1/meteo/forecast</code></td>
                  <td><span className="oa-tag oa-tag-blue">Token</span></td>
                  <td><code>latitude</code>, <code>longitude</code>, <code>models</code>, <code>hourly</code>, <code>daily</code>, <code>preset</code>, <code>forecast_days</code>, <code>timezone</code></td>
                  <td>获取单点或多点（最多 10 点）逐时/逐日气象预报，100% 兼容 Open-Meteo 参数</td>
                </tr>
                <tr>
                  <td><code>GET /api/v1/meteo/compare</code></td>
                  <td><span className="oa-tag oa-tag-blue">Token</span></td>
                  <td><code>latitude</code>, <code>longitude</code>, <code>variable</code>, <code>models</code>, <code>forecast_days</code></td>
                  <td>多模型横向对比，直接返回集合均值、各模型极值与最大分歧时刻</td>
                </tr>
                <tr>
                  <td><code>GET /api/v1/meteo/models</code></td>
                  <td><span className="oa-tag oa-tag-green">公开</span></td>
                  <td>无</td>
                  <td>获取当前平台可用的数值模型、预设包与气象要素字典</td>
                </tr>
                <tr>
                  <td><code>POST /api/mcp</code></td>
                  <td><span className="oa-tag oa-tag-purple">Bearer Token</span></td>
                  <td>MCP Streamable HTTP (JSON-RPC 2.0)</td>
                  <td>面向 AI 客户端的 Remote MCP 服务端点</td>
                </tr>
              </tbody>
            </table>
          </div>
        </section>

        {/* 4. 模型与要素字典 */}
        <section id="oa-doc-dictionary" className="oa-card">
          <div className="oa-card-head">
            <div>
              <h3 className="oa-card-title">可用模型与气象要素字典</h3>
              <p className="oa-card-sub">支持输入模型全称或简写别名（如 <code>ifs</code> / <code>aifs</code> / <code>gfs</code> / <code>grapes</code>）。</p>
            </div>
            <input
              className="oa-input"
              style={{ width: 240 }}
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              placeholder="搜索要素名、参数 ID 或场景…"
            />
          </div>

          <div className="oa-table-wrap" style={{ marginBottom: 18 }}>
            <table className="oa-table">
              <thead>
                <tr>
                  <th>模型 ID</th>
                  <th>简写别名</th>
                  <th>展示名称</th>
                  <th>空间分辨率</th>
                  <th>最长时效</th>
                  <th>适用特点</th>
                </tr>
              </thead>
              <tbody>
                {catalog.models.map((m) => (
                  <tr key={m.id}>
                    <td><code>{m.id}</code></td>
                    <td><code>{m.alias}</code></td>
                    <td style={{ fontWeight: 600 }}>{m.name}</td>
                    <td className="oa-num">{m.resolution}</td>
                    <td className="oa-num">{m.max_days} 天</td>
                    <td style={{ color: '#4E5969', fontSize: 12.5 }}>{m.description}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>

          <div className="oa-table-wrap">
            <table className="oa-table">
              <thead>
                <tr>
                  <th>hourly 参数 ID</th>
                  <th>中文名称</th>
                  <th>单位</th>
                  <th>分组</th>
                  <th>推荐场景</th>
                </tr>
              </thead>
              <tbody>
                {filteredVars.map((v) => (
                  <tr key={v.id}>
                    <td><code>{v.id}</code></td>
                    <td style={{ fontWeight: 500 }}>{v.label}</td>
                    <td className="oa-num">{v.unit}</td>
                    <td style={{ color: '#86909C' }}>{v.group}</td>
                    <td><span className="oa-tag">{v.scene}</span></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>

        {/* 5. 错误码 */}
        <section id="oa-doc-errors" className="oa-card">
          <div className="oa-card-head">
            <h3 className="oa-card-title">常见错误码</h3>
          </div>
          <div className="oa-table-wrap">
            <table className="oa-table">
              <thead>
                <tr>
                  <th>HTTP 状态码</th>
                  <th>含义</th>
                  <th>排查建议</th>
                </tr>
              </thead>
              <tbody>
                <tr>
                  <td><span className="oa-tag oa-tag-orange oa-num">400</span></td>
                  <td>参数非法</td>
                  <td>检查经纬度范围（-90~90 / -180~180）、要素名拼写或单次坐标数（上限 10 个）</td>
                </tr>
                <tr>
                  <td><span className="oa-tag oa-tag-red oa-num">401</span></td>
                  <td>鉴权失败</td>
                  <td>未传 Token、Token 已被禁用/吊销或已过期，请前往「API 密钥与用量」核对</td>
                </tr>
                <tr>
                  <td><span className="oa-tag oa-tag-red oa-num">429</span></td>
                  <td>触发限流或日配额上限</td>
                  <td>参考响应头 <code>Retry-After</code> 退避重试，或合理复用缓存结果</td>
                </tr>
                <tr>
                  <td><span className="oa-tag oa-tag-red oa-num">502 / 504</span></td>
                  <td>上游引擎短暂异常</td>
                  <td>自部署 Open-Meteo 正在同步新起报数据时可能短暂超时，建议指数退避重试</td>
                </tr>
              </tbody>
            </table>
          </div>
        </section>
      </div>
    </div>
  );
}

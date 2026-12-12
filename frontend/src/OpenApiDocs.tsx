import { useMemo, useState } from 'react';
import type { OpenApiCatalog } from './OpenApiPage';

interface Props {
  catalog: OpenApiCatalog;
  userToken: string | null;
  onRequireLogin: () => void;
  onGoAi: () => void;
}

const SECTIONS = [
  { id: 'quickstart', label: '快速开始' },
  { id: 'auth', label: '身份认证' },
  { id: 'endpoints', label: '接口参考' },
  { id: 'dictionary', label: '模型与要素字典' },
  { id: 'errors', label: '常见错误码' },
] as const;

export default function OpenApiDocs({ catalog, userToken, onRequireLogin, onGoAi }: Props) {
  const [active, setActive] = useState<string>('quickstart');
  const [search, setSearch] = useState('');
  const [copied, setCopied] = useState('');

  const origin = typeof window !== 'undefined' ? window.location.origin : 'https://meteo.weishenai.cn';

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
  const quickCurl = `curl -sS "${origin}/api/v1/meteo/forecast?latitude=31.98&longitude=121.09&models=ecmwf_ifs025,gfs_global&hourly=temperature_2m,wind_speed_100m,shortwave_radiation&forecast_days=7&timezone=Asia/Shanghai" \\\n  -H "Authorization: Bearer ${tokenStr}"`;
  const quickPy = `import requests\n\nresp = requests.get(\n    "${origin}/api/v1/meteo/forecast",\n    headers={"Authorization": "Bearer ${tokenStr}"},\n    params={\n        "latitude": 31.98,\n        "longitude": 121.09,\n        "models": "ecmwf_ifs025,gfs_global",\n        "hourly": "temperature_2m,wind_speed_100m,shortwave_radiation",\n        "forecast_days": 7,\n        "timezone": "Asia/Shanghai",\n    },\n    timeout=20,\n)\ndata = resp.json()\nprint(data["hourly_units"])\nprint(data["hourly"]["time"][:5])`;
  const sampleResponse = `{\n  "latitude": 32.0,\n  "longitude": 121.0,\n  "elevation": 4.0,\n  "timezone": "Asia/Shanghai",\n  "hourly_units": {\n    "time": "iso8601",\n    "temperature_2m_ecmwf_ifs025": "°C",\n    "wind_speed_100m_ecmwf_ifs025": "m/s"\n  },\n  "hourly": {\n    "time": ["2026-12-12T00:00", "2026-12-12T01:00", "..."],\n    "temperature_2m_ecmwf_ifs025": [6.8, 6.5, "..."],\n    "wind_speed_100m_ecmwf_ifs025": [5.2, 5.4, "..."]\n  }\n}`;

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
              <h3 className="oa-card-title">快速开始</h3>
              <p className="oa-card-sub">
                通过 REST API 按任意经纬度拉取全球数值天气预报模型（ECMWF IFS / AIFS、NOAA GFS、CMA GRAPES）与 ERA5 历史再分析逐时气象数据。
              </p>
            </div>
            <span className="oa-tag oa-tag-blue">Base URL: {origin}/api/v1/meteo</span>
          </div>

          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 8 }}>
            <strong style={{ fontSize: 13 }}>cURL 示例</strong>
            <button className="oa-btn oa-btn-sm" onClick={() => void copy('q1', quickCurl)}>
              {copied === 'q1' ? '已复制' : '复制'}
            </button>
          </div>
          <pre className="oa-code-block" style={{ marginBottom: 16 }}>{quickCurl}</pre>

          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 8 }}>
            <strong style={{ fontSize: 13 }}>Python 示例</strong>
            <button className="oa-btn oa-btn-sm" onClick={() => void copy('q2', quickPy)}>
              {copied === 'q2' ? '已复制' : '复制'}
            </button>
          </div>
          <pre className="oa-code-block" style={{ marginBottom: 16 }}>{quickPy}</pre>

          <div style={{ marginBottom: 8 }}>
            <strong style={{ fontSize: 13 }}>响应结构示例</strong>
          </div>
          <pre className="oa-code-block">{sampleResponse}</pre>
        </section>

        {/* 2. 身份认证 */}
        <section id="oa-doc-auth" className="oa-card">
          <div className="oa-card-head">
            <div>
              <h3 className="oa-card-title">身份认证</h3>
              <p className="oa-card-sub">登录账号后自动生成您的唯一专属 Token，不限日调用次数，REST API 与 CLI 共用同一 Token。</p>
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
                  <td>放在 HTTP 请求头中，更安全</td>
                </tr>
                <tr>
                  <td>Query 参数</td>
                  <td><code>?apikey={tokenStr}</code></td>
                  <td>方便快速测试或脚本直接拼 URL 调用</td>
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
              <h3 className="oa-card-title">接口参考</h3>
              <p className="oa-card-sub">所有接口均返回 UTF-8 JSON，支持单点及批量坐标（单次最多 10 个坐标点，逗号分隔）。</p>
            </div>
          </div>
          <div className="oa-table-wrap">
            <table className="oa-table">
              <thead>
                <tr>
                  <th>接口路径</th>
                  <th>鉴权</th>
                  <th>主要参数</th>
                  <th>说明</th>
                </tr>
              </thead>
              <tbody>
                <tr>
                  <td><code>GET /api/v1/meteo/forecast</code></td>
                  <td><span className="oa-tag oa-tag-blue">Token</span></td>
                  <td><code>latitude</code>, <code>longitude</code>, <code>models</code>, <code>hourly</code>, <code>daily</code>, <code>forecast_days</code>, <code>past_days</code> (0-92), <code>start_date</code>, <code>end_date</code>, <code>timezone</code></td>
                  <td>单点或多点逐时 / 逐日数值预报（最长 14 天），并支持 <code>past_days</code> 短期历史回溯</td>
                </tr>
                <tr>
                  <td><code>GET /api/v1/meteo/archive</code></td>
                  <td><span className="oa-tag oa-tag-blue">Token</span></td>
                  <td><code>latitude</code>, <code>longitude</code>, <code>start_date</code>, <code>end_date</code>, <code>models</code> (默认 <code>era5_seamless</code>), <code>hourly</code></td>
                  <td>ERA5 历史气象再分析数据（支持多年历史回溯，约有 5 天发布延迟）</td>
                </tr>
                <tr>
                  <td><code>GET /api/v1/meteo/ensemble</code></td>
                  <td><span className="oa-tag oa-tag-blue">Token</span></td>
                  <td><code>latitude</code>, <code>longitude</code>, <code>hourly</code> (<code>temperature_2m</code>, <code>wind_speed_100m</code>, <code>shortwave_radiation</code>, <code>precipitation</code>), <code>forecast_days</code> (1-7)</td>
                  <td>自主商用 ECMWF IFS 51 成员集合预报（中国区 15°–55°N, 70°–138°E），同时返回 51 路原始成员与 <code>mean / p10 / p50 / p90 / min / max</code> 分位汇总</td>
                </tr>
                <tr>
                  <td><code>GET /api/v1/meteo/ensemble/status</code></td>
                  <td><span className="oa-tag oa-tag-green">公开</span></td>
                  <td>无</td>
                  <td>查询 ECMWF 51 成员集合预报的最新起报时间与后台同步进度</td>
                </tr>
                <tr>
                  <td><code>GET /api/v1/meteo/compare</code></td>
                  <td><span className="oa-tag oa-tag-blue">Token</span></td>
                  <td><code>latitude</code>, <code>longitude</code>, <code>variable</code>, <code>models</code>, <code>forecast_days</code></td>
                  <td>多模型横向对比，返回集合均值、各模型极值与最大分歧时刻</td>
                </tr>
                <tr>
                  <td><code>GET /api/v1/meteo/elevation</code></td>
                  <td><span className="oa-tag oa-tag-blue">Token</span></td>
                  <td><code>latitude</code>, <code>longitude</code></td>
                  <td>查询单点或批量坐标的 90m DEM 海拔高程（米）</td>
                </tr>
                <tr>
                  <td><code>GET /api/v1/meteo/models</code></td>
                  <td><span className="oa-tag oa-tag-green">公开</span></td>
                  <td>无</td>
                  <td>获取当前平台可用的数值模型与气象要素字典</td>
                </tr>
              </tbody>
            </table>
          </div>
        </section>

        {/* 4. 模型与要素字典 */}
        <section id="oa-doc-dictionary" className="oa-card">
          <div className="oa-card-head">
            <div>
              <h3 className="oa-card-title">模型与要素字典</h3>
              <p className="oa-card-sub"><code>models</code> 参数支持逗号多选，可用模型全称或简写别名（<code>ifs</code> / <code>aifs</code> / <code>gfs</code> / <code>grapes</code>）。</p>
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
                  <th>特点说明</th>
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
                  <th>适用场景</th>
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

        {/* 5. 常见错误码 */}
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
                  <td>未传 Token 或 Token 已重置，请前往「AI 接入」页面查看最新专属 Token</td>
                </tr>
                <tr>
                  <td><span className="oa-tag oa-tag-red oa-num">502 / 504</span></td>
                  <td>数据引擎短暂超时</td>
                  <td>起报数据同步期间可能出现短暂抖动，建议稍后重试</td>
                </tr>
              </tbody>
            </table>
          </div>
        </section>
      </div>
    </div>
  );
}

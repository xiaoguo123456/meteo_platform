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
  const weatherCurl = `# 1. 城市模糊搜索（免 Token，覆盖全国 3,577 省市区县，支持民族自治县/重名消歧/拼音）\ncurl -sG "${origin}/api/v1/meteo/cities" --data-urlencode "q=朝阳"\n\n# 2. 商业级城市天气（自动附带当地生效预警 + 实况 + 7~14天 + 0~72h 逐时 + 生活指数）\ncurl -sG "${origin}/api/v1/meteo/weather" \\\n  --data-urlencode "city=北京" -d "days=7" -d "hours=24" \\\n  -H "Authorization: Bearer ${tokenStr}"\n\n# 3. 全国实时气象灾害预警（支持按城市/adcode/省份/等级/灾种筛选）\ncurl -sG "${origin}/api/v1/meteo/warnings" \\\n  --data-urlencode "province=江苏" --data-urlencode "level=黄" \\\n  -H "Authorization: Bearer ${tokenStr}"\n\n# 4. 29 省电力现货出清电价 & 新能源功率预测（同一套 Token）\ncurl -sG "${origin}/api/v1/meteo/spot-price" --data-urlencode "province=江苏" \\\n  -H "Authorization: Bearer ${tokenStr}"\ncurl -sG "${origin}/api/v1/meteo/power-forecast" --data-urlencode "region=西北" -d "hours=24" \\\n  -H "Authorization: Bearer ${tokenStr}"`;
  const quickCurl = `curl -sG "${origin}/api/v1/meteo/forecast" \\\n  --data-urlencode "city=江苏南通" \\\n  -d "models=ecmwf_ifs025,gfs_global" \\\n  -d "hourly=temperature_2m,wind_speed_100m,shortwave_radiation" \\\n  -d "forecast_days=7" -d "timezone=Asia/Shanghai" \\\n  -H "Authorization: Bearer ${tokenStr}"`;
  const quickPy = `import requests\n\nresp = requests.get(\n    "${origin}/api/v1/meteo/weather",\n    headers={"Authorization": "Bearer ${tokenStr}"},\n    params={"city": "北京", "days": 7, "hours": 24},\n    timeout=20,\n)\ndata = resp.json()\nprint(data["location"]["display_name"], data["now"]["text"], data["now"]["temp"])\nprint(data["daily"][:3])`;
  const sampleResponse = `{\n  "location": {\n    "adcode": "110000",\n    "name": "北京",\n    "display_name": "北京市",\n    "latitude": 39.905,\n    "longitude": 116.4053\n  },\n  "now": {\n    "temp": -4.2,\n    "feels_like": -8.1,\n    "text": "晴",\n    "icon": "sunny",\n    "humidity": 42,\n    "wind_dir": "西北风",\n    "wind_scale": "2级",\n    "pressure": 1034.5\n  },\n  "daily": [\n    { "date": "2026-12-14", "text": "晴", "temp_min": -10.2, "temp_max": -3.5, "sunrise": "07:27", "sunset": "16:49" }\n  ],\n  "indices": [\n    { "id": "dressing", "name": "穿衣", "level": "寒冷", "advice": "天气寒冷，建议穿厚羽绒服..." }\n  ]\n}`;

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
                支持按全国 3,500+ 省市区县名（模糊匹配 / adcode）或任意经纬度查询商业级城市天气、4 大数值天气预报模型、ERA5 历史与 51 成员集合预报。
              </p>
            </div>
            <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
              <span className="oa-tag oa-tag-blue">Base URL: {origin}/api/v1/meteo</span>
              <a className="oa-btn oa-btn-sm" href="/api/docs" target="_blank" rel="noreferrer" style={{ textDecoration: 'none' }}>
                Swagger 文档
              </a>
              <a className="oa-btn oa-btn-sm" href="/api/openapi.json" target="_blank" rel="noreferrer" style={{ textDecoration: 'none' }}>
                OpenAPI JSON
              </a>
            </div>
          </div>

          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 8 }}>
            <strong style={{ fontSize: 13 }}>商业城市天气 & 城市搜索（cURL）</strong>
            <button className="oa-btn oa-btn-sm" onClick={() => void copy('q0', weatherCurl)}>
              {copied === 'q0' ? '已复制' : '复制'}
            </button>
          </div>
          <pre className="oa-code-block" style={{ marginBottom: 16 }}>{weatherCurl}</pre>

          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 8 }}>
            <strong style={{ fontSize: 13 }}>多模型数值天气预报（cURL，同样支持 city / 经纬度）</strong>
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
              <p className="oa-card-sub">所有接口均返回 UTF-8 JSON，兼容 <code>lat</code>/<code>lon</code>、<code>start</code>/<code>end</code>、<code>model</code> 等常用参数别名；预报支持单次 10 点，高程支持单次 100 点批量查询。</p>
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
                  <td><code>GET /api/v1/meteo/cities</code></td>
                  <td><span className="oa-tag oa-tag-green">公开</span></td>
                  <td><code>q</code> (名称/省市/拼音/adcode), <code>limit</code> (1-50)</td>
                  <td>全国 3,500+ 省/市/区县商业级模糊搜索（GeoAPI），支持重名消歧（如 <code>朝阳市</code> vs <code>朝阳区</code>）与 <code>adcode</code> 精准查找</td>
                </tr>
                <tr>
                  <td><code>GET /api/v1/meteo/weather</code></td>
                  <td><span className="oa-tag oa-tag-blue">Token</span></td>
                  <td><code>city</code> / <code>adcode</code> / <code>latitude</code>+<code>longitude</code>, <code>days</code> (1-14), <code>hours</code> (0-72)</td>
                  <td>商业级生活天气预报：一次返回 <code>now</code> 实况、<code>warnings</code> 当地生效预警、未来 7–14 天逐日（含日出日落）、逐小时预报（<code>hours=0</code> 省略逐时）与 5 项生活指数</td>
                </tr>
                <tr>
                  <td><code>GET /api/v1/meteo/warnings</code></td>
                  <td><span className="oa-tag oa-tag-blue">Token</span></td>
                  <td><code>city</code> / <code>adcode</code> / <code>latitude</code>+<code>longitude</code>, <code>province</code>, <code>level</code> (红/橙/黄/蓝), <code>type</code> (暴雪/大风/寒潮...), <code>limit</code></td>
                  <td>全国实时气象灾害预警（每 5 分钟同步中央气象台主源 + WMO CMA CAP 自动兜底），支持区县/市/省三级自动匹配、正文与防御指南</td>
                </tr>
                <tr>
                  <td><code>GET /api/v1/meteo/forecast</code></td>
                  <td><span className="oa-tag oa-tag-blue">Token</span></td>
                  <td><code>city</code> / <code>adcode</code> / <code>latitude</code>+<code>longitude</code>, <code>models</code>, <code>hourly</code>, <code>daily</code>, <code>forecast_days</code>, <code>past_days</code> (0-92)</td>
                  <td>单点或多点逐时 / 逐日数值预报（最长 14 天），并支持 <code>past_days</code> 短期历史回溯</td>
                </tr>
                <tr>
                  <td><code>GET /api/v1/meteo/archive</code></td>
                  <td><span className="oa-tag oa-tag-blue">Token</span></td>
                  <td><code>city</code> / <code>adcode</code> / <code>latitude</code>+<code>longitude</code>, <code>start_date</code>, <code>end_date</code>, <code>models</code> (默认 <code>era5_seamless</code>), <code>hourly</code></td>
                  <td>ERA5 历史气象再分析数据（1940 年至今，约有 5 天发布延迟；单次查询跨度上限 366 天）</td>
                </tr>
                <tr>
                  <td><code>GET /api/v1/meteo/ensemble</code></td>
                  <td><span className="oa-tag oa-tag-blue">Token</span></td>
                  <td><code>city</code> / <code>adcode</code> / <code>latitude</code>+<code>longitude</code>, <code>hourly</code> (<code>temperature_2m</code>, <code>wind_speed_100m</code>, <code>shortwave_radiation</code>, <code>precipitation</code>), <code>forecast_days</code> (1-7)</td>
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
                  <td><code>latitude</code>/<code>lat</code>, <code>longitude</code>/<code>lon</code>（逗号批量最多 100 点）</td>
                  <td>查询单点或路线轨迹批量坐标的 90m DEM 海拔高程（米）</td>
                </tr>
                <tr>
                  <td><code>GET /api/v1/meteo/spot-price</code></td>
                  <td><span className="oa-tag oa-tag-blue">Token</span></td>
                  <td><code>date</code> (YYYY-MM-DD), <code>province</code> / <code>area_code</code>, <code>include_slots</code></td>
                  <td>中国 29 省电力现货日前与实时出清电价（元/MWh），含峰谷价差、均价与分时曲线</td>
                </tr>
                <tr>
                  <td><code>GET /api/v1/meteo/spot-price/dates</code></td>
                  <td><span className="oa-tag oa-tag-green">公开</span></td>
                  <td>无</td>
                  <td>查询现货电价可用交易日列表及各日是否包含分时曲线 / 日均价</td>
                </tr>
                <tr>
                  <td><code>GET /api/v1/meteo/stations</code></td>
                  <td><span className="oa-tag oa-tag-green">公开</span></td>
                  <td><code>q</code> / <code>keyword</code>, <code>type</code> (wind/solar), <code>province</code>, <code>limit</code></td>
                  <td>检索全国全量风电与光伏新能源场站目录（17,800+ 场站），返回 <code>id</code>、坐标与装机容量</td>
                </tr>
                <tr>
                  <td><code>GET /api/v1/meteo/power-forecast</code></td>
                  <td><span className="oa-tag oa-tag-blue">Token</span></td>
                  <td><code>station_id</code>, <code>model</code> (ifs/aifs/gfs/grapes/all), <code>region</code>, <code>hours</code> (6-48)</td>
                  <td>传 <code>station_id</code> 返回单站 14 天多模型功率与发电量预测；留空返回全国新能源场站七大区域出力与 6 小时爬坡预警</td>
                </tr>
                <tr>
                  <td><code>GET /api/v1/grid/dispatch</code></td>
                  <td><span className="oa-tag oa-tag-blue">Token</span></td>
                  <td><code>hours</code> (24-72), <code>model</code> (ensemble/ifs/aifs/gfs/grapes), <code>region</code></td>
                  <td>全国 8 大同步电网区 / 38 节点 / 70 通道动态消纳、弃风弃光与特高压跨区潮流预报（默认四模式动态最优融合）</td>
                </tr>
                <tr>
                  <td><code>GET /api/v1/grid/watersheds</code></td>
                  <td><span className="oa-tag oa-tag-blue">Token</span></td>
                  <td><code>basin</code> (如 长江三峡/雅砻江), <code>model</code>, <code>compact</code></td>
                  <td>90m-DEM 18 大水电流域（258 子流域 + HBV 融雪 + 新安江河网演进）72h 径流/洪峰预警与 20 座沿海核电基地可用容量</td>
                </tr>
                <tr>
                  <td><code>GET /api/v1/energy/spot-forecast</code></td>
                  <td><span className="oa-tag oa-tag-blue">Token</span></td>
                  <td><code>province</code> / <code>area_code</code>, <code>date</code>, <code>model</code>, <code>power_mw</code>, <code>capacity_mwh</code></td>
                  <td>29 省次日定量日前现货电价预测（元/MWh · <code>P10/P50/P90</code> 置信带）、四模式分歧度与明日储能 1/2 充放实战计划</td>
                </tr>
                <tr>
                  <td><code>GET /api/v1/energy/trading-briefing</code></td>
                  <td><span className="oa-tag oa-tag-blue">Token</span></td>
                  <td><code>date</code>, <code>model</code>, <code>include_markdown</code></td>
                  <td>每日 08:00 盘前电力现货交易晨报（Top 5 套利省份、深谷/高价预警、四模式分歧、通道拥堵与流域水核电 Markdown）</td>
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

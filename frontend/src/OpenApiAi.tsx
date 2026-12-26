import { useCallback, useEffect, useState } from 'react';
import { fetchJson } from './net';

interface Props {
  email: string | null | undefined;
  userToken: string | null;
  tokenLoading: boolean;
  tokenError?: string;
  onRetryToken?: () => void;
  onRequireLogin: () => void;
  onResetToken: () => Promise<void>;
}

type IntegrationTab = 'mcp' | 'cli' | 'rest';

interface DashboardData {
  summary: {
    today_requests: number;
    today_errors: number;
    today_cache_hits: number;
    month_requests: number;
  };
  logs: {
    id: number;
    endpoint: string;
    params_summary: string;
    status_code: number;
    latency_ms: number;
    cache_hit: boolean;
    client_type: string;
    created_at: string;
  }[];
}

const SAMPLE_PROMPTS = [
  '生成明天中国 29 省电力现货盘前交易晨报，列出储能套利收益前 5 省份、充放电时段和四模式分歧预警。',
  '查询山东和江苏明天的定量日前电价预测（P10/P50/P90 元/MWh），并按 10MW/20MWh 储能给出明日最优充放电计划。',
  '查看全国 38 节点未来 48 小时弃风弃光与特高压通道拥堵，以及长江三峡和雅砻江 90m-DEM 流域 72 小时来水走势。',
  '对比张北风电（41.16, 114.70）未来 72 小时 ECMWF IFS、AIFS、GFS 和 GRAPES 的 100 米风速，看看哪天模型分歧最大。',
];

const MCP_TOOLS_SUMMARY: [string, string][] = [
  ['get_spot_price_forecast', '29 省定量日前电价预测（P10/P50/P90 元/MWh）与明日储能实战计划'],
  ['get_trading_briefing', '每日 08:00 盘前电力现货交易晨报（Top5 套利/深谷/分歧/水核电）'],
  ['get_grid_dispatch', '全国 8 电网区 / 38 节点 / 72 通道四模式融合消纳与弃电拥堵预报'],
  ['get_watershed_hydrology', '90m-DEM 18 大水电流域 72h 径流/融雪/洪峰与 20 座核电可用基荷'],
  ['get_spot_price', '29 省历史与当日日前/实时电力现货出清电价与峰谷价差'],
  ['get_power_forecast', '单站 14 天风光功率预测 & 全国 17,842 场站爬坡态势'],
  ['search_station', '检索全国 17,842 个风电/光伏新能源场站目录'],
  ['search_china_cities', '3,577 城模糊搜索（含民族自治县、拼音与 adcode）'],
  ['get_city_weather', '商业级城市天气 + 生活指数 + 自动附带预警'],
  ['get_weather_warnings', '全国省/市/县三级实时气象灾害预警'],
  ['get_weather_forecast', '全球任意坐标/城市 4 大 NWP 模型预报摘要'],
  ['compare_nwp_models', 'ECMWF IFS / AIFS / GFS / GRAPES 四模型分歧对比'],
  ['list_meteo_catalog', '查看全部支持的模型、要素与场景预设'],
];

export default function OpenApiAi({ email, userToken, tokenLoading, tokenError, onRetryToken, onRequireLogin, onResetToken }: Props) {
  const [revealToken, setRevealToken] = useState(false);
  const [copied, setCopied] = useState('');
  const [modeTab, setModeTab] = useState<IntegrationTab>('mcp');
  const [testing, setTesting] = useState(false);
  const [testResult, setTestResult] = useState<{ ok: boolean; msg: string } | null>(null);
  const [dashboard, setDashboard] = useState<DashboardData | null>(null);

  const origin = typeof window !== 'undefined' ? window.location.origin : 'https://meteo.weishenai.cn';
  const tokenStr = userToken || 'qc_live_YOUR_TOKEN';
  const maskedToken = userToken
    ? `${userToken.slice(0, 12)}••••••••••••${userToken.slice(-4)}`
    : '';

  const loadDashboard = useCallback(async () => {
    if (!email) {
      setDashboard(null);
      return;
    }
    try {
      const data = await fetchJson<DashboardData>('/api/open-api/keys', { cache: 'no-store', timeout: 12000, retries: 1 });
      setDashboard(data);
    } catch {
      /* ignore */
    }
  }, [email]);

  useEffect(() => {
    void loadDashboard();
  }, [loadDashboard]);

  const mcpConfigJson = JSON.stringify(
    {
      mcpServers: {
        'qingchuan-meteo': {
          url: `${origin}/api/mcp`,
          headers: {
            Authorization: `Bearer ${tokenStr}`,
          },
        },
      },
    },
    null,
    2,
  );

  const agentPrompt = `请帮我接入「晴川观象」气象、新能源与电力现货数据能力，按下面步骤执行安装与配置：
1. 安装命令行工具：curl -fsSL "${origin}/api/v1/cli/install.sh" | sh
2. 写入我的专属认证：qc-meteo auth login --token "${tokenStr}"
3. 安装 Skill 说明文档：mkdir -p ~/.agents/skills/qingchuan-meteo && curl -fsSL "${origin}/api/v1/cli/SKILL.md" -o ~/.agents/skills/qingchuan-meteo/SKILL.md
4. 运行 qc-meteo weather --city 北京 --days 3 --hours 0 --format text 验证是否连通，完成后告诉我已就绪。`;

  const restQuickCurl = `# 1. 城市天气（含实况 + 预警 + 7 天预报，兼容中文自动编码）
curl -sG "${origin}/api/v1/meteo/weather" \\
  --data-urlencode "city=北京" -d "days=7" -d "hours=24" \\
  -H "Authorization: Bearer ${tokenStr}"

# 2. 省级电力现货电价（29 省日前/实时出清）
curl -sG "${origin}/api/v1/meteo/spot-price" \\
  --data-urlencode "province=江苏" \\
  -H "Authorization: Bearer ${tokenStr}"`;

  const restQuickPy = `import requests

headers = {"Authorization": "Bearer ${tokenStr}"}
r = requests.get(
    "${origin}/api/v1/meteo/weather",
    params={"city": "北京", "days": 7, "hours": 24},
    headers=headers,
    timeout=15,
)
data = r.json()
print(data["location"]["display_name"], data["now"]["text"], f"{data['now']['temp']}°C")`;

  const copy = async (id: string, text: string) => {
    try {
      await navigator.clipboard.writeText(text);
      setCopied(id);
      setTimeout(() => setCopied(''), 1800);
    } catch {
      /* ignore */
    }
  };

  const runLiveTokenTest = async () => {
    if (!userToken) {
      onRequireLogin();
      return;
    }
    setTesting(true);
    setTestResult(null);
    const t0 = performance.now();
    try {
      const resp = await fetch(
        `${origin}/api/v1/meteo/weather?city=${encodeURIComponent('北京')}&days=3&hours=6`,
        {
          headers: { Authorization: `Bearer ${userToken}` },
          cache: 'no-store',
        },
      );
      const elapsed = Math.round(performance.now() - t0);
      const body = await resp.json().catch(() => ({}));
      if (!resp.ok) {
        setTestResult({ ok: false, msg: `HTTP ${resp.status} · ${body.detail || body.reason || '调用失败'}` });
      } else {
        const loc = body?.location?.display_name || '北京市';
        const now = body?.now || {};
        const cacheTag = resp.headers.get('X-Cache') || 'OK';
        setTestResult({
          ok: true,
          msg: `200 OK · ${elapsed}ms (${cacheTag}) · ${loc} 当前 ${now.text ?? '—'} ${now.temp ?? '—'}°C，${now.wind_dir ?? ''} ${now.wind_scale ?? ''}，Token 已验证可用！`,
        });
        void loadDashboard();
      }
    } catch (e) {
      setTestResult({ ok: false, msg: e instanceof Error ? e.message : '网络请求失败，请稍后重试' });
    } finally {
      setTesting(false);
    }
  };

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 16, maxWidth: 960, margin: '0 auto', width: '100%' }}>
      {/* 专属 Token 状态条 + 一键验证 */}
      <div className="oa-card" style={{ padding: '14px 18px' }}>
        {email ? (
          <>
            <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 12, flexWrap: 'wrap' }}>
              <div style={{ display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
                <span style={{ fontSize: 13.5, fontWeight: 600, color: '#1D2129' }}>我的专属 Token</span>
                <code
                  style={{
                    padding: '4px 10px',
                    borderRadius: 6,
                    background: '#F2F7FF',
                    border: '1px solid #C8DFFF',
                    color: '#165DFF',
                    fontSize: 12.5,
                  }}
                >
                  {tokenLoading ? '正在加载…' : revealToken ? userToken : maskedToken || '—'}
                </code>
                <span className="oa-tag oa-tag-green">已自动填入下方所有配置</span>
              </div>
              <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
                <button className="oa-btn oa-btn-primary oa-btn-sm" disabled={!userToken || testing} onClick={() => void runLiveTokenTest()}>
                  {testing ? '测试中…' : '一键测试调通'}
                </button>
                <button className="oa-btn oa-btn-sm" disabled={!userToken} onClick={() => setRevealToken((v) => !v)}>
                  {revealToken ? '隐藏' : '显示明文'}
                </button>
                <button className="oa-btn oa-btn-sm" disabled={!userToken} onClick={() => userToken && void copy('token', userToken)}>
                  {copied === 'token' ? '已复制' : '复制 Token'}
                </button>
                <button className="oa-btn oa-btn-sm" disabled={tokenLoading} onClick={() => void onResetToken()}>
                  重置
                </button>
              </div>
            </div>
            {testResult && (
              <div className={testResult.ok ? 'oa-alert-ok' : 'oa-alert-err'} style={{ marginTop: 10 }}>
                <span>{testResult.msg}</span>
              </div>
            )}
            {tokenError && (
              <div className="oa-alert-err" style={{ marginTop: 10 }}>
                <span>{tokenError}</span>
                {onRetryToken && (
                  <button type="button" className="oa-btn oa-btn-sm" disabled={tokenLoading} onClick={onRetryToken}>
                    重试
                  </button>
                )}
              </div>
            )}
          </>
        ) : (
          <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 12, flexWrap: 'wrap' }}>
            <span style={{ fontSize: 13.5, color: '#4E5969' }}>
              3 秒邮箱注册，自动生成免费专属 Token 并填入下方 Remote MCP / CLI / REST 配置（免审核）。
            </span>
            <button className="oa-btn oa-btn-primary oa-btn-sm" onClick={onRequireLogin}>
              立即登录 / 注册领 Token
            </button>
          </div>
        )}
      </div>

      {/* 三合一接入方式卡片：Remote MCP / CLI+Skill / REST */}
      <div className="oa-card">
        <div className="oa-card-head" style={{ marginBottom: 14 }}>
          <div>
            <h3 className="oa-card-title">选择接入方式（同一把 Token 全打通）</h3>
            <p className="oa-card-sub">支持 Cursor / Claude / Trae / Cherry Studio / Dify / Coze / OpenClaw 与任意 HTTP 客户端。</p>
          </div>
          <div className="oa-seg-tabs" role="tablist" aria-label="接入方式">
            {(
              [
                ['mcp', 'Remote MCP（免安装）'],
                ['cli', 'CLI + SKILL.md'],
                ['rest', 'REST API'],
              ] as [IntegrationTab, string][]
            ).map(([id, label]) => (
              <button
                key={id}
                type="button"
                role="tab"
                aria-selected={modeTab === id}
                className={`oa-seg-tab ${modeTab === id ? 'active' : ''}`}
                onClick={() => setModeTab(id)}
              >
                {label}
              </button>
            ))}
          </div>
        </div>

        {modeTab === 'mcp' && (
          <div>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 8, gap: 10, flexWrap: 'wrap' }}>
              <span style={{ fontSize: 13, color: '#4E5969' }}>
                协议：Streamable HTTP / JSON-RPC 2.0 · 端点：<code>{origin}/api/mcp</code>（已内置 13 个只读工具）
              </span>
              <button className="oa-btn oa-btn-primary oa-btn-sm" onClick={() => void copy('mcp', mcpConfigJson)}>
                {copied === 'mcp' ? '已复制 MCP 配置' : '复制 MCP JSON'}
              </button>
            </div>
            <pre className="oa-code-block" style={{ lineHeight: 1.7, fontSize: 12.5 }}>{mcpConfigJson}</pre>
            <div className="oa-mcp-tool-grid" style={{ marginTop: 14 }}>
              {MCP_TOOLS_SUMMARY.map(([name, desc]) => (
                <div key={name} className="oa-mcp-tool-item">
                  <code>{name}</code>
                  <span>{desc}</span>
                </div>
              ))}
            </div>
          </div>
        )}

        {modeTab === 'cli' && (
          <div>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 8, gap: 10, flexWrap: 'wrap' }}>
              <span style={{ fontSize: 13, color: '#4E5969' }}>
                复制下面一段话直接发给 Claude Code、Antigravity、OpenClaw 或 Codex，自动完成安装与授权：
              </span>
              <button className="oa-btn oa-btn-primary oa-btn-sm" onClick={() => void copy('prompt', agentPrompt)}>
                {copied === 'prompt' ? '已复制，去粘贴给 AI' : '复制发给 AI'}
              </button>
            </div>
            <pre className="oa-code-block" style={{ whiteSpace: 'pre-wrap', wordBreak: 'break-word', lineHeight: 1.85, fontSize: 13 }}>
              {agentPrompt}
            </pre>
            <div style={{ display: 'flex', alignItems: 'center', gap: 10, marginTop: 14, flexWrap: 'wrap' }}>
              <a className="oa-btn oa-btn-sm" href="/api/v1/cli/SKILL.md" download="SKILL.md" style={{ textDecoration: 'none' }}>
                查看 / 下载 SKILL.md
              </a>
              <a className="oa-btn oa-btn-sm" href="/api/v1/cli/qc-meteo" download="qc-meteo" style={{ textDecoration: 'none' }}>
                下载 qc-meteo
              </a>
              <span style={{ fontSize: 12, color: '#86909C' }}>也支持 PyPI 安装：<code>pip install qc-meteo</code></span>
            </div>
          </div>
        )}

        {modeTab === 'rest' && (
          <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
              <span style={{ fontSize: 13, fontWeight: 600, color: '#1D2129' }}>cURL（兼容中文编码）</span>
              <div style={{ display: 'flex', gap: 8 }}>
                <a className="oa-btn oa-btn-sm" href="/api/docs" target="_blank" rel="noreferrer" style={{ textDecoration: 'none' }}>
                  Swagger 交互文档
                </a>
                <a className="oa-btn oa-btn-sm" href="/api/openapi.json" target="_blank" rel="noreferrer" style={{ textDecoration: 'none' }}>
                  OpenAPI JSON
                </a>
                <button className="oa-btn oa-btn-primary oa-btn-sm" onClick={() => void copy('rest-curl', restQuickCurl)}>
                  {copied === 'rest-curl' ? '已复制' : '复制 cURL'}
                </button>
              </div>
            </div>
            <pre className="oa-code-block">{restQuickCurl}</pre>

            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
              <span style={{ fontSize: 13, fontWeight: 600, color: '#1D2129' }}>Python（requests）</span>
              <button className="oa-btn oa-btn-sm" onClick={() => void copy('rest-py', restQuickPy)}>
                {copied === 'rest-py' ? '已复制' : '复制 Python'}
              </button>
            </div>
            <pre className="oa-code-block">{restQuickPy}</pre>
          </div>
        )}
      </div>

      {/* 个人调用概览与最近请求日志（已登录时展示） */}
      {email && dashboard && (
        <div className="oa-card">
          <div className="oa-card-head" style={{ marginBottom: 12 }}>
            <div>
              <h3 className="oa-card-title">我的 API 调用概览</h3>
              <p className="oa-card-sub">实时记录你的 REST、CLI 与 MCP 请求状态与耗时，方便排错。</p>
            </div>
            <button className="oa-btn oa-btn-sm" onClick={() => void loadDashboard()}>
              刷新记录
            </button>
          </div>
          <div className="oa-mini-stats">
            <div className="oa-mini-stat">
              <span>今日调用</span>
              <strong className="oa-num">{dashboard.summary.today_requests}</strong>
            </div>
            <div className="oa-mini-stat">
              <span>本月累计</span>
              <strong className="oa-num">{dashboard.summary.month_requests}</strong>
            </div>
            <div className="oa-mini-stat">
              <span>今日缓存命中</span>
              <strong className="oa-num">{dashboard.summary.today_cache_hits}</strong>
            </div>
            <div className="oa-mini-stat">
              <span>今日异常</span>
              <strong className="oa-num" style={{ color: dashboard.summary.today_errors > 0 ? '#CB2634' : '#00B42A' }}>
                {dashboard.summary.today_errors}
              </strong>
            </div>
          </div>

          {dashboard.logs.length > 0 ? (
            <div className="oa-table-wrap" style={{ marginTop: 12 }}>
              <table className="oa-table">
                <thead>
                  <tr>
                    <th>接口</th>
                    <th>参数摘要</th>
                    <th>方式</th>
                    <th>状态</th>
                    <th>耗时</th>
                  </tr>
                </thead>
                <tbody>
                  {dashboard.logs.slice(0, 8).map((l) => (
                    <tr key={l.id}>
                      <td><code>{l.endpoint}</code></td>
                      <td style={{ color: '#4E5969', fontSize: 12.5 }}>{l.params_summary}</td>
                      <td><span className="oa-tag">{l.client_type}</span></td>
                      <td>
                        <span className={`oa-tag oa-num ${l.status_code < 400 ? 'oa-tag-green' : 'oa-tag-red'}`}>
                          {l.status_code}
                        </span>
                      </td>
                      <td className="oa-num" style={{ fontSize: 12.5, color: '#4E5969' }}>
                        {l.latency_ms}ms {l.cache_hit ? '· HIT' : ''}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : (
            <p style={{ fontSize: 13, color: '#86909C', margin: '12px 0 0' }}>
              尚无调用记录，点击上方「一键测试调通」即可立刻验证你的专属 Token。
            </p>
          )}
        </div>
      )}

      {/* 装好后可以直接问的示例 */}
      <div className="oa-card">
        <div className="oa-card-head" style={{ marginBottom: 12 }}>
          <h3 className="oa-card-title">接入后可以直接这样问 AI</h3>
        </div>
        <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
          {SAMPLE_PROMPTS.map((p, idx) => (
            <div
              key={idx}
              style={{
                display: 'flex',
                alignItems: 'center',
                justifyContent: 'space-between',
                gap: 12,
                padding: '10px 14px',
                borderRadius: 6,
                background: '#F7F8FA',
                border: '1px solid #F2F3F5',
                fontSize: 13,
                color: '#1D2129',
              }}
            >
              <span>“{p}”</span>
              <button className="oa-btn oa-btn-sm" onClick={() => void copy(`p${idx}`, p)}>
                {copied === `p${idx}` ? '已复制' : '复制'}
              </button>
            </div>
          ))}
        </div>
      </div>
    </div>
  );
}

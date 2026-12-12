import { useState } from 'react';

interface Props {
  email: string | null | undefined;
  userToken: string | null;
  tokenLoading: boolean;
  onRequireLogin: () => void;
  onResetToken: () => Promise<void>;
}

const MCP_TOOLS = [
  {
    name: 'get_weather_forecast',
    desc: '按任意经纬度获取多模型气象预报摘要（自动提炼每日极值、峰值时刻与抽样逐时序列，节省约 70% 上下文 Token），支持 basic / wind_power / solar_power / extreme 预设。',
  },
  {
    name: 'compare_nwp_models',
    desc: '一次横向对比 ECMWF IFS、AIFS、NOAA GFS 与 CMA GRAPES，返回各模型极值、集合均值及最大分歧时刻。',
  },
  {
    name: 'search_station',
    desc: '按场站名或省份检索中国风电/光伏新能源场站目录，自动获取场站经纬度与装机容量。',
  },
  {
    name: 'list_meteo_catalog',
    desc: '列出平台支持的模型列表、预设包与逐时气象要素字典。',
  },
];

const SAMPLE_PROMPTS = [
  '帮我查一下江苏南通通州光伏（31.98, 121.09）未来 3 天的光伏专项气象预报，重点分析午间云量对短波辐射的影响。',
  '对比张北风电示范站未来 72 小时 ECMWF IFS、AIFS 和 GFS 的 100 米风速，看看哪天模型分歧最大。',
  '用 qc-meteo 把酒泉风电基地未来 7 天的风电专项气象导出成 CSV，并写一段 Python 脚本统计每天风速大于 8 m/s 的小时数。',
];

export default function OpenApiAi({ email, userToken, tokenLoading, onRequireLogin, onResetToken }: Props) {
  const [mcpClient, setMcpClient] = useState<'cursor' | 'claude' | 'antigravity' | 'http'>('cursor');
  const [revealToken, setRevealToken] = useState(false);
  const [copied, setCopied] = useState('');

  const origin = typeof window !== 'undefined' ? window.location.origin : 'https://your-domain.com';
  const tokenStr = userToken || 'qc_live_YOUR_API_KEY';
  const mcpUrl = `${origin}/api/mcp`;

  const maskedToken = userToken
    ? `${userToken.slice(0, 12)}••••••••••••${userToken.slice(-4)}`
    : '';

  const mcpConfigs: Record<'cursor' | 'claude' | 'antigravity' | 'http', { title: string; pathHint: string; code: string }> = {
    cursor: {
      title: 'Cursor',
      pathHint: '写入 ~/.cursor/mcp.json 或项目根目录 .cursor/mcp.json',
      code: JSON.stringify(
        {
          mcpServers: {
            'qingchuan-meteo': {
              url: mcpUrl,
              headers: { Authorization: `Bearer ${tokenStr}` },
            },
          },
        },
        null,
        2,
      ),
    },
    claude: {
      title: 'Claude Desktop / Claude Code',
      pathHint: 'Claude Code 可直接执行下方命令添加',
      code: `claude mcp add --transport http qingchuan-meteo "${mcpUrl}" \\\n  --header "Authorization: Bearer ${tokenStr}"`,
    },
    antigravity: {
      title: 'Antigravity / Windsurf / Cline',
      pathHint: '在 MCP Server 设置中添加 Streamable HTTP 服务',
      code: JSON.stringify(
        {
          mcpServers: {
            'qingchuan-meteo': {
              serverUrl: mcpUrl,
              headers: { Authorization: `Bearer ${tokenStr}` },
            },
          },
        },
        null,
        2,
      ),
    },
    http: {
      title: 'Dify / Coze / 通用 HTTP',
      pathHint: '填入 Remote MCP (Streamable HTTP) 地址与请求头',
      code: `Endpoint: ${mcpUrl}\nTransport: Streamable HTTP (JSON-RPC 2.0)\nHeader:   Authorization: Bearer ${tokenStr}`,
    },
  };

  const cliInstall = `curl -fsSL "${origin}/api/v1/cli/install.sh" | sh\nqc-meteo auth login --token "${tokenStr}"`;
  const cliExamples = `# 查看可用模型与要素目录\nqc-meteo models --format json\n\n# 按光伏专项预设查询未来 3 天预报\nqc-meteo forecast --lat 31.98 --lon 121.09 --model ifs --preset solar_power --days 3 --format table\n\n# 导出多模型风电数据为 CSV\nqc-meteo forecast --lat 41.16 --lon 114.70 --model ifs,gfs --preset wind_power --days 7 --format csv --output zhangbei.csv\n\n# 横向对比 4 大模型分歧度\nqc-meteo compare --lat 31.98 --lon 121.09 --variable shortwave_radiation --models ifs,aifs,gfs,grapes`;

  const skillCmd = `mkdir -p .agents/skills/qingchuan-meteo\ncurl -fsSL "${origin}/api/v1/cli/SKILL.md" -o .agents/skills/qingchuan-meteo/SKILL.md`;

  const copy = async (id: string, text: string) => {
    try {
      await navigator.clipboard.writeText(text);
      setCopied(id);
      setTimeout(() => setCopied(''), 1600);
    } catch {
      /* ignore */
    }
  };

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
      {/* 极简专属 Token 状态条：登录自动生成并带入下方全部配置，未登录直接提示登录 */}
      <div className="oa-card" style={{ padding: '14px 18px' }}>
        {email ? (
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
              <span className="oa-tag oa-tag-green">已自动带入下方配置</span>
            </div>
            <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
              <button className="oa-btn oa-btn-sm" disabled={!userToken} onClick={() => setRevealToken((v) => !v)}>
                {revealToken ? '隐藏' : '显示明文'}
              </button>
              <button className="oa-btn oa-btn-sm oa-btn-primary" disabled={!userToken} onClick={() => userToken && void copy('token', userToken)}>
                {copied === 'token' ? '已复制' : '复制 Token'}
              </button>
              <button className="oa-btn oa-btn-sm" disabled={tokenLoading} onClick={() => void onResetToken()}>
                重置
              </button>
            </div>
          </div>
        ) : (
          <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 12, flexWrap: 'wrap' }}>
            <span style={{ fontSize: 13.5, color: '#4E5969' }}>
              登录后自动获取您的专属 API Token，并自动填充到下方所有 MCP 与 CLI 配置中。
            </span>
            <button className="oa-btn oa-btn-primary oa-btn-sm" onClick={onRequireLogin}>
              立即登录
            </button>
          </div>
        )}
      </div>

      {/* 卡片 1：Remote MCP 零安装接入 */}
      <div className="oa-card">
        <div className="oa-card-head">
          <div>
            <h3 className="oa-card-title">
              方式一：Remote MCP Server
              <span className="oa-tag oa-tag-blue">推荐 · 零安装</span>
            </h3>
          </div>
        </div>

        <div className="oa-code-tabs">
          <div className="oa-tab-group">
            {(['cursor', 'claude', 'antigravity', 'http'] as const).map((k) => (
              <button
                key={k}
                type="button"
                className={`oa-tab-btn ${mcpClient === k ? 'active' : ''}`}
                onClick={() => setMcpClient(k)}
              >
                {mcpConfigs[k].title}
              </button>
            ))}
          </div>
          <button className="oa-btn oa-btn-sm" onClick={() => void copy('mcp', mcpConfigs[mcpClient].code)}>
            {copied === 'mcp' ? '已复制配置' : '复制配置'}
          </button>
        </div>

        <div style={{ fontSize: 12.5, color: '#86909C', marginBottom: 8 }}>{mcpConfigs[mcpClient].pathHint}</div>
        <pre className="oa-code-block" style={{ marginBottom: 18 }}>{mcpConfigs[mcpClient].code}</pre>

        <div className="oa-label" style={{ marginBottom: 10 }}>内置 4 个 AI 工具</div>
        <div className="oa-ai-grid">
          {MCP_TOOLS.map((t) => (
            <div key={t.name} className="oa-tool-card">
              <div className="oa-tool-name">{t.name}</div>
              <p className="oa-tool-desc">{t.desc}</p>
            </div>
          ))}
        </div>
      </div>

      {/* 卡片 2：Agent-Native CLI + SKILL.md */}
      <div className="oa-card">
        <div className="oa-card-head">
          <div>
            <h3 className="oa-card-title">
              方式二：qc-meteo CLI + SKILL.md
              <span className="oa-tag oa-tag-green">终端 Agent & CSV 导出</span>
            </h3>
          </div>
          <div style={{ display: 'flex', gap: 8 }}>
            <a className="oa-btn oa-btn-sm" href="/api/v1/cli/SKILL.md" download="SKILL.md" style={{ textDecoration: 'none' }}>
              下载 SKILL.md
            </a>
            <a className="oa-btn oa-btn-sm" href="/api/v1/cli/qc-meteo" download="qc-meteo" style={{ textDecoration: 'none' }}>
              下载 qc-meteo
            </a>
          </div>
        </div>

        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 8 }}>
          <strong style={{ fontSize: 13 }}>1. 一键安装 CLI 并自动登录</strong>
          <button className="oa-btn oa-btn-sm" onClick={() => void copy('cli1', cliInstall)}>
            {copied === 'cli1' ? '已复制' : '复制'}
          </button>
        </div>
        <pre className="oa-code-block" style={{ marginBottom: 14 }}>{cliInstall}</pre>

        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 8 }}>
          <strong style={{ fontSize: 13 }}>2. 安装 SKILL.md 到 AI 编程助手</strong>
          <button className="oa-btn oa-btn-sm" onClick={() => void copy('skill', skillCmd)}>
            {copied === 'skill' ? '已复制' : '复制'}
          </button>
        </div>
        <pre className="oa-code-block" style={{ marginBottom: 14 }}>{skillCmd}</pre>

        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 8 }}>
          <strong style={{ fontSize: 13 }}>3. 常用命令示例</strong>
          <button className="oa-btn oa-btn-sm" onClick={() => void copy('cli2', cliExamples)}>
            {copied === 'cli2' ? '已复制' : '复制'}
          </button>
        </div>
        <pre className="oa-code-block">{cliExamples}</pre>
      </div>

      {/* 卡片 3：示例 Prompt */}
      <div className="oa-card">
        <div className="oa-card-head" style={{ marginBottom: 12 }}>
          <h3 className="oa-card-title">示例对话</h3>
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

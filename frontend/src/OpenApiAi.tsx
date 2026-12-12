import { useState } from 'react';

interface Props {
  onGoKeys: () => void;
}

const MCP_TOOLS = [
  {
    name: 'get_weather_forecast',
    desc: '按任意经纬度获取多模型气象预报摘要（自动提炼每日极值、峰值时刻与抽样逐时序列，节省约 70% 上下文 Token），支持 basic / wind_power / solar_power / extreme 预设。',
  },
  {
    name: 'compare_nwp_models',
    desc: '一次横向对比 ECMWF IFS、AIFS、NOAA GFS 与 CMA GRAPES，返回各模型极值、集合均值及最大分歧时刻，帮助 AI 评估预报不确定性。',
  },
  {
    name: 'search_station',
    desc: '按场站名或省份检索中国风电/光伏新能源场站目录，自动获取场站经纬度与装机容量，再串联查询气象预报。',
  },
  {
    name: 'list_meteo_catalog',
    desc: '让 AI 自主发现平台支持的模型列表、预设包与逐时气象要素字典，无需在提示词里硬编码参数。',
  },
];

const SAMPLE_PROMPTS = [
  '帮我查一下江苏南通通州光伏（31.98, 121.09）未来 3 天的光伏专项气象预报，重点分析午间云量对短波辐射的影响。',
  '对比张北风电示范站未来 72 小时 ECMWF IFS、AIFS 和 GFS 的 100 米风速，看看哪天模型分歧最大。',
  '用 qc-meteo 把酒泉风电基地未来 7 天的风电专项气象导出成 CSV，并写一段 Python 脚本统计每天风速大于 8 m/s 的小时数。',
];

export default function OpenApiAi({ onGoKeys }: Props) {
  const [previewToken, setPreviewToken] = useState('');
  const [mcpClient, setMcpClient] = useState<'cursor' | 'claude' | 'antigravity' | 'http'>('cursor');
  const [copied, setCopied] = useState('');

  const origin = typeof window !== 'undefined' ? window.location.origin : 'https://your-domain.com';
  const tokenStr = previewToken.trim() || 'qc_live_YOUR_API_KEY';
  const mcpUrl = `${origin}/api/mcp`;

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
      pathHint: 'Claude Code 可直接执行下方命令行添加，或粘贴到 MCP 配置中',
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
      pathHint: '直接在工作流或 Agent 平台中填入 Remote MCP (Streamable HTTP) 地址与请求头',
      code: `Endpoint: ${mcpUrl}\nTransport: Streamable HTTP (JSON-RPC 2.0)\nHeader:   Authorization: Bearer ${tokenStr}`,
    },
  };

  const cliInstall = `curl -fsSL "${origin}/api/v1/cli/install.sh" | sh\nqc-meteo auth login --token "${tokenStr}"`;
  const cliExamples = `# 1. 查看可用模型与要素目录（统一返回 {"ok": true, "data": ...}）\nqc-meteo models --format json\n\n# 2. 按光伏专项预设查询未来 3 天预报\nqc-meteo forecast --lat 31.98 --lon 121.09 --model ifs --preset solar_power --days 3 --format table\n\n# 3. 导出多模型风电数据为 CSV，供 Python / Pandas 回测使用\nqc-meteo forecast --lat 41.16 --lon 114.70 --model ifs,gfs --preset wind_power --days 7 --format csv --output zhangbei.csv\n\n# 4. 横向对比 4 大模型分歧度\nqc-meteo compare --lat 31.98 --lon 121.09 --variable shortwave_radiation --models ifs,aifs,gfs,grapes`;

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
      {/* 顶部引导与本地 Token 填充条 */}
      <div className="oa-card">
        <div className="oa-card-head" style={{ marginBottom: 12 }}>
          <div>
            <h3 className="oa-card-title">
              AI 原生接入中心
              <span className="oa-tag oa-tag-blue">Remote MCP</span>
              <span className="oa-tag oa-tag-green">Agent-Native CLI + Skill</span>
            </h3>
            <p className="oa-card-sub">
              一套 API Token 同时打通对话式 AI（零安装 Remote MCP）与终端编程 Agent（<code>qc-meteo</code> CLI + <code>SKILL.md</code>）。
            </p>
          </div>
          <button className="oa-btn oa-btn-primary" onClick={onGoKeys}>
            管理 / 创建 API Key
          </button>
        </div>

        <div style={{ display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
          <span className="oa-label" style={{ margin: 0, whiteSpace: 'nowrap' }}>填入你的 Token 自动生成配置（仅本地预览，不上传）：</span>
          <input
            className="oa-input"
            style={{ maxWidth: 360, fontFamily: 'ui-monospace, monospace' }}
            value={previewToken}
            onChange={(e) => setPreviewToken(e.target.value)}
            placeholder="粘贴 qc_live_...（可选）"
          />
        </div>
      </div>

      {/* 卡片 1：Remote MCP 零安装接入 */}
      <div className="oa-card">
        <div className="oa-card-head">
          <div>
            <h3 className="oa-card-title">
              方式一：Remote MCP Server
              <span className="oa-tag oa-tag-blue">推荐 · 零安装</span>
            </h3>
            <p className="oa-card-sub">
              无需本地安装 Python/Node 环境，直接粘贴配置到 Cursor、Claude、Antigravity、Dify 或 Coze 即可让 AI 实时查气象。
            </p>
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

        <div className="oa-label" style={{ marginBottom: 10 }}>内置 4 个面向 AI 优化的高语义 Tool</div>
        <div className="oa-ai-grid">
          {MCP_TOOLS.map((t) => (
            <div key={t.name} className="oa-tool-card">
              <div className="oa-tool-name">{t.name}</div>
              <p className="oa-tool-desc">{t.desc}</p>
            </div>
          ))}
        </div>
      </div>

      {/* 卡片 2：Agent-Native CLI + SKILL.md（参考即梦 CLI 范式） */}
      <div className="oa-card">
        <div className="oa-card-head">
          <div>
            <h3 className="oa-card-title">
              方式二：Agent-Native CLI（qc-meteo）+ SKILL.md
              <span className="oa-tag oa-tag-green">适合终端 Agent & CSV 落盘分析</span>
            </h3>
            <p className="oa-card-sub">
              零第三方依赖单文件命令行，所有命令支持 <code>--format json|csv|table</code> 与统一 JSON 信封，适合 Claude Code、Codex 与量化回测脚本。
            </p>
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
          <strong style={{ fontSize: 13 }}>1. 一键安装 CLI 并保存认证（macOS / Linux / WSL）</strong>
          <button className="oa-btn oa-btn-sm" onClick={() => void copy('cli1', cliInstall)}>
            {copied === 'cli1' ? '已复制' : '复制'}
          </button>
        </div>
        <pre className="oa-code-block" style={{ marginBottom: 14 }}>{cliInstall}</pre>

        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 8 }}>
          <strong style={{ fontSize: 13 }}>2. 给你的 AI 编程助手安装 SKILL.md</strong>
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

      {/* 卡片 3：可以直接发给 AI 的示例 Prompt */}
      <div className="oa-card">
        <div className="oa-card-head" style={{ marginBottom: 12 }}>
          <div>
            <h3 className="oa-card-title">开箱即用的 AI 对话示例</h3>
            <p className="oa-card-sub">配好 MCP 或 Skill 后，直接把下面任意一句话发给 AI 助手即可验证效果。</p>
          </div>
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

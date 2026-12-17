import { useState } from 'react';

interface Props {
  email: string | null | undefined;
  userToken: string | null;
  tokenLoading: boolean;
  tokenError?: string;
  onRetryToken?: () => void;
  onRequireLogin: () => void;
  onResetToken: () => Promise<void>;
}

const SAMPLE_PROMPTS = [
  '帮我查一下江苏南通（31.98, 121.09）未来 3 天的光伏气象预报，重点分析午间云量对短波辐射的影响。',
  '对比张北风电（41.16, 114.70）未来 72 小时 ECMWF IFS、AIFS 和 GFS 的 100 米风速，看看哪天模型分歧最大。',
  '把酒泉风电（39.74, 98.52）未来 7 天的风电气象导出成 CSV，并统计每天风速大于 8 m/s 的小时数。',
];

export default function OpenApiAi({ email, userToken, tokenLoading, tokenError, onRetryToken, onRequireLogin, onResetToken }: Props) {
  const [revealToken, setRevealToken] = useState(false);
  const [copied, setCopied] = useState('');

  const origin = typeof window !== 'undefined' ? window.location.origin : 'https://meteo.weishenai.cn';
  const tokenStr = userToken || '<YOUR_API_KEY>';
  const maskedToken = userToken
    ? `${userToken.slice(0, 12)}••••••••••••${userToken.slice(-4)}`
    : '';

  const agentPrompt = `请帮我接入「晴川观象」气象数据能力，直接按下面步骤执行安装与配置：
1. 安装命令行工具：curl -fsSL "${origin}/api/v1/cli/install.sh" | sh
2. 写入我的专属认证：qc-meteo auth login --token "${tokenStr}"
3. 安装 Skill 说明文档：mkdir -p ~/.agents/skills/qingchuan-meteo && curl -fsSL "${origin}/api/v1/cli/SKILL.md" -o ~/.agents/skills/qingchuan-meteo/SKILL.md
4. 运行 qc-meteo models --format json 验证是否连通，完成后告诉我已就绪。`;

  const copy = async (id: string, text: string) => {
    try {
      await navigator.clipboard.writeText(text);
      setCopied(id);
      setTimeout(() => setCopied(''), 1800);
    } catch {
      /* ignore */
    }
  };

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 16, maxWidth: 920, margin: '0 auto', width: '100%' }}>
      {/* 专属 Token 状态条 */}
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
              <span className="oa-tag oa-tag-green">已自动填入下方指令</span>
            </div>
            <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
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
              登录后自动生成专属 Token 并填入下方指令。
            </span>
            <button className="oa-btn oa-btn-primary oa-btn-sm" onClick={onRequireLogin}>
              立即登录
            </button>
          </div>
        )}
      </div>

      {/* 唯一接入方式：一段话直接发给 AI */}
      <div className="oa-card">
        <div className="oa-card-head">
          <div>
            <h3 className="oa-card-title">复制下面这段话，发给你的 AI 即可完成接入</h3>
            <p className="oa-card-sub">适用于 Claude Code、Cursor、Antigravity、Codex 等任意支持执行命令的 AI Agent。</p>
          </div>
          <button className="oa-btn oa-btn-primary" onClick={() => void copy('prompt', agentPrompt)}>
            {copied === 'prompt' ? '已复制，去粘贴给 AI' : '复制发给 AI'}
          </button>
        </div>

        <pre
          className="oa-code-block"
          style={{ whiteSpace: 'pre-wrap', wordBreak: 'break-word', lineHeight: 1.85, fontSize: 13 }}
        >
          {agentPrompt}
        </pre>

        <div style={{ display: 'flex', alignItems: 'center', gap: 10, marginTop: 14, flexWrap: 'wrap' }}>
          <a className="oa-btn oa-btn-sm" href="/api/v1/cli/SKILL.md" download="SKILL.md" style={{ textDecoration: 'none' }}>
            查看 / 下载 SKILL.md
          </a>
          <a className="oa-btn oa-btn-sm" href="/api/v1/cli/qc-meteo" download="qc-meteo" style={{ textDecoration: 'none' }}>
            下载 qc-meteo
          </a>
        </div>
      </div>

      {/* 装好后可以直接问的示例 */}
      <div className="oa-card">
        <div className="oa-card-head" style={{ marginBottom: 12 }}>
          <h3 className="oa-card-title">装好后可以这样问它</h3>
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

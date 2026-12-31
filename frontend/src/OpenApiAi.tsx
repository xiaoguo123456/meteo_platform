import { useCallback, useEffect, useState } from 'react';
import { fetchJson, mutateJson } from './net';

interface Props {
  email: string | null | undefined;
  userToken: string | null;
  tokenLoading: boolean;
  tokenError?: string;
  initialSection?: 'overview' | 'ai';
  onRetryToken?: () => void;
  onRequireLogin: () => void;
  onResetToken: () => Promise<void>;
}

type ConsoleSection = 'overview' | 'ai';
type IntegrationTab = 'mcp' | 'cli' | 'rest';

interface ApiKeyItem {
  id: number;
  name: string;
  masked_key: string;
  token?: string;
  scope: 'all' | 'tiles_only' | string;
  allowed_referers: string[];
  status: 'active' | 'disabled' | string;
  total_requests: number;
  last_used_at: string | null;
  created_at: string;
}

interface DashboardData {
  summary: {
    today_requests: number;
    today_errors: number;
    today_cache_hits: number;
    month_requests: number;
    tile_rpm_limit?: number;
    tile_daily_limit?: number;
    active_keys?: number;
    max_keys?: number;
  };
  keys: ApiKeyItem[];
  logs: {
    id: number;
    key_name?: string;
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
  ['get_spot_price_forecast', '29 省定量日前电价预测（P10/P50/P90 元/MWh）与明日储能计划'],
  ['get_trading_briefing', '每日 08:00 盘前电力现货交易晨报'],
  ['get_grid_dispatch', '全国 8 电网区 / 38 节点 / 72 通道消纳与弃电拥堵预报'],
  ['get_watershed_hydrology', '18 大水电流域 72h 径流与 20 座核电可用基荷'],
  ['get_spot_price', '29 省日前/实时电力现货出清电价与峰谷价差'],
  ['get_power_forecast', '单站 14 天风光功率预测与全国区域爬坡态势'],
  ['search_station', '检索全国 17,842 个风电/光伏新能源场站目录'],
  ['search_china_cities', '3,577 城模糊搜索（中文、拼音与 adcode）'],
  ['get_city_weather', '城市实况天气、预报、生活指数与当地预警'],
  ['get_weather_warnings', '全国省/市/县三级实时气象灾害预警'],
  ['get_weather_forecast', '全球任意坐标/城市 4 大 NWP 模型预报'],
  ['compare_nwp_models', 'ECMWF IFS / AIFS / GFS / GRAPES 四模型对比'],
  ['list_meteo_catalog', '查看全部支持的模型与气象要素字典'],
];

export default function OpenApiAi({
  email,
  userToken,
  tokenLoading,
  tokenError,
  initialSection = 'overview',
  onRetryToken,
  onRequireLogin,
  onResetToken,
}: Props) {
  const [section, setSection] = useState<ConsoleSection>(initialSection);
  const [revealToken, setRevealToken] = useState(false);
  const [copied, setCopied] = useState('');
  const [modeTab, setModeTab] = useState<IntegrationTab>('mcp');
  const [testing, setTesting] = useState(false);
  const [testResult, setTestResult] = useState<{ ok: boolean; msg: string } | null>(null);
  const [dashboard, setDashboard] = useState<DashboardData | null>(null);

  // 前端瓦片专用 Key（域名白名单）管理状态
  const [createOpen, setCreateOpen] = useState(false);
  const [newKeyName, setNewKeyName] = useState('');
  const [newKeyDomains, setNewKeyDomains] = useState('');
  const [keyBusy, setKeyBusy] = useState(false);
  const [keyError, setKeyError] = useState('');
  const [revealedKeyIds, setRevealedKeyIds] = useState<Record<number, boolean>>({});
  const [editingKeyId, setEditingKeyId] = useState<number | null>(null);
  const [editDomains, setEditDomains] = useState('');
  const [confirmDeleteId, setConfirmDeleteId] = useState<number | null>(null);

  useEffect(() => {
    setSection(initialSection);
  }, [initialSection]);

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
      const data = await fetchJson<DashboardData>('/api/open-api/keys', {
        cache: 'no-store',
        timeout: 12000,
        retries: 1,
      });
      setDashboard(data);
    } catch {
      /* ignore */
    }
  }, [email]);

  useEffect(() => {
    void loadDashboard();
  }, [loadDashboard]);

  const switchSection = (next: ConsoleSection) => {
    setSection(next);
    if (typeof window !== 'undefined') {
      const target = next === 'ai' ? '#api-console?section=ai' : '#api-console';
      if (window.location.hash !== target) {
        window.history.replaceState(null, '', target);
      }
    }
  };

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

  const restQuickCurl = `# 1. 城市天气
curl -sG "${origin}/api/v1/meteo/weather" \\
  --data-urlencode "city=北京" -d "days=7" -d "hours=24" \\
  -H "Authorization: Bearer ${tokenStr}"

# 2. 东亚气象瓦片 (ECMWF 9km 气温)
curl -s "${origin}/api/v1/meteo/tiles/ifs01/temperature/latest/latest/5/26/12.webp?apikey=${tokenStr}" -o tile.webp`;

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
          msg: `200 OK · ${elapsed}ms (${cacheTag}) · ${loc} ${now.text ?? '—'} ${now.temp ?? '—'}°C`,
        });
        void loadDashboard();
      }
    } catch (e) {
      setTestResult({ ok: false, msg: e instanceof Error ? e.message : '网络请求失败' });
    } finally {
      setTesting(false);
    }
  };

  const tileKeys = (dashboard?.keys ?? []).filter((k) => k.scope === 'tiles_only');

  const handleCreateTileKey = async () => {
    const cleanName = newKeyName.trim();
    if (!cleanName) {
      setKeyError('请输入密钥名称');
      return;
    }
    setKeyBusy(true);
    setKeyError('');
    try {
      const created = await mutateJson<{ id: number; token?: string }>('/api/open-api/keys', {
        method: 'POST',
        body: {
          name: cleanName,
          scope: 'tiles_only',
          allowed_referers: newKeyDomains.trim(),
        },
        timeout: 12000,
      });
      setNewKeyName('');
      setNewKeyDomains('');
      setCreateOpen(false);
      if (created?.id) {
        setRevealedKeyIds((prev) => ({ ...prev, [created.id]: true }));
      }
      await loadDashboard();
    } catch (e) {
      setKeyError(e instanceof Error ? e.message : '创建失败');
    } finally {
      setKeyBusy(false);
    }
  };

  const handleSaveDomains = async (keyId: number) => {
    setKeyBusy(true);
    setKeyError('');
    try {
      await mutateJson(`/api/open-api/keys/${keyId}`, {
        method: 'PATCH',
        body: { allowed_referers: editDomains.trim() },
        timeout: 12000,
      });
      setEditingKeyId(null);
      await loadDashboard();
    } catch (e) {
      setKeyError(e instanceof Error ? e.message : '域名白名单更新失败');
    } finally {
      setKeyBusy(false);
    }
  };

  const handleToggleKeyStatus = async (item: ApiKeyItem) => {
    setKeyBusy(true);
    setKeyError('');
    try {
      await mutateJson(`/api/open-api/keys/${item.id}`, {
        method: 'PATCH',
        body: { status: item.status === 'active' ? 'disabled' : 'active' },
        timeout: 12000,
      });
      await loadDashboard();
    } catch (e) {
      setKeyError(e instanceof Error ? e.message : '状态切换失败');
    } finally {
      setKeyBusy(false);
    }
  };

  const handleDeleteKey = async (keyId: number) => {
    setKeyBusy(true);
    setKeyError('');
    try {
      await mutateJson(`/api/open-api/keys/${keyId}`, {
        method: 'DELETE',
        timeout: 12000,
      });
      setConfirmDeleteId(null);
      if (editingKeyId === keyId) setEditingKeyId(null);
      await loadDashboard();
    } catch (e) {
      setKeyError(e instanceof Error ? e.message : '删除失败');
    } finally {
      setKeyBusy(false);
    }
  };

  return (
    <div className="oa-console-wrap">
      {/* 控制台子分区切换 */}
      <div className="oa-console-header">
        <div className="oa-seg-tabs" role="tablist" aria-label="控制台分区">
          <button
            type="button"
            role="tab"
            aria-selected={section === 'overview'}
            className={`oa-seg-tab ${section === 'overview' ? 'active' : ''}`}
            onClick={() => switchSection('overview')}
          >
            概览与密钥
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={section === 'ai'}
            className={`oa-seg-tab ${section === 'ai' ? 'active' : ''}`}
            onClick={() => switchSection('ai')}
          >
            AI 接入 (MCP · CLI · Skill)
          </button>
        </div>

        <div className="oa-console-quotas oa-num">
          <span className="oa-tag">JSON 120 次/分</span>
          <span className="oa-tag oa-tag-blue">瓦片 3,600 张/分</span>
          <span className="oa-tag">瓦片 200,000 张/日</span>
        </div>
      </div>

      {/* 专属 Token 管理栏 */}
      <div className="oa-card oa-token-card">
        {email ? (
          <>
            <div className="oa-token-row">
              <div className="oa-token-info">
                <span className="oa-token-label">API Token</span>
                <span className="oa-tag">全能密钥</span>
                <code className="oa-token-pill">
                  {tokenLoading ? '加载中…' : revealToken ? userToken : maskedToken || '—'}
                </code>
              </div>
              <div className="oa-token-actions">
                <button
                  type="button"
                  className="oa-btn oa-btn-primary oa-btn-sm"
                  disabled={!userToken || testing}
                  onClick={() => void runLiveTokenTest()}
                >
                  {testing ? '测试中…' : '测试连通性'}
                </button>
                <button
                  type="button"
                  className="oa-btn oa-btn-sm"
                  disabled={!userToken}
                  onClick={() => setRevealToken((v) => !v)}
                >
                  {revealToken ? '隐藏' : '显示'}
                </button>
                <button
                  type="button"
                  className="oa-btn oa-btn-sm"
                  disabled={!userToken}
                  onClick={() => userToken && void copy('token', userToken)}
                >
                  {copied === 'token' ? '已复制' : '复制'}
                </button>
                <button
                  type="button"
                  className="oa-btn oa-btn-sm"
                  disabled={tokenLoading}
                  onClick={() => void onResetToken()}
                >
                  重置
                </button>
              </div>
            </div>
            {testResult && (
              <div className={testResult.ok ? 'oa-alert-ok oa-mt-10' : 'oa-alert-err oa-mt-10'}>
                <span>{testResult.msg}</span>
              </div>
            )}
            {tokenError && (
              <div className="oa-alert-err oa-mt-10">
                <span>{tokenError}</span>
                {onRetryToken && (
                  <button
                    type="button"
                    className="oa-btn oa-btn-sm"
                    disabled={tokenLoading}
                    onClick={onRetryToken}
                  >
                    重试
                  </button>
                )}
              </div>
            )}
          </>
        ) : (
          <div className="oa-token-row">
            <span className="oa-token-guest">登录后自动生成个人专属 API Token（REST · 气象瓦片 · MCP 通用）</span>
            <button type="button" className="oa-btn oa-btn-primary oa-btn-sm" onClick={onRequireLogin}>
              立即登录
            </button>
          </div>
        )}
      </div>

      {section === 'overview' && (
        <>
          {email && (
            <div className="oa-card">
              <div className="oa-card-head">
                <div className="oa-card-head-left">
                  <h3 className="oa-card-title">前端瓦片专用 Key</h3>
                  <span className="oa-tag oa-tag-blue">仅限瓦片 · 域名白名单</span>
                </div>
                <button
                  type="button"
                  className="oa-btn oa-btn-primary oa-btn-sm"
                  disabled={keyBusy}
                  onClick={() => {
                    setCreateOpen((v) => !v);
                    setKeyError('');
                  }}
                >
                  {createOpen ? '收起' : '新建瓦片 Key'}
                </button>
              </div>

              {createOpen && (
                <div className="oa-tile-key-form">
                  <div className="oa-tile-key-form-grid">
                    <label className="oa-tile-key-field">
                      <span className="oa-tile-key-field-label">密钥名称</span>
                      <input
                        className="oa-input"
                        value={newKeyName}
                        maxLength={60}
                        onChange={(e) => setNewKeyName(e.target.value)}
                        placeholder="如：官网地图前端"
                      />
                    </label>
                    <label className="oa-tile-key-field">
                      <span className="oa-tile-key-field-label">Referer / Origin 域名白名单</span>
                      <input
                        className="oa-input"
                        value={newKeyDomains}
                        onChange={(e) => setNewKeyDomains(e.target.value)}
                        placeholder="如 *.example.com, example.com, localhost（留空不限）"
                      />
                    </label>
                  </div>
                  <div className="oa-tile-key-form-actions">
                    <button
                      type="button"
                      className="oa-btn oa-btn-sm"
                      disabled={keyBusy}
                      onClick={() => {
                        setCreateOpen(false);
                        setKeyError('');
                      }}
                    >
                      取消
                    </button>
                    <button
                      type="button"
                      className="oa-btn oa-btn-primary oa-btn-sm"
                      disabled={keyBusy}
                      onClick={() => void handleCreateTileKey()}
                    >
                      {keyBusy ? '创建中…' : '确认创建'}
                    </button>
                  </div>
                </div>
              )}

              {keyError && (
                <div className="oa-alert-err oa-mt-10" role="alert">
                  <span>{keyError}</span>
                </div>
              )}

              {tileKeys.length > 0 ? (
                <div className="oa-tile-key-list">
                  {tileKeys.map((k) => {
                    const isRevealed = Boolean(revealedKeyIds[k.id]);
                    const isEditing = editingKeyId === k.id;
                    const isConfirmDel = confirmDeleteId === k.id;
                    return (
                      <div key={k.id} className="oa-tile-key-row">
                        <div className="oa-tile-key-top">
                          <div className="oa-tile-key-meta">
                            <strong className="oa-tile-key-name">{k.name}</strong>
                            <span className={`oa-tag ${k.status === 'active' ? 'oa-tag-green' : 'oa-tag-orange'}`}>
                              {k.status === 'active' ? '启用' : '已停用'}
                            </span>
                            <code className="oa-token-pill">
                              {isRevealed && k.token ? k.token : k.masked_key}
                            </code>
                          </div>

                          <div className="oa-tile-key-actions">
                            {k.token && (
                              <>
                                <button
                                  type="button"
                                  className="oa-btn oa-btn-sm"
                                  onClick={() =>
                                    setRevealedKeyIds((prev) => ({ ...prev, [k.id]: !prev[k.id] }))
                                  }
                                >
                                  {isRevealed ? '隐藏' : '显示'}
                                </button>
                                <button
                                  type="button"
                                  className="oa-btn oa-btn-sm"
                                  onClick={() => k.token && void copy(`tk-${k.id}`, k.token)}
                                >
                                  {copied === `tk-${k.id}` ? '已复制' : '复制'}
                                </button>
                              </>
                            )}
                            <button
                              type="button"
                              className="oa-btn oa-btn-sm"
                              disabled={keyBusy}
                              onClick={() => {
                                if (isEditing) {
                                  setEditingKeyId(null);
                                } else {
                                  setEditingKeyId(k.id);
                                  setEditDomains(k.allowed_referers.join(', '));
                                  setKeyError('');
                                }
                              }}
                            >
                              {isEditing ? '取消编辑' : '编辑域名'}
                            </button>
                            <button
                              type="button"
                              className="oa-btn oa-btn-sm"
                              disabled={keyBusy}
                              onClick={() => void handleToggleKeyStatus(k)}
                            >
                              {k.status === 'active' ? '停用' : '启用'}
                            </button>
                            {isConfirmDel ? (
                              <>
                                <button
                                  type="button"
                                  className="oa-btn oa-btn-danger oa-btn-sm"
                                  disabled={keyBusy}
                                  onClick={() => void handleDeleteKey(k.id)}
                                >
                                  确认删除
                                </button>
                                <button
                                  type="button"
                                  className="oa-btn oa-btn-sm"
                                  disabled={keyBusy}
                                  onClick={() => setConfirmDeleteId(null)}
                                >
                                  取消
                                </button>
                              </>
                            ) : (
                              <button
                                type="button"
                                className="oa-btn oa-btn-sm"
                                disabled={keyBusy}
                                onClick={() => setConfirmDeleteId(k.id)}
                              >
                                删除
                              </button>
                            )}
                          </div>
                        </div>

                        {isEditing ? (
                          <div className="oa-tile-key-edit">
                            <input
                              className="oa-input"
                              value={editDomains}
                              onChange={(e) => setEditDomains(e.target.value)}
                              placeholder="如 *.example.com, example.com, localhost（留空不限）"
                              aria-label="编辑域名白名单"
                            />
                            <button
                              type="button"
                              className="oa-btn oa-btn-primary oa-btn-sm"
                              disabled={keyBusy}
                              onClick={() => void handleSaveDomains(k.id)}
                            >
                              保存
                            </button>
                          </div>
                        ) : (
                          <div className="oa-tile-key-domains">
                            {k.allowed_referers.length > 0 ? (
                              k.allowed_referers.map((dom) => (
                                <code key={dom} className="oa-domain-chip">
                                  {dom}
                                </code>
                              ))
                            ) : (
                              <span className="oa-tag">不限域名</span>
                            )}
                          </div>
                        )}
                      </div>
                    );
                  })}
                </div>
              ) : (
                <div className="oa-empty-inline">暂未创建前端瓦片专用 Key</div>
              )}
            </div>
          )}

          {email && dashboard ? (
            <div className="oa-card">
              <div className="oa-card-head">
                <h3 className="oa-card-title">调用统计与最近请求</h3>
                <button type="button" className="oa-btn oa-btn-sm" onClick={() => void loadDashboard()}>
                  刷新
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
                  <strong
                    className={`oa-num ${dashboard.summary.today_errors > 0 ? 'oa-val-err' : 'oa-val-ok'}`}
                  >
                    {dashboard.summary.today_errors}
                  </strong>
                </div>
              </div>

              {dashboard.logs.length > 0 ? (
                <div className="oa-table-wrap oa-mt-14">
                  <table className="oa-table">
                    <thead>
                      <tr>
                        <th>接口</th>
                        <th>参数摘要</th>
                        <th>来源</th>
                        <th>状态</th>
                        <th>耗时</th>
                      </tr>
                    </thead>
                    <tbody>
                      {dashboard.logs.slice(0, 12).map((l) => (
                        <tr key={l.id}>
                          <td><code>{l.endpoint}</code></td>
                          <td>{l.params_summary}</td>
                          <td><span className="oa-tag">{l.client_type}</span></td>
                          <td>
                            <span className={`oa-tag oa-num ${l.status_code < 400 ? 'oa-tag-green' : 'oa-tag-red'}`}>
                              {l.status_code}
                            </span>
                          </td>
                          <td className="oa-num">
                            {l.latency_ms}ms{l.cache_hit ? ' · HIT' : ''}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              ) : (
                <div className="oa-empty-inline">暂无调用记录</div>
              )}
            </div>
          ) : (
            <div className="oa-card">
              <div className="oa-card-head">
                <h3 className="oa-card-title">配额规格</h3>
              </div>
              <div className="oa-table-wrap">
                <table className="oa-table">
                  <thead>
                    <tr>
                      <th>接口类别</th>
                      <th>分钟并发上限</th>
                      <th>日调用上限</th>
                      <th>认证方式</th>
                    </tr>
                  </thead>
                  <tbody>
                    <tr>
                      <td>常规 JSON 数据 API</td>
                      <td className="oa-num">120 次/分</td>
                      <td className="oa-num">200,000 次/日</td>
                      <td><code>Authorization: Bearer</code> / <code>X-API-Key</code></td>
                    </tr>
                    <tr>
                      <td>东亚气象瓦片 API</td>
                      <td className="oa-num">3,600 张/分</td>
                      <td className="oa-num">200,000 张/日</td>
                      <td>全能 Token / 前端瓦片专用 Key（域名白名单）</td>
                    </tr>
                    <tr>
                      <td>Remote MCP Server</td>
                      <td className="oa-num">120 次/分</td>
                      <td className="oa-num">200,000 次/日</td>
                      <td><code>Authorization: Bearer</code></td>
                    </tr>
                  </tbody>
                </table>
              </div>
            </div>
          )}
        </>
      )}

      {section === 'ai' && (
        <>
          <div className="oa-card">
            <div className="oa-card-head">
              <h3 className="oa-card-title">快速接入</h3>
              <div className="oa-seg-tabs" role="tablist" aria-label="接入方式">
                {(
                  [
                    ['mcp', 'Remote MCP'],
                    ['cli', 'CLI + SKILL.md'],
                    ['rest', 'REST / 瓦片'],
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
                <div className="oa-code-tabs">
                  <span className="oa-tag oa-tag-blue">POST {origin}/api/mcp</span>
                  <button
                    type="button"
                    className="oa-btn oa-btn-primary oa-btn-sm"
                    onClick={() => void copy('mcp', mcpConfigJson)}
                  >
                    {copied === 'mcp' ? '已复制' : '复制 MCP JSON'}
                  </button>
                </div>
                <pre className="oa-code-block">{mcpConfigJson}</pre>
                <div className="oa-mcp-tool-grid oa-mt-14">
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
                <div className="oa-code-tabs">
                  <div className="oa-doc-head-actions">
                    <a className="oa-btn oa-btn-sm oa-link-btn" href="/api/v1/cli/SKILL.md" download="SKILL.md">
                      SKILL.md
                    </a>
                    <a className="oa-btn oa-btn-sm oa-link-btn" href="/api/v1/cli/qc-meteo" download="qc-meteo">
                      qc-meteo
                    </a>
                  </div>
                  <button
                    type="button"
                    className="oa-btn oa-btn-primary oa-btn-sm"
                    onClick={() => void copy('prompt', agentPrompt)}
                  >
                    {copied === 'prompt' ? '已复制' : '复制 Agent 安装指令'}
                  </button>
                </div>
                <pre className="oa-code-block oa-code-wrap">{agentPrompt}</pre>
              </div>
            )}

            {modeTab === 'rest' && (
              <div className="oa-rest-stack">
                <div className="oa-code-tabs">
                  <strong className="oa-sub-label">cURL</strong>
                  <button
                    type="button"
                    className="oa-btn oa-btn-primary oa-btn-sm"
                    onClick={() => void copy('rest-curl', restQuickCurl)}
                  >
                    {copied === 'rest-curl' ? '已复制' : '复制 cURL'}
                  </button>
                </div>
                <pre className="oa-code-block">{restQuickCurl}</pre>

                <div className="oa-code-tabs oa-mt-10">
                  <strong className="oa-sub-label">Python</strong>
                  <button
                    type="button"
                    className="oa-btn oa-btn-sm"
                    onClick={() => void copy('rest-py', restQuickPy)}
                  >
                    {copied === 'rest-py' ? '已复制' : '复制 Python'}
                  </button>
                </div>
                <pre className="oa-code-block">{restQuickPy}</pre>
              </div>
            )}
          </div>

          <div className="oa-card">
            <div className="oa-card-head">
              <h3 className="oa-card-title">Agent 示例指令</h3>
            </div>
            <div className="oa-prompt-list">
              {SAMPLE_PROMPTS.map((p, idx) => (
                <div key={idx} className="oa-prompt-row">
                  <span>{p}</span>
                  <button
                    type="button"
                    className="oa-btn oa-btn-sm"
                    onClick={() => void copy(`p${idx}`, p)}
                  >
                    {copied === `p${idx}` ? '已复制' : '复制'}
                  </button>
                </div>
              ))}
            </div>
          </div>
        </>
      )}
    </div>
  );
}

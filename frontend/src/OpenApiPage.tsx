import { useCallback, useEffect, useRef, useState } from 'react';
import './open-api.css';
import { RequestError, fetchJson, mutateJson } from './net';
import OpenApiPlayground from './OpenApiPlayground';
import OpenApiDocs from './OpenApiDocs';
import OpenApiTileDemo from './OpenApiTileDemo';
import OpenApiAi from './OpenApiAi';

export interface OpenApiCatalog {
  models: {
    id: string;
    alias: string;
    name: string;
    provider: string;
    resolution: string;
    max_days: number;
    update_cycle: string;
    tag: string;
    description: string;
  }[];
  variable_groups: {
    id: string;
    label: string;
    items: { id: string; label: string; unit: string; scene: string }[];
  }[];
  presets: {
    id: string;
    label: string;
    description: string;
    hourly: string[];
    default_models: string[];
  }[];
  quick_locations: {
    id: string;
    name: string;
    latitude: number;
    longitude: number;
    tag: string;
  }[];
}

export type OpenApiTab = 'docs' | 'demo' | 'playground' | 'console';

interface Props {
  tab: OpenApiTab;
  consoleSection?: 'overview' | 'ai';
  email: string | null | undefined;
  onNavigateTab: (tab: OpenApiTab, hashQuery?: string) => void;
  onRequireLogin: () => void;
  onAuthExpired: () => void;
}

const PORTAL_TABS: { id: OpenApiTab; label: string; badge?: string }[] = [
  { id: 'playground', label: '在线调试' },
  { id: 'console', label: '控制台' },
  { id: 'docs', label: '开发文档' },
  { id: 'demo', label: '示例中心', badge: 'NEW' },
];

// 内置完整静态目录，免去一次跨境 HTTP 请求，秒开气象 API 页面
const STATIC_CATALOG: OpenApiCatalog = {
  models: [
    { id: 'ecmwf_ifs025', alias: 'ifs', name: 'ECMWF IFS', provider: '欧洲中期天气预报中心', resolution: '0.25° (~25 km)', max_days: 10, update_cycle: '每 6 小时', tag: '推荐', description: '全球数值天气预报标杆模型，对中纬度锋面、风电功率与辐照度预报稳定性最佳。' },
    { id: 'ecmwf_aifs025_single', alias: 'aifs', name: 'ECMWF AIFS', provider: 'ECMWF AI 预报系统', resolution: '0.25° (~25 km)', max_days: 10, update_cycle: '每 6 小时', tag: 'AI 大模型', description: 'ECMWF 人工智能气象大模型，对大尺度环流与中长期气温/风速趋势捕捉出色。' },
    { id: 'gfs_global', alias: 'gfs', name: 'NOAA GFS', provider: '美国国家海洋和大气管理局', resolution: '0.25° (~25 km)', max_days: 14, update_cycle: '每 6 小时', tag: '14天', description: '覆盖长达 14 天预报时效，变量体系完整，适合中长期趋势与多模型集成对照。' },
    { id: 'cma_grapes_global', alias: 'grapes', name: 'CMA GRAPES', provider: '中国气象局', resolution: '0.125° (~12.5 km)', max_days: 10, update_cycle: '每 6 小时', tag: '0.125°', description: '中国气象局全球同化预报系统，中国区域地形同化精细，分辨率达 0.125°。' },
  ],
  variable_groups: [
    {
      id: 'temperature',
      label: '温度与湿度',
      items: [
        { id: 'temperature_2m', label: '2m 气温', unit: '°C', scene: '通用' },
        { id: 'relative_humidity_2m', label: '2m 相对湿度', unit: '%', scene: '通用' },
        { id: 'dew_point_2m', label: '2m 露点温度', unit: '°C', scene: '通用' },
        { id: 'apparent_temperature', label: '体感温度', unit: '°C', scene: '通用' },
      ],
    },
    {
      id: 'wind',
      label: '风场（风电核心）',
      items: [
        { id: 'wind_speed_10m', label: '10m 风速', unit: 'm/s', scene: '通用' },
        { id: 'wind_direction_10m', label: '10m 风向', unit: '°', scene: '通用' },
        { id: 'wind_speed_80m', label: '80m 风速', unit: 'm/s', scene: '风电' },
        { id: 'wind_speed_100m', label: '100m 风速', unit: 'm/s', scene: '风电' },
        { id: 'wind_direction_100m', label: '100m 风向', unit: '°', scene: '风电' },
        { id: 'wind_gusts_10m', label: '10m 阵风', unit: 'm/s', scene: '极端' },
      ],
    },
    {
      id: 'radiation',
      label: '辐射与云量（光伏核心）',
      items: [
        { id: 'shortwave_radiation', label: '总短波辐射 (GHI)', unit: 'W/m²', scene: '光伏' },
        { id: 'direct_radiation', label: '直接辐射 (DNI 水平)', unit: 'W/m²', scene: '光伏' },
        { id: 'diffuse_radiation', label: '散射辐射 (DHI)', unit: 'W/m²', scene: '光伏' },
        { id: 'cloud_cover', label: '总云量', unit: '%', scene: '光伏' },
        { id: 'cloud_cover_low', label: '低云量', unit: '%', scene: '光伏' },
        { id: 'cloud_cover_mid', label: '中云量', unit: '%', scene: '光伏' },
        { id: 'cloud_cover_high', label: '高云量', unit: '%', scene: '光伏' },
      ],
    },
    {
      id: 'precip_pressure',
      label: '降水与气压',
      items: [
        { id: 'precipitation', label: '降水量', unit: 'mm', scene: '通用' },
        { id: 'rain', label: '降雨量', unit: 'mm', scene: '通用' },
        { id: 'snowfall', label: '降雪量', unit: 'cm', scene: '极端' },
        { id: 'pressure_msl', label: '海平面气压', unit: 'hPa', scene: '通用' },
        { id: 'surface_pressure', label: '地表气压', unit: 'hPa', scene: '风电' },
      ],
    },
  ],
  presets: [],
  quick_locations: [
    { id: 'nantong-solar', name: '江苏南通 · 通州光伏', latitude: 31.98, longitude: 121.09, tag: '光伏' },
    { id: 'zhangbei-wind', name: '河北张北 · 风电示范站', latitude: 41.16, longitude: 114.7, tag: '风电' },
    { id: 'jiuquan-wind', name: '甘肃酒泉 · 新能源基地', latitude: 39.74, longitude: 98.52, tag: '风电' },
    { id: 'ningxia-solar', name: '宁夏中卫 · 沙漠光伏', latitude: 37.5, longitude: 105.19, tag: '光伏' },
    { id: 'beijing', name: '北京 · 市区', latitude: 39.904, longitude: 116.407, tag: '城市' },
    { id: 'shanghai', name: '上海 · 市区', latitude: 31.23, longitude: 121.474, tag: '城市' },
    { id: 'nanjing', name: '江苏南京 · 市区', latitude: 32.06, longitude: 118.797, tag: '城市' },
    { id: 'guangzhou', name: '广东广州 · 市区', latitude: 23.129, longitude: 113.264, tag: '城市' },
  ],
};

export default function OpenApiPage({
  tab,
  consoleSection = 'overview',
  email,
  onNavigateTab,
  onRequireLogin,
  onAuthExpired,
}: Props) {
  const [userToken, setUserToken] = useState<string | null>(null);
  const [tokenLoading, setTokenLoading] = useState(false);
  const [tokenError, setTokenError] = useState('');
  const [tokenRetry, setTokenRetry] = useState(0);
  const [resetConfirmOpen, setResetConfirmOpen] = useState(false);
  const onAuthExpiredRef = useRef(onAuthExpired);
  onAuthExpiredRef.current = onAuthExpired;

  // 登录后自动获取或创建用户唯一专属 Token
  useEffect(() => {
    if (!email) {
      setUserToken(null);
      setTokenError('');
      return;
    }
    const abort = new AbortController();
    setTokenLoading(true);
    setTokenError('');
    fetchJson<{ token?: string }>('/api/open-api/token', {
      signal: abort.signal,
      cache: 'no-store',
      timeout: 15000,
      retries: 2,
    })
      .then((body) => {
        if (!abort.signal.aborted && body?.token) setUserToken(body.token);
      })
      .catch((e) => {
        if (abort.signal.aborted) return;
        if (e instanceof RequestError && e.status === 401) {
          onAuthExpiredRef.current();
          return;
        }
        setTokenError(e instanceof Error ? e.message : 'Token 读取失败');
      })
      .finally(() => {
        if (!abort.signal.aborted) setTokenLoading(false);
      });
    return () => {
      abort.abort();
    };
  }, [email, tokenRetry]);

  useEffect(() => {
    if (!resetConfirmOpen) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape' && !tokenLoading) setResetConfirmOpen(false);
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [resetConfirmOpen, tokenLoading]);

  const handleResetToken = useCallback(async () => {
    setResetConfirmOpen(true);
  }, []);

  const confirmResetToken = useCallback(async () => {
    setResetConfirmOpen(false);
    setTokenLoading(true);
    setTokenError('');
    try {
      const body = await mutateJson<{ token?: string }>('/api/open-api/token/reset', {
        method: 'POST',
        timeout: 15000,
      });
      if (body?.token) setUserToken(body.token);
    } catch (e) {
      if (e instanceof RequestError && e.status === 401) {
        onAuthExpiredRef.current();
        return;
      }
      setTokenError(e instanceof Error ? e.message : '重置 Token 失败');
    } finally {
      setTokenLoading(false);
    }
  }, []);

  return (
    <div className="openapi-shell">
      <div className="openapi-container">
        {/* 四角色开发者门户导航条（开发文档 / 示例中心 / 在线调试 / 控制台） */}
        <div className="oa-portal-bar" role="navigation" aria-label="开放平台频道">
          <div className="oa-portal-tabs">
            {PORTAL_TABS.map((item) => (
              <button
                key={item.id}
                type="button"
                className={`oa-portal-tab ${tab === item.id ? 'active' : ''}`}
                aria-current={tab === item.id ? 'page' : undefined}
                onClick={() => onNavigateTab(item.id)}
              >
                <span>{item.label}</span>
                {item.badge && <span className="oa-docs3-badge-new">{item.badge}</span>}
              </button>
            ))}
          </div>

          <div className="oa-portal-right">
            {email ? (
              <button
                type="button"
                className="oa-btn oa-btn-sm"
                onClick={() => onNavigateTab('console')}
              >
                {userToken ? 'Token 已就绪' : tokenLoading ? 'Token 加载中…' : '管理 Token'}
              </button>
            ) : (
              <button type="button" className="oa-btn oa-btn-primary oa-btn-sm" onClick={onRequireLogin}>
                登录领 Token
              </button>
            )}
          </div>
        </div>

        {tab === 'docs' && (
          <OpenApiDocs
            catalog={STATIC_CATALOG}
            userToken={userToken}
            onRequireLogin={onRequireLogin}
            onNavigateTab={onNavigateTab}
          />
        )}
        {tab === 'demo' && (
          <OpenApiTileDemo
            userToken={userToken}
            onRequireLogin={onRequireLogin}
            onNavigateTab={onNavigateTab}
          />
        )}
        {tab === 'playground' && (
          <OpenApiPlayground
            catalog={STATIC_CATALOG}
            email={email}
            userToken={userToken}
            onRequireLogin={onRequireLogin}
            onGoAi={() => onNavigateTab('console', 'section=ai')}
          />
        )}
        {tab === 'console' && (
          <OpenApiAi
            email={email}
            userToken={userToken}
            tokenLoading={tokenLoading}
            tokenError={tokenError}
            initialSection={consoleSection}
            onRetryToken={() => setTokenRetry((v) => v + 1)}
            onRequireLogin={onRequireLogin}
            onResetToken={handleResetToken}
          />
        )}
      </div>

      {resetConfirmOpen && (
        <div
          className="oa-modal-mask"
          role="dialog"
          aria-modal="true"
          aria-labelledby="oa-reset-token-title"
          onClick={() => !tokenLoading && setResetConfirmOpen(false)}
        >
          <div className="oa-modal" style={{ maxWidth: 420 }} onClick={(e) => e.stopPropagation()}>
            <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', marginBottom: 12 }}>
              <strong id="oa-reset-token-title" style={{ fontSize: 16, color: '#1D2129' }}>
                重新生成专属 API Token
              </strong>
              <button
                type="button"
                className="oa-btn oa-btn-sm"
                aria-label="关闭"
                style={{ padding: '2px 8px' }}
                onClick={() => setResetConfirmOpen(false)}
              >
                ×
              </button>
            </div>
            <p style={{ margin: '0 0 18px', fontSize: 13.5, lineHeight: 1.65, color: '#4E5969' }}>
              重置后原全能 Token 将立即失效（不影响已创建的前端瓦片专用 Key），已配置的 CLI / MCP / 服务端脚本需替换为新 Token。确定立即重新生成吗？
            </p>
            <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 10 }}>
              <button type="button" className="oa-btn oa-btn-sm" onClick={() => setResetConfirmOpen(false)}>
                取消
              </button>
              <button type="button" className="oa-btn oa-btn-primary oa-btn-sm" onClick={() => void confirmResetToken()}>
                确认重置
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}

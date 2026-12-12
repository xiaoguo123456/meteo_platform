import { useEffect, useState } from 'react';
import './open-api.css';
import OpenApiPlayground from './OpenApiPlayground';
import OpenApiKeys from './OpenApiKeys';
import OpenApiDocs from './OpenApiDocs';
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

export type OpenApiTab = 'playground' | 'keys' | 'docs' | 'ai';

interface Props {
  tab: OpenApiTab;
  email: string | null | undefined;
  onNavigateTab: (tab: OpenApiTab) => void;
  onRequireLogin: () => void;
  onRequireRegister: () => void;
  onAuthExpired: () => void;
}

const FALLBACK_CATALOG: OpenApiCatalog = {
  models: [
    { id: 'ecmwf_ifs025', alias: 'ifs', name: 'ECMWF IFS', provider: 'ECMWF', resolution: '0.25° (~25 km)', max_days: 10, update_cycle: '每 6 小时', tag: '推荐', description: '全球数值天气预报标杆模型' },
    { id: 'ecmwf_aifs025', alias: 'aifs', name: 'ECMWF AIFS', provider: 'ECMWF AI', resolution: '0.25° (~25 km)', max_days: 10, update_cycle: '每 6 小时', tag: 'AI', description: 'ECMWF 人工智能气象大模型' },
    { id: 'gfs_global', alias: 'gfs', name: 'NOAA GFS', provider: 'NOAA', resolution: '0.25° (~25 km)', max_days: 14, update_cycle: '每 6 小时', tag: '14天', description: '覆盖 14 天预报时效' },
    { id: 'cma_grapes_global', alias: 'grapes', name: 'CMA GRAPES', provider: '中国气象局', resolution: '0.125° (~12.5 km)', max_days: 10, update_cycle: '每 6 小时', tag: '0.125°', description: '中国区域精细地形同化预报系统' },
  ],
  variable_groups: [
    {
      id: 'temperature',
      label: '温度与湿度',
      items: [
        { id: 'temperature_2m', label: '2m 气温', unit: '°C', scene: '通用' },
        { id: 'relative_humidity_2m', label: '2m 相对湿度', unit: '%', scene: '通用' },
      ],
    },
    {
      id: 'wind',
      label: '风场（风电核心）',
      items: [
        { id: 'wind_speed_10m', label: '10m 风速', unit: 'm/s', scene: '通用' },
        { id: 'wind_speed_100m', label: '100m 风速', unit: 'm/s', scene: '风电' },
      ],
    },
    {
      id: 'radiation',
      label: '辐射与云量（光伏核心）',
      items: [
        { id: 'shortwave_radiation', label: '总短波辐射 (GHI)', unit: 'W/m²', scene: '光伏' },
        { id: 'cloud_cover', label: '总云量', unit: '%', scene: '光伏' },
      ],
    },
    {
      id: 'precip_pressure',
      label: '降水与气压',
      items: [{ id: 'precipitation', label: '降水量', unit: 'mm', scene: '通用' }],
    },
  ],
  presets: [
    { id: 'basic', label: '常规气象', description: '气温、湿度、10m 风速、降水与总云量', hourly: ['temperature_2m', 'relative_humidity_2m', 'wind_speed_10m', 'precipitation', 'cloud_cover'], default_models: ['ecmwf_ifs025'] },
    { id: 'wind_power', label: '风电专项', description: '100m/80m/10m 风速风向与阵风', hourly: ['wind_speed_100m', 'wind_speed_10m', 'temperature_2m'], default_models: ['ecmwf_ifs025', 'gfs_global'] },
    { id: 'solar_power', label: '光伏专项', description: '总短波辐射、云量与 2m 气温', hourly: ['shortwave_radiation', 'cloud_cover', 'temperature_2m'], default_models: ['ecmwf_ifs025', 'gfs_global'] },
  ],
  quick_locations: [
    { id: 'nantong-solar', name: '江苏南通 · 通州光伏', latitude: 31.98, longitude: 121.09, tag: '光伏' },
    { id: 'zhangbei-wind', name: '河北张北 · 风电示范站', latitude: 41.16, longitude: 114.7, tag: '风电' },
    { id: 'beijing', name: '北京 · 市区', latitude: 39.904, longitude: 116.407, tag: '城市' },
  ],
};

let cachedCatalog: OpenApiCatalog | null = null;

export default function OpenApiPage({
  tab,
  email,
  onNavigateTab,
  onRequireLogin,
  onRequireRegister,
  onAuthExpired,
}: Props) {
  const [catalog, setCatalog] = useState<OpenApiCatalog>(cachedCatalog || FALLBACK_CATALOG);

  useEffect(() => {
    if (cachedCatalog) return;
    let active = true;
    fetch('/api/open-api/catalog')
      .then((r) => (r.ok ? r.json() : null))
      .then((data) => {
        if (active && data?.models?.length) {
          cachedCatalog = data;
          setCatalog(data);
        }
      })
      .catch(() => {
        /* 保持内置兜底目录 */
      });
    return () => {
      active = false;
    };
  }, []);

  return (
    <div className="openapi-shell">
      <div className="openapi-container">
        {tab === 'playground' && <OpenApiPlayground catalog={catalog} onGoKeys={() => onNavigateTab('keys')} />}
        {tab === 'keys' && (
          <OpenApiKeys
            email={email}
            onRequireLogin={onRequireLogin}
            onRequireRegister={onRequireRegister}
            onAuthExpired={onAuthExpired}
          />
        )}
        {tab === 'docs' && <OpenApiDocs catalog={catalog} onGoKeys={() => onNavigateTab('keys')} />}
        {tab === 'ai' && <OpenApiAi onGoKeys={() => onNavigateTab('keys')} />}
      </div>
    </div>
  );
}

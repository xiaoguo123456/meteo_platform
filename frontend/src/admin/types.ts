export type AdminTab =
  | 'overview'
  | 'users'
  | 'api'
  | 'stations'
  | 'knowledge'
  | 'downloads'
  | 'feedback'
  | 'system';

export type MetricKey = 'pv' | 'uv' | 'signups' | 'api_calls';

export type OverviewData = {
  days: number;
  today: string;
  kpis: {
    today_pv: number;
    yesterday_pv: number;
    today_uv: number;
    yesterday_uv: number;
    total_users: number;
    today_signups: number;
    week_signups: number;
    today_api_calls: number;
    yesterday_api_calls: number;
    active_sessions: number;
    total_plants: number;
    period_pv: number;
    period_uv: number;
  };
  series: {
    day: string;
    pv: number;
    uv: number;
    signups: number;
    api_calls: number;
    api_errors: number;
  }[];
  channels: { key: string; label: string; pv: number; share: number }[];
  devices: { key: string; label: string; pv: number; share: number }[];
  pages: { key: string; label: string; pv: number; share: number }[];
  referrers: { host: string; pv: number }[];
  seo_conversion?: {
    page: string;
    label: string;
    pv: number;
    landing_uv: number;
    entered_app_uv: number;
    enter_rate: number;
    signups: number;
    signups_total: number;
  }[];
  signup_channels?: { key: string; label: string; count: number; share: number }[];
  signup_sources?: { source: string; count: number }[];
  funnel: { label: string; value: number }[];
};

export type UserRow = {
  id: number;
  email: string;
  is_admin: boolean;
  created_at: string;
  last_active_at: string;
  signup_channel?: string;
  signup_channel_label?: string;
  signup_source?: string;
  signup_landing_page?: string;
  signup_landing_label?: string;
  plants_count: number;
  active_sessions: number;
  token_id: number | null;
  token_status: 'active' | 'revoked' | 'none';
  token_last_used_at: string | null;
  rpm_limit?: number;
  daily_limit?: number;
  effective_rpm_limit?: number;
  effective_daily_limit?: number;
  api_calls_total: number;
  api_calls_today: number;
};

export type PaginationMeta = {
  total: number;
  page: number;
  page_size: number;
  total_pages: number;
};

export type UsersListResponse = PaginationMeta & {
  summary?: {
    total_users: number;
    active_tokens: number;
    custom_quota: number;
    total_plants: number;
  };
  items: UserRow[];
};

export type ApiLogRow = {
  id: number;
  email: string;
  endpoint: string;
  params_summary: string;
  status_code: number;
  latency_ms: number;
  cache_hit: boolean;
  client_type: string;
  created_at: string;
};

export type ApiLogRetention = {
  retention_days: number;
  max_logs_per_user: number;
  max_total_logs: number;
  current_log_count: number;
};

export type ApiLogsResponse = PaginationMeta & {
  days: number;
  retention?: ApiLogRetention;
  items: ApiLogRow[];
};

export type ApiEndpointStat = {
  endpoint: string;
  count: number;
  errors?: number;
  error_rate?: number;
  cache_hit_rate?: number;
  avg_ms?: number;
  p95_ms?: number;
  share?: number;
};

export type ApiTileLayerStat = {
  key: string;
  model: string;
  layer: string;
  count: number;
  share: number;
};

export type ApiStatsData = {
  days: number;
  summary: {
    total_calls: number;
    data_calls?: number;
    tile_calls?: number;
    active_tile_keys?: number;
    total_errors: number;
    error_rate: number;
    cache_hit_rate: number;
    avg_latency_ms: number;
    p95_latency_ms: number;
  };
  daily: {
    day: string;
    calls: number;
    data_calls?: number;
    tile_calls?: number;
    errors: number;
    cache_hits: number;
  }[];
  endpoints: ApiEndpointStat[];
  tile_layers?: ApiTileLayerStat[];
  clients: { client: string; count: number; share?: number }[];
  top_users: {
    id: number;
    email: string;
    calls: number;
    data_calls?: number;
    tile_calls?: number;
    errors: number;
  }[];
  recent_logs: ApiLogRow[];
  logs_pagination?: PaginationMeta;
  retention?: ApiLogRetention;
};

export type SystemData = {
  version: { commit?: string; short?: string; branch?: string; dirty?: boolean };
  disk: { total_gb: number; used_gb: number; free_gb: number; used_pct: number };
  memory: {
    total_mb: number;
    used_mb: number;
    used_pct: number;
    rss_mb?: number | null;
    cache_mb?: number | null;
    file_cache_mb?: number | null;
    raw_used_mb?: number | null;
    scope?: string;
  } | null;
  databases: { vpp_sqlite_mb: number; price_sqlite_mb: number };
  open_api_cache_entries: number;
  ensemble: {
    active_run?: string | null;
    ready_steps?: number;
    total_steps?: number;
    syncing_run?: string | null;
    last_error?: string | null;
    updated_at?: string | null;
  };
  nwp_models: {
    model: string;
    run_time?: string | null;
    state?: string;
    cached?: number;
    total?: number;
    error?: string | null;
  }[];
  spot_price: {
    latest_date: string | null;
    provinces: number;
    last_fetched_at: string | null;
  };
  admin_emails: string[];
};

export type SpotPriceStatus = {
  state: 'valid' | 'expired' | 'missing' | 'error' | 'unchecked';
  message: string;
  checked_at: string | null;
  token_updated_at: string | null;
  issued_at: string | null;
  estimated_expire_at: string | null;
  last_data_at: string | null;
  next_run_at: string | null;
};

export const SPOT_PRICE_STATE_TEXT: Record<SpotPriceStatus['state'], string> = {
  valid: '数据源正常',
  expired: 'token 已失效',
  missing: '未配置 token',
  error: '上游请求异常',
  unchecked: '待检查',
};

export function fmtShortClock(iso?: string | null): string {
  if (!iso) return '—';
  try {
    return new Intl.DateTimeFormat('zh-CN', {
      timeZone: 'Asia/Shanghai',
      month: 'numeric',
      day: 'numeric',
      hour: '2-digit',
      minute: '2-digit',
      hour12: false,
    }).format(new Date(iso));
  } catch {
    return iso.slice(5, 16);
  }
}

export function fmtDateTimeWithYear(iso?: string | null): string {
  if (!iso) return '—';
  try {
    return new Intl.DateTimeFormat('zh-CN', {
      timeZone: 'Asia/Shanghai',
      year: 'numeric',
      month: '2-digit',
      day: '2-digit',
      hour: '2-digit',
      minute: '2-digit',
      hour12: false,
    })
      .format(new Date(iso))
      .replace(/\//g, '-');
  } catch {
    return iso.slice(0, 16);
  }
}

export function fmtDateTime(iso?: string | null): string {
  if (!iso) return '—';
  try {
    return new Intl.DateTimeFormat('zh-CN', {
      timeZone: 'Asia/Shanghai',
      month: '2-digit',
      day: '2-digit',
      hour: '2-digit',
      minute: '2-digit',
      hour12: false,
    })
      .format(new Date(iso))
      .replace(/\//g, '-');
  } catch {
    return iso.slice(0, 16);
  }
}

export function fmtLogTime(iso?: string | null): string {
  if (!iso) return '--:--:--';
  try {
    return new Intl.DateTimeFormat('zh-CN', {
      timeZone: 'Asia/Shanghai',
      hour: '2-digit',
      minute: '2-digit',
      second: '2-digit',
      hour12: false,
    }).format(new Date(iso));
  } catch {
    return iso.slice(11, 19) || '--:--:--';
  }
}

export function fmtBytes(bytes: number): string {
  if (!bytes || bytes <= 0) return '0 B';
  if (bytes >= 1024 ** 3) return `${(bytes / 1024 ** 3).toFixed(2)} GB`;
  if (bytes >= 1024 ** 2) return `${(bytes / 1024 ** 2).toFixed(2)} MB`;
  if (bytes >= 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${bytes} B`;
}

export function fmtCompactNum(n: number): string {
  if (n >= 1_000_000) return `${(n / 1_000_000).toFixed(2)}M`;
  if (n >= 1_000) return `${(n / 1_000).toFixed(1)}k`;
  return String(n);
}

export function fmtClockNow(): string {
  try {
    return new Intl.DateTimeFormat('zh-CN', {
      timeZone: 'Asia/Shanghai',
      hour: '2-digit',
      minute: '2-digit',
      second: '2-digit',
      hour12: false,
    }).format(new Date());
  } catch {
    return '';
  }
}

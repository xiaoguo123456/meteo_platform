"""「气象 × 新能源出力 × 现货电价」三轨联动、跨省对比与明日高/负电价风险雷达。

设计要点：
1. 将 29 个电网区精准拆分为「风电装机重心」「光伏装机重心」「省域核心负荷中心」三类代表点，
   其中河北南网、蒙东、蒙西按实际电网边界切分全量场站目录；
2. 90 天内交易日与未来 72h 预报走本机 Open-Meteo `/forecast`，超 90 天历史自动回退 ERA5 `/archive`；
3. 计算逐时风光出力、负荷中心气温与日前电价的 Pearson 相关性与规则归因结论，并在气象源异常时优雅降级。
"""

from __future__ import annotations

import asyncio
import logging
import math
import time
from datetime import date, datetime, timedelta, timezone
from functools import lru_cache
from typing import Any

import numpy as np

from .. import site_forecast
from ..config import get_settings
from . import arbitrage, store as price_store
from .fetcher import AREAS

CST = timezone(timedelta(hours=8))
log = logging.getLogger(__name__)

# 29 个电力现货电网区 → 标准省份 + 核心负荷中心城市坐标（空调/采暖负荷气温代理点）
GRID_PROFILES: dict[str, dict[str, Any]] = {
    '130000000001': {'name': '河北南网', 'province': '河北省', 'load_city': '石家庄', 'load_lat': 38.0428, 'load_lon': 114.5149},
    '140000000000': {'name': '山西', 'province': '山西省', 'load_city': '太原', 'load_lat': 37.8706, 'load_lon': 112.5489},
    '150000000000': {'name': '蒙西', 'province': '内蒙古自治区', 'load_city': '呼和浩特', 'load_lat': 40.8414, 'load_lon': 111.7519},
    '150000000001': {'name': '蒙东', 'province': '内蒙古自治区', 'load_city': '通辽', 'load_lat': 43.6525, 'load_lon': 122.2435},
    '210000000000': {'name': '辽宁', 'province': '辽宁省', 'load_city': '沈阳', 'load_lat': 41.8057, 'load_lon': 123.4315},
    '220000000000': {'name': '吉林', 'province': '吉林省', 'load_city': '长春', 'load_lat': 43.8171, 'load_lon': 125.3235},
    '230000000000': {'name': '黑龙江', 'province': '黑龙江省', 'load_city': '哈尔滨', 'load_lat': 45.8038, 'load_lon': 126.5349},
    '310000000000': {'name': '上海', 'province': '上海市', 'load_city': '上海', 'load_lat': 31.2304, 'load_lon': 121.4737},
    '320000000000': {'name': '江苏', 'province': '江苏省', 'load_city': '南京', 'load_lat': 32.0603, 'load_lon': 118.7969},
    '330000000000': {'name': '浙江', 'province': '浙江省', 'load_city': '杭州', 'load_lat': 30.2741, 'load_lon': 120.1551},
    '340000000000': {'name': '安徽', 'province': '安徽省', 'load_city': '合肥', 'load_lat': 31.8206, 'load_lon': 117.2272},
    '350000000000': {'name': '福建', 'province': '福建省', 'load_city': '福州', 'load_lat': 26.0745, 'load_lon': 119.2965},
    '360000000000': {'name': '江西', 'province': '江西省', 'load_city': '南昌', 'load_lat': 28.6829, 'load_lon': 115.8582},
    '370000000000': {'name': '山东', 'province': '山东省', 'load_city': '济南', 'load_lat': 36.6512, 'load_lon': 117.1201},
    '410000000000': {'name': '河南', 'province': '河南省', 'load_city': '郑州', 'load_lat': 34.7466, 'load_lon': 113.6253},
    '420000000000': {'name': '湖北', 'province': '湖北省', 'load_city': '武汉', 'load_lat': 30.5928, 'load_lon': 114.3055},
    '430000000000': {'name': '湖南', 'province': '湖南省', 'load_city': '长沙', 'load_lat': 28.2282, 'load_lon': 112.9388},
    '440000000000': {'name': '广东', 'province': '广东省', 'load_city': '广州', 'load_lat': 23.1291, 'load_lon': 113.2644},
    '450000000000': {'name': '广西', 'province': '广西壮族自治区', 'load_city': '南宁', 'load_lat': 22.8170, 'load_lon': 108.3665},
    '460000000000': {'name': '海南', 'province': '海南省', 'load_city': '海口', 'load_lat': 20.0440, 'load_lon': 110.1983},
    '500000000000': {'name': '重庆', 'province': '重庆市', 'load_city': '重庆', 'load_lat': 29.5630, 'load_lon': 106.5516},
    '510000000000': {'name': '四川', 'province': '四川省', 'load_city': '成都', 'load_lat': 30.5728, 'load_lon': 104.0668},
    '520000000000': {'name': '贵州', 'province': '贵州省', 'load_city': '贵阳', 'load_lat': 26.6470, 'load_lon': 106.6302},
    '530000000000': {'name': '云南', 'province': '云南省', 'load_city': '昆明', 'load_lat': 24.8801, 'load_lon': 102.8329},
    '610000000000': {'name': '陕西', 'province': '陕西省', 'load_city': '西安', 'load_lat': 34.3416, 'load_lon': 108.9398},
    '620000000000': {'name': '甘肃', 'province': '甘肃省', 'load_city': '兰州', 'load_lat': 36.0611, 'load_lon': 103.8343},
    '630000000000': {'name': '青海', 'province': '青海省', 'load_city': '西宁', 'load_lat': 36.6171, 'load_lon': 101.7782},
    '640000000000': {'name': '宁夏', 'province': '宁夏回族自治区', 'load_city': '银川', 'load_lat': 38.4872, 'load_lon': 106.2309},
    '650000000000': {'name': '新疆', 'province': '新疆维吾尔自治区', 'load_city': '乌鲁木齐', 'load_lat': 43.8256, 'load_lon': 87.6168},
}

_JIBEI_CITIES = ('张家口', '承德', '唐山', '秦皇岛', '廊坊')
_MENGDONG_CITIES = ('呼伦贝尔', '兴安', '通辽', '赤峰')

_nexus_weather_cache: dict[tuple[str, str, str], tuple[float, dict[str, Any]]] = {}
_radar_cache: dict[str, Any] = {'ts': 0.0, 'stamp': None, 'data': None}
_radar_inflight: dict[Any, asyncio.Task[dict[str, Any]]] = {}
_NEXUS_CACHE_TTL = 900.0
_RADAR_CACHE_TTL = 1800.0


def _belongs_to_grid(station: dict[str, Any], area_code: str, profile: dict[str, Any]) -> bool:
    if site_forecast._normalize_province(station.get('province')) != profile['province']:
        return False
    city = str(station.get('city') or '')
    lat = float(station.get('latitude') or 0.0)
    lon = float(station.get('longitude') or 0.0)
    if area_code == '130000000001':  # 河北南网：排除冀北五市
        if any(c in city for c in _JIBEI_CITIES):
            return False
        if not city and lat >= 39.2:
            return False
        return True
    if area_code == '150000000001':  # 蒙东：东四盟或经度 >= 115.5
        return any(c in city for c in _MENGDONG_CITIES) or (not city and lon >= 115.5)
    if area_code == '150000000000':  # 蒙西：内蒙古除蒙东外
        return not (any(c in city for c in _MENGDONG_CITIES) or (not city and lon >= 115.5))
    return True


@lru_cache(maxsize=1)
def grid_buckets() -> dict[str, dict[str, Any]]:
    """按 29 电网区聚合全量场站目录，分别计算风电装机重心、光伏装机重心与总装机。"""
    by_province: dict[str, list[dict[str, Any]]] = {}
    for r in site_forecast._all_stations():
        prov = site_forecast._normalize_province(r.get('province'))
        if prov:
            by_province.setdefault(prov, []).append(r)

    buckets: dict[str, dict[str, Any]] = {}
    for code, profile in GRID_PROFILES.items():
        w_cap = s_cap = 0.0
        w_lat = w_lon = s_lat = s_lon = 0.0
        w_cnt = s_cnt = 0
        for r in by_province.get(profile['province'], ()):
            if not _belongs_to_grid(r, code, profile):
                continue
            cap = float(r.get('capacity_kw') or 0.0)
            lat = float(r.get('latitude') or 0.0)
            lon = float(r.get('longitude') or 0.0)
            if r.get('type') == 'solar':
                s_cap += cap
                s_lat += lat * cap
                s_lon += lon * cap
                s_cnt += 1
            else:
                w_cap += cap
                w_lat += lat * cap
                w_lon += lon * cap
                w_cnt += 1
        buckets[code] = {
            'area_code': code,
            'province_code': code[:6],
            'name': profile['name'],
            'province': profile['province'],
            'load_city': profile['load_city'],
            'load_lat': profile['load_lat'],
            'load_lon': profile['load_lon'],
            'station_count': w_cnt + s_cnt,
            'wind_count': w_cnt,
            'solar_count': s_cnt,
            'wind_capacity_mw': round(w_cap / 1000.0, 1),
            'solar_capacity_mw': round(s_cap / 1000.0, 1),
            'total_capacity_mw': round((w_cap + s_cap) / 1000.0, 1),
            'wind_lat': round(w_lat / w_cap, 4) if w_cap > 0 else profile['load_lat'],
            'wind_lon': round(w_lon / w_cap, 4) if w_cap > 0 else profile['load_lon'],
            'solar_lat': round(s_lat / s_cap, 4) if s_cap > 0 else profile['load_lat'],
            'solar_lon': round(s_lon / s_cap, 4) if s_cap > 0 else profile['load_lon'],
        }
    return buckets


def _wind_power_mw(cap_mw: float, v100: float | None, v10: float | None) -> float:
    if cap_mw <= 0:
        return 0.0
    v = v100 if v100 is not None else (v10 * 1.39 if v10 is not None else None)
    if v is None or v < 3.0 or v >= 25.0:
        return 0.0
    cf = 1.0 if v >= 12.0 else ((v - 3.0) / 9.0) ** 2.2
    return round(cap_mw * max(0.0, min(1.0, cf)), 1)


def _solar_power_mw(cap_mw: float, ghi: float | None, cloud: float | None, temp: float | None) -> float:
    if cap_mw <= 0 or ghi is None or ghi <= 0:
        return 0.0
    cloud_factor = 1.0 - 0.15 * max(0.0, min(1.0, (cloud or 0.0) / 100.0))
    temp_factor = 1.0 - 0.004 * max(0.0, (temp if temp is not None else 20.0) - 25.0)
    cf = max(0.0, min(1.0, ghi / 850.0)) * cloud_factor * temp_factor
    return round(cap_mw * max(0.0, min(1.0, cf)), 1)


def _safe_at(arr: list[Any] | None, idx: int) -> float | None:
    if not arr or idx >= len(arr) or arr[idx] is None:
        return None
    try:
        v = float(arr[idx])
        return v if math.isfinite(v) else None
    except (TypeError, ValueError):
        return None


def _pearson(xs: list[float], ys: list[float]) -> float | None:
    if len(xs) < 6 or len(xs) != len(ys):
        return None
    x = np.asarray(xs, dtype=float)
    y = np.asarray(ys, dtype=float)
    sx, sy = float(np.std(x)), float(np.std(y))
    if sx < 1e-6 or sy < 1e-6:
        return None
    r = float(np.corrcoef(x, y)[0, 1])
    return round(r, 3) if math.isfinite(r) else None


async def _fetch_open_meteo_batch(
    coords: list[tuple[float, float]],
    hourly_vars: str,
    *,
    start_date: str,
    end_date: str,
    model_id: str = 'ifs',
) -> tuple[list[dict[str, Any]], str]:
    """批量请求本机 Open-Meteo（优先 /forecast，超历史窗口或报错时自动回退 /archive ERA5）。"""
    settings = get_settings()
    forecast_url = settings.open_meteo_base_url
    archive_url = forecast_url.replace('/forecast', '/archive')
    model_name = site_forecast.MODEL_PARAMS.get(model_id, site_forecast.MODEL_PARAMS['ifs'])['models']

    today_cst = datetime.now(CST).date()
    try:
        start_d = date.fromisoformat(start_date)
    except ValueError:
        start_d = today_cst
    delta = (today_cst - start_d).days
    use_archive = delta > 88

    common = {
        'latitude': ','.join(f'{la:.4f}' for la, _ in coords),
        'longitude': ','.join(f'{lo:.4f}' for _, lo in coords),
        'start_date': start_date,
        'end_date': end_date,
        'hourly': hourly_vars,
        'wind_speed_unit': 'ms',
        'timezone': 'Asia/Shanghai',
    }

    client = site_forecast._http_client()
    attempts: list[tuple[str, dict[str, Any], str]] = []
    if not use_archive:
        attempts.append((forecast_url, {**common, 'models': model_name}, model_id))
        if model_id != 'gfs':
            attempts.append((forecast_url, {**common, 'models': site_forecast.MODEL_PARAMS['gfs']['models']}, 'gfs'))
    if delta >= 5:
        attempts.append((archive_url, {**common, 'models': 'era5_seamless'}, 'era5'))

    last_err = '气象接口暂不可用'
    for url, params, used_source in attempts:
        try:
            resp = await client.get(url, params=params, timeout=22)
            if resp.status_code >= 400:
                last_err = f'{used_source.upper()} 返回 HTTP {resp.status_code}'
                continue
            raw = resp.json()
            payloads = raw if isinstance(raw, list) else [raw]
            if len(payloads) != len(coords):
                last_err = f'{used_source.upper()} 返回点数不匹配'
                continue
            # 验证至少存在有效数值，否则继续回退
            first_h = (payloads[0].get('hourly') or {})
            times = first_h.get('time') or []
            if not times:
                last_err = f'{used_source.upper()} 返回空时间序列'
                continue
            has_val = any(
                v is not None
                for k, arr in first_h.items()
                if k != 'time' and isinstance(arr, list)
                for v in arr
            )
            if not has_val:
                last_err = f'{used_source.upper()} 该日期无有效气象值'
                continue
            return payloads, used_source
        except Exception as exc:
            last_err = str(exc) or type(exc).__name__
            continue
    raise RuntimeError(last_err)


def _build_insights(
    name: str,
    hourly: list[dict[str, Any]],
    da_96: list[float | None],
    rt_96: list[float | None],
    bucket: dict[str, Any],
    corr: float | None,
) -> list[str]:
    insights: list[str] = []
    valid_da = [v for v in da_96 if v is not None]
    if not valid_da or not hourly:
        return insights

    da_mean = sum(valid_da) / len(valid_da)
    da_max = max(valid_da)
    da_min = min(valid_da)
    neg_hours = sum(1 for v in valid_da if v < 0) * 0.25

    # 1. 午间 11:00–14:00 新能源大发与电价压低
    midday = [h for h in hourly if 11 <= h['hour'] <= 14]
    midday_da = [v for v in da_96[44:60] if v is not None]
    if midday and midday_da:
        peak_mid = max(midday, key=lambda h: h['total_mw'])
        mid_price = sum(midday_da) / len(midday_da)
        diff = da_mean - mid_price
        if diff >= 25:
            insights.append(
                f"午间光伏/风电合力出力达 {peak_mid['total_mw']:.0f} MW（占装机 {peak_mid['renewable_cf']:.0f}%，GHI {peak_mid['ghi'] or 0:.0f} W/m²），"
                f"同期日前均价 {mid_price:.1f} 元/MWh，较全天均价低 {diff:.1f} 元。"
            )
        else:
            insights.append(
                f"午间新能源最高出力 {peak_mid['total_mw']:.0f} MW（占装机 {peak_mid['renewable_cf']:.0f}%），"
                f"同期日前均价 {mid_price:.1f} 元/MWh。"
            )

    # 2. 晚高峰 17:00–21:00 净出力爬坡与峰价
    eve = [h for h in hourly if 17 <= h['hour'] <= 21]
    eve_da = [v for v in da_96[68:84] if v is not None]
    if midday and eve and eve_da:
        mid_max_mw = max(h['total_mw'] for h in midday)
        eve_min_mw = min(h['total_mw'] for h in eve)
        drop_mw = mid_max_mw - eve_min_mw
        eve_peak = max(eve_da)
        eve_temp = next((h['temperature'] for h in eve if h['temperature'] is not None), None)
        temp_note = f"，负荷中心（{bucket['load_city']}）气温 {eve_temp:.1f}°C" if eve_temp is not None else ''
        if drop_mw > 0:
            insights.append(
                f"晚高峰 17:00–21:00 光伏退出使新能源净出力回落 {drop_mw:.0f} MW{temp_note}，日前电价冲高至 {eve_peak:.1f} 元/MWh。"
            )

    # 3. 负电价或相关性显著提示
    if neg_hours > 0:
        insights.append(f"当日出现 {neg_hours:g} 小时负电价（最低 {da_min:.1f} 元/MWh），深谷充电套利空间显著（全天峰谷差 {da_max - da_min:.1f} 元/MWh）。")
    elif corr is not None and corr <= -0.45:
        insights.append(f"当日 {name} 新能源出力与日前电价呈明显负相关（r = {corr:.2f}），风光大发直接主导峰谷价差形态。")
    elif corr is not None and corr >= 0.35:
        insights.append(f"当日新能源出力与电价呈正相关（r = {corr:+.2f}），说明负荷波动或外送通道因素强于风光出力压价效应。")

    # 4. 实时-日前偏差
    valid_rt = [v for v in rt_96 if v is not None]
    if len(valid_rt) >= 48:
        rt_mean = sum(valid_rt) / len(valid_rt)
        bias = rt_mean - da_mean
        if abs(bias) >= 20:
            direction = '高于' if bias > 0 else '低于'
            insights.append(f"实时均价 {rt_mean:.1f} 元/MWh，整体{direction}日前均价 {abs(bias):.1f} 元/MWh，存在日内滚动调仓空间。")

    return insights[:4]


async def province_nexus(area_code: str, trade_date: str = '', model: str = 'ifs') -> dict[str, Any]:
    """返回指定电网区某交易日的「现货电价 × 省域风光出力 × 气象要素」三轨联动数据。"""
    buckets = grid_buckets()
    if area_code not in buckets:
        raise ValueError(f'暂不支持该电网区代码：{area_code}')
    bucket = buckets[area_code]

    # 仅按主键查询目标单省单日 96 行（无需全表加载全国 29 省历史曲线）
    price_store.initialize()
    with price_store.db() as c:
        if not trade_date:
            latest = c.execute(
                'SELECT MAX(trade_date) FROM clear_price_curve WHERE area_code=?',
                (area_code,),
            ).fetchone()[0]
            trade_date = latest or price_store.today()
        raw_rows = c.execute(
            'SELECT slot_end, day_ahead, real_time, fetched_at FROM clear_price_curve '
            'WHERE area_code=? AND trade_date=? ORDER BY slot_end',
            (area_code, trade_date),
        ).fetchall()

    if raw_rows:
        da_96, rt_96, _ = arbitrage._resample_day_to_96(raw_rows)
    else:
        da_96, rt_96 = [None] * 96, [None] * 96

    starts = [0] + [int(r['slot_end']) for r in raw_rows[:-1]]
    price_slots = [
        {
            'start': b,
            'end': int(r['slot_end']),
            'label': f"{int(r['slot_end']) // 60:02d}:{int(r['slot_end']) % 60:02d}",
            'day_ahead': r['day_ahead'],
            'real_time': r['real_time'],
        }
        for r, b in zip(raw_rows, starts)
    ]

    # 拉取或命中三点（风电重心、光伏重心、负荷中心）逐时气象
    cache_key = (area_code, trade_date, model)
    now_mono = time.monotonic()
    weather_block = None
    weather_error = ''
    cached = _nexus_weather_cache.get(cache_key)
    if cached and now_mono - cached[0] < _NEXUS_CACHE_TTL:
        weather_block = cached[1]
    else:
        coords = [
            (bucket['wind_lat'], bucket['wind_lon']),
            (bucket['solar_lat'], bucket['solar_lon']),
            (bucket['load_lat'], bucket['load_lon']),
        ]
        try:
            payloads, used_source = await _fetch_open_meteo_batch(
                coords,
                'temperature_2m,wind_speed_10m,wind_speed_100m,shortwave_radiation,cloud_cover',
                start_date=trade_date,
                end_date=trade_date,
                model_id=model,
            )
            w_h = payloads[0].get('hourly') or {}
            s_h = payloads[1].get('hourly') or {}
            l_h = payloads[2].get('hourly') or {}
            times = w_h.get('time') or s_h.get('time') or l_h.get('time') or []
            hourly: list[dict[str, Any]] = []
            for h in range(min(24, len(times))):
                v100 = _safe_at(w_h.get('wind_speed_100m'), h)
                v10 = _safe_at(w_h.get('wind_speed_10m'), h)
                wind_display = v100 if v100 is not None else (round(v10 * 1.39, 1) if v10 is not None else None)
                ghi = _safe_at(s_h.get('shortwave_radiation'), h)
                cloud = _safe_at(s_h.get('cloud_cover'), h)
                s_temp = _safe_at(s_h.get('temperature_2m'), h)
                l_temp = _safe_at(l_h.get('temperature_2m'), h)
                w_mw = _wind_power_mw(bucket['wind_capacity_mw'], v100, v10)
                s_mw = _solar_power_mw(bucket['solar_capacity_mw'], ghi, cloud, s_temp)
                tot_mw = round(w_mw + s_mw, 1)
                cf = round(tot_mw / max(bucket['total_capacity_mw'], 0.1) * 100.0, 1)
                hourly.append({
                    'hour': h,
                    'time': f'{h:02d}:00',
                    'wind_mw': w_mw,
                    'solar_mw': s_mw,
                    'total_mw': tot_mw,
                    'renewable_cf': cf,
                    'wind_speed_100m': round(wind_display, 1) if wind_display is not None else None,
                    'ghi': round(ghi, 1) if ghi is not None else None,
                    'cloud_cover': round(cloud, 1) if cloud is not None else None,
                    'temperature': round(l_temp, 1) if l_temp is not None else None,
                })
            weather_block = {'source': used_source, 'hourly': hourly}
            if len(_nexus_weather_cache) > 128:
                _nexus_weather_cache.clear()
            _nexus_weather_cache[cache_key] = (now_mono, weather_block)
        except Exception as exc:
            weather_error = str(exc)

    hourly_rows = weather_block['hourly'] if weather_block else []
    # 将 96 点日前价按小时均值对齐 24 小时用于相关性计算
    xs_power: list[float] = []
    ys_price: list[float] = []
    for h_row in hourly_rows:
        h = h_row['hour']
        hour_da = [v for v in da_96[h * 4: h * 4 + 4] if v is not None]
        if hour_da:
            xs_power.append(h_row['total_mw'])
            ys_price.append(sum(hour_da) / len(hour_da))
    corr = _pearson(xs_power, ys_price)

    insights = _build_insights(bucket['name'], hourly_rows, da_96, rt_96, bucket, corr)
    dispatch_signal = None
    try:
        from ..grid.forecast import cached_grid_dispatch

        disp_payload = cached_grid_dispatch(72, model) or cached_grid_dispatch(72, 'ifs')
        if disp_payload:
            raw_sig = (disp_payload.get('spot_signals') or {}).get(area_code)
            if raw_sig:
                by_date = raw_sig.get('by_date') or {}
                t_date = raw_sig.get('target_date') or ''
                dispatch_signal = {
                    'model': disp_payload.get('model'),
                    'generated_at': disp_payload.get('generated_at'),
                    'region': raw_sig.get('region'),
                    'node_ids': raw_sig.get('node_ids') or [],
                    'target_date': t_date,
                    'curtail_gwh': raw_sig.get('curtail_gwh'),
                    'curtail_hours': raw_sig.get('curtail_hours'),
                    'peak_curtail_gw': raw_sig.get('peak_curtail_gw'),
                    're_util_pct': raw_sig.get('re_util_pct'),
                    'peak_stress_hour': raw_sig.get('peak_stress_hour'),
                    'net_load_min_gw': raw_sig.get('net_load_min_gw'),
                    'net_load_max_gw': raw_sig.get('net_load_max_gw'),
                    'evening_net_load_ramp_gw': raw_sig.get('evening_net_load_ramp_gw'),
                    'net_export_gwh': raw_sig.get('net_export_gwh'),
                    'curtail_risk': raw_sig.get('curtail_risk'),
                    'bottleneck_note': raw_sig.get('bottleneck_note') or '',
                    'day_hourly': by_date.get(trade_date),
                    'forecast_hourly': by_date.get(t_date),
                }
    except Exception:
        dispatch_signal = None

    ai_attribution = None
    try:
        from ..grid import ai_intel

        ai_attribution = ai_intel.get_price_attribution(area_code, trade_date)
    except Exception:
        ai_attribution = None

    return {
        'area_code': area_code,
        'name': bucket['name'],
        'date': trade_date,
        'model': weather_block['source'] if weather_block else model,
        'weather_status': 'ok' if weather_block else 'unavailable',
        'weather_error': weather_error,
        'grid': {
            'province': bucket['province'],
            'load_city': bucket['load_city'],
            'station_count': bucket['station_count'],
            'wind_capacity_mw': bucket['wind_capacity_mw'],
            'solar_capacity_mw': bucket['solar_capacity_mw'],
            'total_capacity_mw': bucket['total_capacity_mw'],
        },
        'price_slots': price_slots,
        'hourly': hourly_rows,
        'correlation_power_price': corr,
        'insights': insights,
        'dispatch_signal': dispatch_signal,
        'ai_attribution': ai_attribution,
    }


def compare_provinces(area_codes: list[str], trade_date: str = '') -> dict[str, Any]:
    """跨省 2–6 省现货分时曲线同图对比（按单日索引直查目标省，无需全表扫描）。"""
    codes = area_codes[:6]
    price_store.initialize()
    grouped: dict[str, list[Any]] = {}
    with price_store.db() as c:
        if not trade_date:
            latest = c.execute('SELECT MAX(trade_date) FROM clear_price_curve').fetchone()[0]
            trade_date = latest or price_store.today()
        if codes:
            placeholders = ','.join('?' for _ in codes)
            rows = c.execute(
                f'SELECT area_code, slot_end, day_ahead, real_time, fetched_at '
                f'FROM clear_price_curve WHERE trade_date=? AND area_code IN ({placeholders}) '
                f'ORDER BY area_code, slot_end',
                (trade_date, *codes),
            ).fetchall()
            for r in rows:
                grouped.setdefault(str(r['area_code']), []).append(r)

    area_names = {a['code']: a['name'] for a in AREAS}
    series = []
    for code in codes:
        day_rows = grouped.get(code)
        if not day_rows:
            continue
        da, rt, _ = arbitrage._resample_day_to_96(day_rows)
        if not (all(v is not None for v in da) or all(v is not None for v in rt)):
            continue
        valid_da = [v for v in da if v is not None]
        valid_rt = [v for v in rt if v is not None]
        da_avg = round(sum(valid_da) / len(valid_da), 1) if valid_da else None
        rt_avg = round(sum(valid_rt) / len(valid_rt), 1) if valid_rt else None
        da_max = round(max(valid_da), 1) if valid_da else None
        da_min = round(min(valid_da), 1) if valid_da else None
        spread = round(da_max - da_min, 1) if (da_max is not None and da_min is not None) else None
        neg_hours = round(sum(1 for v in valid_da if v < 0) * 0.25, 2)
        series.append({
            'area_code': code,
            'name': area_names.get(code, code),
            'day_ahead': da,
            'real_time': rt,
            'stats': {
                'da_avg': da_avg,
                'rt_avg': rt_avg,
                'da_max': da_max,
                'da_min': da_min,
                'spread': spread,
                'neg_hours': neg_hours,
            },
        })

    # 计算跨省最大同刻价差（元/MWh）
    max_inter_spread = None
    max_inter_slot = None
    if len(series) >= 2:
        for i in range(96):
            vals = [s['day_ahead'][i] for s in series if s['day_ahead'][i] is not None]
            if len(vals) >= 2:
                diff = max(vals) - min(vals)
                if max_inter_spread is None or diff > max_inter_spread:
                    max_inter_spread = round(diff, 1)
                    m = (i + 1) * 15
                    max_inter_slot = f'{m // 60:02d}:{m % 60:02d}'

    return {
        'date': trade_date,
        'series': series,
        'max_inter_province_spread': max_inter_spread,
        'max_inter_province_time': max_inter_slot,
    }


def _hist_price_profile(all_curves: dict[str, dict[str, dict[str, Any]]], lookback: int = 14) -> dict[str, dict[str, Any]]:
    profiles: dict[str, dict[str, Any]] = {}
    for code, by_date in all_curves.items():
        dates = sorted(d for d, v in by_date.items() if v['da_complete'])[-lookback:]
        if not dates:
            continue
        neg_days = 0
        min_prices = []
        max_prices = []
        spreads = []
        for d in dates:
            da = [float(v) for v in by_date[d]['day_ahead']]
            mn, mx = min(da), max(da)
            if mn < 0:
                neg_days += 1
            min_prices.append(mn)
            max_prices.append(mx)
            spreads.append(mx - mn)
        profiles[code] = {
            'days': len(dates),
            'neg_days': neg_days,
            'min_price': round(min(min_prices), 1),
            'avg_min_price': round(sum(min_prices) / len(min_prices), 1),
            'avg_max_price': round(sum(max_prices) / len(max_prices), 1),
            'avg_spread': round(sum(spreads) / len(spreads), 1),
        }
    return profiles


async def risk_radar() -> dict[str, Any]:
    """明日（T+1 北京时间）全国 29 省午间深谷/负电价与晚高峰冲高风险雷达。"""
    tomorrow = (datetime.now(CST).date() + timedelta(days=1)).isoformat()
    da_ver = arbitrage.da_curves_version()
    disp_payload = None
    try:
        from ..grid.forecast import cached_grid_dispatch

        disp_payload = cached_grid_dispatch(72, 'ifs')
    except Exception:
        disp_payload = None
    disp_gen_at = disp_payload.get('generated_at') if disp_payload else None
    stamp = (tomorrow, da_ver, disp_gen_at)
    now_mono = time.monotonic()
    if _radar_cache['data'] is not None and _radar_cache['stamp'] == stamp and (now_mono - _radar_cache['ts'] < _RADAR_CACHE_TTL):
        return _radar_cache['data']

    inflight = _radar_inflight.get(stamp)
    if inflight is not None and not inflight.done():
        return await inflight

    task = asyncio.create_task(_compute_risk_radar(tomorrow, stamp, disp_payload))
    _radar_inflight[stamp] = task

    def _cleanup(_t: asyncio.Task[dict[str, Any]]) -> None:
        if _radar_inflight.get(stamp) is _t:
            _radar_inflight.pop(stamp, None)

    task.add_done_callback(_cleanup)
    return await task


async def _compute_risk_radar(
    tomorrow: str,
    stamp: tuple[Any, ...],
    disp_payload: dict[str, Any] | None,
) -> dict[str, Any]:
    now_mono = time.monotonic()
    all_curves = arbitrage.load_all_96_curves()
    buckets = grid_buckets()
    ordered_codes = list(GRID_PROFILES.keys())
    hist = _hist_price_profile(all_curves, lookback=14)

    # 3 组代表点合并成 2 批请求（每批 ≤ 58 点，单机 Open-Meteo 响应 < 1s）
    wind_solar_coords: list[tuple[float, float]] = []
    load_coords: list[tuple[float, float]] = []
    for code in ordered_codes:
        b = buckets[code]
        wind_solar_coords.append((b['wind_lat'], b['wind_lon']))
        wind_solar_coords.append((b['solar_lat'], b['solar_lon']))
        load_coords.append((b['load_lat'], b['load_lon']))

    ws_payloads, used_source = await _fetch_open_meteo_batch(
        wind_solar_coords,
        'wind_speed_10m,wind_speed_100m,shortwave_radiation,cloud_cover,temperature_2m',
        start_date=tomorrow,
        end_date=tomorrow,
        model_id='ifs',
    )
    load_payloads, _ = await _fetch_open_meteo_batch(
        load_coords,
        'temperature_2m',
        start_date=tomorrow,
        end_date=tomorrow,
        model_id=used_source if used_source in site_forecast.MODEL_PARAMS else 'ifs',
    )

    dispatch_signals: dict[str, dict[str, Any]] = (disp_payload.get('spot_signals') or {}) if disp_payload else {}
    dispatch_model = disp_payload.get('model') if disp_payload else None

    items: list[dict[str, Any]] = []
    for idx, code in enumerate(ordered_codes):
        b = buckets[code]
        w_h = ws_payloads[idx * 2].get('hourly') or {}
        s_h = ws_payloads[idx * 2 + 1].get('hourly') or {}
        l_h = load_payloads[idx].get('hourly') or {}
        h_profile = hist.get(code)
        d_sig = dispatch_signals.get(code)

        mid_cfs: list[float] = []
        eve_cfs: list[float] = []
        eve_wind_cfs: list[float] = []
        mid_ghis: list[float] = []
        temps: list[float] = []

        for h in range(24):
            v100 = _safe_at(w_h.get('wind_speed_100m'), h)
            v10 = _safe_at(w_h.get('wind_speed_10m'), h)
            ghi = _safe_at(s_h.get('shortwave_radiation'), h)
            cloud = _safe_at(s_h.get('cloud_cover'), h)
            s_temp = _safe_at(s_h.get('temperature_2m'), h)
            l_temp = _safe_at(l_h.get('temperature_2m'), h)
            if l_temp is not None:
                temps.append(l_temp)
            w_mw = _wind_power_mw(b['wind_capacity_mw'], v100, v10)
            s_mw = _solar_power_mw(b['solar_capacity_mw'], ghi, cloud, s_temp)
            tot_cf = (w_mw + s_mw) / max(b['total_capacity_mw'], 0.1) * 100.0
            w_cf = (w_mw / max(b['wind_capacity_mw'], 0.1) * 100.0) if b['wind_capacity_mw'] > 0 else 0.0
            if 11 <= h <= 14:
                mid_cfs.append(tot_cf)
                if ghi is not None:
                    mid_ghis.append(ghi)
            if 17 <= h <= 21:
                eve_cfs.append(tot_cf)
                eve_wind_cfs.append(w_cf)

        mid_cf = round(max(mid_cfs), 1) if mid_cfs else 0.0
        eve_cf = round(min(eve_cfs), 1) if eve_cfs else 0.0
        eve_wind_cf = round(sum(eve_wind_cfs) / len(eve_wind_cfs), 1) if eve_wind_cfs else 0.0
        cf_drop = round(max(0.0, mid_cf - eve_cf), 1)
        mid_ghi = round(max(mid_ghis), 0) if mid_ghis else 0.0
        t_max = round(max(temps), 1) if temps else None
        t_min = round(min(temps), 1) if temps else None

        # 1. 午间深谷 / 负电价风险评分（0–100），若 38 节点 LP 联合调度已预热则融入动态弃电压力
        valley_score = min(55.0, mid_cf * 0.85) + min(15.0, mid_ghi / 60.0)
        if h_profile:
            if h_profile['neg_days'] > 0:
                valley_score += min(30.0, 12.0 + h_profile['neg_days'] * 4.0)
            elif h_profile['avg_min_price'] < 80:
                valley_score += 18.0
            elif h_profile['avg_min_price'] < 150:
                valley_score += 8.0
        if d_sig and d_sig.get('re_util_pct') is not None:
            curt_gap = max(0.0, 100.0 - float(d_sig['re_util_pct']))
            if curt_gap >= 10.0:
                valley_score += min(22.0, curt_gap * 0.9)
            elif curt_gap >= 3.0:
                valley_score += min(10.0, curt_gap * 0.8)
            pen_pk = float(d_sig.get('re_penetration_peak_pct') or 0.0)
            if pen_pk >= 45.0:
                valley_score += min(12.0, (pen_pk - 40.0) * 0.25)
        valley_score = round(min(100.0, valley_score), 1)
        valley_level = 'high' if valley_score >= 68 else ('medium' if valley_score >= 45 else 'low')

        # 2. 晚峰冲高 / 爬坡风险评分（0–100）
        peak_score = min(45.0, cf_drop * 1.1) + (15.0 if eve_wind_cf < 15.0 else 0.0)
        temp_extreme = False
        if t_max is not None and t_max >= 33.0:
            peak_score += min(25.0, (t_max - 31.0) * 5.0)
            temp_extreme = True
        elif t_min is not None and t_min <= 0.0:
            peak_score += min(22.0, abs(t_min) * 2.2 + 8.0)
            temp_extreme = True
        if h_profile and h_profile['avg_spread'] >= 220:
            peak_score += 15.0
        peak_score = round(min(100.0, peak_score), 1)
        peak_level = 'high' if peak_score >= 65 else ('medium' if peak_score >= 42 else 'low')

        reasons: list[str] = []
        if d_sig and (d_sig.get('curtail_gwh') or 0) >= 0.5:
            b_note = f"（{d_sig['bottleneck_note']}）" if d_sig.get('bottleneck_note') else ''
            reasons.append(
                f"38节点联调预计弃电 {d_sig['curtail_gwh']:.1f} GWh（利用率 {d_sig['re_util_pct']:.1f}%，{d_sig['curtail_hours']}h 触底）{b_note}"
            )
        if valley_level in ('high', 'medium'):
            hist_note = f"，近14天出现{h_profile['neg_days']}天负价" if (h_profile and h_profile['neg_days'] > 0) else (
                f"，近期谷价均值{h_profile['avg_min_price']:.0f}元" if h_profile else ''
            )
            reasons.append(f"午间风光出力预计占装机 {mid_cf:.0f}%（GHI {mid_ghi:.0f} W/m²）{hist_note}")
        if peak_level in ('high', 'medium'):
            t_note = f"，{b['load_city']}极端气温 {t_max:.0f}°C/{t_min:.0f}°C" if (temp_extreme and t_max is not None and t_min is not None) else ''
            reasons.append(f"晚高峰风光占比回落 {cf_drop:.0f} 个百分点（晚间风电仅 {eve_wind_cf:.0f}%）{t_note}")
        if not reasons:
            reasons.append(f"明日风光出力与气温较平稳（午间出力占比 {mid_cf:.0f}%，{b['load_city']} {t_min if t_min is not None else '—'}°/{t_max if t_max is not None else '—'}°C）")

        items.append({
            'area_code': code,
            'province_code': code[:6],
            'name': b['name'],
            'load_city': b['load_city'],
            'valley_risk': valley_level,
            'valley_score': valley_score,
            'peak_risk': peak_level,
            'peak_score': peak_score,
            'midday_cf': mid_cf,
            'evening_drop_cf': cf_drop,
            'midday_ghi': mid_ghi,
            'temp_min': t_min,
            'temp_max': t_max,
            'hist_neg_days': h_profile['neg_days'] if h_profile else 0,
            'hist_avg_spread': h_profile['avg_spread'] if h_profile else None,
            'dispatch_region': d_sig.get('region') if d_sig else None,
            'dispatch_curtail_gwh': d_sig.get('curtail_gwh') if d_sig else None,
            'dispatch_curtail_hours': d_sig.get('curtail_hours') if d_sig else None,
            'dispatch_util_pct': d_sig.get('re_util_pct') if d_sig else None,
            'dispatch_net_load_min_gw': d_sig.get('net_load_min_gw') if d_sig else None,
            'dispatch_net_load_ramp_gw': d_sig.get('evening_net_load_ramp_gw') if d_sig else None,
            'dispatch_net_export_gwh': d_sig.get('net_export_gwh') if d_sig else None,
            'dispatch_curtail_risk': d_sig.get('curtail_risk') if d_sig else None,
            'dispatch_bottleneck_note': d_sig.get('bottleneck_note') if d_sig else '',
            'reason': '；'.join(reasons),
        })

    items.sort(key=lambda x: (-max(x['valley_score'], x['peak_score']), x['area_code']))
    payload = {
        'target_date': tomorrow,
        'model': used_source,
        'dispatch_model': dispatch_model,
        'generated_at': datetime.now(CST).isoformat(timespec='seconds'),
        'high_valley_count': sum(1 for i in items if i['valley_risk'] == 'high'),
        'high_peak_count': sum(1 for i in items if i['peak_risk'] == 'high'),
        'high_curtail_count': sum(1 for i in items if i.get('dispatch_curtail_risk') == 'high'),
        'items': items,
    }
    _radar_cache.update({'ts': now_mono, 'stamp': stamp, 'data': payload})
    return payload

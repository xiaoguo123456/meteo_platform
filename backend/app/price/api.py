import asyncio
import hmac
import os
import time
from datetime import datetime

from fastapi import APIRouter, Header, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field

from ..open_api import store as open_api_store
from ..vpp import auth as vpp_auth
from . import store
from .fetcher import TokenExpired, UpstreamError, areas, fetch_once, mark_token, validate

router = APIRouter(prefix='/api/price')
DATE = r'^\d{4}-\d{2}-\d{2}$'
# 更新 token 会真实请求一次上游，限制尝试频率。
TOKEN_ATTEMPT_GAP = 5
_last_attempt = None
_background = set()
_status_cache = {'key': None, 'value': None}
_dates_cache = {'stamp': None, 'value': None}
_day_cache: dict[tuple, dict] = {}
_hist_day_cache: dict[str, tuple[tuple, dict]] = {}


class TokenUpdate(BaseModel):
    token: str = Field(min_length=10, max_length=4096)


def clock(minutes):
    return f'{minutes//60:02d}:{minutes % 60:02d}'


def admin_key():
    """管理密钥：环境变量 PRICE_ADMIN_KEY 或数据目录下的 admin_key 文件。"""
    path = store.ROOT/'admin_key'
    return os.getenv('PRICE_ADMIN_KEY', '').strip() or (path.read_text().strip() if path.exists() else '')


def _verify_token_update_auth(request: Request | None, x_admin_key: str) -> None:
    """更新电价上游 Token 必须提供有效管理密钥或管理员登录态（Fail-Closed）。"""
    key = admin_key()
    if key and x_admin_key and hmac.compare_digest(x_admin_key, key):
        return
    if request is not None:
        try:
            user = vpp_auth.current_user(request)
            if user.get('is_admin'):
                return
        except HTTPException:
            pass
    if key:
        raise HTTPException(403, '管理密钥不正确')
    raise HTTPException(403, '未配置管理密钥，且当前未以管理员身份登录')


def _token_file_stamp():
    path = store.token_path()
    try:
        st = path.stat()
        return (str(path), st.st_mtime_ns, st.st_size)
    except OSError:
        return (str(path), 0, 0)


@router.get('/status')
def status():
    """只返回 token 状态，不返回 token 本身。"""
    store.initialize()
    cache_key = (store.db_stamp(), _token_file_stamp(), os.getenv('PRICE_TOKEN', '').strip())
    if _status_cache['key'] == cache_key and _status_cache['value'] is not None:
        return _status_cache['value']
    saved = store.read_token()
    value = store.get_state('token', {}) or {}
    issued = None
    if saved:
        issued = store.issued_at(saved['token']) or saved.get('updated_at')
    with store.db() as c:
        run = c.execute('SELECT started_at,finished_at,ok,message,curves,averages FROM fetch_runs ORDER BY id DESC LIMIT 1').fetchone()
        success = c.execute('SELECT max(fetched_at) FROM clear_price_curve').fetchone()[0]
    result = {
        'state': value.get('state', 'unchecked') if saved else 'missing',
        'message': value.get('message', ''),
        'checked_at': value.get('checked_at'),
        'token_updated_at': saved.get('updated_at') if saved else None,
        'issued_at': issued,
        'estimated_expire_at': (datetime.fromisoformat(issued) + store.TOKEN_LIFETIME).isoformat() if issued else None,
        'last_data_at': success,
        'next_run_at': store.get_state('next_run_at'),
        'last_run': dict(run) if run else None,
    }
    _status_cache['key'] = cache_key
    _status_cache['value'] = result
    return result


@router.post('/token')
async def update_token(
    payload: TokenUpdate,
    request: Request = None,
    x_admin_key: str = Header(default=''),
):
    """先用新 token 真实请求一次，成功才保存；返回 ok 表示是否已更新。"""
    global _last_attempt
    _verify_token_update_auth(request, x_admin_key)
    if _last_attempt is not None and time.monotonic() - _last_attempt < TOKEN_ATTEMPT_GAP:
        raise HTTPException(429, '操作太频繁，请稍后再试')
    _last_attempt = time.monotonic()
    token = payload.token.strip().removeprefix('Bearer ').strip()
    try:
        await validate(token)
    except TokenExpired as error:
        return {'ok': False, 'message': f'token 无效或已过期：{error}'}
    except UpstreamError as error:
        return {'ok': False, 'message': f'上游接口请求失败，未保存：{error}'}
    store.initialize()
    store.write_token(token)
    mark_token('valid')
    task = asyncio.create_task(fetch_once())
    _background.add(task)
    task.add_done_callback(_background.discard)
    return {'ok': True, 'message': 'token 已更新，正在后台拉取最新数据'}


@router.get('/dates')
def dates(response: Response):
    store.initialize()
    stamp = store.db_stamp()
    if _dates_cache['stamp'] == stamp and _dates_cache['value'] is not None:
        response.headers['Cache-Control'] = 'public, max-age=15'
        return _dates_cache['value']
    with store.db() as c:
        curve = {
            r[0] for r in c.execute(
                'SELECT DISTINCT trade_date FROM clear_price_curve WHERE day_ahead IS NOT NULL OR real_time IS NOT NULL'
            )
        }
        average = {r[0] for r in c.execute('SELECT DISTINCT info_date FROM province_average WHERE average_price IS NOT NULL')}
    result = {'items': [{'date': d, 'has_curve': d in curve, 'has_average': d in average} for d in sorted(curve | average, reverse=True)]}
    _dates_cache['stamp'] = stamp
    _dates_cache['value'] = result
    response.headers['Cache-Control'] = 'public, max-age=15'
    return result


def _guard_public_price_endpoint(request: Request, endpoint: str) -> dict[str, str]:
    """对电价看板内部接口执行轻量防爬限流，引导程序化批量拉取使用 Token 开放接口。"""
    authenticated = False
    is_admin = False
    client_key = f"ip:{vpp_auth.client_ip(request)}"
    try:
        user = vpp_auth.current_user(request)
        authenticated = True
        is_admin = bool(user.get("is_admin"))
        client_key = f"user:{user['id']}"
    except HTTPException:
        auth_header = request.headers.get("authorization") or ""
        token = (
            auth_header[7:].strip()
            if auth_header.lower().startswith("bearer ")
            else (request.headers.get("x-api-key") or request.query_params.get("apikey") or "").strip()
        )
        if token:
            actor = open_api_store.identify_token_actor(token)
            if actor:
                authenticated = True
                is_admin = bool(actor.get("is_admin"))
                client_key = f"tok:{actor['user_id']}"

    ok, err_msg, rate_headers = open_api_store.check_public_endpoint_rate_limit(
        client_key,
        endpoint,
        authenticated=authenticated,
        is_admin=is_admin,
        user_agent=request.headers.get("user-agent") or "",
    )
    if not ok:
        raise HTTPException(status_code=429, detail=err_msg, headers=rate_headers)
    return rate_headers


@router.get('/day')
def day(response: Response, date: str = Query('', pattern=r'^$|' + DATE), request: Request = None):
    if request is not None:
        rate_headers = _guard_public_price_endpoint(request, 'price-day')
        for k, v in rate_headers.items():
            response.headers[k] = v
    store.initialize()
    stamp = store.db_stamp()
    ident = store.db_identity()
    today_str = store.today()
    cache_key = (stamp, date or '__latest__', today_str)
    if cache_key in _day_cache:
        cached = _day_cache[cache_key]
        response.headers['Cache-Control'] = 'public, max-age=300' if cached['date'] < today_str else 'public, max-age=15'
        return cached
    with store.db() as c:
        if not date:
            date = (
                c.execute(
                    'SELECT max(trade_date) FROM clear_price_curve WHERE day_ahead IS NOT NULL OR real_time IS NOT NULL'
                ).fetchone()[0]
                or today_str
            )
        # 历史交易日按单日内容版本命中缓存，避免日内江苏实时更新打穿历史日响应
        if date < today_str:
            c_meta = c.execute(
                'SELECT COUNT(*), MAX(fetched_at) FROM clear_price_curve WHERE trade_date=?',
                (date,),
            ).fetchone()
            a_meta = c.execute(
                'SELECT COUNT(*), MAX(fetched_at) FROM province_average WHERE info_date=?',
                (date,),
            ).fetchone()
            date_sig = (ident, int(c_meta[0]), c_meta[1], int(a_meta[0]), a_meta[1])
            hist_hit = _hist_day_cache.get(date)
            if hist_hit is not None and hist_hit[0] == date_sig:
                result = hist_hit[1]
                if len(_day_cache) > 64:
                    _day_cache.clear()
                _day_cache[cache_key] = result
                response.headers['Cache-Control'] = 'public, max-age=300'
                return result
        else:
            date_sig = None
        rows = c.execute('SELECT * FROM clear_price_curve WHERE trade_date=? ORDER BY area_code,slot_end', (date,)).fetchall()
        average_rows = c.execute('SELECT * FROM province_average WHERE info_date=?', (date,)).fetchall()
    curves = {}
    for r in rows:
        curves.setdefault(r['area_code'], []).append(r)
    names = {a['code']: a['name'] for a in areas()}
    provinces = []
    for code in sorted(curves, key=lambda c: (c not in names, c)):
        slots = curves[code]
        if not any(s['day_ahead'] is not None or s['real_time'] is not None for s in slots):
            continue
        basis = 'start' if any(s['raw_time'] == '00:00' for s in slots) else 'end'
        starts = [0] + [s['slot_end'] for s in slots[:-1]]
        provinces.append({'area_code': code, 'name': names.get(code, code), 'basis': basis, 'points': len(slots),
                          'resolution': sorted({s['slot_end'] - b for s, b in zip(slots, starts)}),
                          'fetched_at': max(s['fetched_at'] for s in slots),
                          'slots': [{'start': b, 'end': s['slot_end'], 'label': clock(s['slot_end']), 'day_ahead': s['day_ahead'], 'real_time': s['real_time']}
                                    for s, b in zip(slots, starts)]})
    merged = {}
    for r in average_rows:
        item = merged.setdefault(r['area_code'], {'area_code': r['area_code'], 'area_name': r['area_name'], 'day_ahead': None, 'real_time': None,
                                                  'solar_mechanism_price': r['solar_mechanism_price'], 'wind_mechanism_price': r['wind_mechanism_price']})
        item[r['price_type']] = None if r['average_price'] is None else round(r['average_price'], 2)
    averages = sorted(merged.values(), key=lambda v: (v['day_ahead'] is None, -(v['day_ahead'] or 0)))
    result = {'date': date, 'is_today': date == today_str, 'provinces': provinces, 'averages': averages}
    if len(_day_cache) > 64:
        _day_cache.clear()
    _day_cache[cache_key] = result
    if date < today_str and date_sig is not None:
        if len(_hist_day_cache) > 96:
            _hist_day_cache.clear()
        _hist_day_cache[date] = (date_sig, result)
    response.headers['Cache-Control'] = 'public, max-age=300' if date < today_str else 'public, max-age=15'
    return result


@router.get('/storage-rank')
def storage_rank_endpoint(
    response: Response,
    request: Request = None,
    days: int = Query(30, ge=0, le=365),
    power_mw: float = Query(10.0, gt=0.0, le=1000.0),
    capacity_mwh: float = Query(20.0, gt=0.0, le=4000.0),
    round_trip_eff: float = Query(0.85, ge=0.5, le=0.98),
    max_cycles: float = Query(1.0, ge=0.2, le=3.0),
    degradation_cost: float = Query(50.0, ge=0.0, le=1000.0),
    capex_per_kwh: float = Query(800.0, ge=100.0, le=5000.0),
    om_rate: float = Query(0.02, ge=0.0, le=0.15),
    market: str = Query('day_ahead', pattern='^(day_ahead|real_time)$'),
    include_top_detail: bool = Query(False),
):
    from ..http_cache import precompressed_json_response
    from . import arbitrage

    ver = arbitrage.storage_curves_version()
    payload = arbitrage.storage_rank(
        days=days,
        power_mw=power_mw,
        capacity_mwh=capacity_mwh,
        round_trip_eff=round_trip_eff,
        max_cycles=max_cycles,
        degradation_cost=degradation_cost,
        capex_per_kwh=capex_per_kwh,
        om_rate=om_rate,
        market=market,
        include_top_detail=include_top_detail,
    )
    if request is None:
        response.headers['Cache-Control'] = 'public, max-age=60'
        return payload
    cache_key = (
        'storage_rank',
        ver,
        days,
        round(power_mw, 4),
        round(capacity_mwh, 4),
        round(round_trip_eff, 4),
        round(max_cycles, 3),
        round(degradation_cost, 2),
        round(capex_per_kwh, 2),
        round(om_rate, 4),
        market,
        bool(include_top_detail),
    )
    return precompressed_json_response(
        request,
        cache_key,
        payload,
        headers={
            'Cache-Control': 'public, max-age=60, s-maxage=300, stale-while-revalidate=300',
            'CDN-Cache-Control': 'max-age=300, stale-while-revalidate=300',
        },
    )


@router.get('/storage-detail')
def storage_detail_endpoint(
    response: Response,
    request: Request = None,
    area_code: str = Query(..., min_length=6, max_length=20),
    date: str = Query('', pattern=r'^$|' + DATE),
    days: int = Query(30, ge=0, le=365),
    power_mw: float = Query(10.0, gt=0.0, le=1000.0),
    capacity_mwh: float = Query(20.0, gt=0.0, le=4000.0),
    round_trip_eff: float = Query(0.85, ge=0.5, le=0.98),
    max_cycles: float = Query(1.0, ge=0.2, le=3.0),
    degradation_cost: float = Query(50.0, ge=0.0, le=1000.0),
    capex_per_kwh: float = Query(800.0, ge=100.0, le=5000.0),
    om_rate: float = Query(0.02, ge=0.0, le=0.15),
    market: str = Query('day_ahead', pattern='^(day_ahead|real_time)$'),
):
    from ..http_cache import precompressed_json_response
    from . import arbitrage

    ver = arbitrage.storage_curves_version()
    payload = arbitrage.storage_detail(
        area_code=area_code,
        date=date,
        days=days,
        power_mw=power_mw,
        capacity_mwh=capacity_mwh,
        round_trip_eff=round_trip_eff,
        max_cycles=max_cycles,
        degradation_cost=degradation_cost,
        capex_per_kwh=capex_per_kwh,
        om_rate=om_rate,
        market=market,
    )
    if request is None:
        response.headers['Cache-Control'] = 'public, max-age=60'
        return payload
    cache_key = (
        'storage_detail',
        ver,
        area_code,
        date,
        days,
        round(power_mw, 4),
        round(capacity_mwh, 4),
        round(round_trip_eff, 4),
        round(max_cycles, 3),
        round(degradation_cost, 2),
        round(capex_per_kwh, 2),
        round(om_rate, 4),
        market,
    )
    return precompressed_json_response(
        request,
        cache_key,
        payload,
        headers={
            'Cache-Control': 'public, max-age=60, s-maxage=300, stale-while-revalidate=300',
            'CDN-Cache-Control': 'max-age=300, stale-while-revalidate=300',
        },
    )


@router.get('/nexus')
async def nexus_endpoint(
    response: Response,
    area_code: str = Query('320000000000', min_length=6, max_length=20),
    date: str = Query('', pattern=r'^$|' + DATE),
    model: str = Query('ifs', pattern='^(ifs|aifs|gfs|grapes)$'),
    request: Request = None,
):
    if request is not None:
        rate_headers = _guard_public_price_endpoint(request, 'price-nexus')
        for k, v in rate_headers.items():
            response.headers[k] = v
    from . import nexus
    try:
        data = await nexus.province_nexus(area_code=area_code, trade_date=date, model=model)
    except ValueError as err:
        raise HTTPException(400, str(err)) from err
    response.headers['Cache-Control'] = 'public, max-age=120'
    return data


@router.get('/compare')
def compare_endpoint(
    response: Response,
    areas: str = Query('320000000000,370000000000,440000000000', min_length=6, max_length=200),
    date: str = Query('', pattern=r'^$|' + DATE),
):
    from . import nexus
    codes = [c.strip() for c in areas.split(',') if c.strip()]
    if not codes:
        raise HTTPException(400, '至少指定 1 个省份区域代码')
    response.headers['Cache-Control'] = 'public, max-age=120'
    return nexus.compare_provinces(codes, trade_date=date)


@router.get('/risk-radar')
async def risk_radar_endpoint(response: Response):
    from . import nexus
    try:
        data = await nexus.risk_radar()
    except Exception as err:
        raise HTTPException(503, f'明日风险雷达暂不可用：{err}') from err
    response.headers['Cache-Control'] = 'public, max-age=300'
    return data


@router.get('/dart')
def dart_endpoint(
    response: Response,
    area_code: str = Query('320000000000', min_length=6, max_length=20),
    days: int = Query(30, ge=0, le=365),
    request: Request = None,
):
    """返回指定电网区近 N 天日前-实时价差（DART = RT - DA）分时统计、胜率与热力矩阵。"""
    if request is not None:
        rate_headers = _guard_public_price_endpoint(request, 'price-dart')
        for k, v in rate_headers.items():
            response.headers[k] = v
    from . import dart
    try:
        data = dart.province_dart_analysis(area_code=area_code, days=days)
    except ValueError as err:
        raise HTTPException(400, str(err)) from err
    response.headers['Cache-Control'] = 'public, max-age=120'
    return data


@router.get('/forecast')
async def price_forecast_endpoint(
    request: Request,
    response: Response,
    area_code: str = Query('', max_length=20),
    date: str = Query('', pattern=r'^$|' + DATE),
    model: str = Query('ensemble', pattern='^(ensemble|ifs|aifs|gfs|grapes)$'),
    power_mw: float = Query(10.0, gt=0.0, le=1000.0),
    capacity_mwh: float = Query(20.0, gt=0.0, le=4000.0),
    round_trip_eff: float = Query(0.85, ge=0.5, le=0.98),
    degradation_cost: float = Query(50.0, ge=0.0, le=1000.0),
    include_dispatch: bool = False,
):
    """按完整交易日提供电价预测区间、模型分歧度和储能策略测算。无历史价时不发布估价。

    全景图传入 include_dispatch=true 时，同时返回电价预测及其使用的调度快照。
    """
    from ..grid import verification
    from ..grid.price_forecast import get_spot_price_forecast
    from ..http_cache import precompressed_json_response
    from . import arbitrage

    try:
        data = await get_spot_price_forecast(
            area_code=area_code.strip() or None,
            model=model,
            target_date=date.strip() or None,
            power_mw=power_mw,
            capacity_mwh=capacity_mwh,
            round_trip_eff=round_trip_eff,
            degradation_cost=degradation_cost,
            include_dispatch=include_dispatch,
        )
    except ValueError as err:
        raise HTTPException(400, str(err)) from err
    except Exception as err:
        raise HTTPException(503, f'定量日前电价预测暂不可用：{err}') from err
    if include_dispatch:
        response.headers['Cache-Control'] = 'no-store'
        return data
    cache_key = (
        'price_forecast',
        area_code.strip() or '__all__',
        data.get('target_date'),
        model,
        data.get('model'),
        power_mw,
        capacity_mwh,
        round_trip_eff,
        degradation_cost,
        data.get('dispatch_generated_at'),
        data.get('dispatch_engine_version'),
        data.get('dispatch_limit_version'),
        data.get('dispatch_catalog_version'),
        data.get('province_count'),
        arbitrage.da_curves_version(),
        verification.db_stamp(),
    )
    return precompressed_json_response(
        request,
        cache_key,
        data,
        headers={
            'Cache-Control': 'public, max-age=120',
            'CDN-Cache-Control': 'max-age=180, stale-while-revalidate=180',
        },
    )


@router.get('/forecast-analysis')
async def price_forecast_analysis_endpoint(
    request: Request,
    response: Response,
    area_code: str = Query('320000000000', min_length=6, max_length=20),
    date: str = Query('', pattern=r'^$|' + DATE),
    model: str = Query('ensemble', pattern='^(ensemble|ifs|aifs|gfs|grapes)$'),
    lookback_days: int = Query(45, ge=14, le=90),
):
    """返回单省目标日竞价空间逐项拆解、历次 6 小时起报漂移与历史量价散点拟合。"""
    from ..grid import verification
    from ..grid.forecast_analysis import get_province_forecast_analysis
    from ..http_cache import precompressed_json_response
    from . import arbitrage

    rate_headers = _guard_public_price_endpoint(request, 'price-forecast-analysis')
    try:
        data = await get_province_forecast_analysis(
            area_code=area_code.strip(),
            model=model,
            target_date=date.strip() or None,
            lookback_days=lookback_days,
        )
    except ValueError as err:
        raise HTTPException(400, str(err)) from err
    except Exception as err:
        raise HTTPException(503, f'单省供需与漂移分析暂不可用：{err}') from err

    cache_key = (
        'price_forecast_analysis',
        area_code.strip(),
        data.get('target_date'),
        model,
        data.get('model'),
        lookback_days,
        data.get('dispatch_generated_at'),
        arbitrage.da_curves_version(),
        verification.db_stamp(),
    )
    headers = {
        **rate_headers,
        'Cache-Control': 'public, max-age=120',
        'CDN-Cache-Control': 'max-age=180, stale-while-revalidate=180',
    }
    return precompressed_json_response(request, cache_key, data, headers=headers)


@router.get('/rules')
def rules_list_endpoint(
    response: Response,
    region: str = Query('', max_length=16),
    stage: str = Query('', max_length=16),
    negative_only: bool = Query(False),
    q: str = Query('', max_length=40),
):
    """返回全国 29 省电力现货规则、136/114 号文参数及近 30 日实盘快照（免登录可读）。"""
    from . import rules

    data = rules.list_rules(
        region=region.strip() or None,
        stage=stage.strip() or None,
        negative_only=negative_only,
        q=q.strip() or None,
    )
    response.headers['Cache-Control'] = 'public, max-age=300'
    response.headers['CDN-Cache-Control'] = 'max-age=600, stale-while-revalidate=600'
    return data


@router.get('/rules/{identifier}')
def rules_detail_endpoint(identifier: str, response: Response):
    """按 12 位区域代码、slug 或省名返回单省现货规则与 136/114 号文默认测算参数。"""
    from . import rules

    item = rules.get_rule(identifier)
    if item is None:
        raise HTTPException(404, '未找到对应的省级现货规则')
    response.headers['Cache-Control'] = 'public, max-age=300'
    response.headers['CDN-Cache-Control'] = 'max-age=600, stale-while-revalidate=600'
    return item


"""虚拟电厂存储：用户、气象预报、电价预测、电厂参数和充放电计划。预测与计划写入后不再修改。"""
import json
import os
import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path

ROOT = Path(os.getenv('VPP_DATA_DIR', str(Path(__file__).resolve().parents[3]/'data/vpp')))
DEFAULT_MODEL = 'blend'
SCHEMA_VERSION = '2026-12-js-v5'
_init_lock = threading.Lock()
_initialized: set[Path] = set()


def db_stamp():
    """返回 SQLite 主文件与 WAL 文件的修改戳，用于在数据写入后自动失效内存缓存。"""
    db_file = ROOT/'vpp.sqlite'
    wal_file = ROOT/'vpp.sqlite-wal'
    st1 = db_file.stat() if db_file.exists() else None
    st2 = wal_file.stat() if wal_file.exists() else None
    return (str(ROOT), st1.st_mtime_ns if st1 else 0, st1.st_size if st1 else 0,
            st2.st_mtime_ns if st2 else 0, st2.st_size if st2 else 0)


@contextmanager
def db():
    ROOT.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(ROOT/'vpp.sqlite', timeout=15)
    connection.row_factory = sqlite3.Row
    connection.execute('PRAGMA busy_timeout=15000')
    connection.execute('PRAGMA synchronous=NORMAL')
    connection.execute('PRAGMA foreign_keys=ON')
    try:
        yield connection
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def initialize():
    target = (ROOT/'vpp.sqlite').resolve()
    if target in _initialized and target.exists():
        return
    with _init_lock:
        if target in _initialized and target.exists():
            return
        with db() as c:
            c.execute('PRAGMA journal_mode=WAL')
            c.executescript('''
            -- model：该用户的充放电计划采用哪个预测模型（默认融合集成）。
            -- signup_*：首次触达注册来源归因，老用户默认为空字符串。
            CREATE TABLE IF NOT EXISTS users(
              id INTEGER PRIMARY KEY AUTOINCREMENT,email TEXT NOT NULL UNIQUE,password_hash TEXT NOT NULL,
              model TEXT NOT NULL DEFAULT 'blend',created_at TEXT NOT NULL,
              signup_channel TEXT NOT NULL DEFAULT '',signup_source TEXT NOT NULL DEFAULT '',
              signup_landing_page TEXT NOT NULL DEFAULT '',signup_referrer TEXT NOT NULL DEFAULT '');
            -- 只保存会话令牌的哈希。
            CREATE TABLE IF NOT EXISTS sessions(
              token_hash TEXT PRIMARY KEY,user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
              created_at TEXT NOT NULL,expires_at TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS plants(
              id INTEGER PRIMARY KEY AUTOINCREMENT,user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
              params TEXT NOT NULL,created_at TEXT NOT NULL,updated_at TEXT NOT NULL);
            CREATE INDEX IF NOT EXISTS plants_user ON plants(user_id);
            -- 气象预报按目标日保存，values 为 {要素: 96 点}。
            CREATE TABLE IF NOT EXISTS weather(date TEXT PRIMARY KEY,data TEXT NOT NULL,fetched_at TEXT NOT NULL);
            -- kind：live 为目标日前一天公布日前价之前生成，replay 为事后回放。预测与用户无关，所有人共用。
            CREATE TABLE IF NOT EXISTS forecasts(
              target_date TEXT NOT NULL,model TEXT NOT NULL,kind TEXT NOT NULL,created_at TEXT NOT NULL,
              day_ahead TEXT NOT NULL,real_time TEXT NOT NULL,train_days INTEGER NOT NULL,
              PRIMARY KEY(target_date,model));
            -- IFS 集合预报：每个目标日只存实盘窗口内取到的第一份，data 为 [成员][要素][96 点]。
            CREATE TABLE IF NOT EXISTS ensemble(date TEXT PRIMARY KEY,data TEXT NOT NULL,fetched_at TEXT NOT NULL);
            -- 当天滚动预测：cutoff 为预测时已知的时段数，price 中 cutoff 之前的时段为 null。
            CREATE TABLE IF NOT EXISTS rolling(
              target_date TEXT NOT NULL,model TEXT NOT NULL,cutoff INTEGER NOT NULL,kind TEXT NOT NULL,created_at TEXT NOT NULL,
              train_days INTEGER NOT NULL,price TEXT NOT NULL,PRIMARY KEY(target_date,model,cutoff));
            -- params 是生成计划时的电厂参数快照，结算沿用它；model 是当时采用的预测模型。
            -- strategy：fixed 为按预测价排日前计划（含跨日荷电衔接）；bid 为两段式阶梯量价报价；rolling 为日前锁定+日内实时滚动偏差结算。
            -- meta：保存报价阈值/情景信息或跨日日初日末荷电状态。
            CREATE TABLE IF NOT EXISTS plans(
              plant_id INTEGER NOT NULL,target_date TEXT NOT NULL,strategy TEXT NOT NULL DEFAULT 'fixed',
              kind TEXT NOT NULL,created_at TEXT NOT NULL,
              model TEXT NOT NULL,params TEXT NOT NULL,charge TEXT NOT NULL,discharge TEXT NOT NULL,price TEXT NOT NULL,
              market TEXT NOT NULL DEFAULT 'real_time',meta TEXT NOT NULL DEFAULT '',PRIMARY KEY(plant_id,target_date,strategy));
            -- 已结算日的持久化结果缓存：避免 web 容器重启或内存 LRU 淘汰后同步重跑数千次 HiGHS 线性规划。
            -- fingerprint 覆盖计划快照、当日价格与基线预测；任一输入变化自动重算覆盖。
            CREATE TABLE IF NOT EXISTS settlements(
              plant_id INTEGER NOT NULL,target_date TEXT NOT NULL,strategy TEXT NOT NULL,
              fingerprint TEXT NOT NULL,preliminary INTEGER NOT NULL DEFAULT 0,
              item_json TEXT NOT NULL,exec_json TEXT NOT NULL DEFAULT '',updated_at TEXT NOT NULL,
              PRIMARY KEY(plant_id,target_date,strategy));
            CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY,value TEXT NOT NULL);
            ''')
            # 用户注册来源归因列（平滑迁移，不影响历史用户）。
            user_cols = {r[1] for r in c.execute('PRAGMA table_info(users)')}
            for col in ('signup_channel', 'signup_source', 'signup_landing_page', 'signup_referrer'):
                if col not in user_cols:
                    c.execute(f"ALTER TABLE users ADD COLUMN {col} TEXT NOT NULL DEFAULT ''")
            # market：计划按哪种价格预测制定、也按哪种价格结算。早期版本全部按实时价，补列时默认 real_time；
            # 新口径 day_ahead：按日前价预测排计划，严格执行，按实际日前价结算。回放计划可重算，直接清掉。
            if 'market' not in {r[1] for r in c.execute('PRAGMA table_info(plans)')}:
                c.execute("ALTER TABLE plans ADD COLUMN market TEXT NOT NULL DEFAULT 'real_time'")
                c.execute("DELETE FROM plans WHERE kind='replay'")
            # 加入策略维度：主键变化，需要重建表；旧计划都属于 fixed 策略。
            if 'strategy' not in {r[1] for r in c.execute('PRAGMA table_info(plans)')}:
                c.executescript('''
                ALTER TABLE plans RENAME TO plans_old;
                CREATE TABLE plans(
                  plant_id INTEGER NOT NULL,target_date TEXT NOT NULL,strategy TEXT NOT NULL DEFAULT 'fixed',
                  kind TEXT NOT NULL,created_at TEXT NOT NULL,
                  model TEXT NOT NULL,params TEXT NOT NULL,charge TEXT NOT NULL,discharge TEXT NOT NULL,price TEXT NOT NULL,
                  market TEXT NOT NULL DEFAULT 'real_time',meta TEXT NOT NULL DEFAULT '',PRIMARY KEY(plant_id,target_date,strategy));
                INSERT INTO plans(plant_id,target_date,strategy,kind,created_at,model,params,charge,discharge,price,market,meta)
                  SELECT plant_id,target_date,'fixed',kind,created_at,model,params,charge,discharge,price,market,'' FROM plans_old;
                DROP TABLE plans_old;
                ''')
            # 升级气象时效（previous_day1）与特征/策略版本时，清理可重算的旧回放缓存，保留所有 live 实盘历史。
            ver = c.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
            if not ver or ver[0] != SCHEMA_VERSION:
                c.execute("DELETE FROM weather")
                c.execute("DELETE FROM forecasts WHERE kind='replay'")
                c.execute("DELETE FROM rolling WHERE kind='replay'")
                c.execute("DELETE FROM plans WHERE kind='replay'")
                c.execute("DELETE FROM settlements")
                c.execute("INSERT OR REPLACE INTO meta VALUES('schema_version',?)", (SCHEMA_VERSION,))
        _initialized.add(target)


_ver_lock = threading.Lock()
_ver_cache = {'db_stamp': None, 'forecasts': None, 'rolling': None, 'ensemble': None, 'users': {}, 'plants': {}}


def _sync_ver_cache():
    """仅当 SQLite 主文件/WAL 发生变化时重置内存版本号缓存，未变化时直接零 SQL 命中。"""
    stamp = db_stamp()
    if _ver_cache['db_stamp'] != stamp:
        _ver_cache['db_stamp'] = stamp
        _ver_cache['forecasts'] = None
        _ver_cache['rolling'] = None
        _ver_cache['ensemble'] = None
        _ver_cache['users'].clear()
        _ver_cache['plants'].clear()
    return stamp


def invalidate_version_cache():
    with _ver_lock:
        _ver_cache['db_stamp'] = None
        _ver_cache['forecasts'] = None
        _ver_cache['rolling'] = None
        _ver_cache['ensemble'] = None
        _ver_cache['users'].clear()
        _ver_cache['plants'].clear()


def _root_key():
    return str(ROOT.resolve())


def forecasts_version():
    """forecasts 表内容版本戳（与 PV/UV、会话、API 日志与结算缓存解耦）。"""
    initialize()
    with _ver_lock:
        snap = _sync_ver_cache()
        if _ver_cache['forecasts'] is not None:
            return _ver_cache['forecasts']
    with db() as c:
        row = c.execute(
            "SELECT COUNT(*), COALESCE(MAX(rowid),0), COALESCE(SUM(rowid),0), COALESCE(MAX(created_at),'') FROM forecasts"
        ).fetchone()
    ver = (_root_key(), int(row[0]), int(row[1]), int(row[2]), str(row[3]))
    with _ver_lock:
        if _sync_ver_cache() == snap:
            _ver_cache['forecasts'] = ver
    return ver


def rolling_version():
    """rolling 表内容版本戳（与 PV/UV、会话、API 日志与结算缓存解耦）。"""
    initialize()
    with _ver_lock:
        snap = _sync_ver_cache()
        if _ver_cache['rolling'] is not None:
            return _ver_cache['rolling']
    with db() as c:
        row = c.execute(
            "SELECT COUNT(*), COALESCE(MAX(rowid),0), COALESCE(SUM(rowid),0), COALESCE(MAX(created_at),'') FROM rolling"
        ).fetchone()
    ver = (_root_key(), int(row[0]), int(row[1]), int(row[2]), str(row[3]))
    with _ver_lock:
        if _sync_ver_cache() == snap:
            _ver_cache['rolling'] = ver
    return ver


def ensemble_version():
    """ensemble 表内容版本戳。"""
    initialize()
    with _ver_lock:
        snap = _sync_ver_cache()
        if _ver_cache['ensemble'] is not None:
            return _ver_cache['ensemble']
    with db() as c:
        row = c.execute(
            "SELECT COUNT(*), COALESCE(MAX(rowid),0), COALESCE(MAX(date),'') FROM ensemble"
        ).fetchone()
    ver = (_root_key(), int(row[0]), int(row[1]), str(row[2]))
    with _ver_lock:
        if _sync_ver_cache() == snap:
            _ver_cache['ensemble'] = ver
    return ver


def user_overview_version(user_id):
    """单个用户的总览内容版本戳：仅追踪该用户的 model/plants/plans 及公共 forecasts/rolling/ensemble，
    完全免疫网站 PV/UV、登录会话、开放 API 日志、其他用户电厂与结算缓存写入。"""
    initialize()
    with _ver_lock:
        snap = _sync_ver_cache()
        cached_user = _ver_cache['users'].get(user_id)
        if (cached_user is not None and _ver_cache['forecasts'] is not None
                and _ver_cache['rolling'] is not None and _ver_cache['ensemble'] is not None):
            return (cached_user, _ver_cache['forecasts'], _ver_cache['rolling'], _ver_cache['ensemble'])
    root = _root_key()
    with db() as c:
        u_row = c.execute('SELECT model FROM users WHERE id=?', (user_id,)).fetchone()
        model = u_row[0] if u_row else DEFAULT_MODEL
        p_rows = c.execute('SELECT id, updated_at, params FROM plants WHERE user_id=? ORDER BY id', (user_id,)).fetchall()
        plants_sig = tuple((int(r[0]), str(r[1]), str(r[2])) for r in p_rows)
        if p_rows:
            ids = [int(r[0]) for r in p_rows]
            placeholders = ','.join('?' * len(ids))
            pl_row = c.execute(
                f"SELECT COUNT(*), COALESCE(MAX(rowid),0), COALESCE(SUM(rowid),0), COALESCE(MAX(created_at),'') "
                f"FROM plans WHERE plant_id IN ({placeholders})",
                ids,
            ).fetchone()
            plans_sig = (int(pl_row[0]), int(pl_row[1]), int(pl_row[2]), str(pl_row[3]))
        else:
            plans_sig = (0, 0, 0, '')
        f_row = c.execute(
            "SELECT COUNT(*), COALESCE(MAX(rowid),0), COALESCE(SUM(rowid),0), COALESCE(MAX(created_at),'') FROM forecasts"
        ).fetchone()
        r_row = c.execute(
            "SELECT COUNT(*), COALESCE(MAX(rowid),0), COALESCE(SUM(rowid),0), COALESCE(MAX(created_at),'') FROM rolling"
        ).fetchone()
        e_row = c.execute(
            "SELECT COUNT(*), COALESCE(MAX(rowid),0), COALESCE(MAX(date),'') FROM ensemble"
        ).fetchone()
    user_ver = (root, user_id, model, plants_sig, plans_sig)
    f_ver = (root, int(f_row[0]), int(f_row[1]), int(f_row[2]), str(f_row[3]))
    r_ver = (root, int(r_row[0]), int(r_row[1]), int(r_row[2]), str(r_row[3]))
    e_ver = (root, int(e_row[0]), int(e_row[1]), str(e_row[2]))
    with _ver_lock:
        if _sync_ver_cache() == snap:
            _ver_cache['forecasts'] = f_ver
            _ver_cache['rolling'] = r_ver
            _ver_cache['ensemble'] = e_ver
            if len(_ver_cache['users']) > 128:
                _ver_cache['users'].clear()
            _ver_cache['users'][user_id] = user_ver
    return (user_ver, f_ver, r_ver, e_ver)


def plant_ledger_version(plant_id, strategy):
    """单个电厂单策略账本的内容版本戳（含 plans 与 forecasts）。"""
    initialize()
    key = (plant_id, strategy)
    with _ver_lock:
        snap = _sync_ver_cache()
        cached_plant = _ver_cache['plants'].get(key)
        if cached_plant is not None and _ver_cache['forecasts'] is not None:
            return (cached_plant, _ver_cache['forecasts'])
    root = _root_key()
    with db() as c:
        pl_row = c.execute(
            "SELECT COUNT(*), COALESCE(MAX(rowid),0), COALESCE(SUM(rowid),0), COALESCE(MAX(created_at),'') "
            "FROM plans WHERE plant_id=? AND strategy=?",
            (plant_id, strategy),
        ).fetchone()
        f_row = c.execute(
            "SELECT COUNT(*), COALESCE(MAX(rowid),0), COALESCE(SUM(rowid),0), COALESCE(MAX(created_at),'') FROM forecasts"
        ).fetchone()
    plant_ver = (root, plant_id, strategy, int(pl_row[0]), int(pl_row[1]), int(pl_row[2]), str(pl_row[3]))
    f_ver = (root, int(f_row[0]), int(f_row[1]), int(f_row[2]), str(f_row[3]))
    with _ver_lock:
        if _sync_ver_cache() == snap:
            _ver_cache['forecasts'] = f_ver
            if len(_ver_cache['plants']) > 256:
                _ver_cache['plants'].clear()
            _ver_cache['plants'][key] = plant_ver
    return (plant_ver, f_ver)


def active_model(user_id):
    with db() as c:
        row = c.execute('SELECT model FROM users WHERE id=?', (user_id,)).fetchone()
    return row[0] if row else DEFAULT_MODEL


def set_active_model(user_id, model):
    if model == active_model(user_id):
        return
    with db() as c:
        c.execute('UPDATE users SET model=? WHERE id=?', (model, user_id))
        # 回放结果改用新模型重算；实盘锁定的计划保留原样。
        c.execute("""DELETE FROM settlements WHERE plant_id IN (SELECT id FROM plants WHERE user_id=?)
                     AND EXISTS (SELECT 1 FROM plans p WHERE p.plant_id=settlements.plant_id
                                 AND p.target_date=settlements.target_date AND p.strategy=settlements.strategy
                                 AND p.kind='replay')""", (user_id,))
        c.execute("DELETE FROM plans WHERE kind='replay' AND plant_id IN (SELECT id FROM plants WHERE user_id=?)", (user_id,))
    invalidate_version_cache()


def plants(user_id=None):
    """user_id 为空时返回所有人的电厂（后台计算用）。"""
    with db() as c:
        rows = c.execute('SELECT * FROM plants'+('' if user_id is None else ' WHERE user_id=?')+' ORDER BY id',
                         () if user_id is None else (user_id,)).fetchall()
    return [{'id': r['id'], 'user_id': r['user_id'], 'created_at': r['created_at'], 'updated_at': r['updated_at'],
             'params': json.loads(r['params'])} for r in rows]


def plant(plant_id, user_id):
    return next((p for p in plants(user_id) if p['id'] == plant_id), None)


def create_plant(user_id, params, now):
    with db() as c:
        pid = c.execute('INSERT INTO plants(user_id,params,created_at,updated_at) VALUES(?,?,?,?)',
                        (user_id, json.dumps(params, ensure_ascii=False), now, now)).lastrowid
    invalidate_version_cache()
    return pid


def update_plant(user_id, plant_id, params, now):
    with db() as c:
        changed = c.execute('UPDATE plants SET params=?,updated_at=? WHERE id=? AND user_id=?',
                            (json.dumps(params, ensure_ascii=False), now, plant_id, user_id)).rowcount
        if changed:
            # 回放结果跟随最新参数重算；实盘锁定的计划保留原样。
            c.execute("""DELETE FROM settlements WHERE plant_id=?
                         AND EXISTS (SELECT 1 FROM plans p WHERE p.plant_id=settlements.plant_id
                                     AND p.target_date=settlements.target_date AND p.strategy=settlements.strategy
                                     AND p.kind='replay')""", (plant_id,))
            c.execute("DELETE FROM plans WHERE plant_id=? AND kind='replay'", (plant_id,))
    if changed:
        invalidate_version_cache()
    return bool(changed)


def delete_plant(user_id, plant_id):
    with db() as c:
        owned = c.execute('SELECT 1 FROM plants WHERE id=? AND user_id=?', (plant_id, user_id)).fetchone()
        if owned:
            c.execute('DELETE FROM settlements WHERE plant_id=?', (plant_id,))
            c.execute('DELETE FROM plans WHERE plant_id=?', (plant_id,))
            c.execute('DELETE FROM plants WHERE id=?', (plant_id,))
    if owned:
        invalidate_version_cache()
    return bool(owned)

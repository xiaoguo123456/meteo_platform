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
                c.execute("INSERT OR REPLACE INTO meta VALUES('schema_version',?)", (SCHEMA_VERSION,))
        _initialized.add(target)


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
        c.execute("DELETE FROM plans WHERE kind='replay' AND plant_id IN (SELECT id FROM plants WHERE user_id=?)", (user_id,))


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
        return c.execute('INSERT INTO plants(user_id,params,created_at,updated_at) VALUES(?,?,?,?)',
                         (user_id, json.dumps(params, ensure_ascii=False), now, now)).lastrowid


def update_plant(user_id, plant_id, params, now):
    with db() as c:
        changed = c.execute('UPDATE plants SET params=?,updated_at=? WHERE id=? AND user_id=?',
                            (json.dumps(params, ensure_ascii=False), now, plant_id, user_id)).rowcount
        if changed:
            # 回放结果跟随最新参数重算；实盘锁定的计划保留原样。
            c.execute("DELETE FROM plans WHERE plant_id=? AND kind='replay'", (plant_id,))
    return bool(changed)


def delete_plant(user_id, plant_id):
    with db() as c:
        owned = c.execute('SELECT 1 FROM plants WHERE id=? AND user_id=?', (plant_id, user_id)).fetchone()
        if owned:
            c.execute('DELETE FROM plans WHERE plant_id=?', (plant_id,))
            c.execute('DELETE FROM plants WHERE id=?', (plant_id,))
    return bool(owned)

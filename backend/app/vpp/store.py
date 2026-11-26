"""虚拟电厂存储：用户、气象预报、电价预测、电厂参数和充放电计划。预测与计划写入后不再修改。"""
import json
import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path

ROOT = Path(os.getenv('VPP_DATA_DIR', str(Path(__file__).resolve().parents[3]/'data/vpp')))
DEFAULT_MODEL = 'boost'


@contextmanager
def db():
    ROOT.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(ROOT/'vpp.sqlite', timeout=15)
    connection.row_factory = sqlite3.Row
    connection.execute('PRAGMA journal_mode=WAL')
    connection.execute('PRAGMA busy_timeout=15000')
    connection.execute('PRAGMA foreign_keys=ON')
    try:
        yield connection
        connection.commit()
    finally:
        connection.close()


def initialize():
    with db() as c:
        c.executescript('''
        -- model：该用户的充放电计划采用哪个预测模型。
        CREATE TABLE IF NOT EXISTS users(
          id INTEGER PRIMARY KEY AUTOINCREMENT,email TEXT NOT NULL UNIQUE,password_hash TEXT NOT NULL,
          model TEXT NOT NULL DEFAULT 'boost',created_at TEXT NOT NULL);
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
        -- params 是生成计划时的电厂参数快照，结算沿用它；model 是当时采用的预测模型。
        CREATE TABLE IF NOT EXISTS plans(
          plant_id INTEGER NOT NULL,target_date TEXT NOT NULL,kind TEXT NOT NULL,created_at TEXT NOT NULL,
          model TEXT NOT NULL,params TEXT NOT NULL,charge TEXT NOT NULL,discharge TEXT NOT NULL,price TEXT NOT NULL,
          PRIMARY KEY(plant_id,target_date));
        ''')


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

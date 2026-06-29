import sqlite3
from flask import g
from config import DB_PATH, DATA_DIR
import os


def get_db():
    """Flask request lifecycle에 연결된 DB 커넥션 반환"""
    if 'db' not in g:
        os.makedirs(DATA_DIR, exist_ok=True)
        g.db = sqlite3.connect(DB_PATH)
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA foreign_keys = ON")
    return g.db


def close_db(e=None):
    """요청 종료 시 DB 커넥션 정리"""
    db = g.pop('db', None)
    if db is not None:
        db.close()


def query_db(sql, params=(), one=False):
    """SELECT 쿼리 헬퍼"""
    db = get_db()
    cursor = db.execute(sql, params)
    rows = cursor.fetchall()
    cursor.close()
    if one:
        return rows[0] if rows else None
    return [dict(row) for row in rows]


def execute_db(sql, params=()):
    """INSERT/UPDATE/DELETE 헬퍬터"""
    db = get_db()
    cursor = db.execute(sql, params)
    db.commit()
    last_id = cursor.lastrowid
    cursor.close()
    return last_id


def executemany_db(sql, params_list):
    """배치 INSERT/UPDATE/DELETE 헬퍼"""
    db = get_db()
    cursor = db.executemany(sql, params_list)
    db.commit()
    cursor.close()

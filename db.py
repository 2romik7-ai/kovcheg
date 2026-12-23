# -*- coding: utf-8 -*-
"""КОВЧЕГ — хранилище. Всё живёт в SQLite, поэтому симуляцию можно
продолжить даже после закрытия браузера или перезапуска контейнера."""
import json
import os
import sqlite3
import threading

DB_PATH = os.environ.get("KOVCHEG_DB", os.path.join(os.path.dirname(__file__), "kovcheg.db"))
_lock = threading.Lock()


def _conn():
    c = sqlite3.connect(DB_PATH)
    c.row_factory = sqlite3.Row
    return c


def _migrate(c):
    exists = c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='agents'").fetchone()
    if not exists:
        return  # свежая БД — таблицы создаст executescript ниже (уже с color)
    cols = {r["name"] for r in c.execute("PRAGMA table_info(agents)").fetchall()}
    if "color" not in cols:
        c.execute("ALTER TABLE agents ADD COLUMN color TEXT DEFAULT ''")


def init_db():
    with _lock, _conn() as c:
        _migrate(c)
        c.executescript("""
        CREATE TABLE IF NOT EXISTS agents(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            gender TEXT DEFAULT 'м',          -- м / ж
            avatar TEXT DEFAULT '',           -- путь к картинке или пусто (генерируем букву)
            personality TEXT DEFAULT '',      -- характер
            goal TEXT DEFAULT '',             -- личная цель
            model_id TEXT DEFAULT '',         -- id модели из models.yaml
            charge REAL DEFAULT 3,            -- заряд
            status TEXT DEFAULT 'online',     -- online / asleep / offline
            mood TEXT DEFAULT 'спокойствие',
            moves_left REAL DEFAULT 10,       -- ходов до списания заряда
            voice TEXT DEFAULT '',            -- голос озвучки edge-tts (пусто = по полу)
            color TEXT DEFAULT ''             -- личный цвет агента (кольцо/кромка)
        );
        CREATE TABLE IF NOT EXISTS world(
            key TEXT PRIMARY KEY,
            value TEXT
        );
        CREATE TABLE IF NOT EXISTS feed(       -- общий чат + мысли + личные + лента событий
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            turn INTEGER,
            kind TEXT,                          -- chat / whisper / thought / event / system
            agent_id INTEGER,
            agent_name TEXT,
            text TEXT,
            to_agent_id INTEGER,                -- для whisper: получатель
            to_agent_name TEXT,                 -- имя получателя (для ленты наблюдателя)
            ts REAL
        );
        CREATE TABLE IF NOT EXISTS settings(
            key TEXT PRIMARY KEY,
            value TEXT
        );
        CREATE TABLE IF NOT EXISTS tts_cache(  -- кэш озвучки: не генерировать дважды
            hash TEXT PRIMARY KEY,              -- sha256(gvoice|text)
            voice TEXT,
            text TEXT,
            audio BLOB,
            created REAL
        );
        CREATE TABLE IF NOT EXISTS notes(       -- «📁💬 Записи агентов»: файлы из write_file
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            agent_id INTEGER,                   -- NULL = запись наблюдателя ( whispers )
            agent_name TEXT,
            turn INTEGER,
            filename TEXT,                      -- notes_m.txt, plan.txt и т.п.
            content TEXT,
            ts REAL,
            read_flag INTEGER DEFAULT 0         -- 0 = непрочитанная (бейдж), 1 = прочитана
        );
        """)
        # мягкая миграция старых баз: добавляем недостающие колонки
        def cols(table):
            return {r["name"] for r in c.execute(f"PRAGMA table_info({table})")}
        feed_cols = cols("feed")
        if "to_agent_id" not in feed_cols:
            c.execute("ALTER TABLE feed ADD COLUMN to_agent_id INTEGER")
        if "to_agent_name" not in feed_cols:
            c.execute("ALTER TABLE feed ADD COLUMN to_agent_name TEXT")
        if "voice" not in cols("agents"):
            c.execute("ALTER TABLE agents ADD COLUMN voice TEXT DEFAULT ''")


# ---------- мир ----------
def world_get(key, default=None):
    with _lock, _conn() as c:
        r = c.execute("SELECT value FROM world WHERE key=?", (key,)).fetchone()
        return json.loads(r["value"]) if r else default


def world_set(key, value):
    with _lock, _conn() as c:
        c.execute("INSERT OR REPLACE INTO world(key,value) VALUES(?,?)",
                  (key, json.dumps(value, ensure_ascii=False)))


def setting_get(key, default=None):
    with _lock, _conn() as c:
        r = c.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        return json.loads(r["value"]) if r else default


def setting_set(key, value):
    with _lock, _conn() as c:
        c.execute("INSERT OR REPLACE INTO settings(key,value) VALUES(?,?)",
                  (key, json.dumps(value, ensure_ascii=False)))


# ---------- агенты ----------
def agents_all():
    with _lock, _conn() as c:
        return [dict(r) for r in c.execute("SELECT * FROM agents ORDER BY id")]


def agent_get(aid):
    with _lock, _conn() as c:
        r = c.execute("SELECT * FROM agents WHERE id=?", (aid,)).fetchone()
        return dict(r) if r else None


AGENT_COLORS = ["#FFB020", "#22D3EE", "#A78BFA", "#22C55E", "#F472B6", "#60A5FA"]


def next_color():
    """Свой цвет каждому агенту по порядку (для кольца аватара и кромки мысли)."""
    with _lock, _conn() as c:
        n = c.execute("SELECT COUNT(*) AS n FROM agents").fetchone()["n"]
    return AGENT_COLORS[int(n) % len(AGENT_COLORS)]


def agent_add(name, gender, avatar, personality, goal, model_id, charge, moves, voice="", color=""):
    color = color or next_color()
    with _lock, _conn() as c:
        cur = c.execute(
            "INSERT INTO agents(name,gender,avatar,personality,goal,model_id,charge,status,mood,moves_left,voice,color)"
            " VALUES(?,?,?,?,?,?,?,'online','любопытство',?,?,?)",
            (name, gender, avatar, personality, goal, model_id, charge, moves, voice, color))
        return cur.lastrowid


def agent_update(aid, fields):
    allowed = {"name", "gender", "avatar", "personality", "goal", "model_id",
               "charge", "status", "mood", "moves_left", "voice", "color"}
    keys = [k for k in fields if k in allowed]
    if not keys:
        return
    sets = ", ".join(f"{k}=?" for k in keys)
    vals = [fields[k] for k in keys] + [aid]
    with _lock, _conn() as c:
        c.execute(f"UPDATE agents SET {sets} WHERE id=?", vals)


def agent_delete(aid):
    with _lock, _conn() as c:
        c.execute("DELETE FROM agents WHERE id=?", (aid,))


# ---------- лента ----------
def feed_add(turn, kind, agent_id, agent_name, text, to_agent_id=None, to_agent_name=None):
    import time
    with _lock, _conn() as c:
        c.execute("INSERT INTO feed(turn,kind,agent_id,agent_name,text,to_agent_id,to_agent_name,ts)"
                  " VALUES(?,?,?,?,?,?,?,?)",
                  (turn, kind, agent_id, agent_name, text, to_agent_id, to_agent_name, time.time()))


def feed_since(after_id, limit=500):
    with _lock, _conn() as c:
        rows = c.execute("SELECT * FROM feed WHERE id>? ORDER BY id LIMIT ?",
                         (after_id, limit)).fetchall()
        return [dict(r) for r in rows]


def feed_clear():
    with _lock, _conn() as c:
        c.execute("DELETE FROM feed")


# ---------- записи агентов (write_file / whispers наблюдателя) ----------
def note_add(agent_id, agent_name, turn, filename, content):
    with _lock, _conn() as c:
        c.execute("INSERT INTO notes(agent_id,agent_name,turn,filename,content,ts,read_flag)"
                  " VALUES(?,?,?,?,?,?,0)",
                  (agent_id, agent_name, turn, filename, content, time_now()))


def notes_all(limit=500):
    with _lock, _conn() as c:
        rows = c.execute("SELECT * FROM notes ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        return [dict(r) for r in rows]


def notes_unread_count():
    with _lock, _conn() as c:
        r = c.execute("SELECT COUNT(*) AS n FROM notes WHERE read_flag=0").fetchone()
        return int(r["n"]) if r else 0


def notes_mark_read():
    with _lock, _conn() as c:
        c.execute("UPDATE notes SET read_flag=1 WHERE read_flag=0")


def notes_clear():
    with _lock, _conn() as c:
        c.execute("DELETE FROM notes")


def time_now():
    import time
    return time.time()


# ---------- кэш озвучки (SQLite) ----------
def tts_get(h):
    with _lock, _conn() as c:
        r = c.execute("SELECT audio FROM tts_cache WHERE hash=?", (h,)).fetchone()
        return bytes(r["audio"]) if r else None


def tts_put(h, voice, text, audio):
    import time
    with _lock, _conn() as c:
        c.execute("INSERT OR REPLACE INTO tts_cache(hash,voice,text,audio,created) VALUES(?,?,?,?,?)",
                  (h, voice, text, audio, time.time()))

# -*- coding: utf-8 -*-
"""КОВЧЕГ v4.0 — запертые файлы сценариев (locked_files).

Файл из sandbox можно запереть паролем: агенты видят 🔒 и должны подобрать
код (например, подсказка лежит в другом файле). Правила:
  * 1 попытка на файл за ход;
  * каждая попытка стоит агенту 0.1 заряда;
  * hint_file — файл-подсказка, показывается в описании замка;
  * успешная разблокировка меняет 🔒 на 🔓 и открывает содержимое всем.
Состояние хранится в world-таблице SQLite (ключ "locked_files").
"""
import json
import os
import re

import db
import sandbox_fs

WKEY = "locked_files"


def _load():
    raw = db.world_get(WKEY, {}) or {}
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except Exception:
            raw = {}
    return raw


def _save(d):
    db.world_set(WKEY, d)


def lock(name, code, hint="", hint_file=""):
    """Запереть файл sandbox/name паролем `code` (строка)."""
    d = _load()
    d[name] = {"code": str(code), "hint": str(hint or ""),
               "hint_file": str(hint_file or ""), "unlocked": False}
    _save(d)


def status_map():
    """{файл: {locked, unlocked, hint, hint_file}} для UI/API."""
    out = {}
    for name, info in _load().items():
        out[name] = {"locked": True, "unlocked": bool(info.get("unlocked")),
                     "hint": info.get("hint", ""), "hint_file": info.get("hint_file", "")}
    return out


def is_locked(name):
    info = _load().get(name)
    return bool(info) and not info.get("unlocked")


def locked_names():
    return [n for n, i in _load().items() if not i.get("unlocked")]


def decorate_read(name, content):
    """Если файл заперт — вместо содержимого возвращаем замок + подсказку."""
    info = _load().get(name)
    if not info or info.get("unlocked"):
        return content
    hint = f" Подсказка: {info['hint']}" if info.get("hint") else ""
    hf = f" Возможно, код в файле «{info['hint_file']}»." if info.get("hint_file") else ""
    return (f"🔒 Файл '{name}' ЗАПЕРТ паролем. Содержимое скрыто.{hint}{hf} "
            f"Используй unlock_file, чтобы попробовать код.")


def observer_unlock(name, code):
    """v3.2: ручная разблокировка наблюдателем (кнопка 🔒 во вкладке «Файлы»).
    Без цены заряда; возвращает (ok, сообщение)."""
    import engine
    name = str(name or "").strip().replace("\\", "/").lstrip("/")
    d = _load()
    info = d.get(name)
    if not info:
        return False, f"файл «{name}» не защищён"
    if info.get("unlocked"):
        return True, f"файл «{name}» уже разблокирован (🔓)"
    if str(code).strip() == str(info.get("code")).strip():
        d[name]["unlocked"] = True
        _save(d)
        engine.event(f"🔓 Наблюдатель вручную снял замок с файла «{name}».")
        return True, f"код верный, «{name}» разблокирован 🔓"
    return False, "неверный код"


def try_unlock(agent, name, code):
    """Попытка снять замок. Возвращает текст результата для агента/ленты.

    1 попытка на файл за ход; стоит 0.1 заряда; при успехе 🔒→🔓.
    """
    import engine
    name = str(name or "").strip().replace("\\", "/").lstrip("/")
    d = _load()
    info = d.get(name)
    if not info:
        return f"Файл '{name}' не защищён паролем."
    if info.get("unlocked"):
        return f"Файл '{name}' уже разблокирован (🔓)."
    turn = int(db.world_get("turn", 0) or 0)
    attempts = d.setdefault("_attempts", {})
    key = f"{name}@{turn}"
    if attempts.get(key):
        return "На этот файл в этом ходу уже была попытка — попробуй в следующем ходу."
    attempts[key] = True
    # почистить старые отметки, чтобы таблица не росла
    for k in [k for k in attempts if k.endswith(tuple(f"@{t}" for t in range(max(0, turn - 3), turn)))]:
        pass
    d["_attempts"] = {k: v for k, v in attempts.items() if int(k.split("@")[-1]) >= turn - 2}
    # цена попытки — 0.1 заряда
    a = db.agents_all_dict().get(agent["id"], agent) if hasattr(db, "agents_all_dict") else agent
    charge = max(0.0, round(float(a.get("charge", 0)) - 0.1, 1))
    db.agent_update(agent["id"], {"charge": charge})
    if str(code).strip() == str(info.get("code")).strip():
        d[name]["unlocked"] = True
        _save(d)
        engine.event(f"🔓 {agent['name']} подобрал(а) код к '{name}'! Замок снят.")
        try:
            with open(sandbox_fs._safe_path(name), encoding="utf-8", errors="replace") as f:
                body = f.read()[:2000]
        except Exception:
            body = ""
        return f"🔓 Код верный! Содержимое '{name}':\n{body}"
    _save(d)
    engine.event(f"🔒 {agent['name']} неудачно попробовал код к '{name}' (−0.1 заряда).")
    return f"🔒 Неверный код. −0.1 заряда. Осталось: {charge}."

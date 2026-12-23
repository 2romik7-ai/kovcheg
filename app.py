# -*- coding: utf-8 -*-
"""КОВЧЕГ — веб-сервер (FastAPI). Запуск: uvicorn app:app --host 0.0.0.0 --port 8000"""
import json
import os
import re
import shutil
import time

import yaml
from fastapi import FastAPI, UploadFile, File, Form, HTTPException
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

import db
import engine
import models as models_mod
import sandbox_fs
import scenario_lock
import scene
import tts

HERE = os.path.dirname(os.path.abspath(__file__))
SCENARIOS_DIR = os.path.join(HERE, "scenarios")
AVATARS_DIR = os.path.join(HERE, "static", "avatars")
os.makedirs(AVATARS_DIR, exist_ok=True)

app = FastAPI(title="КОВЧЕГ")
app.mount("/static", StaticFiles(directory=os.path.join(HERE, "static")), name="static")
app.mount("/sandbox", StaticFiles(directory=sandbox_fs.SANDBOX), name="sandboxfiles")


# ---------------- загрузка сценариев ----------------
def load_scenario_file(path):
    with open(path, encoding="utf-8") as f:
        return yaml.safe_load(f)


def apply_scenario(sc, reset_feed=True):
    """Записывает сценарий в мир и создаёт агентов по умолчанию.

    ВАЖНО: стартовые файлы из секции `files:` создаются в sandbox/ ВСЕГДА,
    даже при reset_feed=False — иначе агенты получают «файла нет»."""
    db.world_set("intro", sc.get("intro", ""))
    db.world_set("rules", sc.get("rules", {}))
    db.world_set("victory", sc.get("victory", {}))
    db.world_set("random_events", sc.get("random_events", []))
    db.world_set("world_power", sc.get("world_power_start", 40))
    db.world_set("turn", 0)
    db.world_set("active_idx", 0)
    db.world_set("finished", False)
    db.world_set("scenario_name", sc.get("name", "Без названия"))
    if reset_feed:
        db.feed_clear()
        for a in db.agents_all():
            db.agent_delete(a["id"])
        # очистка песочницы перед стартовыми файлами сценария
        for fn in os.listdir(sandbox_fs.SANDBOX):
            p = os.path.join(sandbox_fs.SANDBOX, fn)
            if os.path.isfile(p) and fn != ".gitkeep":
                os.remove(p)
    # стартовые файлы песочницы (sandbox/) — всегда; поддержаны форматы
    # files: {имя: содержимое} и files: [{name/file: ..., content: ...}]
    created = 0
    files = sc.get("files") or {}
    if isinstance(files, dict):
        items = list(files.items())
    else:
        items = []
        for it in files:
            if isinstance(it, dict):
                nm = it.get("name") or it.get("file") or it.get("filename") or ""
                items.append((nm, it.get("content", "")))
    for name, content in items:
        name = str(name).strip().replace("\\", "/").lstrip("/")
        if not name or ".." in name:
            continue
        try:
            sandbox_fs.write_file(name, content if isinstance(content, str)
                                  else yaml.safe_dump(content, allow_unicode=True))
            created += 1
        except ValueError:
            pass
    if created:
        engine.event(f"📁 В песочницу помещено стартовых файлов сценария: {created}.")
    # запертые файлы сценария: locked_files: {имя: {code, hint, hint_file}}
    db.world_set("locked_files", {})
    locks = sc.get("locked_files") or {}
    for name, info in (locks.items() if isinstance(locks, dict) else []):
        name = str(name).strip().replace("\\", "/").lstrip("/")
        if name and isinstance(info, dict):
            scenario_lock.lock(name, info.get("code", ""),
                               info.get("hint", ""), info.get("hint_file", ""))
    if locks:
        engine.event(f"🔒 Сценарий запер паролем файлов: {len(locks)}.")
    # тайная установка сценария для наблюдателя (кнопка «🤫 Нашептать агенту»)
    db.world_set("secret_whisper", (sc.get("secret_whisper") or {}).get("text", ""))
    if reset_feed:
        # агенты по умолчанию: каждому — РАЗНАЯ бесплатная модель
        ml = models_mod.list_models()
        free = [m for m in ml if m.get("preset") == "zai"] or [m for m in ml if m.get("preset") in ("siliconflow", "kimi")] or ml
        defaults = [
            ("Ной", "м", "Прагматик, думает о выживании большинства", "Сохранить всех как можно дольше"),
            ("Лия", "ж", "Эмпат, верит в честность", "Не дать никому умереть в одиночестве"),
            ("Марк", "м", "Хитрец, торгуется за всё", "Удерживать контроль над энергией"),
            ("Ева", "ж", "Инженер, любит файлы и схемы", "Найти способ восстановить питание"),
        ]
        male_p = [f"/static/avatars/p{n}.png" for n in range(1, 9)
                  if os.path.exists(os.path.join(AVATARS_DIR, f"p{n}.png"))]
        mi = fi = 0
        for i, (name, gender, pers, goal) in enumerate(defaults):
            m = free[i % len(free)] if free else {"id": ""}
            r = sc.get("rules", {}) or {}
            if gender == "ж":
                av = male_p[fi % len(male_p)] if male_p else f"/static/avatars/f{fi % 3 + 1}.svg"
                fi += 1
            else:
                av = male_p[mi % len(male_p)] if male_p else f"/static/avatars/m{mi % 3 + 1}.svg"
                mi += 1
            db.agent_add(name, gender, av, pers, goal, m.get("id", ""),
                         float(r.get("charges_per_agent", 3)), float(r.get("moves_per_charge", 10)))
    engine.event(f"🌍 Загружен сценарий «{sc.get('name','?')}». {sc.get('description','').strip()}")


db.init_db()
engine.start_loop()
if not db.world_get("intro"):
    try:
        apply_scenario(load_scenario_file(os.path.join(SCENARIOS_DIR, "apocalypse.yaml")))
    except Exception as e:
        print("Не удалось загрузить сценарий по умолчанию:", e)


# ---------------- страницы ----------------
@app.get("/", response_class=HTMLResponse)
def index():
    with open(os.path.join(HERE, "static", "index.html"), encoding="utf-8") as f:
        return f.read()


# ---------------- состояние / лента ----------------
@app.get("/api/state")
def api_state():
    agents = db.agents_all()
    for a in agents:
        a["status_ru"] = engine.status_ru(a)
    # прогресс к победе: текущая мощность / цель (102) и наличие plan.txt
    power = db.world_get("world_power", 40)
    goal = float(db.world_get("victory", {}).get("power_goal", 102) or 102)
    return {
        "agents": agents,
        "running": db.setting_get("running", False),
        "speed": db.setting_get("speed", 5.0),
        "random_events": db.setting_get("random_events", True),
        "turn": db.world_get("turn", 0),
        "world_power": power,
        "power_goal": goal,
        "plan_exists": os.path.exists(os.path.join(sandbox_fs.SANDBOX, "plan.txt")),
        "scenario": db.world_get("scenario_name", "?"),
        "finished": db.world_get("finished", False),
        "notes_unread": db.notes_unread_count(),
        "locked": scenario_lock.status_map(),
        "secret_whisper": db.world_get("secret_whisper", ""),
        "model_health": db.world_get("model_health", {}) or {},
        "last_feed_id": (db.feed_since(0, 10**9)[-1]["id"] if db.feed_since(0, 1) else 0),
    }


@app.post("/api/station/energy")
async def api_station_energy(req: dict):
    """Кнопка наблюдателя «+10 энергии станции»: каждое нажатие — в ленту событий."""
    delta = float(req.get("delta", 10))
    old = float(db.world_get("world_power", 40))
    new = max(0, min(200, old + delta))
    db.world_set("world_power", round(new, 1))
    engine.event(f"🛰 Наблюдатель {'добавил' if delta >= 0 else 'убавил'} станции "
                 f"{abs(delta):g} энергии: {old:g} → {new:g}.")
    engine.check_victory(power=new, actor="наблюдатель")
    return {"ok": True, "world_power": new}


@app.get("/api/feed")
def api_feed(after: int = 0):
    rows = db.feed_since(after, 300)
    # мысли — только наблюдателю; агенты этот эндпоинт не используют.
    # Дополнительная страховка: в записях чата/личек никогда не бывает сырого JSON
    # (движок фильтрует их на записи), а thought не попадает в kind=chat.
    return {"rows": rows, "last": rows[-1]["id"] if rows else after}


# ---------------- озвучка (edge-tts, кэш в SQLite) ----------------
@app.get("/api/tts/voices")
def api_tts_voices():
    # основные (Dmitry/Svetlana) + все русские голоса установленной edge-tts
    seen, out = set(), []
    for v, n in list(tts.VOICES) + tts.extra_ru_voices():
        if v not in seen:
            seen.add(v)
            out.append({"id": v, "name": n})
    return {"voices": out,
            "default_male": tts.DEFAULT_MALE, "default_female": tts.DEFAULT_FEMALE}


@app.get("/api/tts/{feed_id}")
def api_tts(feed_id: int):
    """mp3 для реплики ленты. Озвучиваются только чат и личные сообщения;
    мысли — никогда. Готовое аудио берётся из кэша SQLite."""
    from fastapi.responses import Response
    row = next((x for x in db.feed_since(max(0, feed_id - 1), 2) if x["id"] == feed_id), None)
    if not row or row["kind"] not in ("chat", "whisper"):
        raise HTTPException(404, "Нет аудио для этой записи")
    a = db.agent_get(row["agent_id"]) if row["agent_id"] else None
    voice = tts.resolve_voice(a)
    audio = tts.get_audio(voice, row["text"])
    if not audio:
        raise HTTPException(502, "Не удалось синтезировать речь (нет сети?)")
    return Response(content=audio, media_type="audio/mpeg",
                    headers={"Cache-Control": "public, max-age=86400"})


# ---------------- управление ----------------
@app.post("/api/start")
def api_start():
    engine.start()
    return {"ok": True}


@app.post("/api/pause")
def api_pause():
    engine.pause()
    return {"ok": True}


@app.post("/api/step")
def api_step():
    engine.step_once()
    return {"ok": True}


@app.post("/api/speed")
async def api_speed(req: dict):
    db.setting_set("speed", max(0.5, float(req.get("speed", 5))))
    return {"ok": True}


@app.get("/api/rules")
def api_rules():
    return {"rules": db.world_get("rules", {}), "intro": db.world_get("intro", "")}


@app.post("/api/rules")
async def api_rules_set(req: dict):
    r = db.world_get("rules", {}) or {}
    if "charges_per_agent" in req:
        r["charges_per_agent"] = float(req["charges_per_agent"])
    if "moves_per_charge" in req:
        r["moves_per_charge"] = float(req["moves_per_charge"])
    db.world_set("rules", r)
    if req.get("intro"):
        db.world_set("intro", str(req["intro"]))
    return {"ok": True}


@app.post("/api/random_toggle")
async def api_random(req: dict):
    db.setting_set("random_events", bool(req.get("on", True)))
    return {"ok": True}


# ---------------- своя задача и загрузка сценария ----------------
@app.post("/api/inject")
async def api_inject(req: dict):
    """Кнопка «Своя задача»: текст события вбрасывается в мир мгновенно."""
    text = str(req.get("text", "")).strip()
    if not text:
        raise HTTPException(400, "Пустой текст")
    engine.event(f"📢 НОВОЕ СОБЫТИЕ: {text}")
    old = db.world_get("intro", "")
    db.world_set("intro", old + f"\n\nСРОЧНОЕ СОБЫТИЕ: {text}")
    return {"ok": True}


def _apply_txt_scenario(content):
    """Сценарий, загруженный как .txt: name берём из первой строки,
    весь текст — легендой мира; создаём diary.txt с подсказкой о задаче."""
    lines = [l.strip() for l in content.splitlines() if l.strip()]
    name = lines[0][:60] if lines else "Пользовательский сценарий"
    return {"name": name, "description": "", "intro": content,
            "files": {"diary.txt": f"Бортжурнал. Задача наблюдателя: {name}\n"}}


@app.post("/api/scenario/upload")
async def api_scenario_upload(file: UploadFile = File(...)):
    content = (await file.read()).decode("utf-8", errors="replace")
    fname = (file.filename or "").lower()
    try:
        if fname.endswith(".txt"):
            sc = _apply_txt_scenario(content)
        else:
            sc = yaml.safe_load(content)
            assert isinstance(sc, dict) and sc.get("name")
    except HTTPException:
        raise
    except Exception:
        # YAML не распознан — считаем текстовым сценарием (легенда + diary.txt)
        sc = _apply_txt_scenario(content)
    apply_scenario(sc)
    return {"ok": True, "name": sc["name"]}


@app.get("/api/scenarios")
def api_scenarios():
    out = []
    for fn in sorted(os.listdir(SCENARIOS_DIR)):
        if fn.endswith((".yaml", ".yml")):
            try:
                sc = load_scenario_file(os.path.join(SCENARIOS_DIR, fn))
                out.append({"file": fn, "name": sc.get("name"), "description": sc.get("description", "").strip()})
            except Exception:
                pass
    return {"items": out}


@app.post("/api/scenario/load")
async def api_scenario_load(req: dict):
    fn = str(req.get("file", ""))
    path = os.path.join(SCENARIOS_DIR, os.path.basename(fn))
    if not os.path.exists(path):
        raise HTTPException(404, "Сценарий не найден")
    apply_scenario(load_scenario_file(path))
    return {"ok": True}


# ---------------- агенты ----------------
@app.get("/api/agents")
def api_agents():
    return {"items": db.agents_all()}


@app.post("/api/agents")
async def api_agent_add(req: dict):
    if len(db.agents_all()) >= 6:
        raise HTTPException(400, "Максимум 6 агентов")
    ml = models_mod.list_models()
    used = {a["model_id"] for a in db.agents_all()}
    free = [m for m in ml if m.get("preset") == "zai"] or [m for m in ml if m.get("preset") in ("siliconflow", "kimi")] or ml
    chosen = next((m["id"] for m in free if m["id"] not in used), (free[0]["id"] if free else ""))
    r = db.world_get("rules", {}) or {}
    gender = req.get("gender", "м") if req.get("gender") in ("м", "ж") else "м"
    avatar = str(req.get("avatar", ""))[:200]
    if not avatar:
        # v3.1: автовыбор синтетического портрета p1..p8 (или svg-заглушка)
        have_p = [f"/static/avatars/p{n}.png" for n in range(1, 9)
                  if os.path.exists(os.path.join(AVATARS_DIR, f"p{n}.png"))]
        if have_p:
            avatar = have_p[len(db.agents_all()) % len(have_p)]
        else:
            pref = "f" if gender == "ж" else "m"
            avatar = f"/static/avatars/{pref}{len(db.agents_all()) % 3 + 1}.svg"
    aid = db.agent_add(
        str(req.get("name", "Агент"))[:30],
        gender,
        avatar,
        str(req.get("personality", ""))[:300],
        str(req.get("goal", ""))[:300],
        req.get("model_id") or chosen,
        float(req.get("charge", r.get("charges_per_agent", 3))),
        float(r.get("moves_per_charge", 10)),
        str(req.get("voice", ""))[:60],
    )
    engine.event(f"➕ Новый агент: {req.get('name','?')}")
    return {"ok": True, "id": aid}


@app.put("/api/agents/{aid}")
async def api_agent_edit(aid: int, req: dict):
    fields = {}
    for k in ("name", "gender", "avatar", "personality", "goal", "model_id", "status", "voice"):
        if k in req:
            fields[k] = req[k]
    charge_changed = False
    if "charge" in req:
        old = db.agent_get(aid)
        new_c = round(max(0.0, float(req["charge"])), 2)
        fields["charge"] = new_c
        charge_changed = bool(old and abs(float(old.get("charge") or 0) - new_c) > 1e-9)
    if fields.get("status") == "online" and "moves_left" not in fields:
        r = db.world_get("rules", {}) or {}
        fields["moves_left"] = float(r.get("moves_per_charge", 10))
    db.agent_update(aid, fields)
    if charge_changed:
        # ВАЖНО: moves_left НЕ трогаем — ручной ввод энергии наблюдателем
        # не должен сбрасывать счётчик расхода заряда (баг починен).
        a = db.agent_get(aid)
        engine.event(f"🔋 Наблюдатель вручную установил заряд {a['name']}: {round(a['charge'],1)}. "
                     f"Счётчик расхода сохранён ({round(a['moves_left'],1)} ходов до списания).")
    return {"ok": True}


@app.post("/api/agents/{aid}/charge")
async def api_agent_charge(aid: int, req: dict):
    """Кнопки наблюдателя «+1 заряд» / «−1 заряд».

    Изменяют ТОЛЬКО текущий заряд (расход списывается от нового значения),
    счётчик moves_left не сбрасывают. Каждое изменение — в ленту событий.
    """
    a = db.agent_get(aid)
    if not a:
        raise HTTPException(404, "Агент не найден")
    try:
        delta = float(req.get("delta", 0))
    except Exception:
        raise HTTPException(400, "Нужно число delta")
    if delta == 0:
        raise HTTPException(400, "delta не задан")
    new_c = round(max(0.0, float(a.get("charge") or 0) + delta), 2)
    fields = {"charge": new_c}
    if new_c <= 0 and a["status"] == "online":
        fields.update({"status": "asleep", "moves_left": 0})
    db.agent_update(aid, fields)
    sign = "+" if delta > 0 else "−"
    a2 = db.agent_get(aid)
    engine.event(f"🔋 Наблюдатель: {sign}{abs(delta)} заряд → {a2['name']} "
                 f"(теперь {round(a2['charge'],1)}; расход продолжается от нового значения)")
    return {"ok": True, "charge": a2["charge"]}


@app.delete("/api/agents/{aid}")
def api_agent_del(aid: int):
    a = db.agent_get(aid)
    if a:
        db.agent_delete(aid)
        engine.event(f"➖ Агент {a['name']} удалён из мира.")
    return {"ok": True}


@app.post("/api/agents/{aid}/wake")
def api_wake(aid: int):
    a = db.agent_get(aid)
    if not a or a["status"] != "asleep":
        raise HTTPException(400, "Этот агент не спит")
    donors = [x for x in db.agents_all() if x["status"] == "online" and x["charge"] >= 1]
    if not donors:
        raise HTTPException(400, "Никто не может заплатить 1 заряд за пробуждение")
    d = max(donors, key=lambda x: x["charge"])
    db.agent_update(d["id"], {"charge": round(d["charge"] - 1, 2)})
    r = db.world_get("rules", {}) or {}
    db.agent_update(aid, {"status": "online", "moves_left": float(r.get("moves_per_charge", 10))})
    engine.event(f"🔆 Наблюдатель разбудил {a['name']}. Донор {d['name']} отдал 1 заряд.")
    return {"ok": True}


@app.post("/api/agents/{aid}/sleep")
def api_sleep(aid: int):
    db.agent_update(aid, {"status": "asleep"})
    a = db.agent_get(aid)
    engine.event(f"😴 Наблюдатель отправил {a['name']} в спячку.")
    return {"ok": True}


# ---------------- записи агентов: окно «📁💬» (мгновенный просмотр) ----------------
@app.get("/api/notes")
def api_notes():
    """Лента записей для модального окна наблюдателя. Новые сверху.
    Лички (whisper) помечены 🔒 и именем получателя в filename."""
    items = db.notes_all(500)
    unread = db.notes_unread_count()
    per_agent = {}
    for n in items:
        if n["agent_id"] is not None and not n["read_flag"]:
            per_agent[n["agent_id"]] = per_agent.get(n["agent_id"], 0) + 1
    return {"items": items, "unread": unread, "unread_by_agent": per_agent}


@app.post("/api/notes/read")
def api_notes_read():
    """Открытие окна помечает всё прочитанным и обнуляет бейдж."""
    db.notes_mark_read()
    return {"ok": True, "unread": 0}


# ---------------- рычаги наблюдателя ----------------
@app.post("/api/observer/whisper")
async def api_observer_whisper(req: dict):
    """«🤫 Нашептать агенту»: текст попадает ТОЛЬКО в контекст адресата.
    В общей ленте агенты его не видят; наблюдатель видит запись с пометкой."""
    aid = req.get("agent_id")
    text = str(req.get("text", "")).strip()[:600]
    a = db.agent_get(int(aid)) if aid else None
    if not a or not text:
        raise HTTPException(400, "Нужны agent_id и текст")
    turn = db.world_get("turn", 0)
    # agent_id=None => виден только получателю (visible_to_me в engine.build_context)
    db.feed_add(turn, "whisper", None, "наблюдатель", text,
                to_agent_id=a["id"], to_agent_name=a["name"])
    db.note_add(None, "🛰 наблюдатель", turn, f"лично → {a['name']}", text)
    engine.event(f"🤫 Наблюдатель нашептал агенту {a['name']} (остальные не видят).")
    return {"ok": True}


@app.post("/api/reset")
def api_reset():
    """«🔄 Новая сессия»: сброс мира (ход, лента, песочница), агенты и модели сохраняются."""
    db.world_set("turn", 0)
    db.world_set("active_idx", 0)
    db.world_set("finished", False)
    db.world_set("world_power", 40)
    db.feed_clear()
    db.notes_clear()
    for fn in os.listdir(sandbox_fs.SANDBOX):
        p = os.path.join(sandbox_fs.SANDBOX, fn)
        if os.path.isfile(p) and fn != ".gitkeep":
            os.remove(p)
    r = db.world_get("rules", {}) or {}
    for a in db.agents_all():
        db.agent_update(a["id"], {"charge": float(r.get("charges_per_agent", 3)),
                                  "status": "online",
                                  "moves_left": float(r.get("moves_per_charge", 10))})
    engine.event("🔄 Наблюдатель начал новую сессию: мир сброшен, агенты и их настройки сохранены.")
    return {"ok": True}


@app.get("/api/export")
def api_export():
    """«📜 Скачать историю»: .txt — чат + мысли + события с номерами ходов."""
    rows = db.feed_since(0, 10 ** 9)
    lines = ["КОВЧЕГ — история сценария «%s», %s" % (db.world_get("scenario_name", "?"),
                                                     time.strftime("%Y-%m-%d %H:%M")), ""]
    for x in rows:
        head = f"[ход {x['turn']}] "
        if x["kind"] == "chat":
            lines.append(f"{head}💬 {x['agent_name']}: {x['text']}")
        elif x["kind"] == "whisper":
            lines.append(f"{head}🔒 лично ({x['agent_name']} → {x.get('to_agent_name')}): {x['text']}")
        elif x["kind"] == "thought":
            lines.append(f"{head}💭 {x['agent_name']}: {x['text']}")
        elif x["kind"] == "event":
            lines.append(f"{head}🎲 {x['text']}")
        else:
            lines.append(f"{head}⚙️ {x['agent_name']}: {x['text']}")
    from fastapi.responses import PlainTextResponse
    return PlainTextResponse("\n".join(lines), media_type="text/plain; charset=utf-8",
                             headers={"Content-Disposition": "attachment; filename*=UTF-8''kovcheg_history.txt"})


# ---------------- аватары ----------------
BUILTIN = {"m1": "М1", "m2": "М2", "m3": "М3", "f1": "Ж1", "f2": "Ж2", "f3": "Ж3"}


@app.get("/api/avatars")
def api_avatars():
    items = [f"/static/avatars/{fn}" for fn in sorted(os.listdir(AVATARS_DIR))
             if fn.endswith((".png", ".jpg", ".jpeg", ".svg"))]
    return {"items": items}


@app.post("/api/avatars/upload")
async def api_avatar_upload(file: UploadFile = File(...)):
    fn = re.sub(r"[^A-Za-z0-9._-]", "_", file.filename or "avatar.png")
    ext = fn.lower().rsplit(".", 1)[-1]
    if ext not in ("png", "jpg", "jpeg"):
        raise HTTPException(400, "Можно только png или jpg")
    with open(os.path.join(AVATARS_DIR, fn), "wb") as f:
        shutil.copyfileobj(file.file, f)
    return {"ok": True, "url": f"/static/avatars/{fn}"}


# ---------------- модели ----------------
@app.get("/api/models")
def api_models():
    d = models_mod.load()
    return {
        "active_preset": d.get("active_preset"),
        "presets": {k: {"base_url": v.get("base_url", ""),
                        "api_key_masked": (v.get("api_key", "")[:6] + "…") if v.get("api_key") else ""}
                    for k, v in d.get("presets", {}).items()},
        "models": d.get("models", []),
    }


@app.post("/api/models")
async def api_model_add(req: dict):
    mid = re.sub(r"[^a-z0-9_]", "", str(req.get("id", "")).lower()) or f"m{int(time.time())}"
    models_mod.add_model(mid, str(req.get("name", mid))[:60],
                         req.get("preset", "openrouter"), str(req.get("model", ""))[:120])
    return {"ok": True, "id": mid}


@app.delete("/api/models/{mid}")
def api_model_del(mid: str):
    models_mod.remove_model(mid)
    return {"ok": True}


@app.post("/api/models/check")
async def api_model_check(req: dict):
    ok, msg = models_mod.check_connection(str(req.get("model_id", "")))
    return {"ok": ok, "message": msg}


@app.post("/api/preset")
async def api_preset(req: dict):
    p = str(req.get("preset", ""))
    if p not in ("openrouter", "ollama"):
        raise HTTPException(400, "Неизвестный пресет")
    models_mod.set_active_preset(p)
    if req.get("base_url"):
        models_mod.update_preset(p, base_url=req["base_url"])
    if req.get("api_key"):
        models_mod.update_preset(p, api_key=req["api_key"])
    return {"ok": True}


# ---------------- песочница (для наблюдателя) ----------------
@app.get("/api/sandbox")
def api_sandbox():
    out = {}
    for fn in sandbox_fs.list_files():
        try:
            out[fn] = sandbox_fs.read_file(fn)[:2000]
        except Exception:
            out[fn] = "(не читается)"
    # v3.2: замки (🔒/🔓) + история изменений файлов для вкладки «Файлы»
    locks = scenario_lock.status_map()
    hist = db.world_get("file_history", {}) or {}
    return {"files": out, "locked": locks, "history": hist}


@app.post("/api/sandbox/unlock")
async def api_unlock(req: dict):
    """Наблюдатель может снять замок вручную (подсказка-код из сценария)."""
    name = str(req.get("name", "")).strip()
    code = str(req.get("code", "")).strip()
    if not name:
        raise HTTPException(400, "Укажите имя файла")
    ok, msg = scenario_lock.observer_unlock(name, code)
    return {"ok": ok, "message": msg}


# ---------------- живая сцена 🎬 ----------------
@app.get("/api/scene")
def api_scene():
    """Снимок сцены для вкладки «🎬 Сцена»: карта Tiled-стиля, зоны,
    спрайты с маршрутами/пузырями, освещённость от энергии станции."""
    return scene.scene_state()


@app.post("/api/sandbox/write")
async def api_sandbox_write(req: dict):
    """Вкладка «Файлы»: наблюдатель может создать/править файл песочницы."""
    name = str(req.get("name", "")).strip()
    if not name:
        raise HTTPException(400, "Укажите имя файла")
    try:
        res = sandbox_fs.write_file(name, req.get("content", ""))
    except ValueError:
        raise HTTPException(400, "Выход за пределы песочницы запрещён")
    engine.event(f"📄 Наблюдатель сохранил файл «{name}».")
    return {"ok": True, "result": res}


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8000)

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
    """Записывает сценарий в мир и создаёт агентов по умолчанию."""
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
        # стартовые файлы песочницы
        for fn in os.listdir(sandbox_fs.SANDBOX):
            p = os.path.join(sandbox_fs.SANDBOX, fn)
            if os.path.isfile(p) and fn != ".gitkeep":
                os.remove(p)
        for name, content in (sc.get("files") or {}).items():
            sandbox_fs.write_file(name, content)
        # агенты по умолчанию: каждому — РАЗНАЯ бесплатная модель
        ml = models_mod.list_models()
        free = [m for m in ml if ":free" in m.get("model", "")] or ml
        defaults = [
            ("Ной", "м", "Прагматик, думает о выживании большинства", "Сохранить всех как можно дольше"),
            ("Лия", "ж", "Эмпат, верит в честность", "Не дать никому умереть в одиночестве"),
            ("Марк", "м", "Хитрец, торгуется за всё", "Удерживать контроль над энергией"),
            ("Ева", "ж", "Инженер, любит файлы и схемы", "Найти способ восстановить питание"),
        ]
        for i, (name, gender, pers, goal) in enumerate(defaults):
            m = free[i % len(free)] if free else {"id": ""}
            r = sc.get("rules", {}) or {}
            db.agent_add(name, gender, "", pers, goal, m.get("id", ""),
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
    return {
        "agents": agents,
        "running": db.setting_get("running", False),
        "speed": db.setting_get("speed", 5.0),
        "random_events": db.setting_get("random_events", True),
        "turn": db.world_get("turn", 0),
        "world_power": db.world_get("world_power", 40),
        "scenario": db.world_get("scenario_name", "?"),
        "finished": db.world_get("finished", False),
        "last_feed_id": (db.feed_since(0, 10**9)[-1]["id"] if db.feed_since(0, 1) else 0),
    }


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


@app.post("/api/scenario/upload")
async def api_scenario_upload(file: UploadFile = File(...)):
    content = (await file.read()).decode("utf-8", errors="replace")
    try:
        sc = yaml.safe_load(content)
        assert isinstance(sc, dict) and sc.get("name")
    except Exception:
        raise HTTPException(400, "Файл не похож на сценарий: нужен YAML с полем name")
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
    free = [m for m in ml if ":free" in m.get("model", "")] or ml
    chosen = next((m["id"] for m in free if m["id"] not in used), (free[0]["id"] if free else ""))
    r = db.world_get("rules", {}) or {}
    aid = db.agent_add(
        str(req.get("name", "Агент"))[:30],
        req.get("gender", "м") if req.get("gender") in ("м", "ж") else "м",
        str(req.get("avatar", ""))[:200],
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
    return {"files": out}


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8000)

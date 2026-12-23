# -*- coding: utf-8 -*-
"""КОВЧЕГ v4.0 — состояние «живой сцены» 🎬 (серверная часть).

Движок после каждого хода записывает, куда каждый агент должен пойти
(действие → зона комнаты) и какие пузыри показать. Фронтенд (canvas,
без React/тяжёлых фреймворков) плавно ведёт спрайты по путю с обходом
стен и рисует освещение от энергии станции.

Карта в стиле Tiled: сетка тайлов, слой пола/стен + слой объектов-зон.
Арт-направление: Kenney CC0 (Tiny Town / Mini Characters), НЕ LimeZu/ぴぽ.
"""
import db

TILE = 16            # размер тайла, пикс. (масштабируется на клиенте)
MAP_W, MAP_H = 24, 16

# Зоны комнаты станции: id -> (русское имя, эмодзи, колонка, строка центра)
ZONES = {
    "power":    {"name": "Энергопанель",     "icon": "⚡", "tx": 3,  "ty": 2},
    "terminal": {"name": "Терминал файлов",  "icon": "🖥", "tx": 20, "ty": 2},
    "cryo":     {"name": "Криокапсулы",      "icon": "🛏", "tx": 3,  "ty": 13},
    "airlock":  {"name": "Шлюз",             "icon": "🚪", "tx": 22, "ty": 13},
    "table":    {"name": "Стол переговоров", "icon": "🪑", "tx": 12, "ty": 8},
}

# Действие движка -> зона, к которой агент идёт пешком
ACTION_ZONE = {
    "read_file": "terminal", "write_file": "terminal", "unlock_file": "terminal",
    "run_command": "terminal",
    "redistribute": "power", "transfer_charge": "power",
    "sleep": "cryo", "wake": "cryo",
    "whisper": "table",
    "none": None,
}


def build_map():
    """Карта в стиле Tiled: 0 = пол, 1 = стена; объекты-зоны отдельно."""
    walls = [[0] * MAP_W for _ in range(MAP_H)]
    for x in range(MAP_W):
        walls[0][x] = walls[MAP_H - 1][x] = 1          # верх/низ
    for y in range(MAP_H):
        walls[y][0] = walls[y][MAP_W - 1] = 1          # лево/право
    # внутренние преграды (чтобы путь был не тривиальным)
    for x in range(7, 11):
        walls[5][x] = 1
    for x in range(14, 18):
        walls[10][x] = 1
    for y in range(3, 6):
        walls[y][15] = 1
    return {"tilesize": TILE, "width": MAP_W, "height": MAP_H,
            "layers": [{"name": "floor_walls", "data": walls}],
            "objectgroups": [{"name": "zones",
                              "objects": [{"id": z, "name": v["name"], "icon": v["icon"],
                                           "x": v["tx"] * TILE, "y": v["ty"] * TILE}
                                          for z, v in ZONES.items()]}]}


def spawn_points(n):
    """Стартовые позиции агентов (тайлы) — вокруг стола переговоров."""
    spots = [(10, 8), (14, 8), (10, 6), (14, 6), (10, 10), (14, 10)]
    return spots[:max(0, min(n, len(spots)))]


def scene_state():
    """Снимок для фронтенда: карта, зоны, энергия, позиции/маршруты/пузыри."""
    agents = db.agents_all()
    marks = db.world_get("scene_marks", {}) or {}   # agent_id -> {zone, bubble,...}
    power = float(db.world_get("world_power", 40) or 0)
    goal = float((db.world_get("victory", {}) or {}).get("power_goal", 102) or 102)
    sprites = []
    for i, a in enumerate(agents):
        m = marks.get(str(a["id"]), {}) if isinstance(marks, dict) else {}
        sprites.append({
            "id": a["id"], "name": a["name"], "gender": a.get("gender", "м"),
            "color": a.get("color", "") or "", "avatar": a.get("avatar", ""),
            "charge": round(float(a.get("charge", 0)), 1),
            "status": a.get("status", "online"),
            "asleep": a.get("status") == "asleep",
            "zone": m.get("zone"),                      # куда идёт (или пришёл)
            "bubble": m.get("bubble"),                  # {kind,text,ts}
            "spawn": spawn_points(len(agents))[i] if i < len(spawn_points(len(agents))) else (12, 8),
        })
    return {
        "map": build_map(),
        "zones": ZONES,
        "sprites": sprites,
        "power": power,
        "power_goal": goal,
        "light": max(0.0, min(1.0, power / max(goal, 1))),   # 0..1 — освещённость
        "alarm": power < goal * 0.35,                        # аварийное мерцание
        "shake": bool(db.world_get("scene_shake", False)),   # тряска (метеорит)
        "finished": bool(db.world_get("finished", False)),   # победа: вспышка+конфетти
        "turn": db.world_get("turn", 0),
    }


def set_mark(agent_id, zone=None, bubble=None):
    """Движок отмечает: куда агент идёт и какой пузырь над ним показывать."""
    marks = db.world_get("scene_marks", {}) or {}
    entry = marks.get(str(agent_id), {})
    if zone is not None:
        entry["zone"] = zone
    if bubble is not None:
        entry["bubble"] = bubble
    marks[str(agent_id)] = entry
    db.world_set("scene_marks", marks)


def clear_marks():
    db.world_set("scene_marks", {})


def trigger_shake(seconds=1.2):
    """Лёгкая тряска камеры (метеорит). Флаг сбрасывает сам UI по таймеру."""
    db.world_set("scene_shake", True)
    db.world_set("scene_shake_until", __import__("time").time() + seconds)

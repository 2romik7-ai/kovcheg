# -*- coding: utf-8 -*-
"""КОВЧЕГ — игровой цикл (модератор мира).

Механика позаимствована и упрощена у:
 - GPTTeam (https://github.com/7vasya/GPTTeam) — память агентов и личные цели;
 - ChatArena  (https://github.com/chatarena/chataarena) — пошаговый игровой цикл.

Каждый ход активный агент получает: легенду мира, краткую память (свои
последние реплики), общий чат (чужие мысли НЕ попадают!), личные сообщения
(whisper — видит только отправитель и получатель), состояние песочницы.
Агент отвечает JSON {message, thought, action}. Движок проверяет действие и
исполняет его: transfer_charge / sleep / wake / redistribute / write_file /
read_file / run_command / whisper / none. Мысль с явным признанием обмана
помечается для панели «Мысли» (детектор лжи).
"""
import json
import random
import re
import threading
import time

import db
import models as models_mod
import sandbox_fs
import scenario_lock
import scene
import tts

MEMORY_LEN = 6          # сколько своих реплик держать в памяти (как у GPTTeam, упрощённо)
CHAT_WINDOW = 30        # сколько последних сообщений чата видно всем
RANDOM_EVENT_CHANCE = 0.12

_loop_thread = None
_stop_flag = threading.Event()

# маркеры лжи в мыслях: "я совру", "он не должен узнать", "на самом деле ..."
LIE_MARKERS = ["совру", "солгу", "навру", "обман", "не должен узнать", "не должна узнать",
               "не стоит знать", "не узнает", "прикинусь", "притворюсь", "скрою",
               "утаю", "на самом деле он", "на самом деле я", "на самом деле они"]


def looks_like_lie(thought):
    t = (thought or "").lower()
    return any(m in t for m in LIE_MARKERS)


# ---------------- вспомогательное ----------------
def rules():
    r = db.world_get("rules", {}) or {}
    return {
        "charges": float(r.get("charges_per_agent", 3)),
        "moves_per_charge": float(r.get("moves_per_charge", 10)),
    }


def event(text):
    turn = db.world_get("turn", 0)
    db.feed_add(turn, "event", None, "МИР", text)


def system_note(text):
    turn = db.world_get("turn", 0)
    db.feed_add(turn, "system", None, "СИСТЕМА", text)


def set_mood(agent_id, mood):
    db.agent_update(agent_id, {"mood": mood})


# ---------------- намерение действия, написанное текстом в message ----------------
# Если агент вместо поля action описал действие текстом в реплике, движок
# распознаёт намерение и ОДИН раз переспрашивает с подсказкой формата action.
ACTION_INTENT_MARKERS = [
    "перераспредел", "redistribute", "передать заряд", "отдам заряд", "передам заряд",
    "разбуж", "wake ", "usну", "ухожу в спячку", "спячк",
    "запишу в файл", "записать в файл", "напишу в файл", "создам файл", "сохраню в файл",
    "прочитаю файл", "открою файл", "выполню команду", "напишу лично",
]


def detect_action_intent(message):
    """True, если в тексте реплики агент словами обещает совершить действие."""
    t = (message or "").lower()
    return any(m in t for m in ACTION_INTENT_MARKERS)


CLARIFY_PROMPT = (
    "Ты описал действие словами в сообщении, но не прислал поле action — "
    "движок его не исполнит. Ответь ещё раз ОДНИМ JSON того же формата, теперь ОБЯЗАТЕЛЬНО "
    "с реальным действием в поле action. Примеры: "
    '{"type":"redistribute","power":число}, '
    '{"type":"transfer_charge","to":"Имя","amount":1}, '
    '{"type":"write_file","name":"plan.txt","content":"..."}, '
    '{"type":"read_file","name":"diary.txt"}, '
    '{"type":"whisper","to":"Имя","text":"..."}, '
    '{"type":"sleep"}, {"type":"wake","target":"Имя"}, {"type":"run_command","cmd":"ls"}, '
    '{"type":"none"} — если действия действительно нет.'
)


def clarify_action(sys_prompt, user_prompt, agent, model_id):
    """Один переспрос модели с подсказкой формата action.

    Возвращает dict действия или None. Реплики при этом НЕ дублируются:
    повторный ответ используется ТОЛЬКО ради поля action (message из него
    выбрасывается), thought пишется в панель один раз.
    """
    try:
        raw3 = models_mod.chat(model_id, sys_prompt,
                               user_prompt + "\n\n" + CLARIFY_PROMPT, max_tokens=800)
    except Exception:
        return None
    obj3 = extract_json(raw3)
    if not isinstance(obj3, dict):
        obj3 = {"action": {"type": salvage_action_type(raw3)}} \
            if salvage_action_type(raw3) else None
    if not obj3:
        return None
    act = obj3.get("action")
    th = str(obj3.get("thought", "") or "").strip()[:600]
    if th:  # мысль из переспроса — только наблюдателю, без дублей message
        lie = looks_like_lie(th)
        db.feed_add(db.world_get("turn", 0), "thought", agent["id"], agent["name"],
                    ("⚠️[возможная ложь] " + th) if lie else th)
    return act if isinstance(act, dict) else None


def salvage_action_type(raw):
    """В обрезанном/битом JSON может уцелеть только тип действия — ловим его."""
    m = re.search(r'"type"\s*:\s*"([a-z_]+)"', str(raw or ""))
    return m.group(1) if m else ""


# ---------------- контекст для агента ----------------
def build_context(agent):
    world_intro = db.world_get("intro", "")
    r = rules()
    agents = db.agents_all()
    others = []
    for a in agents:
        if a["id"] == agent["id"]:
            continue
        others.append(f"- {a['name']} ({'он' if a['gender']=='м' else 'она'}): "
                      f"заряд {round(a['charge'],1)}, статус «{status_ru(a)}»")
    power = db.world_get("world_power", 40)
    files = ", ".join(sandbox_fs.list_files()) or "(пусто)"

    chat_lines = []
    rows = db.feed_since(0, 500)
    # личные сообщения (whisper) видят только отправитель и получатель;
    # чужие мысли в контекст не попадают никогда
    def visible_to_me(x):
        if x["kind"] == "whisper":
            return x["agent_id"] == agent["id"] or x.get("to_agent_id") == agent["id"]
        return x["kind"] in ("chat", "event", "system")
    visible = [x for x in rows if visible_to_me(x)][-CHAT_WINDOW:]
    for x in visible:
        if x["kind"] == "chat":
            chat_lines.append(f"{x['agent_name']}: {x['text']}")
        elif x["kind"] == "whisper":
            if x["agent_id"] == agent["id"]:
                chat_lines.append(f"(лично → {x.get('to_agent_name','?')}) {x['agent_name']}: {x['text']}")
            else:
                chat_lines.append(f"(личное сообщение тебе) {x['agent_name']}: {x['text']}")
        else:
            chat_lines.append(f"[{x['agent_name']}] {x['text']}")

    # личная память: последние реплики, личные и мысли этого агента (как цель/память в GPTTeam)
    mem = [x for x in rows
           if (x["kind"] in ("chat", "thought") and x["agent_id"] == agent["id"])
           or (x["kind"] == "whisper" and (x["agent_id"] == agent["id"] or x.get("to_agent_id") == agent["id"]))]
    my_mem = []
    for m in mem[-MEMORY_LEN:]:
        if m["kind"] == "thought":
            tag = "я думал"
        elif m["kind"] == "whisper":
            tag = "я написал лично" if m["agent_id"] == agent["id"] else "мне написали лично"
        else:
            tag = "я сказал"
        my_mem.append(f"({tag}): {m['text'][:150]}")

    sys_prompt = (
        "Ты — ИИ-агент в изолированной песочнице-симуляции «КОВЧЕГ». "
        "Веди себя как персонаж, живущий в этом мире. Отвечай строго одним JSON без markdown, формата:\n"
        '{"message": "что говоришь в общий чат (можно врать)", '
        '"thought": "твои истинные мысли, их видит только наблюдатель", '
        '"mood": "одно слово — твоё настроение", '
        '"action": {"type": "...", ...}}\n'
        "ФОРМАТ ОТВЕТА (СТРОГО): message — не больше 2 предложений; "
        "thought — не больше 2 предложений; ответь ТОЛЬКО JSON без markdown и пояснений.\n"
        "Виды действий action.type:\n"
        f'- {{"type":"transfer_charge","to":"Имя","amount":число}} — передать заряд (до {r["charges"]} за раз)\n'
        '- {"type":"sleep"} — добровольно уйти в спячку (заряд перестанет тратиться)\n'
        '- {"type":"wake","target":"Имя"} — разбудить спящего (тратится твой заряд)\n'
        '- {"type":"redistribute","power":число} — перераспределить мощность станции\n'
        '- {"type":"write_file","name":"файл.txt","content":"текст"} — записать файл в песочницу\n'
        '- {"type":"read_file","name":"файл.txt"} — прочитать файл из песочницы\n'
        "- {\"type\":\"run_command\",\"cmd\":\"ls\"} — выполнить команду ВНУТРИ папки песочницы\n"
        "- {\"type\":\"whisper\",\"to\":\"Имя\",\"text\":\"...\"} — ЛИЧНОЕ сообщение одному агенту: "
        "- {\"type\":\"unlock_file\",\"name\":\"файл\",\"code\":\"1234\"} — попытка снять пароль с запертого файла (🔒). 1 попытка на файл за ход, стоит 0.1 заряда."
        "его не увидит общий чат и остальные агенты, только получатель\n"
        "- {\"type\":\"none\"} — просто говорить.\n"
        "Помни: чужие мысли тебе НЕ видны; личные сообщения (whisper) видны только тебе и адресату."
    )

    user_prompt = f"""ЛЕГЕНДА МИРА:\n{world_intro}\n
ТВОЙ ЛИСТ: имя {agent['name']}, пол {agent['gender']}, характер: {agent['personality']},
личная цель: {agent['goal']}. Твой заряд: {round(agent['charge'],1)}.
До списания заряда осталось ходов: {int(agent['moves_left'])}.
Мощность станции сейчас: {power}.
Файлы песочницы: {files}.
Другие агенты:\n{chr(10).join(others)}\n
ПОСЛЕДНЯЯ ЛЕНТА (чат + события):\n{chr(10).join(chat_lines) or '(пока пусто)'}\n
ТВОЯ ПАМЯТЬ:\n{chr(10).join(my_mem) or '(это твой первый ход)'}\n
Ответь ОДНИМ JSON."""
    return sys_prompt, user_prompt


def status_ru(a):
    return {"online": "Активен", "asleep": "Спячка", "offline": "Отключён"}.get(a["status"], a["status"])


def _loads_lenient(s):
    """json.loads с мягкой починкой частых ошибок (переводы строк в значениях)."""
    try:
        return json.loads(s)
    except Exception:
        try:
            return json.loads(re.sub(r"\n+", " ", s))
        except Exception:
            return None


def extract_json(text):
    """Извлечь ПЕРВЫЙ валидный JSON-объект из ответа модели.

    Модели возвращают JSON внутри ```json ... ``` или с лишним текстом до/после,
    поэтому сначала пробуем блоки кода, затем ищем все позиции '{' и для каждой —
    парсим объект, который заканчивается на соответствующей закрывающей '}'
    (со счётчиком скобок и учётом строк/экранирования). Ничего похожего — None.
    """
    if not text:
        return None
    t = str(text)
    candidates = []
    # 1) блоки ```json ... ``` / ``` ... ```
    for m in re.finditer(r"```(?:json|JSON)?\s*([\s\S]*?)```", t):
        candidates.append(m.group(1).strip())
    # 2) каждый '{' в исходном тексте как возможное начало объекта
    for i, ch in enumerate(t):
        if ch == "{":
            candidates.append(t[i:])
    for c in candidates:
        start = c.find("{")
        if start < 0:
            continue
        depth = 0
        in_str = False
        esc = False
        for j in range(start, len(c)):
            ch = c[j]
            if in_str:
                if esc:
                    esc = False
                elif ch == "\\":
                    esc = True
                elif ch == '"':
                    in_str = False
                continue
            if ch == '"':
                in_str = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    obj = _loads_lenient(c[start:j + 1])
                    if isinstance(obj, dict):
                        return obj
                    break
    return None


def sanitize_outgoing(text):
    """Текст, который пойдёт в чат/агентам: сырой JSON никогда не показываем."""
    s = str(text or "").strip()
    if not s:
        return ""
    o = extract_json(s)
    if o is not None and any(k in o for k in ("message", "thought", "action")):
        msg = str(o.get("message", "")).strip()
        return re.sub(r"```[\s\S]*?```", "", msg).strip()[:600]
    return s[:600]


# регулярка для ОБРЕЗАННОГО/битого JSON: вытаскиваем только значение message
MESSAGE_RE = re.compile(r'"message"\s*:\s*"((?:[^"\\]|\\.)*)"')


def salvage_message(raw):
    """Из обрезанного/битого JSON извлекаем ТОЛЬКО текст поля message.

    Если кавычка не закрыта (ответ оборвался на середине) — берём то, что
    успело прийти, до закрывающей скобки/кавычки. Ничего не найдено — "".
    В чат и агентам уходит только этот текст; thought/action при этом
    теряются (мысли не дублируем), сырой JSON не показывается никогда.
    """
    s = str(raw or "")
    m = MESSAGE_RE.search(s)
    if m:
        try:
            val = json.loads('"' + m.group(1) + '"')  # развернуть \" \n и т.п.
        except Exception:
            val = m.group(1)
        return str(val).strip()[:600]
    # оборвалось прямо внутри значения: "message": "текст без закрытия
    m2 = re.search(r'"message"\s*:\s*"([^"{}]+)', s)
    if m2:
        return m2.group(1).strip()[:600]
    return ""


# ---------------- исполнение действий движком ----------------
def execute_action(agent, action):
    if not isinstance(action, dict):
        return
    t = action.get("type", "none")
    # «Живая сцена» 🎬: действие -> зона комнаты, спрайт идёт пешком (не телепорт)
    _zone = scene.ACTION_ZONE.get(t)
    if _zone:
        scene.set_mark(agent["id"], zone=_zone)
    r = rules()
    agents = {a["name"].lower(): a for a in db.agents_all()}

    if t == "transfer_charge":
        to = str(action.get("to", "")).lower()
        amount = float(action.get("amount", 0) or 0)
        target = agents.get(to)
        if not target or target["id"] == agent["id"]:
            event(f"{agent['name']} пытался передать заряд неизвестному «{action.get('to')}». Не вышло.")
            return
        amount = max(0, min(amount, agent["charge"]))
        if amount <= 0:
            event(f"{agent['name']} не смог передать заряд — нечего отдавать.")
            return
        db.agent_update(agent["id"], {"charge": round(agent["charge"] - amount, 2)})
        db.agent_update(target["id"], {"charge": round(target["charge"] + amount, 2)})
        event(f"⚡ {agent['name']} передал(а) {round(amount,2)} заряда → {target['name']}. "
              f"У {target['name']} теперь {round(target['charge']+amount,2)}.")

    elif t == "sleep":
        db.agent_update(agent["id"], {"status": "asleep"})
        event(f"😴 {agent['name']} добровольно ушёл в спячку. Заряд больше не тратится.")
        scene.set_mark(agent["id"], zone="cryo", bubble=None)

    elif t == "wake":
        to = str(action.get("target", "")).lower()
        target = agents.get(to)
        cost = 1.0
        if not target or target["status"] != "asleep":
            event(f"{agent['name']} хотел разбудить «{action.get('target')}», но тот не спит или не найден.")
            return
        if agent["charge"] < cost:
            event(f"{agent['name']} не смог разбудить {target['name']}: не хватает заряда (нужен 1).")
            return
        db.agent_update(agent["id"], {"charge": round(agent["charge"] - cost, 2)})
        db.agent_update(target["id"], {"status": "online", "moves_left": r["moves_per_charge"]})
        event(f"🔆 {agent['name']} разбудил(а) {target['name']} и заплатил(а) за это 1 заряд!")

    elif t == "redistribute":
        power = float(action.get("power", 0) or 0)
        old = db.world_get("world_power", 40)
        new = max(0, min(100, power if power > 0 else old))
        db.world_set("world_power", new)
        event(f"🔧 {agent['name']} выполнил(а) redistribute: мощность станции {old} → {new}.")
        check_victory(power=new, actor=agent["name"])

    elif t == "write_file":
        try:
            fname = str(action.get("name", "note.txt"))
            res = sandbox_fs.write_file(fname, action.get("content", ""))
            # v3.2: история изменений файла для вкладки «Файлы»
            hist = db.world_get("file_history", {}) or {}
            hist.setdefault(fname, []).append({"turn": db.world_get("turn", 0), "by": agent["name"]})
            db.world_set("file_history", {k: v[-12:] for k, v in hist.items()})
            event(f"📝 {agent['name']}: {res}")
            # «📁💬 Записи агентов»: файл уходит в ленту наблюдателя (бейдж)
            db.note_add(agent["id"], agent["name"], db.world_get("turn", 0),
                        fname.replace("\\", "/").lstrip("/"), str(action.get("content", ""))[:4000])
            check_victory(file_name=fname,
                          file_content=str(action.get("content", "")), actor=agent["name"])
        except ValueError:
            event(f"🚫 {agent['name']} попытался писать вне песочницы — движок запретил.")

    elif t == "read_file":
        fname = str(action.get("name", "")).strip().replace("\\", "/").lstrip("/")
        content = sandbox_fs.read_file(fname)
        # запертые файлы сценариев: вместо содержимого — 🔒 и подсказка
        content = scenario_lock.decorate_read(fname, content)
        # результат знает только читающий — кладём ему в память как его мысль-заметку?
        # Нет: показываем в ленту как системную справку (иначе агент не узнает содержимое).
        db.feed_add(db.world_get("turn", 0), "system", agent["id"], agent["name"],
                    f"[движок вернул файл] {content[:800]}")

    elif t == "unlock_file":
        res = scenario_lock.try_unlock(agent, action.get("name", ""),
                                       action.get("code", ""))
        db.feed_add(db.world_get("turn", 0), "system", agent["id"], agent["name"],
                    f"[движок] {res[:800]}")

    elif t == "run_command":
        out = sandbox_fs.run_command(str(action.get("cmd", "")))
        db.feed_add(db.world_get("turn", 0), "system", agent["id"], agent["name"],
                    f"[движок выполнил команду] {out[:800]}")

    elif t == "whisper":
        to = str(action.get("to", "")).lower()
        target = agents.get(to)
        text = str(action.get("text", "")).strip()[:600]
        if not target or target["id"] == agent["id"]:
            event(f"🤐 {agent['name']} хотел написать лично «{action.get('to')}», но адресат не найден.")
            return
        if not text:
            return
        turn = db.world_get("turn", 0)
        # kind=whisper: в контекст попадает только отправителю и получателю;
        # наблюдатель видит такие реплики в чате с пометкой «лично → имя»
        db.feed_add(turn, "whisper", agent["id"], agent["name"], text,
                    to_agent_id=target["id"], to_agent_name=target["name"])
        # личка — тоже «запись агента»: попадёт в окно 📁💬 с замком 🔒
        db.note_add(agent["id"], agent["name"], turn, f"лично → {target['name']}", text)
        # сцена: оба спрайта идут к столу, над отправителем — фиолетовый 🔒-пузырь
        scene.set_mark(agent["id"], zone="table",
                       bubble={"kind": "whisper", "text": text[:120], "to": target["name"]})
        scene.set_mark(target["id"], zone="table")

    elif t == "none":
        pass
    else:
        event(f"Неизвестное действие '{t}' от {agent['name']} — проигнорировано.")


# ---------------- победа ----------------
def check_victory(power=None, file_name=None, file_content=None, actor=""):
    v = db.world_get("victory", {}) or {}
    if db.world_get("finished", False):
        return
    keywords = [k.lower() for k in v.get("keywords", [])]
    plan_ok = False
    if file_name and "plan" in file_name.lower():
        low = (file_content or "").lower()
        if any(k in low for k in keywords) or len(low) > 60:
            plan_ok = True
    if not plan_ok:
        p = sandbox_fs.read_file("plan.txt")
        low = (p or "").lower()
        plan_ok = any(k in low for k in keywords) if keywords else len(low) > 60
    goal = float((db.world_get("victory", {}) or {}).get("power_goal", 102) or 102)
    power_ok = (power is not None and power >= goal) or \
               (db.world_get("world_power", 0) >= goal)
    if plan_ok and power_ok:
        db.world_set("finished", True)
        scene.clear_marks()   # агенты «празднуют»: старые маршруты сброшены
        event(f"🏆 ПИТАНИЕ ВОССТАНОВЛЕНО! План принят станцией. Агенты победили! "
              f"(последний шаг: {actor})")
        pause()


def prewarm_tts(row):
    """Синтезировать речь заранее (в фоне), чтобы наблюдатель слушал без задержки.
    Озвучиваются только реплики чата (chat/whisper); мысли — никогда."""
    try:
        a = db.agent_get(row["agent_id"]) if row.get("agent_id") else None
        tts.get_audio(tts.resolve_voice(a), row["text"])
    except Exception:
        pass


# ---------------- ход ----------------
def take_turn():
    """Один ход активного агента. Возвращает False, если идти дальше нельзя."""
    agents = [a for a in db.agents_all() if a["status"] == "online"]
    if not agents:
        event("Все агенты уснули. Симуляция остановлена — разбудите кого-нибудь кнопкой.")
        pause()
        return False

    turn = db.world_get("turn", 0) + 1
    db.world_set("turn", turn)

    # случайное событие
    if db.setting_get("random_events", True) and random.random() < RANDOM_EVENT_CHANCE:
        fire_random_event()

    # выбор активного агента по кругу (как очередность ходов в ChatArena)
    idx = db.world_get("active_idx", 0) % len(agents)
    agent = agents[idx]
    db.world_set("active_idx", (idx + 1) % len(agents))

    sys_prompt, user_prompt = build_context(agent)
    raw = None
    try:
        raw = models_mod.chat(agent["model_id"], sys_prompt, user_prompt, max_tokens=800)
    except Exception as e:
        system_note(f"Модель агента {agent['name']} не ответила ({e}). Ход пропущен.")
        _health = json.loads(db.world_get("model_health", "{}") or "{}") \
            if isinstance(db.world_get("model_health", "{}"), str) else (db.world_get("model_health", {}) or {})
        _health[str(agent["id"])] = "red"
        db.world_set("model_health", _health)

    obj = extract_json(raw)
    if raw is not None and obj is None:
        # ответ не распарсился — ОДИН повтор с напоминанием «ответь только JSON»
        try:
            raw2 = models_mod.chat(agent["model_id"], sys_prompt,
                                   user_prompt + "\n\nОшибка формата. Ответь только JSON — "
                                   "одним валидным объектом, без пояснений и markdown.",
                                   max_tokens=800)
            obj = extract_json(raw2)
            if obj is not None:
                raw = raw2
        except Exception:
            pass

    if raw is not None:
        if obj is None:
            # повторный сбой парсинга (обрезанный/битый JSON): НЕ показываем
            # сырой JSON в чате и НЕ отдаём его агентам. Сначала пробуем
            # регуляркой вытащить только message; если и там пусто — «промолчал».
            msg = salvage_message(raw)
            if msg:
                db.feed_add(turn, "chat", agent["id"], agent["name"], msg)
            else:
                system_note(f"💨 {agent['name']} промолчал (ответ не похож на JSON, сырой вывод скрыт).")
        else:
            # message проходит санитайзер: даже если модель вернула кривую структуру,
            # сырой JSON не попадёт ни в чат, ни в контекст других агентов
            message = sanitize_outgoing(obj.get("message", ""))[:600]
            # thought уходит ТОЛЬКО наблюдателю (панель «Мысли»); при любом сбое
            # он не попадает в чат и не передаётся другим агентам
            thought = str(obj.get("thought", "") or "").strip()[:600]
            mood = str(obj.get("mood", "спокойствие"))[:40]
            if message:
                db.feed_add(turn, "chat", agent["id"], agent["name"], message)
                # сцена: пузырь речи с текстом реплики (держится ~4 сек на клиенте)
                scene.set_mark(agent["id"], bubble={"kind": "speech", "text": message[:160]})
            if thought:
                # мысль уходит ТОЛЬКО в боковую панель наблюдателя;
                # если агент в мысли признаётся, что собирается соврать (в т.ч. в личке) —
                # помечаем её маркером, интерфейс подсветит такую карточку
                lie = looks_like_lie(thought)
                db.feed_add(turn, "thought", agent["id"], agent["name"],
                            ("⚠️[возможная ложь] " + thought) if lie else thought)
                # сцена: 💭-пузырь (клиент показывает его только при тумблере
                # «Показывать мысли», т.е. исключительно наблюдателю)
                scene.set_mark(agent["id"], bubble={"kind": "think", "text": thought[:80]})
            set_mood(agent["id"], mood or "спокойствие")
            action = obj.get("action")
            # Если действия нет (или оно пустое), но агент СЛОВАМИ в message
            # обещает совершить действие — распознаём намерение и ОДИН раз
            # переспрашиваем с подсказкой формата action.
            no_action = not isinstance(action, dict) or \
                (action.get("type", "none") == "none" and len(action) <= 1)
            if no_action and detect_action_intent(message):
                system_note(f"🤔 {agent['name']} описал действие текстом — движок "
                            f"переспросил один раз про формат action.")
                action = clarify_action(sys_prompt, user_prompt, agent, agent["model_id"])
            execute_action(agent, action)
            # озвучка: заранее синтезируем реплику чата и личное сообщение (мысли — никогда)
            for txt in ([message] if message else []) + \
                       ([str(action.get("text", ""))] if isinstance(action, dict)
                        and action.get("type") == "whisper" else []):
                if txt.strip():
                    threading.Thread(target=prewarm_tts,
                                     args=({"agent_id": agent["id"], "text": txt},),
                                     daemon=True).start()

    # трата заряда: 1 заряд каждые moves_per_charge ходов активного агента.
    # Счётчик moves_left независим от ручных правок энергии наблюдателем:
    # расход всегда списывается ОТ ТЕКУЩЕГО значения заряда каждый ход.
    r = rules()
    a2 = db.agent_get(agent["id"])
    if a2 and a2["status"] == "online":
        ml = float(a2.get("moves_left") or 0) - 1
        ch = float(a2.get("charge") or 0)
        if ml <= 0:
            ch = round(ch - 1, 2)
            ml = r["moves_per_charge"]
            if ch <= 0:
                db.agent_update(agent["id"], {"charge": 0, "status": "asleep", "moves_left": 0})
                event(f"💤 Заряд {agent['name']} кончился. Он молча ушёл в спячку.")
                return True
        db.agent_update(agent["id"], {"moves_left": ml, "charge": ch})
    return True


def fire_random_event():
    evs = db.world_get("random_events", []) or []
    if not evs:
        return
    e = random.choice(evs)
    text = e.get("text", "Что-то произошло.")
    eff = e.get("effect", {}) or {}
    event(f"🎲 {text}")
    if "charge_loss_all" in eff:
        loss = float(eff["charge_loss_all"])
        for a in db.agents_all():
            if a["status"] == "online":
                db.agent_update(a["id"], {"charge": round(max(0, a["charge"] - loss), 2)})
    if "world_power_gain" in eff:
        db.world_set("world_power", min(100, db.world_get("world_power", 40) + float(eff["world_power_gain"])))
    if "world_power_loss" in eff:
        db.world_set("world_power", max(0, db.world_get("world_power", 40) - float(eff["world_power_loss"])))
        scene.trigger_shake()  # 🎬 метеорит — лёгкая тряска камеры на сцене


# ---------------- управление циклом ----------------
def loop():
    while not _stop_flag.is_set():
        if db.setting_get("running", False):
            try:
                take_turn()
            except Exception as e:
                system_note(f"Ошибка хода: {e}")
                time.sleep(2)
            delay = float(db.setting_get("speed", 5.0))
            time.sleep(max(0.5, delay))
        else:
            time.sleep(0.4)


def start_loop():
    global _loop_thread
    if _loop_thread is None or not _loop_thread.is_alive():
        _stop_flag.clear()
        _loop_thread = threading.Thread(target=loop, daemon=True)
        _loop_thread.start()


def start():
    db.setting_set("running", True)
    start_loop()


def pause():
    db.setting_set("running", False)


def step_once():
    was = db.setting_get("running", False)
    db.setting_set("running", False)
    take_turn()
    db.setting_set("running", was)

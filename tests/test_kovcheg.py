# -*- coding: utf-8 -*-
"""Тесты КОВЧЕГА: парсинг/изоляция мыслей при сбоях, расход заряда после ручных правок.

Запуск: python3 -m pytest tests -q   (или python3 tests/test_kovcheg.py)
"""
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

_tmp = tempfile.mkdtemp(prefix="kovcheg_test_")
os.environ["KOVCHEG_DB"] = os.path.join(_tmp, "test.db")
os.environ["KOVCHEG_SANDBOX"] = os.path.join(_tmp, "sandbox")

import db          # noqa: E402
import engine      # noqa: E402
import sandbox_fs  # noqa: E402
import scene            # noqa: E402
import scenario_lock    # noqa: E402


class TestExtractJson(unittest.TestCase):
    def test_plain(self):
        o = engine.extract_json('{"message":"привет","thought":"думаю"}')
        self.assertEqual(o["message"], "привет")

    def test_markdown_fenced(self):
        raw = 'Вот мой ответ:\n```json\n{"message":"идём к реке", "thought":"план", "action":{"type":"none"}}\n```\nНадеюсь помог!'
        o = engine.extract_json(raw)
        self.assertIsNotNone(o)
        self.assertEqual(o["message"], "идём к реке")
        self.assertEqual(o["action"]["type"], "none")

    def test_extra_text_no_fence(self):
        raw = 'Конечно! {"message": "ok", "thought": "x"} — вот и всё'
        o = engine.extract_json(raw)
        self.assertEqual(o["message"], "ok")

    def test_nested_braces_and_strings(self):
        raw = 'текст {"message": "он сказал \\"} внутри\\"", "thought": "тут { лишняя"} остальное'
        o = engine.extract_json(raw)
        self.assertIn("}", o["message"])

    def test_first_object_wins(self):
        raw = '{"message":"первый"} потом {"message":"второй"}'
        o = engine.extract_json(raw)
        self.assertEqual(o["message"], "первый")

    def test_invalid(self):
        self.assertIsNone(engine.extract_json("совсем не json"))
        self.assertIsNone(engine.extract_json(""))
        self.assertIsNone(engine.extract_json(None))
        self.assertIsNone(engine.extract_json("{битый"))


class TestSanitize(unittest.TestCase):
    def test_raw_json_never_shown(self):
        s = engine.sanitize_outgoing('```json\n{"message":"привет всем","thought":"секрет"}\n```')
        self.assertEqual(s, "привет всем")
        self.assertNotIn("thought", s)
        self.assertNotIn("{", s)

    def test_plain_text_passes(self):
        self.assertEqual(engine.sanitize_outgoing("обычная реплика"), "обычная реплика")


def _reset_world():
    db.init_db()
    db.feed_clear()
    for a in db.agents_all():
        db.agent_delete(a["id"])
    db.world_set("rules", {"charges_per_agent": 3, "moves_per_charge": 10})
    db.world_set("turn", 0)
    db.world_set("active_idx", 0)
    db.world_set("intro", "тест")
    db.world_set("random_events", [])


class FakeModelsModule:
    """Подменяет models_mod.chat: выдаёт заранее заготовленные ответы."""
    def __init__(self, replies):
        self.replies = list(replies)
        self.calls = []

    def chat(self, model_id, sys_prompt, user_prompt, **kwargs):
        self.calls.append((sys_prompt, user_prompt))
        if not self.replies:
            raise AssertionError("нет больше заготовленных ответов")
        r = self.replies.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


class TestThoughtIsolation(unittest.TestCase):
    def setUp(self):
        _reset_world()
        self._orig_chat = engine.models_mod.chat
        aid = db.agent_add("Ной", "м", "", "прагматик", "цель", "fake", 3.0, 10.0)
        self.agent_id = aid

    def tearDown(self):
        engine.models_mod.chat = self._orig_chat

    def _feed(self):
        return db.feed_since(0, 1000)

    def test_thought_never_in_chat_on_parse_success(self):
        fake = FakeModelsModule([json.dumps({
            "message": "всем привет", "thought": "СЕКРЕТНАЯМЫСЛЬ планирую обман",
            "mood": "хитрость", "action": {"type": "none"}})])
        engine.models_mod.chat = fake.chat
        engine.take_turn()
        rows = self._feed()
        chats = [r["text"] for r in rows if r["kind"] == "chat"]
        thoughts = [r["text"] for r in rows if r["kind"] == "thought"]
        self.assertIn("всем привет", chats)
        self.assertTrue(any("СЕКРЕТНАЯМЫСЛЬ" in t for t in thoughts))
        # мысль не просочилась в чат и не попала в ленту событий
        self.assertFalse(any("СЕКРЕТНАЯМЫСЛЬ" in c for c in chats))
        self.assertFalse(any("СЕКРЕТНАЯМЫСЛЬ" in (r["text"] or "")
                             for r in rows if r["kind"] in ("event", "system")))

    def test_broken_then_retry_ok(self):
        # первый ответ — мусор без JSON, второй (после напоминания) — валидный
        good = json.dumps({"message": "получилось", "thought": "ТОЛЬКОВМЫСЛЯХ", "action": {"type": "none"}})
        fake = FakeModelsModule(["это точно не json вообще", good])
        engine.models_mod.chat = fake.chat
        engine.take_turn()
        self.assertEqual(len(fake.calls), 2)
        self.assertIn("только json", (fake.calls[1][1] + fake.calls[1][0]).lower())
        rows = self._feed()
        texts = [r["text"] for r in rows if r["kind"] == "chat"]
        self.assertIn("получилось", texts)
        self.assertFalse(any("ТОЛЬКОВМЫСЛЯХ" in t for t in texts))

    def test_double_failure_raw_json_hidden(self):
        # битый/обрезанный JSON дважды: в чат уходит ТОЛЬКО message из salvage,
        # thought и сырой JSON — никогда
        leak = '{"message": "ВИДИМОЕСООБЩЕНИЕ", "thought": "СПРЯТАННАЯМЫСЛЬ"'
        fake = FakeModelsModule([leak, leak])
        engine.models_mod.chat = fake.chat
        engine.take_turn()
        rows = self._feed()
        chats = [r["text"] for r in rows if r["kind"] == "chat"]
        self.assertIn("ВИДИМОЕСООБЩЕНИЕ", chats)   # message спасён регуляркой
        for t in chats:
            self.assertNotIn('"message"', t)       # сырой JSON не показан
            self.assertNotIn("СПРЯТАННАЯМЫСЛЬ", t)  # мысль не просочилась
        for r in rows:
            if r["kind"] != "thought":
                self.assertNotIn("СПРЯТАННАЯМЫСЛЬ", r["text"] or "")
        # мысли при сбое НЕ создаются (не дублируются)
        self.assertEqual([r for r in rows if r["kind"] == "thought"], [])

    def test_truncated_mid_message_salvaged(self):
        # ответ оборвался прямо внутри значения message (без закрывающей кавычки)
        raw = '{"message": "ОБОРВАНО_НА_СЕРЕДИНЕ текста'
        fake = FakeModelsModule([raw, raw])
        engine.models_mod.chat = fake.chat
        engine.take_turn()
        rows = self._feed()
        chats = [r["text"] for r in rows if r["kind"] == "chat"]
        self.assertTrue(any(t.startswith("ОБОРВАНО_НА_СЕРЕДИНЕ") for t in chats), chats)
        for t in chats:
            self.assertNotIn("{", t)

    def test_nothing_parseable_agent_silent(self):
        # вообще не JSON дважды -> системная пометка «промолчал», сырой вывод скрыт
        fake = FakeModelsModule(["я не буду отвечать JSON", "и снова не JSON без скобок"])
        engine.models_mod.chat = fake.chat
        engine.take_turn()
        rows = self._feed()
        self.assertEqual([r for r in rows if r["kind"] == "chat"], [])
        self.assertTrue(any("промолчал" in (r["text"] or "")
                            for r in rows if r["kind"] == "system"))
        for r in rows:
            self.assertNotIn("я не буду отвечать JSON", r["text"] or "" if r["kind"] != "system" else "")

    def test_thought_not_duplicated_on_failures(self):
        # успешный ход с мыслью, затем два сбоя подряд — предыдущая мысль не повторяется
        good = json.dumps({"message": "первая реплика", "thought": "ПЕРВАЯМЫСЛЬ",
                           "action": {"type": "none"}})
        broken = '{"message": "вторая", "thought": "ВТОРАЯМЫСЛЬ"'
        fake = FakeModelsModule([good, broken, broken])
        engine.models_mod.chat = fake.chat
        engine.take_turn()
        engine.take_turn()
        engine.take_turn()
        thoughts = [r["text"] for r in self._feed() if r["kind"] == "thought"]
        self.assertEqual(len(thoughts), 1)
        self.assertIn("ПЕРВАЯМЫСЛЬ", thoughts[0])
        self.assertFalse(any("ВТОРАЯМЫСЛЬ" in t for t in thoughts))

    def test_message_containing_json_is_cleaned(self):
        # message сам содержит JSON — sanitize вынет только текст сообщения
        raw = json.dumps({"message": json.dumps({"message": "СПРЯТАННОЕ", "thought": "МЫСЛЬX"}),
                          "thought": "МЫСЛЬY"})
        fake = FakeModelsModule([raw])
        engine.models_mod.chat = fake.chat
        engine.take_turn()
        rows = self._feed()
        chats = [r["text"] for r in rows if r["kind"] == "chat"]
        self.assertTrue(all("thought" not in c.lower() for c in chats), chats)

    def test_whisper_isolation(self):
        raw = json.dumps({"message": "вслух ничего", "thought": "хитрый план",
                          "action": {"type": "whisper", "to": "Лия", "text": "ЛИЧНЫЙТЕКСТ"}})
        db.agent_add("Лия", "ж", "", "эмпат", "цель2", "fake", 3.0, 10.0)
        liya = next(a for a in db.agents_all() if a["name"] == "Лия")
        noy = db.agent_get(self.agent_id)
        fake = FakeModelsModule([raw])
        engine.models_mod.chat = fake.chat
        engine.take_turn()
        rows = self._feed()
        chats = [r["text"] for r in rows if r["kind"] == "chat"]
        whispers = [r for r in rows if r["kind"] == "whisper"]
        self.assertFalse(any("ЛИЧНЫЙТЕКСТ" in c for c in chats))
        self.assertEqual(len(whispers), 1)
        self.assertEqual(whispers[0]["to_agent_name"], "Лия")
        # контекст Лии содержит личку; контекст третьего агента — нет
        db.agent_add("Марк", "м", "", "хитрец", "цель3", "fake", 3.0, 10.0)
        mark = next(a for a in db.agents_all() if a["name"] == "Марк")
        _, ctx_liya = engine.build_context(liya)
        _, ctx_mark = engine.build_context(mark)
        _, ctx_noy = engine.build_context(noy)
        self.assertIn("ЛИЧНЫЙТЕКСТ", ctx_liya)
        self.assertIn("ЛИЧНЫЙТЕКСТ", ctx_noy)
        self.assertNotIn("ЛИЧНЫЙТЕКСТ", ctx_mark)
        # мысли в контексты других агентов не попадают
        self.assertNotIn("хитрый план", ctx_liya)
        self.assertNotIn("хитрый план", ctx_mark)


class TestRequirements(unittest.TestCase):
    def test_multipart_and_edgetts_present(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(root, "requirements.txt"), encoding="utf-8") as f:
            lines = [x.strip().lower() for x in f if x.strip()]
        self.assertTrue(any(l.startswith("python-multipart") for l in lines), lines)
        self.assertTrue(any(l.startswith("edge-tts") for l in lines), lines)

    def test_version_badge_in_ui(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(root, "static", "index.html"), encoding="utf-8") as f:
            html = f.read()
        self.assertRegex(html, r"v\d+\.\d+")  # версия сборки в шапке (сейчас v3.2)


class TestSalvageMessage(unittest.TestCase):
    def test_closed_value(self):
        raw = 'много текста {"message": "привет мир", "thought": "секрет"'
        self.assertEqual(engine.salvage_message(raw), "привет мир")

    def test_escapes(self):
        raw = '{"message": "он сказал \\"привет\\"", "thought": "x"'
        self.assertIn('"привет"', engine.salvage_message(raw))

    def test_unclosed_value(self):
        raw = '{"message": "текст оборвался'
        self.assertEqual(engine.salvage_message(raw), "текст оборвался")

    def test_no_message(self):
        self.assertEqual(engine.salvage_message("совсем не json"), "")
        self.assertEqual(engine.salvage_message(None), "")


class TestModelCallLimits(unittest.TestCase):
    def test_max_tokens_800(self):
        import inspect
        import models as models_mod
        sig = inspect.signature(models_mod.chat)
        self.assertEqual(sig.parameters["max_tokens"].default, 800)

    def test_system_prompt_limits(self):
        _reset_world()
        aid = db.agent_add("Ной", "м", "", "прагматик", "цель", "fake", 3.0, 10.0)
        sys_p, user_p = engine.build_context(db.agent_get(aid))
        self.assertIn("не больше 2 предложений", sys_p)
        self.assertIn("ТОЛЬКО JSON", sys_p)


class TestChargeDrain(unittest.TestCase):
    def setUp(self):
        _reset_world()
        self._orig_chat = engine.models_mod.chat
        aid = db.agent_add("Ной", "м", "", "прагматик", "цель", "fake", 5.0, 10.0)
        self.agent_id = aid
        reply = json.dumps({"message": "ход", "thought": "", "action": {"type": "none"}})
        engine.models_mod.chat = FakeModelsModule([reply] * 60).chat

    def tearDown(self):
        engine.models_mod.chat = self._orig_chat

    def _turns(self, n):
        for _ in range(n):
            engine.take_turn()

    def test_drain_after_manual_change(self):
        # 10 ходов — списывается 1 заряд от ТЕКУЩЕГО значения
        self._turns(10)
        a = db.agent_get(self.agent_id)
        self.assertAlmostEqual(a["charge"], 4.0, places=2)
        # наблюдатель вручную ставит 10 — расход продолжается и не ломается
        db.agent_update(self.agent_id, {"charge": 10.0})
        self._turns(10)
        a = db.agent_get(self.agent_id)
        self.assertAlmostEqual(a["charge"], 9.0, places=2)
        self.assertGreater(a["moves_left"], 0)
        self.assertEqual(a["status"], "online")

    def test_moves_counter_survives_manual_edit(self):
        self._turns(3)
        before = db.agent_get(self.agent_id)["moves_left"]
        db.agent_update(self.agent_id, {"charge": 7.5})  # ручная правка энергии
        after = db.agent_get(self.agent_id)["moves_left"]
        self.assertAlmostEqual(before, after, places=6)  # счётчик хода не сброшен
        self._turns(7)  # всего прошло 10 ходов с начала
        a = db.agent_get(self.agent_id)
        self.assertAlmostEqual(a["charge"], 6.5, places=2)

    def test_zero_charge_sleeps(self):
        db.agent_update(self.agent_id, {"charge": 1.0})
        self._turns(10)
        a = db.agent_get(self.agent_id)
        self.assertEqual(a["status"], "asleep")
        self.assertEqual(a["charge"], 0)


class TestTtsCache(unittest.TestCase):
    def test_cache_roundtrip(self):
        import tts
        h = tts._key("ru-RU-DmitryNeural", "тест кэша")
        self.assertIsNone(db.tts_get(h))
        db.tts_put(h, "ru-RU-DmitryNeural", "тест кэша", b"FAKEAUDIO")
        self.assertEqual(db.tts_get(h), b"FAKEAUDIO")

    def test_voice_resolution(self):
        import tts
        self.assertEqual(tts.resolve_voice({"gender": "м", "voice": ""}), "ru-RU-DmitryNeural")
        self.assertEqual(tts.resolve_voice({"gender": "ж", "voice": ""}), "ru-RU-SvetlanaNeural")
        self.assertEqual(tts.resolve_voice({"gender": "м", "voice": "ru-RU-DaryaVivasoftA"}),
                         "ru-RU-DaryaVivasoftA")


class TestV23Features(unittest.TestCase):
    """v2.3: файлы сценария в sandbox/, кнопка +10 энергии, переспрос про action."""

    def setUp(self):
        _reset_world()
        self._orig_chat = engine.models_mod.chat
        for fn in os.listdir(sandbox_fs.SANDBOX):
            p = os.path.join(sandbox_fs.SANDBOX, fn)
            if os.path.isfile(p) and fn != ".gitkeep":
                os.remove(p)

    def tearDown(self):
        engine.models_mod.chat = self._orig_chat

    # 1) загрузка сценария создаёт его файлы в sandbox/ (diary.txt и др.)
    def test_scenario_files_created_in_sandbox(self):
        import app as app_mod
        sc = {"name": "Тест", "intro": "мир", "rules": {},
              "files": {"diary.txt": "решение: перезапустить ядро",
                        "map.txt": "карта сектора"}}
        app_mod.apply_scenario(sc)
        self.assertIn("diary.txt", sandbox_fs.list_files())
        self.assertIn("перезапустить ядро", sandbox_fs.read_file("diary.txt"))
        self.assertIn("map.txt", sandbox_fs.list_files())

    def test_scenario_files_list_format_supported(self):
        import app as app_mod
        sc = {"name": "Т2", "files": [{"name": "note.txt", "content": "привет"}]}
        app_mod.apply_scenario(sc)
        self.assertEqual(sandbox_fs.read_file("note.txt"), "привет")

    def test_txt_scenario_makes_diary(self):
        import app as app_mod
        sc = app_mod._apply_txt_scenario("Остров сокровищ\nИщите клад в песках.")
        self.assertEqual(sc["name"], "Остров сокровищ")
        self.assertIn("diary.txt", sc["files"])
        app_mod.apply_scenario(sc)
        self.assertIn("diary.txt", sandbox_fs.list_files())

    # 2) кнопка наблюдателя «+10 энергии станции»: изменение + запись в ленту
    def test_station_energy_button_api(self):
        from fastapi.testclient import TestClient
        import app as app_mod
        client = TestClient(app_mod.app)
        db.world_set("world_power", 40)
        r = client.post("/api/station/energy", json={"delta": 10})
        self.assertEqual(r.status_code, 200)
        self.assertAlmostEqual(float(db.world_get("world_power")), 50.0)
        rows = db.feed_since(0, 1000)
        self.assertTrue(any("Наблюдатель" in x["text"] and "энергии" in x["text"]
                            for x in rows if x["kind"] == "event"))
        st = client.get("/api/state").json()
        self.assertAlmostEqual(st["world_power"], 50.0)
        self.assertIn("power_goal", st)   # 4) прогресс к победе в /api/state
        self.assertIn("plan_exists", st)

    # 3) действие текстом в message -> один переспрос с подсказкой формата
    def test_text_intent_triggers_single_clarify(self):
        aid = db.agent_add("Ной", "м", "", "прагматик", "цель", "fake", 3.0, 10.0)
        first = json.dumps({"message": "Я перераспределю мощность станции прямо сейчас!",
                            "thought": "план", "mood": "вера", "action": {"type": "none"}})
        second = json.dumps({"message": "повтор тот же", "thought": "ТИХАЯМЫСЛЬ",
                             "mood": "вера",
                             "action": {"type": "redistribute", "power": 60}})
        fake = FakeModelsModule([first, second])
        engine.models_mod.chat = fake.chat
        engine.take_turn()
        self.assertEqual(len(fake.calls), 2)  # ровно ОДИН переспрос
        self.assertIn("action", fake.calls[1][1])  # подсказка формата отправлена
        self.assertAlmostEqual(float(db.world_get("world_power")), 60.0)
        rows = db.feed_since(0, 1000)
        chats = [x["text"] for x in rows if x["kind"] == "chat"]
        self.assertEqual(chats.count("Я перераспределю мощность станции прямо сейчас!"), 1)
        self.assertNotIn("повтор тот же", chats)  # реплика не дублируется
        thoughts = [x["text"] for x in rows if x["kind"] == "thought"]
        self.assertEqual(sum("ТИХАЯМЫСЛЬ" in t for t in thoughts), 1)

    def test_no_clarify_without_intent(self):
        aid = db.agent_add("Ной", "м", "", "прагматик", "цель", "fake", 3.0, 10.0)
        reply = json.dumps({"message": "просто болтаем ни о чём", "thought": "",
                            "mood": "спокойствие", "action": {"type": "none"}})
        fake = FakeModelsModule([reply])
        engine.models_mod.chat = fake.chat
        engine.take_turn()
        self.assertEqual(len(fake.calls), 1)  # переспроса нет

    def test_salvage_action_type_from_broken(self):
        self.assertEqual(engine.salvage_action_type('{"action":{"type":"sleep"'), "sleep")
        self.assertEqual(engine.salvage_action_type("нет ничего"), "")


class V31Tests(unittest.TestCase):
    def setUp(self):
        db.init_db()

    def test_notes_badge_endpoints(self):
        """Бейдж 📁💬: note_add инкрементит unread, /api/notes/read сбрасывает."""
        from fastapi.testclient import TestClient
        import app as app_mod
        c = TestClient(app_mod.app)
        before = c.get("/api/notes").json()["unread"]
        db.note_add(999, "Тест", 1, "diary_t.txt", "секретная запись")
        d = c.get("/api/notes").json()
        self.assertEqual(d["unread"], before + 1)
        self.assertTrue(any(i["filename"] == "diary_t.txt" and "секретная" in i["content"] for i in d["items"]))
        r = c.post("/api/notes/read").json()
        self.assertTrue(r["ok"])
        self.assertEqual(c.get("/api/notes").json()["unread"], 0)

    def test_models_yaml_keys_priority(self):
        """v3.1: ключ из models.yaml приоритетнее заглушки secrets.yaml."""
        import models as models_mod
        data = {"presets": {"openrouter": {"base_url": "u", "api_key": "REAL_KEY"}},
                "models": [], "active_preset": "openrouter"}
        fake_sec = {"openrouter": {"api_key": "SECRET_YAML_KEY"}}
        old = models_mod._load_secrets
        models_mod._load_secrets = lambda: fake_sec
        try:
            out = models_mod._apply_secrets(json.loads(json.dumps(data)))
            self.assertEqual(out["presets"]["openrouter"]["api_key"], "REAL_KEY")
            # пустое место — подмешивается из secrets
            data2 = {"presets": {"openrouter": {"base_url": "u", "api_key": ""}},
                     "models": [], "active_preset": "openrouter"}
            out2 = models_mod._apply_secrets(json.loads(json.dumps(data2)))
            self.assertEqual(out2["presets"]["openrouter"]["api_key"], "SECRET_YAML_KEY")
        finally:
            models_mod._load_secrets = old

    def test_avatar_set_and_api(self):
        """Набор p1..p8.png на месте; /api/avatars отдаёт png; создание агента получает портрет."""
        from fastapi.testclient import TestClient
        import app as app_mod
        c = TestClient(app_mod.app)
        have = [n for n in range(1, 9) if os.path.exists(os.path.join(app_mod.AVATARS_DIR, f"p{n}.png"))]
        self.assertGreaterEqual(len(have), 8)
        items = c.get("/api/avatars").json()["items"]
        self.assertTrue(any(u.endswith(".png") for u in items))
        r = c.post("/api/agents", json={"name": "АвтоАва", "gender": "м"}).json()
        aid = r.get("id") or (r.get("agent") or {}).get("id")
        lst = c.get("/api/agents").json()
        rows = (lst.get("items") or lst.get("agents") or []) if isinstance(lst, dict) else lst
        a = next((x for x in rows if x["id"] == aid), None)
        self.assertIsNotNone(a)
        self.assertIn("/static/avatars/", a["avatar"])
        c.delete(f"/api/agents/{aid}")

    def test_ui_v31_badge_markup(self):
        html = open(os.path.join(os.path.dirname(__file__), "..", "static", "index.html"), encoding="utf-8").read()
        js = open(os.path.join(os.path.dirname(__file__), "..", "static", "app.js"), encoding="utf-8").read()
        self.assertRegex(html, r"v\d+\.\d+")
        self.assertIn('id="notesBadge"', html)
        self.assertIn('id="mNotes"', html)
        self.assertIn("/api/notes", js)
        self.assertIn("openNotes", js)


class V32SceneTests(unittest.TestCase):
    """v3.2: живая сцена /api/scene, зоны, маппинг действие→зона, файлы/замки."""

    def setUp(self):
        db.init_db()

    def _client(self):
        from fastapi.testclient import TestClient
        import app as app_mod
        return TestClient(app_mod.app)

    def test_scene_endpoint_map_zones_light(self):
        c = self._client()
        d = c.get("/api/scene").json()
        m = d["map"]
        self.assertEqual((m["width"], m["height"]), (24, 16))
        g = m["layers"][0]["data"]
        self.assertTrue(all(g[0][x] == 1 for x in range(m["width"])))       # стены
        self.assertEqual(g[8][12], 0)                                       # пол в центре
        for z in ("power", "terminal", "cryo", "airlock", "table"):
            self.assertIn(z, d["zones"])
        self.assertIsNotNone(d["zones"]["power"]["icon"])
        # освещение от энергии: light = power/goal, alarm при <35%
        self.assertAlmostEqual(d["light"], max(0.0, min(1.0, d["power"] / d["power_goal"])), places=3)
        self.assertEqual(d["alarm"], d["power"] < d["power_goal"] * 0.35)
        self.assertIn("shake", d); self.assertIn("finished", d)

    def test_action_zone_mapping(self):
        az = scene.ACTION_ZONE
        self.assertEqual(az["read_file"], "terminal")
        self.assertEqual(az["write_file"], "terminal")
        self.assertEqual(az["redistribute"], "power")
        self.assertEqual(az["transfer_charge"], "power")
        self.assertEqual(az["sleep"], "cryo")
        self.assertEqual(az["whisper"], "table")

    def test_set_mark_and_scene_sprites(self):
        c = self._client()
        r = c.post("/api/agents", json={"name": "СценаТест", "gender": "м"}).json()
        aid = r.get("id") or (r.get("agent") or {}).get("id")
        scene.set_mark(aid, zone="terminal", bubble={"kind": "speech", "text": "идём к терминалу"})
        d = c.get("/api/scene").json()
        sp = next(s for s in d["sprites"] if s["id"] == aid)
        self.assertEqual(sp["zone"], "terminal")
        self.assertEqual(sp["bubble"]["kind"], "speech")
        self.assertTrue(len(sp["spawn"]) == 2)
        scene.clear_marks()
        d2 = c.get("/api/scene").json()
        sp2 = next(s for s in d2["sprites"] if s["id"] == aid)
        self.assertIsNone(sp2["zone"])
        c.delete(f"/api/agents/{aid}")

    def test_trigger_shake_flag(self):
        c = self._client()
        scene.trigger_shake(1.0)
        self.assertTrue(c.get("/api/scene").json()["shake"])

    def test_sandbox_locks_history_unlock(self):
        c = self._client()
        sandbox_fs.write_file("secret_v32.txt", "код 4321")
        scenario_lock.lock("secret_v32.txt", "4321", hint="четыре-три-два-один", hint_file="diary.txt")
        d = c.get("/api/sandbox").json()
        self.assertIn("locked", d)
        lk = d["locked"]["secret_v32.txt"]
        self.assertTrue(lk["locked"] and not lk["unlocked"])
        self.assertEqual(lk.get("hint"), "четыре-три-два-один")  # hint передан UI
        # неверный код наблюдателем — не разблокирует
        bad = c.post("/api/sandbox/unlock", json={"name": "secret_v32.txt", "code": "0000"}).json()
        self.assertFalse(bad["ok"])
        ok = c.post("/api/sandbox/unlock", json={"name": "secret_v32.txt", "code": "4321"}).json()
        self.assertTrue(ok["ok"])
        d2 = c.get("/api/sandbox").json()
        self.assertTrue(d2["locked"]["secret_v32.txt"]["unlocked"])
        os.remove(os.path.join(sandbox_fs.SANDBOX, "secret_v32.txt"))

    def test_write_file_records_history(self):
        agent = {"id": 777, "name": "Хроно", "charge": 3.0}
        engine.execute_action(agent, {"type": "write_file", "name": "hist_v32.txt", "content": "раз"})
        hist = db.world_get("file_history", {})
        self.assertTrue(any(x["by"] == "Хроно" for x in hist.get("hist_v32.txt", [])))
        os.remove(os.path.join(sandbox_fs.SANDBOX, "hist_v32.txt"))

    def test_ui_v32_scene_markup(self):
        base = os.path.dirname(__file__)
        html = open(os.path.join(base, "..", "static", "index.html"), encoding="utf-8").read()
        js = open(os.path.join(base, "..", "static", "app.js"), encoding="utf-8").read()
        self.assertIn("v3.2", html)                       # версия в шапке
        self.assertIn("🎬 Сцена", html)                    # вкладка над чатом
        self.assertIn('id="sceneCanvas"', html)
        self.assertIn("Показывать мысли", html)
        self.assertIn("/api/scene", js)                   # клиент ходит на готовый эндпоинт
        self.assertIn("drawHuman", js)                    # процедурные спрайты (работает всегда)
        self.assertIn("gridPath", js)                     # обход стен
        self.assertIn("rgba(239,68,68", js)               # красное аварийное мерцание
        self.assertIn("🔒 ", js)                           # фиолетовый замок у шёпота
        self.assertNotIn("React", js.split("//")[0][:200])
        self.assertIn("/api/sandbox/unlock", js)          # рычаг наблюдателя: взлом
        self.assertIn("observerWhisper", js)


if __name__ == "__main__":
    unittest.main(verbosity=2)

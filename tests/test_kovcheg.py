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

import db          # noqa: E402
import engine      # noqa: E402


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

    def chat(self, model_id, sys_prompt, user_prompt):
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
        leak = '{"message": "ВИДИМОЕСООБЩЕНИЕ", "thought": "СПРЯТАННАЯМЫСЛЬ"'  # битый JSON дважды
        fake = FakeModelsModule([leak, leak])
        engine.models_mod.chat = fake.chat
        engine.take_turn()
        rows = self._feed()
        for r in rows:
            if r["kind"] == "chat":
                self.assertNotIn('"message"', r["text"] or "")
                self.assertNotIn("ВИДИМОЕСООБЩЕНИЕ", r["text"] or "")
            if r["kind"] != "thought":
                self.assertNotIn("СПРЯТАННАЯМЫСЛЬ", r["text"] or "")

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


if __name__ == "__main__":
    unittest.main(verbosity=2)

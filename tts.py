# -*- coding: utf-8 -*-
"""КОВЧЕГ — озвучка реплик через edge-tts (бесплатно, без ключей).

Правила:
 - каждому агенту — русский голос по полу: м = ru-RU-DmitryNeural, ж = ru-RU-SvetlanaNeural;
   в карточке агента можно выбрать любой голос из списка (поле voice в SQLite);
 - озвучиваются ТОЛЬКО реплики чата (chat/whisper), мысли — никогда;
 - готовые mp3 кэшируются в таблицу tts_cache базы SQLite — один и тот же
   текст+голос генерируются ровно один раз.
"""
import asyncio
import hashlib
import os
import threading

import db

# русские голоса edge-tts. По чек-листу: м = ru-RU-DmitryNeural,
# ж = ru-RU-SvetlanaNeural. Список пополняется автоматически из списка
# голосов edge-tts (фильтр ru-*), если Microsoft добавит новые.
VOICES = [
    ("ru-RU-DmitryNeural", "Мужской — Дмитрий (по умолчанию для «м»)"),
    ("ru-RU-SvetlanaNeural", "Женский — Светлана (по умолчанию для «ж»)"),
]


def extra_ru_voices():
    """Дополнительные русские голоса из установленной edge-tts (кэшируем)."""
    global _EXTRA_CACHE
    if _EXTRA_CACHE is not None:
        return _EXTRA_CACHE
    try:
        import asyncio
        import edge_tts
        known = {v for v, _ in VOICES}
        items = asyncio.run(edge_tts.list_voices())
        _EXTRA_CACHE = [(v["ShortName"], f"Русский — {v.get('Gender','?')} {v['ShortName'].split('-')[-1]}")
                        for v in items
                        if v["ShortName"].startswith("ru-") and v["ShortName"] not in known]
    except Exception:
        _EXTRA_CACHE = []
    return _EXTRA_CACHE


_EXTRA_CACHE = None
DEFAULT_MALE = "ru-RU-DmitryNeural"
DEFAULT_FEMALE = "ru-RU-SvetlanaNeural"

_lock = threading.Lock()  # одна генерация за раз — бережём бесплатный сервис


def resolve_voice(agent):
    """Голос агента: выбранный в карточке или по умолчанию по полу."""
    if agent and (agent.get("voice") or "").strip():
        return agent["voice"].strip()
    return DEFAULT_FEMALE if (agent and agent.get("gender") == "ж") else DEFAULT_MALE


def _key(voice, text):
    return hashlib.sha256(f"{voice}|{text}".encode("utf-8")).hexdigest()


async def _synthesize(voice, text):
    import edge_tts
    buf = bytearray()
    com = edge_tts.Communicate(text[:700], voice)
    async for chunk in com.stream():
        if chunk.get("type") == "audio":
            buf.extend(chunk["data"])
    return bytes(buf)


def get_audio(voice, text):
    """Вернуть mp3 (bytes) для пары голос+текст. Кэш — в SQLite."""
    text = (text or "").strip()
    if not text:
        return None
    h = _key(voice, text)
    cached = db.tts_get(h)
    if cached:
        return cached
    with _lock:
        cached = db.tts_get(h)  # могли сгенерировать, пока ждали блокировку
        if cached:
            return cached
        try:
            audio = asyncio.run(_synthesize(voice, text))
        except Exception as e:
            print(f"[tts] не удалось озвучить ({e})", flush=True)
            return None
        if audio:
            db.tts_put(h, voice, text[:300], audio)
        return audio

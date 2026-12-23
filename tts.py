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

VOICES = [
    ("ru-RU-DmitryNeural", "Мужской — Дмитрий (по умолчанию для «м»)"),
    ("ru-RU-SvetlanaNeural", "Женский — Светлана (по умолчанию для «ж»)"),
    ("ru-RU-DaryaVivasoftA", "Женский — Дарья (альтернативный)"),
    ("uk-UA-PolinaNeural", "Украинский — Полина (экзотика)"),
]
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

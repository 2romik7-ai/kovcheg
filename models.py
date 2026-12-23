# -*- coding: utf-8 -*-
"""КОВЧЕГ — модели. Читает models.yaml, умеет добавлять/удалять модели,
переключать пресеты (OpenRouter / Ollama) и обращаться к OpenAI-совместимому API."""
import json
import os
import threading
import time
import requests
import yaml

HERE = os.path.dirname(os.path.abspath(__file__))
MODELS_FILE = os.path.join(HERE, "models.yaml")
# Файл с ключами (не хранится в git). Можно задать через переменную окружения.
SECRETS_FILE = os.environ.get("KOVCHEG_SECRETS", os.path.join(HERE, "secrets.yaml"))
_lock = threading.Lock()


def _load_secrets():
    """Ключи вне репозитория: secrets.yaml + переменные окружения."""
    sec = {}
    # 1) секреты из файла
    try:
        with open(SECRETS_FILE, encoding="utf-8") as f:
            s = yaml.safe_load(f) or {}
        for name, p in (s.get("presets") or {}).items():
            if isinstance(p, dict):
                sec[name] = {"api_key": p.get("api_key"), "base_url": p.get("base_url")}
    except Exception:
        pass
    # 2) переменные окружения имеют приоритет над файлом
    env_map = {
        "openrouter": ("OPENROUTER_API_KEY", "OPENROUTER_BASE_URL"),
        "ollama": ("OLLAMA_API_KEY", "OLLAMA_BASE_URL"),
    }
    for name, (kvar, urivar) in env_map.items():
        kv, uv = os.environ.get(kvar), os.environ.get(urivar)
        if kv or uv:
            d = sec.setdefault(name, {})
            if kv:
                d["api_key"] = kv.strip()
            if uv:
                d["base_url"] = uv.strip()
    return sec


def _apply_secrets(data):
    """Подмешивает ключи из secrets.yaml / ENV в данные models.yaml (в память)."""
    sec = _load_secrets()
    for name, vals in sec.items():
        p = data["presets"].setdefault(name, {})
        if vals.get("api_key"):
            p["api_key"] = vals["api_key"]
        if vals.get("base_url"):
            p["base_url"] = vals["base_url"]
    return data

DEFAULT_PRESETS = {
    "openrouter": {
        "base_url": "https://openrouter.ai/api/v1",
        "api_key": "ВСТАВЬТЕ_СЮДА_ВАШ_КЛЮЧ",
    },
    "ollama": {
        "base_url": "http://localhost:11434/v1",
        "api_key": "ollama",
    },
}


def load():
    with _lock:
        try:
            with open(MODELS_FILE, encoding="utf-8") as f:
                data = yaml.safe_load(f) or {}
        except Exception:
            data = {}
        data.setdefault("active_preset", "openrouter")
        data.setdefault("presets", dict(DEFAULT_PRESETS))
        data.setdefault("models", [])
        _apply_secrets(data)   # ключи из secrets.yaml / ENV (models.yaml не трогаем)
        return data


def save(data):
    """Пишет models.yaml БЕЗ ключей: секреты живут в secrets.yaml / ENV."""
    with _lock:
        clean = json.loads(json.dumps(data, ensure_ascii=False))  # копия
        sec = _load_secrets()
        for name, p in (clean.get("presets") or {}).items():
            if not isinstance(p, dict):
                continue
            real = (sec.get(name) or {}).get("api_key")
            if real and p.get("api_key") == real:
                # ключ пришёл из секретов — в models.yaml пишем заглушку
                p["api_key"] = DEFAULT_PRESETS.get(name, {}).get("api_key", "")
            elif name in DEFAULT_PRESETS and p.get("api_key") == DEFAULT_PRESETS[name].get("api_key"):
                pass  # заглушка/ollama — оставляем как есть
            else:
                # пользователь ввёл ключ через UI — переносим в secrets.yaml,
                # в models.yaml оставляем заглушку
                s = sec.setdefault(name, {})
                s["api_key"] = p.get("api_key")
                p["api_key"] = DEFAULT_PRESETS.get(name, {}).get("api_key", "")
        with open(SECRETS_FILE, "w", encoding="utf-8") as f:
            yaml.safe_dump({"presets": sec}, f, allow_unicode=True, sort_keys=False)
        with open(MODELS_FILE, "w", encoding="utf-8") as f:
            yaml.safe_dump(clean, f, allow_unicode=True, sort_keys=False)


def get_model(model_id):
    d = load()
    for m in d["models"]:
        if m.get("id") == model_id:
            return m
    return None


def list_models():
    return load()["models"]


def add_model(mid, name, preset, model):
    d = load()
    d["models"] = [m for m in d["models"] if m.get("id") != mid]
    d["models"].append({"id": mid, "name": name, "preset": preset, "model": model})
    save(d)


def remove_model(mid):
    d = load()
    d["models"] = [m for m in d["models"] if m.get("id") != mid]
    save(d)


def set_active_preset(preset):
    d = load()
    d["active_preset"] = preset
    save(d)


def update_preset(preset, base_url=None, api_key=None):
    d = load()
    p = d["presets"].setdefault(preset, {})
    if base_url is not None:
        p["base_url"] = base_url
    if api_key is not None:
        p["api_key"] = api_key
    save(d)


def _resolve(model_id):
    """Возвращает (base_url, api_key, model_name) для агента."""
    d = load()
    m = get_model(model_id) or (d["models"][0] if d["models"] else None)
    if m is None:
        raise RuntimeError("Нет ни одной модели. Добавьте модель на странице «Модели».")
    preset = m.get("preset") or d.get("active_preset", "openrouter")
    # если запрошен другой активный пресет — перекрываем url/key текущим активным?
    # Нет: модель жёстко привязана к своему пресету, но ключ берём из presets.
    p = d["presets"].get(preset) or d["presets"].get(d.get("active_preset"), {})
    base_url = (p.get("base_url") or "").rstrip("/")
    api_key = p.get("api_key") or "none"
    return base_url, api_key, m["model"], m.get("name", m["model"])


def chat(model_id, system_prompt, user_prompt, temperature=0.9, max_tokens=800):
    """Один запрос к LLM (с надёжностью из чек-листа п.6).

    - таймаут вызова 60 сек — один тормозящий агент не блокирует остальных;
    - HTTP 429 / сетевой таймаут: ждём 5 сек и пробуем ещё ОДИН раз;
    - после неудачи бросаем исключение — движок напишет «💨 промолчал».
    Возвращает текст ответа (или None, если модель вернула пустое поле).
    """
    base_url, api_key, model_name, _ = _resolve(model_id)
    if "ВСТАВЬТЕ" in api_key or not api_key:
        raise RuntimeError("Не вставлен ключ API. Откройте страницу «Модели» и вставьте ключ OpenRouter.")
    # заголовок должен быть ASCII (в ключе могут быть не-ASCII символы до замены)
    api_key = api_key.encode("utf-8", "ignore").decode("ascii", "ignore") or "none"
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
    body = {
        "model": model_name,
        "messages": [{"role": "system", "content": system_prompt},
                     {"role": "user", "content": user_prompt}],
        "temperature": temperature,
        "max_tokens": max_tokens,
    }
    last_err = None
    for attempt in range(2):
        try:
            r = requests.post(f"{base_url}/chat/completions", json=body, headers=headers, timeout=60)
            if r.status_code == 429 and attempt == 0:
                time.sleep(5)          # лимит запросов — подождать и повторить один раз
                continue
            r.raise_for_status()
            j = r.json()
            return j["choices"][0]["message"]["content"]
        except requests.exceptions.Timeout as e:
            last_err = e
            if attempt == 0:
                time.sleep(5)
                continue
        except requests.exceptions.HTTPError as e:
            if e.response is not None and e.response.status_code == 429 and attempt == 0:
                last_err = e
                time.sleep(5)
                continue
            raise
        except Exception as e:
            last_err = e
            if attempt == 0:
                time.sleep(5)
                continue
    raise RuntimeError(f"Модель не ответила (429/таймаут, повтор не помог): {last_err}")


def check_connection(model_id):
    """Проверка связи. Возвращает (ok, текст)."""
    try:
        ans = chat(model_id, "Ответь ровно одно слово: ОК", "Проверка связи",
                   temperature=0, max_tokens=10)
        return True, f"Связь есть. Модель ответила: {ans.strip()[:80]}"
    except Exception as e:
        return False, f"Не удалось связаться: {e}"

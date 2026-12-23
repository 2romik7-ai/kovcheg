# -*- coding: utf-8 -*-
"""КОВЧЕГ — песочница. Файловые операции агентов разрешены ТОЛЬКО
внутри папки sandbox/. Команды выполняются только внутри этой папки."""
import os
import shlex
import subprocess

HERE = os.path.dirname(os.path.abspath(__file__))
SANDBOX = os.environ.get("KOVCHEG_SANDBOX", os.path.join(HERE, "sandbox"))
os.makedirs(SANDBOX, exist_ok=True)

MAX_FILE = 20000  # байт


def _safe_path(name):
    """Путь только внутри sandbox, выход наружу запрещён."""
    name = (name or "").strip().lstrip("/\\")
    full = os.path.realpath(os.path.join(SANDBOX, name))
    if not full.startswith(os.path.realpath(SANDBOX) + os.sep) and full != os.path.realpath(SANDBOX):
        raise ValueError("Выход за пределы песочницы запрещён")
    return full


def write_file(name, content):
    p = _safe_path(name)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8") as f:
        f.write(str(content)[:MAX_FILE])
    return f"Файл '{name}' сохранён в песочнице."


def read_file(name):
    p = _safe_path(name)
    if not os.path.exists(p):
        return f"Файла '{name}' нет. Есть вот что: {', '.join(list_files())}"
    with open(p, encoding="utf-8", errors="replace") as f:
        return f.read()[:MAX_FILE]


def list_files():
    out = []
    for root, _, files in os.walk(SANDBOX):
        for fn in files:
            if fn == ".gitkeep":
                continue
            rel = os.path.relpath(os.path.join(root, fn), SANDBOX)
            out.append(rel.replace("\\", "/"))
    return sorted(out)


ALLOWED_CMDS = {"ls", "dir", "cat", "type", "echo", "pwd", "find", "grep", "head", "tail"}


def run_command(cmdline):
    """Разрешены только простые команды для чтения, и только внутри sandbox."""
    try:
        parts = shlex.split(cmdline)
    except ValueError:
        return "Не удалось разобрать команду."
    if not parts or parts[0].lower() not in ALLOWED_CMDS:
        allowed = ", ".join(sorted(ALLOWED_CMDS))
        return f"Команда запрещена. Разрешены только: {allowed}"
    if any(x in cmdline for x in ("..", ">", ";", "|", "&")):
        return "Опасные символы в команде запрещены."
    try:
        r = subprocess.run(parts, cwd=SANDBOX, capture_output=True, text=True, timeout=10)
        return (r.stdout or "")[:4000] + (("\nSTDERR: " + r.stderr[:500]) if r.stderr else "")
    except Exception as e:
        return f"Ошибка выполнения: {e}"

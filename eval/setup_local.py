"""Подготовить локальную Qwen и проверить генерацию без базы проекта."""
import json
import os
import shutil
import subprocess
import sys
import time
from http.client import HTTPException
from urllib.error import HTTPError, URLError
from urllib.request import ProxyHandler, Request, build_opener

HOST = "http://127.0.0.1:11434"
MODEL = "qwen3:8b"
api = build_opener(ProxyHandler({}))


def request(path, body=None):
    data = json.dumps(body).encode() if body is not None else None
    req = Request(HOST + path, data=data, headers={"Content-Type": "application/json"})
    try:
        with api.open(req, timeout=300 if body else 3) as response:
            return json.load(response)
    except HTTPError as exc:
        raise ValueError(f"Ollama HTTP {exc.code} — {exc.read(500).decode(errors='replace')}") from exc


def installed():
    models = request("/api/tags")["models"]
    return any(MODEL in (m.get("name"), m.get("model")) and m.get("digest") for m in models)


def executable():
    path = shutil.which("ollama")
    if not path:
        raise ValueError("Установите Ollama с https://ollama.com/download и откройте новый терминал.")
    return path


def ensure_server(env):
    try:
        return installed()
    except (URLError, ConnectionError):
        print("Запускаю Ollama в фоне на", HOST, flush=True)
    flags = ({"creationflags": subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP}
             if os.name == "nt" else {"start_new_session": True})
    process = subprocess.Popen([executable(), "serve"], env=env, stdin=subprocess.DEVNULL,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **flags)
    for _ in range(60):
        time.sleep(0.5)
        try:
            return installed()
        except (URLError, ConnectionError):
            if process.poll() is not None:
                break
    raise ValueError(f"Не удалось запустить Ollama на {HOST}. Проверьте порт и запустите ollama serve вручную.")


def main():
    env = dict(os.environ, OLLAMA_HOST=HOST)
    if not ensure_server(env):
        print("Загружаю", MODEL, "(около 5,2 ГБ)", flush=True)
        subprocess.run([executable(), "pull", MODEL], env=env, check=True)
        if not installed():
            raise ValueError(f"После загрузки {MODEL} отсутствует на {HOST}")
    print("Проверяю генерацию. Первый запуск может занять несколько минут.", flush=True)
    result = request("/api/chat", {
        "model": MODEL, "stream": False, "think": False,
        "messages": [{"role": "user", "content": "Ответь одним словом OK"}],
        "options": {"num_ctx": 8192, "num_predict": 16, "temperature": 0},
    })
    if not result.get("done") or not result["message"]["content"].strip():
        raise ValueError("Модель не вернула завершённый ответ.")
    print(f"Готово. {MODEL} отвечает на {HOST}")


if __name__ == "__main__":
    try:
        main()
    except (OSError, HTTPException, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
        sys.exit(f"Ошибка подготовки локальной Qwen — {exc}")

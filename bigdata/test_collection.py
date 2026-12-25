"""Проверка лимита и остановки --batch на локальном HTTP-сервере."""
import json
import subprocess
import sys
import tempfile
import threading
from collections import Counter
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path


class Handler(BaseHTTPRequestHandler):
    hits = Counter()

    def do_GET(self):
        self.hits[self.path] += 1
        if self.path == "/blocked":
            self.send_response(302)
            self.send_header("Location", "/showcaptcha")
            self.end_headers()
            return
        self.send_response(200)
        self.end_headers()
        self.wfile.write("<p>Ничего не найдено</p>".encode("utf-8"))

    def log_message(self, *_):
        pass


def test(binary, server, work):
    base = f"http://127.0.0.1:{server.server_port}"
    work.mkdir()
    config = work / "config.json"
    config.write_text(json.dumps({name: base + "/" + name for name in ("a", "b")}))
    command = [binary, "--batch", config, "--daily-limit"]

    def run(args):
        return subprocess.run(args, cwd=work, text=True, capture_output=True, timeout=15)

    first = run(command + ["1"])
    assert first.returncode == 1 and Handler.hits == {"/a": 1}, first
    (snapshot,) = (work / "snapshots/yandex").iterdir()
    assert json.loads((snapshot / "daily-requests.json").read_text()) == 1
    assert run(command + ["1"]).returncode == 1
    assert run(command[:3]).returncode == 1
    assert Handler.hits == {"/a": 1}
    resume = run(command + ["2"])
    assert resume.returncode == 0 and Handler.hits == {"/a": 1, "/b": 1}, resume
    assert run(command + ["2"]).returncode == 0
    assert json.loads((snapshot / "daily-requests.json").read_text()) == 2

    work = work.parent / "block"
    work.mkdir()
    config = work / "config.json"
    config.write_text(json.dumps({name: base + "/" + name for name in ("blocked", "next")}))
    command[2] = config
    assert run(command + ["2"]).returncode == 1
    assert run(command + ["2"]).returncode == 1
    assert Handler.hits == {"/a": 1, "/b": 1, "/blocked": 1}
    (snapshot,) = (work / "snapshots/yandex").iterdir()
    record = json.loads((snapshot / "result.json").read_text())["blocked"]
    assert record["status"] == "captcha"


if __name__ == "__main__":
    with HTTPServer(("127.0.0.1", 0), Handler) as server, tempfile.TemporaryDirectory() as work:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            test(Path(sys.argv[1]).resolve(), server, Path(work) / "quota")
        finally:
            server.shutdown()
    print("PASS дневной лимит, повторный запуск и остановка при перенаправлении на капчу")

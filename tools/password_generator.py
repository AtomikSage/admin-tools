# -*- coding: utf-8 -*-
"""
Генератор паролей — веб-версия на локальном сервере.
Запуск: двойной клик по файлу
Открыть: http://localhost:5001
"""
import json
import os
import secrets
import string
import sys
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def _hide_console() -> None:
    """На Windows прячет консольное окно — утилита живёт в браузере."""
    if sys.platform.startswith("win"):
        try:
            import ctypes
            ctypes.windll.user32.ShowWindow(ctypes.windll.kernel32.GetConsoleWindow(), 0)
        except Exception:
            pass

PORT = 5001
AMBIGUOUS = "l1IoO0"
HEARTBEAT_TIMEOUT_SEC = 15

# heartbeat: вкладка браузера стучится каждые 3 сек; нет стука — выключаемся
last_heartbeat = time.time()

HTML = """<!DOCTYPE html>
<html lang="ru"><head><meta charset="utf-8"><title>Генератор паролей</title>
<style>
  * { margin:0; padding:0; box-sizing:border-box; font-family:'Segoe UI',system-ui,sans-serif; }
  body {
    min-height:100vh; display:flex; align-items:center; justify-content:center;
    background: radial-gradient(1200px 600px at 20% 10%, #1b2a4a 0%, #0d1117 55%);
    color:#e6edf3; padding:24px;
  }
  .card {
    width:100%; max-width:640px; background:rgba(22,27,34,.85);
    border:1px solid #30363d; border-radius:16px; padding:32px;
    box-shadow:0 20px 60px rgba(0,0,0,.5); backdrop-filter:blur(8px);
  }
  h1 { font-size:24px; margin-bottom:4px; color:#79c0ff; }
  .sub { color:#8b949e; font-size:14px; margin-bottom:24px; }
  .result {
    background:#0d1117; border:1px solid #21262d; border-radius:10px;
    padding:18px; font-family:Consolas,monospace; font-size:20px; color:#3fb950;
    word-break:break-all; margin-bottom:8px; min-height:58px;
  }
  .badge { display:inline-block; padding:2px 10px; border-radius:999px; font-size:13px; margin-bottom:20px; }
  .badge.ok { background:rgba(46,160,67,.2); color:#3fb950; }
  .badge.warn { background:rgba(210,153,34,.2); color:#d29922; }
  .badge.err { background:rgba(248,81,73,.2); color:#f85149; }
  .row { margin-bottom:16px; }
  .row label { font-size:13px; color:#8b949e; text-transform:uppercase; letter-spacing:.5px; display:block; margin-bottom:8px; }
  input[type=range] { width:100%; accent-color:#1f6feb; }
  .lenval { color:#79c0ff; font-weight:600; }
  .checks { display:flex; flex-direction:column; gap:8px; margin-bottom:20px; }
  .checks label { font-size:14px; color:#c9d1d9; display:flex; gap:8px; align-items:center; cursor:pointer; }
  .checks input { accent-color:#1f6feb; width:16px; height:16px; }
  .actions { display:flex; gap:12px; }
  button {
    flex:1; padding:14px 18px; border:none; border-radius:10px; font-size:15px;
    font-weight:600; cursor:pointer; transition:.15s; color:#fff;
  }
  .btn-gen { background:linear-gradient(135deg,#1f6feb,#388bfd); }
  .btn-gen:hover { background:linear-gradient(135deg,#388bfd,#58a6ff); }
  .btn-copy { background:#21262d; border:1px solid #30363d; color:#c9d1d9; }
  .btn-copy:hover { background:#30363d; }
</style></head><body>
<div class="card">
  <h1>Генератор паролей</h1>
  <div class="sub">Криптостойкие пароли на secrets — всё локально, без сторонних библиотек</div>
  <div class="result" id="pwd">—</div>
  <span class="badge ok" id="strength">—</span>
  <div class="row">
    <label>Длина: <span class="lenval" id="lenval">16</span></label>
    <input type="range" id="len" min="4" max="64" value="16" oninput="gen()">
  </div>
  <div class="checks">
    <label><input type="checkbox" id="digits" checked onchange="gen()"> Цифры (0-9)</label>
    <label><input type="checkbox" id="symbols" checked onchange="gen()"> Символы (!@#$%^&*...)</label>
    <label><input type="checkbox" id="noamb" checked onchange="gen()"> Без похожих символов (l, 1, I, O, 0)</label>
  </div>
  <div class="actions">
    <button class="btn-gen" onclick="gen()">Сгенерировать</button>
    <button class="btn-copy" onclick="copyPwd()">Копировать</button>
  </div>
</div>
<script>
async function gen(){
  const p=new URLSearchParams({
    len:document.getElementById('len').value,
    digits:document.getElementById('digits').checked,
    symbols:document.getElementById('symbols').checked,
    noamb:document.getElementById('noamb').checked});
  document.getElementById('lenval').textContent=document.getElementById('len').value;
  const r=await(await fetch('/api/gen?'+p)).json();
  document.getElementById('pwd').textContent=r.password||'—';
  const b=document.getElementById('strength');
  b.textContent=r.label;b.className='badge '+r.cls;
}
async function copyPwd(){
  const t=document.getElementById('pwd').textContent;
  if(t&&t!=='—'){await navigator.clipboard.writeText(t);
    const b=document.getElementById('strength');b.textContent=b.textContent.replace(' ✓ скопировано','')+' ✓ скопировано';}
}
gen();
setInterval(()=>fetch('/api/heartbeat'),3000);
</script></body></html>"""


def generate(length, use_digits, use_symbols, exclude_ambiguous):
    alphabet = string.ascii_letters
    if use_digits:
        alphabet += string.digits
    if use_symbols:
        alphabet += "!@#$%^&*()-_=+"
    if exclude_ambiguous:
        alphabet = "".join(c for c in alphabet if c not in AMBIGUOUS)
    if not alphabet:
        return None
    return "".join(secrets.choice(alphabet) for _ in range(length))


def strength(length, use_digits, use_symbols):
    score = length // 4 + int(use_digits) + int(use_symbols)
    if score <= 2:
        return "Слабый", "err"
    if score <= 4:
        return "Средний", "warn"
    return "Надёжный", "ok"


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _send(self, body, ctype="text/html; charset=utf-8"):
        data = body.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path == "/api/heartbeat":
            global last_heartbeat
            last_heartbeat = time.time()
            self._send("{}", "application/json")
        elif self.path == "/" or self.path.startswith("/?"):
            self._send(HTML)
        elif self.path.startswith("/api/gen"):
            from urllib.parse import urlparse, parse_qs
            q = parse_qs(urlparse(self.path).query)
            length = int(q.get("len", ["16"])[0])
            digits = q.get("digits", ["true"])[0] == "true"
            symbols = q.get("symbols", ["true"])[0] == "true"
            noamb = q.get("noamb", ["true"])[0] == "true"
            pwd = generate(max(4, min(64, length)), digits, symbols, noamb)
            label, cls = strength(length, digits, symbols)
            if pwd is None:
                self._send(json.dumps({"password": "", "label": "Включите хотя бы один набор", "cls": "err"}, ensure_ascii=False), "application/json; charset=utf-8")
            else:
                self._send(json.dumps({"password": pwd, "label": f"Надёжность: {label}", "cls": cls}, ensure_ascii=False), "application/json; charset=utf-8")
        else:
            self.send_error(404)


if __name__ == "__main__":
    _hide_console()
    print(f"Генератор паролей: http://localhost:{PORT}")
    if not os.environ.get("EMBEDDED"):
        webbrowser.open(f"http://localhost:{PORT}")

    def watchdog():
        while True:
            time.sleep(3)
            if time.time() - last_heartbeat > HEARTBEAT_TIMEOUT_SEC:
                os._exit(0)

    threading.Thread(target=watchdog, daemon=True).start()
    ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()

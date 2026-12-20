# -*- coding: utf-8 -*-
"""
Service Watchdog — мониторинг служб Windows с автоперезапуском при падении.
Веб-интерфейс: http://localhost:5021
Закрыли вкладку — утилита выключается сама (heartbeat, ~15 сек).
"""
import ctypes
import json
import os
import subprocess
import sys
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT = 5021
HEARTBEAT_TIMEOUT_SEC = 120  # фоновые вкладки Chrome стучатся реже — даём запас
last_heartbeat = time.time()
CHECK_INTERVAL_SEC = 5

DATA_DIR = os.path.dirname(os.path.abspath(__file__))
WATCH_FILE = os.path.join(DATA_DIR, "watchdog_services.json")

state = {"watching": [], "log": []}
state_lock = threading.Lock()
stop_event = threading.Event()


def hide_console():
    if sys.platform.startswith("win"):
        try:
            ctypes.windll.user32.ShowWindow(ctypes.windll.kernel32.GetConsoleWindow(), 0)
        except Exception:
            pass


def run_hidden(args, timeout=60):
    r = subprocess.run(args, capture_output=True, text=True, encoding="cp866",
                       errors="replace", timeout=timeout,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return r.returncode, (r.stdout + r.stderr)


def log(msg):
    with state_lock:
        stamp = time.strftime("%H:%M:%S")
        state["log"].append(f"[{stamp}] {msg}")
        state["log"] = state["log"][-400:]


def load_watch():
    try:
        with open(WATCH_FILE, encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:
        return []


def save_watch(items):
    with open(WATCH_FILE, "w", encoding="utf-8") as fh:
        json.dump(items, fh, ensure_ascii=False, indent=2)


def service_status(name):
    """Статус службы: Running / Stopped / ... или None если нет такой."""
    ps = f"(Get-Service -Name '{name}' -ErrorAction SilentlyContinue).Status"
    code, out = run_hidden(["powershell", "-NoProfile", "-Command", ps], timeout=30)
    if code == 0 and out.strip():
        return out.strip().splitlines()[-1].strip()
    return None


def service_display_name(name):
    ps = f"(Get-Service -Name '{name}' -ErrorAction SilentlyContinue).DisplayName"
    _, out = run_hidden(["powershell", "-NoProfile", "-Command", ps], timeout=30)
    return out.strip().splitlines()[-1].strip() if out.strip() else ""


def search_services(query):
    ps = (f"Get-Service | Where-Object {{$_.Name -like '*{query}*' -or $_.DisplayName -like '*{query}*'}} | "
          "Select-Object -First 30 Name, DisplayName, Status | ConvertTo-Json -Compress")
    code, out = run_hidden(["powershell", "-NoProfile", "-Command", ps], timeout=60)
    if code != 0 or not out.strip():
        return []
    try:
        data = json.loads(out)
        if isinstance(data, dict):
            data = [data]
        return [{"name": t["Name"], "display": t.get("DisplayName", ""), "status": t.get("Status", "")}
                for t in data]
    except ValueError:
        return []


def service_action(name, action):
    """start / stop / restart через sc.exe (нужны права администратора)."""
    verbs = {"start": "start", "stop": "stop", "restart": None}
    if action == "restart":
        run_hidden(["sc", "stop", name], timeout=30)
        time.sleep(1)
        code, out = run_hidden(["sc", "start", name], timeout=30)
    elif action in verbs:
        code, out = run_hidden(["sc", verbs[action], name], timeout=30)
    else:
        return False, "Неизвестное действие"
    if code == 0:
        return True, f"{action}: {name} — ок"
    return False, f"sc {action}: {out.strip()[:200]} (возможно, нужны права администратора)"


def watchdog_loop():
    log("Сторожевой поток запущен (проверка каждые %d сек)" % CHECK_INTERVAL_SEC)
    while not stop_event.is_set():
        for item in load_watch():
            name = item.get("name")
            if not name:
                continue
            status = service_status(name)
            item["status"] = status
            if status and status != "Running":
                log(f"⚠ {name}: статус {status} — перезапускаю...")
                ok, msg = service_action(name, "start")
                log(("✔ " if ok else "✖ ") + msg)
        with state_lock:
            state["watching"] = load_watch()
        stop_event.wait(CHECK_INTERVAL_SEC)


HTML = r"""<!DOCTYPE html>
<html lang="ru"><head><meta charset="utf-8"><title>Service Watchdog</title>
<style>
  * { margin:0; padding:0; box-sizing:border-box; font-family:'Segoe UI',system-ui,sans-serif; }
  body { min-height:100vh; background: radial-gradient(1200px 600px at 20% 10%, #1b2a4a 0%, #0d1117 55%); color:#e6edf3; padding:24px; display:flex; justify-content:center; }
  .wrap { width:100%; max-width:900px; }
  .card { background:rgba(22,27,34,.92); border:1px solid #30363d; border-radius:16px; padding:28px; box-shadow:0 20px 60px rgba(0,0,0,.5); backdrop-filter:blur(8px); margin-bottom:16px; overflow:hidden; }
  h1 { font-size:22px; color:#79c0ff; margin-bottom:4px; }
  h2 { font-size:16px; color:#79c0ff; margin-bottom:12px; }
  .sub { color:#8b949e; font-size:13px; margin-bottom:20px; }
  input[type=text] { width:100%; padding:9px 12px; background:#0d1117; border:1px solid #30363d; border-radius:8px; color:#e6edf3; font-size:14px; margin-bottom:10px; }
  input[type=text]:focus { outline:none; border-color:#388bfd; }
  button.go { padding:10px 20px; border:none; border-radius:10px; font-size:14px; font-weight:600; cursor:pointer; color:#fff; background:linear-gradient(135deg,#1f6feb,#388bfd); }
  button.go:hover { background:linear-gradient(135deg,#388bfd,#58a6ff); }
  .msg { font-size:13.5px; margin-top:8px; min-height:18px; }
  .msg.ok { color:#3fb950; } .msg.err { color:#f85149; }
  table { width:100%; border-collapse:collapse; font-size:13px; table-layout:fixed; }
  th { text-align:left; color:#8b949e; font-weight:600; font-size:11.5px; text-transform:uppercase; letter-spacing:.5px; padding:8px 6px; border-bottom:1px solid #30363d; }
  th:nth-child(1) { width:20%; } th:nth-child(2) { width:32%; } th:nth-child(3) { width:80px; }
  td { padding:7px 6px; border-bottom:1px solid #21262d; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
  td.mono { font-family:Consolas,monospace; font-size:12.5px; }
  tr:hover td { background:rgba(31,111,235,.06); }
  td button { padding:4px 10px; font-size:12.5px; background:#21262d; border:1px solid #30363d; color:#c9d1d9; border-radius:7px; cursor:pointer; margin-right:4px; }
  td button:hover { border-color:#58a6ff; color:#fff; }
  .Running { color:#3fb950; font-weight:600; } .Stopped { color:#f85149; font-weight:600; } .other { color:#d29922; }
  .log { background:#010409; border:1px solid #30363d; border-radius:8px; padding:12px; font-family:Consolas,monospace; font-size:12px; color:#7ee787; max-height:200px; overflow:auto; white-space:pre-wrap; }
  .empty { color:#8b949e; text-align:center; padding:18px; }
</style></head><body>
<div class="wrap">
<div class="card">
  <h1>Service Watchdog</h1>
  <div class="sub">Следит за выбранными службами и поднимает их при падении · всё локально (127.0.0.1)</div>
  <input type="text" id="q" placeholder="Поиск службы (например, w3svc, spooler, mysql)..." oninput="debouncedSearch()">
  <div id="search-out"></div>
  <div class="msg" id="msg"></div>
</div>
<div class="card">
  <h2>Под наблюдением</h2>
  <div id="watch-out"><div class="empty">Пусто — найдите службу выше и добавьте</div></div>
</div>
<div class="card">
  <h2>Журнал</h2>
  <div class="log" id="log">Готов к работе.&#10;</div>
</div>
</div>
<script>
let debounce = null;
function debouncedSearch(){ clearTimeout(debounce); debounce = setTimeout(search, 350); }
async function search(){
  const q = document.getElementById('q').value.trim();
  const box = document.getElementById('search-out');
  if(!q){ box.innerHTML = ''; return; }
  const r = await (await fetch('/api/search', {method:'POST', headers:{'Content-Type':'application/json'},
    body: JSON.stringify({q})})).json();
  if(!r.services.length){ box.innerHTML = '<div class="empty">Не найдено</div>'; return; }
  box.innerHTML = '<table><tr><th>Служба</th><th>Название</th><th>Статус</th><th></th></tr>' +
    r.services.map(s => `<tr><td class="mono">${s.name}</td><td>${esc(s.display)}</td>` +
      `<td class="${s.status}">${s.status}</td>` +
      `<td><button onclick="add('${s.name}')">Наблюдать</button></td></tr>`).join('') + '</table>';
}
function esc(s){ return (s||'').replace(/&/g,'&amp;').replace(/</g,'&lt;'); }
async function add(name){
  await fetch('/api/watch/add', {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify({name})});
  document.getElementById('msg').textContent = 'Добавлено: ' + name;
  document.getElementById('msg').className = 'msg ok';
  refresh();
}
async function remove_(name){
  await fetch('/api/watch/remove', {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify({name})});
  refresh();
}
async function action(name, act){
  const r = await (await fetch('/api/service/action', {method:'POST', headers:{'Content-Type':'application/json'},
    body: JSON.stringify({name, action: act})})).json();
  const m = document.getElementById('msg');
  m.textContent = r.message; m.className = 'msg ' + (r.ok ? 'ok' : 'err');
  refresh();
}
async function refresh(){
  const r = await (await fetch('/api/status')).json();
  const box = document.getElementById('watch-out');
  if(!r.watching.length){ box.innerHTML = '<div class="empty">Пусто — найдите службу выше и добавьте</div>'; }
  else {
    box.innerHTML = '<table><tr><th>Служба</th><th>Название</th><th>Статус</th><th></th></tr>' +
      r.watching.map(s => `<tr><td class="mono">${s.name}</td><td>${esc(s.display||'')}</td>` +
        `<td class="${s.status||'other'}">${s.status||'...'}</td>` +
        `<td><button onclick="action('${s.name}','start')">Старт</button>` +
        `<button onclick="action('${s.name}','stop')">Стоп</button>` +
        `<button onclick="action('${s.name}','restart')">Рестарт</button>` +
        `<button onclick="remove_('${s.name}')">Убрать</button></td></tr>`).join('') + '</table>';
  }
  document.getElementById('log').textContent = r.log.join('\n');
  document.getElementById('log').scrollTop = 1e9;
}
refresh();
setInterval(refresh, 5000);
setInterval(()=>fetch('/api/heartbeat'), 3000);
document.addEventListener('visibilitychange', ()=>{ if(!document.hidden) fetch('/api/heartbeat'); });
</script></body></html>"""


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, data, ctype="application/json; charset=utf-8"):
        if isinstance(data, str):
            data = data.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _json(self, obj):
        self._send(json.dumps(obj, ensure_ascii=False))

    def _body(self):
        n = int(self.headers.get("Content-Length", 0) or 0)
        return json.loads(self.rfile.read(n).decode("utf-8")) if n else {}

    def do_GET(self):
        global last_heartbeat
        path = self.path.split("?")[0]
        if path == "/":
            last_heartbeat = time.time()
            self._send(HTML, "text/html; charset=utf-8")
        elif path == "/api/heartbeat":
            last_heartbeat = time.time()
            self._json({"ok": True})
        elif path == "/api/status":
            with state_lock:
                self._json({"watching": state["watching"], "log": state["log"]})
        else:
            self.send_response(404)
            self.end_headers()

    def do_POST(self):
        path = self.path.split("?")[0]
        req = self._body()

        if path == "/api/search":
            q = req.get("q", "").strip().replace("'", "")
            self._json({"services": search_services(q) if q else []})

        elif path == "/api/watch/add":
            name = req.get("name", "").strip()
            items = load_watch()
            if name and not any(i["name"] == name for i in items):
                items.append({"name": name, "display": service_display_name(name),
                              "status": service_status(name)})
                save_watch(items)
                log(f"Добавлена под наблюдение: {name}")
                with state_lock:
                    state["watching"] = items
            self._json({"ok": True})

        elif path == "/api/watch/remove":
            name = req.get("name", "").strip()
            items = [i for i in load_watch() if i["name"] != name]
            save_watch(items)
            log(f"Снята с наблюдения: {name}")
            with state_lock:
                state["watching"] = items
            self._json({"ok": True})

        elif path == "/api/service/action":
            ok, msg = service_action(req.get("name", "").strip(), req.get("action", ""))
            log(("✔ " if ok else "✖ ") + msg)
            self._json({"ok": ok, "message": msg})

        else:
            self.send_response(404)
            self.end_headers()


def main():
    hide_console()
    if not os.environ.get("EMBEDDED"):
        webbrowser.open(f"http://localhost:{PORT}")

    def heartbeat_watchdog():
        while True:
            time.sleep(3)
            if time.time() - last_heartbeat > HEARTBEAT_TIMEOUT_SEC:
                os._exit(0)

    threading.Thread(target=heartbeat_watchdog, daemon=True).start()
    threading.Thread(target=watchdog_loop, daemon=True).start()
    ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()


if __name__ == "__main__":
    main()

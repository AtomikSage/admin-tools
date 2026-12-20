# -*- coding: utf-8 -*-
"""
Startup Manager — автозагрузка Windows: реестр, папка «Автозагрузка», планировщик.
Отключение/включение одним кликом (с бэкапом — всё обратимо).
Веб-интерфейс: http://localhost:5020
Закрыли вкладку — утилита выключается сама (heartbeat, ~15 сек).
"""
import ctypes
import json
import os
import re
import subprocess
import sys
import threading
import time
import webbrowser
import winreg
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT = 5020
HEARTBEAT_TIMEOUT_SEC = 15
last_heartbeat = time.time()

DATA_DIR = os.path.dirname(os.path.abspath(__file__))
BACKUP_FILE = os.path.join(DATA_DIR, "startup_backup.json")

REG_SPOTS = [
    ("HKCU Run", winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Run", False),
    ("HKCU RunOnce", winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\RunOnce", False),
    ("HKLM Run", winreg.HKEY_LOCAL_MACHINE, r"Software\Microsoft\Windows\CurrentVersion\Run", True),
    ("HKLM RunOnce", winreg.HKEY_LOCAL_MACHINE, r"Software\Microsoft\Windows\CurrentVersion\RunOnce", True),
    ("HKLM Run (32-bit)", winreg.HKEY_LOCAL_MACHINE, r"Software\WOW6432Node\Microsoft\Windows\CurrentVersion\Run", True),
]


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


def startup_dirs():
    dirs = []
    try:
        user = subprocess.run(["powershell", "-NoProfile", "-Command",
                               "[Environment]::GetFolderPath('Startup')"],
                              capture_output=True, text=True,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout.strip()
        common = r"C:\ProgramData\Microsoft\Windows\Start Menu\Programs\Startup"
        if user:
            dirs.append(("Папка (пользователь)", user))
        if os.path.isdir(common):
            dirs.append(("Папка (все пользователи)", common))
    except Exception:
        pass
    return dirs


def load_backup():
    try:
        with open(BACKUP_FILE, encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:
        return {"registry": [], "files": []}


def save_backup(b):
    with open(BACKUP_FILE, "w", encoding="utf-8") as fh:
        json.dump(b, fh, ensure_ascii=False, indent=2)


def list_items():
    """Все элементы автозагрузки: registry / folder / task."""
    items = []
    backup = load_backup()

    # --- реестр ---
    for spot_name, hive, path, is_machine in REG_SPOTS:
        try:
            with winreg.OpenKey(hive, path, 0, winreg.KEY_READ) as key:
                i = 0
                while True:
                    try:
                        name, value, _ = winreg.EnumValue(key, i)
                        items.append({
                            "id": f"reg|{spot_name}|{name}",
                            "kind": "registry", "spot": spot_name,
                            "name": name, "command": value, "enabled": True,
                        })
                        i += 1
                    except OSError:
                        break
        except OSError:
            pass

    # отключённые из реестра (бэкап)
    for rec in backup["registry"]:
        items.append({
            "id": f"regoff|{rec['spot']}|{rec['name']}",
            "kind": "registry", "spot": rec["spot"] + " (отключено)",
            "name": rec["name"], "command": rec["command"], "enabled": False,
        })

    # --- папки автозагрузки ---
    for spot_name, folder in startup_dirs():
        try:
            for fn in sorted(os.listdir(folder)):
                full = os.path.join(folder, fn)
                disabled = fn.lower().endswith(".disabled")
                items.append({
                    "id": f"file|{full}",
                    "kind": "folder", "spot": spot_name,
                    "name": fn[:-9] if disabled else fn,
                    "command": full, "enabled": not disabled,
                })
        except OSError:
            pass

    # --- планировщик (только пользовательские задачи) ---
    ps = ("Get-ScheduledTask | Where-Object {$_.TaskPath -notlike '\\Microsoft*'} | "
          "Select-Object TaskName, TaskPath, State | ConvertTo-Json -Compress")
    code, out = run_hidden(["powershell", "-NoProfile", "-Command", ps], timeout=60)
    if code == 0 and out.strip():
        try:
            data = json.loads(out)
            if isinstance(data, dict):
                data = [data]
            for t in data:
                full_name = (t.get("TaskPath", "\\") + t.get("TaskName", ""))
                items.append({
                    "id": f"task|{full_name}",
                    "kind": "task", "spot": "Планировщик",
                    "name": t.get("TaskName", ""), "command": full_name,
                    "enabled": t.get("State") != "Disabled",
                })
        except ValueError:
            pass

    return items


def set_enabled(item_id, enable):
    """Включает/выключает элемент. Возвращает (ok, message)."""
    kind, _, rest = item_id.partition("|")
    try:
        if kind == "reg" and not enable:
            spot, _, name = rest.partition("|")
            spot_info = next((s for s in REG_SPOTS if s[0] == spot), None)
            if not spot_info:
                return False, "Неизвестный раздел"
            _, hive, path, _ = spot_info
            with winreg.OpenKey(hive, path, 0, winreg.KEY_ALL_ACCESS) as key:
                value, _ = winreg.QueryValueEx(key, name)
                winreg.DeleteValue(key, name)
            b = load_backup()
            b["registry"] = [r for r in b["registry"] if not (r["spot"] == spot and r["name"] == name)]
            b["registry"].append({"spot": spot, "name": name, "command": value})
            save_backup(b)
            return True, f"«{name}» отключено (сохранено в бэкап)"

        if kind == "regoff" and enable:
            spot, _, name = rest.partition("|")
            spot = spot.replace(" (отключено)", "")
            spot_info = next((s for s in REG_SPOTS if s[0] == spot), None)
            b = load_backup()
            rec = next((r for r in b["registry"] if r["spot"] == spot and r["name"] == name), None)
            if not spot_info or not rec:
                return False, "Запись бэкапа не найдена"
            _, hive, path, _ = spot_info
            with winreg.CreateKeyEx(hive, path, 0, winreg.KEY_ALL_ACCESS) as key:
                winreg.SetValueEx(key, name, 0, winreg.REG_SZ, rec["command"])
            b["registry"] = [r for r in b["registry"] if not (r["spot"] == spot and r["name"] == name)]
            save_backup(b)
            return True, f"«{name}» включено обратно"

        if kind == "file":
            path = rest
            if enable and path.lower().endswith(".disabled"):
                os.rename(path, path[:-9])
                return True, "Файл возвращён в автозагрузку"
            if not enable and not path.lower().endswith(".disabled"):
                os.rename(path, path + ".disabled")
                return True, "Файл переименован в .disabled (не запустится)"
            return True, "Уже в нужном состоянии"

        if kind == "task":
            task = rest
            flag = "/enable" if enable else "/disable"
            code, out = run_hidden(["schtasks", "/change", "/tn", task, flag], timeout=30)
            if code == 0:
                return True, "Задача обновлена"
            return False, "schtasks: " + out.strip()[:200]
    except PermissionError:
        return False, "Нужны права администратора (запустите от имени администратора)"
    except OSError as exc:
        return False, str(exc)[:200]
    return False, "Неизвестная операция"


HTML = r"""<!DOCTYPE html>
<html lang="ru"><head><meta charset="utf-8"><title>Startup Manager</title>
<style>
  * { margin:0; padding:0; box-sizing:border-box; font-family:'Segoe UI',system-ui,sans-serif; }
  body { min-height:100vh; background: radial-gradient(1200px 600px at 20% 10%, #1b2a4a 0%, #0d1117 55%); color:#e6edf3; padding:24px; display:flex; justify-content:center; }
  .wrap { width:100%; max-width:900px; }
  .card { background:rgba(22,27,34,.92); border:1px solid #30363d; border-radius:16px; padding:28px; box-shadow:0 20px 60px rgba(0,0,0,.5); backdrop-filter:blur(8px); margin-bottom:16px; overflow:hidden; }
  h1 { font-size:22px; color:#79c0ff; margin-bottom:4px; }
  .sub { color:#8b949e; font-size:13px; margin-bottom:20px; }
  input[type=text] { width:100%; padding:9px 12px; background:#0d1117; border:1px solid #30363d; border-radius:8px; color:#e6edf3; font-size:14px; margin-bottom:12px; }
  input[type=text]:focus { outline:none; border-color:#388bfd; }
  button.go { padding:10px 20px; border:none; border-radius:10px; font-size:14px; font-weight:600; cursor:pointer; color:#fff; background:linear-gradient(135deg,#1f6feb,#388bfd); margin-right:8px; }
  button.go:hover { background:linear-gradient(135deg,#388bfd,#58a6ff); }
  .msg { font-size:13.5px; margin-top:10px; min-height:18px; }
  .msg.ok { color:#3fb950; } .msg.err { color:#f85149; }
  table { width:100%; border-collapse:collapse; font-size:13px; table-layout:fixed; }
  th { text-align:left; color:#8b949e; font-weight:600; font-size:11.5px; text-transform:uppercase; letter-spacing:.5px; padding:8px 6px; border-bottom:1px solid #30363d; }
  th:nth-child(1) { width:24%; } th:nth-child(2) { width:15%; } th:nth-child(4) { width:80px; } th:nth-child(5) { width:96px; }
  td { padding:7px 6px; border-bottom:1px solid #21262d; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
  td.cmd { font-family:Consolas,monospace; font-size:12px; color:#8b949e; }
  tr:hover td { background:rgba(31,111,235,.06); }
  .on { color:#3fb950; font-weight:600; } .off { color:#8b949e; }
  td button { padding:4px 12px; font-size:12.5px; background:#21262d; border:1px solid #30363d; color:#c9d1d9; border-radius:7px; cursor:pointer; }
  td button:hover { border-color:#58a6ff; color:#fff; }
  .spot { color:#79c0ff; font-size:12px; }
  .empty { color:#8b949e; text-align:center; padding:20px; }
</style></head><body>
<div class="wrap">
<div class="card">
  <h1>Startup Manager</h1>
  <div class="sub">Автозагрузка: реестр, папки, планировщик. Отключение обратимо · всё локально (127.0.0.1)</div>
  <input type="text" id="filter" placeholder="Фильтр по имени или команде..." oninput="render()">
  <button class="go" onclick="load()">Обновить список</button>
  <div class="msg" id="msg"></div>
</div>
<div class="card" id="out"><div class="empty">Загружаю...</div></div>
</div>
<script>
let ITEMS = [];
async function load(){
  const r = await (await fetch('/api/list')).json();
  ITEMS = r.items;
  render();
}
function render(){
  const f = document.getElementById('filter').value.toLowerCase();
  const items = ITEMS.filter(i => !f || i.name.toLowerCase().includes(f) || i.command.toLowerCase().includes(f));
  const box = document.getElementById('out');
  if(!items.length){ box.innerHTML = '<div class="empty">Ничего не найдено</div>'; return; }
  box.innerHTML = '<table><tr><th>Имя</th><th>Источник</th><th>Команда</th><th>Статус</th><th></th></tr>' +
    items.map(i => `<tr><td title="${esc(i.name)}">${esc(i.name)}</td><td class="spot">${i.spot}</td>` +
      `<td class="cmd" title="${esc(i.command)}">${esc(i.command)}</td>` +
      `<td class="${i.enabled?'on':'off'}">${i.enabled?'включено':'отключено'}</td>` +
      `<td><button onclick="toggle('${encodeURIComponent(i.id)}', ${!i.enabled})">${i.enabled?'Отключить':'Включить'}</button></td></tr>`).join('') + '</table>';
}
function esc(s){ return (s||'').replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/"/g,'&quot;'); }
async function toggle(id, enable){
  const r = await (await fetch('/api/toggle', {method:'POST', headers:{'Content-Type':'application/json'},
    body: JSON.stringify({id: decodeURIComponent(id), enable})})).json();
  const m = document.getElementById('msg');
  m.textContent = r.message; m.className = 'msg ' + (r.ok ? 'ok' : 'err');
  load();
}
load();
setInterval(()=>fetch('/api/heartbeat'), 3000);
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
        elif path == "/api/list":
            self._json({"items": list_items()})
        else:
            self.send_response(404)
            self.end_headers()

    def do_POST(self):
        path = self.path.split("?")[0]
        req = self._body()
        if path == "/api/toggle":
            ok, msg = set_enabled(req.get("id", ""), bool(req.get("enable")))
            self._json({"ok": ok, "message": msg})
        else:
            self.send_response(404)
            self.end_headers()


def main():
    hide_console()
    if not os.environ.get("EMBEDDED"):
        webbrowser.open(f"http://localhost:{PORT}")

    def watchdog():
        while True:
            time.sleep(3)
            if time.time() - last_heartbeat > HEARTBEAT_TIMEOUT_SEC:
                os._exit(0)

    threading.Thread(target=watchdog, daemon=True).start()
    ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()


if __name__ == "__main__":
    main()

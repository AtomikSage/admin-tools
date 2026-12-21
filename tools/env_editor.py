# -*- coding: utf-8 -*-
"""
Env Editor — редактор переменных окружения Windows (user/system):
просмотр, добавление, правка, удаление, спец-редактор PATH.
Веб-интерфейс: http://localhost:5023
Закрыли вкладку — утилита выключается сама (heartbeat, ~15 сек).
"""
import argparse
import ctypes
import json
import os
import sys
import threading
import time
import webbrowser
import winreg
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

DEFAULT_PORT = 5023
PORT = int(os.environ.get("EMBED_PORT", str(DEFAULT_PORT)))
HEARTBEAT_TIMEOUT_SEC = 15
last_heartbeat = time.time()

SYSTEM_KEY_PATH = r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment"


def hide_console():
    if sys.platform.startswith("win"):
        try:
            ctypes.windll.user32.ShowWindow(ctypes.windll.kernel32.GetConsoleWindow(), 0)
        except Exception:
            pass


def is_admin():
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def read_scope(scope):
    root = winreg.HKEY_CURRENT_USER if scope == "user" else winreg.HKEY_LOCAL_MACHINE
    path = "Environment" if scope == "user" else SYSTEM_KEY_PATH
    result = {}
    try:
        with winreg.OpenKey(root, path, 0, winreg.KEY_READ) as key:
            index = 0
            while True:
                try:
                    name, value, vtype = winreg.EnumValue(key, index)
                except OSError:
                    break
                result[name] = {
                    "value": value,
                    "expandable": vtype == winreg.REG_EXPAND_SZ,
                    "expanded": os.path.expandvars(value) if "%" in str(value) else value,
                }
                index += 1
    except OSError:
        pass
    return result


def write_var(scope, name, value, expandable=None):
    root = winreg.HKEY_CURRENT_USER if scope == "user" else winreg.HKEY_LOCAL_MACHINE
    path = "Environment" if scope == "user" else SYSTEM_KEY_PATH
    access = winreg.KEY_READ | winreg.KEY_SET_VALUE
    with winreg.OpenKey(root, path, 0, access) as key:
        if expandable is None:
            try:
                _, _, old_type = winreg.QueryValueEx(key, name)
                expandable = old_type == winreg.REG_EXPAND_SZ
            except OSError:
                expandable = "%" in value
        vtype = winreg.REG_EXPAND_SZ if expandable else winreg.REG_SZ
        winreg.SetValueEx(key, name, 0, vtype, value)
    broadcast_change()


def delete_var(scope, name):
    root = winreg.HKEY_CURRENT_USER if scope == "user" else winreg.HKEY_LOCAL_MACHINE
    path = "Environment" if scope == "user" else SYSTEM_KEY_PATH
    with winreg.OpenKey(root, path, 0, winreg.KEY_READ | winreg.KEY_SET_VALUE) as key:
        winreg.DeleteValue(key, name)
    broadcast_change()


def broadcast_change():
    """Сообщает запущенным программам, что переменные окружения изменились."""
    try:
        HWND_BROADCAST, WM_SETTINGCHANGE, SMTO_ABORTIFHUNG = 0xFFFF, 0x001A, 0x0002
        result = ctypes.c_ulong()
        ctypes.windll.user32.SendMessageTimeoutW(
            HWND_BROADCAST, WM_SETTINGCHANGE, 0, "Environment",
            SMTO_ABORTIFHUNG, 3000, ctypes.byref(result))
    except Exception:
        pass


def api_state():
    return {
        "user": read_scope("user"),
        "system": read_scope("system"),
        "admin": is_admin(),
    }


HTML = r"""<!DOCTYPE html>
<html lang="ru"><head><meta charset="utf-8"><title>Env Editor</title>
<style>
  * { margin:0; padding:0; box-sizing:border-box; font-family:'Segoe UI',system-ui,sans-serif; }
  body { background:#0d1117; color:#e6edf3; padding:24px; }
  .card { max-width:980px; margin:0 auto 16px; background:#161b22; border:1px solid #30363d; border-radius:12px; padding:20px 22px; }
  h1 { font-size:19px; color:#79c0ff; margin-bottom:4px; }
  .sub { color:#8b949e; font-size:13px; margin-bottom:14px; }
  label { display:block; font-size:12.5px; color:#8b949e; margin:12px 0 4px; }
  input[type=text], select { width:100%; background:#0d1117; border:1px solid #30363d; border-radius:8px; color:#e6edf3; padding:9px 12px; font-size:13.5px; outline:none; }
  input[type=text] { font-family:Consolas,monospace; }
  input[type=text]:focus, select:focus { border-color:#388bfd; }
  button { background:#21262d; color:#c9d1d9; border:1px solid #30363d; border-radius:8px; padding:8px 14px; font-size:13px; cursor:pointer; }
  button.go { background:#1f6feb; border-color:#388bfd; color:#fff; font-weight:600; }
  button.danger { color:#f85149; }
  button:hover { filter:brightness(1.15); }
  table { width:100%; border-collapse:collapse; margin-top:12px; font-size:12.5px; }
  th,td { text-align:left; padding:6px 8px; border-bottom:1px solid #21262d; vertical-align:top; word-break:break-all; }
  th { color:#8b949e; font-weight:600; font-size:11.5px; }
  .mono { font-family:Consolas,monospace; }
  .tabs { display:flex; gap:8px; margin-bottom:12px; }
  .tabs button.on { background:rgba(31,111,235,.15); border-color:#388bfd; color:#79c0ff; }
  .err { color:#f85149; font-size:13px; margin-top:10px; }
  .okbox { background:rgba(63,185,80,.12); border:1px solid #238636; color:#3fb950; border-radius:8px; padding:8px 12px; font-size:13px; margin-top:10px; }
  .warn { background:rgba(210,153,34,.12); border:1px solid #9e6a03; color:#d29922; border-radius:8px; padding:8px 12px; font-size:13px; margin-top:10px; }
  .row2 { display:grid; grid-template-columns:220px 1fr; gap:12px; }
  .pill { display:inline-block; background:#21262d; border:1px solid #30363d; border-radius:10px; padding:1px 8px; font-size:11px; }
  .exp { color:#8b949e; font-size:11.5px; }
  .editbox { background:#0d1117; border:1px solid #30363d; border-radius:8px; padding:12px; margin-top:12px; }
  .pathrow { display:flex; gap:8px; margin-top:6px; align-items:center; }
  .pathrow input { flex:1; }
  .pathlist { max-height:280px; overflow:auto; margin-top:8px; }
  .pathitem { display:flex; gap:8px; align-items:center; padding:5px 8px; border-bottom:1px solid #21262d; font-size:12.5px; }
  .pathitem span { flex:1; word-break:break-all; }
  .missing { color:#f85149; }
</style></head><body>

<div class="card">
  <h1>Переменные окружения</h1>
  <div class="sub">Изменения применяются сразу (новые программы увидят их сразу, уже запущенные — после перезапуска).</div>
  <div id="admin-warn"></div>
  <div class="tabs">
    <button id="tab-user" class="on" onclick="switchScope('user')">Пользователь</button>
    <button id="tab-system" onclick="switchScope('system')">Система</button>
    <button onclick="openPathEditor()">Редактор PATH</button>
  </div>
  <div class="row2">
    <div><label>Имя</label><input type="text" id="var-name" placeholder="MY_VAR"></div>
    <div><label>Значение</label><input type="text" id="var-value" placeholder="C:\tools"></div>
  </div>
  <label><input type="checkbox" id="var-expand"> REG_EXPAND_SZ (раскрывать %OTHER% при чтении)</label>
  <div style="margin-top:12px">
    <button class="go" onclick="saveVar()">Сохранить</button>
    <button class="danger" onclick="delVar()">Удалить</button>
  </div>
  <div class="err" id="form-err"></div>
  <div id="form-msg"></div>
  <label>Поиск</label>
  <input type="text" id="search" placeholder="фильтр…" oninput="render()">
  <div id="table"></div>
</div>

<div class="card" id="path-card" style="display:none">
  <h1>PATH — <span id="path-scope-label"></span></h1>
  <div class="sub">Каждая строка — отдельный каталог. Красным — путь не существует.</div>
  <div class="pathrow">
    <input type="text" id="path-new" placeholder="C:\new\folder">
    <button class="go" onclick="pathAdd()">Добавить</button>
  </div>
  <div class="pathlist" id="path-list"></div>
  <div style="margin-top:12px">
    <button class="go" onclick="pathSave()">Сохранить PATH</button>
    <button onclick="document.getElementById('path-card').style.display='none'">Закрыть</button>
  </div>
  <div class="err" id="path-err"></div>
  <div id="path-msg"></div>
</div>

<script>
setInterval(()=>fetch('/api/heartbeat'), 3000);
let state = null, scope = 'user', pathEntries = [], pathScope = 'user';

async function load(){
  state = await (await fetch('/api/state')).json();
  if(!state.admin)
    document.getElementById('admin-warn').innerHTML =
      '<div class="warn">Запущено без прав администратора — системные переменные доступны только на чтение.</div>';
  render();
}
function switchScope(s){
  scope = s;
  document.getElementById('tab-user').className = s==='user' ? 'on' : '';
  document.getElementById('tab-system').className = s==='system' ? 'on' : '';
  render();
}
function esc(t){ return String(t).replace(/&/g,'&amp;').replace(/</g,'&lt;'); }
function render(){
  if(!state) return;
  const filter = document.getElementById('search').value.toLowerCase();
  const vars = state[scope];
  const names = Object.keys(vars).sort((a,b)=>a.toLowerCase().localeCompare(b.toLowerCase()));
  const ro = scope==='system' && !state.admin;
  let rows = '';
  for(const n of names){
    const v = vars[n];
    if(filter && !n.toLowerCase().includes(filter) && !v.value.toLowerCase().includes(filter)) continue;
    rows += `<tr><td class="mono" style="color:#79c0ff">${esc(n)}</td>` +
      `<td class="mono">${esc(v.value)}${v.expandable?' <span class="pill">EXPAND</span>':''}` +
      (v.expanded!==v.value?`<div class="exp">→ ${esc(v.expanded)}</div>`:'') + `</td>` +
      `<td>${ro?'':`<button onclick="fill('${esc(n).replace(/'/g,"\\'")}')">✎</button>`}</td></tr>`;
  }
  document.getElementById('table').innerHTML =
    `<div class="sub" style="margin-top:8px">${names.length} переменных${ro?' (только чтение)':''}</div>` +
    '<table><tr><th style="width:220px">Имя</th><th>Значение</th><th style="width:40px"></th></tr>' + rows + '</table>';
}
function fill(name){
  const v = state[scope][name];
  document.getElementById('var-name').value = name;
  document.getElementById('var-value').value = v.value;
  document.getElementById('var-expand').checked = v.expandable;
  window.scrollTo({top:0, behavior:'smooth'});
}
async function saveVar(){
  const name = document.getElementById('var-name').value.trim();
  const value = document.getElementById('var-value').value;
  const expandable = document.getElementById('var-expand').checked;
  document.getElementById('form-err').textContent = '';
  document.getElementById('form-msg').innerHTML = '';
  if(!name) return;
  const r = await (await fetch('/api/set', {method:'POST', headers:{'Content-Type':'application/json'},
    body: JSON.stringify({scope, name, value, expandable})})).json();
  if(r.error){ document.getElementById('form-err').textContent = r.error; return; }
  document.getElementById('form-msg').innerHTML = '<div class="okbox">✔ Сохранено</div>';
  load();
}
async function delVar(){
  const name = document.getElementById('var-name').value.trim();
  if(!name || !confirm(`Удалить ${name}?`)) return;
  const r = await (await fetch('/api/delete', {method:'POST', headers:{'Content-Type':'application/json'},
    body: JSON.stringify({scope, name})})).json();
  if(r.error){ document.getElementById('form-err').textContent = r.error; return; }
  document.getElementById('form-msg').innerHTML = '<div class="okbox">✔ Удалено</div>';
  load();
}
function openPathEditor(){
  pathScope = scope;
  document.getElementById('path-scope-label').textContent = pathScope==='user' ? 'пользователь' : 'система';
  const v = state[pathScope]['Path'] || state[pathScope]['PATH'] || {value:''};
  pathEntries = v.value.split(';').map(s=>s.trim()).filter(Boolean);
  document.getElementById('path-card').style.display = 'block';
  renderPath();
  document.getElementById('path-card').scrollIntoView({behavior:'smooth'});
}
function renderPath(){
  let html = '';
  pathEntries.forEach((p, i) => {
    html += `<div class="pathitem"><span class="mono ${p.startsWith('%')?'':'missing-check'}" data-p="${esc(p)}">${esc(p)}</span>` +
      `<button onclick="pathMove(${i},-1)">↑</button><button onclick="pathMove(${i},1)">↓</button>` +
      `<button class="danger" onclick="pathDel(${i})">✖</button></div>`;
  });
  document.getElementById('path-list').innerHTML = html || '<div class="sub">пусто</div>';
  // проверка существования путей
  document.querySelectorAll('.missing-check').forEach(async el => {
    const p = el.dataset.p;
    const r = await (await fetch('/api/exists?path=' + encodeURIComponent(p))).json();
    if(!r.exists) el.classList.add('missing');
  });
}
function pathAdd(){
  const v = document.getElementById('path-new').value.trim();
  if(!v) return;
  if(pathEntries.includes(v)){ document.getElementById('path-err').textContent = 'Такой путь уже есть'; return; }
  document.getElementById('path-err').textContent = '';
  pathEntries.push(v);
  document.getElementById('path-new').value = '';
  renderPath();
}
function pathDel(i){ pathEntries.splice(i,1); renderPath(); }
function pathMove(i, d){
  const j = i + d;
  if(j < 0 || j >= pathEntries.length) return;
  [pathEntries[i], pathEntries[j]] = [pathEntries[j], pathEntries[i]];
  renderPath();
}
async function pathSave(){
  const value = pathEntries.join(';');
  const r = await (await fetch('/api/set', {method:'POST', headers:{'Content-Type':'application/json'},
    body: JSON.stringify({scope: pathScope, name: 'Path', value, expandable: true})})).json();
  document.getElementById('path-err').textContent = '';
  if(r.error){ document.getElementById('path-err').textContent = r.error; return; }
  document.getElementById('path-msg').innerHTML = '<div class="okbox">✔ PATH сохранён</div>';
  load();
}
load();
</script></body></html>
"""


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        global last_heartbeat
        last_heartbeat = time.time()
        path = self.path.split("?", 1)[0]
        if path == "/":
            self._send(200, HTML, "text/html")
        elif path == "/api/heartbeat":
            self._json({"ok": True})
        elif path == "/api/state":
            self._json(api_state())
        elif path == "/api/exists":
            from urllib.parse import parse_qs
            qs = parse_qs(self.path.split("?", 1)[1] if "?" in self.path else "")
            p = os.path.expandvars(qs.get("path", [""])[0])
            self._json({"exists": os.path.isdir(p)})
        else:
            self._send(404, "not found", "text/plain")

    def do_POST(self):
        global last_heartbeat
        last_heartbeat = time.time()
        path = self.path.split("?", 1)[0]
        req = self._read_json()
        scope = str(req.get("scope", "user"))
        if scope not in ("user", "system"):
            self._json({"error": "Неверная область"})
            return
        if scope == "system" and not is_admin():
            self._json({"error": "Нужны права администратора для системных переменных"})
            return
        name = str(req.get("name", "")).strip()
        if not name:
            self._json({"error": "Укажите имя переменной"})
            return
        try:
            if path == "/api/set":
                write_var(scope, name, str(req.get("value", "")),
                          req.get("expandable"))
                self._json({"ok": True})
            elif path == "/api/delete":
                delete_var(scope, name)
                self._json({"ok": True})
            else:
                self._send(404, "not found", "text/plain")
        except OSError as exc:
            self._json({"error": f"Не удалось записать: {exc}"})

    def _read_json(self):
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if length <= 0 or length > 5_000_000:
            return {}
        try:
            data = json.loads(self.rfile.read(length).decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return {}
        return data if isinstance(data, dict) else {}

    def _json(self, payload):
        self._send(200, json.dumps(payload, ensure_ascii=False), "application/json")

    def _send(self, status, body, content_type):
        data = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", f"{content_type}; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            self.wfile.write(data)
        except OSError:
            pass

    def log_message(self, fmt, *args):
        pass


def main():
    parser = argparse.ArgumentParser(description="Env Editor — переменные окружения Windows")
    parser.add_argument("--port", type=int, default=PORT)
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()
    port = args.port

    if not sys.platform.startswith("win"):
        print("Env Editor работает только в Windows.", flush=True)
    hide_console()
    if not os.environ.get("EMBEDDED") and not args.no_browser:
        threading.Timer(0.4, webbrowser.open, args=(f"http://localhost:{port}",)).start()

    def watchdog():
        while True:
            time.sleep(3)
            if time.time() - last_heartbeat > HEARTBEAT_TIMEOUT_SEC:
                os._exit(0)

    threading.Thread(target=watchdog, daemon=True).start()
    print(f"Env Editor — http://localhost:{port}", flush=True)
    ThreadingHTTPServer(("127.0.0.1", port), Handler).serve_forever()


if __name__ == "__main__":
    main()

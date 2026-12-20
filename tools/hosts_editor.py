# -*- coding: utf-8 -*-
"""
Hosts Editor — удобный редактор файла hosts: записи, профили, бэкапы, flush DNS.
Веб-интерфейс: http://localhost:5022
Записывать может только с правами администратора.
Закрыли вкладку — утилита выключается сама (heartbeat, ~15 сек).
"""
import ctypes
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT = 5022
HEARTBEAT_TIMEOUT_SEC = 15
last_heartbeat = time.time()

HOSTS = r"C:\Windows\System32\drivers\etc\hosts"
DATA_DIR = os.path.dirname(os.path.abspath(__file__))
PROFILES_FILE = os.path.join(DATA_DIR, "hosts_profiles.json")
BACKUP_FILE = os.path.join(DATA_DIR, "hosts_backup.txt")


def hide_console():
    if sys.platform.startswith("win"):
        try:
            ctypes.windll.user32.ShowWindow(ctypes.windll.kernel32.GetConsoleWindow(), 0)
        except Exception:
            pass


def run_hidden(args, timeout=30):
    r = subprocess.run(args, capture_output=True, text=True, encoding="cp866",
                       errors="replace", timeout=timeout,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return r.returncode, (r.stdout + r.stderr)


def is_admin():
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def read_hosts():
    with open(HOSTS, encoding="utf-8", errors="replace") as fh:
        return fh.read()


def parse_hosts(text):
    """Строки hosts -> записи. Комментарий с IP (# 1.2.3.4 host) = отключённая запись."""
    entries = []
    for line in text.splitlines():
        raw = line.rstrip()
        stripped = raw.strip()
        if not stripped:
            continue
        enabled = True
        body = stripped
        if stripped.startswith("#"):
            enabled = False
            body = stripped.lstrip("#").strip()
        m = re.match(r"^(\S+)\s+(\S+)(?:\s+#\s*(.*))?$", body)
        if m and re.match(r"^\d{1,3}(\.\d{1,3}){3}$", m.group(1)) or (m and ":" in m.group(1)):
            entries.append({"ip": m.group(1), "host": m.group(2),
                            "comment": m.group(3) or "", "enabled": enabled})
        elif not enabled:
            entries.append({"ip": "", "host": "", "comment": body, "enabled": False, "pure_comment": True})
    return entries


def build_hosts(entries, header_comments):
    lines = list(header_comments)
    for e in entries:
        if e.get("pure_comment"):
            lines.append("# " + e["comment"])
            continue
        line = f"{e['ip']}\t{e['host']}"
        if e.get("comment"):
            line += f"\t# {e['comment']}"
        if not e["enabled"]:
            line = "# " + line
        lines.append(line)
    return "\r\n".join(lines) + "\r\n"


def write_hosts(text):
    shutil.copy2(HOSTS, BACKUP_FILE)  # бэкап перед записью
    with open(HOSTS, "w", encoding="ascii", errors="replace", newline="\r\n") as fh:
        fh.write(text)
    return True


def flush_dns():
    code, out = run_hidden(["ipconfig", "/flushdns"])
    return code == 0, out.strip()[:150]


def load_profiles():
    try:
        with open(PROFILES_FILE, encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:
        return {}


def save_profiles(p):
    with open(PROFILES_FILE, "w", encoding="utf-8") as fh:
        json.dump(p, fh, ensure_ascii=False, indent=2)


def api_state():
    text = read_hosts()
    entries = parse_hosts(text)
    header = []
    for line in text.splitlines():
        s = line.strip()
        if s.startswith("#") and not re.match(r"^#\s*\S+\s+\S+", s):
            header.append(line)
        elif not s:
            continue
        else:
            break
    return {"entries": [e for e in entries if not e.get("pure_comment")],
            "header": header,
            "admin": is_admin(),
            "profiles": sorted(load_profiles().keys())}


HTML = r"""<!DOCTYPE html>
<html lang="ru"><head><meta charset="utf-8"><title>Hosts Editor</title>
<style>
  * { margin:0; padding:0; box-sizing:border-box; font-family:'Segoe UI',system-ui,sans-serif; }
  body { min-height:100vh; background: radial-gradient(1200px 600px at 20% 10%, #1b2a4a 0%, #0d1117 55%); color:#e6edf3; padding:24px; display:flex; justify-content:center; }
  .wrap { width:100%; max-width:900px; }
  .card { background:rgba(22,27,34,.92); border:1px solid #30363d; border-radius:16px; padding:28px; box-shadow:0 20px 60px rgba(0,0,0,.5); backdrop-filter:blur(8px); margin-bottom:16px; overflow:hidden; }
  h1 { font-size:22px; color:#79c0ff; margin-bottom:4px; }
  h2 { font-size:16px; color:#79c0ff; margin-bottom:12px; }
  .sub { color:#8b949e; font-size:13px; margin-bottom:20px; }
  .warn { color:#f85149; font-size:13px; margin-bottom:14px; padding:10px 12px; background:rgba(248,81,73,.1); border:1px solid rgba(248,81,73,.35); border-radius:8px; display:none; }
  input[type=text] { padding:9px 12px; background:#0d1117; border:1px solid #30363d; border-radius:8px; color:#e6edf3; font-size:14px; font-family:Consolas,monospace; }
  input[type=text]:focus { outline:none; border-color:#388bfd; }
  button.go { padding:10px 20px; border:none; border-radius:10px; font-size:14px; font-weight:600; cursor:pointer; color:#fff; background:linear-gradient(135deg,#1f6feb,#388bfd); margin-right:8px; }
  button.go:hover { background:linear-gradient(135deg,#388bfd,#58a6ff); }
  button.ghost { padding:10px 16px; background:#21262d; border:1px solid #30363d; border-radius:10px; color:#c9d1d9; font-size:14px; cursor:pointer; margin-right:8px; }
  button.ghost:hover { background:#30363d; }
  .msg { font-size:13.5px; margin-top:10px; min-height:18px; }
  .msg.ok { color:#3fb950; } .msg.err { color:#f85149; }
  table { width:100%; border-collapse:collapse; font-size:13.5px; table-layout:fixed; }
  th { text-align:left; color:#8b949e; font-weight:600; font-size:11.5px; text-transform:uppercase; letter-spacing:.5px; padding:8px 6px; border-bottom:1px solid #30363d; }
  th:nth-child(1) { width:22%; } th:nth-child(2) { width:26%; } th:nth-child(4) { width:70px; } th:nth-child(5) { width:150px; }
  td { padding:7px 6px; border-bottom:1px solid #21262d; font-family:Consolas,monospace; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
  tr:hover td { background:rgba(31,111,235,.06); }
  td button { padding:4px 10px; font-size:12.5px; background:#21262d; border:1px solid #30363d; color:#c9d1d9; border-radius:7px; cursor:pointer; margin-right:4px; font-family:'Segoe UI',sans-serif; }
  td button:hover { border-color:#58a6ff; color:#fff; }
  .on { color:#3fb950; } .off { color:#8b949e; text-decoration:line-through; }
  .row-add { display:flex; gap:8px; margin:12px 0; }
  .row-add input { flex:1; }
  .profiles { display:flex; gap:8px; flex-wrap:wrap; align-items:center; }
  .prof { padding:7px 14px; background:rgba(31,111,235,.15); border:1px solid #388bfd; border-radius:999px; color:#79c0ff; font-size:13px; cursor:pointer; }
  .prof:hover { background:rgba(31,111,235,.3); }
  .empty { color:#8b949e; text-align:center; padding:18px; }
</style></head><body>
<div class="wrap">
<div class="card">
  <h1>Hosts Editor</h1>
  <div class="sub">C:\Windows\System32\drivers\etc\hosts · бэкап перед каждой записью · всё локально (127.0.0.1)</div>
  <div class="warn" id="warn">⚠ Запущено без прав администратора — изменения не сохранятся. Закройте и запустите от имени администратора.</div>
  <div class="row-add">
    <input type="text" id="ip" placeholder="IP (127.0.0.1)">
    <input type="text" id="host" placeholder="Имя хоста (example.local)">
    <input type="text" id="comment" placeholder="Комментарий (необязательно)">
    <button class="go" onclick="add()">Добавить</button>
  </div>
  <button class="ghost" onclick="flushDns()">Очистить кэш DNS</button>
  <button class="ghost" onclick="restore()">Восстановить бэкап</button>
  <div class="msg" id="msg"></div>
</div>
<div class="card">
  <h2>Профили</h2>
  <div class="row-add">
    <input type="text" id="profname" placeholder="Имя профиля (дом, работа...)">
    <button class="go" onclick="saveProfile()">Сохранить текущий</button>
  </div>
  <div class="profiles" id="profiles"></div>
</div>
<div class="card" id="out"><div class="empty">Загружаю...</div></div>
</div>
<script>
let STATE = {entries: [], admin: false, profiles: []};
async function refresh(){
  STATE = await (await fetch('/api/state')).json();
  if(!STATE.admin){ document.getElementById('warn').style.display = 'block'; }
  render(); renderProfiles();
}
function render(){
  const box = document.getElementById('out');
  if(!STATE.entries.length){ box.innerHTML = '<div class="empty">Файл hosts пуст</div>'; return; }
  box.innerHTML = '<table><tr><th>IP</th><th>Хост</th><th>Комментарий</th><th>Статус</th><th></th></tr>' +
    STATE.entries.map((e, i) => `<tr><td class="${e.enabled?'on':'off'}">${e.ip}</td>` +
      `<td class="${e.enabled?'on':'off'}">${esc(e.host)}</td><td>${esc(e.comment)}</td>` +
      `<td class="${e.enabled?'on':'off'}">${e.enabled?'активна':'выкл'}</td>` +
      `<td><button onclick="toggle(${i})">${e.enabled?'Выкл':'Вкл'}</button>` +
      `<button onclick="del(${i})">Удалить</button></td></tr>`).join('') + '</table>';
}
function renderProfiles(){
  const box = document.getElementById('profiles');
  box.innerHTML = STATE.profiles.length
    ? STATE.profiles.map(p => `<span class="prof" onclick="applyProfile('${esc(p)}')" title="Применить">${esc(p)}</span>`).join('')
    : '<span style="color:#8b949e;font-size:13px">Профилей нет — сохраните текущий hosts как профиль</span>';
}
function esc(s){ return (s||'').replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/"/g,'&quot;'); }
function say(ok, text){ const m = document.getElementById('msg'); m.textContent = text; m.className = 'msg ' + (ok ? 'ok' : 'err'); }
async function api(path, body){
  return await (await fetch(path, {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify(body||{})})).json();
}
async function add(){
  const r = await api('/api/add', {ip: ip.value.trim(), host: host.value.trim(), comment: comment.value.trim()});
  say(r.ok, r.message); if(r.ok){ ip.value=''; host.value=''; comment.value=''; refresh(); }
}
async function toggle(i){ const r = await api('/api/toggle', {index: i}); say(r.ok, r.message); refresh(); }
async function del(i){ const r = await api('/api/delete', {index: i}); say(r.ok, r.message); refresh(); }
async function flushDns(){ const r = await api('/api/flushdns'); say(r.ok, r.message); }
async function restore(){ const r = await api('/api/restore'); say(r.ok, r.message); refresh(); }
async function saveProfile(){
  const name = document.getElementById('profname').value.trim();
  if(!name){ say(false, 'Введите имя профиля'); return; }
  const r = await api('/api/profile/save', {name}); say(r.ok, r.message); refresh();
}
async function applyProfile(name){ const r = await api('/api/profile/apply', {name}); say(r.ok, r.message); refresh(); }
refresh();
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

    def _write_safe(self, entries):
        st = api_state()
        try:
            write_hosts(build_hosts(entries, st["header"]))
            return True, "Сохранено (бэкап: hosts_backup.txt)"
        except PermissionError:
            return False, "Нет прав на запись — запустите от имени администратора"
        except OSError as exc:
            return False, str(exc)[:200]

    def do_GET(self):
        global last_heartbeat
        path = self.path.split("?")[0]
        if path == "/":
            last_heartbeat = time.time()
            self._send(HTML, "text/html; charset=utf-8")
        elif path == "/api/heartbeat":
            last_heartbeat = time.time()
            self._json({"ok": True})
        elif path == "/api/state":
            self._json(api_state())
        else:
            self.send_response(404)
            self.end_headers()

    def do_POST(self):
        path = self.path.split("?")[0]
        req = self._body()

        if path == "/api/add":
            ip, host = req.get("ip", "").strip(), req.get("host", "").strip()
            if not re.match(r"^\d{1,3}(\.\d{1,3}){3}$", ip) and ":" not in ip:
                self._json({"ok": False, "message": "Некорректный IP"})
                return
            if not host or " " in host:
                self._json({"ok": False, "message": "Некорректное имя хоста"})
                return
            st = api_state()
            st["entries"].append({"ip": ip, "host": host,
                                  "comment": req.get("comment", "").strip(), "enabled": True})
            ok, msg = self._write_safe(st["entries"])
            self._json({"ok": ok, "message": msg})

        elif path in ("/api/toggle", "/api/delete"):
            st = api_state()
            idx = req.get("index", -1)
            if not (0 <= idx < len(st["entries"])):
                self._json({"ok": False, "message": "Нет такой записи"})
                return
            if path == "/api/toggle":
                st["entries"][idx]["enabled"] = not st["entries"][idx]["enabled"]
            else:
                st["entries"].pop(idx)
            ok, msg = self._write_safe(st["entries"])
            self._json({"ok": ok, "message": msg})

        elif path == "/api/flushdns":
            ok, out = flush_dns()
            self._json({"ok": ok, "message": "Кэш DNS очищен" if ok else out or "Ошибка"})

        elif path == "/api/restore":
            if not os.path.exists(BACKUP_FILE):
                self._json({"ok": False, "message": "Бэкапа пока нет"})
                return
            try:
                shutil.copy2(BACKUP_FILE, HOSTS)
                self._json({"ok": True, "message": "Восстановлено из бэкапа"})
            except PermissionError:
                self._json({"ok": False, "message": "Нет прав — запустите от имени администратора"})

        elif path == "/api/profile/save":
            name = req.get("name", "").strip()
            if not name:
                self._json({"ok": False, "message": "Введите имя"})
                return
            profiles = load_profiles()
            profiles[name] = read_hosts()
            save_profiles(profiles)
            self._json({"ok": True, "message": f"Профиль «{name}» сохранён"})

        elif path == "/api/profile/apply":
            name = req.get("name", "").strip()
            profiles = load_profiles()
            if name not in profiles:
                self._json({"ok": False, "message": "Нет такого профиля"})
                return
            try:
                shutil.copy2(HOSTS, BACKUP_FILE)
                with open(HOSTS, "w", encoding="ascii", errors="replace", newline="\r\n") as fh:
                    fh.write(profiles[name])
                self._json({"ok": True, "message": f"Профиль «{name}» применён (бэкап сохранён)"})
            except PermissionError:
                self._json({"ok": False, "message": "Нет прав — запустите от имени администратора"})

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

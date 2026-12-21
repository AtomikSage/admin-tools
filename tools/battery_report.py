# -*- coding: utf-8 -*-
"""
Battery Report — здоровье батареи ноутбука: износ, циклы, ёмкость,
история использования (powercfg /batteryreport /xml).
Веб-интерфейс: http://localhost:5024
Закрыли вкладку — утилита выключается сама (heartbeat, ~15 сек).
"""
import argparse
import ctypes
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import webbrowser
import xml.etree.ElementTree as ET
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

DEFAULT_PORT = 5024
PORT = int(os.environ.get("EMBED_PORT", str(DEFAULT_PORT)))
HEARTBEAT_TIMEOUT_SEC = 15
last_heartbeat = time.time()


def hide_console():
    if sys.platform.startswith("win"):
        try:
            ctypes.windll.user32.ShowWindow(ctypes.windll.kernel32.GetConsoleWindow(), 0)
        except Exception:
            pass


class SYSTEM_POWER_STATUS(ctypes.Structure):
    _fields_ = [("ACLineStatus", ctypes.c_ubyte), ("BatteryFlag", ctypes.c_ubyte),
                ("BatteryLifePercent", ctypes.c_ubyte), ("SystemStatusFlag", ctypes.c_ubyte),
                ("BatteryLifeTime", ctypes.c_ulong), ("BatteryFullLifeTime", ctypes.c_ulong)]


def quick_status():
    """Текущий заряд через WinAPI (без батареи — None)."""
    try:
        sps = SYSTEM_POWER_STATUS()
        if not ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(sps)):
            return None
        if sps.BatteryFlag == 255 or (sps.BatteryFlag & 128):  # нет батареи
            return None
        return {
            "percent": sps.BatteryLifePercent if sps.BatteryLifePercent != 255 else None,
            "ac": bool(sps.ACLineStatus),
            "charging": bool(sps.BatteryFlag & 8),
            "seconds_left": sps.BatteryLifeTime if sps.BatteryLifeTime != 0xFFFFFFFF else None,
        }
    except Exception:
        return None


def run_powercfg():
    """Генерирует XML-отчёт и возвращает путь к нему."""
    out = os.path.join(tempfile.gettempdir(), "battery_report_net.xml")
    r = subprocess.run(["powercfg", "/batteryreport", "/output", out, "/xml"],
                       capture_output=True, text=True, timeout=60,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if r.returncode != 0 or not os.path.isfile(out):
        raise RuntimeError((r.stdout + r.stderr).strip() or "powercfg не смог создать отчёт")
    return out


def tag_local(elem):
    return elem.tag.split("}")[-1]


def child_text(elem, name):
    for ch in elem.iter():
        if tag_local(ch) == name:
            return ch.text or ""
    return ""


def parse_report(path):
    tree = ET.parse(path)
    root = tree.getroot()

    batteries = []
    for batt in root.iter():
        if tag_local(batt) != "Battery":
            continue
        def get(name):
            return child_text(batt, name)
        design = int(get("DesignCapacity") or 0)
        full = int(get("FullChargeCapacity") or 0)
        try:
            cycles = int(get("CycleCount") or 0)
        except ValueError:
            cycles = None
        wear = round((1 - full / design) * 100, 1) if design and full else None
        batteries.append({
            "name": get("Manufacturer") + " " + get("SerialNumber"),
            "chemistry": get("Chemistry"),
            "design": design, "full": full, "cycles": cycles, "wear": wear,
        })

    recent = []
    for entry in root.iter():
        if tag_local(entry) != "RecentUsage":
            continue
        for row in entry:
            if tag_local(row) != "Entry":
                continue
            def get(name):
                return child_text(row, name)
            recent.append({
                "start": (get("StartTimestamp") or "")[:19].replace("T", " "),
                "state": get("PowerSourceState") or get("State") or "",
                "percent": get("ChargeRemaining") or "",
            })
    return {"batteries": batteries, "recent": recent[:14]}


HTML = r"""<!DOCTYPE html>
<html lang="ru"><head><meta charset="utf-8"><title>Battery Report</title>
<style>
  * { margin:0; padding:0; box-sizing:border-box; font-family:'Segoe UI',system-ui,sans-serif; }
  body { background:#0d1117; color:#e6edf3; padding:24px; }
  .card { max-width:900px; margin:0 auto 16px; background:#161b22; border:1px solid #30363d; border-radius:12px; padding:20px 22px; }
  h1 { font-size:19px; color:#79c0ff; margin-bottom:4px; }
  .sub { color:#8b949e; font-size:13px; margin-bottom:14px; }
  button { background:#21262d; color:#c9d1d9; border:1px solid #30363d; border-radius:8px; padding:9px 16px; font-size:13.5px; cursor:pointer; }
  button.go { background:#1f6feb; border-color:#388bfd; color:#fff; font-weight:600; }
  button:hover { filter:brightness(1.15); }
  table { width:100%; border-collapse:collapse; margin-top:12px; font-size:13px; }
  th,td { text-align:left; padding:8px 10px; border-bottom:1px solid #21262d; }
  th { color:#8b949e; font-weight:600; font-size:12px; }
  .err { color:#f85149; font-size:13px; margin-top:10px; }
  .mono { font-family:Consolas,monospace; }
  .gauge { position:relative; height:14px; background:#21262d; border-radius:7px; overflow:hidden; margin-top:6px; }
  .gauge > div { height:100%; }
  .big { font-size:26px; font-weight:700; }
  .grid { display:grid; grid-template-columns:1fr 1fr; gap:14px; }
  @media (max-width:760px){ .grid { grid-template-columns:1fr; } }
  .stat { background:#0d1117; border:1px solid #30363d; border-radius:10px; padding:14px; }
  .stat .label { font-size:11.5px; color:#8b949e; margin-bottom:4px; }
</style></head><body>

<div class="card">
  <h1>Батарея</h1>
  <div class="sub">Текущее состояние + глубокий отчёт powercfg: износ, циклы, ёмкость.</div>
  <div id="quick"><div class="sub">Загружаю…</div></div>
  <button class="go" onclick="report()">Построить отчёт</button>
  <div class="err" id="err"></div>
  <div id="out"></div>
</div>

<script>
setInterval(()=>fetch('/api/heartbeat'), 3000);
function wearColor(w){ return w < 10 ? '#3fb950' : (w < 25 ? '#d29922' : '#f85149'); }
async function quick(){
  const r = await (await fetch('/api/quick')).json();
  if(!r.battery){
    document.getElementById('quick').innerHTML =
      '<div class="sub" style="color:#f85149">Батарея не обнаружена (ПК?).</div>';
    return;
  }
  const b = r.battery;
  const left = b.seconds_left ? Math.floor(b.seconds_left/3600) + ' ч ' +
    Math.round((b.seconds_left%3600)/60) + ' мин' : '—';
  document.getElementById('quick').innerHTML =
    `<div class="grid"><div class="stat"><div class="label">Заряд</div>` +
    `<div class="big">${b.percent}%</div>` +
    `<div class="gauge"><div style="width:${b.percent}%;background:${b.percent>20?'#3fb950':'#f85149'}"></div></div></div>` +
    `<div class="stat"><div class="label">Питание</div>` +
    `<div class="big" style="font-size:18px">${b.ac ? (b.charging ? '⚡ сеть, заряжается' : '🔌 сеть') : '🔋 батарея'}</div>` +
    `<div class="label" style="margin-top:8px">Осталось: ${left}</div></div></div>`;
}
async function report(){
  document.getElementById('err').textContent = '';
  document.getElementById('out').innerHTML = '<div class="sub">Строю отчёт powercfg (до 10 сек)…</div>';
  const r = await (await fetch('/api/report')).json();
  if(r.error){ document.getElementById('err').textContent = r.error; document.getElementById('out').innerHTML=''; return; }
  let html = '';
  for(const b of r.batteries){
    html += `<div class="sub" style="margin-top:16px">${b.name} · ${b.chemistry}</div>` +
      `<table><tr><th>Проектная ёмкость</th><th>Текущая полная</th><th>Циклы</th><th>Износ</th></tr><tr>` +
      `<td class="mono">${b.design.toLocaleString('ru-RU')} мВт·ч</td>` +
      `<td class="mono">${b.full.toLocaleString('ru-RU')} мВт·ч</td>` +
      `<td>${b.cycles === null ? '—' : b.cycles}</td>` +
      `<td style="color:${wearColor(b.wear)};font-weight:700">${b.wear === null ? '—' : b.wear + '%'}</td></tr></table>` +
      (b.wear !== null ? `<div class="gauge"><div style="width:${Math.min(100,b.wear)}%;background:${wearColor(b.wear)}"></div></div>` : '');
  }
  if(r.recent && r.recent.length){
    html += '<div class="sub" style="margin-top:16px">Недавнее использование</div>' +
      '<table><tr><th>Начало</th><th>Режим</th><th>Заряд</th></tr>' +
      r.recent.map(e => `<tr><td class="mono">${e.start}</td><td>${e.state}</td><td>${e.percent}%</td></tr>`).join('') + '</table>';
  }
  document.getElementById('out').innerHTML = html;
}
quick();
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
        elif path == "/api/quick":
            self._json({"battery": quick_status()})
        elif path == "/api/report":
            if not sys.platform.startswith("win"):
                self._json({"error": "Отчёт powercfg доступен только в Windows"})
                return
            try:
                xml_path = run_powercfg()
                data = parse_report(xml_path)
            except Exception as exc:
                self._json({"error": str(exc)[:300]})
                return
            if not data["batteries"]:
                self._json({"error": "В отчёте нет батарей — это стационарный ПК?"})
                return
            self._json(data)
        else:
            self._send(404, "not found", "text/plain")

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
    parser = argparse.ArgumentParser(description="Battery Report — здоровье батареи")
    parser.add_argument("--port", type=int, default=PORT)
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()
    port = args.port

    hide_console()
    if not os.environ.get("EMBEDDED") and not args.no_browser:
        threading.Timer(0.4, webbrowser.open, args=(f"http://localhost:{port}",)).start()

    def watchdog():
        while True:
            time.sleep(3)
            if time.time() - last_heartbeat > HEARTBEAT_TIMEOUT_SEC:
                os._exit(0)

    threading.Thread(target=watchdog, daemon=True).start()
    print(f"Battery Report — http://localhost:{port}", flush=True)
    ThreadingHTTPServer(("127.0.0.1", port), Handler).serve_forever()


if __name__ == "__main__":
    main()

"""Local-only service health monitor; no dependencies beyond Python stdlib."""
import argparse
import csv
from dataclasses import dataclass
from datetime import datetime, timezone
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
from pathlib import Path
import re
import socket
import sqlite3
import threading
import time
from urllib.parse import urlsplit

MAX_TARGETS = 16
HOST = "127.0.0.1"
ROOT = Path(__file__).resolve().parent


@dataclass(frozen=True)
class Target:
    id: str
    name: str
    kind: str
    port: int
    path: str = "/health"
    enabled: bool = True


def load_config(path):
    with open(path, encoding="utf-8") as file:
        cfg = json.load(file)
    if not isinstance(cfg, dict) or set(cfg) != {"interval_seconds", "timeout_seconds", "targets"}:
        raise ValueError("設定欄位錯誤")
    interval, timeout = cfg["interval_seconds"], cfg["timeout_seconds"]
    if type(interval) is not int or not 2 <= interval <= 3600:
        raise ValueError("interval_seconds 必須為 2–3600 整數")
    if type(timeout) not in (int, float) or not 0.1 <= timeout <= 5:
        raise ValueError("timeout_seconds 必須為 0.1–5")
    if not isinstance(cfg["targets"], list) or len(cfg["targets"]) > MAX_TARGETS:
        raise ValueError("最多 16 個預先核准目標")
    targets, ids = [], set()
    for row in cfg["targets"]:
        if not isinstance(row, dict) or set(row) != {"id", "name", "kind", "port", "path", "enabled"}:
            raise ValueError("目標欄位錯誤；固定 127.0.0.1，不接受 host 或 URL")
        t = Target(**row)
        if (not isinstance(t.id, str) or not re.fullmatch(r"[a-z][a-z0-9_-]{0,31}", t.id)
                or t.id in ids or not isinstance(t.name, str) or not 1 <= len(t.name) <= 80
                or t.kind not in ("http", "tcp") or type(t.port) is not int or not 1024 <= t.port <= 65535
                or type(t.enabled) is not bool or not isinstance(t.path, str)
                or not re.fullmatch(r"/[A-Za-z0-9_./-]{0,127}", t.path)
                or t.path.startswith("//") or ".." in t.path):
            raise ValueError("目標 ID、名稱、類型、埠、路徑或 enabled 無效")
        ids.add(t.id)
        targets.append(t)
    return interval, timeout, targets


def utc_now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def probe(target, timeout):
    """Only loopback literal + configured port. HTTP never follows redirects."""
    deadline = time.monotonic() + timeout
    start = time.monotonic()
    try:
        if target.kind == "http":
            connection = http.client.HTTPConnection(HOST, target.port, timeout=timeout)
            try:
                connection.connect()
                connection.sock.settimeout(max(0.001, deadline - time.monotonic()))
                connection.request("GET", target.path, headers={"Connection": "close"})
                connection.sock.settimeout(max(0.001, deadline - time.monotonic()))
                response = connection.getresponse()
                code = response.status
                up = 200 <= code < 300
                detail = f"HTTP {code}"
            finally:
                connection.close()
        else:
            with socket.create_connection((HOST, target.port), timeout=timeout):
                up, detail = True, "TCP connected"
    except (OSError, http.client.HTTPException) as error:
        up, detail = False, type(error).__name__
    elapsed = round((time.monotonic() - start) * 1000, 2)
    return {"status": "UP" if up else "DOWN", "latency_ms": elapsed, "detail": detail, "checked_at": utc_now()}


SCHEMA = """
CREATE TABLE IF NOT EXISTS checks (
  id INTEGER PRIMARY KEY, target_id TEXT NOT NULL, name TEXT NOT NULL,
  kind TEXT NOT NULL, port INTEGER NOT NULL, endpoint TEXT NOT NULL,
  status TEXT NOT NULL CHECK(status IN ('UP','DOWN')), latency_ms REAL NOT NULL,
  detail TEXT NOT NULL, checked_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS checks_target ON checks(target_id, id DESC);
CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY, target_id TEXT NOT NULL, name TEXT NOT NULL,
  previous_status TEXT, status TEXT NOT NULL, detail TEXT NOT NULL, checked_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS event_target ON events(target_id,id DESC);
"""


class Store:
    def __init__(self, path):
        self.path = str(path)
        c = self.connect()
        try:
            c.executescript(SCHEMA)
            c.commit()
        finally:
            c.close()

    def connect(self):
        c = sqlite3.connect(self.path, timeout=10)
        c.row_factory = sqlite3.Row
        return c

    @staticmethod
    def endpoint(t):
        return f"{t.kind}://{HOST}:{t.port}{t.path if t.kind == 'http' else ''}"

    def record(self, target, result):
        # Lock transaction serializes transition detection and insertion.
        c = self.connect()
        try:
            c.execute("BEGIN IMMEDIATE")
            previous = c.execute("SELECT status,endpoint FROM checks WHERE target_id=? ORDER BY id DESC LIMIT 1", (target.id,)).fetchone()
            endpoint = self.endpoint(target)
            old = previous["status"] if previous and previous["endpoint"] == endpoint else None
            c.execute("INSERT INTO checks(target_id,name,kind,port,endpoint,status,latency_ms,detail,checked_at) VALUES(?,?,?,?,?,?,?,?,?)",
                      (target.id, target.name, target.kind, target.port, endpoint, result["status"], result["latency_ms"], result["detail"], result["checked_at"]))
            if old != result["status"]:
                c.execute("INSERT INTO events(target_id,name,previous_status,status,detail,checked_at) VALUES(?,?,?,?,?,?)",
                          (target.id, target.name, old, result["status"], result["detail"], result["checked_at"]))
            c.commit()
        finally:
            c.close()

    def dashboard(self, targets):
        c = self.connect()
        try:
            latest, series = [], {}
            for t in targets:
                items = [dict(row) for row in c.execute("SELECT * FROM checks WHERE target_id=? AND endpoint=? ORDER BY id DESC LIMIT 30", (t.id, self.endpoint(t)))]
                latest.append({"id": t.id, "name": t.name, "endpoint": self.endpoint(t), "enabled": t.enabled,
                               "latest": items[0] if items else None,
                               "availability_pct": round(100 * sum(r["status"] == "UP" for r in items) / len(items), 1) if items else None})
                series[t.id] = list(reversed(items))
            events = [dict(row) for row in c.execute("SELECT * FROM events ORDER BY id DESC LIMIT 50")]
            return {"targets": latest, "series": series, "events": events, "generated_at": utc_now()}
        finally:
            c.close()

    def csv_text(self):
        c = self.connect()
        try:
            output = io.StringIO()
            cursor = c.execute("SELECT * FROM checks ORDER BY id DESC LIMIT 10000")
            writer = csv.writer(output)
            writer.writerow([x[0] for x in cursor.description])
            for row in cursor:
                # Spreadsheet formula injection protection for editable names.
                writer.writerow(["'" + x if isinstance(x, str) and x.lstrip().startswith(("=", "+", "-", "@")) else x for x in row])
            return output.getvalue()
        finally:
            c.close()


def run_checks(store, targets, timeout):
    for target in targets:
        if target.enabled:
            store.record(target, probe(target, timeout))


def monitor_loop(store, targets, interval, timeout, stop):
    while not stop.is_set():
        start = time.monotonic()
        run_checks(store, targets, timeout)
        stop.wait(max(0.1, interval - (time.monotonic() - start)))


def serve_handler(store, targets):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.headers.get("Host") != f"{HOST}:{self.server.server_port}":
                self.send_error(403)
                return
            path = urlsplit(self.path).path
            if path == "/":
                self.reply((ROOT / "dashboard.html").read_bytes(), "text/html; charset=utf-8")
            elif path == "/api/status":
                self.reply(json.dumps(store.dashboard(targets), ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")
            elif path == "/export.csv":
                self.reply(store.csv_text().encode("utf-8-sig"), "text/csv; charset=utf-8", {"Content-Disposition": 'attachment; filename="checks.csv"'})
            else:
                self.send_error(404)

        def reply(self, data, content_type, extra=None):
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", "default-src 'none'; connect-src 'self'; script-src 'unsafe-inline'; style-src 'unsafe-inline'")
            for key, value in (extra or {}).items():
                self.send_header(key, value)
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *_):
            pass
    return Handler


class DemoHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/health":
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.end_headers()
            self.wfile.write(b"OK")
        else:
            self.send_error(404)

    def log_message(self, *_):
        pass


def main(argv=None):
    parser = argparse.ArgumentParser(description="Local-only network service monitor")
    parser.add_argument("--config", default=str(ROOT / "config/demo.json"))
    parser.add_argument("--db", default="monitor.db")
    sub = parser.add_subparsers(dest="command", required=True)
    serve = sub.add_parser("serve")
    serve.add_argument("--port", type=int, default=8765)
    demo = sub.add_parser("demo")
    demo.add_argument("--port", type=int, default=8766)
    sub.add_parser("once")
    sub.add_parser("export")
    args = parser.parse_args(argv)
    if args.command in ("serve", "demo") and not 1024 <= args.port <= 65535:
        parser.error("port must be 1024–65535")
    if args.command == "demo":
        with ThreadingHTTPServer((HOST, args.port), DemoHandler) as httpd:
            print(f"Demo: http://{HOST}:{args.port}/health", flush=True)
            try:
                httpd.serve_forever()
            except KeyboardInterrupt:
                pass
        return
    interval, timeout, targets = load_config(args.config)
    store = Store(args.db)
    if args.command == "once":
        run_checks(store, targets, timeout)
        print(json.dumps(store.dashboard(targets), ensure_ascii=False, indent=2))
    elif args.command == "export":
        print(store.csv_text(), end="")
    else:
        stop = threading.Event()
        with ThreadingHTTPServer((HOST, args.port), serve_handler(store, targets)) as httpd:
            worker = threading.Thread(target=monitor_loop, args=(store, targets, interval, timeout, stop), daemon=True)
            worker.start()
            print(f"Dashboard: http://{HOST}:{args.port}", flush=True)
            try:
                httpd.serve_forever()
            except KeyboardInterrupt:
                pass
            finally:
                stop.set()
                worker.join(timeout=MAX_TARGETS * timeout + 1)


if __name__ == "__main__":
    main()

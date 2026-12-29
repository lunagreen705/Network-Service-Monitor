import csv
from dataclasses import replace
import io
import json
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from urllib.request import urlopen, Request
from urllib.error import HTTPError

from monitor import DemoHandler, Store, Target, ThreadingHTTPServer, HOST, load_config, probe, run_checks

ROOT = Path(__file__).resolve().parents[1]


class MonitorTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = Store(Path(self.tmp.name) / "test.db")

    def test_real_up_down_recovery_and_events(self):
        server = ThreadingHTTPServer((HOST, 0), DemoHandler)
        port = server.server_port
        loop = threading.Thread(target=server.serve_forever, daemon=True)
        loop.start()
        http = Target("http", "HTTP", "http", port)
        tcp = Target("tcp", "TCP", "tcp", port)
        try:
            run_checks(self.store, [http, tcp], 1)
            run_checks(self.store, [http, tcp], 1)
            self.assertEqual(probe(replace(http, path="/missing"), 1)["status"], "DOWN")
        finally:
            server.shutdown()
            server.server_close()
            loop.join()
        run_checks(self.store, [http, tcp], 1)
        run_checks(self.store, [http, tcp], 1)
        second = ThreadingHTTPServer((HOST, port), DemoHandler)
        loop = threading.Thread(target=second.serve_forever, daemon=True)
        loop.start()
        try:
            run_checks(self.store, [http, tcp], 1)
        finally:
            second.shutdown()
            second.server_close()
            loop.join()
        snapshot = self.store.dashboard([http, tcp])
        self.assertEqual([r["status"] for r in snapshot["series"]["http"]], ["UP", "UP", "DOWN", "DOWN", "UP"])
        self.assertEqual(snapshot["targets"][0]["availability_pct"], 60.0)
        self.assertEqual(len(snapshot["events"]), 6)
        self.assertEqual([(e["previous_status"], e["status"]) for e in reversed(snapshot["events"]) if e["target_id"] == "http"],
                         [(None, "UP"), ("UP", "DOWN"), ("DOWN", "UP")])
        self.assertEqual(len(list(csv.DictReader(io.StringIO(self.store.csv_text())))), 10)

    def test_config_limits_and_disabled(self):
        valid = json.loads((ROOT / "config/demo.json").read_text(encoding="utf-8"))
        file = Path(self.tmp.name) / "config.json"
        for update in [{"host": "example.com"}, {"port": 80}, {"path": "//example.com"}, {"enabled": 1},
                       {"path": "http://outside.invalid"}, {"id": ".."}]:
            cfg = json.loads(json.dumps(valid))
            cfg["targets"][0].update(update)
            file.write_text(json.dumps(cfg), encoding="utf-8")
            with self.assertRaises(ValueError):
                load_config(file)
        valid["targets"][0]["enabled"] = False
        file.write_text(json.dumps(valid), encoding="utf-8")
        _, _, targets = load_config(file)
        self.assertFalse(targets[0].enabled)
        run_checks(self.store, [targets[0]], 0.1)
        self.assertIsNone(self.store.dashboard(targets)["targets"][0]["latest"])

    def test_redirect_refused(self):
        class Redirect(DemoHandler):
            def do_GET(self):
                self.send_response(302)
                self.send_header("Location", "http://outside.invalid")
                self.end_headers()
        server = ThreadingHTTPServer((HOST, 0), Redirect)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            result = probe(Target("x", "x", "http", server.server_port), 1)
            self.assertEqual((result["status"], result["detail"]), ("DOWN", "HTTP 302"))
        finally:
            server.shutdown()
            server.server_close()
            thread.join()

    def test_cli_dashboard_live_http(self):
        def free_port():
            with socket.socket() as s:
                s.bind((HOST, 0))
                return s.getsockname()[1]
        demo_port, dash_port = free_port(), free_port()
        while dash_port == demo_port:
            dash_port = free_port()
        cfg = {"interval_seconds": 2, "timeout_seconds": 1,
               "targets": [{"id": "service", "name": "<script>本機服務</script>", "kind": "http",
                            "port": demo_port, "path": "/health", "enabled": True}]}
        path = Path(self.tmp.name) / "integration.json"
        path.write_text(json.dumps(cfg), encoding="utf-8")
        def launch(*args):
            p = subprocess.Popen([sys.executable, str(ROOT / "monitor.py"), *args],
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            self.addCleanup(stop, p)
            return p
        def stop(p):
            if p.poll() is None:
                p.terminate()
                p.wait(timeout=8)
        def request(url):
            return urlopen(url, timeout=2).read()
        def wait_for(fn):
            deadline = time.monotonic() + 12
            while time.monotonic() < deadline:
                try:
                    if fn():
                        return
                except (OSError, HTTPError, IndexError, TypeError, KeyError):
                    pass
                time.sleep(.1)
            self.fail("HTTP state not observed before deadline")
        demo = launch("demo", "--port", str(demo_port))
        wait_for(lambda: request(f"http://{HOST}:{demo_port}/health") == b"OK")
        launch("--config", str(path), "--db", str(Path(self.tmp.name) / "integration.db"), "serve", "--port", str(dash_port))
        base = f"http://{HOST}:{dash_port}"
        def state():
            return json.loads(request(base + "/api/status"))["targets"][0]["latest"]["status"]
        wait_for(lambda: state() == "UP")
        self.assertIn("服務監控中心".encode(), request(base + "/"))
        with self.assertRaises(HTTPError) as denied:
            urlopen(Request(base + "/api/status", headers={"Host": "outside.invalid"}))
        self.assertEqual(denied.exception.code, 403)
        stop(demo)
        wait_for(lambda: state() == "DOWN")
        launch("demo", "--port", str(demo_port))
        wait_for(lambda: state() == "UP")
        data = json.loads(request(base + "/api/status"))
        self.assertEqual([x["status"] for x in reversed(data["events"])], ["UP", "DOWN", "UP"])
        self.assertIn("DOWN", request(base + "/export.csv").decode("utf-8-sig"))


if __name__ == "__main__":
    unittest.main()

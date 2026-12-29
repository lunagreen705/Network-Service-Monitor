"""Optional Chromium smoke; not a runtime or CI dependency."""
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time

from playwright.sync_api import sync_playwright, expect


def port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def main():
    root = Path(__file__).resolve().parents[1]
    with tempfile.TemporaryDirectory() as tmp:
        a, b = port(), port()
        config = {"interval_seconds": 2, "timeout_seconds": 1, "targets": [
            {"id": "demo_http", "name": "Demo HTTP 健檢", "kind": "http", "port": a, "path": "/health", "enabled": True},
            {"id": "demo_tcp", "name": "Demo TCP 連線", "kind": "tcp", "port": a, "path": "/", "enabled": True}]}
        path = Path(tmp) / "demo.json"
        path.write_text(json.dumps(config), encoding="utf8")
        processes = []

        def launch(*args):
            proc = subprocess.Popen([sys.executable, str(root / "monitor.py"), *args], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            processes.append(proc)
            return proc

        try:
            demo = launch("demo", "--port", str(a))
            time.sleep(.2)
            launch("--config", str(path), "--db", str(Path(tmp) / "demo.db"), "serve", "--port", str(b))
            time.sleep(.4)
            with sync_playwright() as pw:
                options = {"args": ["--no-sandbox"]}
                if os.environ.get("CHROMIUM_PATH"):
                    options["executable_path"] = os.environ["CHROMIUM_PATH"]
                browser = pw.chromium.launch(**options)
                page = browser.new_page(viewport={"width": 1280, "height": 850})
                page.goto("http://127.0.0.1:" + str(b))
                expect(page.locator("#summary")).to_contain_text("正常 2", timeout=12000)
                demo.terminate()
                demo.wait()
                expect(page.locator("#summary")).to_contain_text("異常 2", timeout=12000)
                launch("demo", "--port", str(a))
                expect(page.locator("#summary")).to_contain_text("正常 2", timeout=12000)
                assert "DOWN" in page.locator("#events").inner_text()
                page.set_viewport_size({"width": 375, "height": 812})
                assert page.evaluate("document.documentElement.scrollWidth<=window.innerWidth")
                browser.close()
            print("PASS Chromium live dashboard: UP -> DOWN -> UP, history, mobile 375px no global overflow")
        finally:
            for proc in processes:
                if proc.poll() is None:
                    proc.terminate()
                    proc.wait()


if __name__ == "__main__":
    main()

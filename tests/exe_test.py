"""Проверка готового SwitchTerm.exe: оконный режим и HTTP-режим с реальными сессиями."""
import csv
import os
import socket
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EXE = os.path.join(ROOT, "dist", "SwitchTerm.exe")
SHOT_DIR = os.path.join(os.path.dirname(ROOT), "screenshots")
os.makedirs(SHOT_DIR, exist_ok=True)


def wait_port(port, timeout=25):
    t0 = time.time()
    while time.time() - t0 < timeout:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                return True
        except OSError:
            time.sleep(0.3)
    return False


def kill_tree(proc):
    if proc:
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True)


def main():
    assert os.path.exists(EXE), f"EXE not found: {EXE}"
    mock = None
    http_proc = None
    gui_proc = None
    tmpdir = tempfile.mkdtemp(prefix="st_exe_")
    try:
        mock = subprocess.Popen([sys.executable, os.path.join(ROOT, "tests", "mock_switch.py")], creationflags=0x08000000)
        assert wait_port(2323) and wait_port(2222)

        # 1. HTTP режим готового exe
        http_proc = subprocess.Popen([EXE, "--serve", "--port", "8815", "--data-dir", tmpdir], creationflags=0x08000000)
        assert wait_port(8815, timeout=30), "Bundled exe HTTP server did not start"
        print("Bundled exe HTTP mode started")

        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            browser = p.chromium.launch(executable_path=r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe", headless=True)
            page = browser.new_page(viewport={"width": 1440, "height": 860})
            page.goto("http://127.0.0.1:8815/")
            page.wait_for_selector(".tree-group-row", timeout=15000)
            page.fill("#globalLogin", "admin")
            page.fill("#globalPassword", "secret")
            page.wait_for_timeout(700)

            # Telnet
            page.evaluate("connectToNode({id:'t1', name:'TestTelnet', ip:'127.0.0.1', protocol:'telnet', port:2323})")
            page.wait_for_timeout(3500)
            # SSH
            page.evaluate("connectToNode({id:'s1', name:'TestSSH', ip:'127.0.0.1', protocol:'ssh', port:2222})")
            page.wait_for_timeout(3000)
            # Legacy SSH (только group14-sha1/group1-sha1, ssh-rsa, aes128-cbc)
            page.evaluate("connectToNode({id:'s2', name:'TestSSH-Legacy', ip:'127.0.0.15', protocol:'ssh', port:2224})")
            page.wait_for_timeout(4500)

            texts = page.evaluate("""() => {
                const res = [];
                for (const [sid, s] of state.sessions) {
                    const buf = s.term.buffer.active;
                    let out = [];
                    for (let i = 0; i < buf.length; i++) out.push(buf.getLine(i).translateToString(true));
                    res.push({name: s.meta.name, text: out.join('\\n')});
                }
                return res;
            }""")
            for t in texts:
                assert ("SW-TEST-01>" in t["text"] or "SW-SSH-01>" in t["text"]), f"Session failed: {t}"
            browser.close()
        print("[OK] Bundled exe Telnet & SSH auto-login")

        # 2. Оконный режим готового exe
        gui_tmp = tempfile.mkdtemp(prefix="st_gui_")
        gui_proc = subprocess.Popen([EXE, "--data-dir", gui_tmp, "--test-close-sec", "18"], creationflags=0x08000000)
        time.sleep(13)
        assert gui_proc.poll() is None, f"GUI exe exited prematurely with code {gui_proc.returncode}"

        try:
            from PIL import ImageGrab
            img = ImageGrab.grab()
            shot_path = os.path.join(SHOT_DIR, "07_exe_native_desktop.png")
            img.save(shot_path)
            print("Native desktop screenshot saved:", shot_path)
        except Exception as e:
            print("Screenshot skipped (не обязателен для теста):", e)

        rc = gui_proc.wait(timeout=15)
        print("[OK] Bundled exe native window ran and closed cleanly, code:", rc)
        assert rc == 0

        print("ALL EXE TESTS PASSED")
    finally:
        for pr in (http_proc, gui_proc, mock):
            kill_tree(pr)


if __name__ == "__main__":
    main()

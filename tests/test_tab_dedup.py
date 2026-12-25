"""Браузерный тест: повторные клики по коммутатору не создают дубли вкладок, мёртвая вкладка переподключается."""
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PORT = 8797


def wait_port(port, timeout=20):
    t0 = time.time()
    while time.time() - t0 < timeout:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                return True
        except OSError:
            time.sleep(0.25)
    return False


def kill_tree(proc):
    if proc:
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True)


def term_text(page):
    return page.evaluate("""() => {
        const s = state.sessions.get(state.activeSid);
        if (!s) return '';
        const buf = s.term.buffer.active;
        const out = [];
        for (let i = 0; i < buf.length; i++) out.push(buf.getLine(i).translateToString(true));
        return out.join('\\n');
    }""")


def main():
    tmpdir = tempfile.mkdtemp(prefix="st_dedup_")
    mock_proc = srv_proc = None
    try:
        mock_proc = subprocess.Popen([sys.executable, os.path.join(ROOT, "tests", "mock_switch.py")],
                                     stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=0x08000000)
        assert wait_port(2323), "Mock telnet not started"
        srv_proc = subprocess.Popen(
            [sys.executable, os.path.join(ROOT, "app", "main.py"), "--serve", "--port", str(PORT), "--data-dir", tmpdir],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=0x08000000,
        )
        assert wait_port(PORT), "HTTP server not started"

        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            browser = p.chromium.launch(executable_path=r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe", headless=True)
            ctx = browser.new_context(viewport={"width": 1600, "height": 920}, permissions=["clipboard-read", "clipboard-write"])
            page = ctx.new_page()
            errors, dialogs = [], []
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.on("dialog", lambda d: (dialogs.append(d.message), d.dismiss()))
            page.goto(f"http://127.0.0.1:{PORT}/")
            page.wait_for_selector("#tree", timeout=10000)

            page.fill("#globalLogin", "admin")
            page.fill("#globalPassword", "secret")
            page.evaluate("""() => {
                state.settings.confirm_close_active = false;
                state.nodes = [{id: 'g1', type: 'group', name: 'Тестовый район', children: [
                    {id: 'sw-dedup-1', type: 'switch', name: 'SW-SNRR-01', ip: '127.0.0.1', vendor: 'SNR', protocol: 'telnet', port: 2323}
                ]}];
                state.expanded = new Set(['g1']);
                renderTree();
            }""")

            sel = '#tree .tree-node-row[data-id="sw-dedup-1"]'
            page.click(sel)
            t0 = time.time()
            while time.time() - t0 < 10:
                if "SW-TEST-01>" in term_text(page):
                    break
                page.wait_for_timeout(150)
            assert "SW-TEST-01>" in term_text(page), "Первое подключение не вошло в shell"
            sid1 = page.evaluate("state.activeSid")
            assert page.locator(".tab").count() == 1
            print("[OK] Первый клик: открыта 1 вкладка, автовход прошёл")

            # Повторные человеческие клики с интервалом > 350 мс (обходят только защиту от дребезга)
            for _ in range(3):
                page.wait_for_timeout(450)
                page.click(sel)
            page.wait_for_timeout(800)
            st = page.evaluate("({size: state.sessions.size, dom: document.querySelectorAll('.tab').length, active: state.activeSid})")
            assert st["size"] == 1 and st["dom"] == 1 and st["active"] == sid1, f"Появились дубли вкладок: {st}"
            print("[OK] 3 повторных клика по живому коммутатору: дубли вкладок НЕ создаются")

            # Пункт «Повторить автовход» есть в меню терминала и не ломает уже залогиненную сессию
            page.evaluate("showTermCtxMenu(120, 120, state.activeSid)")
            labels = page.locator("#contextMenu .ctx-item").all_text_contents()
            assert any("Повторить автовход" in l for l in labels), f"Нет пункта в меню: {labels}"
            page.locator("#contextMenu .ctx-item", has_text="Повторить автовход").first.click()
            page.wait_for_timeout(600)
            page.evaluate("apiCall('send_input', state.activeSid, 'whoami\\r')")
            page.wait_for_timeout(1200)
            assert "logged in as admin" in term_text(page), "Сессия сломалась после Повторить автовход в shell"
            page.keyboard.press("Escape")
            print("[OK] Меню «Повторить автовход» работает и безопасно в уже открытом shell")

            # Имитируем обрыв сессии со стороны сервера (закрываем на бэкенде, вкладка остаётся «мёртвой»)
            page.evaluate("apiCall('close_session', state.activeSid)")
            t0 = time.time()
            while time.time() - t0 < 8:
                cur = page.evaluate("state.sessions.get(state.activeSid).state")
                if cur in ("closed", "error"):
                    break
                page.wait_for_timeout(150)
            page.click(sel)
            t0 = time.time()
            while time.time() - t0 < 10:
                txt = term_text(page)
                sid_now = page.evaluate("state.activeSid")
                if sid_now != sid1 and "SW-TEST-01>" in txt:
                    break
                page.wait_for_timeout(150)
            st2 = page.evaluate("({size: state.sessions.size, dom: document.querySelectorAll('.tab').length, active: state.activeSid})")
            assert st2["size"] == 1 and st2["dom"] == 1 and st2["active"] != sid1, f"Мёртвая вкладка не заменена новой: {st2}"
            assert "SW-TEST-01>" in term_text(page), "Переподключение после обрыва не дошло до shell"
            assert len(errors) == 0, f"JS errors: {errors}"
            assert len(dialogs) == 0, f"Native dialogs: {dialogs}"
            print("[OK] Клик по коммутатору с оборванной сессией: мёртвая вкладка заменена одной новой, вход успешен")

            browser.close()
        print("ALL TAB DEDUP TESTS PASSED.")
    finally:
        kill_tree(srv_proc)
        kill_tree(mock_proc)
        shutil.rmtree(tmpdir, ignore_errors=True)


if __name__ == "__main__":
    main()

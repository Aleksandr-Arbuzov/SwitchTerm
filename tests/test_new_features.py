"""Проверка новых улучшений SwitchTerm: DnD, автосортировка, правая панель команд, вставка без системных окон."""
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SHOT_DIR = os.path.join(os.path.dirname(ROOT), "screenshots")
os.makedirs(SHOT_DIR, exist_ok=True)
PORT = 8795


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


def term_text(page, sid=None):
    return page.evaluate("""(sid) => {
        const s = sid ? state.sessions.get(sid) : state.sessions.get(state.activeSid);
        if (!s) return '';
        const buf = s.term.buffer.active;
        const out = [];
        for (let i = 0; i < buf.length; i++) out.push(buf.getLine(i).translateToString(true));
        return out.join('\\n');
    }""", sid)


def main():
    tmpdir = tempfile.mkdtemp(prefix="st_new_")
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
            page.wait_for_selector(".tree-group-row", timeout=10000)

            page.fill("#globalLogin", "admin")
            page.fill("#globalPassword", "secret")
            page.wait_for_timeout(600)

            # 1. Правая панель быстрых команд: расположена справа от терминала, полные длинные команды видны целиком
            long_cmd = "display current-configuration interface GigabitEthernet0/0/1"
            page.evaluate("""(cmd) => {
                state.settings.quick_command_sets.Huawei = [cmd, 'screen-length 0 temporary'];
                state.settings.sort_mode = 'name';
                document.getElementById('qcVendorSelect').value = 'Huawei';
                state.lastQcKey = '';
                renderQuickCommands();
            }""", long_cmd)
            boxes = page.evaluate("""() => {
                const t = document.getElementById('termArea').getBoundingClientRect();
                const q = document.getElementById('qcSidebar').getBoundingClientRect();
                return {tx: t.x, tw: t.width, qx: q.x, qw: q.width, visible: q.width > 50};
            }""")
            assert boxes["visible"] and boxes["qx"] >= boxes["tx"] + boxes["tw"] - 8, f"QC sidebar not on right: {boxes}"
            texts = page.locator("#qcButtons .qc-btn").all_text_contents()
            assert any(t == long_cmd for t in texts), f"Long command truncated: {texts[:3]}"
            print("[OK] Quick commands sidebar on the right, full commands shown")

            # Скрытие/показ кнопкой
            page.click("#toggleQcPanelBtn")
            assert page.locator("#qcSidebar").is_hidden(), "QC sidebar did not hide"
            page.click("#toggleQcPanelBtn")
            assert page.locator("#qcSidebar").is_visible(), "QC sidebar did not show again"
            print("[OK] Quick commands panel toggle works")

            # 2. Автосортировка по имени и номеру (natural sort): папки 2 раньше 10, свитчи 2 раньше 10
            ids = page.evaluate("""() => {
                const g1 = {id:'g10', type:'group', name:'Квартал 10', children:[]};
                const g2 = {id:'g2', type:'group', name:'Квартал 2', children:[
                    {id:'s10', type:'switch', name:'SW-10', ip:'192.0.2.50', vendor:'D-Link', protocol:'telnet', port:2323},
                    {id:'s2', type:'switch', name:'SW-2', ip:'192.0.2.5', vendor:'D-Link', protocol:'telnet', port:2323},
                    {id:'s1', type:'switch', name:'SW-1', ip:'192.0.2.120', vendor:'D-Link', protocol:'telnet', port:23}
                ]};
                const srcG = {id:'gsrc', type:'group', name:'Источник', children:[
                    {id:'smove', type:'switch', name:'SW-move-me', ip:'127.0.0.1', vendor:'D-Link', protocol:'telnet', port:2323}
                ]};
                state.nodes = [g1, srcG, g2];
                state.expanded = new Set(['g10', 'g2', 'gsrc']);
                saveExpanded();
                renderTree();
                return true;
            }""")
            assert ids
            order = page.evaluate("""() => [...document.querySelectorAll('#tree .tree-group-row .t-group-name')].map(e => e.textContent)""")
            assert order.index("Квартал 2") < order.index("Квартал 10"), f"Group natural sort failed: {order}"
            sw_names = page.evaluate("""() => [...document.querySelectorAll('#tree .tree-node-row .t-sw-name')].map(e => e.textContent)""")
            i1, i2, i10 = sw_names.index("SW-1"), sw_names.index("SW-2"), sw_names.index("SW-10")
            assert i1 < i2 < i10, f"Switch natural sort failed: {sw_names}"
            print("[OK] Auto-sort by name/number works (1 < 2 < 10)")

            # 3. Перетаскивание в СВЕРНУТУЮ папку — появляется сразу без открытия/закрытия вручную
            page.evaluate("""() => {
                state.expanded.delete('g2'); // папка свёрнута заранее
                renderTree();
            }""")
            src_sel = '#tree .tree-group-row[data-id="gsrc"]'
            dst_sel = '#tree .tree-group-row[data-id="g2"]'
            page.locator(src_sel).hover()
            page.evaluate("""() => {
                const r = document.querySelector('#tree .tree-node-row[data-id="smove"]');
                r.style.opacity = '1';
            }""")
            page.drag_and_drop('#tree .tree-node-row[data-id="smove"]', dst_sel)
            page.wait_for_timeout(700)
            dnd_check = page.evaluate("""() => {
                const gRow = document.querySelector('#tree .tree-group-row[data-id="g2"]');
                const ch = gRow && gRow.nextElementSibling;
                const swRow = document.querySelector('#tree .tree-node-row[data-id="smove"]');
                return {
                    insideGroupChildren: !!(gRow && ch && ch.classList.contains('tree-children') && ch.contains(swRow)),
                    visibleWithoutClick: !!(swRow && swRow.offsetParent !== null),
                    inModelChildren: !!(findNode('smove') && state.expanded.has('g2'))
                };
            }""")
            assert dnd_check["insideGroupChildren"] and dnd_check["visibleWithoutClick"], f"DnD did not show immediately: {dnd_check}"
            # Проверим, что на диске/в модели тоже переместилось
            model_ok = page.evaluate("""() => {
                let inG2 = false;
                walkNodes(state.nodes, (n) => { if (n.id === 'g2' && (n.children || []).some(c => c.id === 'smove')) inG2 = true; });
                return inG2;
            }""")
            assert model_ok, "Model children not updated after DnD"
            print("[OK] Drag into collapsed folder shows immediately without manual reopen")

            # Сортировка по IP через настройки
            page.click("#settingsBtn")
            page.wait_for_selector("#setSortMode")
            lbl = page.evaluate("""() => [...document.querySelectorAll('#modalBox label')].map(l => l.textContent.trim()).find(t => t.startsWith('Фоновая картинка'))""")
            assert lbl == "Фоновая картинка:", f"Unexpected background label: {lbl}"
            page.select_option("#setSortMode", "ip")
            page.click("#mFoot .btn-primary")
            page.wait_for_selector("#modalBackdrop.hidden", state="attached")
            ip_sorted = page.evaluate("""() => {
                state.expanded.add('g2'); renderTree();
                const gRow = document.querySelector('#tree .tree-group-row[data-id="g2"]');
                return [...gRow.nextElementSibling.querySelectorAll('.t-sw-ip')].map(e => e.textContent.split(' ')[0]);
            }""")
            assert ip_sorted == sorted(ip_sorted, key=lambda x: [int(p) for p in x.split('.')]), f"IP sort wrong: {ip_sorted}"
            print("[OK] Settings label 'Фоновая картинка:' and IP sort OK")

            # 4. Подключаемся к эмулятору Telnet и проверяем клик по быстрой команде справа
            page.evaluate("connectToNode({id:'smove', name:'TestSwitch', ip:'127.0.0.1', vendor:'D-Link', protocol:'telnet', port:2323})")
            page.wait_for_timeout(3500)
            assert "SW-TEST-01>" in term_text(page), "Telnet session did not connect"
            page.select_option("#qcVendorSelect", "Huawei")
            page.wait_for_timeout(200)
            page.locator("#qcButtons .qc-btn", has_text=long_cmd).click()
            page.wait_for_timeout(800)
            assert "Command executed: " + long_cmd in term_text(page), "Click on right-panel command did not reach switch"
            print("[OK] Clicking button in right QC panel sends command to session")

            # 5. Вставка одной строки через событие paste — без окна подтверждения и без системных диалогов
            page.evaluate("""() => {
                const host = document.querySelector('.term-pane.active .term-host');
                const dt = new DataTransfer();
                dt.setData('text/plain', 'cmd_single_paste_ok');
                host.dispatchEvent(new ClipboardEvent('paste', {clipboardData: dt, bubbles: true, cancelable: true}));
            }""")
            page.wait_for_timeout(700)
            assert page.locator("#modalBackdrop.hidden").count() == 1, "Single-line paste opened modal unexpectedly"
            # Одна строка вставляется без автовыполнения (как в Tera Term) — нажимаем Enter и проверяем выполнение
            page.evaluate("apiCall('send_input', state.activeSid, String.fromCharCode(13))")
            page.wait_for_timeout(800)
            assert "Command executed: cmd_single_paste_ok" in term_text(page), "Single-line paste command not executed after Enter"

            # 6. Многострочная вставка (3 строки, БЕЗ \n в конце) — своё окно, последняя строка выполняется Enter'ом
            page.evaluate("""() => {
                const host = document.querySelector('.term-pane.active .term-host');
                const dt = new DataTransfer();
                dt.setData('text/plain', 'first_paste_line\\nsecond_paste_line\\nthird_last_line_no_nl');
                host.dispatchEvent(new ClipboardEvent('paste', {clipboardData: dt, bubbles: true, cancelable: true}));
            }""")
            page.wait_for_selector("#modalBackdrop:not(.hidden)")
            page.click("#mFoot .btn-primary")  # Вставить и выполнить
            page.wait_for_timeout(2000)
            tbuf = term_text(page)
            assert "Command executed: third_last_line_no_nl" in tbuf, f"Last pasted line was not executed:\\n{tbuf[-800:]}"
            assert not dialogs, f"Native JS dialogs appeared: {dialogs}"
            print("[OK] Multi-line paste modal works, last line executed via Enter, zero native dialogs")

            # 7. Правый клик — вставка из буфера
            subprocess.run(["powershell", "-NoProfile", "-Command", "Set-Clipboard -Value 'cmd_right_click_paste'"], check=True)
            cb_check = page.evaluate("apiCall('read_clipboard_text')")
            assert cb_check.get("ok") and "cmd_right_click_paste" in (cb_check.get("text") or ""), f"Backend read_clipboard_text: {cb_check}"
            page.locator(".term-pane.active .term-host").first.click(button="right", position={"x": 150, "y": 150})
            page.wait_for_timeout(700)
            page.evaluate("apiCall('send_input', state.activeSid, String.fromCharCode(13))")
            page.wait_for_timeout(800)
            assert "Command executed: cmd_right_click_paste" in term_text(page), "Right-click pasted command not executed after Enter"
            assert not dialogs, f"Native dialogs on right click: {dialogs}"
            print("[OK] Right-click paste works without system permission dialog")

            # Скриншот чистого интерфейса (учебные данные — подходит и для README на GitHub)
            page.evaluate("""() => {
                state.settings.quick_command_sets.Huawei = ['display current-configuration', 'display interface brief', 'display mac-address', 'screen-length 0 temporary', 'system-view', 'quit'];
                state.settings.quick_command_sets['D-Link'] = ['disable clipaging', 'show switch', 'show fdb', 'show port', 'show vlan', 'config terminal'];
                document.getElementById('qcVendorSelect').value = 'auto';
                localStorage.setItem('st_qc_mode', 'auto');
                state.lastQcKey = '';
                renderQuickCommands();
            }""")
            page.wait_for_timeout(400)
            shot = os.path.join(SHOT_DIR, "new_ui_features.png")
            page.screenshot(path=shot)
            print("Screenshot:", shot)

            assert not errors, f"JS errors: {errors}"
            print("ALL NEW FEATURE TESTS PASSED. Dialogs count =", len(dialogs))
    finally:
        kill_tree(srv_proc)
        kill_tree(mock_proc)
        shutil.rmtree(tmpdir, ignore_errors=True)


if __name__ == "__main__":
    main()

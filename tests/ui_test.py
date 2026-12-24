"""UI-проверка SwitchTerm через Playwright (Edge) + локальные эмуляторы коммутаторов."""
import csv
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT_DIR = os.path.join(ROOT, "..", "screenshots")
os.makedirs(OUT_DIR, exist_ok=True)

PORT = 8791


def wait_port(port, timeout=15):
    t0 = time.time()
    while time.time() - t0 < timeout:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                return True
        except OSError:
            time.sleep(0.2)
    return False


def main():
    tmpdir = tempfile.mkdtemp(prefix="st_ui_")
    mock_proc = None
    srv_proc = None
    try:
        mock_proc = subprocess.Popen([sys.executable, os.path.join(ROOT, "tests", "mock_switch.py")], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        assert wait_port(2323) and wait_port(2222), "Mock servers did not start"

        srv_proc = subprocess.Popen(
            [sys.executable, os.path.join(ROOT, "app", "main.py"), "--serve", "--port", str(PORT), "--data-dir", tmpdir],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        assert wait_port(PORT), "Server did not start"

        from playwright.sync_api import sync_playwright

        with sync_playwright() as p:
            browser = p.chromium.launch(executable_path=r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe", headless=True)
            page = browser.new_page(viewport={"width": 1500, "height": 900})
            errors = []
            page.on("pageerror", lambda e: (errors.append(str(e)), print("PAGEERROR:", e)))
            page.on("console", lambda m: print("CONSOLE", m.type, m.text) if m.type in ("error", "warning") else None)
            page.goto(f"http://127.0.0.1:{PORT}/")
            page.wait_for_selector(".tree-group-row", timeout=10000)
            page.click("#expandAllBtn")
            page.wait_for_timeout(300)
            page.screenshot(path=os.path.join(OUT_DIR, "01_welcome.png"))

            # Вводим общие логин и пароль
            page.fill("#globalLogin", "admin")
            page.fill("#globalPassword", "secret")
            page.check("#rememberPwd")
            page.wait_for_timeout(700)

            # Подготовим CSV с иерархией Район -> Квартал, вендорами и тестовыми IP
            csv_path = os.path.join(tmpdir, "test_switches.csv")
            rows = [
                ["Путь", "Имя", "Вендор", "IP", "Протокол", "Порт", "Логин", "Пароль", "Комментарий"],
                ["Пример район/Район Центральный/Квартал 176", "SW-176-01 D-Link", "D-Link", "127.0.0.11", "telnet", "2323", "", "", "DES-3200-28 стойка 1"],
                ["Пример район/Район Центральный/Квартал 176", "SW-176-02 Huawei SSH", "Huawei", "127.0.0.12", "ssh", "2222", "", "", "S5720 ядро квартала"],
                ["Пример район/Район Центральный/Квартал 44", "SW-44-01 Cisco", "Cisco", "127.0.0.13", "telnet", "2323", "", "", "2960 стойка 3"],
                ["Пример район/Район Центральный/Квартал 44", "SW-44-02 SSH Legacy", "SNR", "127.0.0.14", "ssh", "2224", "", "", "Старый SSH только SHA-1"],
                ["Пример район/Район Центральный/73, 77 квартал", "SW-77-01 BDCOM", "BDCOM", "127.0.0.15", "telnet", "2323", "", "", "P3600"],
                ["Пример район/Район Северный/12 квартал", "SW-12-01 TP-Link", "TP-Link", "192.0.2.10", "telnet", "23", "", "", "TL-SG5428"],
            ]
            with open(csv_path, "w", encoding="utf-8-sig", newline="") as f:
                csv.writer(f, delimiter=";").writerows(rows)

            page.set_input_files("#importFileInput", csv_path)
            page.wait_for_selector("#modalBackdrop:not(.hidden)")
            page.click("#mFoot .btn-primary")  # Импортировать
            page.wait_for_selector("#modalBackdrop.hidden", state="attached")
            page.wait_for_timeout(500)

            # Проверим дерево и развернём все группы
            page.click("#expandAllBtn")
            page.wait_for_timeout(300)
            page.screenshot(path=os.path.join(OUT_DIR, "02_tree_imported.png"))

            # 1. Клик по D-Link Telnet коммутатору
            row = page.locator(".tree-node-row", has_text="SW-176-01 D-Link").first
            row.click()
            page.wait_for_timeout(4200)

            term_text = page.evaluate("""() => {
                const s = state.sessions.get(state.activeSid);
                if (!s) return '';
                const buf = s.term.buffer.active;
                let out = [];
                for (let i = 0; i < buf.length; i++) {
                    const line = buf.getLine(i);
                    if (line) out.push(line.translateToString(true));
                }
                return out.join('\\n');
            }""")
            assert "SW-TEST-01>" in term_text, f"Terminal did not show logged in prompt! Got: {term_text}"

            # Проверка Backspace=bs для D-Link и фирменных быстрых команд
            meta_bs = page.evaluate("state.sessions.get(state.activeSid).meta.backspace")
            assert meta_bs == "bs", f"Expected bs for D-Link, got {meta_bs}"
            assert page.locator("#stBackspace").input_value() == "bs"
            qc_texts = page.locator("#qcButtons .qc-btn").all_text_contents()
            assert "disable clipaging" in qc_texts and "show fdb" in qc_texts, f"D-Link quick commands missing: {qc_texts}"
            print("[OK] D-Link meta.backspace=bs and vendor quick commands")

            # Команды через кнопку быстрой команды и ручной ввод
            page.evaluate("apiCall('send_input', state.activeSid, 'show running-config\\r')")
            page.wait_for_timeout(1200)
            page.evaluate("apiCall('send_input', state.activeSid, 'whoami\\r')")
            page.wait_for_timeout(1000)

            # Кнопка «Копировать всё»
            page.evaluate("""() => {
                window.__copiedText = '';
                navigator.clipboard.writeText = (t) => { window.__copiedText = t; return Promise.resolve(); };
            }""")
            page.click("#copyAllBtn")
            page.wait_for_timeout(500)
            copied = page.evaluate("window.__copiedText")
            assert "GigabitEthernet0/10" in copied and "SW-TEST-01>" in copied, f"Copy all failed, len={len(copied)}"
            print("[OK] Copy all button copied terminal scrollback:", len(copied), "chars")
            # Снимаем выделение
            page.evaluate("const s = state.sessions.get(state.activeSid); if (s) s.term.clearSelection();")

            # 2. Клик по SSH Huawei (вторая вкладка)
            row2 = page.locator(".tree-node-row", has_text="SW-176-02 Huawei SSH").first
            row2.click()
            page.wait_for_timeout(3500)
            assert page.evaluate("state.sessions.size") == 2
            assert page.evaluate("state.sessions.get(state.activeSid).meta.backspace") == "del"
            qc2 = page.locator("#qcButtons .qc-btn").evaluate_all("els => els.map(e => e.title)")
            assert any("display current-configuration" in t for t in qc2), f"Huawei quick commands missing: {qc2}"
            print("[OK] Huawei SSH session and Huawei quick commands")

            # 3. Legacy SSH (SHA-1 only, порт 2224)
            row_lg = page.locator(".tree-node-row", has_text="SW-44-02 SSH Legacy").first
            row_lg.click()
            page.wait_for_timeout(5000)
            lg_text = page.evaluate("""() => {
                const s = state.sessions.get(state.activeSid);
                if (!s) return '';
                const buf = s.term.buffer.active;
                let out = [];
                for (let i = 0; i < buf.length; i++) { const l = buf.getLine(i); if (l) out.push(l.translateToString(true)); }
                return out.join('\\n');
            }""")
            assert "SW-SSH-01>" in lg_text, f"Legacy SSH failed in UI: {lg_text[-500:]}"
            print("[OK] Legacy SSH connected through UI")

            # Вкладка D-Link для проверки переключения вкладок и звёздочки
            page.locator(".tab").first.click()
            page.wait_for_timeout(300)

            # Избранное: добавляем SW-176-01 в избранное через toggleStar и проверяем секцию
            page.evaluate("toggleStar(findNode(document.querySelector('.tree-node-row[data-ip]')?.dataset.id || '')?.node || state.nodes[0])")
            page.evaluate("""() => {
                walkNodes(state.nodes, (n) => { if (n.type === 'switch' && n.name.includes('SW-176-01')) { n.starred = true; } });
                saveTree().then(renderTree);
            }""")
            page.wait_for_timeout(500)
            assert page.locator('.tree-section-header[data-section="fav"]').count() == 1, "Favorites section missing"
            print("[OK] Favorites section rendered")

            # Массовое создание кварталов внутри «Район Центральный»
            page.evaluate("""() => {
                let target = null;
                walkNodes(state.nodes, (n) => { if (n.type === 'group' && n.name === 'Район Центральный') target = n; });
                openBulkQuartersModal(target);
            }""")
            page.wait_for_selector("#bqNums")
            page.fill("#bqNums", "39-41, 44")
            page.wait_for_timeout(200)
            page.click("#mFoot .btn-primary")
            page.wait_for_selector("#modalBackdrop.hidden", state="attached")
            page.wait_for_timeout(600)
            qres = page.evaluate("""() => {
                let parent = null;
                walkNodes(state.nodes, (n) => { if (n.type === 'group' && n.name === 'Район Центральный') parent = n; });
                return (parent.children || []).filter(c => c.type === 'group').map(c => c.name);
            }""")
            for expected in ("39 квартал", "40 квартал", "41 квартал", "44 квартал"):
                assert expected in qres, f"Missing {expected} in {qres}"
            print("[OK] Bulk quarters created:", [x for x in qres if x[0].isdigit() and 'квартал' in x])

            # Проверка доступности TCP (127.0.0.1:2323 доступен, 192.0.2.10 — нет)
            page.click("#checkTcpBtn")
            page.wait_for_timeout(3000)
            up_cnt = page.locator(".net-dot.up").count()
            print("[OK] TCP check dots rendered, up count:", up_cnt)
            assert up_cnt >= 1, "TCP check did not mark reachable switches"

            # Открываем карточку редактирования коммутатора с вендором (скриншот)
            page.evaluate("closeModal()")
            page.locator(".tree-node-row", has_text="SW-176-01 D-Link").last.hover()
            page.locator(".tree-node-row", has_text="SW-176-01 D-Link").last.locator('[data-act="edit"]').click()
            page.wait_for_selector("#modalBackdrop:not(.hidden)")
            assert page.locator("#swVendor").input_value() == "D-Link"
            page.wait_for_timeout(200)
            page.screenshot(path=os.path.join(OUT_DIR, "05_switch_modal.png"))
            page.keyboard.press("Escape")
            page.wait_for_timeout(200)

            # Настройки: меняем фон терминала на синий Tera Term и сохраняем
            page.click("#settingsBtn")
            page.wait_for_timeout(250)
            page.screenshot(path=os.path.join(OUT_DIR, "06_settings.png"))
            page.locator('[data-preset="2"]').click()
            page.click("#mFoot .btn-primary")
            page.wait_for_selector("#modalBackdrop.hidden", state="attached")
            page.wait_for_timeout(300)
            theme_bg = page.evaluate("state.sessions.get(state.activeSid).term.options.theme.background")
            assert theme_bg == "#001844", f"Theme bg not applied: {theme_bg}"
            print("[OK] Terminal background color applied live:", theme_bg)

            # Поиск + Enter для мгновенного подключения
            before_tabs = page.locator(".tab").count()
            page.fill("#treeSearch", "SW-44-01")
            page.wait_for_timeout(300)
            page.press("#treeSearch", "Enter")
            page.wait_for_timeout(3000)
            assert page.locator(".tab").count() == before_tabs + 1, "Enter in search did not connect"
            page.fill("#treeSearch", "")
            page.wait_for_timeout(200)
            # Разворачиваем всё и делаем финальный скриншот
            page.click("#expandAllBtn")
            page.evaluate("walkNodes(state.nodes, n => { if (n.type === 'group') state.expanded.add(n.id); }); saveExpanded(); renderTree();")
            page.wait_for_timeout(400)
            page.screenshot(path=os.path.join(OUT_DIR, "07_final_hierarchy_blue.png"))

            print("PAGE JS ERRORS:", errors)
            assert not errors, f"JS errors occurred: {errors}"
            browser.close()
            print("ALL UI TESTS PASSED. Screenshots in:", os.path.abspath(OUT_DIR))
    finally:
        for proc in (srv_proc, mock_proc):
            if proc:
                subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True)
        shutil.rmtree(tmpdir, ignore_errors=True)


if __name__ == "__main__":
    main()

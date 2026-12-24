"""End-to-end тест нативного оконного режима pywebview (WebView2) с мостом js_api."""
import os
import sys
import tempfile
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "app"))
sys.path.insert(0, os.path.join(ROOT, "tests"))

import webview
from backend import Api
from mock_switch import start_ssh_server, start_telnet_server


def main():
    tmp = tempfile.mkdtemp(prefix="st_native_")
    start_telnet_server(2323)
    start_ssh_server(2222)
    time.sleep(0.3)

    api = Api(data_dir=tmp)
    index_html = os.path.join(ROOT, "app", "web", "index.html")
    win = webview.create_window("SwitchTerm native test", url=index_html, js_api=api, width=1440, height=880)
    api._window = win

    result = {}

    def driver():
        try:
            # Ждём инициализации моста pywebview
            for _ in range(40):
                time.sleep(0.5)
                mode = win.evaluate_js("window.bridgeMode")
                if mode == "pywebview":
                    break
            result["bridgeMode"] = win.evaluate_js("window.bridgeMode")

            # Вводим логин и пароль в DOM и сохраняем
            win.evaluate_js("""
                document.getElementById('globalLogin').value = 'admin';
                document.getElementById('globalPassword').value = 'secret';
            """)
            time.sleep(1.0)

            # Подключаемся к тестовому Telnet коммутатору через connectToNode
            win.evaluate_js("""
                window.__testNode = {id: 'n1', name: 'NativeTelnet', ip: '127.0.0.1', protocol: 'telnet', port: 2323};
                connectToNode(window.__testNode);
            """)
            time.sleep(5.0)

            txt = win.evaluate_js("""
                (() => {
                    const s = state.sessions.get(state.activeSid);
                    if (!s) return 'NO_SESSION';
                    const buf = s.term.buffer.active;
                    let out = [];
                    for (let i = 0; i < buf.length; i++) {
                        const l = buf.getLine(i);
                        if (l) out.push(l.translateToString(true));
                    }
                    return out.join('\\n');
                })()
            """)
            result["terminal"] = txt
            print("=== NATIVE TERMINAL ===")
            print(txt)

            # Скриншот через WebView2? Не обязательно — главное проверка работы js_api моста
            assert "SW-TEST-01>" in txt, "Native pywebview terminal did not receive login prompt!"
            result["ok"] = True
        except Exception as e:
            result["error"] = str(e)
        finally:
            time.sleep(0.5)
            try:
                win.destroy()
            except Exception:
                pass

    threading.Thread(target=driver, daemon=True).start()
    webview.start(gui="edgechromium", debug=False)
    print("Native result ok:", result.get("ok"), "bridgeMode:", result.get("bridgeMode"), "err:", result.get("error"))
    if not result.get("ok"):
        sys.exit(1)
    print("NATIVE PYWEBVIEW TEST PASSED")


if __name__ == "__main__":
    main()

"""SwitchTerm — точка входа.

Режимы:
  SwitchTerm.exe                 — обычное оконное приложение (WebView2)
  SwitchTerm.exe --serve         — локальный веб-режим (http://127.0.0.1:8765)
  python main.py --serve --port 8765
"""
import argparse
import os
import sys
import threading

APP_DIR = os.path.dirname(os.path.abspath(__file__))
if APP_DIR not in sys.path:
    sys.path.insert(0, APP_DIR)

from backend import Api
from server import create_http_server


def resource_path(rel):
    if getattr(sys, "frozen", False):
        base = getattr(sys, "_MEIPASS", APP_DIR)
        return os.path.join(base, rel)
    return os.path.join(APP_DIR, rel)


def main():
    parser = argparse.ArgumentParser(description="SwitchTerm")
    parser.add_argument("--serve", action="store_true", help="Запуск в браузере через локальный HTTP-сервер")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--data-dir", default=None)
    parser.add_argument("--test-close-sec", type=float, default=0, help=argparse.SUPPRESS)
    args = parser.parse_args()

    api = Api(data_dir=args.data_dir)

    if args.serve:
        httpd = create_http_server(api, host=args.host, port=args.port)
        if sys.stdout is not None:
            print(f"SwitchTerm запущен: http://{args.host}:{args.port}/")
        try:
            httpd.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            api.close_all()
        return

    try:
        import webview
    except ImportError as e:
        raise SystemExit(f"Не удалось загрузить pywebview: {e}")

    index_html = resource_path(os.path.join("web", "index.html"))
    # В PyInstaller ресурсы лежат в web/
    if not os.path.exists(index_html):
        index_html = resource_path(os.path.join("app", "web", "index.html"))

    try:
        # AppUserModelID, чтобы Windows группировала окно корректно
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("SwitchTerm.Terminal")
    except Exception:
        pass

    window = webview.create_window(
        "SwitchTerm — терминал коммутаторов",
        url=index_html,
        js_api=api,
        width=1440,
        height=900,
        min_size=(1000, 640),
        background_color="#0b101b",
        text_select=False,
    )
    api._window = window

    def on_closing():
        api._window = None
        api.close_all()
        return True

    window.events.closing += on_closing

    # Внутри локального десктопного окна разрешаем программе доступ к буферу обмена без
    # всплывающего системного окна WebView2 «Сайт запрашивает доступ к буферу обмена (Блокировать)».
    # Текст из буфера уходит только в открытую сессию коммутатора и никуда наружу не передаётся.
    _perm_bound = {"done": False}

    def _bind_clipboard_permission(sender=None):
        try:
            wv = window.gui.webview
            core = sender.CoreWebView2 if sender is not None and getattr(sender, "CoreWebView2", None) else wv.CoreWebView2
            if core is None or _perm_bound["done"]:
                return
            from Microsoft.Web.WebView2.Core import CoreWebView2PermissionState

            def on_permission_requested(s, args):
                try:
                    if "Clipboard" in str(args.PermissionKind):
                        args.State = CoreWebView2PermissionState.Allow
                        try:
                            args.Handled = True
                        except Exception:
                            pass
                except Exception:
                    pass

            core.PermissionRequested += on_permission_requested
            _perm_bound["done"] = True
        except Exception:
            pass

    def on_window_loaded():
        try:
            _bind_clipboard_permission(None)
            wv = window.gui.webview
            wv.CoreWebView2InitializationCompleted += lambda s, e: _bind_clipboard_permission(s)
        except Exception:
            pass

    window.events.loaded += on_window_loaded

    if args.test_close_sec > 0:
        def closer():
            import time
            time.sleep(args.test_close_sec)
            try:
                window.destroy()
            except Exception:
                pass
        threading.Thread(target=closer, daemon=True).start()

    webview.start(gui="edgechromium", debug=False)


if __name__ == "__main__":
    main()

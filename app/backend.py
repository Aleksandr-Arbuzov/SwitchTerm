"""Ядро SwitchTerm: хранение данных, сессии, импорт/экспорт."""
import base64
import csv
import io
import json
import os
import re
import socket
import subprocess
import sys
import threading
import time
import uuid

from crypto_dpapi import decrypt_text, encrypt_text
from sessions import SSHSession, TelnetSession

APP_NAME = "SwitchTerm"

VENDORS = ["Huawei", "Cisco", "SNR", "D-Link", "BDCOM", "TP-Link"]

VENDOR_COMMANDS_DEFAULT = {
    "common": ["enable", "show running-config", "?"],
    "Huawei": ["system-view", "display current-configuration", "display interface brief", "display mac-address", "screen-length 0 temporary", "quit"],
    "Cisco": ["enable", "terminal length 0", "show running-config", "show interfaces status", "show mac address-table", "show ip arp"],
    "SNR": ["enable", "terminal length 0", "show running-config", "show interfaces status", "show mac address-table"],
    "D-Link": ["enable", "disable clipaging", "show switch", "show port", "show fdb", "config terminal"],
    "BDCOM": ["enable", "terminal length 0", "show running-config", "show interface brief", "show mac address-table"],
    "TP-Link": ["enable", "show running-config", "show interface status", "show mac address-table"],
}

DEFAULT_SETTINGS = {
    "login": "",
    "remember_password": False,
    "default_protocol": "telnet",
    "telnet_port": 23,
    "ssh_port": 22,
    "encoding": "utf-8",
    "font_size": 14,
    "font_family": "Consolas, 'Cascadia Mono', 'Courier New', monospace",
    "term_bg_color": "#0c1017",
    "term_fg_color": "#e2e8f0",
    "term_bg_image": "",
    "term_bg_dim": 0.45,
    "term_bg_sidebar": False,
    "sidebar_font_family": "'Fira Code', 'Fira Code Retina', Consolas, monospace",
    "sidebar_font_size": 12.5,
    "sidebar_fg_color": "#e8eff8",
    "sidebar_muted_color": "#7f94ae",
    "sidebar_bg_color": "#0c1624",
    "backspace_default": "del",
    "sort_mode": "name",
    "single_click_connect": True,
    "logging_enabled": True,
    "paste_delay_ms": 5,
    "confirm_close_active": False,
    "quick_commands": ["enable", "show running-config", "?"],
    "quick_command_sets": VENDOR_COMMANDS_DEFAULT,
}


def normalize_vendor(raw):
    if not raw:
        return ""
    s = str(raw).strip()
    low = s.lower().replace("_", " ").replace("  ", " ")
    if low in ("d-link", "dlink", "d link", "д-линк", "длинк"):
        return "D-Link"
    if low in ("tp-link", "tplink", "tp link", "тп-линк", "тплинк"):
        return "TP-Link"
    if "bdcom" in low or "bdkom" in low or "бдком" in low:
        return "BDCOM"
    if "huawei" in low or "хуаве" in low or "huawey" in low:
        return "Huawei"
    if "cisco" in low or "циско" in low:
        return "Cisco"
    if low == "snr" or low.startswith("snr "):
        return "SNR"
    for v in VENDORS:
        if v.lower() == low:
            return v
    return s


def _uuid():
    return uuid.uuid4().hex[:12]


def _safe_filename(s: str) -> str:
    return re.sub(r'[\\/:*?"<>|\s]+', "_", s).strip("_")[:80] or "session"


def sample_tree():
    # Демонстрационное дерево при первом запуске. IP из 192.0.2.0/24 — учебный диапазон (RFC 5737), никому не принадлежит.
    return [
        {
            "id": _uuid(), "type": "group", "name": "Пример (демо-дерево)",
            "children": [
                {
                    "id": _uuid(), "type": "group", "name": "Район Центральный",
                    "children": [
                        {
                            "id": _uuid(), "type": "group", "name": "Квартал 1",
                            "children": [
                                {"id": _uuid(), "type": "switch", "name": "SW-1-01 (D-Link)", "ip": "192.0.2.11", "vendor": "D-Link", "protocol": "telnet", "port": 23, "login": "", "password": "", "notes": "Backspace BS автоматически", "starred": False},
                                {"id": _uuid(), "type": "switch", "name": "SW-1-02 (Huawei, SSH)", "ip": "192.0.2.12", "vendor": "Huawei", "protocol": "ssh", "port": 22, "login": "", "password": "", "notes": "Пример SSH", "starred": True},
                            ],
                        },
                        {
                            "id": _uuid(), "type": "group", "name": "Квартал 2",
                            "children": [
                                {"id": _uuid(), "type": "switch", "name": "SW-2-01 (Cisco)", "ip": "192.0.2.21", "vendor": "Cisco", "protocol": "telnet", "port": 23, "login": "", "password": "", "notes": "", "starred": False},
                            ],
                        },
                    ],
                },
            ],
        }
    ]


class Api:
    def __init__(self, data_dir=None):
        self.lock = threading.RLock()
        if data_dir:
            self.data_dir = data_dir
        else:
            if getattr(sys, "frozen", False):
                base = os.path.dirname(sys.executable)
            else:
                base = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
            self.data_dir = os.path.join(base, "SwitchTerm_data")
            # Если папка недоступна для записи (например Program Files) — используем AppData
            try:
                os.makedirs(self.data_dir, exist_ok=True)
                testfile = os.path.join(self.data_dir, ".wtest")
                with open(testfile, "w") as f:
                    f.write("1")
                os.remove(testfile)
            except OSError:
                self.data_dir = os.path.join(os.environ.get("APPDATA", base), "SwitchTerm")

        os.makedirs(self.data_dir, exist_ok=True)
        self.config_path = os.path.join(self.data_dir, "switchterm_config.json")
        self.logs_dir = os.path.join(self.data_dir, "logs")
        os.makedirs(self.logs_dir, exist_ok=True)

        self.settings = dict(DEFAULT_SETTINGS)
        self.password_enc = ""
        self.session_password = ""  # пароль в памяти на текущую сессию работы программы
        self.nodes = []
        self.sessions = {}   # sid -> session object
        self.meta = {}       # sid -> dict
        self._out_queue = {} # sid -> list of str chunks
        self._out_lock = threading.Lock()
        self._window = None   # pywebview window (может быть None в HTTP-режиме)
        self._load()

    # ---------- persistence ----------
    def _load(self):
        if os.path.exists(self.config_path):
            try:
                with open(self.config_path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                saved_settings = data.get("settings") or {}
                for k, v in saved_settings.items():
                    if k in DEFAULT_SETTINGS:
                        self.settings[k] = v
                # Миграция пользовательских быстрых команд из v1 и объединение наборов команд
                merged_sets = {k: list(v) for k, v in VENDOR_COMMANDS_DEFAULT.items()}
                if isinstance(saved_settings.get("quick_command_sets"), dict):
                    for k, v in saved_settings["quick_command_sets"].items():
                        if isinstance(v, list):
                            merged_sets[k] = [str(x) for x in v]
                elif saved_settings.get("quick_commands"):
                    merged_sets["common"] = list(saved_settings["quick_commands"])
                self.settings["quick_command_sets"] = merged_sets
                self.password_enc = data.get("password_enc", "")
                self.settings["password_enc"] = self.password_enc
                if self.settings.get("remember_password") and self.password_enc:
                    self.session_password = decrypt_text(self.password_enc)
                self.nodes = self._decrypt_tree_passwords(data.get("nodes") or [])
                return
            except Exception as e:
                # Сохраняем битый конфиг для диагностики
                try:
                    os.replace(self.config_path, self.config_path + f".corrupt.{int(time.time())}")
                except OSError:
                    pass
                pass
        self.nodes = sample_tree()
        self._save()

    def _decrypt_tree_passwords(self, nodes):
        for n in nodes:
            if n.get("type") == "switch":
                if n.get("password_enc"):
                    try:
                        n["password"] = decrypt_text(n["password_enc"])
                    except Exception:
                        n["password"] = ""
                else:
                    n.setdefault("password", "")
            else:
                n["children"] = self._decrypt_tree_passwords(n.get("children") or [])
        return nodes

    def _encrypt_tree_for_save(self, nodes):
        out = []
        for n in nodes:
            c = dict(n)
            if c.get("type") == "switch":
                pwd = c.pop("password", "") or ""
                c["password_enc"] = encrypt_text(pwd) if pwd else ""
            else:
                c["children"] = self._encrypt_tree_for_save(c.get("children") or [])
            out.append(c)
        return out

    def _save(self):
        self.settings["password_enc"] = self.password_enc
        data = {
            "version": 1,
            "settings": self.settings,
            "password_enc": self.password_enc,
            "nodes": self._encrypt_tree_for_save(self.nodes),
        }
        tmp = self.config_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp, self.config_path)

    def get_state(self):
        with self.lock:
            s = {k: v for k, v in self.settings.items() if k != "password_enc"}
            active = [dict(m) for m in self.meta.values() if m.get("state") in ("connecting", "connected")]
            return {
                "ok": True,
                "settings": s,
                "password": self.session_password,
                "nodes": self.nodes,
                "data_dir": self.data_dir,
                "logs_dir": self.logs_dir,
                "active_sessions": active,
            }

    # ---------- settings & tree ----------
    def save_settings(self, new_settings, password=None):
        with self.lock:
            for k, v in (new_settings or {}).items():
                if k in DEFAULT_SETTINGS:
                    self.settings[k] = v
            if password is not None:
                self.session_password = password
            if self.settings.get("remember_password"):
                self.password_enc = encrypt_text(self.session_password) if self.session_password else ""
            else:
                self.password_enc = ""
            self._save()
            s = {k: v for k, v in self.settings.items() if k != "password_enc"}
            return {"ok": True, "settings": s}

    def save_credentials(self, login, password, remember):
        with self.lock:
            self.settings["login"] = login or ""
            self.session_password = password or ""
            self.settings["remember_password"] = bool(remember)
            self.password_enc = encrypt_text(self.session_password) if (remember and self.session_password) else ""
            self._save()
            return {"ok": True}

    def save_tree(self, nodes):
        with self.lock:
            self.nodes = self._decrypt_tree_passwords(json.loads(json.dumps(nodes or [])))
            self._save()
            return {"ok": True, "nodes": self.nodes}

    # ---------- sessions ----------
    def _emit_chunk(self, sid, data_bytes):
        with self._out_lock:
            lst = self._out_queue.setdefault(sid, [])
            lst.append(base64.b64encode(data_bytes).decode("ascii"))
            # ограничение очереди на случай, если фронт завис
            if len(lst) > 5000:
                del lst[:1000]

    def _on_state(self, sid, state, detail):
        with self.lock:
            m = self.meta.get(sid)
            if m is not None:
                m["state"] = state
                m["detail"] = detail
        msg = f"\r\n\x1b[91m[SwitchTerm: {detail}]\x1b[0m\r\n" if state in ("error", "closed") else ""
        if msg:
            self._emit_chunk(sid, msg.encode("utf-8"))
        if self._window is not None:
            try:
                payload = json.dumps({"sid": sid, "state": state, "detail": detail}, ensure_ascii=False)
                self._window.evaluate_js(f"window.onSessionState && window.onSessionState({payload})")
            except Exception:
                pass

    def flush_outputs(self):
        """Возвращает и очищает накопленный вывод сессий (вызывается фронтом поллингом)."""
        with self._out_lock:
            if not self._out_queue:
                return {}
            res = {sid: chunks for sid, chunks in self._out_queue.items() if chunks}
            self._out_queue = {sid: [] for sid in self._out_queue}
            return res

    def poll(self):
        chunks = self.flush_outputs()
        with self.lock:
            states = {sid: (m["state"], m.get("detail") or "") for sid, m in self.meta.items()}
        return {"chunks": chunks, "states": states}

    def connect(self, params):
        with self.lock:
            protocol = (params.get("protocol") or self.settings["default_protocol"] or "telnet").lower()
            if protocol not in ("telnet", "ssh"):
                protocol = "telnet"
            host = (params.get("host") or params.get("ip") or "").strip()
            if not host:
                return {"ok": False, "error": "Не указан IP-адрес коммутатора"}
            # Поддержка вида 10.1.1.1:2323 в поле IP
            if ":" in host and host.count(":") == 1:
                h, p = host.rsplit(":", 1)
                if p.isdigit():
                    host = h
                    params = dict(params, port=int(p))
            default_port = int(self.settings["ssh_port"] if protocol == "ssh" else self.settings["telnet_port"])
            port = int(params.get("port") or default_port)
            use_global_login = not (params.get("login") or "").strip()
            use_global_pwd = not (params.get("password") or "")
            login = params.get("login") if params.get("login") is not None else ""
            login = login.strip() if login else (self.settings.get("login") or "")
            password = params.get("password") or ""
            if not password:
                password = self.session_password

            sid = uuid.uuid4().hex[:12]
            name = params.get("name") or host
            log_path = None
            if self.settings.get("logging_enabled"):
                ts = time.strftime("%Y-%m-%d")
                fname = f"{ts}_{_safe_filename(name)}_{_safe_filename(host)}_{protocol}.log"
                log_path = os.path.join(self.logs_dir, fname)

            common = dict(host=host, port=port, protocol=protocol, username=login, password=password,
                          autologin=params.get("autologin", True) and bool(login or password),
                          cols=int(params.get("cols") or 110), rows=int(params.get("rows") or 30))
            encoding = self.settings.get("encoding", "utf-8")
            vendor = normalize_vendor(params.get("vendor") or "")
            bs_param = params.get("backspace") or ""
            if bs_param in ("bs", "del"):
                backspace_mode = bs_param
            elif vendor == "D-Link":
                backspace_mode = "bs"
            else:
                backspace_mode = self.settings.get("backspace_default", "del") if self.settings.get("backspace_default") in ("bs", "del") else "del"
            common["backspace"] = backspace_mode
            common["vendor"] = vendor
            cls = SSHSession if protocol == "ssh" else TelnetSession
            sess = cls(sid, common, self._emit_chunk, self._on_state, encoding=encoding, log_path=log_path)
            self.sessions[sid] = sess
            meta = {
                "sid": sid, "node_id": params.get("node_id"),
                "name": name, "host": host, "port": port, "protocol": protocol,
                "vendor": vendor, "backspace": backspace_mode,
                "state": "connecting", "detail": "Подключение...",
                "use_global_login": use_global_login, "use_global_pwd": use_global_pwd,
                "params": common,
            }
            self.meta[sid] = meta
            threading.Thread(target=sess.run, daemon=True).start()
            return {"ok": True, "sid": sid, "meta": {k: v for k, v in meta.items() if k != "params"}}

    def reconnect(self, sid):
        with self.lock:
            old = self.meta.get(sid)
            if not old:
                return {"ok": False, "error": "Сессия не найдена"}
            if old["state"] in ("connecting", "connected"):
                self.close_session(sid)
            p = dict(old["params"])
            p["name"] = old["name"]
            p["node_id"] = old.get("node_id")
            # Если использовались общие учётные данные — берём актуальные сверху
            if old.get("use_global_login"):
                p["login"] = ""
            if old.get("use_global_pwd"):
                p["password"] = ""
            return self.connect(p)

    def send_input(self, sid, text, force_slow=False):
        sess = self.sessions.get(sid)
        if not sess:
            return {"ok": False}
        try:
            data = text.encode(sess.encoding, errors="replace")
        except Exception:
            data = text.encode("utf-8", errors="replace")

        delay_ms = int(self.settings.get("paste_delay_ms") or 0)
        is_multiline = (b"\n" in data or b"\r" in data)
        if is_multiline and delay_ms > 0 and (force_slow or len(text) > 80):
            normalized = text.replace("\r\n", "\n").replace("\r", "\n")
            lines = normalized.split("\n")
            nl = "\r\n" if sess.params.get("protocol") == "telnet" else "\r"

            def slow_send():
                trailing_nl = normalized.endswith("\n")
                send_lines = lines[:-1] if (trailing_nl and lines and lines[-1] == "") else lines
                for idx, line in enumerate(send_lines):
                    if sess.stop_event.is_set():
                        break
                    chunk = line
                    if idx < len(send_lines) - 1 or trailing_nl:
                        chunk += nl
                    if chunk:
                        try:
                            sess.send_input(chunk.encode(sess.encoding, errors="replace"))
                        except Exception:
                            break
                    time.sleep(delay_ms / 1000.0)
            threading.Thread(target=slow_send, daemon=True).start()
        else:
            try:
                sess.send_input(data)
            except Exception:
                return {"ok": False}
        return {"ok": True}

    def resize(self, sid, cols, rows):
        sess = self.sessions.get(sid)
        if sess:
            try:
                sess.resize(int(cols), int(rows))
            except Exception:
                pass
        return {"ok": True}

    def read_clipboard_text(self):
        """Читает текст из буфера обмена Windows напрямую, минуя браузерные запросы разрешений."""
        import ctypes
        from ctypes import wintypes
        CF_UNICODETEXT = 13
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        user32.OpenClipboard.argtypes = [wintypes.HWND]
        user32.OpenClipboard.restype = wintypes.BOOL
        user32.IsClipboardFormatAvailable.argtypes = [wintypes.UINT]
        user32.IsClipboardFormatAvailable.restype = wintypes.BOOL
        user32.GetClipboardData.argtypes = [wintypes.UINT]
        user32.GetClipboardData.restype = wintypes.HANDLE
        user32.CloseClipboard.restype = wintypes.BOOL
        kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
        kernel32.GlobalLock.restype = ctypes.c_void_p
        kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
        kernel32.GlobalUnlock.restype = wintypes.BOOL
        for _ in range(5):
            if user32.OpenClipboard(None):
                break
            time.sleep(0.05)
        else:
            return {"ok": False, "error": "Буфер обмена занят другой программой"}
        try:
            if not user32.IsClipboardFormatAvailable(CF_UNICODETEXT):
                return {"ok": True, "text": ""}
            handle = user32.GetClipboardData(CF_UNICODETEXT)
            if not handle:
                return {"ok": True, "text": ""}
            ptr = kernel32.GlobalLock(handle)
            if not ptr:
                return {"ok": True, "text": ""}
            try:
                text = ctypes.wstring_at(ptr)
            finally:
                kernel32.GlobalUnlock(handle)
            return {"ok": True, "text": text}
        except Exception as e:
            return {"ok": False, "error": str(e)}
        finally:
            user32.CloseClipboard()

    def retry_autologin(self, sid, creds=None):
        """Повторяет автоматический вход в уже открытой сессии (например, если застряла на login:)."""
        sess = self.sessions.get(sid)
        if not sess:
            return {"ok": False, "error": "Сессия не найдена"}
        with self.lock:
            meta = self.meta.get(sid) or {}
        if isinstance(creds, dict):
            if meta.get("use_global_login") and "login" in creds:
                sess.params["username"] = (creds.get("login") or "").strip()
            if meta.get("use_global_pwd") and "password" in creds:
                sess.params["password"] = creds.get("password") or ""
        try:
            sess.retry_autologin()
            return {"ok": True}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def set_term_background(self, b64):
        """Сохраняет фоновую картинку терминала (JPEG/PNG байты в base64) в папку данных."""
        try:
            raw = base64.b64decode(b64 or "")
        except Exception:
            return {"ok": False, "error": "Некорректные данные картинки"}
        if not raw or len(raw) < 20:
            return {"ok": False, "error": "Пустая картинка"}
        if len(raw) > 10 * 1024 * 1024:
            return {"ok": False, "error": "Файл слишком большой (более 10 МБ)"}
        bg_dir = os.path.join(self.data_dir, "backgrounds")
        os.makedirs(bg_dir, exist_ok=True)
        fname = "term_bg.jpg"
        for old in os.listdir(bg_dir):
            if old.startswith("term_bg."):
                try:
                    os.remove(os.path.join(bg_dir, old))
                except OSError:
                    pass
        with open(os.path.join(bg_dir, fname), "wb") as f:
            f.write(raw)
        with self.lock:
            self.settings["term_bg_image"] = fname
            self._save()
        return {"ok": True, "image": fname}

    def get_term_background(self):
        fname = os.path.basename(str(self.settings.get("term_bg_image") or ""))
        if not fname:
            return {"ok": False}
        full = os.path.join(self.data_dir, "backgrounds", fname)
        if not os.path.isfile(full):
            return {"ok": False}
        try:
            with open(full, "rb") as f:
                raw = f.read()
            ext = os.path.splitext(fname)[1].lower()
            mime = {".png": "image/png", ".webp": "image/webp", ".bmp": "image/bmp", ".gif": "image/gif"}.get(ext, "image/jpeg")
            b64 = base64.b64encode(raw).decode("ascii")
            return {"ok": True, "data_url": f"data:{mime};base64," + b64}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def import_teraterm_style(self, ini_path=None):
        """Подтягивает шрифт, цвет текста и фоновую картинку из конфигов Tera Term (TERATERM.INI и theme/ImageFile.INI)."""
        candidates = []
        if ini_path:
            candidates.append(ini_path)
        pf_x86 = os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")
        pf = os.environ.get("ProgramFiles", r"C:\Program Files")
        appdata = os.environ.get("APPDATA", "")
        for base in (pf_x86, pf):
            if base:
                candidates.append(os.path.join(base, "teraterm", "TERATERM.INI"))
        if appdata:
            candidates.append(os.path.join(appdata, "teraterm", "TERATERM.INI"))
        found = next((p for p in candidates if p and os.path.isfile(p)), None)
        if not found:
            return {"ok": False, "error": "Не нашёл TERATERM.INI в стандартных папках Tera Term. Можно выбрать картинку и шрифт вручную ниже."}

        try:
            with open(found, "rb") as f:
                raw = f.read()
            text = None
            for enc in ("cp932", "utf-8", "cp1251"):
                try:
                    text = raw.decode(enc)
                    break
                except UnicodeDecodeError:
                    continue
            if text is None:
                text = raw.decode("cp1251", errors="replace")
        except OSError as e:
            return {"ok": False, "error": f"Не удалось прочитать {found}: {e}"}

        vals = {}
        for line in text.splitlines():
            s = line.strip()
            if not s or s.startswith(";"):
                continue
            if "=" in s:
                k, v = s.split("=", 1)
                vals[k.strip().lower()] = v.strip()

        applied = []
        with self.lock:
            # Шрифт: VTFont=Fira Code Retina,0,-16,204
            vtfont = vals.get("vtfont", "")
            if vtfont:
                parts = [p.strip() for p in vtfont.split(",")]
                fname = parts[0]
                if fname:
                    self.settings["font_family"] = f"'{fname}', 'Fira Code', Consolas, monospace"
                    applied.append(f"шрифт {fname}")
                try:
                    lh = abs(int(parts[2]))
                    if 8 <= lh <= 40:
                        self.settings["font_size"] = lh
                except (IndexError, ValueError):
                    pass

            # Цвета: VTColor=173,255,255,0,0,0
            vtcolor = vals.get("vtcolor", "")
            if vtcolor:
                try:
                    nums = [int(x.strip()) for x in vtcolor.split(",")[:6]]
                    if len(nums) == 6 and all(0 <= n <= 255 for n in nums):
                        self.settings["term_fg_color"] = "#{:02x}{:02x}{:02x}".format(*nums[:3])
                        self.settings["term_bg_color"] = "#{:02x}{:02x}{:02x}".format(*nums[3:])
                        applied.append("цвет текста")
                except ValueError:
                    pass

            # Фоновая картинка из theme/ImageFile.INI
            img_ini = os.path.join(os.path.dirname(found), "theme", "ImageFile.INI")
            if os.path.isfile(img_ini):
                try:
                    with open(img_ini, "rb") as f:
                        iraw = f.read().decode("cp932", errors="replace")
                    ivals = {}
                    for line in iraw.splitlines():
                        s = line.strip()
                        if s and not s.startswith((";", ":")) and "=" in s:
                            k, v = s.split("=", 1)
                            ivals[k.strip().lower()] = v.strip()
                    img_path = ivals.get("bgdestfile", "").strip('"').strip()
                    if img_path and os.path.isfile(img_path):
                        ext = os.path.splitext(img_path)[1].lower()
                        if ext in (".jpg", ".jpeg", ".png", ".webp", ".bmp", ".gif"):
                            bg_dir = os.path.join(self.data_dir, "backgrounds")
                            os.makedirs(bg_dir, exist_ok=True)
                            for old in os.listdir(bg_dir):
                                if old.startswith("term_bg."):
                                    try:
                                        os.remove(os.path.join(bg_dir, old))
                                    except OSError:
                                        pass
                            fname = "term_bg" + ext
                            with open(img_path, "rb") as src, open(os.path.join(bg_dir, fname), "wb") as dst:
                                dst.write(src.read())
                            self.settings["term_bg_image"] = fname
                            applied.append("фоновая картинка")
                            try:
                                alpha = int(ivals.get("bgsrc1alpha") or "64")
                                if 0 <= alpha <= 220:
                                    self.settings["term_bg_dim"] = round(alpha / 255.0, 3)
                            except ValueError:
                                pass
                except OSError:
                    pass

            self._save()
            s_out = {k: v for k, v in self.settings.items() if k != "password_enc"}
        bg_res = self.get_term_background()
        return {"ok": True, "settings": s_out, "applied": applied,
                "data_url": bg_res.get("data_url") if bg_res.get("ok") else "",
                "message": "Из Tera Term подгружено: " + (", ".join(applied) if applied else "настройки")}

    def clear_term_background(self):
        bg_dir = os.path.join(self.data_dir, "backgrounds")
        if os.path.isdir(bg_dir):
            for old in os.listdir(bg_dir):
                if old.startswith("term_bg."):
                    try:
                        os.remove(os.path.join(bg_dir, old))
                    except OSError:
                        pass
        with self.lock:
            self.settings["term_bg_image"] = ""
            self._save()
        return {"ok": True}

    def set_backspace(self, sid, mode):
        mode = "bs" if mode == "bs" else "del"
        sess = self.sessions.get(sid)
        if sess:
            sess.backspace_mode = mode
        with self.lock:
            if sid in self.meta:
                self.meta[sid]["backspace"] = mode
                self.meta[sid]["params"]["backspace"] = mode
        return {"ok": True, "backspace": mode}

    def check_many_tcp(self, items):
        """Быстрая параллельная проверка TCP-портов списка коммутаторов."""
        from concurrent.futures import ThreadPoolExecutor

        items = items or []
        result = {}
        if not items:
            return {"ok": True, "results": result}

        def probe(item):
            host = str(item.get("ip") or item.get("host") or "").strip()
            port = int(item.get("port") or 23)
            if not host:
                return host, port, False, None
            t0 = time.time()
            try:
                with socket.create_connection((host, port), timeout=1.8):
                    return host, port, True, int((time.time() - t0) * 1000)
            except Exception:
                return host, port, False, None

        with ThreadPoolExecutor(max_workers=64) as ex:
            for host, port, ok, ms in ex.map(probe, items):
                if host:
                    result[host] = {"ok": ok, "ms": ms, "port": port}
        return {"ok": True, "results": result}

    def close_session(self, sid):
        with self.lock:
            sess = self.sessions.pop(sid, None)
            self.meta.pop(sid, None)
            with self._out_lock:
                self._out_queue.pop(sid, None)
            if sess:
                sess.close()
            return {"ok": True}

    def close_all(self):
        for sid in list(self.sessions.keys()):
            self.close_session(sid)
        return {"ok": True}

    # ---------- ping & tools ----------
    def ping(self, host):
        host = (host or "").strip()
        if not host:
            return {"ok": False, "error": "Пустой IP"}
        try:
            creationflags = 0x08000000 if sys.platform.startswith("win") else 0  # CREATE_NO_WINDOW
            proc = subprocess.run(
                ["ping", "-n", "2", "-w", "1500", host] if sys.platform.startswith("win") else ["ping", "-c", "2", "-W", "2", host],
                capture_output=True, timeout=6, creationflags=creationflags,
            )
            raw = proc.stdout or proc.stderr or b""
            text = raw.decode("cp866", errors="replace")
            if "╨" in text or "\ufffd" in text[:50]:
                text = raw.decode("utf-8", errors="replace")
            # Небольшая очистка пустых строк
            lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
            return {"ok": proc.returncode == 0, "output": "\n".join(lines), "code": proc.returncode}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def check_tcp(self, host, port):
        host = (host or "").strip()
        port = int(port or 23)
        t0 = time.time()
        try:
            with socket.create_connection((host, port), timeout=2.5):
                ms = int((time.time() - t0) * 1000)
                return {"ok": True, "ms": ms, "message": f"{host}:{port} доступен ({ms} мс)"}
        except Exception as e:
            return {"ok": False, "ms": None, "message": f"{host}:{port} недоступен: {e}"}

    def open_folder(self, path=None):
        target = path or self.logs_dir
        try:
            os.makedirs(target, exist_ok=True)
            if sys.platform.startswith("win"):
                os.startfile(target)
            return {"ok": True}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    # ---------- import / export ----------
    def export_data(self, fmt="csv"):
        with self.lock:
            if fmt == "json":
                payload = {
                    "version": 1,
                    "password_enc": self.password_enc,
                    "settings": {k: v for k, v in self.settings.items() if k != "password_enc"},
                    "nodes": self._encrypt_tree_for_save(self.nodes),
                }
                raw = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
                return {"ok": True, "filename": f"SwitchTerm_backup_{time.strftime('%Y%m%d')}.json",
                        "base64": base64.b64encode(raw).decode("ascii")}

            rows = [["Путь", "Имя", "Вендор", "IP", "Протокол", "Порт", "Логин", "Пароль", "Комментарий"]]
            def walk(nodes, prefix):
                for n in nodes:
                    if n.get("type") == "group":
                        walk(n.get("children") or [], f"{prefix}{n['name']}/")
                    else:
                        rows.append([
                            prefix.rstrip("/"), n.get("name", ""), n.get("vendor", "") or "", n.get("ip", ""),
                            n.get("protocol") or "telnet", str(n.get("port") or ""),
                            n.get("login") or "", "", n.get("notes") or "",
                        ])
            walk(self.nodes, "")

            if fmt == "xlsx":
                from openpyxl import Workbook
                wb = Workbook()
                ws = wb.active
                ws.title = "Коммутаторы"
                for r in rows:
                    ws.append(r)
                buf = io.BytesIO()
                wb.save(buf)
                raw = buf.getvalue()
                fname = f"SwitchTerm_switches_{time.strftime('%Y%m%d')}.xlsx"
            else:
                buf = io.StringIO()
                w = csv.writer(buf, delimiter=";", quoting=csv.QUOTE_MINIMAL, lineterminator="\r\n")
                w.writerows(rows)
                raw = buf.getvalue().encode("utf-8-sig")
                fname = f"SwitchTerm_switches_{time.strftime('%Y%m%d')}.csv"
            return {"ok": True, "filename": fname, "base64": base64.b64encode(raw).decode("ascii")}

    def save_to_disk(self, filename, b64content, subfolder=None):
        """Нативный диалог сохранения (pywebview) или сохранение в папку data/exports."""
        raw = base64.b64decode(b64content)
        if self._window is not None:
            try:
                import webview
                result = self._window.create_file_dialog(
                    webview.SAVE_DIALOG, save_filename=filename, file_types=("Все файлы (*.*)",)
                )
                if result:
                    path = result if isinstance(result, str) else result[0]
                    with open(path, "wb") as f:
                        f.write(raw)
                    return {"ok": True, "path": path}
                return {"ok": False, "cancelled": True}
            except Exception:
                pass
        export_dir = os.path.join(self.data_dir, "exports")
        os.makedirs(export_dir, exist_ok=True)
        out_path = os.path.join(export_dir, filename)
        with open(out_path, "wb") as f:
            f.write(raw)
        return {"ok": True, "path": out_path}

    def import_template(self):
        header = "Путь;Имя;Вендор;IP;Протокол;Порт;Логин;Пароль;Комментарий\r\n"
        sample = (
            "Район Центральный/Квартал 1;SW-1-01;D-Link;192.0.2.11;telnet;23;;;Backspace BS автоматически\r\n"
            "Район Центральный/Квартал 1;SW-1-02;Huawei;192.0.2.12;ssh;22;;Ядро квартала\r\n"
        )
        raw = (header + sample).encode("utf-8-sig")
        return {"ok": True, "filename": "SwitchTerm_template.csv", "base64": base64.b64encode(raw).decode("ascii")}

    def import_file(self, filename, b64data, mode="merge", target_group_id=None):
        raw = base64.b64decode(b64data)
        lower = filename.lower()
        try:
            if lower.endswith(".json"):
                data = json.loads(raw.decode("utf-8-sig"))
                nodes = self._decrypt_tree_passwords(data.get("nodes") if isinstance(data, dict) else data)
                if mode == "replace":
                    with self.lock:
                        self.nodes = nodes
                        self._save()
                    return {"ok": True, "added": 0, "updated": 0, "nodes": self.nodes, "message": "Дерево заменено из JSON-копии"}
                with self.lock:
                    added = 0
                    for top in nodes or []:
                        if top.get("type") == "group":
                            self._merge_group_into(self.nodes, top)
                            added += 1
                        else:
                            target_list = self._find_group_children(self.nodes, target_group_id)
                            self._upsert_switch(target_list, top)
                            added += 1
                    self._save()
                return {"ok": True, "added": added, "updated": 0, "nodes": self.nodes, "message": "Импорт JSON выполнен"}

            if lower.endswith(".xlsx"):
                from openpyxl import load_workbook
                wb = load_workbook(io.BytesIO(raw), read_only=True, data_only=True)
                ws = wb.worksheets[0]
                table = [[("" if c is None else str(c).strip()) for c in row] for row in ws.iter_rows(values_only=True)]
            else:
                text = None
                for enc in ("utf-8-sig", "cp1251"):
                    try:
                        text = raw.decode(enc)
                        break
                    except UnicodeDecodeError:
                        continue
                if text is None:
                    text = raw.decode("utf-8", errors="replace")
                sample_line = next((ln for ln in text.splitlines() if ln.strip()), "")
                delim = ";" if sample_line.count(";") >= sample_line.count(",") else ","
                if sample_line.count("\t") > sample_line.count(delim):
                    delim = "\t"
                table = [[c.strip() for c in row] for row in csv.reader(io.StringIO(text), delimiter=delim)]
        except Exception as e:
            return {"ok": False, "error": f"Не удалось прочитать файл: {e}"}

        target_tree = [] if mode == "replace" else None
        added, updated, errors = self._import_table(table, target_group_id, target_tree)
        with self.lock:
            if mode == "replace":
                self.nodes = target_tree
            self._save()
        msg = f"Добавлено коммутаторов: {added}"
        if updated:
            msg += f", обновлено существующих: {updated}"
        if errors:
            msg += f", пропущено строк: {len(errors)}"
        return {"ok": True, "added": added, "updated": updated, "errors": errors[:10], "nodes": self.nodes, "message": msg}

    def _import_table(self, table, target_group_id=None, target_tree=None):
        table = [r for r in table if any(str(c).strip() for c in r)]
        if not table:
            return 0, 0, ["Файл пуст"]

        def norm(h):
            return str(h).strip().lower().replace("ё", "е")

        first_norm = [norm(c) for c in table[0]]
        header_keys = {"ip", "ip-адрес", "ip адрес", "адрес", "путь", "имя", "название", "коммутатор", "port", "порт"}
        has_header = bool(set(first_norm) & header_keys)

        ip_names = {"ip", "ip-адрес", "ip адрес", "адрес", "address", "host", "хост"}
        name_names = {"имя", "название", "name", "коммутатор", "switch", "hostname"}
        path_names = {"путь", "иерархия", "path", "группы", "group_path"}
        g1_names = {"группа", "уровень 1", "уровень1", "город", "область", "group", "level1"}
        g2_names = {"подгруппа", "уровень 2", "уровень2", "квартал", "район", "подразделение", "subgroup", "level2"}
        g3_names = {"уровень 3", "уровень3", "квартал", "узел", "level3"}
        proto_names = {"протокол", "protocol"}
        port_names = {"порт", "port"}
        login_names = {"логин", "login", "username", "пользователь"}
        pass_names = {"пароль", "password"}
        vendor_names = {"вендор", "модель", "марка", "бренд", "vendor", "brand", "manufacturer"}
        notes_names = {"комментарий", "примечание", "описание", "notes", "comment"}

        def col(candidates):
            for i, h in enumerate(first_norm):
                if h in candidates:
                    return i
            return None

        if has_header:
            c_ip = col(ip_names)
            c_name = col(name_names)
            c_path = col(path_names)
            c_g1 = col(g1_names)
            c_g2 = col(g2_names)
            c_g3 = col(g3_names)
            c_proto = col(proto_names)
            c_port = col(port_names)
            c_login = col(login_names)
            c_pass = col(pass_names)
            c_vendor = col(vendor_names)
            c_notes = col(notes_names)
            data_rows = table[1:]
        else:
            # Без заголовка: Группа;Подгруппа;Имя;IP;Протокол;Порт;Логин;Пароль
            c_path, c_g1, c_g2, c_g3 = None, 0, 1, None
            c_name, c_ip, c_proto, c_port, c_login, c_pass, c_notes, c_vendor = 2, 3, 4, 5, 6, 7, None, None
            data_rows = table

        def cell(row, idx):
            if idx is None or idx >= len(row):
                return ""
            return str(row[idx]).strip()

        added = updated = 0
        errors = []
        with self.lock:
            for line_no, row in enumerate(data_rows, start=2 if has_header else 1):
                ip = cell(row, c_ip)
                if not ip:
                    continue
                port = cell(row, c_port)
                if ":" in ip and ip.count(":") == 1:
                    h, p = ip.rsplit(":", 1)
                    if p.isdigit():
                        ip = h.strip()
                        if not port:
                            port = p
                proto = cell(row, c_proto).lower()
                if proto in ("ssh2", "ss"):
                    proto = "ssh"
                if proto not in ("telnet", "ssh"):
                    proto = "telnet"

                groups = []
                if c_path is not None and cell(row, c_path):
                    parts = re.split(r"[/\\>]+", cell(row, c_path))
                    groups = [p.strip() for p in parts if p.strip()]
                else:
                    for idx in (c_g1, c_g2, c_g3):
                        val = cell(row, idx)
                        if val:
                            groups.append(val)

                name = cell(row, c_name) or ip
                item = {
                    "id": _uuid(), "type": "switch", "name": name, "ip": ip,
                    "protocol": proto,
                    "port": int(port) if port.isdigit() else None,
                    "vendor": normalize_vendor(cell(row, c_vendor)),
                    "login": cell(row, c_login),
                    "password": cell(row, c_pass),
                    "notes": cell(row, c_notes),
                    "autologin": True,
                }
                base_tree = target_tree if target_tree is not None else self.nodes
                parent_list = self._get_or_create_groups(base_tree, groups) if groups else self._find_group_children(base_tree, target_group_id)
                if parent_list is None:
                    parent_list = base_tree
                is_new = self._upsert_switch(parent_list, item)
                if is_new:
                    added += 1
                else:
                    updated += 1
        return added, updated, errors

    def _get_or_create_groups(self, tree, path_parts):
        cur = tree
        for gname in path_parts:
            found = None
            for n in cur:
                if n.get("type") == "group" and n.get("name", "").strip().lower() == gname.lower():
                    found = n
                    break
            if not found:
                found = {"id": _uuid(), "type": "group", "name": gname, "children": []}
                cur.append(found)
            cur = found.setdefault("children", [])
        return cur

    def _find_group_children(self, tree, group_id):
        if not group_id:
            return tree
        for n in tree:
            if n.get("id") == group_id and n.get("type") == "group":
                return n.setdefault("children", [])
            if n.get("type") == "group":
                res = self._find_group_children(n.get("children") or [], group_id)
                if res is not None:
                    return res
        return None

    def _group_exists(self, node, group_id):
        if node.get("id") == group_id and node.get("type") == "group":
            return True
        return any(self._group_exists(c, group_id) for c in (node.get("children") or []))

    def _upsert_switch(self, target_list, item):
        for i, existing in enumerate(target_list):
            if existing.get("type") == "switch" and (existing.get("ip") or "").strip() == item["ip"].strip():
                # Обновляем только заполненные поля (пустой пароль не затирает старый)
                merged = dict(existing)
                merged["name"] = item["name"]
                merged["protocol"] = item["protocol"]
                if item.get("port"):
                    merged["port"] = item["port"]
                if item.get("vendor"):
                    merged["vendor"] = item["vendor"]
                if item.get("login"):
                    merged["login"] = item["login"]
                if item.get("password"):
                    merged["password"] = item["password"]
                if item.get("notes"):
                    merged["notes"] = item["notes"]
                target_list[i] = merged
                return False
        target_list.append(item)
        return True

    def _merge_group_into(self, target_list, group):
        for existing in target_list:
            if existing.get("type") == "group" and existing.get("name") == group.get("name"):
                for ch in group.get("children") or []:
                    if ch.get("type") == "group":
                        self._merge_group_into(existing.setdefault("children", []), ch)
                    else:
                        self._upsert_switch(existing["children"], ch)
                return
        target_list.append(group)

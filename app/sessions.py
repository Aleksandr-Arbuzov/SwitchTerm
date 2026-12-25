"""Сессии Telnet и SSH с автоматическим входом и логированием."""
import codecs
import re
import socket
import threading
import time

# ---- Telnet constants ----
IAC = 255
DONT = 254
DO = 253
WONT = 252
WILL = 251
SB = 250
SE = 240
TELOPT_ECHO = 1
TELOPT_SGA = 3
TELOPT_TTYPE = 24
TELOPT_NAWS = 31

ANSI_STR_RE = re.compile(
    r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[()][0-9A-B]|\x1b[=>]"
)
LOGIN_RE = re.compile(r"(?i)(?:username|user\s*name|login(?:\s+as)?|логин)\s*:\s*$")
PASS_RE = re.compile(r"(?i)(?:password|пароль)\s*:\s*$")


class BaseSession:
    def __init__(self, sid, params, emit, on_state, encoding="utf-8", log_path=None):
        self.id = sid
        self.params = params  # host, port, protocol, username, password, autologin
        self.emit = emit      # callable(sid, bytes_utf8)
        self.on_state = on_state  # callable(sid, state, detail)
        self.encoding = encoding or "utf-8"
        self.decoder = codecs.getincrementaldecoder(self.encoding)(errors="replace")
        self.cols = int(params.get("cols") or 100)
        self.rows = int(params.get("rows") or 30)
        self.stop_event = threading.Event()
        self._buf = bytearray()
        self._buf_lock = threading.Lock()
        self._auto_login_enabled = params.get("autologin", True)
        self.backspace_mode = params.get("backspace") or "del"  # 'bs' (\x08) или 'del' (\x7f)
        self._login_sent = False
        self._pass_sent = False
        self._auto_done = False
        self._login_attempts = 0
        self._last_login_sent_at = 0.0
        self._pass_hint_shown = False
        self._auto_lock = threading.Lock()
        self._watch_gen = 0
        self._last_rx_time = time.time()
        self.log_file = None
        self.log_lock = threading.Lock()
        self._open_log(log_path)

    def _open_log(self, log_path):
        if not log_path:
            return
        try:
            self.log_file = open(log_path, "ab")
            hdr = f"\r\n--- SwitchTerm session {self.params.get('host')} ({self.params.get('protocol')}) started {time.strftime('%Y-%m-%d %H:%M:%S')} ---\r\n"
            self.log_file.write(hdr.encode("utf-8"))
            self.log_file.flush()
        except OSError:
            self.log_file = None

    def close_log(self):
        with self.log_lock:
            if self.log_file:
                try:
                    self.log_file.write(f"\r\n--- Session closed {time.strftime('%Y-%m-%d %H:%M:%S')} ---\r\n".encode("utf-8"))
                    self.log_file.close()
                except OSError:
                    pass
                self.log_file = None

    def _write_log(self, raw: bytes):
        with self.log_lock:
            if self.log_file:
                try:
                    self.log_file.write(raw)
                    self.log_file.flush()
                except OSError:
                    pass

    def handle_incoming(self, raw: bytes):
        if not raw:
            return
        self._write_log(raw)
        self._last_rx_time = time.time()
        try:
            text = self.decoder.decode(raw)
        except Exception:
            text = raw.decode(self.encoding, errors="replace")
        if text:
            self.emit(self.id, text.encode("utf-8"))
        # Буфер наполняем всегда, чтобы «Повторить автовход» видел промпт, даже если при входе автологин был выключен
        with self._buf_lock:
            self._buf.extend(text.encode("utf-8", errors="ignore"))
            if len(self._buf) > 1200:
                del self._buf[:600]

    def _clean_tail(self):
        with self._buf_lock:
            raw_tail = bytes(self._buf).decode("utf-8", errors="ignore")
        tail = ANSI_STR_RE.sub("", raw_tail)
        while "\x08" in tail:
            tail = re.sub(r".?\x08", "", tail)
        return tail.replace("\x00", "")[-160:].replace("\r", "")

    def _clear_tail_buf(self):
        with self._buf_lock:
            self._buf.clear()

    def _erase_line(self):
        # Стираем возможные «обрывки» символов в строке логина перед повтором
        if self.params.get("protocol") == "telnet":
            self._send_raw(b"\x7f" * 24)
        else:
            self._send_str("\x15")
        time.sleep(0.05)

    def _notice(self, text):
        msg = f"\r\n\x1b[90m[SwitchTerm: {text}]\x1b[0m\r\n".encode("utf-8")
        self.emit(self.id, msg)

    def _maybe_autologin(self):
        if not self._auto_lock.acquire(blocking=False):
            return
        try:
            username = self.params.get("username") or ""
            password = self.params.get("password") or ""
            now = time.time()
            quiet_for = now - self._last_rx_time
            tail = self._clean_tail()
            # 1. Окно контроля после отправки пароля (5 сек): ловим повторный Password: = пароль не подошёл.
            if self._pass_sent:
                if not self._pass_hint_shown:
                    if PASS_RE.search(tail) and quiet_for >= 0.1:
                        self._pass_hint_shown = True
                        self._auto_done = True
                        self._notice("пароль не принят или запрошен повторно — автовход остановлен")
                    elif now - self._pass_sent_at > 5.0:
                        self._pass_hint_shown = True
                        self._auto_done = True
                return

            tail_ok = tail if tail.strip() else ""
            if not tail_ok:
                return

            # Промпт пароля. Пароль отправляем строго один раз — защита от блокировки RADIUS/учётки.
            if PASS_RE.search(tail):
                if password and quiet_for >= 0.35:
                    self._send_str(password + self._nl())
                    self._pass_sent = True
                    self._pass_sent_at = time.time()
                    self._clear_tail_buf()
                    self._last_rx_time = time.time()
                    self._notice("пароль отправлен")
                return

            # 2. Промпт логина. Повторяем только пока НЕ дошли до отправки пароля (макс. 3 попытки).
            if LOGIN_RE.search(tail) and username and not self._pass_sent:
                if self._login_attempts == 0:
                    if quiet_for >= 0.35:
                        self._send_str(username + self._nl())
                        self._login_attempts = 1
                        self._login_sent = True
                        self._last_login_sent_at = time.time()
                        self._clear_tail_buf()
                        self._last_rx_time = time.time()
                elif self._login_attempts < 3 and (now - self._last_login_sent_at) >= 2.5 and quiet_for >= 0.4:
                    self._erase_line()
                    self._send_str(username + self._nl())
                    self._login_attempts += 1
                    self._login_sent = True
                    self._last_login_sent_at = time.time()
                    self._clear_tail_buf()
                    self._last_rx_time = time.time()
                    self._notice("промпт логина остался — отправляю логин повторно")
        finally:
            self._auto_lock.release()

    def retry_autologin(self):
        """Повторно запускает автовход в уже открытой сессии (по кнопке/меню пользователя)."""
        with self._auto_lock:
            self._auto_login_enabled = True
            self._login_sent = False
            self._pass_sent = False
            self._auto_done = False
            self._login_attempts = 0
            self._pass_hint_shown = False
            self._last_login_sent_at = 0.0
            # Оставляем текущий буфер (на нём уже виден login:/Password:), но считаем ввод «тихим»
            self._last_rx_time = time.time() - 1.0
            self._trim_buf()
        self.start_autologin_watcher()

    def _trim_buf(self):
        with self._buf_lock:
            if len(self._buf) > 400:
                del self._buf[:-400]

    def start_autologin_watcher(self):
        self._watch_gen += 1
        gen = self._watch_gen

        def loop():
            start = time.time()
            while (not self.stop_event.is_set() and not self._auto_done
                   and gen == self._watch_gen and self._auto_login_enabled):
                now = time.time()
                if now - start > 45:
                    self._auto_done = True
                    break
                if now - max(start, self._last_rx_time) > 30:
                    # 30 секунд без какого-либо вывода и без отправки пароля — прекращаем ожидание
                    if not self._pass_sent and now - self._last_rx_time > 30:
                        self._auto_done = True
                        break
                try:
                    self._maybe_autologin()
                except Exception:
                    pass
                time.sleep(0.12)
        threading.Thread(target=loop, daemon=True).start()

    def _nl(self):
        # Telnet NVT: CR NUL — одиночный Enter без побочного LF (двойного ввода)
        return "\r\x00" if self.params.get("protocol") == "telnet" else "\r"

    def _send_str(self, s: str):
        self.send_input(s.encode(self.encoding, errors="replace"))

    def _apply_backspace(self, data: bytes) -> bytes:
        if self.backspace_mode == "bs":
            # На D-Link и ряде старых устройств Backspace = BS (\x08), а не DEL (\x7f)
            data = data.replace(b"\x7f", b"\x08")
        return data

    def send_input(self, data: bytes):
        raise NotImplementedError

    def resize(self, cols: int, rows: int):
        self.cols = max(20, int(cols))
        self.rows = max(5, int(rows))

    def close(self):
        self.stop_event.set()
        self.close_log()


class TelnetSession(BaseSession):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.sock = None
        self._send_lock = threading.Lock()
        self._pending_cr = False

    def run(self):
        host, port = self.params["host"], int(self.params["port"])
        try:
            self.on_state(self.id, "connecting", f"Подключение к {host}:{port}...")
            s = socket.create_connection((host, port), timeout=10)
            s.settimeout(None)
            self.sock = s
        except Exception as e:
            self.on_state(self.id, "error", f"Не удалось подключиться: {e}")
            return

        self.on_state(self.id, "connected", f"Telnet {host}:{port}")
        # Инициативно согласуем SGA и NAWS
        self._send_raw(bytes([IAC, WILL, TELOPT_SGA, IAC, DO, TELOPT_SGA]))
        self._send_naws()

        ttype_thread = threading.Thread(target=self._telnet_loop, daemon=True)
        ttype_thread.start()
        self.start_autologin_watcher()

    def _send_raw(self, data: bytes):
        try:
            with self._send_lock:
                if self.sock:
                    self.sock.sendall(data)
        except OSError:
            self.stop_event.set()

    def _send_naws(self):
        inner = bytes([
            TELOPT_NAWS,
            (self.cols >> 8) & 0xFF, self.cols & 0xFF,
            (self.rows >> 8) & 0xFF, self.rows & 0xFF,
        ]).replace(bytes([IAC]), bytes([IAC, IAC]))
        self._send_raw(bytes([IAC, SB]) + inner + bytes([IAC, SE]))

    def _telnet_loop(self):
        buf = bytearray()
        state = "data"
        cmd = 0
        try:
            while not self.stop_event.is_set():
                chunk = self.sock.recv(8192)
                if not chunk:
                    break
                i = 0
                out = bytearray()
                while i < len(chunk):
                    b = chunk[i]
                    if state == "data":
                        if b == IAC:
                            state = "iac"
                        else:
                            out.append(b)
                    elif state == "iac":
                        if b == IAC:
                            out.append(IAC)
                            state = "data"
                        elif b == SB:
                            cmd = -1  # ждём опцию подпереговоров
                            buf.clear()
                            state = "sb"
                        elif b in (DO, DONT, WILL, WONT):
                            cmd = b
                            state = "opt"
                        else:
                            # GA и прочие однобайтные команды просто пропускаем
                            state = "data"
                    elif state == "opt":
                        self._negotiate(cmd, b)
                        state = "data"
                    elif state == "sb":
                        if b == IAC:
                            state = "sb_iac"
                        else:
                            # Первый байт после SB — код опции, в полезную нагрузку он не входит
                            if cmd == -1:
                                cmd = b
                            else:
                                buf.append(b)
                    elif state == "sb_iac":
                        if b == SE:
                            if cmd != -1:
                                self._subnegotiate(cmd, bytes(buf))
                            buf.clear()
                            cmd = 0
                            state = "data"
                        elif b == IAC:
                            buf.append(IAC)
                            state = "sb"
                        else:
                            buf.append(b)
                            state = "sb"
                    i += 1
                if out:
                    self.handle_incoming(bytes(out))
        except OSError:
            pass
        finally:
            if not self.stop_event.is_set():
                self.on_state(self.id, "closed", "Соединение закрыто удалённой стороной")
            self.close()

    def _negotiate(self, cmd: int, opt: int):
        if cmd == DO:
            if opt in (TELOPT_SGA, TELOPT_NAWS, TELOPT_TTYPE):
                self._send_raw(bytes([IAC, WILL, opt]))
                if opt == TELOPT_NAWS:
                    self._send_naws()
            else:
                self._send_raw(bytes([IAC, WONT, opt]))
        elif cmd == DONT:
            self._send_raw(bytes([IAC, WONT, opt]))
        elif cmd == WILL:
            if opt in (TELOPT_ECHO, TELOPT_SGA, TELOPT_TTYPE):
                self._send_raw(bytes([IAC, DO, opt]))
            else:
                self._send_raw(bytes([IAC, DONT, opt]))
        elif cmd == WONT:
            self._send_raw(bytes([IAC, DONT, opt]))

    def _subnegotiate(self, opt: int, data: bytes):
        # TTYPE SEND (1) -> TTYPE IS (0) "VT100"
        if opt == TELOPT_TTYPE and len(data) >= 1 and data[0] == 1:
            inner = bytes([TELOPT_TTYPE, 0]) + b"VT100"
            self._send_raw(bytes([IAC, SB]) + inner + bytes([IAC, SE]))

    def send_input(self, data: bytes):
        # Backspace по режиму устройства (на D-Link нужен \x08)
        data = self._apply_backspace(data)
        # Telnet NVT: один Enter = CR NUL (\r\x00). Отправка \r\n приводила к тому, что
        # прошивка считала LF вторым Enter: отправляла пустой пароль и сбрасывала вход.
        data = re.sub(rb"\r\n|\r|\n", lambda _m: b"\r\x00", data)
        # Экранируем IAC (255)
        data = data.replace(bytes([IAC]), bytes([IAC, IAC]))
        self._send_raw(data)

    def resize(self, cols: int, rows: int):
        super().resize(cols, rows)
        try:
            self._send_naws()
        except Exception:
            pass

    def close(self):
        super().close()
        try:
            if self.sock:
                self.sock.close()
        except OSError:
            pass


class SSHSession(BaseSession):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.transport = None
        self.chan = None

    def run(self):
        import paramiko

        host = self.params["host"]
        port = int(self.params["port"])
        username = self.params.get("username") or ""
        password = self.params.get("password") or ""

        try:
            self.on_state(self.id, "connecting", f"SSH подключение к {host}:{port}...")
            sock = socket.create_connection((host, port), timeout=10)
            sock.settimeout(15)
            t = paramiko.Transport(sock, disabled_algorithms={})
            self.transport = t
            t.start_client(timeout=15)

            authed = False
            if username or password:
                # Сначала password
                try:
                    t.auth_password(username, password)
                    authed = t.is_authenticated()
                except paramiko.BadAuthenticationType as e:
                    allowed = e.allowed_types or []
                    if "keyboard-interactive" in allowed:
                        authed = self._try_interactive(t, username, password)
                except paramiko.AuthenticationException:
                    # Пробуем keyboard-interactive (часто на Huawei / H3C / некоторых Linux)
                    if t.is_authenticated():
                        authed = True
                    else:
                        authed = self._try_interactive(t, username, password)

            if not authed and not t.is_authenticated():
                raise paramiko.AuthenticationException("Сервер не принял логин/пароль")

            chan = t.open_session(timeout=10)
            self.chan = chan
            try:
                chan.get_pty(term="vt100", width=self.cols, height=self.rows)
            except Exception:
                pass
            chan.invoke_shell()
            chan.settimeout(1.0)
            self.on_state(self.id, "connected", f"SSH {username}@{host}:{port}")
            threading.Thread(target=self._ssh_loop, daemon=True).start()
            self.start_autologin_watcher()
        except Exception as e:
            err = str(e)
            low = err.lower()
            if "no acceptable kex" in low:
                err += " (оборудование использует старый алгоритм шифрования — проверьте, что включён режим совместимости SSH или используйте более свежую сборку с paramiko 3.4)"
            elif "no acceptable host key" in low:
                err += " (устройство использует старый ключ хоста ssh-rsa/ssh-dss — включите совместимость)"
            elif "authentication" in low or "не принял логин" in low:
                err += " (проверьте логин/пароль или режим keyboard-interactive)"
            self.on_state(self.id, "error", f"SSH ошибка: {err}")
            self.close()

    def _try_interactive(self, t, username, password):
        import paramiko

        def handler(title, instructions, prompt_list):
            answers = []
            for prompt, _echo in prompt_list:
                low = prompt.lower()
                if "user" in low or "login" in low or "логин" in low:
                    answers.append(username)
                else:
                    answers.append(password)
            return answers

        try:
            t.auth_interactive(username, handler)
            return t.is_authenticated()
        except Exception:
            return t.is_authenticated()

    def _ssh_loop(self):
        try:
            while not self.stop_event.is_set():
                if self.chan.closed:
                    break
                try:
                    data = self.chan.recv(32768)
                    if not data:
                        break
                    self.handle_incoming(data)
                except socket.timeout:
                    continue
                except Exception:
                    break
        finally:
            if not self.stop_event.is_set():
                self.on_state(self.id, "closed", "SSH сессия завершена")
            self.close()

    def send_input(self, data: bytes):
        try:
            data = self._apply_backspace(data)
            if self.chan:
                self.chan.send(data)
        except Exception:
            pass

    def resize(self, cols: int, rows: int):
        super().resize(cols, rows)
        try:
            if self.chan:
                self.chan.resize_pty(width=self.cols, height=self.rows)
        except Exception:
            pass

    def close(self):
        super().close()
        try:
            if self.chan:
                self.chan.close()
        except Exception:
            pass
        try:
            if self.transport:
                self.transport.close()
        except Exception:
            pass

"""Локальный эмулятор коммутаторов для тестов: Telnet + SSH.

Telnet: 127.0.0.1:2323 (логин admin, пароль secret)
SSH:    127.0.0.1:2222 (логин admin, пароль secret, password или keyboard-interactive)
"""
import socket
import threading
import time
import traceback

IAC, WILL, WONT, DO, DONT, SB, SE = 255, 251, 252, 253, 254, 250, 240
OPT_ECHO, OPT_SGA, OPT_TTYPE = 1, 3, 24

BANNER = (
    b"\r\n*** Emulated Switch OS Version 7.2 (Eltex/Qtech style) ***\r\n"
    b"\x1b[32mSystem ready. Unauthorized access is prohibited.\x1b[0m\r\n"
)
SHOW_RUN = (
    "\r\n\x1b[1;36mBuilding configuration...\x1b[0m\r\n"
    "!\r\nversion 7.2\r\nhostname SW-TEST-01\r\n!"
    + "\r\n".join(f"interface GigabitEthernet0/{i}\r\n description Test port {i}\r\n switchport mode access" for i in range(1, 12))
    + "\r\nend\r\n"
)


def handle_telnet_client(conn, addr):
    def send(b):
        if isinstance(b, str):
            b = b.encode("utf-8")
        conn.sendall(b)

    try:
        # IAC negotiation как у реального коммутатора
        send(bytes([IAC, WILL, OPT_ECHO, IAC, DO, OPT_SGA, IAC, DO, OPT_TTYPE]))
        send(BANNER)
        send("\r\nUsername: ")

        clean_queue = bytearray()
        tstate = ["data"]
        stage = "user"
        login = ""
        attempts = 0
        conn.settimeout(30)

        def read_line():
            nonlocal clean_queue
            st = tstate[0]
            while True:
                bstr = bytes(clean_queue)
                positions = [(bstr.find(sep), len(sep)) for sep in (b"\r\n", b"\r", b"\n") if bstr.find(sep) >= 0]
                if positions:
                    idx, slen = min(positions, key=lambda p: p[0])
                    line = bstr[:idx].decode("utf-8", errors="replace")
                    del clean_queue[:idx + slen]
                    tstate[0] = st
                    return line
                try:
                    chunk = conn.recv(1024)
                except (ConnectionResetError, OSError):
                    tstate[0] = st
                    return None
                if not chunk:
                    tstate[0] = st
                    return None
                i = 0
                while i < len(chunk):
                    b = chunk[i]
                    if st == "data":
                        if b == IAC:
                            st = "iac"
                        elif b == 0:
                            # Telnet NVT: NUL после CR (CR NUL) — служебный, игнорируем
                            pass
                        elif b in (8, 0x7F):
                            # Эмуляция линейного редактора: BS/DEL стирает предыдущий символ строки
                            if clean_queue and clean_queue[-1] not in (10, 13):
                                clean_queue.pop()
                        else:
                            clean_queue.append(b)
                    elif st == "iac":
                        if b == IAC:
                            clean_queue.append(IAC)
                            st = "data"
                        elif b in (DO, DONT, WILL, WONT):
                            st = "opt"
                        elif b == SB:
                            st = "sb"
                        else:
                            st = "data"
                    elif st == "opt":
                        st = "data"
                    elif st == "sb":
                        if b == IAC:
                            st = "sb_iac"
                    elif st == "sb_iac":
                        if b == SE:
                            st = "data"
                        else:
                            st = "sb"
                    i += 1

        while True:
            line = read_line()
            if line is None:
                break
            if stage == "user":
                login = line.strip()
                time.sleep(0.08)
                send("\r\nPassword: ")
                stage = "pass"
            elif stage == "pass":
                attempts += 1
                if login == "admin" and line.strip() == "secret":
                    time.sleep(0.1)
                    send("\r\nSW-TEST-01> ")
                    stage = "shell"
                else:
                    send("\r\n%% Login invalid (attempt %d/3)\r\n\r\nUsername: " % attempts)
                    attempts = 0 if attempts >= 3 else attempts
                    stage = "user"
            elif stage in ("shell", "enable"):
                cmd = line.strip()
                if cmd in ("exit", "logout", "quit"):
                    break
                elif cmd == "enable":
                    send("\r\nPassword: ")
                    # В режиме enable тестируем, что введённый вручную пароль доходит
                    pl = read_line()
                    if pl is None: break
                    send("\r\nSW-TEST-01# ")
                    stage = "enable"
                elif cmd in ("show running-config", "show run", "sh run"):
                    send(SHOW_RUN)
                    send("SW-TEST-01" + ("# " if stage == "enable" else "> "))
                elif cmd == "whoami":
                    send(f"\r\nYou are logged in as {login} ({addr[0]})\r\n")
                    send("SW-TEST-01" + ("# " if stage == "enable" else "> "))
                elif cmd == "ansi_test":
                    send("\x1b[31mRED \x1b[32mGREEN \x1b[34mBLUE\x1b[0m normal\r\n" + "\x1b[10;5H[CURSOR_MOVED]\r\n")
                    send("SW-TEST-01" + ("# " if stage == "enable" else "> "))
                elif cmd == "slow_test":
                    for i in range(5):
                        send(f"Line {i} of slow output\r\n")
                        time.sleep(0.05)
                    send("SW-TEST-01> ")
                else:
                    send(f"\r\n% Command executed: {cmd}\r\n")
                    send("SW-TEST-01" + ("# " if stage == "enable" else "> "))
    except Exception:
        traceback.print_exc()
    finally:
        try:
            conn.close()
        except Exception:
            pass


def start_telnet_server(port=2323):
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("0.0.0.0", port))
    srv.listen(50)

    def loop():
        while True:
            try:
                c, a = srv.accept()
                threading.Thread(target=handle_telnet_client, args=(c, a), daemon=True).start()
            except OSError:
                break
    threading.Thread(target=loop, daemon=True).start()
    return srv


# ---------------- SSH Server ----------------
HOST_KEY = None


def get_host_key():
    global HOST_KEY
    if HOST_KEY is None:
        import paramiko
        HOST_KEY = paramiko.RSAKey.generate(2048)
    return HOST_KEY


def start_ssh_server(port=2222, interactive_only=False, legacy_only=False):
    import paramiko
    from paramiko import ServerInterface

    key = get_host_key()

    class SwitchSSHServer(ServerInterface):
        def __init__(self):
            self.event = threading.Event()

        def check_auth_password(self, username, password):
            if not interactive_only and username == "admin" and password == "secret":
                return paramiko.AUTH_SUCCESSFUL
            return paramiko.AUTH_FAILED

        def check_auth_interactive(self, username, submethods):
            return paramiko.InteractiveQuery("Switch login", "Please enter password", ("Password: ", False))

        def check_auth_interactive_response(self, responses):
            if len(responses) == 1 and responses[0] == "secret":
                return paramiko.AUTH_SUCCESSFUL
            return paramiko.AUTH_FAILED

        def get_allowed_auths(self, username):
            if interactive_only:
                return "keyboard-interactive"
            return "password,keyboard-interactive"

        def check_channel_request(self, kind, chanid):
            return paramiko.OPEN_SUCCEEDED if kind == "session" else paramiko.OPEN_FAILED_ADMINISTRATIVELY_PROHIBITED

        def check_channel_pty_request(self, channel, term, width, height, pixelwidth, pixelheight, modes):
            return True

        def check_channel_shell_request(self, channel):
            self.event.set()
            return True

        def check_channel_window_change_request(self, channel, width, height, pixelwidth, pixelheight):
            return True

    def handle_conn(client):
        try:
            t = paramiko.Transport(client, disabled_algorithms={}) if legacy_only else paramiko.Transport(client)
            if legacy_only:
                # Эмуляция старой прошивки: только group14-sha1/group1-sha1, ssh-rsa, aes128-cbc, hmac-sha1
                t._preferred_kex = ("diffie-hellman-group14-sha1", "diffie-hellman-group1-sha1")
                t._preferred_keys = ("ssh-rsa",)
                t._preferred_ciphers = ("aes128-cbc",)
                t._preferred_macs = ("hmac-sha1",)
            t.add_server_key(key)
            server = SwitchSSHServer()
            t.start_server(server=server)
            chan = t.accept(20)
            if chan is None:
                t.close()
                return
            server.event.wait(10)
            if not server.event.is_set():
                t.close()
                return
            chan.sendall(BANNER)
            chan.sendall("\r\nSW-SSH-01> ")
            buf = bytearray()
            while True:
                data = chan.recv(1024)
                if not data:
                    break
                # обработка backspace и эха
                for b in data:
                    if b in (10, 13):
                        cmd = buf.decode("utf-8", errors="replace").strip()
                        buf.clear()
                        if cmd in ("exit", "logout"):
                            chan.sendall("\r\nBye.\r\n")
                            chan.close()
                            break
                        elif cmd in ("show running-config", "show run"):
                            chan.sendall(SHOW_RUN.replace("SW-TEST-01", "SW-SSH-01").encode("utf-8"))
                            chan.sendall(b"SW-SSH-01> ")
                        else:
                            chan.sendall(("\r\nSSH command OK: " + cmd + "\r\n").encode("utf-8"))
                            chan.sendall(b"SW-SSH-01> ")
                    elif b in (8, 127):
                        if buf:
                            buf = buf[:-1]
                            chan.sendall(b"\x08 \x08")
                    else:
                        buf += bytes([b])
                        # Эхо для символов (сервер делает pty echo сам)
                        chan.sendall(bytes([b]))
                if chan.closed:
                    break
        except Exception:
            traceback.print_exc()
        finally:
            try:
                client.close()
            except Exception:
                pass

    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("0.0.0.0", port))
    srv.listen(50)

    def loop():
        while True:
            try:
                c, _ = srv.accept()
                threading.Thread(target=handle_conn, args=(c,), daemon=True).start()
            except OSError:
                break
    threading.Thread(target=loop, daemon=True).start()
    return srv


if __name__ == "__main__":
    start_telnet_server(2323)
    start_ssh_server(2222)
    start_ssh_server(2223, interactive_only=True)
    start_ssh_server(2224, legacy_only=True)
    print("Mock switches running: Telnet 127.0.0.1:2323, SSH 127.0.0.1:2222/2223/2224(legacy)")
    while True:
        time.sleep(1)

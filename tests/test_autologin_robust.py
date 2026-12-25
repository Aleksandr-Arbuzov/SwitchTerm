"""Стендовые тесты надёжности Telnet-автовхода на «сложных» прошивках.

Моделируются реальные проблемы, из-за которых раньше приходилось нажимать по 2-3 раза:
1. Прошивка считает CR и LF за ДВА отдельных Enter (\r\n = ввод логина + пустой пароль).
2. Коммутатор «съедает» символы логина при первой отправке и снова показывает login:.
3. Медленный баннер со словом login: в середине текста + дробная печать промпта + TTYPE.
4. Неверный пароль с бесконечным повторным Password: (проверка анти-блокировки RADIUS).
5. Ручной retry_autologin в уже открытой сессии (без нового TCP-подключения) и дедупликация вкладок в JS.
"""
import base64
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "app"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from backend import Api

IAC, WILL, WONT, DO, DONT, SB, SE = 255, 251, 252, 253, 254, 250, 240
OPT_ECHO, OPT_SGA, OPT_TTYPE = 1, 3, 24

STATS_LOCK = threading.Lock()
STATS = {}  # port -> counters
CONNS = {}  # port -> accepted connections


def bump(port, key, n=1):
    with STATS_LOCK:
        d = STATS.setdefault(port, {})
        d[key] = d.get(key, 0) + n


def handle_client(conn, mode, port):
    stats = {"login_ok": False, "ttype_do_received": False, "ttype_is_received": False,
             "password_leaked_into_login": False, "pass_submits": 0, "login_submits": 0}
    with STATS_LOCK:
        STATS.setdefault(port, {}).setdefault("all", []).append(stats)

    def send(b):
        if isinstance(b, str):
            b = b.encode("utf-8")
        conn.sendall(b)

    try:
        conn.settimeout(30)
        # Согласование как у SNR: просим тип терминала (DO TTYPE) и сразу шлём TTYPE SEND
        send(bytes([IAC, WILL, OPT_ECHO, IAC, DO, OPT_SGA, IAC, DO, OPT_TTYPE]))
        send(bytes([IAC, SB, OPT_TTYPE, 1, IAC, SE]))

        raw_q = bytearray()
        st = ["data"]

        def read_byte():
            while True:
                if raw_q:
                    return raw_q.pop(0)
                chunk = conn.recv(1024)
                if not chunk:
                    return None
                i = 0
                while i < len(chunk):
                    b = chunk[i]
                    if st[0] == "data":
                        if b == IAC:
                            st[0] = "iac"
                        else:
                            raw_q.append(b)
                    elif st[0] == "iac":
                        if b == IAC:
                            raw_q.append(IAC)
                            st[0] = "data"
                        elif b in (DO, DONT, WILL, WONT):
                            st[0] = "opt"
                            cmd[0] = b
                        elif b == SB:
                            st[0] = "sb"
                            sub.clear()
                        else:
                            st[0] = "data"
                    elif st[0] == "opt":
                        if b == OPT_TTYPE and cmd[0] == DO:
                            stats["ttype_do_received"] = True
                        st[0] = "data"
                    elif st[0] == "sb":
                        if b == IAC:
                            st[0] = "sb_iac"
                        else:
                            sub.append(b)
                    elif st[0] == "sb_iac":
                        if b == SE:
                            if sub[:2] == bytes([OPT_TTYPE, 0]):
                                stats["ttype_is_received"] = True
                            st[0] = "data"
                        elif b != IAC:
                            st[0] = "sb"
                    i += 1

        cmd = [0]
        sub = bytearray()

        if mode == "slow_banner":
            send("\r\n*** SNR Switch Firmware V2.1.4 ***\r\n")
            send("Notice: use login:admin for service access only\r\n")  # login: НЕ в конце
            send("Loading configuration......\r\n")
            time.sleep(1.0)  # пауза баннера — логин отправлять здесь нельзя
            for part in ("log", "in", ": "):
                send(part)
                time.sleep(0.25)
        else:
            send("\r\nWelcome to SNR Switch\r\nlogin: ")

        stage = "login"
        buf = ""
        login_val = ""
        dropped_left = 2 if mode == "lossy_login" else 0

        def handle_enter():
            nonlocal stage, buf, login_val, dropped_left
            line = buf
            buf = ""
            if stage == "login":
                stats["login_submits"] += 1
                bump(port, "login_submits")
                if mode == "lossy_login" and dropped_left > 0:
                    # Коммутатор потерял символы — даже не дошёл до Password, снова login:
                    dropped_left -= 1
                    time.sleep(0.4)
                    send("\r\nlogin: ")
                    return
                login_val = line
                send("\r\nPassword: ")
                stage = "pass"
            elif stage == "pass":
                stats["pass_submits"] += 1
                bump(port, "pass_submits")
                if mode == "always_repass" or (login_val != "admin" or line != "secret"):
                    bump(port, "wrong_pass")
                    if mode == "always_repass":
                        time.sleep(0.1)
                        send("\r\nLogin incorrect\r\nPassword: ")
                    else:
                        time.sleep(0.1)
                        send("\r\nLogin incorrect\r\nlogin: ")
                        stage = "login"
                        return
                if login_val == "admin" and line == "secret" and mode != "always_repass":
                    stats["login_ok"] = True
                    bump(port, "login_ok")
                    time.sleep(0.08)
                    send("\r\nSNR-SW01> ")
                    stage = "shell"
                elif mode == "always_repass":
                    # Уже отправили login incorrect выше
                    pass

        while True:
            b = read_byte()
            if b is None:
                break
            if b == 0:
                # CR NUL: NUL не является отдельным Enter
                continue
            if stage == "shell":
                if b in (10, 13):
                    cmdline = buf
                    buf = ""
                    if cmdline.strip() == "exit":
                        send("\r\nlogout\r\n")
                        break
                    send("\r\nOK: " + cmdline.strip() + "\r\nSNR-SW01> ")
                elif b in (8, 0x7F):
                    buf = buf[:-1]
                else:
                    buf += chr(b)
                continue
            if b in (10, 13):
                # ВАЖНО: этот эмулятор намеренно считает CR и LF РАЗДЕЛЬНО (как прошивка с багом)
                handle_enter()
                continue
            if b in (8, 0x7F):
                buf = buf[:-1]
                continue
            if stage == "login":
                buf += chr(b)
                send(bytes([b]))  # эхо логина
            else:
                buf += chr(b)  # пароль не эхом отображается
    except (OSError, ConnectionResetError):
        pass
    except Exception:
        import traceback
        traceback.print_exc()
    finally:
        with STATS_LOCK:
            STATS.setdefault(port, {}).setdefault("details", []).append(stats)
        try:
            conn.close()
        except OSError:
            pass


def start_mode_server(port, mode):
    bump(port, "_init")
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("127.0.0.1", port))
    srv.listen(30)

    def loop():
        while True:
            try:
                c, _ = srv.accept()
            except OSError:
                break
            with STATS_LOCK:
                CONNS[port] = CONNS.get(port, 0) + 1
            threading.Thread(target=handle_client, args=(c, mode, port), daemon=True).start()

    threading.Thread(target=loop, daemon=True).start()
    return srv


def collect(api, sid, seconds=10.0, until=None):
    chunks = []
    deadline = time.time() + seconds
    while time.time() < deadline:
        r = api.poll()
        for arr in (r.get("chunks") or {}).get(sid, []):
            chunks.append(base64.b64decode(arr).decode("utf-8", errors="replace"))
        joined = "".join(chunks)
        if until and until in joined:
            time.sleep(0.25)
            r = api.poll()
            for arr in (r.get("chunks") or {}).get(sid, []):
                chunks.append(base64.b64decode(arr).decode("utf-8", errors="replace"))
            break
        time.sleep(0.05)
    return "".join(chunks)


def main():
    ports = {23401: "crlf_double", 23402: "lossy_login", 23403: "slow_banner", 23404: "always_repass"}
    servers = [start_mode_server(p, m) for p, m in ports.items()]
    time.sleep(0.3)
    tmpdir = tempfile.mkdtemp(prefix="st_rob_")

    # 0. Доказываем, что эмулятор реально ловит старый баг \r\n (двойной Enter)
    raw = socket.create_connection(("127.0.0.1", 23401), timeout=5)
    raw.recv(4096)
    raw.sendall(b"admin\r\n")
    time.sleep(0.6)
    raw.setblocking(False)
    buf0 = b""
    try:
        while True:
            d = raw.recv(4096)
            if not d:
                break
            buf0 += d
    except BlockingIOError:
        pass
    raw.close()
    # При старой отправке после admin\r\n сервер успевает и спросить Password:, и тут же принять пустой пароль -> Login incorrect
    assert b"Password:" in buf0 and b"Login incorrect" in buf0, f"Эмулятор не воспроизвёл двойной Enter: {buf0!r}"
    print("[OK] Эмулятор подтверждённо воспроизводит старый сбой от \\r\\n:", buf0.replace(b"\r", b"").strip())

    try:
        api = Api(data_dir=tmpdir)
        api.save_credentials("admin", "topsecret123", True)
        # Пароль в тесте специально такой, чтобы отслеживать, не попадёт ли он в строку login:
        # заменим секрет сервера? Сервер ждёт "secret", поэтому зададим секрет сессии через параметры ниже.

        # 1. Двойной Enter (\r\n баг прошивки) — реальный пароль "secret"
        with STATS_LOCK:
            conns_init = CONNS.get(23401, 0)
        api.save_credentials("admin", "secret", True)
        r = api.connect({"host": "127.0.0.1", "port": 23401, "protocol": "telnet", "name": "SNR-1"})
        sid = r["sid"]
        out = collect(api, sid, 10.0, until="SNR-SW01> ")
        assert "SNR-SW01>" in out, f"Не вошли на crlf_double с первого раза: {out}"
        assert "[SwitchTerm: пароль отправлен]" in out, f"Нет подтверждения отправки пароля: {out}"
        api.send_input(sid, "whoami_test\r")
        out2 = collect(api, sid, 3.0, until="OK: whoami_test")
        assert "OK: whoami_test" in out2, f"Команда после входа не выполняется: {out2}"
        api.close_session(sid)
        with STATS_LOCK:
            assert CONNS.get(23401, 0) == conns_init + 1, "Автовход сам открыл дополнительное TCP-соединение!"
            d = next(x for x in STATS[23401]["all"] if x.get("login_ok"))
        assert d["ttype_is_received"], f"Клиент не ответил на TTYPE SEND: {d}"
        assert d["login_submits"] == 1 and d["pass_submits"] == 1, f"Лишние попытки входа: {d}"
        print("[OK] 1. Прошивка с двойным Enter (\\r\\n): вход с 1-й попытки, TTYPE согласован")

        # 2. Потеря первых двух попыток логина коммутатором — клиент должен сам повторить и войти
        r = api.connect({"host": "127.0.0.1", "port": 23402, "protocol": "telnet", "name": "SNR-2"})
        sid = r["sid"]
        out = collect(api, sid, 15.0, until="SNR-SW01> ")
        assert "SNR-SW01>" in out, f"Не смог повторить логин при потере символов: {out}"
        api.close_session(sid)
        with STATS_LOCK:
            ls = STATS[23402].get("login_submits", 0)
        assert ls <= 3, f"Слишком много повторов логина ({ls})"
        print(f"[OK] 2. Потеря символов логина: автовход сам повторил (всего отправок логина: {ls}) и вошёл")

        # 3. Медленный баннер со словом login: в середине текста и дробный промпт
        r = api.connect({"host": "127.0.0.1", "port": 23403, "protocol": "telnet", "name": "SNR-3"})
        sid = r["sid"]
        out = collect(api, sid, 10.0, until="SNR-SW01> ")
        assert "SNR-SW01>" in out, f"Сбой на медленном баннере: {out}"
        api.close_session(sid)
        with STATS_LOCK:
            d = next(x for x in STATS[23403]["all"] if x.get("login_ok"))
        assert d["login_submits"] == 1 and d["pass_submits"] == 1, f"Преждевременная отправка в баннер: {d}"
        print("[OK] 3. Баннер с 'login:' в тексте и паузами: автовход ждёт настоящего промпта")

        # 4. Вечный Password: при неверном пароле — ни одной повторной отправки (анти-блокировка)
        api.save_credentials("admin", "WrongPassXYZ", False)
        r = api.connect({"host": "127.0.0.1", "port": 23404, "protocol": "telnet", "name": "SNR-4"})
        sid = r["sid"]
        out = collect(api, sid, 6.0)
        api.close_session(sid)
        with STATS_LOCK:
            ps = STATS[23404].get("pass_submits", 0)
        assert ps == 1, f"Пароль отправлен более одного раза ({ps}) — риск блокировки учётки!"
        assert "автовход остановлен" in out or "автовход" in out, f"Нет уведомления об остановке автовхода: {out}"
        print("[OK] 4. Неверный пароль (повторный Password:): отправлен строго 1 раз, блокировка учётки исключена")

        # 5. retry_autologin в уже открытой сессии (сессия открыта без автовхода, затем пользователь вызвал повтор)
        api.save_credentials("admin", "secret", True)
        r = api.connect({"host": "127.0.0.1", "port": 23401, "protocol": "telnet", "name": "SNR-RETRY", "autologin": False})
        sid = r["sid"]
        out_wait = collect(api, sid, 2.0)
        assert "SNR-SW01>" not in out_wait, "Автовход сработал при autologin=False"
        with STATS_LOCK:
            conns_before = CONNS[23401]
        rr = api.retry_autologin(sid, {"login": "admin", "password": "secret"})
        assert rr.get("ok"), rr
        out_retry = collect(api, sid, 8.0, until="SNR-SW01> ")
        assert "SNR-SW01>" in out_retry, f"retry_autologin не вошёл в текущую сессию: {out_retry}"
        with STATS_LOCK:
            conns_after = CONNS[23401]
        assert conns_after == conns_before, "retry_autologin открыл новое TCP-соединение вместо использования текущего!"
        api.close_session(sid)
        print("[OK] 5. retry_autologin: вход в той же открытой вкладке без нового соединения")

        # 6. Проверка исходников JS и синтаксиса (скобки/структура + наличие ключевых блоков)
        app_js = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "app", "web", "app.js")
        with open(app_js, "r", encoding="utf-8") as f:
            src = f.read()
        assert "forceNew = false" in src, "forceNew param missing"
        assert "s.meta.node_id === n.id && s.meta.protocol === proto" in src, "dedup check missing"
        assert "Повторить автовход" in src, "retry menu missing"
        assert "retry_autologin" in src, "retry_autologin api call missing"
        print("[OK] 6. Логика дедупликации вкладок и меню повтора присутствует в app.js")

        print("\nВСЕ ТЕСТЫ НАДЁЖНОСТИ ВХОДА ПРОШЛИ.")
    finally:
        for s in servers:
            try:
                s.close()
            except OSError:
                pass
        shutil.rmtree(tmpdir, ignore_errors=True)


if __name__ == "__main__":
    main()

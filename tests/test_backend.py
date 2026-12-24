"""Автотест бэкенда: Telnet, SSH (password и keyboard-interactive), защита от локаута, импорт, DPAPI."""
import base64
import json
import os
import shutil
import sys
import tempfile
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "app"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from backend import Api
from mock_switch import start_ssh_server, start_telnet_server


def collect_for(api, sid, seconds=4.0, until=None):
    chunks = []
    deadline = time.time() + seconds
    while time.time() < deadline:
        r = api.poll()
        for arr in (r.get("chunks") or {}).get(sid, []):
            chunks.append(base64.b64decode(arr).decode("utf-8", errors="replace"))
        joined = "".join(chunks)
        if until and until in joined:
            time.sleep(0.3)
            r = api.poll()
            for arr in (r.get("chunks") or {}).get(sid, []):
                chunks.append(base64.b64decode(arr).decode("utf-8", errors="replace"))
            break
        time.sleep(0.05)
    return "".join(chunks)


def main():
    start_telnet_server(2323)
    start_ssh_server(2222, interactive_only=False)
    start_ssh_server(2223, interactive_only=True)
    start_ssh_server(2224, interactive_only=False, legacy_only=True)
    time.sleep(0.3)

    tmpdir = tempfile.mkdtemp(prefix="st_test_")
    try:
        api = Api(data_dir=tmpdir)
        api.save_credentials("admin", "secret", True)

        # 1. Telnet авто-вход
        r = api.connect({"host": "127.0.0.1", "port": 2323, "protocol": "telnet", "name": "SW-TEST"})
        assert r["ok"], r
        sid = r["sid"]
        out = collect_for(api, sid, 6.0, until="SW-TEST-01> ")
        print("--- Telnet output ---")
        print(out[-400:])
        assert "SW-TEST-01>" in out, f"Telnet autologin failed: {out}"

        api.send_input(sid, "whoami\r")
        out2 = collect_for(api, sid, 3.0, until="logged in as")
        assert "logged in as admin" in out2, f"whoami failed: {out2}"

        api.send_input(sid, "show running-config\r")
        out3 = collect_for(api, sid, 4.0, until="end\r\n")
        assert "GigabitEthernet0/10" in out3, "show run truncated"
        assert chr(255) not in out3, "IAC byte leaked into terminal"

        api.send_input(sid, "ansi_test\r")
        out4 = collect_for(api, sid, 2.5, until="[CURSOR_MOVED]")
        assert "\x1b[31m" in out4 and "[CURSOR_MOVED]" in out4, "ANSI sequences broken"
        api.close_session(sid)
        print("[OK] Telnet autologin, commands, ANSI, IAC")

        # 2. Защита от подбора / блокировки RADIUS при неверном пароле
        api.save_credentials("admin", "wrong_password", False)
        r = api.connect({"host": "127.0.0.1", "port": 2323, "protocol": "telnet", "name": "SW-BAD"})
        sid_bad = r["sid"]
        out_bad = collect_for(api, sid_bad, 4.5)
        api.close_session(sid_bad)
        print("Password prompts count on bad password:", out_bad.count("Password:"))
        assert "Login invalid" in out_bad
        assert out_bad.count("Password:") <= 2, f"Auto-login retried password! Prompts: {out_bad.count('Password:')}"
        print("[OK] Password lockout protection")

        # 3. Восстанавливаем правильный пароль и проверяем SSH password
        api.save_credentials("admin", "secret", True)
        r = api.connect({"host": "127.0.0.1", "port": 2222, "protocol": "ssh", "name": "SW-SSH"})
        sid_ssh = r["sid"]
        out_ssh = collect_for(api, sid_ssh, 6.0, until="SW-SSH-01> ")
        assert "SW-SSH-01>" in out_ssh, f"SSH password auth failed: {out_ssh}"
        api.send_input(sid_ssh, "version-test\r")
        out_ssh2 = collect_for(api, sid_ssh, 3.0, until="SSH command OK: version-test")
        assert "SSH command OK: version-test" in out_ssh2
        api.close_session(sid_ssh)
        print("[OK] SSH password auth + shell")

        # 4. SSH keyboard-interactive only (порт 2223)
        r = api.connect({"host": "127.0.0.1", "port": 2223, "protocol": "ssh", "name": "SW-SSH-KI"})
        sid_ki = r["sid"]
        out_ki = collect_for(api, sid_ki, 6.0, until="SW-SSH-01> ")
        api.close_session(sid_ki)
        assert "SW-SSH-01>" in out_ki, f"SSH keyboard-interactive failed: {out_ki}"
        print("[OK] SSH keyboard-interactive auth")

        # 4b. Legacy SSH (только group14-sha1 / group1-sha1, ssh-rsa, aes128-cbc, hmac-sha1) — как на старом оборудовании
        r = api.connect({"host": "127.0.0.1", "port": 2224, "protocol": "ssh", "name": "SW-SSH-LEGACY"})
        sid_lg = r["sid"]
        out_lg = collect_for(api, sid_lg, 8.0, until="SW-SSH-01> ")
        api.close_session(sid_lg)
        assert "SW-SSH-01>" in out_lg, f"Legacy SSH failed (kex/sha1): {out_lg}"
        print("[OK] Legacy SSH (sha1 kex + ssh-rsa + cbc)")

        # 4c. Backspace режим: D-Link -> bs автоматически, живое переключение set_backspace
        r = api.connect({"host": "127.0.0.1", "port": 2323, "protocol": "telnet", "vendor": "D-Link", "autologin": False, "name": "SW-DL"})
        assert r["ok"] and r["meta"]["backspace"] == "bs", r
        assert r["meta"]["vendor"] == "D-Link"
        sid_bs = r["sid"]
        sess = api.sessions[sid_bs]
        assert sess._apply_backspace(b"a\x7fb\x7f") == b"a\x08b\x08"
        r2 = api.set_backspace(sid_bs, "del")
        assert r2["ok"] and sess._apply_backspace(b"a\x7f") == b"a\x7f"
        api.close_session(sid_bs)
        print("[OK] D-Link Backspace BS auto + live toggle")

        # 5. Импорт CSV (cp1251, ';', путь с иерархией и колонкой Вендор)
        csv_text = (
            "Путь;Имя;Вендор;IP;Протокол;Порт;Логин;Пароль;Комментарий\r\n"
            "Район Центральный/Квартал 1;SW-M1;D-Link;192.0.2.101;telnet;23;;Список 1\r\n"
            "Район Центральный/Квартал 1;SW-M2;dlink;192.0.2.102;ssh;2222;op1;mysecret;SSH порт 2222\r\n"
            "Район Северный/Узел 2;SW-S1:2323;Huawei;192.0.2.103;; ; ;\r\n"
        )
        b64 = base64.b64encode(csv_text.encode("cp1251")).decode("ascii")
        res = api.import_file("switches.csv", b64, "merge", None)
        assert res["ok"] and res["added"] == 3, res
        assert res["updated"] == 0
        all_nodes_str = json.dumps(res["nodes"], ensure_ascii=False)
        assert '"vendor": "D-Link"' in all_nodes_str and '"vendor": "Huawei"' in all_nodes_str, all_nodes_str[:400]
        assert "Квартал 1" in all_nodes_str and "Район Центральный" in all_nodes_str

        # Повторный импорт с обновлением комментария — не должен плодить дубли
        res2 = api.import_file("switches.csv", b64, "merge", None)
        assert res2["added"] == 0 and res2["updated"] == 3, res2
        print("[OK] CSV import merge & update")

        # 6. Проверка шифрования на диске (пароли не в открытом виде)
        api.save_credentials("admin", "super_secret_root_pass", True)
        with open(os.path.join(tmpdir, "switchterm_config.json"), "r", encoding="utf-8") as f:
            raw_cfg = f.read()
        assert "super_secret_root_pass" not in raw_cfg, "Plaintext global password on disk!"
        assert "mysecret" not in raw_cfg, "Plaintext switch password on disk!"

        api2 = Api(data_dir=tmpdir)
        st = api2.get_state()
        assert st["password"] == "super_secret_root_pass"
        print("[OK] DPAPI encryption at rest and decryption")

        # 7. Экспорт и импорт XLSX
        exp = api2.export_data("xlsx")
        res3 = api2.import_file("switches.xlsx", exp["base64"], "merge", None)
        assert res3["ok"], res3
        print("[OK] XLSX export & import")

        api.close_all()
        print("ALL BACKEND TESTS PASSED")
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


if __name__ == "__main__":
    main()

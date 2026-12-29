#!/usr/bin/env python3
"""Patch mcx_spread_dhan.py to reuse the Dhan access token from the LongTerm bot.

This prevents the MCX bot and LongTerm bot from invalidating each other's tokens.
"""
import os

BASE = os.path.dirname(os.path.abspath(__file__))
PATH = os.path.join(BASE, "mcx_spread_dhan.py")
SHARED_ENV_PATH = "/home/botuser/LongTerm/.env"

HELPER = f'''
# ── Shared token helpers (used when another bot on the same VPS already holds a valid token) ──
SHARED_ENV_PATH = {repr(SHARED_ENV_PATH)}


def _read_shared_token(shared_env: str = SHARED_ENV_PATH) -> str:
    """Read DHAN_ACCESS_TOKEN from another bot\'s .env file."""
    try:
        with open(shared_env, "r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if line.startswith("DHAN_ACCESS_TOKEN="):
                    return line.split("=", 1)[1].strip().strip(\'"\').strip("\'")
    except Exception:
        pass
    return ""


def _write_shared_token(token: str, shared_env: str = SHARED_ENV_PATH):
    """Write a freshly generated token back to the shared .env so both bots stay in sync."""
    try:
        lines = []
        if os.path.exists(shared_env):
            with open(shared_env, "r", encoding="utf-8") as fh:
                lines = fh.readlines()
        updated = False
        for i, line in enumerate(lines):
            if line.strip().startswith("DHAN_ACCESS_TOKEN="):
                lines[i] = f\'DHAN_ACCESS_TOKEN="{{token}}"\\n\'
                updated = True
                break
        if not updated:
            lines.append(f\'DHAN_ACCESS_TOKEN="{{token}}"\\n\')
        with open(shared_env, "w", encoding="utf-8") as fh:
            fh.writelines(lines)
    except Exception as exc:
        print(f"{{ts()}} - Could not write shared token: {{exc}}")


'''

OLD_BLOCK = '''        if not (token and _valid(token)):
            if pin and totp_key:
                r=requests.post(DHAN_AUTH_URL,params={"dhanClientId":client_id,"pin":pin,
                                "totp":pyotp.TOTP(totp_key).now()},timeout=15)'''

NEW_BLOCK = '''        if not (token and _valid(token)):
            shared_token = _read_shared_token()
            if shared_token and _valid(shared_token):
                token = shared_token
                print(f"{ts()} - Using shared Dhan token from {SHARED_ENV_PATH}")
            elif pin and totp_key:
                r=requests.post(DHAN_AUTH_URL,params={"dhanClientId":client_id,"pin":pin,
                                "totp":pyotp.TOTP(totp_key).now()},timeout=15)'''

OLD_WRITE_ANCHOR = '''            if not _valid(token):
                print("Dhan login failed: generated token rejected by /fundlimit"); return None

        session={"client_id":client_id,"token":token,"headers":_dhan_headers(token,client_id)}'''

NEW_WRITE_ANCHOR = '''            if not _valid(token):
                print("Dhan login failed: generated token rejected by /fundlimit"); return None
            _write_shared_token(token)

        session={"client_id":client_id,"token":token,"headers":_dhan_headers(token,client_id)}'''


def main():
    with open(PATH, "r", encoding="utf-8") as fh:
        text = fh.read()

    if "_read_shared_token" in text:
        print("Shared-token helpers already present; skipping.")
        return

    if "def dhan_login(creds_file:str=DHAN_CREDS_FILE)->Optional[dict]:" not in text:
        raise RuntimeError("Could not find dhan_login function signature.")

    # Insert helpers before dhan_login
    text = text.replace(
        "def dhan_login(creds_file:str=DHAN_CREDS_FILE)->Optional[dict]:",
        HELPER + "def dhan_login(creds_file:str=DHAN_CREDS_FILE)->Optional[dict]:",
        1,
    )

    if OLD_BLOCK not in text:
        raise RuntimeError("Could not find token-validation block to patch.")
    text = text.replace(OLD_BLOCK, NEW_BLOCK, 1)

    if OLD_WRITE_ANCHOR not in text:
        raise RuntimeError("Could not find write-back anchor.")
    text = text.replace(OLD_WRITE_ANCHOR, NEW_WRITE_ANCHOR, 1)

    with open(PATH, "w", encoding="utf-8") as fh:
        fh.write(text)

    # Quick syntax sanity check
    compile(text, PATH, "exec")
    print(f"Patched {PATH} for shared Dhan token reuse.")


if __name__ == "__main__":
    main()

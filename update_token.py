import base64
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.parse

ECLASS_URL = "https://eclass.yorku.ca"
LAUNCH_URL = f"{ECLASS_URL}/admin/tool/mobile/launch.php?service=moodle_mobile_app&passport=12345"
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
ENV_PATH = os.path.join(SCRIPT_DIR, ".env")


def extract_token(raw_input):
    text = raw_input.strip().strip('"').strip("'")
    if "token=" in text:
        text = text.split("token=", 1)[1].split("&", 1)[0].split("#", 1)[0]
    text = urllib.parse.unquote(text).strip()

    # Direct 32-char hex token
    if re.fullmatch(r"[0-9a-fA-F]{32}", text):
        return text.lower()

    # Already decoded signature:::TOKEN:::privatetoken
    if ":::" in text:
        parts = [p.strip() for p in text.split(":::")]
        if len(parts) >= 2 and re.fullmatch(r"[0-9a-fA-F]{32}", parts[1]):
            return parts[1].lower()

    # Base64-encoded payload from moodlemobile://token=...
    padded = text + ("=" * ((4 - len(text) % 4) % 4))
    try:
        decoded = base64.b64decode(padded).decode("utf-8", errors="ignore")
        if ":::" in decoded:
            parts = [p.strip() for p in decoded.split(":::")]
            if len(parts) >= 2 and re.fullmatch(r"[0-9a-fA-F]{32}", parts[1]):
                return parts[1].lower()
    except Exception:
        pass

    raise ValueError("Could not find a valid 32-character eClass token in that input.")


def verify_token(token):
    query = urllib.parse.urlencode(
        {
            "wstoken": token,
            "wsfunction": "core_webservice_get_site_info",
            "moodlewsrestformat": "json",
        }
    )
    url = f"{ECLASS_URL}/webservice/rest/server.php?{query}"
    res = subprocess.run(
        ["curl", "-sS", "-f", url], capture_output=True, text=True, check=True
    )
    data = json.loads(res.stdout)
    if isinstance(data, dict) and "exception" in data:
        raise RuntimeError(f"eClass rejected token: {data.get('message')}")
    return data.get("fullname") or data.get("username") or "Verified User"


def update_local_env(token):
    lines = []
    found = False
    if os.path.exists(ENV_PATH):
        with open(ENV_PATH, "r", encoding="utf-8") as f:
            for line in f:
                if line.strip().startswith("ECLASS_TOKEN="):
                    lines.append(f'ECLASS_TOKEN="{token}"\n')
                    found = True
                else:
                    lines.append(line)
    if not found:
        lines.append(f'ECLASS_TOKEN="{token}"\n')

    with open(ENV_PATH, "w", encoding="utf-8") as f:
        f.writelines(lines)
    os.chmod(ENV_PATH, 0o600)


def update_github_secret(token):
    if not shutil.which("gh"):
        print("GitHub CLI ('gh') is not installed; skipping automatic GitHub Secret update.")
        print("Install 'github-cli' or paste the token into GitHub → Settings → Secrets → ECLASS_TOKEN.")
        return False

    res = subprocess.run(
        ["gh", "secret", "set", "ECLASS_TOKEN", "--body", token],
        cwd=SCRIPT_DIR,
        capture_output=True,
        text=True,
    )
    if res.returncode == 0:
        return True

    print(f"GitHub CLI could not update secret: {res.stderr.strip()}")
    print("Run 'gh auth login' once, then re-run this script.")
    return False


def main():
    if len(sys.argv) > 1:
        raw = sys.argv[1]
    else:
        print(f"1. Open in browser (with DevTools F12 → Network): {LAUNCH_URL}")
        print("2. Paste the moodlemobile://token=... URL, Base64 string, or 32-char token below:\n")
        raw = input("> ")

    token = extract_token(raw)
    print(f"\nExtracted token: {token[:6]}...{token[-4:]}")

    user_name = verify_token(token)
    print(f"Verified with YorkU eClass as: {user_name}")

    update_local_env(token)
    print(f"Updated local {ENV_PATH}")

    if update_github_secret(token):
        print("Updated GitHub Actions secret: ECLASS_TOKEN")


if __name__ == "__main__":
    main()

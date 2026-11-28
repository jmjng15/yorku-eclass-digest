import json
import os
import subprocess
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

# Load .env when running locally on your PC
env_path = Path(__file__).with_name(".env")
if env_path.exists():
    for line in env_path.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip())

URL = "https://eclass.yorku.ca/webservice/rest/server.php"
TOKEN = os.environ["ECLASS_TOKEN"]
WEBHOOK_URL = os.environ["DISCORD_WEBHOOK"]
GEMINI_KEY = os.environ.get("GEMINI_API_KEY", "")
TZ = ZoneInfo("America/Toronto")


def moodle(wsfunction, **params):
    cmd = [
        "curl", "-sS", "-X", "POST", URL,
        "-d", f"wstoken={TOKEN}",
        "-d", f"wsfunction={wsfunction}",
        "-d", "moodlewsrestformat=json",
    ]
    for k, v in params.items():
        cmd.extend(["-d", f"{k}={v}"])

    res = subprocess.run(cmd, capture_output=True, text=True, timeout=30, check=True)
    if res.stdout.lstrip().startswith("<"):
        raise RuntimeError(f"YorkU firewall returned HTML challenge on {wsfunction}")
    data = json.loads(res.stdout)
    if isinstance(data, dict) and "exception" in data:
        raise RuntimeError(f"Moodle error ({wsfunction}): {data.get('message')}")
    return data


def summarize_with_ai(raw_digest):
    if not GEMINI_KEY:
        return raw_digest
    prompt = (
        "Turn this raw YorkU eClass data into a crisp morning briefing for a student. "
        "Highlight urgent deadlines first, group announcements and new files by course, and keep links intact:\n\n"
        + raw_digest
    )
    payload = json.dumps({"contents": [{"parts": [{"text": prompt}]}]})
    cmd = [
        "curl", "-sS", "-X", "POST",
        f"https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent?key={GEMINI_KEY}",
        "-H", "Content-Type: application/json",
        "-d", payload,
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    try:
        return json.loads(res.stdout)["candidates"][0]["content"]["parts"][0]["text"]
    except Exception:
        return raw_digest


def send_discord(text):
    chunks, current = [], ""
    for line in text.split("\n"):
        if len(current) + len(line) + 1 > 1900:
            chunks.append(current)
            current = line
        else:
            current = f"{current}\n{line}" if current else line
    if current:
        chunks.append(current)

    for chunk in chunks:
        subprocess.run(
            [
                "curl", "-sS", "-X", "POST", WEBHOOK_URL,
                "-H", "Content-Type: application/json",
                "-d", json.dumps({"content": chunk}),
            ],
            check=True,
            timeout=15,
        )


def main():
    now = int(time.time())
    yesterday = now - 86400
    next_week = now + (7 * 86400)

    me = moodle("core_webservice_get_site_info")
    courses = moodle("core_enrol_get_users_courses", userid=me["userid"])
    course_map = {c["id"]: c.get("shortname", c.get("fullname", "Course")) for c in courses}

    # 1. Upcoming Deadlines (Next 7 Days)
    events = moodle(
        "core_calendar_get_action_events_by_timesort",
        timesortfrom=now,
        timesortto=next_week,
        limitnum=30,
    ).get("events", [])

    due_lines = []
    for e in events:
        due_dt = datetime.fromtimestamp(e["timesort"], tz=TZ).strftime("%a %b %d, %I:%M %p")
        cname = e.get("course", {}).get("shortname", "Course")
        link = e.get("url", "")
        title = f"[{e['name']}]({link})" if link else e["name"]
        due_lines.append(f"• **{cname}**: {title} — *{due_dt}*")

    # 2. Announcements & Forum Posts (Last 24h)
    post_lines = []
    if course_map:
        course_params = {f"courseids[{i}]": cid for i, cid in enumerate(course_map)}
        forums = moodle("mod_forum_get_forums_by_courses", **course_params)
        for f in forums:
            discussions = moodle(
                "mod_forum_get_forum_discussions",
                forumid=f["id"],
            ).get("discussions", [])
            for d in discussions:
                if d["timemodified"] >= yesterday:
                    cname = course_map.get(f["course"], "Course")
                    post_url = f"https://eclass.yorku.ca/mod/forum/discuss.php?d={d['discussion']}"
                    post_lines.append(f"• **{cname}** ({f['name']}): [{d['name']}]({post_url})")

    # 3. Newly Uploaded Course Files (Last 24h)
    file_lines = []
    for cid, cname in course_map.items():
        sections = moodle("core_course_get_contents", courseid=cid)
        for sec in sections:
            for mod in sec.get("modules", []):
                if mod.get("timemodified", 0) >= yesterday or mod.get("added", 0) >= yesterday:
                    murl = mod.get("url", "")
                    mtitle = f"[{mod['name']}]({murl})" if murl else mod["name"]
                    file_lines.append(f"• **{cname}** ({sec.get('name', 'Module')}): {mtitle}")

    today_str = datetime.now(TZ).strftime("%A, %B %d")
    raw_report = (
        f"## 📚 YorkU eClass Morning Digest — {today_str}\n\n"
        f"### ⏰ Upcoming Due Dates (Next 7 Days)\n"
        + ("\n".join(due_lines) if due_lines else "_No upcoming deadlines._")
        + "\n\n### 📢 New Posts & Announcements (Last 24h)\n"
        + ("\n".join(post_lines) if post_lines else "_No new announcements._")
        + "\n\n### 📂 New Lecture Slides & Course Files (Last 24h)\n"
        + ("\n".join(file_lines) if file_lines else "_No new files uploaded._")
    )

    send_discord(summarize_with_ai(raw_report))


if __name__ == "__main__":
    main()

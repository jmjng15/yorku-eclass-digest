import html
import json
import os
import re
import subprocess
import urllib.parse
from datetime import date, datetime
from zoneinfo import ZoneInfo

# Fall 2026 Final Exam Schedule: ("DEPT ####", "YYYY-MM-DD HH:MM", "Room")
EXAMS = [
    ("PHYS 1800", "2026-12-10 19:00", "CLH L / CLH I"),
    ("MATH 1013", "2026-12-12 14:00", "TC SOBEYS"),
    ("MATH 1025", "2026-12-17 19:00", "TC SOBEYS"),
    ("ENG 1101",  "2026-12-19 14:00", "TC SOBEYS"),
]

# Fallback countdown date if EXAMS above is empty (set to "" to hide completely)
EXAM_START_DATE = ""

# Optional: rename specific course codes (e.g., {"MATH 1013": "CALC 1013"})
COURSE_ALIASES = {}

# Single consistent embed accent color (YorkU Red)
EMBED_COLOR = 0xE31837

ECLASS_URL = "https://eclass.yorku.ca"
TZ = ZoneInfo("America/Toronto")


def load_local_env():
    if os.path.exists(".env"):
        with open(".env", "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


load_local_env()
TOKEN = os.environ["ECLASS_TOKEN"]
WEBHOOK = os.environ["DISCORD_WEBHOOK"]


def moodle_call(wsfunction, **params):
    query = {
        "wstoken": TOKEN,
        "wsfunction": wsfunction,
        "moodlewsrestformat": "json",
    }
    for k, v in params.items():
        if isinstance(v, list):
            for idx, item in enumerate(v):
                query[f"{k}[{idx}]"] = item
        else:
            query[k] = v

    url = f"{ECLASS_URL}/webservice/rest/server.php?{urllib.parse.urlencode(query)}"
    res = subprocess.run(
        ["curl", "-sS", "-f", url], capture_output=True, text=True, check=True
    )
    data = json.loads(res.stdout)
    if isinstance(data, dict) and "exception" in data:
        raise RuntimeError(f"{wsfunction}: {data.get('message')}")
    return data


def clean_text(text):
    return html.unescape(text or "").strip()


def pad_badge(text, width=9):
    if len(text) >= width:
        return text
    return text + ("\u00A0" * (width - len(text)))


def is_lab_item(title):
    return bool(re.search(r"(?:^|[^a-zA-Z])labs?(?:\s*\d|\b)", title, re.IGNORECASE))


def get_course_code(course_obj):
    raw = f"{course_obj.get('shortname', '')} {course_obj.get('fullname', '')}"
    match = re.search(r"(?:^|[^A-Za-z])([A-Za-z]{2,4})[\s_/-]?(\d{4})(?!\d)", raw)
    if match:
        code = f"{match.group(1).upper()} {match.group(2)}"
    else:
        code = (course_obj.get("shortname") or "COURSE").strip()[:9]
    return COURSE_ALIASES.get(code, code)


def strip_course_prefix(title, code):
    parts = code.split()
    if len(parts) == 2:
        pattern = rf"^{re.escape(parts[0])}\s*{re.escape(parts[1])}[\s:_-]+"
        cleaned = re.sub(pattern, "", title, flags=re.IGNORECASE).strip()
        if cleaned:
            return cleaned
    return title


def format_countdown(delta):
    total_secs = max(0, int(delta.total_seconds()))
    days = total_secs // 86400
    hours = (total_secs % 86400) // 3600
    d_label = "day" if days == 1 else "days"
    h_label = "hr" if hours == 1 else "hrs"
    if days > 0:
        return f"{days} {d_label}, {hours} {h_label}"
    mins = (total_secs % 3600) // 60
    m_label = "min" if mins == 1 else "mins"
    return f"{hours} {h_label}, {mins} {m_label}"


def get_exam_lines(now_dt):
    upcoming = []
    for entry in EXAMS:
        label, dt_str = entry[0], entry[1]
        room = entry[2] if len(entry) > 2 and entry[2] else ""
        try:
            exam_dt = datetime.strptime(dt_str, "%Y-%m-%d %H:%M").replace(tzinfo=TZ)
            if exam_dt > now_dt:
                countdown = format_countdown(exam_dt - now_dt)
                pretty = pad_badge(exam_dt.strftime("%a %b %-d, %-I:%M %p"), width=19)
                room_tag = f" · **{room}**" if room else ""
                upcoming.append(
                    (exam_dt, f"• `{pad_badge(label)}` `{pretty}`{room_tag} · **{countdown}**")
                )
        except ValueError:
            pass

    if upcoming:
        upcoming.sort(key=lambda x: x[0])
        return [line for _, line in upcoming]

    if EXAM_START_DATE:
        try:
            days = (date.fromisoformat(EXAM_START_DATE) - now_dt.date()).days
            if days > 1:
                return [f"• **{days} days until Exams**"]
            if days == 1:
                return ["• **Exams start tomorrow!**"]
            if days == 0:
                return ["• **Exams start today!**"]
        except ValueError:
            pass
    return []


def get_completed_cmids(courses, user_id):
    completed = set()
    for c in courses:
        try:
            res = moodle_call(
                "core_completion_get_activities_completion_status",
                courseid=c["id"],
                userid=user_id,
            )
            for st in res.get("statuses", []):
                if (st.get("state") or 0) in (1, 2):
                    completed.add(st["cmid"])
        except Exception:
            pass
    return completed


def get_submitted_assign_ids(course_ids):
    submitted = set()
    try:
        data = moodle_call("mod_assign_get_assignments", courseids=course_ids)
        for c in data.get("courses", []):
            for a in c.get("assignments", []):
                try:
                    st = moodle_call("mod_assign_get_submission_status", assignid=a["id"])
                    sub_state = (
                        st.get("lastattempt", {})
                        .get("submission", {})
                        .get("status", "")
                    )
                    if sub_state == "submitted":
                        submitted.add(a["id"])
                except Exception:
                    pass
    except Exception:
        pass
    return submitted


def get_finished_quiz_ids(course_ids, user_id):
    finished = set()
    try:
        data = moodle_call("mod_quiz_get_quizzes_by_courses", courseids=course_ids)
        for q in data.get("quizzes", []):
            try:
                att = moodle_call(
                    "mod_quiz_get_user_attempts", quizid=q["id"], userid=user_id
                )
                if any(a.get("state") == "finished" for a in att.get("attempts", [])):
                    finished.add(q["id"])
            except Exception:
                pass
    except Exception:
        pass
    return finished


def trim_field(lines, empty_text, sep="\n", pad_bottom=False):
    suffix = "\n\u200b" if pad_bottom else ""
    if not lines:
        return empty_text + suffix
    out = []
    total = 0
    limit = 1000 - len(suffix)
    for line in lines:
        add_len = len(line) + (len(sep) if out else 0)
        if total + add_len > limit:
            out.append("*...and more on eClass*")
            break
        out.append(line)
        total += add_len
    return sep.join(out) + suffix


def format_due_dates(lab_lines, assign_lines, pad_bottom=True):
    suffix = "\n\u200b" if pad_bottom else ""
    if not lab_lines and not assign_lines:
        return "✅ *All caught up — no pending work due this week.*" + suffix

    blocks = []
    if lab_lines:
        blocks.append("\n\n".join(lab_lines))
    if assign_lines:
        blocks.append("\n\n".join(assign_lines))

    combined = "\n\n\u200b\n".join(blocks)
    if len(combined) + len(suffix) <= 1000:
        return combined + suffix

    all_items = lab_lines + assign_lines
    return trim_field(
        all_items,
        "✅ *All caught up — no pending work due this week.*",
        sep="\n\n",
        pad_bottom=pad_bottom,
    )


def main():
    now_dt = datetime.now(TZ)
    now_ts = int(now_dt.timestamp())
    day_ago_ts = now_ts - 86400
    week_ahead_ts = now_ts + (7 * 86400)

    site_info = moodle_call("core_webservice_get_site_info")
    user_id = site_info["userid"]

    courses = moodle_call("core_enrol_get_users_courses", userid=user_id)
    active_courses = [
        c for c in courses
        if not c.get("enddate") or c["enddate"] > day_ago_ts
    ]
    course_map = {c["id"]: c for c in active_courses}
    course_ids = list(course_map.keys())

    completed_cmids = get_completed_cmids(active_courses, user_id)
    submitted_assigns = get_submitted_assign_ids(course_ids)
    finished_quizzes = get_finished_quiz_ids(course_ids, user_id)

    # 1. Upcoming Due Dates (Labs first, then Assignments/Quizzes)
    events_res = moodle_call(
        "core_calendar_get_action_events_by_timesort",
        timesortfrom=now_ts,
        timesortto=week_ahead_ts,
        limitnum=50,
    )
    lab_lines = []
    assign_lines = []

    for ev in sorted(events_res.get("events", []), key=lambda x: (x.get("timesort") or 0)):
        mod = ev.get("modulename", "")
        inst = ev.get("instance")
        cmid = ev.get("cmid")

        if cmid and cmid in completed_cmids:
            continue
        if mod == "assign" and inst in submitted_assigns:
            continue
        if mod == "quiz" and inst in finished_quizzes:
            continue

        due_ts = ev.get("timesort") or 0
        hours_left = (due_ts - now_ts) / 3600
        shape = "♦️" if hours_left <= 24 else ("🔸" if hours_left <= 72 else "🔹")

        due_str = datetime.fromtimestamp(due_ts, TZ).strftime("%a %-I:%M %p")
        c_obj = course_map.get(ev.get("course", {}).get("id"), ev.get("course", {}))
        c_code = get_course_code(c_obj)
        c_badge = f"`{pad_badge(c_code)}`"
        raw_title = clean_text(ev.get("name") or "Untitled")
        title = re.sub(r"\s+(?:is due|closes)$", "", raw_title, flags=re.IGNORECASE)
        title = strip_course_prefix(title, c_code)
        url = ev.get("url") or f"{ECLASS_URL}/my/"

        entry = f"{shape} {c_badge} · [**{title}**]({url})\n↳ Due `{due_str}` (<t:{due_ts}:R>)"
        if is_lab_item(title):
            lab_lines.append(entry)
        else:
            assign_lines.append(entry)

    # 2. New Announcements (Last 24h)
    raw_announcements = []
    seen_discussions = set()
    if course_ids:
        forums = moodle_call("mod_forum_get_forums_by_courses", courseids=course_ids)
        for forum in forums:
            forum_type = forum.get("type", "")
            forum_name = clean_text(forum.get("name")).lower()
            if forum_type != "news" and "announcement" not in forum_name:
                continue
            c_obj = course_map.get(forum.get("course"), {})
            c_code = get_course_code(c_obj)
            c_badge = f"`{pad_badge(c_code)}`"
            try:
                disc_data = moodle_call(
                    "mod_forum_get_forum_discussions", forumid=forum["id"]
                )
            except Exception:
                continue
            for d in disc_data.get("discussions", []):
                disc_id = d.get("discussion") or d.get("id")
                if disc_id in seen_discussions:
                    continue
                posted_ts = max(
                    (d.get("timemodified") or 0),
                    (d.get("created") or 0),
                    (d.get("timestart") or 0),
                )
                if day_ago_ts <= posted_ts <= now_ts:
                    seen_discussions.add(disc_id)
                    subject = strip_course_prefix(
                        clean_text(d.get("subject") or "Announcement"), c_code
                    )
                    url = f"{ECLASS_URL}/mod/forum/discuss.php?d={disc_id}"
                    raw_announcements.append(
                        (posted_ts, f"• {c_badge} [**{subject}**]({url})")
                    )

    raw_announcements.sort(key=lambda x: x[0], reverse=True)
    announcement_lines = [line for _, line in raw_announcements]

    # 3. New Lecture Slides & Files (Last 24h)
    file_lines = []
    for c in active_courses:
        c_code = get_course_code(c)
        c_badge = f"`{pad_badge(c_code)}`"
        sections = moodle_call("core_course_get_contents", courseid=c["id"])
        for sec in sections:
            sec_name = clean_text(sec.get("name"))
            for mod in sec.get("modules", []):
                if mod.get("modname") not in ("resource", "folder", "url", "page"):
                    continue
                contents = mod.get("contents", [])
                latest_ts = max(
                    [(item.get("timemodified") or 0) for item in contents]
                    + [(item.get("timecreated") or 0) for item in contents]
                    + [0]
                )
                if latest_ts >= day_ago_ts:
                    m_name = strip_course_prefix(
                        clean_text(mod.get("name") or "Course File"), c_code
                    )
                    m_url = mod.get("url") or f"{ECLASS_URL}/course/view.php?id={c['id']}"
                    sec_tag = f" *({sec_name})*" if sec_name and sec_name != "General" else ""
                    file_lines.append(f"• {c_badge} [**{m_name}**]({m_url}){sec_tag}")

    exam_lines = get_exam_lines(now_dt)
    has_exams = bool(exam_lines)

    fields = [
        {
            "name": "⏰ Upcoming Due Dates",
            "value": format_due_dates(lab_lines, assign_lines, pad_bottom=True),
            "inline": False,
        },
        {
            "name": "📢 New Announcements (Last 24h)",
            "value": trim_field(
                announcement_lines, "*No new announcements.*", pad_bottom=True
            ),
            "inline": False,
        },
        {
            "name": "📂 New Lecture Slides & Files (Last 24h)",
            "value": trim_field(
                file_lines,
                "*No new slides or files uploaded.*",
                pad_bottom=has_exams,
            ),
            "inline": False,
        },
    ]

    if has_exams:
        fields.append(
            {
                "name": "🎓 Exam Dates",
                "value": trim_field(exam_lines, ""),
                "inline": False,
            }
        )

    date_header = now_dt.strftime("%A, %B %-d, %Y")
    payload = {
        "embeds": [
            {
                "title": "📚 YorkU eClass Morning Digest",
                "description": f"*{date_header}*\n\u200b",
                "color": EMBED_COLOR,
                "fields": fields,
            }
        ]
    }

    subprocess.run(
        [
            "curl", "-sS", "-f",
            "-H", "Content-Type: application/json",
            "-d", "@-",
            WEBHOOK,
        ],
        input=json.dumps(payload),
        text=True,
        check=True,
    )


if __name__ == "__main__":
    main()

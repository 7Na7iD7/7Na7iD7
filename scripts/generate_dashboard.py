from __future__ import annotations

import html
import json
import os
import random
import sys
import urllib.error
import urllib.parse
import urllib.request
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

USERNAME = os.getenv("GITHUB_USERNAME", "7Na7iD7")
TOKEN = os.getenv("GITHUB_TOKEN", "")
OUTPUT = Path(os.getenv("DASHBOARD_OUTPUT", "assets/na7-dashboard.svg"))
API_ROOT = "https://api.github.com"
GRAPHQL_URL = "https://api.github.com/graphql"

LANG_COLORS = {
    "Dart": "#35C6C0", "Python": "#4B8BBE", "Rust": "#DEA584",
    "TypeScript": "#3178C6", "JavaScript": "#F1E05A", "HTML": "#E34C26",
    "CSS": "#563D7C", "C++": "#F34B7D", "C": "#555555",
    "Kotlin": "#A97BFF", "Java": "#B07219", "Go": "#00ADD8",
    "Swift": "#F05138", "C#": "#178600", "Shell": "#89E051",
    "Jupyter Notebook": "#DA5B0B", "Vue": "#41B883", "PHP": "#4F5D95",
}
PALETTE = ["#85CED1", "#56B7C0", "#3995A3", "#6478C8", "#A78BFA"]


def api_request(url: str, *, method: str = "GET", payload: dict[str, Any] | None = None) -> Any:
    body = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "NA7-Live-Profile-Dashboard/1.0",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    if TOKEN:
        headers["Authorization"] = f"Bearer {TOKEN}"
    if body is not None:
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            raw = response.read().decode("utf-8")
            return json.loads(raw) if raw else None
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")[:500]
        raise RuntimeError(f"GitHub API returned HTTP {exc.code}: {detail}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"Could not reach GitHub API: {exc.reason}") from exc


def fetch_user(username: str) -> dict[str, Any]:
    user = api_request(f"{API_ROOT}/users/{urllib.parse.quote(username)}")
    if not isinstance(user, dict) or "login" not in user:
        raise RuntimeError(f"GitHub user '{username}' was not found or returned an invalid response.")
    return user


def fetch_repositories(username: str) -> list[dict[str, Any]]:
    repos: list[dict[str, Any]] = []
    page = 1
    while True:
        url = f"{API_ROOT}/users/{urllib.parse.quote(username)}/repos?per_page=100&page={page}&type=owner&sort=updated"
        batch = api_request(url)
        if not isinstance(batch, list):
            raise RuntimeError("GitHub repositories endpoint returned an unexpected response.")
        repos.extend(repo for repo in batch if isinstance(repo, dict))
        if len(batch) < 100:
            break
        page += 1
    return repos


def fetch_languages(repos: list[dict[str, Any]]) -> dict[str, int]:
    totals: defaultdict[str, int] = defaultdict(int)
    # Language bytes are aggregated from public, non-fork repositories only.
    source_repos = [r for r in repos if not r.get("fork", False)]
    for repo in source_repos:
        owner = repo.get("owner", {}).get("login", USERNAME)
        name = repo.get("name")
        if not name:
            continue
        url = f"{API_ROOT}/repos/{urllib.parse.quote(str(owner))}/{urllib.parse.quote(str(name))}/languages"
        try:
            language_map = api_request(url)
        except RuntimeError as exc:
            print(f"Warning: skipping languages for {owner}/{name}: {exc}", file=sys.stderr)
            continue
        if isinstance(language_map, dict):
            for language, byte_count in language_map.items():
                if isinstance(byte_count, int):
                    totals[str(language)] += byte_count
    return dict(totals)


def fetch_contributions(username: str, now: datetime) -> dict[str, Any] | None:
    """Fetch visible contribution calendar. Private activity requires suitable user scope."""
    end = now.astimezone(timezone.utc)
    start = end - timedelta(days=370)
    query = """
    query($login: String!, $from: DateTime!, $to: DateTime!) {
      user(login: $login) {
        contributionsCollection(from: $from, to: $to) {
          contributionCalendar {
            totalContributions
            weeks {
              contributionDays { date contributionCount }
            }
          }
        }
      }
    }
    """
    payload = {
        "query": query,
        "variables": {
            "login": username,
            "from": start.isoformat().replace("+00:00", "Z"),
            "to": end.isoformat().replace("+00:00", "Z"),
        },
    }
    try:
        result = api_request(GRAPHQL_URL, method="POST", payload=payload)
        user = result.get("data", {}).get("user") if isinstance(result, dict) else None
        collection = user.get("contributionsCollection") if isinstance(user, dict) else None
        calendar = collection.get("contributionCalendar") if isinstance(collection, dict) else None
        if not isinstance(calendar, dict):
            errors = result.get("errors", []) if isinstance(result, dict) else []
            print(f"Warning: contribution data unavailable: {errors}", file=sys.stderr)
            return None
        return calendar
    except (RuntimeError, AttributeError) as exc:
        print(f"Warning: contribution data unavailable: {exc}", file=sys.stderr)
        return None


def current_streak(weeks: list[dict[str, Any]]) -> int | None:
    days = [day for week in weeks for day in week.get("contributionDays", [])]
    days.sort(key=lambda item: item.get("date", ""), reverse=True)
    if not days:
        return None
    today = datetime.now(timezone.utc).date()
    parsed: list[tuple[Any, int]] = []
    from datetime import date
    for item in days:
        try:
            parsed.append((date.fromisoformat(item["date"]), int(item.get("contributionCount", 0))))
        except (KeyError, TypeError, ValueError):
            continue
    if not parsed:
        return None
    # A streak may begin today or yesterday if no contribution has been recorded today yet.
    if parsed[0][0] == today and parsed[0][1] == 0:
        parsed = parsed[1:]
    streak = 0
    expected = parsed[0][0] if parsed else None
    for day, count in parsed:
        if expected is not None and day != expected:
            break
        if count <= 0:
            break
        streak += 1
        expected = day - timedelta(days=1)
    return streak


def esc(value: Any) -> str:
    return html.escape(str(value), quote=True)


def short_number(value: int) -> str:
    if value >= 1_000_000:
        return f"{value / 1_000_000:.1f}M"
    if value >= 10_000:
        return f"{value / 1_000:.1f}K"
    if value >= 1_000:
        return f"{value / 1_000:.1f}K"
    return f"{value:,}"


def contribution_level(count: int) -> str:
    if count <= 0:
        return "#10252B"
    if count <= 2:
        return "#20535A"
    if count <= 5:
        return "#347F86"
    if count <= 9:
        return "#55ADB1"
    return "#85CED1"


def text(x: float, y: float, value: str, size: int = 14, color: str = "#E7F7F7",
         weight: int | str = 400, anchor: str = "start", opacity: float = 1.0,
         letter: float | None = None) -> str:
    spacing = f' letter-spacing="{letter}"' if letter is not None else ""
    return (f'<text x="{x}" y="{y}" fill="{color}" font-family="Inter,Segoe UI,Arial,sans-serif" '
            f'font-size="{size}" font-weight="{weight}" text-anchor="{anchor}" opacity="{opacity}"{spacing}>'
            f'{esc(value)}</text>')


def rounded_rect(x: float, y: float, w: float, h: float, fill: str = "url(#card)",
                 stroke: str = "#A5F3FC", opacity: float = 0.18, radius: int = 20) -> str:
    return (f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="{radius}" '
            f'fill="{fill}" stroke="{stroke}" stroke-opacity="{opacity}" stroke-width="1.2"/>')


def render_dashboard(data: dict[str, Any], demo: bool = False) -> str:
    username = esc(data["username"])
    name = esc(data.get("name") or data["username"])
    followers = int(data.get("followers", 0))
    public_repos = int(data.get("public_repos", 0))
    stars = int(data.get("stars", 0))
    contributions = data.get("contributions")
    weeks = contributions.get("weeks", []) if isinstance(contributions, dict) else []
    contribution_total = contributions.get("totalContributions") if isinstance(contributions, dict) else None
    streak = current_streak(weeks) if weeks else None
    languages: dict[str, int] = data.get("languages", {})
    language_items = sorted(languages.items(), key=lambda item: item[1], reverse=True)[:5]
    language_total = sum(languages.values())
    last_push = data.get("last_push")
    created = data.get("created_at", "")[:4] or "—"
    updated = esc(data.get("updated_label", "LIVE SYNC"))

    parts: list[str] = []
    parts.append('''<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" viewBox="0 0 1240 760" role="img" aria-labelledby="title desc">
<title id="title">NA7 Live GitHub Dashboard</title>
<desc id="desc">A live glassmorphism GitHub dashboard showing public profile metrics, contribution activity, and programming language composition.</desc>
<defs>
  <linearGradient id="bg" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="#050B15"/><stop offset=".52" stop-color="#071B24"/><stop offset="1" stop-color="#10152D"/></linearGradient>
  <linearGradient id="frame" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="#173A49" stop-opacity=".94"/><stop offset=".48" stop-color="#101D31" stop-opacity=".94"/><stop offset="1" stop-color="#17254B" stop-opacity=".96"/></linearGradient>
  <linearGradient id="card" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="#1A3946" stop-opacity=".78"/><stop offset="1" stop-color="#101A2D" stop-opacity=".88"/></linearGradient>
  <linearGradient id="aqua" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="#B7F5F0"/><stop offset=".48" stop-color="#85CED1"/><stop offset="1" stop-color="#2995A1"/></linearGradient>
  <linearGradient id="blue" x1="0" y1="0" x2="1" y2="0"><stop offset="0" stop-color="#85CED1"/><stop offset="1" stop-color="#6589E8"/></linearGradient>
  <radialGradient id="nebula"><stop offset="0" stop-color="#38C9D0" stop-opacity=".20"/><stop offset=".55" stop-color="#2674A5" stop-opacity=".08"/><stop offset="1" stop-color="#0A1322" stop-opacity="0"/></radialGradient>
  <radialGradient id="planet"><stop offset="0" stop-color="#B7F5F0" stop-opacity=".6"/><stop offset=".3" stop-color="#85CED1" stop-opacity=".24"/><stop offset="1" stop-color="#85CED1" stop-opacity="0"/></radialGradient>
  <filter id="glow" x="-80%" y="-80%" width="260%" height="260%"><feGaussianBlur stdDeviation="8" result="b"/><feMerge><feMergeNode in="b"/><feMergeNode in="SourceGraphic"/></feMerge></filter>
  <filter id="soft" x="-30%" y="-30%" width="160%" height="160%"><feGaussianBlur stdDeviation="22"/></filter>
  <clipPath id="heatClip"><rect x="388" y="372" width="756" height="104" rx="8"/></clipPath>
</defs>''')
    parts.append('<rect width="1240" height="760" fill="url(#bg)"/>')
    parts.append('<ellipse cx="1020" cy="105" rx="360" ry="220" fill="url(#nebula)"/>')
    parts.append('<ellipse cx="180" cy="650" rx="400" ry="260" fill="url(#nebula)"/>')
    parts.append('<circle cx="1065" cy="85" r="145" fill="url(#planet)"/>')
    parts.append('<path d="M-30 470 C190 260 290 240 455 330 S820 560 1270 170" fill="none" stroke="#29C6D0" stroke-opacity=".22" stroke-width="2" filter="url(#glow)"/>')
    parts.append('<path d="M-50 520 C180 320 310 300 500 390 S870 620 1270 260" fill="none" stroke="#6589E8" stroke-opacity=".14" stroke-width="1.5"/>')

    rng = random.Random(2027)
    for _ in range(125):
        sx = rng.randint(8, 1232)
        sy = rng.randint(8, 752)
        sr = rng.choice([0.7, 0.9, 1.1, 1.4, 1.8])
        so = rng.uniform(0.18, 0.72)
        parts.append(f'<circle cx="{sx}" cy="{sy}" r="{sr}" fill="#DDFBFF" opacity="{so:.2f}"/>')

    # Main glass frame and top bar.
    parts.append('<rect x="34" y="28" width="1172" height="704" rx="30" fill="url(#frame)" stroke="#85CED1" stroke-opacity=".42" stroke-width="1.6"/>')
    parts.append('<path d="M66 29 H1175" stroke="#C1FFFF" stroke-opacity=".22" stroke-width="1"/>')
    parts.append(text(68, 68, "NA7  /  DEVELOPER INTELLIGENCE", 13, "#85CED1", 700, letter=2.2))
    parts.append(text(68, 96, "GitHub Analytics", 25, "#F0FFFF", 700))
    parts.append(text(1170, 68, "LIVE PROFILE DATA", 11, "#85CED1", 700, "end", letter=1.8))
    parts.append('<circle cx="1022" cy="91" r="4" fill="#75E6CF" filter="url(#glow)"/>')
    parts.append(text(1170, 96, updated, 11, "#A5C7D0", 500, "end"))
    parts.append('<path d="M68 118 H1172" stroke="#85CED1" stroke-opacity=".18"/>')

    # Left identity panel.
    parts.append(rounded_rect(64, 140, 276, 555, "url(#card)", "#85CED1", .30, 22))
    parts.append('<circle cx="202" cy="246" r="75" fill="#85CED1" opacity=".08" filter="url(#soft)"/>')
    parts.append('<circle cx="202" cy="238" r="58" fill="#102D39" stroke="url(#aqua)" stroke-width="2.5"/>')
    parts.append('<circle cx="202" cy="238" r="49" fill="none" stroke="#85CED1" stroke-opacity=".26" stroke-width="1"/>')
    parts.append(text(202, 249, "NA7", 32, "#B7F5F0", 800, "middle", letter=1.5))
    parts.append(text(202, 326, name, 23, "#F3FFFF", 700, "middle"))
    parts.append(text(202, 352, f"@{username}", 13, "#85CED1", 500, "middle"))
    parts.append(text(202, 389, "SOFTWARE DEVELOPER", 11, "#A6C8CE", 700, "middle", letter=1.5))
    parts.append('<path d="M92 414 H312" stroke="#85CED1" stroke-opacity=".18"/>')
    parts.append(text(92, 448, "CORE STACK", 11, "#85CED1", 700, letter=1.7))
    stack_pills = [("FLUTTER", "#237C83"), ("PYTHON", "#315E85"), ("RUST", "#735B57"), ("SUPABASE", "#286B59")]
    for idx, (label, color) in enumerate(stack_pills):
        x = 92 + (idx % 2) * 112
        y = 468 + (idx // 2) * 42
        parts.append(f'<rect x="{x}" y="{y}" width="100" height="28" rx="8" fill="{color}" fill-opacity=".45" stroke="#B7F5F0" stroke-opacity=".16"/>')
        parts.append(text(x + 50, y + 19, label, 10, "#E6FFFF", 700, "middle", letter=.8))
    parts.append('<path d="M92 568 H312" stroke="#85CED1" stroke-opacity=".18"/>')
    parts.append(text(92, 598, "BUILDING MODE", 10, "#85CED1", 700, letter=1.5))
    parts.append('<circle cx="101" cy="625" r="5" fill="#75E6CF" filter="url(#glow)"/>')
    parts.append(text(116, 630, "Always learning. Always building.", 11, "#D3E9EA", 500))
    parts.append(text(92, 667, f"ON GITHUB SINCE {created}", 10, "#769BA5", 600, letter=1.1))

    # KPI cards.
    kpis = [
        ("VISIBLE CONTRIBUTIONS", short_number(int(contribution_total)) if contribution_total is not None else "N/A", "LAST 12 MONTHS", "#85CED1"),
        ("REPOSITORY STARS", short_number(stars), "PUBLIC PROJECTS", "#A78BFA"),
        ("FOLLOWERS", short_number(followers), "GITHUB COMMUNITY", "#68B8E8"),
        ("PUBLIC REPOSITORIES", short_number(public_repos), "OPEN SOURCE", "#67D6B5"),
    ]
    kpi_xs = [360, 568, 776, 984]
    for x, (label, value, caption, color) in zip(kpi_xs, kpis):
        parts.append(rounded_rect(x, 140, 194, 112, "url(#card)", color, .30, 17))
        parts.append(text(x + 17, 169, label, 9, "#A7C6CD", 700, letter=.8))
        parts.append(text(x + 17, 211, value, 30, color, 750))
        parts.append(text(x + 17, 235, caption, 9, "#789CA5", 500, letter=.8))

    # Contribution heatmap card.
    parts.append(rounded_rect(360, 266, 818, 250, "url(#card)", "#85CED1", .25, 18))
    parts.append(text(384, 300, "CONTRIBUTION ACTIVITY", 12, "#DDFBFF", 700, letter=1.3))
    parts.append(text(1152, 300, "52-WEEK OVERVIEW", 10, "#85CED1", 600, "end", letter=1.0))
    parts.append(text(384, 326, "Daily activity across your visible GitHub contribution calendar", 11, "#8EADB6", 400))

    # Latest 52 weeks (364 contribution days).
    weeks_to_draw = weeks[-52:] if weeks else []
    while len(weeks_to_draw) < 52:
        weeks_to_draw.insert(0, {"contributionDays": []})
    grid_x, grid_y, cell, gap = 390, 360, 10, 4
    month_marks: list[tuple[int, str]] = []
    last_month = None
    max_daily = 0
    for col, week in enumerate(weeks_to_draw):
        days = week.get("contributionDays", [])
        if days:
            month = str(days[0].get("date", ""))[5:7]
            if month and month != last_month:
                month_marks.append((col, month))
                last_month = month
        for row in range(7):
            day = days[row] if row < len(days) else None
            count = int(day.get("contributionCount", 0)) if day else 0
            max_daily = max(max_daily, count)
            color = contribution_level(count)
            x = grid_x + col * (cell + gap)
            y = grid_y + row * (cell + gap)
            title = f'{day.get("date", "No data")}: {count} contributions' if day else "No contribution data"
            parts.append(f'<rect x="{x}" y="{y}" width="{cell}" height="{cell}" rx="2.5" fill="{color}" stroke="#B7F5F0" stroke-opacity=".08"><title>{esc(title)}</title></rect>')
    month_names = {"01": "JAN", "02": "FEB", "03": "MAR", "04": "APR", "05": "MAY", "06": "JUN", "07": "JUL", "08": "AUG", "09": "SEP", "10": "OCT", "11": "NOV", "12": "DEC"}
    for col, month in month_marks:
        x = grid_x + col * (cell + gap)
        parts.append(text(x, 475, month_names.get(month, ""), 8, "#789BA4", 600))
    parts.append(text(1150, 475, "LESS", 8, "#789BA4", 600, "end"))
    for idx, color in enumerate(["#10252B", "#20535A", "#347F86", "#55ADB1", "#85CED1"]):
        parts.append(f'<rect x="1080" y="485" width="10" height="8" rx="2" fill="{color}"/>')
    parts.append(text(1150, 493, "MORE", 8, "#789BA4", 600, "end"))

    # Lower panels: language mix and activity status.
    parts.append(rounded_rect(360, 530, 500, 165, "url(#card)", "#85CED1", .25, 18))
    parts.append(text(384, 563, "LANGUAGE COMPOSITION", 12, "#DDFBFF", 700, letter=1.2))
    parts.append(text(836, 563, "PUBLIC REPOSITORIES", 9, "#789BA4", 600, "end"))
    bar_x, bar_y, bar_w = 384, 580, 450
    if language_items and language_total > 0:
        cursor = bar_x
        for language, byte_count in language_items:
            width = max(3.0, bar_w * byte_count / language_total)
            color = LANG_COLORS.get(language, PALETTE[(len(language) + len(language_items)) % len(PALETTE)])
            parts.append(f'<rect x="{cursor:.1f}" y="{bar_y}" width="{width:.1f}" height="9" rx="4" fill="{color}"/>')
            cursor += width
        for idx, (language, byte_count) in enumerate(language_items):
            col = idx % 2
            row = idx // 2
            x = 384 + col * 220
            y = 616 + row * 22
            pct = byte_count / language_total * 100
            color = LANG_COLORS.get(language, PALETTE[(len(language) + len(language_items)) % len(PALETTE)])
            parts.append(f'<circle cx="{x + 5}" cy="{y - 4}" r="4" fill="{color}"/>')
            parts.append(text(x + 16, y, language, 10, "#D6EAEC", 600))
            parts.append(text(x + 195, y, f"{pct:.1f}%", 10, "#8FAFB6", 500, "end"))
    else:
        parts.append(text(384, 620, "Language data is not available yet.", 11, "#8FAFB6", 500))

    parts.append(rounded_rect(878, 530, 300, 165, "url(#card)", "#85CED1", .25, 18))
    parts.append(text(902, 563, "DEVELOPER PULSE", 12, "#DDFBFF", 700, letter=1.2))
    if streak is None:
        streak_value = "N/A"
        streak_label = "CONTRIBUTION STREAK"
    else:
        streak_value = f"{streak} DAYS"
        streak_label = "CURRENT STREAK"
    parts.append(text(902, 612, streak_value, 28, "#85CED1", 750))
    parts.append(text(902, 632, streak_label, 9, "#8FAFB6", 650, letter=.9))
    if last_push:
        try:
            push_date = datetime.fromisoformat(last_push.replace("Z", "+00:00")).strftime("%b %d, %Y")
        except ValueError:
            push_date = "Not available"
    else:
        push_date = "Not available"
    parts.append('<path d="M902 648 H1152" stroke="#85CED1" stroke-opacity=".18"/>')
    parts.append(text(902, 672, "LATEST PUBLIC PUSH", 9, "#789BA4", 650, letter=.8))
    parts.append(text(1152, 672, push_date, 10, "#D6EAEC", 600, "end"))

    # Footer.
    parts.append(text(68, 716, "NA7  ·  BUILDING USEFUL SOFTWARE", 9, "#85CED1", 650, letter=1.3))
    parts.append(text(1170, 716, "POWERED BY GITHUB API  /  AUTO-UPDATED", 9, "#789BA4", 550, "end", letter=.8))
    if demo:
        parts.append('<rect x="1015" y="40" width="155" height="22" rx="11" fill="#7C3AED"/>')
        parts.append(text(1092, 55, "DEMO DATA · PREVIEW", 9, "#FFFFFF", 700, "middle", letter=.7))
    parts.append('</svg>')
    return "\n".join(parts)


def collect_data(username: str) -> dict[str, Any]:
    now = datetime.now(timezone.utc)
    user = fetch_user(username)
    repos = fetch_repositories(username)
    originals = [repo for repo in repos if not repo.get("fork", False)]
    stars = sum(int(repo.get("stargazers_count", 0)) for repo in originals)
    last_push_values = [repo.get("pushed_at") for repo in repos if repo.get("pushed_at")]
    last_push = max(last_push_values) if last_push_values else None
    calendar = fetch_contributions(username, now)
    languages = fetch_languages(repos)
    return {
        "username": username,
        "name": user.get("name") or username,
        "followers": int(user.get("followers", 0)),
        "public_repos": int(user.get("public_repos", len(repos))),
        "stars": stars,
        "languages": languages,
        "contributions": calendar,
        "last_push": last_push,
        "created_at": user.get("created_at", ""),
        "updated_label": now.strftime("SYNCED %Y-%m-%d  %H:%M UTC"),
    }


def demo_data() -> dict[str, Any]:
    """Only used to render a clearly labelled local preview; never used by Actions."""
    now = datetime.now(timezone.utc)
    weeks = []
    start = now.date() - timedelta(days=370)
    start = start - timedelta(days=(start.weekday() + 1) % 7)
    rng = random.Random(7)
    for week_index in range(53):
        days = []
        for day_index in range(7):
            day = start + timedelta(days=week_index * 7 + day_index)
            if day > now.date():
                continue
            count = rng.choices([0, 1, 2, 4, 7, 12], weights=[34, 24, 18, 13, 8, 3])[0]
            days.append({"date": day.isoformat(), "contributionCount": count})
        weeks.append({"contributionDays": days})
    return {
        "username": USERNAME,
        "name": "Navid Afzali",
        "followers": 22,
        "public_repos": 49,
        "stars": 24,
        "languages": {"Dart": 700000, "Python": 230000, "Rust": 180000, "TypeScript": 90000, "C++": 45000},
        "contributions": {"totalContributions": 1240, "weeks": weeks},
        "last_push": now.isoformat(),
        "created_at": "2023-01-01T00:00:00Z",
        "updated_label": "LOCAL PREVIEW",
    }


def main() -> None:
    preview = "--preview" in sys.argv
    if preview:
        data = demo_data()
    else:
        if not TOKEN:
            raise RuntimeError("GITHUB_TOKEN is required. Run this script through GitHub Actions or set GITHUB_TOKEN.")
        data = collect_data(USERNAME)
    svg = render_dashboard(data, demo=preview)
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT.write_text(svg, encoding="utf-8")
    print(f"Dashboard written to {OUTPUT.resolve()}")


if __name__ == "__main__":
    main()

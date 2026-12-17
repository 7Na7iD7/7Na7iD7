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
    """Render a live, space-inspired glass dashboard; all displayed metrics come from GitHub data."""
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
    top_repos: list[dict[str, Any]] = data.get("top_repos", [])[:3]

    parts: list[str] = []
    parts.append('''<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1400 850" role="img" aria-labelledby="title desc">
<title id="title">NA7 — Deep Space GitHub Dashboard</title>
<desc id="desc">A live, space-inspired glass dashboard with GitHub contributions, repository stars, followers, programming languages, streak, and top repositories.</desc>
<defs>
  <linearGradient id="space" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="#030711"/><stop offset=".48" stop-color="#071A24"/><stop offset="1" stop-color="#0A1024"/></linearGradient>
  <radialGradient id="nebulaA"><stop offset="0" stop-color="#25C7D1" stop-opacity=".30"/><stop offset=".42" stop-color="#147B9A" stop-opacity=".13"/><stop offset="1" stop-color="#071A24" stop-opacity="0"/></radialGradient>
  <radialGradient id="nebulaB"><stop offset="0" stop-color="#7184E8" stop-opacity=".22"/><stop offset="1" stop-color="#071A24" stop-opacity="0"/></radialGradient>
  <linearGradient id="glass" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="#19404D" stop-opacity=".94"/><stop offset=".48" stop-color="#102434" stop-opacity=".96"/><stop offset="1" stop-color="#141D39" stop-opacity=".96"/></linearGradient>
  <linearGradient id="glassCard" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="#214A59" stop-opacity=".82"/><stop offset="1" stop-color="#111D31" stop-opacity=".90"/></linearGradient>
  <linearGradient id="aqua" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="#C9FFFA"/><stop offset=".45" stop-color="#85CED1"/><stop offset="1" stop-color="#2B8794"/></linearGradient>
  <linearGradient id="cyanBlue" x1="0" y1="0" x2="1" y2="0"><stop offset="0" stop-color="#85CED1"/><stop offset=".55" stop-color="#42B8D0"/><stop offset="1" stop-color="#7288EF"/></linearGradient>
  <linearGradient id="violet" x1="0" y1="0" x2="1" y2="0"><stop offset="0" stop-color="#687EE8"/><stop offset="1" stop-color="#A78BFA"/></linearGradient>
  <filter id="glow" x="-100%" y="-100%" width="300%" height="300%"><feGaussianBlur stdDeviation="7" result="blur"/><feMerge><feMergeNode in="blur"/><feMergeNode in="SourceGraphic"/></feMerge></filter>
  <filter id="shadow" x="-30%" y="-30%" width="160%" height="170%"><feGaussianBlur in="SourceAlpha" stdDeviation="18" result="blur"/><feOffset dy="16" result="off"/><feColorMatrix in="off" type="matrix" values="0 0 0 0 0 0 0 0 0 0.02 0 0 0 0 0.04 0 0 0 .58 0"/><feMerge><feMergeNode/><feMergeNode in="SourceGraphic"/></feMerge></filter>
  <clipPath id="chartClip"><rect x="390" y="371" width="450" height="147" rx="8"/></clipPath>
</defs>''')
    parts.append('<rect width="1400" height="850" fill="url(#space)"/>')
    parts.append('<ellipse cx="1090" cy="170" rx="390" ry="270" fill="url(#nebulaA)"/>')
    parts.append('<ellipse cx="210" cy="690" rx="420" ry="300" fill="url(#nebulaB)"/>')
    # Star field and orbital trails.
    rng = random.Random(2027)
    for _ in range(185):
        sx, sy = rng.randint(8, 1392), rng.randint(8, 842)
        sr = rng.choice([.6, .8, 1.0, 1.3, 1.7])
        opacity = rng.uniform(.18, .78)
        parts.append(f'<circle cx="{sx}" cy="{sy}" r="{sr}" fill="#DDFBFF" opacity="{opacity:.2f}"/>')
    parts.append('<path d="M-80 530 C170 230 340 190 535 320 S985 655 1470 175" fill="none" stroke="#22C8D2" stroke-opacity=".35" stroke-width="2.2" filter="url(#glow)"/>')
    parts.append('<path d="M-80 600 C190 320 380 280 590 420 S1040 720 1480 300" fill="none" stroke="#6888E9" stroke-opacity=".19" stroke-width="1.5"/>')
    parts.append('<ellipse cx="1125" cy="125" rx="112" ry="54" fill="none" stroke="#85CED1" stroke-opacity=".18" stroke-width="2" transform="rotate(-22 1125 125)"/>')
    parts.append('<circle cx="1125" cy="125" r="47" fill="url(#nebulaA)"/>')
    parts.append('<circle cx="1215" cy="89" r="3" fill="#B8FFFA" filter="url(#glow)"/>')

    # Layered glass panels create the floating / dimensional look.
    parts.append('<g transform="translate(34 -30) rotate(3 700 425)" opacity=".55"><rect x="112" y="151" width="1180" height="610" rx="34" fill="#0E2635" stroke="#85CED1" stroke-opacity=".30" stroke-width="2"/></g>')
    parts.append('<g transform="translate(-5 38) rotate(-2.5 700 425)" opacity=".40"><rect x="112" y="151" width="1180" height="610" rx="34" fill="#101A35" stroke="#7288EF" stroke-opacity=".32" stroke-width="2"/></g>')
    parts.append('<g transform="matrix(1,-0.025,0.055,1,-7,44)" filter="url(#shadow)">')
    parts.append('<rect x="100" y="118" width="1200" height="620" rx="30" fill="url(#glass)" stroke="#A8F5F1" stroke-opacity=".56" stroke-width="2"/>')
    parts.append('<path d="M130 120 H1260" stroke="#D8FFFF" stroke-opacity=".32" stroke-width="1.4"/>')
    parts.append('<path d="M102 154 Q102 119 137 119 H1265" fill="none" stroke="#85CED1" stroke-opacity=".45" stroke-width="1.3" filter="url(#glow)"/>')

    # Header.
    parts.append(text(137, 160, "NA7  /  DEEP SPACE INTELLIGENCE", 12, "#85CED1", 800, letter=2.1))
    parts.append(text(137, 194, "GitHub Analytics", 27, "#F1FFFF", 750))
    parts.append(text(1260, 157, "LIVE PROFILE DATA", 10, "#85CED1", 800, "end", letter=1.8))
    parts.append('<circle cx="1090" cy="153" r="4.5" fill="#8DFFE1" filter="url(#glow)"/>')
    parts.append(text(1260, 180, updated, 10, "#A6C8CE", 500, "end"))
    parts.append('<path d="M137 211 H1260" stroke="#85CED1" stroke-opacity=".22"/>')

    # Left profile rail.
    parts.append(rounded_rect(130, 232, 220, 470, "url(#glassCard)", "#85CED1", .36, 20))
    parts.append('<circle cx="240" cy="316" r="66" fill="#5BD6D5" opacity=".11" filter="url(#glow)"/>')
    parts.append('<circle cx="240" cy="307" r="48" fill="#0D303A" stroke="url(#aqua)" stroke-width="2.7"/>')
    parts.append('<circle cx="240" cy="307" r="40" fill="none" stroke="#85CED1" stroke-opacity=".30"/>')
    parts.append(text(240, 318, "NA7", 29, "#C9FFFA", 800, "middle", letter=1.5))
    parts.append(text(240, 388, name, 20, "#F4FFFF", 750, "middle"))
    parts.append(text(240, 413, f"@{username}", 12, "#85CED1", 500, "middle"))
    parts.append(text(240, 448, "SOFTWARE DEVELOPER", 9, "#A5C7CE", 750, "middle", letter=1.4))
    parts.append('<path d="M157 472 H323" stroke="#85CED1" stroke-opacity=".20"/>')
    nav_items = [("01", "OVERVIEW"), ("02", "REPOSITORIES"), ("03", "LANGUAGES"), ("04", "ACTIVITY")]
    for idx, (num, label) in enumerate(nav_items):
        yy = 507 + idx * 39
        if idx == 0:
            parts.append(f'<rect x="150" y="{yy-19}" width="180" height="29" rx="8" fill="#85CED1" fill-opacity=".14" stroke="#85CED1" stroke-opacity=".28"/>')
        parts.append(text(166, yy, num, 9, "#85CED1", 700))
        parts.append(text(195, yy, label, 10, "#DDF7F7" if idx == 0 else "#87AAB2", 650, letter=.7))
    parts.append('<path d="M157 646 H323" stroke="#85CED1" stroke-opacity=".20"/>')
    parts.append('<circle cx="166" cy="673" r="4.5" fill="#80E8CD" filter="url(#glow)"/>')
    parts.append(text(180, 677, f"ON GITHUB SINCE {created}", 9, "#A5C7CE", 650, letter=.6))

    # KPI cards.
    kpis = [
        ("CONTRIBUTIONS", short_number(int(contribution_total)) if contribution_total is not None else "N/A", "LAST 12 MONTHS", "#85CED1"),
        ("TOTAL STARS", short_number(stars), "PUBLIC REPOSITORIES", "#A78BFA"),
        ("FOLLOWERS", short_number(followers), "COMMUNITY", "#66BFE0"),
        ("PUBLIC REPOS", short_number(public_repos), "OPEN SOURCE", "#64D6B2"),
    ]
    kpi_xs = [375, 596, 817, 1038]
    for x, (label, value, caption, color) in zip(kpi_xs, kpis):
        parts.append(rounded_rect(x, 232, 202, 105, "url(#glassCard)", color, .36, 15))
        parts.append(text(x + 15, 258, label, 9, "#A7C9D0", 750, letter=.8))
        parts.append(text(x + 15, 299, value, 29, color, 800))
        parts.append(text(x + 15, 321, caption, 8, "#799DA6", 650, letter=.6))

    # Monthly contribution chart, based on GitHub contribution calendar.
    parts.append(rounded_rect(375, 352, 490, 218, "url(#glassCard)", "#85CED1", .30, 18))
    parts.append(text(399, 383, "CONTRIBUTION VELOCITY", 11, "#E2FFFF", 800, letter=1.1))
    parts.append(text(839, 383, "12 MONTHS", 9, "#85CED1", 700, "end", letter=.8))
    month_sums: defaultdict[str, int] = defaultdict(int)
    for week in weeks:
        for day in week.get("contributionDays", []):
            date_text = str(day.get("date", ""))
            if len(date_text) >= 7:
                month_sums[date_text[:7]] += int(day.get("contributionCount", 0))
    month_keys = sorted(month_sums)[-12:]
    chart_x, chart_y, chart_w, chart_h = 405, 414, 420, 112
    for frac in [0, .33, .66, 1]:
        yy = chart_y + chart_h * frac
        parts.append(f'<path d="M{chart_x} {yy:.1f} H{chart_x+chart_w}" stroke="#B7F5F0" stroke-opacity=".10" stroke-dasharray="3 6"/>')
    if month_keys:
        vals = [month_sums[k] for k in month_keys]
        max_val = max(max(vals), 1)
        points = []
        bar_width = 19
        step = chart_w / max(len(vals), 1)
        for i, val in enumerate(vals):
            bh = max(3, (val / max_val) * (chart_h - 12))
            bx = chart_x + i * step + (step - bar_width) / 2
            by = chart_y + chart_h - bh
            parts.append(f'<rect x="{bx:.1f}" y="{by:.1f}" width="{bar_width}" height="{bh:.1f}" rx="6" fill="url(#cyanBlue)" opacity=".82"/>')
            px = chart_x + i * step + step / 2
            py = chart_y + chart_h - (val / max_val) * (chart_h - 12)
            points.append((px, py - 4))
            month_label = datetime.strptime(month_keys[i] + "-01", "%Y-%m-%d").strftime("%b").upper()
            parts.append(text(px, 545, month_label, 8, "#86AAB2", 600, "middle"))
        path_d = "M" + " L".join(f"{x:.1f} {y:.1f}" for x, y in points)
        parts.append(f'<path d="{path_d}" fill="none" stroke="#C1FFFA" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round" filter="url(#glow)"/>')
        for px, py in points:
            parts.append(f'<circle cx="{px:.1f}" cy="{py:.1f}" r="3.5" fill="#DFFFFC" stroke="#45C7D0" stroke-width="1.5"/>')
    else:
        parts.append(text(615, 474, "Contribution data unavailable", 12, "#8FAFB6", 500, "middle"))

    # Streak gauge.
    parts.append(rounded_rect(885, 352, 175, 218, "url(#glassCard)", "#6BADE7", .32, 18))
    parts.append(text(907, 383, "DEVELOPER PULSE", 10, "#E2FFFF", 750, letter=.8))
    parts.append('<circle cx="972" cy="461" r="54" fill="none" stroke="#254552" stroke-width="12"/>')
    if streak is not None:
        circumference = 2 * 3.141592653589793 * 54
        dash = min(streak, 30) / 30 * circumference
        parts.append(f'<circle cx="972" cy="461" r="54" fill="none" stroke="url(#aqua)" stroke-width="12" stroke-linecap="round" stroke-dasharray="{dash:.1f} {circumference:.1f}" transform="rotate(-90 972 461)" filter="url(#glow)"/>')
        streak_txt = str(streak)
    else:
        streak_txt = "—"
    parts.append(text(972, 465, streak_txt, 27, "#E6FFFF", 800, "middle"))
    parts.append(text(972, 487, "DAYS", 9, "#85CED1", 700, "middle", letter=1.2))
    parts.append(text(972, 539, "CURRENT STREAK", 8, "#88AAB2", 650, "middle", letter=.7))

    # Language composition.
    parts.append(rounded_rect(1080, 352, 180, 218, "url(#glassCard)", "#A78BFA", .30, 18))
    parts.append(text(1100, 383, "TOP LANGUAGES", 10, "#E2FFFF", 750, letter=.8))
    if language_items and language_total:
        bx, by, bw = 1100, 405, 140
        cursor = bx
        for lang, byte_count in language_items:
            seg = bw * byte_count / language_total
            col = LANG_COLORS.get(lang, PALETTE[(len(lang) + 2) % len(PALETTE)])
            parts.append(f'<rect x="{cursor:.1f}" y="{by}" width="{seg:.1f}" height="9" rx="4" fill="{col}"/>')
            cursor += seg
        for idx, (lang, byte_count) in enumerate(language_items[:4]):
            yy = 443 + idx * 27
            col = LANG_COLORS.get(lang, PALETTE[(len(lang) + 2) % len(PALETTE)])
            parts.append(f'<circle cx="1105" cy="{yy-4}" r="4" fill="{col}"/>')
            parts.append(text(1117, yy, lang[:12], 9, "#D8EEEE", 600))
            parts.append(text(1240, yy, f"{byte_count/language_total*100:.1f}%", 9, "#91B1B8", 600, "end"))
    else:
        parts.append(text(1170, 470, "No language data", 10, "#8FAFB6", 500, "middle"))

    # Top repositories panel.
    parts.append(rounded_rect(375, 590, 885, 112, "url(#glassCard)", "#85CED1", .28, 17))
    parts.append(text(399, 620, "FEATURED REPOSITORIES", 11, "#E2FFFF", 800, letter=1.0))
    parts.append(text(1235, 620, "PUBLIC PROJECTS", 8, "#85CED1", 650, "end", letter=.8))
    if top_repos:
        col_w = 275
        for idx, repo in enumerate(top_repos):
            rx = 399 + idx * 282
            if idx:
                parts.append(f'<path d="M{rx-13} 635 V684" stroke="#85CED1" stroke-opacity=".16"/>')
            repo_name = str(repo.get("name", "Repository"))[:25]
            repo_lang = str(repo.get("language") or "Code")[:16]
            repo_stars = int(repo.get("stars", 0))
            parts.append(text(rx, 653, repo_name, 11, "#E6FFFF", 700))
            parts.append(text(rx, 675, repo_lang, 9, "#8DAFB7", 500))
            parts.append(text(rx + col_w - 12, 675, f"★ {repo_stars}", 10, "#85CED1", 700, "end"))
    else:
        parts.append(text(399, 660, "Public repository data unavailable", 10, "#8FAFB6", 500))

    # Footer inside the floating panel.
    parts.append(text(137, 722, "NA7  /  BUILDING USEFUL SOFTWARE", 9, "#85CED1", 700, letter=1.1))
    parts.append(text(1260, 722, "GITHUB API  ·  AUTO UPDATED", 9, "#789BA4", 600, "end", letter=.8))
    if demo:
        parts.append('<rect x="1080" y="128" width="180" height="22" rx="11" fill="#7C3AED"/>')
        parts.append(text(1170, 143, "DEMO DATA · PREVIEW", 9, "#FFFFFF", 700, "middle", letter=.7))
    parts.append('</g></svg>')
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
        "top_repos": [
            {
                "name": repo.get("name", "Repository"),
                "stars": int(repo.get("stargazers_count", 0)),
                "language": repo.get("language") or "Code",
            }
            for repo in sorted(originals, key=lambda item: int(item.get("stargazers_count", 0)), reverse=True)[:3]
        ],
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
        "top_repos": [
            {"name": "mini_lang_compiler", "stars": 8, "language": "Dart"},
            {"name": "nfa_2_dfa", "stars": 5, "language": "Dart"},
            {"name": "AdobeConnectStudio", "stars": 3, "language": "Python"},
        ],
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

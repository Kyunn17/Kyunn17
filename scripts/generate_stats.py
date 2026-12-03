#!/usr/bin/env python3
"""Generate self-hosted GitHub analytics SVGs (stats, top languages, activity graph).

Uses GitHub GraphQL API when GITHUB_TOKEN is provided (GitHub Actions), with a
public REST API fallback for local verification. Zero third-party dependencies.
"""

from __future__ import annotations

import datetime as dt
import json
import math
import os
import urllib.error
import urllib.request
from xml.sax.saxutils import escape

FONT_SANS = "'Inter',-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,Helvetica,Arial,sans-serif"
FONT_MONO = "ui-monospace,SFMono-Regular,Consolas,'Liberation Mono',Menlo,monospace"

LANG_FALLBACK_COLORS = {
    "JavaScript": "#f1e05a",
    "TypeScript": "#3178c6",
    "Dart": "#00B4AB",
    "PHP": "#4F5D95",
    "Blade": "#f7523f",
    "CSS": "#563d7c",
    "HTML": "#e34c26",
    "Python": "#3572A5",
    "Go": "#00ADD8",
    "Rust": "#dea584",
    "Java": "#b07219",
}

GRAPHQL_QUERY = """
query($login: String!) {
  user(login: $login) {
    name
    login
    repositories(first: 100, ownerAffiliations: OWNER, isFork: false, privacy: PUBLIC) {
      totalCount
      nodes {
        stargazerCount
        languages(first: 10, orderBy: {field: SIZE, direction: DESC}) {
          edges {
            size
            node {
              name
              color
            }
          }
        }
      }
    }
    contributionsCollection {
      totalCommitContributions
      totalPullRequestContributions
      totalIssueContributions
      restrictedContributionsCount
      contributionCalendar {
        totalContributions
        weeks {
          contributionDays {
            date
            contributionCount
          }
        }
      }
    }
  }
}
"""


def _http_json(url: str, headers: dict[str, str], body: bytes | None = None) -> dict | list:
    req = urllib.request.Request(url, data=body, headers=headers)
    with urllib.request.urlopen(req, timeout=20) as resp:
        return json.loads(resp.read().decode("utf-8"))


def fetch_graphql(username: str, token: str) -> dict:
    payload = json.dumps({"query": GRAPHQL_QUERY, "variables": {"login": username}}).encode("utf-8")
    data = _http_json(
        "https://api.github.com/graphql",
        headers={
            "Authorization": f"bearer {token}",
            "Content-Type": "application/json",
            "User-Agent": "kyunn17-profile-stats",
        },
        body=payload,
    )
    if "errors" in data and not data.get("data"):
        raise RuntimeError(f"GraphQL error: {data['errors']}")

    user = data["data"]["user"]
    repos = user["repositories"]
    cc = user["contributionsCollection"]
    cal = cc["contributionCalendar"]

    stars = sum(r.get("stargazerCount", 0) for r in repos.get("nodes", []))
    lang_bytes: dict[str, int] = {}
    lang_colors: dict[str, str] = {}
    for repo in repos.get("nodes", []):
        for edge in repo.get("languages", {}).get("edges", []):
            name = edge["node"]["name"]
            color = edge["node"].get("color") or LANG_FALLBACK_COLORS.get(name, "#8fa6c4")
            lang_bytes[name] = lang_bytes.get(name, 0) + edge.get("size", 0)
            lang_colors[name] = color

    days = []
    for week in cal.get("weeks", []):
        for day in week.get("contributionDays", []):
            days.append((day["date"], int(day["contributionCount"])))
    days.sort(key=lambda x: x[0])

    return {
        "display_name": user.get("name") or user.get("login") or username,
        "stars": stars,
        "commits": int(cc.get("totalCommitContributions", 0)) + int(cc.get("restrictedContributionsCount", 0)),
        "prs": int(cc.get("totalPullRequestContributions", 0)),
        "issues": int(cc.get("totalIssueContributions", 0)),
        "repos": int(repos.get("totalCount", 0)),
        "total_contribs": int(cal.get("totalContributions", 0)),
        "languages": sorted(
            [(name, size, lang_colors[name]) for name, size in lang_bytes.items() if size > 0],
            key=lambda x: x[1],
            reverse=True,
        ),
        "days_30": days[-30:],
    }


def fetch_rest_fallback(username: str) -> dict:
    headers = {"User-Agent": "kyunn17-profile-stats", "Accept": "application/vnd.github+json"}
    repos = _http_json(
        f"https://api.github.com/users/{username}/repos?per_page=100&type=owner",
        headers=headers,
    )
    own_repos = [r for r in repos if not r.get("fork")]
    stars = sum(int(r.get("stargazers_count", 0)) for r in own_repos)
    lang_scores: dict[str, int] = {}
    for r in own_repos:
        lang = r.get("language")
        if lang:
            lang_scores[lang] = lang_scores.get(lang, 0) + max(int(r.get("size", 1)), 1)

    events = _http_json(
        f"https://api.github.com/users/{username}/events/public?per_page=100",
        headers=headers,
    )
    counts_by_date: dict[str, int] = {}
    for ev in events:
        d = ev.get("created_at", "")[:10]
        if d:
            counts_by_date[d] = counts_by_date.get(d, 0) + 1

    today = dt.date.today()
    days_30 = []
    for offset in range(29, -1, -1):
        day_str = (today - dt.timedelta(days=offset)).isoformat()
        days_30.append((day_str, counts_by_date.get(day_str, 0)))

    return {
        "display_name": username,
        "stars": stars,
        "commits": sum(c for _, c in days_30),
        "prs": sum(1 for ev in events if ev.get("type") == "PullRequestEvent"),
        "issues": sum(1 for ev in events if ev.get("type") == "IssuesEvent"),
        "repos": len(own_repos),
        "total_contribs": sum(c for _, c in days_30),
        "languages": sorted(
            [(n, s, LANG_FALLBACK_COLORS.get(n, "#8fa6c4")) for n, s in lang_scores.items()],
            key=lambda x: x[1],
            reverse=True,
        ),
        "days_30": days_30,
    }


def render_stats_svg(stats: dict) -> str:
    title = f"{stats['display_name']} · GitHub Stats"
    rows = [
        ("Total Stars Earned", str(stats["stars"]), "M8 .25a.75.75 0 01.673.418l1.882 3.815 4.21.612a.75.75 0 01.416 1.279l-3.046 2.97.719 4.192a.75.75 0 01-1.088.791L8 12.347l-3.766 1.98a.75.75 0 01-1.088-.79l.72-4.194L.818 6.374a.75.75 0 01.416-1.28l4.21-.611L7.327.668A.75.75 0 018 .25z"),
        ("Commits (Last Year)", str(stats["commits"]), "M8 1a7 7 0 100 14A7 7 0 008 1zm.75 3.5a.75.75 0 00-1.5 0v3.75c0 .414.336.75.75.75h2.5a.75.75 0 000-1.5H8.75V4.5z"),
        ("Pull Requests (1Y)", str(stats["prs"]), "M5 3.25a2.25 2.25 0 11-3 2.122v5.256a2.251 2.251 0 11-1.5 0V5.372A2.25 2.25 0 011.5 3.25z M11 2.5h-1V4h1a1 1 0 011 1v5.628a2.251 2.251 0 101.5 0V5A2.5 2.5 0 0011 2.5z"),
        ("Issues (1Y)", str(stats["issues"]), "M8 1.5a6.5 6.5 0 100 13 6.5 6.5 0 000-13zM0 8a8 8 0 1116 0A8 8 0 010 8zm9 3a1 1 0 11-2 0 1 1 0 012 0zm-.25-6.25a.75.75 0 00-1.5 0v3.5a.75.75 0 001.5 0v-3.5z"),
        ("Public Repositories", str(stats["repos"]), "M2 2.5A2.5 2.5 0 014.5 0h8.75a.75.75 0 01.75.75v12.5a.75.75 0 01-.75.75h-2.5a.75.75 0 110-1.5h1.75v-2h-8a1 1 0 00-.714 1.7.75.75 0 01-1.072 1.05A2.495 2.495 0 012 11.5v-9z"),
    ]

    row_svg = []
    for idx, (label, val, icon_d) in enumerate(rows):
        y = 64 + idx * 26
        row_svg.append(
            f'<g transform="translate(24 {y})">'
            f'<svg width="15" height="15" viewBox="0 0 16 16" y="-12"><path fill="#8FA6C4" d="{icon_d}"/></svg>'
            f'<text x="24" y="0" font-family="{FONT_SANS}" font-size="13.5" font-weight="600" fill="#CBD5E1">{escape(label)}</text>'
            f'<text x="276" y="0" text-anchor="end" font-family="{FONT_MONO}" font-size="13.5" font-weight="700" fill="#F7F6F2">{escape(val)}</text>'
            f"</g>"
        )

    total_c = stats["total_contribs"]
    radius = 42
    circ = 2 * math.pi * radius
    ratio = min(max(total_c / 365.0, 0.12), 0.96)
    dash = circ * ratio

    return f'''<svg xmlns="http://www.w3.org/2000/svg" width="470" height="195" viewBox="0 0 470 195" role="img" aria-label="{escape(title)}: {stats["stars"]} stars, {stats["commits"]} commits, {stats["prs"]} PRs, {stats["repos"]} repositories, {total_c} contributions">
  <title>{escape(title)}</title>
  <rect x="0.75" y="0.75" width="468.5" height="193.5" rx="11.25" fill="#0D1117" stroke="#263244" stroke-width="1.5"/>
  <text x="24" y="34" font-family="{FONT_SANS}" font-size="16" font-weight="700" fill="#F7F6F2">{escape(title)}</text>
  {"".join(row_svg)}
  <g transform="translate(388 106)">
    <circle cx="0" cy="0" r="{radius}" fill="none" stroke="#1E293B" stroke-width="6"/>
    <circle cx="0" cy="0" r="{radius}" fill="none" stroke="#687C99" stroke-width="6" stroke-linecap="round" stroke-dasharray="{dash:.1f} {circ:.1f}" transform="rotate(-90)"/>
    <circle cx="0" cy="-{radius}" r="3.5" fill="#34D399"/>
    <text x="0" y="3" text-anchor="middle" font-family="{FONT_MONO}" font-size="20" font-weight="800" fill="#F7F6F2">{total_c}</text>
    <text x="0" y="21" text-anchor="middle" font-family="{FONT_MONO}" font-size="10" font-weight="600" fill="#8FA6C4">1Y CONTRIBS</text>
  </g>
</svg>'''


def render_langs_svg(stats: dict) -> str:
    langs = stats["languages"][:6]
    total = sum(s for _, s, _ in langs) or 1

    bar_x = 24
    bar_w = 312
    bar_svg = []
    cur_x = 0.0
    for i, (_, size, color) in enumerate(langs):
        seg_w = (size / total) * bar_w
        if i == len(langs) - 1:
            seg_w = bar_w - cur_x
        bar_svg.append(f'<rect x="{bar_x + cur_x:.2f}" y="54" width="{max(seg_w, 1):.2f}" height="9" fill="{escape(color)}"/>')
        cur_x += seg_w

    legend_svg = []
    for idx, (name, size, color) in enumerate(langs):
        col = idx % 2
        row = idx // 2
        x = 24 + col * 164
        y = 94 + row * 32
        pct = (size / total) * 100.0
        legend_svg.append(
            f'<g transform="translate({x} {y})">'
            f'<circle cx="5" cy="-4.5" r="4.5" fill="{escape(color)}"/>'
            f'<text x="16" y="0" font-family="{FONT_SANS}" font-size="12.5" font-weight="600" fill="#CBD5E1">{escape(name)}</text>'
            f'<text x="148" y="0" text-anchor="end" font-family="{FONT_MONO}" font-size="11.5" fill="#94A3B8">{pct:.1f}%</text>'
            f"</g>"
        )

    summary = ", ".join(f"{n} {(s / total) * 100:.1f}%" for n, s, _ in langs)
    return f'''<svg xmlns="http://www.w3.org/2000/svg" width="360" height="195" viewBox="0 0 360 195" role="img" aria-label="Most Used Languages: {escape(summary)}">
  <title>Most Used Languages</title>
  <defs>
    <clipPath id="barClip"><rect x="{bar_x}" y="54" width="{bar_w}" height="9" rx="4.5"/></clipPath>
  </defs>
  <rect x="0.75" y="0.75" width="358.5" height="193.5" rx="11.25" fill="#0D1117" stroke="#263244" stroke-width="1.5"/>
  <text x="24" y="34" font-family="{FONT_SANS}" font-size="16" font-weight="700" fill="#F7F6F2">Most Used Languages</text>
  <rect x="{bar_x}" y="54" width="{bar_w}" height="9" rx="4.5" fill="#1E293B"/>
  <g clip-path="url(#barClip)">{"".join(bar_svg)}</g>
  {"".join(legend_svg)}
</svg>'''


def render_activity_svg(stats: dict) -> str:
    days = stats["days_30"]
    if not days:
        today = dt.date.today()
        days = [((today - dt.timedelta(days=i)).isoformat(), 0) for i in range(29, -1, -1)]

    total_30 = sum(c for _, c in days)
    max_raw = max((c for _, c in days), default=0)
    y_max = max(4, int(math.ceil(max_raw / 4.0) * 4))

    plot_x, plot_y = 54, 58
    plot_w, plot_h = 768, 164
    n = len(days)

    grid_svg = []
    for step in range(5):
        val = int(round(y_max * (step / 4.0)))
        gy = plot_y + plot_h - (step / 4.0) * plot_h
        grid_svg.append(
            f'<line x1="{plot_x}" y1="{gy:.1f}" x2="{plot_x + plot_w}" y2="{gy:.1f}" stroke="#1E293B" stroke-width="1" stroke-dasharray="3 4"/>'
            f'<text x="{plot_x - 10}" y="{gy + 4:.1f}" text-anchor="end" font-family="{FONT_MONO}" font-size="11" fill="#94A3B8">{val}</text>'
        )

    pts = []
    for idx, (_, count) in enumerate(days):
        px = plot_x + (idx / max(n - 1, 1)) * plot_w
        py = plot_y + plot_h - (count / y_max) * plot_h
        pts.append((px, py, count))

    line_pts = " ".join(f"{x:.1f},{y:.1f}" for x, y, _ in pts)
    area_pts = f"{pts[0][0]:.1f},{plot_y + plot_h:.1f} {line_pts} {pts[-1][0]:.1f},{plot_y + plot_h:.1f}"

    dots_svg = []
    labels_svg = []
    for idx, ((date_str, count), (px, py, _)) in enumerate(zip(days, pts)):
        r = "3.4" if count > 0 else "2.2"
        fill = "#34D399" if count > 0 else "#475569"
        dots_svg.append(f'<circle cx="{px:.1f}" cy="{py:.1f}" r="{r}" fill="{fill}" stroke="#0D1117" stroke-width="1.2"/>')
        if idx % 5 == 0 or idx == n - 1:
            if idx != n - 1 and (n - 1 - idx) < 3:
                continue
            labels_svg.append(
                f'<text x="{px:.1f}" y="{plot_y + plot_h + 22}" text-anchor="middle" font-family="{FONT_MONO}" font-size="11" fill="#94A3B8">{escape(date_str[5:])}</text>'
            )

    return f'''<svg xmlns="http://www.w3.org/2000/svg" width="850" height="270" viewBox="0 0 850 270" role="img" aria-label="Contribution Activity over the last 30 days: {total_30} total contributions">
  <title>Contribution Activity (Last 30 Days)</title>
  <defs>
    <linearGradient id="areaGrad" x1="0" y1="0" x2="0" y2="1">
      <stop offset="0%" stop-color="#687C99" stop-opacity="0.34"/>
      <stop offset="100%" stop-color="#687C99" stop-opacity="0.02"/>
    </linearGradient>
  </defs>
  <rect x="0.75" y="0.75" width="848.5" height="268.5" rx="11.25" fill="#0D1117" stroke="#263244" stroke-width="1.5"/>
  <text x="24" y="34" font-family="{FONT_SANS}" font-size="16" font-weight="700" fill="#F7F6F2">Contribution Activity <tspan font-size="13" font-weight="500" fill="#94A3B8">(Last 30 Days)</tspan></text>
  <circle cx="718" cy="29" r="4" fill="#34D399"/>
  <text x="728" y="33" font-family="{FONT_MONO}" font-size="12" font-weight="700" fill="#CBD5E1">{total_30} CONTRIBS</text>
  {"".join(grid_svg)}
  <polygon points="{area_pts}" fill="url(#areaGrad)"/>
  <polyline points="{line_pts}" fill="none" stroke="#8FA6C4" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"/>
  {"".join(dots_svg)}
  {"".join(labels_svg)}
</svg>'''


def main() -> None:
    username = os.environ.get("GITHUB_USERNAME", "Kyunn17")
    token = os.environ.get("GITHUB_TOKEN", "").strip()
    out_dir = os.environ.get("OUT_DIR", "dist")
    os.makedirs(out_dir, exist_ok=True)

    if token:
        stats = fetch_graphql(username, token)
    else:
        stats = fetch_rest_fallback(username)

    outputs = {
        "github-stats.svg": render_stats_svg(stats),
        "top-langs.svg": render_langs_svg(stats),
        "activity-graph.svg": render_activity_svg(stats),
    }
    for fname, content in outputs.items():
        path = os.path.join(out_dir, fname)
        with open(path, "w", encoding="utf-8") as f:
            f.write(content)
        print(f"Generated {path} ({len(content)} B)")


if __name__ == "__main__":
    main()

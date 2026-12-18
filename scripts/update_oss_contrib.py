#!/usr/bin/env python3
"""Generate dark/light open-source contribution SVG cards and update README markers."""

from __future__ import annotations

import base64
import html
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
README_PATH = ROOT / "README.md"
IMAGES_DIR = ROOT / "images"
GRAPHQL_URL = "https://api.github.com/graphql"

USERNAME = os.environ.get("GITHUB_USERNAME", "yichen11818")
MAX_FEATURED_MERGED = 2
MAX_MERGED_TILES = 12
MAX_OPEN_TILES = 12
MAX_QUICK_LINKS = 10

# Verified benchmark / scope highlights shown on featured merged cards when present.
MERGED_HIGHLIGHTS: dict[str, str] = {
    "aaif-goose/goose": "5.5x RegexSet prefilter",
    "cheaper-inference/OmniRoute": "CVE-2026-143945 Node 26",
    "GoogleCloudPlatform/microservices-demo": "CVE-2026-143945 Node 26",
    "HKUDS/LightRAG": "674.5x chunker · CLI fix",
    "opensandbox-group/OpenSandbox": "1,060x egress · retry fix",
    "util-linux/util-linux": "542.2x lsns index",
    "uutils/coreutils": "104.4x du -H",
    "canonical/cloud-init": "610.2x safeyaml",
    "bytedance/deer-flow": "87.7x MMR · 167x mem",
    "AstrBotDevs/AstrBot": "30x handler index",
    "okxlin/appstore": "TSBot 1.3.0",
    "Anuken/Arc": "Win32 SDL HiDPI",
    "zhzLuke96/douyin-dl-user-js": "batch download",
    "EchoSixHIYA/WebSpeak-client-for-TeamSpeak": "TS plugin · UI",
    "swiftly-solution/swiftlys2": "2x perf PRs",
}

FONT_MONO = (
    "'JetBrains Mono', 'Cascadia Code', ui-monospace, "
    "SFMono-Regular, Menlo, Consolas, monospace"
)
FONT_SANS = "-apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif"

THEMES: dict[str, dict[str, str]] = {
    "dark": {
        "win_bg1": "#1a1b26",
        "win_bg2": "#131520",
        "win_bar": "#1f2335",
        "win_stroke": "#292e42",
        "tile_bg": "#161824",
        "tile_bg_hi": "#1b1d2e",
        "tile_stroke": "#292f47",
        "text": "#c0caf5",
        "text_strong": "#e6edf3",
        "muted": "#7982a9",
        "purple": "#bb9af7",
        "purple_bg": "#271d3d",
        "purple_stroke": "#6e40c9",
        "green": "#73daca",
        "green_bg": "#132a24",
        "green_stroke": "#238636",
        "gold": "#e0af68",
        "tag_text": "#7dcfff",
        "avatar_ring": "#3b4261",
    },
    "light": {
        "win_bg1": "#ffffff",
        "win_bg2": "#f8fafc",
        "win_bar": "#f1f4f8",
        "win_stroke": "#d0d7de",
        "tile_bg": "#ffffff",
        "tile_bg_hi": "#faf7ff",
        "tile_stroke": "#d8dee4",
        "text": "#24292f",
        "text_strong": "#1f2328",
        "muted": "#57606a",
        "purple": "#8250df",
        "purple_bg": "#fbefff",
        "purple_stroke": "#c297ff",
        "green": "#1a7f37",
        "green_bg": "#dafbe1",
        "green_stroke": "#4ac26b",
        "gold": "#9a6700",
        "tag_text": "#0969da",
        "avatar_ring": "#d0d7de",
    },
}

SEARCH_QUERY = """
query($q: String!, $cursor: String) {
  search(query: $q, type: ISSUE, first: 100, after: $cursor) {
    pageInfo {
      hasNextPage
      endCursor
    }
    nodes {
      ... on PullRequest {
        number
        title
        url
        createdAt
        mergedAt
        repository {
          nameWithOwner
          stargazerCount
          isPrivate
          owner {
            login
            avatarUrl(size: 64)
          }
          primaryLanguage {
            name
            color
          }
        }
      }
    }
  }
}
"""


def esc(text: Any) -> str:
    return html.escape(str(text), quote=True)


def trunc(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1].rstrip("-_") + "…"


def fmt_stars(count: int) -> str:
    if count >= 1_000_000:
        return f"{count / 1_000_000:.1f}M"
    if count >= 1_000:
        return f"{count / 1_000:.1f}k"
    return str(count)


def is_awesome_list(repo_full: str) -> bool:
    name = repo_full.split("/", 1)[1].lower()
    return (
        name == "awesome"
        or name.startswith("awesome-")
        or name.endswith("-awesome")
        or "-awesome-" in name
    )


def graphql_request(token: str, query: str, variables: dict[str, Any]) -> dict[str, Any]:
    payload = json.dumps({"query": query, "variables": variables}).encode("utf-8")
    req = urllib.request.Request(
        GRAPHQL_URL,
        data=payload,
        headers={
            "Authorization": f"bearer {token}",
            "Content-Type": "application/json",
            "User-Agent": f"{USERNAME}-profile-oss-card",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        body = json.loads(resp.read().decode("utf-8"))
    if body.get("errors"):
        raise RuntimeError(f"GraphQL errors: {body['errors']}")
    return body["data"]


def fetch_prs(token: str, search_str: str, max_pages: int = 3) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    cursor: str | None = None
    for _ in range(max_pages):
        data = graphql_request(token, SEARCH_QUERY, {"q": search_str, "cursor": cursor})
        search = data["search"]
        for node in search.get("nodes") or []:
            if node and node.get("repository") and not node["repository"].get("isPrivate"):
                items.append(node)
        page_info = search.get("pageInfo") or {}
        if not page_info.get("hasNextPage"):
            break
        cursor = page_info.get("endCursor")
    return items


def group_by_repo(prs: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], int]:
    groups: dict[str, dict[str, Any]] = {}
    filtered = 0
    for pr in prs:
        repo = pr["repository"]
        full = repo["nameWithOwner"]
        if is_awesome_list(full):
            filtered += 1
            continue
        if full not in groups:
            pl = repo.get("primaryLanguage") or {}
            groups[full] = {
                "full": full,
                "owner": repo["owner"]["login"],
                "avatar_url": repo["owner"].get("avatarUrl") or "",
                "name": full.split("/", 1)[1],
                "stars": int(repo.get("stargazerCount") or 0),
                "lang": pl.get("name") or "",
                "lang_color": pl.get("color") or "#8b949e",
                "prs": [],
            }
        groups[full]["prs"].append(pr)

    for g in groups.values():
        g["prs"].sort(key=lambda x: x["number"], reverse=True)

    ordered = sorted(
        groups.values(),
        key=lambda g: (-g["stars"], -len(g["prs"]), g["full"].lower()),
    )
    return ordered, filtered


def download_avatars(repos: list[dict[str, Any]]) -> dict[str, str]:
    urls: dict[str, str] = {}
    for g in repos:
        if g["owner"] not in urls and g["avatar_url"]:
            urls[g["owner"]] = g["avatar_url"]

    def _fetch(item: tuple[str, str]) -> tuple[str, str]:
        login, url = item
        for attempt in range(3):
            try:
                req = urllib.request.Request(url, headers={"User-Agent": f"{USERNAME}-profile-oss-card"})
                with urllib.request.urlopen(req, timeout=15) as resp:
                    raw = resp.read()
                    ctype = resp.headers.get("Content-Type", "image/png").split(";")[0].strip()
                    if not ctype.startswith("image/"):
                        return login, ""
                    b64 = base64.b64encode(raw).decode("ascii")
                    return login, f"data:{ctype};base64,{b64}"
            except (urllib.error.URLError, TimeoutError, OSError):
                if attempt < 2:
                    time.sleep(0.3 * (attempt + 1))
        return login, ""

    result: dict[str, str] = {}
    with ThreadPoolExecutor(max_workers=8) as pool:
        for login, uri in pool.map(_fetch, sorted(urls.items())):
            result[login] = uri
    return result


def avatar_circle(
    uid: str,
    login: str,
    avatars: dict[str, str],
    cx: float,
    cy: float,
    radius: float,
    ring_color: str,
    fallback_bg: str,
    fallback_fg: str,
) -> tuple[str, str]:
    uri = avatars.get(login) or ""
    clip = f'<clipPath id="clip-{uid}"><circle cx="{cx:.1f}" cy="{cy:.1f}" r="{radius:.1f}"/></clipPath>'
    if uri:
        body = (
            f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="{radius + 0.8:.1f}" '
            f'fill="{fallback_bg}" stroke="{ring_color}" stroke-width="1"/>'
            f'<image href="{uri}" x="{cx - radius:.1f}" y="{cy - radius:.1f}" '
            f'width="{radius * 2:.1f}" height="{radius * 2:.1f}" '
            f'clip-path="url(#clip-{uid})" preserveAspectRatio="xMidYMid slice"/>'
        )
    else:
        initial = esc(login[:1].upper() or "?")
        body = (
            f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="{radius:.1f}" '
            f'fill="{fallback_bg}" stroke="{ring_color}" stroke-width="1"/>'
            f'<text x="{cx:.1f}" y="{cy + 3.2:.1f}" text-anchor="middle" '
            f'font-family="{FONT_SANS}" font-size="{radius * 0.95:.0f}" '
            f'font-weight="700" fill="{fallback_fg}">{initial}</text>'
        )
    return clip, body


def _tile_name(g: dict[str, Any], star_text: str) -> str:
    max_chars = 15 if len(star_text) >= 5 else 17
    if len(g["full"]) <= max_chars:
        return g["full"]
    return trunc(g["name"], max_chars)


def _render_compact_grid(
    mode: str,
    prefix: str,
    repos: list[dict[str, Any]],
    avatars: dict[str, str],
    t: dict[str, str],
    pad: int,
    width: int,
    y_start: int,
    row_h: int,
    row_gap: int,
    merged_style: bool,
) -> tuple[list[str], list[str]]:
    defs: list[str] = []
    parts: list[str] = []
    pw = (width - pad * 2 - 3 * 8) / 4
    tile_fill = t["tile_bg_hi"] if merged_style else t["tile_bg"]
    tile_stroke = t["purple_stroke"] if merged_style else t["tile_stroke"]
    stroke_attr = ' stroke-opacity="0.45"' if merged_style else ""
    ring_color = t["purple_stroke"] if merged_style else t["avatar_ring"]
    fb_bg = t["purple_bg"] if merged_style else t["green_bg"]
    fb_fg = t["purple"] if merged_style else t["green"]
    sub_color = t["purple"] if merged_style else t["muted"]

    for idx, g in enumerate(repos):
        ri, ci = divmod(idx, 4)
        px = pad + ci * (pw + 8)
        py = y_start + ri * (row_h + row_gap)
        clip, body = avatar_circle(
            f"{prefix}-{mode}-{idx}",
            g["owner"],
            avatars,
            px + 15,
            py + 15.5,
            8.8,
            ring_color,
            fb_bg,
            fb_fg,
        )
        defs.append(clip)
        star_text = f"★{fmt_stars(g['stars'])}"
        name_text = _tile_name(g, star_text)
        cnt = f" ×{len(g['prs'])}" if len(g["prs"]) > 1 else ""
        sub = f"{g['lang'] or 'Code'}{cnt}"
        parts.append(
            f'<rect x="{px:.1f}" y="{py:.1f}" width="{pw:.1f}" height="{row_h}" rx="6" '
            f'fill="{tile_fill}" stroke="{tile_stroke}"{stroke_attr}/>'
            f"{body}"
            f'<text x="{px + 29:.1f}" y="{py + 13.8:.1f}" font-family="{FONT_MONO}" '
            f'font-size="9.4" font-weight="600" fill="{t["text_strong"]}">{esc(name_text)}</text>'
            f'<text x="{px + 29:.1f}" y="{py + 24.8:.1f}" font-family="{FONT_MONO}" '
            f'font-size="8.1" fill="{sub_color}">{esc(trunc(sub, 16))}</text>'
            f'<text x="{px + pw - 8:.1f}" y="{py + 19.0:.1f}" text-anchor="end" '
            f'font-family="{FONT_MONO}" font-size="8.6" font-weight="600" fill="{t["gold"]}">{esc(star_text)}</text>'
        )
    return defs, parts


def build_compact_svg(
    mode: str,
    merged_repos: list[dict[str, Any]],
    open_repos: list[dict[str, Any]],
    avatars: dict[str, str],
    stats: dict[str, int],
) -> str:
    t = THEMES[mode]
    width = 832
    pad = 20

    merged_prs = stats["merged_prs"]
    open_prs = stats["open_prs"]
    merged_stars = stats["merged_stars"]
    unique_stars = stats["unique_stars"]
    filtered_awesome = stats["filtered_awesome"]

    featured_merged = merged_repos[:MAX_FEATURED_MERGED]
    shown_merged_grid = merged_repos[MAX_FEATURED_MERGED : MAX_FEATURED_MERGED + MAX_MERGED_TILES]
    shown_open = open_repos[:MAX_OPEN_TILES]

    merged_grid_rows = (len(shown_merged_grid) + 3) // 4 if shown_merged_grid else 0
    open_rows = (len(shown_open) + 3) // 4 if shown_open else 0

    row_h = 31
    row_gap = 7
    y_m_hdr = 48
    y_m_card = y_m_hdr + 8
    y_cursor = y_m_card + (48 if featured_merged else 0)

    y_m_grid = y_cursor + 8
    if merged_grid_rows > 0:
        y_cursor = y_m_grid + merged_grid_rows * row_h + (merged_grid_rows - 1) * row_gap

    y_o_hdr = y_cursor + 22
    y_o_grid = y_o_hdr + 9
    if open_rows > 0:
        height = y_o_grid + open_rows * row_h + (open_rows - 1) * row_gap + 26
    else:
        height = y_cursor + 28

    defs = [
        f'<linearGradient id="cbg-{mode}" x1="0" y1="0" x2="0" y2="1">'
        f'<stop offset="0%" stop-color="{t["win_bg1"]}"/>'
        f'<stop offset="100%" stop-color="{t["win_bg2"]}"/>'
        f"</linearGradient>"
    ]
    parts: list[str] = []

    # Dynamic header summary pills
    o_pill_txt = f"{open_prs} OPEN · {fmt_stars(unique_stars)}★ eco"
    m_pill_txt = f"{merged_prs} MERGED · {fmt_stars(merged_stars)}★"
    o_pill_w = max(118, int(len(o_pill_txt) * 5.75 + 22))
    m_pill_w = max(112, int(len(m_pill_txt) * 5.75 + 22))
    o_pill_x = width - pad - o_pill_w
    m_pill_x = o_pill_x - 8 - m_pill_w if open_prs > 0 else width - pad - m_pill_w

    parts.append(
        f'<rect x="{m_pill_x}" y="8.5" width="{m_pill_w}" height="17" rx="8.5" '
        f'fill="{t["purple_bg"]}" stroke="{t["purple_stroke"]}" stroke-width="0.7"/>'
        f'<text x="{m_pill_x + m_pill_w / 2:.1f}" y="20.2" text-anchor="middle" '
        f'font-family="{FONT_MONO}" font-size="9" font-weight="600" fill="{t["purple"]}">{esc(m_pill_txt)}</text>'
    )
    if open_prs > 0:
        parts.append(
            f'<rect x="{o_pill_x}" y="8.5" width="{o_pill_w}" height="17" rx="8.5" '
            f'fill="{t["green_bg"]}" stroke="{t["green_stroke"]}" stroke-width="0.7"/>'
            f'<text x="{o_pill_x + o_pill_w / 2:.1f}" y="20.2" text-anchor="middle" '
            f'font-family="{FONT_MONO}" font-size="9" font-weight="600" fill="{t["green"]}">{esc(o_pill_txt)}</text>'
        )

    # Section 1: MERGED (2 flagship cards aligned to 4-col grid + compact 4-col grid for remaining merged repos)
    parts.append(
        f'<text x="{pad}" y="{y_m_hdr}" font-family="{FONT_MONO}" font-size="9.5" '
        f'font-weight="700" fill="{t["purple"]}">● MERGED ({merged_prs} PRs / {len(merged_repos)} repos)</text>'
    )

    if len(featured_merged) == 2:
        bw = (width - pad * 2 - 8) / 2
    else:
        bw = float(width - pad * 2)

    for i, g in enumerate(featured_merged):
        bx = pad + i * (bw + 8)
        clip, body = avatar_circle(
            f"cm-{mode}-{i}",
            g["owner"],
            avatars,
            bx + 22,
            y_m_card + 24,
            13,
            t["purple_stroke"],
            t["purple_bg"],
            t["purple"],
        )
        defs.append(clip)
        display_name = g["full"] if len(g["full"]) <= 30 else g["name"]
        if len(g["prs"]) <= 3:
            pr_s = " ".join(f"#{p['number']}" for p in g["prs"])
        else:
            pr_s = f"{len(g['prs'])} PRs"
        hl = MERGED_HIGHLIGHTS.get(g["full"]) or g["lang"]
        parts.append(
            f'<rect x="{bx:.1f}" y="{y_m_card}" width="{bw:.1f}" height="48" rx="7" '
            f'fill="{t["tile_bg_hi"]}" stroke="{t["purple_stroke"]}" stroke-opacity="0.65"/>'
            f"{body}"
            f'<text x="{bx + 42:.1f}" y="{y_m_card + 19}" font-family="{FONT_MONO}" '
            f'font-size="10.8" font-weight="700" fill="{t["text_strong"]}">{esc(trunc(display_name, 30))}</text>'
            f'<text x="{bx + bw - 12:.1f}" y="{y_m_card + 19}" text-anchor="end" '
            f'font-family="{FONT_MONO}" font-size="9.8" font-weight="600" fill="{t["gold"]}">★{fmt_stars(g["stars"])}</text>'
            f'<text x="{bx + 42:.1f}" y="{y_m_card + 36}" font-family="{FONT_MONO}" '
            f'font-size="8.9" fill="{t["purple"]}">{esc(pr_s)}</text>'
            f'<text x="{bx + bw - 12:.1f}" y="{y_m_card + 36}" text-anchor="end" '
            f'font-family="{FONT_MONO}" font-size="8.8" fill="{t["tag_text"]}">{esc(trunc(hl, 34))}</text>'
        )

    if shown_merged_grid:
        m_defs, m_parts = _render_compact_grid(
            mode,
            "cmg",
            shown_merged_grid,
            avatars,
            t,
            pad,
            width,
            y_m_grid,
            row_h,
            row_gap,
            merged_style=True,
        )
        defs.extend(m_defs)
        parts.extend(m_parts)

    # Section 2: IN REVIEW (4-col compact grid)
    if shown_open:
        parts.append(
            f'<text x="{pad}" y="{y_o_hdr}" font-family="{FONT_MONO}" font-size="9.5" '
            f'font-weight="700" fill="{t["green"]}">○ IN REVIEW ({open_prs} open code PRs / {len(open_repos)} repos)</text>'
        )
        o_defs, o_parts = _render_compact_grid(
            mode,
            "co",
            shown_open,
            avatars,
            t,
            pad,
            width,
            y_o_grid,
            row_h,
            row_gap,
            merged_style=False,
        )
        defs.extend(o_defs)
        parts.extend(o_parts)

    footer_notes = ["auto-updated via GitHub Actions"]
    max_merged_shown = MAX_FEATURED_MERGED + MAX_MERGED_TILES
    if len(merged_repos) > max_merged_shown:
        footer_notes.append(f"top {max_merged_shown} of {len(merged_repos)} merged repos")
    if len(open_repos) > MAX_OPEN_TILES:
        footer_notes.append(f"top {MAX_OPEN_TILES} of {len(open_repos)} active repos")
    if filtered_awesome > 0:
        footer_notes.append(f"excludes {filtered_awesome} awesome-list PRs")
    parts.append(
        f'<text x="{pad}" y="{height - 10}" font-family="{FONT_MONO}" '
        f'font-size="8.4" fill="{t["muted"]}">{esc(" · ".join(footer_notes))}</text>'
    )

    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
        f'viewBox="0 0 {width} {height}">\n'
        f"  <defs>{''.join(defs)}</defs>\n"
        f'  <rect x="0.5" y="0.5" width="{width - 1}" height="{height - 1}" rx="10" '
        f'fill="url(#cbg-{mode})" stroke="{t["win_stroke"]}"/>\n'
        f'  <path d="M1 10 Q1 1 10 1 L{width - 10} 1 Q{width - 1} 1 {width - 1} 10 '
        f'L{width - 1} 33 L1 33 Z" fill="{t["win_bar"]}"/>\n'
        f'  <line x1="1" y1="33" x2="{width - 1}" y2="33" stroke="{t["win_stroke"]}"/>\n'
        f'  <circle cx="18" cy="17" r="4.5" fill="#ff5f56"/>\n'
        f'  <circle cx="32" cy="17" r="4.5" fill="#ffbd2e"/>\n'
        f'  <circle cx="46" cy="17" r="4.5" fill="#27c93f"/>\n'
        f'  <text x="64" y="20.5" font-family="{FONT_MONO}" font-size="10.8" '
        f'fill="{t["text"]}">$ gh oss-contrib --compact</text>\n'
        f"  {''.join(parts)}\n"
        f"</svg>\n"
    )

def build_quick_links(
    merged_repos: list[dict[str, Any]],
    open_repos: list[dict[str, Any]],
) -> str:
    picked: list[dict[str, Any]] = []
    seen: set[str] = set()
    # Prioritize top merged repos first, then top open repos by stars
    for g in merged_repos[:3] + open_repos:
        if g["full"] in seen:
            continue
        seen.add(g["full"])
        picked.append(g)
        if len(picked) >= MAX_QUICK_LINKS:
            break

    anchors = []
    for g in picked:
        label = g["full"] if g["name"] == "coreutils" else g["name"]
        href = f"https://github.com/{g['full']}/pulls?q=is%3Apr+author%3A{USERNAME}"
        anchors.append(f'<a href="{esc(href)}">{esc(label)}</a>')
    return (
        '<p align="center">\n'
        "  <strong>Quick PR Links:</strong>\n"
        + " ·\n".join(f"  {a}" for a in anchors)
        + "\n</p>"
    )


def _md_cell(text: str) -> str:
    return text.replace("|", "\\|").replace("\r", " ").replace("\n", " ").strip()


def build_details_block(
    merged_repos: list[dict[str, Any]],
    open_repos: list[dict[str, Any]],
    stats: dict[str, int],
) -> str:
    lines = [
        "<details>",
        f"  <summary><code>$ gh pr list --author {USERNAME} ({stats['merged_prs']} merged, {stats['open_prs']} open)</code></summary>",
        "",
        "#### Merged PRs",
        "",
        "| Repository | Stars | PRs | Language |",
        "| --- | ---: | --- | --- |",
    ]
    for g in merged_repos:
        pr_links = " ".join(
            f"[#{p['number']}]({p['url']})" for p in g["prs"]
        )
        lines.append(
            f"| [{_md_cell(g['full'])}](https://github.com/{g['full']}) "
            f"| ★ {fmt_stars(g['stars'])} | {pr_links} | {_md_cell(g['lang'] or '-')} |"
        )
    if open_repos:
        lines.extend(
            [
                "",
                "#### In Review PRs",
                "",
                "| Repository | Stars | PRs | Language |",
                "| --- | ---: | --- | --- |",
            ]
        )
        for g in open_repos:
            pr_links = " ".join(
                f"[#{p['number']}]({p['url']})" for p in g["prs"]
            )
            lines.append(
                f"| [{_md_cell(g['full'])}](https://github.com/{g['full']}) "
                f"| ★ {fmt_stars(g['stars'])} | {pr_links} | {_md_cell(g['lang'] or '-')} |"
            )
    lines.extend(["", "</details>"])
    return "\n".join(lines)


def replace_marker(content: str, tag: str, replacement: str) -> str:
    start = f"<!-- {tag}:START -->"
    end = f"<!-- {tag}:END -->"
    pattern = re.compile(
        re.escape(start) + r".*?" + re.escape(end),
        re.DOTALL,
    )
    if not pattern.search(content):
        raise ValueError(f"Missing README marker pair: {start} .. {end}")
    return pattern.sub(f"{start}\n{replacement}\n{end}", content, count=1)


def main() -> int:
    token = os.environ.get("GITHUB_TOKEN", "").strip()
    if not token:
        print("GITHUB_TOKEN is required", file=sys.stderr)
        return 1

    merged_raw = fetch_prs(
        token, f"author:{USERNAME} is:pr is:merged -user:{USERNAME} is:public sort:updated-desc"
    )
    open_raw = fetch_prs(
        token, f"author:{USERNAME} is:pr is:open -user:{USERNAME} is:public sort:updated-desc"
    )

    merged_repos, filt_m = group_by_repo(merged_raw)
    open_repos, filt_o = group_by_repo(open_raw)

    unique_map: dict[str, int] = {}
    for g in merged_repos + open_repos:
        unique_map[g["full"]] = g["stars"]

    stats = {
        "merged_prs": sum(len(g["prs"]) for g in merged_repos),
        "open_prs": sum(len(g["prs"]) for g in open_repos),
        "merged_stars": sum(g["stars"] for g in merged_repos),
        "unique_repos": len(unique_map),
        "unique_stars": sum(unique_map.values()),
        "filtered_awesome": filt_m + filt_o,
    }

    avatars = download_avatars(merged_repos[: MAX_FEATURED_MERGED + MAX_MERGED_TILES] + open_repos[:MAX_OPEN_TILES])

    IMAGES_DIR.mkdir(parents=True, exist_ok=True)
    for mode in ("dark", "light"):
        svg = build_compact_svg(mode, merged_repos, open_repos, avatars, stats)
        (IMAGES_DIR / f"oss-{mode}.svg").write_text(svg, encoding="utf-8", newline="\n")

    readme = README_PATH.read_text(encoding="utf-8")
    readme = re.sub(
        r"(OSS PRs\s+)[^\n]+",
        rf"\g<1>{stats['merged_prs']} merged · {stats['open_prs']} in review",
        readme,
        count=1,
    )
    readme = replace_marker(readme, "OSS-LINKS", build_quick_links(merged_repos, open_repos))
    readme = replace_marker(readme, "OSS-DETAILS", build_details_block(merged_repos, open_repos, stats))
    README_PATH.write_text(readme, encoding="utf-8", newline="\n")

    print(
        f"Updated oss-{{dark,light}}.svg & README.md | "
        f"merged={stats['merged_prs']} ({len(merged_repos)} repos, {stats['merged_stars']}★) | "
        f"open={stats['open_prs']} ({len(open_repos)} repos, filtered {stats['filtered_awesome']} awesome) | "
        f"unique={stats['unique_repos']} repos ({stats['unique_stars']}★)"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

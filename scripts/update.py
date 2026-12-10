#!/usr/bin/env python3
"""Refresh my profile README from my feeds.

Reads my feeds and rewrites the marked sections of README.md:

    SHIPPED  the scoreboard: talks, videos, and posts in the last 12 months
    STARS    the star map: one dot for every star on my repos
    POSTS    blog posts from duanlightfoot.com
    VIDEOS   long-form videos from YouTube (Shorts are skipped)
    TALKS    events from duanlightfoot.com

It also redraws assets/shipped.svg and assets/stars.svg, and writes the
newest post and video titles into assets/hero.svg.

Standard library only. Run it from anywhere:

    python3 scripts/update.py
"""

import functools
import hashlib
import html
import json
import math
import os
import re
import sys
import time
import urllib.request
import xml.etree.ElementTree as ET
from datetime import date, datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
README = ROOT / "README.md"
HERO = ROOT / "assets" / "hero.svg"
SHIPPED = ROOT / "assets" / "shipped.svg"
STARS = ROOT / "assets" / "stars.svg"

SITE = "https://www.duanlightfoot.com"
POSTS_FEED = f"{SITE}/posts/index.xml"
TALKS_FEED = f"{SITE}/events/index.xml"
VIDEOS_PAGE = f"{SITE}/videos/"
VIDEOS_FEED = "https://www.youtube.com/feeds/videos.xml?channel_id=UCeXMAP0cZ-VZ0VHX9ZV2Abw"
GITHUB_API = "https://api.github.com"
GITHUB_USER = "labeveryday"

ATOM = {"atom": "http://www.w3.org/2005/Atom", "yt": "http://www.youtube.com/xml/schemas/2015"}
RSS_BODY = "{http://purl.org/rss/1.0/modules/content/}encoded"

HERO_CHAR_WIDTH = 9   # px per character of mono text in hero.svg
HERO_MAX_CHARS = 60   # a result line holds this many before it hits the "live" tag

FONT = 'Montserrat, Inter, ui-sans-serif, system-ui, -apple-system, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif'
MONO = '"Fira Code", "JetBrains Mono", ui-monospace, SFMono-Regular, Menlo, Consolas, "Liberation Mono", monospace'


# ---------------------------------------------------------------- sources

def download(url):
    """Fetch a URL. Three tries, because feeds hiccup."""
    headers = {"User-Agent": "profile-readme-updater"}
    token = os.environ.get("GITHUB_TOKEN")
    if token and url.startswith(GITHUB_API):
        headers["Authorization"] = f"Bearer {token}"  # the Action sets this. It raises the rate limit.
    request = urllib.request.Request(url, headers=headers)
    for attempt in range(3):
        try:
            with urllib.request.urlopen(request, timeout=20) as response:
                return response.read()
        except Exception:
            if attempt == 2:
                raise
            time.sleep(5)


@functools.cache
def rss_items(url):
    return [
        {
            "title": item.findtext("title").strip(),
            "url": item.findtext("link").strip(),
            "date": parsedate_to_datetime(item.findtext("pubDate")).date(),
            "body": item.findtext(RSS_BODY) or "",
        }
        for item in ET.fromstring(download(url)).iter("item")
    ]


@functools.cache
def youtube_videos():
    """The newest long-form videos. YouTube's feed holds 15 entries, Shorts included."""
    videos = []
    for entry in ET.fromstring(download(VIDEOS_FEED)).iterfind("atom:entry", ATOM):
        link = entry.find("atom:link", ATOM).get("href")
        if "/shorts/" in link:
            continue
        videos.append(
            {
                "title": entry.findtext("atom:title", namespaces=ATOM).strip(),
                "url": link,
                "date": datetime.fromisoformat(entry.findtext("atom:published", namespaces=ATOM)).date(),
                "id": entry.findtext("yt:videoId", namespaces=ATOM),
            }
        )
    return videos


@functools.cache
def video_dates():
    """Publish date of every long-form video, keyed by video id.

    The YouTube feed is too short to count a year. My site's videos page loads
    its full list from a JSON file, so read that and add anything newer from the feed.
    """
    page = download(VIDEOS_PAGE).decode("utf-8")
    library = re.search(r'data-src="?(/videos/library\.[0-9a-f]+\.json)', page)[1]
    dates = {video["i"]: date.fromisoformat(video["d"]) for video in json.loads(download(SITE + library))}
    dates.update({video["id"]: video["date"] for video in youtube_videos()})
    return dates


@functools.cache
def starred_repos():
    """(name, stars) for each repo I own that has a star. Forks are skipped.

    Most stars first. When two repos tie, the one I pushed to more recently goes first.
    """
    repos, page = [], 1
    while True:
        batch = json.loads(download(f"{GITHUB_API}/users/{GITHUB_USER}/repos?type=owner&per_page=100&page={page}"))
        repos += [repo for repo in batch if not repo["fork"] and repo["stargazers_count"]]
        if len(batch) < 100:
            break
        page += 1
    repos.sort(key=lambda repo: repo["pushed_at"], reverse=True)
    repos.sort(key=lambda repo: repo["stargazers_count"], reverse=True)  # a stable sort keeps the newer repo first in a tie
    return [(repo["name"], repo["stargazers_count"]) for repo in repos]


# ---------------------------------------------------------------- helpers

def day(when):
    return f"{when:%b} {when.day}, {when.year}"


def md(text):
    """Escape the characters that would break a Markdown link label."""
    return re.sub(r"([\\\[\]<>*_`|])", r"\\\1", text)


def fill(readme, name, block):
    """Replace what sits between <!-- NAME:START --> and <!-- NAME:END -->."""
    start, end = f"<!-- {name}:START -->", f"<!-- {name}:END -->"
    pattern = re.compile(re.escape(start) + r".*?" + re.escape(end), re.S)
    if not pattern.search(readme):
        raise ValueError(f"README.md has no {name} markers")
    return pattern.sub(lambda match: f"{start}\n{block}\n{end}", readme)


def set_hero_line(hero, element_id, text):
    """Put text into the <text id="..."> line of the banner, cut to fit."""
    text = "".join(char for char in text if ord(char) < 0x2E80)  # drop emoji and wide glyphs
    text = " ".join(text.split())
    if len(text) > HERO_MAX_CHARS:
        text = text[: HERO_MAX_CHARS - 1].rsplit(" ", 1)[0].rstrip(" ,:;|-") + "…"
    pattern = re.compile(rf'(<text id="{element_id}"[^>]*textLength=")\d+("[^>]*>)[^<]*(</text>)')
    if not pattern.search(hero):
        raise ValueError(f"hero.svg has no text with id {element_id}")
    width = len(text) * HERO_CHAR_WIDTH
    return pattern.sub(lambda m: f"{m[1]}{width}{m[2]}{html.escape(text, quote=False)}{m[3]}", hero)


def spot(seed, low, high):
    """A number between low and high that is always the same for the same seed.

    The star map uses it to scatter stars. The same star lands in the same place on every run.
    """
    return low + int(hashlib.md5(seed.encode()).hexdigest()[:8], 16) / 0xFFFFFFFF * (high - low)


# ---------------------------------------------------------------- scoreboard

def last_12_months(today):
    """(year, month) pairs, oldest first, ending with this month."""
    months = []
    year, month = today.year, today.month
    for _ in range(12):
        months.append((year, month))
        year, month = (year, month - 1) if month > 1 else (year - 1, 12)
    return months[::-1]


def shipped_svg(months, tiles):
    """Draw the scoreboard. tiles is [(label, [count for each month])].

    One square is one thing shipped, so a column is read by counting. No axis needed.
    A column shows 8 squares at most. A bigger month prints its number on top.
    """
    first, last = f"{date(*months[0], 1):%b %Y}", f"{date(*months[-1], 1):%b %Y}"
    summary = ", ".join(f"{sum(counts)} {label.lower()}" for label, counts in tiles)

    wide, narrow = [], []
    for index, (label, counts) in enumerate(tiles):
        x = 32 + 272 * index
        chart = x + 88
        columns = []
        for column, count in enumerate(counts):
            cx = chart + 12 * column
            squares = "".join(
                f'<rect x="{cx}" y="{142 - 10 * row}" width="8" height="8" rx="2"/>' for row in range(min(count, 8))
            )
            if count > 8:
                squares += f'<text class="sans fg" x="{cx + 4}" y="64" font-size="11" text-anchor="middle">{count}</text>'
            if squares:
                columns.append(f'<g class="rise" style="--i:{column}">{squares}</g>')
        wide.append(
            f"""
      <text class="sans fg rise" x="{x}" y="116" font-size="46" font-weight="700" letter-spacing="-1">{sum(counts)}</text>
      <text class="sans muted" x="{x + 2}" y="141" font-size="14">{label}</text>
      <g class="mark">{"".join(columns)}</g>
      <path d="M{chart} 152.5H{chart + 140}" stroke="#2A2A2A"/>
      <text class="sans muted" x="{chart}" y="170" font-size="11">{first}</text>
      <text class="sans muted" x="{chart + 140}" y="170" font-size="11" text-anchor="end">{last}</text>"""
        )
        narrow.append(
            f"""
      <text class="sans fg" x="{32 + 284 * index}" y="136" font-size="80" font-weight="700" letter-spacing="-2">{sum(counts)}</text>
      <text class="sans muted" x="{34 + 284 * index}" y="172" font-size="27">{label}</text>"""
        )

    return f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 880 196" width="880" height="196" role="img" aria-labelledby="shipped-title shipped-desc">
  <title id="shipped-title">Shipped in the last 12 months</title>
  <desc id="shipped-desc">{first} to {last}: {summary}. One square is one thing shipped, in the month it shipped.</desc>

  <!-- Drawn by scripts/update.py. Do not edit by hand, the next run overwrites it. -->

  <style>
    .sans {{ font-family: {FONT}; }}
    .fg {{ fill: #FAFAFA; }}
    .muted {{ fill: #9CA3AF; }}
    .mark {{ fill: #EF4444; }}

    @keyframes rise {{ from {{ opacity: 0; transform: translateY(6px); }} }}
    .rise {{ animation: rise .35s ease-out calc(var(--i, 0) * 45ms) both; }}

    /* Same trick as the banner: under 600px wide, show three big numbers and skip the squares. */
    .narrow {{ display: none; }}
    @media (max-width: 600px) {{
      .wide {{ display: none; }}
      .narrow {{ display: inline; }}
    }}
    @media (prefers-reduced-motion: reduce) {{
      * {{ animation: none !important; }}
    }}
  </style>

  <rect x=".5" y=".5" width="879" height="195" rx="13.5" fill="#0A0A0A" stroke="#2A2A2A"/>

  <g class="wide">
    <text class="sans muted" x="32" y="42" font-size="12" font-weight="700" letter-spacing="2.4">SHIPPED IN THE LAST 12 MONTHS</text>
    <rect class="mark" x="678" y="33" width="9" height="9" rx="2"/>
    <text class="sans muted" x="694" y="42" font-size="12">one talk, video, or post</text>
    <g>{"".join(wide)}
    </g>
  </g>

  <g class="narrow">
    <text class="sans muted" x="32" y="50" font-size="24" font-weight="700" letter-spacing="4.5">SHIPPED IN THE LAST 12 MONTHS</text>
    <g>{"".join(narrow)}
    </g>
  </g>
</svg>
"""


# ---------------------------------------------------------------- star map

def stars_svg(repos):
    """Draw every star on my repos as one dot in a night sky. repos is [(name, stars)], most stars first.

    The eight most starred repos are clusters with a name and a count.
    Stars on the other repos are scattered between them, smaller and dimmer.
    """
    total = sum(stars for _, stars in repos)
    top, rest = repos[:8], repos[8:]
    centers = [(325 + 149.5 * (index % 4), 96 if index < 4 else 214) for index in range(len(top))]

    clusters = []
    for index, ((name, stars), (cx, cy)) in enumerate(zip(top, centers)):
        # A sunflower spiral: star k sits at angle k * 137.5 degrees, a little farther out each time.
        # The gap shrinks for a big repo so the cluster never grows past 38px and into its label.
        gap = min(6.2, 38 / math.sqrt(stars))
        dots = "".join(
            f'<use href="#star" class="t{k % 5}" style="--d:{spot(f"{name}{k}", 0, 6):.1f}s" '
            f'x="{cx + gap * math.sqrt(k + 0.6) * math.cos(k * 2.39996):.1f}" '
            f'y="{cy + gap * math.sqrt(k + 0.6) * math.sin(k * 2.39996):.1f}"/>'
            for k in range(stars)
        )
        clusters.append(
            f"""
    <g class="rise" style="--i:{index}">
      <circle cx="{cx:g}" cy="{cy}" r="46" fill="url(#haze)"/>
      {dots}
      <g class="wide">
        <text class="sans fg" x="{cx:g}" y="{cy + 53}" font-size="15" font-weight="700" text-anchor="middle">{stars}</text>
        <text class="mono muted" x="{cx:g}" y="{cy + 67}" text-anchor="middle" textLength="{len(name) * 6.3:.0f}">{html.escape(name)}</text>
      </g>
    </g>"""
        )

    # The rest go wherever they land, as long as it is not on a cluster or a label.
    def is_clear(x, y):
        return all(math.hypot(x - cx, y - cy) > 44 and not (abs(x - cx) < 74 and cy + 38 < y < cy + 72) for cx, cy in centers)

    loose = []
    for name, stars in rest:
        for k in range(stars):
            for attempt in range(40):
                x, y = spot(f"{name}{k}x{attempt}", 256, 842), spot(f"{name}{k}y{attempt}", 26, 288)
                if is_clear(x, y):
                    break
            loose.append(f'<use href="#speck" class="t{len(loose) % 5}" style="--d:{spot(f"{name}{k}", 0, 6):.1f}s" x="{x:.1f}" y="{y:.1f}"/>')

    others = f"{sum(stars for _, stars in rest)} more on {len(rest)} other repos" if rest else ""
    leaders = ", ".join(f"{name} {stars}" for name, stars in top)

    return f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 880 304" width="880" height="304" role="img" aria-labelledby="stars-title stars-desc">
  <title id="stars-title">{total} GitHub stars on {len(repos)} repos</title>
  <desc id="stars-desc">A night sky with one dot for every star on my repos. The most starred: {html.escape(leaders)}.</desc>

  <!-- Drawn by scripts/update.py. Do not edit by hand, the next run overwrites it. -->

  <style>
    .sans {{ font-family: {FONT}; }}
    .mono {{ font-family: {MONO}; font-size: 10.5px; }}
    .fg {{ fill: #FAFAFA; }}
    .muted {{ fill: #9CA3AF; }}
    use {{ fill: #FAFAFA; }}

    @keyframes rise {{ from {{ opacity: 0; transform: translateY(6px); }} }}
    .rise {{ animation: rise .5s ease-out calc(.15s + var(--i, 0) * 110ms) both; }}

    /* Five twinkle speeds, and every star starts at its own point in the cycle. */
    @keyframes twinkle {{ 50% {{ opacity: .25; }} }}
    .t0 {{ animation: twinkle 2.3s ease-in-out calc(var(--d) * -1) infinite; }}
    .t1 {{ animation: twinkle 3.1s ease-in-out calc(var(--d) * -1) infinite; }}
    .t2 {{ animation: twinkle 4.3s ease-in-out calc(var(--d) * -1) infinite; }}
    .t3 {{ animation: twinkle 5.9s ease-in-out calc(var(--d) * -1) infinite; }}
    .t4 {{ animation: twinkle 7.1s ease-in-out calc(var(--d) * -1) infinite; }}

    .narrow {{ display: none; }}
    @media (max-width: 600px) {{
      .wide {{ display: none; }}
      .narrow {{ display: inline; }}
    }}
    @media (prefers-reduced-motion: reduce) {{
      * {{ animation: none !important; }}
    }}
  </style>

  <defs>
    <path id="star" d="M0-3.8L1-1 3.8 0 1 1 0 3.8-1 1-3.8 0-1-1z"/>
    <path id="speck" opacity=".6" d="M0-2.4L.6-.6 2.4 0 .6.6 0 2.4-.6.6-2.4 0-.6-.6z"/>
    <radialGradient id="haze">
      <stop offset="0" stop-color="#EF4444" stop-opacity=".2"/><stop offset="1" stop-color="#EF4444" stop-opacity="0"/>
    </radialGradient>
  </defs>

  <rect x=".5" y=".5" width="879" height="303" rx="13.5" fill="#0A0A0A" stroke="#2A2A2A"/>

  <g>{"".join(loose)}</g>
  {"".join(clusters)}

  <g class="wide">
    <text class="sans muted" x="32" y="42" font-size="12" font-weight="700" letter-spacing="2.4">STARS ON MY REPOS</text>
    <text class="sans fg rise" x="32" y="152" font-size="46" font-weight="700" letter-spacing="-1">{total:,}</text>
    <text class="sans muted" x="34" y="177" font-size="14">GitHub stars</text>
    <text class="sans muted" x="34" y="195" font-size="11">on {len(repos)} repos</text>
    <text class="sans muted" x="32" y="276" font-size="11">One dot is one star.</text>
    <text class="sans muted" x="32" y="291" font-size="11">{others}</text>
  </g>

  <g class="narrow">
    <text class="sans muted" x="32" y="50" font-size="24" font-weight="700" letter-spacing="4.5">STARS</text>
    <text class="sans fg" x="32" y="170" font-size="84" font-weight="700" letter-spacing="-2">{total:,}</text>
    <text class="sans muted" x="34" y="212" font-size="27">GitHub stars</text>
    <text class="sans muted" x="34" y="248" font-size="27">{len(repos)} repos</text>
  </g>
</svg>
"""


# ---------------------------------------------------------------- sections
# Each update takes a copy of the files as {path: text} and returns it changed.

def update_shipped(files):
    today = datetime.now(timezone.utc).date()
    months = last_12_months(today)
    sources = [
        ("Talks", [talk["date"] for talk in rss_items(TALKS_FEED)]),
        ("Videos", list(video_dates().values())),
        ("Posts", [post["date"] for post in rss_items(POSTS_FEED)]),
    ]
    # Count what is already out. A talk dated next week has not shipped yet.
    tiles = [
        (label, [sum(1 for d in dates if (d.year, d.month) == month and d <= today) for month in months])
        for label, dates in sources
    ]
    files[SHIPPED] = shipped_svg(months, tiles)
    summary = ", ".join(f"{sum(counts)} {label.lower()}" for label, counts in tiles)
    image = f'<p><img src="assets/shipped.svg" width="100%" alt="Shipped in the last 12 months: {summary}."></p>'
    files[README] = fill(files[README], "SHIPPED", image)
    return files


def update_stars(files):
    repos = starred_repos()
    if not repos:
        raise ValueError("GitHub returned no starred repos")
    total = sum(stars for _, stars in repos)
    files[STARS] = stars_svg(repos)
    leaders = ", ".join(f"{name} {stars}" for name, stars in repos[:8])
    image = f'<p><img src="assets/stars.svg" width="100%" alt="{total:,} GitHub stars on {len(repos)} repos. Most starred: {html.escape(leaders)}."></p>'
    links = " · ".join(f"[{md(name)}](https://github.com/{GITHUB_USER}/{name})" for name, _ in repos[:8])
    files[README] = fill(files[README], "STARS", f"{image}\n\n{links}")
    return files


def update_posts(files):
    posts = rss_items(POSTS_FEED)[:5]
    lines = [f"- [{md(p['title'])}]({p['url']}) <sub>{day(p['date'])}</sub>" for p in posts]
    files[HERO] = set_hero_line(files[HERO], "latest-post", posts[0]["title"])
    files[README] = fill(files[README], "POSTS", "\n".join(lines))
    return files


def update_videos(files):
    videos = youtube_videos()[:3]
    thumbnails = "\n".join(
        f'  <a href="{v["url"]}"><img src="https://i.ytimg.com/vi/{v["id"]}/mqdefault.jpg" width="32%" alt="{html.escape(v["title"])}"></a>'
        for v in videos
    )
    titles = "\n".join(f"- [{md(v['title'])}]({v['url']}) <sub>{day(v['date'])}</sub>" for v in videos)
    files[HERO] = set_hero_line(files[HERO], "latest-video", videos[0]["title"])
    files[README] = fill(files[README], "VIDEOS", f'<p align="center">\n{thumbnails}\n</p>\n\n{titles}')
    return files


def update_talks(files):
    lines = []
    for talk in rss_items(TALKS_FEED)[:5]:
        # Each event page names its event as "Event: <name>" or "Conference: <name>".
        event = re.search(r"<strong>(?:Event|Conference):</strong>\s*(?:<a[^>]*>)?([^<]+)", talk["body"])
        where = ""
        if event:
            name = re.sub(r"^\[[^\]]*\]\s*", "", html.unescape(event[1]).strip())  # drop a "[City]" prefix
            where = f"{md(name)} · "
        lines.append(f"- [{md(talk['title'])}]({talk['url']})<br><sub>{where}{day(talk['date'])}</sub>")
    if not lines:
        raise ValueError("the events feed is empty")
    files[README] = fill(files[README], "TALKS", "\n".join(lines))
    return files


def main():
    paths = (README, HERO, SHIPPED, STARS)
    files = {path: path.read_text(encoding="utf-8") if path.exists() else "" for path in paths}
    before = dict(files)

    # One source failing should not block the rest. Keep the old section and move on.
    updates = (update_shipped, update_stars, update_posts, update_videos, update_talks)
    failed = 0
    for update in updates:
        try:
            files = update(dict(files))
        except Exception as error:
            failed += 1
            print(f"::warning::{update.__name__} skipped: {error!r}")

    changed = [path for path in files if files[path] != before[path]]
    for path in changed:
        path.write_text(files[path], encoding="utf-8")
    print("updated " + ", ".join(path.name for path in changed) if changed else "nothing new")
    return 1 if failed == len(updates) else 0


if __name__ == "__main__":
    sys.exit(main())

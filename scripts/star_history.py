"""Draw the star history chart in the README: docs/star-history-{light,dark}.svg.

Reads one star timestamp per line on stdin and makes no network call itself.
The timestamps come from GitHub, so the chart is redrawn like this:

    gh api -H "Accept: application/vnd.github.star+json" --paginate \
        "repos/ShenSeanChen/waku-agent/stargazers?per_page=100" \
        --jq '.[].starred_at' | python scripts/star_history.py

Stdlib only. The colours are the two brand palettes, written out here because
an image in a README cannot read the dashboard's tokens.
"""

from __future__ import annotations

import datetime as dt
import sys
from pathlib import Path

DOCS = Path(__file__).resolve().parent.parent / "docs"
WIDTH, HEIGHT = 880, 440
LEFT, RIGHT, TOP, BOTTOM = 64, 96, 92, 56
STEP = 500  # stars between two horizontal grid lines
SERIF = "Georgia,'Times New Roman',serif"
MONO = "ui-monospace,SFMono-Regular,Menlo,Consolas,monospace"
PALETTES = {
    "light": {"bg": "#F4EFE6", "fg": "#1A1814", "muted": "#7A7266", "grid": "#DDD5C6", "accent": "#B8741A"},
    "dark": {"bg": "#151310", "fg": "#F1EBDF", "muted": "#9A9184", "grid": "#2E2A24", "accent": "#E0A040"},
}


def read_stars(lines: list[str]) -> list[dt.datetime]:
    """Parse GitHub's `starred_at` values (UTC, like 2026-07-12T11:35:50Z), oldest first."""
    stamps = (line.strip().replace("Z", "+00:00") for line in lines if line.strip())
    return sorted(dt.datetime.fromisoformat(stamp) for stamp in stamps)


def draw(stars: list[dt.datetime], palette: dict[str, str]) -> str:
    """Return one SVG: the running total of stars against time."""
    total, first, last = len(stars), stars[0], stars[-1]
    start = dt.datetime(first.year, first.month, 1, tzinfo=dt.UTC)
    seconds = (last - start).total_seconds()
    top_value = (total // STEP + 1) * STEP

    def x(when: dt.datetime) -> float:
        return LEFT + (WIDTH - LEFT - RIGHT) * (when - start).total_seconds() / seconds

    def y(count: int) -> float:
        return HEIGHT - BOTTOM - (HEIGHT - TOP - BOTTOM) * count / top_value

    def text(px: float, py: float, body: str, *, face: str = MONO, size: int = 11, fill: str = "muted",
             anchor: str = "start", bold: bool = False) -> str:
        weight = ' font-weight="700"' if bold else ""
        return (f'<text x="{px:.1f}" y="{py:.1f}" text-anchor="{anchor}" font-family="{face}" '
                f'font-size="{size}"{weight} fill="{palette[fill]}">{body}</text>')

    # One point a day is enough to draw the line, and keeps the file small.
    by_day: dict[dt.date, int] = {}
    for count, when in enumerate(stars, 1):
        by_day[when.date()] = count
    points = [(x(start), y(0)), (x(first), y(0))]
    for day, count in sorted(by_day.items()):
        end_of_day = dt.datetime.combine(day, dt.time(23, 59, 59), tzinfo=dt.UTC)
        points.append((x(min(end_of_day, last)), y(count)))
    line = " ".join(f"{px:.1f},{py:.1f}" for px, py in points)
    area = f"{line} {x(last):.1f},{y(0):.1f} {x(start):.1f},{y(0):.1f}"

    accent, grid, bg = palette["accent"], palette["grid"], palette["bg"]
    label = f"waku-agent GitHub stars over time: {total:,} stars as of {last:%b %d, %Y}"
    out = [
        (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {WIDTH} {HEIGHT}" width="{WIDTH}" '
        f'height="{HEIGHT}" role="img" aria-label="{label}">'),
        f'<rect width="{WIDTH}" height="{HEIGHT}" rx="12" fill="{bg}"/>',
        ('<defs><linearGradient id="fade" x1="0" y1="0" x2="0" y2="1">'
        f'<stop offset="0" stop-color="{accent}" stop-opacity=".28"/>'
        f'<stop offset="1" stop-color="{accent}" stop-opacity="0"/></linearGradient></defs>'),
        text(LEFT, 44, "Star history", face=SERIF, size=24, fill="fg", bold=True),
        text(LEFT, 66, f"ShenSeanChen/waku-agent · {first:%b %d, %Y} to {last:%b %d, %Y}", size=12),
    ]
    for value in range(0, top_value + 1, STEP):
        out.append(f'<line x1="{LEFT}" x2="{WIDTH - RIGHT}" y1="{y(value):.1f}" y2="{y(value):.1f}" stroke="{grid}"/>')
        out.append(text(LEFT - 10, y(value) + 4, f"{value:,}", anchor="end"))
    month = start
    while month <= last:
        out.append(text(x(month), HEIGHT - BOTTOM + 22, f"{month:%b}"))
        out.append(f'<line x1="{x(month):.1f}" x2="{x(month):.1f}" y1="{HEIGHT - BOTTOM}" '
                   f'y2="{HEIGHT - BOTTOM + 6}" stroke="{grid}"/>')
        month = dt.datetime(month.year + (month.month == 12), month.month % 12 + 1, 1, tzinfo=dt.UTC)
    out.append(f'<polygon points="{area}" fill="url(#fade)"/>')
    out.append(f'<polyline points="{line}" fill="none" stroke="{accent}" stroke-width="2.5" '
               'stroke-linejoin="round" stroke-linecap="round"/>')
    for milestone in range(1000, total, 1000):
        when = stars[milestone - 1]
        out.append(f'<circle cx="{x(when):.1f}" cy="{y(milestone):.1f}" r="4" fill="{bg}" '
                   f'stroke="{accent}" stroke-width="2"/>')
        out.append(text(x(when) - 10, y(milestone) - 10, f"{milestone:,} · {when:%b %d}", anchor="end"))
    out.append(f'<circle cx="{x(last):.1f}" cy="{y(total):.1f}" r="5" fill="{accent}"/>')
    out.append(text(x(last) + 12, y(total) + 2, f"{total:,}", face=SERIF, size=22, fill="fg", bold=True))
    out.append(text(x(last) + 12, y(total) + 18, "stars"))
    out.append("</svg>")
    return "\n".join(out) + "\n"


def main() -> None:
    stars = read_stars(sys.stdin.readlines())
    if not stars:
        sys.exit("no star timestamps on stdin; see the command at the top of this file")
    for name, palette in PALETTES.items():
        (DOCS / f"star-history-{name}.svg").write_text(draw(stars, palette), encoding="utf-8")
    print(f"drew {len(stars):,} stars, {stars[0]:%Y-%m-%d} to {stars[-1]:%Y-%m-%d}")


if __name__ == "__main__":
    main()

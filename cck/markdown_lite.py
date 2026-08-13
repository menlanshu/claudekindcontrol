"""A deliberately small Markdown subset renderer.

The Kindle's experimental browser is slow to parse and lays out poorly, so
this covers only what actually shows up in Claude transcripts -- fenced code,
headings, bullets, bold and inline code -- and escapes everything else.
Anything fancier is not worth the page weight.
"""

from __future__ import annotations

import html
import re

_BOLD = re.compile(r"\*\*(.+?)\*\*", re.S)
_CODE = re.compile(r"`([^`\n]+)`")
_BULLET = re.compile(r"^\s*[-*+]\s+(.*)$")
_NUMBERED = re.compile(r"^\s*\d+[.)]\s+(.*)$")
_HEADING = re.compile(r"^(#{1,6})\s+(.*)$")


def _inline(text: str) -> str:
    out = html.escape(text)
    out = _CODE.sub(lambda m: f"<code>{m.group(1)}</code>", out)
    out = _BOLD.sub(lambda m: f"<b>{m.group(1)}</b>", out)
    return out


def render(text: str) -> str:
    """Render a Markdown subset to HTML. Input is always escaped first."""
    if not text:
        return ""
    parts: list[str] = []
    para: list[str] = []
    items: list[str] = []

    def flush_para() -> None:
        if para:
            parts.append("<p>" + "<br>".join(para) + "</p>")
            para.clear()

    def flush_items() -> None:
        if items:
            parts.append("<ul>" + "".join(f"<li>{i}</li>" for i in items) + "</ul>")
            items.clear()

    in_fence = False
    fence: list[str] = []
    for line in text.split("\n"):
        if line.lstrip().startswith("```"):
            if in_fence:
                parts.append("<pre>" + html.escape("\n".join(fence)) + "</pre>")
                fence.clear()
                in_fence = False
            else:
                flush_para()
                flush_items()
                in_fence = True
            continue
        if in_fence:
            fence.append(line)
            continue

        if not line.strip():
            flush_para()
            flush_items()
            continue

        heading = _HEADING.match(line)
        if heading:
            flush_para()
            flush_items()
            # h1/h2 are oversized on a 758px screen; everything renders as h3.
            parts.append(f"<h3>{_inline(heading.group(2))}</h3>")
            continue

        bullet = _BULLET.match(line) or _NUMBERED.match(line)
        if bullet:
            flush_para()
            items.append(_inline(bullet.group(1)))
            continue

        flush_items()
        para.append(_inline(line))

    if in_fence and fence:
        # Unterminated fence: the transcript was mid-write.
        parts.append("<pre>" + html.escape("\n".join(fence)) + "</pre>")
    flush_para()
    flush_items()
    return "".join(parts)

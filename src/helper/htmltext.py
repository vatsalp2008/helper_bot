"""Job description HTML to plain text that keeps the structure keywords.py relies on (headings and list items)."""

from __future__ import annotations

import html
import re
from html.parser import HTMLParser

_BLOCKS = {"p", "div", "section", "article", "header", "footer", "ul", "ol", "table", "tr", "blockquote",
           "h1", "h2", "h3", "h4", "h5", "h6"}


class _TextParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in ("script", "style"):
            self._skip += 1
        elif tag == "li":
            self.parts.append("\n- ")
        elif tag == "br":
            self.parts.append("\n")
        elif tag in _BLOCKS:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in ("script", "style"):
            self._skip = max(0, self._skip - 1)
        elif tag in _BLOCKS or tag == "li":
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if not self._skip:
            self.parts.append(data)


# no-break and other Unicode spaces read as plain spaces, zero-width characters as nothing: AbbVie's "pursuing a PhD"
# had a narrow no-break space (U+202F, in 56 saved postings) that hid its PhD-only requirement (2026-12-02)
_ODD_SPACES = re.compile(r"[   -   　]")
_ZERO_WIDTH = re.compile(r"[​-‍⁠﻿]")


def plain_spaces(text: str) -> str:
    return _ZERO_WIDTH.sub("", _ODD_SPACES.sub(" ", text))


def html_to_text(markup: str) -> str:
    """Also accepts HTML that was escaped once more (&lt;p&gt;), as the Greenhouse API returns it."""
    if "&lt;" in markup and "<" not in markup:
        markup = html.unescape(markup)
    parser = _TextParser()
    parser.feed(markup)
    parser.close()
    text = "".join(parser.parts)
    # a character code escaped twice survives the parser as text: Workday's "&amp;#xa;" line breaks left "&#xa;" in 32
    # postings, so "...is $25.00 - $34.00&#xa;&#xa;This position..." was one line (Insulet, 2026-12-02)
    text = plain_spaces(re.sub(r"&#(?:x[0-9a-fA-F]{1,6}|[0-9]{1,7});", lambda m: html.unescape(m.group(0)), text))
    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in text.splitlines()]
    out = re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()
    out = re.sub(r"(?m)^- *\n(?=\S)", "- ", out)
    return re.sub(r"(?m)^(- .*)\n\n(?=- )", r"\1\n", re.sub(r"(?m)^(- .*)\n\n(?=- )", r"\1\n", out))

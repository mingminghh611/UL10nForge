"""Keep the static desktop shell and event bindings in sync."""
from collections import Counter
from html.parser import HTMLParser
from pathlib import Path
import re

from ul10n import VERSION

WEB = Path(__file__).resolve().parents[1] / "ul10n/web"


class Shell(HTMLParser):
    def __init__(self):
        super().__init__()
        self.ids = []
        self.buttons = set()

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        assert len(values) == len(attrs), self.get_starttag_text()
        if "id" in values:
            self.ids.append(values["id"])
            if tag == "button":
                self.buttons.add(values["id"])


def test_web_contract():
    html = (WEB / "index.html").read_text("utf-8")
    js = (WEB / "app.js").read_text("utf-8")
    shell = Shell()
    shell.feed(html)
    assert max(Counter(shell.ids).values()) == 1
    dynamic = set(re.findall(r'\bid="([\w-]+)"', js))
    selectors = set(re.findall(r'(?:\$\$?|querySelector(?:All)?)\(["\x27]#([\w-]+)', js))
    assert not selectors.difference(shell.ids, dynamic)
    assert not {key for key in shell.buttons if "#" + key not in js}
    assert VERSION == "1.0.7"
    assert html.count(f"?v={VERSION}") == 2
    assert "activate=false" in js
    assert 'role === "reason" ? $("#api-tr-key")' not in js


def test_desktop_styles():
    css = (WEB / "styles.css").read_text("utf-8")
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    assert not re.search(r"gradient\(|backdrop-filter|text-shadow:|#00ff00", css, re.I)
    assert not re.search(r"border-radius:\s*(?:[2-9]\d|\d{3,})px", css)
    depth = 0
    for char in css:
        depth += (char == "{") - (char == "}")
        assert depth >= 0
    assert depth == 0
    refs = set(re.findall(r"var\((--[\w-]+)", css))
    assert not refs.difference(re.findall(r"(--[\w-]+)\s*:", css))

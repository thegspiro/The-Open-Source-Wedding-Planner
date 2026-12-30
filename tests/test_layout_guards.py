"""Layout rules that broke before without any test noticing."""

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
TEMPLATES = ROOT / "templates"
CSS = re.sub(r"/\*.*?\*/", "", (ROOT / "static" / "css" / "style.css").read_text(), flags=re.S)
APP_PAGES = sorted(p for p in TEMPLATES.rglob("*.html") if '{% extends "base.html" %}' in p.read_text())


def _name(path):
    return str(path.relative_to(TEMPLATES))


def test_wedding_pages_give_the_module_menu_its_own_row(auth_client):
    client, seed = auth_client
    html = client.get(f"/wedding/{seed['wedding_id']}").get_data(as_text=True)
    assert 'class="navbar navbar-wedding"' in html
    row = re.search(r"\n    \.wedding-nav \{([^}]*)\}", CSS.split("@media (min-width: 769px)", 1)[1]).group(1)
    assert "flex: 1 0 100%" in row


def test_pages_without_a_wedding_keep_the_single_row_bar(client):
    assert 'class="navbar"' in client.get("/login").get_data(as_text=True)


@pytest.mark.parametrize("card", ("user-type-card", "theme-card", "mode-card"))
def test_card_radios_stay_keyboard_focusable(card):
    sources = CSS + "".join(p.read_text() for p in APP_PAGES)
    bodies = [body for selectors, body in re.findall(r"([^{}]+)\{([^{}]*)\}", sources)
              if f'.{card} input[type="radio"]' in [s.strip() for s in selectors.split(",")]]
    assert bodies
    assert not any("display: none" in b or "visibility: hidden" in b for b in bodies)
    assert f'.{card} input[type="radio"]:focus-visible' in CSS


def test_sign_up_asks_for_a_user_type_before_submitting(client):
    html = client.get("/register").get_data(as_text=True)
    assert 'role="radiogroup"' in html
    assert re.search(r'<input type="radio" name="user_type"[^>]*\brequired\b', html)


@pytest.mark.parametrize("path", [p for p in APP_PAGES if "<table" in p.read_text()], ids=_name)
def test_tables_scroll_inside_their_own_box(path):
    source = path.read_text()
    assert len(re.findall(r'<div class="table-scroll">\s*<table\b', source)) == source.count("<table")


def test_every_css_variable_used_is_defined():
    """An undefined variable silently uses its fallback, which ignores dark mode."""
    defined = set(re.findall(r"(--[\w-]+)\s*:", CSS))
    for path in APP_PAGES:
        source = path.read_text()
        used = set(re.findall(r"var\((--[\w-]+)", source)) - set(re.findall(r"(--[\w-]+)\s*:", source))
        assert used <= defined, f"{_name(path)}: {sorted(used - defined)}"


# These show a fixed light surface on purpose: a QR code needs a white
# background, and the settings page previews the light mode.
FIXED_LIGHT = {"checkin/guest_links.html", "settings.html"}


@pytest.mark.parametrize("path", [p for p in APP_PAGES if _name(p) not in FIXED_LIGHT], ids=_name)
def test_pages_do_not_hard_code_white_backgrounds(path):
    found = re.findall(r"background(?:-color)?:\s*(?:white|#fff(?:fff)?)\b", path.read_text(), flags=re.I)
    assert not found, "use var(--color-bg-card) so the page follows dark mode"

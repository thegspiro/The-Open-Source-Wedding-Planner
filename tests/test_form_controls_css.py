"""Checkboxes and radios inside .form-group keep their natural size.

`.form-group input` gives text fields `width: 100%` and padding. Those also
matched checkboxes, so a checkbox filled the whole line and its label text
wrapped below it (on the inspiration board the area filter's boxes overlapped
their labels at phone width). A later rule restores their size; the card
pickers that hide their radio button must still come after it so they win.
"""

import re
from pathlib import Path

CSS = re.sub(
    r"/\*.*?\*/", "",
    (Path(__file__).resolve().parent.parent / "static" / "css" / "style.css").read_text(),
    flags=re.S,
)
RULES = [(sel.strip(), body) for sel, body in re.findall(r"([^{}]+)\{([^{}]*)\}", CSS)]


def _index(selector):
    """Position of the first rule whose selector list includes selector."""
    for i, (selectors, _) in enumerate(RULES):
        if selector in [s.strip() for s in selectors.split(",")]:
            return i
    raise AssertionError(f"no rule for {selector}")


def _declarations(index):
    return {k.strip(): v.strip() for k, v in re.findall(r"([\w-]+)\s*:\s*([^;]+);", RULES[index][1])}


def test_form_group_checkboxes_and_radios_keep_their_size():
    text_fields = _index(".form-group input")
    assert _declarations(text_fields)["width"] == "100%"
    for control in ('.form-group input[type="checkbox"]', '.form-group input[type="radio"]'):
        rule = _index(control)
        assert rule > text_fields, f"{control} must come after .form-group input to override it"
        declarations = _declarations(rule)
        assert declarations["width"] == "auto"
        assert declarations["padding"] == "0"


def test_card_pickers_still_hide_their_radio():
    form_group_radio = _index('.form-group input[type="radio"]')
    for card in ('.user-type-card input[type="radio"]', '.theme-card input[type="radio"]',
                 '.mode-card input[type="radio"]'):
        rule = _index(card)
        assert rule > form_group_radio, f"{card} must come after the .form-group radio rule"
        assert _declarations(rule)["width"] == "1px"

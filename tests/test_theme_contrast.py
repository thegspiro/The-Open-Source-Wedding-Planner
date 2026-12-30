"""Text contrast of the colour tokens in every theme and mode.

Colours used as text (or behind button text) must meet WCAG AA for normal
text, 4.5:1, against the backgrounds that text sits on.
"""

import re
from pathlib import Path

import pytest

CSS = re.sub(r"/\*.*?\*/", "", (Path(__file__).resolve().parent.parent / "static" / "css" / "style.css").read_text(), flags=re.S)
THEMES = ("rose", "sage", "ocean", "lavender")
BACKGROUNDS = ("--color-bg-card", "--color-bg", "--color-primary-bg")


def _block(selector):
    """Custom properties declared in the rule whose selector list includes selector."""
    for selectors, body in re.findall(r"([^{}]+)\{([^{}]*)\}", CSS):
        if selector in [s.strip() for s in selectors.split(",")]:
            return dict(re.findall(r"(--[\w-]+)\s*:\s*(#[0-9a-fA-F]{6})\s*;", body))
    raise AssertionError(f"no rule for {selector}")


def _theme_vars(theme, mode):
    values = dict(_block(":root"))
    if theme != "rose":
        values.update(_block(f'[data-theme="{theme}"]'))
    if mode == "dark":
        values.update(_block('[data-mode="dark"]'))
        values.update(_block(f'[data-mode="dark"][data-theme="{theme}"]'))
    return values


def _luminance(hex_colour):
    channels = [int(hex_colour[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    linear = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]


def _contrast(a, b):
    high, low = sorted((_luminance(a), _luminance(b)), reverse=True)
    return (high + 0.05) / (low + 0.05)


@pytest.mark.parametrize("mode", ("light", "dark"))
@pytest.mark.parametrize("theme", THEMES)
@pytest.mark.parametrize("background", BACKGROUNDS)
def test_primary_dark_text_meets_wcag_aa(theme, mode, background):
    values = _theme_vars(theme, mode)
    ratio = _contrast(values["--color-primary-dark"], values[background])
    assert ratio >= 4.5, (
        f"{theme} {mode}: --color-primary-dark {values['--color-primary-dark']} on "
        f"{background} {values[background]} is {ratio:.2f}:1, below 4.5:1"
    )


STATUS = ("success", "danger", "warning", "info")
TEXT_PAIRS = [
    (text, background)
    for text in ("--color-text", "--color-text-light", "--color-text-muted", "--color-primary")
    for background in BACKGROUNDS + tuple(f"--color-{s}-bg" for s in STATUS)
    if text != "--color-primary" or background in BACKGROUNDS
]
TEXT_PAIRS += [(f"--color-{s}", b) for s in STATUS for b in ("--color-bg-card", "--color-bg", f"--color-{s}-bg")]
TEXT_PAIRS += [(f"--color-{c}", f"--color-{c}-bg") for c in ("violet", "indigo", "teal", "brown")]
TEXT_PAIRS += [("--color-accent-text", b) for b in ("--color-bg-card", "--color-bg", "--color-accent-light")]
TEXT_PAIRS += [
    ("--color-on-primary", f"--color-{b}")
    for b in ("primary", "primary-dark", "success-dark", "danger-dark") + STATUS
]


@pytest.mark.parametrize("mode", ("light", "dark"))
@pytest.mark.parametrize("theme", THEMES)
def test_text_tokens_meet_wcag_aa(theme, mode):
    values = _theme_vars(theme, mode)
    failures = [
        f"{text} {values[text]} on {background} {values[background]}: {ratio:.2f}:1"
        for text, background in TEXT_PAIRS
        if (ratio := _contrast(values[text], values[background])) < 4.5
    ]
    assert not failures, f"{theme} {mode}: " + "; ".join(failures)


def test_contrast_helper_matches_known_values():
    assert _contrast("#000000", "#ffffff") == pytest.approx(21.0)
    assert _contrast("#767676", "#ffffff") == pytest.approx(4.54, abs=0.01)

"""The terminal view's colors, defined ONCE here.

The GUI keeps its tokens in CSS (`trigami/ui/static/app.css`), so there is no Python module
to import them from. The dark and light values below are copied from that file, and a test
(`tests/test_tui.py`) compares the shared ones with app.css so the two cannot drift apart.

Look: deep navy background, calm neutral text. The brand gradient (aqua, sky, electric blue,
violet, orchid) is used sparingly: the header mark, the plan progress bar, the active
selection and the busy pulse. Red is reserved for the braveheart / auto-allow banner.

This module needs nothing outside the standard library until a function is called, so
importing it never loads the optional UI libraries.
"""

from __future__ import annotations

# The logo gradient, left to right.
GRADIENT = ("#2EF2E0", "#12A8F0", "#1F3BFF", "#6A1BFF", "#E07CF5")

# Same names and values as the CSS variables in app.css (dark side / light side).
DARK = {
    "bg": "#0b1020", "surface": "#11182b", "raised": "#182039", "sunken": "#080c19",
    "line": "#27314e", "line_soft": "#1e2742", "text": "#e8ecf8", "muted": "#a6b0cb", "faint": "#8791b0",
    "accent": "#8396ff", "accent_ink": "#a3b1ff", "accent_soft": "#1b2450",
    "teal": "#4fe3d0", "coral": "#ff9684", "alarm": "#c8202b", "on_alarm": "#ffffff",
}
LIGHT = {
    "bg": "#f4f6fb", "surface": "#ffffff", "raised": "#ffffff", "sunken": "#e9edf6",
    "line": "#d3d9e8", "line_soft": "#e3e7f1", "text": "#0d1424", "muted": "#4b5671", "faint": "#566079",
    "accent": "#1f3bff", "accent_ink": "#2236d9", "accent_soft": "#e6e9ff",
    "teal": "#0a7165", "coral": "#b3321f", "alarm": "#c8202b", "on_alarm": "#ffffff",
}
# Tokens that must equal the GUI's (checked against app.css by a test).
SHARED_WITH_CSS = tuple(k for k in DARK if k != "on_alarm" and k != "alarm")

THEME_NAMES = {"dark": "trigami-dark", "light": "trigami-light"}

# The busy pulse: a slow breath through the gradient (one frame per tick).
PULSE_GLYPHS = ("·", "•", "●", "●", "•", "·")
PROMPT_GLYPH = "▸"
MARK = "◢◣"


def _hex_to_rgb(color: str) -> tuple[int, int, int]:
    c = color.lstrip("#")
    return int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16)


def gradient_at(t: float, stops: tuple[str, ...] = GRADIENT) -> str:
    """The gradient color at position t (0 to 1) as #rrggbb."""
    t = min(1.0, max(0.0, t))
    pos = t * (len(stops) - 1)
    i = min(int(pos), len(stops) - 2)
    frac = pos - i
    a, b = _hex_to_rgb(stops[i]), _hex_to_rgb(stops[i + 1])
    return "#%02x%02x%02x" % tuple(round(a[k] + (b[k] - a[k]) * frac) for k in range(3))


def gradient_text(text: str, *, bold: bool = True):
    """A rich Text with the logo gradient spread across `text`."""
    from rich.text import Text
    out = Text()
    n = max(1, len(text) - 1)
    for i, ch in enumerate(text):
        out.append(ch, style=f"{'bold ' if bold else ''}{gradient_at(i / n)}")
    return out


def progress_bar(width: int, fraction: float, tokens: dict | None = None):
    """A gradient progress bar of `width` cells as a rich Text (filled part in the gradient)."""
    from rich.text import Text
    tokens = tokens or DARK
    width = max(1, width)
    filled = round(width * min(1.0, max(0.0, fraction)))
    out = Text()
    for i in range(filled):
        out.append("█", style=gradient_at(i / max(1, width - 1)))
    out.append("░" * (width - filled), style=tokens["line"])
    return out


def pulse_style(tick: int) -> str:
    """Color for the busy pulse at `tick`: walks the gradient there and back, slowly."""
    cycle = 2 * 12
    i = tick % cycle
    i = i if i <= 12 else cycle - i
    return gradient_at(i / 12)


def css_variables(t: dict) -> dict:
    """The `$tg-*` variables the screen's stylesheet uses, for one token set."""
    return {
        "tg-bg": t["bg"], "tg-surface": t["surface"], "tg-raised": t["raised"], "tg-sunken": t["sunken"],
        "tg-line": t["line"], "tg-line-soft": t["line_soft"], "tg-text": t["text"], "tg-muted": t["muted"],
        "tg-faint": t["faint"], "tg-accent": t["accent"], "tg-accent-ink": t["accent_ink"],
        "tg-accent-soft": t["accent_soft"], "tg-teal": t["teal"], "tg-coral": t["coral"],
        "tg-alarm": t["alarm"], "tg-on-alarm": t["on_alarm"],
        "tg-aqua": GRADIENT[0], "tg-violet": GRADIENT[3], "tg-orchid": GRADIENT[4],
    }


def textual_themes(override: dict | None = None) -> list:
    """Textual Theme objects for dark and light (imports textual). `override` is an extension theme,
    {"dark": {token: "#rrggbb"}, "light": {...}}: its colors replace the matching tokens (1.9)."""
    from textual.theme import Theme

    def make(name: str, t: dict, dark: bool):
        return Theme(
            name=name, primary=t["accent"], secondary=t["accent_ink"], accent=GRADIENT[0] if dark else t["accent"],
            warning=t["coral"], error=t["coral"], success=t["teal"], foreground=t["text"], background=t["bg"],
            surface=t["surface"], panel=t["raised"], dark=dark,
            variables={**css_variables(t), "block-cursor-foreground": t["bg"], "block-cursor-background": t["accent"],
                       "input-selection-background": t["accent_soft"]})

    over = override or {}
    dark = {**DARK, **{k: v for k, v in (over.get("dark") or {}).items() if k in DARK}}
    light = {**LIGHT, **{k: v for k, v in (over.get("light") or {}).items() if k in LIGHT}}
    return [make(THEME_NAMES["dark"], dark, True), make(THEME_NAMES["light"], light, False)]

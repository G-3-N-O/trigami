"""Keep the shared dashboard controls discoverable in both sets of instructions."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_dashboard_guides_match_help():
    guide = ROOT / "docs/guide"
    help_dir = ROOT / "trigami/ui/help"
    index = (guide / "README.md").read_text("utf8")
    for page, topic, terms in (
        ("local-answer-previews", "settings", ("Local answer previews", "Appearance and startup", "Copy", "Send", "Ctrl+K", "every browser")),
        ("safety-and-braveheart", "safety", ("Network machines", "Selected folders", "Whole computer", "Read only", "Read and write", "Administrator")),
    ):
        assert page + ".md" in index
        for path in (guide / (page + ".md"), help_dir / (topic + ".md")):
            body = path.read_text("utf8")
            for term in terms:
                assert term in body, (path, term)
    assert "local_previews: bool" in (ROOT / "docs/GUI_API.md").read_text("utf8")

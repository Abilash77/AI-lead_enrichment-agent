
"""Build the GitHub Pages dashboard and its verified sample results."""

import argparse
import json
import shutil
from html import escape
from pathlib import Path
from urllib.parse import urlsplit


ROOT = Path(__file__).resolve().parent.parent


def build(destination: Path, api_base: str = "") -> None:
    if api_base:
        parts = urlsplit(api_base)
        if (parts.scheme != "https" or not parts.hostname or "." not in parts.hostname
                or parts.username or parts.password or parts.port not in (None, 443)
                or parts.path not in ("", "/") or parts.query or parts.fragment):
            raise SystemExit("The backend URL must be a public HTTPS origin without a path.")
        api_base = f"https://{parts.netloc}"
    destination.mkdir(parents=True, exist_ok=True)
    if any(destination.iterdir()):
        raise SystemExit("Choose an empty build output directory.")
    assets = ROOT / "app" / "static"
    html = (assets / "index.html").read_text(encoding="utf-8")
    html = html.replace('<html lang="en">', '<html lang="en" data-deployment="pages">', 1)
    html = html.replace('<meta name="api-base" content="">',
                        f'<meta name="api-base" content="{escape(api_base, quote=True)}">', 1)
    (destination / "index.html").write_text(html, encoding="utf-8")
    static = destination / "static"
    static.mkdir()
    for name in ("app.js", "style.css"):
        shutil.copyfile(assets / name, static / name)
    archive = ROOT / "output" / "output.json"
    notes = ROOT / "output" / "dashboard-notes.json"
    validate_notes(json.loads(archive.read_bytes()), json.loads(notes.read_bytes()))
    shutil.copyfile(archive, destination / "sample.json")
    shutil.copyfile(notes, destination / "sample-notes.json")
    (destination / ".nojekyll").touch()


def validate_notes(records: list[dict], notes: dict) -> None:
    expected = {"postman.com", "supabase.com", "vapi.ai"}
    if {record["domain"] for record in records} != expected or set(notes) != expected:
        raise ValueError("Dashboard notes must match the three assignment domains")
    for record in records:
        pages = {page["url"]: page for page in record["website_evidence"]}
        for finding in notes[record["domain"]]:
            field = finding["field"]
            if field not in {"ideal_customer_profile", "company_overview"}:
                raise ValueError(f"Unexpected dashboard note field: {field}")
            if field == "company_overview" and finding["value"] != finding["quote"]:
                raise ValueError("Overview additions must be quoted verbatim")
            page = pages[finding["source_url"]]
            quote = " ".join(finding["quote"].split())
            if not quote or not any(quote in " ".join(text.split()) for text in (
                page["title"], page["description"], page["text"], *page["headings"],
            )):
                raise ValueError(f"Dashboard note lacks saved source evidence: {record['domain']} {field}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path)
    parser.add_argument("--api-base", default="", help="Verified public HTTPS backend origin")
    args = parser.parse_args()
    build(args.destination, args.api_base)


"""Build the public, read-only dashboard from the audited submission."""

import argparse
import shutil
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent


def build(destination: Path) -> None:
    destination.mkdir(parents=True, exist_ok=True)
    if any(destination.iterdir()):
        raise SystemExit("Choose an empty build output directory.")
    assets = ROOT / "app" / "static"
    html = (assets / "index.html").read_text(encoding="utf-8")
    (destination / "index.html").write_text(
        html.replace('<html lang="en">', '<html lang="en" data-deployment="pages">', 1),
        encoding="utf-8",
    )
    static = destination / "static"
    static.mkdir()
    for name in ("app.js", "style.css"):
        shutil.copyfile(assets / name, static / name)
    shutil.copyfile(ROOT / "output" / "output.json", destination / "sample.json")
    (destination / ".nojekyll").touch()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path)
    build(parser.parse_args().destination)

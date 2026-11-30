from datetime import datetime
from pathlib import Path


def _cell(value) -> str:
    """One markdown table cell: whitespace collapsed, pipes escaped."""
    return " ".join(str(value).split()).replace("|", "\\|")


def _eligibility_cell(eligibility: dict | None) -> str:
    if not eligibility:
        return ""
    quotes = "; ".join(f'"{s["quote"]}"' for s in eligibility.get("signals", []))
    return f'{eligibility["status"]}: {quotes}' if quotes else eligibility["status"]


def export_shortlist_markdown(project_dir: str | Path, rows: list[dict]) -> Path:
    root = Path(project_dir)
    artifacts_dir = root / "artifacts"
    artifacts_dir.mkdir(parents=True, exist_ok=True)
    out = artifacts_dir / f"shortlist-{datetime.now().strftime('%Y%m%d-%H%M')}.md"

    lines = [
        "| Score | Title | Company | Location | URL | Reasons | Eligibility | Evidence |",
        "|---:|---|---|---|---|---|---|---|",
    ]
    for row in rows:
        cells = [
            row["score"], row["title"], row["company"], row["location"], row["url"],
            ", ".join(row.get("reasons", [])),
            _eligibility_cell(row.get("eligibility")),
            "; ".join(f'{e["reason"]}: "{e["quote"]}"' for e in row.get("evidence", [])),
        ]
        lines.append("| " + " | ".join(_cell(c) for c in cells) + " |")

    out.write_text("\n".join(lines) + "\n")
    return out

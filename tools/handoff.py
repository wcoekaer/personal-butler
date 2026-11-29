"""Render a draft handoff from explicitly supplied JSON, including unresolved questions."""

import argparse
import datetime as dt
import json
from pathlib import Path


def draft(incident):
    lines = ["Draft for human review", incident["title"], ""]
    for e in sorted(incident["entries"], key=lambda e: e["at"]):
        at = dt.datetime.fromtimestamp(e["at"], dt.timezone.utc).isoformat(timespec="seconds")
        reference = e.get("source_url") or e.get("event_id")
        lines.append(
            f"{at}  [{e['kind']}] {e['text']} ({e['source']})" + (f" · {reference}" if reference else "")
        )
    lines.append("\nOpen questions")
    lines.extend(incident.get("questions") or ["Reviewer to confirm outstanding questions."])
    return "\n".join(lines)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("incident", type=Path, help="Authorized or simulated incident JSON")
    print(draft(json.loads(parser.parse_args().incident.read_text())))

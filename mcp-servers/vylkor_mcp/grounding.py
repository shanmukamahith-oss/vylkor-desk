"""A small local lexical index over Drive/Docs exports, with explicit provenance."""
from collections import Counter
from functools import lru_cache
import json
import os
from pathlib import Path
import re

from .common import ToolError
from .schema import JSON

FIXTURES = Path(__file__).parent / "catalog"
TOKEN = re.compile(r"[^\W_]+", re.UNICODE)


def terms(text: str) -> set[str]:
    return set(TOKEN.findall(text.casefold()))


def rank(passages: list[JSON], appliance: str, kind: str, query: str) -> list[JSON]:
    candidates = [p for p in passages if p["appliance"] == appliance and p["kind"] == kind]
    query_tokens = terms(query)
    keywords = [terms(p["title"] + " " + p["text"]) for p in candidates]
    counts = Counter(token for tokens in keywords for token in tokens)
    weights = [sum(1 / counts[token] for token in query_tokens & tokens) for tokens in keywords]
    return [p for _, p in sorted(zip(weights, candidates), key=lambda pair: -pair[0])[:3]]


@lru_cache(maxsize=4)
def load_catalog(folder: Path, versions: tuple[tuple[str, int], ...]) -> list[JSON]:
    items: list[JSON] = []
    try:
        for filename, _ in versions:
            records = json.loads((folder / filename).read_text(encoding="utf-8"))
            if not isinstance(records, list):
                raise ValueError
            for item in records:
                if not isinstance(item, dict) or not all(isinstance(item.get(key), str) and item[key].strip()
                        for key in ("id", "title", "appliance", "kind", "text")):
                    raise ValueError
                items.append(item)
    except (OSError, ValueError) as exc:
        raise ToolError("The configured SOP export contains an unreadable catalog file.") from exc
    return items


def local_search(appliance: str, kind: str, query: str, *, custom: bool = False) -> JSON:
    folder = Path(os.environ["VYLKOR_SOP_DIR"]) if custom else FIXTURES
    if custom:
        records = [path for path in folder.glob("*.json") if not path.name.startswith(".") and path.is_file()]
    else:
        records = [folder / "demo.json"]
    try:
        versions = tuple(sorted((path.name, path.stat().st_mtime_ns) for path in records))
    except OSError as exc:
        raise ToolError("The selected SOP catalog is unavailable.") from exc
    passages = rank(load_catalog(folder, versions), appliance, kind, query)
    if not passages:
        raise ToolError(f"No {kind} passages in the selected catalog for {appliance}.")
    sources = [{"id": p["id"], "title": p["title"], "excerpt": p["text"][:1800],
                **({"url": p["url"]} if p.get("url") else {})} for p in passages]
    return {"appliance": appliance, "kind": kind, "query": query,
            "sourceMode": "local-export" if custom else "illustrative-prototype-policy", "sources": sources}

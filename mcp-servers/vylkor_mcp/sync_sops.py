"""Take an on-demand, atomic local snapshot of the configured SOP Drive folder."""
import argparse
import asyncio
import json
from pathlib import Path
import tempfile

import httpx
from dotenv import load_dotenv

from .common import ToolError
from .http import Gateway
from .search import drive_passages


async def snapshot(folder: Path) -> int:
    async with httpx.AsyncClient(timeout=12, follow_redirects=False) as client:
        docs = await drive_passages(Gateway(client))
    if not docs:
        raise ToolError("The Drive folder contained no classified SOP or warranty passages.")
    folder.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=folder, delete=False) as f:
        file = Path(f.name)
        try:
            json.dump(docs, f, ensure_ascii=False, indent=2)
            f.flush()
            file.replace(folder / "drive-catalog.json")
        finally:
            file.unlink(missing_ok=True)
    return len(docs)


if __name__ == "__main__":
    load_dotenv(".env")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path, help="Private local catalog directory")
    options = parser.parse_args()
    print(f"Indexed {asyncio.run(snapshot(options.folder))} passages.")

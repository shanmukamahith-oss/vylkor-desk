import asyncio
from html import unescape
import os
import re

from .common import ToolError
from .grounding import local_search, rank
from .http import Gateway, path_id, required_id
from .schema import JSON

DOCS = "https://docs.googleapis.com/v1/documents"
DRIVE = "https://www.googleapis.com/drive/v3/files"
ALIASES = {"AC": ["ac", "air conditioner", "air conditioning"], "refrigerator": ["refrigerator", "fridge"],
           "washing machine": ["washing machine", "washer"]}


def textual_content(value: object) -> list[str]:
    blocks: list[str] = []
    if isinstance(value, dict):
        run = value.get("textRun")
        if isinstance(run, dict) and isinstance(run.get("content"), str):
            blocks.append(run["content"])
        for key, child in value.items():
            if key != "textRun":
                blocks.extend(textual_content(child))
    elif isinstance(value, list):
        for child in value:
            blocks.extend(textual_content(child))
    return blocks


def identify(name: str, metadata: JSON) -> tuple[str, str] | None:
    lower = name.casefold()
    appliance = metadata.get("appliance")
    if appliance not in ALIASES:
        appliance = next((a for a, words in ALIASES.items()
                          if any(re.search(r"\b" + re.escape(w) + r"\b", lower) for w in words)), None)
    kind = metadata.get("kind")
    if kind not in {"sop", "warranty"}:
        kind = "warranty" if any(w in lower for w in ("warranty", "policy")) else "sop" if any(w in lower for w in ("sop", "triage", "procedure")) else None
    return (appliance, kind) if appliance and kind else None


async def drive_passages(gateway: Gateway, only: tuple[str, str] | None = None, *, public_only: bool = False) -> list[JSON]:
    folder = required_id("GOOGLE_DRIVE_SOP_FOLDER_ID")
    selection = f"'{folder}' in parents and trashed=false and mimeType='application/vnd.google-apps.document'"
    params = {"q": selection, "pageSize": "100", "fields": "nextPageToken,files(id,name,webViewLink,appProperties,permissions(type,role))",
              "supportsAllDrives": "true", "includeItemsFromAllDrives": "true"}
    docs: list[JSON] = []
    while True:
        listing = await gateway.workspace("GET", DRIVE, params=params)
        for item in listing.get("files", []):
            meta = identify(item["name"], item.get("appProperties", {}))
            readable = any(p.get("type") == "anyone" and p.get("role") == "reader" for p in item.get("permissions", []))
            if meta and (not only or only == meta) and (not public_only or readable):
                docs.append({**item, "appliance": meta[0], "kind": meta[1], "linkReadable": readable})
        if len(docs) > 40:
            raise ToolError("This prototype indexes at most 40 matching documents per Drive SOP folder.")
        if not listing.get("nextPageToken"):
            break
        params["pageToken"] = listing["nextPageToken"]

    limit = asyncio.Semaphore(4)
    async def fetch(item: JSON) -> list[JSON]:
        async with limit:
            doc = await gateway.workspace("GET", f"{DOCS}/{path_id(item['id'])}", params={"includeTabsContent": "true"})
        content = "".join(textual_content(doc.get("tabs", doc.get("body", {})))).strip()
        chunks = [content[i:i + 1200] for i in range(0, min(len(content), 120000), 1200)]
        return [{"id": f"{item['id']}#{index + 1}", "title": item["name"], "url": item.get("webViewLink") or
                 f"https://docs.google.com/document/d/{path_id(item['id'])}/edit", "kind": item["kind"],
                 "appliance": item["appliance"], "text": chunk, "linkReadable": item["linkReadable"]} for index, chunk in enumerate(chunks) if chunk.strip()]
    return [p for group in await asyncio.gather(*(fetch(item) for item in docs)) for p in group]


async def booking_policy(gateway: Gateway, appliance: str) -> JSON:
    for kind in ("warranty", "sop"):
        passages = await drive_passages(gateway, (appliance, kind), public_only=True)
        matches = rank(passages, appliance, kind, f"{appliance} {kind} service")
        if matches:
            source = matches[0]
            doc_id = source["id"].split("#", 1)[0]
            if not re.fullmatch(r"[A-Za-z0-9_-]+", doc_id):
                raise ToolError("The retrieved policy has no valid Drive document ID.")
            # A renamed source may have a caller's name in its title. Publish only a controlled label.
            allowed = {"warranty": ("warranty intake", "warranty policy"),
                       "sop": ("cooling triage", "temperature triage", "cycle triage", "service procedure", "service SOP")}
            names = {f"{appliance} {label}".casefold() for label in allowed[kind]}
            title = source["title"] if source["title"].casefold() in names else f"{appliance} {kind.upper() if kind == 'sop' else 'warranty policy'}"
            return {"documentId": doc_id, "title": title, "url": f"https://docs.google.com/document/d/{doc_id}/edit",
                    "appliance": appliance, "kind": kind, "sourceMode": "google-drive-docs", "proofAccess": "public"}
    raise ToolError("No link-readable appliance warranty or SOP was verified in the configured Drive folder.")


async def search(gateway: Gateway, appliance: str, kind: str, query: str) -> JSON:
    question = " ".join([appliance, kind, query]).strip()
    if os.getenv("VERTEX_SEARCH_DATA_STORE_ID"):
        project = required_id("GOOGLE_CLOUD_PROJECT")
        store = required_id("VERTEX_SEARCH_DATA_STORE_ID")
        location = os.getenv("VERTEX_SEARCH_LOCATION", "global")
        if location not in {"global", "us", "eu"}:
            raise ToolError("VERTEX_SEARCH_LOCATION must be global, us, or eu.")
        host = ("" if location == "global" else location + "-") + "discoveryengine.googleapis.com"
        resource = f"projects/{project}/locations/{location}/collections/default_collection/dataStores/{store}"
        data = await gateway.request("POST", f"https://{host}/v1/{resource}/servingConfigs/default_search:search",
            headers={"Authorization": "Bearer " + await gateway.vertex_token()},
            body={"query": question, "pageSize": 3, "contentSearchSpec": {"snippetSpec": {"returnSnippet": True}}})
        sources: list[JSON] = []
        for hit in data.get("results", []):
            doc = hit.get("document", {})
            metadata = doc.get("derivedStructData", {})
            snippets = [s["snippet"] for s in metadata.get("snippets", [])
                        if s.get("snippet") and s.get("snippet_status", s.get("snippetStatus", "SUCCESS")) == "SUCCESS"]
            if snippets:
                sources.append({"id": doc.get("id") or hit.get("id"), "title": metadata.get("title", "Indexed document"),
                                "excerpt": unescape(re.sub("<[^>]+>", "", " ".join(snippets)))[:1800],
                                "url": metadata.get("link", "")})
        source_mode = "vertex-ai-search"
    elif os.getenv("GOOGLE_DRIVE_SOP_FOLDER_ID"):
        matches = rank(await drive_passages(gateway, (appliance, kind)), appliance, kind, query)
        sources = [{"id": p["id"], "title": p["title"], "excerpt": p["text"], "url": p["url"]} for p in matches]
        source_mode = "google-drive-docs"
    elif os.getenv("VYLKOR_SOP_DIR"):
        return local_search(appliance, kind, query, custom=True)
    else:
        raise ToolError("Configure a Drive SOP folder, Vertex data store, or VYLKOR_SOP_DIR for live grounding.")
    if not sources:
        raise ToolError("No indexed SOP passage matched this request.")
    return {"appliance": appliance, "kind": kind, "query": question, "sources": sources, "sourceMode": source_mode,
            "proofAccess": "public" if source_mode == "google-drive-docs" and matches[0].get("linkReadable") else "owner"}

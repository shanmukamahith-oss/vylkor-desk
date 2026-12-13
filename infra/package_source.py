"""Build an explicit Docker-context manifest without uploading ignored workspace files."""
import subprocess
import sys
import tarfile
from pathlib import Path

root = Path(__file__).resolve().parents[1]
tracked = set(subprocess.check_output(["git", "ls-files", "-z"], cwd=root).decode().split("\0"))
fixed = {"Dockerfile", ".dockerignore", "requirements.txt", "requirements-runtime.lock",
         "frontend/index.html", "frontend/package.json", "frontend/package-lock.json",
         "frontend/tsconfig.json", "frontend/vite.config.ts", "frontend/public/vylkor-audio.js",
         "frontend/public/vylkor-mark.svg", "frontend/public/information.css", "frontend/public/service-kitchen.jpg",
         "frontend/public/privacy/index.html", "frontend/public/terms/index.html", "mcp-servers/vylkor_mcp/catalog/policies.json"}
if missing := fixed - tracked:
    sys.exit(f"Missing tracked build inputs: {sorted(missing)}")
paths = set(fixed)
for name in tracked:
    if not name:
        continue
    path = Path(name)
    if (path.parent in (Path("backend"), Path("mcp-servers/vylkor_mcp")) and path.suffix == ".py"
        or path.parent == Path("frontend/src") and path.suffix in {".ts", ".tsx", ".css"}
        or path.parent == Path("frontend/src/iot") and path.suffix in {".ts", ".tsx", ".css", ".ino", ".java"}):
        paths.add(name)
with tarfile.open(sys.argv[1], "w:gz") as out:
    for name in sorted(paths):
        src = root / name
        if src.is_symlink() or not src.is_file():
            sys.exit(f"Expected a regular source file: {name}")
        out.add(src, arcname=name)

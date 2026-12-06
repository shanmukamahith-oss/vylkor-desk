"""Authorize one desktop owner and keep Google's offline grant in Secret Manager."""
from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import secrets
import subprocess
import time
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx

PREFIX = "vylkor-"
SCOPES = ["openid", "email", "https://www.googleapis.com/auth/drive.file",
          "https://www.googleapis.com/auth/calendar.app.created", "https://www.googleapis.com/auth/gmail.send"]
ROOT = Path(__file__).resolve().parents[1]


class Vault:
    def __init__(self, project: str, account: str):
        self.project, self.account = project, account
        self.cmd = ["gcloud", "--quiet", f"--project={project}", f"--account={account}"]

    def run(self, args: list[str], value: bytes | None = None) -> bytes:
        return subprocess.run(self.cmd + args, input=value, stdout=subprocess.PIPE, check=True).stdout

    def names(self) -> set[str]:
        return set(self.run(["secrets", "list", "--format=value(name.basename())"]).decode().split())

    def read(self, name: str) -> str:
        return self.run(["secrets", "versions", "access", "latest", "--secret="+PREFIX+name]).decode().strip()

    def put(self, name: str, value: str) -> None:
        full = PREFIX + name
        if full not in self.names():
            self.run(["secrets","create",full,"--replication-policy=automatic","--labels=app=vylkor-desk"])
        previous = self.run(["secrets","versions","list",full,"--filter=state:ENABLED","--format=value(name.basename())"]).decode().split()
        if not previous or not hmac.compare_digest(self.read(name).encode(),value.encode()):
            self.run(["secrets","versions","add",full,"--data-file=-"],value.encode())
        self.run(["secrets", "add-iam-policy-binding",full,"--role=roles/secretmanager.secretAccessor",
                  f"--member=serviceAccount:vylkor-runtime@{self.project}.iam.gserviceaccount.com","--format=none"])


def desktop_client(project: str, supplied: str | None) -> dict[str, str]:
    candidates = [Path(supplied)] if supplied else sorted(
        (Path.home()/"Downloads").glob("client_secret*.json"), key=lambda p:p.stat().st_mtime, reverse=True)
    for path in candidates:
        try:
            data = json.loads(path.read_bytes()).get("installed", {})
        except (OSError, ValueError, AttributeError):
            continue
        if data.get("project_id") == project and data.get("client_id") and data.get("client_secret"):
            return data
    raise SystemExit("Download the desktop OAuth client JSON from the confirmed project's Google Auth Platform Clients page.")


def authorize(vault: Vault, client: dict[str, str], port: int) -> None:
    state, verifier = secrets.token_urlsafe(32), secrets.token_urlsafe(55)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    result: dict[str, str] = {}
    class Callback(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            path = urlsplit(self.path)
            if path.path == "/start":
                self.send_response(302)
                self.send_header("Location", url)
                self.send_header("Cache-Control","no-store")
                self.end_headers()
                return
            q = parse_qs(path.query)
            if path.path != "/callback" or not hmac.compare_digest(q.get("state", [""])[0], state):
                self.send_error(404)
                return
            result.update({k:q[k][0] for k in ("code","error") if k in q})
            self.send_response(200)
            self.send_header("Content-Type","text/html; charset=utf-8")
            self.send_header("Referrer-Policy","no-referrer")
            self.send_header("Cache-Control","no-store")
            self.end_headers()
            self.wfile.write(b"<!doctype html><meta charset=utf-8><title>Vylkor Desk authorization</title>"
                             b"<script>history.replaceState({},'', '/authorized')</script>"
                             b"<p>Google returned the Vylkor Desk authorization response. You can close this tab.</p>")
        def log_message(self, format: str, *args: object) -> None:
            pass
    with HTTPServer(("127.0.0.1",port),Callback) as server:
        local = f"http://127.0.0.1:{server.server_port}"
        callback = local+"/callback"
        url = "https://accounts.google.com/o/oauth2/v2/auth?"+urlencode({
            "client_id":client["client_id"],"redirect_uri":callback,"response_type":"code",
            "scope":" ".join(SCOPES),"access_type":"offline","prompt":"consent","state":state,
            "code_challenge":challenge,"code_challenge_method":"S256","login_hint":vault.account})
        print("Open in the confirmed owner's Chrome profile: "+local+"/start", flush=True)
        server.timeout=1
        deadline=time.monotonic()+1800
        while not result and time.monotonic()<deadline:
            server.handle_request()
    if "code" not in result:
        raise SystemExit("Owner authorization was declined or timed out.")
    with httpx.Client(timeout=20) as http:
        response=http.post("https://oauth2.googleapis.com/token",data={"grant_type":"authorization_code",
            "client_id":client["client_id"],"client_secret":client["client_secret"],"redirect_uri":callback,
            "code":result["code"],"code_verifier":verifier})
        if response.status_code!=200:
            raise SystemExit(f"Google token exchange failed (HTTP {response.status_code}).")
        grant=response.json()
        granted=set(grant.get("scope","").split())
        if not grant.get("refresh_token") or not set(SCOPES[2:]).issubset(granted):
            raise SystemExit("Google did not grant offline access to all three required Workspace scopes. Run authorization again and select each requested permission.")
        identity=http.get("https://openidconnect.googleapis.com/v1/userinfo",headers={"Authorization":"Bearer "+grant["access_token"]}).raise_for_status().json()
        if identity.get("email","").casefold()!=vault.account.casefold() or identity.get("email_verified") is not True:
            raise SystemExit("Google returned a different owner account. No secrets were installed.")
    for suffix,value in (("workspace-client-id",client["client_id"]),("workspace-client-secret",client["client_secret"]),
                         ("workspace-refresh-token",grant["refresh_token"])):
        vault.put(suffix,value)
    print("Verified Google owner and stored the offline grant in the confirmed project's Secret Manager.")


def initialize_runtime(vault: Vault) -> None:
    names = vault.names()
    key_path = ROOT / ".local" / "operator-key"
    key_path.parent.mkdir(exist_ok=True)
    if PREFIX + "operator-key" in names:
        key = vault.read("operator-key")
        if key_path.exists() and not hmac.compare_digest(key, key_path.read_text().strip()):
            raise RuntimeError("Local operator key differs from the project. Reconcile it before continuing.")
    else:
        key = key_path.read_text().strip() if key_path.exists() else secrets.token_urlsafe(32)
    if not key_path.exists():
        with os.fdopen(os.open(key_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as out:
            out.write(key)
    vault.put("operator-key", key)
    email = vault.read("supervisor-email") if PREFIX + "supervisor-email" in names else vault.account
    vault.put("supervisor-email", email)


def main() -> None:
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project",required=True);parser.add_argument("--account",required=True)
    parser.add_argument("--client");parser.add_argument("--port",type=int,default=0)
    args=parser.parse_args()
    vault = Vault(args.project,args.account)
    if args.client:
        client = desktop_client(args.project, args.client)
    elif {"vylkor-workspace-client-id", "vylkor-workspace-client-secret"}.issubset(vault.names()):
        client = {"client_id": vault.read("workspace-client-id"), "client_secret": vault.read("workspace-client-secret")}
    else:
        client = desktop_client(args.project, None)
    authorize(vault, client, args.port)
    initialize_runtime(vault)


if __name__=="__main__":
    main()

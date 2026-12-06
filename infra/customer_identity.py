"""Bind the public GIS client identifier and an independent private cookie signing key."""
import argparse
import re
import secrets

from workspace_auth import Vault


def configure(vault: Vault, client_id: str) -> None:
    project_number = vault.run(["projects", "describe", vault.project, "--format=value(projectNumber)"]).decode().strip()
    if not re.fullmatch(re.escape(project_number) + r"-[a-z0-9]+\.apps\.googleusercontent\.com", client_id):
        raise SystemExit("Provide a web client ID from the selected Google Cloud project.")
    vault.put("identity-client-id", client_id)
    if "vylkor-session-signing-key" not in vault.names():
        vault.put("session-signing-key", secrets.token_urlsafe(48))
    else:
        vault.put("session-signing-key", vault.read("session-signing-key"))
    print("Customer web identity and session signing credentials are configured in Secret Manager.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--account", required=True)
    parser.add_argument("--project", required=True)
    parser.add_argument("--client-id", required=True)
    args = parser.parse_args()
    configure(Vault(args.project, args.account), args.client_id)

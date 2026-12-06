"""A real loopback callback must exchange its code after the HTTP listener exits."""
import json
import threading
import time
from urllib.parse import parse_qs, urlsplit

import httpx

from infra import workspace_auth as auth


def test_loopback_consent_exchanges_code_and_installs_verified_scopes(monkeypatch):
    written = {}
    account = "test@example.com"
    class Vault:
        def __init__(self):
            self.account = account
        def put(self, key, value):
            written[key] = value
    def google(request):
        if request.url.path == "/token":
            params = parse_qs(request.content.decode())
            assert params["code"] == ["test-authorization-code"]
            assert "code_verifier" in params
            return httpx.Response(200, json={"access_token":"test-access", "refresh_token":"test-offline",
                                             "scope":" ".join(auth.SCOPES)})
        return httpx.Response(200, json={"email":account,"email_verified":True})
    real_client = httpx.Client
    monkeypatch.setattr(auth.httpx, "Client", lambda **kw: real_client(transport=httpx.MockTransport(google), **kw))
    ports = []
    server_type = auth.HTTPServer
    def server(*args):
        instance = server_type(*args)
        ports.append(instance.server_port)
        return instance
    monkeypatch.setattr(auth, "HTTPServer", server)
    errors = []
    def run():
        try:
            auth.authorize(Vault(), {"client_id":"test-id","client_secret":"test-client"}, port=0)
        except BaseException as exc:
            errors.append(exc)
    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    with real_client(timeout=2, trust_env=False) as client:
        for _ in range(100):
            if ports: break
            time.sleep(.01)
        root = f"http://127.0.0.1:{ports[0]}"
        start = client.get(root+"/start")
        params = parse_qs(urlsplit(start.headers["location"]).query)
        assert params["login_hint"] == [account] and params["code_challenge_method"] == ["S256"]
        assert client.get(root+"/callback", params={"state":"wrong","code":"invalid"}).status_code == 404
        final = client.get(root+"/callback", params={"state":params["state"][0],"code":"test-authorization-code"})
        assert final.is_success and "test-authorization-code" not in final.text
    thread.join(4)
    assert not thread.is_alive() and not errors
    assert set(written) == {"workspace-client-id","workspace-client-secret","workspace-refresh-token"}

"""Read-only check of the customer application's public entry and private API boundaries."""
import argparse
import json
import re

import httpx


def check(base_url: str) -> dict:
    with httpx.Client(base_url=base_url.rstrip("/"), timeout=20, follow_redirects=True) as http:
        page = http.get("/").raise_for_status()
        assert "Vylkor" in page.text
        js = re.search(r'src="(/assets/[^"]+\.js)"', page.text)
        assert js and http.get(js.group(1)).raise_for_status().content
        health = http.get("/api/health").raise_for_status().json()
        assert health["ok"] and health["storage"] == "firestore"
        me = http.get("/api/me").raise_for_status()
        identity = me.json()
        assert identity["user"] is None and identity["clientId"].endswith(".apps.googleusercontent.com")
        assert identity["nonce"] and identity["csrfToken"]
        assert all(x in me.headers["set-cookie"].lower() for x in ["httponly", "secure", "samesite=lax"])
        assert http.get("/api/me/tickets").status_code == 401
        assert http.post("/api/sessions", json={}, headers={"X-CSRF-Token":identity["csrfToken"]}).status_code == 401
        assert http.get("/api/supervisor/inbox").status_code in {401,403}
        assert http.get("/device-node").raise_for_status().text == page.text
        assert http.get("/api/devices").status_code == 401
        assert http.get("/api/supervisor/phone-calls").status_code in {401,403}
        assert http.post("/mcp", json={"jsonrpc":"2.0","id":1,"method":"tools/list"}).status_code == 401
        hotline = http.get("/api/phone").raise_for_status().json()["hotline"]
        assert hotline is None or re.fullmatch(r"\+1[2-9][0-9]{9}", hotline)
        return {"deviceCompanion":True,"privateDeviceAndPhoneActivity":True,"mcpRequiresServiceCredential":True,"hotline":hotline,"health":health, "customerSignIn":True, "secureChallengeCookie":True,
                "privateHistoryAndCallsRequireLogin":True, "privateSupervisorInbox":True}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base_url")
    print(json.dumps(check(parser.parse_args().base_url), indent=2))

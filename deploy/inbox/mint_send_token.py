"""Make gmail-send.token: permission to send as phoebe-bot@, and nothing else.

Run on a laptop, in the folder holding google-client.json:
    python mint_send_token.py
Open the link in a private window and sign in as phoebe-bot@redeemercolorado.com.
"""
from pathlib import Path

from google_auth_oauthlib.flow import InstalledAppFlow

SCOPES = ["https://www.googleapis.com/auth/gmail.send", "openid",
          "https://www.googleapis.com/auth/userinfo.email"]

flow = InstalledAppFlow.from_client_secrets_file("google-client.json", SCOPES)
creds = flow.run_local_server(port=0, open_browser=False, access_type="offline", prompt="consent")
out = Path("gmail-send.token")
out.write_text(creds.to_json())
out.chmod(0o600)
print(f"Saved {out}. Copy it to /volume2/docker/hermes/secrets/ (hermes:users, mode 600).")

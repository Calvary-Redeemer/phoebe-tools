# gmail: info@ triage (Job C)

Not an MCP server, on purpose. info@ mail and voicemail notices can contain member
information, which must not reach the hosted AI model, so Phoebe in chat has **no mail
tool**. A scheduled script sorts new mail with fixed rules (`triage.py`) and posts
one line per email that needs someone to act (what to do, and when it arrived). The rest is
only counted. No sender, subject, or text.

- Token: `/opt/secrets/gmail.token`, scope `gmail.readonly`. A token that can do more is refused.
- State: `phoebe-state/cache/inbox_seen.json` (Gmail message IDs only).
- Settings (optional): `phoebe-state/inbox.yaml`

```yaml
open_as: you@example.org       # account that "open" links use; no links without it
mentions:                      # added to that category's line
  pastoral: "<@U…>"
keywords:                      # added to the built-in words
  building: ["rent the sanctuary"]
senders:                       # an address or domain that always means this category
  cfc: ["example.org"]
  voicemail: ["voicemail.example.com"]
```

Trial run with numbers only, remembering nothing:
`python -m servers.gmail.inbox_job --counts --days 30`

Replies (Phase 2) are not built: they need `gmail.modify` and the ✅ gate.

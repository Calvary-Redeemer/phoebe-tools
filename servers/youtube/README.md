# youtube: Sunday's stream (Job E)

Not an MCP server: a scheduled script, with no AI. Steps, each with only its own credentials:

1. `servers.pco.sunday_facts` (Planning Center token): passage, title, preacher, series.
2. `servers.youtube.transcribe` (no credentials): Sunday's recording to text, on the NAS. The
   text never leaves the NAS and is never posted.
3. `servers.youtube.stream_job` (YouTube token): proposes title, description, thumbnail, and
   posts the preview with chapters and clip times.
4. `servers.youtube.approved`: publishes after a ✅ (run by `phoebe-approvals.sh`).

Chapters and clips come from fixed rules (`chapters.py`), so there is no written summary.

Settings in conventions.yaml:

```yaml
youtube:
  channel_id: "UC…"      # the church's channel; anything else is refused
  link: "https://…"      # sermon page, added to the description
  footer: |              # service times and address
    Sundays at …
approvals:
  kinds:
    youtube_video: true
```

Optional: `phoebe-state/youtube/background.png` behind the thumbnail's text.

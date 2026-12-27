# Job H: sermon slides and questions on the ChurchCo website

**Not deployed.** Built Dec 23, 2026; the editor steps are tested only against stand-in pages.

An elder saves the week's Canva exports in **Sermon Website Uploads** (Elders and Tech shared
drive). Put the Sunday's date in each name: `1-3-27 slides.pdf`, `1-3-27 questions.docx`
(`2027-01-03` works too). A file without a clear date is not used, and Phoebe says so.
Phoebe posts what she found; a ✅ on that post publishes it.

ChurchCo refuses a PDF over 150 MB. Upload the Canva export whatever its size: up to 400 MB,
the job uploads a shrunken copy (`servers/churchco/shrink.py`) and says so in the post. The
file in the folder is not changed.

| Part | Where | Holds |
|---|---|---|
| `servers/churchco` (worker, site, drive) | `phoebe-website` container | ChurchCo login, Drive key |
| `servers/pco/website_heading.py`, `servers/website/intake.py` | Hermes, `phoebe-website.sh` | PCO token for the first; nothing for the second |

## Deploy, in this order
1. Pull the code on the NAS. (Before the setting in step 4: older code rejects the new kind,
   which would stop every ✅.)
2. `website-secrets/` (700, hermes): `drive-sa.json` (there since Dec 23) and `churchco.env`
   with `CHURCHCO_EMAIL` and `CHURCHCO_PASSWORD`.
3. Make `data/phoebe-state/website` and `data/phoebe-state/approvals/approved` as hermes, add
   `compose.yaml`'s service, then `docker compose build phoebe-website && docker compose up -d phoebe-website`.
4. Check, changing nothing:
   `docker exec phoebe-website python -m servers.churchco.worker --check`
5. Test-page run (below). It publishes, so it needs `website_sermon: true` under
   `approvals.kinds` in `conventions.yaml`. Then install `phoebe-website.sh` and create the job.

Off switch: `website_sermon: false`, or `docker compose stop phoebe-website`. The container
reads the setting before every publish; if `conventions.yaml` is saved as a new file, it
restarts itself to see it (confirm that on the NAS with `docker ps` after an edit).

## Still to prove on the real editor (the test page)
- Nothing autosaves before Save is pressed, and Save publishes at once on a published page.
- What the media picker does after an upload.
- Typing into a heading, and Duplicate / Delete in Layers view.
- The folder is found by name by the service account.
- A real questions export reads correctly (a PDF one especially).

For the test, give `/phoebe-test` a "Sermon Slides" button and the two heading blocks, point a
copy of `pages.yaml` at it for all three pages, and set `WEBSITE_PAGES_FILE`. It is a draft,
so the public-page checks need it published for the run.

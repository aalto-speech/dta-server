# Where the data lives (and how to get it off the server)

Everything the app stores — the SQLite database, the uploaded audio recordings, and the
model weights — lives in **podman named volumes** on the server. This page says exactly
where those volumes are on disk, and gives copy-paste commands for downloading data to
your own machine.

## Storage layout

Servers use a dedicated **500 GB block volume** mounted at `/srv/dta-storage`, and
rootless podman's whole storage tree (images **and** named volumes) lives on it via
`~/.config/containers/storage.conf`:

```ini
[storage]
driver = "overlay"
graphroot = "/srv/dta-storage/containers/storage"
```

Production was migrated 2026-08-02 (the 80 GB root disk cannot hold the ~10 GB inference
image + ~16 GB weights + growing audio). Staging should get the same volume + config —
setup steps in [SETUP.md](./SETUP.md#big-storage-volume). On a server that has *not* been
migrated, volumes are under the podman default `~/.local/share/containers/storage` —
which is why you should resolve paths with `podman volume inspect` (below) instead of
hardcoding them.

## What is stored where

| Data                  | Inside the container       | Host path (production)                                                    |
| --------------------- | -------------------------- | ------------------------------------------------------------------------- |
| SQLite database       | `/data/dta.db` (+ `-wal`, `-shm` sidecars) | `/srv/dta-storage/containers/storage/volumes/dta_database/_data/dta.db`   |
| Audio recordings      | `/data/audio/<user-guid>/<audio-id>.wav`   | `/srv/dta-storage/containers/storage/volumes/dta_database/_data/audio/…`  |
| App log files         | `/data/logs`               | `/srv/dta-storage/containers/storage/volumes/dta_database/_data/logs`     |
| Model weights (~16 GB)| `/weights`                 | `/srv/dta-storage/containers/storage/volumes/asa-weights/_data`           |
| Caddy access logs     | `/var/log/caddy`           | `/srv/dta-storage/containers/storage/volumes/caddy-logs/_data`            |

Each assessment row in the database stores the `audio_path` of its recording, so
`assessments.csv` + the `audio/` tree together are the full dataset.

> [!IMPORTANT]
> `assessments.csv` gained two columns in v1.2.0: `content_relevance`
> (`on_topic` / `partial` / `off_topic`) and `content_confidence`. They record whether the
> answer addressed the task it was given, which is what separates a low score from a
> recording that should be excluded from analysis. **`NULL` means the check did not run**
> (rows imported from the old study, the judge disabled, or the judge failing open) — it
> does **not** mean the answer was on topic, so filter on the value, never on falsiness.
>
> **The verdict is a flag, not a fact, and it is not validated.** Measured on the
> production GPU it tracks answer length and ASR quality as much as topic: the same
> on-topic content scores p(bad)=0.59 at three words and 0.02 at twenty. So it misfires
> on short, heavily accented or ASR-mangled answers — which is what A1 speech looks like.
> Do not drop `off_topic` rows without looking at them; the scores are real (v1.2.0 zeroed
> them, v1.3.0 does not), so comparing the score against the flag is how you find the
> false positives.

Two more columns arrived in v1.3.0. `users.current_cefr_level` is the level a learner
moved themselves to from the profile screen, and `users.cefr_level` remains their
**onboarding self-assessment**, never overwritten — the pair is the only record of how
well people judge their own Finnish. `NULL` in `current_cefr_level` means "never moved",
so cohort membership is `COALESCE(current_cefr_level, cefr_level)`. Every change, plus the
starting level, is in `user_cefr_history`.

`feedback` gained `updated_at` and a uniqueness rule: one row per
`(guid, assessment_id, type)`, so a learner who changed their mind is one final answer
rather than a keystroke log. `created_at` is when they first answered, `updated_at` when
they settled. Rows for `comparison_ui` / `overall_experience` carry no `assessment_id` and
are not deduplicated.

`user_tokens` arrived in v1.7.0: a hash of each user's access token. It is not research data,
so `export_server_data.sh` leaves it out by default.

`user_events` arrived in v1.5.0: one row per in-app behaviour event from `POST /events`,
such as a panel or modal opened or closed, a mic button tap, how far a panel was scrolled,
or an assessment session starting or ending. [USER_EVENTS.md](./USER_EVENTS.md) lists every
event and its properties. The export script writes it as `user_events.csv`. Before
analysing it:

- `properties` is a JSON object stored as text, so that CSV column holds JSON. Parse it.
- `occurred_at` is the **device** clock and `received_at` the server's. Phones drift, so
  compare the two before trusting fine-grained timing.
- No rows for a user means nothing was recorded, not that they did nothing. Only app
  versions that send events produce rows, and only from v1.5.0 on. Events that fail
  validation are dropped and logged on the server.
- How long each panel stayed open is the `user_event_durations` view. A `NULL`
  `closed_at` / `duration_ms` means the closing event never arrived (the app was killed,
  or the event was dropped), not a zero duration. The export script writes it as
  `user_event_durations.csv`, computed from `user_events` at export time, so the two
  files always agree. On a database snapshot (below), query it directly:
  `sqlite3 -csv -header dta-snapshot.db "SELECT * FROM user_event_durations"`.
- Deleting a user deletes their events with them, like their assessments.

The portable way to find any volume's host path (works on every server, staging or
production, migrated or not):

```bash
podman volume inspect -f '{{.Mountpoint}}' dta_database
```

> [!NOTE]
> Rootless podman maps the container's root user to the login user, so all of these files
> are owned by `ubuntu` on the host — `scp`/`rsync` work directly, no sudo needed.
> (Audio files are mode `600`, still readable by their owner `ubuntu`.)

## Downloading data to your machine

Run these **from your own computer** (same SSH key you use to log in).

**Everything at once** — `export_server_data.sh` exports the CSVs **and** the recordings
into one folder (`audio/` beside the CSVs), so a single `scp -r` gets the complete dataset:

```bash
ssh -i ~/.ssh/keyname.pem ubuntu@<server-ip> '~/export_server_data.sh --out-dir /tmp/dta_export'
scp -i ~/.ssh/keyname.pem -r ubuntu@<server-ip>:/tmp/dta_export ./
```

Useful flags: `--no-audio` (CSVs only), `--prune-audio` (see below), `--table NAME`
(a table or a view, such as `user_event_durations`).

**Moving recordings off the server** (`--prune-audio`) — when your own storage is the
archive of record and the server should not keep old copies:

```bash
ssh -i ~/.ssh/keyname.pem ubuntu@<server-ip> \
    '~/export_server_data.sh --out-dir /tmp/dta_export --prune-audio'
scp -i ~/.ssh/keyname.pem -r ubuntu@<server-ip>:/tmp/dta_export ./
ssh -i ~/.ssh/keyname.pem ubuntu@<server-ip> 'rm -rf /tmp/dta_export'   # after verifying the copy
```

Each file is deleted from the server **only after it transferred successfully**
(`rsync --remove-source-files`), so an interrupted run never loses a recording. The
database rows stay — `assessments.audio_path` then points at a file that lives only in
your archive, which is fine for the app (it never reads recordings back after scoring)
but means **the archive is the only copy: back it up**.

The script also reports data-protection cross-checks on every run: unhandled deletion
requests in `user_requests`, **completed deletions and the GUIDs they name**, deletions
recorded as completed whose user row is still present (an erase that did not finish), and
audio directories whose GUID is no longer in the `users` table.

The completed-deletion list is the one to act on. Since v1.4.0 a successful `DELETE
/users` leaves a row in `user_requests` holding the GUID, the time and the number of
recordings removed — and nothing else about the person. That row is the only thing that
outlives them, and it exists for exactly one job: the data was already in the archive
copies you downloaded before the request was made, and this is what tells you which GUIDs
in those copies you may no longer use. Before v1.4.0 nothing was recorded, because the
table's foreign key to `users` cascaded the row away with the very deletion it described.

> [!IMPORTANT]
> **Deleting a user deletes their recordings on the server, but not in your archive.**
> `DELETE /users` erases `audio/<guid>/` along with the database rows (since v1.1.2 —
> before that it removed rows only, so servers may still hold orphaned audio from older
> deletions; the export script reports those). Copies you have already downloaded are
> outside the server's reach: when you action a deletion request, delete that GUID's
> recordings from **every archive copy** by hand.

**The SQLite database itself** — do **not** just `scp dta.db` while the app is running:
recent writes may still sit in the `-wal` sidecar and you'd get a stale or torn copy.
Take a consistent snapshot first:

```bash
ssh -i ~/.ssh/keyname.pem ubuntu@<server-ip> \
    'sqlite3 "$(podman volume inspect -f "{{.Mountpoint}}" dta_database)/dta.db" ".backup /tmp/dta-snapshot.db"'
scp -i ~/.ssh/keyname.pem ubuntu@<server-ip>:/tmp/dta-snapshot.db ./
```

**Audio recordings** (incremental — re-running only fetches new files):

```bash
rsync -avz -e "ssh -i ~/.ssh/keyname.pem" \
    ubuntu@<server-ip>:"$(ssh -i ~/.ssh/keyname.pem ubuntu@<server-ip> podman volume inspect -f '{{.Mountpoint}}' dta_database)/audio/" \
    ./dta-audio/
```

(If that nested ssh feels awkward, just resolve the path once on the server and paste it.)

> [!WARNING]
> The database and the recordings are **research data about identifiable speech**.
> Download only to machines covered by the project's data management plan, and delete
> local copies when done. This is the same rule as for any DigiTala participant data.

## Backups

One-off pre-migration snapshot (old 0–5 database, all audio to that date, Caddy logs,
CSV export) is kept on production at:

```
/srv/dta-storage/backups/pre-v1.1.1/
```

There is **no automatic backup job yet** — until one exists, take a manual snapshot
(CSV export + `.backup` + audio rsync, exactly the commands above) before risky
operations and periodically for safekeeping.

# Import Silent UGC inputs

Run from the repository root in the backend virtual environment with PostgreSQL, storage and FFmpeg configured. Use one writer per manifest. Keep the JSON private because it includes source names, observations and licensing evidence.

```sh
root=/Users/abhinav/Desktop/reel-templates/ugc
python -m app.ugc.import_folder "$root"
```

The default dry run validates files locally and writes `$root/ugc-manifest.json`. It reads the database without registering assets. Use `--manifest /private/path/review.json` on every command to keep the file elsewhere. Use `--creators-only` or `--reactions-only` to limit any command.

- Put JPG, JPEG, PNG or WebP portraits under `creators/`. Use a unique creator key for each new person. The CLI attaches the actual portrait UUID on import.
- Put MP4, MOV or WebM videos under `reactions/` or directly at the root. Both categorized directories support subfolders.
- SHA-256 identifies each entry. Renames keep reviews. Changed content gets a fresh entry without rights. Absent files stay in the manifest and are ignored. Resolve a creator key collision manually.

## Review new material

1. Have Codex inspect each portrait and sample each video locally, including transitions. Complete `metadata` using the [operator schemas](../app/ugc/library.py). Separate observable identity details from suggested creative positioning. Describe the gesture sequence in order, note overlay positions and limitations in quality, and flag uncertain footage by keeping `reviewed` false.
2. Pick a continuous reaction with a payoff, usually three seconds. Set `start_ms` and `end_ms` within the source, spanning 2–45 seconds. Set `caption_y` between 0.18 and 0.65. Put alternate ranges in `candidates` as objects with start_ms, end_ms and reason. Only the main range is used. The original stays intact. The preview starts at zero in the trimmed file.
3. Check the consolidated pending list. Record accurate `source` and `rights.license_reference`. Confirm visual analysis, preview, frame transfer, generation, fal transfer and, for reactions, identity replacement separately. Record applicable restrictions using [Permissions](../app/media_library/schemas.py). Never enable direct rendering for these inputs. Leave unconfirmed grants unset or false. Set `reviewed` to true only after review.
4. Rerun the dry run, then apply new entries. Correct failed files and repeat the command. Each file commits independently. Failures exit 1. Pending entries remain unregistered. No command submits a generation request.

```sh
python -m app.ugc.import_folder "$root" --dry-run
python -m app.ugc.import_folder "$root" --apply
```

## Enrich existing assets separately

Edit only descriptive metadata, run the dry run and inspect the printed before/after values. Set `reviewed` to true for approved entries. Apply only existing edits with the second command below. A changed proposal requires another dry run. If the registered metadata has changed, prepare a fresh manifest under a different filename and reconcile the edits there.

```sh
python -m app.ugc.import_folder "$root" --dry-run
python -m app.ugc.import_folder "$root" --apply --enrich
```

Creator edits use the existing versioning path and wait for active generation. Reference edits update the UGC annotation in place. Original acquisition fingerprints, evidence snapshots, stored objects, grants and historical requests stay intact. Changing portraits or segment boundaries is outside enrichment.

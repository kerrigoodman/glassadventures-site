# Glass Adventures nightly website sync

Branch `tools` holds the sync script. Branch `main` is the live website: Porkbun Static
Hosting publishes `main` automatically through GitHub Connect, so a push to `main` is live.

Source of truth: the "Glass Adventures Inventory" artifact
(slug `bc699770-ebc8-450f-850f-42fe50e095d6`), database collection `pieces`, photos and reels
stored as that artifact's assets (asset id = the 32-character id in the piece data).

## Steps each night

1. Clone `main` into `site/` and the `tools` branch into `tools/`.
2. Read every document in `pieces` with the artifacts `db_list` tool (limit 1000, follow
   `nextCursor`). Save them as `pieces.json`: a JSON list of `{"id": ..., "data": {...}}`
   copied exactly from the tool output. If the read fails or returns no documents, stop:
   never rebuild the site from empty data.
3. `python3 -I tools/build_collection.py missing --site site --pieces pieces.json`
   lists the photos and reels the site doesn't have yet.
4. For each listed id, fetch it with the artifacts `read_asset` tool (`max_bytes` 4194304;
   files over 4 MB come in parts via `byte_offset`, then join them and check the sha256), and
   copy the saved file to `assets/<id>.<ext>` (.jpg/.png/.webp for photos, .mp4/.webm for reels).
5. `python3 -I tools/build_collection.py build --site site --pieces pieces.json --assets assets`
   - exit 3: nothing changed, stop without committing.
   - exit 2: something is missing; do not commit; report the error.
   - exit 0: check `git -C site status`, then commit and push to `main`.
     Only `collection.html`, `index.html`, `gallery.html`, `images/collection/` and `reels/`
     should change; if anything else changed, do not push.
6. Report the SUMMARY lines.

## What the script does

- Names on the website come from each piece's inventory name (`name`), falling back to `sheetName`.
- Pieces with stock (`qty` > 0) show as Available; `qty` 0 shows as Sold. Pieces with no photo are skipped.
- Story text comes from `notes`. Prices, payment links and stock numbers are never published.
- Photos: 1280 px full size plus 640 px thumbnails. Reels: H.264 MP4 plus a poster frame.
- Rewrites the shelf, counts and "Updated" date on `collection.html`, and the 4-piece preview
  between `<!-- COLLECTION:START -->` and `<!-- COLLECTION:END -->` on `index.html`.
- Gallery (`gallery.html`): updates only the items linked to an inventory piece with
  `data-piece="<inventory id>"` on their `<li>`. For each, it sets the name (`data-title` and caption),
  the story (`data-story`, from `notes`, shown in the viewer), Sold status (`qty` 0) and the reel button
  (the piece's reel, once its MP4 is on the site). The photo, category and which pieces are in the
  Gallery stay as set by hand. Items whose piece is no longer in the inventory are left unchanged.
  To link a new Gallery item, add `data-piece="<inventory id>"` to its `<li>`.
- Deletes collection photos/reels that no page references any more (recoverable from git history).

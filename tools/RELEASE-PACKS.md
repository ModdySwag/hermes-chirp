# Publishing the pack library (GitHub release)

The panel and `chirp_packs.DEFAULT_INDEX_URL` point at the `packs-v1` release of
`ModdySwag/hermes-chirp`. The index has already been generated with that base URL.

1. Confirm the index is current (regenerates bytes + sha256 for all 32 zips):

   ```
   python tools/make-pack-index.py
   ```

2. Create the release and attach every zip plus the index:

   ```
   gh release create packs-v1 packs/*.zip packs/packs.json \
       --title "chirp sound packs v1" \
       --notes "32 genre sound sets for chirp. Download from the panel: GET MORE PACKS."
   ```

3. Verify both assets are reachable (HTTP 200):

   ```
   curl -I https://github.com/ModdySwag/hermes-chirp/releases/download/packs-v1/packs.json
   curl -I https://github.com/ModdySwag/hermes-chirp/releases/download/packs-v1/8bit-rpg.zip
   ```

4. In the installed panel: Settings → PACKS → GET MORE PACKS → install one pack,
   then play a sound. This proves the whole index → download → sha → extract path.

Notes:

- Tag `packs-v1` is baked into `app/chirp_packs.py` and `packs/packs.json`. If a new
  tag is used, update `DEFAULT_INDEX_URL` and rerun the index with `--base-url`.
- GitHub release assets allow up to 2 GB each; the largest pack is under 2 MB and the
  set totals 36.9 MiB.
- The repo also carries the unpacked genre folders; the release only needs the zips
  and `packs.json`. From 0.24 onward the zips are generated artifacts and are not
  tracked in git — `python tools/make-pack-index.py` rebuilds them before an upload.

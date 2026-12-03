# chirp release checklist — 0.28.1

The publish order for a public build. Run it top to bottom and keep the outputs; every number it
asks for goes into the release body.

## 0 · Before you start

- [ ] The owner has run the local Studio and the panel and said go.
- [ ] `git status` is clean except for the release files being added.
- [ ] The version is final: `plugin.yaml` `version: 0.28.1` (About and diagnostics read it).
- [ ] `docs/screenshots/` holds current stills (`studio-sounds`, `studio-profiles`, `studio-settings`,
      `studio-packs`). Re-shoot if the UI changed.

## 1 · Gates

```powershell
cd <repo>
app\.venv\Scripts\python.exe tools\gate.py
py -3.11 -m ruff check __init__.py chirp.py chirp_dsp.py app tests tools --select F
```

Pass: `PASS: all gates`; 180 tests run (4 skip without the pack sources) with numpy 2.4.6 (one numpy-conditional test skips
when numpy is absent); ruff clean.

## 2 · Secret and PII scrub

```powershell
git grep -I -nE "AIza[0-9A-Za-z_-]{35}|AKIA[0-9A-Z]{16}|gh[pousr]_[A-Za-z0-9]{20,}|-----BEGIN [A-Z ]*PRIVATE KEY-----"
git grep -I -nE "C:[\\/]Users[\\/]|100\.(6[4-9]|[7-9][0-9]|1[01][0-9]|12[0-7])\.[0-9]+\.[0-9]+"
git log --format="%an <%ae>" | sort -u
```

Pass: no key-shaped hits; no absolute home paths in the tracked tree; commit identity is the public
one (`admin@moddys.net`). Session handoff notes (`CONTINUATION-*.md`, `AUDIT-*.md`) stay untracked —
they carry the author's local paths.

## 3 · Artifacts

Do not rebuild the pack zips for a plugin release. `packs/packs.json` is the contract the installed
panel verifies, and the `packs-v1` release is already published. Verify every zip against the index:

```powershell
$idx = Get-Content packs\packs.json -Raw | ConvertFrom-Json
foreach ($p in $idx.packs) {
    $zip = Join-Path 'packs' $p.zip
    $hash = (Get-FileHash $zip -Algorithm SHA256).Hash.ToLower()
    if ($hash -ne $p.sha256 -or (Get-Item $zip).Length -ne $p.bytes) {
        Write-Error "MISMATCH: $($p.id)"
    } else {
        "ok: $($p.id)"
    }
}
```

Pass: 32 `ok` lines and no mismatch. The index lists 32 packs; `packs-v1` carries those 32 zips plus
`packs.json` — 33 assets. If a pack folder changed, cut a new packs tag; do not rewrite `packs-v1`
and do not run `tools/make-pack-index.py` during a plugin release.

No separate source zip: the repo is the source, and GitHub generates the tag's archive; a second
~43 MB zip would duplicate the 32 pack source folders for nobody.

Record the index size and sha256 for the release body:

```powershell
Get-FileHash packs\packs.json -Algorithm SHA256
(Get-Item packs\packs.json).Length
Get-ChildItem packs\*.zip | Measure-Object Length -Sum
```

## 4 · GitHub (owner's word only)

```powershell
gh repo view ModdySwag/hermes-chirp || gh repo create ModdySwag/hermes-chirp --public --source . --push
gh repo edit ModdySwag/hermes-chirp --homepage https://moddys.net/chirp/ --description "A sound layer for Hermes" --add-topic hermes --add-topic audio --add-topic plugin

# packs-v1 already exists. Leave it alone; only check that its assets match the index.
gh release view packs-v1 --json assets --jq '.assets[].name'

# first publication only, if packs-v1 is genuinely absent:
# gh release create packs-v1 packs\*.zip packs\packs.json --title "chirp sound packs v1" --notes-file tools\RELEASE-PACKS.md

# the plugin release itself — tag and notes only; GitHub attaches the source archive
gh release create v0.28.1 --title "chirp 0.28.0" --notes-file docs\RELEASE-0.28.0.md
```

Pass: `gh release view packs-v1 --json assets` lists 33 assets (32 zips + `packs.json`), and every
asset name matches the index; the local zips verified in step 3 carry the declared hashes.
`gh release view v0.28.1` shows the release and tag `v0.28.1` exists (no assets by design — the tag
archive is the source); both URLs in `packs.json` resolve.

## 5 · Prove the release

- [ ] `hermes chirp pack list` on the installed build.
- [ ] Studio → Sound sets → Load with the default GitHub URL → 32 packs listed.
- [ ] Install one pack; sha verified; the folder lands in `<profile>\chirp-packs\<id>`.
- [ ] `hermes chirp pack rotate next` prints the next set.
- [ ] Fresh-clone proof: clone into a scratch dir, run `python tools/gate.py`, boot the Studio, hit
      `/api/state`.

## 6 · moddys.net

The product-page draft lives outside this repo (in the author's landing folder) until it is published;
the guide is in this repo at `docs/guide/index.html`.

- [ ] Owner reviews the draft and the guide locally (serve the folders, never `file://`).
- [ ] Publish the product page as `deploy/chirp/index.html` in the site tree, with `assets/` copied.
- [ ] Link it from the RACK front door as a unit (name, still, loop, `data-cta`), and from
      `/downloads/` once a binary exists.
- [ ] Upload only the changed files (`upload-site.py --only ...`), then re-fetch each URL and compare
      SHA-256 with the local copy.
- [ ] Bump `site-chrome.js?v=` on every page if the strip changed; re-run `check-site-landing.py`.

## 7 · Announce

- [ ] The `packs-v1` release body carries the asset table with `sha256:` values (from
      `gh api ... --jq '.assets[]'`); the `v0.28.1` body says the tag archive is the source.
- [ ] README's install block points at the release and the guide.
- [ ] No binary yet: the page says "install from source" and "release pending" — keep that honest
      until a signed build exists.

## Rollback

- Site: keep the previous `deploy/chirp/` (or the absent state) noted; re-upload the old index.
- Release: `gh release delete <tag> --yes --cleanup-tag` only if the tag was never announced;
  otherwise ship a new version and keep the old edition.

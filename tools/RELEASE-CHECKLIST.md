# chirp release checklist — 0.27.0

Status: **NOT RUN**. Every step below is prepared, none has been executed. Nothing is pushed and
nothing is published. Run it top to bottom, on the owner's word, and keep the outputs.

## 0 · Before you start

- [ ] Owner has tested the local Studio and the panel and said go.
- [ ] `git status` is clean except for the release files being added.
- [ ] The version is final: `plugin.yaml` `version: 0.27.0` (About and diagnostics read it).
- [ ] `~\hermes-chirp\docs\screenshots\` holds current stills (studio-sounds,
      studio-profiles, studio-settings, studio-packs). Re-shoot if the UI changed.

## 1 · Gates

```powershell
cd ~\hermes-chirp
app\.venv\Scripts\python.exe tools\gate.py
py -3.11 -m ruff check __init__.py chirp.py chirp_dsp.py app tests tools --select F
```

Pass: `PASS: all gates`; 75 tests attempted, 1 skipped when numpy is absent; ruff clean.

## 2 · Secret and PII scrub

```powershell
git grep -I -nE "AIza[0-9A-Za-z_-]{35}|AKIA[0-9A-Z]{16}|gh[pousr]_[A-Za-z0-9]{20,}|-----BEGIN [A-Z ]*PRIVATE KEY-----"
git grep -I -nE "C:[\\/]Users[\\/]Moddy|100\.(6[4-9]|[7-9][0-9]|1[01][0-9]|12[0-7])\.[0-9]+\.[0-9]+"
git log --format="%an <%ae>" | sort -u
```

Pass: no key-shaped hits in the tree; personal paths only in docs you deliberately exclude (the
guide and release notes must not carry his home paths); commit identity is the public one. Scan the
history too before the first push (`git rev-list --objects --all | ... | git cat-file --batch`).

## 3 · Artifacts

```powershell
# rebuild the 32 pack zips + index (zips are generated artifacts, gitignored)
python tools\make-pack-index.py

# source artifact — tracked files only, never a folder zip
git archive --format=zip -9 --prefix=chirp-0.27.0/ -o dist\chirp-0.27.0-source.zip HEAD
```

Record size + sha256 for every file that will be published:

```powershell
Get-FileHash packs\packs.json,dist\chirp-0.27.0-source.zip -Algorithm SHA256
Get-ChildItem packs\*.zip | Measure-Object Length -Sum
```

## 4 · GitHub (owner's word only)

```powershell
gh repo view ModdySwag/hermes-chirp   # 404 = the name is free
gh repo create ModdySwag/hermes-chirp --public --source . --push
gh repo edit ModdySwag/hermes-chirp --homepage https://moddys.net/chirp/ --description "A sound layer for Hermes" --add-topic hermes --add-topic audio --add-topic plugin

# the packs release the index points at (DEFAULT_INDEX_URL + packs.json base_url both say packs-v1)
gh release create packs-v1 packs\*.zip packs\packs.json --title "chirp sound packs v1" --notes-file tools\RELEASE-PACKS.md
```

Pass: `gh release view packs-v1 --json assets` lists 33 assets (32 zips + packs.json); both
`DEFAULT_INDEX_URL` and `packs.json` `base_url` resolve.

## 5 · Prove the release

- [ ] `hermes chirp pack list` on the installed 0.27.0.
- [ ] Studio → Sound sets → Load with the default GitHub URL → 32 packs listed.
- [ ] Install one pack; sha verified; the folder lands in `<profile>\chirp-packs\<id>`.
- [ ] `hermes chirp pack rotate next` prints the next set.
- [ ] Fresh-clone proof: clone into scratch, run the tests, boot the Studio, hit `/api/state`.

## 6 · moddys.net

The page draft is `~\moddys-landing\chirp-2026-12-03\index.html` (unpublished). The
guide is `~\hermes-chirp\docs\guide\index.html`.

- [ ] Owner reviews both locally (serve the folders, never `file://`).
- [ ] Publish the product page as `deploy/chirp/index.html` in the site repo, with `assets/` copied.
- [ ] Link it from the RACK front door as a unit (name, still, loop, `data-cta`), and from
      `/downloads/` once a binary exists.
- [ ] Upload only the changed files (`upload-site.py --only ...`), then re-fetch each URL and compare
      SHA-256 with the local copy.
- [ ] Bump `site-chrome.js?v=` on every page if the strip changed; re-run `check-site-landing.py`.

## 7 · Announce

- [ ] Release body carries the asset table with `sha256:` values (from `gh api ... --jq '.assets[]'`).
- [ ] README's install block points at the release and the guide.
- [ ] No binary yet: the page says "install from source" and "release pending" — keep that honest
      until a signed build exists.

## Rollback

- Site: keep the previous `deploy/chirp/` (or the absent state) noted; re-upload the old index.
- Release: `gh release delete <tag> --yes --cleanup-tag` only if the tag was never announced;
  otherwise ship a new version and keep the old edition.

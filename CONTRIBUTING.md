# Contributing

```bash
git clone --recurse-submodules https://github.com/Cir0cuit/VEIM
cd VEIM
pip install -e ".[dev]"

pytest                  # the app: about 2,000 tests, no network and no display needed
```

The offline suite runs headless on Qt's `offscreen` platform, and is what CI
runs on Linux (x86-64 and ARM64), Windows and macOS across Python 3.10 and
3.12. Every test gets a per-user folder of its own and sees none of the
computer's drives (`tests/conftest.py`).

`python main.py --self-test` starts VEIM without a window, loads the
definitions, opens an empty folder as a drive and exits 0 or 1.

Work happens on `dev`. `main` is what gets tagged and released.

## macOS

The maintainer has no Mac, so the macOS builds are not tested by hand. CI runs the
suite on macOS, and the release workflow opens each disk image on macOS 15 and 26,
walks through VEIM's screens and uses a virtual Ventoy drive. No real USB drive is
involved. An issue that occurs only on macOS stays open until somebody
with a Mac takes it on: fix it, test it on a Mac with a Ventoy drive, and open a
pull request against `dev`. Say in it which macOS version and processor you tested
on, and what you tried.

## Definitions

The recipes - how VEIM finds each distribution's current release - the
catalog and the filename rules are not in this repository. They are
[VEIM-definitions](https://github.com/Cir0cuit/VEIM-definitions), checked out
here as the `definitions/` submodule, and published from there as releases of
their own: VEIM checks for a newer one at every start and downloads it
(`src/core/definitions.py`). Fixing or adding a recipe is work in
`definitions/`, pushed to that repository, and needs no VEIM release. Its
[CONTRIBUTING.md](https://github.com/Cir0cuit/VEIM-definitions/blob/main/CONTRIBUTING.md)
has the rules and its own suite, including the live sweep against every
mirror, which its Mirrors workflow runs every Monday:

```bash
cd definitions
pytest                  # every recipe against fixture pages
pytest -m network       # every edition against its live mirror
```

What the two share is the contract in `src/core/recipe_base.py`:
`DistroRecipe`, `DownloadInfo`, `FlavorInfo`, `ScrapeError`, `IsoIdentity` and
the version helpers. Definitions declare the contract version they are written
for (`API`, matched by `definitions.API` here) and the oldest VEIM they run in
(`MIN_APP`); their CI tests every change against that VEIM and `main`. Adding
to the contract means a VEIM release first and a raised `MIN_APP` after;
changing it means a new `API` in both. The definitions may import only the
standard library modules they list in `STDLIB`, which the frozen build bundles
(`packaging/veim.spec`): an installed VEIM holds nothing else.

What a VEIM learnt after the first contract, it answers for in
`recipe_base.can(feature)`: `"torrent"`, `"unpack"`, `"resolve"`, `"esd"`. A recipe names
the feature an edition needs in `NEEDS`, and a VEIM without it is not shown that
edition, so `MIN_APP` can stay as it is.

What to know before starting an image that can erase a disk is in the
definitions too (`cautions.py`): `registry.warning(key, edition)` answers with a
level and a text, or None. `src/core/cautions.py` reads it. `"erases"`, for
automated installers, gets a red icon in the catalog, a question before the
download and a mark in Ventoy's menu; anything else gets a yellow icon.

A source checkout runs its own `definitions/` and downloads nothing, so an edit
there is what runs. Run `python tools/readme_catalog.py --write` after moving
the submodule forward: the README's catalog is generated from it.

## Layout

```
main.py                    entry point, --version and --self-test
src/
├── core/                  no widgets in here
│   ├── paths.py           where the app may read from and write to
│   ├── settings.py        what the user has chosen, in settings.json
│   ├── statefile.py       reading and writing small JSON files
│   ├── logger.py          the log, and errors nothing caught
│   ├── about.py           the versions at work, for a report
│   ├── branding.py        VEIM's own icon and typeface, and the Windows taskbar identity
│   ├── drive.py           cross-platform removable and Ventoy drive detection
│   ├── disk_layout.py     whether the partition table says the disk carries Ventoy
│   ├── eject.py           ejecting the whole USB device
│   ├── power.py           holding off sleep while downloads run
│   ├── taskbar.py         progress on the Windows taskbar button
│   ├── downloader.py      resumable transfers and copies: space, checksums, archives,
│   │                      writing out, partial files
│   ├── torrent.py         images published by BitTorrent only, with libtorrent
│   ├── bt_library.py      whether libtorrent is there
│   ├── unpacking.py       compressed images, unpacked while they are downloaded
│   ├── windows_image.py   a Windows ISO made of the file Microsoft's media tool downloads
│   ├── wim.py             wimlib, which reads that file
│   ├── cab.py             small cabinet files, for the definitions
│   ├── readback.py        reading an image back from the drive to verify it
│   ├── inventory.py       what is on the drive, reconciled against the filesystem;
│   │                      adoption, updates, everything that moves or deletes files
│   ├── ventoy_config.py   ventoy.json: menu names, and entries that follow their file
│   ├── iso_list.py        a saved list of editions
│   ├── cautions.py        images that can erase a disk
│   ├── recipe_base.py     the contract with the definitions: DistroRecipe,
│   │                      DownloadInfo, FlavorInfo, ScrapeError, IsoIdentity,
│   │                      version_key, is_older
│   ├── definitions.py     the check for newer definitions, and loading them
│   ├── check_memory.py    what the update checks last found
│   ├── connection.py      whether there is a connection at all
│   ├── icons.py           logo sources, and High-DPI caching of the shipped logos
│   ├── app_update.py      whether a newer VEIM has been released, and which file is yours
│   └── browser.py         opening links and folders without the bundle's environment
├── assets/
│   ├── branding/          VEIM's own mark
│   ├── fonts/             Atkinson Hyperlegible Next, and its licence
│   └── icons/             one rendered logo per catalog entry, shipped
└── ui/
    ├── app.py             root window, and closing it
    ├── drive_picker.py    startup drive chooser
    ├── workspace.py       sidebar plus pages, shortcuts, the drive coming and going
    ├── sidebar.py         navigation, the two catalogs, downloads and drive summary, Eject
    ├── dashboard.py       the library page: DashboardView, put together from the next eight
    ├── transfers.py       from the button to the ISO in the inventory
    ├── making_room.py     updates that fit only once the old ISO is gone
    ├── unfinished.py      paused, failed and interrupted downloads
    ├── checking.py        update checks, and remembering them
    ├── verifying.py       reading ISOs back
    ├── row_actions.py     what the buttons and the menu of a row do
    ├── bringing_in.py     files from the computer
    ├── list_actions.py    saving a list, downloading from one
    ├── arranging.py       sorting, filtering, finding a row
    ├── download_queue.py  whose turn it is, and overall progress
    ├── workers.py         threads that report to a view that may be gone
    ├── drive_watch.py     looking at the drive while downloads write to it
    ├── file_watch.py      partial files and sizes, looked up on a thread
    ├── stall_watch.py     whether the window stands still, and what held it up
    ├── distro_card.py, downloading_card.py, unmanaged_row.py    the rows
    ├── catalog_view.py    browsable catalog
    ├── components.py      shared widgets: rows, chips, drive map, flow layout, combo box
    ├── theme.py           palettes and the entire stylesheet
    ├── walkthrough.py     the self-test's walk through every screen
    └── ...                dialogs, notices, menus and texts, one module each
definitions/               the VEIM-definitions submodule: recipes, catalog,
                           filename rules
packaging/                 PyInstaller spec and the per-OS installer recipes
tests/                     pytest suite
tools/                     development scripts
docs/images/               screenshots the README embeds
```

Views never call `setStyleSheet` themselves. Every widget carries an
`objectName` that the one generated stylesheet targets, so a new theme is a
`ThemeColors` entry rather than a sweep through the UI.

## Adding a distribution

In `definitions/`: see its
[CONTRIBUTING.md](https://github.com/Cir0cuit/VEIM-definitions/blob/main/CONTRIBUTING.md).
What it needs from here is the logo: add an entry to `ICON_URLS` in
`src/core/icons.py`, run `python tools/fetch_icons.py` and commit the PNG it
writes to `src/assets/icons/`, so the next VEIM ships it. The suite fails if a
catalog entry has none.

## Adding a theme

Add a `ThemeColors` entry to `THEMES` in `src/ui/theme.py`. The theme menu and
the stylesheet are both generated from it. `arch_x86` and `arch_arm` are the
colours of the two catalogs: a blue and an orange, so that they mean the same in
every theme. The suite checks every palette for
text contrast, for a readable button label, and for surfaces that would make a
row invisible against its background.

## Releasing

Move the `definitions` submodule to the latest commit on its `main`
(`git submodule update --remote definitions`): that is the copy a new install
falls back on. Bump `__version__` in `src/__init__.py` and `version` in
`pyproject.toml`, then:

```bash
git tag v1.0.0
git push origin v1.0.0
```

`.github/workflows/release.yml` runs the test suite, builds on five runners,
starts each bundle with `--self-test`, and publishes the result to GitHub
Releases only when all of that passed. Each download is then opened on a screen
(`tools/look_at_build.py`), and the pictures are kept with the run as `look-*`: look
at them before a release.

| Runner | Artifact |
|---|---|
| `windows-latest` | Inno Setup installer, plus a portable zip |
| `ubuntu-22.04` | AppImage for x86-64 |
| `ubuntu-24.04-arm` | AppImage for ARM64 |
| `macos-15` | Apple Silicon disk image |
| `macos-15-intel` | Intel disk image |

The tag has to match `__version__` or the workflow stops before building
anything — the in-app update check compares the running version against the
release tag, so a mismatch would either hide a release or advertise one forever.
Both are X.Y.Z, which the workflow also enforces.

A build for testing is a pre-release, named for the branch it comes from:

| Branch | Version |
|---|---|
| any but `dev` and `main` | `X.Y.Z-alpha.N` |
| `dev` | `X.Y.Z-rc.N`, a release candidate |
| `main` | `X.Y.Z` |

The workflow publishes alpha and rc as pre-releases on GitHub, and only there:
GitHub never calls one the latest release, so VEIM offers it to nobody. Who runs
one is offered the final release when it is out. The commit of the `definitions`
submodule it is built with has to be on GitHub, on any branch there.

A branch goes into `dev` as one squashed commit, with the changelog of the
branch as its message.

Publishing the release from the GitHub UI works too: that creates the tag, which
starts the same workflow, and the installers are uploaded to the release you
already wrote. Whichever way the tag arrives, the release ends up with two
Windows files, two AppImages, two disk images and `SHA256SUMS.txt` attached.

The versions a release is built with are pinned in `packaging/constraints.txt`.
libtorrent's macOS wheels need a newer system than PySide6's; on an older one VEIM
starts and lists no torrent-only images. The licences of what is bundled are in
`packaging/licenses/`.
PySide6 decides the oldest macOS VEIM starts on; the spec takes it from there into
the app, and the README states it.

Everything starts from PyInstaller. `python packaging/wimlib.py` puts the library for
Windows ISOs in `build/wimlib`, then `pyinstaller packaging/veim.spec` produces
`dist/VEIM` (`dist/VEIM.app` on macOS), and the per-platform scripts under
`packaging/` wrap that. Building
locally needs [Inno Setup](https://jrsoftware.org/isdl.php) on Windows and
`appimagetool` on Linux; macOS needs only what ships with the system.

A frozen build runs from a read-only bundle, so nothing may write beside the
executable. `src/core/paths.py` is the only place that decides where runtime
files go, and a test fails if the spec stops bundling an asset the app reads.

## Scripts

The icon scripts need Pillow, which is a development dependency only, so
install with `pip install -e ".[dev]"` first.

| Script | Purpose |
|---|---|
| `tools/fetch_icons.py` | Fetches and renders the distribution logos in `ICON_URLS` into `src/assets/icons/`, which is committed and shipped; only missing ones, or all of them with `--force`. Checks each result: Qt renders a subset of SVG and fails silently on the rest, writing a blank image rather than none. |
| `tools/build_icons.py` | Renders `src/assets/branding/veim.svg` into the PNG, `.ico` and `.icns` files the app and the installers use. Run it after editing the SVG. |
| `tools/capture_docs_screenshots.py` | Regenerates the images the README embeds, from a scripted drive that puts a row in every state, plus the adoption dialog. Refuses to save if the sidebar shows a real path instead of `K:\`. Works with `QT_QPA_PLATFORM=offscreen`. |
| `tools/readme_catalog.py` | Prints the README's catalog section from the registry; `--write` puts it in place. |
| `tools/capture_ui_screenshots.py` | Renders the UI to `screenshots/` for local inspection. Not for documentation — the captures show a real path. |
| `tools/look_at_build.py` | Starts a build on the screen, has it walk through its screens (`src/ui/walkthrough.py`) and compares what it painted with what is to be seen. For the runners of `release.yml`: it opens windows. |
| `tools/audit_icons.py` | Compares each Wikimedia logo against Wikimedia's own rendering of the same file. Run it after adding an SVG: Qt renders a subset of SVG and fails silently on the rest, producing a wrong image rather than none. |

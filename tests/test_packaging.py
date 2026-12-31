"""The branding assets and the release build.

Neither is exercised by running the app, so nothing else notices when one of
them rots — and a broken build is only discovered at tag time, when it is most
expensive.
"""
import importlib.util
import os
import re

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BRANDING = os.path.join(ROOT, "src", "assets", "branding")
PACKAGING = os.path.join(ROOT, "packaging")
WORKFLOW = os.path.join(ROOT, ".github", "workflows", "release.yml")

PNG_SIZES = (16, 24, 32, 48, 64, 128, 256, 512, 1024)
ICO_SIZES = (16, 24, 32, 48, 64, 128, 256)


def read(*parts):
    with open(os.path.join(*parts), encoding="utf-8") as handle:
        return handle.read()


# --- branding --------------------------------------------------------------

def test_master_svg_exists():
    assert os.path.exists(os.path.join(BRANDING, "veim.svg"))


@pytest.mark.parametrize("size", PNG_SIZES)
def test_rendered_png_exists(size):
    path = os.path.join(BRANDING, f"veim-{size}.png")
    assert os.path.exists(path), f"run tools/build_icons.py to regenerate {path}"
    assert os.path.getsize(path) > 100


def test_ico_carries_every_size():
    from PIL import Image

    with Image.open(os.path.join(BRANDING, "veim.ico")) as image:
        assert sorted(image.ico.sizes()) == [(s, s) for s in ICO_SIZES]


def test_icns_is_a_well_formed_container():
    with open(os.path.join(BRANDING, "veim.icns"), "rb") as handle:
        header = handle.read(8)
        body = handle.read()
    assert header[:4] == b"icns"
    assert int.from_bytes(header[4:8], "big") == len(body) + 8


def test_app_icon_loads(qapp):
    from src.core.branding import app_icon

    icon = app_icon()
    assert not icon.isNull()
    assert icon.availableSizes()


# --- what the frozen build has to carry ------------------------------------

def test_spec_bundles_the_assets_the_app_reads_at_runtime():
    """A missing chevron leaves every dropdown with no arrow, silently, and
    missing logos leave every catalog row waiting on a network fetch."""
    spec = read(PACKAGING, "veim.spec")
    assert '"assets", "icons"' in spec
    assert '"assets", "fonts"' in spec
    assert "branding" in spec


def test_spec_bundles_the_definitions_and_what_they_import():
    """Without the bundled copy an offline first start has no catalog, and
    without the modules definitions may import, no download can load."""
    spec = read(PACKAGING, "veim.spec")
    assert "definitions_files()" in spec and "definitions_version_file()" in spec
    assert "hiddenimports=hiddenimports" in spec
    assert "*definitions_stdlib()" in spec
    namespace = {}
    exec(read(ROOT, "definitions", "veim_definitions", "__init__.py"), namespace)
    assert "html.parser" in namespace["STDLIB"], "the allowlist the spec reads is there"


def test_an_installed_package_carries_every_asset_the_app_reads():
    """setuptools leaves out what package-data does not name, and the copy pip
    then installs has no typeface or logos."""
    named = read(ROOT, "pyproject.toml").split("[tool.setuptools.package-data]")[1].split("[")[1]
    assets = os.path.join(ROOT, "src", "assets")
    for folder in os.listdir(assets):
        assert f'"assets/{folder}/*"' in named, folder


def test_every_distribution_ships_a_logo():
    """Fetching these on first run left rows blank until fifty requests
    finished, and blank for good without a network."""
    from src.core.icons import ICON_URLS
    from src.core.definitions import registry

    icon_dir = os.path.join(ROOT, "src", "assets", "icons")
    for recipe in registry().get_all_recipes():
        assert recipe.key in ICON_URLS, f"{recipe.name} has no ICON_URLS entry"
        path = os.path.join(icon_dir, f"{recipe.key}.png")
        assert os.path.exists(path), \
            f"{recipe.name}: run tools/fetch_icons.py and commit {recipe.key}.png"


@pytest.mark.parametrize("name", sorted(
    f for f in os.listdir(os.path.join(ROOT, "src", "assets", "icons"))
    if f.endswith(".png") and not f.startswith("chevron")))
def test_shipped_logo_is_not_blank(name):
    """Qt renders a subset of SVG and fails silently on the rest, writing a
    transparent image rather than none."""
    from tools.fetch_icons import inspect

    assert not inspect(os.path.join(ROOT, "src", "assets", "icons", name))


def test_logos_resolve_without_a_writable_cache(tmp_path, qapp):
    """The frozen app's cache directory starts empty; the shipped set has to
    carry it until, and if, anything is ever downloaded."""
    from src.core.icons import IconManager
    from src.core.definitions import registry

    manager = IconManager()
    manager.cache_dir = str(tmp_path)          # a fresh install's empty cache
    manager.pixmap_cache.clear()

    for recipe in registry().get_all_recipes():
        assert manager._icon_path(recipe.key), f"no logo resolves for {recipe.name}"
        assert manager.get_pixmap(recipe.key) is not None, \
            f"{recipe.name} renders no pixmap"


def test_spec_excludes_are_not_imported_anywhere():
    """Excluding a module the app actually imports only fails at runtime."""
    spec = read(PACKAGING, "veim.spec")
    excluded = set(re.findall(r'"([A-Za-z_][\w.]*)"', spec.split("excludes = [")[1]
                              .split("]")[0]))
    sources = []
    for folder, dirs, files in os.walk(os.path.join(ROOT, "src")):
        dirs[:] = [d for d in dirs if d != "__pycache__"]
        sources += [read(folder, f) for f in files if f.endswith(".py")]
    sources.append(read(ROOT, "main.py"))

    for module in excluded:
        package, _, leaf = module.rpartition(".")
        patterns = [rf"^\s*import {re.escape(module)}\b",
                    rf"^\s*from {re.escape(module)}[\s.]"]
        if package:
            patterns.append(rf"^\s*from {re.escape(package)} import [^\n]*\b{re.escape(leaf)}\b")
        for text in sources:
            for pattern in patterns:
                assert not re.search(pattern, text, re.M), \
                    f"spec excludes {module}, but src imports it"


def test_runtime_writes_go_somewhere_writable():
    """A frozen build runs from a read-only bundle; nothing may write into it."""
    from src.core import paths

    assert paths.icon_cache_dir()
    assert paths.log_path()
    assert paths.user_data_dir().endswith("VEIM")


# --- what the bundle says about itself --------------------------------------

@pytest.fixture
def bundle_info():
    path = os.path.join(PACKAGING, "bundle_info.py")
    spec = importlib.util.spec_from_file_location("veim_bundle_info", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_a_bundle_carries_the_version(bundle_info):
    """Without it Finder shows 0.0.0 and Explorer's Details tab is empty."""
    from src import __version__
    assert bundle_info.app_version() == __version__

    spec = read(PACKAGING, "veim.spec")
    assert "version=bundle_info.windows_version_info(VERSION)" in spec
    assert spec.count("bundle_info.numbers_of(VERSION)") == 2, "the two fields of macOS"


@pytest.mark.parametrize("version, numbers", [("1.4.0", "1.4.0"), ("1.4.0-alpha.1", "1.4.0")])
def test_the_systems_are_given_numbers_only(bundle_info, version, numbers):
    assert bundle_info.numbers_of(version) == numbers


def test_a_prerelease_is_published_as_one():
    """As the latest release it would be offered to everybody."""
    workflow = read(WORKFLOW)
    assert "*-*) kind=(--prerelease --latest=false)" in workflow
    assert 'gh release create "$GITHUB_REF_NAME" artifacts/* "${kind[@]}"' in workflow


def test_the_oldest_macos_is_the_one_qts_wheel_names(bundle_info):
    wheel = ("Wheel-Version: 1.0\nRoot-Is-Purelib: false\n"
             "Tag: cp310-abi3-macosx_14_0_universal2\n")
    assert bundle_info.macos_minimum(wheel) == "14.0"
    assert bundle_info.macos_minimum("Tag: cp310-abi3-macosx_12_0_universal2\n") == "12.0"
    assert bundle_info.macos_minimum(wheel + "Tag: cp310-abi3-macosx_9_3_arm64\n") == "9.3"
    with pytest.raises(SystemExit):
        bundle_info.macos_minimum("Tag: cp310-abi3-win_amd64\n")

    assert '"LSMinimumSystemVersion": bundle_info.macos_minimum()' in read(PACKAGING, "veim.spec")


def test_the_installer_clears_out_the_previous_version():
    installer = read(PACKAGING, "windows", "veim.iss")
    cleared = installer.split("[InstallDelete]")[1].split("[Files]")[0]
    assert r'Name: "{app}\_internal"' in cleared
    assert "localappdata" not in cleared, "what the user has saved stays"


# --- the release pipeline ---------------------------------------------------

def test_a_release_is_built_with_exactly_the_versions_named():
    """An unpinned PySide6 can raise the oldest system VEIM starts on."""
    assert "-c packaging/constraints.txt" in read(WORKFLOW)
    pinned = dict(re.findall(r"^([\w-]+)==(\S+)$", read(PACKAGING, "constraints.txt"), re.M))
    needed = re.findall(r"^([\w-]+)", read(ROOT, "requirements.txt"), re.M)
    for name in [*needed, "PySide6_Essentials", "PySide6_Addons", "shiboken6", "pyinstaller"]:
        assert name in pinned, name


def test_nothing_is_published_untested():
    """The suite has passed, and each bundle was started before it was wrapped."""
    workflow = read(WORKFLOW)
    publish = workflow.split("\n  publish:")[1]
    needs = re.search(r"needs: \[(.*)\]", publish).group(1).split(", ")
    assert {"tests", "build", "look"} <= set(needs)
    assert "uses: ./.github/workflows/ci.yml" in workflow
    assert "workflow_call:" in read(ROOT, ".github", "workflows", "ci.yml")

    build = workflow.split("\n  build:")[1].split("\n  look:")[0]
    for system in ("Windows", "Linux", "macOS"):
        step = build.split(f"Start the bundle ({system})")[1].split("- name:")[0]
        assert "--self-test" in step, system
    assert build.rindex("--self-test") < build.index("Build the Windows installer")


def test_every_download_is_looked_at_and_no_picture_is_published():
    workflow = read(WORKFLOW)
    look = workflow.split("\n  look:")[1].split("\n  publish:")[0]
    built = workflow.split("\n  build:")[1].split("\n  look:")[0]
    targets = r"target: ([\w-]+)\n"
    assert set(re.findall(targets, look)) == set(re.findall(targets, built))
    assert look.count("tools/look_at_build.py") == 3
    assert "pattern: veim-*" in workflow.split("\n  publish:")[1]


def test_the_files_offered_for_download_are_the_ones_built():
    """app_update names each file; a release that names it otherwise is offered
    without a download."""
    from src.core import app_update
    built = read(WORKFLOW) + read(PACKAGING, "windows", "veim.iss") + \
        read(PACKAGING, "linux", "build-appimage.sh") + read(PACKAGING, "macos", "build-dmg.sh")
    named = read(app_update.__file__)
    for ending in ("-windows-setup", "-windows-portable.zip", ".AppImage", "-macos-"):
        assert ending in built and ending in named, ending
    # Each AppImage is named after the machine that builds it.
    assert "VEIM-$VERSION-$MACHINE.AppImage" in built and 'MACHINE="$(uname -m)"' in built
    assert app_update.APPIMAGE_MACHINES == ("x86_64", "aarch64")


def test_every_packaging_script_referenced_by_the_workflow_exists():
    workflow = read(WORKFLOW)
    for path in set(re.findall(r"packaging/[\w./-]+", workflow)):
        assert os.path.exists(os.path.join(ROOT, path)), path


def test_workflow_builds_every_platform():
    workflow = read(WORKFLOW)
    for target in ("windows", "linux-x86_64", "linux-arm64", "macos-arm64", "macos-x86_64"):
        assert f"target: {target}\n" in workflow
    # No step left out for a target it no longer names.
    named = set(re.findall(r"matrix\.target(?: ==|,) '([\w-]+)'", workflow))
    assert named == {"windows", "linux", "macos"}
    assert "matrix.target == 'linux'" not in workflow


def test_publishing_survives_a_release_that_already_exists():
    """Publishing a release from the GitHub UI creates the tag that starts the
    workflow, so by the time it runs there is a release to attach to. Creating
    one unconditionally threw every built installer away."""
    workflow = read(WORKFLOW)

    assert "gh release view" in workflow, "the publish step must look first"
    assert "gh release upload" in workflow, "and upload to what is already there"


def test_the_declared_version_is_a_release_number():
    """What release.yml takes, and app_update.py can rank."""
    from src import __version__

    assert re.fullmatch(r"\d+\.\d+\.\d+(-(alpha|rc)\.\d+)?", __version__), __version__
    assert f'version = "{__version__}"' in read(ROOT, "pyproject.toml")


def test_the_update_check_reads_releases_not_a_branch():
    """Comparing against a branch would flag every commit as a new version."""
    source = read(ROOT, "src", "core", "app_update.py")
    assert "releases/latest" in source
    assert "Cir0cuit/VEIM" in source


def test_nothing_in_packaging_formats_a_drive():
    for folder, dirs, files in os.walk(PACKAGING):
        dirs[:] = [d for d in dirs if d != "__pycache__"]
        for name in files:
            assert not re.search(r"\b(mkfs|diskpart|dd\s+if=)\b", read(folder, name))


def test_window_title_is_not_doubled():
    """Qt appends the application display name to every window title, so
    setting it produces "VEIM - Ventoy Easy ISO Manager - VEIM"."""
    assert "setApplicationDisplayName(" not in read(ROOT, "main.py")


def test_the_program_is_named_consistently():
    for path in ("pyproject.toml", "main.py",
                 "src/ui/app.py", "src/ui/sidebar.py"):
        assert "Ventoy Enhanced ISO Manager" not in read(ROOT, path)

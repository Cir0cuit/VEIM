"""Icon coverage.

A missing ICON_URLS entry is silent: the catalog just renders a generic
placeholder, which is how tuxedo and hackeros shipped without real logos.
"""
import os

import pytest

from src.core.branding import BRANDING_DIR
from src.core.recipe_base import can
from src.core.icons import ICON_URLS, BUNDLED_PREFIX
from src.core.definitions import registry


def test_every_recipe_has_an_icon():
    keys = {r.key for r in registry().get_all_recipes()}
    missing = sorted(keys - set(ICON_URLS))
    assert not missing, f"no icon configured for: {missing}"


@pytest.mark.skipif(not (can("esd") and can("torrent")),
                    reason="not every edition is listed without libtorrent and wimlib")
def test_no_orphan_icon_entries():
    keys = {r.key for r in registry().get_all_recipes()}
    orphans = sorted(set(ICON_URLS) - keys)
    assert not orphans, f"icon entries with no matching recipe: {orphans}"


def test_icon_sources_are_https_or_bundled():
    """Every source is either a fetchable https URL or a file that ships with us.

    Tails is the bundled case: the only published files are wordmarks with a
    baked white background, so the mark-only logo travels with the app.
    """
    bad = sorted(k for k, u in ICON_URLS.items()
                 if not (u.startswith("https://") or u.startswith(BUNDLED_PREFIX)))
    assert not bad, f"icon sources must be https or bundled: {bad}"


def test_bundled_icons_actually_ship():
    """A bundled entry pointing at a missing file draws a placeholder forever."""
    missing = []
    for key, url in ICON_URLS.items():
        if not url.startswith(BUNDLED_PREFIX):
            continue
        path = os.path.join(BRANDING_DIR, url[len(BUNDLED_PREFIX):])
        if not os.path.exists(path):
            missing.append(f"{key} -> {path}")
    assert not missing, f"bundled icon files are absent: {missing}"


def test_brand_hue_is_the_colour_a_logo_is_drawn_in(qapp, tmp_path, monkeypatch):
    """The drive map colours an ISO's block with it; a grey logo has none."""
    from PySide6.QtGui import QColor, QImage
    from src.core.icons import IconManager

    manager = IconManager()
    paths = {}
    for key, colour in (("red", QColor(220, 30, 30)), ("grey", QColor(128, 128, 128))):
        image = QImage(48, 48, QImage.Format.Format_ARGB32)
        image.fill(colour)
        paths[key] = str(tmp_path / f"{key}.png")
        image.save(paths[key])
    monkeypatch.setattr(manager, "_icon_path", lambda key: paths.get(key))

    assert manager.brand_hue("red") == pytest.approx(0, abs=1)
    assert manager.brand_hue("grey") is None
    assert manager.brand_hue("missing") is None

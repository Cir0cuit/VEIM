"""Editions for x86-64 and for ARM64: one choice for the whole catalog, and
names that say which processor an image is for."""
import pytest

pytest.importorskip("PySide6")

from src.core import settings
from src.core.definitions import registry
from src.core.recipe_base import ANY_ARCH, ARM64, X86_64, FlavorInfo
from src.ui import editions
from src.ui.editions import catalog_name
from tests.test_catalog import _shown, make_view  # noqa: F401 - fixture

DEBIAN_ARM = [FlavorInfo("netinst-arm64", "Net Install", ARM64),
              FlavorInfo("dvd-arm64", "DVD-1", ARM64)]
GPARTED_ARM = [FlavorInfo("standard-arm64", "Standard ISO", ARM64)]


@pytest.fixture(autouse=True)
def catalog(monkeypatch):
    """Debian with two ARM64 editions and GParted with one; nothing else has any."""
    monkeypatch.setattr(editions.platform, "machine", lambda: "AMD64")
    extra = {"debian": DEBIAN_ARM, "gparted": GPARTED_ARM}
    for recipe in registry().get_all_recipes():
        x86 = [f for f in recipe.get_flavors() if f.arch == X86_64 and "arm64" not in f.id]
        monkeypatch.setattr(recipe, "get_flavors", lambda all=x86 + extra.get(recipe.key, []): list(all),
                            raising=False)


def shown_editions(row):
    return [row.combo.itemData(i) for i in range(row.combo.count())]


def test_an_edition_is_for_x86_64_unless_it_says_otherwise():
    assert FlavorInfo("a", "A").arch == X86_64


@pytest.mark.parametrize("key, flavor, name", [
    ("debian", "netinst", "Debian Net Install"),
    ("debian", "netinst-arm64", "Debian Net Install (ARM64)"),
    ("gparted", "standard", "GParted Live"),            # one edition for each processor
    ("gparted", "standard-arm64", "GParted Live (ARM64)"),
])
def test_a_name_says_when_it_is_for_arm64(key, flavor, name):
    assert catalog_name(registry().get_recipe(key), flavor) == name


def test_a_name_that_says_arm64_does_not_say_it_twice(monkeypatch):
    recipe = registry().get_recipe("netboot")
    monkeypatch.setattr(recipe, "get_flavors", lambda: [
        FlavorInfo("arm64", "ARM64 (.efi)", ARM64), FlavorInfo("sb-arm64", "x", ARM64)])
    assert catalog_name(recipe, "arm64").count("ARM64") == 1


@pytest.mark.parametrize("machine, system, arch", [
    ("AMD64", "win32", X86_64), ("ARM64", "win32", ARM64), ("aarch64", "linux", ARM64),
    ("x86_64", "linux", X86_64), ("arm64", "darwin", X86_64), ("", "linux", X86_64)])
def test_the_catalog_starts_with_this_computers_processor(monkeypatch, machine, system, arch):
    monkeypatch.setattr(editions.platform, "machine", lambda: machine)
    monkeypatch.setattr(editions.sys, "platform", system)
    assert editions.default_arch() == arch


def test_choosing_arm64_lists_what_there_is_for_it(make_view):
    view = make_view()
    everything = len(view.rows)
    assert len(_shown(view)) == everything
    assert not any(i.endswith("-arm64") for i in shown_editions(view.rows["debian"]))

    view.set_arch(ARM64)
    assert _shown(view) == {"debian", "gparted"}
    assert shown_editions(view.rows["debian"]) == ["netinst-arm64", "dvd-arm64"]
    assert view.rows["gparted"].current_flavor() == "standard-arm64"
    assert view.subtitle.text() == "2 distributions and rescue tools"

    view.set_arch(X86_64)
    assert len(_shown(view)) == everything
    assert view.rows["gparted"].current_flavor() == "standard"


def test_the_choice_is_there_at_the_next_start(make_view):
    make_view().arch_combo.setCurrentIndex(1)
    assert settings.get("catalog_arch", "") == ARM64
    again = make_view()
    assert again.arch_combo.currentData() == ARM64 and _shown(again) == {"debian", "gparted"}


@pytest.mark.parametrize("saved", ["mips", "", 5])
def test_a_choice_that_makes_no_sense_is_passed_over(make_view, saved):
    settings.set("catalog_arch", saved)
    assert make_view().arch_combo.currentData() == X86_64


def test_download_fetches_the_edition_for_that_processor(make_view):
    asked = []
    view = make_view(on_install=lambda recipe, flavor: asked.append((recipe.key, flavor)))
    view.set_arch(ARM64)
    view.rows["debian"].btn.click()
    view.rows["gparted"].btn.click()
    assert asked == [("debian", "netinst-arm64"), ("gparted", "standard-arm64")]


def test_each_processor_keeps_its_edition(make_view):
    view = make_view()
    row = view.rows["debian"]
    row._select("dvd")
    view.set_arch(ARM64)
    row._select("dvd-arm64")
    view.set_arch(X86_64)
    assert row.current_flavor() == "dvd"
    view.set_arch(ARM64)
    assert row.current_flavor() == "dvd-arm64"


def test_installed_is_said_of_the_edition_on_the_drive_only(make_view):
    view = make_view(installed_lookup=lambda k: {"netinst-arm64"} if k == "debian" else set())
    row = view.rows["debian"]
    assert row.badge.isHidden()
    view._set_category("On this drive")
    assert not _shown(view), "nothing for x86-64 is on it"
    view.set_arch(ARM64)
    assert _shown(view) == {"debian"} and not row.badge.isHidden()
    assert not row.combo.itemIcon(0).isNull()


def test_a_download_goes_on_while_the_other_processor_is_shown(make_view):
    view = make_view()
    view.on_download_started("debian", "netinst")
    row = view.rows["debian"]
    assert row.btn.text() == "Cancel"
    view.set_arch(ARM64)
    assert row.btn.text() == "Download"
    view.set_arch(X86_64)
    assert row.btn.text() == "Cancel"


@pytest.mark.parametrize("typed", ["arm64", "aarch64", "debian arm64"])
def test_a_search_for_arm64_leads_there(make_view, typed):
    view = make_view()
    view.search.setText(typed)
    assert not _shown(view)
    assert view.empty.title.text() == "No matches for x86-64"
    assert view.empty.btn.text() == "Show ARM64"
    view.empty.btn.click()
    assert "debian" in _shown(view) and view.arch_combo.currentData() == ARM64


def test_a_search_for_what_has_no_arm64_edition_leads_back(make_view):
    view = make_view()
    view.set_arch(ARM64)
    view.search.setText("kubuntu")
    assert "for x86-64" in view.empty.body.text()
    view.empty.btn.click()
    assert "ubuntu" in _shown(view)


def test_a_search_survives_the_change_of_processor(make_view):
    view = make_view()
    view.search.setText("debian dvd")
    assert view.rows["debian"].current_flavor() == "dvd"
    view.set_arch(ARM64)
    assert view.rows["debian"].current_flavor() == "dvd-arm64"
    view.search.clear()
    assert view.rows["debian"].current_flavor() == "netinst-arm64"
    view.set_arch(X86_64)
    assert view.rows["debian"].current_flavor() == "netinst"


def test_an_image_for_both_is_listed_for_either(make_view, monkeypatch):
    both = FlavorInfo("multiarch", "Multiarch ISO", ANY_ARCH)
    recipe = registry().get_recipe("gparted")
    monkeypatch.setattr(recipe, "get_flavors", lambda: [
        FlavorInfo("standard", "Standard ISO"), *GPARTED_ARM, both])
    view = make_view(installed_lookup=lambda k: {"multiarch"} if k == "gparted" else set())
    row = view.rows["gparted"]
    assert shown_editions(row) == ["standard", "multiarch"]
    view.set_arch(ARM64)
    assert shown_editions(row) == ["standard-arm64", "multiarch"]
    row._select("multiarch")
    assert not row.badge.isHidden()
    view._set_category("On this drive")
    assert _shown(view) == {"gparted"}
    assert catalog_name(recipe, "multiarch") == "GParted Live Multiarch ISO", "no processor to name"


def test_without_arm64_images_there_is_nothing_to_choose(make_view, monkeypatch):
    for recipe in registry().get_all_recipes():
        x86 = [f for f in recipe.get_flavors() if f.arch == X86_64]
        monkeypatch.setattr(recipe, "get_flavors", lambda all=x86: list(all), raising=False)
    assert make_view().arch_combo.isHidden()


def test_the_page_fits_the_smallest_window(make_view):
    view = make_view()
    for one, other in ((view.arch_combo, view.search),):
        assert one.geometry().right() < other.geometry().left()
        assert other.geometry().right() <= view.width() - 28

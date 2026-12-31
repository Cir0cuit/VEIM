"""Settings, and the folder they and everything else per-user live in."""
import json
import os
import subprocess
import sys

import pytest

from src.core import paths, settings, statefile


def _file():
    return paths.state_path(settings.FILE)


def test_the_suite_runs_in_a_folder_of_its_own(user_folder):
    """Nobody's own settings, theme or log are read or written by a test."""
    assert os.path.commonpath([paths.user_data_dir(), user_folder]) == user_folder
    assert os.path.expanduser("~") == user_folder


def test_a_setting_survives_and_leaves_the_others_alone():
    assert settings.get("parallel_downloads", 2) == 2

    settings.set("parallel_downloads", 3)
    settings.set("last_drive", "K:\\")

    assert settings.get("parallel_downloads", 2) == 3
    assert settings.get("last_drive", "") == "K:\\"
    assert os.listdir(os.path.dirname(_file())) == [settings.FILE], "nothing left beside it"


@pytest.mark.parametrize("content", [
    '{"theme": "Nord",}', "[1, 2]", '"theme"', "null", "[" * 100_000])
def test_a_damaged_file_counts_as_no_settings_and_is_kept(content):
    """Damaged by an edit, as a rule: what was in it can still be put right."""
    with open(_file(), "w", encoding="utf-8") as handle:
        handle.write(content)

    assert settings.get("theme", "System") == "System"
    settings.set("theme", "Dracula")

    assert settings.get("theme", "System") == "Dracula"
    with open(_file() + ".bad", encoding="utf-8") as handle:
        assert handle.read() == content


@pytest.mark.parametrize("content", ["", " \n", "{}"])
def test_an_empty_file_is_not_worth_keeping(content):
    with open(_file(), "w", encoding="utf-8") as handle:
        handle.write(content)

    settings.set("theme", "Dracula")

    # Only what is its own: an update check of another test may still be writing.
    assert [name for name in os.listdir(os.path.dirname(_file()))
            if name.startswith("settings")] == [settings.FILE]


def test_a_file_saved_with_a_byte_order_mark_is_read():
    """As Notepad and PowerShell save it."""
    with open(_file(), "w", encoding="utf-8-sig") as handle:
        json.dump({"theme": "Nord", "parallel_downloads": 3}, handle)

    settings.set("sort", "name")

    assert settings.get("theme") == "Nord" and settings.get("parallel_downloads") == 3
    assert settings.get("sort") == "name"


def test_a_value_of_the_wrong_type_is_not_handed_out():
    statefile.write(_file(), {"parallel_downloads": "four", "check_on_open": 1, "sort": None})

    assert settings.get("parallel_downloads", 2) == 2
    assert settings.get("check_on_open", False) is False
    assert settings.get("sort", "name") == "name"


def test_a_file_that_cannot_be_read_is_not_written_over(monkeypatch):
    """Locked by another program for a moment, not damaged: the settings in it
    are still there."""
    settings.set("theme", "Nord")

    def locked(path):
        raise PermissionError(13, "in use", path)
    monkeypatch.setattr(settings.statefile, "load", locked)

    settings.set("sort", "name")

    with open(_file(), encoding="utf-8") as handle:
        assert json.load(handle) == {"theme": "Nord"}


def test_a_folder_that_cannot_be_written_is_not_fatal(monkeypatch, tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("")
    monkeypatch.setattr(paths, "user_data_dir", lambda: str(blocker / "VEIM"))

    settings.set("theme", "Nord")

    assert settings.get("theme", "Dark Modern") == "Dark Modern"


# ------------------------------------------------------------------ the theme

@pytest.fixture
def new_manager():
    pytest.importorskip("PySide6")
    from src.ui.theme import ThemeManager
    return ThemeManager


def test_the_theme_is_a_setting(new_manager, user_folder):
    new_manager().set_theme("Nord")

    assert settings.get("theme") == "Nord"
    assert new_manager().selected_theme == "Nord"
    assert not os.path.exists(os.path.join(user_folder, ".veim_theme"))


def test_the_theme_of_an_older_veim_is_taken_over_once(new_manager, user_folder):
    old = os.path.join(user_folder, ".veim_theme")
    with open(old, "w", encoding="utf-8") as handle:
        handle.write("Dracula")

    assert new_manager().selected_theme == "Dracula"
    assert os.path.exists(old), "an older VEIM still goes by it"

    with open(old, "w", encoding="utf-8") as handle:
        handle.write("Nord")
    assert new_manager().selected_theme == "Dracula", "and it is not asked again"


def test_a_theme_that_does_not_exist_is_the_default(new_manager):
    settings.set("theme", "Hot Dog Stand")

    assert new_manager().selected_theme == "Dark Modern"


# ----------------------------------------------------------------- the folders

def test_only_a_checkout_keeps_its_files_in_its_own_folder(monkeypatch, tmp_path):
    assert paths.is_checkout()
    assert os.path.dirname(paths.log_path()) == paths.resource_dir(), \
        "not whatever folder it was started from"

    # A copy pip installed: src/ in site-packages, with no pyproject.toml.
    monkeypatch.setattr(paths, "resource_dir", lambda: str(tmp_path))
    assert not paths.is_checkout()
    for path in (paths.log_path(), paths.icon_cache_dir()):
        assert os.path.commonpath([path, paths.user_data_dir()]) == paths.user_data_dir()


@pytest.mark.parametrize("tool", ["capture_docs_screenshots", "capture_ui_screenshots"])
def test_a_screenshot_tool_keeps_its_theme_to_itself(tool, user_folder):
    """They switch themes as they go, and importing one is enough to read the
    theme: a process of its own shows what it would leave behind."""
    pytest.importorskip("PySide6")
    script = (f"import tools.{tool} as tool\n"
              "tool.theme_manager.set_theme('Nord')\n"
              "import shutil; shutil.rmtree(tool.PREFS)\n")
    env = dict(os.environ, PYTHONPATH=paths.resource_dir(),
               VEIM_SCREENSHOT_DIR=os.path.join(user_folder, "shots"))
    subprocess.run([sys.executable, "-c", script], env=env, check=True, cwd=user_folder)

    assert not os.path.exists(_file())

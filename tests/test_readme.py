"""The README is not behind the bundled catalog.

Installed copies download newer definitions than the bundled ones, so the
README may describe more than this checkout carries, never less.
"""
import os
import re
import sys

import pytest

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(BASE_DIR, "tools"))

import readme_catalog  # noqa: E402


@pytest.fixture(scope="module")
def readme() -> str:
    with open(os.path.join(BASE_DIR, "README.md"), encoding="utf-8") as handle:
        return handle.read()


def test_counts_line_is_not_behind_the_registry(readme):
    match = re.search(r"· (\d+) distributions and tools · (\d+) editions", readme)
    assert match, "counts line missing"
    recipes = readme_catalog.definitions.registry().get_all_recipes()
    editions = sum(len(r.get_flavors()) for r in recipes)
    assert int(match[1]) >= len(recipes)
    assert int(match[2]) >= editions


def test_every_registered_entry_is_listed(readme):
    for recipe in readme_catalog.definitions.registry().get_all_recipes():
        assert f"- **{recipe.name}** — " in readme
        for flavor in recipe.get_flavors():
            assert flavor.name in readme, f"{recipe.name}: {flavor.name}"


def test_every_screenshot_exists(readme):
    for path in re.findall(r"docs/images/[\w.-]+\.png", readme):
        assert os.path.isfile(os.path.join(BASE_DIR, path)), path

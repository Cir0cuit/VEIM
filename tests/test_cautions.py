"""Images that can erase a disk: the icon, the question and the mark in Ventoy's menu."""
import json
from types import SimpleNamespace

import pytest

pytest.importorskip("PySide6")

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QMessageBox

from src.core import cautions, definitions
from src.core.cautions import caution_for
from src.core.inventory import InventoryManager
from src.core.iso_list import Listed
from src.core.ventoy_config import ERASES_MARK
from src.ui import questions
from src.ui.catalog_view import CatalogRow
from src.ui.components import CautionButton
from src.ui.list_actions import ListActions

RED, YELLOW, NONE = ("openmediavault", "standard"), ("ghostbsd", "xfce"), ("debian", "netinst")


@pytest.fixture
def asked(monkeypatch):
    """What ask_erasing was asked about. It is answered with `asked.answer`."""
    seen = SimpleNamespace(names=[], answer=False)

    def ask(parent, found):
        seen.names.append([name for name, _ in found])
        return seen.answer
    monkeypatch.setattr(questions, "ask_erasing", ask)
    return seen


def _row(qapp, key, started=None):
    return CatalogRow(definitions.registry().get_recipe(key),
                      lambda recipe, flavor: started is not None and started.append(flavor))


def test_the_levels():
    assert caution_for(*RED).erases
    assert not caution_for(*YELLOW).erases
    assert caution_for(*NONE) is None


def test_definitions_without_cautions_and_levels_yet_to_come(monkeypatch):
    monkeypatch.setattr(cautions.definitions, "registry", lambda: object())
    assert caution_for(*RED) is None
    monkeypatch.setattr(cautions.definitions, "registry",
                        lambda: SimpleNamespace(warning=lambda *a: ("new", "Careful.")))
    assert caution_for(*RED) == cautions.Caution("Careful.")


def test_the_icon_follows_the_edition(qapp):
    row = _row(qapp, "q4os")
    row._select("instcd")
    assert not row.caution.isHidden()
    assert "FULL automated" in row.caution.toolTip()
    assert "FULL automated" in row.caution.accessibleDescription()
    row._select("plasma")
    assert row.caution.isHidden()


def test_a_click_on_the_icon_shows_the_text(qapp, monkeypatch):
    shown = []
    monkeypatch.setattr(QMessageBox, "exec", lambda box: shown.append(box) or 0)
    row = _row(qapp, RED[0])
    QTest.mouseClick(row.caution, Qt.MouseButton.LeftButton)
    assert shown[0].informativeText() == caution_for(*RED).text
    assert shown[0].icon() == QMessageBox.Icon.Critical


def test_an_automated_installer_is_downloaded_only_after_a_yes(qapp, asked):
    started = []
    row = _row(qapp, RED[0], started)
    row.btn.click()
    assert asked.names == [["openmediavault"]] and not started
    asked.answer = True
    row.btn.click()
    assert started == [RED[1]]


@pytest.mark.parametrize("key", [YELLOW[0], NONE[0]])
def test_nothing_else_is_asked_about(qapp, asked, key):
    started = []
    _row(qapp, key, started).btn.click()
    assert started and not asked.names


def test_a_no_is_the_default(qapp, monkeypatch):
    boxes = []
    monkeypatch.setattr(QMessageBox, "exec", lambda box: boxes.append(box) or 0)
    assert not questions.ask_erasing(None, [("openmediavault", caution_for(*RED))])
    assert boxes[0].defaultButton().text() != "Download"
    assert ERASES_MARK in boxes[0].informativeText()


def test_a_list_asks_once_for_all_of_them(asked):
    chosen = [Listed(*RED), Listed(*NONE), Listed("steamos", "deck"), Listed(*YELLOW)]
    assert not ListActions()._agreed_to_erasing(chosen)
    assert len(asked.names) == 1 and len(asked.names[0]) == 2
    assert ListActions()._agreed_to_erasing([Listed(*NONE), Listed(*YELLOW)])
    assert len(asked.names) == 1


def test_ventoys_menu_marks_automated_installers_only(tmp_path):
    folder = tmp_path / "Managed_ISOs"
    folder.mkdir()
    manager = InventoryManager(str(tmp_path))
    for (key, flavor), name in ((RED, "openmediavault_8.3.1-amd64.iso"),
                                (YELLOW, "GhostBSD-26.3-XFCE.iso")):
        (folder / name).write_bytes(b"x" * 10)
        manager.add_or_update(key, flavor, key, "1.0", name)
    aliases = {a["image"].split("/")[-1]: a["alias"] for a in json.loads(
        (tmp_path / "ventoy" / "ventoy.json").read_text(encoding="utf-8"))["menu_alias"]}
    assert aliases["openmediavault_8.3.1-amd64.iso"] == f"{ERASES_MARK} openmediavault 8.3.1"
    assert aliases["GhostBSD-26.3-XFCE.iso"] .startswith("ghostbsd ")


def test_the_two_icons_look_different(qapp):
    button, looks = CautionButton(lambda: None), []
    for caution in (caution_for(*RED), caution_for(*YELLOW)):
        button.show_for(caution)
        button.resize(30, 34)
        looks.append(button.grab().toImage())
    assert looks[0] != looks[1]
    button.hide()

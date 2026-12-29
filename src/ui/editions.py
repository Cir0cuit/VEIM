"""Editions as the catalog has them now."""
import platform
import sys
from typing import List, Optional

from src.core.definitions import registry
from src.core.recipe_base import ANY_ARCH, ARM64, X86_64, DistroRecipe, FlavorInfo

# What the catalog calls each processor, and what else it goes by.
ARCH_NAMES = {X86_64: "x86-64", ARM64: "ARM64"}
# How the stylesheet calls them, and who the images are for.
ARCH_STYLES = {X86_64: "X86", ARM64: "Arm"}
ARCH_MACHINES = {X86_64: "Intel and AMD PCs", ARM64: "ARM64 computers"}
ARCH_WORDS = {X86_64: "x86-64 x86_64 amd64 intel amd", ARM64: "arm64 aarch64"}


def for_arch(recipe: DistroRecipe, arch: str) -> List[FlavorInfo]:
    """The editions that start on computers with this processor."""
    return [f for f in recipe.get_flavors() if f.arch in (arch, ANY_ARCH)]


def default_arch() -> str:
    """The processor of this computer, as far as an ISO can be meant for it:
    a Mac with Apple silicon starts nothing from a Ventoy stick, so a stick
    made on one is for another computer."""
    arm = platform.machine().lower() in ("arm64", "aarch64")
    return ARM64 if arm and sys.platform != "darwin" else X86_64


def catalog_name(recipe: DistroRecipe, flavor_id: str) -> str:
    """What the catalog calls an edition: "Debian Net Install".

    A project with one edition is just its name - "Arch Linux", not "Arch
    Linux Standard ISO": the catalog shows no selector for it, and the label
    would only lengthen the row and the boot-menu entry. An image for ARM64
    says so: a computer starts only the images for its own processor.
    """
    flavor = next((f for f in recipe.get_flavors() if f.id == flavor_id), None)
    name = _name(recipe, flavor, flavor_id)
    if flavor is None or flavor.arch != ARM64 or ARCH_NAMES[ARM64] in name:
        return name
    return f"{name} ({ARCH_NAMES[ARM64]})"


def _name(recipe: DistroRecipe, flavor: Optional[FlavorInfo], flavor_id: str) -> str:
    listed_with = [f for f in recipe.get_flavors()
                   if flavor and (f.arch == flavor.arch or ANY_ARCH in (f.arch, flavor.arch))]
    if not flavor_id or len(listed_with) == 1:
        return recipe.name
    name = flavor.name if flavor else flavor_id.title()
    # Some catalog entries group a project's editions under a title of their
    # own ("Fedora Spins"); their editions go by the project's name.
    project = getattr(recipe, "edition_prefix", recipe.name)
    # An edition named after its project already says which it is: "Ubuntu
    # Desktop", "Kubuntu" and "Kali Purple", not "Ubuntu Ubuntu Desktop".
    if (project.replace(" ", "").lower() in name.replace(" ", "").lower()
            or name.split()[0].lower() == project.split()[0].lower()):
        return name
    return f"{project} {name}"


def offered(key: str, flavor_id: str) -> Optional[DistroRecipe]:
    """The recipe of an edition the catalog has, or None. A distribution that
    is still there can have dropped the edition, and its recipe would then
    answer with another one."""
    recipe = registry().get_recipe(key)
    return recipe if recipe and any(f.id == flavor_id for f in recipe.get_flavors()) else None

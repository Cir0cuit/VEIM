"""Editions as the catalog has them now."""
from typing import Optional

from src.core.definitions import registry
from src.core.recipe_base import DistroRecipe


def catalog_name(recipe: DistroRecipe, flavor_id: str) -> str:
    """What the catalog calls an edition: "Debian Net Install".

    A project with one edition is just its name - "Arch Linux", not "Arch
    Linux Standard ISO": the catalog shows no selector for it, and the label
    would only lengthen the row and the boot-menu entry.
    """
    flavors = recipe.get_flavors()
    if len(flavors) == 1 and flavors[0].id == flavor_id:
        return recipe.name
    flavor = next((f for f in flavors if f.id == flavor_id), None)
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

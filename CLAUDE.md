@CONTRIBUTING.md

- Run tests with `python -m pytest`; set `QT_QPA_PLATFORM=offscreen` to run them without a display.
- Recipes live in the `definitions/` submodule (its own repository and suite): `cd definitions && python -m pytest`.
- Check one recipe against its live mirror: `cd definitions && python -m pytest -m network tests/test_recipes_live.py -k <key>`.
- A push to the definitions repository's `main` reaches every VEIM user at their next start; no VEIM release needed.

## Keep the documentation current

Users always get the newest published definitions, so the documentation follows those, not the pinned submodule. When a definitions release changes the catalog, or a VEIM change alters what the UI shows, update on your own, without being asked:

- Counts: check out the latest definitions (`git -C definitions fetch && git -C definitions checkout origin/main`) and get the numbers with `python -c "import sys; sys.path.insert(0, 'tools'); import readme_catalog; print(readme_catalog.counts())"`. Put them in every count line of `README.md`, in the GitHub repository description (`gh repo edit Cir0cuit/VEIM --description ...`), and in `veim.html` of the website repository (Cir0cuit/cir0cuit.dev).
- Screenshots: `python tools/capture_docs_screenshots.py` (needs a real display), then copy them to the website's `uploads/veim-*.webp`.

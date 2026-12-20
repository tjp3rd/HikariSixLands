# How to prepare an AssetPack

An `AssetPack` is a directory of reference images plus a compiled `sheet.json`. A
`ShotContract` points to it with its `asset_pack` field.

## 1. Lay out the pack

Put images in the four slot categories. Accepted image extensions are `.png`, `.webp`,
`.jpg`, and `.jpeg`.

```
<pack_dir>/
    sheet.json
    angles/<name>.png
    expressions/<name>.png
    props/<name>.png
    deltas/<name>.png
```

The synthetic fixture `tests/fixtures/synthetic_3shot/asset_pack/` keeps its images flat
next to `sheet.json`. That works too, because `sheet.json` maps each slot name to a path
relative to the pack directory.

## 2. Compile `sheet.json`

`compile_sheet` scans the category folders and writes a deterministic `sheet.json`. Slot
names are file stems, and the output is sorted, so recompiling the same contents gives
byte-identical JSON.

```bash
venv/bin/python -c "from animepipe.contract.asset_pack import compile_sheet; compile_sheet('path/to/pack', pack_id='my_pack')"
```

You can also write `sheet.json` by hand. It needs `pack_id` and the four maps `angles`,
`expressions`, `props`, and `deltas`. An optional `version` string is allowed. No other
keys are allowed. The schema is
[asset_pack.schema.json](../../animepipe/contract/schemas/asset_pack.schema.json).

## 3. Respect the 3-slot reference budget

`select_reference_slots(pack, angle, expression, prop)` returns at most 3 reference images:
1 angle + 1 expression + 1 prop or delta. It raises `ValueError` if any slot gets more
than one name, if the total exceeds 3, if a name is missing, or if a prop/delta name exists
in both `props` and `deltas`.

```bash
venv/bin/python -c "from animepipe.contract.asset_pack import select_reference_slots as s; print(s('tests/fixtures/synthetic_3shot/asset_pack', 'character', 'char_expr_neutral', 'char_prop_blade'))"
```

The `BlueprintRoute` limit is separate and larger: `pinned_keyframes` allows up to 14
`reference_images` and up to 4 `keyframes`.

## 4. Lock content with SHA-256

Cache keys hash the bytes of `sheet.json` and every file in the pack, so any changed
image changes the stage `input_hash` and forces a re-render. To record a file hash:

```bash
venv/bin/python -c "from animepipe.cache.dag_cache import hash_file; print(hash_file('tests/fixtures/synthetic_3shot/asset_pack/sheet.json'))"
sha256sum tests/fixtures/synthetic_3shot/asset_pack/*.png
```

## 5. Validate

```bash
animepipe validate --contract path/to/shot.json --check-files
```

With `--check-files`, the `ValidationGate` loads the `AssetPack` and reports a missing
pack directory, a missing `sheet.json`, an invalid sheet, or any slot file that is missing.

Keep packs clean-room: synthetic or properly licensed art only, with no private lore.

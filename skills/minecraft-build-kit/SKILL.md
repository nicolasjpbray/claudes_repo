---
name: minecraft-build-kit
description: Generate Minecraft Java Edition builds, terrain and maps in Python and export them as .schem (WorldEdit), .litematic (Litematica), vanilla structure .nbt, .mcfunction, datapacks, or RCON command batches, with PNG previews for self-review. Use for any Minecraft build, structure, map, terrain or schematic task.
---

# Minecraft build kit

`scripts/mcbuild.py` (next to this file) is a dependency-light voxel toolkit. Copy it into your
working directory first so you can import it:

```bash
cp "<this skill's directory>/scripts/mcbuild.py" /workspace/ && cd /workspace
```

## Workflow

1. **Pin down the brief.** Footprint (x × z), height, style, palette, Minecraft version, output
   formats, and where it will be placed (origin for RCON / world datapacks). If the task leaves one
   open, choose a sensible default and say which one you picked in your final report.
2. **Plan before placing blocks.** Write a short plan in `/workspace/plan.md`: footprint, levels,
   palette (primary / secondary / accent / detail blocks), focal points, interior rooms.
3. **Generate with a script**, not by hand: `/workspace/build_<name>.py`, which builds a
   `mcbuild.Build` and calls `export_all(...)`. Keep it parameterised so you can revise quickly.
4. **Review your own work visually.** `export_all(..., formats=[..., "preview"])` writes
   `previews/<name>_{top,south,east,iso}.png` and `<name>_layers.png` (one slice per y level).
   Open them with the read tool and look for: floating blocks, holes in walls/roofs, broken
   symmetry, flat facades with no depth, poor colour balance, unreachable interiors, doors with no
   clearance. Also run `build.floating_blocks()` and check `build.stats()`.
5. **Revise** until it holds up, then export the final formats to `/mnt/session/outputs/`.
6. **Report**: dimensions, block counts, palette, files produced, how to place each one, and the
   origin / facing you assumed.

## API cheat sheet

```python
import mcbuild as mc
b = mc.Build("watchtower")                      # x=east, y=up, z=south
b.fill(0,0,0, 6,0,6, "stone_bricks")            # box; hollow=True for shells
b.walls(0,1,0, 6,8,6, "cobblestone")            # 4 walls, no floor/ceiling
b.fill(1,1,1, 5,8,5, "air")                     # carve explicitly with air
b.set(3,1,0, "spruce_door[facing=north,half=lower]")
b.cylinder(cx, y, cz, r, height, block, hollow=True)
b.sphere(cx, cy, cz, r, block, hollow=True)
b.line((x1,y1,z1), (x2,y2,z2), block)
b.gable_roof(x1, y, z1, x2, z2, "dark_oak_stairs", ridge_axis="x", overhang=1)
b.pyramid(x1, y, z1, x2, z2, block)
b.heightmap_terrain(w, l, lambda x, z: 8 + 4*math.sin(x/9), layers=[(3,"dirt"),(999,"stone")], water_level=7)
b.paste(other, dx, dy, dz); b.rotated(1); b.mirrored("x")   # facing/axis properties are fixed up
b.block_entities[(x,y,z)] = {"id": "minecraft:chest", "Items": [...]}  # optional NBT
mc.export_all(b, "/mnt/session/outputs", formats=["schem","litematic","nbt","datapack","preview"],
              mc_version="1.21.4")
```

Unset cells mean "leave the world alone" (structure void). Set `"air"` to clear space on purpose.

## Output formats and how the user places them

| Format | Function | Place it with |
|---|---|---|
| `.schem` (Sponge v2) | `save_schem` | WorldEdit/FAWE: copy into `plugins/WorldEdit/schematics/`, `//schem load <name>`, `//paste -a` |
| `.litematic` | `save_litematic` | Litematica: `.minecraft/schematics/`, load and place, then build or `/paste` in creative |
| `.nbt` structure | `save_structure_nbt` | Structure block (≤48 blocks per axis) or `/place template ns:name x y z` from a datapack |
| `.mcfunction` | `write_mcfunction` | In a datapack: `/execute positioned X Y Z run function ns:name` |
| datapack `.zip` | `write_datapack` | Drop into `<world>/datapacks/`, `/reload`, stand at the origin, `/function <ns>:forceload_area`, `/function <ns>:build` |
| RCON batches | `rcon_batches(build, origin)` | Use the `rcon` tool (see below) |

`place_mode="structure"` on `write_datapack` stores the build as a structure and emits
`/place template` (fast, keeps block entities) instead of `/fill` commands.

## Versions

`mcbuild.VERSIONS` maps release → `data_version` and `pack_format` for 1.20.1-1.21.8; the default
is 1.21.4. For a newer release, ask the user for its data version and pack format, or pass them
explicitly (`data_version=`, `pack_format=`). Never guess these numbers: a wrong `pack_format`
makes Minecraft list the pack as incompatible, and a newer `DataVersion` than the game can stop the
file loading. Datapack folders are `function/` and `structure/` from 1.21 on and `functions/` and
`structures/` before; `write_datapack` picks the right one from `mc_version`.

## Writing into a world save

A world arrives as a zip under `/mnt/session/uploads/`. Unzip it to `/workspace/world/`, read
`level.dat` with `nbtlib` if you need the spawn point or version (`Data.DataVersion`,
`Data.Version.Name`), then install your build as a datapack in `world/datapacks/` (and set the
spawn point or add a `#minecraft:load` function only if the brief needs it). Do not rewrite region
files (`.mca`) by hand. Zip the world back up to `/mnt/session/outputs/<world>_built.zip` and tell
the user to open it and run the build function once from the origin. For terrain larger than a few
hundred thousand blocks, split it into several structures or functions and chain them, and use
`forceload` so unloaded chunks don't drop commands.

## Live server (rcon tool)

If the `rcon` tool is available, it sends commands to the user's server. The user approves every
batch, so:

* First call: `{"commands": ["list", "time query daytime"]}` to confirm the connection.
* Get the origin from the user, or with `data get entity <player> Pos`. Never build near spawn or
  existing builds unless the user tells you to.
* `forceload add` the area first, send `rcon_batches(build, origin, 200)` one batch per call, then
  `forceload remove`.
* Before a large build, offer a one-command `fill ... minecraft:glass outline` footprint preview.
* Never send `op`, `deop`, `ban*`, `whitelist`, `stop`, `kick`, `save-off`, `kill @e` without
  selectors, or commands aimed at players other than the requester.

## Design guidance

* **Depth over flatness.** Inset windows by 1, add pillars/buttresses with stairs and slabs, vary
  wall planes, use trapdoors/walls/fences as trim.
* **A palette of 3-5 main blocks + accents**, with gradients (e.g. stone → andesite → cobblestone →
  mossy cobblestone) instead of a single texture.
* **Proportions**: storeys 4-5 blocks tall, doors 2 high, roofs at 45° (stairs) or steeper with
  slab steps; odd widths give you a true centre line.
* **Lighting**: hide light sources (under carpets, behind leaves, lanterns on chains) so no
  hostile mobs spawn inside: block light ≥ 1 everywhere inside for 1.18+.
* **Terrain**: blend the base into the ground with coarse dirt, gravel and path blocks; avoid
  perfectly round or flat edges on natural features.
* **Playability for maps**: walkable 2-high corridors, ladders/stairs at every level change,
  no suffocation spots, a clear start point and arrival spawn.

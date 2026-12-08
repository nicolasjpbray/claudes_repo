# In-game test plan for the sample build

Goal: confirm that files made by the build kit load and look right in real Minecraft Java Edition.
The sample is a small 11 x 9 x 9 cottage (cobblestone floor, oak plank walls with oak log corners,
a door on the north side, glass windows, a spruce stair roof with closed gables, a chest, a
crafting table and a lantern hanging on a chain). Expected look: `samples/out/previews/*.png`.

**Do not touch existing worlds.** Make a new world for the test. Don't install mods unless the
owner says so; skip the steps for mods that aren't installed and say so in the report.

## 0. Prepare

1. Clone this repository and note the commit hash you tested.
2. Find which Minecraft Java versions are installed in the launcher. Use 1.21.4 if available,
   otherwise any version from 1.20.1 to 1.21.8.
3. The files in `samples/out/` are for 1.21.4. For another version, regenerate them:
   `pip install nbtlib litemapy pillow numpy` then `python samples/make_samples.py <version>`.
4. Create a new world: name `mcbuild-test`, Creative, **Superflat**, **Allow Cheats: ON**, same
   version as above. Leave it once it has loaded, so its folder exists.

## 1. Datapack (`samples/out/test_cottage_datapack.zip`)

1. Copy the zip into `%APPDATA%\.minecraft\saves\mcbuild-test\datapacks\` (don't unzip it).
2. Open the world. Run `/datapack list`. **Expect** `[file/test_cottage_datapack.zip]` under the
   enabled packs (not "incompatible", not missing).
3. Run `/tp @s 0 -60 0`, then `/function test_cottage:forceload_area`, then
   `/function test_cottage:build`.
4. **Expect** the green chat message `[test_cottage] test_cottage finished (... commands)` and the
   cottage built with its north-west bottom corner at your position.
5. Screenshots: one from outside at the south-east corner looking at the house (F1 hides the
   HUD), one inside, and one of the chat.

## 2. Structure file (`samples/out/test_cottage.nbt`)

1. Copy it to `%APPDATA%\.minecraft\saves\mcbuild-test\generated\minecraft\structures\test_cottage.nbt`
   (create the folders).
2. In game: `/place template minecraft:test_cottage 20 -60 0`.
3. **Expect** a second identical cottage at x=20. Screenshot it.

## 3. Mods (only if already installed)

* WorldEdit: copy `test_cottage.schem` to the WorldEdit schematics folder, `//schem load test_cottage`,
  stand at 40 -60 0, `//paste`. Screenshot.
* Litematica: copy `test_cottage.litematic` to `%APPDATA%\.minecraft\schematics\`, load it, place
  it at 60 -60 0. Screenshot the hologram (and any material-list errors).

## 4. Collect

* `%APPDATA%\.minecraft\logs\latest.log`: every line mentioning `test_cottage`, `datapack`,
  `function`, `structure`, `Failed`, `Couldn't`, `Unknown` or `Exception`.
* Close the game normally afterwards.

## Report back

For each of datapack, structure, .schem and .litematic: **pass / fail / skipped (why)**, plus:
* the Minecraft version and the repository commit you tested
* anything that looks different from `samples/out/previews/` (missing blocks, wrong facing on the
  door, stairs, chest or windows; floating or misplaced blocks; holes)
* the log lines above
* the screenshots: commit them to a `test-results` branch of this repository if you can push to
  it; otherwise list their paths on the laptop and describe what each shows

"""Round-trip tests for the build kit. Run: python -m pytest tests/ (or python tests/test_mcbuild.py)."""
import os, sys, zipfile, tempfile, json
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "skills", "minecraft-build-kit", "scripts"))
import mcbuild as mc


def cottage() -> mc.Build:
    b = mc.Build("test_cottage")
    b.fill(0, 0, 0, 8, 0, 6, "cobblestone")
    b.fill(0, 1, 0, 8, 4, 6, "oak_planks", hollow=True)
    b.fill(1, 1, 1, 7, 4, 5, "air")
    for x, z in ((0, 0), (8, 0), (0, 6), (8, 6)):
        b.fill(x, 1, z, x, 4, z, "oak_log[axis=y]")
    b.set(4, 1, 0, "oak_door[facing=south,half=lower]")
    b.set(4, 2, 0, "oak_door[facing=south,half=upper]")
    b.set(2, 2, 0, "glass_pane"); b.set(6, 2, 0, "glass_pane")
    b.gable_roof(0, 5, 0, 8, 6, "spruce_stairs", ridge_axis="x", gable="oak_planks")
    b.set(4, 3, 3, "lantern[hanging=false]")
    return b


def test_all_formats_roundtrip():
    b = cottage()
    with tempfile.TemporaryDirectory() as d:
        m = mc.export_all(b, d, formats=["schem", "litematic", "nbt", "mcfunction", "datapack", "preview"],
                          mc_version="1.21.4")
        for key in ("schem", "litematic", "nbt", "mcfunction", "datapack"):
            assert os.path.getsize(m["files"][key]) > 0, key
        # .schem round trip
        s = mc.load_schem(m["files"]["schem"])
        assert s.blocks == b.blocks
        # structure round trip
        n = mc.load_structure_nbt(m["files"]["nbt"])
        assert n.blocks == b.blocks
        # litematic round trip via litemapy
        from litemapy import Schematic
        lit = Schematic.load(m["files"]["litematic"])
        reg = list(lit.regions.values())[0]
        assert str(reg[5, 1, 1].id) == "minecraft:oak_door"  # export shifts by the roof overhang (-1, 0, -1)
        # datapack layout for 1.21+
        with zipfile.ZipFile(m["files"]["datapack"]) as z:
            names = z.namelist()
            assert "pack.mcmeta" in names
            assert json.loads(z.read("pack.mcmeta"))["pack"]["pack_format"] == 61
            assert any(n.startswith("data/test_cottage/function/parts/") for n in names)
        assert len(m["files"]["preview"]) == 4


def test_fill_commands_cover_every_block_exactly():
    b = cottage(); b.normalize()
    rebuilt = {}
    for c in mc.to_fill_commands(b, relative=False):
        parts = c.split()
        if parts[0] == "setblock":
            x, y, z = map(int, parts[1:4]); rebuilt[(x, y, z)] = parts[4]
        else:
            x1, y1, z1, x2, y2, z2 = map(int, parts[1:7])
            for x in range(x1, x2 + 1):
                for y in range(y1, y2 + 1):
                    for z in range(z1, z2 + 1):
                        assert (x, y, z) not in rebuilt, "overlapping fills"
                        rebuilt[(x, y, z)] = parts[7]
    assert rebuilt == b.blocks
    assert len(mc.to_fill_commands(b)) < len(b.blocks) / 3  # compression actually happens


def test_datapack_pre_121_uses_plural_dirs_and_big_builds_split():
    b = mc.Build("checker")
    for x in range(120):
        for z in range(120):
            b.set(x, 0, z, "white_wool" if (x + z) % 2 else "black_wool")
    with tempfile.TemporaryDirectory() as d:
        p = mc.write_datapack(b, os.path.join(d, "dp.zip"), mc_version="1.20.4", max_commands_per_function=5000)
        with zipfile.ZipFile(p) as z:
            names = z.namelist()
            assert any("/functions/parts/part_2" in n for n in names)
            part0 = z.read([n for n in names if n.endswith("part_0.mcfunction")][0]).decode()
            assert "schedule function checker:parts/part_1" in part0


def test_rotation_and_mirror_fix_properties():
    b = mc.Build("r"); b.set(0, 0, 0, "oak_stairs[facing=north]"); b.set(1, 0, 0, "stone")
    r = b.rotated(1)
    assert "minecraft:oak_stairs[facing=east]" in r.blocks.values()
    m = b.mirrored("z")
    assert "minecraft:oak_stairs[facing=south]" in m.blocks.values()
    f = mc.Build("f"); f.set(0, 0, 0, "oak_fence[east=true,west=false]")
    assert list(f.mirrored("x").blocks.values())[0] == "minecraft:oak_fence[east=false,west=true]"


def test_roof_rests_on_walls_and_gables_are_closed():
    for axis in ("x", "z"):
        b = mc.Build("h")
        b.fill(0, 0, 0, 8, 0, 6, "stone")
        b.walls(0, 1, 0, 8, 4, 6, "oak_planks")
        b.gable_roof(0, 5, 0, 8, 6, "spruce_stairs", ridge_axis=axis, gable="oak_planks")
        assert b.floating_blocks() == [], axis
        # no gap between wall tops and the roof: every wall-top cell has a block above it
        for (x, y, z), s in list(b.blocks.items()):
            if y == 4 and s == "minecraft:oak_planks":
                assert (x, 5, z) in b.blocks or (x, 6, z) in b.blocks, (axis, x, z)
    # gable ends closed: x=0 end wall has planks under the slope
    b = mc.Build("g"); b.walls(0, 1, 0, 8, 4, 6, "oak_planks")
    b.gable_roof(0, 5, 0, 8, 6, "spruce_stairs", ridge_axis="x", gable="oak_planks")
    assert b.get(0, 5, 3) == "minecraft:oak_planks" and b.get(8, 6, 3) == "minecraft:oak_planks"


def test_floating_detection():
    b = mc.Build("f"); b.fill(0, 0, 0, 3, 0, 3, "stone"); b.set(1, 5, 1, "stone")
    assert b.floating_blocks() == [(1, 5, 1)]


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn(); print("ok", name)

"""Generate the sample build used for in-game testing (no API needed).
Run: python samples/make_samples.py [minecraft_version]   (default 1.21.4) -> samples/out/"""
import os, sys
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "skills", "minecraft-build-kit", "scripts"))
import mcbuild as mc

b = mc.Build("test_cottage")
b.fill(0, 0, 0, 8, 0, 6, "cobblestone")
b.fill(0, 1, 0, 8, 4, 6, "oak_planks", hollow=True)
b.fill(1, 1, 1, 7, 4, 5, "air")
for x, z in ((0, 0), (8, 0), (0, 6), (8, 6)):
    b.fill(x, 1, z, x, 4, z, "oak_log[axis=y]")
b.set(4, 1, 0, "oak_door[facing=north,half=lower,hinge=left]")
b.set(4, 2, 0, "oak_door[facing=north,half=upper,hinge=left]")
for x in (2, 6):
    b.set(x, 2, 0, "glass_pane[east=true,west=true]")
    b.set(x, 2, 6, "glass_pane[east=true,west=true]")
b.gable_roof(0, 5, 0, 8, 6, "spruce_stairs", ridge_axis="x", gable="oak_planks")
b.set(4, 1, 3, "red_carpet")
b.set(7, 1, 5, "crafting_table")
b.set(1, 1, 5, "chest[facing=east]")
b.fill(4, 5, 3, 4, 7, 3, "chain[axis=y]")   # hangs from the ridge cap at y=8
b.set(4, 4, 3, "lantern[hanging=true]")

out = os.path.join(HERE, "out")
m = mc.export_all(b, out, formats=["schem", "litematic", "nbt", "mcfunction", "datapack", "preview"],
                  mc_version=sys.argv[1] if len(sys.argv) > 1 else "1.21.4")
s = m["stats"]
print("size (x,y,z):", s["size_xyz"], "| non-air blocks:", s["non_air_blocks"], "| floating:", len(b.floating_blocks()))
for k, v in m["files"].items():
    print(k, v)

"""mcbuild - a small, dependency-light toolkit for generating Minecraft Java Edition builds.

Build in a sparse voxel grid, then export to any of:
  * Sponge schematic v2 (.schem)        - WorldEdit / FAWE / Axiom
  * Litematica (.litematic)              - Litematica mod (needs `litemapy`)
  * Vanilla structure (.nbt)             - structure blocks, /place template, datapacks
  * .mcfunction command lists            - /fill-compressed, split to stay under command limits
  * Datapack (.zip)                      - functions (+ optional structures) ready for <world>/datapacks
  * PNG previews                         - top-down, front and side elevations, for self-checking

Only `nbtlib` is required for the NBT formats; `Pillow` for previews; `litemapy` for .litematic.

Coordinates: x = east, y = up, z = south. All grid coordinates are relative to the build origin
(0, 0, 0) = the minimum corner after `normalize()`.
"""
from __future__ import annotations

import gzip
import io
import json
import math
import os
import re
import zipfile
from dataclasses import dataclass, field
from typing import Callable, Dict, Iterable, Iterator, List, Optional, Tuple

Pos = Tuple[int, int, int]

# --------------------------------------------------------------------------------------------
# Versions
# --------------------------------------------------------------------------------------------

# Java Edition data versions and datapack formats for releases this kit knows about.
# For newer releases, pass data_version / pack_format explicitly (see SKILL.md).
VERSIONS: Dict[str, Dict[str, int]] = {
    "1.20.1": {"data_version": 3465, "pack_format": 15},
    "1.20.4": {"data_version": 3700, "pack_format": 26},
    "1.20.6": {"data_version": 3839, "pack_format": 41},
    "1.21":   {"data_version": 3953, "pack_format": 48},
    "1.21.1": {"data_version": 3955, "pack_format": 48},
    "1.21.3": {"data_version": 4082, "pack_format": 57},
    "1.21.4": {"data_version": 4189, "pack_format": 61},
    "1.21.5": {"data_version": 4325, "pack_format": 71},
    "1.21.6": {"data_version": 4435, "pack_format": 80},
    "1.21.7": {"data_version": 4438, "pack_format": 81},
    "1.21.8": {"data_version": 4440, "pack_format": 81},
}
DEFAULT_VERSION = "1.21.4"


def version_info(mc_version: str = DEFAULT_VERSION, data_version: Optional[int] = None,
                 pack_format: Optional[int] = None) -> Dict[str, int]:
    """Resolve data_version / pack_format for a version string, letting explicit values win."""
    known = VERSIONS.get(mc_version, {})
    dv = data_version or known.get("data_version")
    pf = pack_format or known.get("pack_format")
    if dv is None or pf is None:
        raise ValueError(
            f"Unknown Minecraft version {mc_version!r}: pass data_version= and pack_format= explicitly "
            f"(known: {', '.join(VERSIONS)})")
    return {"data_version": dv, "pack_format": pf}


def _version_tuple(v: str) -> Tuple[int, ...]:
    return tuple(int(p) for p in re.findall(r"\d+", v)[:3])


def function_dir_name(mc_version: str) -> str:
    """Datapack folder for functions: 'function' from 1.21 on, 'functions' before."""
    return "function" if _version_tuple(mc_version) >= (1, 21) else "functions"


def structure_dir_name(mc_version: str) -> str:
    return "structure" if _version_tuple(mc_version) >= (1, 21) else "structures"


# --------------------------------------------------------------------------------------------
# Block states
# --------------------------------------------------------------------------------------------

_BLOCK_RE = re.compile(r"^(?:(?P<ns>[a-z0-9_.-]+):)?(?P<name>[a-z0-9_./-]+)(?:\[(?P<props>[^\]]*)\])?$")


def parse_block(spec: str) -> Tuple[str, Dict[str, str]]:
    """'oak_stairs[facing=east,half=top]' -> ('minecraft:oak_stairs', {'facing': 'east', 'half': 'top'})."""
    m = _BLOCK_RE.match(spec.strip())
    if not m:
        raise ValueError(f"Not a valid block state: {spec!r}")
    ns = m.group("ns") or "minecraft"
    props: Dict[str, str] = {}
    if m.group("props"):
        for part in m.group("props").split(","):
            if not part.strip():
                continue
            k, _, v = part.partition("=")
            if not v:
                raise ValueError(f"Bad property {part!r} in {spec!r}")
            props[k.strip()] = v.strip()
    return f"{ns}:{m.group('name')}", props


def format_block(name: str, props: Dict[str, str]) -> str:
    if not props:
        return name
    return name + "[" + ",".join(f"{k}={v}" for k, v in sorted(props.items())) + "]"


def canonical(spec: str) -> str:
    """Normalise a block-state string (adds namespace, sorts properties)."""
    return format_block(*parse_block(spec))


AIR = "minecraft:air"

# --------------------------------------------------------------------------------------------
# The grid
# --------------------------------------------------------------------------------------------


@dataclass
class Build:
    """A sparse voxel grid of block-state strings.

    Unset positions are "don't care" (structure void): exporters leave the world untouched there.
    Set a position to "air" explicitly to carve space.
    """

    name: str = "build"
    blocks: Dict[Pos, str] = field(default_factory=dict)
    block_entities: Dict[Pos, dict] = field(default_factory=dict)  # optional raw NBT-ish dicts

    # ---- primitives --------------------------------------------------------------------------
    def set(self, x: int, y: int, z: int, block: str) -> None:
        self.blocks[(int(x), int(y), int(z))] = canonical(block)

    def get(self, x: int, y: int, z: int) -> Optional[str]:
        return self.blocks.get((x, y, z))

    def clear(self, x: int, y: int, z: int) -> None:
        self.blocks.pop((x, y, z), None)

    def fill(self, x1, y1, z1, x2, y2, z2, block: str, hollow: bool = False, only_replace: Optional[str] = None):
        b = canonical(block)
        rep = canonical(only_replace) if only_replace else None
        xa, xb = sorted((x1, x2)); ya, yb = sorted((y1, y2)); za, zb = sorted((z1, z2))
        for x in range(xa, xb + 1):
            for y in range(ya, yb + 1):
                for z in range(za, zb + 1):
                    if hollow and xa < x < xb and ya < y < yb and za < z < zb:
                        continue
                    if rep is not None and self.blocks.get((x, y, z)) != rep:
                        continue
                    self.blocks[(x, y, z)] = b

    def walls(self, x1, y1, z1, x2, y2, z2, block: str):
        """Four vertical walls of a box (no floor / ceiling)."""
        xa, xb = sorted((x1, x2)); za, zb = sorted((z1, z2))
        self.fill(xa, y1, za, xb, y2, za, block)
        self.fill(xa, y1, zb, xb, y2, zb, block)
        self.fill(xa, y1, za, xa, y2, zb, block)
        self.fill(xb, y1, za, xb, y2, zb, block)

    def line(self, p1: Pos, p2: Pos, block: str):
        """3D Bresenham-ish line using rounding along the longest axis."""
        (x1, y1, z1), (x2, y2, z2) = p1, p2
        n = max(abs(x2 - x1), abs(y2 - y1), abs(z2 - z1), 1)
        for i in range(n + 1):
            t = i / n
            self.set(round(x1 + (x2 - x1) * t), round(y1 + (y2 - y1) * t), round(z1 + (z2 - z1) * t), block)

    def sphere(self, cx, cy, cz, r: float, block: str, hollow: bool = False, shell: float = 1.0):
        ri = int(math.ceil(r))
        for x in range(-ri, ri + 1):
            for y in range(-ri, ri + 1):
                for z in range(-ri, ri + 1):
                    d = math.sqrt(x * x + y * y + z * z)
                    if d <= r and (not hollow or d > r - shell):
                        self.set(cx + x, cy + y, cz + z, block)

    def cylinder(self, cx, y1, cz, r: float, height: int, block: str, hollow: bool = False, axis: str = "y"):
        ri = int(math.ceil(r))
        for a in range(-ri, ri + 1):
            for b in range(-ri, ri + 1):
                d = math.sqrt(a * a + b * b)
                if d <= r + 0.3 and (not hollow or d > r - 0.7):
                    for h in range(height):
                        if axis == "y":
                            self.set(cx + a, y1 + h, cz + b, block)
                        elif axis == "x":
                            self.set(y1 + h, cx + a, cz + b, block)
                        else:
                            self.set(cx + a, cz + b, y1 + h, block)

    def disc(self, cx, y, cz, r: float, block: str):
        self.cylinder(cx, y, cz, r, 1, block)

    def pyramid(self, x1, y, z1, x2, z2, block: str, hollow: bool = True):
        """Stepped pyramid rising from the rectangle (x1,z1)-(x2,z2) at height y."""
        xa, xb = sorted((x1, x2)); za, zb = sorted((z1, z2))
        while xa <= xb and za <= zb:
            if hollow:
                self.walls(xa, y, za, xb, y, zb, block)
            else:
                self.fill(xa, y, za, xb, y, zb, block)
            xa, xb, za, zb, y = xa + 1, xb - 1, za + 1, zb - 1, y + 1
        return y

    def gable_roof(self, x1, y, z1, x2, z2, stair: str, ridge_axis: str = "x", slab: Optional[str] = None,
                   overhang: int = 1, gable: Optional[str] = None):
        """Stair gable roof over the walls of the rectangle (x1,z1)-(x2,z2), whose top is at y-1.

        The eave rows hang `overhang` blocks outside the walls and one block lower per row of
        overhang, so the roof rests on the wall tops with no gap. `stair` is a stairs block id
        without properties. `gable` (e.g. "oak_planks") closes the triangular end walls.
        """
        stair_name, _ = parse_block(stair)
        cap = slab or f"{stair_name.replace('_stairs', '_slab')}[type=bottom]"
        xa, xb = sorted((x1, x2)); za, zb = sorted((z1, z2))
        if ridge_axis == "x":   # slopes rise along z; u = position across the slope, v = along the ridge
            u_lo, u_hi, v_lo, v_hi = za, zb, xa, xb
            put = lambda u, h, v, b: self.set(v, h, u, b)
            face_lo, face_hi = "south", "north"
        else:
            u_lo, u_hi, v_lo, v_hi = xa, xb, za, zb
            put = lambda u, h, v, b: self.set(u, h, v, b)
            face_lo, face_hi = "east", "west"
        lo, hi, h = u_lo - overhang, u_hi + overhang, y - overhang
        while lo <= hi:
            for v in range(v_lo - overhang, v_hi + overhang + 1):
                if lo == hi:
                    put(lo, h, v, cap)
                else:
                    put(lo, h, v, f"{stair_name}[facing={face_lo},half=bottom]")
                    put(hi, h, v, f"{stair_name}[facing={face_hi},half=bottom]")
            if gable and h >= y:
                for u in range(max(lo + 1, u_lo), min(hi - 1, u_hi) + 1):
                    put(u, h, v_lo, gable)
                    put(u, h, v_hi, gable)
            lo, hi, h = lo + 1, hi - 1, h + 1

    def heightmap_terrain(self, width: int, length: int, height_fn: Callable[[int, int], float],
                          layers: Optional[List[Tuple[int, str]]] = None, top: str = "grass_block",
                          base_y: int = 0, water_level: Optional[int] = None, water: str = "water"):
        """Terrain from a height function h(x, z) -> height above base_y.

        layers: [(depth, block), ...] beneath the top block, e.g. [(3, 'dirt'), (999, 'stone')].
        """
        layers = layers or [(3, "dirt"), (10_000, "stone")]
        for x in range(width):
            for z in range(length):
                h = int(round(height_fn(x, z)))
                top_y = base_y + h
                self.set(x, top_y, z, top)
                y = top_y - 1
                for depth, block in layers:
                    for _ in range(depth):
                        if y < base_y:
                            break
                        self.set(x, y, z, block)
                        y -= 1
                if water_level is not None:
                    for wy in range(top_y + 1, base_y + water_level + 1):
                        self.set(x, wy, z, water)

    def paste(self, other: "Build", dx: int = 0, dy: int = 0, dz: int = 0, skip_air: bool = False):
        for (x, y, z), b in other.blocks.items():
            if skip_air and b == AIR:
                continue
            self.blocks[(x + dx, y + dy, z + dz)] = b
        for (x, y, z), be in other.block_entities.items():
            self.block_entities[(x + dx, y + dy, z + dz)] = be

    def mirrored(self, axis: str = "x") -> "Build":
        """Mirror copy across the given axis ("x" flips east/west, "z" flips north/south).
        facing values and connection properties (east=..., west=...) are swapped to match."""
        flip = {"x": {"east": "west", "west": "east"}, "z": {"north": "south", "south": "north"}}[axis]
        out = Build(self.name)
        (x0, _, z0), (x1, _, z1) = self.bounds()
        for (x, y, z), b in self.blocks.items():
            name, props = parse_block(b)
            new_props = {}
            for k, v in props.items():
                if k == "facing":
                    v = flip.get(v, v)
                new_props[flip.get(k, k)] = v
            nx, nz = (x0 + x1 - x, z) if axis == "x" else (x, z0 + z1 - z)
            out.blocks[(nx, y, nz)] = format_block(name, new_props)
        return out

    def rotated(self, turns: int = 1) -> "Build":
        """Rotate clockwise (seen from above) by 90 degrees * turns, rotating facing properties."""
        cw = {"north": "east", "east": "south", "south": "west", "west": "north"}
        axis_swap = {"x": "z", "z": "x", "y": "y"}
        out = Build(self.name)
        for (x, y, z), b in self.blocks.items():
            name, props = parse_block(b)
            nx, nz = x, z
            for _ in range(turns % 4):
                nx, nz = -nz, nx
                if "facing" in props:
                    props["facing"] = cw.get(props["facing"], props["facing"])
                if "axis" in props:
                    props["axis"] = axis_swap[props["axis"]]
                sides = {d: props[d] for d in cw if d in props}
                if len(sides) == 4:
                    for d, v in sides.items():
                        props[cw[d]] = v
            out.blocks[(nx, y, nz)] = format_block(name, props)
        out.normalize()
        return out

    # ---- geometry ----------------------------------------------------------------------------
    def bounds(self) -> Tuple[Pos, Pos]:
        if not self.blocks:
            return (0, 0, 0), (0, 0, 0)
        xs, ys, zs = zip(*self.blocks)
        return (min(xs), min(ys), min(zs)), (max(xs), max(ys), max(zs))

    def size(self) -> Tuple[int, int, int]:
        (x0, y0, z0), (x1, y1, z1) = self.bounds()
        return x1 - x0 + 1, y1 - y0 + 1, z1 - z0 + 1

    def normalize(self) -> Pos:
        """Shift so the minimum corner is (0,0,0). Returns the shift that was applied."""
        (x0, y0, z0), _ = self.bounds()
        if (x0, y0, z0) != (0, 0, 0):
            self.blocks = {(x - x0, y - y0, z - z0): b for (x, y, z), b in self.blocks.items()}
            self.block_entities = {(x - x0, y - y0, z - z0): v for (x, y, z), v in self.block_entities.items()}
        return (-x0, -y0, -z0)

    def palette_counts(self) -> Dict[str, int]:
        counts: Dict[str, int] = {}
        for b in self.blocks.values():
            counts[b] = counts.get(b, 0) + 1
        return dict(sorted(counts.items(), key=lambda kv: -kv[1]))

    def stats(self) -> dict:
        w, h, l = self.size()
        non_air = sum(1 for b in self.blocks.values() if b != AIR)
        return {"name": self.name, "size_xyz": [w, h, l], "blocks_set": len(self.blocks),
                "non_air_blocks": non_air, "palette_size": len(set(self.blocks.values())),
                "top_blocks": list(self.palette_counts().items())[:12]}

    def floating_blocks(self, ground_y: Optional[int] = None) -> List[Pos]:
        """Non-air blocks not connected (6-neighbour) to the ground layer. Useful sanity check."""
        solid = {p for p, b in self.blocks.items() if b != AIR}
        if not solid:
            return []
        gy = ground_y if ground_y is not None else min(p[1] for p in solid)
        seen = {p for p in solid if p[1] == gy}
        stack = list(seen)
        while stack:
            x, y, z = stack.pop()
            for d in ((1, 0, 0), (-1, 0, 0), (0, 1, 0), (0, -1, 0), (0, 0, 1), (0, 0, -1)):
                n = (x + d[0], y + d[1], z + d[2])
                if n in solid and n not in seen:
                    seen.add(n)
                    stack.append(n)
        return sorted(solid - seen)


# --------------------------------------------------------------------------------------------
# NBT exporters
# --------------------------------------------------------------------------------------------

def _nbt():
    import nbtlib  # local import so previews work without nbtlib
    return nbtlib


def _varint_bytes(values: Iterable[int]) -> bytearray:
    out = bytearray()
    for v in values:
        while True:
            b = v & 0x7F
            v >>= 7
            if v:
                out.append(b | 0x80)
            else:
                out.append(b)
                break
    return out


def _signed(b: bytearray) -> List[int]:
    return [x - 256 if x > 127 else x for x in b]


def _block_entity_nbt(be: dict):
    """Turn a plain dict into nbtlib tags (strings, ints, floats, nested dicts/lists)."""
    nbt = _nbt()
    if isinstance(be, nbt.tag.Base):
        return be
    if isinstance(be, dict):
        return nbt.Compound({k: _block_entity_nbt(v) for k, v in be.items()})
    if isinstance(be, list):
        return nbt.List([_block_entity_nbt(v) for v in be])
    if isinstance(be, bool):
        return nbt.Byte(1 if be else 0)
    if isinstance(be, int):
        return nbt.Int(be)
    if isinstance(be, float):
        return nbt.Double(be)
    return nbt.String(str(be))


def save_schem(build: Build, path: str, mc_version: str = DEFAULT_VERSION, data_version: Optional[int] = None,
               fill_unset_with_air: bool = False) -> str:
    """Sponge Schematic v2 (.schem). Unset cells become structure_void unless fill_unset_with_air."""
    nbt = _nbt()
    dv = data_version or version_info(mc_version)["data_version"]
    (x0, y0, z0), _ = build.bounds()
    w, h, l = build.size()
    unset = AIR if fill_unset_with_air else "minecraft:structure_void"
    palette: Dict[str, int] = {}

    def idx(state: str) -> int:
        if state not in palette:
            palette[state] = len(palette)
        return palette[state]

    data = []
    for y in range(h):
        for z in range(l):
            for x in range(w):
                data.append(idx(build.blocks.get((x + x0, y + y0, z + z0), unset)))
    block_entities = []
    for (x, y, z), be in build.block_entities.items():
        tag = _block_entity_nbt(be)
        tag["Pos"] = nbt.IntArray([x - x0, y - y0, z - z0])
        block_entities.append(tag)
    root = nbt.Compound({
        "Version": nbt.Int(2),
        "DataVersion": nbt.Int(dv),
        "Width": nbt.Short(w), "Height": nbt.Short(h), "Length": nbt.Short(l),
        "Offset": nbt.IntArray([0, 0, 0]),
        "PaletteMax": nbt.Int(len(palette)),
        "Palette": nbt.Compound({k: nbt.Int(v) for k, v in palette.items()}),
        "BlockData": nbt.ByteArray(_signed(_varint_bytes(data))),
        "BlockEntities": nbt.List[nbt.Compound](block_entities),
        "Metadata": nbt.Compound({"Name": nbt.String(build.name), "Author": nbt.String("mcbuild")}),
    })
    _ensure_dir(path)
    nbt.File(root, root_name="Schematic").save(path, gzipped=True)
    return path


def save_structure_nbt(build: Build, path: str, mc_version: str = DEFAULT_VERSION,
                       data_version: Optional[int] = None) -> str:
    """Vanilla structure file (.nbt). Unset cells are left out (= structure void). Max 48 per axis
    for structure blocks; /place template accepts larger files."""
    nbt = _nbt()
    dv = data_version or version_info(mc_version)["data_version"]
    (x0, y0, z0), _ = build.bounds()
    w, h, l = build.size()
    palette: Dict[str, int] = {}
    pal_tags = []
    blocks = []
    for (x, y, z), state in sorted(build.blocks.items(), key=lambda kv: (kv[0][1], kv[0][2], kv[0][0])):
        if state not in palette:
            palette[state] = len(palette)
            name, props = parse_block(state)
            tag = nbt.Compound({"Name": nbt.String(name)})
            if props:
                tag["Properties"] = nbt.Compound({k: nbt.String(v) for k, v in props.items()})
            pal_tags.append(tag)
        entry = nbt.Compound({"pos": nbt.List[nbt.Int]([x - x0, y - y0, z - z0]),
                              "state": nbt.Int(palette[state])})
        if (x, y, z) in build.block_entities:
            entry["nbt"] = _block_entity_nbt(build.block_entities[(x, y, z)])
        blocks.append(entry)
    root = nbt.Compound({
        "DataVersion": nbt.Int(dv),
        "size": nbt.List[nbt.Int]([w, h, l]),
        "palette": nbt.List[nbt.Compound](pal_tags),
        "blocks": nbt.List[nbt.Compound](blocks),
        "entities": nbt.List[nbt.Compound]([]),
    })
    _ensure_dir(path)
    nbt.File(root, root_name="").save(path, gzipped=True)
    return path


def save_litematic(build: Build, path: str, mc_version: str = DEFAULT_VERSION, data_version: Optional[int] = None,
                   author: str = "mcbuild", description: str = "") -> str:
    """Litematica schematic. Requires `litemapy`."""
    from litemapy import BlockState, Region
    dv = data_version or version_info(mc_version)["data_version"]
    (x0, y0, z0), _ = build.bounds()
    w, h, l = build.size()
    reg = Region(0, 0, 0, w, h, l)
    cache: Dict[str, "BlockState"] = {}
    for (x, y, z), state in build.blocks.items():
        if state not in cache:
            name, props = parse_block(state)
            cache[state] = BlockState(name, **props)
        reg[x - x0, y - y0, z - z0] = cache[state]
    schem = reg.as_schematic(name=build.name, author=author, description=description, mc_version=dv)
    _ensure_dir(path)
    schem.save(path)
    return path


# --------------------------------------------------------------------------------------------
# Commands / datapacks
# --------------------------------------------------------------------------------------------

MAX_FILL_VOLUME = 32_768


def to_fill_commands(build: Build, origin: Pos = (0, 0, 0), relative: bool = True,
                     mode: str = "replace") -> List[str]:
    """Greedy-merge the grid into /fill boxes (per layer, rows along x then merged along z)
    and emit /fill and /setblock commands. relative=True uses ~ coordinates (run from the
    datapack's positioned origin); False uses absolute coordinates (origin is added)."""
    ox, oy, oz = origin
    (x0, y0, z0), (x1, y1, z1) = build.bounds()

    def coord(x, y, z):
        if relative:
            return " ".join("~" if v == 0 else f"~{v}" for v in (x, y, z))
        return f"{x + ox} {y + oy} {z + oz}"

    cmds: List[str] = []
    for y in range(y0, y1 + 1):
        # rows: (z, xa, xb, state)
        open_boxes: Dict[Tuple[int, int, str], Tuple[int, int]] = {}  # (xa, xb, state) -> (z_start, z_last)
        boxes: List[Tuple[int, int, int, int, str]] = []
        for z in range(z0, z1 + 2):
            rows = []
            if z <= z1:
                x = x0
                while x <= x1:
                    s = build.blocks.get((x, y, z))
                    if s is None:
                        x += 1
                        continue
                    xs = x
                    while x + 1 <= x1 and build.blocks.get((x + 1, y, z)) == s:
                        x += 1
                    rows.append((xs, x, s))
                    x += 1
            current = set(rows)
            for key in list(open_boxes):
                zs, zl = open_boxes[key]
                if key in current and zl == z - 1 and (key[1] - key[0] + 1) * (z - zs + 1) <= MAX_FILL_VOLUME:
                    open_boxes[key] = (zs, z)
                    current.discard(key)
                else:
                    boxes.append((key[0], key[1], zs, zl, key[2]))
                    del open_boxes[key]
            for key in current:
                open_boxes[key] = (z, z)
        for xa, xb, za, zb, s in boxes:
            # split rows that are wider than the fill limit
            step = MAX_FILL_VOLUME
            xs = xa
            while xs <= xb:
                xe = min(xb, xs + step - 1)
                if xs == xe and za == zb:
                    cmds.append(f"setblock {coord(xs, y, za)} {s}")
                else:
                    cmds.append(f"fill {coord(xs, y, za)} {coord(xe, y, zb)} {s} {mode}")
                xs = xe + 1
    # place solid blocks before attachables (torches, doors, plants...) so they have support
    cmds.sort(key=lambda c: (_is_attachable(c.split()[-2] if c.startswith("fill") else c.split()[-1]),
                             int(_y_of(c))))
    return cmds


_ATTACH = ("torch", "lantern", "door", "button", "lever", "sign", "banner", "ladder", "vine", "rail",
           "carpet", "flower", "sapling", "grass", "fern", "bush", "pressure_plate", "trapdoor",
           "redstone_wire", "repeater", "comparator", "candle", "bell", "chain", "kelp", "seagrass",
           "water", "lava", "bed", "flower_pot", "item_frame", "tulip", "poppy", "dandelion", "lily")


def _is_attachable(state: str) -> bool:
    n = parse_block(state)[0]
    return any(a in n for a in _ATTACH)


def _y_of(cmd: str) -> str:
    tok = cmd.split()[2]
    return tok.lstrip("~") or "0"


def write_datapack(build: Build, out_zip: str, namespace: Optional[str] = None, mc_version: str = DEFAULT_VERSION,
                   pack_format: Optional[int] = None, data_version: Optional[int] = None,
                   description: str = "Generated by mcbuild", place_mode: str = "commands",
                   max_commands_per_function: int = 10_000, extra_structures: Optional[Dict[str, Build]] = None,
                   load_message: bool = True) -> str:
    """Write a datapack zip.

    place_mode="commands": functions with /fill commands, split into parts and chained with
      `schedule` so huge builds do not hit maxCommandChainLength. Run in-game:
          /execute positioned X Y Z run function <ns>:build
    place_mode="structure": stores the build as a structure and emits
          /place template <ns>:<name> ~ ~ ~
      (fast, keeps block entities, but every chunk it touches must be loaded).

    Also emits <ns>:forceload_area / <ns>:unforceload_area helpers sized to the build.
    """
    info = version_info(mc_version, data_version=data_version, pack_format=pack_format)
    fdir = function_dir_name(mc_version)
    sdir = structure_dir_name(mc_version)
    name = re.sub(r"[^a-z0-9_.-]", "_", build.name.lower()) or "build"
    ns = re.sub(r"[^a-z0-9_.-]", "_", (namespace or name).lower())
    w, h, l = build.size()
    files: Dict[str, bytes] = {}
    files["pack.mcmeta"] = json.dumps({"pack": {"pack_format": info["pack_format"], "description": description}},
                                      indent=2).encode()

    if place_mode == "structure":
        buf = _structure_bytes(build, info["data_version"])
        files[f"data/{ns}/{sdir}/{name}.nbt"] = buf
        files[f"data/{ns}/{fdir}/build.mcfunction"] = (
            f"# Places '{name}' with its minimum corner at the execution position\n"
            f"place template {ns}:{name} ~ ~ ~\n").encode()
    else:
        cmds = to_fill_commands(build)
        parts = [cmds[i:i + max_commands_per_function] for i in range(0, len(cmds), max_commands_per_function)] or [[]]
        # Each part stores the origin in a marker entity so scheduled parts run at the same place.
        lines = [f"# Builds '{name}' ({w}x{h}x{l}) with its minimum corner at the execution position",
                 f"kill @e[type=marker,tag={ns}_origin]",
                 f"summon marker ~ ~ ~ {{Tags:[\"{ns}_origin\"]}}",
                 f"function {ns}:parts/part_0"]
        files[f"data/{ns}/{fdir}/build.mcfunction"] = ("\n".join(lines) + "\n").encode()
        for i, part in enumerate(parts):
            body = [f"execute at @e[type=marker,tag={ns}_origin,limit=1] run {c}" for c in part]
            if i + 1 < len(parts):
                body.append(f"schedule function {ns}:parts/part_{i + 1} 2t")
            else:
                body.append(f"kill @e[type=marker,tag={ns}_origin]")
                if load_message:
                    body.append(f'tellraw @a {{"text":"[{ns}] {name} finished ({len(cmds)} commands)","color":"green"}}')
            files[f"data/{ns}/{fdir}/parts/part_{i}.mcfunction"] = ("\n".join(body) + "\n").encode()

    files[f"data/{ns}/{fdir}/forceload_area.mcfunction"] = (
        f"forceload add ~ ~ ~{w - 1} ~{l - 1}\n").encode()
    files[f"data/{ns}/{fdir}/unforceload_area.mcfunction"] = (
        f"forceload remove ~ ~ ~{w - 1} ~{l - 1}\n").encode()
    for sname, sb in (extra_structures or {}).items():
        files[f"data/{ns}/{sdir}/{sname}.nbt"] = _structure_bytes(sb, info["data_version"])

    _ensure_dir(out_zip)
    with zipfile.ZipFile(out_zip, "w", zipfile.ZIP_DEFLATED) as zf:
        for p, data in files.items():
            zf.writestr(p, data)
    return out_zip


def _structure_bytes(build: Build, data_version: int) -> bytes:
    import tempfile
    with tempfile.TemporaryDirectory() as d:
        p = os.path.join(d, "s.nbt")
        save_structure_nbt(build, p, data_version=data_version)
        with open(p, "rb") as f:
            return f.read()


def write_mcfunction(build: Build, path: str, origin: Optional[Pos] = None) -> str:
    """Plain .mcfunction file. origin=None -> relative (~) coordinates; else absolute."""
    cmds = to_fill_commands(build, origin=origin or (0, 0, 0), relative=origin is None)
    _ensure_dir(path)
    with open(path, "w") as f:
        f.write("\n".join(cmds) + "\n")
    return path


def rcon_batches(build: Build, origin: Pos, batch_size: int = 200) -> List[List[str]]:
    """Absolute-coordinate commands in batches for the rcon tool (no leading slash)."""
    cmds = to_fill_commands(build, origin=origin, relative=False)
    return [cmds[i:i + batch_size] for i in range(0, len(cmds), batch_size)]


# --------------------------------------------------------------------------------------------
# Previews
# --------------------------------------------------------------------------------------------

_COLOR_HINTS: List[Tuple[str, Tuple[int, int, int]]] = [
    ("water", (52, 95, 218)), ("lava", (234, 92, 15)), ("ice", (145, 183, 253)), ("snow", (240, 250, 250)),
    ("glass", (190, 220, 230)), ("grass_block", (95, 159, 53)), ("leaves", (60, 120, 40)),
    ("moss", (89, 109, 45)), ("dirt", (134, 96, 67)), ("mud", (60, 57, 60)), ("sand", (219, 207, 163)),
    ("red_sand", (190, 102, 33)), ("gravel", (131, 127, 126)), ("deepslate", (80, 80, 82)),
    ("blackstone", (42, 36, 41)), ("basalt", (73, 72, 77)), ("netherrack", (97, 38, 38)),
    ("end_stone", (219, 222, 158)), ("purpur", (169, 125, 169)), ("prismarine", (99, 156, 151)),
    ("quartz", (235, 229, 222)), ("calcite", (223, 224, 220)), ("terracotta", (152, 94, 67)),
    ("brick", (150, 97, 83)), ("copper", (192, 107, 79)), ("gold", (246, 208, 61)), ("iron", (220, 220, 220)),
    ("diamond", (98, 237, 228)), ("emerald", (42, 203, 87)), ("obsidian", (15, 10, 24)),
    ("dark_oak", (66, 43, 20)), ("spruce", (114, 84, 48)), ("birch", (192, 175, 121)),
    ("jungle", (160, 115, 80)), ("acacia", (168, 90, 50)), ("mangrove", (117, 54, 48)),
    ("cherry", (226, 178, 172)), ("bamboo", (193, 173, 80)), ("crimson", (101, 48, 70)),
    ("warped", (43, 104, 99)), ("oak", (162, 130, 78)), ("log", (109, 85, 50)),
    ("andesite", (136, 136, 137)), ("diorite", (188, 188, 188)), ("granite", (149, 103, 85)),
    ("tuff", (108, 109, 102)), ("cobble", (122, 122, 122)), ("stone", (125, 125, 125)),
    ("white", (233, 236, 236)), ("orange", (240, 118, 19)), ("magenta", (189, 68, 179)),
    ("light_blue", (58, 175, 217)), ("yellow", (248, 197, 39)), ("lime", (112, 185, 25)),
    ("pink", (237, 141, 172)), ("light_gray", (142, 142, 134)), ("gray", (62, 68, 71)),
    ("cyan", (21, 137, 145)), ("purple", (121, 42, 172)), ("blue", (53, 57, 157)),
    ("brown", (114, 71, 40)), ("green", (84, 109, 27)), ("red", (160, 39, 34)), ("black", (20, 21, 25)),
    ("torch", (255, 200, 80)), ("lantern", (255, 190, 90)), ("glowstone", (255, 220, 130)),
    ("sea_lantern", (210, 230, 220)), ("shroomlight", (240, 146, 70)),
]


def block_color(state: str) -> Tuple[int, int, int]:
    name = parse_block(state)[0].split(":", 1)[1]
    for hint, col in _COLOR_HINTS:
        if hint in name:
            return col
    h = sum(ord(c) * (i + 1) for i, c in enumerate(name))
    return (90 + h % 120, 90 + (h // 7) % 120, 90 + (h // 49) % 120)


def render_previews(build: Build, out_dir: str, scale: int = 0, prefix: Optional[str] = None) -> List[str]:
    """Render top (plan), south elevation (viewed from +z, looking north), east elevation (viewed
    from +x, looking west) and an isometric view (from the south-east, above). Returns the list of PNG paths. Open them with your image-reading tool to check
    proportions, symmetry, gaps and colour balance."""
    from PIL import Image, ImageDraw
    os.makedirs(out_dir, exist_ok=True)
    prefix = prefix or re.sub(r"[^a-zA-Z0-9_-]", "_", build.name)
    (x0, y0, z0), (x1, y1, z1) = build.bounds()
    w, h, l = build.size()
    if not scale:
        scale = max(2, min(16, 768 // max(w, h, l, 1)))
    solid = {p: s for p, s in build.blocks.items() if s != AIR and "structure_void" not in s}
    paths = []

    def shade(c, f):
        return tuple(max(0, min(255, int(v * f))) for v in c)

    def ortho(view: str):
        if view == "top":
            W, H = w, l
        elif view == "south":
            W, H = w, h
        else:
            W, H = l, h
        img = Image.new("RGB", (W * scale, H * scale), (30, 32, 36))
        depth: Dict[Tuple[int, int], Tuple[int, str]] = {}
        for (x, y, z), s in solid.items():
            if view == "top":
                key, d = (x - x0, z - z0), y
            elif view == "south":
                key, d = (x - x0, y1 - y), z
            else:
                key, d = (z1 - z, y1 - y), x
            if key not in depth or d > depth[key][0]:
                depth[key] = (d, s)
        dmin = {"top": y0, "south": z0, "east": x0}[view]
        dspan = max(1, {"top": h, "south": l, "east": w}[view] - 1)
        drw = ImageDraw.Draw(img)
        for (u, v), (d, s) in depth.items():
            f = 0.55 + 0.45 * (d - dmin) / dspan
            drw.rectangle([u * scale, v * scale, (u + 1) * scale - 1, (v + 1) * scale - 1], fill=shade(block_color(s), f))
        p = os.path.join(out_dir, f"{prefix}_{view}.png")
        img.save(p)
        return p

    for v in ("top", "south", "east"):
        paths.append(ortho(v))

    # isometric
    s = max(2, scale // 2 + 1)
    iw = (w + l) * 2 * s + 4
    ih = (w + l) * s + h * 2 * s + 4
    img = Image.new("RGB", (iw, ih), (30, 32, 36))
    drw = ImageDraw.Draw(img)
    ox = l * 2 * s
    for (x, y, z), st in sorted(solid.items(), key=lambda kv: (kv[0][0] - x0) + (kv[0][2] - z0) + (kv[0][1] - y0)):
        X, Y, Z = x - x0, y - y0, z - z0
        cx = ox + (X - Z) * 2 * s
        cy = (X + Z) * s + (h - Y) * 2 * s
        c = block_color(st)
        top = [(cx, cy), (cx + 2 * s, cy + s), (cx, cy + 2 * s), (cx - 2 * s, cy + s)]
        left = [(cx - 2 * s, cy + s), (cx, cy + 2 * s), (cx, cy + 4 * s), (cx - 2 * s, cy + 3 * s)]
        right = [(cx, cy + 2 * s), (cx + 2 * s, cy + s), (cx + 2 * s, cy + 3 * s), (cx, cy + 4 * s)]
        drw.polygon(top, fill=shade(c, 1.0))
        drw.polygon(left, fill=shade(c, 0.75))
        drw.polygon(right, fill=shade(c, 0.6))
    p = os.path.join(out_dir, f"{prefix}_iso.png")
    img.save(p)
    paths.append(p)
    return paths


def render_layers(build: Build, out_path: str, scale: int = 8, max_layers: int = 64) -> str:
    """Contact sheet of horizontal slices, bottom layer first - a 'blueprint' for checking interiors."""
    from PIL import Image, ImageDraw
    (x0, y0, z0), (x1, y1, z1) = build.bounds()
    w, h, l = build.size()
    layers = list(range(y0, y1 + 1))[:max_layers]
    cols = max(1, int(math.ceil(math.sqrt(len(layers)))))
    rows = int(math.ceil(len(layers) / cols))
    cell_w, cell_h = w * scale + 6, l * scale + 18
    img = Image.new("RGB", (cols * cell_w, rows * cell_h), (30, 32, 36))
    drw = ImageDraw.Draw(img)
    for i, y in enumerate(layers):
        cx, cy = (i % cols) * cell_w + 3, (i // cols) * cell_h + 15
        drw.text((cx, cy - 13), f"y={y}", fill=(220, 220, 220))
        for x in range(x0, x1 + 1):
            for z in range(z0, z1 + 1):
                st = build.blocks.get((x, y, z))
                if st is None:
                    continue
                col = (55, 58, 64) if st == AIR else block_color(st)
                u, v = cx + (x - x0) * scale, cy + (z - z0) * scale
                drw.rectangle([u, v, u + scale - 1, v + scale - 1], fill=col)
    _ensure_dir(out_path)
    img.save(out_path)
    return out_path


# --------------------------------------------------------------------------------------------
# Loading (round-trip checks / editing user files)
# --------------------------------------------------------------------------------------------

def load_schem(path: str) -> Build:
    """Load a Sponge v2/v3 .schem into a Build (block entities ignored)."""
    nbt = _nbt()
    root = nbt.load(path)
    if "Schematic" in root and "Width" not in root:
        root = root["Schematic"]
    blocks_root = root.get("Blocks", root)  # v3 nests palette/data under Blocks
    w, h, l = int(root["Width"]), int(root["Height"]), int(root["Length"])
    pal = {int(v): str(k) for k, v in blocks_root["Palette"].items()}
    raw = bytes((b + 256) % 256 for b in blocks_root.get("BlockData", blocks_root.get("Data")))
    vals, i = [], 0
    while i < len(raw):
        v, shift = 0, 0
        while True:
            b = raw[i]; i += 1
            v |= (b & 0x7F) << shift
            shift += 7
            if not b & 0x80:
                break
        vals.append(v)
    out = Build(os.path.splitext(os.path.basename(path))[0])
    for n, v in enumerate(vals):
        st = pal[v]
        if "structure_void" in st:
            continue
        y, rem = divmod(n, w * l)
        z, x = divmod(rem, w)
        out.blocks[(x, y, z)] = st
    return out


def load_structure_nbt(path: str) -> Build:
    nbt = _nbt()
    root = nbt.load(path)
    pal = []
    for p in root["palette"]:
        props = {str(k): str(v) for k, v in p.get("Properties", {}).items()}
        pal.append(format_block(str(p["Name"]), props))
    out = Build(os.path.splitext(os.path.basename(path))[0])
    for b in root["blocks"]:
        x, y, z = (int(v) for v in b["pos"])
        out.blocks[(x, y, z)] = pal[int(b["state"])]
    return out


# --------------------------------------------------------------------------------------------
# One-call export
# --------------------------------------------------------------------------------------------

def export_all(build: Build, out_dir: str = "/mnt/session/outputs", formats: Iterable[str] = ("schem", "preview"),
               mc_version: str = DEFAULT_VERSION, namespace: Optional[str] = None,
               data_version: Optional[int] = None, pack_format: Optional[int] = None) -> Dict[str, object]:
    """Export to several formats at once and write a manifest.json. formats: schem, litematic, nbt,
    mcfunction, datapack, datapack_structure, preview."""
    os.makedirs(out_dir, exist_ok=True)
    base = re.sub(r"[^a-zA-Z0-9_-]", "_", build.name) or "build"
    build.normalize()
    out: Dict[str, object] = {}
    for fmt in formats:
        if fmt == "schem":
            out["schem"] = save_schem(build, os.path.join(out_dir, f"{base}.schem"), mc_version, data_version)
        elif fmt == "litematic":
            out["litematic"] = save_litematic(build, os.path.join(out_dir, f"{base}.litematic"), mc_version, data_version)
        elif fmt == "nbt":
            out["nbt"] = save_structure_nbt(build, os.path.join(out_dir, f"{base}.nbt"), mc_version, data_version)
        elif fmt == "mcfunction":
            out["mcfunction"] = write_mcfunction(build, os.path.join(out_dir, f"{base}.mcfunction"))
        elif fmt in ("datapack", "datapack_structure"):
            out[fmt] = write_datapack(build, os.path.join(out_dir, f"{base}_datapack.zip"),
                                      namespace=namespace or base.lower(), mc_version=mc_version,
                                      pack_format=pack_format, data_version=data_version,
                                      place_mode="structure" if fmt == "datapack_structure" else "commands")
        elif fmt == "preview":
            out["preview"] = render_previews(build, os.path.join(out_dir, "previews"), prefix=base)
            out["layers"] = render_layers(build, os.path.join(out_dir, "previews", f"{base}_layers.png"))
        else:
            raise ValueError(f"Unknown format {fmt!r}")
    manifest = {"stats": build.stats(), "mc_version": mc_version, "files": out}
    with open(os.path.join(out_dir, f"{base}_manifest.json"), "w") as f:
        json.dump(manifest, f, indent=2, default=str)
    return manifest


def _ensure_dir(path: str) -> None:
    d = os.path.dirname(os.path.abspath(path))
    os.makedirs(d, exist_ok=True)


__all__ = [
    "Build", "VERSIONS", "version_info", "parse_block", "canonical", "format_block",
    "save_schem", "save_structure_nbt", "save_litematic", "write_mcfunction", "write_datapack",
    "to_fill_commands", "rcon_batches", "render_previews", "render_layers", "load_schem",
    "load_structure_nbt", "export_all", "block_color",
]

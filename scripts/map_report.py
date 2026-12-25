#!/usr/bin/env python3
"""Read every map in cstrike/maps and report which files it needs that this pack does not ship.

    python3 scripts/map_report.py                  # summary
    python3 scripts/map_report.py --map zm_canyon  # everything one map is missing
    python3 scripts/map_report.py --complete       # names of the maps with nothing missing, one per line
    python3 scripts/map_report.py --fix            # copy misplaced files to the path the maps ask for
    python3 scripts/map_report.py --write          # regenerate docs/MAPS.md
    python3 scripts/map_report.py --check          # exit 1 when docs/MAPS.md is out of date
"""

import argparse
import re
import shutil
import struct
import sys
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ENTITIES, TEXTURES, LUMPS = 0, 2, 15
BSP_VERSION = 30

# WADs that every Counter-Strike 1.6 install already has, so the pack does not need to ship them.
GAME_WADS = frozenset(
    """ajawad cached chateau cs_747 cs_assault cs_bdog cs_cbble cs_dust cs_havana cs_office cs_thunder cstraining
    cstrike de_airstrip de_aztec de_piranesi de_storm de_vegas decals fonts gfx halflife itsitaly jos liquids n0th1ng
    pldecal prodigy spraypaint tempdecal torntextures tswad xeno""".split()
)
# Folders the base game also uses. A file missing here may come from the game, so it is not reported as missing.
GAME_SOUND_DIRS = frozenset(
    """ambience buttons common debris doors events garg gman hornet hostage items misc nihilanth plats player radio
    scientist turret vox weapons barney fvox hgrunt zombie""".split()
)


@dataclass
class MapInfo:
    name: str
    size: int
    ct: int = 0
    t: int = 0
    res: bool = False
    nav: bool = False
    radar: bool = False
    files: list[str] = field(default_factory=list)  # custom models, sprites and sounds that are not in the pack
    misplaced: dict[str, str] = field(default_factory=dict)  # wanted path -> where the pack has it, loose in maps/
    other_case: dict[str, str] = field(default_factory=dict)  # wanted path -> same path in the pack, other letter case
    game_files: list[str] = field(default_factory=list)  # not in the pack, but in a folder the base game uses
    wads: list[str] = field(default_factory=list)  # custom WADs that are not in the pack
    textures: int = 0  # textures found neither inside the map nor in the pack's WADs
    needs_game_wad: bool = False

    @property
    def wad_status(self) -> str:
        if not self.textures or not self.wads:
            return "ok"
        # With a game WAD in the list, the leftover textures may live there: worth a look, not a certain failure.
        return "check" if self.needs_game_wad else "missing"

    @property
    def complete(self) -> bool:
        return not self.files and not self.misplaced and self.wad_status == "ok"


def cstring(raw: bytes) -> str:
    return raw.split(b"\0", 1)[0].decode("latin1")


def read_bsp(data: bytes) -> tuple[list[tuple[str, str]], list[str]]:
    """Return the entity key/value pairs and the names of the textures the map expects from a WAD."""
    if len(data) < 4 + LUMPS * 8 or struct.unpack_from("<i", data)[0] != BSP_VERSION:
        raise ValueError("not a GoldSrc BSP (version 30)")
    lump = [struct.unpack_from("<ii", data, 4 + 8 * i) for i in range(LUMPS)]
    if any(start < 0 or size < 0 or start + size > len(data) for start, size in lump):
        raise ValueError("truncated BSP")

    start, size = lump[ENTITIES]
    pairs = re.findall(r'"([^"]*)"\s+"([^"]*)"', cstring(data[start : start + size]))

    external: list[str] = []
    start, size = lump[TEXTURES]
    if size >= 4:
        count = struct.unpack_from("<i", data, start)[0]
        for offset in struct.unpack_from(f"<{count}i", data, start + 4):
            if offset < 0:
                continue
            name = cstring(data[start + offset : start + offset + 16]).lower()
            if struct.unpack_from("<I", data, start + offset + 24)[0] == 0:  # no pixels inside the map
                external.append(name)
    return pairs, external


def read_wad(data: bytes) -> set[str]:
    if data[:4] not in (b"WAD3", b"WAD2"):
        raise ValueError("not a WAD")
    count, table = struct.unpack_from("<ii", data, 4)
    return {cstring(data[table + 32 * i + 16 : table + 32 * i + 32]).lower() for i in range(count)}


def asset_path(value: str) -> str | None:
    """Turn an entity value into a path relative to cstrike/, or None when it is not a model, sprite or sound."""
    path = re.sub(r"/+", "/", value.strip().replace("\\", "/")).lstrip("/")
    if ".." in path.split("/"):  # --fix writes to this path, so a hostile map must not point outside the pack
        return None
    if path.lower().endswith((".mdl", ".spr")):
        return path
    if path.lower().endswith(".wav"):
        path = path.lstrip("*!+")
        return path if path.lower().startswith("sound/") else f"sound/{path}"
    return None


def from_game(path: str) -> bool:
    parts = path.lower().split("/")
    if len(parts) == 2:  # models/x.mdl, sprites/x.spr, sound/x.wav
        return True
    return parts[1] == "player" if parts[0] == "models" else parts[0] == "sound" and parts[1] in GAME_SOUND_DIRS


def scan(cstrike: Path) -> list[MapInfo]:
    shipped = {p.relative_to(cstrike).as_posix().lower(): p.relative_to(cstrike).as_posix() for p in cstrike.rglob("*") if p.is_file()}
    loose = {p.name.lower(): p.relative_to(cstrike).as_posix() for p in (cstrike / "maps").iterdir() if asset_path(p.name)}
    wads = {p.stem.lower(): read_wad(p.read_bytes()) for p in cstrike.glob("*.wad")}
    pack_textures = set().union(*wads.values()) if wads else set()
    result = []
    for path in sorted((cstrike / "maps").glob("*.bsp"), key=lambda p: p.name.lower()):
        key = path.stem.lower()
        info = MapInfo(path.stem, path.stat().st_size)
        info.res = f"maps/{key}.res" in shipped
        info.nav = f"maps/{key}.nav" in shipped
        info.radar = f"overviews/{key}.txt" in shipped
        pairs, external = read_bsp(path.read_bytes())
        needed: dict[str, str] = {}  # lowercase path -> as the map writes it, which is what a Linux server looks for
        for name, value in pairs:
            if name == "classname":
                info.ct += value == "info_player_start"
                info.t += value == "info_player_deathmatch"
            elif name == "wad":
                listed = {re.split(r"[\\/]", w)[-1].lower().removesuffix(".wad") for w in value.split(";") if w.strip()}
                info.needs_game_wad = bool(listed & GAME_WADS)
                info.wads = sorted(w for w in listed - GAME_WADS - wads.keys() if w.isprintable())
            elif asset := asset_path(value):
                needed.setdefault(asset.lower(), asset)
        info.other_case = {needed[k]: shipped[k] for k in sorted(needed.keys() & shipped.keys()) if needed[k] != shipped[k]}
        for asset in (needed[key] for key in sorted(needed.keys() - shipped.keys())):
            if from_game(asset):
                info.game_files.append(asset)
            elif source := loose.get(asset.rsplit("/", 1)[-1].lower()):
                info.misplaced[asset] = source
            else:
                info.files.append(asset)
        info.textures = len(set(external) - pack_textures)
        result.append(info)
    return result


def render(maps: list[MapInfo]) -> str:
    complete = [m for m in maps if m.complete]
    lines = [
        "# Map catalog",
        "",
        "Generated by `python3 scripts/map_report.py --write`. Do not edit by hand.",
        "",
        f"**{len(complete)} of {len(maps)} maps** ship every custom file they ask for. The other "
        f"{len(maps) - len(complete)} ask for something that is absent or in the wrong folder.",
        "",
        "- **Slots**: counter-terrorist and terrorist spawn points inside the map. `0` on one side is common in Zombie",
        "  Plague maps, where everybody spawns together.",
        "- **Missing files**: models, sprites and sounds that the map names and the pack does not have. Files in folders",
        "  that the base game also uses (`models/player`, `sound/ambience`...) are left out, because they may come from it.",
        "- **Misplaced**: the pack has a file with that name, but loose in `cstrike/maps/`, where the game does not look",
        "  for it. `python3 scripts/map_report.py --fix` copies them to the right place.",
        "- **WAD**: `missing` means textures that no shipped or base game WAD can provide. `check` means that a custom WAD",
        "  is absent, but a base game WAD in the map's list may have the textures.",
        "",
        "| Map | MB | Slots CT/T | `.res` | Bots | Radar | Missing files | Misplaced | WAD |",
        "|---|---:|---:|:-:|:-:|:-:|---:|---:|---|",
    ]
    mark = lambda on: "yes" if on else ""
    for m in maps:
        wad = "" if m.wad_status == "ok" else f"{m.wad_status}: {', '.join(f'`{w}`' for w in m.wads)}"
        lines.append(
            f"| `{m.name}` | {m.size / 1e6:.1f} | {m.ct}/{m.t} | {mark(m.res)} | {mark(m.nav)} | {mark(m.radar)} "
            f"| {len(m.files) or ''} | {len(m.misplaced) or ''} | {wad} |"
        )
    lines += ["", "## Missing files by map", ""]
    for m in maps:
        if m.files:
            lines += [f"<details><summary><code>{m.name}</code>: {len(m.files)}</summary>", ""]
            lines += [f"- `{f}`" for f in m.files] + ["", "</details>"]
    lines += ["", "## Different letter case", ""]
    lines += ["The pack has these files, but the map writes the path with other capital letters. It makes no difference on"]
    lines += ["Windows. On a Linux server or FastDL host, check that they load. They do not count as missing above.", ""]
    lines += ["| Map | The map asks for | The pack has |", "|---|---|---|"]
    lines += [f"| `{m.name}` | `{want}` | `{have}` |" for m in maps for want, have in m.other_case.items()]
    return "\n".join(lines) + "\n"


def describe(m: MapInfo) -> str:
    out = [f"{m.name}: {m.size / 1e6:.1f} MB, {m.ct} CT / {m.t} T spawns"]
    out += [f"  missing file  {f}" for f in m.files]
    out += [f"  misplaced     {want}  (the pack has {have})" for want, have in m.misplaced.items()]
    out += [f"  other case    {want}  (the pack has {have})" for want, have in m.other_case.items()]
    if m.wad_status != "ok":
        out += [f"  WAD {m.wad_status}   {w}.wad ({m.textures} textures not in the pack)" for w in m.wads]
    out += [f"  from the game? {f}" for f in m.game_files]
    return "\n".join(out + (["  nothing custom is missing"] if m.complete else []))


def fix(cstrike: Path, maps: list[MapInfo]) -> int:
    """Copy each misplaced file to the path the maps ask for. Never moves, deletes or overwrites anything."""
    wanted = {want: have for m in maps for want, have in m.misplaced.items()}
    for want, have in sorted(wanted.items()):
        target = cstrike / want
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(cstrike / have, target)
        print(f"{have} -> {want}")
    return len(wanted)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--map", metavar="NAME", help="show what one map is missing")
    group.add_argument("--complete", action="store_true", help="list the maps with nothing missing")
    group.add_argument("--fix", action="store_true", help="copy misplaced files to the path the maps ask for")
    group.add_argument("--write", action="store_true", help="regenerate docs/MAPS.md")
    group.add_argument("--check", action="store_true", help="fail when docs/MAPS.md is out of date")
    parser.add_argument("--root", type=Path, default=ROOT, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    maps, catalog = scan(args.root / "cstrike"), args.root / "docs" / "MAPS.md"

    if args.map:
        found = [m for m in maps if m.name.lower() == args.map.lower()]
        print(describe(found[0]) if found else f"no such map: {args.map}", file=sys.stdout if found else sys.stderr)
        return 0 if found else 2
    if args.complete:
        print("\n".join(m.name for m in maps if m.complete))
        return 0
    if args.fix:
        print(f"copied {fix(args.root / 'cstrike', maps)} file(s)")
        return 0
    if args.write:
        catalog.write_text(render(maps), encoding="utf-8")
        print(f"wrote {catalog.relative_to(args.root)}: {len(maps)} maps")
        return 0
    if args.check:
        current = catalog.read_text(encoding="utf-8") if catalog.exists() else ""
        if current == render(maps):
            print(f"docs/MAPS.md is up to date ({len(maps)} maps)")
            return 0
        print("docs/MAPS.md is out of date: run python3 scripts/map_report.py --write", file=sys.stderr)
        return 1

    broken = sorted((m for m in maps if m.files or m.misplaced), key=lambda m: -len(m.files) - len(m.misplaced))
    print(f"{len(maps)} maps, {sum(m.complete for m in maps)} with every custom file in place")
    print(f"{sum(bool(m.files) for m in maps)} miss models, sprites or sounds ({len({f for m in maps for f in m.files})} files)")
    print(f"{sum(bool(m.misplaced) for m in maps)} have files in the wrong folder ({len({f for m in maps for f in m.misplaced})} files)")
    print(f"{sum(bool(m.other_case) for m in maps)} write a path with other capital letters ({len({f for m in maps for f in m.other_case})} files)")
    print(f"{sum(m.wad_status == 'missing' for m in maps)} miss a WAD, {sum(m.wad_status == 'check' for m in maps)} to check")
    print("\nMost incomplete (missing + misplaced):")
    for m in broken[:12]:
        print(f"  {len(m.files):3} + {len(m.misplaced):<3} {m.name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

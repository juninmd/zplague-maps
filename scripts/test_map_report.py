"""Run with: python3 -m unittest discover -s scripts"""

import contextlib
import io
import struct
import tempfile
import unittest
from pathlib import Path

import map_report


def bsp(entities: str, textures: dict[str, bool]) -> bytes:
    """Build a minimal BSP. `textures` maps each name to whether its pixels are inside the map."""
    miptex, offsets = b"", []
    for name, embedded in textures.items():
        offsets.append(4 + 4 * len(textures) + len(miptex))
        miptex += struct.pack("<16s6I", name.encode(), 16, 16, 40 if embedded else 0, 0, 0, 0)
    texture_lump = struct.pack(f"<i{len(offsets)}i", len(offsets), *offsets) + miptex
    entity_lump, header = entities.encode() + b"\0", 4 + 15 * 8
    lumps = [(0, 0)] * 15
    lumps[0] = (header, len(entity_lump))
    lumps[2] = (header + len(entity_lump), len(texture_lump))
    table = b"".join(struct.pack("<ii", *lump) for lump in lumps)
    return struct.pack("<i", 30) + table + entity_lump + texture_lump


def wad(*names: str) -> bytes:
    entries = b"".join(struct.pack("<iiibbh16s", 0, 0, 0, 67, 0, 0, n.encode()) for n in names)
    return b"WAD3" + struct.pack("<ii", len(names), 12) + entries


ENTITIES = """{
"classname" "worldspawn"
"wad" "\\\\half-life\\\\valve\\\\halflife.wad;C:/maps/custom.wad"
}
{ "classname" "info_player_start" }
{ "classname" "info_player_deathmatch" }
{ "classname" "info_player_deathmatch" }
{ "classname" "env_model" "model" "models/pack/tree.mdl" }
{ "classname" "env_model" "model" "models/pack/absent.mdl" }
{ "classname" "env_model" "model" "models/pack/Loose.mdl" }
{ "classname" "env_model" "model" "models/player/gsg9/gsg9.mdl" }
{ "classname" "ambient_generic" "message" "pack/Wind.wav" }
{ "classname" "func_wall" "model" "*12" }
"""


class MapReportTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        for folder in ("cstrike/maps", "cstrike/models/pack", "docs"):
            (self.root / folder).mkdir(parents=True)
        self.put("models/pack/Tree.mdl", b"tree")
        self.put("maps/loose.mdl", b"loose")
        self.put("maps/zm_Demo.bsp", bsp(ENTITIES, {"INSIDE": True, "outside": False}))
        self.put("maps/zm_demo.res", b"")

    def put(self, path: str, data: bytes):
        (self.root / "cstrike" / path).write_bytes(data)

    def demo(self) -> map_report.MapInfo:
        return map_report.scan(self.root / "cstrike")[0]

    def run_cli(self, *args: str) -> tuple[int, str]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = map_report.main([*args, "--root", str(self.root)])
        return code, out.getvalue()

    def test_spawns_and_companion_files(self):
        m = self.demo()
        self.assertEqual((m.name, m.ct, m.t, m.res, m.nav), ("zm_Demo", 1, 2, True, False))

    def test_splits_missing_misplaced_and_base_game_files(self):
        m = self.demo()
        self.assertEqual(m.files, ["models/pack/absent.mdl", "sound/pack/Wind.wav"])
        self.assertEqual(m.misplaced, {"models/pack/Loose.mdl": "maps/loose.mdl"})
        self.assertEqual(m.game_files, ["models/player/gsg9/gsg9.mdl"])

    def test_tells_when_only_the_letter_case_differs(self):
        self.assertEqual(self.demo().other_case, {"models/pack/tree.mdl": "models/pack/Tree.mdl"})
        self.assertIn("other case    models/pack/tree.mdl", self.run_cli("--map", "zm_demo")[1])

    def test_fix_never_writes_outside_the_pack(self):
        self.put("maps/zm_Demo.bsp", bsp(ENTITIES.replace("models/pack/Loose.mdl", "models/../../../Loose.mdl"), {}))
        self.assertIn("copied 0 file(s)", self.run_cli("--fix")[1])
        self.assertFalse((self.root.parent / "Loose.mdl").exists())

    def test_wad_is_only_reported_while_textures_are_unresolved(self):
        self.assertEqual((self.demo().wad_status, self.demo().wads), ("check", ["custom"]))
        self.put("maps/zm_Demo.bsp", bsp(ENTITIES.replace("halflife", "other"), {"outside": False}))
        self.assertEqual(self.demo().wad_status, "missing")
        self.put("custom.wad", wad("OUTSIDE"))
        self.put("other.wad", wad("x"))
        self.assertEqual(self.demo().wad_status, "ok")

    def test_fix_copies_to_the_expected_path_and_keeps_the_original(self):
        self.assertIn("copied 1 file(s)", self.run_cli("--fix")[1])
        self.assertEqual((self.root / "cstrike/models/pack/Loose.mdl").read_bytes(), b"loose")
        self.assertTrue((self.root / "cstrike/maps/loose.mdl").exists())
        self.assertEqual(self.demo().misplaced, {})

    def test_check_fails_until_the_catalog_is_written(self):
        self.assertEqual(self.run_cli("--check")[0], 1)
        self.assertEqual(self.run_cli("--write")[0], 0)
        self.assertEqual(self.run_cli("--check")[0], 0)
        self.assertIn("| `zm_Demo` |", (self.root / "docs/MAPS.md").read_text())

    def test_complete_lists_only_complete_maps_one_per_line(self):
        self.put("maps/zm_Complete.bsp", bsp('{"classname" "worldspawn"}', {}))
        self.put("maps/zm_Other.bsp", bsp('{"classname" "worldspawn"}', {}))
        self.assertEqual(self.run_cli("--complete"), (0, "zm_Complete\nzm_Other\n"))

    def test_unknown_map_and_broken_bsp(self):
        self.assertEqual(self.run_cli("--map", "nope")[0], 2)
        with self.assertRaises(ValueError):
            map_report.read_bsp(b"\x1e\0\0\0" + b"\xff" * 120)


if __name__ == "__main__":
    unittest.main()

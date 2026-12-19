#!/usr/bin/env python3
"""Check asset paths for case errors that break Linux servers and FastDL."""

from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent.parent
CSTRIKE = ROOT / "cstrike"
MAPS = CSTRIKE / "maps"


def main() -> int:
    errors: list[str] = []
    files: list[str] = []
    for path in sorted(CSTRIKE.rglob("*")):
        if path.is_file():
            files.append(path.relative_to(CSTRIKE).as_posix())

    seen: dict[str, str] = {}
    for rel in files:
        suffix = Path(rel).suffix
        if suffix != suffix.lower():
            errors.append(f"{rel}: extension must be lowercase")
        key = rel.lower()
        if key in seen:
            errors.append(f"{rel}: collides case-insensitively with {seen[key]}")
        seen[key] = rel

    exact = set(files)
    lower = {rel.lower(): rel for rel in files}

    maps = {Path(rel).stem for rel in files if rel.startswith("maps/") and rel.endswith(".bsp")}
    map_lower = {name.lower(): name for name in maps}
    checked_refs = 0
    res_count = 0

    for res in sorted(MAPS.glob("*")):
        if res.suffix.lower() != ".res":
            continue
        res_count += 1
        base = res.stem
        if base not in maps:
            if base.lower() in map_lower:
                errors.append(f"maps/{res.name}: filename case differs from maps/{map_lower[base.lower()]}.bsp")
            else:
                errors.append(f"maps/{res.name}: no matching .bsp in cstrike/maps")
            continue
        text = res.read_bytes().decode("latin1")
        for lineno, line in enumerate(text.splitlines(), 1):
            entry = line.strip()
            if not entry or entry.startswith("//"):
                continue
            rel = entry.replace("\\", "/")
            if rel in exact:
                checked_refs += 1
                continue
            if rel.lower() in lower:
                errors.append(
                    f"maps/{res.name}:{lineno}: {rel} -> on disk is {lower[rel.lower()]}"
                )
                checked_refs += 1

    for error in errors:
        print(f"ERROR: {error}", file=sys.stderr)
    if errors:
        print(f"validate_assets: {len(errors)} error(s)", file=sys.stderr)
        return 1
    print(
        f"validate_assets: ok ({len(files)} files, {res_count} .res, "
        f"{checked_refs} shipped .res references checked)"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

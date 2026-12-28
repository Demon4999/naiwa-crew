#!/usr/bin/env python3
"""Remove the legacy naiwa-crew preset row from a DSH profile patch.

Older versions of this repository installed the mode by appending a top-level
``- id: preset-naiwa-crew`` declaration to ``profiles/<name>/cordis.patch.yml``.
That declaration points at obsolete plugin packages and uses an invalid
``text:`` persona key. New installations ship the mode as a DSH bundle, so the
legacy row has to go before installing the bundle: otherwise the profile patch
would override the bundle's row with the broken one.

This script removes only that single top-level row; everything else in the
profile patch is preserved byte-for-byte. A timestamped backup is written
before the file is changed. Running it when no legacy row exists is a no-op.
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path

LEGACY_ID = "preset-naiwa-crew"


def _row_pattern(legacy_id: str) -> re.Pattern[str]:
    return re.compile(
        r"^-\s+id:\s*['\"]?" + re.escape(legacy_id) + r"['\"]?\s*(?:#.*)?$"
    )


def has_legacy_row(text: str, legacy_id: str = LEGACY_ID) -> bool:
    pattern = _row_pattern(legacy_id)
    return any(pattern.match(line) for line in text.splitlines())


def remove_legacy_row(text: str, legacy_id: str = LEGACY_ID) -> tuple[str, bool]:
    """Return ``(new_text, removed)`` without touching any other row."""
    lines = text.splitlines()
    pattern = _row_pattern(legacy_id)
    start = next((i for i, line in enumerate(lines) if pattern.match(line)), None)
    if start is None:
        return text, False

    end = start + 1
    while end < len(lines) and (lines[end].strip() == "" or lines[end][0] in " \t"):
        end += 1

    remaining = lines[:start] + lines[end:]
    if not remaining:
        return "", True
    newline = "\r\n" if "\r\n" in text else "\n"
    result = newline.join(remaining)
    if text.endswith(("\n", "\r")):
        result += newline
    return result, True


def find_profile_patch(
    patch: Path | None = None,
    profile: str | None = None,
    home: Path | None = None,
) -> Path:
    if patch is not None:
        return patch
    if home is None:
        home = Path(os.environ.get("DSH_HOME") or Path.home() / ".dsh")
    profiles = home / "profiles"
    if profile:
        candidate = profiles / profile / "cordis.patch.yml"
        if not candidate.is_file():
            raise FileNotFoundError(f"profile patch not found: {candidate}")
        return candidate
    candidates = sorted(profiles.glob("*/cordis.patch.yml"))
    if not candidates:
        raise FileNotFoundError(
            f"no profile patches under {profiles}; pass --patch explicitly"
        )
    legacy = [
        path
        for path in candidates
        if has_legacy_row(path.read_text(encoding="utf-8"))
    ]
    if len(legacy) == 1:
        return legacy[0]
    if len(legacy) > 1:
        names = ", ".join(path.parent.name for path in legacy)
        raise RuntimeError(
            f"legacy row found in multiple profiles ({names}); pass --profile NAME or --patch PATH"
        )
    return max(candidates, key=lambda path: path.stat().st_mtime)


def _default_backup_dir(patch: Path, home: Path | None) -> Path:
    if home is not None:
        return home / ".dsh-backup"
    resolved = patch.resolve()
    if resolved.parent.parent.name == "profiles":
        return resolved.parent.parent.parent / ".dsh-backup"
    return resolved.parent / ".dsh-backup"


def migrate(
    patch: Path,
    backup_dir: Path | None = None,
    legacy_id: str = LEGACY_ID,
) -> dict[str, object]:
    """Remove the legacy row from ``patch``; return a small result summary."""
    patch = Path(patch)
    if not patch.is_file():
        raise FileNotFoundError(f"profile patch not found: {patch}")
    with patch.open("r", encoding="utf-8", newline="") as handle:
        original = handle.read()
    updated, removed = remove_legacy_row(original, legacy_id)
    result: dict[str, object] = {
        "patch": str(patch),
        "removed": removed,
        "backup": None,
    }
    if not removed:
        return result

    directory = backup_dir or _default_backup_dir(patch, None)
    directory.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    backup = directory / f"{patch.parent.name}-cordis.patch.yml.{stamp}.bak"
    shutil.copy2(patch, backup)
    with patch.open("w", encoding="utf-8", newline="") as handle:
        handle.write(updated)
    result["backup"] = str(backup)
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--patch", type=Path, help="path to cordis.patch.yml")
    parser.add_argument("--profile", help="profile name under $DSH_HOME/profiles")
    parser.add_argument("--backup-dir", type=Path, help="where to put the backup")
    parser.add_argument("--legacy-id", default=LEGACY_ID, help="row id to remove")
    args = parser.parse_args(argv)

    try:
        patch = find_profile_patch(args.patch, args.profile)
        result = migrate(patch, args.backup_dir, args.legacy_id)
    except (FileNotFoundError, RuntimeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    if not result["removed"]:
        print(f"No legacy '{args.legacy_id}' row in {result['patch']}; nothing to do.")
        return 0
    print(f"Removed legacy '{args.legacy_id}' row from {result['patch']}")
    print(f"Backup written to {result['backup']}")
    print("Now install the bundle, e.g. via DSH's plugin manager or: dsh plugin install <repo-or-path>")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

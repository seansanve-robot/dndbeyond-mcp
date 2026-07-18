"""Smoke test for the D&D Beyond MCP server.

Run from the project root (the folder containing server.py):

    python tests/test_smoke.py

Offline checks (tool registration + dice roller) always run and must pass.
The live SRD search hits the network (Open5e); if you're offline it's reported
as a SKIP, not a failure. Pass a public character ID to also exercise
get_character:

    python tests/test_smoke.py --character 12345678
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys

# Make sure we can import server.py from the project root regardless of cwd.
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import server  # noqa: E402

EXPECTED_TOOLS = {
    "get_character",
    "roll_dice",
    "search_spells",
    "search_monsters",
    "search_magic_items",
    "list_campaigns",
    "get_campaign",
}


def check(label: str, condition: bool, detail: str = "") -> bool:
    mark = "PASS" if condition else "FAIL"
    print(f"[{mark}] {label}" + (f" -- {detail}" if detail else ""))
    return condition


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--character", help="Public D&D Beyond character ID to test get_character")
    args = parser.parse_args()

    failures = 0

    # 1. Tool registration (offline)
    tools = asyncio.run(server.mcp.list_tools())
    names = {t.name for t in tools}
    if not check("all 7 tools registered", names == EXPECTED_TOOLS,
                 f"{len(names)} found"):
        failures += 1
        missing = EXPECTED_TOOLS - names
        extra = names - EXPECTED_TOOLS
        if missing:
            print("       missing:", ", ".join(sorted(missing)))
        if extra:
            print("       unexpected:", ", ".join(sorted(extra)))

    # 2. Dice roller (offline, deterministic-enough assertions)
    out = server.roll_dice("2d6+3")
    if not check("roll_dice parses '2d6+3'", "2d6" in out and "**" in out, out):
        failures += 1

    adv = server.roll_dice("adv d20+5")
    if not check("roll_dice handles advantage", "advantage" in adv, adv.replace("\n", " ")):
        failures += 1

    err = server.roll_dice("gibberish")
    if not check("roll_dice rejects junk", "Could not parse" in err, err):
        failures += 1

    # Bounds: 1d20 must land in [1, 20]
    in_range = all(1 <= int(server.roll_dice("d20").split("**")[1].split("**")[0]) <= 20
                   for _ in range(20))
    if not check("d20 stays in [1,20] over 20 rolls", in_range):
        failures += 1

    # 3. Live SRD search (network; SKIP if offline / unreachable)
    try:
        spell = server.search_spells("fireball", limit=1)
    except Exception as e:  # noqa: BLE001 - any network/env issue is a skip, not a failure
        spell = f"Open5e error: {e}"
    if spell.startswith("Open5e error"):
        print(f"[SKIP] search_spells('fireball') -- no network ({spell.splitlines()[0]})")
    elif not check("search_spells('fireball') returns Fireball", "Fireball" in spell):
        failures += 1

    # 4. Optional: real character sheet
    if args.character:
        sheet = server.get_character(args.character)
        ok = sheet.startswith("#") and "not public" not in sheet and "not found" not in sheet
        if not check(f"get_character({args.character})", ok, sheet.splitlines()[0]):
            failures += 1
    else:
        print("[SKIP] get_character -- pass --character <ID> to test a public sheet")

    print()
    if failures:
        print(f"smoke test FAILED ({failures} check(s) failed)")
        return 1
    print("smoke test passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

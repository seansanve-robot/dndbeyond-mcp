"""D&D Beyond MCP server.

D&D Beyond has NO official public API. This server uses unofficial, undocumented
endpoints that Wizards of the Coast may change or remove at any time, plus the
open-licensed Open5e SRD API for game-content search. Use it for personal use and
respect D&D Beyond's terms of service.

Tools exposed:
  - get_character          Fetch a public character sheet (character-service v5)
  - roll_dice              Roll dice from standard notation, e.g. "2d6+3", "adv d20+5"
  - search_spells          Search SRD spells (Open5e)
  - search_monsters        Search SRD monsters (Open5e)
  - search_magic_items     Search SRD magic items (Open5e)
  - list_campaigns         List your campaigns (requires DDB_COBALT_COOKIE)
  - get_campaign           Details for one campaign (requires DDB_COBALT_COOKIE)
"""

from __future__ import annotations

import os
import random
import re
from typing import Any

import httpx
from mcp.server.fastmcp import FastMCP

# Optional: load a local .env for the cobalt cookie when running by hand.
try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:
    pass

mcp = FastMCP("dndbeyond")

# --------------------------------------------------------------------------- #
# Config / constants
# --------------------------------------------------------------------------- #
CHARACTER_BASE = "https://character-service.dndbeyond.com/character/v5/character"
AUTH_TOKEN_URL = "https://auth-service.dndbeyond.com/v1/cobalt-token"
OPEN5E_BASE = "https://api.open5e.com/v1"
USER_AGENT = "dndbeyond-mcp/1.0 (personal use)"
TIMEOUT = httpx.Timeout(30.0)

# Cobalt session cookie from your browser (dndbeyond.com -> CobaltSession).
# Only needed for the campaign tools. Set it in the MCP env config or a .env file.
COBALT_COOKIE = os.environ.get("DDB_COBALT_COOKIE", "").strip()


def _client(**kwargs: Any) -> httpx.Client:
    headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    headers.update(kwargs.pop("headers", {}))
    return httpx.Client(timeout=TIMEOUT, headers=headers, follow_redirects=True, **kwargs)


# --------------------------------------------------------------------------- #
# Character sheet
# --------------------------------------------------------------------------- #
def _ability_mod(score: int) -> int:
    return (score - 10) // 2


def _fmt_mod(n: int) -> str:
    return f"+{n}" if n >= 0 else str(n)


@mcp.tool()
def get_character(character_id: str, raw: bool = False) -> str:
    """Fetch a D&D Beyond character sheet by ID.

    The character's privacy must be set to Public (or Campaign Only) on D&D Beyond.
    Find the ID in the sheet URL: dndbeyond.com/characters/<ID>.

    Args:
        character_id: Numeric character ID from the sheet URL.
        raw: If true, return the full raw JSON instead of a formatted summary.
    """
    cid = re.sub(r"\D", "", str(character_id))
    if not cid:
        return "Invalid character_id. Pass the number from dndbeyond.com/characters/<ID>."

    url = f"{CHARACTER_BASE}/{cid}"
    try:
        with _client() as c:
            resp = c.get(url, params={"includeCustomItems": "true"})
    except httpx.HTTPError as e:
        return f"Network error contacting character-service: {e}"

    if resp.status_code == 403:
        return (
            f"Character {cid} is not public. Set the sheet's privacy to Public "
            "(or Campaign Only) on D&D Beyond, then retry."
        )
    if resp.status_code == 404:
        return f"Character {cid} not found."
    if resp.status_code != 200:
        return f"Unexpected status {resp.status_code} from character-service."

    payload = resp.json()
    data = payload.get("data", payload)

    if raw:
        import json

        return json.dumps(data, indent=2)[:60000]

    return _summarize_character(data)


def _summarize_character(d: dict) -> str:
    name = d.get("name", "Unknown")
    lines: list[str] = [f"# {name}"]

    # Race / classes / level
    race = (d.get("race") or {}).get("fullName") or (d.get("race") or {}).get("baseName") or ""
    classes = d.get("classes") or []
    class_str = ", ".join(
        f"{(c.get('definition') or {}).get('name', '?')} {c.get('level', '')}".strip()
        for c in classes
    )
    total_level = sum(c.get("level", 0) for c in classes)
    header = " ".join(x for x in [race, class_str] if x)
    if header:
        lines.append(header + (f"  (level {total_level})" if total_level else ""))

    # Ability scores. DDB stores base stats in `stats`, overrides/bonuses elsewhere;
    # we present base scores which is what most people want at a glance.
    stat_names = {1: "STR", 2: "DEX", 3: "CON", 4: "INT", 5: "WIS", 6: "CHA"}
    stats = {s.get("id"): s.get("value") for s in (d.get("stats") or []) if s.get("value")}
    if stats:
        lines.append("\n## Ability scores")
        for sid in range(1, 7):
            val = stats.get(sid)
            if val is not None:
                lines.append(f"- {stat_names[sid]}: {val} ({_fmt_mod(_ability_mod(val))})")

    # HP
    base_hp = d.get("baseHitPoints")
    if base_hp is not None:
        bonus = (d.get("bonusHitPoints") or 0)
        removed = (d.get("removedHitPoints") or 0)
        temp = (d.get("temporaryHitPoints") or 0)
        lines.append(f"\n## Hit points\n- Base max: {base_hp + bonus}")
        if removed:
            lines.append(f"- Damage taken: {removed}")
        if temp:
            lines.append(f"- Temp HP: {temp}")

    # Currencies
    cur = d.get("currencies") or {}
    if cur:
        coins = ", ".join(f"{v} {k}" for k, v in cur.items() if v)
        if coins:
            lines.append(f"\n## Currency\n- {coins}")

    # Inventory (names only, capped)
    inv = d.get("inventory") or []
    if inv:
        names = [(i.get("definition") or {}).get("name") for i in inv]
        names = [n for n in names if n]
        lines.append(f"\n## Inventory ({len(names)} items)")
        lines.append(", ".join(names[:40]) + (" …" if len(names) > 40 else ""))

    # Spells (known/prepared names across sources)
    spell_names: set[str] = set()
    spells_block = d.get("spells") or {}
    for src in spells_block.values():
        if isinstance(src, list):
            for s in src:
                nm = (s.get("definition") or {}).get("name")
                if nm:
                    spell_names.add(nm)
    class_spells = d.get("classSpells") or []
    for cs in class_spells:
        for s in cs.get("spells") or []:
            nm = (s.get("definition") or {}).get("name")
            if nm:
                spell_names.add(nm)
    if spell_names:
        ordered = sorted(spell_names)
        lines.append(f"\n## Spells ({len(ordered)})")
        lines.append(", ".join(ordered[:60]) + (" …" if len(ordered) > 60 else ""))

    lines.append(
        "\n_Tip: call get_character with raw=true for the full JSON "
        "(feats, proficiencies, modifiers, etc.)._"
    )
    return "\n".join(lines)


# --------------------------------------------------------------------------- #
# Dice roller (local, always works)
# --------------------------------------------------------------------------- #
_DICE_RE = re.compile(r"([+-]?)\s*(\d*)d(\d+)|([+-]?\s*\d+)", re.IGNORECASE)


@mcp.tool()
def roll_dice(expression: str) -> str:
    """Roll dice from standard notation.

    Supports things like: "d20", "2d6+3", "4d6", "1d8-1", "3d10+2d4+5".
    Prefix with "adv " or "dis " to roll a d20 check with advantage/disadvantage,
    e.g. "adv d20+5".

    Args:
        expression: Dice expression to evaluate.
    """
    expr = expression.strip().lower()
    mode = None
    if expr.startswith("adv"):
        mode, expr = "adv", expr[3:].strip()
    elif expr.startswith("dis"):
        mode, expr = "dis", expr[3:].strip()

    def roll_once(e: str):
        total = 0
        detail: list[str] = []
        found = False
        for m in _DICE_RE.finditer(e.replace(" ", "")):
            if m.group(3):  # NdM
                found = True
                sign = -1 if m.group(1) == "-" else 1
                count = int(m.group(2)) if m.group(2) else 1
                sides = int(m.group(3))
                if count > 1000 or sides > 1000:
                    raise ValueError("Dice too large.")
                rolls = [random.randint(1, sides) for _ in range(count)]
                total += sign * sum(rolls)
                detail.append(f"{'-' if sign < 0 else ''}{count}d{sides}{rolls}")
            elif m.group(4):  # flat modifier
                found = True
                val = int(m.group(4).replace(" ", ""))
                total += val
                detail.append(_fmt_mod(val))
        if not found:
            raise ValueError("No dice or numbers found.")
        return total, detail

    try:
        if mode:
            (t1, d1), (t2, d2) = roll_once(expr), roll_once(expr)
            chosen = max(t1, t2) if mode == "adv" else min(t1, t2)
            label = "advantage" if mode == "adv" else "disadvantage"
            return (
                f"Rolling {expression} ({label}):\n"
                f"- Roll 1: {t1}  {' '.join(d1)}\n"
                f"- Roll 2: {t2}  {' '.join(d2)}\n"
                f"= **{chosen}**"
            )
        total, detail = roll_once(expr)
        return f"Rolling {expression}:  {'  '.join(detail)}  =  **{total}**"
    except ValueError as e:
        return f"Could not parse '{expression}': {e}"


# --------------------------------------------------------------------------- #
# SRD content search via Open5e
# --------------------------------------------------------------------------- #
def _open5e_search(resource: str, query: str, limit: int) -> list[dict]:
    # Open5e's `search` is full-text over name AND description, so e.g. searching
    # "fireball" can rank "Antimagic Field" first (its text mentions fireball).
    # Over-fetch, then re-rank so name matches win, and trim to the caller's limit.
    fetch = max(limit, 20)
    with _client() as c:
        resp = c.get(f"{OPEN5E_BASE}/{resource}/", params={"search": query, "limit": fetch})
        resp.raise_for_status()
        results = resp.json().get("results", [])

    q = query.strip().lower()

    def rank(item: dict) -> int:
        name = (item.get("name") or "").lower()
        if name == q:
            return 0
        if name.startswith(q):
            return 1
        if q in name:
            return 2
        return 3

    results.sort(key=rank)  # stable: preserves Open5e's order within each tier
    return results[:limit]


@mcp.tool()
def search_spells(query: str, limit: int = 5) -> str:
    """Search SRD spells by name/text (Open5e). Returns name, level, school, casting time, and description."""
    try:
        results = _open5e_search("spells", query, limit)
    except httpx.HTTPError as e:
        return f"Open5e error: {e}"
    if not results:
        return f"No SRD spells found for '{query}'."
    out = []
    for s in results:
        lvl = "Cantrip" if s.get("level_int") == 0 else f"Level {s.get('level_int')}"
        desc = (s.get("desc") or "").strip().replace("\n", " ")
        if len(desc) > 600:
            desc = desc[:600] + " …"
        out.append(
            f"## {s.get('name')}\n"
            f"{lvl} {s.get('school','')} · Casting time: {s.get('casting_time','?')} · "
            f"Range: {s.get('range','?')} · Duration: {s.get('duration','?')}\n\n{desc}"
        )
    return "\n\n".join(out)


@mcp.tool()
def search_monsters(query: str, limit: int = 5) -> str:
    """Search SRD monsters/statblocks by name (Open5e). Returns key stats and CR."""
    try:
        results = _open5e_search("monsters", query, limit)
    except httpx.HTTPError as e:
        return f"Open5e error: {e}"
    if not results:
        return f"No SRD monsters found for '{query}'."
    out = []
    for m in results:
        out.append(
            f"## {m.get('name')}  (CR {m.get('challenge_rating','?')})\n"
            f"{m.get('size','')} {m.get('type','')}, {m.get('alignment','')}\n"
            f"AC {m.get('armor_class','?')} · HP {m.get('hit_points','?')} "
            f"({m.get('hit_dice','?')}) · Speed {(m.get('speed') or {}).get('walk','?')} ft\n"
            f"STR {m.get('strength')} DEX {m.get('dexterity')} CON {m.get('constitution')} "
            f"INT {m.get('intelligence')} WIS {m.get('wisdom')} CHA {m.get('charisma')}"
        )
    return "\n\n".join(out)


@mcp.tool()
def search_magic_items(query: str, limit: int = 5) -> str:
    """Search SRD magic items by name/text (Open5e). Returns type, rarity, and description."""
    try:
        results = _open5e_search("magicitems", query, limit)
    except httpx.HTTPError as e:
        return f"Open5e error: {e}"
    if not results:
        return f"No SRD magic items found for '{query}'."
    out = []
    for it in results:
        desc = (it.get("desc") or "").strip().replace("\n", " ")
        if len(desc) > 700:
            desc = desc[:700] + " …"
        out.append(
            f"## {it.get('name')}\n"
            f"{it.get('type','?')} · {it.get('rarity','?')}"
            f"{' · requires attunement' if it.get('requires_attunement') else ''}\n\n{desc}"
        )
    return "\n\n".join(out)


# --------------------------------------------------------------------------- #
# Campaigns (require cobalt session cookie)
# --------------------------------------------------------------------------- #
def _get_bearer_token() -> str | None:
    """Exchange the CobaltSession cookie for a short-lived bearer token."""
    if not COBALT_COOKIE:
        return None
    with _client(headers={"Cookie": f"CobaltSession={COBALT_COOKIE}"}) as c:
        resp = c.post(AUTH_TOKEN_URL)
        resp.raise_for_status()
        return resp.json().get("token")


@mcp.tool()
def list_campaigns() -> str:
    """List the campaigns on your D&D Beyond account.

    Requires the DDB_COBALT_COOKIE environment variable (your browser's CobaltSession
    cookie value for dndbeyond.com). These endpoints are undocumented and may change.
    """
    if not COBALT_COOKIE:
        return (
            "DDB_COBALT_COOKIE is not set. To use campaign tools, copy your CobaltSession "
            "cookie value from dndbeyond.com (DevTools → Application → Cookies) and set it "
            "in the MCP server env. See the README."
        )
    try:
        token = _get_bearer_token()
        if not token:
            return "Could not obtain a bearer token — the cobalt cookie may be expired."
        with _client(headers={"Authorization": f"Bearer {token}"}) as c:
            resp = c.get("https://www.dndbeyond.com/api/campaign/stt/active-campaigns")
        if resp.status_code != 200:
            return (
                f"Campaign endpoint returned {resp.status_code}. This endpoint is undocumented "
                "and may have changed; the cobalt cookie may also be expired."
            )
        data = resp.json().get("data", resp.json())
        campaigns = data if isinstance(data, list) else data.get("campaigns", [])
        if not campaigns:
            return "No campaigns found on this account."
        lines = ["# Your campaigns"]
        for c in campaigns:
            lines.append(
                f"- **{c.get('name','?')}** (id {c.get('id')}) — "
                f"DM: {c.get('dmUsername','?')}, players: {len(c.get('playerCharacters') or c.get('characters') or [])}"
            )
        return "\n".join(lines)
    except httpx.HTTPError as e:
        return f"Network/auth error: {e}"


@mcp.tool()
def get_campaign(campaign_id: str) -> str:
    """Fetch details for one campaign by ID (requires DDB_COBALT_COOKIE). Returns raw JSON."""
    if not COBALT_COOKIE:
        return "DDB_COBALT_COOKIE is not set. See list_campaigns / the README."
    cid = re.sub(r"\D", "", str(campaign_id))
    try:
        token = _get_bearer_token()
        if not token:
            return "Could not obtain a bearer token — the cobalt cookie may be expired."
        with _client(headers={"Authorization": f"Bearer {token}"}) as c:
            resp = c.get(f"https://www.dndbeyond.com/api/campaign/stt/campaigns/{cid}")
        if resp.status_code != 200:
            return f"Campaign endpoint returned {resp.status_code} (undocumented endpoint; may have changed)."
        import json

        return json.dumps(resp.json(), indent=2)[:60000]
    except httpx.HTTPError as e:
        return f"Network/auth error: {e}"


if __name__ == "__main__":
    mcp.run()

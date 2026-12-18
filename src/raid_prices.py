#!/usr/bin/env python3
"""Post WoW Forever raid consumable costs to a Discord webhook and build the price page, by role and class.
Pricing data from TradeSkillMaster (tradeskillmaster.com).

Setup (Windows PowerShell, one time):
  setx DISCORD_WEBHOOK_URL "https://discord.com/api/webhooks/..."   # keep this secret
  setx TSM_REALM "pvp-horde"
On GitHub (see .github/workflows/update-prices.yml) the same script runs every 3 hours with the webhook kept
in the repo's secrets, and only rebuilds when TradeSkillMaster has published new data.

Run:  python raid_prices.py --dry          (preview the Discord post in the terminal)
      python raid_prices.py --dry --html   (also write raid-consumables.html to open in a browser)
      python raid_prices.py                (build the page, upload it and post to Discord)
"""
import base64, calendar, csv, io, json, os, sys, time, urllib.error, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
GAME = os.environ.get("TSM_GAME", "forever").strip() or "forever"   # forever, classic, mop or retail
REGION = os.environ.get("TSM_REGION", "us").strip() or "us"
ON_GITHUB = os.environ.get("GITHUB_ACTIONS") == "true"
STATE_DIR = os.environ.get("STATE_DIR", "").strip() or HERE        # where the Discord message id and last update are kept
PAGE_FILE = os.environ.get("PAGE_FILE", "").strip() or "raid-consumables.html"
META = os.path.join(STATE_DIR, "tsm_last_update.json")
REALM = os.environ.get("TSM_REALM", "").strip(" \t\r\n\"'")
WEBHOOK = os.environ.get("DISCORD_WEBHOOK_URL", "").strip(" \t\r\n\"'")   # ignore stray spaces or quotes
PRICE_COLUMN, FALLBACK_COLUMN = "minBuyout", "marketValue"   # market value is used when nothing is listed
CACHE, MAX_AGE = os.path.join(HERE, "tsm_items.csv"), 3 * 3600  # TSM asks for one download per data update
VENDOR = {8925: 405}                                          # Crystal Vial: 5 for 20s 25c, so 4s 5c each (copper)

# Suggested amounts for one 3 hour raid night. The minimum kit is 1 flask, 5 of the main elixir, 20 food and 6 weapon buffs.
# Potions and explosives are not part of the minimum. When you tick one, the page suggests 5.
# The raid tab kinds: ck campfire kits, cp camp objects, rs repair and engineering, sc buff scrolls,
# cu cures and bandages, ut utility potions, pr protection potions. qb is the Blasted Lands quest buffs (one each).
QTY = {"fl": 1, "el": 5, "fd": 20, "wp": 6, "po": 5, "bm": 5, "qb": 1,
       "ck": 1, "cp": 1, "rs": 1, "sc": 6, "cu": 5, "ut": 3, "pr": 3}
HDR = {"User-Agent": "raid-consumables/1.0"}
URL = f"https://public-data.tradeskillmaster.com/{GAME}/{REGION}/realm/{REALM}/items.csv"

# Crafting: name -> (product id, {reagent id: quantity}), quantities after the Dec 11 hotfix.
RECIPES = {
    "Titans flask":    (13510, {8846: 20, 13423: 6, 13468: 1, 8925: 1}),
    "Supreme Power":  (13512, {13463: 20, 13465: 6, 13468: 1, 8925: 1}),
    "Distilled Wisdom": (13511, {13463: 20, 13467: 6, 13468: 1, 8925: 1}),
    "Phalanx":  (250329, {13464: 2, 8838: 2, 8925: 1}),
    "Mongoose": (13452, {13465: 2, 13466: 2, 8925: 1}),
    "Stoneshield": (13455, {13423: 3, 10620: 1, 8925: 1}),
}

def read_meta():
    try:
        return json.load(open(META, encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def write_meta(**kw):
    meta = read_meta()
    meta.update({k: v for k, v in kw.items() if v})
    os.makedirs(os.path.dirname(META), exist_ok=True)
    with open(META, "w", encoding="utf-8") as f:
        json.dump(meta, f, indent=1, sort_keys=True)


def load_rows(conditional=True):
    """The realm's TSM file. TSM asks for one download per data update, so a cached copy younger than 3 hours is
    reused, and otherwise the request says what we already have and TSM answers 'not modified' if nothing is new.
    Returns None when there is no new file and no cached copy (on GitHub, where nothing is cached)."""
    fresh = os.path.exists(CACHE) and time.time() - os.path.getmtime(CACHE) < MAX_AGE and not ON_GITHUB
    if fresh:
        text = open(CACHE, encoding="utf-8").read()
        return list(csv.reader(io.StringIO(text)))
    meta, hdr = (read_meta() if conditional else {}), dict(HDR)
    if meta.get("etag"):
        hdr["If-None-Match"] = meta["etag"]
    if meta.get("lastModified"):
        hdr["If-Modified-Since"] = meta["lastModified"]
    try:
        with urllib.request.urlopen(urllib.request.Request(URL, headers=hdr), timeout=30) as r:
            text = r.read().decode("utf-8-sig")
            write_meta(etag=r.headers.get("ETag"), lastModified=r.headers.get("Last-Modified"))
    except urllib.error.HTTPError as e:
        if e.code != 304:
            raise
        if ON_GITHUB or not os.path.exists(CACHE):
            return None
        os.utime(CACHE)
        text = open(CACHE, encoding="utf-8").read()
        return list(csv.reader(io.StringIO(text)))
    if not ON_GITHUB:
        with open(CACHE, "w", encoding="utf-8") as f:
            f.write(text)
    return list(csv.reader(io.StringIO(text)))


def read_prices(rows):
    if "--header" in sys.argv:
        print(rows[0]); print(rows[1]); sys.exit()
    head = [h.strip().lower() for h in rows[0]]
    for c in (PRICE_COLUMN, FALLBACK_COLUMN):
        if c.lower() not in head:
            sys.exit(f"Column {c!r} not found. Columns are: {rows[0]}")
    pc, fc = head.index(PRICE_COLUMN.lower()), head.index(FALLBACK_COLUMN.lower())
    id_col = next((i for i, h in enumerate(head) if "item" in h), 0)
    prices, estimated = {}, set()
    for r in rows[1:]:
        try:
            item, v = int(r[id_col]), int(float(r[pc]))
            if v <= 0:
                v = int(float(r[fc]))
                if v > 0:
                    estimated.add(item)
            if v > 0:
                prices[item] = v
        except (ValueError, IndexError):
            pass
    return prices, estimated


def gold(c):
    c = int(round(c))
    g, s = c // 10000, (c % 10000) // 100
    return f"{g}g {s}s" if g else f"{s}s"


def cheapest(ids, prices, estimated, extra=None):
    opts = [(p, i) for i in ids for p in [min([x for x in (prices.get(i), (extra or {}).get(i)) if x] or [0])] if p]
    return min(opts) if opts else None


def craft_unit_cost(product, prices, estimated):
    """Cost in copper to craft one of this item from AH materials (vendor price for Crystal Vial), or None."""
    for pid, mats in RECIPES.values():
        if pid == product:
            total = 0
            for item, qty in mats.items():
                c = cheapest([item], prices, estimated, VENDOR)
                if not c:
                    return None
                total += c[0] * qty
            return total
    return None


def item_cost(it, prices, estimated):
    c = cheapest(it["ids"], prices, estimated)
    return (c[0] * it["qty"], c[1] in estimated) if c else (None, False)



# ---------------------------------------------------------------------------------------------
# Every consumable, once. key: (label, item ids, kind, note, priority tag, buff groups, extras)
# ids: alternatives, the cheapest listed one is used. A label with " / " links each part to its own id.
# kind: fl flask, el elixir, fd food, wp weapon buff, po potion or rune, bm explosive, qb quest buff, plus the raid tab kinds in QTY.
# tag: up = damage or healing boost, def = defensive, mana = mana, opt = minor optimization (the raid tab has its own).
# groups: buff types. Two items that share a group do not stack, so the page lets you tick only one of them.
# extras: q (own suggested amount), free (you make it yourself, costs nothing on the AH),
#         req / in_ / par (only worth it with another item, shown next to it).
# Sources: Wowhead WoW Forever class guides, "Enchants and consumables" pages, read Dec 17 2026.
# ---------------------------------------------------------------------------------------------
NOAH = " Not listed on the AH right now."
C = {}


def K(key, label, ids, kind, note="", tag="up", groups=(), **kw):
    C[key] = dict(label=label, ids=ids, kind=kind, note=note, tag=tag, groups=set(groups), **kw)


# Flasks: only one flask at a time.
K("titans", "Flask of the Titans", [13510], "fl", "+1200 HP", "def", ["flask"])
K("natprec", "Flask of Natural Precision", [274275], "fl", "+30 Stam, 2% less dodged or parried (Hyjal, Barrow Deeps)", "up", ["flask"])
K("nataggr", "Flask of Natural Aggression", [274274], "fl", "+2% crit (Hyjal, Barrow Deeps)", "up", ["flask"])
K("natacc", "Flask of Natural Accuracy", [274273], "fl", "+2% hit (Hyjal, Barrow Deeps)", "up", ["flask"])
K("natswift", "Flask of Natural Swiftness", [274276], "fl", "+2% haste (Hyjal, Barrow Deeps)", "up", ["flask"])
K("supreme", "Flask of Supreme Power", [13512], "fl", "+150 spell damage", "up", ["flask"])
K("wisdom", "Flask of Distilled Wisdom", [13511], "fl", "+2000 mana", "mana", ["flask"])
K("chromatic", "Flask of Chromatic Resistance", [13513], "fl", "magic resistance, for fights that need it", "def", ["flask"])
K("petrify", "Flask of Petrification", [13506], "fl", "Wowhead lists it for Feral tanks, situational", "opt", ["flask"])

# Elixirs and other 1 hour buffs: one of each buff type.
K("phalanx", "Elixir of the Phalanx", [250329], "el", "+400 HP, +500 armor", "def", ["hp", "armor"])
K("fort", "Elixir of Greater Fortitude", [250335], "el", "+400 HP (no armor)", "def", ["hp"])
K("gdef", "Elixir of Greater Defense", [13445], "el", "armor", "def", ["armor"])
K("brute", "Elixir of Brute Force", [13453], "el", "+18 Str, +18 Stam, same buff type as Fortitude", "def", ["hp"])
K("mongoose", "Elixir of the Mongoose", [13452], "el", "+25 Agi, +2% crit", "up", ["agi", "crit"])
K("gagi", "Elixir of Greater Agility", [9187], "el", "+25 Agi", "up", ["agi"])
K("cunning", "Elixir of Cunning", [250328], "el", "Agility, same buff type as Mongoose", "up", ["agi"])
K("jpower", "Juju Power", [12451], "el", "Strength, Wowhead says it overrides Greater Strength." + NOAH, "up", ["str"])
K("gstr", "Elixir of Greater Strength", [9206], "el", "+25 Str", "up", ["str"])
K("grizzly", "Elixir of the Grizzly", [250351], "el", "+25 Str, +2% crit", "up", ["str", "crit"])
K("ferocity", "Elixir of Ferocity", [250350], "el", "+18 Str, +18 Agi", "up", ["str", "agi"])
K("jmight", "Juju Might", [12460], "el", "attack power." + NOAH, "up", ["ap"])
K("firewater", "Distilled Firewater / Winterfall Firewater", [246948, 12820], "el", "attack power, take the cheaper", "up", ["ap"])
K("arthas", "Gift of Arthas", [9088], "el", "enemies take more damage, Wowhead lists it as highly important for tanks", "up", ["arthas"])
K("minorforce", "Elixir of Minor Force / Bogling Root", [247755, 5206], "el", "physical damage, Wowhead rates it low but it costs almost nothing", "opt", ["phys"])
K("trolls", "Troll's Blood Elixir", [3826], "el", "health regeneration", "opt", ["hpregen"])
K("gae", "Greater Arcane Elixir", [13454], "el", "+35 spell damage", "up", ["sp"])
K("arcane", "Arcane Elixir", [9155], "el", "spell damage, weaker and cheaper than Greater Arcane", "up", ["sp"])
K("holy", "Elixir of Holy Power", [21546], "el", "+40 Holy damage", "up", ["holy"])
K("firepow", "Elixir of Fire Power", [6373], "el", "fire damage", "up", ["fire"])
K("firechili", "Elixir of Fire Power (with Chili)", [6373], "el", "Wowhead lists it as boosting the Chili's fire damage, only worth it with the Chili", "opt", ["fire"],
  req="Dragonbreath Chili", par="Dragonbreath Chili", in_="fd")
K("shadowpow", "Elixir of Shadow Power", [9264], "el", "+40 Shadow damage", "up", ["shadow"])
K("shadowoilpow", "Elixir of Shadow Power (with Shadow Oil)", [9264], "el", "+40 Shadow damage, only worth it if Shadow Oil is your weapon buff", "opt", ["shadow"],
  req="Shadow Oil", par="Shadow Oil", in_="wp")
K("naturepow", "Elixir of Nature Power", [250343], "el", "+40 Nature damage", "up", ["nature"])
K("owl", "Elixir of the Owl", [250337], "el", "+25 Int, +2% crit", "up", ["crit"])
K("sagescrit", "Elixir of Sages", [250338], "el", "+2% crit, Wowhead lists it for when no Priest is in the raid", "up", ["crit"])
K("whale", "Elixir of the Whale", [250348], "el", "+2% crit, a healer pick on Wowhead", "up", ["crit"])
K("sages", "Elixir of the Sages", [13447], "el", "Intellect and Spirit", "opt", ["sages"])
K("gint", "Elixir of Greater Intellect", [9179], "el", "Intellect, only worth it with no Mage in the raid", "opt", ["int"])
K("gspirit", "Elixir of Greater Spirit", [250347], "el", "Spirit", "opt", ["spirit"])
K("gmb", "Greater Mageblood Elixir", [250341], "el", "+20 mp5", "mana", ["mp5"])
K("wicked", "Elixir of Wicked Regeneration", [250336], "el", "mana and health regeneration", "mana", ["mp5"])
K("cleric", "Greater Cleric's Elixir", [250333], "el", "+40 healing", "up", ["heal"])
K("scrollcat", "Scroll of Cat Familiar", [277493], "el", "+12 Int, Wowhead lists it for Mages", "opt", ["catfam"])
K("scrollprot", "Scroll of Protection IV", [10305], "el", "armor, Wowhead lists it for Mages", "def", ["scrollarmor"])
# Blasted Lands buffs: each repeatable quest turn-in gives one item (unique, so you carry one of each).
# Priced from the quest parts on the AH, see QUESTS below. Only one can be active at a time.
# Kind qb: the page lists them in their own extras section, not with the elixirs.
QN = " Repeatable quest, priced from the parts: "
K("roids", "R.O.I.D.S.", [8410], "qb", "+25 Strength for 1 hour, from Bloodmage Drazial." + QN + "3 Snickerfang Jowl, 2 Blasted Boar Lung, 1 Scorpok Pincer.", "up", ["bl"], q=1)
K("scorpok", "Ground Scorpok Assay", [8412], "qb", "+25 Agility for 1 hour, from Bloodmage Drazial." + QN + "3 Scorpok Pincer, 2 Vulture Gizzard, 1 Blasted Boar Lung.", "up", ["bl"], q=1)
K("lungjuice", "Lung Juice Cocktail", [8411], "qb", "+25 Stamina for 1 hour, from Bloodmage Drazial." + QN + "3 Blasted Boar Lung, 2 Scorpok Pincer, 1 Basilisk Brain.", "def", ["bl"], q=1)
K("cortex", "Cerebral Cortex Compound", [8423], "qb", "+25 Intellect for 1 hour, from Bloodmage Lynnore." + QN + "10 Basilisk Brain, 2 Vulture Gizzard.", "mana", ["bl"], q=1)
K("gizzard", "Gizzard Gum", [8424], "qb", "+25 Spirit for 1 hour, from Bloodmage Lynnore." + QN + "10 Vulture Gizzard, 2 Snickerfang Jowl.", "mana", ["bl"], q=1)
# quest reward -> parts handed in (item id: count). Parts: 8391 Snickerfang Jowl, 8392 Blasted Boar Lung,
# 8393 Scorpok Pincer, 8394 Basilisk Brain, 8396 Vulture Gizzard. Checked on outof.games (Forever) and gamingcy.
QUESTS = {8410: {8391: 3, 8392: 2, 8393: 1}, 8411: {8392: 3, 8393: 2, 8394: 1}, 8412: {8393: 3, 8396: 2, 8392: 1},
          8423: {8394: 10, 8396: 2}, 8424: {8396: 10, 8391: 2}}

# Food: one food buff. Dragonbreath Chili and the drinks are separate buffs and stack with it.
K("chowder", "Undermine Clam Chowder", [16766], "fd", "+15 Stamina, the cheap tank food", "def", ["food"])
K("stamfood", "Clam Linguine / Savory Turtle Stew", [250081, 250068], "fd", "Wowhead's top Stamina foods, take the cheaper", "def", ["food"])
K("sausage", "Spider Sausage", [17222], "fd", "Stamina", "def", ["food"])
K("sliders", "Savory Stag Sliders", [250065], "fd", "+15 Str, cheap Strength food", "up", ["food"])
K("strfood", "Smoked Desert Dumplings / Bear Bruscitti / Steaming Stag Steak", [20452, 250070, 250071], "fd", "+20 Str, take the cheapest", "up", ["food"])
K("sunfruit", "Blessed Sunfruit", [13810], "fd", "Strength." + NOAH, "up", ["food"])
K("tender", "Tender Wolf Steak", [18045, 12212], "fd", "+15 Agi (Jungle Stew is the Alliance one)", "up", ["food"])
K("agifood", "Swiftstrike Steak / Flank au Poivre", [250072, 250069], "fd", "+20 Agi, Iron Oven", "up", ["food"])
K("roguefood", "Poached Sunscale Salmon / Mightfish Steak", [13932, 13934], "fd", "Wowhead lists them for Rogues", "up", ["food"])
K("spfood", "Lobster Stew / Baked Salmon", [13933, 13935], "fd", "+28 spell damage", "up", ["food"])
K("nightfin", "Nightfin Soup", [13931], "fd", "+22 spell damage", "up", ["food"])
K("yellowtail", "Spotted Yellowtail", [6887], "fd", "Wowhead lists it as a cheap spell power food for Paladin tanks", "opt", ["food"])
K("bathachee", "Bat Hachee", [250067], "fd", "Wowhead lists it for Enhancement", "up", ["food"])
K("triage", "Triage Tea", [249868], "fd", "+22 healing", "up", ["food"])
K("sagestea", "Sage's Tea", [249870], "fd", "+44 healing", "up", ["food"])
K("smoothie", "Wicked Smoothie", [249876], "fd", "+20 Spirit", "mana", ["food"])
K("pamplona", "Soaring Pamplona", [250066], "fd", "+20 Int, Wowhead lists it for Balance." + NOAH, "up", ["food"])
K("chili", "Dragonbreath Chili", [12217], "fd", "Wowhead: eat your food first, then the Chili. Fire damage proc, scales with spell power", "up", ["chili"])
K("rumsey", "Rumsey Rum Black Label", [21151], "fd", "Stamina drink, stacks with food", "def", ["drink"])
K("rumseydark", "Rumsey Rum Dark", [21114], "fd", "weaker Stamina drink", "def", ["drink"])
K("grog", "Gordok Green Grog", [18269], "fd", "Stamina drink." + NOAH, "def", ["drink"])
K("warmrum", "Warmed Rumsey Rum with Cream", [227286], "fd", "Stamina drink." + NOAH, "def", ["drink"])
K("kreeg", "Kreeg's Stout Beatdown", [18284], "fd", "Spirit drink, a healer pick on Wowhead." + NOAH, "mana", ["drink"])

# Weapon buffs: one per weapon. Imbue scrolls, warlock stones and the off hand poison go on top.
K("stone", "Dense stone", [12404, 12643], "wp", "+8 weapon damage (Sharpening Stone for blades, Weightstone for blunt)", "up", ["wpn"])
K("elemstone", "Elemental Sharpening Stone", [18262], "wp", "+2% crit", "up", ["wpn"])
K("frostoil", "Frost Oil", [3829], "wp", "a tank weapon buff on Wowhead", "up", ["wpn"])
K("shadowoil", "Shadow Oil", [3824], "wp", "Shadow damage proc, Wowhead lists it for tanks, Retribution and Enhancement", "up", ["wpn"])
K("wizoil", "Wizard Oil", [20750], "wp", "+24 spell damage and healing", "up", ["wpn"])
K("bwizoil", "Brilliant Wizard Oil", [20749], "wp", "Wowhead's AoE pick for Retribution." + NOAH, "up", ["wpn"])
K("lmanaoil", "Lesser Mana Oil", [20747], "wp", "mana regen", "mana", ["wpn"])
K("lwizoil", "Lesser Wizard Oil", [20746], "wp", "small spell damage and healing", "up", ["wpn"])
K("instant", "Instant Poison VI", [8928], "wp", "Main hand. Rogues make it from vendor reagents, type your cost." + NOAH, "up", ["wpn"])
K("deadly", "Deadly Poison IV (off hand)", [8985], "wp", "Off hand. Rogues make it from vendor reagents, type your cost." + NOAH, "up", ["wpnoh"])
K("imbueflame", "Scroll of Imbue Greater Flame", [277500], "wp", "+20 Fire spell power, stacks with Wizard Oil (Fire)", "up", ["imbue"])
K("imbueprec", "Scroll of Imbue Precision", [277502], "wp", "+1% crit, stacks with Wizard Oil (Frost and Arcane)", "up", ["imbue"])
K("spellstone", "Major Spellstone", [13603], "wp", "+21 Shadow damage, 2% haste, stacks with Wizard Oil. You make it", "up", ["offhand"], free=True, q=1)
K("firestone", "Major Firestone", [13701], "wp", "+21 Fire damage, 2% crit, stacks with Wizard Oil. You make it", "up", ["offhand"], free=True, q=1)
K("ammo", "Swiftfeather Arrow / Swiftstrike Shot", [274387, 274388], "wp", "Wowhead lists them, some comments doubt them. Price is per arrow or bullet; 2,000 a night is a guess", "opt", ["ammo"], q=2000)

# Potions and runes: potions share a 2 minute cooldown, runes and healthstones share another.
K("stoneshield", "Greater Stoneshield", [13455], "po", "+2000 armor, 2 minutes", "def")
K("mightyrage", "Mighty Rage Potion", [13442], "po", "45 to 75 rage, +60 Str, 20 sec", "up")
K("greatrage", "Great Rage Potion", [5633], "po", "rage, cheaper than Mighty Rage", "opt")
K("frenzy", "Major Frenzy Potion", [250943], "po", "+80 attack power", "up")
K("aoepot", "Dragonfire / Caustic Smog Potion (AoE)", [250953, 250951], "po", "Wowhead's AoE damage potions", "up")
K("venom", "Potion of Venomous Blood", [250950], "po", "damage potion", "opt")
K("beast", "Potion of Beast Slaying", [250955], "po", "only against beasts", "opt")
K("demon", "Potion of Demon Slaying", [9224], "po", "only against demons", "opt")
K("purging", "Potion of Elemental Purging", [250954], "po", "+105 spell damage against elementals", "opt")
K("spellblast", "Major Spellblasting", [250937], "po", "+47 spell damage", "up")
K("mender", "Major Mender's Potion", [250949], "po", "+88 healing, 30 seconds", "up")
K("healpot", "Major Healing Potion", [13446, 241650], "po", "health (or the Discolored one, cheapest shown)", "def")
K("manapot", "Major Mana Potion", [13444], "po", "mana", "mana")
K("rejuv", "Major Rejuvenation Potion", [18253], "po", "health and mana", "mana")
K("restored", "Restored Mana Potion", [282013], "po", "mana." + NOAH, "mana")
K("rune", "Dark Rune / Demonic Rune", [20520, 12662], "po", "restores mana, runes share a cooldown with healthstones", "mana")
K("ndb", "Night Dragon's Breath", [11952], "po", "restores mana." + NOAH, "mana")
K("thistle", "Thistle Tea", [7676], "po", "restores Rogue energy", "opt")
K("healthstone", "Major Healthstone", [9421], "po", "from your Warlock, free", "def", free=True, q=2)
K("whipper", "Whipper Root Tuber", [11951], "po", "health." + NOAH, "def")
K("teasugar", "Tea with Sugar", [15723], "po", "health and mana." + NOAH, "def")
K("cryoblast", "Scroll of Greater Cryoblast", [277499], "po", "Wowhead lists it for Mages", "opt")

# Explosives: share a 1 minute cooldown.
K("sapper", "Goblin Sapper Charge", [10646], "bm", "AoE burst damage, needs Engineering", "up")
K("densedyn", "Dense Dynamite", [18641], "bm", "AoE damage, needs Engineering", "opt")
K("saft", "SAF-T Clever Dynamite", [260814], "bm", "AoE damage, Wowhead says no Engineering needed", "opt")
K("ezdyn", "Ez-Thro Dynamite II", [18588], "bm", "AoE damage, no Engineering needed", "opt")
K("ironbomb", "Dark Iron Bomb / Thorium Grenade", [16005, 15993], "bm", "AoE damage and stun, needs Engineering", "opt")
K("ezgrenade", "EZ-Thro Thorium Grenade", [260816], "bm", "AoE damage and stun", "opt")
K("darkbomb", "EZ-Thro Dark Bomb", [260817], "bm", "Wowhead lists it for Feral", "opt")
K("arcanebomb", "Arcane Bomb / EZ-Thro Mana Bomb", [16040, 260818], "bm", "mana burn and silence, situational", "opt")

EXPL_MELEE = ["sapper", "densedyn", "saft", "ironbomb", "ezgrenade", "arcanebomb"]
POTS_MELEE = ["aoepot", "venom", "beast", "demon", "healpot", "healthstone", "whipper"]
DRINKS = ["rumsey", "rumseydark", "grog", "warmrum"]
STR = ["jpower", "gstr", "grizzly"]
AGI = ["gagi", "cunning"]
AP = ["jmight", "firewater"]

# One class per entry: the minimum kit is always flask, main elixir, food, weapon buff, in that order.
# light = the potion in the "Light" setup (flask, food, weapon buff and a potion, no elixirs).
# full = the "Full min-max" setup. ex = every other option Wowhead lists for that class.
ROLES = [
 ("tank", "Tank", "🛡️", 0x3B82C4, [
  dict(id="warrior", n="Warrior", who="Protection", min=["titans", "phalanx", "chowder", "stone"], light="stoneshield",
       ex=["natprec", "chromatic", "stamfood", "sausage", "strfood", "sliders", "sunfruit", "chili", "firechili"] + DRINKS
          + ["elemstone", "frostoil", "shadowoil", "mongoose"] + AGI + STR + AP
          + ["fort", "gdef", "brute", "arthas", "minorforce", "trolls", "lungjuice", "scorpok", "roids",
             "stoneshield", "mightyrage", "greatrage", "frenzy"] + POTS_MELEE + ["teasugar"] + EXPL_MELEE,
       full=["titans", "phalanx", "mongoose", "gstr", "firewater", "arthas", "trolls", "stamfood", "chili", "rumsey",
             "elemstone", "stoneshield", "mightyrage"]),
  dict(id="paladin", n="Paladin", who="Protection", min=["titans", "phalanx", "chowder", "frostoil"], light="stoneshield",
       ex=["natprec", "supreme", "chromatic", "stamfood", "sausage", "spfood", "yellowtail", "chili", "firechili"] + DRINKS
          + ["shadowoil", "wizoil", "gae", "arcane", "holy", "mongoose"] + AGI + STR + AP
          + ["fort", "gdef", "arthas", "minorforce", "gmb", "wicked", "lungjuice", "scorpok", "roids",
             "stoneshield", "manapot", "rejuv", "restored", "spellblast", "rune", "ndb"] + POTS_MELEE + ["teasugar"] + EXPL_MELEE,
       full=["titans", "phalanx", "gae", "holy", "mongoose", "arthas", "gmb", "stamfood", "chili", "rumsey", "frostoil",
             "stoneshield", "manapot"]),
  dict(id="druid", n="Druid", who="Feral tank (bear)", min=["titans", "phalanx", "chowder", "stone"], light="stoneshield",
       ex=["natprec", "chromatic", "petrify", "stamfood", "strfood", "sunfruit", "chili", "firechili"] + DRINKS
          + ["mongoose"] + AGI + STR + AP
          + ["fort", "gdef", "arthas", "minorforce", "gmb", "wicked", "lungjuice", "scorpok", "roids",
             "stoneshield", "mightyrage", "greatrage", "rune", "ndb", "thistle"] + POTS_MELEE
          + ["sapper", "densedyn", "ironbomb", "ezgrenade", "arcanebomb"],
       full=["titans", "phalanx", "mongoose", "gstr", "firewater", "arthas", "stamfood", "chili", "rumsey",
             "stoneshield", "mightyrage"]),
 ]),
 ("melee", "Melee", "⚔️", 0xC4453B, [
  dict(id="warrior", n="Warrior", who="Arms · Fury", min=["nataggr", "mongoose", "sliders", "stone"], light="mightyrage",
       ex=["natprec", "natacc", "natswift", "titans", "strfood", "sunfruit", "chili", "firechili"] + DRINKS
          + ["elemstone", "frostoil", "shadowoil"] + STR + AGI + AP
          + ["phalanx", "fort", "gdef", "minorforce", "trolls", "roids", "scorpok",
             "mightyrage", "greatrage", "frenzy"] + POTS_MELEE + ["teasugar"] + EXPL_MELEE,
       full=["nataggr", "mongoose", "gstr", "firewater", "phalanx", "minorforce", "strfood", "chili", "elemstone", "mightyrage"]),
  dict(id="rogue", n="Rogue", who="Assassination · Combat · Subtlety", min=["natprec", "mongoose", "tender", "stone"], light="frenzy",
       ex=["nataggr", "natacc", "natswift", "titans", "agifood", "roguefood", "chili",
           "instant", "deadly", "elemstone"] + AGI + STR + AP
          + ["fort", "phalanx", "scorpok", "roids", "frenzy", "aoepot", "beast", "demon", "healpot", "thistle",
             "saft", "densedyn", "sapper"],
       full=["natprec", "mongoose", "gstr", "firewater", "phalanx", "agifood", "chili", "elemstone", "frenzy", "thistle"]),
  dict(id="druid", n="Druid", who="Feral (cat)", min=["natprec", "mongoose", "tender", "stone"], light="frenzy",
       ex=["nataggr", "natacc", "natswift", "titans", "agifood", "strfood", "chili", "kreeg", "rumsey", "grog",
           "frostoil", "gagi", "jpower", "gstr"] + AP
          + ["gmb", "phalanx", "fort", "mightyrage", "frenzy", "manapot", "beast", "demon", "healpot", "thistle",
             "rune", "healthstone", "whipper", "sapper", "saft", "darkbomb"],
       full=["natprec", "mongoose", "gstr", "firewater", "phalanx", "agifood", "chili", "frenzy"]),
 ]),
 ("hybrid", "Hybrid", "⚒️", 0xD9822B, [
  dict(id="shaman", n="Shaman", who="Enhancement", min=["supreme", "mongoose", "sliders", "wizoil"], light="manapot",
       ex=["strfood", "spfood", "bathachee", "chili", "firechili", "rumsey", "shadowoil", "shadowoilpow",
           "gae"] + STR + AGI + AP + ["phalanx", "gmb", "roids", "naturepow", "manapot", "rune", "healpot", "spellblast"],
       full=["supreme", "mongoose", "gstr", "gae", "firewater", "phalanx", "spfood", "chili", "firechili",
             "shadowoil", "shadowoilpow", "spellblast"]),
  dict(id="paladin", n="Paladin", who="Retribution", min=["supreme", "mongoose", "sliders", "wizoil"], light="spellblast",
       ex=["strfood", "spfood", "chili", "firechili", "rumsey", "grog", "shadowoil", "shadowoilpow", "bwizoil",
           "holy", "gae"] + STR + AGI + AP + ["roids", "scorpok", "cortex", "phalanx", "gmb",
           "spellblast", "healpot", "manapot", "rune"],
       full=["supreme", "mongoose", "holy", "gae", "gstr", "firewater", "phalanx", "spfood", "chili", "shadowoil", "spellblast"]),
 ]),
 ("hunter", "Hunter", "🏹", 0x4D9A4D, [
  dict(id="bm", n="Beast Mastery", who="Hunter", min=["wisdom", "mongoose", "tender", "lmanaoil"], light="manapot",
       ex=["nataggr", "agifood", "chili", "ammo", "gmb", "fort", "jmight", "firewater", "scorpok", "gint", "sagescrit",
           "frenzy", "manapot", "rune", "ezdyn", "sapper"],
       full=["wisdom", "mongoose", "gmb", "fort", "firewater", "agifood", "lmanaoil", "manapot", "frenzy"]),
  dict(id="mm", n="Marksmanship", who="Hunter", min=["wisdom", "mongoose", "tender", "lmanaoil"], light="manapot",
       ex=["nataggr", "agifood", "chili", "ammo", "gmb", "fort", "jmight", "firewater", "scorpok", "gint", "sagescrit",
           "frenzy", "manapot", "rune", "ezdyn", "sapper"],
       full=["wisdom", "mongoose", "gmb", "fort", "firewater", "agifood", "chili", "lmanaoil", "manapot", "frenzy"]),
  dict(id="sv", n="Survival", who="Hunter", min=["wisdom", "mongoose", "tender", "stone"], light="manapot",
       ex=["nataggr", "natprec", "agifood", "chili", "ammo", "lmanaoil", "gstr", "gmb", "fort", "jmight", "firewater",
           "scorpok", "gint", "sagescrit", "frenzy", "manapot", "rune", "ezdyn", "sapper"],
       full=["nataggr", "mongoose", "gstr", "gmb", "fort", "firewater", "agifood", "stone", "manapot", "frenzy"]),
 ]),
 ("caster", "Caster", "🔮", 0x8A5AD6, [
  dict(id="mage", n="Mage", who="Arcane · Fire · Frost", min=["supreme", "gae", "nightfin", "wizoil"], light="manapot",
       ex=["spfood", "imbueflame", "imbueprec", "owl", "sagescrit", "whale", "firepow", "gmb", "phalanx", "fort",
           "scrollcat", "scrollprot", "manapot", "spellblast", "purging", "rune", "cryoblast", "saft"],
       full=["supreme", "gae", "owl", "gmb", "spfood", "wizoil", "manapot", "spellblast", "rune"]),
  dict(id="warlock", n="Warlock", who="Affliction · Demonology · Destruction", min=["supreme", "gae", "nightfin", "wizoil"], light="spellblast",
       ex=["spfood", "spellstone", "firestone", "shadowpow", "firepow", "owl", "gmb", "fort", "cortex",
           "spellblast", "manapot", "rune", "healthstone", "ezdyn", "sapper", "densedyn"],
       full=["supreme", "gae", "shadowpow", "owl", "gmb", "spfood", "wizoil", "spellstone", "spellblast", "rune"]),
  dict(id="spriest", n="Priest", who="Shadow", min=["supreme", "gae", "nightfin", "wizoil"], light="manapot",
       ex=["spfood", "shadowpow", "owl", "gmb", "fort", "manapot", "healpot", "spellblast", "rune", "densedyn", "saft"],
       full=["supreme", "gae", "shadowpow", "owl", "gmb", "spfood", "manapot", "spellblast", "rune"]),
  dict(id="druid", n="Druid", who="Balance", min=["supreme", "gae", "nightfin", "wizoil"], light="manapot",
       ex=["natacc", "nataggr", "natswift", "wisdom", "spfood", "pamplona", "naturepow", "owl", "sagescrit", "whale",
           "gmb", "manapot", "spellblast", "rune"],
       full=["supreme", "gae", "naturepow", "owl", "gmb", "spfood", "manapot", "spellblast", "rune"]),
  dict(id="shaman", n="Shaman", who="Elemental (Wowhead has no raid list yet, copied from Balance)",
       min=["supreme", "gae", "nightfin", "wizoil"], light="manapot",
       ex=["spfood", "naturepow", "firepow", "owl", "gmb", "manapot", "spellblast", "rune"],
       full=["supreme", "gae", "naturepow", "owl", "gmb", "spfood", "manapot", "spellblast", "rune"]),
 ]),
 ("healer", "Healer", "✚", 0x2FA89A, [
  dict(id="priest", n="Priest", who="Holy · Discipline", min=["wisdom", "gmb", "triage", "lmanaoil"], light="manapot",
       ex=["nataggr", "sagestea", "smoothie", "kreeg", "lwizoil", "wizoil", "cleric", "whale", "sagescrit", "owl",
           "phalanx", "manapot", "mender", "rune"],
       full=["wisdom", "gmb", "cleric", "whale", "phalanx", "sagestea", "lmanaoil", "manapot", "mender", "rune"]),
  dict(id="paladin", n="Paladin", who="Holy", min=["wisdom", "gmb", "triage", "lmanaoil"], light="manapot",
       ex=["sagestea", "wizoil", "cleric", "owl", "whale", "phalanx", "manapot", "mender", "rune"],
       full=["wisdom", "gmb", "cleric", "owl", "phalanx", "sagestea", "lmanaoil", "manapot", "rune"]),
  dict(id="druid", n="Druid", who="Restoration", min=["wisdom", "gmb", "triage", "lmanaoil"], light="manapot",
       ex=["nataggr", "natswift", "sagestea", "smoothie", "kreeg", "rumsey", "grog", "wizoil", "cleric", "whale",
           "sagescrit", "owl", "sages", "gspirit", "wicked", "phalanx", "fort", "gdef", "trolls", "gizzard", "cortex",
           "manapot", "mender", "rune", "ndb"],
       full=["wisdom", "gmb", "cleric", "whale", "phalanx", "sagestea", "lmanaoil", "manapot", "mender", "rune"]),
  dict(id="shaman", n="Shaman", who="Restoration", min=["wisdom", "gmb", "triage", "lmanaoil"], light="manapot",
       ex=["sagestea", "smoothie", "kreeg", "cleric", "whale", "sagescrit", "phalanx", "trolls", "gizzard", "cortex",
           "manapot", "rune"],
       full=["wisdom", "gmb", "cleric", "whale", "phalanx", "sagestea", "lmanaoil", "manapot", "rune"]),
 ]),
]

# ---------------------------------------------------------------------------------------------
# Raid tab: things one person brings for everyone, buff stand-ins and cures.
# Camp objects need the profession to place, anyone nearby gets the buff after sitting by the fire for a minute.
# Sources: Wowhead "Camping Overview in Forever" guide, warcraft.wiki.gg Forever First Aid recipes.
# ---------------------------------------------------------------------------------------------
CAMPNOTE = " Camp objects share a 1 hour cooldown, one each."
K("kit1", "Basic Campfire Kit", [279981], "ck", "Cooking 1. Fire plus 3 camp objects", "camp")
K("kit2", "Journeyman Campfire Kit", [279961], "ck", "Cooking 90. Fire plus 5 camp objects", "camp")
K("kit3", "Expert Campfire Kit", [279974], "ck", "Cooking 200. Fire plus 10 camp objects", "camp")
K("chair", "Camp Chair", [279979], "cp", "Skinning 20. +2% crit (spells and attacks), not with Moonkin Aura", "camp")
K("lute", "Enchanted Lute", [279976], "cp", "Enchanting 20. +308 armor, +13 all stats, +22 resistances, not with Mark of the Wild", "camp")
K("fishbowl", "Fish Bowl", [279967], "cp", "Fishing 20. +8% stats, not with Blessing of Kings", "camp")
K("lodestone", "Lodestone", [279960], "cp", "Mining 20. +90 melee attack power, not with Blessing of Might", "camp")
K("wheel", "Sharpening Wheel", [279944], "cp", "Blacksmithing 20. +34 Strength, not with Strength of Earth Totem", "camp")
K("candle", "Incense Candle", [279962], "cp", "Herbalism 20. +25 Intellect, not with Arcane Intellect", "camp")
K("manawell", "Mana Well", [279956], "cp", "Alchemy 20. 29 mana every 5 sec, not with Blessing of Wisdom", "camp")
K("banner", "Faction Banner", [279972, 279973], "cp", "Tailoring 20. +32 Spirit, not with Divine Spirit. Wowhead says Horde only", "camp")
K("firstaid", "First Aid Kit", [279968], "cp", "First Aid 20. Stamina buff, Wowhead gives no number", "camp")
K("feast", "Cookie's Feast", [279957], "cp", "Cooking 140. Stamina food for the group", "camp")
K("repairbot", "Repair Bot", [279949], "cp", "Engineering 140. Repairs gear and sells reagents. Needs a Journeyman or Expert fire", "rep")
K("reagentbot", "Reagent Bot", [279950], "cp", "Engineering 20. Sells reagents (candles, powders, shards)", "rep")
K("toxin", "Toxin Study", [279940], "cp", "First Aid 140. Healing potions and anti-venom at the camp", "cure")
K("fieldbot", "Field Repair Bot 74A", [18232], "rs", "Engineering item, a repair vendor anywhere for a few minutes", "rep")
K("cables", "Goblin Jumper Cables XL", [18587], "rs", "Engineering item, can bring a dead player back, not always", "util")
K("dummy", "Masterwork Target Dummy", [16023], "rs", "pulls a mob's attention for a moment, Wowhead lists it for tanks", "util")
K("sstam", "Scroll of Stamina IV", [10307], "sc", "weaker stand-in for Power Word: Fortitude", "buff")
K("sint", "Scroll of Intellect IV", [10308], "sc", "weaker stand-in for Arcane Intellect", "buff")
K("sspi", "Scroll of Spirit IV", [10306], "sc", "weaker stand-in for Divine Spirit", "buff")
K("sstr", "Scroll of Strength IV", [10310], "sc", "weaker stand-in for Strength of Earth Totem", "buff")
K("sagi", "Scroll of Agility IV", [10309], "sc", "weaker stand-in for Grace of Air Totem", "buff")
K("sprot", "Scroll of Protection IV", [10305], "sc", "armor", "buff")
K("antivenom", "Powerful Anti-Venom / Potent Anti-Venom", [19440, 255715], "cu", "removes a poison, First Aid", "cure")
K("poultice", "Powerful Poultice / Superior Poultice", [255719, 255718], "cu", "removes a disease, First Aid (new in Forever)", "cure")
K("tourniquet", "Surgical Tourniquet / Leather Tourniquet", [255722, 255721], "cu", "removes a bleed, First Aid (new in Forever)", "cure")
K("bandage", "Heavy Runecloth Bandage", [14530], "cu", "heals over 8 sec, First Aid", "cure", q=20)
K("restorative", "Restorative Potion", [9030], "cu", "removes a magic, curse, poison or disease effect." + NOAH, "cure")
K("purification", "Purification Potion", [13462], "cu", "removes curses, poisons and diseases." + NOAH, "cure")
K("poisonres", "Elixir of Poison Resistance", [3386], "cu", "removes a poison." + NOAH, "cure")
K("fap", "Free Action Potion", [5634], "ut", "immune to stuns and movement slows for 30 sec", "util")
K("lap", "Living Action Potion", [20008], "ut", "immune to stuns and movement slows, removes them." + NOAH, "util")
K("lip", "Limited Invulnerability Potion", [3387], "ut", "immune to physical damage for 6 sec", "util")
K("swiftness", "Swiftness Potion", [2459], "ut", "run faster for 15 sec", "util")
K("invis", "Invisibility Potion", [9172], "ut", "turn invisible, for skips and resets", "util")
K("pfire", "Greater Fire Protection Potion", [13457], "pr", "absorbs fire damage", "prot")
K("pfrost", "Greater Frost Protection Potion", [13456], "pr", "absorbs frost damage", "prot")
K("pnature", "Greater Nature Protection Potion", [13458], "pr", "absorbs nature damage", "prot")
K("pshadow", "Greater Shadow Protection Potion", [13459], "pr", "absorbs shadow damage", "prot")
K("parcane", "Greater Arcane Protection Potion", [13461], "pr", "absorbs arcane damage", "prot")
K("pholy", "Greater Holy Protection Potion", [13460], "pr", "absorbs holy damage." + NOAH, "prot")

# Blasted Lands buffs: any class can do the quests, and they are repeatable. Each class gets the ones that help it,
# in this order; only one can be active at a time, so the page shows them as pick-one.
BL_FOR = {
 "tank": {"*": ["lungjuice", "roids", "scorpok"]},
 "melee": {"warrior": ["roids", "scorpok", "lungjuice"], "rogue": ["scorpok", "roids", "lungjuice"],
           "druid": ["scorpok", "roids", "lungjuice"]},
 "hybrid": {"shaman": ["roids", "scorpok", "cortex", "lungjuice"], "paladin": ["roids", "scorpok", "cortex", "lungjuice"]},
 "hunter": {"*": ["scorpok", "cortex", "lungjuice"]},
 "caster": {"*": ["cortex", "lungjuice"], "spriest": ["cortex", "gizzard", "lungjuice"]},
 "healer": {"*": ["cortex", "gizzard", "lungjuice"], "paladin": ["cortex", "lungjuice"]},
}
for _rid, _rn, _ic, _col, _classes in ROLES:
    for _cl in _classes:
        _want = BL_FOR[_rid].get(_cl["id"], BL_FOR[_rid]["*"] if "*" in BL_FOR[_rid] else [])
        _rest = [k for k in _cl["ex"] if C.get(k, {}).get("groups") != {"bl"}]
        _at = next((i for i, k in enumerate(_cl["ex"]) if k in _want), len(_rest))
        _at = min(_at, len(_rest))
        _cl["ex"] = _rest[:_at] + _want + _rest[_at:]

RAID_ITEMS = ["kit1", "kit2", "kit3", "repairbot", "reagentbot", "chair", "lute", "fishbowl", "lodestone", "wheel", "candle",
              "manawell", "banner", "firstaid", "feast", "toxin", "fieldbot", "cables", "dummy",
              "sstam", "sint", "sspi", "sstr", "sagi", "sprot",
              "antivenom", "poultice", "tourniquet", "bandage", "restorative", "purification", "poisonres",
              "fap", "lap", "lip", "swiftness", "invis", "pfire", "pfrost", "pnature", "pshadow", "parcane", "pholy"]
RAID_SETUPS = [
    {"n": "Repair stop", "d": "One Field Repair Bot. Needs an Engineer to use it.", "i": ["fieldbot"]},
    {"n": "Campfire, repair and 4 buffs", "d": "Journeyman fire (5 camp objects): Repair Bot, Camp Chair, Enchanted Lute, Fish Bowl and Lodestone.",
     "i": ["kit2", "repairbot", "chair", "lute", "fishbowl", "lodestone"]},
    {"n": "Full camp", "d": "Expert fire (10 camp objects): Repair Bot and every buff object.",
     "i": ["kit3", "repairbot", "chair", "lute", "fishbowl", "lodestone", "wheel", "candle", "manawell", "banner", "firstaid"]},
]
# Raid buffs: who brings them and what covers a missing one. camp = camp object key or None.
BUFFS = [
    ("Mark of the Wild", "armor, all stats, resistances", ["Druid"], "lute", ""),
    ("Power Word: Fortitude", "Stamina", ["Priest"], "firstaid", "Scroll of Stamina IV (weaker)"),
    ("Arcane Intellect", "Intellect", ["Mage"], "candle", "Elixir of Greater Intellect or Scroll of Intellect IV"),
    ("Divine Spirit", "Spirit (Discipline talent)", ["Priest"], "banner", "Scroll of Spirit IV (weaker)"),
    ("Blessing of Kings", "+10% stats (Protection talent)", ["Paladin"], "fishbowl", ""),
    ("Blessing of Might", "attack power", ["Paladin"], "lodestone", "Juju Might or Firewater stack with it anyway"),
    ("Blessing of Wisdom", "mana regen", ["Paladin"], "manawell", "Greater Mageblood"),
    ("Strength of Earth Totem", "Strength", ["Shaman"], "wheel", "Scroll of Strength IV (weaker)"),
    ("Grace of Air Totem", "Agility", ["Shaman"], None, "Scroll of Agility IV (weaker)"),
    ("Windfury Totem", "extra attacks", ["Shaman"], None, ""),
    ("Mana Spring Totem", "mana regen", ["Shaman"], None, "Greater Mageblood"),
    ("Moonkin Aura", "+3% spell crit (Balance talent)", ["Druid"], "chair", ""),
    ("Leader of the Pack", "+3% melee crit (Feral talent)", ["Druid"], None, "Camp Chair adds +2% crit for everyone and stacks with it"),
    ("Battle Shout", "attack power", ["Warrior"], None, "Juju Might or Firewater"),
    ("Trueshot Aura", "attack power (Marksmanship talent)", ["Hunter"], None, ""),
    ("Shadow Protection", "Shadow resistance", ["Priest"], None, "Greater Shadow Protection Potion"),
    ("Resistance totems and auras", "Fire, Frost and Nature resistance", ["Shaman", "Paladin", "Hunter"], None, "Protection potions, Flask of Chromatic Resistance"),
    ("Healthstones", "an extra heal on a separate cooldown", ["Warlock"], None, "Major Healing Potion"),
    ("Soulstone", "self resurrection", ["Warlock"], None, "Goblin Jumper Cables XL (Engineering)"),
]
CLASSES = ["Druid", "Hunter", "Mage", "Paladin", "Priest", "Rogue", "Shaman", "Warlock", "Warrior"]
# The standard WoW class colours, as Blizzard's UI and Wowhead use them.
CLASS_COLORS = {"Druid": "#ff7c0a", "Hunter": "#aad372", "Mage": "#3fc7eb", "Paladin": "#f48cba", "Priest": "#ffffff",
                "Rogue": "#fff468", "Shaman": "#0070dd", "Warlock": "#8788ee", "Warrior": "#c69b6d"}
PAGE_URL = os.environ.get("RAID_PAGE_URL", "").strip(" \t\r\n\"'")
GH_TOKEN = os.environ.get("GITHUB_TOKEN", "").strip(" \t\r\n\"'")          # fine-grained token, Contents: read and write, this repo only
GH_REPO = os.environ.get("GITHUB_REPO", "").strip(" \t\r\n\"'/")           # yourname/yourrepo
GH_BRANCH = os.environ.get("GITHUB_BRANCH", "main")
GH_API = os.environ.get("GITHUB_API", "https://api.github.com")


def build(min_keys, ex_keys):
    """Turn catalog keys into the item lists the page and Discord use.
    rep = index of the minimum item an extra swaps out (they share a buff type).
    cf = other extras it cannot be ticked with. par = the extra it sits under on the page."""
    for k in min_keys + ex_keys:
        assert k in C, f"unknown item key {k!r}"
    assert len(set(min_keys + ex_keys)) == len(min_keys + ex_keys), f"duplicate item in {min_keys + ex_keys}"
    mins = [dict(C[k], key=k) for k in min_keys]
    exs = [dict(C[k], key=k) for k in ex_keys]
    for x in exs:
        x["rep"] = next((i for i, m in enumerate(mins) if m["groups"] & x["groups"]), None)
        x["cf"] = [o["label"] for o in exs if o is not x and o["groups"] & x["groups"]]
    for x in exs:
        if x["rep"] is None and "par" not in x:
            first = next((o for o in exs if o is not x and o["rep"] is None and "par" not in o and o["groups"] & x["groups"]), None)
            if first is not None and exs.index(first) < exs.index(x):
                x["par"] = first["label"]
    return mins, exs


def setups_for(cl, mins, exs):
    lab = {**{m["key"]: m["label"] for m in mins}, **{x["key"]: x["label"] for x in exs}}
    names = [m["label"] for m in mins]
    full = [lab[k] for k in cl["full"]]
    fl, el, fd, wp = names
    pot = lab[cl["light"]]
    out = [{"n": "Light", "d": f"Flask, food, weapon buff and {pot}. No elixirs.", "i": [fl, fd, wp, pot]},
           {"n": "Minimum", "d": f"The guild minimum: 1 flask, 5 {el}, 20 food and 6 weapon buffs. No potions.", "i": [fl, el, fd, wp]},
           {"n": "Full min-max", "d": "Every buff that stacks, with potions: " + ", ".join(
               x for x in full if x not in names) + ".", "i": full}]
    # a setup must not tick two things that do not stack
    every = {x["label"]: x for x in mins + exs}
    for s in out:
        for a in s["i"]:
            assert a in every, f"{cl['n']} / {s['n']}: unknown item {a}"
        picked = [every[a] for a in s["i"]]
        struck = {mins[p["rep"]]["label"] for p in picked if p.get("rep") is not None}
        live = [p for p in picked if p["label"] not in struck]
        for i, p in enumerate(live):
            for q in live[i + 1:]:
                assert not (p["groups"] & q["groups"]), f"{cl['n']} / {s['n']}: {p['label']} and {q['label']} do not stack"
    return out


TL = {"min": "★ Minimum", "alt": "⇄ Alternative", "def": "🛡 Defensive", "up": "⚔ Damage boost", "mana": "💧 Mana",
      "opt": "Minor optimization", "camp": "🏕 Camp", "rep": "🔧 Repair", "buff": "📜 Buff stand-in",
      "cure": "✚ Cure", "util": "🧭 Utility", "prot": "🔥 Resistance"}


def item_cost(it, prices, estimated):
    """Copper for the suggested amount of one item, and whether the price is only an estimate."""
    if it.get("free"):
        return 0, False
    c = cheapest(it["ids"], prices, estimated)
    return (c[0] * qty_of(it), c[1] in estimated) if c else (None, False)


def add_quest_prices(prices, estimated):
    """Blasted Lands buffs bind on pickup, so price each one as the AH cost of the parts the quest takes."""
    for item, parts in QUESTS.items():
        total, est = 0, False
        for part, n in parts.items():
            if part not in prices:
                break
            total += prices[part] * n
            est = est or part in estimated
        else:
            prices[item] = total
            if est:
                estimated.add(item)


def qty_of(it):
    return it.get("q", QTY[it["kind"]])


def js_items(items, prices, estimated, extra):
    out = []
    for it in items:
        c = None if it.get("free") else cheapest(it["ids"], prices, estimated)
        o = {"n": it["label"], "t": it["note"], "p": 0 if it.get("free") else (round(c[0] / 10000, 4) if c else None), "k": it["kind"]}
        parts = it["label"].split(" / ")
        if len(parts) == len(it["ids"]) > 1:
            o["lk"] = [[p, i] for p, i in zip(parts, it["ids"])]
        else:
            o["lk"] = [[it["label"], c[1] if c else it["ids"][0]]]
        o["tg"] = ("alt" if it.get("rep") is not None else it["tag"]) if extra else "min"
        if len(it["ids"]) == 1:
            cc = craft_unit_cost(it["ids"][0], prices, estimated)
            if cc:
                o["cr"] = round(cc / 10000, 4)
        if qty_of(it) != QTY[it["kind"]]:
            o["q"] = qty_of(it)
        if c and c[1] in estimated:
            o["est"] = 1
        if it.get("free"):
            o["fr"] = 1
        if it["ids"][0] in QUESTS:
            o["qs"] = 1
        if extra:
            for a, b in (("rep", "rep"), ("cf", "cf"), ("par", "par"), ("req", "req"), ("in_", "in")):
                if it.get(a) not in (None, []):
                    o[b] = it[a]
        out.append(o)
    return out


def role_data(prices, estimated):
    """Everything the page needs, also used for the Discord totals."""
    data = []
    for rid, rn, icon, color, classes in ROLES:
        cls = []
        for cl in classes:
            mins, exs = build(cl["min"], cl["ex"])
            base = "Hunter" if rid == "hunter" else cl["n"]
            cls.append({"id": cl["id"], "n": cl["n"], "who": cl["who"], "cc": CLASS_COLORS[base], "items": mins + exs,
                        "min": js_items(mins, prices, estimated, False), "ex": js_items(exs, prices, estimated, True),
                        "su": setups_for(cl, mins, exs)})
        data.append({"id": rid, "n": rn, "ic": icon, "c": "#%06x" % color, "cls": cls})
    _, rx = build([], RAID_ITEMS)
    for x in rx:
        x.pop("par", None)   # the raid tab lists everything flat
    rsu = [{"n": s["n"], "d": s["d"], "i": [C[k]["label"] for k in s["i"]]} for s in RAID_SETUPS]
    buffs = []
    for b, what, who, camp, sub in BUFFS:
        row = {"b": b, "w": what, "cl": who, "s": sub}
        if camp:
            c = cheapest(C[camp]["ids"], prices, estimated)
            row["cp"] = [C[camp]["label"], C[camp]["note"].split(".")[0], c[1] if c else C[camp]["ids"][0],
                         round(c[0] / 10000, 4) if c else None]
        buffs.append(row)
    data.append({"id": "raid", "n": "Raid", "ic": "🏕️", "c": "#c9a227", "raid": 1, "buffs": buffs, "classes": CLASSES, "cc": CLASS_COLORS,
                 "cls": [{"id": "kit", "n": "Raid kit", "who": "Campfire, repairs, buff stand-ins and cures", "items": rx,
                          "min": [], "ex": js_items(rx, prices, estimated, True), "su": rsu}]})
    return data


def setup_cost(items, su, prices, estimated, notes):
    """Copper for one setup for a night, and whether any item had no price."""
    total, missing = 0, False
    for it in items:
        if it["label"] not in su["i"]:
            continue
        c, est = item_cost(it, prices, estimated)
        if est:
            notes.add(it["label"])
        if c is None:
            missing = True
        else:
            total += c
    return total, missing


def write_html(data, stamp, path="raid-consumables.html"):
    page = [{**{k: v for k, v in r.items() if k != "cls"}, "cls": [{k: v for k, v in c.items() if k != "items"} for c in r["cls"]]}
            for r in data]
    html = open(os.path.join(HERE, "raid_template.html"), encoding="utf-8").read()
    iso = stamp.replace(" UTC", "Z").replace(" ", "T") if stamp.endswith(" UTC") else ""
    when = f'<time datetime="{iso}">{stamp}</time>' if iso else (stamp or "the latest scan")
    kq = {k: v for k, v in QTY.items()}
    html = (html.replace("__DATA__", json.dumps(page, ensure_ascii=False)).replace("__KQ__", json.dumps(kq))
            .replace("__TL__", json.dumps(TL, ensure_ascii=False)).replace("__STAMP__", when))
    out = os.path.join(HERE, path)
    open(out, "w", encoding="utf-8").write(html)
    print("Wrote " + path)
    return out


FOOT = {"text": "Pricing data from TradeSkillMaster · tradeskillmaster.com"}
def size_of(e):
    return (len(e.get("title", "")) + len(e.get("description", "")) + len(e.get("footer", {}).get("text", ""))
            + sum(len(f["name"]) + len(f["value"]) for f in e.get("fields", [])))


def github_upload(local_path, remote="index.html"):
    """Put the page in the GitHub repo as index.html (GitHub Pages serves it). Skips the commit if nothing changed."""
    data = open(local_path, "rb").read()
    api = f"{GH_API}/repos/{GH_REPO}/contents/{remote}"
    hdr = {**HDR, "Authorization": "Bearer " + GH_TOKEN, "Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
    sha = None
    try:
        with urllib.request.urlopen(urllib.request.Request(f"{api}?ref={GH_BRANCH}", headers=hdr), timeout=30) as r:
            cur = json.loads(r.read())
        if base64.b64decode(cur["content"]) == data:
            print("GitHub page is already up to date.")
            return True
        sha = cur["sha"]
    except urllib.error.HTTPError as e:
        if e.code != 404:
            e.detail = e.read().decode("utf-8", "replace")[:300]
            raise
    body = {"message": "Update prices", "content": base64.b64encode(data).decode(), "branch": GH_BRANCH}
    if sha:
        body["sha"] = sha
    req = urllib.request.Request(api, json.dumps(body).encode(), {**hdr, "Content-Type": "application/json"}, method="PUT")
    try:
        urllib.request.urlopen(req, timeout=30).read()
    except urllib.error.HTTPError as e:
        e.detail = e.read().decode("utf-8", "replace")[:300]
        raise
    print("Uploaded the page to GitHub.")
    return True


STATE = os.path.join(STATE_DIR, "discord_message_id.txt")
if not os.path.exists(STATE) and os.environ.get("DISCORD_MESSAGE_ID", "").strip().isdigit():
    # first run on GitHub: carry on editing the message the PC script posted
    os.makedirs(STATE_DIR, exist_ok=True)
    open(STATE, "w").write(os.environ["DISCORD_MESSAGE_ID"].strip())


def multipart(payload, filename, data):
    b = "raid" + os.urandom(8).hex()
    body = (f'--{b}\r\nContent-Disposition: form-data; name="payload_json"\r\nContent-Type: application/json\r\n\r\n'
            + json.dumps(payload) + "\r\n").encode()
    body += (f'--{b}\r\nContent-Disposition: form-data; name="files[0]"; filename="{filename}"\r\n'
             "Content-Type: text/html\r\n\r\n").encode() + data + f"\r\n--{b}--\r\n".encode()
    return body, "multipart/form-data; boundary=" + b


def call(url, payload, file=None, method="POST"):
    body, ctype = multipart(payload, file[0], file[1]) if file else (json.dumps(payload).encode(), "application/json")
    req = urllib.request.Request(url, body, {**HDR, "Content-Type": ctype}, method=method)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            raw = r.read()
    except urllib.error.HTTPError as e:
        e.detail = e.read().decode("utf-8", "replace")[:300]
        raise
    return json.loads(raw) if raw else {}


def send(embeds, file=None, note=""):
    """Post the cards (and the HTML file). If one message holds everything, edit it in place on later runs
    so the channel is not spammed every day. Use --new to force a fresh message."""
    batches, batch, size = [], [], 0
    for e in embeds:
        n = size_of(e)
        if batch and (len(batch) >= 10 or size + n > 5500):
            batches.append(batch)
            batch, size = [], 0
        batch.append(e)
        size += n
    batches.append(batch)
    payload = {"content": note, "embeds": batches[0]}
    edit_payload = dict(payload, attachments=[{"id": 0, "filename": file[0]}] if file else [])
    if len(batches) == 1 and "--new" not in sys.argv and os.path.exists(STATE):
        mid = open(STATE).read().strip()
        try:
            call(f"{WEBHOOK}/messages/{mid}", edit_payload, file, "PATCH")
            print("Updated the existing message.")
            return
        except urllib.error.HTTPError as e:
            print(f"Could not edit the old message (error {e.code}: {getattr(e, 'detail', '')}), posting a new one.")
    try:
        res = call(WEBHOOK + "?wait=true", payload, file)
    except (urllib.error.URLError, OSError) as e:
        print(f"Upload with the file failed: {e} {getattr(e, 'detail', '')}")
        print("Posting the cards without the file instead.")
        res = call(WEBHOOK + "?wait=true", payload)
    if len(batches) == 1:
        os.makedirs(STATE_DIR, exist_ok=True)
        open(STATE, "w").write(str(res.get("id", "")))
    for extra in batches[1:]:
        time.sleep(1)
        call(WEBHOOK, {"embeds": extra})
    print("Posted.")




def discord_lines(data, prices, estimated, page, notes):
    """One short block per role: the average across its classes for each setup, and the cheapest and dearest class."""
    lines = []
    for r in data:
        name = f"[{r['n']}]({page}#{r['id']})" if page else r["n"]
        if r.get("raid"):
            cl = r["cls"][0]
            parts = []
            for su in cl["su"]:
                t, miss = setup_cost(cl["items"], su, prices, estimated, notes)
                parts.append(f"{su['n']} **{'at least ' if miss else ''}{gold(t)}**")
            lines.append(f"{r['ic']} **{name}**  ·  *one person brings it for everyone*\n" + "  ·  ".join(parts))
            continue
        per = {}       # setup name -> [(cost, class name, missing)]
        for cl in r["cls"]:
            for su in cl["su"]:
                t, miss = setup_cost(cl["items"], su, prices, estimated, notes)
                per.setdefault(su["n"], []).append((t, cl["n"], miss))

        def avg(n):
            v = per[n]
            return ("at least " if any(m for _, _, m in v) else "") + gold(sum(t for t, _, _ in v) / len(v))
        mn = sorted(per["Minimum"])
        spread = (f" ({mn[0][1]} {gold(mn[0][0])} to {mn[-1][1]} {gold(mn[-1][0])})" if mn[0][0] != mn[-1][0]
                  else " (same for every class)" if len(mn) > 1 else "")
        who = ", ".join(c["n"] for c in r["cls"])
        lines.append(f"{r['ic']} **{name}**  ·  *{who}*\n"
                     f"Minimum **{avg('Minimum')}**{spread}\nLight {avg('Light')}  ·  Full min-max {avg('Full min-max')}")
    return lines


if __name__ == "__main__":
    if not REALM:
        sys.exit("Set TSM_REALM to your realm slug first.")
    if ON_GITHUB and not WEBHOOK:
        sys.exit("Add the DISCORD_WEBHOOK_URL secret in the repo's Settings > Secrets and variables > Actions first.")
    force = "--force" in sys.argv or os.environ.get("FORCE", "").lower() in ("1", "true", "yes")
    rows = load_rows(conditional=not force)
    if rows is None:
        print("TradeSkillMaster has no new data since the last run, nothing to do.")
        sys.exit(0)
    prices, estimated = read_prices(rows)
    add_quest_prices(prices, estimated)
    head = [h.strip().lower() for h in rows[0]]
    stamp = rows[1][head.index("updatedat")].replace("T", " ").replace("Z", " UTC") if "updatedat" in head else ""
    try:
        ts = calendar.timegm(time.strptime(stamp, "%Y-%m-%d %H:%M:%S UTC"))
        when = f"<t:{ts}:f> (<t:{ts}:R>)"          # Discord shows this in each reader's own time zone
    except ValueError:
        when = stamp
    scan = rows[1][head.index("updatedat")] if "updatedat" in head and len(rows) > 1 else ""
    if ON_GITHUB and not force and scan and scan == read_meta().get("updatedAt"):
        print(f"Same TradeSkillMaster scan as last run ({scan}), nothing to do.")
        sys.exit(0)
    data = role_data(prices, estimated)
    if "--html" in sys.argv and ("--dry" in sys.argv or not WEBHOOK):
        write_html(data, stamp, PAGE_FILE)
    owner, _, repo = GH_REPO.partition("/")
    page = PAGE_URL or (f"https://{owner.lower()}.github.io/{repo}/" if GH_REPO else "")
    notes = set()
    lines = discord_lines(data, prices, estimated, page, notes)
    intro = (f"**Consumables for a 3 hour night, by role**\n"
             f"Costs are the average across each role's classes, with the cheapest and dearest class for the minimum. "
             f"**Minimum** is {QTY['fl']} flask, {QTY['el']} of the main elixir, {QTY['fd']} food and {QTY['wp']} weapon buffs. "
             f"**Light** swaps the elixirs for {QTY['po']} potions. **Full min-max** is every buff that stacks, with potions. "
             f"Prices as of {when} (cheapest listing).\n\n" + "\n\n".join(lines))
    if page:
        intro += f"\n\n**Pick your class, tick your extras and see your own total:** {page}"
    if notes:
        intro += "\n\nNo live listing, market value used for: " + ", ".join(sorted(notes)) + "."
    header = {"title": "WoW Forever: Raid Consumables", "color": 0xE0B04A, "description": intro, "footer": FOOT}
    if page:
        header["url"] = page
    embeds = [header]
    if "--dry" in sys.argv or not WEBHOOK:
        for e in embeds:
            print("\n=== " + e["title"] + " ===\n" + e["description"].replace("```", ""))
        print("\nchars per embed:", [size_of(e) for e in embeds], "(must stay under 4096 for the description)")
    else:
        path = write_html(data, stamp, PAGE_FILE)
        uploaded = ON_GITHUB          # on GitHub the workflow commits the page itself
        if GH_TOKEN and GH_REPO and not ON_GITHUB:
            try:
                uploaded = github_upload(path)
            except (urllib.error.URLError, OSError) as e:
                print(f"GitHub upload failed: {e} {getattr(e, 'detail', '')}")
                print("Attaching the file to the Discord post instead.")
        attachment = None
        if not (page and uploaded) or "--attach" in sys.argv:
            with open(path, "rb") as f:
                attachment = (os.path.basename(path), f.read())
        note = f"Prices updated {when}. " + (f"Open the calculator: {page}" if attachment is None else
                                              "Download the attached file and open it in your browser to tick what you use.")
        send(embeds, attachment, note)
        write_meta(updatedAt=scan)

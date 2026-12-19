"""League taxonomy, data sources and default analysis filters.

Feeds return every competition a bookmaker offers: elite leagues, second tiers,
regional divisions, youth and women's competitions, esports and friendlies.
Analysing all of them by default burns CPU on matches nobody asked for.

Classification is deterministic and combines:
  * canonical sport (localized Winline names and sport ids are normalised),
  * country from the feed metadata (Winline sends idCountry and country name),
  * league name, with country-aware rules ("Лига 1" is France's top flight but
    England's third tier; "Премьер Лига" exists in dozens of countries).

Categories:
  top      elite leagues and major cups (EPL, La Liga, Serie A, Bundesliga,
           Ligue 1, RPL, UEFA cups, KHL, NHL, NBA, ...)
  pro      normal professional competitions (second tiers of major countries,
           strong domestic cups, top divisions/cups of strong mid-size leagues)
  manual   user-entered events (Telegram /add, Mini App form, API)
  women    women's competitions
  youth    youth, reserve, student and junior competitions
  lower    third tiers, regional divisions and minor leagues
  friendly friendlies, exhibition and pre-season matches
  esports  Cyber FIFA/NHL/NBA and other esports
  other    unrecognised or exotic competitions

Default scope "normal" = categories top + pro + manual.
"""
from __future__ import annotations

import re

# ---- catalogs --------------------------------------------------------------

CATEGORIES = [
    {"id": "top", "name_en": "Top leagues", "name_ru": "Топ-лиги", "priority": 0,
     "default": True,
     "description_en": "Elite leagues and major cups: EPL, La Liga, Serie A, Bundesliga, "
                       "Ligue 1, RPL, UEFA cups, KHL, NHL, NBA.",
     "description_ru": "Элитные чемпионаты и главные кубки: АПЛ, Ла Лига, Серия A, "
                       "Бундеслига, Лига 1, РПЛ, еврокубки, КХЛ, НХЛ, NBA."},
    {"id": "pro", "name_en": "Pro leagues & cups", "name_ru": "Про-лиги и кубки", "priority": 1,
     "default": True,
     "description_en": "Normal professional competitions: second tiers of major countries, "
                       "domestic cups, strong mid-size leagues.",
     "description_ru": "Обычные профессиональные турниры: вторые дивизионы ведущих стран, "
                       "национальные кубки, сильные средние лиги."},
    {"id": "manual", "name_en": "Manual entries", "name_ru": "Ручные события", "priority": 2,
     "default": True,
     "description_en": "Events added by hand via /add, API or the Mini App.",
     "description_ru": "События, добавленные вручную через /add, API или Mini App."},
    {"id": "lower", "name_en": "Lower divisions", "name_ru": "Низшие дивизионы", "priority": 5,
     "default": False,
     "description_en": "Third tiers and below, regional divisions and minor leagues.",
     "description_ru": "Третьи дивизионы и ниже, региональные лиги и второстепенные чемпионаты."},
    {"id": "youth", "name_en": "Youth & reserves", "name_ru": "Молодёжные и резерв", "priority": 4,
     "default": False,
     "description_en": "U19/U20/U21/U23, Primavera, reserves, student leagues.",
     "description_ru": "До 19/20/21/23, Примавера, резервные и студенческие лиги."},
    {"id": "women", "name_en": "Women", "name_ru": "Женские", "priority": 3,
     "default": False,
     "description_en": "Women's leagues, cups and tournaments.",
     "description_ru": "Женские лиги, кубки и турниры."},
    {"id": "friendly", "name_en": "Friendlies", "name_ru": "Товарищеские", "priority": 6,
     "default": False,
     "description_en": "Friendlies, exhibition and pre-season matches.",
     "description_ru": "Товарищеские, выставочные и предсезонные матчи."},
    {"id": "esports", "name_en": "Esports / cyber", "name_ru": "Киберспорт", "priority": 7,
     "default": False,
     "description_en": "Cyber FIFA/NHL/NBA, esports and virtual competitions.",
     "description_ru": "Кибер FIFA/NHL/NBA, киберспорт и виртуальные турниры."},
    {"id": "other", "name_en": "Other", "name_ru": "Прочее", "priority": 8,
     "default": False,
     "description_en": "Unrecognised, exotic or non-priority competitions.",
     "description_ru": "Нераспознанные, экзотические и второстепенные турниры."},
]
CATEGORY_BY_ID = {c["id"]: c for c in CATEGORIES}
DEFAULT_CATEGORIES = tuple(c["id"] for c in CATEGORIES if c["default"])
DEFAULT_SCOPE = "normal"

SOURCES = [
    {"id": "winline", "name": "Winline", "site": "https://winline.ru", "kind": "bookmaker_ws",
     "description_en": "Winline prematch line via data_ng WebSocket.",
     "description_ru": "Линия Winline (prematch) через data_ng WebSocket."},
    {"id": "fonbet", "name": "Fonbet", "site": "https://www.fonbet.ru", "kind": "bookmaker_http",
     "description_en": "Fonbet line endpoint (best-effort, geo-sensitive).",
     "description_ru": "Линия Fonbet (best-effort, зависит от географии)."},
    {"id": "the-odds-api", "name": "The Odds API", "site": "https://the-odds-api.com",
     "kind": "aggregator_api",
     "description_en": "Sharp reference prices from bookmakers via The Odds API.",
     "description_ru": "Справочные коэффициенты букмекеров через The Odds API."},
    {"id": "football-data", "name": "football-data.co.uk", "site": "https://www.football-data.co.uk",
     "kind": "history",
     "description_en": "Historical results and closing odds for European leagues.",
     "description_ru": "Исторические результаты и закрывающие коэффициенты европейских лиг."},
    {"id": "openligadb", "name": "OpenLigaDB", "site": "https://www.openligadb.de",
     "kind": "history",
     "description_en": "Free German league results (no odds).",
     "description_ru": "Бесплатные результаты немецких лиг (без коэффициентов)."},
    {"id": "csv", "name": "CSV import", "site": "", "kind": "file",
     "description_en": "Events loaded from a local CSV file.",
     "description_ru": "События, загруженные из локального CSV."},
    {"id": "manual", "name": "Manual entry", "site": "", "kind": "manual",
     "description_en": "Events added by hand via /add, API or the Mini App.",
     "description_ru": "События, добавленные вручную через /add, API или Mini App."},
]
SOURCE_BY_ID = {s["id"]: s for s in SOURCES}
SOURCE_ALIASES = {
    "": "manual", "manual": "manual", "api": "manual", "telegram": "manual", "user": "manual",
    "csv": "csv", "file": "csv", "winline": "winline", "fonbet": "fonbet",
    "the-odds-api": "the-odds-api", "the_odds_api": "the-odds-api", "oddsapi": "the-odds-api",
    "odds-api": "the-odds-api", "odds_api": "the-odds-api",
    "football-data": "football-data", "football_data": "football-data", "fd": "football-data",
    "openligadb": "openligadb", "openliga": "openligadb", "olb": "openligadb",
}


def category_meta(cid: str, lang: str = "en") -> dict:
    c = CATEGORY_BY_ID.get(cid) or CATEGORY_BY_ID["other"]
    return {
        "id": c["id"],
        "name": c["name_ru"] if lang == "ru" else c["name_en"],
        "name_en": c["name_en"], "name_ru": c["name_ru"],
        "description_en": c["description_en"], "description_ru": c["description_ru"],
        "priority": c["priority"], "default": bool(c["default"]),
    }


def all_categories() -> list:
    return [category_meta(c["id"]) for c in CATEGORIES]


def categories_payload() -> list:
    """Full catalog with both languages for the Mini App."""
    return [{
        "id": c["id"], "name_en": c["name_en"], "name_ru": c["name_ru"],
        "description_en": c["description_en"], "description_ru": c["description_ru"],
        "priority": c["priority"], "default": bool(c["default"]),
    } for c in sorted(CATEGORIES, key=lambda x: x["priority"])]


def canonical_source(source: str) -> str:
    s = (source or "").strip().lower()
    return SOURCE_ALIASES.get(s, s or "manual")


def source_meta(source: str) -> dict:
    sid = canonical_source(source)
    s = SOURCE_BY_ID.get(sid)
    if not s:
        return {"id": sid, "name": sid or "unknown", "site": "", "kind": "",
                "description_en": "", "description_ru": ""}
    return dict(s)


def sources_payload() -> list:
    return [dict(s) for s in SOURCES]


def category_priority(cid: str) -> int:
    c = CATEGORY_BY_ID.get(cid) or CATEGORY_BY_ID["other"]
    return int(c["priority"])


def is_default_category(cid: str) -> bool:
    return (cid or "other") in DEFAULT_CATEGORIES


# ---- normalisation ---------------------------------------------------------

def norm(text: str) -> str:
    s = (text or "").strip().lower().replace("ё", "е")
    s = re.sub(r"[^a-zа-я0-9]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def _has(text: str, *phrases: str) -> bool:
    for ph in phrases:
        p = norm(ph)
        if not p:
            continue
        if re.search(r"(?<![a-zа-я0-9])" + re.escape(p) + r"(?![a-zа-я0-9])", text):
            return True
    return False


_SPORT_ALIASES = {
    "football": ("football", "soccer", "футбол"),
    "hockey": ("hockey", "ice hockey", "хоккей"),
    "basketball": ("basketball", "баскетбол"),
    "tennis": ("tennis", "теннис"),
    "handball": ("handball", "гандбол"),
    "volleyball": ("volleyball", "волейбол"),
    "futsal": ("futsal", "футзал", "mini football"),
    "floorball": ("floorball", "флорбол"),
    "rugby": ("rugby", "регби"),
    "american_football": ("american football", "американский футбол"),
    "mma": ("mma", "mixed martial arts", "мма"),
    "boxing": ("boxing", "бокс"),
    "baseball": ("baseball", "бейсбол"),
    "bandy": ("bandy", "хоккей с мячом"),
    "field_hockey": ("field hockey", "хоккей на траве"),
    "water_polo": ("water polo", "водное поло"),
    "esports": ("esports", "e sports", "cyber", "киберспорт", "кибер"),
}

# Winline menu sport ids (stable even though menu labels are localized).
_WINLINE_SPORT_IDS = {
    1: "football", 2: "basketball", 3: "baseball", 4: "hockey", 5: "tennis",
    6: "handball", 7: "floorball", 9: "golf", 10: "boxing", 11: "motorsport",
    12: "rugby", 13: "australian_football", 15: "bandy", 16: "american_football",
    17: "cycling", 19: "snooker", 20: "table_tennis", 21: "cricket", 22: "darts",
    23: "volleyball", 24: "field_hockey", 26: "water_polo", 29: "futsal",
    40: "motorsport", 43: "skiing", 44: "biathlon", 48: "ski_jumping",
    52: "swimming", 71: "padel", 72: "canoe", 75: "archery", 76: "equestrian",
    77: "fencing", 78: "gymnastics", 79: "judo", 80: "modern_pentathlon",
    81: "sailing", 82: "shooting", 83: "taekwondo", 84: "triathlon",
    85: "weightlifting", 86: "wrestling", 90: "surfing", 96: "diving",
    102: "figure_skating", 117: "mma", 129: "motorsport", 131: "speedway",
    135: "gaelic_football", 136: "hurling", 138: "kabaddi", 155: "basketball_3x3",
    157: "beach_handball", 164: "volleyball", 178: "esports", 182: "swimming",
    183: "skateboarding", 188: "motorsport", 190: "motorsport", 191: "motorsport",
    192: "esports", 193: "esports", 194: "esports", 195: "esports", 196: "esports",
    197: "tv_game", 203: "skiing", 204: "virtual", 205: "esports",
    206: "bare_knuckle", 207: "backgammon", 208: "esports", 209: "drone_racing",
    210: "bridge",
}


def canonical_sport(sport: str | None, sport_id: int | None = None) -> str:
    if sport_id is not None:
        try:
            sid = int(sport_id)
        except (TypeError, ValueError):
            sid = None
        if sid in _WINLINE_SPORT_IDS:
            return _WINLINE_SPORT_IDS[sid]
    raw = (sport or "").strip().lower()
    if not raw:
        return "football"
    n = norm(raw)
    if raw in _WINLINE_SPORT_IDS.values():
        return raw
    for canon, aliases in _SPORT_ALIASES.items():
        if raw == canon or n == norm(canon) or _has(n, *aliases):
            return canon
    # sport keys from The Odds API look like soccer_epl, icehockey_nhl, ...
    if raw.startswith("soccer"):
        return "football"
    if raw.startswith("icehockey") or raw.startswith("hockey"):
        return "hockey"
    if raw.startswith("basketball"):
        return "basketball"
    if raw.startswith("americanfootball"):
        return "american_football"
    if raw.startswith("baseball"):
        return "baseball"
    if raw.startswith("tennis"):
        return "tennis"
    if raw.startswith("mma"):
        return "mma"
    if raw.startswith("boxing"):
        return "boxing"
    return n.replace(" ", "_") or "other"


_COUNTRY_ALIASES = {
    "англия": "england", "england": "england",
    "франция": "france", "france": "france",
    "германия": "germany", "germany": "germany",
    "испания": "spain", "spain": "spain",
    "италия": "italy", "italy": "italy",
    "россия": "russia", "russia": "russia",
    "португалия": "portugal", "portugal": "portugal",
    "нидерланды": "netherlands", "netherlands": "netherlands", "голландия": "netherlands",
    "бельгия": "belgium", "belgium": "belgium",
    "турция": "turkey", "turkey": "turkey", "turkiye": "turkey",
    "шотландия": "scotland", "scotland": "scotland",
    "австрия": "austria", "austria": "austria",
    "швейцария": "switzerland", "switzerland": "switzerland",
    "чехия": "czechia", "czechia": "czechia", "czech republic": "czechia",
    "дания": "denmark", "denmark": "denmark",
    "швеция": "sweden", "sweden": "sweden",
    "норвегия": "norway", "norway": "norway",
    "финляндия": "finland", "finland": "finland",
    "польша": "poland", "poland": "poland",
    "греция": "greece", "greece": "greece",
    "хорватия": "croatia", "croatia": "croatia",
    "сербия": "serbia", "serbia": "serbia",
    "украина": "ukraine", "ukraine": "ukraine",
    "сша": "usa", "usa": "usa", "united states": "usa", "соединенные штаты": "usa",
    "мексика": "mexico", "mexico": "mexico",
    "бразилия": "brazil", "brazil": "brazil",
    "аргентина": "argentina", "argentina": "argentina",
    "саудовская аравия": "saudi", "saudi arabia": "saudi",
    "япония": "japan", "japan": "japan",
    "южная корея": "south_korea", "south korea": "south_korea", "корея": "south_korea",
    "австралия": "australia", "australia": "australia",
    "китай": "china", "china": "china",
    "международные": "intl", "international": "intl", "world": "intl", "мир": "intl",
    "международные клубы": "intl_clubs", "international clubs": "intl_clubs",
    "европа": "europe", "europe": "europe",
    "израиль": "israel", "israel": "israel",
    "кипр": "cyprus", "cyprus": "cyprus",
    "румыния": "romania", "romania": "romania",
    "венгрия": "hungary", "hungary": "hungary",
    "болгария": "bulgaria", "bulgaria": "bulgaria",
    "словакия": "slovakia", "slovakia": "slovakia",
    "словения": "slovenia", "slovenia": "slovenia",
    "казахстан": "kazakhstan", "kazakhstan": "kazakhstan",
    "беларусь": "belarus", "belarus": "belarus",
    "латвия": "latvia", "latvia": "latvia",
    "литва": "lithuania", "lithuania": "lithuania",
    "эстония": "estonia", "estonia": "estonia",
    "индонезия": "indonesia", "indonesia": "indonesia",
    "вьетнам": "vietnam", "vietnam": "vietnam",
    "таиланд": "thailand", "thailand": "thailand",
    "индия": "india", "india": "india",
    "египет": "egypt", "egypt": "egypt",
    "кения": "kenya", "kenya": "kenya",
    "уганда": "uganda", "uganda": "uganda",
    "кувейт": "kuwait", "kuwait": "kuwait",
    "оаэ": "uae", "uae": "uae", "united arab emirates": "uae",
    "катар": "qatar", "qatar": "qatar",
    "иран": "iran", "iran": "iran",
    "оман": "oman", "oman": "oman",
    "бахрейн": "bahrain", "bahrain": "bahrain",
    "ямайка": "jamaica", "jamaica": "jamaica",
    "колумбия": "colombia", "colombia": "colombia",
    "боливия": "bolivia", "bolivia": "bolivia",
    "гондурас": "honduras", "honduras": "honduras",
    "никарагуа": "nicaragua", "nicaragua": "nicaragua",
    "гватемала": "guatemala", "guatemala": "guatemala",
    "мали": "mali", "mali": "mali",
    "южная африка": "south_africa", "south africa": "south_africa",
    "северная ирландия": "northern_ireland", "northern ireland": "northern_ireland",
    "уэльс": "wales", "wales": "wales",
    "босния и герцеговина": "bosnia", "bosnia": "bosnia",
    "черногория": "montenegro", "montenegro": "montenegro",
}


_COUNTRY_ALIASES.update({
    "международные клубные": "intl_clubs", "клубы уефа": "intl_clubs", "uefa": "intl_clubs",
    "албания": "albania", "armenia": "armenia", "армения": "armenia",
    "азербайджан": "azerbaijan", "azerbaijan": "azerbaijan",
    "грузия": "georgia", "georgia": "georgia", "молдова": "moldova", "moldova": "moldova",
    "северная македония": "north_macedonia", "north macedonia": "north_macedonia",
    "босния": "bosnia", "bosnia and herzegovina": "bosnia",
    "черногория": "montenegro", "мальта": "malta", "malta": "malta",
    "люксембург": "luxembourg", "luxembourg": "luxembourg", "ирландия": "ireland", "ireland": "ireland",
    "исландия": "iceland", "iceland": "iceland", "узбекистан": "uzbekistan", "uzbekistan": "uzbekistan",
    "киргизия": "kyrgyzstan", "таджикистан": "tajikistan", "туркмения": "turkmenistan",
    "малайзия": "malaysia", "malaysia": "malaysia", "сингапур": "singapore", "singapore": "singapore",
    "гонконг": "hong_kong", "hong kong": "hong_kong", "новая зеландия": "new_zealand",
    "new zealand": "new_zealand", "марокко": "morocco", "morocco": "morocco",
    "тунис": "tunisia", "tunisia": "tunisia", "алжир": "algeria", "algeria": "algeria",
    "юар": "south_africa", "чили": "chile", "chile": "chile", "перу": "peru", "peru": "peru",
    "эквадор": "ecuador", "ecuador": "ecuador", "парагвай": "paraguay", "paraguay": "paraguay",
    "уругвай": "uruguay", "uruguay": "uruguay", "венесуэла": "venezuela", "venezuela": "venezuela",
    "канада": "canada", "canada": "canada", "коста рика": "costa_rica", "панама": "panama",
    "нигерия": "nigeria", "nigeria": "nigeria", "гана": "ghana", "ghana": "ghana",
    "конго": "congo", "др конго": "dr_congo", "ирак": "iraq", "iraq": "iraq",
    "сирия": "syria", "syria": "syria", "иордания": "jordan", "jordan": "jordan",
    "ливан": "lebanon", "lebanon": "lebanon", "палестина": "palestine", "пакистан": "pakistan",
    "бангладеш": "bangladesh", "шри ланка": "sri_lanka", "мьянма": "myanmar",
    "камбоджа": "cambodia", "лаос": "laos", "филиппины": "philippines", "philippines": "philippines",
    "китай": "china", "china": "china", "тайвань": "taiwan", "taiwan": "taiwan",
    "корея": "south_korea", "korea": "south_korea", "южная корея": "south_korea",
    "северная корея": "north_korea", "австралия": "australia", "australia": "australia",
    "саудовская аравия": "saudi", "саудовская": "saudi", "саудовская аравия (клубы)": "saudi",
})


# ---- classification --------------------------------------------------------


def canonical_country(country: str) -> str:
    n = norm(country)
    if not n:
        return ""
    return _COUNTRY_ALIASES.get(n, n.replace(" ", "_"))


def source_streams() -> list:
    return sources_payload()


# ---- classification --------------------------------------------------------

_BIG_FIVE = {"england", "spain", "italy", "germany", "france"}
_TOP_COUNTRIES = _BIG_FIVE | {"russia"}
_STRONG_COUNTRIES = _TOP_COUNTRIES | {
    "portugal", "netherlands", "belgium", "turkey", "scotland", "austria", "switzerland",
    "greece", "czechia", "denmark", "sweden", "norway", "finland", "poland", "croatia",
    "serbia", "ukraine", "romania", "hungary", "bulgaria", "slovakia", "slovenia",
    "israel", "cyprus", "kazakhstan", "usa", "canada", "mexico", "brazil", "argentina",
    "chile", "colombia", "uruguay", "japan", "south_korea", "australia", "saudi",
    "azerbaijan", "bosnia", "albania", "armenia", "georgia", "moldova", "belarus",
    "montenegro", "north_macedonia", "uzbekistan",
}
_CONFEDERATIONS = ("каф", "caf", "афк", "afc", "конкакаф", "concacaf", "офк", "ofc")


def _has_any(n: str, *phrases: str) -> bool:
    return any(_has(n, p) for p in phrases)


def _contains_any(n: str, *stems: str) -> bool:
    return any(s and s in n for s in stems)


_WOMEN_WORDS = ("женщины", "женский", "женская", "женское", "женщин", "women", "womens",
                "women s", "ladies", "wsl", "nwsl", "uwcl", "wnba", "wnbl", "жхл")
_WOMEN_STEMS = ("женщ", "женск", "women", "wnbl", "жхл")
_YOUTH_WORDS = (
    "до19", "до20", "до21", "до23", "до18", "до17", "до16",
    "до 19", "до 20", "до 21", "до 23", "до 18", "до 17", "до 16",
    "u19", "u20", "u21", "u23", "u18", "u17", "u16", "u 19", "u 20", "u 21", "u 23",
    "молодежная", "молодежный", "молодежное", "молодежь", "молодежи",
    "юношеская", "юношеский", "юношеское", "юниоры", "юниорская", "юниорский",
    "примавера", "primavera", "youth", "junior", "juniors", "резерв", "резервная",
    "резервный", "reserve", "reserves", "дубль", "дублеры", "студент", "студенты",
    "студенческая", "студенческий", "универ", "универы", "университет",
    "университетская", "academy", "академия", "академии", "мхл", "mhl", "ncaa",
    "колледж", "college", "колледжи", "g league", "summer league", "до 19 лет", "до 21 года",
    "до 23 лет", "до 20 лет", "ohl", "whl", "qmjhl",
)
_YOUTH_STEMS = ("молодеж", "юнош", "юниор", "студент", "универ", "академ", "примавер",
                "young", "до19", "до20", "до21", "до23", "u19", "u20", "u21", "u23")
_FRIENDLY_WORDS = ("товарищеские", "товарищеский", "товарищеская", "товарищеских",
                   "friendly", "friendlies", "предсезон", "предсезонка", "preseason",
                   "выставочные", "выставочный", "exhibition", "сборы", "test match",
                   "контрольные матчи", "контрольный матч")
_FRIENDLY_STEMS = ("товарищеск", "предсезон", "выставоч", "friendly")

_LOWER_WORDS = (
    "терсера", "серия c", "серия d", "serie c", "serie d", "лига алеф", "leumit",
    "сегунда федерасьон", "примера федерасьон", "primera federacion", "segunda federacion",
    "региональная лига", "региональный", "областная", "областной", "любительская",
    "любительский", "аматор", "аматорская", "3 я бундеслига", "3 bundesliga",
    "бундеслига 3", "лига 3", "лига 4", "liga 3", "liga 4", "третья лига",
    "четвертая лига", "вторая лига", "2 я лига", "3 я лига", "1 й дивизион",
    "2 й дивизион", "3 й дивизион", "первый дивизион", "второй дивизион",
    "третий дивизион", "дивизион 1", "дивизион 2", "дивизион 3",
    "национальная лига", "футбольная лига", "национальный дивизион",
    "южная лига", "северная лига", "истмийская лига", "северная премьер лига",
    "j2 лига", "j3 лига", "j2 league", "j3 league", "j2 лига", "j3 лига",
)
_LOWER_STEMS = ("региональн", "областн", "любительск", "аматор", "федерасьон",
                "серия c", "серия d", "серия ц", "терсер")

_FOOTBALL_TOP_INTL = ("лига чемпионов", "champions league", "лига европы", "europa league",
                      "чемпионат мира", "world cup", "чемпионат европы", "copa america",
                      "копа америка", "копа либертадорес", "copa libertadores")
_FOOTBALL_PRO_INTL = ("лига конференций", "conference league", "лига наций", "nations league",
                      "суперкубок уефа", "uefa super cup", "клубный чемпионат мира",
                      "club world cup", "олимпийские игры", "олимпиада", "копа судамерикана",
                      "copa sudamericana", "рекоппа", "recopa")
_FOOTBALL_TOP_NAMES = ("апл", "epl", "english premier league", "рпл", "rpl",
                       "ла лига", "laliga", "la liga", "серия a", "serie a",
                       "бундеслига", "bundesliga")
_FOOTBALL_CUP_NAMES = ("кубок", "cup", "copa", "coupe", "pokal", "суперкубок", "supercup",
                       "super cup", "fa cup", "dfb pokal", "coppa italia", "copa del rey",
                       "coupe de france")
_FOOTBALL_TOP_FLIGHT = ("высшая лига", "премьер лига", "премьер дивизион", "суперлига",
                        "супер лига", "про лига", "про лига 1", "лига 1", "1 я лига",
                        "первая лига", "элит лига", "элитная лига", "чемпионшип",
                        "высший дивизион", "главная лига", "премьершип", "primera",
                        "premier", "superliga", "liga 1", "bundesliga", "eredivisie",
                        "экстракласса", "экстралига", "j лига", "j1 лига", "j league",
                        "j1 league", "а лига", "a league", "k лига", "k league",
                        "млс", "mls", "primera division")
_STRONG_TOP_EXTRA = ("1 й дивизион", "примера а", "примера дивизион")
_STRONG_SECOND = ("2 я лига", "челлендж", "challenger")


def _classify_football(n: str, country: str, sl, sn) -> str:
    # ---- international competitions -------------------------------------
    if _has_any(n, *_CONFEDERATIONS) and _has_any(
            n, "лига чемпионов", "champions league", "кубок", "cup"):
        return "other"
    if _has_any(n, *_FOOTBALL_TOP_INTL) or _has_any(n, "евро") or _contains_any(n, "чемпионат европы"):
        return "top"
    if _has_any(n, *_FOOTBALL_PRO_INTL):
        return "pro"

    # ---- unambiguous big-league names ----------------------------------
    if _has_any(n, "апл", "epl", "english premier league", "рпл", "rpl"):
        return "top"
    if _has_any(n, "ла лига", "laliga", "la liga"):
        return "top"
    if _has_any(n, "серия a", "serie a"):
        return "top"
    if _has_any(n, "бундеслига", "bundesliga") and not _has_any(
            n, "2 я бундеслига", "3 я бундеслига", "бундеслига 2", "бундеслига 3",
            "2 bundesliga", "3 bundesliga"):
        return "pro" if country == "austria" else "top"

    # ---- country-aware rules -------------------------------------------
    if country == "england":
        if _has_any(n, "чемпионшип", "championship"):
            return "pro"
        if _has_any(n, "кубок фа", "fa cup", "кубок англии", "кубок лиги", "efl cup",
                    "carabao cup", "суперкубок"):
            return "pro"
        if _has_any(n, "премьер лига", "premier league", "апл"):
            return "top"
        if _has_any(n, "лига 1", "лига 2", "league one", "league two", "национальная лига",
                    "футбольная лига", "конференция", "северная лига", "южная лига",
                    "истмийская лига", "премьер дивизион"):
            return "lower"
    elif country == "france":
        if _has_any(n, "лига 1", "ligue 1"):
            return "top"
        if _has_any(n, "лига 2", "ligue 2"):
            return "pro"
        if _has_any(n, "лига 3", "насьональ", "national"):
            return "lower"
        if _has_any(n, *_FOOTBALL_CUP_NAMES):
            return "pro"
    elif country == "spain":
        if _has_any(n, "терсера", "сегунда федерасьон", "примера федерасьон",
                    "primera federacion", "segunda federacion", "региональн"):
            return "lower"
        if _has_any(n, "ла лига", "laliga", "la liga", "примера"):
            return "top"
        if _has_any(n, "сегунда", "segunda"):
            return "pro"
        if _has_any(n, *_FOOTBALL_CUP_NAMES):
            return "pro"
    elif country == "italy":
        if _has_any(n, "серия c", "серия d", "serie c", "serie d"):
            return "lower"
        if _has_any(n, "серия a", "serie a"):
            return "top"
        if _has_any(n, "серия b", "serie b"):
            return "pro"
        if _has_any(n, *_FOOTBALL_CUP_NAMES):
            return "pro"
    elif country == "germany":
        if _has_any(n, "3 я бундеслига", "3 bundesliga", "бундеслига 3",
                    "региональная лига", "regionalliga", "оберлига"):
            return "lower"
        if _has_any(n, "2 я бундеслига", "2 bundesliga", "бундеслига 2"):
            return "pro"
        if _has_any(n, "бундеслига", "bundesliga"):
            return "top"
        if _has_any(n, *_FOOTBALL_CUP_NAMES):
            return "pro"
    elif country == "russia":
        if _has_any(n, "рпл", "rpl", "премьер лига", "premier league"):
            return "top"
        if _has_any(n, "1 я лига", "первая лига", "фнл", "fnl"):
            return "pro"
        if _has_any(n, "2 я лига", "вторая лига"):
            return "lower"
        if _has_any(n, *_FOOTBALL_CUP_NAMES):
            return "pro"
    elif country == "scotland":
        if _has_any(n, "премьер", "premiership", "чемпионшип", "championship"):
            return "pro"
        if _has_any(n, *_FOOTBALL_CUP_NAMES):
            return "pro"
        if _has_any(n, "лига 1", "лига 2", "1 я лига", "2 я лига", "league one",
                    "league two"):
            return "lower"

    # ---- curated strong countries --------------------------------------
    if country in _STRONG_COUNTRIES:
        if _has_any(n, *_FOOTBALL_CUP_NAMES):
            return "pro"
        if _has_any(n, *_FOOTBALL_TOP_FLIGHT, *_STRONG_TOP_EXTRA):
            return "pro"
        if _has_any(n, *_STRONG_SECOND):
            return "pro"
        if _has_any(n, *_LOWER_WORDS) or _contains_any(n, *_LOWER_STEMS):
            return "lower"
        if sl in (1, 2):
            return "pro"
        if sl is not None and sl not in (0, 99, 999, 9998, 9999):
            return "lower"
        return "other"

    # ---- global lower/regional markers ---------------------------------
    if _has_any(n, *_LOWER_WORDS) or _contains_any(n, *_LOWER_STEMS):
        return "lower"

    # ---- unambiguous legacy names without country metadata -------------
    if _has_any(n, "чемпионшип", "championship"):
        return "pro"
    if _has_any(n, "а лига", "a league"):
        return "pro"
    if _has_any(n, "j1 лига", "j1 league", "j лига", "j league"):
        return "lower" if _has_any(n, "j2", "j3") else "pro"
    return "other"


_HOCKEY_STRONG_COUNTRIES = {
    "russia", "usa", "canada", "sweden", "finland", "czechia", "switzerland", "germany",
    "slovakia", "latvia", "austria", "belarus", "kazakhstan", "france", "poland",
    "norway", "denmark", "hungary", "england", "uk", "japan", "south_korea", "italy",
    "slovenia", "ukraine", "estonia", "lithuania",
}


def _classify_hockey(n: str, country: str, sl, sn) -> str:
    if _has_any(n, "кхл", "khl", "нхл", "nhl"):
        return "top"
    if _has_any(n, "all star", "матч звезд"):
        return "friendly"
    if _has_any(n, "эттан", "hockeyettan", "echl"):
        return "lower"
    if _has_any(n, "чемпионат мира", "world championship", "world cup", "олимпиад", "олимпийск"):
        return "pro"
    if _has_any(n, "ahl", "ахл", "shl", "liiga", "del", "nla", "вхл", "vhl", "экстралига",
                "чешская экстралига", "mestis", "местис", "allvenskan", "allsvenskan",
                "аллсвенскан", "элитсерия", "хоккейная лига", "кубок", "cup"):
        return "pro"
    if country in _HOCKEY_STRONG_COUNTRIES:
        if _has_any(n, "высшая лига", "премьер лига", "суперлига", "лига", "чемпионат") or sl in (1, 2):
            return "pro"
    return "other"


def _classify_basketball(n: str, country: str, sl, sn) -> str:
    if _has_any(n, "g league", "summer league", "летняя лига"):
        return "lower"
    if _has_any(n, "nba", "нба"):
        return "top"
    if _has_any(n, "евролига", "euroleague", "втб", "vtb", "единая лига", "еврокубок",
                "eurocup", "лига чемпионов", "champions league", "acb", "лига acb"):
        return "pro"
    if _has_any(n, "чемпионат мира", "world cup", "олимпиад", "олимпийск"):
        return "pro"
    if country in _STRONG_COUNTRIES:
        if sl is not None and sl not in (0, 99, 999, 9998, 9999) and sl >= 3:
            return "lower"
        if _has_any(n, "кубок", "cup") and sl is not None and sl >= 3:
            return "lower"
        if sl in (1, 2) or _has_any(n, "лига", "league", "чемпионат"):
            return "pro"
    return "other"


def _classify_tennis(n: str, country: str, sl, sn) -> str:
    if _has_any(n, "atp challenger", "challenger", "челленджер", "itf", "utr", "world tennis"):
        return "lower"
    if _has_any(n, "atp", "wta", "grand slam", "большой шлем", "уимблдон", "wimbledon",
                "ролан гаррос", "roland garros", "us open", "australian open",
                "олимпиад", "олимпийск", "кубок дэвиса", "davis cup"):
        return "top"
    return "other"


def _classify_mma(n: str, country: str, sl, sn) -> str:
    if _has_any(n, "ufc"):
        return "top"
    if _has_any(n, "pfl", "bellator", "aca", "one championship", "one fc", "ksw", "m 1",
                "m1", "amc fight nights", "fight nights", "rcc", "hardcore", "invicta",
                "чемпионат мира", "world championship"):
        return "pro"
    return "other"


def classify(sport: str = "", league: str = "", country: str = "", source: str = "",
             sport_id: int | None = None, level: int | None = None,
             sort_level: int | None = None, sort_new: int | None = None) -> str:
    """Return the category id for an event."""
    src = canonical_source(source) if source else ""
    if src == "manual":
        return "manual"
    sp = canonical_sport(sport, sport_id)
    n = norm(league)
    co = canonical_country(country or "")
    if sp == "esports" or _contains_any(n, "кибер", "cyber", "esport"):
        return "esports"
    if _has_any(n, *_WOMEN_WORDS) or _contains_any(n, *_WOMEN_STEMS):
        return "women"
    if _has_any(n, *_YOUTH_WORDS) or _contains_any(n, *_YOUTH_STEMS):
        return "youth"
    if _has_any(n, *_FRIENDLY_WORDS) or _contains_any(n, *_FRIENDLY_STEMS):
        return "friendly"
    if sp == "football":
        return _classify_football(n, co, sort_level, sort_new)
    if sp == "hockey":
        return _classify_hockey(n, co, sort_level, sort_new)
    if sp == "basketball":
        return _classify_basketball(n, co, sort_level, sort_new)
    if sp == "tennis":
        return _classify_tennis(n, co, sort_level, sort_new)
    if sp == "mma":
        return _classify_mma(n, co, sort_level, sort_new)
    return "other"


def event_category(ev) -> str:
    cid = getattr(ev, "category", "") or ""
    if cid in CATEGORY_BY_ID:
        return cid
    cid = classify(getattr(ev, "sport", ""), getattr(ev, "league", ""),
                   getattr(ev, "country", "") or "", getattr(ev, "source", "") or "")
    try:
        ev.category = cid
    except Exception:  # noqa: BLE001
        pass
    return cid


# ---- filtering / sorting ---------------------------------------------------

def _split_values(values) -> list:
    if values is None:
        return []
    if isinstance(values, str):
        values = [values]
    out = []
    for v in values:
        for part in re.split(r"[,;\s]+", str(v).strip().lower()):
            if part:
                out.append(part)
    return out


def resolve_categories(scope=None, categories=None) -> set:
    """Categories selected by scope/categories. 'all' selects every category."""
    if categories:
        wanted = _split_values(categories)
        if any(x in ("all", "*", "any", "все") for x in wanted):
            return set(CATEGORY_BY_ID)
        cats = {x for x in wanted if x in CATEGORY_BY_ID}
        if cats:
            return cats
    parts = _split_values(scope) or ["normal"]
    if any(x in ("all", "*", "any", "все", "вся") for x in parts):
        return set(CATEGORY_BY_ID)
    if any(x in ("normal", "default", "norm", "обычные", "норма", "нормальные") for x in parts):
        return set(DEFAULT_CATEGORIES) | {x for x in parts if x in CATEGORY_BY_ID}
    cats = {x for x in parts if x in CATEGORY_BY_ID}
    return cats or set(DEFAULT_CATEGORIES)


def resolve_sources(sources=None) -> set:
    vals = _split_values(sources)
    if not vals or any(x in ("all", "*", "any", "все") for x in vals):
        return set()
    return {canonical_source(v) for v in vals}


def sort_events(events, sort: str = "start", reverse: bool = False) -> list:
    s = (sort or "start").strip().lower()
    descending = bool(reverse)
    if s.startswith("-"):
        s = s[1:]
        descending = not descending
    if s in ("category", "cat", "категория"):
        key = lambda e: (category_priority(event_category(e)), getattr(e, "start", "") or "", e.id)
    elif s in ("league", "лига"):
        key = lambda e: (norm(getattr(e, "league", "")), getattr(e, "start", "") or "", e.id)
    elif s in ("source", "site", "источник"):
        key = lambda e: (canonical_source(getattr(e, "source", "") or ""),
                         getattr(e, "start", "") or "", e.id)
    elif s in ("sport", "спорт"):
        key = lambda e: (canonical_sport(getattr(e, "sport", "")),
                         getattr(e, "start", "") or "", e.id)
    elif s in ("country", "страна"):
        key = lambda e: (getattr(e, "country", "") or "", norm(getattr(e, "league", "")),
                         getattr(e, "start", "") or "", e.id)
    elif s in ("name", "label", "match", "матч"):
        key = lambda e: (norm(getattr(e, "home", "") + " " + getattr(e, "away", "")),
                         getattr(e, "start", "") or "", e.id)
    else:
        key = lambda e: (getattr(e, "start", "") or "", e.id)
    return sorted(events, key=key, reverse=descending)


def filter_events(events, scope: str = "normal", categories=None, sources=None, sports=None,
                  countries=None, league: str = "", q: str = "", sort: str = "start",
                  reverse: bool = False) -> list:
    """Filter events by category scope, source/site, sport, country and text."""
    cats = resolve_categories(scope, categories)
    srcs = resolve_sources(sources)
    sps = {canonical_sport(s) for s in _split_values(sports)} if sports else set()
    cos = {canonical_country(c) for c in _split_values(countries)} if countries else set()
    lg = norm(league)
    qq = norm(q)
    out = []
    for ev in events:
        if event_category(ev) not in cats:
            continue
        if srcs and canonical_source(getattr(ev, "source", "") or "") not in srcs:
            continue
        if sps and canonical_sport(getattr(ev, "sport", "")) not in sps:
            continue
        co = canonical_country(getattr(ev, "country", "") or "")
        if cos and co not in cos:
            continue
        if lg and lg not in norm(getattr(ev, "league", "")):
            continue
        if qq and qq not in norm(f"{ev.home} {ev.away} {ev.league} {getattr(ev, 'country', '')}"):
            continue
        out.append(ev)
    return sort_events(out, sort, reverse)


def event_taxonomy(ev) -> dict:
    cid = event_category(ev)
    cat = category_meta(cid)
    sid = canonical_source(getattr(ev, "source", "") or "manual")
    src = source_meta(sid)
    return {
        "category": cid,
        "category_name": cat["name_en"],
        "category_name_en": cat["name_en"],
        "category_name_ru": cat["name_ru"],
        "source": sid,
        "source_name": src.get("name", sid),
        "source_site": src.get("site", ""),
        "country": getattr(ev, "country", "") or "",
    }


def summarize(events) -> dict:
    from collections import Counter
    cats = Counter(event_category(e) for e in events)
    srcs = Counter(canonical_source(getattr(e, "source", "") or "manual") for e in events)
    sports = Counter(canonical_sport(getattr(e, "sport", "")) for e in events)
    return {
        "total": len(events),
        "categories": [dict(category_meta(cid), count=cats.get(cid, 0))
                       for cid in sorted(CATEGORY_BY_ID, key=category_priority)],
        "sources": [dict(source_meta(sid), count=n) for sid, n in srcs.most_common()],
        "sports": [{"id": sp, "count": n} for sp, n in sports.most_common()],
    }

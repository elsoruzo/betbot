"""Resolve bookmaker team/league names to the names used by the results history.

Russian bookmakers (Winline) publish team names in Cyrillic and league names in
Russian ("АПЛ", "Серия A", "Ла Лига"), while the historical results from
football-data.co.uk are in English ("Arsenal", "England Premier League").
The statistical models key teams by their historical name, so without this
layer every live Winline event would silently fall back to market-only
probabilities.

The mapping is deliberately explicit and conservative: a name is translated
only when the Cyrillic alias is known AND the target exists in the stored
history.  An unknown club keeps its original name, i.e. no model estimate
rather than a guess about the wrong club.
"""
from __future__ import annotations

import re


def _norm(name: str) -> str:
    """Lowercase alphanumeric key (Cyrillic and Latin, ё -> е)."""
    return "".join(ch for ch in str(name or "").lower().replace("ё", "е") if ch.isalnum())


# Canonical league name (as stored in football-data results) -> aliases.
_RAW_LEAGUE_ALIASES = {
    "England Premier League": (
        "АПЛ", "Англия АПЛ", "Англия Премьер-лига", "Премьер-лига", "Premier League",
        "English Premier League", "E0"),
    "Italy Serie A": (
        "Серия A", "Серия А", "Италия Серия A", "Италия Серия А", "Serie A",
        "Italy Serie A", "I1"),
    "Spain La Liga": (
        "Ла Лига", "ЛаЛига", "Испания Ла Лига", "La Liga", "LaLiga",
        "Spain La Liga", "SP1"),
    "France Ligue 1": (
        "Лига 1", "Франция Лига 1", "Ligue 1", "France Ligue 1", "F1"),
    "Germany Bundesliga": (
        "Бундеслига", "Германия Бундеслига", "Bundesliga", "Germany Bundesliga", "D1"),
}

# Canonical team name (as stored in football-data results) -> Russian aliases.
_RAW_TEAM_ALIASES = {
    # England
    "Arsenal": ("Арсенал",),
    "Aston Villa": ("Астон Вилла",),
    "Bournemouth": ("Борнмут",),
    "Brentford": ("Брентфорд",),
    "Brighton": ("Брайтон", "Брайтон энд Хоув Альбион"),
    "Burnley": ("Бернли",),
    "Chelsea": ("Челси",),
    "Coventry": ("Ковентри Сити", "Ковентри"),
    "Crystal Palace": ("Кристал Пэлас",),
    "Everton": ("Эвертон",),
    "Fulham": ("Фулхэм",),
    "Hull": ("Халл Сити", "Халл"),
    "Ipswich": ("Ипсвич Таун", "Ипсвич"),
    "Leeds": ("Лидс Юнайтед", "Лидс"),
    "Liverpool": ("Ливерпуль",),
    "Man City": ("Манчестер Сити", "Ман Сити"),
    "Man United": ("Манчестер Юнайтед", "Ман Юнайтед"),
    "Newcastle": ("Ньюкасл", "Ньюкасл Юнайтед"),
    "Nott'm Forest": ("Ноттингем Форест", "Ноттингем"),
    "Sunderland": ("Сандерленд",),
    "Tottenham": ("Тоттенхэм", "Тоттенхем"),
    "West Ham": ("Вест Хэм", "Вест Хэм Юнайтед"),
    "Wolves": ("Вулверхэмптон", "Вулверхемптон", "Вулвз"),
    # Italy
    "Atalanta": ("Аталанта",),
    "Bologna": ("Болонья",),
    "Cagliari": ("Кальяри",),
    "Como": ("Комо",),
    "Cremonese": ("Кремонезе",),
    "Fiorentina": ("Фиорентина",),
    "Frosinone": ("Фрозиноне",),
    "Genoa": ("Дженоа",),
    "Inter": ("Интер М", "Интер", "Интер Милан"),
    "Juventus": ("Ювентус",),
    "Lazio": ("Лацио",),
    "Lecce": ("Лечче",),
    "Milan": ("Милан",),
    "Monza": ("Монца",),
    "Napoli": ("Наполи",),
    "Parma": ("Парма",),
    "Pisa": ("Пиза",),
    "Roma": ("Рома",),
    "Sassuolo": ("Сассуоло",),
    "Torino": ("Торино",),
    "Udinese": ("Удинезе",),
    "Venezia": ("Венеция",),
    "Verona": ("Верона", "Эллас Верона"),
    # Germany
    "Augsburg": ("Аугсбург",),
    "Bayern Munich": ("Бавария", "Бавария Мюнхен"),
    "Dortmund": ("Боруссия Д", "Боруссия Дортмунд"),
    "Ein Frankfurt": ("Айнтрахт Ф", "Айнтрахт Франкфурт", "Айнтрахт"),
    "Elversberg": ("Эльферсберг",),
    "FC Koln": ("Кёльн", "Кельн"),
    "Freiburg": ("Фрайбург",),
    "Hamburg": ("Гамбург",),
    "Heidenheim": ("Хайденхайм", "Хайденхайм 1846"),
    "Hoffenheim": ("Хоффенхайм",),
    "Leverkusen": ("Байер Л", "Байер Леверкузен"),
    "M'gladbach": ("Боруссия М", "Боруссия Мёнхенгладбах"),
    "Mainz": ("Майнц", "Майнц 05"),
    "Paderborn": ("Падерборн",),
    "RB Leipzig": ("РБ Лейпциг",),
    "Schalke 04": ("Шальке", "Шальке 04"),
    "St Pauli": ("Санкт-Паули", "Санкт Паули"),
    "Stuttgart": ("Штутгарт",),
    "Union Berlin": ("Унион Берлин", "Унион"),
    "Werder Bremen": ("Вердер Бремен", "Вердер"),
    "Wolfsburg": ("Вольфсбург",),
    # Spain
    "Alaves": ("Алавес",),
    "Ath Bilbao": ("Атлетик Бильбао", "Атлетик"),
    "Ath Madrid": ("Атлетико М", "Атлетико Мадрид"),
    "Barcelona": ("Барселона",),
    "Betis": ("Бетис",),
    "Celta": ("Сельта", "Сельта Виго"),
    "Elche": ("Эльче",),
    "Espanol": ("Эспаньол",),
    "Getafe": ("Хетафе",),
    "Girona": ("Жирона",),
    "La Coruna": ("Депортиво Ла-Корунья", "Депортиво"),
    "Levante": ("Леванте",),
    "Malaga": ("Малага",),
    "Mallorca": ("Мальорка",),
    "Osasuna": ("Осасуна",),
    "Oviedo": ("Овьедо", "Реал Овьедо"),
    "Real Madrid": ("Реал М", "Реал Мадрид"),
    "Santander": ("Расинг Сантандер",),
    "Sevilla": ("Севилья",),
    "Sociedad": ("Реал Сосьедад", "Сосьедад"),
    "Valencia": ("Валенсия",),
    "Vallecano": ("Райо Вальекано", "Райо"),
    "Villarreal": ("Вильярреал",),
    # France
    "Angers": ("Анже",),
    "Auxerre": ("Осер",),
    "Brest": ("Брест",),
    "Le Havre": ("Гавр",),
    "Le Mans": ("Ле Ман",),
    "Lens": ("Ланс",),
    "Lille": ("Лилль",),
    "Lorient": ("Лорьян",),
    "Lyon": ("Лион",),
    "Marseille": ("Марсель",),
    "Metz": ("Мец",),
    "Monaco": ("Монако",),
    "Nantes": ("Нант",),
    "Nice": ("Ницца",),
    "Paris FC": ("Париж",),
    "Paris SG": ("ПСЖ", "Пари Сен-Жермен"),
    "Rennes": ("Ренн",),
    "Strasbourg": ("Страсбур", "Страсбург"),
    "Toulouse": ("Тулуза",),
    "Troyes": ("Труа",),
}


def _build(raw: dict) -> dict:
    out: dict[str, str] = {}
    for canonical, aliases in raw.items():
        for alias in (canonical, *aliases):
            key = _norm(alias)
            if key:
                out.setdefault(key, canonical)
    return out


_LEAGUES = _build(_RAW_LEAGUE_ALIASES)
_TEAMS = _build(_RAW_TEAM_ALIASES)


def resolve_team(name: str, known) -> str:
    """Return the stored-history spelling of ``name``, or ``name`` unchanged."""
    known_list = [k for k in known if k]
    if not known_list:
        return name
    direct = {_norm(k): k for k in known_list}
    key = _norm(name)
    if key in direct:
        return direct[key]
    target = _TEAMS.get(key)
    if target and _norm(target) in direct:
        return direct[_norm(target)]
    return name


def resolve_league(name: str, known) -> str:
    """Return the stored-history spelling of a league name, or ``name`` unchanged."""
    known_list = [k for k in known if k]
    if not known_list:
        return name
    direct = {_norm(k): k for k in known_list}
    key = _norm(name)
    if key in direct:
        return direct[key]
    target = _LEAGUES.get(key)
    if target and _norm(target) in direct:
        return direct[_norm(target)]
    return name


# A small transliteration helper is kept for callers that want a readable Latin
# rendering in logs/reports; it is not used for matching.
_TRANSLIT = {
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "e", "ж": "zh",
    "з": "z", "и": "i", "й": "y", "к": "k", "л": "l", "м": "m", "н": "n", "о": "o",
    "п": "p", "р": "r", "с": "s", "т": "t", "у": "u", "ф": "f", "х": "kh", "ц": "ts",
    "ч": "ch", "ш": "sh", "щ": "shch", "ъ": "", "ы": "y", "ь": "", "э": "e", "ю": "yu",
    "я": "ya",
}


def translit(text: str) -> str:
    return re.sub(r"\s+", " ", "".join(
        _TRANSLIT.get(ch.lower(), ch) for ch in str(text or ""))).strip()

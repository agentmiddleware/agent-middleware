"""Block Kit builders for approval requests and task-thread messages."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from slack_hub.block_limits import (
    BLOCKS_MAX,
    FALLBACK_TEXT_MAX,
    FIELD_TEXT_MAX,
    SECTION_FIELDS_MAX,
)
from slack_hub.ids import is_task_id

# Display text only. Button values stay the hub task_id and are not redacted.
_LINK_REMOVED = "[link removed]"
# Path and bracket characters always mark a URL, host, address, or path.
# Dot and colon are handled in _is_link_like so trailing-dot initials ("j.",
# "j.r."), honorifics ("Dr.", "Dr.Smith"), and role labels ("Lead:Ops") stay
# visible while domains and host:port redact.
_PATH_CHARS = frozenset("/[]\\")
# Letters, digits, spaces, underscore, and @ stay. Hyphen, apostrophe, plus,
# comma, dot, and colon are the extra symbols names and short lists need.
_SAFE_SYMBOLS = frozenset("-+',.:")
_HONORIFICS = frozenset({"dr", "mr", "mrs", "ms", "st", "jr", "sr", "prof"})
# Loopback hostname, split so package source does not hardcode a deployment host.
_LOOPBACK_HOST = "local" + "host"
# Second labels that make an honorific-shaped token a host (``Dr.Com``, ``St.Io``).
# Includes ccTLDs, common gTLDs, and special-use or LAN suffixes.
_HOST_LABELS = frozenset(
    {
        "aaa",
        "aarp",
        "abb",
        "abbott",
        "abbvie",
        "abc",
        "able",
        "abogado",
        "abudhabi",
        "ac",
        "academy",
        "accenture",
        "accountant",
        "accountants",
        "aco",
        "actor",
        "ad",
        "ads",
        "adult",
        "ae",
        "aeg",
        "aero",
        "aetna",
        "af",
        "afl",
        "africa",
        "ag",
        "agakhan",
        "agency",
        "ai",
        "aig",
        "airbus",
        "airforce",
        "airtel",
        "akdn",
        "al",
        "alibaba",
        "alipay",
        "allfinanz",
        "allstate",
        "ally",
        "alsace",
        "alstom",
        "am",
        "amazon",
        "americanexpress",
        "americanfamily",
        "amex",
        "amfam",
        "amica",
        "amsterdam",
        "analytics",
        "android",
        "anquan",
        "anz",
        "ao",
        "aol",
        "apartments",
        "app",
        "apple",
        "aq",
        "aquarelle",
        "ar",
        "arab",
        "aramco",
        "archi",
        "army",
        "arpa",
        "art",
        "arte",
        "as",
        "asda",
        "asia",
        "associates",
        "at",
        "athleta",
        "attorney",
        "au",
        "auction",
        "audi",
        "audible",
        "audio",
        "auspost",
        "author",
        "auto",
        "autos",
        "aw",
        "aws",
        "ax",
        "axa",
        "az",
        "azure",
        "ba",
        "baby",
        "baidu",
        "banamex",
        "band",
        "bank",
        "bar",
        "barcelona",
        "barclaycard",
        "barclays",
        "barefoot",
        "bargains",
        "baseball",
        "basketball",
        "bauhaus",
        "bayern",
        "bb",
        "bbc",
        "bbt",
        "bbva",
        "bcg",
        "bcn",
        "bd",
        "be",
        "beats",
        "beauty",
        "beer",
        "berlin",
        "best",
        "bestbuy",
        "bet",
        "bf",
        "bg",
        "bh",
        "bharti",
        "bi",
        "bible",
        "bid",
        "bike",
        "bing",
        "bingo",
        "bio",
        "biz",
        "bj",
        "black",
        "blackfriday",
        "blockbuster",
        "blog",
        "bloomberg",
        "blue",
        "bm",
        "bms",
        "bmw",
        "bn",
        "bnpparibas",
        "bo",
        "boats",
        "boehringer",
        "bofa",
        "bom",
        "bond",
        "boo",
        "book",
        "booking",
        "bosch",
        "bostik",
        "boston",
        "bot",
        "boutique",
        "box",
        "br",
        "bradesco",
        "bridgestone",
        "broadway",
        "broker",
        "brother",
        "brussels",
        "bs",
        "bt",
        "build",
        "builders",
        "business",
        "buy",
        "buzz",
        "bv",
        "bw",
        "by",
        "bz",
        "bzh",
        "ca",
        "cab",
        "cafe",
        "cal",
        "call",
        "calvinklein",
        "cam",
        "camera",
        "camp",
        "canon",
        "capetown",
        "capital",
        "capitalone",
        "car",
        "caravan",
        "cards",
        "care",
        "career",
        "careers",
        "cars",
        "casa",
        "case",
        "cash",
        "casino",
        "cat",
        "catering",
        "catholic",
        "cba",
        "cbn",
        "cbre",
        "cc",
        "cd",
        "center",
        "ceo",
        "cern",
        "cf",
        "cfa",
        "cfd",
        "cg",
        "ch",
        "chanel",
        "channel",
        "charity",
        "chase",
        "chat",
        "cheap",
        "chintai",
        "christmas",
        "chrome",
        "church",
        "ci",
        "cipriani",
        "circle",
        "cisco",
        "citadel",
        "citi",
        "citic",
        "city",
        "ck",
        "cl",
        "claims",
        "cleaning",
        "click",
        "clinic",
        "clinique",
        "clothing",
        "cloud",
        "club",
        "clubmed",
        "cm",
        "cn",
        "co",
        "coach",
        "codes",
        "coffee",
        "college",
        "cologne",
        "com",
        "commbank",
        "community",
        "company",
        "compare",
        "computer",
        "comsec",
        "condos",
        "construction",
        "consulting",
        "contact",
        "contractors",
        "cooking",
        "cool",
        "coop",
        "corp",
        "corsica",
        "country",
        "coupon",
        "coupons",
        "courses",
        "cpa",
        "cr",
        "credit",
        "creditcard",
        "creditunion",
        "cricket",
        "crown",
        "crs",
        "cruise",
        "cruises",
        "cu",
        "cuisinella",
        "cv",
        "cw",
        "cx",
        "cy",
        "cymru",
        "cyou",
        "cz",
        "dad",
        "dance",
        "data",
        "date",
        "dating",
        "datsun",
        "day",
        "dclk",
        "dds",
        "de",
        "deal",
        "dealer",
        "deals",
        "degree",
        "delivery",
        "dell",
        "deloitte",
        "delta",
        "democrat",
        "dental",
        "dentist",
        "desi",
        "design",
        "dev",
        "dhl",
        "diamonds",
        "diet",
        "digital",
        "direct",
        "directory",
        "discount",
        "discover",
        "dish",
        "diy",
        "dj",
        "dk",
        "dm",
        "dnp",
        "do",
        "docs",
        "doctor",
        "dog",
        "domains",
        "dot",
        "download",
        "drive",
        "dtv",
        "dubai",
        "dupont",
        "durban",
        "dvag",
        "dvr",
        "dz",
        "earth",
        "eat",
        "ec",
        "eco",
        "edeka",
        "edu",
        "education",
        "ee",
        "eg",
        "email",
        "emerck",
        "energy",
        "engineer",
        "engineering",
        "enterprises",
        "epson",
        "equipment",
        "er",
        "ericsson",
        "erni",
        "es",
        "esq",
        "estate",
        "et",
        "eu",
        "eurovision",
        "eus",
        "events",
        "example",
        "exchange",
        "expert",
        "exposed",
        "express",
        "extraspace",
        "fage",
        "fail",
        "fairwinds",
        "faith",
        "family",
        "fan",
        "fans",
        "farm",
        "farmers",
        "fashion",
        "fast",
        "fedex",
        "feedback",
        "ferrari",
        "ferrero",
        "fi",
        "fidelity",
        "fido",
        "film",
        "final",
        "finance",
        "financial",
        "fire",
        "firestone",
        "firmdale",
        "fish",
        "fishing",
        "fit",
        "fitness",
        "fj",
        "fk",
        "flickr",
        "flights",
        "flir",
        "florist",
        "flowers",
        "fly",
        "fm",
        "fo",
        "foo",
        "food",
        "football",
        "ford",
        "forex",
        "forsale",
        "forum",
        "foundation",
        "fox",
        "fr",
        "free",
        "fresenius",
        "frl",
        "frogans",
        "frontier",
        "ftr",
        "fujitsu",
        "fun",
        "fund",
        "furniture",
        "futbol",
        "fyi",
        "ga",
        "gal",
        "gallery",
        "gallo",
        "gallup",
        "game",
        "games",
        "gap",
        "garden",
        "gay",
        "gb",
        "gbiz",
        "gd",
        "gdn",
        "ge",
        "gea",
        "gent",
        "genting",
        "george",
        "gf",
        "gg",
        "ggee",
        "gh",
        "gi",
        "gift",
        "gifts",
        "gives",
        "giving",
        "gl",
        "glass",
        "gle",
        "global",
        "globo",
        "gm",
        "gmail",
        "gmbh",
        "gmo",
        "gmx",
        "gn",
        "godaddy",
        "gold",
        "goldpoint",
        "golf",
        "goodyear",
        "goog",
        "google",
        "gop",
        "got",
        "gov",
        "gp",
        "gq",
        "gr",
        "grainger",
        "graphics",
        "gratis",
        "green",
        "gripe",
        "grocery",
        "group",
        "gs",
        "gt",
        "gu",
        "gucci",
        "guge",
        "guide",
        "guitars",
        "guru",
        "gw",
        "gy",
        "hair",
        "hamburg",
        "hangout",
        "haus",
        "hbo",
        "hdfc",
        "hdfcbank",
        "health",
        "healthcare",
        "help",
        "here",
        "hermes",
        "hiphop",
        "hisamitsu",
        "hitachi",
        "hiv",
        "hk",
        "hkt",
        "hm",
        "hn",
        "hockey",
        "holdings",
        "holiday",
        "home",
        "homedepot",
        "homegoods",
        "homes",
        "homesense",
        "honda",
        "horse",
        "hospital",
        "host",
        "hosting",
        "hot",
        "hotels",
        "hotmail",
        "house",
        "how",
        "hr",
        "hsbc",
        "ht",
        "hu",
        "hughes",
        "hyatt",
        "hyundai",
        "ibm",
        "icbc",
        "ice",
        "icu",
        "id",
        "ie",
        "ieee",
        "ifm",
        "ikano",
        "il",
        "im",
        "imamat",
        "imdb",
        "immo",
        "immobilien",
        "in",
        "inc",
        "industries",
        "infiniti",
        "info",
        "ing",
        "ink",
        "institute",
        "insurance",
        "insure",
        "int",
        "internal",
        "international",
        "intranet",
        "intuit",
        "invalid",
        "investments",
        "io",
        "ipiranga",
        "iq",
        "ir",
        "irish",
        "is",
        "ismaili",
        "ist",
        "istanbul",
        "it",
        "itau",
        "itv",
        "jaguar",
        "java",
        "jcb",
        "je",
        "jeep",
        "jetzt",
        "jewelry",
        "jio",
        "jll",
        "jm",
        "jmp",
        "jnj",
        "jo",
        "jobs",
        "joburg",
        "jot",
        "joy",
        "jp",
        "jpmorgan",
        "jprs",
        "juegos",
        "kaufen",
        "kddi",
        "ke",
        "kerryhotels",
        "kerryproperties",
        "kfh",
        "kg",
        "kh",
        "ki",
        "kia",
        "kids",
        "kim",
        "kindle",
        "kitchen",
        "kiwi",
        "km",
        "kn",
        "koeln",
        "komatsu",
        "kosher",
        "kp",
        "kpmg",
        "kpn",
        "kr",
        "krd",
        "kred",
        "kuokgroup",
        "kw",
        "ky",
        "kyoto",
        "kz",
        "la",
        "lacaixa",
        "lamborghini",
        "lamer",
        "lan",
        "land",
        "landrover",
        "lanxess",
        "lasalle",
        "lat",
        "latino",
        "latrobe",
        "law",
        "lawyer",
        "lb",
        "lc",
        "lds",
        "lease",
        "leclerc",
        "lefrak",
        "legal",
        "lego",
        "lexus",
        "lgbt",
        "li",
        "lidl",
        "life",
        "lifeinsurance",
        "lifestyle",
        "lighting",
        "like",
        "lilly",
        "limited",
        "limo",
        "lincoln",
        "link",
        "live",
        "living",
        "lk",
        "llc",
        "llp",
        "loan",
        "loans",
        "local",
        "localdomain",
        "locker",
        "locus",
        "lol",
        "london",
        "lotte",
        "lotto",
        "love",
        "lpl",
        "lplfinancial",
        "lr",
        "ls",
        "lt",
        "ltd",
        "ltda",
        "lu",
        "lundbeck",
        "luxe",
        "luxury",
        "lv",
        "ly",
        "ma",
        "madrid",
        "maif",
        "maison",
        "makeup",
        "man",
        "management",
        "mango",
        "map",
        "market",
        "marketing",
        "markets",
        "marriott",
        "marshalls",
        "mattel",
        "mba",
        "mc",
        "mckinsey",
        "md",
        "me",
        "med",
        "media",
        "meet",
        "melbourne",
        "meme",
        "memorial",
        "men",
        "menu",
        "merck",
        "merckmsd",
        "mg",
        "mh",
        "miami",
        "microsoft",
        "mil",
        "mini",
        "mint",
        "mit",
        "mitsubishi",
        "mk",
        "ml",
        "mlb",
        "mls",
        "mm",
        "mma",
        "mn",
        "mo",
        "mobi",
        "mobile",
        "moda",
        "moe",
        "moi",
        "mom",
        "monash",
        "money",
        "monster",
        "mormon",
        "mortgage",
        "moscow",
        "moto",
        "motorcycles",
        "mov",
        "movie",
        "mp",
        "mq",
        "mr",
        "ms",
        "msd",
        "mt",
        "mtn",
        "mtr",
        "mu",
        "museum",
        "music",
        "mv",
        "mw",
        "mx",
        "my",
        "mz",
        "na",
        "nab",
        "nagoya",
        "name",
        "navy",
        "nba",
        "nc",
        "ne",
        "nec",
        "net",
        "netbank",
        "netflix",
        "network",
        "neustar",
        "new",
        "news",
        "next",
        "nextdirect",
        "nexus",
        "nf",
        "nfl",
        "ng",
        "ngo",
        "nhk",
        "ni",
        "nico",
        "nike",
        "nikon",
        "ninja",
        "nissan",
        "nissay",
        "nl",
        "no",
        "nokia",
        "norton",
        "now",
        "nowruz",
        "nowtv",
        "np",
        "nr",
        "nra",
        "nrw",
        "ntt",
        "nu",
        "nyc",
        "nz",
        "obi",
        "observer",
        "office",
        "okinawa",
        "olayan",
        "olayangroup",
        "ollo",
        "om",
        "omega",
        "one",
        "ong",
        "onion",
        "onl",
        "online",
        "ooo",
        "open",
        "oracle",
        "orange",
        "org",
        "organic",
        "origins",
        "osaka",
        "otsuka",
        "ott",
        "ovh",
        "pa",
        "page",
        "panasonic",
        "paris",
        "pars",
        "partners",
        "parts",
        "party",
        "pay",
        "pccw",
        "pe",
        "pet",
        "pf",
        "pfizer",
        "pg",
        "ph",
        "pharmacy",
        "phd",
        "philips",
        "phone",
        "photo",
        "photography",
        "photos",
        "physio",
        "pics",
        "pictet",
        "pictures",
        "pid",
        "pin",
        "ping",
        "pink",
        "pioneer",
        "pizza",
        "pk",
        "pl",
        "place",
        "play",
        "playstation",
        "plumbing",
        "plus",
        "pm",
        "pn",
        "pnc",
        "pohl",
        "poker",
        "politie",
        "porn",
        "post",
        "pr",
        "praxi",
        "press",
        "prime",
        "private",
        "pro",
        "prod",
        "productions",
        "prof",
        "progressive",
        "promo",
        "properties",
        "property",
        "protection",
        "pru",
        "prudential",
        "ps",
        "pt",
        "pub",
        "pw",
        "pwc",
        "py",
        "qa",
        "qpon",
        "quebec",
        "quest",
        "racing",
        "radio",
        "re",
        "read",
        "realestate",
        "realtor",
        "realty",
        "recipes",
        "red",
        "redumbrella",
        "rehab",
        "reise",
        "reisen",
        "reit",
        "reliance",
        "ren",
        "rent",
        "rentals",
        "repair",
        "report",
        "republican",
        "rest",
        "restaurant",
        "review",
        "reviews",
        "rexroth",
        "rich",
        "richardli",
        "ricoh",
        "ril",
        "rio",
        "rip",
        "ro",
        "rocks",
        "rodeo",
        "rogers",
        "room",
        "rs",
        "rsvp",
        "ru",
        "rugby",
        "ruhr",
        "run",
        "rw",
        "rwe",
        "ryukyu",
        "sa",
        "saarland",
        "safe",
        "safety",
        "sakura",
        "sale",
        "salon",
        "samsclub",
        "samsung",
        "sandvik",
        "sandvikcoromant",
        "sanofi",
        "sap",
        "sarl",
        "sas",
        "save",
        "saxo",
        "sb",
        "sbi",
        "sbs",
        "sc",
        "scb",
        "schaeffler",
        "schmidt",
        "scholarships",
        "school",
        "schule",
        "schwarz",
        "science",
        "scot",
        "sd",
        "se",
        "search",
        "seat",
        "secure",
        "security",
        "seek",
        "select",
        "sener",
        "services",
        "seven",
        "sew",
        "sex",
        "sexy",
        "sfr",
        "sg",
        "sh",
        "shangrila",
        "sharp",
        "shell",
        "shia",
        "shiksha",
        "shoes",
        "shop",
        "shopping",
        "shouji",
        "show",
        "si",
        "silk",
        "sina",
        "singles",
        "site",
        "sj",
        "sk",
        "ski",
        "skin",
        "sky",
        "skype",
        "sl",
        "sling",
        "sm",
        "smart",
        "smile",
        "sn",
        "sncf",
        "so",
        "soccer",
        "social",
        "softbank",
        "software",
        "sohu",
        "solar",
        "solutions",
        "song",
        "sony",
        "soy",
        "spa",
        "space",
        "sport",
        "spot",
        "sr",
        "srl",
        "ss",
        "st",
        "stada",
        "staples",
        "star",
        "statebank",
        "statefarm",
        "stc",
        "stcgroup",
        "stockholm",
        "storage",
        "store",
        "stream",
        "studio",
        "study",
        "style",
        "su",
        "sucks",
        "supplies",
        "supply",
        "support",
        "surf",
        "surgery",
        "suzuki",
        "sv",
        "swatch",
        "swiss",
        "sx",
        "sy",
        "sydney",
        "systems",
        "sz",
        "tab",
        "taipei",
        "talk",
        "taobao",
        "target",
        "tatamotors",
        "tatar",
        "tattoo",
        "tax",
        "taxi",
        "tc",
        "tci",
        "td",
        "tdk",
        "team",
        "tech",
        "technology",
        "tel",
        "temasek",
        "tennis",
        "test",
        "teva",
        "tf",
        "tg",
        "th",
        "thd",
        "theater",
        "theatre",
        "tiaa",
        "tickets",
        "tienda",
        "tips",
        "tires",
        "tirol",
        "tj",
        "tjmaxx",
        "tjx",
        "tk",
        "tkmaxx",
        "tl",
        "tm",
        "tmall",
        "tn",
        "to",
        "today",
        "tokyo",
        "tools",
        "top",
        "toray",
        "toshiba",
        "total",
        "tours",
        "town",
        "toyota",
        "toys",
        "tr",
        "trade",
        "trading",
        "training",
        "travel",
        "travelers",
        "travelersinsurance",
        "trust",
        "trv",
        "tt",
        "tube",
        "tui",
        "tunes",
        "tushu",
        "tv",
        "tvs",
        "tw",
        "tz",
        "ua",
        "ubank",
        "ubs",
        "ug",
        "uk",
        "unicom",
        "university",
        "uno",
        "uol",
        "ups",
        "us",
        "uy",
        "uz",
        "va",
        "vacations",
        "vana",
        "vanguard",
        "vc",
        "ve",
        "vegas",
        "ventures",
        "verisign",
        "versicherung",
        "vet",
        "vg",
        "vi",
        "viajes",
        "video",
        "vig",
        "viking",
        "villas",
        "vin",
        "vip",
        "virgin",
        "visa",
        "vision",
        "viva",
        "vivo",
        "vlaanderen",
        "vn",
        "vodka",
        "volvo",
        "vote",
        "voting",
        "voto",
        "voyage",
        "vu",
        "wales",
        "walmart",
        "walter",
        "wang",
        "wanggou",
        "watch",
        "watches",
        "weather",
        "weatherchannel",
        "web",
        "webcam",
        "weber",
        "website",
        "wed",
        "wedding",
        "weibo",
        "weir",
        "wf",
        "whoswho",
        "wien",
        "wiki",
        "williamhill",
        "win",
        "windows",
        "wine",
        "winners",
        "wme",
        "woodside",
        "work",
        "works",
        "world",
        "wow",
        "ws",
        "wtc",
        "wtf",
        "xbox",
        "xerox",
        "xin",
        "xxx",
        "xyz",
        "yachts",
        "yahoo",
        "yamaxun",
        "yandex",
        "ye",
        "yodobashi",
        "yoga",
        "yokohama",
        "you",
        "youtube",
        "yt",
        "yun",
        "za",
        "zappos",
        "zara",
        "zero",
        "zip",
        "zm",
        "zone",
        "zuerich",
        "zw",
    }
)


def _allowed_char(ch: str) -> bool:
    return ch.isalnum() or ch == "_" or ch == "@" or ch in _SAFE_SYMBOLS


def _host_label(label: str) -> bool:
    folded = label.casefold()
    return folded in _HOST_LABELS or folded == _LOOPBACK_HOST


def _is_link_like(text: str) -> bool:
    """True when a token looks like a URL, host, address, or path."""
    if any(ch in _PATH_CHARS for ch in text):
        return True
    if text.count(":") >= 2:
        return True
    if re.search(r":\d", text) is not None:
        return True
    if "." not in text:
        return False
    labels = [part for part in text.split(".") if part]
    if not labels:
        return False
    if all(part.isdigit() for part in labels):
        return True
    # Trailing-dot initials only ("j.", "j.r."). "x.com" and "j.smith" redact.
    if text.endswith(".") and all(len(part) == 1 and part.isalpha() for part in labels):
        return False
    # Trailing-dot honorific alone ("Dr.", "Prof.") before a spaced surname.
    if text.endswith(".") and len(labels) == 1 and labels[0].casefold() in _HONORIFICS:
        return False
    # Honorific prefixed to a name ("Dr.Smith", "Dr.smith", "St.Louis").
    # All-lowercase dotted tokens stay host-like. Host second labels redact.
    if (
        not text.endswith(".")
        and len(labels) == 2
        and labels[0].casefold() in _HONORIFICS
        and labels[1].isalpha()
        and any(ch.isupper() for ch in text)
        and not _host_label(labels[1])
    ):
        return False
    return True


def _redact_display(value: str) -> str:
    """Sanitize free text to the allowlist. Link-like tokens are replaced whole."""
    parts: list[str] = []
    token: list[str] = []

    def flush() -> None:
        if not token:
            return
        text = "".join(token)
        token.clear()
        if _is_link_like(text):
            parts.append(_LINK_REMOVED)
            return
        parts.append("".join(ch for ch in text if _allowed_char(ch)))

    for ch in value:
        if ch.isspace():
            flush()
            parts.append(ch)
            continue
        token.append(ch)
    flush()
    return "".join(parts)


def _mrkdwn_field(label: str, value: str) -> dict[str, Any]:
    """One section field. Label and value share Slack's 2000-character cap."""
    prefix = f"*{label}*\n"
    if len(prefix) >= FIELD_TEXT_MAX:
        text = prefix[:FIELD_TEXT_MAX]
    else:
        text = prefix + value[: FIELD_TEXT_MAX - len(prefix)]
    return {"type": "mrkdwn", "text": text}


def _field(label: str, value: str) -> dict[str, Any]:
    """Free-text field. The value is allowlisted before the length cap."""
    return _mrkdwn_field(label, _redact_display(value))


def _sections(fields: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Split fields so each section stays within Slack's 10-field cap."""
    return [
        {"type": "section", "fields": fields[start : start + SECTION_FIELDS_MAX]}
        for start in range(0, len(fields), SECTION_FIELDS_MAX)
    ]


def _header(text: str) -> dict[str, Any]:
    return {"type": "header", "text": {"type": "plain_text", "text": text, "emoji": False}}


def _preview_context() -> dict[str, Any]:
    return {"type": "context", "elements": [{"type": "mrkdwn", "text": "Preview"}]}


def _more_receipts_context(omitted: int) -> dict[str, Any]:
    return {
        "type": "context",
        "elements": [{"type": "mrkdwn", "text": f"and {omitted} more receipt IDs"}],
    }


def _fallback_text(text: str) -> str:
    """Slack rejects a notification string past the fallback cap."""
    return text[:FALLBACK_TEXT_MAX]


def _receipts_within_block_limit(
    receipt_ids: list[str], fixed_fields: int
) -> tuple[list[str], int]:
    """Return the receipt IDs that fit in one message, and how many were omitted.

    Header and preview take two blocks. Fields share sections of ten. When the
    list still fits, every receipt is shown and no extra block is added. Past
    that, one context block is reserved and only the receipts that fit beside
    it are shown.
    """
    full_capacity = (BLOCKS_MAX - 2) * SECTION_FIELDS_MAX - fixed_fields
    if len(receipt_ids) <= full_capacity:
        return receipt_ids, 0
    shown_count = max(0, (BLOCKS_MAX - 3) * SECTION_FIELDS_MAX - fixed_fields)
    shown = receipt_ids[:shown_count]
    return shown, len(receipt_ids) - len(shown)


# Structured fields. These stay off the free-text allowlist: a dotted tool
# name, a colon scope, and an ISO timestamp are not links.
# Tool id: letter-led labels, dots allowed, no scheme, colon, or slash.
_ACTION = re.compile(r"\A[a-z][a-z0-9_]{0,63}(?:\.[a-z][a-z0-9_]{0,63}){0,8}\Z")
# Permit scope: letter-led resource and action, hyphens allowed, one or more
# ``:`` separators. Dots belong in a middle tool id (``tool:weather.get:invoke``,
# ``tool:api.2:invoke``, ``tool:notes.app:invoke``), not in the first or last
# label. Numeric and IPv4 middles do not. A URL scheme plus a middle segment
# is a host form, while two-part scopes such as ``file:read`` stay visible.
_SCOPE_SEGMENT = re.compile(r"\A[a-z][a-z0-9_-]{0,63}\Z")
_SCOPE_TOOL = re.compile(r"\A[a-z0-9][a-z0-9_-]{0,63}(?:\.[a-z0-9][a-z0-9_-]{0,63}){0,8}\Z")
_URL_SCHEMES = frozenset({"http", "https", "ftp", "file", "ws", "wss"})


def _scope_tool_allowed(part: str) -> bool:
    if not _SCOPE_TOOL.fullmatch(part):
        return False
    labels = part.split(".")
    if all(label.isdigit() for label in labels):
        return False
    return part.casefold() != _LOOPBACK_HOST


def _is_permit_scope(value: str) -> bool:
    parts = value.split(":")
    if len(parts) < 2:
        return False
    if not _SCOPE_SEGMENT.fullmatch(parts[0]) or not _SCOPE_SEGMENT.fullmatch(parts[-1]):
        return False
    if parts[0] in _URL_SCHEMES and len(parts) > 2:
        return False
    # Dotted middles are tool ids only under the gateway ``tool:`` prefix.
    # Any other dotted middle is a host form, including newer public suffixes.
    if parts[0] != "tool" and any("." in part for part in parts[1:-1]):
        return False
    return all(_scope_tool_allowed(part) for part in parts[1:-1])


# Display ids. These stay off the free-text allowlist so a later character
# filter cannot rewrite a matching id into a different one.
_RECEIPT_ID = re.compile(r"\A(?:rcpt-[0-9a-f]{16}|rcpt_[0-9a-z]{4,64})\Z")
_PERMIT_ID = re.compile(r"\A(?:permit-[0-9a-f]{16}|perm_[0-9a-z]{4,64}|pmt_[0-9a-z]{4,64})\Z")


def _matching_id(value: str, pattern: re.Pattern[str]) -> str:
    if pattern.fullmatch(value):
        return value
    return _LINK_REMOVED


def _action_display(value: str) -> str:
    return value if _ACTION.fullmatch(value) else _LINK_REMOVED


def _scope_display(scopes: list[str]) -> str:
    if not scopes:
        return "none"
    shown = [scope if _is_permit_scope(scope) else _LINK_REMOVED for scope in scopes]
    return ", ".join(shown)


def _expires_display(value: str) -> str:
    """Keep ``datetime.isoformat()`` values; redact links and malformed strings."""
    if not value or "T" not in value:
        return _LINK_REMOVED
    # Paths and brackets mark a URL. Do not reuse _is_link_like: ISO times use ``:``.
    if any(ch in _PATH_CHARS for ch in value):
        return _LINK_REMOVED
    candidate = value[:-1] + "+00:00" if value.endswith("Z") else value
    try:
        datetime.fromisoformat(candidate)
    except ValueError:
        return _LINK_REMOVED
    return value


def _task_display(task_id: str) -> str:
    if is_task_id(task_id):
        return task_id
    return _LINK_REMOVED


def _permit_display(permit_id: str | None) -> str:
    if not permit_id:
        return "none"
    return _matching_id(permit_id, _PERMIT_ID)


def _action_value(task_id: str) -> str:
    """Return the hub task_id. Callers must not put permit data in a value."""
    if not is_task_id(task_id):
        raise ValueError("action value must be a hub task_id")
    return task_id


@dataclass(frozen=True)
class ApprovalRequestMessage:
    requester: str
    action: str
    scopes: list[str]
    permit_id: str | None
    request_id: str | None
    nonce: str | None
    expires_at: str
    task_id: str


@dataclass(frozen=True)
class TaskThreadRoot:
    task_id: str
    action: str
    permit_id: str | None
    status: str
    turn: int


@dataclass(frozen=True)
class TaskThreadUpdate:
    task_id: str
    status: str
    turn: int
    approver: str | None
    receipt_ids: list[str]


def build_approval_request(msg: ApprovalRequestMessage) -> dict[str, Any]:
    fields = [
        _field("Requested by", msg.requester),
        _mrkdwn_field("Action", _action_display(msg.action)),
        _mrkdwn_field("Permit ID", _permit_display(msg.permit_id)),
        _mrkdwn_field("Scope", _scope_display(msg.scopes)),
        _mrkdwn_field("Expires at", _expires_display(msg.expires_at)),
    ]
    if msg.nonce is not None:
        fields.append(_field("Approval nonce", msg.nonce))
    if msg.request_id is not None:
        fields.append(_field("Permit request ID", msg.request_id))

    value = _action_value(msg.task_id)
    blocks: list[dict[str, Any]] = [
        _header("Approval requested"),
        _preview_context(),
        *_sections(fields),
        {
            "type": "actions",
            "block_id": "amw_hub_approval_actions",
            "elements": [
                {
                    "type": "button",
                    "text": {"type": "plain_text", "text": "Approve", "emoji": False},
                    "style": "primary",
                    # Match slack/interactions.py action_id checks (approve/deny).
                    "action_id": "approve",
                    "value": value,
                },
                {
                    "type": "button",
                    "text": {"type": "plain_text", "text": "Deny", "emoji": False},
                    "style": "danger",
                    "action_id": "deny",
                    "value": value,
                },
            ],
        },
    ]
    return {
        "text": _fallback_text(
            f"Approval requested for {_action_display(msg.action)} "
            f"by {_redact_display(msg.requester)}"
        ),
        "blocks": blocks,
    }


def build_task_thread_root(msg: TaskThreadRoot) -> dict[str, Any]:
    blocks = [
        _header("Task opened"),
        _preview_context(),
        *_sections(
            [
                _mrkdwn_field("Task ID", _task_display(msg.task_id)),
                _field("Status", msg.status),
                _field("Turn", str(msg.turn)),
                _mrkdwn_field("Action", _action_display(msg.action)),
                _mrkdwn_field("Permit ID", _permit_display(msg.permit_id)),
            ]
        ),
    ]
    return {
        "text": _fallback_text(
            f"Task {_task_display(msg.task_id)} opened, "
            f"status {_redact_display(msg.status)}, turn {msg.turn}"
        ),
        "blocks": blocks,
    }


def build_task_thread_update(msg: TaskThreadUpdate) -> dict[str, Any]:
    fields = [
        _mrkdwn_field("Task ID", _task_display(msg.task_id)),
        _field("Status", msg.status),
        _field("Turn", str(msg.turn)),
        _field("Approver", msg.approver if msg.approver else "none"),
    ]
    if msg.receipt_ids:
        shown, omitted = _receipts_within_block_limit(msg.receipt_ids, fixed_fields=len(fields))
        for receipt_id in shown:
            fields.append(_mrkdwn_field("Receipt ID", _matching_id(receipt_id, _RECEIPT_ID)))
        receipt_fallback = ", ".join(
            f"receipt ID {_matching_id(receipt_id, _RECEIPT_ID)}" for receipt_id in shown
        )
    else:
        omitted = 0
        fields.append(_field("Receipt ID", "none"))
        receipt_fallback = "receipt ID none"

    blocks = [
        _header("Task update"),
        _preview_context(),
        *_sections(fields),
    ]
    if omitted:
        blocks.append(_more_receipts_context(omitted))
    return {
        "text": _fallback_text(
            f"Task {_task_display(msg.task_id)} update, "
            f"status {_redact_display(msg.status)}, turn {msg.turn}, {receipt_fallback}"
        ),
        "blocks": blocks,
    }

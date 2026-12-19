"""The allowlist of news outlets the digest is permitted to quote.

Why an allowlist and not a blocklist: there is no finite list of unreliable
sites, so anything that works by exclusion leaks. Nothing reaches the digest
unless its domain appears here, which means a fabricated story on an invented
domain cannot be posted however prominently a search engine ranks it.

Selection is not a matter of taste. Outlets here are ones independent raters
treat as reliable:

* Wire services first. They sell reporting to other newsrooms rather than
  competing for a partisan audience, which is why Reuters and AP sit at the
  top of essentially every reliability ranking and are rated Center by
  AllSides.
* Public broadcasters next -- BBC, DW, France 24, NHK, ABC Australia, CBC,
  NPR -- which score highly on trust in their home markets and are funded
  outside the advertising race.
* Then established national newspapers of record, chosen to span regions
  rather than to repeat the Anglosphere.

``tier`` is used only to break ties when two outlets carry the same story: the
lower tier's link is cited first. It is not a quality gate -- everything in
this file is considered publishable.

Regions are tagged so the collector can check it is not returning an all-US,
all-UK digest, which is the failure mode of pulling from one broadcaster.
"""

from __future__ import annotations

from urllib.parse import urlsplit

# domain -> (display name, region, tier)
TRUSTED_SOURCES: dict[str, tuple[str, str, int]] = {
    # ---- Wire services -------------------------------------------------
    "apnews.com": ("AP", "global", 1),
    "reuters.com": ("Reuters", "global", 1),
    "afp.com": ("AFP", "global", 1),
    "bloomberg.com": ("Bloomberg", "global", 2),

    # ---- Public broadcasters -------------------------------------------
    "bbc.co.uk": ("BBC News", "uk", 1),
    "bbc.com": ("BBC News", "uk", 1),
    "dw.com": ("DW", "europe", 1),
    "france24.com": ("France 24", "europe", 1),
    "rfi.fr": ("RFI", "europe", 2),
    "euronews.com": ("Euronews", "europe", 2),
    "nhk.or.jp": ("NHK World", "asia", 1),
    "www3.nhk.or.jp": ("NHK World", "asia", 1),
    "abc.net.au": ("ABC Australia", "oceania", 1),
    "sbs.com.au": ("SBS News", "oceania", 2),
    "cbc.ca": ("CBC News", "americas", 1),
    "npr.org": ("NPR", "us", 1),
    "pbs.org": ("PBS NewsHour", "us", 1),
    "rte.ie": ("RTÉ", "europe", 2),
    "swissinfo.ch": ("SWI swissinfo", "europe", 2),

    # ---- Global and regional newspapers of record ----------------------
    "aljazeera.com": ("Al Jazeera", "mideast", 1),
    "theguardian.com": ("The Guardian", "uk", 2),
    "independent.co.uk": ("The Independent", "uk", 2),
    "telegraph.co.uk": ("The Telegraph", "uk", 2),
    "thetimes.co.uk": ("The Times", "uk", 2),
    "news.sky.com": ("Sky News", "uk", 2),
    "sky.com": ("Sky News", "uk", 2),
    "ft.com": ("Financial Times", "uk", 2),
    "economist.com": ("The Economist", "uk", 2),

    "cnn.com": ("CNN", "us", 2),
    "nytimes.com": ("The New York Times", "us", 2),
    "washingtonpost.com": ("The Washington Post", "us", 2),
    "wsj.com": ("The Wall Street Journal", "us", 2),
    "latimes.com": ("Los Angeles Times", "us", 2),
    "usatoday.com": ("USA Today", "us", 2),
    "cbsnews.com": ("CBS News", "us", 2),
    "nbcnews.com": ("NBC News", "us", 2),
    "abcnews.go.com": ("ABC News", "us", 2),
    "politico.com": ("Politico", "us", 2),
    "politico.eu": ("Politico Europe", "europe", 2),
    "axios.com": ("Axios", "us", 2),
    "thehill.com": ("The Hill", "us", 2),
    "time.com": ("TIME", "us", 2),
    "csmonitor.com": ("Christian Science Monitor", "us", 2),
    "propublica.org": ("ProPublica", "us", 1),

    # ---- Europe --------------------------------------------------------
    "lemonde.fr": ("Le Monde", "europe", 2),
    "spiegel.de": ("Der Spiegel", "europe", 2),
    "zeit.de": ("Die Zeit", "europe", 2),
    "faz.net": ("FAZ", "europe", 2),
    "elpais.com": ("El País", "europe", 2),
    "corriere.it": ("Corriere della Sera", "europe", 2),
    "repubblica.it": ("la Repubblica", "europe", 2),
    "nrc.nl": ("NRC", "europe", 2),
    "irishtimes.com": ("The Irish Times", "europe", 2),

    # ---- Asia ----------------------------------------------------------
    "thehindu.com": ("The Hindu", "india", 1),
    "indianexpress.com": ("The Indian Express", "india", 2),
    "hindustantimes.com": ("Hindustan Times", "india", 2),
    "ndtv.com": ("NDTV", "india", 2),
    "timesofindia.indiatimes.com": ("The Times of India", "india", 3),
    "indiatimes.com": ("The Times of India", "india", 3),
    "scroll.in": ("Scroll.in", "india", 2),
    "thewire.in": ("The Wire", "india", 2),
    "scmp.com": ("South China Morning Post", "asia", 2),
    "straitstimes.com": ("The Straits Times", "asia", 2),
    "channelnewsasia.com": ("CNA", "asia", 2),
    "japantimes.co.jp": ("The Japan Times", "asia", 2),
    "koreaherald.com": ("The Korea Herald", "asia", 2),
    "dawn.com": ("Dawn", "asia", 2),
    "thedailystar.net": ("The Daily Star", "asia", 2),

    # ---- Middle East ---------------------------------------------------
    "haaretz.com": ("Haaretz", "mideast", 2),
    "timesofisrael.com": ("The Times of Israel", "mideast", 2),
    "jpost.com": ("The Jerusalem Post", "mideast", 2),
    "thenationalnews.com": ("The National", "mideast", 2),

    # ---- Africa --------------------------------------------------------
    "africanews.com": ("Africanews", "africa", 2),
    "news24.com": ("News24", "africa", 2),
    "mg.co.za": ("Mail & Guardian", "africa", 2),
    "nation.africa": ("Daily Nation", "africa", 2),
    "premiumtimesng.com": ("Premium Times", "africa", 2),
    "theeastafrican.co.ke": ("The East African", "africa", 2),

    # ---- Americas beyond the US ----------------------------------------
    "batimes.com.ar": ("Buenos Aires Times", "americas", 2),
    "riotimesonline.com": ("The Rio Times", "americas", 3),
    "mexiconewsdaily.com": ("Mexico News Daily", "americas", 3),

    # ---- Science, health and technology --------------------------------
    "nature.com": ("Nature", "global", 1),
    "science.org": ("Science", "global", 1),
    "newscientist.com": ("New Scientist", "global", 2),
    "scientificamerican.com": ("Scientific American", "global", 2),
    "technologyreview.com": ("MIT Technology Review", "global", 2),
    "arstechnica.com": ("Ars Technica", "global", 2),
    "theverge.com": ("The Verge", "global", 2),
    "wired.com": ("WIRED", "global", 2),
    "statnews.com": ("STAT", "global", 2),
    "bmj.com": ("The BMJ", "global", 1),
    "thelancet.com": ("The Lancet", "global", 1),
    "nasa.gov": ("NASA", "global", 1),
    "esa.int": ("ESA", "global", 1),
    "who.int": ("WHO", "global", 1),
    "un.org": ("United Nations", "global", 1),

    # ---- Business ------------------------------------------------------
    "cnbc.com": ("CNBC", "us", 2),
    "marketwatch.com": ("MarketWatch", "us", 3),

    # ---- Sport ---------------------------------------------------------
    "espn.com": ("ESPN", "us", 2),
    "skysports.com": ("Sky Sports", "uk", 2),
    "olympics.com": ("Olympics", "global", 2),
}

# Aggregators are never cited as the source: a Google News link is a redirect,
# not a publisher, so a story is only kept once its real publisher is known.
AGGREGATOR_HOSTS = frozenset({
    "news.google.com", "news.yahoo.com", "flipboard.com", "msn.com",
    "finance.yahoo.com", "yahoo.com", "apple.news", "inkl.com",
})


def domain_of(url: str) -> str:
    """Registrable-ish host for a URL, with any leading www stripped."""
    try:
        host = urlsplit(url).netloc.casefold()
    except ValueError:
        return ""
    if host.startswith("www."):
        host = host[4:]
    return host.split(":")[0]


def _lookup(host: str) -> tuple[str, str, int] | None:
    """Match a host, allowing subdomains of a trusted domain."""
    if host in TRUSTED_SOURCES:
        return TRUSTED_SOURCES[host]
    # edition.cnn.com -> cnn.com, www3.nhk.or.jp handled explicitly above.
    parts = host.split(".")
    for cut in range(1, len(parts) - 1):
        candidate = ".".join(parts[cut:])
        if candidate in TRUSTED_SOURCES:
            return TRUSTED_SOURCES[candidate]
    return None


def is_trusted(url: str) -> bool:
    """Whether a URL may appear in the digest at all."""
    return _lookup(domain_of(url)) is not None


def is_aggregator(url: str) -> bool:
    host = domain_of(url)
    return host in AGGREGATOR_HOSTS


def source_name(url: str, fallback: str = "") -> str:
    """Publisher name for display, preferring our own spelling."""
    found = _lookup(domain_of(url))
    return found[0] if found else (fallback or domain_of(url))


def source_region(url: str) -> str:
    found = _lookup(domain_of(url))
    return found[1] if found else "unknown"


def source_tier(url: str) -> int:
    """Lower is more authoritative. Used only to order citations."""
    found = _lookup(domain_of(url))
    return found[2] if found else 9


def region_counts(urls: list[str]) -> dict[str, int]:
    """How many stories come from each region.

    Used to check a digest is not accidentally all-UK, which is what pulling
    from a single national broadcaster produces.
    """
    counts: dict[str, int] = {}
    for url in urls:
        region = source_region(url)
        counts[region] = counts.get(region, 0) + 1
    return counts


TRUSTED_DOMAIN_COUNT = len(set(TRUSTED_SOURCES))
TRUSTED_REGIONS = sorted({region for _n, region, _t in TRUSTED_SOURCES.values()})

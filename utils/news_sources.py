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

import re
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
    "rnz.co.nz": ("RNZ", "oceania", 1),
    "rferl.org": ("Radio Free Europe", "europe", 2),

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
    "abcnews.com": ("ABC News", "us", 2),
    "politico.com": ("Politico", "us", 2),
    "politico.eu": ("Politico Europe", "europe", 2),
    "axios.com": ("Axios", "us", 2),
    "thehill.com": ("The Hill", "us", 2),
    "time.com": ("TIME", "us", 2),
    "csmonitor.com": ("Christian Science Monitor", "us", 2),
    "propublica.org": ("ProPublica", "us", 1),
    "vox.com": ("Vox", "us", 2),
    "foreignpolicy.com": ("Foreign Policy", "global", 2),
    "theconversation.com": ("The Conversation", "global", 2),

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
    "kyivindependent.com": ("The Kyiv Independent", "europe", 2),
    "themoscowtimes.com": ("The Moscow Times", "europe", 2),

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
    "kyodonews.net": ("Kyodo News", "asia", 1),
    "yna.co.kr": ("Yonhap", "asia", 1),
    "nikkei.com": ("Nikkei Asia", "asia", 2),
    "bangkokpost.com": ("Bangkok Post", "asia", 2),
    "rappler.com": ("Rappler", "asia", 2),
    "taipeitimes.com": ("Taipei Times", "asia", 2),
    "thediplomat.com": ("The Diplomat", "asia", 2),

    # ---- Middle East ---------------------------------------------------
    "haaretz.com": ("Haaretz", "mideast", 2),
    "timesofisrael.com": ("The Times of Israel", "mideast", 2),
    "jpost.com": ("The Jerusalem Post", "mideast", 2),
    "thenationalnews.com": ("The National", "mideast", 2),
    "arabnews.com": ("Arab News", "mideast", 2),
    "middleeasteye.net": ("Middle East Eye", "mideast", 2),

    # ---- Africa --------------------------------------------------------
    "africanews.com": ("Africanews", "africa", 2),
    "news24.com": ("News24", "africa", 2),
    "mg.co.za": ("Mail & Guardian", "africa", 2),
    "nation.africa": ("Daily Nation", "africa", 2),
    "premiumtimesng.com": ("Premium Times", "africa", 2),
    "theeastafrican.co.ke": ("The East African", "africa", 2),
    "dailymaverick.co.za": ("Daily Maverick", "africa", 2),

    # ---- Americas beyond the US ----------------------------------------
    "batimes.com.ar": ("Buenos Aires Times", "americas", 2),
    "riotimesonline.com": ("The Rio Times", "americas", 3),
    "mexiconewsdaily.com": ("Mexico News Daily", "americas", 3),
    "mercopress.com": ("MercoPress", "americas", 3),
    "globalnews.ca": ("Global News", "americas", 2),
    "theglobeandmail.com": ("The Globe and Mail", "americas", 2),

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
    "sciencenews.org": ("Science News", "global", 2),
    "livescience.com": ("Live Science", "global", 2),
    "space.com": ("Space.com", "global", 2),
    "quantamagazine.org": ("Quanta Magazine", "global", 2),
    "phys.org": ("Phys.org", "global", 3),
    "medicalxpress.com": ("Medical Xpress", "global", 3),
    "kffhealthnews.org": ("KFF Health News", "us", 2),
    "techcrunch.com": ("TechCrunch", "global", 2),
    "engadget.com": ("Engadget", "global", 3),
    "venturebeat.com": ("VentureBeat", "global", 3),
    "the-decoder.com": ("The Decoder", "global", 2),

    # ---- Environment ---------------------------------------------------
    "insideclimatenews.org": ("Inside Climate News", "us", 2),
    "carbonbrief.org": ("Carbon Brief", "global", 2),
    "climatechangenews.com": ("Climate Home News", "global", 2),
    "grist.org": ("Grist", "us", 2),
    "mongabay.com": ("Mongabay", "global", 2),
    "downtoearth.org.in": ("Down To Earth", "india", 2),

    # ---- Law -----------------------------------------------------------
    "jurist.org": ("JURIST", "global", 2),
    "scotusblog.com": ("SCOTUSblog", "us", 2),
    "courthousenews.com": ("Courthouse News", "us", 2),
    "themarshallproject.org": ("The Marshall Project", "us", 2),

    # ---- Belief, ideas and history -------------------------------------
    "religionnews.com": ("Religion News Service", "global", 1),
    "vaticannews.va": ("Vatican News", "global", 2),
    "cruxnow.com": ("Crux", "global", 2),
    "jta.org": ("JTA", "global", 2),
    "aeon.co": ("Aeon", "global", 2),
    "dailynous.com": ("Daily Nous", "global", 3),
    "undark.org": ("Undark", "global", 2),
    "smithsonianmag.com": ("Smithsonian Magazine", "global", 2),
    "heritagedaily.com": ("HeritageDaily", "global", 2),
    "historytoday.com": ("History Today", "uk", 2),

    # ---- Education -----------------------------------------------------
    "hechingerreport.org": ("The Hechinger Report", "us", 2),
    "insidehighered.com": ("Inside Higher Ed", "us", 2),
    "chalkbeat.org": ("Chalkbeat", "us", 2),

    # ---- Business ------------------------------------------------------
    "cnbc.com": ("CNBC", "us", 2),
    "marketwatch.com": ("MarketWatch", "us", 3),
    "fortune.com": ("Fortune", "us", 2),
    "marketplace.org": ("Marketplace", "us", 2),

    # ---- Sport ---------------------------------------------------------
    "espn.com": ("ESPN", "us", 2),
    "skysports.com": ("Sky Sports", "uk", 2),
    "olympics.com": ("Olympics", "global", 2),
    "espncricinfo.com": ("ESPNcricinfo", "global", 2),
    "cbssports.com": ("CBS Sports", "us", 3),

    # ---- Entertainment -------------------------------------------------
    "variety.com": ("Variety", "us", 2),
    "hollywoodreporter.com": ("The Hollywood Reporter", "us", 2),
    "deadline.com": ("Deadline", "us", 2),
    "rollingstone.com": ("Rolling Stone", "us", 2),
    "billboard.com": ("Billboard", "us", 2),
    "nme.com": ("NME", "uk", 3),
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


# Readers who follow a link to these mostly meet a payment page, so another
# outlet is quoted whenever one has the same news.
PAYWALLED = frozenset({
    "nytimes.com", "washingtonpost.com", "wsj.com", "ft.com", "bloomberg.com",
    "economist.com", "telegraph.co.uk", "thetimes.co.uk", "haaretz.com",
    "nikkei.com", "theglobeandmail.com", "irishtimes.com", "newscientist.com",
    "foreignpolicy.com", "thelancet.com",
})


def is_paywalled(url: str) -> bool:
    host = domain_of(url)
    return any(host == domain or host.endswith("." + domain) for domain in PAYWALLED)


_OUTLET_ENDING = re.compile(r"\s+(news|online|digital|website|international)$")


def outlet_key(name: str) -> str:
    """One spelling for an outlet, so "BBC" and "BBC News" count once."""
    key = re.sub(r"\s+", " ", name.casefold()).strip()
    key = key.removeprefix("the ").removeprefix("www.")
    key = re.sub(r"\.(com|org|net|co\.uk|co|in|au|ca)$", "", key)
    key = _OUTLET_ENDING.sub("", key)
    return _OUTLET_ALIASES.get(key, key)


_OUTLET_ALIASES = {
    "associated press": "ap", "ap": "ap", "wsj": "wall street journal", "nbc": "nbc", "cna": "cna",
    "channel newsasia": "cna", "channelnewsasia": "cna", "pbs newshour": "pbs", "al jazeera english": "al jazeera",
    "deutsche welle": "dw", "nyt": "new york times", "bbc sport": "bbc", "abc news (australia)": "abc australia",
}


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


# Where the digest reads the news: every outlet's own feed, which gives a real
# summary and a link that leads straight to the article. The heading is the
# topic a feed is about, as a hint; "" is for front pages. Google News is only
# asked how many outlets carry a story, because its links no longer lead to
# the article.
#
# A feed that stops working is skipped. /news sources lists the ones that do
# not answer.
FEEDS: dict[str, tuple[str, ...]] = {
    "": (
        "https://feeds.bbci.co.uk/news/rss.xml",
        "https://www.cnn.com/sitemap/news.xml",
        "https://www.aljazeera.com/xml/rss/all.xml",
        "https://feeds.npr.org/1001/rss.xml",
        "https://rss.dw.com/rdf/rss-en-all",
        "https://www.france24.com/en/rss",
        "https://www.euronews.com/rss?level=vertical&name=news",
        "https://feeds.skynews.com/feeds/rss/home.xml",
        "https://www.independent.co.uk/rss",
        "https://www.cbsnews.com/latest/rss/main",
        "https://feeds.nbcnews.com/nbcnews/public/news",
        "https://feeds.abcnews.com/abcnews/topstories",
        "https://www.pbs.org/newshour/feeds/rss/headlines",
        "https://rss.nytimes.com/services/xml/rss/nyt/HomePage.xml",
        "https://rss.csmonitor.com/feeds/all",
        "https://api.axios.com/feed/",
        "https://time.com/world/feed",
        "https://www.lemonde.fr/en/rss/une.xml",
        "https://www.spiegel.de/international/index.rss",
        "https://feeds.elpais.com/mrss-s/pages/ep/site/english.elpais.com/portada",
        "https://www.rte.ie/feeds/rss/?index=/news/",
        "https://kyivindependent.com/news-archive/rss/",
        "https://www.themoscowtimes.com/rss/news",
        "https://www.abc.net.au/news/feed/2942460/rss.xml",
        "https://www.rnz.co.nz/rss/national.xml",
        "https://globalnews.ca/feed/",
        "https://www.cbc.ca/webfeed/rss/rss-canada",
        "https://en.mercopress.com/rss/",
        "https://mexiconewsdaily.com/feed/",
        "https://riotimesonline.com/feed/",
        "https://www.thehindu.com/feeder/default.rss",
        "https://indianexpress.com/feed/",
        "https://www.hindustantimes.com/feeds/rss/india-news/rssfeed.xml",
        "https://feeds.feedburner.com/ndtvnews-top-stories",
        "https://timesofindia.indiatimes.com/rssfeeds/-2128936835.cms",
        "https://scroll.in/feeds/latest.rss",
        "https://www.dawn.com/feeds/home",
        "https://www.thedailystar.net/rss.xml",
        "https://www.scmp.com/rss/91/feed",
        "https://www.straitstimes.com/news/asia/rss.xml",
        "https://www.channelnewsasia.com/api/v1/rss-outbound-feed?_format=xml",
        "https://www.japantimes.co.jp/feed/",
        "https://english.kyodonews.net/rss/kyodonews-fzone.xml",
        "https://www.koreaherald.com/rss/newsAll",
        "https://en.yna.co.kr/RSS/news.xml",
        "https://www.bangkokpost.com/rss/data/topstories.xml",
        "https://www.rappler.com/feed/",
        "https://www.taipeitimes.com/xml/index.rss",
        "https://www.thenationalnews.com/arc/outboundfeeds/rss/?outputType=xml",
        "https://www.arabnews.com/rss.xml",
        "https://www.timesofisrael.com/feed/",
        "https://www.jpost.com/rss/rssfeedsheadlines.aspx",
        "https://www.middleeasteye.net/rss",
        "https://www.africanews.com/feed/rss",
        "https://mg.co.za/feed",
        "https://www.dailymaverick.co.za/dmrss/",
        "https://nation.africa/kenya/rss.xml",
        "https://www.premiumtimesng.com/feed",
    ),
    "politics": (
        "https://feeds.bbci.co.uk/news/politics/rss.xml",
        "https://www.theguardian.com/politics/rss",
        "https://www.theguardian.com/us-news/us-politics/rss",
        "https://feeds.npr.org/1014/rss.xml",
        "https://www.cbsnews.com/latest/rss/politics",
        "https://abcnews.go.com/abcnews/politicsheadlines",
        "https://www.pbs.org/newshour/feeds/rss/politics",
        "https://rss.nytimes.com/services/xml/rss/nyt/Politics.xml",
        "https://rss.politico.com/politics-news.xml",
        "https://www.politico.eu/feed/",
        "https://thehill.com/homenews/feed/",
        "https://api.axios.com/feed/politics",
        "https://www.latimes.com/politics/rss2.0.xml",
        "https://indianexpress.com/section/political-pulse/feed/",
        "https://www.rnz.co.nz/rss/political.xml",
    ),
    "law": (
        "https://www.theguardian.com/law/rss",
        "https://feeds.npr.org/1070/rss.xml",
        "https://www.jurist.org/news/feed",
        "https://www.scotusblog.com/feed",
        "https://www.courthousenews.com/feed/",
        "https://www.themarshallproject.org/rss/recent",
        "https://www.propublica.org/feeds/propublica/main",
    ),
    "economics": (
        "https://feeds.bbci.co.uk/news/business/rss.xml",
        "https://www.theguardian.com/uk/business/rss",
        "https://feeds.npr.org/1006/rss.xml",
        "https://feeds.npr.org/1017/rss.xml",
        "https://www.cnbc.com/id/100003114/device/rss/rss.html",
        "https://www.cnbc.com/id/20910258/device/rss/rss.html",
        "https://www.cbsnews.com/latest/rss/moneywatch",
        "https://rss.dw.com/rdf/rss-en-bus",
        "https://www.pbs.org/newshour/feeds/rss/economy",
        "https://feeds.content.dowjones.io/public/rss/mw_topstories",
        "https://feeds.bloomberg.com/economics/news.rss",
        "https://www.ft.com/global-economy?format=rss",
        "https://www.economist.com/finance-and-economics/rss.xml",
        "https://www.thehindu.com/business/feeder/default.rss",
        "https://indianexpress.com/section/business/feed/",
        "https://www.scmp.com/rss/92/feed",
        "https://fortune.com/feed",
        "https://www.marketplace.org/economy/feed/",
    ),
    "philosophy": (
        "https://theconversation.com/us/ethics/articles.atom",
        "https://aeon.co/feed.rss",
        "https://dailynous.com/feed/",
        "https://www.theguardian.com/world/philosophy/rss",
        "https://undark.org/feed/",
        "https://www.vox.com/rss/future-perfect/index.xml",
    ),
    "religion": (
        "https://religionnews.com/feed/",
        "https://www.vaticannews.va/en.rss.xml",
        "https://cruxnow.com/feed/",
        "https://www.theguardian.com/world/religion/rss",
        "https://feeds.npr.org/1016/rss.xml",
        "https://www.jta.org/feed",
        "https://www.thehindu.com/society/faith/feeder/default.rss",
    ),
    "science": (
        "https://feeds.bbci.co.uk/news/science_and_environment/rss.xml",
        "https://feeds.bbci.co.uk/news/technology/rss.xml",
        "https://www.theguardian.com/science/rss",
        "https://www.theguardian.com/uk/technology/rss",
        "https://feeds.npr.org/1007/rss.xml",
        "https://feeds.npr.org/1019/rss.xml",
        "https://rss.dw.com/xml/rss_en_science",
        "https://www.pbs.org/newshour/feeds/rss/science",
        "https://www.nature.com/nature.rss",
        "https://www.science.org/rss/news_current.xml",
        "https://www.scientificamerican.com/platform/syndication/rss/",
        "https://www.sciencenews.org/feed",
        "https://www.livescience.com/feeds.xml",
        "https://www.space.com/feeds/all",
        "https://www.nasa.gov/feed/",
        "https://www.quantamagazine.org/feed/",
        "https://phys.org/rss-feed/breaking/",
        "https://feeds.arstechnica.com/arstechnica/technology-lab",
        "https://www.theverge.com/rss/index.xml",
        "https://www.wired.com/feed/rss",
        "https://techcrunch.com/feed/",
        "https://www.engadget.com/rss.xml",
        "https://www.technologyreview.com/feed/",
        "https://www.thehindu.com/sci-tech/science/feeder/default.rss",
    ),
    "ai": (
        "https://www.theverge.com/rss/ai-artificial-intelligence/index.xml",
        "https://www.technologyreview.com/topic/artificial-intelligence/feed",
        "https://techcrunch.com/category/artificial-intelligence/feed/",
        "https://www.theguardian.com/technology/artificialintelligenceai/rss",
        "https://www.wired.com/feed/tag/ai/latest/rss",
        "https://the-decoder.com/feed/",
        "https://venturebeat.com/category/ai/feed/",
    ),
    "environment": (
        "https://www.theguardian.com/environment/climate-crisis/rss",
        "https://www.theguardian.com/uk/environment/rss",
        "https://feeds.bbci.co.uk/news/topics/cmj34zmwm1zt/rss.xml",
        "https://feeds.npr.org/1025/rss.xml",
        "https://feeds.npr.org/1167/rss.xml",
        "https://rss.dw.com/xml/rss_en_environment",
        "https://www.independent.co.uk/climate-change/rss",
        "https://www.cbsnews.com/latest/rss/climate",
        "https://rss.nytimes.com/services/xml/rss/nyt/Climate.xml",
        "https://insideclimatenews.org/feed/",
        "https://www.carbonbrief.org/feed/",
        "https://www.climatechangenews.com/feed/",
        "https://grist.org/feed/",
        "https://news.mongabay.com/feed/",
        "https://www.downtoearth.org.in/feed",
    ),
    "health": (
        "https://feeds.bbci.co.uk/news/health/rss.xml",
        "https://www.theguardian.com/society/health/rss",
        "https://feeds.npr.org/1128/rss.xml",
        "https://www.cbsnews.com/latest/rss/health",
        "https://www.statnews.com/feed/",
        "https://kffhealthnews.org/feed/",
        "https://www.who.int/rss-feeds/news-english.xml",
        "https://medicalxpress.com/rss-feed/",
        "https://feeds.elpais.com/mrss-s/list/ep/site/english.elpais.com/section/health",
        "https://www.thehindu.com/sci-tech/health/feeder/default.rss",
    ),
    "history": (
        "https://www.smithsonianmag.com/rss/tag/history/",
        "https://www.smithsonianmag.com/rss/tag/artifacts/",
        "https://phys.org/rss-feed/science-news/archaeology-fossils/",
        "https://www.heritagedaily.com/category/archaeology-news/feed",
        "https://www.livescience.com/feeds/tag/archaeology",
        "https://www.theguardian.com/science/archaeology/rss",
        "https://www.historytoday.com/feed/rss.xml",
    ),
    "education": (
        "https://feeds.bbci.co.uk/news/education/rss.xml",
        "https://www.theguardian.com/education/rss",
        "https://feeds.npr.org/1013/rss.xml",
        "https://www.pbs.org/newshour/feeds/rss/education",
        "https://hechingerreport.org/feed",
        "https://www.insidehighered.com/rss.xml",
        "https://www.chalkbeat.org/arc/outboundfeeds/rss/",
        "https://indianexpress.com/section/education/feed/",
        "https://www.thehindu.com/education/feeder/default.rss",
    ),
    "international": (
        "https://feeds.bbci.co.uk/news/world/rss.xml",
        "https://www.theguardian.com/world/rss",
        "https://feeds.npr.org/1004/rss.xml",
        "https://www.cbsnews.com/latest/rss/world",
        "https://abcnews.go.com/abcnews/internationalheadlines",
        "https://www.pbs.org/newshour/feeds/rss/world",
        "https://rss.nytimes.com/services/xml/rss/nyt/World.xml",
        "https://feeds.washingtonpost.com/rss/world",
        "https://www.ft.com/world?format=rss",
        "https://www.economist.com/international/rss.xml",
        "https://news.un.org/feed/subscribe/en/news/all/rss.xml",
        "https://foreignpolicy.com/feed/",
        "https://thediplomat.com/feed/",
        "https://www.rfi.fr/en/international/rss",
        "https://www.rferl.org/api/zbqiml-vomx-tpeqkmy",
        "https://www.thehindu.com/news/international/feeder/default.rss",
        "https://www.straitstimes.com/news/world/rss.xml",
    ),
    "society": (
        "https://feeds.bbci.co.uk/news/uk/rss.xml",
        "https://www.theguardian.com/society/rss",
        "https://www.theguardian.com/uk-news/rss",
        "https://www.theguardian.com/us-news/rss",
        "https://www.theguardian.com/australia-news/rss",
        "https://feeds.npr.org/1003/rss.xml",
        "https://abcnews.go.com/abcnews/usheadlines",
        "https://www.sbs.com.au/news/topic/australia/feed",
        "https://www.thehindu.com/news/national/feeder/default.rss",
    ),
    "sports": (
        "https://feeds.bbci.co.uk/sport/rss.xml",
        "https://www.espn.com/espn/rss/news",
        "https://www.skysports.com/rss/12040",
        "https://www.theguardian.com/uk/sport/rss",
        "https://www.theguardian.com/football/rss",
        "https://www.independent.co.uk/sport/rss",
        "https://rss.dw.com/rdf/rss-en-sports",
        "https://www.cbssports.com/rss/headlines/",
        "https://www.espncricinfo.com/rss/content/story/feeds/0.xml",
        "https://www.thehindu.com/sport/feeder/default.rss",
    ),
    "entertainment": (
        "https://feeds.bbci.co.uk/news/entertainment_and_arts/rss.xml",
        "https://www.theguardian.com/uk/film/rss",
        "https://www.theguardian.com/music/rss",
        "https://feeds.npr.org/1008/rss.xml",
        "https://variety.com/feed/",
        "https://www.hollywoodreporter.com/feed/",
        "https://deadline.com/feed/",
        "https://www.rollingstone.com/music/feed/",
        "https://www.billboard.com/c/music/music-news/feed/",
        "https://www.nme.com/feed",
        "https://www.latimes.com/entertainment-arts/rss2.0.xml",
        "https://indianexpress.com/section/entertainment/feed/",
    ),
}

# Feeds that live on somebody else's address.
_FEED_HOSTS = {
    "feeds.bbci.co.uk": "BBC News",
    "feeds.skynews.com": "Sky News",
    "feeds.feedburner.com/ndtvnews-top-stories": "NDTV",
    "feeds.content.dowjones.io": "MarketWatch",
}


def feed_outlet(url: str) -> str:
    """Whose feed it is."""
    address = url.split("://", 1)[-1]
    return next((name for start, name in _FEED_HOSTS.items() if address.startswith(start)), "") or source_name(url)


FEED_OUTLETS = sorted({feed_outlet(url) for urls in FEEDS.values() for url in urls})
KNOWN_OUTLETS = frozenset(outlet_key(name) for name, _region, _tier in TRUSTED_SOURCES.values())

TRUSTED_DOMAIN_COUNT = len(set(TRUSTED_SOURCES))
TRUSTED_REGIONS = sorted({region for _n, region, _t in TRUSTED_SOURCES.values()})

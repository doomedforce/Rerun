#!/usr/bin/env python3
"""Small, respectful official-source adapters for Rerun's Los Angeles feed.

The adapters intentionally use only the Python standard library.  They fetch
public event pages, cache responses, normalize showtimes into a common shape,
and retain the source URL on every screening so a user can verify the listing.
"""

from __future__ import annotations

import hashlib
import gzip
from html import unescape
import functools
import json
import os
import re
import threading
import time
import unicodedata
from datetime import datetime, timedelta, timezone, tzinfo
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from pathlib import Path
from typing import Iterable
from urllib.parse import urlencode, urljoin, urlsplit, urlunsplit
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from concurrent.futures import ThreadPoolExecutor, as_completed


ROOT = Path(__file__).resolve().parent
DATA_DIR = Path(os.environ.get("RERUN_DATA_DIR") or ROOT / "data").expanduser().resolve()
CACHE_DIR = DATA_DIR / "cache"


class PacificTimeZone(tzinfo):
    """Dependency-free fallback for Windows Python installs without tzdata.

    ``zoneinfo.ZoneInfo`` reads the IANA timezone database.  Some Windows
    Python distributions do not ship that database (or the optional ``tzdata``
    package), which used to make the server fail during import.  Rerun only
    needs the current US Pacific rules, so this small fallback covers the
    modern US daylight-saving transitions: the second Sunday in March through
    the first Sunday in November.
    """

    @staticmethod
    def _transition(year: int, month: int, weekday: int, occurrence: int) -> datetime:
        first = datetime(year, month, 1)
        days_to_weekday = (weekday - first.weekday()) % 7
        return first + timedelta(days=days_to_weekday + (occurrence - 1) * 7)

    @classmethod
    def _dst_bounds_local(cls, year: int) -> tuple[datetime, datetime]:
        # US rules since 2007: 02:00 local time on the second Sunday in March
        # until 02:00 local time on the first Sunday in November.
        start = cls._transition(year, 3, 6, 2).replace(hour=2)
        end = cls._transition(year, 11, 6, 1).replace(hour=2)
        return start, end

    @classmethod
    def _is_dst_local(cls, value: datetime | None) -> bool:
        if value is None:
            return False
        naive = value.replace(tzinfo=None)
        start, end = cls._dst_bounds_local(naive.year)
        # ``fold`` disambiguates the repeated 01:00 hour when daylight time
        # ends (and mirrors ZoneInfo's handling of the spring-forward gap).
        if end - timedelta(hours=1) <= naive < end:
            return value.fold == 0
        if start <= naive < start + timedelta(hours=1):
            return value.fold == 1
        return start <= naive < end

    def utcoffset(self, dt: datetime | None) -> timedelta:
        return timedelta(hours=-7 if self._is_dst_local(dt) else -8)

    def dst(self, dt: datetime | None) -> timedelta:
        return timedelta(hours=1) if self._is_dst_local(dt) else timedelta(0)

    def tzname(self, dt: datetime | None) -> str:
        return "PDT" if self._is_dst_local(dt) else "PST"

    def fromutc(self, dt: datetime) -> datetime:
        if dt.tzinfo is not self:
            raise ValueError("fromutc: dt.tzinfo is not self")

        naive_utc = dt.replace(tzinfo=None)
        start_local, end_local = self._dst_bounds_local(naive_utc.year)
        # The spring transition occurs while standard time is in effect; the
        # fall transition occurs while daylight time is in effect.
        start_utc = start_local + timedelta(hours=8)
        end_utc = end_local + timedelta(hours=7)
        offset = timedelta(hours=-7) if start_utc <= naive_utc < end_utc else timedelta(hours=-8)
        local_naive = naive_utc + offset
        repeated_hour = offset == timedelta(hours=-8) and end_local - timedelta(hours=1) <= local_naive < end_local
        return local_naive.replace(tzinfo=self, fold=1 if repeated_hour else 0)


try:
    LA_TZ = ZoneInfo("America/Los_Angeles")
except ZoneInfoNotFoundError:
    # Keep the app runnable on a fresh Windows Python installation.  A real
    # ZoneInfo instance is still preferred whenever the system has tzdata.
    LA_TZ = PacificTimeZone()
USER_AGENT = os.environ.get(
    "RERUN_USER_AGENT",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
)
DEFAULT_CACHE_TTL = int(os.environ.get("RERUN_CACHE_TTL_SECONDS", "1800"))
DEFAULT_TIMEOUT = float(os.environ.get("RERUN_HTTP_TIMEOUT", "4"))
VEEZI_TIMEOUT = float(os.environ.get("RERUN_VEEZI_TIMEOUT", "30"))
SLOW_SOURCE_TIMEOUT = float(os.environ.get("RERUN_SLOW_SOURCE_HTTP_TIMEOUT", "12"))
SLOW_SOURCE_HOSTS = frozenset({
    "academymuseum.org",
    "www.academymuseum.org",
    "v2.academymuseum.org",
    "cinema.ucla.edu",
    "www.cinema.ucla.edu",
})
DEFAULT_MAX_AC_EVENTS = int(os.environ.get("RERUN_MAX_AC_EVENTS", "500"))
DEFAULT_MAX_DETAIL_EVENTS = int(os.environ.get("RERUN_MAX_DETAIL_EVENTS", "60"))
DEFAULT_REQUEST_GAP = float(os.environ.get("RERUN_REQUEST_GAP_SECONDS", "0.08"))
DEFAULT_HTTP_RETRIES = int(os.environ.get("RERUN_HTTP_RETRIES", "1"))
DEFAULT_RETRY_MAX_SECONDS = float(os.environ.get("RERUN_RETRY_MAX_SECONDS", "4"))
TMDB_SEARCH_MOVIE_URL = "https://api.themoviedb.org/3/search/movie"
TMDB_WEB_MOVIE_URL = "https://www.themoviedb.org/movie"
TMDB_IMAGE_BASE_URL = os.environ.get("RERUN_TMDB_IMAGE_BASE_URL", "https://image.tmdb.org/t/p/w500").rstrip("/")
TMDB_CACHE_TTL = max(0, int(os.environ.get("RERUN_TMDB_CACHE_TTL_SECONDS", str(30 * 24 * 60 * 60))))
TMDB_TIMEOUT = max(1.0, float(os.environ.get("RERUN_TMDB_HTTP_TIMEOUT", "6")))
TMDB_MAX_LOOKUPS = max(0, int(os.environ.get("RERUN_TMDB_MAX_LOOKUPS", "40")))
TMDB_POSTER_PATH_RE = re.compile(r"^/[A-Za-z0-9._-]+$")
TMDB_RELEASE_YEAR_RE = re.compile(r"^(?:18|19|20)\d{2}$")

TRANSIENT_HTTP_STATUS = frozenset({408, 425, 429, 500, 502, 503, 504})
# Filmbot sites answer a fast crawl with 429s, which would drop their films from the feed.
PACED_HOSTS = frozenset({"thefridacinema.org", "arttheatrelongbeach.org", "studios.wearebraindead.com"})
PACED_REQUEST_GAP = float(os.environ.get("RERUN_PACED_REQUEST_GAP_SECONDS", "1.5"))

AC_NOW_SHOWING_URL = "https://www.americancinematheque.com/now-showing/"
AC_HOME_URL = "https://www.americancinematheque.com/"
EGYPTIAN_HOME_URL = "https://www.egyptiantheatre.com/"
EGYPTIAN_SERIES_URL = "https://www.egyptiantheatre.com/series-and-events"
EGYPTIAN_SHOWTIMES_API = "https://www.egyptiantheatre.com/api/"  # what the theater's own pages load their times from
EGYPTIAN_SPECIAL_ENGAGEMENTS_URL = "https://www.egyptiantheatre.com/special-engagements"
EGYPTIAN_CURRENT_SERIES_SEED_URLS = (
    # The public Egyptian landing pages can be client-rendered. This current
    # official series page is retained as a bounded discovery bridge while
    # the home page and sitemap locate future program cycles.
    "https://www.egyptiantheatre.com/series/ac-beyond-fest-2026",
)
EGYPTIAN_SITEMAP_URLS = (
    "https://www.egyptiantheatre.com/sitemap.xml",
    "https://www.egyptiantheatre.com/sitemap_index.xml",
    "https://www.egyptiantheatre.com/sitemap-index.xml",
)
NEW_BEV_SCHEDULE_URL = "https://thenewbev.com/schedule/"
NEW_BEV_SESSIONS_URL = "https://ticketing.uswest.veezi.com/sessions/?siteToken=fmtswb0qqbym3de6c4bbsqj89m"
VISTA_HOME_URL = "https://www.vistatheaterhollywood.com/"
VISTA_SCHEDULE_URL = "https://www.vistatheaterhollywood.com/schedule/"
VISTA_SESSIONS_URL = "https://ticketing.uswest.veezi.com/sessions/?siteToken=20xhpa3yt2hhkwt4zjvfcwsaww"
VIDIOTS_HOME_URL = "https://vidiotsfoundation.org/"
VIDIOTS_URL = "https://vidiotsfoundation.org/coming-soon/"
VIDIOTS_PARTNER_URL = "https://la.teentix.org/venues/vidiots/"
ACADEMY_CALENDAR_URL = "https://www.academymuseum.org/calendar?programTypes=16i3uOYQwism7sMDhIQr2O"
ACADEMY_CALENDAR_FALLBACK_URL = "https://www.academymuseum.org/en/calendar?programTypes=16i3uOYQwism7sMDhIQr2O"
ACADEMY_FILMS_URL = "https://www.academymuseum.org/en/films?qr=theater"
ACADEMY_HOSTS = {"academymuseum.org", "www.academymuseum.org", "v2.academymuseum.org"}
ACADEMY_SCREENING_TYPE_ID = "16i3uOYQwism7sMDhIQr2O"
ACADEMY_DETAIL_PATH_PREFIXES = ("/programs/detail/", "/en/programs/detail/")
ACADEMY_SERIES_SEED_URLS = (
    # These public series pages remain server-rendered when the calendar and
    # Films directory only expose their cards after JavaScript runs.
    "https://www.academymuseum.org/programs/series/special-screenings",
    "https://www.academymuseum.org/en/programs/series/family-matinees",
    # Ongoing/current series provide a stable first-party bridge while the
    # client-rendered Films directory and sitemap locate future program cycles.
    "https://www.academymuseum.org/programs/series/branch-selects",
    "https://www.academymuseum.org/programs/series/marilyn-monroe-hollywood-icon-sep-nov-2026",
)
ACADEMY_SITEMAP_URLS = (
    "https://www.academymuseum.org/sitemap.xml",
    "https://www.academymuseum.org/sitemap_index.xml",
    "https://www.academymuseum.org/en/sitemap.xml",
)
FINE_ARTS_SESSIONS_URL = "https://ticketing.uswest.veezi.com/sessions/?siteToken=tez3prscsvfbagchhkxbevjwk8"
FILMFORUM_SCHEDULE_URL = "https://www.lafilmforum.org/schedule/"
OLD_TOWN_HOME_URL = "https://www.oldtownmusichall.org/home/"
BRAIN_DEAD_PROGRAMMING_URL = "https://wearebraindead.com/pages/programming"
BRAIN_DEAD_COMING_SOON_URL = "https://studios.wearebraindead.com/coming-soon/"
BRAIN_DEAD_MATO_VENUE_URL = "https://ma.to/venue/braindeadstudiosfairfax"
BRAIN_DEAD_MATO_VENUE_PAGES = (
    BRAIN_DEAD_MATO_VENUE_URL,
    f"{BRAIN_DEAD_MATO_VENUE_URL}?page=2",
)
UCLA_EVENTS_URL = "https://www.cinema.ucla.edu/events/"
UCLA_SERIES_URL = "https://www.cinema.ucla.edu/series/"
UCLA_SERIES_SEED_URLS = (
    # The public series index is client-rendered, but active series pages
    # expose their event cards in server-rendered HTML. Keep current official
    # seeds while the sitemap traversal below discovers the broader graph.
    "https://www.cinema.ucla.edu/series/the-art-of-the-benshi-2026/",
    "https://www.cinema.ucla.edu/series/dorothy-dandridge-2026/",
)
UCLA_SITEMAP_URL = "https://www.cinema.ucla.edu/sitemap.xml"
UCLA_SITEMAP_URLS = (
    # UCLA's event sitemap is the most direct server-readable discovery path.
    # Keep the generic sitemap variants below for deployments that rename it.
    "https://www.cinema.ucla.edu/events-sitemap.xml",
    "https://cinema.ucla.edu/events-sitemap.xml",
    "https://www.cinema.ucla.edu/series-sitemap.xml",
    "https://cinema.ucla.edu/series-sitemap.xml",
    UCLA_SITEMAP_URL,
    "https://cinema.ucla.edu/sitemap.xml",
    "https://www.cinema.ucla.edu/sitemap_index.xml",
    "https://www.cinema.ucla.edu/wp-sitemap.xml",
)

SOURCE_REGISTRY = {
    "american-cinematheque": {
        "name": "American Cinematheque",
        "city": "los-angeles",
        "url": AC_NOW_SHOWING_URL,
        "adapter": "american_cinematheque",
    },
    "new-beverly": {
        "name": "New Beverly Cinema",
        "city": "los-angeles",
        "url": NEW_BEV_SESSIONS_URL,
        "scheduleUrl": NEW_BEV_SCHEDULE_URL,
        "sessionsUrl": NEW_BEV_SESSIONS_URL,
        "adapter": "new_beverly",
        "required": False,
    },
    "vista-theater": {
        "name": "Vista Theater Hollywood",
        "city": "los-angeles",
        "url": VISTA_HOME_URL,
        "scheduleUrl": VISTA_SCHEDULE_URL,
        "sessionsUrl": VISTA_SESSIONS_URL,
        "adapter": "vista_theater",
    },
    "vidiots": {
        "name": "Vidiots",
        "city": "los-angeles",
        "url": VIDIOTS_HOME_URL,
        "scheduleUrl": VIDIOTS_URL,
        "partnerUrl": VIDIOTS_PARTNER_URL,
        "adapter": "vidiots",
        "required": False,
    },
    "academy-museum": {
        "name": "Academy Museum of Motion Pictures",
        "city": "los-angeles",
        "url": ACADEMY_CALENDAR_URL,
        "adapter": "academy_museum",
        "required": False,
    },
    "egyptian-theatre": {
        "name": "Egyptian Theatre",
        "city": "los-angeles",
        "url": EGYPTIAN_HOME_URL,
        "adapter": "egyptian_theatre",
        "required": False,
    },
    "fine-arts-theatre": {
        "name": "Fine Arts Theatre Beverly Hills",
        "city": "los-angeles",
        "url": FINE_ARTS_SESSIONS_URL,
        "adapter": "fine_arts_theatre",
        "required": False,
    },
    "frida-cinema": {
        "name": "The Frida Cinema",
        "city": "los-angeles",
        "url": "https://thefridacinema.org/",
        "adapter": "filmbot",
        "required": False,
    },
    "art-theatre-long-beach": {
        "name": "Art Theatre Long Beach",
        "city": "los-angeles",
        "url": "https://arttheatrelongbeach.org/",
        "adapter": "filmbot",
        "required": False,
    },
    "lido-theater": {
        "name": "Lido Theater",
        "city": "los-angeles",
        "url": "https://www.thelidotheater.com/events",
        "adapter": "lido_theater",
        "required": False,
    },
    "filmforum": {
        "name": "Los Angeles Filmforum",
        "city": "los-angeles",
        "url": FILMFORUM_SCHEDULE_URL,
        "adapter": "filmforum",
        "required": False,
    },
    "old-town-music-hall": {
        "name": "Old Town Music Hall",
        "city": "los-angeles",
        "url": OLD_TOWN_HOME_URL,
        "adapter": "old_town_music_hall",
        "required": False,
    },
    "brain-dead-studios": {
        "name": "Brain Dead Studios",
        "city": "los-angeles",
        "url": BRAIN_DEAD_PROGRAMMING_URL,
        "ticketsUrl": BRAIN_DEAD_COMING_SOON_URL,
        "partnerUrl": BRAIN_DEAD_MATO_VENUE_URL,
        "adapter": "brain_dead_studios",
        "required": False,
    },
    "ucla-film-archive": {
        "name": "UCLA Film & Television Archive",
        "city": "los-angeles",
        "url": UCLA_EVENTS_URL,
        "adapter": "ucla_film_archive",
        "required": False,
    },
}

# The homepage normally exposes these links.  Seeds keep the feed useful when
# a venue switches to client-side rendering or temporarily changes its markup.
AC_SEED_URLS = [
    "https://www.americancinematheque.com/now-showing/cinematic-void-presents-assault-of-the-killer-bimbos-09-07-2026/",
    "https://www.americancinematheque.com/now-showing/pink-flamingos-09-07-2026/",
    "https://www.americancinematheque.com/now-showing/straw-dogs-09-08-2026/",
    "https://www.americancinematheque.com/now-showing/the-best-little-whorehouse-in-texas-09-10-2026/",
    "https://www.americancinematheque.com/now-showing/straw-dogs-09-10-2026/",
    "https://www.americancinematheque.com/now-showing/crash-09-11-2026/",
    "https://www.americancinematheque.com/now-showing/sleeping-dogs-09-12-2026/",
    "https://www.americancinematheque.com/now-showing/mirage-strait-jacket-09-12-2026/",
    "https://www.americancinematheque.com/now-showing/los-angeles-silent-film-festival-presents-first-national-family-of-stars-for-heavens-sake-09-13-2026/",
    "https://www.americancinematheque.com/now-showing/fantastic-planet-the-time-masters-gandahar-09-13-2026/",
    "https://www.americancinematheque.com/now-showing/silent-movie-09-13-2026/",
    "https://www.americancinematheque.com/now-showing/the-sheriffs-baby-so-this-is-paris-09-13-2026/",
]

VENUE_CATALOG = {
    "los feliz 3": {
        "name": "Los Feliz 3",
        "neighborhood": "Los Feliz",
        "address": "1822 N Vermont Ave, Los Angeles, CA 90027",
    },
    "los feliz theatre": {
        "name": "Los Feliz 3",
        "neighborhood": "Los Feliz",
        "address": "1822 N Vermont Ave, Los Angeles, CA 90027",
    },
    "aero theatre": {
        "name": "Aero Theatre",
        "neighborhood": "Santa Monica",
        "address": "1328 Montana Ave, Santa Monica, CA 90403",
    },
    "egyptian theatre": {
        "name": "Egyptian Theatre",
        "neighborhood": "Hollywood",
        "address": "6712 Hollywood Blvd, Los Angeles, CA 90028",
    },
    "directors village": {
        "name": "Directors Village",
        "neighborhood": "Westwood",
        "address": "961 Broxton Avenue, Los Angeles, CA 90024",
    },
    "director's village": {
        "name": "Directors Village",
        "neighborhood": "Westwood",
        "address": "961 Broxton Avenue, Los Angeles, CA 90024",
    },
    "new beverly": {
        "name": "New Beverly Cinema",
        "neighborhood": "Fairfax",
        "address": "7165 Beverly Blvd, Los Angeles, CA 90036",
    },
    "new beverly cinema": {
        "name": "New Beverly Cinema",
        "neighborhood": "Fairfax",
        "address": "7165 Beverly Blvd, Los Angeles, CA 90036",
    },
    "vista theater hollywood": {
        "name": "Vista Theater Hollywood",
        "neighborhood": "East Hollywood",
        "address": "4473 Sunset Drive, Los Angeles, CA 90027",
    },
    "vista theater": {
        "name": "Vista Theater Hollywood",
        "neighborhood": "East Hollywood",
        "address": "4473 Sunset Drive, Los Angeles, CA 90027",
    },
    "vista theatre hollywood": {
        "name": "Vista Theater Hollywood",
        "neighborhood": "East Hollywood",
        "address": "4473 Sunset Drive, Los Angeles, CA 90027",
    },
    "vista theatre": {
        "name": "Vista Theater Hollywood",
        "neighborhood": "East Hollywood",
        "address": "4473 Sunset Drive, Los Angeles, CA 90027",
    },
    "vidiots": {
        "name": "Vidiots",
        "neighborhood": "Eagle Rock",
        "address": "4884 Eagle Rock Blvd, Los Angeles, CA 90041",
    },
    "academy museum": {
        "name": "Academy Museum of Motion Pictures",
        "neighborhood": "Mid-Wilshire",
        "address": "6067 Wilshire Boulevard, Los Angeles, CA 90036",
    },
    "frida cinema": {
        "name": "The Frida Cinema",
        "neighborhood": "Orange County",
        "address": "305 E. 4th Street Suite 100, Santa Ana, CA 92701",
    },
    "lido theater": {
        "name": "Lido Theater",
        "neighborhood": "Orange County",
        "address": "3459 Via Lido, Newport Beach, CA 92663",
    },
    "art theatre long beach": {
        "name": "Art Theatre Long Beach",
        "neighborhood": "Long Beach",
        "address": "2025 E 4th St., Long Beach, CA 90814",
    },
    "fine arts theatre": {
        "name": "Fine Arts Theatre Beverly Hills",
        "neighborhood": "Beverly Hills",
        "address": "8556 Wilshire Boulevard, Beverly Hills, CA 90211",
    },
    "fine arts theater": {
        "name": "Fine Arts Theatre Beverly Hills",
        "neighborhood": "Beverly Hills",
        "address": "8556 Wilshire Boulevard, Beverly Hills, CA 90211",
    },
    "2220 arts + archives": {
        "name": "2220 Arts + Archives",
        "neighborhood": "Historic Filipinotown",
        "address": "2220 Beverly Boulevard, Los Angeles, CA 90057",
    },
    "billy wilder theater": {
        "name": "Billy Wilder Theater",
        "neighborhood": "Westwood",
        "address": "10899 Wilshire Boulevard, Los Angeles, CA 90024",
    },
    "old town music hall": {
        "name": "Old Town Music Hall",
        "neighborhood": "El Segundo",
        "address": "140 Richmond Street, El Segundo, CA 90245",
    },
    "brain dead studios": {
        "name": "Brain Dead Studios",
        "neighborhood": "Fairfax",
        "address": "611 N Fairfax Ave, Los Angeles, CA 90036",
    },
}

COLOR_PALETTE = [
    "#a7462d",
    "#9a743e",
    "#53625b",
    "#7f3f45",
    "#38536c",
    "#b17143",
    "#6d4a68",
    "#8c6a37",
]

MONTHS = {
    month.lower(): index
    for index, month in enumerate(
        (
            "January",
            "February",
            "March",
            "April",
            "May",
            "June",
            "July",
            "August",
            "September",
            "October",
            "November",
            "December",
        ),
        1,
    )
}
MONTHS.update({key[:3]: value for key, value in list(MONTHS.items())})
DAY_NAMES = "Mon|Tue|Wed|Thu|Fri|Sat|Sun"
MONTH_PATTERN = "January|February|March|April|May|June|July|August|September|October|November|December"
MONTH_PATTERN_SHORT = "Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:tember)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?"
TIME_RE = re.compile(r"\b(?P<hour>\d{1,2})(?::(?P<minute>\d{2}))?\s*(?P<meridiem>[ap]\.?m\.?)(?![a-z])", re.I)
AC_DATE_RE = re.compile(
    rf"\b(?:{DAY_NAMES})\.?\s+(?P<month>{MONTH_PATTERN_SHORT})\s+(?P<day>\d{{1,2}}),?\s+(?P<year>20\d{{2}})\s+(?P<hour>\d{{1,2}}):(?P<minute>\d{{2}})\s*(?P<meridiem>[ap]\.?m\.?)\b",
    re.I,
)
AC_DAY_DATE_RE = re.compile(
    rf"\b(?:{DAY_NAMES})\.?\s+(?P<month>{MONTH_PATTERN_SHORT})\s+(?P<day>\d{{1,2}}),?\s+(?P<year>20\d{{2}})\b",
    re.I,
)
AC_EVENT_URL_DATE_RE = re.compile(r"-(?P<month>\d{1,2})-(?P<day>\d{1,2})-(?P<year>20\d{2}|\d{2})/?$", re.I)
AC_NON_SCREENING_TITLES = frozenset(
    {
        "about",
        "about the series",
        "about the festival",
        "about the film",
        "about the films",
        "calendar",
        "contact",
        "directions",
        "donate",
        "film programs",
        "get tickets",
        "monthly programming",
        "membership",
        "become a member",
        "locations",
        "now showing",
        "program",
        "programs",
        "related events",
        "related screenings",
        "subscribe for ac updates",
        "tickets",
    }
)
GENERIC_SCREENING_TITLES = frozenset(
    {
        "buy tickets",
        "coming soon",
        "details",
        "we'll be back",
        "double feature",
        "more info",
        "movie listings",
        "movies",
        "read more",
        "show times",
        "showtimes",
        "special event",
        "upcoming movies",
        "upcoming screenings",
    }
)
NEW_BEV_DATE_RE = re.compile(
    rf"\b(?:{DAY_NAMES})\.?\s*,?\s+(?P<month>{MONTH_PATTERN})\s+(?P<day>\d{{1,2}})(?:,?\s*(?P<year>20\d{{2}}))?",
    re.I,
)


def normalize_space(value: object) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()


def normalize_key(value: object) -> str:
    text = unicodedata.normalize("NFKC", normalize_space(value)).casefold()
    return text.replace("½", "1/2").replace("’", "'")


def screening_title_key(value: object) -> str:
    """Normalize title punctuation so duplicate source cards share one key."""

    text = unicodedata.normalize("NFKD", normalize_space(value)).encode("ascii", "ignore").decode("ascii").casefold()
    return re.sub(r"[^a-z0-9]+", " ", text).strip()


def slugify(value: object) -> str:
    text = unicodedata.normalize("NFKD", normalize_space(value)).encode("ascii", "ignore").decode("ascii")
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-") or "screening"


def as_la(value: datetime | None) -> datetime:
    value = value or datetime.now(timezone.utc)
    if value.tzinfo is None:
        value = value.replace(tzinfo=LA_TZ)
    return value.astimezone(LA_TZ)


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def iso_utc(value: datetime | None = None) -> str:
    return (value or utc_now()).astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def display_date(value: datetime, now: datetime) -> str:
    local = as_la(value)
    current = as_la(now)
    if local.date() == current.date():
        return "Tonight"
    return f"{local.strftime('%a, %b')} {local.day}"


def display_time(value: datetime) -> str:
    local = as_la(value)
    hour = local.hour % 12 or 12
    return f"{hour}:{local.minute:02d} {'AM' if local.hour < 12 else 'PM'}"


def date_group(value: datetime, now: datetime) -> str:
    local = as_la(value)
    current = as_la(now)
    if local.date() == current.date():
        return "tonight"
    if local.weekday() >= 5:
        return "weekend"
    return ""


def color_for(title: object, source: object = "") -> str:
    digest = hashlib.sha1(f"{source}:{title}".encode("utf-8")).digest()
    return COLOR_PALETTE[digest[0] % len(COLOR_PALETTE)]


def venue_info(value: object, fallback: str = "Los Angeles") -> dict:
    text = normalize_space(value)
    key = normalize_key(text)
    for known, info in VENUE_CATALOG.items():
        if known in key:
            return dict(info)
    return {
        "name": text or fallback,
        "neighborhood": fallback,
        "address": "",
    }


class PageParser(HTMLParser):
    """Collect visible text and the few semantic elements used by adapters."""

    BLOCK_TAGS = {
        "address",
        "article",
        "br",
        "div",
        "dd",
        "dt",
        "li",
        "p",
        "section",
        "tr",
        "time",
        "ul",
    }
    HEADING_TAGS = {"h1", "h2", "h3", "h4", "h5"}
    INVISIBLE_TAGS = {"script", "style"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._invisible = 0
        self._text: list[str] = []
        self._anchor: dict | None = None
        self._heading: dict | None = None
        self.links: list[dict[str, str]] = []
        self.headings: list[dict[str, str]] = []
        self.images: list[str] = []
        self.meta: dict[str, str] = {}

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attrs_map = {key.lower(): value or "" for key, value in attrs}
        if tag in self.INVISIBLE_TAGS:
            self._invisible += 1
        if tag in self.BLOCK_TAGS:
            self._text.append("\n")
        if tag in self.HEADING_TAGS:
            self._text.append("\n")
            self._heading = {"tag": tag, "parts": []}
        if tag == "a":
            self._anchor = {"href": attrs_map.get("href", ""), "parts": []}
        if tag in {"img", "source"}:
            # Venue pages commonly lazy-load posters into data-* attributes,
            # or expose responsive artwork only through a <source> srcset.
            image_src = (
                attrs_map.get("src")
                or attrs_map.get("data-src")
                or attrs_map.get("data-lazy-src")
                or attrs_map.get("data-image")
                or attrs_map.get("data-background-image")
            )
            srcset = (
                attrs_map.get("srcset")
                or attrs_map.get("data-srcset")
                or attrs_map.get("data-lazy-srcset")
            )
            if srcset:
                candidate = srcset.split(",", 1)[0].strip().split(" ", 1)[0]
                image_src = image_src or candidate
            style_url = re.search(r"url\((?:['\"])?([^)'\" ]+)", attrs_map.get("style", ""), re.I)
            image_src = image_src or (style_url.group(1) if style_url else "")
            if image_src:
                self.images.append(image_src)
        if tag == "meta" and attrs_map.get("content"):
            key = attrs_map.get("property") or attrs_map.get("name")
            if key:
                self.meta[key.lower()] = attrs_map["content"]

    def handle_endtag(self, tag: str) -> None:
        if tag in self.INVISIBLE_TAGS and self._invisible:
            self._invisible -= 1
        if tag == "a" and self._anchor is not None:
            self.links.append(
                {
                    "href": normalize_space(self._anchor.get("href", "")),
                    "text": normalize_space(" ".join(self._anchor.get("parts", []))),
                }
            )
            self._anchor = None
        if tag in self.HEADING_TAGS and self._heading is not None:
            self.headings.append(
                {
                    "tag": self._heading["tag"],
                    "text": normalize_space(" ".join(self._heading.get("parts", []))),
                }
            )
            self._heading = None
            self._text.append("\n")
        if tag in self.BLOCK_TAGS:
            self._text.append("\n")

    def handle_data(self, data: str) -> None:
        if not data or self._invisible:
            return
        self._text.append(data)
        if self._anchor is not None:
            self._anchor.setdefault("parts", []).append(data)
        if self._heading is not None:
            self._heading.setdefault("parts", []).append(data)

    @property
    def text(self) -> str:
        return "\n".join(line for line in (normalize_space(part) for part in "".join(self._text).splitlines()) if line)

    @property
    def lines(self) -> list[str]:
        return [line for line in (normalize_space(part) for part in "".join(self._text).splitlines()) if line]


class ScriptParser(HTMLParser):
    """Collect script payloads used by JavaScript-rendered calendars."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._active = False
        self._parts: list[str] = []
        self.scripts: list[dict[str, str]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag != "script":
            return
        attrs_map = {key.lower(): value or "" for key, value in attrs}
        self._active = True
        self._parts = []
        self._script_type = attrs_map.get("type", "").lower()
        self._script_id = attrs_map.get("id", "")

    def handle_data(self, data: str) -> None:
        if self._active:
            self._parts.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "script" and self._active:
            self.scripts.append({
                "type": self._script_type,
                "id": self._script_id,
                "text": "".join(self._parts),
            })
            self._active = False
            self._parts = []


def parse_scripts(html: str) -> list[dict[str, str]]:
    parser = ScriptParser()
    parser.feed(html)
    parser.close()
    return parser.scripts


def academy_json_documents(html: str) -> list[object]:
    """Read JSON-LD/Next/Contentful payloads without depending on a CMS SDK."""

    documents: list[object] = []
    decoder = json.JSONDecoder()
    for script in parse_scripts(html):
        text = script.get("text", "").strip().lstrip("\ufeff")
        if not text:
            continue
        candidates = [text]
        if not (text.startswith("{") or text.startswith("[")):
            candidates = []
            for match in re.finditer(r"[\[{]", text):
                try:
                    value, _ = decoder.raw_decode(text[match.start() :])
                except json.JSONDecodeError:
                    continue
                candidates.append(json.dumps(value, ensure_ascii=False))
                if len(candidates) >= 12:
                    break
        for candidate in candidates:
            try:
                value = json.loads(candidate)
            except json.JSONDecodeError:
                continue
            if isinstance(value, (dict, list)):
                documents.append(value)
    return documents


def walk_json(value: object) -> Iterable[dict]:
    if isinstance(value, dict):
        yield value
        for child in value.values():
            yield from walk_json(child)
    elif isinstance(value, list):
        for child in value:
            yield from walk_json(child)


ACADEMY_ISO_DATETIME_RE = re.compile(
    r"20\d{2}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?"
)
ACADEMY_TEXT_DATE_RE = re.compile(
    rf"\b(?:{DAY_NAMES})\.?[,]?\s+(?P<month>{MONTH_PATTERN_SHORT})\.?\s+(?P<day>\d{{1,2}})(?:st|nd|rd|th)?[,]?\s+(?P<year>20\d{{2}})\b",
    re.I,
)
ACADEMY_DATE_ONLY_RE = re.compile(
    rf"\b(?P<month>{MONTH_PATTERN_SHORT})\.?\s+(?P<day>\d{{1,2}})(?:st|nd|rd|th)?[,]?\s+(?P<year>20\d{{2}})\b",
    re.I,
)
ACADEMY_ISO_DATE_ONLY_RE = re.compile(r"20\d{2}-\d{2}-\d{2}")


def parse_academy_iso_datetime(value: object) -> datetime | None:
    text = normalize_space(value)
    if not text or not ACADEMY_ISO_DATETIME_RE.search(text):
        return None
    candidate = ACADEMY_ISO_DATETIME_RE.search(text).group(0)
    try:
        parsed = datetime.fromisoformat(candidate.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed.replace(tzinfo=LA_TZ) if parsed.tzinfo is None else parsed.astimezone(LA_TZ)


def parse_academy_text_datetime(value: str) -> datetime | None:
    date_match = ACADEMY_TEXT_DATE_RE.search(value) or ACADEMY_DATE_ONLY_RE.search(value)
    time_match = TIME_RE.search(value)
    if not date_match or not time_match:
        return None
    date_values = date_match.groupdict()
    try:
        hour, minute = parse_time(time_match.group("hour"), time_match.group("minute"), time_match.group("meridiem"))
        return datetime(
            int(date_values["year"]),
            MONTHS[date_values["month"].lower()[:3]],
            int(date_values["day"]),
            hour,
            minute,
            tzinfo=LA_TZ,
        )
    except (KeyError, TypeError, ValueError):
        return None


def academy_date_parts(value: object) -> tuple[int, int, int] | None:
    text = normalize_space(value)
    match = ACADEMY_DATE_ONLY_RE.search(text)
    if match:
        values = match.groupdict()
        try:
            return int(values["year"]), MONTHS[values["month"].lower()[:3]], int(values["day"])
        except (KeyError, TypeError, ValueError):
            return None
    match = ACADEMY_ISO_DATE_ONLY_RE.search(text)
    if match:
        try:
            parsed = datetime.fromisoformat(match.group(0))
            return parsed.year, parsed.month, parsed.day
        except ValueError:
            return None
    return None


def _academy_compact_key(value: object) -> str:
    return re.sub(r"[^a-z0-9]+", "", normalize_key(value))


def _academy_record_title_match(record: dict, title: str) -> bool:
    wanted = screening_title_key(title)
    if not wanted:
        return False
    for key, value in record.items():
        if _academy_compact_key(key) in {"title", "name", "eventname", "programtitle", "filmtitle"}:
            if wanted == screening_title_key(value) or wanted in screening_title_key(value):
                return True
    return False


def _academy_record_datetime(record: dict) -> datetime | None:
    """Extract one record's primary start, never an end or related date."""

    values: dict[str, object] = {
        _academy_compact_key(key): value
        for key, value in record.items()
        if isinstance(value, (str, int, float))
    }
    ignored = ("created", "updated", "published", "modified", "end", "finish")

    # Prefer full start datetime fields.  This prevents a record with both
    # startDate and endDate from generating four cross-product combinations.
    full_keys = (
        "startdatetime", "startat", "startsat", "startdate", "eventstart",
        "eventstartdate", "eventstartdatetime", "eventdate", "datetime", "dateandtime",
    )
    for key in full_keys:
        value = values.get(key)
        if value is not None and not any(marker in key for marker in ignored):
            parsed = parse_academy_iso_datetime(value)
            if parsed:
                return parsed

    date_keys = (
        "startdate", "eventdate", "date", "screeningdate", "showdate",
    )
    time_keys = ("starttime", "time", "screeningtime", "showtime")
    date_value = next((values[key] for key in date_keys if key in values), None)
    time_value = next((values[key] for key in time_keys if key in values), None)
    date_parts = academy_date_parts(date_value) if date_value is not None else None
    if date_parts and time_value is not None:
        time_match = TIME_RE.search(normalize_space(time_value)) or re.search(
            r"\b(\d{1,2}):(\d{2})\b", normalize_space(time_value)
        )
        if time_match:
            try:
                if time_match.groupdict():
                    hour, minute = parse_time(
                        time_match.group("hour"), time_match.group("minute"), time_match.group("meridiem")
                    )
                else:
                    hour, minute = int(time_match.group(1)), int(time_match.group(2))
                year, month, day = date_parts
                return datetime(year, month, day, hour, minute, tzinfo=LA_TZ)
            except (AttributeError, KeyError, TypeError, ValueError):
                pass
    return None


DETAIL_CONTENT_STOP_MARKERS = frozenset(
    {
        "related events",
        "related content",
        "more in series",
        "more in this series",
        "you may also like",
        "other upcoming events",
        "other events",
        "stay updated",
    }
)


def primary_event_lines(
    lines: Iterable[str],
    stop_markers: Iterable[str] = DETAIL_CONTENT_STOP_MARKERS,
) -> list[str]:
    """Return the current event's visible content, excluding recommendation rails.

    Several venue CMSes append cards for other screenings after the event body.
    A flat-text parser must stop at those headings; otherwise a date or time
    from a recommended event can be attributed to the page being parsed.
    """

    markers = {normalize_key(value).rstrip(":") for value in stop_markers}
    primary: list[str] = []
    for raw_line in lines:
        line = normalize_space(raw_line)
        marker = normalize_key(line).rstrip(":")
        if marker in markers:
            break
        primary.append(line)
    return primary


def _academy_visible_datetime_candidates(
    parser: PageParser,
    lines: Iterable[str] | None = None,
) -> list[datetime]:
    visible_lines = list(lines) if lines is not None else parser.lines
    candidates: list[datetime] = []
    for index, line in enumerate(visible_lines):
        parsed = parse_academy_text_datetime(line)
        if parsed:
            candidates.append(parsed)
            continue
        date_parts = academy_date_parts(line)
        if not date_parts:
            continue
        # The Academy often renders the date and time as adjacent text nodes.
        # Keep the window tight so a related event cannot supply this event's
        # time accidentally.
        for nearby in visible_lines[index + 1:index + 4]:
            time_match = TIME_RE.search(nearby) or re.search(r"\b(\d{1,2}):(\d{2})\b", nearby)
            if not time_match:
                continue
            try:
                if time_match.groupdict():
                    hour, minute = parse_time(
                        time_match.group("hour"), time_match.group("minute"), time_match.group("meridiem")
                    )
                else:
                    hour, minute = int(time_match.group(1)), int(time_match.group(2))
                year, month, day = date_parts
                candidates.append(datetime(year, month, day, hour, minute, tzinfo=LA_TZ))
            except (AttributeError, KeyError, TypeError, ValueError):
                pass
            break
    return candidates


def academy_datetime_candidates(
    html: str,
    parser: PageParser,
    now: datetime,
    title: str = "",
    visible_lines: Iterable[str] | None = None,
) -> list[datetime]:
    """Return dates for the detail page's own event, not its related events."""

    current = as_la(now)
    matched_records: list[datetime] = []
    start_records: list[datetime] = []
    for document in academy_json_documents(html):
        for record in walk_json(document):
            parsed = _academy_record_datetime(record)
            if not parsed:
                continue
            start_records.append(parsed)
            if _academy_record_title_match(record, title):
                matched_records.append(parsed)

    # A record carrying this page's title is the strongest signal. Visible
    # content belongs to the current page too. Do not blindly trust the first
    # unrelated JSON date: current Academy payloads include recommendations
    # and that used to invent a time for the page's event.
    candidates = matched_records
    if not candidates:
        candidates = _academy_visible_datetime_candidates(
            parser,
            primary_event_lines(parser.lines) if visible_lines is None else visible_lines,
        )
    if not candidates:
        unique_start_records = {as_la(value).isoformat(): as_la(value) for value in start_records}
        if len(unique_start_records) == 1:
            candidates = list(unique_start_records.values())
    unique: dict[str, datetime] = {}
    for candidate in candidates:
        local = as_la(candidate)
        if local >= current:
            unique[local.isoformat()] = local
    return sorted(unique.values())


def academy_date_only_candidates(
    parser: PageParser,
    now: datetime,
    visible_lines: Iterable[str] | None = None,
) -> list[datetime]:
    """Return the page's own future dates when Academy has not posted a time.

    Academy currently publishes a number of genuine screening pages with a
    date but no clock time. Representing those as time-TBA listings is more
    useful, and substantially more honest, than borrowing a time from a
    related event or omitting the screening altogether.
    """

    current = as_la(now)
    lines = primary_event_lines(parser.lines) if visible_lines is None else list(visible_lines)
    candidates: dict[str, datetime] = {}
    for line in lines:
        date_parts = academy_date_parts(line)
        if not date_parts:
            continue
        year, month, day = date_parts
        try:
            # Noon is only a stable sorting placeholder; ``time_label`` below
            # preserves the official state as "Time TBA" in the UI.
            candidate = datetime(year, month, day, 12, 0, tzinfo=LA_TZ)
        except ValueError:
            continue
        if candidate.date() >= current.date():
            candidates[candidate.date().isoformat()] = candidate
    return sorted(candidates.values())


def academy_labelled_screening(html: str) -> bool:
    parser = parse_html(html)
    # Academy's rendered markup can put the series link in the same text node
    # as the type label, yielding e.g. ``Screening from SeriesFamily
    # Matinees`` in the flat parser. The meaningful label is still the leading
    # word, so accept a bounded Screening/Screenings prefix near the start of
    # the event content instead of requiring an exact standalone line.
    labels = [normalize_key(line).rstrip(":") for line in primary_event_lines(parser.lines)[:12]]
    return any(re.match(r"^screenings?(?:\s|$)", label) for label in labels)


def discover_academy_event_urls(html: str, base_url: str = ACADEMY_CALENDAR_URL) -> list[str]:
    """Find Academy detail pages from HTML links and embedded CMS payloads."""

    parser = parse_html(html)
    candidates = [urljoin(base_url, link.get("href", "")) for link in parser.links]
    embedded_html = html.replace("\\/", "/")
    candidates.extend(
        urljoin(base_url, match.group(0))
        for match in re.finditer(
            r"(?:https?://[^\"'<> ]+)?/(?:en/)?programs/detail/[A-Za-z0-9%._~:/?#\[\]@!$&'()*+,;=-]+",
            embedded_html,
        )
    )
    # The calendar's CMS data names most programs only by slug, with no link to follow.
    candidates.extend(
        urljoin(base_url, f"/en/programs/detail/{slug}")
        for slug in re.findall(r'slug\\*":\\*"([a-z0-9-]+-[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})\\*"', html)
    )
    urls: list[str] = []
    for candidate in candidates:
        candidate = candidate.rstrip(".,);]}")
        parsed = urlsplit(candidate.split("#", 1)[0])
        if parsed.scheme != "https" or parsed.netloc.lower() not in ACADEMY_HOSTS:
            continue
        if not parsed.path.rstrip("/").startswith(ACADEMY_DETAIL_PATH_PREFIXES):
            continue
        normalized = urlunsplit(("https", parsed.netloc.lower(), parsed.path.rstrip("/") + "/", "", ""))
        if normalized not in urls:
            urls.append(normalized)
    return urls


def discover_academy_sitemap_urls(html: str, base_url: str) -> list[str]:
    """Return child sitemap URLs when the Academy publishes a sitemap index."""

    urls: list[str] = []
    for match in re.finditer(r"<loc[^>]*>(.*?)</loc>", html, re.I | re.S):
        candidate = urljoin(base_url, unescape(match.group(1)).strip()).split("#", 1)[0]
        parsed = urlsplit(candidate)
        if parsed.scheme != "https" or parsed.netloc.lower() not in ACADEMY_HOSTS:
            continue
        if "sitemap" not in parsed.path.lower() and not parsed.path.lower().endswith((".xml", ".xml.gz")):
            continue
        normalized = urlunsplit(("https", parsed.netloc.lower(), parsed.path, parsed.query, ""))
        if normalized not in urls:
            urls.append(normalized)
    return urls


def discover_academy_traversal_urls(html: str, base_url: str = ACADEMY_CALENDAR_URL) -> list[str]:
    """Find same-site calendar pages used by pagination or load-more controls."""

    parser = parse_html(html)
    candidates = [urljoin(base_url, link.get("href", "")) for link in parser.links]
    candidates.extend(
        urljoin(base_url, match.group(0))
        for match in re.finditer(r"(?:https?://[^\"'<> ]+)?/[^\"'<> ]*calendar[^\"'<> ]*", html, re.I)
    )
    urls: list[str] = []
    for candidate in candidates:
        parsed = urlsplit(candidate.split("#", 1)[0])
        query = normalize_key(parsed.query)
        if parsed.scheme != "https" or parsed.netloc.lower() not in ACADEMY_HOSTS:
            continue
        if parsed.path.rstrip("/").casefold() not in {"/calendar", "/en/calendar"}:
            continue
        if "programtypes" not in query and not re.search(r"(?:^|&)(?:page|offset|start|cursor|loadmore)=", query):
            continue
        normalized = urlunsplit(("https", parsed.netloc.lower(), parsed.path.rstrip("/") or "/", parsed.query, ""))
        if normalized != base_url and normalized not in urls:
            urls.append(normalized)
    return urls


def discover_academy_series_urls(html: str, base_url: str = ACADEMY_FILMS_URL) -> list[str]:
    parser = parse_html(html)
    candidates = [urljoin(base_url, link.get("href", "")) for link in parser.links]
    candidates.extend(
        unescape(match.group(1)).strip()
        for match in re.finditer(r"<loc[^>]*>(.*?)</loc>", html, re.I | re.S)
    )
    candidates.extend(
        urljoin(base_url, match.group(0))
        for match in re.finditer(
            r"(?:https?://[^\"'<> ]+)?/(?:en/)?programs/series/[A-Za-z0-9%._~:/?#\[\]@!$&'()*+,;=-]+",
            html.replace("\\/", "/"),
        )
    )
    urls: list[str] = []
    for candidate in candidates:
        candidate = urljoin(base_url, candidate).split("#", 1)[0]
        parsed = urlsplit(candidate)
        if parsed.scheme != "https" or parsed.netloc.lower() not in ACADEMY_HOSTS:
            continue
        if not parsed.path.rstrip("/").startswith(("/programs/series/", "/en/programs/series/")):
            continue
        normalized = urlunsplit(("https", parsed.netloc.lower(), parsed.path.rstrip("/") + "/", "", ""))
        if normalized not in urls:
            urls.append(normalized)
    return urls


def academy_value(document: object, keys: tuple[str, ...]) -> str:
    wanted = {normalize_key(key) for key in keys}
    for record in walk_json(document):
        for key, value in record.items():
            if normalize_key(key) in wanted and isinstance(value, (str, int, float)):
                text = normalize_space(value)
                if text:
                    return text
    return ""


def parse_academy_event(html: str, page_url: str, now: datetime | None = None) -> dict | None:
    """Parse one Academy detail page, accepting only explicitly labelled screenings."""

    current = as_la(now)
    if not urlsplit(page_url).path.rstrip("/").startswith(ACADEMY_DETAIL_PATH_PREFIXES) or not academy_labelled_screening(html):
        return None
    parser = parse_html(html)
    title = next(
        (
            heading["text"] for heading in parser.headings
            if heading.get("tag") == "h1" and heading.get("text") and normalize_key(heading["text"]) != "#"
        ),
        "",
    )
    if not title:
        title = normalize_space(parser.meta.get("og:title", "")).split("|", 1)[0]
    if not title:
        return None
    event_lines = primary_event_lines(parser.lines)
    today = current.replace(hour=0, minute=0, second=0, microsecond=0)
    posted = academy_datetime_candidates(html, parser, today, title=title, visible_lines=event_lines)
    dates = [value for value in posted if value >= current]
    time_label: str | None = None
    ticket_status = ""
    detail_status = "verified-academy-calendar"
    if not dates:
        # Academy's current event detail pages can legitimately publish the
        # screening date before they publish a clock time.  Do not borrow a
        # time from a related card (or suppress a real Screening outright):
        # retain the official date and make the unresolved time explicit.
        # A show that has already started today has a time; it isn't "to be announced".
        started_days = {value.date() for value in posted}
        dates = [value for value in academy_date_only_candidates(parser, current, event_lines) if value.date() not in started_days]
        if not dates:
            return None
        time_label = "Time TBA"
        ticket_status = "details"
        detail_status = "verified-academy-date-only"
    documents = academy_json_documents(html)
    synopsis = academy_value(documents, ("description", "shortDescription", "summary", "synopsis"))
    format_name = academy_value(documents, ("format", "presentationFormat", "filmFormat")) or next(
        (line for line in event_lines if re.search(r"\b(?:35mm|70mm|16mm|DCP|4K DCP|3D DCP)\b", line, re.I)),
        "",
    )
    # Only a labelled year: the first year in the page text is the screening's own date.
    year = academy_value(documents, ("releaseYear", "year", "releaseDate"))
    note_lines = []
    for line in event_lines:
        lowered = normalize_key(line)
        if any(marker in lowered for marker in ("in person", "selected by", "accessible screening", "premiere")):
            note_lines.append(line)
    if time_label:
        note_lines.append("Official time not posted")
    notes = " · ".join(dict.fromkeys(note_lines))[:220]
    image = (absolute_images(parser, page_url) or [""])[0]
    return make_event(
        source_id="academy-museum",
        source_name="Academy Museum of Motion Pictures",
        title=title,
        start_at=dates[0],
        now=current,
        page_url=page_url,
        # Until Academy has posted a time, the event page is the only safe
        # destination.  A generic ticket link can otherwise imply a time is
        # confirmed when it is not.
        ticket_url=page_url if time_label else pick_ticket_url(parser, page_url),
        venue="Academy Museum of Motion Pictures",
        year=year,
        format_name=format_name,
        synopsis=synopsis,
        notes=notes,
        image=image,
        source_page_url=ACADEMY_CALENDAR_URL,
        detail_status=detail_status,
        time_label=time_label,
        ticket_status=ticket_status,
    )


class CachedFetcher:
    """GET HTML with a disk cache and a small inter-request delay."""

    def __init__(
        self,
        cache_dir: Path | None = None,
        ttl_seconds: int = DEFAULT_CACHE_TTL,
        timeout: float = DEFAULT_TIMEOUT,
        request_gap: float = DEFAULT_REQUEST_GAP,
        retries: int = DEFAULT_HTTP_RETRIES,
        retry_max_seconds: float = DEFAULT_RETRY_MAX_SECONDS,
    ) -> None:
        self.cache_dir = cache_dir or CACHE_DIR
        self.ttl_seconds = ttl_seconds
        self.timeout = timeout
        self.request_gap = max(0.0, request_gap)
        self.retries = max(0, retries)
        self.retry_max_seconds = max(0.0, retry_max_seconds)
        self._host_state: dict[str, tuple[threading.Lock, list[float]]] = {}
        self._host_state_lock = threading.Lock()
        self._stats_lock = threading.Lock()
        self.cache_hits = 0
        self.network_requests = 0
        self.stale_pages = 0

    def _path_for(self, url: str) -> Path:
        digest = hashlib.sha256(url.encode("utf-8")).hexdigest()
        return self.cache_dir / f"{digest}.html"

    @staticmethod
    def _retry_after_seconds(value: str | None) -> float | None:
        if not value:
            return None
        try:
            return max(0.0, float(value))
        except (TypeError, ValueError):
            pass
        try:
            retry_at = parsedate_to_datetime(value)
            if retry_at.tzinfo is None:
                retry_at = retry_at.replace(tzinfo=timezone.utc)
            return max(0.0, (retry_at - datetime.now(timezone.utc)).total_seconds())
        except (TypeError, ValueError, OverflowError):
            return None

    def _wait_for_host(self, host: str) -> None:
        with self._host_state_lock:
            state = self._host_state.get(host)
            if state is None:
                state = (threading.Lock(), [0.0])
                self._host_state[host] = state
        host_lock, last_request_state = state
        with host_lock:
            gap = max(self.request_gap, PACED_REQUEST_GAP) if host.removeprefix("www.") in PACED_HOSTS else self.request_gap
            last_request = last_request_state[0]
            now = time.monotonic()
            # last_request holds the next free slot, so waiters queue behind one another
            wait = last_request - now
            last_request_state[0] = max(now, last_request) + gap
        if wait > 0:
            time.sleep(wait)

    def _last_good_page(self, cache_path: Path, error: Exception) -> tuple[str, str, bool]:
        """After a temporary failure, the last copy beats losing the theater's films. Past shows filter out later."""
        if not cache_path.is_file():
            raise error
        with self._stats_lock:
            self.stale_pages += 1
        checked_at = iso_utc(datetime.fromtimestamp(cache_path.stat().st_mtime, timezone.utc))
        return cache_path.read_text(encoding="utf-8", errors="replace"), checked_at, True

    def fetch(self, url: str, force: bool = False) -> tuple[str, str, bool]:
        cache_path = self._path_for(url)
        if not force and cache_path.is_file():
            age = time.time() - cache_path.stat().st_mtime
            if age <= self.ttl_seconds:
                with self._stats_lock:
                    self.cache_hits += 1
                return cache_path.read_text(encoding="utf-8", errors="replace"), iso_utc(datetime.fromtimestamp(cache_path.stat().st_mtime, timezone.utc)), True

        host = urlsplit(url).netloc.lower()
        last_error: Exception | None = None
        for attempt in range(self.retries + 1):
            self._wait_for_host(host)
            request_headers = {
                "User-Agent": USER_AGENT,
                "Accept": "text/html,application/xhtml+xml",
                "Accept-Language": "en-US,en;q=0.8",
                "Accept-Encoding": "gzip",
                "Connection": "close",
            }
            if host.endswith(".veezi.com") or host == "veezi.com":
                if "fmtswb0qqbym3de6c4bbsqj89m" in url:
                    request_headers["Referer"] = "https://thenewbev.com/"
                elif "20xhpa3yt2hhkwt4zjvfcwsaww" in url:
                    request_headers["Referer"] = "https://www.vistatheaterhollywood.com/"
                request_headers.update(
                    {
                        "Sec-Fetch-Dest": "document",
                        "Sec-Fetch-Mode": "navigate",
                        "Sec-Fetch-Site": "cross-site",
                        "Upgrade-Insecure-Requests": "1",
                    }
                )
            request = Request(
                url,
                headers=request_headers,
            )
            if force:
                request.add_header("Cache-Control", "no-cache")
                request.add_header("Pragma", "no-cache")
            with self._stats_lock:
                self.network_requests += 1
            try:
                request_timeout = self.timeout
                if host.endswith(".veezi.com") or host == "veezi.com":
                    request_timeout = max(request_timeout, VEEZI_TIMEOUT)
                elif host in SLOW_SOURCE_HOSTS:
                    # Academy and UCLA can serve a first-party JavaScript
                    # shell or a larger server-rendered program page. Give
                    # only those sources a little more headroom without
                    # slowing every venue crawl.
                    request_timeout = max(request_timeout, SLOW_SOURCE_TIMEOUT)
                with urlopen(request, timeout=request_timeout) as response:
                    raw = response.read(8_000_000)
                    if response.headers.get("Content-Encoding", "").lower() == "gzip":
                        raw = gzip.decompress(raw)
                text = raw.decode("utf-8", errors="replace")
                self.cache_dir.mkdir(parents=True, exist_ok=True)
                cache_path.write_text(text, encoding="utf-8")
                return text, iso_utc(), False
            except HTTPError as error:
                last_error = error
                if error.code not in TRANSIENT_HTTP_STATUS:
                    raise
                if attempt >= self.retries:
                    return self._last_good_page(cache_path, error)
                retry_after = self._retry_after_seconds(error.headers.get("Retry-After"))
                delay = retry_after if retry_after is not None else min(0.25 * (2**attempt), self.retry_max_seconds)
            except (URLError, TimeoutError, OSError) as error:
                last_error = error
                if attempt >= self.retries:
                    return self._last_good_page(cache_path, error)
                delay = min(0.25 * (2**attempt), self.retry_max_seconds)
            if delay > 0:
                time.sleep(min(delay, self.retry_max_seconds))
        if last_error is not None:
            raise last_error
        raise RuntimeError(f"Unable to fetch {url}")


def tmdb_event_lookup_key(event: dict) -> tuple[str, str] | None:
    """Return a deliberately conservative TMDB lookup key for one film.

    TMDB title search is useful artwork enrichment, not an authoritative
    program source. Requiring one release year and rejecting obvious multi-film
    bills prevents a popular but wrong poster from being assigned to a card.
    """

    title = normalize_space(event.get("title", ""))
    year = normalize_space(event.get("year", ""))
    if not title or not TMDB_RELEASE_YEAR_RE.fullmatch(year):
        return None
    if re.search(r"\s(?:/|\||\+)\s", title) or not is_probable_screening_title(title):
        return None
    return normalize_key(title), year


def select_tmdb_movie_match(results: object, title: object, year: object, image_base_url: str = TMDB_IMAGE_BASE_URL) -> dict | None:
    """Select only an exact title-and-year TMDB result with a usable poster."""

    wanted_title = normalize_key(title)
    wanted_year = normalize_space(year)
    if not wanted_title or not TMDB_RELEASE_YEAR_RE.fullmatch(wanted_year) or not isinstance(results, list):
        return None
    for candidate in results:
        if not isinstance(candidate, dict):
            continue
        candidate_titles = {
            normalize_key(candidate.get("title", "")),
            normalize_key(candidate.get("original_title", "")),
        }
        if wanted_title not in candidate_titles:
            continue
        release_date = normalize_space(candidate.get("release_date", ""))
        if release_date[:4] != wanted_year:
            continue
        poster_path = normalize_space(candidate.get("poster_path", ""))
        movie_id = normalize_space(candidate.get("id", ""))
        if not TMDB_POSTER_PATH_RE.fullmatch(poster_path) or not movie_id.isdigit():
            continue
        return {
            "movieId": movie_id,
            "posterUrl": f"{image_base_url.rstrip('/')}/{poster_path.lstrip('/')}",
            "tmdbUrl": f"{TMDB_WEB_MOVIE_URL}/{movie_id}",
        }
    return None


class TmdbArtworkClient:
    """Small cached TMDB search client used only for missing venue artwork."""

    def __init__(
        self,
        *,
        cache_dir: Path | None = None,
        api_key: str | None = None,
        read_access_token: str | None = None,
        cache_ttl: int = TMDB_CACHE_TTL,
        timeout: float = TMDB_TIMEOUT,
        image_base_url: str = TMDB_IMAGE_BASE_URL,
    ) -> None:
        self.cache_dir = cache_dir or CACHE_DIR / "tmdb"
        self.api_key = normalize_space(api_key if api_key is not None else os.environ.get("TMDB_API_KEY", ""))
        self.read_access_token = normalize_space(
            read_access_token if read_access_token is not None else os.environ.get("TMDB_READ_ACCESS_TOKEN", "")
        )
        self.cache_ttl = max(0, cache_ttl)
        self.timeout = max(1.0, timeout)
        self.image_base_url = image_base_url.rstrip("/")
        self.enabled = bool(self.api_key or self.read_access_token)
        self.cache_hits = 0
        self.network_requests = 0
        self._stats_lock = threading.Lock()

    def _cache_path_for(self, title: str, year: str) -> Path:
        digest = hashlib.sha256(f"{normalize_key(title)}:{year}".encode("utf-8")).hexdigest()
        return self.cache_dir / f"tmdb-{digest}.json"

    def _cached_result(self, cache_path: Path, force: bool) -> tuple[bool, dict | None]:
        if force or self.cache_ttl <= 0:
            return False, None
        try:
            if not cache_path.is_file() or time.time() - cache_path.stat().st_mtime > self.cache_ttl:
                return False, None
        except OSError:
            return False, None
        try:
            payload = json.loads(cache_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return False, None
        if not isinstance(payload, dict) or "result" not in payload:
            return False, None
        result = payload.get("result")
        if result is not None and not isinstance(result, dict):
            return False, None
        with self._stats_lock:
            self.cache_hits += 1
        return True, result

    def _store_result(self, cache_path: Path, result: dict | None) -> None:
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        temporary = cache_path.with_name(f".{cache_path.name}.tmp")
        temporary.write_text(json.dumps({"result": result}, ensure_ascii=False), encoding="utf-8")
        temporary.replace(cache_path)

    def lookup(self, title: str, year: str, force: bool = False) -> dict | None:
        if not self.enabled or not TMDB_RELEASE_YEAR_RE.fullmatch(year):
            return None
        cache_path = self._cache_path_for(title, year)
        cached, cached_result = self._cached_result(cache_path, force)
        if cached:
            return cached_result

        params = {
            "query": title,
            "year": year,
            "include_adult": "false",
            "language": "en-US",
        }
        # A v4 read token is preferred when both credential types are present;
        # otherwise support the conventional v3 API key without exposing it to
        # the browser or catalog payload.
        headers = {
            "User-Agent": "Rerun/0.5 (poster fallback)",
            "Accept": "application/json",
        }
        if self.read_access_token:
            headers["Authorization"] = f"Bearer {self.read_access_token}"
        else:
            params["api_key"] = self.api_key
        request = Request(f"{TMDB_SEARCH_MOVIE_URL}?{urlencode(params)}", headers=headers)
        with self._stats_lock:
            self.network_requests += 1
        try:
            with urlopen(request, timeout=self.timeout) as response:
                payload = json.loads(response.read(1_000_000).decode("utf-8", errors="replace"))
        except HTTPError as error:
            # Do not include a request URL here: v3 keys live in its query
            # string and source diagnostics are public through the site API.
            raise RuntimeError(f"TMDB API HTTP {error.code}") from None
        except (URLError, TimeoutError, OSError, ValueError, json.JSONDecodeError):
            raise RuntimeError("TMDB API request failed") from None
        if not isinstance(payload, dict):
            raise RuntimeError("TMDB API returned an invalid response")
        result = select_tmdb_movie_match(payload.get("results"), title, year, self.image_base_url)
        try:
            self._store_result(cache_path, result)
        except OSError:
            # Cache persistence is an optimization; an unwritable disk must
            # never make an otherwise valid live catalog fail.
            pass
        return result


def enrich_missing_tmdb_artwork(
    events: Iterable[dict],
    *,
    client: TmdbArtworkClient | None = None,
    force: bool = False,
    max_lookups: int = TMDB_MAX_LOOKUPS,
) -> tuple[list[dict], dict]:
    """Fill empty artwork fields from exact TMDB movie matches, if configured."""

    enriched = [dict(event) for event in events]
    client = client or TmdbArtworkClient()
    summary = {
        "enabled": bool(getattr(client, "enabled", False)),
        "attempted": 0,
        "matched": 0,
        "skipped": 0,
        "cacheHits": 0,
        "networkRequests": 0,
        "errors": [],
    }
    if not summary["enabled"]:
        return enriched, summary

    results: dict[tuple[str, str], dict | None] = {}
    allowed_lookups = max(0, max_lookups)
    for event in enriched:
        if normalize_space(event.get("image", "")):
            continue
        lookup_key = tmdb_event_lookup_key(event)
        if not lookup_key:
            summary["skipped"] += 1
            continue
        title = normalize_space(event.get("title", ""))
        year = lookup_key[1]
        if lookup_key not in results:
            if summary["attempted"] >= allowed_lookups:
                summary["skipped"] += 1
                continue
            summary["attempted"] += 1
            try:
                results[lookup_key] = client.lookup(title, year, force=force)
            except RuntimeError as error:
                results[lookup_key] = None
                if len(summary["errors"]) < 5:
                    summary["errors"].append(str(error))
        match = results.get(lookup_key)
        if not match:
            continue
        event["image"] = match["posterUrl"]
        event["imageAlt"] = f"Poster art for {title} via TMDB"
        event["imageCredit"] = "Poster supplied by TMDB. This product uses the TMDB API but is not endorsed or certified by TMDB."
        event["imageSource"] = match["tmdbUrl"]
        summary["matched"] += 1

    summary["cacheHits"] = int(getattr(client, "cache_hits", 0))
    summary["networkRequests"] = int(getattr(client, "network_requests", 0))
    return enriched, summary


def parallel_fetch(fetcher: CachedFetcher, urls: Iterable[str], force: bool = False, max_workers: int = 8) -> dict[str, tuple[str, str, bool] | Exception]:
    """Fetch independent detail pages concurrently while retaining one cache.

    Index pages are still fetched serially, but their event/detail pages do not
    depend on one another. Limiting workers and keeping the fetcher's global
    request gap avoids an uncontrolled burst against venue sites.
    """

    unique_urls = list(dict.fromkeys(urls))
    if not unique_urls:
        return {}
    results: dict[str, tuple[str, str, bool] | Exception] = {}
    worker_count = min(max_workers, len(unique_urls))
    executor = ThreadPoolExecutor(max_workers=worker_count, thread_name_prefix="rerun-fetch")
    futures = {executor.submit(fetcher.fetch, url, force): url for url in unique_urls}
    try:
        for future in as_completed(futures):
            url = futures[future]
            try:
                results[url] = future.result()
            except Exception as error:  # keep other source pages useful
                results[url] = error
    finally:
        executor.shutdown(wait=True)
    return results


def parse_html(html: str) -> PageParser:
    parser = PageParser()
    parser.feed(html)
    parser.close()
    return parser


def absolute_images(parser: PageParser, base_url: str) -> list[str]:
    candidates = [parser.meta.get("og:image", ""), parser.meta.get("twitter:image", ""), *parser.images]
    results = []
    for candidate in candidates:
        if not normalize_space(candidate):
            continue
        absolute = urljoin(base_url, candidate)
        if not absolute.startswith(("http://", "https://")):
            continue
        if any(token in absolute.lower() for token in ("logo", "icon", "avatar", "facebook")):
            continue
        if absolute not in results:
            results.append(absolute)
    return results


def pick_ticket_url(parser: PageParser, page_url: str) -> str:
    for link in parser.links:
        href = urljoin(page_url, link.get("href", ""))
        label = normalize_key(link.get("text", ""))
        if "polic" in label or "faq" in href:  # "Ticketing + Admission Policies" is a menu link
            continue
        if href.startswith("https://") and ("ticket" in label or "buy" in label or "veezi" in href.lower()):
            return href
    return page_url


def first_label_value(lines: list[str], labels: Iterable[str]) -> str:
    wanted = {normalize_key(label).rstrip(":") for label in labels}
    for index, line in enumerate(lines):
        key = normalize_key(line).rstrip(":")
        for label in wanted:
            if key.startswith(f"{label}:"):
                value = normalize_space(line.split(":", 1)[1])
                if value:
                    return value
            if key.startswith(f"{label} "):
                value = normalize_space(line[len(label) :].lstrip(" :"))
                if value:
                    return value
        if key in wanted:
            if ":" in line and line.split(":", 1)[0].strip().casefold() in wanted:
                value = normalize_space(line.split(":", 1)[1])
                if value:
                    return value
            for candidate in lines[index + 1 : index + 5]:
                if candidate and normalize_key(candidate).rstrip(":") not in wanted:
                    return candidate
    return ""


def parse_ac_datetime(text: str) -> datetime | None:
    match = AC_DATE_RE.search(text)
    if not match:
        return None
    values = match.groupdict()
    try:
        hour = int(values["hour"]) % 12
        if values["meridiem"].lower().replace(".", "") == "pm":
            hour += 12
        return datetime(
            int(values["year"]),
            MONTHS[values["month"].lower()[:3]],
            int(values["day"]),
            hour,
            int(values["minute"]),
            tzinfo=LA_TZ,
        )
    except (KeyError, TypeError, ValueError):
        return None


def parse_ac_datetimes(text: str) -> list[datetime]:
    values: list[datetime] = []
    for match in AC_DATE_RE.finditer(text):
        parsed = parse_ac_datetime(match.group(0))
        if parsed:
            values.append(parsed)
    return values


def parse_ac_series_datetime(date_text: str, time_text: str) -> datetime | None:
    date_match = AC_DAY_DATE_RE.search(date_text)
    time_match = TIME_RE.search(time_text)
    if not date_match or not time_match:
        return None
    values = date_match.groupdict()
    time_values = time_match.groupdict()
    try:
        hour, minute = parse_time(time_values["hour"], time_values.get("minute") or "0", time_values["meridiem"])
        return datetime(
            int(values["year"]),
            MONTHS[values["month"].lower()[:3]],
            int(values["day"]),
            hour,
            minute,
            tzinfo=LA_TZ,
        )
    except (KeyError, TypeError, ValueError):
        return None


def is_ac_screening_title(title: str) -> bool:
    key = normalize_key(title).rstrip(":")
    return bool(key) and key not in AC_NON_SCREENING_TITLES and key not in GENERIC_SCREENING_TITLES and not key.startswith(("about the ", "programmed by "))


def is_probable_screening_title(title: object) -> bool:
    """Reject generic navigation/card labels before they become events."""

    key = screening_title_key(title)
    return bool(key) and key not in {screening_title_key(value) for value in (*AC_NON_SCREENING_TITLES, *GENERIC_SCREENING_TITLES)}


def screening_identity(event: dict) -> tuple[str, str, str, str]:
    return (
        normalize_key(event.get("city", "")),
        screening_title_key(event.get("venue", "")),
        screening_title_key(event.get("title", "")),
        normalize_space(event.get("startAt", "")),
    )


def event_quality(event: dict) -> tuple[int, int]:
    status = normalize_key(event.get("sourceStatus", ""))
    verified = 2 if status.startswith("verified") else 1 if status else 0
    metadata = sum(bool(normalize_space(event.get(field, ""))) for field in ("director", "year", "format", "synopsis", "notes", "image"))
    return verified, metadata


def has_explicit_showtime(event: dict) -> bool:
    """Return true only for a concrete UI clock, never a date-only placeholder."""

    return bool(re.fullmatch(r"\d{1,2}:\d{2}\s*(?:AM|PM)", normalize_space(event.get("time", "")), re.I))


def screening_day_identity(event: dict) -> tuple[str, str, str, str]:
    """Identity for a date-only fallback against a separately timed listing."""

    return (
        normalize_key(event.get("city", "")),
        screening_title_key(event.get("venue", "")),
        screening_title_key(event.get("title", "")),
        normalize_space(event.get("startAt", ""))[:10],
    )


def deduplicate_events(events: Iterable[dict]) -> list[dict]:
    """Keep exact listings plus one best date-only fallback per screening day."""

    unique: dict[tuple[str, str, str, str], dict] = {}
    for event in events:
        if not is_probable_screening_title(event.get("title", "")):
            continue
        key = screening_identity(event)
        current = unique.get(key)
        if current is None or (
            has_explicit_showtime(event) and not has_explicit_showtime(current)
        ) or (
            has_explicit_showtime(event) == has_explicit_showtime(current)
            and event_quality(event) > event_quality(current)
        ):
            unique[key] = event

    # Egyptian and Academy pages can legitimately publish a date before a
    # clock time. If another official source already has that same venue/title
    # on the same day with a concrete time, retain the timed record only. This
    # prevents an added official source from producing a misleading duplicate
    # while preserving distinct real showtimes on the same day.
    kept: list[dict] = []
    day_representative: dict[tuple[str, str, str, str], int] = {}
    for event in sorted(unique.values(), key=lambda item: item.get("startAt", "")):
        day_key = screening_day_identity(event)
        existing_index = day_representative.get(day_key)
        if existing_index is None:
            day_representative[day_key] = len(kept)
            kept.append(event)
            continue
        existing = kept[existing_index]
        explicit = has_explicit_showtime(event)
        existing_explicit = has_explicit_showtime(existing)
        if explicit and not existing_explicit:
            kept[existing_index] = event
        elif not explicit and existing_explicit:
            continue
        elif not explicit and not existing_explicit and event_quality(event) > event_quality(existing):
            kept[existing_index] = event
        elif explicit and existing_explicit:
            # Both listings have a time and survived exact de-duplication, so
            # they are distinct official showtimes and must remain separate.
            kept.append(event)
    return sorted(kept, key=lambda item: item.get("startAt", ""))


def ac_event_url_date(page_url: str) -> tuple[int, int, int] | None:
    """Read the optional month/day/year suffix from an AC event URL."""

    slug = urlsplit(page_url).path.rstrip("/").rsplit("/", 1)[-1]
    match = AC_EVENT_URL_DATE_RE.search(slug)
    if not match:
        return None
    try:
        year = int(match.group("year"))
        if year < 100:
            year += 2000
        return year, int(match.group("month")), int(match.group("day"))
    except (TypeError, ValueError):
        return None


def ac_event_title_from_url(page_url: str) -> str:
    """Create a conservative fallback title from an AC event URL slug."""

    slug = urlsplit(page_url).path.rstrip("/").rsplit("/", 1)[-1]
    slug = AC_EVENT_URL_DATE_RE.sub("", slug)
    return normalize_space(slug.replace("-", " ").replace("_", " ")).title()


def ac_card_title_matches_event_url(card_title: object, page_url: str) -> bool:
    """Allow a card title to win when AC adds a program suffix to its URL.

    Festival pages often use URLs such as ``she-keeps-me-young-bf-09-25-2026``
    while the visible official card correctly says ``SHE KEEPS ME YOUNG``. The
    suffix identifies the program, not a different film, so it must not create
    a second screening identity. A genuinely mismatched URL still wins below
    to repair shifted card/link associations.
    """

    card_key = slugify(card_title)
    url_key = slugify(ac_event_title_from_url(page_url))
    return bool(card_key and url_key and (card_key == url_key or url_key.startswith(f"{card_key}-")))


def parse_new_bev_date(text: str, default_year: int) -> tuple[int, int, int] | None:
    match = NEW_BEV_DATE_RE.search(text)
    if not match:
        return None
    values = match.groupdict()
    try:
        return int(values.get("year") or default_year), MONTHS[values["month"].lower()[:3]], int(values["day"])
    except (KeyError, TypeError, ValueError):
        return None


def parse_time(hour: str, minute: str, meridiem: str) -> tuple[int, int]:
    value = int(hour) % 12
    if meridiem.lower().replace(".", "") == "pm":
        value += 12
    return value, int(minute or 0)


def infer_genre(title: str, notes: str = "", synopsis: str = "", source: str = "") -> str:
    text = normalize_key(" ".join((title, notes, synopsis, source)))
    if "silent" in text or "live score" in text:
        return "Silent film"
    if "midnight" in text or "11:59" in text or "10:00 pm" in text:
        return "Midnight"
    if "festival" in text:
        return "Festival"
    if "double feature" in text or " / " in title:
        return "Double feature"
    if "cartoon" in text or "animation" in text:
        return "Animation"
    return "Repertory"


def canonical_venue_from_lines(lines: list[str], source_default: str) -> dict:
    known_venues = tuple(sorted(VENUE_CATALOG, key=len, reverse=True))
    # American Cinematheque puts the event's venue in the metadata row directly
    # after the event date/time, e.g. ``Los Feliz 3 | ...``. Restrict the first
    # pass to that local block: the document can also contain global theatre
    # navigation and other program/related-event text mentioning Aero.
    date_index = next((index for index, line in enumerate(lines) if AC_DATE_RE.search(line)), -1)
    metadata_lines = lines[date_index + 1 : date_index + 18] if date_index >= 0 else []
    for line in metadata_lines:
        if "|" not in line:
            continue
        venue_label = line.split("|", 1)[0]
        if any(known in normalize_key(venue_label) for known in known_venues):
            return venue_info(venue_label, source_default)

    # If the metadata row is absent, constrain the fallback to the primary
    # Locations section instead of scanning the entire document.
    locations_index = next((index for index, line in enumerate(lines) if normalize_key(line).rstrip(":") == "locations"), len(lines))
    related_index = next((index for index in range(locations_index + 1, len(lines)) if normalize_key(lines[index]).rstrip(":") in {"related events", "related screenings"}), len(lines))
    for line in lines[locations_index + 1 : related_index]:
        key = normalize_key(line)
        if any(known in key for known in known_venues):
            return venue_info(line, source_default)
    return venue_info(source_default, source_default)


def event_notes(lines: list[str], venue_name: str) -> str:
    for line in lines:
        if normalize_key(venue_name) in normalize_key(line) and "|" in line:
            note = normalize_space(line.split("|", 1)[1])
            if note:
                return note[:220]
    return ""


SYNOPSIS_SOURCE_MAX = 1500  # read this much, so clean_synopsis can drop notices and still end on a whole sentence
SYNOPSIS_MAX = 520
SYNOPSIS_NOTICES = re.compile(r"While our allotment of advance tickets.*?per person\.\s*|\s*_{4,}.*$|\s*We are pleased to invite AMPAS.*$|\s*Picks from the Video Store.*$", re.S)
NOT_PROSE = re.compile(r"(?:in person|guest speaker|director|syndicated|tickets?|note|preserved|print from|programmed|made possible|conversation following)\b", re.I)


def clean_synopsis(text: str) -> str:
    """The film's description without box-office notices, cut at the end of a sentence."""
    text = normalize_space(SYNOPSIS_NOTICES.sub("", normalize_space(text)))
    if len(text) <= SYNOPSIS_MAX:
        return text
    text = text[:SYNOPSIS_MAX]
    sentences = re.match(r".{160,}[.!?][”\"’)]*(?=\s)", text, re.S)
    return sentences.group(0) if sentences else text.rsplit(" ", 1)[0].rstrip(" ,;:—-") + "…"


def first_prose(lines: list[str]) -> str:
    """The first real paragraph of a page whose text also holds menus, credits and ticket rules."""
    return next((line for line in lines if len(line) >= 90 and not NOT_PROSE.match(line)), "")


def show_content(html: str) -> str:
    """The description on a Vidiots or Brain Dead film page, without its credits."""
    block = re.search(r'<div class="show-content">(.*?)</div>', html, re.S)
    paragraphs = re.findall(r"<p[^>]*>(.*?)(?=<p[^>]*>|</p>|$)", block.group(1), re.S) if block else []
    texts = [normalize_space(unescape(re.sub(r"<[^>]+>", "", re.sub(r"<br[^>]*>", " ", part)))) for part in paragraphs]
    return " ".join(part for part in texts if part and not re.match(r"(?:screenwriter|producer|director|cinematograph|composer|editor)s?\b\s*:", part, re.I))


RUNTIME = re.compile(r"run(?:ning)?\s?time:?\s*(?:(\d)\s?h(?:rs?|ours?)?\s*(\d{1,2})?|(\d{2,3})\s*min)", re.I)


def runtime_minutes(html: str) -> int:
    """The film's length, or 0 when the page gives none or several (a double bill, a shorts program)."""
    text = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", re.sub(r"<(script|style)\b.*?</\1>", " ", html, flags=re.S | re.I)))
    found = {int(hours) * 60 + int(minutes or 0) if hours else int(only) for hours, minutes, only in RUNTIME.findall(text)}
    found = found or {int(value) for value in re.findall(r">\s*(\d{2,3}) MINUTES\s*<", html)}
    return found.pop() if len(found) == 1 and 20 <= min(found) <= 500 else 0


def add_runtimes(events: list[dict], fetcher: "CachedFetcher") -> list[dict]:
    """Run times from the film pages this refresh already read. A theater that posts none borrows
    the run time another theater gives for the same title and year."""
    by_page: dict[str, int] = {}
    for url in {event["sourceUrl"] for event in events if event.get("sourceUrl")}:
        try:
            by_page[url] = runtime_minutes(fetcher._path_for(url).read_text(encoding="utf-8", errors="replace"))
        except (AttributeError, OSError):
            by_page[url] = 0
    by_film: dict[tuple[str, str], int] = {}
    film = lambda event: (screening_title_key(event["title"]), event.get("year", ""))
    for event in events:
        length = by_page.get(event.get("sourceUrl"), 0)
        if length and event.get("year", "").isdigit():
            by_film[film(event)] = max(length, by_film.get(film(event), 0))
    return [{**event, "runtime": by_page.get(event.get("sourceUrl"), 0) or by_film.get(film(event), 0)} for event in events]


def synopsis_from_lines(lines: list[str], markers: tuple[str, ...] = ("ABOUT THE FILM:", "ABOUT THE FILMS:")) -> str:
    start = -1
    for index, line in enumerate(lines):
        if normalize_key(line).rstrip(":") in {normalize_key(marker).rstrip(":") for marker in markers}:
            start = index + 1
            break
    if start < 0:
        return ""
    collected: list[str] = []
    for line in lines[start:]:
        if normalize_key(line).startswith(("format:", "distributor:", "country:", "locations", "related events")):
            break
        if line.startswith("###") or line.startswith("##"):
            break
        collected.append(line)
    return normalize_space(" ".join(collected))[:SYNOPSIS_SOURCE_MAX]


def credit_values(lines: list[str]) -> tuple[list[str], list[str], list[str]]:
    """Read inline credits used by American Cinematheque double features."""
    text = normalize_space(" ".join(lines))
    # AC uses entries such as ``MIRAGE, 1965, Dir. Edward Dmytryk, 109 Mins``.
    matches = re.findall(r"\b((?:19|20)\d{2}),\s*(?:Dir\.?|Directed by)\s+([^,.;]+)", text, flags=re.I)
    years = [match[0] for match in matches]
    directors = [normalize_space(match[1]) for match in matches]
    formats = [normalize_space(match) for match in re.findall(r"^FORMAT:\s*([^\n]+)", "\n".join(lines), flags=re.I | re.M)]
    return years, directors, formats


TITLE_FORMAT = re.compile(r"\b(70|35|16)\s?mm\b|\b(4K|DCP)\b", re.I)
# Listings that rarely name a format: the New Beverly projects nearly everything on film, Vidiots mostly digital.
VENUE_DEFAULT_FORMAT = {"New Beverly Cinema": "35mm", "Vidiots": "DCP"}


def screening_format(format_name: str, title: str, venue: str) -> str:
    """A format named in this screening's own title wins; then the listing's; then the venue's usual one."""
    found = list(dict.fromkeys(f"{m.group(1)}mm" if m.group(1) else m.group(2).upper() for m in TITLE_FORMAT.finditer(title)))
    return " / ".join(found) or normalize_space(format_name) or VENUE_DEFAULT_FORMAT.get(venue, "") or "Format not listed"


TITLE_FORMAT_TAIL = re.compile(r"\s+(?:(?:in|on)\s+(?:4K|(?:70|35|16)\s?mm)|(?:70|35|16)\s?mm)!?$", re.I)
CAPS_KEEP = frozenset("JFK THX UHF USA NYC LAFCA UCLA RRR DJ VHS UFO TV LA AFI 3D 4K II III IV VI VII VIII IX XI XII XIII".split())
SMALL_WORDS = frozenset("a an and as at but by for from in of on or the to vs with".split())


def display_title(title: str) -> str:
    """Shouted titles in title case. A lone capital word inside a mixed-case title is left as written."""

    words = title.split(" ")
    shouted = [bool(re.search(r"[A-ZÀ-Þ]", word)) and word == word.upper() for word in words]
    letters = [word for word in words if re.search(r"[A-Za-z]", word)]
    whole = bool(letters) and title == title.upper() and max(len(re.sub(r"[^A-Za-z]", "", word)) for word in letters) >= 3
    result = []
    for index, word in enumerate(words):
        bare = re.sub(r"[^\w]", "", word)
        # shortcut: a lone shouted word under 6 letters stays, it may be an acronym; add a list if titles slip by
        beside = [w for w, loud in zip(words[max(0, index - 1):index + 2], shouted[max(0, index - 1):index + 2]) if loud and w is not word]
        run = len(bare) >= 6 or any(len(re.sub(r"[^\w]", "", w)) >= 2 for w in beside)
        if not shouted[index] or not (whole or run) or bare in CAPS_KEEP or re.fullmatch(r"(?:[A-Z]\.){2,}", word):
            result.append(word)
            continue
        first = index == 0 or not re.search(r"\w", words[index - 1]) or words[index - 1].endswith((":", "/", "?", "!"))
        lowered = word.lower()
        if not first and index < len(words) - 1 and re.sub(r"[^\w]", "", lowered) in SMALL_WORDS:
            result.append(lowered)
        else:
            result.append(re.sub(r"(^|[-/(\"“‘])([^\W\d_])", lambda m: m.group(1) + m.group(2).upper(), lowered))
    return " ".join(result)


def tidy_listing(event: dict) -> dict:
    """What a visitor reads: "PHANTOM THREAD in 70mm" becomes "Phantom Thread" with a 70mm format."""

    title = normalize_space(event.get("title", ""))
    plain = TITLE_FORMAT_TAIL.sub("", title)
    fmt = re.sub(r"\b(\d{2})\s?mm\b", r"\1mm", str(event.get("format") or ""), flags=re.I)
    return {**event, "title": display_title(plain or title), "format": fmt}


FORMAT_WORDS = re.compile(r"\b(?:in\s+)?(?:70|35|16)\s?mm\b|\b(?:4K|DCP)\b", re.I)


def match_key(title: object) -> str:
    """Key for matching a ticketing title to its program page: notes in parentheses, format words,
    apostrophes (straight or curly) and other punctuation dropped."""
    text = re.sub(r"\([^)]*\)", " ", str(title or ""))
    return screening_title_key(FORMAT_WORDS.sub(" ", re.sub(r"['’]", "", text)))


def program_details(details_by_key: dict, title: str) -> dict:
    """Program-page details for a screening title.

    Ticketing lists a double bill as one title ("The Others/The Orphanage") while the program page lists
    each film, so a bill borrows only its program's picture and ticket link, never one film's year or director.
    """
    found = details_by_key.get(match_key(title))
    if found:
        return found
    for part in re.split(r"\s*/\s*", title):
        found = details_by_key.get(match_key(part))
        if found:
            return {key: found[key] for key in ("image", "ticketUrl") if found.get(key)}
    return {}


def looks_like_code(text: str) -> bool:
    """A last check on page text: a stray stylesheet or template must never reach a listing."""
    return bool(re.search(r"[{}]|--wp--|:root\b|</?[a-z][a-z0-9-]*[\s>]", text, re.I))


def clean_director(value: str) -> str:
    """Just the names: some pages run the next spec into this field, or put a sentence in it."""
    text = normalize_space(value)
    text = re.split(r"\s+(?:run ?time|rating|format|starring|screenwriters?|producers?)\s*:", text, maxsplit=1, flags=re.I)[0]
    # shortcut: over 14 words is treated as prose, upgrade if a film ever credits a longer list
    return "" if len(text.split()) > 14 or looks_like_code(text) else text.strip(" ,;")


def make_event(
    *,
    source_id: str,
    source_name: str,
    title: str,
    start_at: datetime,
    now: datetime,
    page_url: str,
    ticket_url: str,
    venue: str,
    director: str = "",
    year: str = "",
    format_name: str = "",
    synopsis: str = "",
    notes: str = "",
    image: str = "",
    source_page_url: str = "",
    detail_status: str = "verified",
    time_label: str | None = None,
    ticket_status: str = "",
) -> dict:
    venue_data = venue_info(venue, source_name)
    local_start = as_la(start_at)
    clean_title = normalize_space(title)
    event_id = f"{source_id}-{slugify(clean_title)}-{slugify(venue_data['name'])}-{local_start.strftime('%Y%m%d-%H%M')}"
    film_synopsis = "" if looks_like_code(synopsis) else clean_synopsis(synopsis)
    notes = "" if looks_like_code(notes) else notes
    genre = infer_genre(clean_title, notes, film_synopsis, source_name)
    if local_start.hour >= 22 and genre == "Repertory":
        genre = "Midnight"
    return {
        "id": event_id,
        "city": "los-angeles",
        "title": clean_title,
        "director": clean_director(director) or "Not listed",
        "year": normalize_space(year) or "—",
        "format": screening_format(format_name, clean_title, venue_data["name"]),
        "venue": venue_data["name"],
        "neighborhood": venue_data["neighborhood"],
        "address": venue_data["address"],
        "distance": venue_data["neighborhood"],
        "date": display_date(local_start, now),
        "dateGroup": date_group(local_start, now),
        "time": time_label if time_label is not None else display_time(local_start),
        "startAt": local_start.isoformat(),
        "genre": genre,
        "color": color_for(clean_title, source_id),
        "image": image,
        "imageAlt": f"Film still for {clean_title} from the {source_name} program page" if image else "",
        "imageCredit": f"Image from {source_name}." if image else "",
        "imageSource": image,
        "synopsis": film_synopsis,
        "notes": notes,
        "ticketUrl": ticket_url or page_url,
        "ticketStatus": ticket_status,
        "sourceUrl": page_url,
        "sourcePageUrl": source_page_url or page_url,
        "sourceId": source_id,
        "sourceName": source_name,
        "sourceLastChecked": iso_utc(),
        "sourceStatus": detail_status,
        "sourceLabel": f"Official · {source_name}",
    }


def parse_american_cinematheque_event(html: str, page_url: str, now: datetime | None = None) -> dict | None:
    if not urlsplit(page_url).path.rstrip("/").startswith("/now-showing/"):
        return None
    parser = parse_html(html)
    lines = parser.lines
    start_at = parse_ac_datetime(parser.text)
    url_date = ac_event_url_date(page_url)
    if url_date:
        matching_dates = [
            candidate
            for candidate in parse_ac_datetimes(parser.text)
            if (candidate.year, candidate.month, candidate.day) == url_date
        ]
        if matching_dates:
            start_at = matching_dates[0]
    title = next((heading["text"] for heading in parser.headings if heading["tag"] == "h1" and heading["text"]), "")
    if not title:
        title = normalize_space(parser.meta.get("og:title", "")).split("|")[0].strip()
    if not start_at or not is_ac_screening_title(title):
        return None
    current = as_la(now)
    if as_la(start_at) <= current:
        return None
    venue_data = canonical_venue_from_lines(lines, "American Cinematheque")
    notes = event_notes(lines, venue_data["name"])
    images = absolute_images(parser, page_url)
    image = images[0] if images else ""
    years, directors, formats = credit_values(lines)
    director = first_label_value(lines, ("DIRECTED BY", "Director")) or " / ".join(dict.fromkeys(directors))
    year = first_label_value(lines, ("RELEASED IN", "Year")) or " / ".join(dict.fromkeys(years))
    format_name = " / ".join(dict.fromkeys(formats)) if len(formats) > 1 else (first_label_value(lines, ("FORMAT", "Format")) or (formats[0] if formats else ""))
    return make_event(
        source_id="american-cinematheque",
        source_name="American Cinematheque",
        title=title,
        start_at=start_at,
        now=current,
        page_url=page_url,
        ticket_url=pick_ticket_url(parser, page_url),
        venue=venue_data["name"],
        director=director,
        year=year,
        format_name=format_name,
        synopsis=synopsis_from_lines(lines),
        notes=notes,
        image=image,
        detail_status="verified",
    )


def discover_american_cinematheque_urls(html: str, base_url: str = AC_NOW_SHOWING_URL) -> list[str]:
    """Find AC event and active-program pages in server-rendered HTML.

    The public ``/now-showing/`` route is currently a client-rendered shell,
    while the homepage exposes only a small featured subset. Its active
    ``/series/`` pages contain the complete event list for a program, so they
    travel through the same bounded discovery graph as event pages. Tracking
    parameters are removed to keep one canonical URL in the queue and cache.
    """

    parser = parse_html(html)
    urls: list[str] = []
    for link in parser.links:
        candidate = urljoin(base_url, link.get("href", ""))
        parts = urlsplit(candidate)
        path = parts.path.rstrip("/")
        is_event = path.startswith("/now-showing/") and path != "/now-showing"
        is_series = path.startswith("/series/") and path != "/series"
        if parts.scheme != "https" or not (is_event or is_series):
            continue
        if parts.netloc.lower() not in {"www.americancinematheque.com", "americancinematheque.com"}:
            continue
        canonical = urlunsplit(("https", "www.americancinematheque.com", parts.path.rstrip("/") + "/", "", ""))
        if canonical not in urls:
            urls.append(canonical)
    return urls


def ac_url_for_card(title: str, urls: list[str]) -> str:
    """The URL that names this card's film. Several films share a date, so a date alone never picks one."""

    words = set(slugify(re.sub(r"['’]", "", title)).split("-")) - {"the", "a", "an", ""}

    def fit(url: str) -> tuple[float, int]:
        url_words = set(slugify(ac_event_title_from_url(url)).split("-"))
        return len(words & url_words) / max(1, len(words)), -len(url_words)

    best = max(urls, key=fit, default="")
    return best if best and fit(best)[0] >= 0.6 else ""


def parse_american_cinematheque_series(html: str, page_url: str, now: datetime | None = None) -> list[dict]:
    """Parse the official series calendar cards as the AC schedule layer.

    Series pages expose each future card in a stable sequence: date, time,
    title, venue metadata, and a link to the detail page. The detail page is
    still useful for artwork and film metadata, but this schedule layer keeps
    a valid screening visible when a single detail page is slow or malformed.
    """

    parser = parse_html(html)
    current = as_la(now)
    event_urls = [
        url
        for url in discover_american_cinematheque_urls(html, page_url)
        if urlsplit(url).path.rstrip("/").startswith("/now-showing/")
    ]
    unused_event_urls = list(event_urls)
    date_indexes = [
        index
        for index, line in enumerate(parser.lines)
        if AC_DAY_DATE_RE.search(line)
    ]
    entries: list[dict] = []
    for card_index, date_index in enumerate(date_indexes):
        next_date_index = date_indexes[card_index + 1] if card_index + 1 < len(date_indexes) else len(parser.lines)
        card_lines = parser.lines[date_index:next_date_index]
        time_line = next((line for line in card_lines[1:5] if TIME_RE.search(line)), "")
        start_at = parse_ac_series_datetime(parser.lines[date_index], time_line)
        if not start_at or start_at <= current:
            continue
        venue_line = next(
            (
                line
                for line in card_lines
                if "|" in line
                and any(known in normalize_key(line.split("|", 1)[0]) for known in VENUE_CATALOG)
            ),
            "",
        )
        if not venue_line:
            continue
        card_keys = {normalize_key(line) for line in card_lines}
        local_titles = [
            heading["text"]
            for heading in parser.headings
            if heading["tag"] in {"h2", "h3", "h4"}
            and is_ac_screening_title(heading["text"])
            and normalize_key(heading["text"]) in card_keys
        ]
        # A card takes the URL that names its film. With no match it links to the
        # series page: another film's URL would send people to the wrong show.
        title = local_titles[0] if local_titles else ""
        day = f"-{start_at:%m-%d-%Y}"
        same_day = [
            url
            for url in unused_event_urls
            if ac_event_url_date(url) == (start_at.year, start_at.month, start_at.day) or day in url
        ]
        undated = [url for url in unused_event_urls if ac_event_url_date(url) is None]
        if title:
            page = ac_url_for_card(title, same_day) or ac_url_for_card(title, undated) or page_url
        else:
            page = same_day[0] if len(same_day) == 1 else page_url
            title = ac_event_title_from_url(page) if page != page_url else ""
        if page in unused_event_urls:
            unused_event_urls.remove(page)
        if not title:
            continue
        entries.append(
            {
                "title": title,
                "startAt": start_at,
                "venue": venue_info(venue_line.split("|", 1)[0], "American Cinematheque")["name"],
                "notes": event_notes(card_lines, venue_line.split("|", 1)[0]),
                "pageUrl": page,
                "sourcePageUrl": page_url,
            }
        )
    return entries


EGYPTIAN_HOSTS = {"egyptiantheatre.com", "www.egyptiantheatre.com"}
EGYPTIAN_DATE_RE = re.compile(
    rf"\b(?:(?:Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday|{DAY_NAMES})\.?[,]?\s+)?"
    rf"(?P<month>{MONTH_PATTERN_SHORT})\.?\s+(?P<day>\d{{1,2}})(?:st|nd|rd|th)?(?:[,]?\s*(?P<year>20\d{{2}}))?\b",
    re.I,
)
EGYPTIAN_SERIES_YEAR_RE = re.compile(r"-(20\d{2})/?$", re.I)


def _egyptian_normalize_url(value: str, base_url: str) -> str:
    parsed = urlsplit(urljoin(base_url, unescape(value).strip()).split("#", 1)[0])
    if parsed.scheme != "https" or parsed.netloc.lower() not in EGYPTIAN_HOSTS:
        return ""
    return urlunsplit(("https", "www.egyptiantheatre.com", parsed.path, parsed.query, ""))


def discover_egyptian_sitemap_urls(html: str, base_url: str) -> list[str]:
    """Return child sitemap URLs published by the Egyptian Theatre site."""

    urls: list[str] = []
    for match in re.finditer(r"<loc[^>]*>(.*?)</loc>", html, re.I | re.S):
        candidate = _egyptian_normalize_url(match.group(1), base_url)
        if not candidate or candidate in urls:
            continue
        path = urlsplit(candidate).path.casefold()
        if "sitemap" in path or path.endswith((".xml", ".xml.gz")):
            urls.append(candidate)
    return urls


def discover_egyptian_screening_urls(html: str, base_url: str = EGYPTIAN_HOME_URL) -> list[str]:
    """Find Egyptian Theatre film and screening-event pages from official HTML."""

    parser = parse_html(html)
    candidates = [urljoin(base_url, link.get("href", "")) for link in parser.links]
    candidates.extend(
        unescape(match.group(1)).strip()
        for match in re.finditer(r"<loc[^>]*>(.*?)</loc>", html, re.I | re.S)
    )
    candidates.extend(
        urljoin(base_url, match.group(0))
        for match in re.finditer(
            r"(?:https?://[^\"'<> ]+)?/(?:film|event)/[A-Za-z0-9%._~:/?#\[\]@!$&'()*+,;=-]+",
            html.replace("\\/", "/"),
            re.I,
        )
    )
    urls: list[str] = []
    for candidate in candidates:
        normalized = _egyptian_normalize_url(candidate, base_url)
        if not normalized:
            continue
        parsed = urlsplit(normalized)
        path = parsed.path.rstrip("/")
        if not path.casefold().startswith(("/film/", "/event/")):
            continue
        canonical = urlunsplit(("https", "www.egyptiantheatre.com", path + "/", "", ""))
        if canonical not in urls:
            urls.append(canonical)
    return urls


def discover_egyptian_series_urls(html: str, base_url: str = EGYPTIAN_SERIES_URL) -> list[str]:
    """Find the Egyptian Theatre's active program/series pages."""

    parser = parse_html(html)
    candidates = [urljoin(base_url, link.get("href", "")) for link in parser.links]
    candidates.extend(
        unescape(match.group(1)).strip()
        for match in re.finditer(r"<loc[^>]*>(.*?)</loc>", html, re.I | re.S)
    )
    candidates.extend(
        urljoin(base_url, match.group(0))
        for match in re.finditer(
            r"(?:https?://[^\"'<> ]+)?/series/[A-Za-z0-9%._~:/?#\[\]@!$&'()*+,;=-]+",
            html.replace("\\/", "/"),
            re.I,
        )
    )
    urls: list[str] = []
    for candidate in candidates:
        normalized = _egyptian_normalize_url(candidate, base_url)
        if not normalized:
            continue
        parsed = urlsplit(normalized)
        path = parsed.path.rstrip("/")
        if path.casefold() == "/series" or not path.casefold().startswith("/series/"):
            continue
        canonical = urlunsplit(("https", "www.egyptiantheatre.com", path + "/", "", ""))
        if canonical not in urls:
            urls.append(canonical)
    return urls


def prioritize_egyptian_series_urls(urls: Iterable[str], now: datetime) -> list[str]:
    """Prefer current/future Egyptian program pages over archival series."""

    current_year = as_la(now).year
    ranked: list[tuple[int, int, int, str]] = []
    for index, page_url in enumerate(dict.fromkeys(urls)):
        match = EGYPTIAN_SERIES_YEAR_RE.search(urlsplit(page_url).path)
        year = int(match.group(1)) if match else None
        if year is not None and year < current_year:
            continue
        rank = 0 if year == current_year else 1 if year is not None else 2
        ranked.append((rank, year or 9999, index, page_url))
    ranked.sort(key=lambda value: value[:3])
    return [page_url for _, _, _, page_url in ranked]


def egyptian_date_parts(value: object, current: datetime) -> tuple[int, int, int] | None:
    """Parse Egyptian Theatre's displayed date, inferring only a nearby year."""

    text = normalize_space(value)
    if not text or "last shown" in normalize_key(text):
        return None
    match = EGYPTIAN_DATE_RE.search(text)
    if not match:
        return None
    values = match.groupdict()
    try:
        month = MONTHS[values["month"].lower()[:3]]
        day = int(values["day"])
        year = int(values.get("year") or current.year)
        candidate = datetime(year, month, day, tzinfo=LA_TZ)
        # A new program page commonly omits the year.  If its month/day has
        # already passed by a full season, it denotes the next calendar year;
        # a date from the immediately preceding days remains past and is
        # correctly filtered below.
        if not values.get("year") and candidate.date() < current.date() and (current.date() - candidate.date()).days > 90:
            year += 1
        return year, month, day
    except (KeyError, TypeError, ValueError):
        return None


def egyptian_datetime_candidates(lines: Iterable[str], now: datetime) -> list[tuple[datetime, bool]]:
    """Return future Egyptian dates, keeping an explicit time flag per date."""

    current = as_la(now)
    candidates: dict[str, tuple[datetime, bool]] = {}
    visible_lines = [normalize_space(line) for line in lines if normalize_space(line)]
    for index, line in enumerate(visible_lines):
        date_parts = egyptian_date_parts(line, current)
        if not date_parts:
            continue
        time_match = TIME_RE.search(line)
        if not time_match:
            # The site sometimes renders the clock in a sibling element. Keep
            # the search local to this event header so an adjacent card cannot
            # donate an unrelated showtime.
            for nearby in [*visible_lines[max(0, index - 2):index], *visible_lines[index + 1:index + 4]]:
                if TIME_RE.search(nearby):
                    time_match = TIME_RE.search(nearby)
                    break
        year, month, day = date_parts
        try:
            if time_match:
                hour, minute = parse_time(
                    time_match.group("hour"),
                    time_match.group("minute") or "0",
                    time_match.group("meridiem"),
                )
                candidate = datetime(year, month, day, hour, minute, tzinfo=LA_TZ)
                if candidate <= current:
                    continue
                key = candidate.isoformat()
                candidates[key] = (candidate, True)
            else:
                candidate = datetime(year, month, day, 12, 0, tzinfo=LA_TZ)
                if candidate.date() < current.date():
                    continue
                key = candidate.date().isoformat()
                # An explicit time for the same date always outranks TBA.
                existing = candidates.get(key)
                if not existing or not existing[1]:
                    candidates[key] = (candidate, False)
        except ValueError:
            continue
    return sorted(candidates.values(), key=lambda value: value[0])


def egyptian_screening_page(parser: PageParser, page_url: str) -> bool:
    """Accept films, plus event pages that explicitly describe a screening."""

    path = urlsplit(page_url).path.casefold().rstrip("/")
    if path.startswith("/film/"):
        return True
    if not path.startswith("/event/"):
        return False
    text = normalize_key(" ".join(primary_event_lines(parser.lines)))
    return any(marker in text for marker in ("screening", "film", "feature", "movie", "cinema"))


def egyptian_header_dates(lines: list[str], title: str, now: datetime) -> list[tuple[datetime, bool]]:
    """The date printed just above the film's title, or [] when the page has none there.

    Anything else on the page can name another date: a series banner ("on Netflix December 23") used to win.
    """

    current = as_la(now)
    key = screening_title_key(title)
    end = next((index for index, line in enumerate(lines) if index and screening_title_key(line) == key), 0)
    for line in reversed(lines[1:end]):
        if not egyptian_date_parts(line, current):
            continue
        dates = [egyptian_date_parts(match.group(0), current) for match in EGYPTIAN_DATE_RE.finditer(line)]
        days = [datetime(*parts, 12, tzinfo=LA_TZ) for parts in dates if parts]
        if len(days) == 2 and " - " in line and days[0].date() < current.date() <= days[1].date():
            return [(current.replace(hour=12, minute=0, second=0, microsecond=0), False)]  # mid-run: playing today
        return egyptian_datetime_candidates([line], current)
    return []


def parse_egyptian_event(html: str, page_url: str, now: datetime | None = None) -> dict | None:
    """Normalize one official Egyptian Theatre film/screening page."""

    current = as_la(now)
    parser = parse_html(html)
    if not egyptian_screening_page(parser, page_url):
        return None
    event_lines = primary_event_lines(parser.lines)
    if "last shown" in normalize_key(" ".join(event_lines[:8])):
        return None
    title = next(
        (heading["text"] for heading in parser.headings if heading.get("tag") == "h1" and heading.get("text")),
        normalize_space(parser.meta.get("og:title", "")).split("|", 1)[0],
    )
    title = re.sub(r"^The Egyptian Theatre\s+[-–|]\s+", "", normalize_space(title), flags=re.I)
    if not title or not is_probable_screening_title(title):
        return None
    dates = egyptian_header_dates(event_lines, title, current) or egyptian_datetime_candidates(event_lines, current)
    if not dates:
        return None
    start_at, has_time = dates[0]
    time_label = None if has_time else "Time TBA"
    notes = " · ".join(
        dict.fromkeys(
            line
            for line in event_lines[:18]
            if any(marker in normalize_key(line) for marker in ("q&a", "in conversation", "introduction", "premiere", "live performance"))
        )
    )[:220]
    if time_label:
        notes = " · ".join(filter(None, (notes, "Official time not posted")))[:220]
    return make_event(
        source_id="egyptian-theatre",
        source_name="Egyptian Theatre",
        title=title,
        start_at=start_at,
        now=current,
        page_url=page_url,
        ticket_url=page_url if time_label else pick_ticket_url(parser, page_url),
        venue="Egyptian Theatre",
        director=first_label_value(event_lines, ("DIRECTOR", "DIRECTED BY")),
        year=first_label_value(event_lines, ("YEAR", "RELEASED IN")),
        format_name=first_label_value(event_lines, ("FORMAT",)),
        synopsis=synopsis_from_lines(event_lines, ("SYNOPSIS", "ABOUT THE FILM", "ABOUT THE FILMS")),
        notes=notes,
        image=(absolute_images(parser, page_url) or [""])[0],
        source_page_url=EGYPTIAN_HOME_URL,
        detail_status="verified-egyptian-theatre-date-only" if time_label else "verified-egyptian-theatre",
        time_label=time_label,
        ticket_status="details" if time_label else "",
    )


def parse_new_beverly_schedule(html: str, page_url: str = NEW_BEV_SCHEDULE_URL, now: datetime | None = None) -> list[dict]:
    parser = parse_html(html)
    current = as_la(now)
    year_match = re.search(rf"\b(?:{MONTH_PATTERN})\s+(20\d{{2}})\b", parser.text, re.I)
    default_year = int(year_match.group(1)) if year_match else current.year
    candidates: list[tuple[str, str]] = []
    for link in parser.links:
        text = normalize_space(link.get("text", ""))
        href = urljoin(page_url, link.get("href", ""))
        if urlsplit(href).scheme == "https" and urlsplit(href).netloc.lower() in {"thenewbev.com", "www.thenewbev.com"} and "/program/" in urlsplit(href).path and NEW_BEV_DATE_RE.search(text):
            candidates.append((text, href))
    if not candidates:
        candidates = [
            (line, page_url)
            for line in parser.lines
            if NEW_BEV_DATE_RE.search(line) and TIME_RE.search(line)
        ]

    results: list[dict] = []
    seen: set[tuple[str, str, str]] = set()
    for entry_text, href in candidates:
        date_match = NEW_BEV_DATE_RE.search(entry_text)
        if not date_match:
            continue
        parsed_date = parse_new_bev_date(entry_text, default_year)
        if not parsed_date:
            continue
        tail = entry_text[date_match.end() :]
        tail = re.split(r"\bMore\s+Info\b", tail, maxsplit=1, flags=re.I)[0]
        times = list(TIME_RE.finditer(tail))
        if not times:
            continue
        title_blob = normalize_space(tail[times[-1].end() :]).strip(" /|·")
        title_parts = [normalize_space(part).strip(" /|·") for part in re.split(r"\s+/\s+", title_blob) if normalize_space(part)]
        if len(times) == 1:
            title_parts = [title_blob]
        elif len(title_parts) != len(times):
            if len(title_parts) > len(times):
                title_parts = title_parts[: len(times) - 1] + [" / ".join(title_parts[len(times) - 1 :])]
            else:
                # Do not repeat a title to fill an ambiguous multi-time row.
                # This fallback is used only if Veezi is unavailable, and a
                # missing title boundary is safer to omit than to turn a
                # neighbouring program's showtime into this film's listing.
                continue
        for index, time_match in enumerate(times):
            title = title_parts[index] if index < len(title_parts) else title_parts[-1]
            if not title or not is_probable_screening_title(title):
                continue
            hour, minute = parse_time(time_match.group("hour"), time_match.group("minute"), time_match.group("meridiem"))
            try:
                start_at = datetime(parsed_date[0], parsed_date[1], parsed_date[2], hour, minute, tzinfo=LA_TZ)
            except ValueError:
                continue
            if start_at <= current:
                continue
            key = (href, normalize_key(title), start_at.isoformat())
            if key in seen:
                continue
            seen.add(key)
            results.append(
                {
                    "title": title,
                    "startAt": start_at,
                    "pageUrl": href,
                    "scheduleUrl": page_url,
                    "notes": "Midnight show" if hour >= 23 else "",
                }
            )
    unique_results: dict[tuple[str, str], dict] = {}
    for result in results:
        key = (screening_title_key(result.get("title", "")), result["startAt"].isoformat())
        unique_results.setdefault(key, result)
    return list(unique_results.values())


def _section_for_title(lines: list[str], title: str, all_titles: list[str]) -> list[str]:
    wanted = normalize_key(title)
    title_keys = {normalize_key(candidate) for candidate in all_titles if candidate}
    possible = [index for index, line in enumerate(lines) if normalize_key(line) == wanted]
    for index in reversed(possible):
        section = lines[index + 1 : index + 70]
        end = len(section)
        for offset, line in enumerate(section):
            if offset > 0 and normalize_key(line) in title_keys:
                end = offset
                break
        section = section[:end]
        if any(normalize_key(line).rstrip(":") in {"director", "year", "format"} for line in section):
            return section
    return []


def _detail_synopsis(section: list[str]) -> str:
    if not section:
        return ""
    stop = len(section)
    labels = {"director", "year", "format", "rated", "country", "running time"}
    for index, line in enumerate(section):
        if normalize_key(line).rstrip(":") in labels:
            stop = index
            break
    noise = {"buy tickets", "view trailer"}
    prose = [line for line in section[:stop] if normalize_key(line) not in noise]
    return normalize_space(" ".join(prose))[:SYNOPSIS_SOURCE_MAX]


def parse_new_beverly_detail(html: str, page_url: str) -> dict:
    parser = parse_html(html)
    headings = [heading["text"] for heading in parser.headings if heading["text"]]
    film_titles = []
    for heading in headings:
        if heading in {"Special Event", "Double Feature", "Friday Matinee", "Cartoon Club", "Midnight Show"}:
            continue
        if normalize_key(heading).startswith(("upcoming showtimes", "new beverly")):
            continue
        if heading not in film_titles and len(heading) > 2:
            film_titles.append(heading)
    # h2 headings are the film sections; h3 entries are a useful fallback.
    h2_titles = [heading["text"] for heading in parser.headings if heading["tag"] == "h2" and heading["text"]]
    if h2_titles:
        film_titles = []
        for title in h2_titles:
            if normalize_key(title).startswith(("upcoming showtimes", "new beverly")):
                continue
            if title not in film_titles:
                film_titles.append(title)
    films = []
    lines = parser.lines
    for title in film_titles:
        section = _section_for_title(lines, title, film_titles)
        films.append(
            {
                "title": title,
                "director": first_label_value(section, ("Director", "Directed by")),
                "year": first_label_value(section, ("Year", "Released in")),
                "format": first_label_value(section, ("Format",)),
                "synopsis": _detail_synopsis(section),
            }
        )
    images = absolute_images(parser, page_url)
    ticket_url = pick_ticket_url(parser, page_url)
    return {
        "films": films,
        "ticketUrl": ticket_url,
        "image": images[0] if images else "",
        "images": images,
        "pageUrl": page_url,
    }


VIDIOTS_DATE_RE = re.compile(
    rf"\b(?:(?:Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday|{DAY_NAMES})\.?[,]?\s+)?"
    rf"(?P<month>{MONTH_PATTERN_SHORT})\.?\s+(?P<day>\d{{1,2}})(?:st|nd|rd|th)?"
    rf"(?:[,]?\s*(?P<year>20\d{{2}}))?\b",
    re.I,
)
VIDIOTS_NUMERIC_DATE_RE = re.compile(r"\b(?P<month>\d{1,2})/(?P<day>\d{1,2})(?:/(?P<year>20\d{2}))?\b")
VIDIOTS_SHOWTIME_STOP_MARKERS = frozenset(
    {
        *DETAIL_CONTENT_STOP_MARKERS,
        "related movies",
        "more from vidiots",
        "other films",
        "similar films",
        "recommended",
    }
)


def parse_vidiots_date(text: str, current: datetime) -> tuple[int, int, int] | None:
    match = VIDIOTS_DATE_RE.search(text) or VIDIOTS_NUMERIC_DATE_RE.search(text)
    if not match:
        return None
    values = match.groupdict()
    try:
        month_value = values["month"]
        month = int(month_value) if month_value.isdigit() else MONTHS[month_value.lower()[:3]]
        year = int(values.get("year") or (current.year + 1 if month < current.month else current.year))
        return year, month, int(values["day"])
    except (AttributeError, KeyError, TypeError, ValueError):
        return None


def _ticket_links_by_time(links: Iterable[dict], base_url: str) -> list[dict]:
    """Keep ticket anchors that expose a matching showtime label."""

    results: list[dict] = []
    for link in links:
        label = normalize_space(link.get("text", ""))
        time_match = TIME_RE.search(label)
        href = urljoin(base_url, link.get("href", ""))
        if not time_match or not href.startswith(("http://", "https://")):
            continue
        hour, minute = parse_time(time_match.group("hour"), time_match.group("minute"), time_match.group("meridiem"))
        results.append({"signature": (hour, minute), "href": href})
    return results


def parse_vidiots_showtimes(
    lines: list[str],
    now: datetime | None = None,
    links: Iterable[dict] | None = None,
    base_url: str = "",
) -> list[dict]:
    """Parse upcoming Vidiots date/time labels from an official movie page."""

    current = as_la(now)
    active_date: tuple[int, int, int] | None = None
    results: list[dict] = []
    seen: set[str] = set()
    ticket_links = _ticket_links_by_time(links or [], base_url)
    used_ticket_links: set[int] = set()
    for raw_line in primary_event_lines(lines, VIDIOTS_SHOWTIME_STOP_MARKERS):
        line = normalize_space(raw_line)
        if not line:
            continue
        parsed_date = parse_vidiots_date(line, current)
        if parsed_date:
            active_date = parsed_date
        if not active_date:
            continue
        notes = ""
        lowered = normalize_key(line)
        for marker, label in (
            ("sold out", "Sold out"),
            ("q&a", "Q&A"),
            ("special guest", "Special guest"),
            ("matinee", "Matinee"),
            ("midnight", "Midnight show"),
        ):
            if marker in lowered:
                notes = label
                break
        for time_match in TIME_RE.finditer(line):
            hour, minute = parse_time(time_match.group("hour"), time_match.group("minute"), time_match.group("meridiem"))
            try:
                start_at = datetime(*active_date, hour, minute, tzinfo=LA_TZ)
            except ValueError:
                continue
            if start_at <= current:
                continue
            key = start_at.isoformat()
            if key in seen:
                continue
            ticket_url = ""
            signature = (hour, minute)
            matching_ticket_index: int | None = None
            for index, ticket_link in enumerate(ticket_links):
                if index in used_ticket_links or ticket_link["signature"] != signature:
                    continue
                matching_ticket_index = index
                ticket_url = ticket_link["href"]
                break
            # When the page exposes labelled ticket buttons, only accept a
            # time that is itself attached to one. This avoids collecting a
            # clock value from a recommendation card or descriptive copy.
            if ticket_links and matching_ticket_index is None:
                continue
            seen.add(key)
            if matching_ticket_index is not None:
                used_ticket_links.add(matching_ticket_index)
            results.append({"startAt": start_at, "notes": notes, "ticketUrl": ticket_url})
    return results


VIDIOTS_SHOWTIME_ITEM = re.compile(
    r'<h2[^>]*>\s*<a[^>]*href="(?P<movie>https://vidiotsfoundation\.org/movies/[^"]+)"[^>]*>(?P<title>[^<]+)</a>'
    r'|<li\s[^>]*data-date="(?P<date>\d+)"[^>]*>\s*<(?:a|span)\b(?P<attributes>[^>]*data-showtime_id[^>]*)>(?P<body>.*?)</li>',
    re.I | re.S,
)


def vidiots_markup_showtimes(html: str, page_url: str = "", now: datetime | None = None) -> list[dict] | None:
    """Upcoming showtimes from Vidiots' own markup, or None when the page has none.

    The visible text lists every date and then every time, so only the markup says which time belongs to which day.
    """

    current = as_la(now)
    if "data-showtime_id" not in html:
        return None
    results: list[dict] = []
    movie, title = page_url, ""
    for match in VIDIOTS_SHOWTIME_ITEM.finditer(html):
        if match.group("movie"):
            movie, title = match.group("movie"), normalize_space(unescape(match.group("title")))
            continue
        clock = TIME_RE.search(match.group("body"))
        if not clock:
            continue
        hour, minute = parse_time(clock.group("hour"), clock.group("minute"), clock.group("meridiem"))
        day = datetime.fromtimestamp(int(match.group("date")), LA_TZ)
        start_at = datetime(day.year, day.month, day.day, hour, minute, tzinfo=LA_TZ)
        if start_at <= current:
            continue
        href = re.search(r'href="(https://[^"]+)"', match.group("attributes"))
        notes = ""
        if "sold-out" in match.group("attributes"):
            notes = "Sold out online, limited walk-ups at the box office" if "walk-up" in match.group("body").lower() else "Sold out"
        results.append({"title": title, "pageUrl": movie, "startAt": start_at, "notes": notes, "ticketUrl": href.group(1) if href else ""})
    return results


def discover_vidiots_movie_urls(html: str, base_url: str = VIDIOTS_URL) -> list[str]:
    """Find official Vidiots movie pages linked from the coming-soon index."""

    parser = parse_html(html)
    urls: list[str] = []
    allowed_hosts = {"vidiotsfoundation.org", "www.vidiotsfoundation.org"}
    for link in parser.links:
        candidate = urljoin(base_url, link.get("href", "")).split("#", 1)[0]
        parsed = urlsplit(candidate)
        path = parsed.path.rstrip("/")
        if parsed.scheme != "https" or parsed.netloc.lower() not in allowed_hosts:
            continue
        if not path.startswith("/movies/") or len(path.split("/")) < 3:
            continue
        if path.casefold() in {"/movies", "/movies/featured", "/movies/search"}:
            continue
        if candidate not in urls:
            urls.append(candidate)
    return urls


def discover_vidiots_traversal_urls(html: str, base_url: str = VIDIOTS_HOME_URL) -> list[str]:
    """Find official upcoming-listing pages to traverse from the homepage."""

    parser = parse_html(html)
    allowed_hosts = {"vidiotsfoundation.org", "www.vidiotsfoundation.org"}
    allowed_paths = {"/coming-soon", "/upcoming-movies"}
    urls: list[str] = []
    for link in parser.links:
        candidate = urljoin(base_url, link.get("href", "")).split("#", 1)[0]
        parsed = urlsplit(candidate)
        if parsed.scheme != "https" or parsed.netloc.lower() not in allowed_hosts:
            continue
        if parsed.path.rstrip("/").casefold() not in allowed_paths:
            continue
        canonical = urlunsplit(("https", "vidiotsfoundation.org", parsed.path.rstrip("/") + "/", "", ""))
        if canonical not in urls:
            urls.append(canonical)
    return urls


def _vidiots_title_from_url(page_url: str) -> str:
    slug = urlsplit(page_url).path.rstrip("/").split("/")[-1]
    return normalize_space(slug.replace("-", " ").replace("_", " ")).title() if slug else ""


def parse_vidiots_listing(html: str, base_url: str = VIDIOTS_URL, now: datetime | None = None) -> list[dict]:
    """Parse Vidiots' index cards when dates and times are server-rendered."""

    current = as_la(now)
    from_markup = vidiots_markup_showtimes(html, now=current)
    if from_markup is not None:
        return [entry for entry in from_markup if entry["title"]]
    parser = parse_html(html)
    links: list[tuple[str, str]] = []
    generic_labels = {"more info", "learn more", "read more", "details", "see details", "tickets", "buy tickets"}
    for link in parser.links:
        page_url = urljoin(base_url, link.get("href", "")).split("#", 1)[0]
        parsed = urlsplit(page_url)
        if parsed.scheme != "https" or parsed.netloc.lower() not in {"vidiotsfoundation.org", "www.vidiotsfoundation.org"}:
            continue
        if not parsed.path.rstrip("/").startswith("/movies/"):
            continue
        title = normalize_space(link.get("text", ""))
        if not title or normalize_key(title) in generic_labels:
            title = _vidiots_title_from_url(page_url)
        if title and (page_url, title) not in links:
            links.append((page_url, title))
    if not links:
        return []

    title_map = {normalize_key(title): (page_url, title) for page_url, title in links}
    active_title: tuple[str, str] | None = None
    active_date: tuple[int, int, int] | None = None
    results: list[dict] = []
    seen: set[tuple[str, str]] = set()
    ticket_links = _ticket_links_by_time(parser.links, base_url)
    used_ticket_links: set[int] = set()
    for raw_line in parser.lines:
        line = normalize_space(raw_line)
        if not line:
            continue
        mapped_title = title_map.get(normalize_key(line))
        if mapped_title:
            active_title = mapped_title
        parsed_date = parse_vidiots_date(line, current)
        if parsed_date:
            active_date = parsed_date
        if not active_title or not active_date:
            continue
        for time_match in TIME_RE.finditer(line):
            hour, minute = parse_time(time_match.group("hour"), time_match.group("minute"), time_match.group("meridiem"))
            try:
                start_at = datetime(*active_date, hour, minute, tzinfo=LA_TZ)
            except ValueError:
                continue
            if start_at <= current:
                continue
            notes = ""
            lowered = normalize_key(line)
            if "sold out" in lowered:
                notes = "Sold out"
            elif "q&a" in lowered:
                notes = "Q&A"
            elif "special guest" in lowered:
                notes = "Special guest"
            elif "matinee" in lowered:
                notes = "Matinee"
            elif "midnight" in lowered:
                notes = "Midnight show"
            page_url, title = active_title
            key = (page_url, start_at.isoformat())
            if key in seen:
                continue
            seen.add(key)
            ticket_url = ""
            signature = (hour, minute)
            for index, ticket_link in enumerate(ticket_links):
                if index in used_ticket_links or ticket_link["signature"] != signature:
                    continue
                used_ticket_links.add(index)
                ticket_url = ticket_link["href"]
                break
            results.append({"title": title, "pageUrl": page_url, "startAt": start_at, "notes": notes, "ticketUrl": ticket_url})
    return results


def parse_vidiots_partner_listing(html: str, base_url: str = VIDIOTS_PARTNER_URL, now: datetime | None = None) -> list[dict]:
    """Parse TeenTix LA's Vidiots partner venue listing as a fallback."""

    current = as_la(now)
    parser = parse_html(html)
    title_map: dict[str, tuple[str, str]] = {}
    for link in parser.links:
        page_url = urljoin(base_url, link.get("href", "")).split("#", 1)[0]
        parsed = urlsplit(page_url)
        title = normalize_space(link.get("text", ""))
        if (
            parsed.scheme == "https"
            and parsed.netloc.lower() in {"la.teentix.org", "www.teentix.org"}
            and parsed.path.startswith("/calendar/event/")
            and title
        ):
            title_map[normalize_key(title)] = (page_url, title)
    if not title_map:
        return []

    active_title: tuple[str, str] | None = None
    active_date: tuple[int, int, int] | None = None
    results: list[dict] = []
    seen: set[tuple[str, str]] = set()
    for raw_line in parser.lines:
        line = normalize_space(raw_line)
        if not line:
            continue
        mapped_title = title_map.get(normalize_key(line))
        if mapped_title:
            active_title = mapped_title
        parsed_date = parse_vidiots_date(line, current)
        if parsed_date:
            active_date = parsed_date
        if not active_title or not active_date:
            continue
        for time_match in TIME_RE.finditer(line):
            hour, minute = parse_time(time_match.group("hour"), time_match.group("minute"), time_match.group("meridiem"))
            try:
                start_at = datetime(*active_date, hour, minute, tzinfo=LA_TZ)
            except ValueError:
                continue
            if start_at <= current:
                continue
            notes = ""
            lowered = normalize_key(line)
            if "sold out" in lowered:
                notes = "Sold out"
            elif "q&a" in lowered:
                notes = "Q&A"
            key = (active_title[0], start_at.isoformat())
            if key in seen:
                continue
            seen.add(key)
            results.append(
                {
                    "title": active_title[1],
                    "pageUrl": active_title[0],
                    "startAt": start_at,
                    "notes": notes,
                }
            )
    return results


def parse_vidiots_movie_detail(html: str, page_url: str, now: datetime | None = None) -> dict:
    """Extract one Vidiots film page and its upcoming showtimes."""

    parser = parse_html(html)
    lines = parser.lines
    ignored = {"coming soon", "upcoming movies", "vidiots", "movies", "showtimes", "tickets"}
    title = next(
        (
            heading["text"]
            for heading in parser.headings
            if heading.get("tag") == "h1"
            and heading.get("text")
            and normalize_key(heading["text"]) not in ignored
        ),
        "",
    )
    if not title:
        title = normalize_space(parser.meta.get("og:title", "")).split("|", 1)[0].strip()
    if not title:
        title = _vidiots_title_from_url(page_url)
    if not title:
        return {"title": "", "showtimes": [], "pageUrl": page_url}

    year_label = first_label_value(lines, ("Year", "Release year", "Released in"))
    year_matches = re.findall(r"(?<!\d)((?:19|20)\d{2})(?!\d)", " ".join(lines))
    section = _section_for_title(lines, title, [title])
    synopsis = show_content(html) or synopsis_from_lines(lines, markers=("ABOUT THE FILM:", "SYNOPSIS:", "SUMMARY:"))
    if not synopsis and section:
        synopsis = _detail_synopsis(section)
    note_lines = []
    for line in lines:
        lowered = normalize_key(line)
        if any(marker in lowered for marker in ("q&a", "special guest", "sold out", "matinee", "midnight", "35mm", "16mm", "dcp")) and len(line) <= 80 and not line.startswith(("*", "Watch trailer", "Dates with", "Format:")) and title not in line and "Vidiots" not in line:
            note_lines.append(line)
    notes = " · ".join(dict.fromkeys(note_lines))[:220]
    from_markup = vidiots_markup_showtimes(html, page_url, now)
    return {
        "title": title,
        "hasSchedule": from_markup is not None,
        "showtimes": from_markup if from_markup is not None else parse_vidiots_showtimes(lines, now, parser.links, page_url),
        "director": first_label_value(lines, ("Director", "Directed by")),
        "year": year_label or (year_matches[-1] if year_matches else ""),
        # the spec line alone: the rest of the page advertises DVDs and other prints
        "format": vista_format_from_text([first_label_value(lines, ("Format",)) or " ".join(lines)]),
        "synopsis": synopsis,
        "notes": notes,
        "ticketUrl": pick_ticket_url(parser, page_url),
        "image": (absolute_images(parser, page_url) or [""])[0],
        "pageUrl": page_url,
    }


def discover_vista_movie_urls(html: str, base_url: str = VISTA_SCHEDULE_URL) -> list[str]:
    """Find the official Vista movie detail pages linked from its schedule."""

    parser = parse_html(html)
    urls: list[str] = []
    for link in parser.links:
        candidate = urljoin(base_url, link.get("href", ""))
        parsed = urlsplit(candidate)
        if parsed.scheme != "https" or parsed.netloc.lower() not in {
            "vistatheaterhollywood.com",
            "www.vistatheaterhollywood.com",
        }:
            continue
        if not parsed.path.startswith("/movies/") or parsed.path.rstrip("/") == "/movies":
            continue
        normalized = candidate.split("#", 1)[0]
        if normalized not in urls:
            urls.append(normalized)
    return urls


VISTA_SESSION_DATE_RE = re.compile(
    rf"^(?:[A-Za-z]+\.?\s+)?(?P<day>\d{{1,2}})(?:st|nd|rd|th)?[,]?\s+(?P<month>{MONTH_PATTERN})(?:\s+(?P<year>20\d{{2}}))?$",
    re.I,
)
VISTA_SESSION_DATE_ALT_RE = re.compile(
    rf"^(?P<month>{MONTH_PATTERN})\s+(?P<day>\d{{1,2}})(?:st|nd|rd|th)?[,]?\s*(?P<year>20\d{{2}})?$",
    re.I,
)
VISTA_SESSION_TIME_RE = re.compile(
    r"^(?P<hour>\d{1,2}):(?P<minute>\d{2})\s*(?P<meridiem>[ap]\.?(?:m)\.?)\s*(?P<status>sold\s+out|bookings\s+closed)?$",
    re.I,
)


def parse_vista_session_date(line: str, current: datetime) -> tuple[int, int, int] | None:
    match = VISTA_SESSION_DATE_RE.fullmatch(normalize_space(line)) or VISTA_SESSION_DATE_ALT_RE.fullmatch(normalize_space(line))
    if not match:
        return None
    values = match.groupdict()
    try:
        month = MONTHS[values["month"].lower()[:3]]
        year = int(values.get("year") or (current.year + 1 if month < current.month else current.year))
        return year, month, int(values["day"])
    except (KeyError, TypeError, ValueError):
        return None


def vista_format_from_text(lines: Iterable[str]) -> str:
    tokens: list[str] = []
    for line in lines:
        for token in re.findall(r"\b(?:35|70|16)mm\b|\b(?:DVD|VHS|DCP|IMAX)\b", line, re.I):
            normalized = token.upper() if token.upper() in {"DVD", "VHS", "DCP", "IMAX"} else token.lower()
            if normalized not in tokens:
                tokens.append(normalized)
    return " / ".join(tokens)


def veezi_posters(html: str, page_url: str) -> dict[str, str]:
    """Film -> poster on a Veezi ticketing page. Small (125px wide), but always the right film."""
    return {
        match_key(unescape(title)): urljoin(page_url, unescape(src))
        for src, title in re.findall(r'<img class="poster" src="([^"]+)" alt="([^"]+)"', html)
    }


def parse_vista_session_feed(html: str, now: datetime | None = None) -> list[dict]:
    """Parse Veezi's canonical Vista session list.

    Veezi exposes each film as a heading followed by one or more date/time
    groups. Unlike the Vista marketing pages, these sessions are the ticketing
    system's current inventory and include sold-out labels and special-format
    descriptions.
    """

    current = as_la(now)
    parser = parse_html(html)
    ignored_titles = {"show times", "sort by date", "sort by film", "double feature"}
    title_map = {
        normalize_key(heading["text"]): heading["text"]
        for heading in parser.headings
        if heading.get("tag") in {"h2", "h3"}
        and heading.get("text")
        and normalize_key(heading["text"]) not in ignored_titles
        and is_probable_screening_title(heading["text"])
        and parse_vista_session_date(heading["text"], current) is None
    }
    current_title = ""
    current_date: tuple[int, int, int] | None = None
    current_notes: list[str] = []
    collecting_notes = False
    results: list[dict] = []
    seen: set[tuple[str, str]] = set()

    for raw_line in parser.lines:
        line = normalize_space(raw_line)
        if not line:
            continue
        date_value = parse_vista_session_date(line, current)
        if date_value:
            current_date = date_value
            collecting_notes = False
            continue
        title = title_map.get(normalize_key(line))
        if title:
            current_title = title
            current_notes = []
            collecting_notes = True
            continue
        time_match = VISTA_SESSION_TIME_RE.fullmatch(line)
        if time_match and current_title and current_date:
            year, month, day = current_date
            hour, minute = parse_time(time_match.group("hour"), time_match.group("minute"), time_match.group("meridiem"))
            try:
                start_at = datetime(year, month, day, hour, minute, tzinfo=LA_TZ)
            except ValueError:
                continue
            if start_at <= current:
                continue
            status = normalize_key(time_match.group("status"))
            sold_out = status == "sold out"
            notes = [*current_notes]
            if sold_out:
                notes.append("Sold out")
            elif status == "bookings closed":
                notes.append("Bookings closed")
            key = (normalize_key(current_title), start_at.isoformat())
            if key in seen:
                continue
            seen.add(key)
            results.append(
                {
                    "title": current_title,
                    "startAt": start_at,
                    "format": vista_format_from_text(current_notes),
                    "notes": " · ".join(dict.fromkeys(notes)),
                    "soldOut": sold_out,
                }
            )
            continue
        if collecting_notes and ("video archives" in normalize_key(line) or vista_format_from_text((line,))):
            current_notes.append(line)

    return results


# Both theaters use the same Veezi session-list structure. Keep the Vista
# name as a compatibility alias for callers and tests while exposing the
# ticketing parser under the provider's generic name for new adapters.
parse_veezi_session_feed = parse_vista_session_feed


FILMFORUM_DATETIME_RE = re.compile(
    rf"(?:date|start date):\s*(?P<month>{MONTH_PATTERN_SHORT})\s+(?P<day>\d{{1,2}}),\s*(?P<year>20\d{{2}})\s+(?P<hour>\d{{1,2}})(?::(?P<minute>\d{{2}}))?\s*(?P<meridiem>[ap]\.?(?:m)\.?)",
    re.I,
)


def parse_filmforum_datetime(value: str) -> datetime | None:
    match = FILMFORUM_DATETIME_RE.search(value)
    if not match:
        return None
    values = match.groupdict()
    try:
        hour, minute = parse_time(values["hour"], values.get("minute") or "0", values["meridiem"])
        return datetime(
            int(values["year"]),
            MONTHS[values["month"].lower()[:3]],
            int(values["day"]),
            hour,
            minute,
            tzinfo=LA_TZ,
        )
    except (KeyError, TypeError, ValueError):
        return None


def parse_ucla_datetime_candidates(
    parser: PageParser,
    current: datetime,
    lines: Iterable[str] | None = None,
) -> list[datetime]:
    """Extract only the current UCLA event's explicit visible date and time."""

    candidates = _academy_visible_datetime_candidates(
        parser,
        primary_event_lines(parser.lines) if lines is None else lines,
    )
    unique: dict[str, datetime] = {}
    for candidate in candidates:
        local = as_la(candidate)
        if local >= current:
            unique[local.isoformat()] = local
    return sorted(unique.values())


def parse_fine_arts_sessions(html: str, now: datetime | None = None) -> list[dict]:
    """Parse Fine Arts' official Veezi schedule using the shared session parser."""

    return parse_veezi_session_feed(html, now)


def discover_filmforum_entries(html: str, base_url: str = FILMFORUM_SCHEDULE_URL) -> list[dict]:
    """Parse Filmforum's schedule cards into canonical date/title entries."""

    parser = parse_html(html)
    lines = parser.lines
    entries: list[dict] = []
    used: set[tuple[str, str]] = set()
    for index, line in enumerate(lines):
        start_at = parse_filmforum_datetime(line)
        if not start_at:
            continue
        title = ""
        for candidate in reversed(lines[max(0, index - 5):index]):
            if normalize_key(candidate).startswith(("date:", "start date:", "location:", "details", "buy tickets")):
                continue
            if is_probable_screening_title(candidate):
                title = candidate
                break
        if not title:
            continue
        location = ""
        for candidate in lines[index + 1:index + 5]:
            if normalize_key(candidate).startswith("location:"):
                location = normalize_space(candidate.split(":", 1)[1])
                break
        page_url = base_url
        title_key = screening_title_key(title)
        for link in parser.links:
            candidate_url = urljoin(base_url, link.get("href", ""))
            parsed = urlsplit(candidate_url)
            link_key = screening_title_key(link.get("text", ""))
            if parsed.netloc.lower() in {"lafilmforum.org", "www.lafilmforum.org"} and (
                link_key == title_key or title_key in link_key
            ):
                page_url = candidate_url.split("#", 1)[0]
                break
        key = (title_key, start_at.isoformat())
        if key in used:
            continue
        used.add(key)
        entries.append(
            {
                "title": title,
                "startAt": start_at,
                "pageUrl": page_url,
                # The schedule contains many independent Buy Tickets links.
                # Do not choose one globally: the detail page is the only
                # reliable association between this program and its DICE/
                # Eventbrite link.
                "ticketUrl": "",
                "location": location,
            }
        )
    return entries


def parse_filmforum_detail(html: str, page_url: str) -> dict:
    parser = parse_html(html)
    title = next(
        (heading["text"] for heading in parser.headings if heading.get("tag") == "h1" and heading.get("text")),
        "",
    )
    formats = []
    for token in re.findall(r"\b(?:35|70|16)mm\b|\b(?:DCP|digital|video)\b", " ".join(parser.lines), re.I):
        token = token.upper() if token.upper() in {"DCP", "DIGITAL", "VIDEO"} else token.lower()
        if token not in formats:
            formats.append(token)
    notes = " · ".join(
        dict.fromkeys(
            line for line in parser.lines
            if any(marker in normalize_key(line) for marker in ("in person", "premiere", "q&a", "introduced by"))
        )
    )[:220]
    return {
        "title": title,
        "year": next((match for match in re.findall(r"(?<!\d)((?:19|20)\d{2})(?!\d)", " ".join(parser.lines)) if int(match) < 2027), ""),
        "format": " / ".join(formats),
        "synopsis": first_prose(parser.lines[1:]),
        "notes": notes,
        "ticketUrl": pick_ticket_url(parser, page_url),
        "image": (absolute_images(parser, page_url) or [""])[0],
    }


OLD_TOWN_GRAPHQL_URL = "https://www.oldtownmusichall.org/graphql"
# The site's own public routing values, the same ones every visitor's browser sends with each request; not a login.
OLD_TOWN_GRAPHQL_HEADERS = {"site-id": "321", "circuit-id": "147", "client-type": "consumer"}
OLD_TOWN_DATES_QUERY = "query { datesWithShowing { value } }"
OLD_TOWN_SHOWINGS_QUERY = (
    "query ($date: String) { showingsForDate(date: $date) { data { id time published private past "
    "movie { name urlSlug synopsis directedBy releaseDate } } } }"
)
OLD_TOWN_NOTE_MARKERS = ("introduction by", "introduced by", "mighty wurlitzer", "sing-along", "live accompaniment")


def old_town_graphql(query: str, variables: dict | None = None, timeout: float = SLOW_SOURCE_TIMEOUT) -> dict:
    """POST one query to Old Town's site feed (its pages load showtimes the same way)."""

    body = json.dumps({"query": query, "variables": variables or {}}).encode("utf-8")
    headers = {"Content-Type": "application/json", "Accept": "application/json", "User-Agent": USER_AGENT, **OLD_TOWN_GRAPHQL_HEADERS}
    with urlopen(Request(OLD_TOWN_GRAPHQL_URL, data=body, headers=headers), timeout=timeout) as response:
        payload = json.loads(response.read().decode("utf-8"))
    problems = payload.get("errors") or ([payload["error"]] if payload.get("error") else [])
    if problems:
        raise RuntimeError(str(problems[0].get("message", "feed error"))[:160])
    return payload.get("data") or {}


def parse_old_town_showings(data: dict, now: datetime | None = None) -> list[dict]:
    """Public, upcoming showings from one showingsForDate answer."""

    current = as_la(now)
    showings: list[dict] = []
    for showing in (data.get("showingsForDate") or {}).get("data") or []:
        movie = showing.get("movie") or {}
        if not showing.get("published") or showing.get("private") or showing.get("past") or not movie.get("name"):
            continue
        try:
            start_at = as_la(datetime.fromisoformat(str(showing.get("time") or "").replace("Z", "+00:00")))
        except ValueError:
            continue
        if start_at <= current:
            continue
        # Synopses read "1940 • Introduction by … • Story • Show begins with … the Mighty Wurlitzer …"
        text = unescape(re.sub(r"<[^>]+>", " ", movie.get("synopsis") or ""))
        parts = [normalize_space(part) for part in text.split("•")]
        parts = [part for part in parts if part and not re.fullmatch(r"(?:18|19|20)\d{2}", part)]
        notes = [part for part in parts if any(marker in part.lower() for marker in OLD_TOWN_NOTE_MARKERS)]
        slug = movie.get("urlSlug") or ""
        showings.append({
            "title": movie["name"],
            "startAt": start_at,
            "pageUrl": f"https://www.oldtownmusichall.org/movie/{slug}/" if slug else OLD_TOWN_HOME_URL,
            "director": movie.get("directedBy") or "",
            "year": str(movie.get("releaseDate") or "")[:4],
            "synopsis": " ".join(part for part in parts if part not in notes)[:SYNOPSIS_SOURCE_MAX],
            "notes": " · ".join(notes)[:220],
        })
    return showings


BRAIN_DEAD_EVENT_DATE_RE = re.compile(
    rf"\b(?:Mon(?:day)?|Tue(?:sday)?|Wed(?:nesday)?|Thu(?:rsday)?|Fri(?:day)?|Sat(?:urday)?|Sun(?:day)?)\.?[,]?\s+(?P<month>{MONTH_PATTERN_SHORT})\.?\s+(?P<day>\d{{1,2}})(?:st|nd|rd|th)?\s*(?:@|at)\s*(?P<hour>\d{{1,2}})(?::(?P<minute>\d{{2}}))?\s*(?P<meridiem>[ap]\.?(?:m)\.?)\b",
    re.I,
)
BRAIN_DEAD_HOSTS = {"studios.wearebraindead.com"}
BRAIN_DEAD_SCREENING_SIGNAL_RE = re.compile(
    r"\b(?:film|movie|screening|documentary|cinema|(?:16|35|70)\s*mm|dcp)\b",
    re.I,
)
BRAIN_DEAD_NON_SCREENING_RE = re.compile(
    r"\b(?:live|concert|dj\b|workshop|synth|dance party|listening party|comedy)\b",
    re.I,
)
BRAIN_DEAD_CURATED_FILM_SERIES_RE = re.compile(r"^chat pile presents:\s+", re.I)
BRAIN_DEAD_DETAIL_STOP_MARKERS = (
    *DETAIL_CONTENT_STOP_MARKERS,
    "film club membership",
    "more movies",
    "more events",
    "recommended",
    "related events in los angeles",
)
MATO_HOSTS = {"ma.to", "www.ma.to"}
MATO_DAY_FIRST_DATE_RE = re.compile(
    rf"\b(?:Mon(?:day)?|Tue(?:sday)?|Wed(?:nesday)?|Thu(?:rsday)?|Fri(?:day)?|Sat(?:urday)?|Sun(?:day)?)\.?[,]?\s*(?P<day>\d{{1,2}})(?:st|nd|rd|th)?\s+(?P<month>{MONTH_PATTERN_SHORT})(?:,?\s*(?P<year>20\d{{2}}))?\b",
    re.I,
)
MATO_24_HOUR_TIME_RE = re.compile(r"\b(?P<hour>[01]?\d|2[0-3]):(?P<minute>[0-5]\d)\b")


def clean_brain_dead_title(value: object) -> str:
    """Remove the venue suffix used on some Brain Dead program cards."""

    return normalize_space(re.sub(r"\s*@\s*brain dead studios\s*$", "", normalize_space(value), flags=re.I))


def parse_brain_dead_programming_datetime(value: object, now: datetime) -> datetime | None:
    """Read Brain Dead's compact no-year program-card date/time label."""

    match = BRAIN_DEAD_EVENT_DATE_RE.search(normalize_space(value))
    if not match:
        return None
    current = as_la(now)
    values = match.groupdict()
    try:
        hour, minute = parse_time(values["hour"], values.get("minute") or "00", values["meridiem"])
        candidate = datetime(
            current.year,
            MONTHS[values["month"].lower()[:3]],
            int(values["day"]),
            hour,
            minute,
            tzinfo=LA_TZ,
        )
        # The public page omits a year.  Around New Year, a card dated many
        # months before the current day belongs to the following calendar year.
        if candidate.date() < current.date() and (current.date() - candidate.date()).days > 180:
            candidate = candidate.replace(year=candidate.year + 1)
        return candidate
    except (KeyError, TypeError, ValueError):
        return None


def is_brain_dead_screening_title(value: object) -> bool:
    """Conservatively classify an unlinked Brain Dead program card."""

    title = normalize_space(value)
    if not title or BRAIN_DEAD_NON_SCREENING_RE.search(title):
        return False
    if BRAIN_DEAD_SCREENING_SIGNAL_RE.search(title):
        return True
    # The official programming page currently labels the Chat Pile film run
    # without the word "film"; each matching card resolves to the Studio's
    # ``/movies/`` section. Keep this exact series marker rather than guessing
    # that every artist-presented event is a screening.
    return bool(BRAIN_DEAD_CURATED_FILM_SERIES_RE.search(title))


def normalize_brain_dead_detail_url(value: object, base_url: str = BRAIN_DEAD_COMING_SOON_URL) -> str:
    """Accept only canonical official Brain Dead movie/special-event pages."""

    raw = unescape(str(value or "")).replace("\\/", "/").strip()
    if not raw:
        return ""
    parsed = urlsplit(urljoin(base_url, raw).split("#", 1)[0])
    if parsed.scheme != "https" or parsed.netloc.lower() not in BRAIN_DEAD_HOSTS:
        return ""
    path = parsed.path.rstrip("/")
    if not path.startswith(("/movies/", "/special_events/")):
        return ""
    return urlunsplit(("https", "studios.wearebraindead.com", path + "/", "", ""))


def brain_dead_detail_kind(page_url: object) -> str:
    """Classify a canonical Brain Dead detail path without guessing by title."""

    path = urlsplit(str(page_url or "")).path.rstrip("/")
    if path.startswith("/movies/"):
        return "movie"
    if path.startswith("/special_events/"):
        return "special-event"
    return ""


def discover_brain_dead_detail_pages(html: str, base_url: str = BRAIN_DEAD_COMING_SOON_URL) -> list[dict]:
    """Discover official movie and special-event URLs from the current slate."""

    parser = parse_html(html)
    candidates = [link.get("href", "") for link in parser.links]
    candidates.extend(
        match.group(0)
        for match in re.finditer(
            r"(?:(?:https?:)?//studios\.wearebraindead\.com)?/(?:movies|special_events)/[^\"'<>\s?#]+",
            html.replace("\\/", "/"),
            re.I,
        )
    )
    pages: list[dict] = []
    seen: set[str] = set()
    for candidate in candidates:
        page_url = normalize_brain_dead_detail_url(candidate, base_url)
        if not page_url or page_url in seen:
            continue
        seen.add(page_url)
        pages.append({"pageUrl": page_url, "kind": brain_dead_detail_kind(page_url)})
    return pages


def is_brain_dead_program_card_screening(title: object, page_url: object = "") -> bool:
    """Use official URL taxonomy before falling back to conservative title clues."""

    kind = brain_dead_detail_kind(page_url)
    if kind == "movie":
        return True
    if kind == "special-event":
        return bool(BRAIN_DEAD_SCREENING_SIGNAL_RE.search(normalize_space(title)))
    return is_brain_dead_screening_title(title)


def parse_brain_dead_programming(html: str, now: datetime | None = None) -> list[dict]:
    """Parse future LA screenings from Brain Dead's official program page.

    The public page intentionally mixes music, workshops, and cinema. An
    official ``/movies/`` URL is definitive and always passes; unlinked cards
    remain deliberately conservative, and special events still need a visible
    film/screening signal.
    """

    current = as_la(now)
    parser = parse_html(html)
    lines = parser.lines
    start = next(
        (index + 1 for index, line in enumerate(lines) if normalize_key(line).rstrip(":") == "upcoming events"),
        0,
    )
    direct_urls: dict[str, str] = {}
    for link in parser.links:
        page_url = normalize_brain_dead_detail_url(link.get("href", ""), BRAIN_DEAD_PROGRAMMING_URL)
        title = clean_brain_dead_title(link.get("text", ""))
        if page_url and title:
            direct_urls.setdefault(normalize_key(title), page_url)

    entries: list[dict] = []
    seen: set[tuple[str, str]] = set()
    for index, line in enumerate(lines[start:], start):
        start_at = parse_brain_dead_programming_datetime(line, current)
        if not start_at or start_at <= current:
            continue
        card_lines = lines[max(start, index - 4):index]
        if not any("los angeles" in normalize_key(candidate) for candidate in card_lines):
            continue
        title = next(
            (
                clean_brain_dead_title(candidate)
                for candidate in reversed(card_lines)
                if "los angeles" not in normalize_key(candidate)
                and normalize_key(candidate).rstrip(":") != "upcoming events"
            ),
            "",
        )
        page_url = direct_urls.get(normalize_key(title), BRAIN_DEAD_PROGRAMMING_URL)
        if not is_brain_dead_program_card_screening(title, page_url):
            continue
        title_key = screening_title_key(title)
        key = (title_key, as_la(start_at).isoformat())
        if not title_key or key in seen:
            continue
        seen.add(key)
        entries.append(
            {
                "title": title,
                "startAt": start_at,
                "pageUrl": page_url,
                "ticketUrl": page_url if page_url != BRAIN_DEAD_PROGRAMMING_URL else BRAIN_DEAD_COMING_SOON_URL,
            }
        )
    return entries


def brain_dead_detail_content_lines(parser: PageParser, title: str) -> list[str]:
    """Keep one Brain Dead detail page's own body, not its site-wide rails."""

    lines = primary_event_lines(parser.lines, BRAIN_DEAD_DETAIL_STOP_MARKERS)
    title_key = screening_title_key(title)
    title_index = next(
        (index for index, line in enumerate(lines) if screening_title_key(line) == title_key),
        0,
    )
    return lines[title_index:]


def parse_brain_dead_detail_showtimes(html: str, lines: list[str], now: datetime) -> list[dict]:
    """Read direct-page event dates, retaining a date-only fallback when needed."""

    current = as_la(now)
    exact: dict[str, datetime] = {}
    date_only: dict[str, datetime] = {}
    for record in walk_json(academy_json_documents(html)):
        candidate = _academy_record_datetime(record)
        if candidate:
            local = as_la(candidate)
            exact.setdefault(local.isoformat(), local)
    for index, line in enumerate(lines):
        candidate = parse_academy_text_datetime(line)
        if candidate:
            local = as_la(candidate)
            exact.setdefault(local.isoformat(), local)
            continue
        date_parts = academy_date_parts(line)
        if not date_parts:
            continue
        matched_time = None
        for nearby in lines[index + 1:index + 4]:
            if not TIME_RE.search(nearby):
                continue
            matched_time = parse_academy_text_datetime(f"{line} {nearby}")
            if matched_time:
                break
        if matched_time:
            local = as_la(matched_time)
            exact.setdefault(local.isoformat(), local)
            continue
        year, month, day = date_parts
        try:
            local = datetime(year, month, day, 12, 0, tzinfo=LA_TZ)
        except ValueError:
            continue
        date_only.setdefault(local.date().isoformat(), local)

    results: list[dict] = []
    if exact:
        for start_at in sorted(exact.values()):
            if start_at > current:
                results.append({"startAt": start_at, "timeLabel": None})
        return results
    for start_at in sorted(date_only.values()):
        if start_at.date() >= current.date():
            results.append({"startAt": start_at, "timeLabel": "Time TBA"})
    return results


def parse_brain_dead_detail(html: str, page_url: str, now: datetime | None = None) -> dict:
    """Parse an official Brain Dead movie or explicitly film-labelled special event."""

    current = as_la(now)
    kind = brain_dead_detail_kind(page_url)
    if not kind:
        return {}
    parser = parse_html(html)
    title = next(
        (heading["text"] for heading in parser.headings if heading.get("tag") == "h1" and heading.get("text")),
        normalize_space(parser.meta.get("og:title", "")).split("|", 1)[0],
    )
    if not title:
        return {}
    lines = brain_dead_detail_content_lines(parser, title)
    if kind == "special-event" and not BRAIN_DEAD_SCREENING_SIGNAL_RE.search(" ".join([title, *lines[:24]])):
        return {}
    showtimes = parse_brain_dead_detail_showtimes(html, lines, current)
    if not showtimes:
        return {}
    formats = []
    for token in re.findall(r"\b(?:35|70|16)mm\b|\b(?:DCP|Digital|Video)\b", " ".join(lines), re.I):
        normalized = token.upper() if token.upper() in {"DCP", "DIGITAL", "VIDEO"} else token.lower()
        if normalized not in formats:
            formats.append(normalized)
    return {
        "title": title,
        "showtimes": showtimes,
        "format": " / ".join(formats),
        "synopsis": show_content(html) or " ".join(lines[1:])[:SYNOPSIS_SOURCE_MAX],
        "notes": " · ".join(
            dict.fromkeys(
                line for line in lines
                if any(marker in normalize_key(line) for marker in ("in person", "q&a", "presented by", "introduced by"))
            )
        )[:220],
        "ticketUrl": pick_ticket_url(parser, page_url),
        "image": (absolute_images(parser, page_url) or [""])[0],
    }


def brain_dead_mato_upcoming_fragment(html: str) -> str:
    """Return only Mato's upcoming cards, never its historical event rail."""

    start_match = re.search(r"upcoming\s+events", html, re.I)
    if not start_match:
        return ""
    remainder = html[start_match.end():]
    end_match = re.search(r"(?:past\s+events|frequently\s+asked\s+questions)", remainder, re.I)
    return remainder[:end_match.start()] if end_match else remainder


def discover_brain_dead_mato_event_urls(html: str, base_url: str = BRAIN_DEAD_MATO_VENUE_URL) -> list[str]:
    """Discover only venue-calendar cards explicitly tagged Film by Mato."""

    parser = parse_html(brain_dead_mato_upcoming_fragment(html))
    urls: list[str] = []
    for link in parser.links:
        label = normalize_key(link.get("text", ""))
        if not re.search(r"\bfilm\b", label):
            continue
        page_url = urljoin(base_url, link.get("href", "")).split("#", 1)[0]
        parsed = urlsplit(page_url)
        if parsed.scheme != "https" or parsed.netloc.lower() not in MATO_HOSTS or not parsed.path.startswith("/event/"):
            continue
        normalized = urlunsplit(("https", "ma.to", parsed.path.rstrip("/"), "", ""))
        if normalized not in urls:
            urls.append(normalized)
    return urls


def parse_brain_dead_mato_event(html: str, page_url: str, now: datetime | None = None) -> dict:
    """Parse a clearly labelled Film event from Brain Dead's Mato venue fallback."""

    current = as_la(now)
    parser = parse_html(html)
    title = next(
        (heading["text"] for heading in parser.headings if heading.get("tag") == "h1" and heading.get("text")),
        "",
    )
    if not title:
        return {}
    lines = primary_event_lines(parser.lines, BRAIN_DEAD_DETAIL_STOP_MARKERS)
    title_index = next((index for index, line in enumerate(lines) if screening_title_key(line) == screening_title_key(title)), 0)
    lines = lines[title_index:]
    start_at = None
    time_label = "Time TBA"
    for index, line in enumerate(lines):
        match = MATO_DAY_FIRST_DATE_RE.search(line)
        if not match:
            continue
        values = match.groupdict()
        try:
            year = int(values.get("year") or current.year)
            candidate = datetime(year, MONTHS[values["month"].lower()[:3]], int(values["day"]), 12, 0, tzinfo=LA_TZ)
        except (KeyError, TypeError, ValueError):
            continue
        if not values.get("year") and candidate.date() < current.date() and (current.date() - candidate.date()).days > 180:
            candidate = candidate.replace(year=candidate.year + 1)
        for nearby in lines[index + 1:index + 4]:
            time_match = MATO_24_HOUR_TIME_RE.search(nearby)
            if not time_match:
                continue
            candidate = candidate.replace(hour=int(time_match.group("hour")), minute=int(time_match.group("minute")))
            time_label = None
            break
        start_at = candidate
        break
    if not start_at:
        return {}
    if (time_label is None and start_at <= current) or (time_label and start_at.date() < current.date()):
        return {}
    return {
        "title": title,
        "startAt": start_at,
        "timeLabel": time_label,
        "synopsis": " ".join(lines[1:])[:SYNOPSIS_SOURCE_MAX],
    }


UCLA_HOSTS = {"cinema.ucla.edu", "www.cinema.ucla.edu"}
UCLA_EVENT_URL_DATE_RE = re.compile(r"-(20\d{2})-(\d{2})-(\d{2})/?$")
UCLA_SERIES_URL_YEAR_RE = re.compile(r"-(20\d{2})/?$", re.I)
UCLA_COMPACT_YEAR_TIME_RE = re.compile(
    r"(20\d{2})(?=\d{1,2}:\d{2}\s*[ap]\.?(?:m)\.?)",
    re.I,
)


def _ucla_normalize_url(value: str, base_url: str) -> str:
    parsed = urlsplit(urljoin(base_url, unescape(value).strip()).split("#", 1)[0])
    if parsed.scheme != "https" or parsed.netloc.lower() not in UCLA_HOSTS:
        return ""
    return urlunsplit(("https", parsed.netloc.lower(), parsed.path, parsed.query, ""))


def ucla_canonical_event_url(value: object) -> str:
    """Return one stable key for the same UCLA event across www/no-www links."""

    normalized = _ucla_normalize_url(str(value or ""), UCLA_EVENTS_URL)
    if not normalized:
        return ""
    parsed = urlsplit(normalized)
    path = parsed.path.rstrip("/")
    if not path.startswith("/events/"):
        return ""
    return urlunsplit(("https", "www.cinema.ucla.edu", path + "/", "", ""))


def merge_ucla_series_detail_event(series_event: dict, detail_event: dict) -> dict:
    """Enrich one series card without creating a second UCLA screening.

    UCLA's series card is the schedule authority because it exposes its exact
    date/time in the server-rendered page. Detail pages are enrichment only:
    their layout can omit a time or parse one differently, but they share the
    same official event URL and must never create a second card.
    """

    merged = dict(series_event)
    placeholder_values = {"", "—", "not listed", "format not listed"}
    for field in ("director", "year", "format", "synopsis", "notes", "image", "imageAlt", "imageCredit", "imageSource"):
        value = detail_event.get(field)
        if normalize_key(value) not in placeholder_values:
            merged[field] = value
    if normalize_space(detail_event.get("ticketUrl", "")):
        merged["ticketUrl"] = detail_event["ticketUrl"]
    if normalize_space(detail_event.get("ticketStatus", "")):
        merged["ticketStatus"] = detail_event["ticketStatus"]
    merged["sourceLastChecked"] = detail_event.get("sourceLastChecked") or series_event.get("sourceLastChecked") or iso_utc()
    merged["sourceStatus"] = "verified-ucla-series-enriched"
    return merged


def discover_ucla_sitemap_urls(html: str, base_url: str) -> list[str]:
    """Return child sitemap URLs from a sitemap index.

    UCLA's calendar is rendered by JavaScript, and the public sitemap may be
    either a URL set or a sitemap index depending on the site's deployment.
    Keep this parser deliberately small and namespace-independent.
    """

    urls: list[str] = []
    for match in re.finditer(r"<loc[^>]*>(.*?)</loc>", html, re.I | re.S):
        candidate = _ucla_normalize_url(match.group(1), base_url)
        if not candidate or candidate in urls:
            continue
        path = urlsplit(candidate).path.lower()
        if "sitemap" in path or path.endswith((".xml", ".xml.gz")):
            urls.append(candidate)
    return urls


def discover_ucla_event_urls(html: str, base_url: str = UCLA_EVENTS_URL) -> list[str]:
    parser = parse_html(html)
    candidates = [urljoin(base_url, link.get("href", "")) for link in parser.links]
    candidates.extend(
        unescape(match.group(1)).strip()
        for match in re.finditer(r"<loc[^>]*>(.*?)</loc>", html, re.I | re.S)
    )
    candidates.extend(
        urljoin(base_url, match.group(0))
        for match in re.finditer(
            r"(?:https?://[^\"'<> ]+)?/events/[A-Za-z0-9%._~:/?#\[\]@!$&'()*+,;=-]+",
            html.replace("\\/", "/"),
        )
    )
    urls: list[str] = []
    for candidate in candidates:
        normalized = _ucla_normalize_url(candidate, base_url)
        if not normalized:
            continue
        parsed = urlsplit(normalized)
        if parsed.path.rstrip("/") in {"/events", "/events/"} or not parsed.path.rstrip("/").startswith("/events/"):
            continue
        normalized = urlunsplit(("https", parsed.netloc.lower(), parsed.path.rstrip("/") + "/", "", ""))
        if normalized not in urls:
            urls.append(normalized)
    return urls


def discover_ucla_series_urls(html: str, base_url: str = UCLA_SERIES_URL) -> list[str]:
    """Find UCLA's server-rendered series pages from HTML or sitemap XML.

    The Archive's public ``/series/`` directory is currently hydrated in the
    browser.  Individual series pages, by contrast, expose their upcoming
    event cards in the initial HTML, so they are a useful first-party schedule
    feed when the general calendar has no cards to parse.
    """

    parser = parse_html(html)
    candidates = [urljoin(base_url, link.get("href", "")) for link in parser.links]
    candidates.extend(
        unescape(match.group(1)).strip()
        for match in re.finditer(r"<loc[^>]*>(.*?)</loc>", html, re.I | re.S)
    )
    candidates.extend(
        urljoin(base_url, match.group(0))
        for match in re.finditer(
            r"(?:https?://[^\"'<> ]+)?/series/[A-Za-z0-9%._~:/?#\[\]@!$&'()*+,;=-]+",
            html.replace("\\/", "/"),
        )
    )
    urls: list[str] = []
    for candidate in candidates:
        normalized = _ucla_normalize_url(candidate, base_url)
        if not normalized:
            continue
        parsed = urlsplit(normalized)
        path = parsed.path.rstrip("/")
        if path == "/series" or not path.startswith("/series/"):
            continue
        normalized = urlunsplit(("https", parsed.netloc.lower(), path + "/", "", ""))
        if normalized not in urls:
            urls.append(normalized)
    return urls


def ucla_labelled_screening(parser: PageParser) -> bool:
    lines = [normalize_key(line) for line in primary_event_lines(parser.lines)]
    return any(
        "screening" in line
        or "family flicks" in line
        or "film archive" in line
        or "film program" in line
        for line in lines
    )


def ucla_event_url_date(page_url: str) -> datetime | None:
    """Read UCLA's canonical event date from its dated event slug when present."""

    match = UCLA_EVENT_URL_DATE_RE.search(urlsplit(page_url).path)
    if not match:
        return None
    try:
        return datetime(int(match.group(1)), int(match.group(2)), int(match.group(3)), tzinfo=LA_TZ)
    except ValueError:
        return None


def prioritize_ucla_event_urls(urls: Iterable[str], now: datetime) -> list[str]:
    """Prefer future dated event URLs before an unbounded historic sitemap."""

    current_date = as_la(now).date()
    unique_urls = list(dict.fromkeys(urls))
    ranked: list[tuple[int, datetime, int, str]] = []
    for index, page_url in enumerate(unique_urls):
        event_date = ucla_event_url_date(page_url)
        if event_date and event_date.date() < current_date:
            continue
        # Dated events are ordered chronologically; non-dated URLs remain as
        # a bounded fallback after them because their schedule cannot be
        # inferred from the URL alone.
        ranked.append((0 if event_date else 1, event_date or datetime.max.replace(tzinfo=LA_TZ), index, page_url))
    ranked.sort(key=lambda value: value[:3])
    return [page_url for _, _, _, page_url in ranked]


def prioritize_ucla_series_urls(urls: Iterable[str], now: datetime) -> list[str]:
    """Keep current/future UCLA series before archival series sitemap URLs."""

    current_year = as_la(now).year
    ranked: list[tuple[int, int, int, str]] = []
    for index, page_url in enumerate(dict.fromkeys(urls)):
        match = UCLA_SERIES_URL_YEAR_RE.search(urlsplit(page_url).path)
        year = int(match.group(1)) if match else None
        if year is not None and year < current_year:
            continue
        rank = 0 if year == current_year else 1 if year is not None else 2
        ranked.append((rank, year or 9999, index, page_url))
    ranked.sort(key=lambda value: value[:3])
    return [page_url for _, _, _, page_url in ranked]


def parse_ucla_series_datetime(lines: list[str], index: int) -> datetime | None:
    """Read a date/time from one UCLA series-card line or its nearby time."""

    date_line = normalize_space(lines[index])
    compact_date_line = UCLA_COMPACT_YEAR_TIME_RE.sub(r"\1 ", date_line)
    candidate = parse_academy_text_datetime(compact_date_line)
    if candidate:
        return candidate
    if not academy_date_parts(date_line):
        return None
    # Some responsive card layouts put the date and time in adjacent elements.
    # Limit the look-ahead to this card so the next screening cannot lend it a
    # showtime.
    for time_line in lines[index + 1:index + 4]:
        if not TIME_RE.search(time_line):
            continue
        candidate = parse_academy_text_datetime(f"{date_line} {time_line}")
        if candidate:
            return candidate
    return None


def parse_ucla_series_events(html: str, page_url: str, now: datetime | None = None) -> list[dict]:
    """Parse exact future event cards from one official UCLA series page."""

    current = as_la(now)
    parser = parse_html(html)
    linked_events: dict[str, tuple[str, str]] = {}
    for link in parser.links:
        event_url = _ucla_normalize_url(link.get("href", ""), page_url)
        if not event_url or not urlsplit(event_url).path.rstrip("/").startswith("/events/"):
            continue
        title = normalize_space(link.get("text", ""))
        if not title or not is_probable_screening_title(title):
            continue
        canonical_url = urlunsplit(
            ("https", urlsplit(event_url).netloc.lower(), urlsplit(event_url).path.rstrip("/") + "/", "", "")
        )
        linked_events.setdefault(normalize_key(title), (title, canonical_url))

    if not linked_events:
        return []

    lines = primary_event_lines(parser.lines)
    series_name = next(
        (heading["text"] for heading in parser.headings if heading.get("tag") == "h1" and heading.get("text")),
        "UCLA Film & Television Archive",
    )
    # A venue is a short label; series prose can also say "in theaters".
    venue = next(
        (line for line in lines if len(line) <= 60 and ("theater" in normalize_key(line) or "theatre" in normalize_key(line))),
        "Billy Wilder Theater",
    )
    image = (absolute_images(parser, page_url) or [""])[0]
    events: list[dict] = []
    seen: set[tuple[str, str]] = set()
    for index in range(len(lines)):
        start_at = parse_ucla_series_datetime(lines, index)
        if not start_at or as_la(start_at) <= current:
            continue
        title = ""
        event_url = ""
        # Event titles are direct links on UCLA's static series cards.  Match
        # only a nearby linked title, rather than guessing from surrounding
        # prose, to keep gallery/nav text out of the calendar.
        for line in reversed(lines[max(0, index - 10):index]):
            linked = linked_events.get(normalize_key(line))
            if linked:
                title, event_url = linked
                break
        if not title or not event_url:
            continue
        key = (screening_title_key(title), as_la(start_at).isoformat())
        if key in seen:
            continue
        seen.add(key)
        next_title_index = next(
            (
                candidate_index
                for candidate_index in range(index + 1, len(lines))
                if normalize_key(lines[candidate_index]) in linked_events
            ),
            min(len(lines), index + 7),
        )
        card_lines = lines[index + 1:next_title_index]
        notes = " · ".join(
            dict.fromkeys(
                line
                for line in card_lines
                if any(marker in normalize_key(line) for marker in ("in person", "guest", "introduced by", "free admission", "first come"))
            )
        )[:220]
        events.append(
            make_event(
                source_id="ucla-film-archive",
                source_name="UCLA Film & Television Archive",
                title=title,
                start_at=start_at,
                now=current,
                page_url=event_url,
                ticket_url=event_url,
                venue=venue,
                format_name=vista_format_from_text(card_lines),
                synopsis=f"Part of the series {series_name}.",
                notes=notes,
                image=image,
                source_page_url=page_url,
                detail_status="verified-ucla-series",
                ticket_status="details",
            )
        )
    return events


def parse_ucla_event(html: str, page_url: str, now: datetime | None = None) -> dict | None:
    current = as_la(now)
    parser = parse_html(html)
    if not urlsplit(page_url).path.rstrip("/").startswith("/events/") or not ucla_labelled_screening(parser):
        return None
    title = next(
        (heading["text"] for heading in parser.headings if heading.get("tag") == "h1" and heading.get("text")),
        normalize_space(parser.meta.get("og:title", "")).split("|", 1)[0],
    )
    if not title:
        return None
    event_lines = primary_event_lines(parser.lines)
    dates = parse_ucla_datetime_candidates(parser, current, event_lines)
    if not dates:
        return None
    venue = next(
        (line for line in event_lines if "theater" in normalize_key(line) or "theatre" in normalize_key(line)),
        "Billy Wilder Theater",
    )
    lines_text = " ".join(event_lines)
    formats = []
    for token in re.findall(r"\b(?:35|70|16)mm\b|\b(?:DCP|Digital|Video)\b", lines_text, re.I):
        normalized = token.upper() if token.upper() in {"DCP", "DIGITAL", "VIDEO"} else token.lower()
        if normalized not in formats:
            formats.append(normalized)
    notes = " · ".join(
        dict.fromkeys(
            line for line in event_lines
            if any(marker in normalize_key(line) for marker in ("in person", "presented by", "free admission", "first come"))
        )
    )[:220]
    return make_event(
        source_id="ucla-film-archive",
        source_name="UCLA Film & Television Archive",
        title=title,
        start_at=dates[0],
        now=current,
        page_url=page_url,
        ticket_url=pick_ticket_url(parser, page_url),
        venue=venue,
        year=first_label_value(parser.lines, ("Year", "Release year")),
        format_name=" / ".join(formats),
        synopsis=first_prose(event_lines[1:]),
        notes=notes,
        image=(absolute_images(parser, page_url) or [""])[0],
        source_page_url=UCLA_EVENTS_URL,
        detail_status="verified-ucla-archive",
    )


VISTA_MONTH_LINE_RE = re.compile(rf"^(?P<month>{MONTH_PATTERN})(?:\s+(?P<year>20\d{{2}}))?$", re.I)
VISTA_DAY_LINE_RE = re.compile(r"^(?P<day>\d{1,2})(?:st|nd|rd|th)?$", re.I)
VISTA_COMBINED_DATE_RE = re.compile(
    rf"\b(?P<month>{MONTH_PATTERN})\s*,?\s*(?P<day>\d{{1,2}})(?:st|nd|rd|th)?(?:,?\s*(?P<year>20\d{{2}}))?\b",
    re.I,
)
VISTA_NUMERIC_DATE_RE = re.compile(r"\b(?P<month>\d{1,2})/(?P<day>\d{1,2})(?:/(?P<year>20\d{2}))?\b")
VISTA_TIME_RE = re.compile(r"(?<!\d)(?P<hour>\d{1,2}):(?P<minute>\d{2})\s*(?P<meridiem>[ap]\.?m\.?)", re.I)


def parse_vista_showtimes(lines: list[str], now: datetime | None = None) -> list[dict]:
    """Parse Vista's month/day blocks into timezone-aware showtimes.

    Vista renders each movie's schedule as a sequence of month, ordinal day,
    and one or more linked time labels.  Keeping the parser line-oriented
    makes it resilient to the site's visual layout and its repeated showtime
    links.
    """

    current = as_la(now)
    month_number: int | None = None
    year = current.year
    day: int | None = None
    pending_note = ""
    last_date_key: tuple[int, int, int] | None = None
    results: list[dict] = []
    seen: set[str] = set()

    for index, raw_line in enumerate(lines):
        line = normalize_space(raw_line)
        if not line:
            continue

        combined = VISTA_COMBINED_DATE_RE.search(line)
        numeric = VISTA_NUMERIC_DATE_RE.search(line)
        month_match = VISTA_MONTH_LINE_RE.fullmatch(line)
        day_match = VISTA_DAY_LINE_RE.fullmatch(line)

        if combined:
            month_name = combined.group("month")
            month_number = MONTHS[month_name.lower()[:3]]
            year = int(combined.group("year") or current.year)
            day = int(combined.group("day"))
        elif numeric:
            month_number = int(numeric.group("month"))
            day = int(numeric.group("day"))
            year = int(numeric.group("year") or current.year)
        elif month_match:
            # The schedule page also has month-tab labels near the top. Only
            # treat a month as active when an ordinal day follows immediately.
            lookahead = lines[index + 1 : index + 4]
            if any(VISTA_DAY_LINE_RE.fullmatch(normalize_space(candidate)) for candidate in lookahead):
                month_number = MONTHS[month_match.group("month").lower()[:3]]
                year = int(month_match.group("year") or current.year)
                day = None
        elif day_match and month_number:
            day = int(day_match.group("day"))

        if month_number and day:
            date_key = (year, month_number, day)
            if date_key != last_date_key:
                pending_note = ""
                last_date_key = date_key

        lowered = line.casefold()
        if "midnight" in lowered:
            pending_note = "Midnight show"
        elif "matinee" in lowered:
            pending_note = "Matinee"
        elif "sold out" in lowered:
            pending_note = "Sold out"

        if not month_number or not day:
            continue
        for time_match in VISTA_TIME_RE.finditer(line):
            hour, minute = parse_time(time_match.group("hour"), time_match.group("minute"), time_match.group("meridiem"))
            try:
                start_at = datetime(year, month_number, day, hour, minute, tzinfo=LA_TZ)
            except ValueError:
                continue
            if start_at <= current:
                continue
            key = start_at.isoformat()
            if key in seen:
                continue
            seen.add(key)
            results.append({"startAt": start_at, "notes": pending_note})

    return results


def parse_vista_detail(html: str, page_url: str, now: datetime | None = None) -> dict:
    """Extract one Vista movie's metadata and all upcoming showtimes."""

    parser = parse_html(html)
    headings = [heading["text"] for heading in parser.headings if heading["text"]]
    ignored = {"Monthly Programming", "Showtimes", "Summary", "Matinee", "Midnight"}
    title = next(
        (
            heading
            for heading in headings
            if len(heading) > 2 and heading not in ignored and not normalize_key(heading).startswith("vista theater")
        ),
        "",
    )
    if not title:
        # Current Vista movie pages omit the film name from the heading tree;
        # the canonical /movies/<slug>/ URL is the remaining stable title
        # identifier. Keep this fallback deliberately local to Vista so a
        # layout change cannot turn a generic page heading into a movie title.
        slug = urlsplit(page_url).path.rstrip("/").split("/")[-1]
        if slug and slug.casefold() not in {"movies", "movie"}:
            title = normalize_space(slug.replace("-", " ").replace("_", " ")).title()
            title = re.sub(r"(['’])([A-Z])", lambda match: f"{match.group(1)}{match.group(2).lower()}", title)
    if not title:
        return {"title": "", "showtimes": [], "films": [], "pageUrl": page_url}

    lines = parser.lines
    title_index = next((index for index, line in enumerate(lines) if normalize_key(line) == normalize_key(title)), -1)
    schedule_lines = lines[:title_index] if title_index > 0 else lines
    showtimes = parse_vista_showtimes(schedule_lines, now)
    section = _section_for_title(lines, title, [title])
    if not section:
        # Current pages place the title in the URL and start the metadata at a
        # ``Summary`` marker rather than repeating the title in visible text.
        summary_index = next((index for index, line in enumerate(lines) if normalize_key(line).rstrip(":") == "summary"), -1)
        section = lines[summary_index + 1 :] if summary_index >= 0 else lines
    metadata_line = next((line for line in section if re.search(r"\b(?:19|20)\d{2}\s*\|", line)), "")
    year_match = re.search(r"\b((?:19|20)\d{2})\b", metadata_line)
    format_match = re.search(r"\|\s*([^|]*?(?:mm|presentation|digital)[^|]*)", metadata_line, re.I)
    synopsis = _detail_synopsis(section)
    if metadata_line:
        synopsis = normalize_space(synopsis.replace(metadata_line, ""))
    notes = next(
        (
            line[:220]
            for line in section
            if any(marker in normalize_key(line) for marker in ("q&a", "filmmaker in person", "sold out"))
        ),
        "",
    )
    images = absolute_images(parser, page_url)
    return {
        "title": title,
        "year": year_match.group(1) if year_match else "",
        "format": normalize_space(format_match.group(1)) if format_match else "",
        "director": first_label_value(section, ("Director", "Directed by")),
        "synopsis": synopsis,
        "notes": notes,
        "showtimes": showtimes,
        "ticketUrl": pick_ticket_url(parser, page_url),
        "image": images[0] if images else "",
        "pageUrl": page_url,
    }


def select_film_detail(details: dict, title: str) -> dict:
    wanted = normalize_key(title)
    films = details.get("films") or []
    for film in films:
        if normalize_key(film.get("title")) == wanted or wanted in normalize_key(film.get("title")) or normalize_key(film.get("title")) in wanted:
            return film
    return films[0] if len(films) == 1 else {}


def _scrape_american_cinematheque(current: datetime, fetcher: CachedFetcher, force: bool) -> dict:
    """Index American Cinematheque without blocking the other venues."""

    started = time.monotonic()
    checked_at = iso_utc()
    errors: list[str] = []
    warnings: list[str] = []
    events: list[dict] = []
    discovered: list[str] = []
    discovery_errors: list[str] = []
    discovery_pages = 0
    try:
        discovery_html, checked_at, _ = fetcher.fetch(AC_NOW_SHOWING_URL, force=force)
        discovery_pages += 1
        discovered = discover_american_cinematheque_urls(discovery_html)
    except Exception as error:
        discovery_errors.append(f"Now Showing index: {error}")
    # The public Now Showing route can arrive without its event cards when the
    # site's front-end layer is slow. The homepage carries the same upcoming
    # event links in server-rendered HTML and is a fast, official fallback.
    if not discovered:
        try:
            home_html, home_checked_at, _ = fetcher.fetch(AC_HOME_URL, force=force)
            discovery_pages += 1
            checked_at = home_checked_at or checked_at
            discovered = discover_american_cinematheque_urls(home_html)
        except Exception as error:
            discovery_errors.append(f"Homepage index: {error}")
    if discovery_errors and not discovered:
        errors.extend(discovery_errors)
    if not discovered:
        errors.append("Index: no screening pages discovered")
    pages_checked = 0
    initial_discovered = set(discovered)
    queue = list(dict.fromkeys([*AC_SEED_URLS, *discovered]))
    seen_urls: set[str] = set()
    series_entries: list[dict] = []
    calendar_event_urls: set[str] = set()
    detail_errors: list[tuple[str, str]] = []
    while queue and len(seen_urls) < DEFAULT_MAX_AC_EVENTS:
        batch: list[str] = []
        while queue and len(seen_urls) + len(batch) < DEFAULT_MAX_AC_EVENTS:
            page_url = queue.pop(0)
            if page_url in seen_urls or page_url in batch:
                continue
            batch.append(page_url)
        seen_urls.update(batch)
        page_results = parallel_fetch(fetcher, batch, force=force, max_workers=16)
        for page_url in batch:
            result = page_results.get(page_url)
            if isinstance(result, Exception):
                # Seed URLs are only a fallback for a blocked/changed index.
                # Once the official index yields a URL, an obsolete seed should
                # not invalidate an otherwise complete current source. Every
                # URL discovered from the live index or a related event remains
                # verification-critical because it may contain another show.
                if not (initial_discovered and page_url in set(AC_SEED_URLS) and page_url not in initial_discovered):
                    detail_errors.append((page_url, str(result)))
                continue
            if not result:
                continue
            html, page_checked_at, _ = result
            pages_checked += 1
            is_series_page = urlsplit(page_url).path.rstrip("/").startswith("/series/")
            if is_series_page:
                try:
                    calendar_event_urls.update(
                        url
                        for url in discover_american_cinematheque_urls(html, page_url)
                        if urlsplit(url).path.rstrip("/").startswith("/now-showing/")
                    )
                    series_entries.extend(parse_american_cinematheque_series(html, page_url, current))
                except Exception as error:
                    errors.append(f"{page_url}: series calendar parse failed: {error}")
            event = None if is_series_page else parse_american_cinematheque_event(html, page_url, current)
            if event:
                event["sourceLastChecked"] = page_checked_at or checked_at
                events.append(event)

            # AC event pages expose additional upcoming screenings in a
            # Related Events section. Expand that official graph in bounded
            # batches so an event such as Two-Lane Blacktop is not lost just
            # because the public Now Showing index is client-rendered.
            for related_url in discover_american_cinematheque_urls(html, page_url):
                if related_url not in seen_urls and related_url not in queue:
                    queue.append(related_url)

    # AC's official series cards are the schedule authority: they contain the
    # exact date, time, title, and venue for each calendar entry. Detail pages
    # enrich those records, but are not allowed to erase a valid calendar card
    # when one is slow or structurally changed.
    series_by_key: dict[tuple[str, str, str], dict] = {}
    for entry in series_entries:
        series_by_key[(normalize_key(entry["title"]), entry["venue"], entry["startAt"].isoformat())] = entry
    series_by_page = {entry.get("pageUrl"): entry for entry in series_entries if entry.get("pageUrl")}
    canonical_venue_names = {normalize_key(info["name"]) for info in VENUE_CATALOG.values()}
    for event in events:
        key = (
            normalize_key(event.get("title", "")),
            event.get("venue", ""),
            event.get("startAt", ""),
        )
        series_entry = series_by_page.get(event.get("sourceUrl")) or series_by_key.get(key)
        if not series_entry:
            continue
        venue_data = venue_info(series_entry["venue"], "American Cinematheque")
        detail_venue = normalize_key(event.get("venue", ""))
        series_venue = normalize_key(venue_data["name"])
        # A detail page's explicit Locations block is the stronger authority
        # for venue attribution. This protects Director's Village (and future
        # partner sites) if a broad series card carries an old or generic
        # theatre label.
        if detail_venue not in canonical_venue_names or detail_venue == normalize_key("American Cinematheque"):
            event.update(
                {
                    "venue": venue_data["name"],
                    "neighborhood": venue_data["neighborhood"],
                    "address": venue_data["address"],
                    "distance": venue_data["neighborhood"],
                }
            )
        elif detail_venue != series_venue:
            warnings.append(
                f"{event.get('sourceUrl')}: detail venue {event.get('venue')} retained over series venue {venue_data['name']}"
            )
        event["sourcePageUrl"] = series_entry["sourcePageUrl"]
    event_keys = {
        (normalize_key(event.get("title", "")), event.get("venue", ""), event.get("startAt", ""))
        for event in events
    }
    for key, entry in series_by_key.items():
        if key in event_keys:
            continue
        events.append(
            make_event(
                source_id="american-cinematheque",
                source_name="American Cinematheque",
                title=entry["title"],
                start_at=entry["startAt"],
                now=current,
                page_url=entry["pageUrl"],
                ticket_url=entry["pageUrl"],
                venue=entry["venue"],
                notes=entry.get("notes", ""),
                source_page_url=entry["sourcePageUrl"],
                detail_status="verified-series-calendar",
            )
        )
    for page_url, message in detail_errors:
        if page_url in calendar_event_urls:
            warnings.append(f"{page_url}: detail enrichment unavailable: {message}")
        else:
            errors.append(f"{page_url}: {message}")
    events = deduplicate_events(events)
    source = {
        "id": "american-cinematheque",
        "name": "American Cinematheque",
        "city": "los-angeles",
        "url": AC_NOW_SHOWING_URL,
        "adapter": "american_cinematheque",
        "lastChecked": checked_at,
        "status": "verified" if not errors else "degraded",
        "eventCount": len(events),
        "pagesChecked": discovery_pages + pages_checked,
        "durationMs": int((time.monotonic() - started) * 1000),
        "errors": errors[:5],
        "warnings": warnings[:5],
    }
    return {"events": events, "source": source, "errors": errors[:5]}


def _scrape_academy_museum(current: datetime, fetcher: CachedFetcher, force: bool) -> dict:
    """Traverse the Academy calendar and retain only Screening-labelled events."""

    started = time.monotonic()
    checked_at = iso_utc()
    errors: list[str] = []
    warnings: list[str] = []
    event_urls: list[str] = []
    calendar_queue = [ACADEMY_CALENDAR_URL, ACADEMY_CALENDAR_FALLBACK_URL]
    seen_calendar: set[str] = set()
    pages_checked = 0

    # The programTypes query is the official site's Screening filter. Follow
    # its pagination/load-more links so the source is not limited to the first
    # visible batch of cards.
    while calendar_queue and len(seen_calendar) < 40:
        page_url = calendar_queue.pop(0)
        if page_url in seen_calendar:
            continue
        seen_calendar.add(page_url)
        try:
            html, checked_at, _ = fetcher.fetch(page_url, force=force)
        except Exception as error:
            # The official calendar is client-rendered on some deployments.
            # Its failure should not make the source unavailable when the
            # public series pages below still provide a usable detail graph.
            warnings.append(f"{page_url}: {error}")
            continue
        pages_checked += 1
        event_urls.extend(discover_academy_event_urls(html, page_url))
        for traversal_url in discover_academy_traversal_urls(html, page_url):
            if traversal_url not in seen_calendar and traversal_url not in calendar_queue:
                calendar_queue.append(traversal_url)

    # The calendar and Films index are client-rendered on some deployments.
    # Always traverse known server-rendered series pages as well as series
    # discovered from Films: a partially rendered calendar must not suppress
    # the fallback graph and hide all other current screenings.
    series_urls = list(ACADEMY_SERIES_SEED_URLS)
    try:
        films_html, films_checked_at, _ = fetcher.fetch(ACADEMY_FILMS_URL, force=force)
        checked_at = films_checked_at or checked_at
        pages_checked += 1
        series_urls.extend(discover_academy_series_urls(films_html, ACADEMY_FILMS_URL))
    except Exception as error:
        warnings.append(f"{ACADEMY_FILMS_URL}: {error}")

    # A few visible cards do not make a complete current program. The sitemap
    # is additive rather than a last-ditch fallback: it can expose new series
    # that a partially hydrated calendar or Films directory omits.
    sitemap_queue = list(ACADEMY_SITEMAP_URLS)
    checked_sitemaps: set[str] = set()
    while sitemap_queue and len(checked_sitemaps) < 12:
        sitemap_url = sitemap_queue.pop(0)
        if sitemap_url in checked_sitemaps:
            continue
        checked_sitemaps.add(sitemap_url)
        try:
            sitemap_html, sitemap_checked_at, _ = fetcher.fetch(sitemap_url, force=force)
            checked_at = sitemap_checked_at or checked_at
            pages_checked += 1
            event_urls.extend(discover_academy_event_urls(sitemap_html, sitemap_url))
            series_urls.extend(discover_academy_series_urls(sitemap_html, sitemap_url))
            for child_url in discover_academy_sitemap_urls(sitemap_html, sitemap_url):
                if child_url not in checked_sitemaps and child_url not in sitemap_queue:
                    sitemap_queue.append(child_url)
        except Exception as error:
            warnings.append(f"{sitemap_url}: {error}")

    # Series pages also expose an official related/current-series graph. Walk
    # that graph in bounded batches so an old seed can lead to a newly posted
    # program without relying on a JavaScript calendar.
    series_queue = list(dict.fromkeys(series_urls))
    seen_series: set[str] = set()
    while series_queue and len(seen_series) < DEFAULT_MAX_DETAIL_EVENTS:
        batch: list[str] = []
        while series_queue and len(seen_series) + len(batch) < DEFAULT_MAX_DETAIL_EVENTS and len(batch) < 12:
            series_url = series_queue.pop(0)
            if series_url in seen_series or series_url in batch:
                continue
            batch.append(series_url)
        if not batch:
            break
        series_results = parallel_fetch(fetcher, batch, force=force, max_workers=8)
        for series_url in batch:
            seen_series.add(series_url)
            result = series_results.get(series_url)
            if isinstance(result, Exception) or not result:
                if isinstance(result, Exception):
                    warnings.append(f"{series_url}: {result}")
                continue
            series_html, series_checked_at, _ = result
            pages_checked += 1
            checked_at = series_checked_at or checked_at
            event_urls.extend(discover_academy_event_urls(series_html, series_url))
            for discovered_url in discover_academy_series_urls(series_html, series_url):
                if discovered_url not in seen_series and discovered_url not in series_queue:
                    series_queue.append(discovered_url)

    unique_event_urls = list(dict.fromkeys(event_urls))[:DEFAULT_MAX_AC_EVENTS]
    detail_results = parallel_fetch(fetcher, unique_event_urls, force=force, max_workers=16)
    events: list[dict] = []
    for page_url in unique_event_urls:
        result = detail_results.get(page_url)
        if isinstance(result, Exception):
            warnings.append(f"{page_url}: {result}")
            continue
        if not result:
            continue
        html, page_checked_at, _ = result
        event = parse_academy_event(html, page_url, current)
        if event:
            event["sourceLastChecked"] = page_checked_at or checked_at
            events.append(event)
        elif academy_labelled_screening(html):
            warnings.append(f"{page_url}: Screening page had no future date/time")

    events = deduplicate_events(events)
    if not events and pages_checked:
        warnings.insert(0, "No future Academy screenings discovered from reachable official pages")
    if not pages_checked:
        errors.append("No Academy Museum source pages could be reached")
    source = {
        "id": "academy-museum",
        "name": "Academy Museum of Motion Pictures",
        "city": "los-angeles",
        "url": ACADEMY_CALENDAR_URL,
        "adapter": "academy_museum",
        "lastChecked": checked_at,
        "status": "verified" if events and not errors else ("degraded" if pages_checked or events else "error"),
        "eventCount": len(events),
        "pagesChecked": pages_checked + len(unique_event_urls),
        "durationMs": int((time.monotonic() - started) * 1000),
        "errors": errors[:5],
        "warnings": warnings[:5],
    }
    return {"events": events, "source": source, "errors": errors[:5]}


def egyptian_showtimes(fetcher: CachedFetcher, force: bool) -> list[dict]:
    """Every show on the Egyptian's own ticketing schedule: title, start, ticket link and print."""
    days_json, _, _ = fetcher.fetch(EGYPTIAN_SHOWTIMES_API + "showtime-dates", force=force)
    days = sorted({day for film_days in json.loads(days_json)["datesByFilm"].values() for day in film_days})
    urls = [f"{EGYPTIAN_SHOWTIMES_API}showtimes/by-date?date={day}" for day in days]
    shows: list[dict] = []
    for page in parallel_fetch(fetcher, urls, force=force, max_workers=4).values():
        if isinstance(page, Exception):
            raise page  # half a schedule would hide real shows; keep the dates from the film pages instead
        body = json.loads(page[0])
        related = body["relatedData"]
        titles = {film["id"]: normalize_space(film["title"]["text"]) for film in related["films"]}
        labels = {item["id"]: item["name"]["text"] for item in related.get("attributes", [])}
        for show in body["showtimes"]:
            prints = [re.match(r"(\d\d)mm film", labels.get(key, ""), re.I) for key in show.get("attributeIds", [])]
            shows.append({
                "title": titles[show["filmId"]],
                "startAt": datetime.fromisoformat(show["schedule"]["startsAt"]),
                "ticketUrl": f"https://tickets.egyptiantheatre.com/order/showtimes/{show['id']}/seats",
                "format": next((f"{found.group(1)}mm" for found in prints if found), ""),
                "soldOut": bool(show.get("isSoldOut")),
            })
    return shows


def apply_egyptian_showtimes(events: list[dict], shows: list[dict], now: datetime) -> list[dict]:
    """One listing per scheduled show, described by its film page. Film pages give one date and no time.

    A scheduled film with no page here is an American Cinematheque show, which their own source lists.
    """

    def is_film(event: dict, key: str) -> bool:  # "LAFCA Presents: Deep Crimson" is sold as "Deep Crimson"
        page_key = match_key(event["title"])
        return page_key == key or (len(key) > 6 and page_key.endswith(f" {key}"))

    timed: list[dict] = []
    scheduled: set[int] = set()
    on_film = {match_key(show["title"]) for show in shows if show["format"]}
    mixed = re.compile(r"mm\b.*DCP|DCP.*mm\b", re.I)
    for show in shows:
        key = match_key(show["title"])
        pages = [event for event in events if is_film(event, key)]
        if not pages:
            continue
        scheduled.update(map(id, pages))
        if show["startAt"] < now:
            continue
        page = pages[0]
        start = as_la(show["startAt"])
        notes = [part for part in page["notes"].split(" · ") if part and part != "Official time not posted"]
        timed.append({
            **page,
            "id": f"egyptian-theatre-{slugify(page['title'])}-egyptian-theatre-{start:%Y%m%d-%H%M}",
            "startAt": start.isoformat(),
            "time": display_time(start),
            "date": display_date(start, now),
            "dateGroup": date_group(start, now),
            # Some runs mix 35mm nights with digital ones, so a film's page can't say which this is.
            "format": show["format"] or ("Format not listed" if key in on_film or mixed.search(page["format"]) else page["format"]),
            "notes": " · ".join([*notes, *(["Sold out"] if show["soldOut"] else [])]),
            "ticketUrl": show["ticketUrl"],
            "ticketStatus": "",
            "sourceStatus": "verified-egyptian-theatre",
        })
    return timed + [event for event in events if id(event) not in scheduled]


def _scrape_egyptian_theatre(current: datetime, fetcher: CachedFetcher, force: bool) -> dict:
    """Traverse Egyptian Theatre's official program graph without trusting stale cards."""

    started = time.monotonic()
    checked_at = iso_utc()
    errors: list[str] = []
    warnings: list[str] = []
    pages_checked = 0
    index_event_urls: list[str] = []
    series_urls: list[str] = list(EGYPTIAN_CURRENT_SERIES_SEED_URLS)
    try:
        # These public routes can be JavaScript shells, but they still surface
        # official links on deployments where their data is server-rendered.
        for index_url in (EGYPTIAN_HOME_URL, EGYPTIAN_SERIES_URL, EGYPTIAN_SPECIAL_ENGAGEMENTS_URL):
            try:
                index_html, index_checked_at, _ = fetcher.fetch(index_url, force=force)
                checked_at = index_checked_at or checked_at
                pages_checked += 1
                index_event_urls.extend(discover_egyptian_screening_urls(index_html, index_url))
                series_urls.extend(discover_egyptian_series_urls(index_html, index_url))
            except Exception as error:
                warnings.append(f"{index_url}: {error}")

        # A small number of featured cards is not a complete schedule. Follow
        # the official sitemap graph in that case, while keeping the bounded
        # current-series route below ahead of any archival URL set.
        if len(index_event_urls) < 12:
            sitemap_queue = list(EGYPTIAN_SITEMAP_URLS)
            checked_sitemaps: set[str] = set()
            while sitemap_queue and len(checked_sitemaps) < 12:
                sitemap_url = sitemap_queue.pop(0)
                if sitemap_url in checked_sitemaps:
                    continue
                checked_sitemaps.add(sitemap_url)
                try:
                    sitemap_html, sitemap_checked_at, _ = fetcher.fetch(sitemap_url, force=force)
                    checked_at = sitemap_checked_at or checked_at
                    pages_checked += 1
                    index_event_urls.extend(discover_egyptian_screening_urls(sitemap_html, sitemap_url))
                    series_urls.extend(discover_egyptian_series_urls(sitemap_html, sitemap_url))
                    for child_url in discover_egyptian_sitemap_urls(sitemap_html, sitemap_url):
                        if child_url not in checked_sitemaps and child_url not in sitemap_queue:
                            sitemap_queue.append(child_url)
                except Exception as error:
                    warnings.append(f"{sitemap_url}: {error}")

        series_urls = prioritize_egyptian_series_urls(series_urls, current)[:DEFAULT_MAX_DETAIL_EVENTS]
        series_event_urls: list[str] = []
        series_results = parallel_fetch(fetcher, series_urls, force=force, max_workers=12)
        for series_url in series_urls:
            result = series_results.get(series_url)
            if isinstance(result, Exception):
                warnings.append(f"{series_url}: {result}")
                continue
            if not result:
                continue
            series_html, series_checked_at, _ = result
            checked_at = series_checked_at or checked_at
            pages_checked += 1
            series_event_urls.extend(discover_egyptian_screening_urls(series_html, series_url))

        # Program pages from current series are ranked ahead of sitemap pages:
        # this reaches the current slate promptly even when the sitemap also
        # contains years of archived Egyptian screenings.
        detail_urls = list(dict.fromkeys([*series_event_urls, *index_event_urls]))[:DEFAULT_MAX_AC_EVENTS]
        detail_results = parallel_fetch(fetcher, detail_urls, force=force, max_workers=16)
        events: list[dict] = []
        for page_url in detail_urls:
            result = detail_results.get(page_url)
            if isinstance(result, Exception):
                warnings.append(f"{page_url}: {result}")
                continue
            if not result:
                continue
            html, page_checked_at, _ = result
            pages_checked += 1
            event = parse_egyptian_event(html, page_url, current)
            if event:
                event["sourceLastChecked"] = page_checked_at or checked_at
                events.append(event)
        try:
            events = apply_egyptian_showtimes(events, egyptian_showtimes(fetcher, force), current)
        except Exception as error:
            warnings.append(f"Egyptian showtimes: {error}")
        if not detail_urls:
            warnings.append("Program index: no Egyptian film or screening pages discovered")
    except Exception as error:
        errors.append(f"Egyptian Theatre: {error}")
        events = []

    events = deduplicate_events(events)
    if not events and pages_checked:
        warnings.append("No future Egyptian Theatre screening dates found")
    if not pages_checked:
        errors.append("No Egyptian Theatre source pages could be reached")
    source = {
        "id": "egyptian-theatre",
        "name": "Egyptian Theatre",
        "city": "los-angeles",
        "url": EGYPTIAN_HOME_URL,
        "adapter": "egyptian_theatre",
        "required": False,
        "lastChecked": checked_at,
        "status": "verified" if not errors and pages_checked else ("degraded" if pages_checked or events else "error"),
        "eventCount": len(events),
        "pagesChecked": pages_checked,
        "durationMs": int((time.monotonic() - started) * 1000),
        "errors": errors[:5],
        "warnings": warnings[:5],
    }
    return {"events": events, "source": source, "errors": errors[:5]}


FINE_ARTS_SITE_URL = "https://fineartstheatrebh.com/"
FINE_ARTS_DATE_RE = re.compile(rf"\b({MONTH_PATTERN_SHORT})\.?\s+(\d{{1,2}})(?:st|nd|rd|th)?\b", re.I)
FINE_ARTS_FILM_RE = re.compile(r"^(.+?)\s+(\d{1,2}):(\d{2})\s*([AP]M)\b", re.I)


def parse_fine_arts_site(html: str) -> list[dict]:
    """The theatre's own page: each program is one image followed by its dates and, for series, each film's start time.

    Returns [{"image": url, "dates": {(month, day)}, "films": {(month, day, "7:00 PM"): full title}}].
    """
    text = re.sub(r"<(script|style)\b[^>]*>.*?</\1>", "", html, flags=re.S | re.I)
    blocks: list[dict] = []
    day: tuple[int, int] | None = None
    for match in re.finditer(r"<img\b[^>]*>|>([^<]+)<", text):
        if match.group(1) is None:
            sources = re.findall(r'(?:data-srclazy|data-src|src)="([^"]+)"', match.group(0))
            src = next((value for value in sources if not value.startswith("data:")), "")
            if src:
                blocks.append({"image": urljoin("https:", unescape(src)), "dates": set(), "films": {}})
            continue
        if not blocks:
            continue
        line = normalize_space(unescape(match.group(1)))
        dated = FINE_ARTS_DATE_RE.search(line)
        if dated:
            day = (MONTHS[dated.group(1)[:3].lower()], int(dated.group(2)))
            blocks[-1]["dates"].add(day)
            continue  # "Sunday, Nov 8th at 2:00PM" is a date line, not a film
        film = FINE_ARTS_FILM_RE.match(line)
        if film and day and day in blocks[-1]["dates"] and not re.match(r"(?:at|and|&)\b", film.group(1), re.I):
            title = re.sub(r"\s*\((?:subtitled|dubbed)\)\s*$", "", film.group(1), flags=re.I).strip(" &")
            blocks[-1]["films"][(*day, f"{int(film.group(2))}:{film.group(3)} {film.group(4).upper()}")] = title
    return [block for block in blocks if block["dates"]]


def fine_arts_program(blocks: list[dict], start_at: datetime) -> dict:
    """The site program for a Veezi session, matched by date; time picks the film when a date has several.

    "bill" is every film the program shows that day, for Veezi's one-session double features.
    """
    local = as_la(start_at)
    key = (local.month, local.day, display_time(local))
    candidates = [block for block in blocks if key[:2] in block["dates"]]
    timed = [block for block in candidates if key in block["films"]]
    block = timed[0] if timed else candidates[0] if len(candidates) == 1 else None  # two programs, no time: don't guess
    if not block:
        return {}
    bill = " / ".join(title for (month, day, _), title in block["films"].items() if (month, day) == key[:2])
    return {"image": block["image"], "title": block["films"].get(key, ""), "bill": bill}


def _scrape_fine_arts(current: datetime, fetcher: CachedFetcher, force: bool) -> dict:
    started = time.monotonic()
    checked_at = iso_utc()
    errors: list[str] = []
    warnings: list[str] = []
    events: list[dict] = []
    try:
        html, checked_at, _ = fetcher.fetch(FINE_ARTS_SESSIONS_URL, force=force)
        entries = parse_fine_arts_sessions(html, current)
        posters = veezi_posters(html, FINE_ARTS_SESSIONS_URL)
        if not entries:
            errors.append("Veezi sessions: no upcoming screenings discovered")
        programs: list[dict] = []
        try:  # pictures and full titles; Veezi has neither and cuts long titles short
            site_html, _, _ = fetcher.fetch(FINE_ARTS_SITE_URL, force=False)
            programs = parse_fine_arts_site(site_html)
        except Exception as error:
            warnings.append(f"{FINE_ARTS_SITE_URL}: {error}")
        for entry in entries:
            program = fine_arts_program(programs, entry["startAt"])
            event = make_event(
                source_id="fine-arts-theatre",
                source_name="Fine Arts Theatre Beverly Hills",
                title=(program.get("bill") if "/" in entry["title"] else program.get("title")) or entry["title"],
                image=program.get("image", "") or posters.get(match_key(entry["title"]), ""),
                start_at=entry["startAt"],
                now=current,
                page_url=FINE_ARTS_SESSIONS_URL,
                ticket_url=FINE_ARTS_SESSIONS_URL,
                venue="Fine Arts Theatre Beverly Hills",
                format_name=entry.get("format", ""),
                notes=entry.get("notes", ""),
                source_page_url=FINE_ARTS_SESSIONS_URL,
                detail_status="verified-fine-arts-veezi",
            )
            event["sourceLastChecked"] = checked_at
            events.append(event)
    except Exception as error:
        errors.append(f"Fine Arts Theatre Beverly Hills: {error}")
    source = {
        "id": "fine-arts-theatre",
        "name": "Fine Arts Theatre Beverly Hills",
        "city": "los-angeles",
        "url": FINE_ARTS_SESSIONS_URL,
        "adapter": "fine_arts_theatre",
        "required": False,
        "lastChecked": checked_at,
        "status": "verified" if events and not errors else ("degraded" if events else "error"),
        "eventCount": len(events),
        "pagesChecked": 1 if events or errors else 0,
        "durationMs": int((time.monotonic() - started) * 1000),
        "errors": errors[:5],
        "warnings": warnings[:5],
    }
    return {"events": events, "source": source, "errors": errors[:5]}


def _scrape_filmforum(current: datetime, fetcher: CachedFetcher, force: bool) -> dict:
    started = time.monotonic()
    checked_at = iso_utc()
    errors: list[str] = []
    warnings: list[str] = []
    events: list[dict] = []
    pages_checked = 0
    try:
        schedule_html, checked_at, _ = fetcher.fetch(FILMFORUM_SCHEDULE_URL, force=force)
        pages_checked += 1
        entries = discover_filmforum_entries(schedule_html)
        detail_urls = list(dict.fromkeys(entry["pageUrl"] for entry in entries if entry.get("pageUrl") != FILMFORUM_SCHEDULE_URL))[:DEFAULT_MAX_DETAIL_EVENTS]
        details = parallel_fetch(fetcher, detail_urls, force=force, max_workers=12)
        detail_cache: dict[str, dict] = {}
        for page_url in detail_urls:
            result = details.get(page_url)
            if isinstance(result, Exception):
                warnings.append(f"{page_url}: {result}")
                continue
            if not result:
                continue
            detail_html, page_checked_at, _ = result
            pages_checked += 1
            detail_cache[page_url] = {**parse_filmforum_detail(detail_html, page_url), "checkedAt": page_checked_at}
        for entry in entries:
            detail = detail_cache.get(entry.get("pageUrl", ""), {})
            venue = entry.get("location") or "Los Angeles Filmforum"
            event = make_event(
                source_id="filmforum",
                source_name="Los Angeles Filmforum",
                title=entry["title"],
                start_at=entry["startAt"],
                now=current,
                page_url=entry.get("pageUrl") or FILMFORUM_SCHEDULE_URL,
                ticket_url=detail.get("ticketUrl") or entry.get("ticketUrl") or entry.get("pageUrl") or FILMFORUM_SCHEDULE_URL,
                venue=venue,
                year=detail.get("year", ""),
                format_name=detail.get("format", ""),
                synopsis=detail.get("synopsis", ""),
                notes=detail.get("notes", ""),
                image=detail.get("image", ""),
                source_page_url=FILMFORUM_SCHEDULE_URL,
                detail_status="verified-filmforum",
            )
            event["sourceLastChecked"] = detail.get("checkedAt", checked_at)
            events.append(event)
        if not entries:
            errors.append("Schedule: no dated programs discovered")
    except Exception as error:
        errors.append(f"Los Angeles Filmforum: {error}")
    events = deduplicate_events(events)
    source = {
        "id": "filmforum",
        "name": "Los Angeles Filmforum",
        "city": "los-angeles",
        "url": FILMFORUM_SCHEDULE_URL,
        "adapter": "filmforum",
        "required": False,
        "lastChecked": checked_at,
        "status": "verified" if events and not errors else ("degraded" if events else "error"),
        "eventCount": len(events),
        "pagesChecked": pages_checked,
        "durationMs": int((time.monotonic() - started) * 1000),
        "errors": errors[:5],
        "warnings": warnings[:5],
    }
    return {"events": events, "source": source, "errors": errors[:5]}


def _scrape_old_town_music_hall(current: datetime, fetcher: CachedFetcher, force: bool) -> dict:
    started = time.monotonic()
    checked_at = iso_utc()
    errors: list[str] = []
    warnings: list[str] = []
    events: list[dict] = []
    pages_checked = 0
    try:
        listed = json.loads((old_town_graphql(OLD_TOWN_DATES_QUERY).get("datesWithShowing") or {}).get("value") or "[]")
        pages_checked += 1
        today = as_la(current).date().isoformat()
        dates = [day for day in listed if str(day) >= today][:DEFAULT_MAX_DETAIL_EVENTS]
        for day in dates:
            try:
                data = old_town_graphql(OLD_TOWN_SHOWINGS_QUERY, {"date": day})
            except Exception as error:  # one bad day must not drop the rest
                warnings.append(f"{day}: {error}")
                continue
            pages_checked += 1
            for showing in parse_old_town_showings(data, current):
                event = make_event(
                    source_id="old-town-music-hall",
                    source_name="Old Town Music Hall",
                    title=showing["title"],
                    start_at=showing["startAt"],
                    now=current,
                    page_url=showing["pageUrl"],
                    ticket_url=showing["pageUrl"],
                    venue="Old Town Music Hall",
                    director=showing["director"],
                    year=showing["year"],
                    synopsis=showing["synopsis"],
                    notes=showing["notes"],
                    source_page_url=OLD_TOWN_HOME_URL,
                    detail_status="verified-old-town-music-hall",
                )
                event["sourceLastChecked"] = checked_at
                events.append(event)
        if not dates:
            warnings.append("No upcoming showing dates listed")
    except Exception as error:
        errors.append(f"Old Town Music Hall: {error}")
    events = deduplicate_events(events)
    source = {
        "id": "old-town-music-hall",
        "name": "Old Town Music Hall",
        "city": "los-angeles",
        "url": OLD_TOWN_HOME_URL,
        "adapter": "old_town_music_hall",
        "required": False,
        "lastChecked": checked_at,
        "status": "verified" if events and not errors else ("degraded" if events else "error"),
        "eventCount": len(events),
        "pagesChecked": pages_checked,
        "durationMs": int((time.monotonic() - started) * 1000),
        "errors": errors[:5],
        "warnings": warnings[:5],
    }
    return {"events": events, "source": source, "errors": errors[:5]}


def _scrape_brain_dead_studios(current: datetime, fetcher: CachedFetcher, force: bool) -> dict:
    """Index the official slate, with an explicitly labelled venue fallback."""

    started = time.monotonic()
    checked_at = iso_utc()
    errors: list[str] = []
    warnings: list[str] = []
    events: list[dict] = []
    pages_checked = 0
    source_modes: list[str] = []
    official_detail_pages: list[dict] = []
    unresolved_official_movies = False

    # The Studio's own Coming Soon page is the canonical slate. A ``/movies/``
    # path is categorically a screening, while a ``/special_events/`` path is
    # parsed only if its detail page says film or screening.
    try:
        slate_html, slate_checked_at, _ = fetcher.fetch(BRAIN_DEAD_COMING_SOON_URL, force=force)
        checked_at = slate_checked_at or checked_at
        pages_checked += 1
        official_detail_pages = discover_brain_dead_detail_pages(slate_html, BRAIN_DEAD_COMING_SOON_URL)
        if not official_detail_pages:
            warnings.append("Coming Soon: no official movie or special-event pages discovered")
    except Exception as error:
        warnings.append(f"Coming Soon unavailable: {error}")

    if official_detail_pages:
        detail_urls = [entry["pageUrl"] for entry in official_detail_pages]
        detail_results = parallel_fetch(fetcher, detail_urls, force=force, max_workers=12)
        for detail_page in official_detail_pages:
            page_url = detail_page["pageUrl"]
            result = detail_results.get(page_url)
            if isinstance(result, Exception):
                warnings.append(f"{page_url}: {result}")
                if detail_page["kind"] == "movie":
                    unresolved_official_movies = True
                continue
            if not result:
                if detail_page["kind"] == "movie":
                    unresolved_official_movies = True
                continue
            html, page_checked_at, _ = result
            checked_at = page_checked_at or checked_at
            pages_checked += 1
            details = parse_brain_dead_detail(html, page_url, current)
            if not details:
                if detail_page["kind"] == "movie":
                    unresolved_official_movies = True
                    warnings.append(f"{page_url}: no future movie showtime found")
                continue
            for showtime in details["showtimes"]:
                event = make_event(
                    source_id="brain-dead-studios",
                    source_name="Brain Dead Studios",
                    title=details["title"],
                    start_at=showtime["startAt"],
                    now=current,
                    page_url=page_url,
                    ticket_url=details.get("ticketUrl") or page_url,
                    venue="Brain Dead Studios",
                    format_name=details.get("format", ""),
                    synopsis=details.get("synopsis", ""),
                    notes=details.get("notes", ""),
                    image=details.get("image", ""),
                    source_page_url=BRAIN_DEAD_COMING_SOON_URL,
                    detail_status=f"verified-brain-dead-{detail_page['kind']}",
                    ticket_status="details",
                    time_label=showtime.get("timeLabel"),
                )
                event["sourceLastChecked"] = page_checked_at or checked_at
                events.append(event)
        if events:
            source_modes.append("official-slate")

    # The first-party Programming page remains a useful date/time supplement
    # when a protected detail page is temporarily unavailable. It is not used
    # to decide whether a linked ``/movies/`` entry is a screening.
    try:
        program_html, program_checked_at, _ = fetcher.fetch(BRAIN_DEAD_PROGRAMMING_URL, force=force)
        checked_at = program_checked_at or checked_at
        pages_checked += 1
        program_entries = parse_brain_dead_programming(program_html, current)
        for entry in program_entries:
            event = make_event(
                source_id="brain-dead-studios",
                source_name="Brain Dead Studios",
                title=entry["title"],
                start_at=entry["startAt"],
                now=current,
                page_url=entry["pageUrl"],
                ticket_url=entry["ticketUrl"],
                venue="Brain Dead Studios",
                synopsis="",
                source_page_url=BRAIN_DEAD_PROGRAMMING_URL,
                detail_status="verified-brain-dead-programming-fallback",
                ticket_status="details",
            )
            event["sourceLastChecked"] = program_checked_at or checked_at
            events.append(event)
        if program_entries:
            source_modes.append("official-programming")
        else:
            warnings.append("Programming: no future film or screening cards discovered")
    except Exception as error:
        warnings.append(f"Programming unavailable: {error}")

    # If the protected official slate cannot yield every movie detail, use the
    # venue's public Mato calendar as a transparent fallback. It supplies only
    # cards explicitly tagged Film and each resulting Rerun event is labeled
    # as a partner listing rather than pretending it came from the Studio site.
    if not official_detail_pages or unresolved_official_movies:
        partner_event_urls: list[str] = []
        for venue_page_url in BRAIN_DEAD_MATO_VENUE_PAGES:
            try:
                venue_html, venue_checked_at, _ = fetcher.fetch(venue_page_url, force=force)
                checked_at = venue_checked_at or checked_at
                pages_checked += 1
                partner_event_urls.extend(discover_brain_dead_mato_event_urls(venue_html, venue_page_url))
            except Exception as error:
                warnings.append(f"Mato venue fallback unavailable: {error}")
        partner_event_urls = list(dict.fromkeys(partner_event_urls))
        partner_results = parallel_fetch(fetcher, partner_event_urls, force=force, max_workers=12)
        partner_events = 0
        for page_url in partner_event_urls:
            result = partner_results.get(page_url)
            if isinstance(result, Exception):
                warnings.append(f"{page_url}: {result}")
                continue
            if not result:
                continue
            html, page_checked_at, _ = result
            checked_at = page_checked_at or checked_at
            pages_checked += 1
            details = parse_brain_dead_mato_event(html, page_url, current)
            if not details:
                continue
            event = make_event(
                source_id="brain-dead-studios",
                source_name="Brain Dead Studios",
                title=details["title"],
                start_at=details["startAt"],
                now=current,
                page_url=page_url,
                ticket_url=page_url,
                venue="Brain Dead Studios",
                synopsis=details.get("synopsis", ""),
                source_page_url=BRAIN_DEAD_MATO_VENUE_URL,
                detail_status="partner-fallback",
                ticket_status="details",
                time_label=details.get("timeLabel"),
            )
            event["sourceLastChecked"] = page_checked_at or checked_at
            event["sourceLabel"] = "Partner listing · Mato / Brain Dead Studios"
            events.append(event)
            partner_events += 1
        if partner_events:
            source_modes.append("partner-fallback")

    events = deduplicate_events(events)
    if not events and pages_checked:
        warnings.append("No future Brain Dead Studios screenings discovered")
    if not pages_checked:
        errors.append("No Brain Dead Studios source pages could be reached")
    source = {
        "id": "brain-dead-studios",
        "name": "Brain Dead Studios",
        "city": "los-angeles",
        "url": BRAIN_DEAD_PROGRAMMING_URL,
        "slateUrl": BRAIN_DEAD_COMING_SOON_URL,
        "ticketsUrl": BRAIN_DEAD_COMING_SOON_URL,
        "partnerUrl": BRAIN_DEAD_MATO_VENUE_URL,
        "adapter": "brain_dead_studios",
        "required": False,
        "sourceMode": " + ".join(source_modes) if source_modes else "unavailable",
        "lastChecked": checked_at,
        "status": "verified" if events and not errors else ("degraded" if pages_checked or events else "error"),
        "eventCount": len(events),
        "pagesChecked": pages_checked,
        "durationMs": int((time.monotonic() - started) * 1000),
        "errors": errors[:5],
        "warnings": warnings[:5],
    }
    return {"events": events, "source": source, "errors": errors[:5]}


def _scrape_ucla_film_archive(current: datetime, fetcher: CachedFetcher, force: bool) -> dict:
    started = time.monotonic()
    checked_at = iso_utc()
    errors: list[str] = []
    warnings: list[str] = []
    events: list[dict] = []
    series_event_indexes: dict[str, int] = {}
    pages_checked = 0
    try:
        event_urls: list[str] = []
        discovered_series_urls: list[str] = []
        for index_url in (UCLA_EVENTS_URL, UCLA_SERIES_URL):
            try:
                index_html, index_checked_at, _ = fetcher.fetch(index_url, force=force)
                checked_at = index_checked_at or checked_at
                pages_checked += 1
                event_urls.extend(discover_ucla_event_urls(index_html, index_url))
                discovered_series_urls.extend(discover_ucla_series_urls(index_html, index_url))
            except Exception as error:
                warnings.append(f"{index_url}: {error}")
        # The calendar and series indexes are client-rendered. The sitemap is
        # additive, not conditional: a shell that happens to include one stale
        # link must not prevent discovery of the rest of the current program.
        sitemap_queue = list(UCLA_SITEMAP_URLS)
        checked_sitemaps: set[str] = set()
        while sitemap_queue and len(checked_sitemaps) < 12:
            sitemap_url = sitemap_queue.pop(0)
            if sitemap_url in checked_sitemaps:
                continue
            checked_sitemaps.add(sitemap_url)
            try:
                sitemap_html, sitemap_checked_at, _ = fetcher.fetch(sitemap_url, force=force)
                checked_at = sitemap_checked_at or checked_at
                pages_checked += 1
                event_urls.extend(discover_ucla_event_urls(sitemap_html, UCLA_EVENTS_URL))
                discovered_series_urls.extend(discover_ucla_series_urls(sitemap_html, UCLA_SERIES_URL))
                for child_url in discover_ucla_sitemap_urls(sitemap_html, sitemap_url):
                    if child_url not in checked_sitemaps and child_url not in sitemap_queue:
                        sitemap_queue.append(child_url)
            except Exception as error:
                warnings.append(f"{sitemap_url}: {error}")

        # UCLA's broad event and series indexes are client-rendered, while
        # individual current series pages contain server-rendered event cards
        # with the official date/time.  Treat those cards as a first-party
        # schedule source, and keep the known current seeds only as a bridge
        # until the sitemap/index tells us about the next program cycle.
        series_queue = prioritize_ucla_series_urls(
            [*UCLA_SERIES_SEED_URLS, *discovered_series_urls],
            current,
        )
        seen_series: set[str] = set()
        while series_queue and len(seen_series) < DEFAULT_MAX_DETAIL_EVENTS:
            batch: list[str] = []
            while series_queue and len(seen_series) + len(batch) < DEFAULT_MAX_DETAIL_EVENTS and len(batch) < 12:
                series_url = series_queue.pop(0)
                if series_url in seen_series or series_url in batch:
                    continue
                batch.append(series_url)
            if not batch:
                break
            series_results = parallel_fetch(fetcher, batch, force=force, max_workers=12)
            newly_discovered_series: list[str] = []
            for series_url in batch:
                seen_series.add(series_url)
                result = series_results.get(series_url)
                if isinstance(result, Exception):
                    warnings.append(f"{series_url}: {result}")
                    continue
                if not result:
                    continue
                series_html, series_checked_at, _ = result
                checked_at = series_checked_at or checked_at
                pages_checked += 1
                # A series card is already an exact date/time authority.
                # Detail pages remain useful enrichment, but may not remove an
                # otherwise valid card if their content structure changes.
                for event in parse_ucla_series_events(series_html, series_url, current):
                    event["sourceLastChecked"] = series_checked_at or checked_at
                    event_key = ucla_canonical_event_url(event.get("sourceUrl", ""))
                    if event_key and event_key in series_event_indexes:
                        continue
                    if event_key:
                        series_event_indexes[event_key] = len(events)
                    events.append(event)
                event_urls.extend(discover_ucla_event_urls(series_html, series_url))
                newly_discovered_series.extend(discover_ucla_series_urls(series_html, series_url))
            series_queue = prioritize_ucla_series_urls(
                [*series_queue, *newly_discovered_series],
                current,
            )

        # The sitemap contains years of archival event pages. UCLA's dated
        # slugs let us skip historical entries and fetch upcoming pages first,
        # rather than exhausting the bounded detail budget on old listings.
        event_urls = prioritize_ucla_event_urls(event_urls, current)[:DEFAULT_MAX_AC_EVENTS]
        results = parallel_fetch(fetcher, event_urls, force=force, max_workers=16)
        for page_url in event_urls:
            result = results.get(page_url)
            if isinstance(result, Exception):
                warnings.append(f"{page_url}: {result}")
                continue
            if not result:
                continue
            html, page_checked_at, _ = result
            pages_checked += 1
            event = parse_ucla_event(html, page_url, current)
            if event:
                event["sourceLastChecked"] = page_checked_at or checked_at
                event_key = ucla_canonical_event_url(event.get("sourceUrl", "") or page_url)
                series_index = series_event_indexes.get(event_key)
                if series_index is not None:
                    events[series_index] = merge_ucla_series_detail_event(events[series_index], event)
                else:
                    events.append(event)
        if not event_urls and not seen_series:
            warnings.append("Events index: no future event pages or current series pages discovered")
    except Exception as error:
        errors.append(f"UCLA Film & Television Archive: {error}")
    events = deduplicate_events(events)
    if not events and pages_checked:
        warnings.insert(0, "No future UCLA screenings discovered from reachable official pages")
    if not pages_checked:
        errors.append("No UCLA Film & Television Archive source pages could be reached")
    source = {
        "id": "ucla-film-archive",
        "name": "UCLA Film & Television Archive",
        "city": "los-angeles",
        "url": UCLA_EVENTS_URL,
        "adapter": "ucla_film_archive",
        "required": False,
        "lastChecked": checked_at,
        "status": "verified" if events and not errors else ("degraded" if pages_checked or events else "error"),
        "eventCount": len(events),
        "pagesChecked": pages_checked,
        "durationMs": int((time.monotonic() - started) * 1000),
        "errors": errors[:5],
        "warnings": warnings[:5],
    }
    return {"events": events, "source": source, "errors": errors[:5]}


def _scrape_new_beverly(current: datetime, fetcher: CachedFetcher, force: bool) -> dict:
    """Index New Beverly from Veezi and optionally enrich with venue pages.

    Veezi is the canonical source for dates, times, sold-out status, and
    program notes. The New Beverly schedule and program pages are optional
    enrichment only, so a marketing-site failure cannot invalidate the
    ticketing feed.
    """

    started = time.monotonic()
    checked_at = iso_utc()
    errors: list[str] = []
    warnings: list[str] = []
    events: list[dict] = []
    detail_cache: dict[str, dict] = {}
    session_entries: list[dict] = []
    source_mode = "veezi"
    try:
        try:
            sessions_html, checked_at, _ = fetcher.fetch(NEW_BEV_SESSIONS_URL, force=force)
            session_entries = parse_veezi_session_feed(sessions_html, current)
            if not session_entries:
                warnings.append("Veezi sessions: no upcoming screenings discovered; using official schedule fallback")
                source_mode = "official-schedule-fallback"
        except Exception as error:
            warnings.append(f"Veezi sessions unavailable: {error}; using official schedule fallback")
            source_mode = "official-schedule-fallback"

        # Veezi remains canonical whenever it returns a usable schedule. The
        # public New Beverly schedule is an official, bounded fallback for a
        # slow or blocked ticketing host, and remains separately identified in
        # source diagnostics.
        entries: list[dict] = []
        if source_mode == "official-schedule-fallback":
            schedule_html, schedule_checked_at, _ = fetcher.fetch(NEW_BEV_SCHEDULE_URL, force=force)
            checked_at = schedule_checked_at or checked_at
            entries = parse_new_beverly_schedule(schedule_html, NEW_BEV_SCHEDULE_URL, current)
            session_entries = entries
            if not entries:
                errors.append("Official schedule fallback: no upcoming screenings discovered")
        else:
            try:
                schedule_html, _, _ = fetcher.fetch(NEW_BEV_SCHEDULE_URL, force=False)
                entries = parse_new_beverly_schedule(schedule_html, NEW_BEV_SCHEDULE_URL, current)
            except Exception as error:
                warnings.append(f"{NEW_BEV_SCHEDULE_URL}: {error}")

        detail_urls = list(dict.fromkeys(entry["pageUrl"] for entry in entries))
        detail_results = parallel_fetch(
            fetcher,
            detail_urls,
            force=False,
            max_workers=12,
        )
        for page_url in detail_urls:
            result = detail_results.get(page_url)
            if isinstance(result, Exception):
                warnings.append(f"{page_url}: {result}")
                continue
            if not result:
                continue
            detail_html, page_checked_at, _ = result
            try:
                details = parse_new_beverly_detail(detail_html, page_url)
            except Exception as error:
                warnings.append(f"{page_url}: {error}")
                continue
            details["checkedAt"] = page_checked_at
            detail_cache[page_url] = details

        details_by_title: dict[str, dict] = {}
        for details in detail_cache.values():
            for film in details.get("films", []):
                title = film.get("title")
                if title:
                    details_by_title[match_key(title)] = {**details, **film}

        for entry in session_entries:
            details = program_details(details_by_title, entry["title"])
            fallback_entry = source_mode == "official-schedule-fallback"
            event_page_url = entry.get("pageUrl") if fallback_entry else NEW_BEV_SESSIONS_URL
            source_page_url = NEW_BEV_SCHEDULE_URL if fallback_entry else NEW_BEV_SESSIONS_URL
            event = make_event(
                source_id="new-beverly",
                source_name="New Beverly Cinema",
                title=entry["title"],
                start_at=entry["startAt"],
                now=current,
                page_url=event_page_url or NEW_BEV_SESSIONS_URL,
                ticket_url=details.get("ticketUrl") or event_page_url or NEW_BEV_SESSIONS_URL,
                venue="New Beverly Cinema",
                director=details.get("director", ""),
                year=details.get("year", ""),
                format_name=entry.get("format") or details.get("format", ""),
                synopsis=details.get("synopsis", ""),
                notes=" · ".join(filter(None, (details.get("notes", ""), entry.get("notes", "")))),
                image=details.get("image", ""),
                source_page_url=source_page_url,
                detail_status="verified-schedule-fallback" if fallback_entry else "verified",
            )
            event["sourceLastChecked"] = checked_at
            events.append(event)
    except Exception as error:
        errors.append(f"New Beverly Cinema: {error}")
    source = {
        "id": "new-beverly",
        "name": "New Beverly Cinema",
        "city": "los-angeles",
        "url": NEW_BEV_SESSIONS_URL,
        "scheduleUrl": NEW_BEV_SCHEDULE_URL,
        "sessionsUrl": NEW_BEV_SESSIONS_URL,
        "adapter": "new_beverly",
        "required": False,
        "sourceMode": source_mode,
        "lastChecked": checked_at,
        "status": "verified" if not errors else "degraded",
        "eventCount": len(events),
        "pagesChecked": 1 + (1 if session_entries else 0) + len(detail_cache),
        "durationMs": int((time.monotonic() - started) * 1000),
        "errors": errors[:5],
        "warnings": warnings[:5],
    }
    return {"events": events, "source": source, "errors": errors[:5]}


def _scrape_vista(current: datetime, fetcher: CachedFetcher, force: bool) -> dict:
    """Index Vista from Veezi's canonical ticketing session feed.

    Vista's marketing pages are useful for artwork, but their markup has
    changed repeatedly and can omit titles or showtimes. Veezi is the system
    that actually owns the dates, times, sold-out state, and special formats,
    so failures enriching a poster must never invalidate a valid session feed.
    """

    started = time.monotonic()
    checked_at = iso_utc()
    errors: list[str] = []
    warnings: list[str] = []
    events: list[dict] = []
    detail_cache: dict[str, dict] = {}
    session_entries: list[dict] = []
    try:
        sessions_html, checked_at, _ = fetcher.fetch(VISTA_SESSIONS_URL, force=force)
        session_entries = parse_vista_session_feed(sessions_html, current)
        posters = veezi_posters(sessions_html, VISTA_SESSIONS_URL)  # their website, with bigger ones, refuses us (403)
        if not session_entries:
            errors.append("Veezi sessions: no upcoming screenings discovered")

        # Enrichment is best-effort. Veezi remains the source of truth even if
        # a Vista movie page is missing, blocked, or changes its markup again.
        titles = list(dict.fromkeys(entry["title"] for entry in session_entries))
        movie_urls = [urljoin(VISTA_HOME_URL, f"movies/{slugify(title)}/") for title in titles[:DEFAULT_MAX_DETAIL_EVENTS]]
        try:  # the schedule links the real pages; guessed slugs miss titles like "Ken Russell's The Devils 35mm"
            schedule_html, _, _ = fetcher.fetch(VISTA_SCHEDULE_URL, force=False)
            movie_urls = list(dict.fromkeys(discover_vista_movie_urls(schedule_html) + movie_urls))
        except Exception as error:
            warnings.append(f"{VISTA_SCHEDULE_URL}: {error}")
        detail_results = parallel_fetch(fetcher, movie_urls, force=False, max_workers=12)
        for page_url in movie_urls:
            result = detail_results.get(page_url)
            if isinstance(result, Exception):
                warnings.append(f"{page_url}: {result}")
                continue
            if not result:
                continue
            detail_html, page_checked_at, _ = result
            try:
                details = parse_vista_detail(detail_html, page_url, current)
            except Exception as error:
                warnings.append(f"{page_url}: {error}")
                continue
            details["checkedAt"] = page_checked_at
            detail_cache[page_url] = details
        details_by_title = {
            match_key(details.get("title")): details
            for details in detail_cache.values()
            if details.get("title")
        }
        for entry in session_entries:
            details = program_details(details_by_title, entry["title"])
            event = make_event(
                source_id="vista-theater",
                source_name="Vista Theater Hollywood",
                title=entry["title"],
                start_at=entry["startAt"],
                now=current,
                page_url=VISTA_SESSIONS_URL,
                ticket_url=VISTA_SESSIONS_URL,
                venue="Vista Theater Hollywood",
                director=details.get("director", ""),
                year=details.get("year", ""),
                format_name=entry.get("format") or details.get("format") or "35mm",
                synopsis=details.get("synopsis", ""),
                notes=" · ".join(filter(None, (details.get("notes", ""), entry.get("notes", "")))),
                image=details.get("image", "") or posters.get(match_key(entry["title"]), ""),
                source_page_url=VISTA_SESSIONS_URL,
                detail_status="verified",
            )
            event["sourceLastChecked"] = details.get("checkedAt", checked_at)
            events.append(event)
    except Exception as error:
        errors.append(f"Vista Theater Hollywood: {error}")
    source = {
        "id": "vista-theater",
        "name": "Vista Theater Hollywood",
        "city": "los-angeles",
        "url": VISTA_SESSIONS_URL,
        "scheduleUrl": VISTA_SCHEDULE_URL,
        "sessionsUrl": VISTA_SESSIONS_URL,
        "adapter": "vista_theater",
        "lastChecked": checked_at,
        "status": "verified" if not errors else "degraded",
        "eventCount": len(events),
        "pagesChecked": 1 + len(detail_cache) if session_entries or detail_cache else 0,
        "durationMs": int((time.monotonic() - started) * 1000),
        "errors": errors[:5],
        "warnings": warnings[:5],
    }
    return {"events": events, "source": source, "errors": errors[:5]}


def _scrape_vidiots(current: datetime, fetcher: CachedFetcher, force: bool) -> dict:
    """Index Vidiots from official pages, with a labeled TeenTix fallback.

    The coming-soon page is authoritative when it server-renders dates and
    times. Movie pages are then best-effort enrichment; if the index omits
    showtimes, they become the conservative fallback source. If the official
    site is blocked or structurally unavailable, TeenTix LA's Vidiots partner
    listing can supply a clearly labeled, optional fallback feed.
    """

    started = time.monotonic()
    checked_at = iso_utc()
    errors: list[str] = []
    warnings: list[str] = []
    events: list[dict] = []
    detail_cache: dict[str, dict] = {}
    movie_urls: list[str] = []
    listing_entries: list[dict] = []
    entries: list[dict] = []
    source_mode = "official"
    source_page_url = VIDIOTS_HOME_URL
    pages_checked = 0

    # Traverse from the official homepage into its current upcoming listings,
    # then into each linked movie page. Individual movie pages are the most
    # specific source for dates and times; listing cards remain a fallback for
    # pages that are temporarily unavailable or omit their showtime markup.
    dated_entries: list[dict] = []
    listing_pages = [VIDIOTS_HOME_URL, VIDIOTS_URL]
    seen_listing_pages: set[str] = set()
    while listing_pages and len(seen_listing_pages) < 4:
        listing_page = listing_pages.pop(0)
        if listing_page in seen_listing_pages:
            continue
        seen_listing_pages.add(listing_page)
        try:
            listing_html, page_checked_at, _ = fetcher.fetch(listing_page, force=force)
            pages_checked += 1
            if listing_page == VIDIOTS_HOME_URL:
                checked_at = page_checked_at or checked_at
                listing_pages.extend(discover_vidiots_traversal_urls(listing_html, listing_page))
            elif source_page_url == VIDIOTS_HOME_URL:
                source_page_url = listing_page
            movie_urls.extend(discover_vidiots_movie_urls(listing_html, listing_page))
            if "data-showtime_id" in listing_html:
                dated_entries.extend(parse_vidiots_listing(listing_html, listing_page, current))
            else:
                listing_entries.extend(parse_vidiots_listing(listing_html, listing_page, current))
        except Exception as error:
            warnings.append(f"{listing_page}: {error}")

    # The home page's cards don't say which day a time is for; use them only when no page does.
    listing_entries = dated_entries or listing_entries
    movie_urls = list(dict.fromkeys(movie_urls))[:DEFAULT_MAX_DETAIL_EVENTS]
    if not movie_urls:
        warnings.append("Official Vidiots: no official movie pages discovered")
    detail_results = parallel_fetch(fetcher, movie_urls, force=force, max_workers=12)
    for page_url in movie_urls:
        result = detail_results.get(page_url)
        if isinstance(result, Exception):
            warnings.append(f"{page_url}: {result}")
            continue
        if not result:
            warnings.append(f"{page_url}: empty response")
            continue
        detail_html, page_checked_at, _ = result
        pages_checked += 1
        try:
            details = parse_vidiots_movie_detail(detail_html, page_url, current)
        except Exception as error:
            warnings.append(f"{page_url}: {error}")
            continue
        details["checkedAt"] = page_checked_at
        detail_cache[page_url] = details

    detail_entries = [
        {
            "title": details.get("title") or _vidiots_title_from_url(page_url),
            "pageUrl": page_url,
            "startAt": showtime["startAt"],
            "notes": showtime.get("notes", ""),
            "ticketUrl": showtime.get("ticketUrl", ""),
        }
        for page_url, details in detail_cache.items()
        if details.get("title") and details.get("showtimes")
        for showtime in details["showtimes"]
    ]
    detail_pages_with_schedule = {url for url, details in detail_cache.items() if details.get("hasSchedule")} | {entry["pageUrl"] for entry in detail_entries}
    if detail_entries:
        # Do not let a less-specific listing card duplicate or override the
        # authoritative schedule from the same official movie page.
        entries = detail_entries + [
            entry for entry in listing_entries if entry.get("pageUrl") not in detail_pages_with_schedule
        ]
    else:
        entries = listing_entries
    if not entries:
        warnings.append("Official Vidiots: no upcoming showtimes found")

    unique_entries: dict[tuple[str, str], dict] = {}
    for entry in entries:
        key = (
            screening_title_key(entry.get("title", "")),
            entry.get("startAt").isoformat() if entry.get("startAt") else "",
        )
        current_entry = unique_entries.get(key)
        if current_entry is None or (
            entry.get("pageUrl") in detail_pages_with_schedule
            and current_entry.get("pageUrl") not in detail_pages_with_schedule
        ):
            unique_entries[key] = entry
    entries = list(unique_entries.values())

    # The official site currently blocks some server environments. TeenTix's
    # partner venue page is a public listing of the same Vidiots program and is
    # used only when the official adapter cannot produce any upcoming events.
    if not entries:
        try:
            partner_html, partner_checked_at, _ = fetcher.fetch(VIDIOTS_PARTNER_URL, force=force)
            checked_at = partner_checked_at
            pages_checked += 1
            partner_entries = parse_vidiots_partner_listing(partner_html, VIDIOTS_PARTNER_URL, current)
            if partner_entries:
                entries = partner_entries
                source_mode = "partner-fallback"
                source_page_url = VIDIOTS_PARTNER_URL
                warnings.append("Official Vidiots unavailable; using TeenTix LA partner listing")
            else:
                errors.append("TeenTix LA Vidiots partner listing: no upcoming showtimes found")
        except Exception as error:
            errors.append(f"TeenTix LA Vidiots partner listing: {error}")

    for entry in entries:
        page_url = entry["pageUrl"]
        details = detail_cache.get(page_url, {})
        start_at = entry["startAt"]
        is_partner = source_mode == "partner-fallback"
        event = make_event(
            source_id="vidiots",
            source_name="Vidiots",
            title=entry["title"],
            start_at=start_at,
            now=current,
            page_url=page_url,
            ticket_url=entry.get("ticketUrl") or details.get("ticketUrl") or page_url,
            venue="Vidiots",
            director=details.get("director", ""),
            year=details.get("year", ""),
            format_name=details.get("format", ""),
            synopsis=details.get("synopsis", ""),
            notes=" · ".join(filter(None, (details.get("notes", ""), entry.get("notes", "")))),
            image=details.get("image", ""),
            source_page_url=source_page_url,
            detail_status="partner-fallback" if is_partner else "verified",
        )
        event["sourceLastChecked"] = details.get("checkedAt", checked_at)
        if is_partner:
            event["sourceLabel"] = "Partner listing · TeenTix LA / Vidiots"
            event["synopsis"] = "Partner listing from TeenTix LA for Vidiots. Check the event page for current ticket availability."
        events.append(event)

    if not events and not errors:
        errors.append("Vidiots official and TeenTix fallback: no upcoming showtimes found")
    source = {
        "id": "vidiots",
        "name": "Vidiots",
        "city": "los-angeles",
        "url": VIDIOTS_HOME_URL,
        "scheduleUrl": VIDIOTS_URL,
        "partnerUrl": VIDIOTS_PARTNER_URL,
        "adapter": "vidiots",
        "required": False,
        "sourceMode": source_mode,
        "lastChecked": checked_at,
        "status": "verified" if events and not errors else "degraded",
        "eventCount": len(events),
        "pagesChecked": pages_checked,
        "durationMs": int((time.monotonic() - started) * 1000),
        "errors": errors[:5],
        "warnings": warnings[:5],
    }
    return {"events": events, "source": source, "errors": errors[:5]}


# The Lido also hosts concerts, tribute acts and private events; only films go on Rerun.
NOT_A_FILM = re.compile(
    r"\b(?:private event|tribute|concerts?|candlelight|acoustic|band|singer|songwriter|guitar(?:ist)?|album|duo|"
    r"comedy night|stand-?up|one[- ]man|an evening with|opera|swing|jazz|veterans event|"
    r"to the stage|on stage|performing|performs|live shows?)\b",
    re.I,
)
# Checked in the title only: film blurbs say "experience", and "Live Shadow Cast" or "Live Score" is still a film.
NOT_A_FILM_TITLE = re.compile(r"\bexperience\b|\blive\b(?!\s+(?:score|shadow|accompaniment))", re.I)


def is_film_listing(title: str, blurb: str = "") -> bool:
    return not NOT_A_FILM_TITLE.search(title) and not NOT_A_FILM.search(f"{title} {blurb}")


LIDO_EVENTS_URL = "https://www.thelidotheater.com/events"  # robots.txt bars ?format=json, so read the HTML list


def parse_lido_events(html: str) -> list[dict]:
    """Upcoming events on the Lido's Squarespace events page (films and non-films alike)."""
    events: list[dict] = []
    for block in re.findall(r'<article class="eventlist-event eventlist-event--upcoming.*?</article>', html, re.S):
        title = re.search(r'class="eventlist-title-link">(.*?)</a>', block, re.S)
        start = re.search(r"dates=(\d{8}T\d{6}Z)", block)  # the Google Calendar link carries the exact UTC start
        if not title or not start:
            continue
        link = re.search(r'href="(/events/[^"]+)"', block)
        image = re.search(r'data-src="(https://images\.squarespace-cdn\.com/[^"]+)"', block)
        blurb = re.search(r'class="eventlist-excerpt">(.*?)</div>', block, re.S)
        events.append({
            "title": normalize_space(unescape(re.sub(r"<[^>]+>", "", title.group(1)))),
            "startAt": datetime.strptime(start.group(1), "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc),
            "url": urljoin(LIDO_EVENTS_URL, link.group(1)) if link else LIDO_EVENTS_URL,
            "image": unescape(image.group(1)) if image else "",
            "synopsis": normalize_space(unescape(re.sub(r"<[^>]+>", " ", blurb.group(1)))) if blurb else "",
        })
    return events


def _scrape_lido(current: datetime, fetcher: CachedFetcher, force: bool) -> dict:
    started = time.monotonic()
    checked_at = iso_utc()
    errors: list[str] = []
    events: list[dict] = []
    skipped = 0
    try:
        html, checked_at, _ = fetcher.fetch(LIDO_EVENTS_URL, force=force)
        listings = parse_lido_events(html)
        if not listings:
            errors.append("No upcoming events found on the events page")
        for item in listings:
            if item["startAt"] < current or not is_film_listing(item["title"], item["synopsis"]):
                skipped += 1
                continue
            event = make_event(
                source_id="lido-theater", source_name="Lido Theater", title=item["title"], start_at=item["startAt"],
                now=current, page_url=item["url"], ticket_url=item["url"], venue="Lido Theater",
                synopsis=item["synopsis"][:SYNOPSIS_SOURCE_MAX], image=item["image"], source_page_url=LIDO_EVENTS_URL,
            )
            event["sourceLastChecked"] = checked_at
            events.append(event)
    except Exception as error:
        errors.append(f"Lido Theater: {error}")
    return _single_page_source("lido-theater", "Lido Theater", LIDO_EVENTS_URL, "lido_theater", started, checked_at, events, errors, skipped)


def _single_page_source(source_id, name, url, adapter, started, checked_at, events, errors, skipped) -> dict:
    """Source record for venues whose feed may legitimately hold no films this month."""
    source = {
        "id": source_id, "name": name, "city": "los-angeles", "url": url, "adapter": adapter, "required": False,
        "lastChecked": checked_at, "status": "error" if errors else "verified", "eventCount": len(events),
        "pagesChecked": 1, "durationMs": int((time.monotonic() - started) * 1000), "errors": errors[:5],
        "warnings": [f"{skipped} past or non-film events left out"] if skipped else [],
    }
    return {"events": events, "source": source, "errors": errors[:5]}


# Cinemas on Filmbot: each film page carries the film and every showtime as JSON-LD.
FILMBOT_SITES = {
    "frida-cinema": {"name": "The Frida Cinema", "home": "https://thefridacinema.org/"},
    "art-theatre-long-beach": {"name": "Art Theatre Long Beach", "home": "https://arttheatrelongbeach.org/"},
}
FILMBOT_MAX_FILMS = 120
# Both also run new releases; Rerun keeps films at least this many years old (unknown years are kept).
FILMBOT_REPERTORY_YEARS = 2


def filmbot_movie_urls(html: str, home: str) -> list[str]:
    host = urlsplit(home).netloc
    found = re.findall(r"https://[^\"'\s<>]+/movies/[a-z0-9-]+/", html)
    return list(dict.fromkeys(url for url in found if urlsplit(url).netloc == host))


def parse_filmbot_movie(html: str) -> tuple[dict, list[dict]]:
    """A Filmbot film page's JSON-LD: the Movie, and its ScreeningEvents."""
    nodes: list[dict] = []
    for block in re.findall(r'<script type="application/ld\+json"[^>]*>(.*?)</script>', html, re.S):
        try:
            data = json.loads(block)
        except ValueError:
            continue
        found = data if isinstance(data, list) else data.get("@graph", [data]) if isinstance(data, dict) else []
        nodes += [node for node in found if isinstance(node, dict)]
    movie = next((node for node in nodes if node.get("@type") == "Movie"), {})
    screenings = [node for node in nodes if node.get("@type") == "ScreeningEvent" and node.get("startDate")]
    return movie, screenings


def filmbot_year(movie: dict, current: datetime) -> str:
    """The film's year, or "" for a date that can't be real (the Art Theatre has listed a 1990 episode as 2990)."""
    year = str(movie.get("dateCreated", ""))[:4]
    return year if year.isdigit() and int(year) <= current.year + 2 else ""


def _scrape_filmbot(source_id: str, current: datetime, fetcher: CachedFetcher, force: bool) -> dict:
    site = FILMBOT_SITES[source_id]
    started = time.monotonic()
    checked_at = iso_utc()
    errors: list[str] = []
    warnings: list[str] = []
    events: list[dict] = []
    try:
        urls: list[str] = []
        for page in (site["home"], urljoin(site["home"], "coming-soon/")):
            html, checked_at, _ = fetcher.fetch(page, force=force)
            urls += filmbot_movie_urls(html, site["home"])
        urls = list(dict.fromkeys(urls))[:FILMBOT_MAX_FILMS]
        results = parallel_fetch(fetcher, urls, force=False, max_workers=12)
        for url in urls:
            result = results.get(url)
            if isinstance(result, Exception):
                warnings.append(f"{url}: {result}")
                continue
            if not result:
                continue
            movie, screenings = parse_filmbot_movie(result[0])
            year = filmbot_year(movie, current)
            if year.isdigit() and int(year) > current.year - FILMBOT_REPERTORY_YEARS:
                continue  # a new release, not repertory
            directors = movie.get("director") or []
            director = ", ".join(person.get("name", "") for person in directors if isinstance(person, dict))
            for screening in screenings:
                start = datetime.fromisoformat(screening["startDate"])
                if start < current:
                    continue
                sold_out = any("SoldOut" in str(offer.get("availability", "")) for offer in screening.get("offers") or [] if isinstance(offer, dict))
                event = make_event(
                    source_id=source_id,
                    source_name=site["name"],
                    title=unescape(movie.get("name") or screening.get("name", "").split(" - ")[0]),
                    start_at=start,
                    now=current,
                    page_url=url,
                    ticket_url=screening.get("url") or url,
                    venue=site["name"],
                    director=director,
                    year=year if year.isdigit() else "",
                    synopsis=unescape(str(movie.get("description", "")))[:SYNOPSIS_SOURCE_MAX],
                    notes="Sold out" if sold_out else "",
                    image=movie.get("image", ""),
                    source_page_url=url,
                )
                event["sourceLastChecked"] = result[1]
                events.append(event)
        if not urls:
            errors.append("No films found on the home or coming-soon page")
    except Exception as error:
        errors.append(f"{site['name']}: {error}")
    source = {
        "id": source_id,
        "name": site["name"],
        "city": "los-angeles",
        "url": site["home"],
        "adapter": "filmbot",
        "required": False,
        "lastChecked": checked_at,
        "status": "verified" if events and not errors else ("degraded" if events else "error"),
        "eventCount": len(events),
        "pagesChecked": 2,
        "durationMs": int((time.monotonic() - started) * 1000),
        "errors": errors[:5],
        "warnings": warnings[:5],
    }
    return {"events": events, "source": source, "errors": errors[:5]}


def scrape_los_angeles(now: datetime | None = None, fetcher: CachedFetcher | None = None, force: bool = False) -> dict:
    """Fetch all configured official LA sources concurrently and return one verified feed."""

    current = as_la(now)
    fetcher = fetcher or CachedFetcher()
    jobs = {
        "american-cinematheque": _scrape_american_cinematheque,
        "new-beverly": _scrape_new_beverly,
        "vista-theater": _scrape_vista,
        "vidiots": _scrape_vidiots,
        "academy-museum": _scrape_academy_museum,
        "egyptian-theatre": _scrape_egyptian_theatre,
        "fine-arts-theatre": _scrape_fine_arts,
        "filmforum": _scrape_filmforum,
        "old-town-music-hall": _scrape_old_town_music_hall,
        "brain-dead-studios": _scrape_brain_dead_studios,
        "ucla-film-archive": _scrape_ucla_film_archive,
        **{source_id: functools.partial(_scrape_filmbot, source_id) for source_id in FILMBOT_SITES},
        "lido-theater": _scrape_lido,
    }
    results: dict[str, dict] = {}
    with ThreadPoolExecutor(max_workers=len(jobs), thread_name_prefix="rerun-source") as executor:
        futures = {
            source_id: executor.submit(job, current, fetcher, force)
            for source_id, job in jobs.items()
        }
        for source_id, future in futures.items():
            try:
                results[source_id] = future.result()
            except Exception as error:
                name = {
                    "american-cinematheque": "American Cinematheque",
                    "new-beverly": "New Beverly Cinema",
                    "vista-theater": "Vista Theater Hollywood",
                    "vidiots": "Vidiots",
                    "academy-museum": "Academy Museum of Motion Pictures",
                    "egyptian-theatre": "Egyptian Theatre",
                    "fine-arts-theatre": "Fine Arts Theatre Beverly Hills",
                    "filmforum": "Los Angeles Filmforum",
                    "old-town-music-hall": "Old Town Music Hall",
                    "brain-dead-studios": "Brain Dead Studios",
                    "ucla-film-archive": "UCLA Film & Television Archive",
                    **{source_id: site["name"] for source_id, site in FILMBOT_SITES.items()},
                    "lido-theater": "Lido Theater",
                }[source_id]
                results[source_id] = {
                    "events": [],
                    "errors": [f"{name}: {error}"],
                    "source": {
                        "id": source_id,
                        "name": name,
                        "city": "los-angeles",
                        "status": "error",
                        "required": SOURCE_REGISTRY.get(source_id, {}).get("required", True),
                        "eventCount": 0,
                        "pagesChecked": 0,
                        "errors": [f"{name}: {error}"],
                    },
                }

    all_events: list[dict] = []
    sources: list[dict] = []
    errors: list[str] = []
    for source_id in jobs:
        result = results[source_id]
        all_events.extend(result.get("events", []))
        source = result["source"]
        source.setdefault("required", SOURCE_REGISTRY.get(source_id, {}).get("required", True))
        sources.append(source)
        errors.extend(result.get("errors", []))

    normalized_events = add_runtimes(deduplicate_events(map(tidy_listing, all_events)), fetcher)
    enriched_events, artwork = enrich_missing_tmdb_artwork(normalized_events, force=force)
    return {
        "screenings": enriched_events,
        "sources": sources,
        "errors": errors[:15],
        "checkedAt": iso_utc(),
        "sourceCount": len(sources),
        "successfulSources": sum(1 for source in sources if source.get("status") == "verified"),
        "requiredSourceCount": sum(1 for source in sources if source.get("required", True)),
        "successfulRequiredSources": sum(
            1 for source in sources if source.get("required", True) and source.get("status") == "verified"
        ),
        "blockingErrors": [
            error
            for source in sources
            if source.get("required", True)
            for error in source.get("errors", [])
        ][:15],
        "optionalErrors": [
            error
            for source in sources
            if not source.get("required", True)
            for error in source.get("errors", [])
        ][:15],
        "networkRequests": getattr(fetcher, "network_requests", 0),
        "cacheHits": getattr(fetcher, "cache_hits", 0),
        "artwork": artwork,
    }


if __name__ == "__main__":
    result = scrape_los_angeles(force=True)
    print(f"Fetched {len(result['screenings'])} upcoming Los Angeles screenings from {len(result['sources'])} official sources.")
    for source in result["sources"]:
        print(f"- {source['name']}: {source['eventCount']} events ({source['status']})")

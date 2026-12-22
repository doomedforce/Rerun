import json
import sys
import unittest
from datetime import datetime, timedelta
from tempfile import TemporaryDirectory
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import scraper


LA = scraper.LA_TZ
NOW = datetime(2026, 9, 7, 12, 0, tzinfo=LA)


AC_HTML = """
<html><head><meta property="og:image" content="https://assets.example/crash.jpg"></head>
<h1>CRASH</h1><p>FRI SEP 11, 2026 7:30 PM</p>
<p>Aero Theatre | 30th Anniversary</p><p>RELEASED IN: 1996</p>
<p>DIRECTED BY: David Cronenberg</p><h3>ABOUT THE FILM:</h3>
<p>A car crash victim becomes involved with an underground sub-culture.</p>
<p>FORMAT: 35mm</p><h3>Locations</h3><h4>Aero Theatre</h4>
<p>1328 Montana Ave</p><a href="https://tickets.example/crash">Tickets</a></html>
"""

AC_EGYPTIAN_HTML = """
<html><p>Aero Theatre</p><p>Los Feliz 3</p>
<h1>The Power of Paranoia: THE VISIT / TRAP</h1><p>MON SEP 28, 2026 7:00 PM</p>
<p>Egyptian Theatre | Q&amp;A with filmmaker M. Night Shyamalan</p>
<h3>ABOUT THE FILMS:</h3><p>Two films about paranoia.</p><p>FORMAT: DCP</p>
<h3>Locations</h3><h4>Egyptian Theatre</h4><p>6712 Hollywood Blvd</p></html>
"""

AC_LOS_FELIZ_HTML = """
<html><p>Aero Theatre</p><p>Egyptian Theatre</p>
<h1>CRASH</h1><p>FRI SEP 11, 2026 7:30 PM</p>
<p>Los Feliz 3 | Introduction by filmmaker</p><p>RELEASED IN: 1996</p>
<p>DIRECTED BY: David Cronenberg</p><h3>ABOUT THE FILM:</h3>
<p>A car crash victim becomes involved with an underground sub-culture.</p>
<p>FORMAT: 35mm</p><h3>Locations</h3><h4>Los Feliz 3</h4>
<p>1822 N Vermont Ave</p></html>
"""

AC_STRAW_DOGS_HTML = """
<html><h1>STRAW DOGS</h1><p>TUE SEP 8, 2026 10:00 PM</p>
<p>Los Feliz 3 | ‘You Can’t Stream That on Television’</p>
<p>RELEASED IN: 1971</p><p>DIRECTED BY: Sam Peckinpah</p>
<p>FORMAT: 35mm</p><h3>Locations</h3><h4>Los Feliz 3</h4>
<p>1822 N Vermont Ave</p><h2>Related Events</h2>
<a href="/now-showing/two-lane-black-top-09-08-2026/">TWO-LANE BLACK TOP</a>
<p>Tue September 8, 2026</p><p>7:30 PM</p><a href="/now-showing/two-lane-black-top-09-08-2026/">Read More</a></html>
"""

AC_TWO_LANE_HTML = """
<html><p>Aero Theatre</p><h1>TWO-LANE BLACK TOP</h1>
<p>TUE SEP 8, 2026 7:30 PM</p><p>Aero Theatre | 55th Anniversary</p>
<p>RELEASED IN: 1971</p><p>DIRECTED BY: Monte Hellman</p><p>FORMAT: DCP</p>
<h3>Locations</h3><h4>Aero Theatre</h4><p>1328 Montana Ave</p></html>
"""

AC_SHE_KEEPS_ME_YOUNG_HTML = """
<html><h1>SHE KEEPS ME YOUNG</h1><p>FRI SEP 25, 2026 9:30 PM</p>
<p>MUBI Theatre at Aero Theatre | Beyond Fest 2026</p><p>RELEASED IN: 2026</p>
<p>DIRECTED BY: Doron Max Hagay</p><p>FORMAT: DCP</p>
<h3>Locations</h3><h4>Aero Theatre</h4><p>1328 Montana Ave</p></html>
"""

AC_BF_SERIES_HTML = """
<html><h1>Beyond Fest 2026</h1>
<p>FRI SEP 25, 2026</p><p>9:30 PM</p><h3>SHE KEEPS ME YOUNG</h3>
<p>MUBI Theatre at Aero Theatre | Beyond Fest 2026</p>
<a href="/now-showing/she-keeps-me-young-bf-09-25-2026/">View Details</a></html>
"""

AC_SERIES_HTML = """
<html><h1>Programmed by Mel Brooks: 100 Years at the Movies</h1>
<h3>About the Series</h3><h3>Membership</h3>
<p>WED SEP 9, 2026</p><p>7:30 PM</p><h3>THE ELEPHANT MAN</h3>
<p>Aero Theatre | 'Programmed by Mel Brooks: 100 Years at the Movies'</p>
<a href="/now-showing/the-elephant-man-09-09-2026/">View Details</a>
</html>
"""

AC_MULTI_MONTH_SERIES_HTML = """
<html><h1>Program</h1>
<p>SUN SEP 6, 2026</p><p>7:00 PM</p><h3>PAST FILM</h3><p>Los Feliz 3 | Program</p>
<a href="/now-showing/past-film-09-06-2026/">View Details</a>
<p>TUE OCT 6, 2026</p><p>10:00 PM</p><h3>FUTURE FILM</h3><p>Los Feliz 3 | Program</p>
<a href="/now-showing/future-film-10-06-2026/">View Details</a>
</html>
"""

AC_SERIES_CARD_ASSOCIATION_HTML = """
<html><h1>Program</h1>
<h3>DOUBLE INDEMNITY</h3>
<p>WED SEP 9, 2026</p><p>7:30 PM</p><h3>THE ELEPHANT MAN</h3>
<p>Aero Theatre | Program</p>
<a href="/now-showing/double-indemnity-10-17-2026/">View Details</a>
<p>SAT OCT 17, 2026</p><p>12:00 PM</p><h3>DOUBLE INDEMNITY</h3>
<p>Egyptian Theatre | Program</p>
<a href="/now-showing/the-elephant-man-09-09-2026/">View Details</a>
</html>
"""

SCHEDULE_HTML = """
<html><h1>Monthly Programming</h1><h2>September 2026</h2>
<a href="/program/september-8-rocky-bound-for-glory/">Tue, September 08 7:30 pm / 10:00 pm Rocky (Garrett Brown In Person) / Bound for Glory More Info / Buy Tickets</a>
<a href="/program/september-11-magnolia-friday-matinee/">Fri, September 11 2:00 pm Magnolia More Info / Buy Tickets</a></html>
"""

DETAIL_HTML = """
<html><h1>Special Event</h1><p>September 08, 2026</p>
<h3>Rocky (Garrett Brown In Person)</h3><p>7:30 pm</p>
<h3>Bound for Glory</h3><p>10:00 pm</p>
<h2>Rocky (Garrett Brown In Person)</h2><p>Underdog boxer.</p>
<p>Director</p><p>John G. Avildsen</p><p>Year</p><p>1976</p><p>Format</p><p>35mm</p>
<h2>Bound for Glory</h2><p>Woody Guthrie.</p>
<p>Director</p><p>Hal Ashby</p><p>Year</p><p>1976</p><p>Format</p><p>35mm</p>
<a href="https://ticketing.uswest.veezi.com">Buy Tickets</a></html>
"""

VISTA_HTML = """
<html>
<h2>Monthly Programming</h2>
<p>September</p><p>7th</p><p>Monday</p>
<a href="https://ticketing.uswest.veezi.com/showtimes/1">1:00 pm</a>
<a href="https://ticketing.uswest.veezi.com/showtimes/2">4:00 pm</a>
<p>September</p><p>8th</p><p>Tuesday</p><p>Matinee</p>
<a href="https://ticketing.uswest.veezi.com/showtimes/3">2:00 pm</a>
<h3>Onslaught</h3><p>2026 | 1h 32m | 35mm Presentation</p>
<p>A rogue squad of super soldiers breaks loose in the desert.</p>
<p>Director</p><p>Adam Wingard</p>
<a href="/movies/onslaught/">More Info</a>
<a href="https://ticketing.uswest.veezi.com">Buy Tickets</a>
</html>
"""

NEW_BEV_UNTITLED_TIME_HTML = """
<html><h1>Monthly Programming</h1><h2>September 2026</h2>
<a href="/program/september-14-program/">Mon, September 14 7:30 pm More Info / Buy Tickets</a>
</html>
"""

VISTA_LIVE_DETAIL_HTML = """
<html><h3>Showtimes</h3>
<p>September, 8th 2026</p>
<a href="https://ticketing.uswest.veezi.com/showtimes/1">1:00 pm</a>
<a href="https://ticketing.uswest.veezi.com/showtimes/2">4:00 pm</a>
<p>September, 9th 2026</p>
<a href="https://ticketing.uswest.veezi.com/showtimes/3">7:30 pm</a>
<h3>Summary</h3><p>Underdog boxer.</p>
<p>Director</p><p>Adam Wingard</p></html>
"""

VEEZI_SESSIONS_HTML = """
<html><h1>VISTA THEATER</h1><h2>Show Times</h2>
<h3>Tuesday 8, September</h3><h3>Onslaught</h3><p>R for strong bloody violence</p>
<h4>Tuesday 8, September</h4>
<a href="https://ticketing.uswest.veezi.com/ticket/1">1:00 PM BOOKINGS CLOSED</a>
<a href="https://ticketing.uswest.veezi.com/ticket/2">4:00 PM</a>
<h3>Wednesday 9, September</h3><h3>Great Guy/Held for Ransom</h3>
<p>Video Archives 16mm and DVD Screening</p><h4>Wednesday 9, September</h4>
<a href="https://ticketing.uswest.veezi.com/ticket/3">2:00 PM</a>
<h3>Friday 11, September</h3><h3>Streets of Fire</h3><h4>Friday 11, September</h4>
<a href="https://ticketing.uswest.veezi.com/ticket/4">11:59 PM SOLD OUT</a></html>
"""

VIDIOTS_INDEX_HTML = """
<html><h1>Coming Soon to Vidiots</h1>
<article><a href="/movies/possession/">Possession</a></article>
<a href="https://example.com/movies/fake/">Fake external page</a></html>
"""

VIDIOTS_INDEX_WITH_SHOWTIME_HTML = """
<html><h1>Coming Soon to Vidiots</h1>
<article><a href="/movies/possession/">Possession</a>
<p>Friday, September 11, 2026</p><a href="/tickets/possession">7:30 PM</a></article></html>
"""

VIDIOTS_HOME_HTML = """
<html><h1>Vidiots</h1>
<a href="/coming-soon/">Coming Soon</a>
<a href="/upcoming-movies/">Upcoming Movies</a>
</html>
"""

VIDIOTS_MULTI_SHOWTIME_DETAIL_HTML = """
<html><h1>Possession</h1>
<p>Friday, September 11, 2026</p><a href="https://tickets.example/possession-730">7:30 PM</a>
<p>Friday, September 11, 2026</p><a href="https://tickets.example/possession-945">9:45 PM</a>
<p>Director: Andrzej Zulawski</p><p>1981</p><p>35mm</p></html>
"""

VIDIOTS_RELATED_SHOWTIME_DETAIL_HTML = """
<html><h1>Only at Seven</h1>
<p>Friday, September 11, 2026</p><a href="https://tickets.example/only-at-seven">7:00 PM</a>
<h2>Related Movies</h2>
<p>Friday, September 11, 2026</p><a href="https://tickets.example/another-movie">9:45 PM</a>
</html>
"""

VIDIOTS_DETAIL_HTML = """
<html><head><meta property="og:image" content="https://assets.example/possession.jpg"></head>
<h1>Possession</h1><p>Friday, September 11, 2026</p>
<a href="https://tickets.example/possession">7:30 PM</a>
<p>Director: Andrzej Zulawski</p><p>1981</p><p>35mm</p>
<p>Special guest in attendance</p></html>
"""

VIDIOTS_PARTNER_HTML = """
<html><h1>Vidiots</h1><h2>Upcoming Events</h2>
<article><h3><a href="/calendar/event/the-traveler/">The Traveler</a></h3>
<p>Saturday, September 12, 2026</p><p>4:30pm</p></article>
<article><h3><a href="/calendar/event/splash/">Splash</a></h3>
<p>Saturday, September 12, 2026</p><p>7:00pm</p></article>
</html>
"""

ACADEMY_CALENDAR_HTML = """
<html><body>
<a href="/programs/detail/far-from-heaven-019fce4c-example">Far from Heaven</a>
<a href="/en/calendar?programTypes=16i3uOYQwism7sMDhIQr2O&page=2">Next</a>
</body></html>
"""

ACADEMY_DETAIL_HTML = """
<html><head>
<meta property="og:image" content="https://assets.example/far-from-heaven.jpg">
<script type="application/json">{"name":"Far from Heaven in 35mm","startDate":"2026-09-23T19:30:00-07:00","endDate":"2026-09-24T19:30:00-07:00","releaseYear":"2002","format":"35mm","description":"A lush drama.","programType":"Screenings","relatedEvents":[{"name":"Related Screening","startDate":"2026-09-15T19:30:00-07:00"}]}</script>
</head><body>
<h1>Far from Heaven in 35mm</h1>
<p>Screening from Series</p><p>Wed, Sep 23, 2026</p>
<p>In person: producer Brad Simpson</p><p>35mm</p>
<a href="https://tickets.example/far-from-heaven">Buy Tickets</a>
</body></html>
"""

ACADEMY_NON_SCREENING_HTML = """
<html><h1>Monster Mash</h1><p>Special Events</p>
<p>Sat, Sep 26, 2026</p><p>A family day at the museum.</p></html>
"""

ACADEMY_RELATED_TIME_HTML = """
<html><body><h1>Own Event Without a Posted Time</h1>
<p>Screening from Series</p><p>Thu, Sep 24, 2026</p>
<h2>More in Series</h2><p>Fri, Sep 25, 2026</p><p>9:45 PM</p>
</body></html>
"""

ACADEMY_SHARED_LABEL_HTML = """
<html><head><script type="application/json">{"name":"Hocus Pocus","startDate":"2026-10-03T19:30:00-07:00"}</script></head>
<body><p>Screening from Series<a href="/programs/series/family-matinees">Family Matinees</a></p>
<h1>Hocus Pocus</h1><p>Sat, Oct 3, 2026</p></body></html>
"""

FINE_ARTS_HTML = """
<html><h2>Fine Arts Theatre Beverly Hills</h2>
<h3>Wednesday 23, September</h3><h3>Citizen Kane</h3>
<h4>Wednesday 23, September</h4><a href="/ticket/1">7:30 PM</a></html>
"""

FILMFORUM_HTML = """
<html><h2><a href="/events/rare-film-2026-09-27/">Rare Film</a></h2>
<p>Date: Sep 27, 2026 7:30PM</p><p>Location: 2220 Arts + Archives</p>
<p>A rare theatrical screening.</p>
<a href="/events/rare-film-2026-09-27/">Details</a>
<a href="https://tickets.example/rare-film">Buy Tickets</a></html>
"""

FILMFORUM_MULTI_HTML = """
<html>
<h2><a href="/events/rare-film-2026-09-27/">Rare Film</a></h2>
<p>Date: Sep 27, 2026 7:30PM</p><p>Location: 2220 Arts + Archives</p>
<a href="/events/rare-film-2026-09-27/">Details</a>
<a href="https://link.dice.fm/rare-film">Buy Tickets</a>
<h2><a href="/events/another-film-2026-10-04/">Another Film</a></h2>
<p>Date: Oct 4, 2026 7:30PM</p><p>Location: 2220 Arts + Archives</p>
<a href="/events/another-film-2026-10-04/">Details</a>
<a href="https://link.dice.fm/another-film">Buy Tickets</a>
</html>
"""

FILMFORUM_RARE_DETAIL_HTML = """
<html><h1>Rare Film</h1><p>Rare film program.</p>
<a href="https://link.dice.fm/correct-rare-film">Buy Tickets</a></html>
"""

FILMFORUM_ANOTHER_DETAIL_HTML = """
<html><h1>Another Film</h1><p>Another film program.</p>
<a href="https://link.dice.fm/correct-another-film">Buy Tickets</a></html>
"""

OLD_TOWN_SHOWINGS = {"showingsForDate": {"data": [
    {"id": "1", "time": "2026-10-24T21:30:00Z", "published": True, "private": False, "past": False,
     "movie": {"name": "The Gold Rush", "urlSlug": "the-gold-rush", "directedBy": "Charlie Chaplin", "releaseDate": "1925-06-26",
               "synopsis": "<div>1925 &bull; A classic silent film.&nbsp;\u2022 Live Accompaniment by Robert York on the Mighty Wurlitzer</div>"}},
    {"id": "2", "time": "2026-10-25T03:00:00Z", "published": True, "private": True, "past": False, "movie": {"name": "Private Event"}},
    {"id": "3", "time": "2026-09-01T03:00:00Z", "published": True, "private": False, "past": False, "movie": {"name": "Already Shown"}},
]}}

UCLA_HTML = """
<html><head><meta property="og:image" content="https://cinema.ucla.edu/dandridge.jpg"></head>
<body><h1>Introducing Dorothy Dandridge</h1><p>Screening 1 of 3</p>
<p>Dec 2, 2026</p><p>7:00 pm</p><p>Billy Wilder Theater</p>
<p>Year</p><p>1999</p><p>Digital</p></body></html>
"""

UCLA_RELATED_TIME_HTML = """
<html><body><h1>Current UCLA Event</h1><p>Screening 1 of 1</p>
<p>Dec 2, 2026</p><p>7:00 pm</p><p>Billy Wilder Theater</p>
<h2>More in this series</h2><p>Dec 3, 2026</p><p>9:45 pm</p><p>Another Theater</p>
</body></html>
"""

UCLA_SERIES_HTML = """
<html><body><h1>Dorothy Dandridge</h1><p>Billy Wilder Theater</p>
<article><h2><a href="/events/introducing-dorothy-dandridge-2026-12-02/">Introducing Dorothy Dandridge</a></h2>
<p>Dec 2, 20267:30 pm</p><p>35mm</p></article>
<article><h2><a href="/events/malaga-decks-ran-red-2026-12-13/">Malaga / Decks Ran Red</a></h2>
<p>Dec 13, 2026</p><p>7:00 pm</p><p>16mm</p></article>
<h2>Stay updated</h2><a href="/events/unrelated-nav-event-2026-12-20/">Unrelated nav event</a>
<p>Dec 20, 2026</p><p>9:45 pm</p></body></html>
"""

UCLA_SERIES_GRAPH_SEED_HTML = """
<html><body><h1>Bridge Series</h1>
<a href="/series/october-program-2026/">October Program</a>
</body></html>
"""

UCLA_SERIES_GRAPH_CURRENT_HTML = """
<html><body><h1>October Program</h1><p>Billy Wilder Theater</p>
<a href="/events/october-film-2026-10-17/">October Film</a>
<p>Oct 17, 2026</p><p>7:30 pm</p><p>35mm</p></body></html>
"""

BRAIN_DEAD_PROGRAMMING_HTML = """
<html><body><h2>UPCOMING EVENTS</h2>
<article><a href="https://studios.wearebraindead.com/movies/chat-pile-presents-teen-witch/">CHAT PILE PRESENTS: TEEN WITCH</a>
<p>⚲ LOS ANGELES, CA</p><p>• THU, OCT 1ST @ 7PM</p></article>
<article><p>ELEPHANT GYM: MORE REAL THAN DREAMS DOCUMENTARY</p>
<p>⚲ LOS ANGELES, CA</p><p>• TUE, OCT 13TH @ 7PM</p></article>
<article><p>50/50 HORROR • SHORT FILM FESTIVAL</p>
<p>⚲ LOS ANGELES, CA</p><p>• SUN, OCT 18TH @ 6PM</p></article>
<article><p>MELAINA KOL LIVE + SPECIAL GUESTS @ BRAIN DEAD STUDIOS</p>
<p>⚲ LOS ANGELES, CA</p><p>• MON, OCT 5TH @ 7PM</p></article>
<article><p>BUILD YOUR OWN SYNTH @ BRAIN DEAD STUDIOS</p>
<p>⚲ LOS ANGELES, CA</p><p>• FRI, SEP 25TH @ 5PM</p></article>
<article><p>OUT-OF-TOWN FILM SCREENING</p>
<p>⚲ MASPETH, NY</p><p>• THU, OCT 29TH @ 7PM</p></article>
<h2>BRAIN DEAD STUDIOS</h2><p>611 N Fairfax Ave, Los Angeles, CA 90036</p>
</body></html>
"""

BRAIN_DEAD_LINKED_MOVIE_PROGRAMMING_HTML = """
<html><body><h2>UPCOMING EVENTS</h2>
<article><a href="https://studios.wearebraindead.com/movies/boy-meets-girl/">BOY MEETS GIRL</a>
<p>⚲ LOS ANGELES, CA</p><p>• FRI, SEP 25TH @ 7PM</p></article>
<article><a href="https://studios.wearebraindead.com/special_events/night-patrol/">NIGHT PATROL</a>
<p>⚲ LOS ANGELES, CA</p><p>• FRI, SEP 25TH @ 9PM</p></article>
</body></html>
"""

BRAIN_DEAD_COMING_SOON_HTML = """
<html><body>
<a href="/movies/boy-meets-girl/">Boy Meets Girl</a>
<a href="/special_events/night-patrol/">Night Patrol</a>
<a href="/special_events/build-your-own-synth/">Build Your Own Synth</a>
</body></html>
"""

BRAIN_DEAD_BOY_MEETS_GIRL_HTML = """
<html><head><meta property="og:image" content="https://studios.wearebraindead.com/images/boy.jpg"></head>
<body><h1>Boy Meets Girl / Funky Forest</h1><p>Fri, Sep 25, 2026</p><p>7:30 PM</p>
<p>35mm double feature.</p><a href="https://tickets.example/boy-meets-girl">Tickets</a></body></html>
"""

BRAIN_DEAD_SPECIAL_SCREENING_HTML = """
<html><body><h1>Night Patrol</h1><p>Special screening followed by a Q&amp;A.</p>
<p>Fri, Sep 25, 2026</p><p>9:00 PM</p><a href="https://tickets.example/night-patrol">Tickets</a></body></html>
"""

BRAIN_DEAD_SPECIAL_WORKSHOP_HTML = """
<html><body><h1>Build Your Own Synth</h1><p>Hands-on workshop for analog instruments.</p>
<p>Fri, Sep 25, 2026</p><p>5:00 PM</p></body></html>
"""

BRAIN_DEAD_MATO_VENUE_HTML = """
<html><body><h2>Upcoming Events</h2>
<a href="/event/boy-meets-girl-funky-forest-25-sep-2026">Boy Meets Girl / Funky Forest Brain Dead Studios · $13 Film</a>
<a href="/event/build-your-own-synth-workshop-25-sep-2026">Build Your Own Synth Workshop Brain Dead Studios Workshops</a>
<h2>Past Events</h2>
<a href="/event/past-film">Past Film Brain Dead Studios Film</a>
</body></html>
"""

BRAIN_DEAD_MATO_BOY_MEETS_GIRL_HTML = """
<html><body><h1>Boy Meets Girl / Funky Forest</h1><p>When</p><p>Friday, 25 September</p>
<p>About</p><p>A double feature of Leos Carax's Boy Meets Girl and Funky Forest: The First Contact.</p>
<h2>Related Events in Los Angeles</h2><p>Unrelated future screening</p></body></html>
"""

UCLA_SITEMAP_INDEX_XML = """
<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
  <sitemap><loc>https://www.cinema.ucla.edu/events-sitemap.xml</loc></sitemap>
</sitemapindex>
"""

UCLA_EVENT_SITEMAP_XML = """
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
  <url><loc>https://cinema.ucla.edu/events/introducing-dorothy-dandridge-2026-12-02/</loc></url>
  <url><loc>https://cinema.ucla.edu/series/archive-treasures/</loc></url>
</urlset>
"""

UCLA_EVENT_SITEMAP_WITH_HISTORY_XML = """
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
  <url><loc>https://www.cinema.ucla.edu/events/past-event-2026-01-01/</loc></url>
  <url><loc>https://www.cinema.ucla.edu/events/introducing-dorothy-dandridge-2026-12-02/</loc></url>
</urlset>
"""

AC_DIRECTORS_VILLAGE_HTML = """
<html><head><meta property="og:image" content="https://assets.example/primetime.jpg"></head>
<body><h1>PRIMETIME</h1><p>WED SEP 23, 2026 7:00 PM</p>
<p>Directors Village | Beyond Fest 2026 Opening Night</p><p>Q&amp;A with filmmaker Lance Oppenheim</p>
<p>RELEASED IN: 2026</p><p>DIRECTED BY: Lance Oppenheim</p><p>FORMAT: DCP</p>
<h3>Locations</h3><h4>Directors Village</h4><p>961 Broxton Ave</p></body></html>
"""

AC_DIRECTORS_SERIES_WRONG_VENUE_HTML = """
<html><h1>Beyond Fest</h1><p>WED SEP 23, 2026</p><p>7:00 PM</p>
<h3>PRIMETIME</h3><p>Aero Theatre | Legacy series card</p>
<a href="/now-showing/primetime-09-23-2026/">View Details</a></html>
"""

EGYPTIAN_FILM_HTML = """
<html><head><meta property="og:image" content="https://netflixstrapicentralcms.blob.core.windows.net/egyptian-discovery.jpg"></head>
<body><p>American Cinematheque at Egyptian</p><p>Fri Sep 25</p><h1>Egyptian Discovery</h1>
<p>Q&amp;A with the filmmaker</p><p>YEAR</p><p>2026</p><p>FORMAT</p><p>35MM</p><p>DIRECTOR</p><p>Jane Director</p>
<h2>SYNOPSIS</h2><p>A restored film shown on the Egyptian Theatre's official program.</p>
<h2>MORE IN THIS SERIES</h2><p>Unrelated recommendation</p></body></html>
"""

EGYPTIAN_TIMED_EVENT_HTML = """
<html><body><h1>Egyptian Midnight Film</h1><p>WHEN 9:45 PM SAT SEP 26, 2026</p>
<p>Screening followed by conversation</p><p>FORMAT</p><p>DCP</p>
<a href="https://tickets.egyptiantheatre.com/example">Tickets</a></body></html>
"""

EGYPTIAN_CURRENT_SERIES_HTML = """
<html><h1>Beyond Fest 2026</h1>
<a href="/film/egyptian-discovery">Egyptian Discovery</a>
<a href="/event/egyptian-midnight-film">Egyptian Midnight Film</a></html>
"""


class FakeFetcher:
    network_requests = 0
    cache_hits = 0

    def __init__(self, pages):
        self.pages = pages

    def fetch(self, url, force=False):
        self.network_requests += 1
        if url not in self.pages:
            raise RuntimeError(f"missing fixture: {url}")
        return self.pages[url], "2026-09-07T19:00:00Z", False


class FakeTmdbClient:
    enabled = True
    cache_hits = 0
    network_requests = 0

    def __init__(self, matches):
        self.matches = matches
        self.lookups = []

    def lookup(self, title, year, force=False):
        self.lookups.append((title, year, force))
        self.network_requests += 1
        return self.matches.get((scraper.normalize_key(title), year))


class ScreeningFormatTests(unittest.TestCase):
    def test_format_comes_from_title_then_listing_then_venue(self):
        from scraper import screening_format
        self.assertEqual(screening_format("", "Once Upon a Time in... Hollywood (70mm)", "Vista Theater Hollywood"), "70mm")
        self.assertEqual(screening_format("35mm / 70mm", "Lawrence of Arabia in 70 MM", "Vista Theater Hollywood"), "70mm")
        self.assertEqual(screening_format("", "Alien (4k) / Aliens 35mm", "Aero Theatre"), "4K / 35mm")
        self.assertEqual(screening_format("16mm", "Meshes of the Afternoon", "Vidiots"), "16mm")
        self.assertEqual(screening_format("", "Pulp Fiction", "New Beverly Cinema"), "35mm")
        self.assertEqual(screening_format("", "Pulp Fiction", "Vidiots"), "DCP")
        self.assertEqual(screening_format("16mm", "Meshes of the Afternoon", "Vidiots"), "16mm")
        self.assertEqual(screening_format("", "Pulp Fiction", "Brain Dead Studios"), "Format not listed")

    def test_ticketing_titles_find_their_program_page(self):
        from scraper import match_key, program_details
        pages = {match_key("The Others"): {"image": "others.jpg", "ticketUrl": "bev/others", "year": "2001", "director": "Alejandro Amenabar"},
                 match_key("Ken Russell's The Devils"): {"image": "devils.jpg", "year": "1971"}}
        self.assertEqual(program_details(pages, "Ken Russell's The Devils 35mm")["year"], "1971")
        bill = program_details(pages, "The Others/The Orphanage")
        self.assertEqual(bill, {"image": "others.jpg", "ticketUrl": "bev/others"})  # the picture, not one film's credits
        self.assertEqual(program_details(pages, "Pieces"), {})
        self.assertEqual(match_key("KEN RUSSELL’S THE DEVILS"), match_key("Ken Russell's The Devils 35mm"))
        self.assertEqual(match_key("Seven (Original 35mm Silver Retention Print)"), match_key("Seven"))

    def test_fine_arts_site_gives_pictures_and_full_titles(self):
        from datetime import datetime
        from scraper import LA_TZ, fine_arts_program, parse_fine_arts_site
        html = ('<img src="data:image/gif;base64,x" data-srclazy="//img1.wsimg.com/ip/Logo.png">'
                '<p>70mm screenings every month.</p>'
                '<img src="//img1.wsimg.com/ip/Interstellar.jpg"><p>2014 PG-13</p><p>Thursday, Nov 26th</p><p>at 2pm and 7:30pm</p>'
                '<img src="//img1.wsimg.com/ip/Ghibli.jpg"><p>Saturday, Dec 19th</p><p>Ghibli Double Feature II</p>'
                '<p>My Neighbor Totoro (Subtitled) 7:00 PM (86 minutes)</p><p>&amp;</p>'
                '<p>Grave of the Fireflies (Subtitled)&nbsp; 9:15 PM (89 minutes)</p>')
        blocks = parse_fine_arts_site(html)
        self.assertEqual([b["image"] for b in blocks], ["https://img1.wsimg.com/ip/Interstellar.jpg", "https://img1.wsimg.com/ip/Ghibli.jpg"])
        self.assertEqual(blocks[0]["films"], {})  # "at 2pm and 7:30pm" is not a film
        bill = fine_arts_program(blocks, datetime(2026, 12, 19, 19, 0, tzinfo=LA_TZ))
        self.assertEqual(bill["bill"], "My Neighbor Totoro / Grave of the Fireflies")
        self.assertEqual(fine_arts_program(blocks, datetime(2026, 11, 26, 19, 30, tzinfo=LA_TZ))["image"], "https://img1.wsimg.com/ip/Interstellar.jpg")
        self.assertEqual(fine_arts_program(blocks, datetime(2027, 1, 24, 14, 0, tzinfo=LA_TZ)), {})

    def test_filmbot_film_page_gives_film_and_showtimes(self):
        import json as _json
        from scraper import filmbot_movie_urls, parse_filmbot_movie
        home = '<a href="https://thefridacinema.org/movies/the-omen/">x</a><a href="https://thefridacinema.org/movies/the-omen/">y</a><a href="https://elsewhere.org/movies/nope/">z</a>'
        self.assertEqual(filmbot_movie_urls(home, "https://thefridacinema.org/"), ["https://thefridacinema.org/movies/the-omen/"])
        graph = {"@graph": [
            {"@type": "MovieTheater", "name": "The Frida Cinema"},
            {"@type": "Movie", "name": "The Omen", "dateCreated": "1976-06-25", "image": "https://s3.amazonaws.com/nightjarprod/content/uploads/sites/344/omen.jpg", "director": [{"@type": "Person", "name": "Richard Donner"}]},
            {"@type": "ScreeningEvent", "startDate": "2026-10-28T17:00:00-07:00", "url": "https://thefridacinema.org/purchase/2064883/", "offers": [{"availability": "https://schema.org/SoldOut"}]},
        ]}
        movie, screenings = parse_filmbot_movie('<script type="application/ld+json">' + _json.dumps(graph) + '</script><script type="application/ld+json">{bad</script>')
        self.assertEqual(movie["name"], "The Omen")
        self.assertEqual([s["url"] for s in screenings], ["https://thefridacinema.org/purchase/2064883/"])

    def test_only_films_from_venues_that_also_host_shows(self):
        from scraper import is_film_listing
        films = [("Hocus Pocus", "A spellbinding Halloween favorite."),
                 ("The Rocky Horror Picture Show Featuring a Live Shadow Cast", "Come up to the lab."),
                 ("Frozen", "Meet Anna & Elsa in person, then sing along to Disney's magical winter adventure."),
                 ("Star Wars: The Force Awakens", "")]
        shows = [("Closed for a private event", ""), ("Devotional - The Depeche Mode Experience", ""),
                 ("DSB - The World's Greatest Journey Tribute Band", ""), ("Candlelight Newport Beach", "Candlelight concerts"),
                 ("Paul Thorn Live", ""), ("Lissie", "The singer-songwriter returns."),
                 ("The Hollywood Stones", "bring the look and sound of The Rolling Stones to the stage")]
        self.assertTrue(all(is_film_listing(*film) for film in films))
        self.assertFalse(any(is_film_listing(*show) for show in shows))

    def test_page_text_skips_styles_and_scripts(self):
        from scraper import parse_html
        parser = parse_html('<style>:root{--wp--preset--x:1}</style><script>var a = "35mm";</script><p>Rushmore</p>')
        self.assertEqual(parser.lines, ["Rushmore"])

    def test_listing_text_rejects_code(self):
        from scraper import clean_director, looks_like_code
        self.assertTrue(looks_like_code(":root{--wp--preset--aspect-ratio--square: 1;"))
        self.assertTrue(looks_like_code("<div class=x>"))
        self.assertFalse(looks_like_code("Q&A with the director · 35mm"))
        self.assertFalse(looks_like_code("A < B is a film about math"))
        self.assertEqual(clean_director("Wes Anderson Run Time: 93 min."), "Wes Anderson")
        self.assertEqual(clean_director("Bill Roberts, Hamilton Luske, Jack Kinney"), "Bill Roberts, Hamilton Luske, Jack Kinney")
        self.assertEqual(clean_director("David Fincher and cinematographer Darius Khondji worked with the lab to create a small number of prints"), "")

    def test_academy_urls_come_from_cms_slugs(self):
        from scraper import discover_academy_event_urls
        html = r'<script>self.__next_f.push(["{\\"slug\\":\\"gremlins-019fceba-f20a-417b-ed3c-bd5163cf63fa\\"}"])</script>'
        self.assertEqual(discover_academy_event_urls(html), ["https://www.academymuseum.org/en/programs/detail/gremlins-019fceba-f20a-417b-ed3c-bd5163cf63fa/"])

    def test_filmbot_year_ignores_impossible_dates(self):
        from datetime import datetime
        from scraper import filmbot_year
        now = datetime(2026, 11, 2)
        self.assertEqual(filmbot_year({"dateCreated": "1990-10-06"}, now), "1990")
        self.assertEqual(filmbot_year({"dateCreated": "2026-12-25"}, now), "2026")
        self.assertEqual(filmbot_year({"dateCreated": "2990-11-03"}, now), "")
        self.assertEqual(filmbot_year({}, now), "")

    def test_lido_event_page(self):
        from scraper import parse_lido_events
        lido = ('<article class="eventlist-event eventlist-event--upcoming eventlist-event--hasimg"><a href="/events/hocus-pocus-102926">'
                '<img data-src="https://images.squarespace-cdn.com/content/v1/66f4/hocus.jpg"></a>'
                '<h1 class="eventlist-title"><a href="/events/hocus-pocus-102926" class="eventlist-title-link">Hocus Pocus</a></h1>'
                '<a href="http://www.google.com/calendar/event?action=TEMPLATE&text=Hocus&dates=20261030T020000Z/20261030T033000Z">G</a>'
                '<div class="eventlist-excerpt"><p>A Halloween favorite.</p></div></article>'
                '<article class="eventlist-event eventlist-event--past"><a class="eventlist-title-link">Old</a></article>')
        [event] = parse_lido_events(lido)
        self.assertEqual((event["title"], event["startAt"].isoformat(), event["url"]),
                         ("Hocus Pocus", "2026-10-30T02:00:00+00:00", "https://www.thelidotheater.com/events/hocus-pocus-102926"))


class ScraperTests(unittest.TestCase):
    def test_academy_discovery_follows_filtered_calendar_pagination(self):
        self.assertEqual(
            scraper.discover_academy_event_urls(ACADEMY_CALENDAR_HTML),
            ["https://www.academymuseum.org/programs/detail/far-from-heaven-019fce4c-example/"],
        )
        localized = '<a href="/en/programs/detail/the-beguiled-019fc-example">The Beguiled</a>'
        self.assertEqual(
            scraper.discover_academy_event_urls(localized),
            ["https://www.academymuseum.org/en/programs/detail/the-beguiled-019fc-example/"],
        )
        self.assertEqual(
            scraper.discover_academy_traversal_urls(ACADEMY_CALENDAR_HTML),
            ["https://www.academymuseum.org/en/calendar?programTypes=16i3uOYQwism7sMDhIQr2O&page=2"],
        )

    def test_academy_sitemap_index_reaches_detail_pages(self):
        sitemap_index = """
        <sitemapindex><sitemap><loc>https://www.academymuseum.org/program-sitemap.xml</loc></sitemap></sitemapindex>
        """
        program_sitemap = """
        <urlset><url><loc>https://www.academymuseum.org/en/programs/detail/far-from-heaven-019f-example</loc></url></urlset>
        """
        self.assertEqual(
            scraper.discover_academy_sitemap_urls(sitemap_index, "https://www.academymuseum.org/sitemap.xml"),
            ["https://www.academymuseum.org/program-sitemap.xml"],
        )
        pages = {
            scraper.ACADEMY_CALENDAR_URL: "<html></html>",
            scraper.ACADEMY_FILMS_URL: "<html></html>",
            scraper.ACADEMY_SITEMAP_URLS[0]: sitemap_index,
            "https://www.academymuseum.org/program-sitemap.xml": program_sitemap,
            "https://www.academymuseum.org/en/programs/detail/far-from-heaven-019f-example/": ACADEMY_DETAIL_HTML,
        }
        result = scraper._scrape_academy_museum(NOW, FakeFetcher(pages), force=True)
        self.assertEqual(result["source"]["status"], "verified")
        self.assertEqual(len(result["events"]), 1)

    def test_academy_parser_requires_screenings_label_and_reads_embedded_metadata(self):
        event = scraper.parse_academy_event(
            ACADEMY_DETAIL_HTML,
            "https://www.academymuseum.org/programs/detail/far-from-heaven-019fce4c-example/",
            NOW,
        )
        self.assertIsNotNone(event)
        self.assertEqual(event["venue"], "Academy Museum of Motion Pictures")
        self.assertEqual(event["startAt"], "2026-09-23T19:30:00-07:00")
        self.assertEqual(event["format"], "35mm")
        self.assertEqual(event["sourceStatus"], "verified-academy-calendar")
        localized_event = scraper.parse_academy_event(
            ACADEMY_DETAIL_HTML,
            "https://www.academymuseum.org/en/programs/detail/far-from-heaven-019fce4c-example/",
            NOW,
        )
        self.assertIsNotNone(localized_event)
        self.assertEqual(localized_event["startAt"], "2026-09-23T19:30:00-07:00")
        self.assertIsNone(
            scraper.parse_academy_event(
                ACADEMY_NON_SCREENING_HTML,
                "https://www.academymuseum.org/programs/detail/monster-mash-example/",
                NOW,
            )
        )

    def test_academy_parser_accepts_screening_label_sharing_a_series_link_block(self):
        event = scraper.parse_academy_event(
            ACADEMY_SHARED_LABEL_HTML,
            "https://www.academymuseum.org/programs/detail/hocus-pocus-example/",
            NOW,
        )
        self.assertIsNotNone(event)
        self.assertEqual(event["title"], "Hocus Pocus")
        self.assertEqual(event["startAt"], "2026-10-03T19:30:00-07:00")

    def test_academy_sitemap_is_additive_when_calendar_has_a_card(self):
        calendar_url = "https://www.academymuseum.org/programs/detail/calendar-screening-example/"
        series_url = "https://www.academymuseum.org/programs/series/sitemap-series-example/"
        series_event_url = "https://www.academymuseum.org/programs/detail/sitemap-screening-example/"
        pages = {
            scraper.ACADEMY_CALENDAR_URL: '<a href="/programs/detail/calendar-screening-example">Calendar Screening</a>',
            scraper.ACADEMY_FILMS_URL: "<html></html>",
            scraper.ACADEMY_SITEMAP_URLS[0]: f"<urlset><url><loc>{series_url}</loc></url></urlset>",
            series_url: '<a href="/programs/detail/sitemap-screening-example">Sitemap Screening</a>',
            calendar_url: ACADEMY_DETAIL_HTML.replace("Far from Heaven", "Calendar Screening"),
            series_event_url: ACADEMY_DETAIL_HTML.replace("Far from Heaven", "Sitemap Screening"),
        }
        with patch.object(scraper, "ACADEMY_SERIES_SEED_URLS", ()):
            result = scraper._scrape_academy_museum(NOW, FakeFetcher(pages), force=True)
        self.assertEqual(result["source"]["status"], "verified")
        self.assertEqual({event["title"] for event in result["events"]}, {"Calendar Screening in 35mm", "Sitemap Screening in 35mm"})

    def test_empty_academy_result_is_degraded_with_an_actionable_warning(self):
        pages = {
            scraper.ACADEMY_CALENDAR_URL: "<html></html>",
            scraper.ACADEMY_CALENDAR_FALLBACK_URL: "<html></html>",
            scraper.ACADEMY_FILMS_URL: "<html></html>",
            **{url: "<urlset></urlset>" for url in scraper.ACADEMY_SITEMAP_URLS},
        }
        with patch.object(scraper, "ACADEMY_SERIES_SEED_URLS", ()):
            result = scraper._scrape_academy_museum(NOW, FakeFetcher(pages), force=True)
        self.assertEqual(result["source"]["status"], "degraded")
        self.assertIn("No future Academy screenings", result["source"]["warnings"][0])

    def test_academy_show_that_has_started_is_over_not_untimed(self):
        page = "https://www.academymuseum.org/programs/detail/far-from-heaven-019fce4c-example/"
        before, after = (scraper.parse_academy_event(ACADEMY_DETAIL_HTML, page, datetime(2026, 9, 23, hour, tzinfo=LA)) for hour in (18, 21))
        self.assertEqual(before["time"], "7:30 PM")
        self.assertIsNone(after)

    def test_academy_parser_never_uses_a_related_event_time(self):
        event = scraper.parse_academy_event(
            ACADEMY_RELATED_TIME_HTML,
            "https://www.academymuseum.org/programs/detail/own-event-without-a-posted-time/",
            NOW,
        )
        self.assertIsNotNone(event)
        self.assertEqual(event["startAt"], "2026-09-24T12:00:00-07:00")
        self.assertEqual(event["time"], "Time TBA")
        self.assertEqual(event["ticketStatus"], "details")
        self.assertEqual(event["sourceStatus"], "verified-academy-date-only")
        self.assertNotIn("9:45", event["notes"])

    def test_academy_scraper_traverses_calendar_and_detail_pages(self):
        calendar_page_2 = '<a href="/programs/detail/second-screening-019f-example">Second Screening</a>'
        pages = {
            scraper.ACADEMY_CALENDAR_URL: ACADEMY_CALENDAR_HTML,
            "https://www.academymuseum.org/en/calendar?programTypes=16i3uOYQwism7sMDhIQr2O&page=2": calendar_page_2,
            "https://www.academymuseum.org/programs/detail/far-from-heaven-019fce4c-example/": ACADEMY_DETAIL_HTML,
            "https://www.academymuseum.org/programs/detail/second-screening-019f-example/": ACADEMY_DETAIL_HTML.replace("Far from Heaven", "Second Screening"),
        }
        result = scraper._scrape_academy_museum(NOW, FakeFetcher(pages), force=True)
        self.assertEqual(result["source"]["status"], "verified")
        self.assertEqual(len(result["events"]), 2)

    def test_academy_scraper_uses_server_rendered_series_when_calendar_is_empty(self):
        detail_url = "https://www.academymuseum.org/programs/detail/far-from-heaven-019fce4c-example/"
        pages = {
            scraper.ACADEMY_CALENDAR_URL: "<html><p>Data Loading in Progress</p></html>",
            scraper.ACADEMY_FILMS_URL: "<html><h1>Screenings &amp; Series</h1></html>",
            scraper.ACADEMY_SERIES_SEED_URLS[0]: '<a href="/programs/detail/far-from-heaven-019fce4c-example">Far from Heaven</a>',
            detail_url: ACADEMY_DETAIL_HTML,
        }
        result = scraper._scrape_academy_museum(NOW, FakeFetcher(pages), force=True)
        self.assertEqual(result["source"]["status"], "verified")
        self.assertEqual(result["source"]["eventCount"], 1)

    def test_additional_repertory_sources_parse_official_shapes(self):
        fine_arts = scraper.parse_fine_arts_sessions(FINE_ARTS_HTML, NOW)
        self.assertEqual(fine_arts[0]["title"], "Citizen Kane")
        self.assertEqual(fine_arts[0]["startAt"].isoformat(), "2026-09-23T19:30:00-07:00")

        filmforum = scraper.discover_filmforum_entries(FILMFORUM_HTML)
        self.assertEqual(filmforum[0]["title"], "Rare Film")
        self.assertEqual(filmforum[0]["location"], "2220 Arts + Archives")
        self.assertTrue(filmforum[0]["pageUrl"].endswith("/events/rare-film-2026-09-27/"))

        old_town = scraper.parse_old_town_showings(OLD_TOWN_SHOWINGS, NOW)
        self.assertEqual([show["title"] for show in old_town], ["The Gold Rush"])  # private and past showings skipped
        self.assertEqual(old_town[0]["startAt"].isoformat(), "2026-10-24T14:30:00-07:00")
        self.assertEqual(old_town[0]["year"], "1925")
        self.assertEqual(old_town[0]["pageUrl"], "https://www.oldtownmusichall.org/movie/the-gold-rush/")
        self.assertEqual(old_town[0]["synopsis"], "A classic silent film.")
        self.assertIn("Mighty Wurlitzer", old_town[0]["notes"])

        ucla = scraper.parse_ucla_event(
            UCLA_HTML,
            "https://www.cinema.ucla.edu/events/introducing-dorothy-dandridge-2026-12-02/",
            NOW,
        )
        self.assertIsNotNone(ucla)
        self.assertEqual(ucla["venue"], "Billy Wilder Theater")
        self.assertEqual(ucla["startAt"], "2026-12-02T19:00:00-08:00")

    def test_filmforum_ticket_links_are_resolved_from_each_detail_page(self):
        entries = scraper.discover_filmforum_entries(FILMFORUM_MULTI_HTML)
        self.assertEqual([entry["ticketUrl"] for entry in entries], ["", ""])
        pages = {
            scraper.FILMFORUM_SCHEDULE_URL: FILMFORUM_MULTI_HTML,
            "https://www.lafilmforum.org/events/rare-film-2026-09-27/": FILMFORUM_RARE_DETAIL_HTML,
            "https://www.lafilmforum.org/events/another-film-2026-10-04/": FILMFORUM_ANOTHER_DETAIL_HTML,
        }
        result = scraper._scrape_filmforum(NOW, FakeFetcher(pages), force=True)
        ticket_urls = {event["title"]: event["ticketUrl"] for event in result["events"]}
        self.assertEqual(ticket_urls["Rare Film"], "https://link.dice.fm/correct-rare-film")
        self.assertEqual(ticket_urls["Another Film"], "https://link.dice.fm/correct-another-film")

    def test_ucla_sitemap_index_reaches_event_urls(self):
        self.assertEqual(
            scraper.discover_ucla_sitemap_urls(UCLA_SITEMAP_INDEX_XML, scraper.UCLA_SITEMAP_URL),
            ["https://www.cinema.ucla.edu/events-sitemap.xml"],
        )
        self.assertEqual(
            scraper.discover_ucla_event_urls(UCLA_EVENT_SITEMAP_XML),
            ["https://cinema.ucla.edu/events/introducing-dorothy-dandridge-2026-12-02/"],
        )

    def test_ucla_series_cards_supply_exact_upcoming_showtimes(self):
        self.assertEqual(
            scraper.discover_ucla_series_urls(
                '<a href="/series/dorothy-dandridge-2026/">Dorothy Dandridge</a>'
            ),
            ["https://www.cinema.ucla.edu/series/dorothy-dandridge-2026/"],
        )
        events = scraper.parse_ucla_series_events(
            UCLA_SERIES_HTML,
            "https://www.cinema.ucla.edu/series/dorothy-dandridge-2026/",
            NOW,
        )
        self.assertEqual([event["title"] for event in events], ["Introducing Dorothy Dandridge", "Malaga / Decks Ran Red"])
        self.assertEqual(events[0]["startAt"], "2026-12-02T19:30:00-08:00")
        self.assertEqual(events[1]["startAt"], "2026-12-13T19:00:00-08:00")
        self.assertEqual(events[0]["format"], "35mm")
        self.assertEqual(events[0]["ticketStatus"], "details")

    def test_ucla_series_prose_mentioning_theaters_is_not_the_venue(self):
        prose = "<p>With his latest film arriving in theaters this November, the Archive presents his early work.</p>"
        html = UCLA_SERIES_HTML.replace("<h1>Dorothy Dandridge</h1>", f"<h1>Dorothy Dandridge</h1>{prose}")
        events = scraper.parse_ucla_series_events(html, "https://www.cinema.ucla.edu/series/dorothy-dandridge-2026/", NOW)
        self.assertEqual({event["venue"] for event in events}, {"Billy Wilder Theater"})

    def test_ucla_scraper_uses_static_series_cards_when_indexes_are_client_rendered(self):
        pages = {
            scraper.UCLA_EVENTS_URL: "<html><p>Data Loading in Progress</p></html>",
            scraper.UCLA_SERIES_URL: "<html><p>Data Loading in Progress</p></html>",
            **{url: "<urlset></urlset>" for url in scraper.UCLA_SITEMAP_URLS},
            **{url: UCLA_SERIES_HTML for url in scraper.UCLA_SERIES_SEED_URLS},
        }
        result = scraper._scrape_ucla_film_archive(NOW, FakeFetcher(pages), force=True)
        self.assertEqual(result["source"]["status"], "verified")
        self.assertEqual(result["source"]["eventCount"], 2)
        self.assertEqual(
            [event["title"] for event in result["events"]],
            ["Introducing Dorothy Dandridge", "Malaga / Decks Ran Red"],
        )

    def test_ucla_series_graph_reaches_current_programs_from_a_server_rendered_seed(self):
        seed_url = "https://www.cinema.ucla.edu/series/bridge-series-2026/"
        current_series_url = "https://www.cinema.ucla.edu/series/october-program-2026/"
        event_url = "https://www.cinema.ucla.edu/events/october-film-2026-10-17/"
        pages = {
            scraper.UCLA_EVENTS_URL: "<html><p>Data Loading in Progress</p></html>",
            scraper.UCLA_SERIES_URL: "<html><p>Data Loading in Progress</p></html>",
            **{url: "<urlset></urlset>" for url in scraper.UCLA_SITEMAP_URLS},
            seed_url: UCLA_SERIES_GRAPH_SEED_HTML,
            current_series_url: UCLA_SERIES_GRAPH_CURRENT_HTML,
            # The event page's parsed time differs from the series-card time.
            # They still name the same official event URL and must merge.
            event_url: UCLA_HTML.replace("Introducing Dorothy Dandridge", "October Film").replace("Dec 2, 2026", "Oct 17, 2026"),
        }
        with patch.object(scraper, "UCLA_SERIES_SEED_URLS", (seed_url,)):
            result = scraper._scrape_ucla_film_archive(NOW, FakeFetcher(pages), force=True)
        self.assertEqual(result["source"]["status"], "verified")
        self.assertEqual([event["title"] for event in result["events"]], ["October Film"])
        self.assertEqual(result["events"][0]["time"], "7:30 PM")

    def test_brain_dead_programming_keeps_only_los_angeles_screenings(self):
        entries = scraper.parse_brain_dead_programming(BRAIN_DEAD_PROGRAMMING_HTML, NOW)
        self.assertEqual(
            [entry["title"] for entry in entries],
            [
                "CHAT PILE PRESENTS: TEEN WITCH",
                "ELEPHANT GYM: MORE REAL THAN DREAMS DOCUMENTARY",
                "50/50 HORROR • SHORT FILM FESTIVAL",
            ],
        )
        self.assertEqual(entries[0]["startAt"].isoformat(), "2026-10-01T19:00:00-07:00")
        self.assertEqual(entries[0]["pageUrl"], "https://studios.wearebraindead.com/movies/chat-pile-presents-teen-witch/")
        self.assertEqual(entries[1]["ticketUrl"], scraper.BRAIN_DEAD_COMING_SOON_URL)

        result = scraper._scrape_brain_dead_studios(
            NOW,
            FakeFetcher({scraper.BRAIN_DEAD_PROGRAMMING_URL: BRAIN_DEAD_PROGRAMMING_HTML}),
            force=True,
        )
        self.assertEqual(result["source"]["status"], "verified")
        self.assertEqual(result["source"]["eventCount"], 3)
        self.assertEqual({event["venue"] for event in result["events"]}, {"Brain Dead Studios"})

    def test_brain_dead_official_movie_paths_bypass_the_title_filter(self):
        entries = scraper.parse_brain_dead_programming(BRAIN_DEAD_LINKED_MOVIE_PROGRAMMING_HTML, NOW)
        self.assertEqual([entry["title"] for entry in entries], ["BOY MEETS GIRL"])
        self.assertEqual(entries[0]["pageUrl"], "https://studios.wearebraindead.com/movies/boy-meets-girl/")

        pages = scraper.discover_brain_dead_detail_pages(BRAIN_DEAD_COMING_SOON_HTML)
        self.assertEqual(
            pages,
            [
                {"pageUrl": "https://studios.wearebraindead.com/movies/boy-meets-girl/", "kind": "movie"},
                {"pageUrl": "https://studios.wearebraindead.com/special_events/night-patrol/", "kind": "special-event"},
                {"pageUrl": "https://studios.wearebraindead.com/special_events/build-your-own-synth/", "kind": "special-event"},
            ],
        )

        pages_by_url = {
            scraper.BRAIN_DEAD_COMING_SOON_URL: BRAIN_DEAD_COMING_SOON_HTML,
            scraper.BRAIN_DEAD_PROGRAMMING_URL: "<html></html>",
            "https://studios.wearebraindead.com/movies/boy-meets-girl/": BRAIN_DEAD_BOY_MEETS_GIRL_HTML,
            "https://studios.wearebraindead.com/special_events/night-patrol/": BRAIN_DEAD_SPECIAL_SCREENING_HTML,
            "https://studios.wearebraindead.com/special_events/build-your-own-synth/": BRAIN_DEAD_SPECIAL_WORKSHOP_HTML,
        }
        result = scraper._scrape_brain_dead_studios(NOW, FakeFetcher(pages_by_url), force=True)
        self.assertEqual(result["source"]["status"], "verified")
        self.assertEqual(result["source"]["sourceMode"], "official-slate")
        self.assertEqual(
            {event["title"] for event in result["events"]},
            {"Boy Meets Girl / Funky Forest", "Night Patrol"},
        )
        boy = next(event for event in result["events"] if event["title"] == "Boy Meets Girl / Funky Forest")
        self.assertEqual(boy["time"], "7:30 PM")
        self.assertEqual(boy["sourceStatus"], "verified-brain-dead-movie")

    def test_brain_dead_uses_a_labeled_film_partner_fallback_when_the_slate_is_blocked(self):
        boy_url = "https://ma.to/event/boy-meets-girl-funky-forest-25-sep-2026"
        pages = {
            scraper.BRAIN_DEAD_PROGRAMMING_URL: "<html></html>",
            scraper.BRAIN_DEAD_MATO_VENUE_URL: BRAIN_DEAD_MATO_VENUE_HTML,
            f"{scraper.BRAIN_DEAD_MATO_VENUE_URL}?page=2": "<html><h2>Upcoming Events</h2></html>",
            boy_url: BRAIN_DEAD_MATO_BOY_MEETS_GIRL_HTML,
        }
        result = scraper._scrape_brain_dead_studios(NOW, FakeFetcher(pages), force=True)
        self.assertEqual(result["source"]["status"], "verified")
        self.assertEqual(result["source"]["sourceMode"], "partner-fallback")
        self.assertEqual(result["source"]["eventCount"], 1)
        event = result["events"][0]
        self.assertEqual(event["title"], "Boy Meets Girl / Funky Forest")
        self.assertEqual(event["time"], "Time TBA")
        self.assertEqual(event["sourceStatus"], "partner-fallback")
        self.assertEqual(event["sourceLabel"], "Partner listing · Mato / Brain Dead Studios")

    def test_ucla_sitemap_is_additive_when_the_index_has_a_stale_event_link(self):
        index_event_url = "https://www.cinema.ucla.edu/events/index-film-2026-10-01/"
        sitemap_event_url = "https://www.cinema.ucla.edu/events/sitemap-film-2026-10-02/"
        pages = {
            scraper.UCLA_EVENTS_URL: '<a href="/events/index-film-2026-10-01/">Index Film</a>',
            scraper.UCLA_SERIES_URL: "<html></html>",
            **{url: "<urlset></urlset>" for url in scraper.UCLA_SITEMAP_URLS},
            scraper.UCLA_SITEMAP_URLS[0]: f"<urlset><url><loc>{sitemap_event_url}</loc></url></urlset>",
            index_event_url: UCLA_HTML.replace("Introducing Dorothy Dandridge", "Index Film").replace("Dec 2, 2026", "Oct 1, 2026"),
            sitemap_event_url: UCLA_HTML.replace("Introducing Dorothy Dandridge", "Sitemap Film").replace("Dec 2, 2026", "Oct 2, 2026"),
        }
        with patch.object(scraper, "UCLA_SERIES_SEED_URLS", ()):
            result = scraper._scrape_ucla_film_archive(NOW, FakeFetcher(pages), force=True)
        self.assertEqual(result["source"]["status"], "verified")
        self.assertEqual({event["title"] for event in result["events"]}, {"Index Film", "Sitemap Film"})

    def test_empty_ucla_result_is_degraded_with_an_actionable_warning(self):
        pages = {
            scraper.UCLA_EVENTS_URL: "<html></html>",
            scraper.UCLA_SERIES_URL: "<html></html>",
            **{url: "<urlset></urlset>" for url in scraper.UCLA_SITEMAP_URLS},
        }
        with patch.object(scraper, "UCLA_SERIES_SEED_URLS", ()):
            result = scraper._scrape_ucla_film_archive(NOW, FakeFetcher(pages), force=True)
        self.assertEqual(result["source"]["status"], "degraded")
        self.assertIn("No future UCLA screenings", result["source"]["warnings"][0])

    def test_ucla_parser_stops_before_more_in_this_series(self):
        event = scraper.parse_ucla_event(
            UCLA_RELATED_TIME_HTML,
            "https://www.cinema.ucla.edu/events/current-ucla-event-2026-12-02/",
            NOW,
        )
        self.assertIsNotNone(event)
        self.assertEqual(event["startAt"], "2026-12-02T19:00:00-08:00")
        self.assertNotIn("Another Theater", event["synopsis"])

    def test_ucla_sitemap_prefers_future_events_before_historical_urls(self):
        future_url = "https://www.cinema.ucla.edu/events/introducing-dorothy-dandridge-2026-12-02/"
        pages = {
            scraper.UCLA_EVENTS_URL: "<html><p>Data Loading in Progress</p></html>",
            scraper.UCLA_SERIES_URL: "<html><p>Data Loading in Progress</p></html>",
            scraper.UCLA_SITEMAP_URLS[0]: UCLA_EVENT_SITEMAP_WITH_HISTORY_XML,
            future_url: UCLA_HTML,
        }
        with patch.object(scraper, "DEFAULT_MAX_AC_EVENTS", 1):
            result = scraper._scrape_ucla_film_archive(NOW, FakeFetcher(pages), force=True)
        self.assertEqual(result["source"]["status"], "verified")
        self.assertEqual(result["source"]["eventCount"], 1)
        self.assertEqual(result["events"][0]["sourceUrl"], future_url)

    def test_egyptian_parser_keeps_date_only_listings_and_explicit_times(self):
        date_only = scraper.parse_egyptian_event(
            EGYPTIAN_FILM_HTML,
            "https://www.egyptiantheatre.com/film/egyptian-discovery/",
            NOW,
        )
        self.assertIsNotNone(date_only)
        self.assertEqual(date_only["venue"], "Egyptian Theatre")
        self.assertEqual(date_only["startAt"], "2026-09-25T12:00:00-07:00")
        self.assertEqual(date_only["time"], "Time TBA")
        self.assertEqual(date_only["ticketStatus"], "details")

        timed = scraper.parse_egyptian_event(
            EGYPTIAN_TIMED_EVENT_HTML,
            "https://www.egyptiantheatre.com/event/egyptian-midnight-film/",
            NOW,
        )
        self.assertIsNotNone(timed)
        self.assertEqual(timed["startAt"], "2026-09-26T21:45:00-07:00")
        self.assertEqual(timed["time"], "9:45 PM")

    def test_egyptian_scraper_traverses_current_series_without_duplicate_date_only_entries(self):
        discovery_url = "https://www.egyptiantheatre.com/film/egyptian-discovery/"
        event_url = "https://www.egyptiantheatre.com/event/egyptian-midnight-film/"
        pages = {
            scraper.EGYPTIAN_HOME_URL: '<a href="/film/egyptian-discovery">Egyptian Discovery</a>',
            scraper.EGYPTIAN_SERIES_URL: "<html></html>",
            scraper.EGYPTIAN_SPECIAL_ENGAGEMENTS_URL: "<html></html>",
            **{url: "<urlset></urlset>" for url in scraper.EGYPTIAN_SITEMAP_URLS},
            scraper.EGYPTIAN_CURRENT_SERIES_SEED_URLS[0]: EGYPTIAN_CURRENT_SERIES_HTML,
            discovery_url: EGYPTIAN_FILM_HTML,
            event_url: EGYPTIAN_TIMED_EVENT_HTML,
        }
        result = scraper._scrape_egyptian_theatre(NOW, FakeFetcher(pages), force=True)
        self.assertEqual(result["source"]["status"], "verified")
        self.assertEqual(result["source"]["eventCount"], 2)
        self.assertEqual([event["title"] for event in result["events"]], ["Egyptian Discovery", "Egyptian Midnight Film"])

    def test_date_only_source_does_not_duplicate_a_timed_official_listing(self):
        events = [
            {
                "city": "los-angeles", "venue": "Egyptian Theatre", "title": "Egyptian Discovery",
                "startAt": "2026-09-25T12:00:00-07:00", "time": "Time TBA", "sourceStatus": "verified-egyptian-theatre-date-only",
            },
            {
                "city": "los-angeles", "venue": "Egyptian Theatre", "title": "Egyptian Discovery",
                "startAt": "2026-09-25T19:30:00-07:00", "time": "7:30 PM", "sourceStatus": "verified",
            },
        ]
        deduped = scraper.deduplicate_events(events)
        self.assertEqual(len(deduped), 1)
        self.assertEqual(deduped[0]["time"], "7:30 PM")

    def test_new_sources_are_optional_and_registered(self):
        for source_id in ("egyptian-theatre", "fine-arts-theatre", "filmforum", "old-town-music-hall", "brain-dead-studios", "ucla-film-archive"):
            self.assertIn(source_id, scraper.SOURCE_REGISTRY)
            self.assertFalse(scraper.SOURCE_REGISTRY[source_id].get("required", True))

    def test_cached_fetcher_retries_transient_http_failure(self):
        class Response:
            headers = {}

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self, limit):
                return b"<html>ok</html>"

        with TemporaryDirectory() as cache_dir:
            failure = HTTPError("https://example.test/feed", 503, "temporarily unavailable", {"Retry-After": "0"}, None)
            fetcher = scraper.CachedFetcher(
                cache_dir=Path(cache_dir),
                request_gap=0,
                retries=1,
                retry_max_seconds=0,
            )
            with patch.object(scraper, "urlopen", side_effect=[failure, Response()]) as mocked_urlopen:
                html, checked_at, from_cache = fetcher.fetch("https://example.test/feed", force=True)

            self.assertEqual(html, "<html>ok</html>")
            self.assertTrue(checked_at)
            self.assertFalse(from_cache)
            self.assertEqual(mocked_urlopen.call_count, 2)
            self.assertEqual(fetcher.network_requests, 2)

    def test_cached_fetcher_keeps_the_last_good_page_after_a_rate_limit(self):
        with TemporaryDirectory() as cache_dir:
            fetcher = scraper.CachedFetcher(cache_dir=Path(cache_dir), request_gap=0, retries=0)
            url = "https://example.test/movie"
            limited = HTTPError(url, 429, "too many requests", {}, None)
            with patch.object(scraper, "urlopen", side_effect=limited):
                with self.assertRaises(HTTPError):
                    fetcher.fetch(url, force=True)  # no earlier copy to fall back on
            fetcher._path_for(url).write_text("<html>last good</html>", encoding="utf-8")
            with patch.object(scraper, "urlopen", side_effect=limited):
                self.assertEqual(fetcher.fetch(url, force=True)[0], "<html>last good</html>")
            self.assertEqual(fetcher.stale_pages, 1)
            gone = HTTPError(url, 404, "not found", {}, None)
            with patch.object(scraper, "urlopen", side_effect=gone):
                with self.assertRaises(HTTPError):
                    fetcher.fetch(url, force=True)  # a removed page must not linger

    def test_cached_fetcher_paces_rate_limited_hosts(self):
        with TemporaryDirectory() as cache_dir:
            fetcher = scraper.CachedFetcher(cache_dir=Path(cache_dir), request_gap=0)
            with patch.object(scraper.time, "sleep") as sleep:
                fetcher._wait_for_host("thefridacinema.org")
                fetcher._wait_for_host("thefridacinema.org")
                fetcher._wait_for_host("example.test")
                fetcher._wait_for_host("example.test")
            self.assertEqual(sleep.call_count, 1)
            self.assertGreater(sleep.call_args[0][0], 1)

    def test_cached_fetcher_gives_veezi_a_longer_timeout(self):
        class Response:
            headers = {}

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self, limit):
                return b"<html>ok</html>"

        with TemporaryDirectory() as cache_dir:
            fetcher = scraper.CachedFetcher(cache_dir=Path(cache_dir), request_gap=0, retries=0, timeout=4)
            with patch.object(scraper, "urlopen", return_value=Response()) as mocked_urlopen:
                fetcher.fetch(scraper.NEW_BEV_SESSIONS_URL, force=True)

            self.assertEqual(mocked_urlopen.call_args.kwargs["timeout"], max(4, scraper.VEEZI_TIMEOUT))

    def test_cached_fetcher_gives_academy_and_ucla_a_longer_timeout(self):
        class Response:
            headers = {}

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self, limit):
                return b"<html>ok</html>"

        with TemporaryDirectory() as cache_dir:
            fetcher = scraper.CachedFetcher(cache_dir=Path(cache_dir), request_gap=0, retries=0, timeout=4)
            with patch.object(scraper, "urlopen", return_value=Response()) as mocked_urlopen:
                fetcher.fetch(scraper.ACADEMY_FILMS_URL, force=True)
            self.assertEqual(mocked_urlopen.call_args.kwargs["timeout"], max(4, scraper.SLOW_SOURCE_TIMEOUT))

        with TemporaryDirectory() as cache_dir:
            fetcher = scraper.CachedFetcher(cache_dir=Path(cache_dir), request_gap=0, retries=0, timeout=4)
            with patch.object(scraper, "urlopen", return_value=Response()) as mocked_urlopen:
                fetcher.fetch(scraper.UCLA_EVENTS_URL, force=True)
            self.assertEqual(mocked_urlopen.call_args.kwargs["timeout"], max(4, scraper.SLOW_SOURCE_TIMEOUT))

    def test_page_parser_collects_lazy_and_responsive_artwork(self):
        parser = scraper.PageParser()
        parser.feed(
            '<picture><source data-srcset="/poster-large.jpg 2x, /poster.jpg 1x">'
            '<img data-lazy-src="/poster-lazy.jpg" style="background-image:url(\'/still.jpg\')"></picture>'
        )
        self.assertEqual(parser.images, ["/poster-large.jpg", "/poster-lazy.jpg"])

    def test_tmdb_lookup_uses_an_exact_year_match_and_caches_it(self):
        class Response:
            headers = {}

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self, limit):
                return json.dumps({"results": [
                    {"id": 111, "title": "Sleeping Dogs", "release_date": "2024-01-01", "poster_path": "/wrong.jpg"},
                    {"id": 222, "title": "Sleeping Dogs", "release_date": "1977-09-29", "poster_path": "/right.jpg"},
                ]}).encode("utf-8")

        with TemporaryDirectory() as cache_dir:
            client = scraper.TmdbArtworkClient(cache_dir=Path(cache_dir), api_key="test-v3-key")
            with patch.object(scraper, "urlopen", return_value=Response()) as mocked_urlopen:
                first = client.lookup("SLEEPING DOGS", "1977")
                second = client.lookup("SLEEPING DOGS", "1977")

        self.assertEqual(first, second)
        self.assertEqual(first["posterUrl"], "https://image.tmdb.org/t/p/w500/right.jpg")
        self.assertEqual(first["tmdbUrl"], "https://www.themoviedb.org/movie/222")
        self.assertEqual(mocked_urlopen.call_count, 1)
        request = mocked_urlopen.call_args.args[0]
        self.assertIn("query=SLEEPING+DOGS", request.full_url)
        self.assertIn("year=1977", request.full_url)
        self.assertIn("api_key=test-v3-key", request.full_url)
        self.assertEqual(client.cache_hits, 1)

    def test_tmdb_fallback_preserves_official_art_and_skips_multi_film_bills(self):
        match = {
            "movieId": "222",
            "posterUrl": "https://image.tmdb.org/t/p/w500/right.jpg",
            "tmdbUrl": "https://www.themoviedb.org/movie/222",
        }
        client = FakeTmdbClient({("sleeping dogs", "1977"): match})
        events = [
            {"title": "SLEEPING DOGS", "year": "1977", "image": "", "sourceUrl": "https://venue.example/sleeping"},
            {"title": "SLEEPING DOGS", "year": "1977", "image": "", "sourceUrl": "https://venue.example/sleeping-late"},
            {"title": "SILENT MOVIE", "year": "1976", "image": "https://venue.example/official.jpg"},
            {"title": "MIRAGE / STRAIT-JACKET", "year": "1965", "image": ""},
            {"title": "Untitled Movie", "year": "—", "image": ""},
        ]

        enriched, summary = scraper.enrich_missing_tmdb_artwork(events, client=client, max_lookups=5)

        self.assertEqual(client.lookups, [("SLEEPING DOGS", "1977", False)])
        self.assertEqual(enriched[0]["image"], match["posterUrl"])
        self.assertEqual(enriched[1]["image"], match["posterUrl"])
        self.assertEqual(enriched[0]["imageSource"], match["tmdbUrl"])
        self.assertIn("not endorsed or certified by TMDB", enriched[0]["imageCredit"])
        self.assertEqual(enriched[2]["image"], "https://venue.example/official.jpg")
        self.assertEqual(enriched[3]["image"], "")
        self.assertEqual(enriched[4]["image"], "")
        self.assertEqual(summary["attempted"], 1)
        self.assertEqual(summary["matched"], 2)
        self.assertEqual(summary["skipped"], 2)

    def test_pacific_fallback_has_correct_daylight_offsets(self):
        fallback = scraper.PacificTimeZone()
        winter = datetime(2026, 1, 15, 12, tzinfo=fallback)
        summer = datetime(2026, 7, 15, 12, tzinfo=fallback)
        self.assertEqual(winter.utcoffset(), timedelta(hours=-8))
        self.assertEqual(summer.utcoffset(), timedelta(hours=-7))
        self.assertEqual(winter.tzname(), "PST")
        self.assertEqual(summer.tzname(), "PDT")

    def test_american_cinematheque_event_extracts_abbreviated_month_and_labels(self):
        event = scraper.parse_american_cinematheque_event(
            AC_HTML,
            "https://www.americancinematheque.com/now-showing/crash-09-11-2026/",
            NOW,
        )
        self.assertIsNotNone(event)
        self.assertEqual(event["startAt"], "2026-09-11T19:30:00-07:00")
        self.assertEqual(event["director"], "David Cronenberg")
        self.assertEqual(event["format"], "35mm")
        self.assertEqual(event["venue"], "Aero Theatre")
        self.assertEqual(event["image"], "https://assets.example/crash.jpg")

    def test_american_cinematheque_rejects_program_pages_as_screenings(self):
        event = scraper.parse_american_cinematheque_event(
            '<html><h1>Programmed by Mel Brooks: 100 Years at the Movies</h1>'
            '<p>WED SEP 9, 2026 7:30 PM</p><p>Aero Theatre | Program</p></html>',
            "https://www.americancinematheque.com/series/programmed-by-mel-brooks-100-years-at-the-movies/",
            NOW,
        )
        self.assertIsNone(event)

    def test_american_cinematheque_uses_event_url_date_not_related_event_date(self):
        html = AC_HTML.replace(
            "FRI SEP 11, 2026 7:30 PM",
            "SAT SEP 12, 2026 9:00 PM FRI SEP 11, 2026 7:30 PM",
        )
        event = scraper.parse_american_cinematheque_event(
            html,
            "https://www.americancinematheque.com/now-showing/crash-09-11-2026/",
            NOW,
        )
        self.assertIsNotNone(event)
        self.assertEqual(event["startAt"], "2026-09-11T19:30:00-07:00")

    def test_american_cinematheque_event_uses_primary_metadata_venue(self):
        cases = (
            (AC_EGYPTIAN_HTML, "https://www.americancinematheque.com/now-showing/the-visit-trap-09-28-2026/", "Egyptian Theatre"),
            (AC_LOS_FELIZ_HTML, "https://www.americancinematheque.com/now-showing/crash-09-11-2026/", "Los Feliz 3"),
            (
                '<p>Aero Theatre | Global navigation/program label</p>' + AC_LOS_FELIZ_HTML,
                "https://www.americancinematheque.com/now-showing/straw-dogs-09-08-2026/",
                "Los Feliz 3",
            ),
        )
        for html, page_url, expected_venue in cases:
            with self.subTest(expected_venue=expected_venue):
                event = scraper.parse_american_cinematheque_event(html, page_url, NOW)
                self.assertIsNotNone(event)
                self.assertEqual(event["venue"], expected_venue)

    def test_american_cinematheque_parses_directors_village_from_detail_location(self):
        event = scraper.parse_american_cinematheque_event(
            AC_DIRECTORS_VILLAGE_HTML,
            "https://www.americancinematheque.com/now-showing/primetime-09-23-2026/",
            NOW,
        )
        self.assertIsNotNone(event)
        self.assertEqual(event["venue"], "Directors Village")
        self.assertEqual(event["neighborhood"], "Westwood")
        self.assertEqual(event["address"], "961 Broxton Avenue, Los Angeles, CA 90024")

    def test_ac_detail_location_wins_over_conflicting_series_card_venue(self):
        series_url = "https://www.americancinematheque.com/series/beyond-fest-2026/"
        event_url = "https://www.americancinematheque.com/now-showing/primetime-09-23-2026/"
        pages = {
            scraper.AC_NOW_SHOWING_URL: f'<a href="{series_url}">Beyond Fest</a>',
            series_url: AC_DIRECTORS_SERIES_WRONG_VENUE_HTML,
            event_url: AC_DIRECTORS_VILLAGE_HTML,
        }
        with patch.object(scraper, "AC_SEED_URLS", []):
            result = scraper._scrape_american_cinematheque(NOW, FakeFetcher(pages), force=True)
        self.assertEqual(result["events"][0]["venue"], "Directors Village")

    def test_american_cinematheque_expands_related_events(self):
        straw_url = "https://www.americancinematheque.com/now-showing/straw-dogs-09-08-2026/"
        two_lane_url = "https://www.americancinematheque.com/now-showing/two-lane-black-top-09-08-2026/"
        pages = {
            scraper.AC_NOW_SHOWING_URL: f'<a href="{straw_url}">STRAW DOGS</a>',
            straw_url: AC_STRAW_DOGS_HTML,
            two_lane_url: AC_TWO_LANE_HTML,
        }
        with patch.object(scraper, "AC_SEED_URLS", []):
            result = scraper._scrape_american_cinematheque(NOW, FakeFetcher(pages), force=True)
        events = {event["title"]: event for event in result["events"]}
        self.assertEqual(result["source"]["status"], "verified")
        self.assertEqual(events["STRAW DOGS"]["venue"], "Los Feliz 3")
        self.assertEqual(events["TWO-LANE BLACK TOP"]["venue"], "Aero Theatre")

    def test_american_cinematheque_discovers_series_and_canonicalizes_tracking(self):
        urls = scraper.discover_american_cinematheque_urls(
            '<a href="/series/programmed-by-mel-brooks-100-years-at-the-movies/">Program</a>'
            '<a href="/now-showing/city-lights-09-03-2026/?mc_cid=tracking">City Lights</a>'
        )
        self.assertEqual(urls, [
            "https://www.americancinematheque.com/series/programmed-by-mel-brooks-100-years-at-the-movies/",
            "https://www.americancinematheque.com/now-showing/city-lights-09-03-2026/",
        ])

    def test_american_cinematheque_expands_series_event_list(self):
        series_url = "https://www.americancinematheque.com/series/programmed-by-mel-brooks-100-years-at-the-movies/"
        elephant_url = "https://www.americancinematheque.com/now-showing/the-elephant-man-09-09-2026/"
        elephant_html = AC_HTML.replace("CRASH", "THE ELEPHANT MAN").replace("FRI SEP 11", "WED SEP 9")
        pages = {
            scraper.AC_NOW_SHOWING_URL: f'<a href="{series_url}">Program</a>',
            series_url: AC_SERIES_HTML,
            elephant_url: elephant_html,
        }
        with patch.object(scraper, "AC_SEED_URLS", []):
            result = scraper._scrape_american_cinematheque(NOW, FakeFetcher(pages), force=True)
        self.assertEqual(result["source"]["status"], "verified")
        self.assertEqual([event["title"] for event in result["events"]], ["THE ELEPHANT MAN"])

    def test_american_cinematheque_series_keeps_future_months_and_drops_past_cards(self):
        entries = scraper.parse_american_cinematheque_series(
            AC_MULTI_MONTH_SERIES_HTML,
            "https://www.americancinematheque.com/series/program/",
            NOW,
        )
        self.assertEqual([entry["title"] for entry in entries], ["FUTURE FILM"])
        self.assertEqual(entries[0]["startAt"].strftime("%Y-%m-%d %H:%M"), "2026-10-06 22:00")
        self.assertEqual(entries[0]["venue"], "Los Feliz 3")

    def test_american_cinematheque_series_keeps_card_titles_with_shifted_heading_and_link_order(self):
        entries = scraper.parse_american_cinematheque_series(
            AC_SERIES_CARD_ASSOCIATION_HTML,
            "https://www.americancinematheque.com/series/program/",
            NOW,
        )
        self.assertEqual([entry["title"] for entry in entries], ["THE ELEPHANT MAN", "DOUBLE INDEMNITY"])
        self.assertEqual([entry["venue"] for entry in entries], ["Aero Theatre", "Egyptian Theatre"])
        self.assertEqual(
            [entry["pageUrl"] for entry in entries],
            [
                "https://www.americancinematheque.com/now-showing/the-elephant-man-09-09-2026/",
                "https://www.americancinematheque.com/now-showing/double-indemnity-10-17-2026/",
            ],
        )

    def test_american_cinematheque_series_never_borrows_another_films_url(self):
        # Dec 21, 2026: three films, one date. The first URL of the day used to win, putting
        # "It's a Wonderful Life" at the Los Feliz 3 instead of the Aero.
        html = """<html><h1>Holidays</h1>
        <p>MON SEP 21, 2026</p><p>7:30 PM</p><h3>IT'S A WONDERFUL LIFE</h3><p>Aero Theatre | Holidays</p>
        <a href="/now-showing/its-a-wonderful-life-09-21-2026/">View Details</a>
        <p>MON SEP 21, 2026</p><p>10:00 PM</p><h3>TANGERINE</h3><p>Los Feliz 3 | Holidays</p>
        <a href="/now-showing/tangerine-09-21-2026/">View Details</a>
        <p>MON SEP 21, 2026</p><p>10:15 PM</p><h3>CAROL</h3><p>Los Feliz 3 | Holidays</p></html>"""
        html = html.replace('<p>MON SEP 21, 2026</p><p>7:30 PM</p>', '<a href="/now-showing/day-of-the-beast-09-21-2026/">x</a><p>MON SEP 21, 2026</p><p>7:30 PM</p>')
        page = "https://www.americancinematheque.com/series/holidays/"
        entries = scraper.parse_american_cinematheque_series(html, page, NOW)
        self.assertEqual(
            [(entry["title"], entry["venue"], entry["pageUrl"].split("/")[-2]) for entry in entries],
            [
                ("IT'S A WONDERFUL LIFE", "Aero Theatre", "its-a-wonderful-life-09-21-2026"),
                ("TANGERINE", "Los Feliz 3", "tangerine-09-21-2026"),
                ("CAROL", "Los Feliz 3", "holidays"),
            ],
        )

    def test_egyptian_date_comes_from_the_header_not_a_banner(self):
        html = """<html><h1>The Egyptian Theatre - Seven</h1><p>David Fincher: By Design</p><p>Mon Sep 28</p><p>Seven</p>
        <p>CLIFF BOOTH, directed by David Fincher, on Netflix September 23</p><p>YEAR</p><p>1995</p></html>"""
        event = scraper.parse_egyptian_event(html, "https://www.egyptiantheatre.com/film/seven-egyptian/", NOW)
        self.assertEqual((event["title"], event["startAt"][:10], event["time"]), ("Seven", "2026-09-28", "Time TBA"))

    def test_academy_year_is_never_the_screening_date(self):
        html = ACADEMY_DETAIL_HTML.replace('"releaseYear"', '"unlabelled"')
        event = scraper.parse_academy_event(html, "https://www.academymuseum.org/programs/detail/far-from-heaven-019fce4c-example/", NOW)
        self.assertNotIn(event["year"], {"2026", "2027"})

    def test_ticket_links_must_be_https(self):
        page = "https://theater.example/film"
        self.assertEqual(scraper.pick_ticket_url(scraper.parse_html('<a href="javascript:void(0)">Buy Tickets</a>'), page), page)

    def test_titles_read_as_titles(self):
        for title, fmt, expected in (
            ("PHANTOM THREAD in 70mm", "70MM", ("Phantom Thread", "70mm")),
            ("LAFCA: DEEP CRIMSON", "DCP", ("LAFCA: Deep Crimson", "DCP")),
            ("The LEGO Movie", "DCP", ("The LEGO Movie", "DCP")),
            ("BRIDGET JONES'S DIARY", "35mm", ("Bridget Jones's Diary", "35mm")),
        ):
            tidy = scraper.tidy_listing({"title": title, "format": fmt})
            self.assertEqual((tidy["title"], tidy["format"]), expected)

    def test_american_cinematheque_series_does_not_turn_program_url_suffixes_into_duplicate_titles(self):
        series_url = "https://www.americancinematheque.com/series/beyond-fest-2026/"
        event_url = "https://www.americancinematheque.com/now-showing/she-keeps-me-young-bf-09-25-2026/"
        entries = scraper.parse_american_cinematheque_series(AC_BF_SERIES_HTML, series_url, NOW)
        self.assertEqual([(entry["title"], entry["pageUrl"]) for entry in entries], [("SHE KEEPS ME YOUNG", event_url)])

        pages = {
            scraper.AC_NOW_SHOWING_URL: '<a href="/series/beyond-fest-2026/">Beyond Fest</a>',
            series_url: AC_BF_SERIES_HTML,
            event_url: AC_SHE_KEEPS_ME_YOUNG_HTML,
        }
        with patch.object(scraper, "AC_SEED_URLS", []):
            result = scraper._scrape_american_cinematheque(NOW, FakeFetcher(pages), force=True)

        matching = [event for event in result["events"] if event["title"] == "SHE KEEPS ME YOUNG"]
        self.assertEqual(len(matching), 1)
        self.assertEqual(matching[0]["time"], "9:30 PM")
        self.assertEqual(matching[0]["venue"], "Aero Theatre")

    def test_american_cinematheque_series_card_survives_detail_failure(self):
        series_url = "https://www.americancinematheque.com/series/program/"
        pages = {
            scraper.AC_NOW_SHOWING_URL: f'<a href="{series_url}">Program</a>',
            series_url: AC_MULTI_MONTH_SERIES_HTML,
        }
        with patch.object(scraper, "AC_SEED_URLS", []):
            result = scraper._scrape_american_cinematheque(NOW, FakeFetcher(pages), force=True)
        future = [event for event in result["events"] if event["title"] == "FUTURE FILM"]
        self.assertEqual(len(future), 1)
        self.assertEqual(future[0]["sourceStatus"], "verified-series-calendar")
        self.assertEqual(future[0]["venue"], "Los Feliz 3")
        self.assertEqual(result["source"]["status"], "verified")
        self.assertTrue(result["source"]["warnings"])

    def test_new_beverly_schedule_pairs_double_feature_titles_and_times(self):
        entries = scraper.parse_new_beverly_schedule(SCHEDULE_HTML, scraper.NEW_BEV_SCHEDULE_URL, NOW)
        self.assertEqual([entry["title"] for entry in entries], [
            "Rocky (Garrett Brown In Person)",
            "Bound for Glory",
            "Magnolia",
        ])
        self.assertEqual([entry["startAt"].strftime("%H:%M") for entry in entries], ["19:30", "22:00", "14:00"])

    def test_new_beverly_schedule_drops_untitled_program_rows(self):
        entries = scraper.parse_new_beverly_schedule(NEW_BEV_UNTITLED_TIME_HTML, scraper.NEW_BEV_SCHEDULE_URL, NOW)
        self.assertEqual(entries, [])

    def test_new_beverly_schedule_drops_ambiguous_multi_time_fallback_rows(self):
        html = """
        <a href="/program/september-11-ambiguous/">
          Friday, September 11 7:00 pm / 9:45 pm One Film More Info
        </a>
        """
        entries = scraper.parse_new_beverly_schedule(html, scraper.NEW_BEV_SCHEDULE_URL, NOW)
        self.assertEqual(entries, [])

    def test_new_beverly_detail_keeps_each_film_metadata(self):
        details = scraper.parse_new_beverly_detail(DETAIL_HTML, "https://thenewbev.com/program/september-8-rocky-bound-for-glory/")
        self.assertEqual(details["films"][0]["director"], "John G. Avildsen")
        self.assertEqual(details["films"][1]["director"], "Hal Ashby")
        self.assertEqual(details["films"][0]["year"], "1976")
        self.assertEqual(details["ticketUrl"], "https://ticketing.uswest.veezi.com")

    def test_vista_detail_extracts_all_showtimes_and_metadata(self):
        details = scraper.parse_vista_detail(
            VISTA_HTML,
            "https://www.vistatheaterhollywood.com/movies/onslaught/",
            NOW,
        )
        self.assertEqual(details["title"], "Onslaught")
        self.assertEqual(details["year"], "2026")
        self.assertEqual(details["format"], "35mm Presentation")
        self.assertEqual(details["director"], "Adam Wingard")
        self.assertTrue(details["ticketUrl"].startswith("https://ticketing.uswest.veezi.com"))
        self.assertEqual([item["startAt"].strftime("%Y-%m-%d %H:%M") for item in details["showtimes"]], [
            "2026-09-07 13:00",
            "2026-09-07 16:00",
            "2026-09-08 14:00",
        ])
        self.assertEqual(details["showtimes"][-1]["notes"], "Matinee")

    def test_vista_live_detail_handles_comma_dates_and_slug_title(self):
        details = scraper.parse_vista_detail(
            VISTA_LIVE_DETAIL_HTML,
            "https://www.vistatheaterhollywood.com/movies/onslaught/",
            NOW,
        )
        self.assertEqual(details["title"], "Onslaught")
        self.assertEqual([item["startAt"].strftime("%Y-%m-%d %H:%M") for item in details["showtimes"]], [
            "2026-09-08 13:00",
            "2026-09-08 16:00",
            "2026-09-09 19:30",
        ])
        self.assertEqual(details["director"], "Adam Wingard")
        self.assertEqual(details["synopsis"], "Underdog boxer.")

    def test_vista_discovery_restricts_to_official_movie_pages(self):
        html = '<a href="/movies/onslaught/">More Info</a><a href="https://example.com/movies/fake">Fake</a>'
        self.assertEqual(
            scraper.discover_vista_movie_urls(html),
            ["https://www.vistatheaterhollywood.com/movies/onslaught/"],
        )

    def test_vista_adapter_keeps_ticket_feed_verified_when_detail_layout_differs(self):
        pages = {
            scraper.VISTA_SESSIONS_URL: VEEZI_SESSIONS_HTML,
        }
        result = scraper._scrape_vista(NOW, FakeFetcher(pages), force=True)
        self.assertEqual(result["source"]["status"], "verified")
        self.assertEqual(result["source"]["eventCount"], 4)
        self.assertEqual({event["title"] for event in result["events"]}, {"Onslaught", "Great Guy/Held for Ransom", "Streets of Fire"})

    def test_vista_veezi_feed_parses_titles_dates_formats_and_sold_out(self):
        entries = scraper.parse_vista_session_feed(VEEZI_SESSIONS_HTML, NOW)
        self.assertEqual([entry["title"] for entry in entries], [
            "Onslaught", "Onslaught", "Great Guy/Held for Ransom", "Streets of Fire",
        ])
        self.assertEqual(entries[0]["startAt"].strftime("%Y-%m-%d %H:%M"), "2026-09-08 13:00")
        self.assertEqual(entries[0]["notes"], "Bookings closed")
        self.assertEqual(entries[2]["format"], "16mm / DVD")
        self.assertEqual(entries[3]["notes"], "Sold out")

    def test_vista_veezi_feed_ignores_generic_non_screening_headings(self):
        html = """
        <html><h3>Special Event</h3><h3>Show Times</h3>
        <h3>Tuesday 8, September</h3>
        <a href="https://ticketing.uswest.veezi.com/ticket/1">7:30 PM</a></html>
        """
        self.assertEqual(scraper.parse_vista_session_feed(html, NOW), [])

    def test_global_deduper_ignores_source_name_and_title_punctuation(self):
        events = [
            {"city": "los-angeles", "venue": "Vista Theater", "title": "The Film", "startAt": "2026-09-11T19:30:00-07:00", "sourceName": "Vista Theater Hollywood", "sourceStatus": "verified"},
            {"city": "los-angeles", "venue": "Vista Theater", "title": "THE-FILM", "startAt": "2026-09-11T19:30:00-07:00", "sourceName": "Vista ticketing", "sourceStatus": "verified-series-calendar", "synopsis": "Richer metadata"},
        ]
        deduped = scraper.deduplicate_events(events)
        self.assertEqual(len(deduped), 1)
        self.assertEqual(deduped[0]["sourceName"], "Vista ticketing")

    def test_vista_adapter_uses_veezi_as_source_of_truth(self):
        pages = {scraper.VISTA_SESSIONS_URL: VEEZI_SESSIONS_HTML}
        result = scraper._scrape_vista(NOW, FakeFetcher(pages), force=True)
        self.assertEqual(result["source"]["status"], "verified")
        self.assertEqual(result["source"]["eventCount"], 4)
        self.assertEqual(result["events"][0]["sourceUrl"], scraper.VISTA_SESSIONS_URL)

    def test_vidiots_discovery_restricts_to_official_movie_pages(self):
        self.assertEqual(
            scraper.discover_vidiots_movie_urls(VIDIOTS_INDEX_HTML),
            ["https://vidiotsfoundation.org/movies/possession/"],
        )

    def test_vidiots_movie_detail_extracts_showtime_and_metadata(self):
        details = scraper.parse_vidiots_movie_detail(
            VIDIOTS_DETAIL_HTML,
            "https://vidiotsfoundation.org/movies/possession/",
            NOW,
        )
        self.assertEqual(details["title"], "Possession")
        self.assertEqual(details["showtimes"][0]["startAt"].strftime("%Y-%m-%d %H:%M"), "2026-09-11 19:30")
        self.assertEqual(details["director"], "Andrzej Zulawski")
        self.assertEqual(details["year"], "1981")
        self.assertEqual(details["format"], "35mm")
        self.assertEqual(details["showtimes"][0]["ticketUrl"], "https://tickets.example/possession")

    def test_vidiots_movie_detail_keeps_multiple_showtimes_on_one_date(self):
        details = scraper.parse_vidiots_movie_detail(
            VIDIOTS_MULTI_SHOWTIME_DETAIL_HTML,
            "https://vidiotsfoundation.org/movies/possession/",
            NOW,
        )
        self.assertEqual(
            [showtime["startAt"].strftime("%Y-%m-%d %H:%M") for showtime in details["showtimes"]],
            ["2026-09-11 19:30", "2026-09-11 21:45"],
        )
        self.assertEqual(
            [showtime["ticketUrl"] for showtime in details["showtimes"]],
            [
                "https://tickets.example/possession-730",
                "https://tickets.example/possession-945",
            ],
        )

    def test_vidiots_movie_detail_ignores_related_movie_showtimes(self):
        details = scraper.parse_vidiots_movie_detail(
            VIDIOTS_RELATED_SHOWTIME_DETAIL_HTML,
            "https://vidiotsfoundation.org/movies/only-at-seven/",
            NOW,
        )
        self.assertEqual(
            [showtime["startAt"].strftime("%H:%M") for showtime in details["showtimes"]],
            ["19:00"],
        )

    def test_egyptian_schedule_gives_every_show_its_own_time_and_print(self):
        def page(title, day):
            return scraper.make_event(source_id="egyptian-theatre", source_name="Egyptian Theatre", title=title, start_at=datetime(2026, 9, day, 12, tzinfo=LA), now=NOW,
                                      page_url="https://www.egyptiantheatre.com/film/x/", ticket_url="", venue="Egyptian Theatre", format_name="35mm", notes="Q&A · Official time not posted", time_label="Time TBA")
        def show(title, day, hour, fmt="", sold=False):
            return {"title": title, "startAt": datetime(2026, 9, day, hour, tzinfo=LA), "ticketUrl": f"https://tickets.example/{day}", "format": fmt, "soldOut": sold}
        pages = [page("Ray Gunn", 7), page("LAFCA Presents: Deep Crimson (Director's Cut)", 9), page("LAFCA: Deep Crimson", 9), page("Later On", 20)]
        both = {**page("Possible Love", 7), "format": "35mm, DCP"}
        self.assertEqual(scraper.apply_egyptian_showtimes([both], [show("Possible Love", 8, 19)], NOW)[0]["format"], "Format not listed")
        shows = [show("Ray Gunn", 7, 10), show("Ray Gunn", 8, 19, "70mm", True), show("Ray Gunn", 9, 15), show("Deep Crimson (Director's Cut)", 9, 19), show("Her", 10, 19)]
        found = [(e["title"][:8], e["startAt"][8:13], e["time"], e["format"], e["notes"]) for e in scraper.apply_egyptian_showtimes(pages, shows, NOW)]
        self.assertEqual(found, [
            ("Ray Gunn", "08T19", "7:00 PM", "70mm", "Q&A · Sold out"),
            ("Ray Gunn", "09T15", "3:00 PM", "Format not listed", "Q&A"),
            ("LAFCA Pr", "09T19", "7:00 PM", "35mm", "Q&A"),
            ("Later On", "20T12", "Time TBA", "35mm", "Q&A · Official time not posted"),
        ])

    def test_veezi_posters_match_the_film_they_name(self):
        html = '<img class="poster" src="/Media/Poster?siteToken=a&amp;code=1" alt="Cliff Booth 35mm" />'
        self.assertEqual(scraper.veezi_posters(html, "https://ticketing.uswest.veezi.com/sessions/?siteToken=a"),
                         {scraper.match_key("Cliff Booth"): "https://ticketing.uswest.veezi.com/Media/Poster?siteToken=a&code=1"})

    def test_run_times_and_descriptions_read_cleanly(self):
        self.assertEqual(scraper.runtime_minutes("<p><b>Run Time:</b> 97 min.</p>"), 97)
        self.assertEqual(scraper.runtime_minutes("<dt>RUNTIME</dt><dd>2h 23m</dd>"), 143)
        self.assertEqual(scraper.runtime_minutes("<span>88 MINUTES</span><p>45 minutes before a show</p>"), 88)
        self.assertEqual(scraper.runtime_minutes("Runtime 90 min. Runtime 77 min."), 0)  # a double bill
        page = '<div class="show-content"><p><strong>Screenwriters</strong>: Wes Anderson</p><p>Two kids &amp; a <i>canoe</i>.</p></div>'
        self.assertEqual(scraper.show_content(page), "Two kids & a canoe.")
        long = "A sentence that carries on for a good while about the film. " * 12
        self.assertTrue(scraper.clean_synopsis(long).endswith("film.") and len(scraper.clean_synopsis(long)) <= 520)
        self.assertEqual(scraper.clean_synopsis("Muppets alike! Picks from the Video Store Want more?"), "Muppets alike!")
        self.assertEqual(scraper.clean_synopsis("A love story. ________ WINNER - Audience Award"), "A love story.")
        self.assertEqual(scraper.clean_synopsis("While our allotment of advance tickets has sold out. Doors open early, 2 tickets per person. 40 stories of adventure."), "40 stories of adventure.")

    def test_a_theater_without_run_times_borrows_only_for_the_same_year(self):
        with TemporaryDirectory() as folder:
            fetcher = scraper.CachedFetcher(cache_dir=Path(folder))
            fetcher._path_for("a").write_text("Runtime: 75 min.", encoding="utf-8")
            event = lambda year, url: {"title": "Dracula", "year": year, "sourceUrl": url}
            events = scraper.add_runtimes([event("1931", "a"), event("1931", "b"), event("1992", "b"), event("—", "b")], fetcher)
        self.assertEqual([item["runtime"] for item in events], [75, 75, 0, 0])

    def test_vidiots_times_belong_to_the_day_in_their_markup(self):
        # The page prints all its dates, then all its times: read as text, every time landed on the last date.
        def item(day, clock, extra="", note=""):
            stamp = int(datetime(2026, 9, day, 3, tzinfo=scraper.LA_TZ).timestamp())
            return f'<li data-date="{stamp}"><a href="https://vidiotsfoundation.org/purchase/{day}/" data-showtime_id="{day}" class="showtime {extra}"> {clock} {note}</a></li>'
        shows = item(11, "4:00 pm") + item(12, "7:00 pm", "sold-out", "Limited Walk-Ups*")
        html = f"""<html><a href="/faq/ticketing-admission-policies/">Ticketing + Admission Policies</a>
        <h1>Coming Soon</h1><h2><a href="https://vidiotsfoundation.org/movies/club-kid/">Club Kid</a></h2>
        <ul><li class="show-date" data-date="1"><span>Fri, Sep 11</span></li><li class="show-date" data-date="2"><span>Sat, Sep 12</span></li></ul><ol>{shows}</ol></html>"""
        expected = [("2026-09-11 16:00", "https://vidiotsfoundation.org/purchase/11/", ""), ("2026-09-12 19:00", "https://vidiotsfoundation.org/purchase/12/", "Sold out online, limited walk-ups at the box office")]
        listing = scraper.parse_vidiots_listing(html, now=NOW)
        self.assertEqual([(f"{e['startAt']:%Y-%m-%d %H:%M}", e["ticketUrl"], e["notes"]) for e in listing], expected)
        self.assertEqual({e["title"] for e in listing}, {"Club Kid"})
        detail = scraper.parse_vidiots_movie_detail(html.replace("Coming Soon", "Club Kid"), "https://vidiotsfoundation.org/movies/club-kid/", NOW)
        self.assertEqual([f"{e['startAt']:%Y-%m-%d %H:%M}" for e in detail["showtimes"]], ["2026-09-11 16:00", "2026-09-12 19:00"])

    def test_vidiots_traversal_discovers_upcoming_listing_pages(self):
        self.assertEqual(
            scraper.discover_vidiots_traversal_urls(VIDIOTS_HOME_HTML),
            [
                "https://vidiotsfoundation.org/coming-soon/",
                "https://vidiotsfoundation.org/upcoming-movies/",
            ],
        )

    def test_vidiots_prefers_movie_page_schedule_over_listing_card_schedule(self):
        pages = {
            scraper.VIDIOTS_HOME_URL: VIDIOTS_HOME_HTML,
            scraper.VIDIOTS_URL: VIDIOTS_INDEX_WITH_SHOWTIME_HTML,
            "https://vidiotsfoundation.org/movies/possession/": VIDIOTS_MULTI_SHOWTIME_DETAIL_HTML,
        }
        result = scraper._scrape_vidiots(NOW, FakeFetcher(pages), force=True)
        self.assertEqual(result["source"]["status"], "verified")
        self.assertEqual(result["source"]["sourceMode"], "official")
        self.assertEqual(result["source"]["eventCount"], 2)
        self.assertEqual([event["time"] for event in result["events"]], ["7:30 PM", "9:45 PM"])
        self.assertEqual(
            [event["ticketUrl"] for event in result["events"]],
            [
                "https://tickets.example/possession-730",
                "https://tickets.example/possession-945",
            ],
        )

    def test_vidiots_partner_listing_extracts_event_pages_and_showtimes(self):
        entries = scraper.parse_vidiots_partner_listing(VIDIOTS_PARTNER_HTML, now=NOW)
        self.assertEqual([entry["title"] for entry in entries], ["The Traveler", "Splash"])
        self.assertEqual(entries[0]["startAt"].strftime("%Y-%m-%d %H:%M"), "2026-09-12 16:30")
        self.assertEqual(entries[1]["pageUrl"], "https://la.teentix.org/calendar/event/splash/")

    def test_vidiots_uses_teentix_partner_listing_when_official_site_is_unavailable(self):
        pages = {scraper.VIDIOTS_PARTNER_URL: VIDIOTS_PARTNER_HTML}
        result = scraper._scrape_vidiots(NOW, FakeFetcher(pages), force=True)
        self.assertEqual(result["source"]["status"], "verified")
        self.assertEqual(result["source"]["sourceMode"], "partner-fallback")
        self.assertEqual(result["source"]["eventCount"], 2)
        self.assertTrue(result["source"]["warnings"])
        self.assertEqual(result["events"][0]["sourceLabel"], "Partner listing · TeenTix LA / Vidiots")
        self.assertEqual(result["events"][0]["sourcePageUrl"], scraper.VIDIOTS_PARTNER_URL)
        self.assertTrue(result["events"][0]["sourceUrl"].startswith("https://la.teentix.org/calendar/event/"))

    def test_vidiots_index_can_verify_without_movie_page_enrichment(self):
        pages = {scraper.VIDIOTS_URL: VIDIOTS_INDEX_WITH_SHOWTIME_HTML}
        result = scraper._scrape_vidiots(NOW, FakeFetcher(pages), force=True)
        self.assertEqual(result["source"]["status"], "verified")
        self.assertEqual(result["source"]["eventCount"], 1)
        self.assertTrue(result["source"]["warnings"])
        self.assertEqual(result["events"][0]["title"], "Possession")

    def test_vidiots_adapter_verifies_official_movie_pages(self):
        pages = {
            scraper.VIDIOTS_URL: VIDIOTS_INDEX_HTML,
            "https://vidiotsfoundation.org/movies/possession/": VIDIOTS_DETAIL_HTML,
        }
        result = scraper._scrape_vidiots(NOW, FakeFetcher(pages), force=True)
        self.assertEqual(result["source"]["status"], "verified")
        self.assertEqual(result["source"]["eventCount"], 1)
        self.assertEqual(result["events"][0]["sourceName"], "Vidiots")

    def test_new_beverly_veezi_feed_stays_verified_when_enrichment_is_unavailable(self):
        result = scraper._scrape_new_beverly(
            NOW,
            FakeFetcher({scraper.NEW_BEV_SESSIONS_URL: VEEZI_SESSIONS_HTML}),
            force=True,
        )
        self.assertEqual(result["source"]["status"], "verified")
        self.assertEqual(result["source"]["eventCount"], 4)
        self.assertFalse(result["source"]["errors"])
        self.assertTrue(result["source"]["warnings"])
        self.assertEqual(result["events"][0]["sourceUrl"], scraper.NEW_BEV_SESSIONS_URL)

    def test_new_beverly_uses_official_schedule_when_veezi_is_unavailable(self):
        result = scraper._scrape_new_beverly(
            NOW,
            FakeFetcher({scraper.NEW_BEV_SCHEDULE_URL: SCHEDULE_HTML}),
            force=True,
        )
        self.assertEqual(result["source"]["status"], "verified")
        self.assertEqual(result["source"]["sourceMode"], "official-schedule-fallback")
        self.assertEqual(result["source"]["eventCount"], 3)
        self.assertTrue(result["source"]["warnings"])
        self.assertEqual(result["events"][0]["sourcePageUrl"], scraper.NEW_BEV_SCHEDULE_URL)

    def test_scrape_combines_official_sources_and_deduplicates(self):
        pages = {
            scraper.AC_NOW_SHOWING_URL: '<a href="/now-showing/crash-09-11-2026/">Crash</a>',
            scraper.NEW_BEV_SESSIONS_URL: VEEZI_SESSIONS_HTML,
            scraper.VISTA_SESSIONS_URL: VEEZI_SESSIONS_HTML,
            "https://www.americancinematheque.com/now-showing/crash-09-11-2026/": AC_HTML,
            "https://thenewbev.com/program/september-8-rocky-bound-for-glory/": DETAIL_HTML,
            "https://thenewbev.com/program/september-11-magnolia-friday-matinee/": DETAIL_HTML,
            "https://www.vistatheaterhollywood.com/movies/onslaught/": VISTA_HTML,
            scraper.VIDIOTS_URL: VIDIOTS_INDEX_HTML,
            "https://vidiotsfoundation.org/movies/possession/": VIDIOTS_DETAIL_HTML,
        }
        # Old Town's feed is a POST, not a FakeFetcher page; keep this test offline.
        with patch.object(scraper, "old_town_graphql", side_effect=OSError("offline in tests")):
            result = scraper.scrape_los_angeles(NOW, FakeFetcher(pages), force=True)
        self.assertEqual(len(result["screenings"]), 10)
        self.assertEqual({event["sourceName"] for event in result["screenings"]}, {"American Cinematheque", "New Beverly Cinema", "Vista Theater Hollywood", "Vidiots"})
        self.assertTrue(all(event["city"] == "los-angeles" for event in result["screenings"]))


if __name__ == "__main__":
    unittest.main()

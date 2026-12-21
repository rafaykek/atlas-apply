"""Geography: location strings → structured locations + ISO-3166 alpha-2 countries, remote type, remote scope,
timezone requirements and the Pakistan-eligibility assessment.

Pakistan is UTC+5 (no DST) in South Asia. Eligibility answers "can a candidate living in Pakistan be hired for
this role as described?" and is always backed by verbatim evidence quotes.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any

from app.intel.text import (
    clause_end,
    clause_start,
    dedupe_evidence,
    evidence,
    fold,
    negated_before,
    snippet,
)
from app.intel.text import field as get_field
from app.models.enums import Eligibility, RelocationStatus, RemoteType, SponsorshipStatus

PAKISTAN = "PK"
PK_UTC_OFFSET = 5.0

# --------------------------------------------------------------------------------------------------
# Reference data
# --------------------------------------------------------------------------------------------------

COUNTRIES: dict[str, tuple[str, tuple[str, ...]]] = {
    "AF": ("Afghanistan", ()), "AL": ("Albania", ()), "DZ": ("Algeria", ()), "AD": ("Andorra", ()),
    "AO": ("Angola", ()), "AR": ("Argentina", ()), "AM": ("Armenia", ()), "AU": ("Australia", ()),
    "AT": ("Austria", ("Österreich",)), "AZ": ("Azerbaijan", ()), "BS": ("Bahamas", ()), "BH": ("Bahrain", ()),
    "BD": ("Bangladesh", ()), "BB": ("Barbados", ()), "BY": ("Belarus", ()),
    "BE": ("Belgium", ("Belgique", "België")), "BZ": ("Belize", ()), "BJ": ("Benin", ()), "BT": ("Bhutan", ()),
    "BO": ("Bolivia", ()), "BA": ("Bosnia and Herzegovina", ("Bosnia", "Bosnia & Herzegovina")),
    "BW": ("Botswana", ()), "BR": ("Brazil", ("Brasil",)), "BN": ("Brunei", ()), "BG": ("Bulgaria", ()),
    "BF": ("Burkina Faso", ()), "BI": ("Burundi", ()), "CV": ("Cape Verde", ("Cabo Verde",)),
    "KH": ("Cambodia", ()), "CM": ("Cameroon", ()), "CA": ("Canada", ()),
    "CF": ("Central African Republic", ()), "TD": ("Chad", ()), "CL": ("Chile", ()),
    "CN": ("China", ("Mainland China", "PRC")), "CO": ("Colombia", ()), "KM": ("Comoros", ()),
    "CG": ("Republic of the Congo", ("Congo",)),
    "CD": ("DR Congo", ("Democratic Republic of the Congo", "DRC")), "CR": ("Costa Rica", ()),
    "CI": ("Côte d'Ivoire", ("Ivory Coast", "Cote d'Ivoire")), "HR": ("Croatia", ()), "CU": ("Cuba", ()),
    "CY": ("Cyprus", ()), "CZ": ("Czechia", ("Czech Republic",)), "DK": ("Denmark", ("Danmark",)),
    "DJ": ("Djibouti", ()), "DM": ("Dominica", ()), "DO": ("Dominican Republic", ()), "EC": ("Ecuador", ()),
    "EG": ("Egypt", ()), "SV": ("El Salvador", ()), "GQ": ("Equatorial Guinea", ()), "ER": ("Eritrea", ()),
    "EE": ("Estonia", ()), "SZ": ("Eswatini", ("Swaziland",)), "ET": ("Ethiopia", ()), "FJ": ("Fiji", ()),
    "FI": ("Finland", ("Suomi",)), "FR": ("France", ()), "GA": ("Gabon", ()), "GM": ("Gambia", ()),
    "GE": ("Georgia (country)", ("Sakartvelo",)), "DE": ("Germany", ("Deutschland",)), "GH": ("Ghana", ()),
    "GR": ("Greece", ()), "GD": ("Grenada", ()), "GT": ("Guatemala", ()), "GN": ("Guinea", ()),
    "GW": ("Guinea-Bissau", ()), "GY": ("Guyana", ()), "HT": ("Haiti", ()), "HN": ("Honduras", ()),
    "HU": ("Hungary", ()), "IS": ("Iceland", ()), "IN": ("India", ()), "ID": ("Indonesia", ()),
    "IR": ("Iran", ()), "IQ": ("Iraq", ()), "IE": ("Ireland", ("Republic of Ireland", "Éire")),
    "IL": ("Israel", ()), "IT": ("Italy", ("Italia",)), "JM": ("Jamaica", ()), "JP": ("Japan", ()),
    "JO": ("Jordan", ()), "KZ": ("Kazakhstan", ()), "KE": ("Kenya", ()), "KW": ("Kuwait", ()),
    "KG": ("Kyrgyzstan", ()), "LA": ("Laos", ()), "LV": ("Latvia", ()), "LB": ("Lebanon", ()),
    "LS": ("Lesotho", ()), "LR": ("Liberia", ()), "LY": ("Libya", ()), "LI": ("Liechtenstein", ()),
    "LT": ("Lithuania", ()), "LU": ("Luxembourg", ()), "MG": ("Madagascar", ()), "MW": ("Malawi", ()),
    "MY": ("Malaysia", ()), "MV": ("Maldives", ()), "ML": ("Mali", ()), "MT": ("Malta", ()),
    "MR": ("Mauritania", ()), "MU": ("Mauritius", ()), "MX": ("Mexico", ("México",)),
    "MD": ("Moldova", ()), "MC": ("Monaco", ()), "MN": ("Mongolia", ()), "ME": ("Montenegro", ()),
    "MA": ("Morocco", ()), "MZ": ("Mozambique", ()), "MM": ("Myanmar", ("Burma",)), "NA": ("Namibia", ()),
    "NP": ("Nepal", ()), "NL": ("Netherlands", ("The Netherlands", "Holland", "Nederland")),
    "NZ": ("New Zealand", ("Aotearoa",)), "NI": ("Nicaragua", ()), "NE": ("Niger", ()), "NG": ("Nigeria", ()),
    "KP": ("North Korea", ()), "MK": ("North Macedonia", ("Macedonia",)), "NO": ("Norway", ("Norge",)),
    "OM": ("Oman", ()), "PK": ("Pakistan", ()), "PS": ("Palestine", ()), "PA": ("Panama", ()),
    "PG": ("Papua New Guinea", ()), "PY": ("Paraguay", ()), "PE": ("Peru", ()), "PH": ("Philippines", ()),
    "PL": ("Poland", ("Polska",)), "PT": ("Portugal", ()), "QA": ("Qatar", ()), "RO": ("Romania", ()),
    "RU": ("Russia", ("Russian Federation",)), "RW": ("Rwanda", ()), "SA": ("Saudi Arabia", ("KSA",)),
    "SN": ("Senegal", ()), "RS": ("Serbia", ()), "SC": ("Seychelles", ()), "SL": ("Sierra Leone", ()),
    "SG": ("Singapore", ()), "SK": ("Slovakia", ()), "SI": ("Slovenia", ()), "SO": ("Somalia", ()),
    "ZA": ("South Africa", ()), "KR": ("South Korea", ("Korea", "Republic of Korea")),
    "SS": ("South Sudan", ()), "ES": ("Spain", ("España",)), "LK": ("Sri Lanka", ()), "SD": ("Sudan", ()),
    "SR": ("Suriname", ()), "SE": ("Sweden", ("Sverige",)),
    "CH": ("Switzerland", ("Schweiz", "Suisse", "Svizzera")), "SY": ("Syria", ()), "TW": ("Taiwan", ()),
    "TJ": ("Tajikistan", ()), "TZ": ("Tanzania", ()), "TH": ("Thailand", ()), "TG": ("Togo", ()),
    "TT": ("Trinidad and Tobago", ()), "TN": ("Tunisia", ()), "TR": ("Turkey", ("Türkiye", "Turkiye")),
    "TM": ("Turkmenistan", ()), "UG": ("Uganda", ()), "UA": ("Ukraine", ()),
    "AE": ("United Arab Emirates", ("UAE", "U.A.E.", "Emirates")),
    "GB": ("United Kingdom", ("UK", "U.K.", "Great Britain", "Britain", "England", "Scotland", "Wales",
                              "Northern Ireland")),
    "US": ("United States", ("USA", "U.S.", "U.S.A.", "United States of America", "America")),
    "UY": ("Uruguay", ()), "UZ": ("Uzbekistan", ()), "VE": ("Venezuela", ()),
    "VN": ("Vietnam", ("Viet Nam",)), "YE": ("Yemen", ()), "ZM": ("Zambia", ()), "ZW": ("Zimbabwe", ()),
    "HK": ("Hong Kong", ()), "MO": ("Macau", ("Macao",)), "PR": ("Puerto Rico", ()), "GI": ("Gibraltar", ()),
    "IM": ("Isle of Man", ()), "XK": ("Kosovo", ()), "CW": ("Curaçao", ("Curacao",)), "BM": ("Bermuda", ()),
    "KY": ("Cayman Islands", ()),
}
COUNTRY_NAMES = {code: name.replace(" (country)", "") for code, (name, _) in COUNTRIES.items()}

ISO3 = {
    "USA": "US", "GBR": "GB", "DEU": "DE", "NLD": "NL", "CAN": "CA", "FRA": "FR", "ESP": "ES", "ITA": "IT",
    "PRT": "PT", "POL": "PL", "IRL": "IE", "CHE": "CH", "AUT": "AT", "BEL": "BE", "SWE": "SE", "NOR": "NO",
    "DNK": "DK", "FIN": "FI", "IND": "IN", "PAK": "PK", "ARE": "AE", "SGP": "SG", "AUS": "AU", "NZL": "NZ",
    "BRA": "BR", "MEX": "MX", "ARG": "AR", "JPN": "JP", "CHN": "CN", "KOR": "KR", "ISR": "IL", "TUR": "TR",
    "UKR": "UA", "ROU": "RO", "BGR": "BG", "HRV": "HR", "SRB": "RS", "CZE": "CZ", "SVK": "SK", "HUN": "HU",
    "GRC": "GR", "EST": "EE", "LVA": "LV", "LTU": "LT", "LUX": "LU", "ZAF": "ZA", "NGA": "NG", "KEN": "KE",
    "EGY": "EG", "SAU": "SA", "QAT": "QA", "PHL": "PH", "IDN": "ID", "MYS": "MY", "THA": "TH", "VNM": "VN",
    "COL": "CO", "CHL": "CL", "PER": "PE", "URY": "UY", "BGD": "BD", "LKA": "LK",
}

US_STATES = {
    "AL": "Alabama", "AK": "Alaska", "AZ": "Arizona", "AR": "Arkansas", "CA": "California", "CO": "Colorado",
    "CT": "Connecticut", "DE": "Delaware", "FL": "Florida", "GA": "Georgia", "HI": "Hawaii", "ID": "Idaho",
    "IL": "Illinois", "IN": "Indiana", "IA": "Iowa", "KS": "Kansas", "KY": "Kentucky", "LA": "Louisiana",
    "ME": "Maine", "MD": "Maryland", "MA": "Massachusetts", "MI": "Michigan", "MN": "Minnesota",
    "MS": "Mississippi", "MO": "Missouri", "MT": "Montana", "NE": "Nebraska", "NV": "Nevada",
    "NH": "New Hampshire", "NJ": "New Jersey", "NM": "New Mexico", "NY": "New York", "NC": "North Carolina",
    "ND": "North Dakota", "OH": "Ohio", "OK": "Oklahoma", "OR": "Oregon", "PA": "Pennsylvania",
    "RI": "Rhode Island", "SC": "South Carolina", "SD": "South Dakota", "TN": "Tennessee", "TX": "Texas",
    "UT": "Utah", "VT": "Vermont", "VA": "Virginia", "WA": "Washington", "WV": "West Virginia",
    "WI": "Wisconsin", "WY": "Wyoming", "DC": "District of Columbia",
}
CA_PROVINCES = {
    "ON": "Ontario", "QC": "Quebec", "BC": "British Columbia", "AB": "Alberta", "MB": "Manitoba",
    "SK": "Saskatchewan", "NS": "Nova Scotia", "NB": "New Brunswick", "NL": "Newfoundland and Labrador",
    "PE": "Prince Edward Island", "NT": "Northwest Territories", "NU": "Nunavut", "YT": "Yukon",
}
AU_STATES = {
    "NSW": "New South Wales", "VIC": "Victoria", "QLD": "Queensland", "WA": "Western Australia",
    "SA": "South Australia", "TAS": "Tasmania", "ACT": "Australian Capital Territory", "NT": "Northern Territory",
}
# Sub-national regions (full names only) → country
SUBNATIONAL = {
    "Bavaria": "DE", "Bayern": "DE", "Baden-Württemberg": "DE", "North Rhine-Westphalia": "DE", "NRW": "DE",
    "Hesse": "DE", "Hessen": "DE", "Saxony": "DE", "Lower Saxony": "DE", "Brandenburg": "DE",
    "North Holland": "NL", "Noord-Holland": "NL", "South Holland": "NL", "Zuid-Holland": "NL",
    "Catalonia": "ES", "Catalunya": "ES", "Île-de-France": "FR", "Ile-de-France": "FR",
    "Karnataka": "IN", "Maharashtra": "IN", "Telangana": "IN", "Tamil Nadu": "IN", "Haryana": "IN",
    "Uttar Pradesh": "IN", "Kerala": "IN", "Gujarat": "IN", "West Bengal": "IN", "Delhi NCR": "IN",
    "Sindh": "PK", "Khyber Pakhtunkhwa": "PK", "KPK": "PK", "Balochistan": "PK",
    "Islamabad Capital Territory": "PK", "Punjab, Pakistan": "PK", "Greater London": "GB",
    "Silicon Valley": "US", "Bay Area": "US", "SF Bay Area": "US", "San Francisco Bay Area": "US",
    "Greater Toronto Area": "CA", "GTA": "CA", "Tri-State Area": "US",
}

# city → candidate countries (first = default). Ambiguous cities list alternatives resolved by context.
_CITY_DATA = {
    "US": "New York|New York City|NYC|Manhattan|Brooklyn|San Francisco|Palo Alto|Mountain View|Menlo Park|"
          "Sunnyvale|Cupertino|San Jose|Santa Clara|Redwood City|San Mateo|Oakland|Berkeley|Los Angeles|"
          "Santa Monica|Irvine|San Diego|Seattle|Bellevue|Redmond|Kirkland|Portland|Austin|Dallas|Houston|"
          "San Antonio|Denver|Boulder|Chicago|Boston|Somerville|Washington DC|Washington, DC|Washington D.C.|"
          "Arlington|Reston|McLean|Herndon|Atlanta|Miami|Tampa|Orlando|Raleigh|Durham|Charlotte|Nashville|"
          "Phoenix|Scottsdale|Salt Lake City|Lehi|Las Vegas|Minneapolis|Detroit|Ann Arbor|Pittsburgh|"
          "Philadelphia|Baltimore|Columbus|Cleveland|Cincinnati|Indianapolis|St. Louis|Saint Louis|Kansas City|"
          "Madison|Milwaukee|Sacramento|Jersey City|Hoboken|Newark|Stamford|New Haven|Providence|Wilmington|"
          "Princeton|Honolulu|Boise|Omaha|Des Moines|Oklahoma City|Tulsa|Albuquerque|Tucson|Fort Worth|Plano|"
          "Irving|Frisco|Bethesda|Rockville|Huntsville|Louisville|Memphis|Knoxville|Jacksonville|"
          "Fort Lauderdale|Boca Raton|Burlingame|South San Francisco|Foster City|Los Gatos|Fremont|"
          "Pasadena|El Segundo|Culver City|Playa Vista|Cambridge, MA|Richmond",
    "CA": "Toronto|Vancouver|Montreal|Montréal|Ottawa|Calgary|Edmonton|Waterloo|Kitchener|Quebec City|"
          "Québec City|Halifax|Winnipeg|Victoria|Mississauga|Markham|Burnaby|Regina|Saskatoon|Hamilton|"
          "Fredericton|Guelph",
    "GB": "London|Manchester|Edinburgh|Glasgow|Cambridge|Oxford|Bristol|Birmingham|Leeds|Liverpool|Belfast|"
          "Cardiff|Newcastle|Newcastle upon Tyne|Sheffield|Nottingham|Brighton|Reading|Bath|Milton Keynes|"
          "Guildford|Aberdeen|Dundee|York|Leicester|Southampton|Coventry|Exeter|Swansea|Norwich",
    "IE": "Dublin|Cork|Galway|Limerick",
    "DE": "Berlin|Munich|München|Hamburg|Frankfurt|Frankfurt am Main|Cologne|Köln|Stuttgart|Düsseldorf|"
          "Dusseldorf|Leipzig|Dresden|Karlsruhe|Heidelberg|Nuremberg|Nürnberg|Bonn|Hannover|Hanover|Essen|"
          "Dortmund|Bremen|Mannheim|Aachen|Darmstadt|Walldorf|Freiburg|Potsdam|Münster|Mainz|Wiesbaden|"
          "Augsburg|Regensburg|Ingolstadt|Erlangen|Jena|Kiel|Ulm|Wolfsburg|Bielefeld|Tübingen",
    "NL": "Amsterdam|Rotterdam|The Hague|Den Haag|Utrecht|Eindhoven|Delft|Leiden|Groningen|Haarlem|"
          "Hilversum|Amstelveen|Hoofddorp|Nijmegen|Arnhem|Tilburg|Breda|Enschede|Maastricht|Zwolle|Almere|"
          "Den Bosch|'s-Hertogenbosch|Schiphol|Wageningen",
    "FR": "Paris|Lyon|Marseille|Toulouse|Nice|Sophia Antipolis|Bordeaux|Lille|Nantes|Grenoble|Montpellier|"
          "Rennes|Strasbourg",
    "ES": "Madrid|Barcelona|Valencia|Seville|Sevilla|Malaga|Málaga|Bilbao|Palma|Zaragoza|Alicante",
    "PT": "Lisbon|Lisboa|Porto|Braga|Coimbra|Aveiro",
    "IT": "Milan|Milano|Rome|Roma|Turin|Torino|Bologna|Florence|Naples",
    "CH": "Zurich|Zürich|Geneva|Genève|Basel|Lausanne|Bern|Zug|Lugano",
    "AT": "Vienna|Wien|Graz|Linz|Salzburg|Innsbruck",
    "BE": "Brussels|Bruxelles|Antwerp|Ghent|Gent|Leuven|Liège",
    "SE": "Stockholm|Gothenburg|Göteborg|Malmö|Malmo|Uppsala|Lund",
    "DK": "Copenhagen|København|Aarhus|Odense",
    "NO": "Oslo|Bergen|Trondheim|Stavanger",
    "FI": "Helsinki|Espoo|Tampere|Oulu|Turku",
    "IS": "Reykjavik|Reykjavík",
    "EE": "Tallinn|Tartu", "LV": "Riga", "LT": "Vilnius|Kaunas",
    "PL": "Warsaw|Warszawa|Krakow|Kraków|Wroclaw|Wrocław|Gdansk|Gdańsk|Poznan|Poznań|Lodz|Łódź|Katowice",
    "CZ": "Prague|Praha|Brno|Ostrava", "SK": "Bratislava|Košice|Kosice", "HU": "Budapest|Debrecen",
    "RO": "Bucharest|Cluj-Napoca|Cluj|Iasi|Iași|Timisoara|Timișoara|Brasov|Brașov",
    "BG": "Sofia|Plovdiv|Varna", "RS": "Belgrade|Novi Sad", "HR": "Zagreb", "SI": "Ljubljana",
    "UA": "Kyiv|Kiev|Lviv|Kharkiv|Odesa|Odessa|Dnipro", "BY": "Minsk", "MD": "Chisinau|Chișinău",
    "GE": "Tbilisi|Batumi", "AM": "Yerevan", "AZ": "Baku", "BA": "Sarajevo", "MK": "Skopje", "AL": "Tirana",
    "GR": "Athens|Thessaloniki", "CY": "Nicosia|Limassol|Larnaca", "MT": "Valletta|Sliema|St Julian's",
    "TR": "Istanbul|Ankara|Izmir|İzmir",
    "IL": "Tel Aviv|Tel Aviv-Yafo|Jerusalem|Haifa|Herzliya|Ramat Gan|Petah Tikva",
    "AE": "Dubai|Abu Dhabi|Sharjah", "SA": "Riyadh|Jeddah|Dammam|NEOM|Khobar", "QA": "Doha",
    "BH": "Manama", "KW": "Kuwait City", "OM": "Muscat", "JO": "Amman", "LB": "Beirut",
    "EG": "Cairo|Alexandria|Giza", "NG": "Lagos|Abuja", "KE": "Nairobi",
    "ZA": "Cape Town|Johannesburg|Pretoria|Durban", "GH": "Accra", "RW": "Kigali", "MA": "Casablanca|Rabat",
    "TN": "Tunis", "ET": "Addis Ababa", "UG": "Kampala", "TZ": "Dar es Salaam",
    "PK": "Islamabad|Lahore|Karachi|Rawalpindi|Faisalabad|Peshawar|Multan|Quetta|Sialkot|Gujranwala",
    "IN": "Bangalore|Bengaluru|Mumbai|Delhi|New Delhi|Gurgaon|Gurugram|Noida|Pune|Chennai|Hyderabad|Kolkata|"
          "Ahmedabad|Kochi|Jaipur|Chandigarh|Indore|Coimbatore|Trivandrum|Thiruvananthapuram|Mysore|Mysuru",
    "BD": "Dhaka|Chittagong", "LK": "Colombo", "NP": "Kathmandu",
    "SG": "Singapore", "HK": "Hong Kong", "JP": "Tokyo|Osaka|Kyoto|Fukuoka|Yokohama",
    "KR": "Seoul|Busan|Pangyo", "CN": "Beijing|Shanghai|Shenzhen|Guangzhou|Hangzhou|Chengdu",
    "TW": "Taipei|Hsinchu", "TH": "Bangkok|Chiang Mai", "MY": "Kuala Lumpur|Penang|Cyberjaya",
    "ID": "Jakarta|Bandung|Bali|Surabaya", "PH": "Manila|Makati|Cebu|Taguig|Quezon City",
    "VN": "Ho Chi Minh City|Saigon|Hanoi|Da Nang",
    "AU": "Sydney|Melbourne|Brisbane|Perth|Adelaide|Canberra|Gold Coast|Hobart",
    "NZ": "Auckland|Wellington|Christchurch",
    "MX": "Mexico City|CDMX|Guadalajara|Monterrey",
    "BR": "São Paulo|Sao Paulo|Rio de Janeiro|Belo Horizonte|Curitiba|Porto Alegre|Florianópolis|Florianopolis|"
          "Recife|Campinas",
    "AR": "Buenos Aires|Córdoba|Cordoba|Rosario|Mendoza", "CL": "Santiago", "CO": "Bogotá|Bogota|Medellín|"
          "Medellin|Cali", "PE": "Lima", "UY": "Montevideo", "EC": "Quito", "CR": "San José",
    "RU": "Moscow|Saint Petersburg|St. Petersburg", "KZ": "Almaty|Astana", "UZ": "Tashkent",
    "LU": "Luxembourg City",
}
# alternatives for ambiguous city names (default first)
_CITY_ALTERNATES = {
    "london": ("GB", "CA"), "cambridge": ("GB", "US"), "birmingham": ("GB", "US"), "hyderabad": ("IN", "PK"),
    "vancouver": ("CA", "US"), "richmond": ("US", "CA"), "alexandria": ("EG", "US"), "perth": ("AU", "GB"),
    "newcastle": ("GB", "AU"), "hamilton": ("CA", "NZ"), "valencia": ("ES", "VE"), "cordoba": ("AR", "ES"),
    "santiago": ("CL", "ES"), "portland": ("US",), "victoria": ("CA", "AU"), "san jose": ("US", "CR"),
    "punjab": ("PK", "IN"),
}

REGIONS: dict[str, dict[str, Any]] = {}


def _region(key: str, label: str, countries: str, aliases: tuple[str, ...], pk: Eligibility) -> None:
    REGIONS[key] = {"label": label, "countries": frozenset(countries.split()), "aliases": aliases, "pk": pk}


_EU = "AT BE BG HR CY CZ DK EE FI FR DE GR HU IE IT LV LT LU MT NL PL PT RO SK SI ES SE"
_EUROPE = _EU + " GB CH NO IS LI UA RS BA ME MK AL MD XK BY AD MC GI IM"
_MIDDLE_EAST = "AE SA QA BH KW OM JO LB IL PS IQ IR SY YE EG TR"
_AFRICA = ("DZ AO BJ BW BF BI CV CM CF TD KM CG CD CI DJ EG GQ ER SZ ET GA GM GH GN GW KE LS LR LY MG MW ML MR "
           "MU MA MZ NA NE NG RW SN SC SL SO ZA SS SD TZ TG TN UG ZM ZW")
_SOUTH_ASIA = "PK IN BD LK NP BT MV AF"
_SE_ASIA = "SG MY ID TH VN PH KH LA MM BN"
_EAST_ASIA = "CN JP KR TW HK MO MN KP"
_CENTRAL_ASIA = "KZ UZ KG TJ TM"
_OCEANIA = "AU NZ FJ PG"
_NORTH_AMERICA = "US CA MX"
_LATAM = "MX GT HN SV NI CR PA CU DO HT JM PR CO VE EC PE BO CL AR UY PY BR GY SR TT BS BB"
_region("worldwide", "worldwide", "", ("worldwide", "anywhere", "global", "globally", "world", "earth",
                                       "anywhere in the world", "international"), Eligibility.YES)
_region("eu", "EU", _EU, ("eu", "european union", "e u"), Eligibility.NO)
_region("eea", "EEA", _EU + " IS LI NO", ("eea", "european economic area"), Eligibility.NO)
_region("europe", "Europe", _EUROPE, ("europe", "european", "continental europe", "western europe",
                                      "eu uk", "uk eu", "eu and uk", "uk and eu"), Eligibility.NO)
_region("cee", "Central & Eastern Europe", "PL CZ SK HU RO BG HR SI RS BA ME MK AL EE LV LT UA MD BY",
        ("cee", "eastern europe", "central europe", "central and eastern europe", "central eastern europe"),
        Eligibility.NO)
_region("dach", "DACH", "DE AT CH", ("dach",), Eligibility.NO)
_region("nordics", "Nordics", "SE NO DK FI IS", ("nordics", "nordic", "scandinavia", "nordic countries"),
        Eligibility.NO)
_region("benelux", "Benelux", "BE NL LU", ("benelux",), Eligibility.NO)
_region("baltics", "Baltics", "EE LV LT", ("baltics", "baltic states"), Eligibility.NO)
_region("uki", "UK & Ireland", "GB IE", ("uk and ireland", "uk i", "uki"), Eligibility.NO)
_region("emea", "EMEA", " ".join({*_EUROPE.split(), *_MIDDLE_EAST.split(), *_AFRICA.split()}),
        ("emea", "europe middle east and africa", "europe middle east africa"), Eligibility.LIKELY)
_region("mena", "MENA", " ".join({*_MIDDLE_EAST.split(), "DZ", "MA", "TN", "LY"}),
        ("mena", "middle east and north africa"), Eligibility.UNCLEAR)
_region("menap", "MENAP", " ".join({*_MIDDLE_EAST.split(), "DZ", "MA", "TN", "LY", "AF", "PK"}),
        ("menap", "menapt"), Eligibility.YES)
_region("middle_east", "Middle East", _MIDDLE_EAST, ("middle east",), Eligibility.UNCLEAR)
_region("gcc", "GCC", "AE SA QA BH KW OM", ("gcc", "gulf", "gulf region", "gulf countries"), Eligibility.NO)
_region("africa", "Africa", _AFRICA, ("africa", "sub saharan africa"), Eligibility.NO)
_region("apac", "APAC", " ".join({*_SOUTH_ASIA.split(), *_SE_ASIA.split(), *_EAST_ASIA.split(),
                                   *_OCEANIA.split()}),
        ("apac", "asia pacific", "asia-pacific", "apj", "asia pac"), Eligibility.LIKELY)
_region("asia", "Asia", " ".join({*_SOUTH_ASIA.split(), *_SE_ASIA.split(), *_EAST_ASIA.split(),
                                   *_CENTRAL_ASIA.split()}), ("asia",), Eligibility.YES)
_region("south_asia", "South Asia", _SOUTH_ASIA, ("south asia", "indian subcontinent", "south asian"),
        Eligibility.YES)
_region("se_asia", "Southeast Asia", _SE_ASIA, ("southeast asia", "south east asia", "sea"), Eligibility.NO)
_region("east_asia", "East Asia", _EAST_ASIA, ("east asia",), Eligibility.NO)
_region("oceania", "Oceania", _OCEANIA, ("oceania", "anz", "australia and new zealand"), Eligibility.NO)
_region("americas", "Americas", _NORTH_AMERICA + " " + _LATAM, ("americas", "amer", "the americas"),
        Eligibility.NO)
_region("north_america", "North America", _NORTH_AMERICA,
        ("north america", "noram", "namer", "na", "us and canada", "us canada", "usa canada", "usa and canada",
         "us ca"), Eligibility.NO)
_region("latam", "LATAM", _LATAM, ("latam", "latin america", "south america", "central america", "lat am"),
        Eligibility.NO)

# Region keys whose short alias is only valid in upper case ("NA", "SEA", "EU" in lower case is fine)
_UPPER_ONLY_ALIASES = {"na", "sea", "amer", "anz", "apj", "gcc"}

TZ_OFFSETS = {
    "utc": 0, "gmt": 0, "wet": 0, "bst": 1, "cet": 1, "cest": 2, "eet": 2, "eest": 3, "msk": 3, "gst": 4,
    "pkt": 5, "ist": 5.5, "sgt": 8, "hkt": 8, "awst": 8, "jst": 9, "kst": 9, "aest": 10, "aedt": 11,
    "nzst": 12, "nzdt": 13, "et": -5, "est": -5, "edt": -4, "eastern": -5, "ct": -6, "cst": -6, "cdt": -5,
    "central": -6, "mt": -7, "mst": -7, "mdt": -6, "mountain": -7, "pt": -8, "pst": -8, "pdt": -7,
    "pacific": -8, "akst": -9, "hst": -10, "brt": -3, "art": -3,
}
TZ_REGIONS: dict[str, tuple[float, float]] = {
    "us": (-10, -4), "u.s.": (-10, -4), "american": (-10, -4), "north american": (-8, -3.5),
    "north america": (-8, -3.5), "americas": (-8, -3), "latam": (-6, -3), "latin american": (-6, -3),
    "south american": (-5, -3), "european": (0, 3), "europe": (0, 3), "eu": (0, 3), "uk": (0, 1),
    "emea": (-1, 4), "african": (-1, 4), "middle east": (2, 4), "apac": (5, 12), "asian": (5, 9),
    "asia": (5, 9), "south asian": (5, 6), "south asia": (5, 6), "indian": (5.5, 5.5), "australian": (8, 11),
    "canadian": (-8, -3.5), "cet": (1, 2), "eastern": (-5, -4), "pacific": (-8, -7),
}

# --------------------------------------------------------------------------------------------------
# Name index
# --------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Entity:
    kind: str  # city | country | us_state | ca_province | au_state | subnational | region | code
    key: str
    display: str
    countries: tuple[str, ...] = ()
    code: str | None = None


def norm_key(text: str) -> str:
    t = fold(text).replace("&", " and ")
    t = re.sub(r"['’.]", "", t)
    t = re.sub(r"[^a-z0-9]+", " ", t)
    return t.strip()


@lru_cache(maxsize=1)
def _index() -> dict[str, list[Entity]]:
    idx: dict[str, list[Entity]] = {}

    def add(name: str, ent: Entity) -> None:
        k = norm_key(name)
        if k and ent not in idx.setdefault(k, []):
            idx[k].append(ent)

    for code, (name, aliases) in COUNTRIES.items():
        clean = name.replace(" (country)", "")
        for n in (name, *aliases):
            if n == "Georgia (country)":
                continue
            add(n, Entity("country", norm_key(n), clean, (code,), code))
    for country, names in _CITY_DATA.items():
        for n in names.split("|"):
            k = norm_key(n)
            alts = _CITY_ALTERNATES.get(k, (country,))
            if country not in alts:
                alts = (country, *alts)
            add(n, Entity("city", k, n.split(",")[0].strip(), tuple(alts)))
    for code, name in US_STATES.items():
        add(name, Entity("us_state", norm_key(name), name, ("US",), code))
    for code, name in CA_PROVINCES.items():
        add(name, Entity("ca_province", norm_key(name), name, ("CA",), code))
    for code, name in AU_STATES.items():
        if name != "Victoria":  # Victoria handled as an ambiguous city/state
            add(name, Entity("au_state", norm_key(name), name, ("AU",), code))
    for name, country in SUBNATIONAL.items():
        add(name, Entity("subnational", norm_key(name), name, (country,), None))
    for key, reg in REGIONS.items():
        for alias in reg["aliases"]:
            add(alias, Entity("region", key, reg["label"], (), key))
    return idx


_MAX_NGRAM = 5
_WORD_RE = re.compile(r"[^\W_](?:[\w'’.]*[^\W_])?\.?", re.UNICODE)
_CODE_UPPER_RE = re.compile(r"^[A-Z]{2,3}$")
_CI_CODES = {"uk": "GB", "usa": "US", "uae": "AE", "u s": "US", "u s a": "US", "u k": "GB"}

_MODE_WORDS = {
    "remote", "hybrid", "onsite", "on", "site", "office", "in", "inoffice", "based", "only", "area", "metro",
    "metropolitan", "greater", "region", "hq", "headquarters", "flexible", "or", "and", "fully", "remotely",
    "home", "from", "work", "wfh", "distributed", "anywhere", "the", "of", "multiple", "locations", "location",
    "various", "team", "first", "friendly", "possible", "optional", "with", "travel", "near", "within", "city",
    "campus", "time", "zone", "zones", "timezone", "timezones", "utc", "gmt", "cet", "est", "pst", "to", "per",
    "week", "days", "day", "a", "x", "country", "countries", "us", "europe",
}


def _segments(text: str) -> list[tuple[str, int, bool]]:
    """Split a location string into (segment, chunk_no, chunk_start) preserving chunk boundaries."""
    out: list[tuple[str, int, bool]] = []
    chunks = re.split(r"\s*(?:;|\||\n|•|·|/|\bor\b|\band\b|&|\+)\s*", text, flags=re.IGNORECASE)
    for ci, chunk in enumerate(chunks):
        if not chunk or not chunk.strip():
            continue
        parts = re.split(r"\s*(?:,|\(|\)|\[|\]|:|\s[-–—]\s|\s[-–—]|[-–—]\s)\s*", chunk)
        first = True
        for p in parts:
            if p and p.strip():
                out.append((p.strip(), ci, first))
                first = False
    return out


def _scan(segment: str, *, require_capital: bool = False) -> list[tuple[Entity, str]]:
    """Find known place entities in one segment (longest n-gram first)."""
    words = _WORD_RE.findall(segment)
    idx = _index()
    found: list[tuple[Entity, str]] = []
    i = 0
    while i < len(words):
        matched = False
        for n in range(min(_MAX_NGRAM, len(words) - i), 0, -1):
            phrase_words = words[i : i + n]
            phrase = " ".join(phrase_words)
            key = norm_key(phrase)
            if n == 1 and len(key) <= 3:
                w = phrase_words[0].rstrip(".")
                ent = _code_entity(w)
                if ent is not None:
                    found.append((ent, w))
                    i += 1
                    matched = True
                    break
                if key in idx and len(key) <= 2:
                    continue  # short lower-case words are never places ("in", "or", "us")
            ents = idx.get(key)
            if ents:
                if require_capital and not phrase_words[0][:1].isupper():
                    continue
                for ent in ents:
                    if ent.kind == "region" and key in _UPPER_ONLY_ALIASES and not phrase.isupper():
                        break
                else:
                    found.append((_pick(ents), phrase))
                    i += n
                    matched = True
                    break
        if not matched:
            i += 1
    return found


def _pick(ents: list[Entity]) -> Entity:
    order = {"city": 0, "country": 1, "us_state": 2, "ca_province": 3, "subnational": 4, "au_state": 5, "region": 6}
    if len(ents) == 1:
        return ents[0]
    # "New York" → city; "Georgia" → US state; "Luxembourg" → country; "Washington" → state
    kinds = {e.kind for e in ents}
    if "city" in kinds and "us_state" in kinds:
        return next(e for e in ents if e.kind == "city")
    return sorted(ents, key=lambda e: order.get(e.kind, 9))[0]


def _code_entity(word: str) -> Entity | None:
    k = norm_key(word)
    if k in _CI_CODES:
        code = _CI_CODES[k]
        return Entity("country", k, COUNTRY_NAMES[code], (code,), code)
    up = word.replace(".", "")
    if not _CODE_UPPER_RE.match(up) or not word.replace(".", "").isupper():
        if k in ("eu", "emea", "apac", "latam", "mena", "dach", "cee", "eea"):
            reg = next(e for e in _index()[k] if e.kind == "region")
            return reg
        return None
    if up in ("EU", "EEA", "EMEA", "APAC", "LATAM", "MENA", "DACH", "CEE", "NA", "SEA", "AMER", "ANZ", "GCC",
              "APJ", "UKI"):
        ents = _index().get(up.lower())
        if ents:
            return next((e for e in ents if e.kind == "region"), None)
    if up in ("NYC", "SF"):
        return Entity("city", up.lower(), "New York" if up == "NYC" else "San Francisco", ("US",))
    if up == "DC":
        return Entity("us_state", "dc", "District of Columbia", ("US",), "DC")
    if up in ("UK", "GB"):
        return Entity("country", "gb", "United Kingdom", ("GB",), "GB")
    if up in ("US", "USA"):
        return Entity("country", "us", "United States", ("US",), "US")
    if up == "UAE":
        return Entity("country", "ae", "United Arab Emirates", ("AE",), "AE")
    if up == "KSA":
        return Entity("country", "sa", "Saudi Arabia", ("SA",), "SA")
    if len(up) == 3:
        if up in ISO3:
            code = ISO3[up]
            return Entity("country", up.lower(), COUNTRY_NAMES[code], (code,), code)
        if up in AU_STATES:
            return Entity("au_state", up.lower(), AU_STATES[up], ("AU",), up)
        if up in ("KPK", "NRW", "GTA"):
            ents = _index().get(up.lower())
            return ents[0] if ents else None
        return None
    if up in COUNTRIES or up in US_STATES or up in CA_PROVINCES or up in AU_STATES:
        return Entity("code", up.lower(), up, (), up)
    return None


# --------------------------------------------------------------------------------------------------
# Location parsing
# --------------------------------------------------------------------------------------------------

_REMOTE_LOC_RE = re.compile(
    r"\b(remote|anywhere|wfh|work from home|home[- ]based|distributed|telecommute|virtual|worldwide|"
    r"global(?:ly)?)\b", re.I)
_HYBRID_LOC_RE = re.compile(r"\bhybrid\b", re.I)
_ONSITE_LOC_RE = re.compile(r"\b(on[- ]?site|in[- ]office|office[- ]based|in[- ]person)\b", re.I)


@dataclass
class LocationInfo:
    raw: str = ""
    locations: list[dict[str, Any]] = field(default_factory=list)
    countries: list[str] = field(default_factory=list)
    regions: list[str] = field(default_factory=list)  # REGIONS keys (excluding worldwide)
    worldwide: bool = False
    remote: bool = False
    hybrid: bool = False
    onsite: bool = False
    remote_places: list[str] = field(default_factory=list)  # countries tied to the "remote" marker
    remote_regions: list[str] = field(default_factory=list)
    has_city: bool = False


@dataclass
class _Loc:
    city: str | None = None
    region: str | None = None
    candidates: tuple[str, ...] = ()
    country: str | None = None
    chunk: int = 0

    def resolved(self) -> str | None:
        return self.country or (self.candidates[0] if self.candidates else None)


def _resolve_code(code: str, cur: _Loc | None) -> Entity | None:
    """Interpret an ambiguous upper-case 2-letter code (CA, DE, IN, NL, WA ...) in context."""
    if cur is not None and cur.city and cur.region is None and cur.country is None:
        cands = cur.candidates
        if cands:
            if "US" in cands and code in US_STATES:
                return Entity("us_state", code.lower(), US_STATES[code], ("US",), code)
            if "CA" in cands and code in CA_PROVINCES:
                return Entity("ca_province", code.lower(), CA_PROVINCES[code], ("CA",), code)
            if "AU" in cands and code in AU_STATES:
                return Entity("au_state", code.lower(), AU_STATES[code], ("AU",), code)
            if code in COUNTRIES:
                return Entity("country", code.lower(), COUNTRY_NAMES[code], (code,), code)
        else:  # unknown city: "Walldorf, DE" → Germany; "Springfield, IL" → US state
            if code in ("DE", "NL") and code in COUNTRIES:
                return Entity("country", code.lower(), COUNTRY_NAMES[code], (code,), code)
            if code in US_STATES:
                return Entity("us_state", code.lower(), US_STATES[code], ("US",), code)
            if code in CA_PROVINCES:
                return Entity("ca_province", code.lower(), CA_PROVINCES[code], ("CA",), code)
            if code in COUNTRIES:
                return Entity("country", code.lower(), COUNTRY_NAMES[code], (code,), code)
    if code in COUNTRIES:
        return Entity("country", code.lower(), COUNTRY_NAMES[code], (code,), code)
    if code in US_STATES:
        return Entity("us_state", code.lower(), US_STATES[code], ("US",), code)
    if code in CA_PROVINCES:
        return Entity("ca_province", code.lower(), CA_PROVINCES[code], ("CA",), code)
    return None


def _unknown_city(segment: str) -> str | None:
    words = _WORD_RE.findall(segment)
    if not words or len(words) > 3:
        return None
    if any(norm_key(w) in _MODE_WORDS for w in words):
        return None
    if not all(w[:1].isupper() for w in words) or any(any(c.isdigit() for c in w) for w in words):
        return None
    return " ".join(words)


@lru_cache(maxsize=4096)
def _parse_location_cached(raw: str) -> LocationInfo:
    info = LocationInfo(raw=raw)
    if not raw or not raw.strip():
        return info
    info.remote = bool(_REMOTE_LOC_RE.search(raw))
    info.hybrid = bool(_HYBRID_LOC_RE.search(raw))
    info.onsite = bool(_ONSITE_LOC_RE.search(raw))
    locs: list[_Loc] = []
    cur: _Loc | None = None
    chunk_places: dict[int, list[str]] = {}
    chunk_regions: dict[int, list[str]] = {}
    chunk_remote: dict[int, bool] = {}
    chunks = re.split(r"\s*(?:;|\||\n|•|·|/|\bor\b|\band\b|&|\+)\s*", raw, flags=re.IGNORECASE)
    for ci, chunk in enumerate(chunks):
        if chunk and _REMOTE_LOC_RE.search(chunk):
            chunk_remote[ci] = True
    for segment, ci, _chunk_start in _segments(raw):
        ents = _scan(segment)
        if not ents:
            unknown = _unknown_city(segment)
            if unknown:
                cur = _Loc(city=unknown, chunk=ci)
                locs.append(cur)
            continue
        for ent, text in ents:
            if ent.kind == "code":
                resolved = _resolve_code(ent.code or "", cur if cur and cur.chunk == ci else None)
                if resolved is None:
                    continue
                ent = resolved
            if ent.kind == "region":
                if ent.code == "worldwide":
                    info.worldwide = True
                else:
                    info.regions.append(ent.code or ent.key)
                    chunk_regions.setdefault(ci, []).append(ent.code or ent.key)
                continue
            if ent.kind == "city":
                if cur and cur.city is None and cur.chunk == ci and cur.resolved() in ent.countries:
                    cur.city = text  # "Germany, Berlin"
                    continue
                cur = _Loc(city=text, candidates=ent.countries, chunk=ci)
                locs.append(cur)
            elif ent.kind in ("us_state", "ca_province", "au_state", "subnational"):
                country = ent.countries[0]
                if cur and cur.chunk == ci and ent.code == "DC" and cur.region == "Washington" and not cur.city:
                    cur.city, cur.region = "Washington", ent.display  # "Washington, D.C."
                    continue
                if cur and cur.chunk == ci and cur.region is None and cur.country in (None, country) and (
                    not cur.candidates or country in cur.candidates
                ) and cur.city:
                    cur.region = ent.display
                    cur.country = country
                else:
                    cur = _Loc(region=ent.display, country=country, candidates=(country,), chunk=ci)
                    locs.append(cur)
            elif ent.kind == "country":
                code = ent.code or ent.countries[0]
                if cur and cur.country == code:
                    pass
                elif cur and cur.country is None and (code in cur.candidates or not cur.candidates) and (
                    cur.city or cur.region
                ):
                    cur.country = code
                elif any(loc.resolved() == code for loc in locs) and (cur is None or cur.chunk != ci):
                    pass  # "Berlin; Germany" — already covered
                else:
                    cur = _Loc(country=code, candidates=(code,), chunk=ci)
                    locs.append(cur)
            if cur is not None:
                chunk_places.setdefault(ci, [])
    # finalise
    seen_codes: list[str] = []
    out: list[dict[str, Any]] = []
    for loc in locs:
        code = loc.resolved()
        if code and code not in seen_codes:
            seen_codes.append(code)
        if loc.city:
            info.has_city = True
        if loc.city is None and loc.region is None and code and any(
            o.get("country_code") == code for o in out
        ):
            continue
        out.append({
            "city": loc.city,
            "region": loc.region,
            "country": COUNTRY_NAMES.get(code) if code else None,
            "country_code": code,
        })
        if code:
            chunk_places.setdefault(loc.chunk, []).append(code)
    info.locations = out
    info.countries = seen_codes
    info.regions = list(dict.fromkeys(info.regions))
    if info.remote:
        if not info.has_city:
            info.remote_places = list(seen_codes)
            info.remote_regions = list(info.regions)
        else:
            for ci in chunk_remote:
                for code in chunk_places.get(ci, []):
                    if code not in info.remote_places:
                        info.remote_places.append(code)
                for reg in chunk_regions.get(ci, []):
                    if reg not in info.remote_regions:
                        info.remote_regions.append(reg)
    return info


def parse_location(raw: str | None) -> LocationInfo:
    info = _parse_location_cached((raw or "").strip()[:500])
    # return a copy so callers can't mutate the cache
    return LocationInfo(**{k: (list(v) if isinstance(v, list) else v) for k, v in info.__dict__.items()})


def parse_locations(raw: str | None) -> list[dict[str, Any]]:
    """``"London, UK; Dublin, IE"`` → ``[{city: London, country_code: GB, ...}, {city: Dublin, ...}]``."""
    return parse_location(raw).locations


def countries_in(raw: str | None) -> list[str]:
    return parse_location(raw).countries


def places_in_text(fragment: str) -> tuple[list[str], list[str], bool]:
    """Countries, regions and a worldwide flag mentioned in a short description fragment."""
    countries: list[str] = []
    regions: list[str] = []
    worldwide = bool(re.search(r"\b(anywhere|any country|any location|the world|worldwide|globally|"
                               r"all countries|any time ?zone)\b", fragment, re.I))
    for ent, _text in _scan(fragment, require_capital=True):
        if ent.kind == "code":
            ent = _resolve_code(ent.code or "", None) or ent
        if ent.kind == "region":
            if ent.code == "worldwide":
                worldwide = True
            elif ent.code not in regions:
                regions.append(ent.code or ent.key)
        elif ent.countries:
            c = ent.countries[0]
            if c not in countries:
                countries.append(c)
    return countries, regions, worldwide


# --------------------------------------------------------------------------------------------------
# Remote type
# --------------------------------------------------------------------------------------------------

REMOTE_ONLY_SOURCES = {"remoteok", "remotive", "weworkremotely", "himalayas", "jobicy", "workingnomads",
                       "remoteco", "justremote", "nodesk", "remote.co", "wwr"}
_HINT_KEYS = {"workplacetype", "workplace_type", "workplace", "isremote", "is_remote", "remote", "telecommuting",
              "hybrid", "on_site", "onsite", "remote_type", "locationtype", "location_type", "joblocationtype",
              "worktype", "work_type", "remoteok"}


def remote_hints_from_raw(raw: Any, source: str | None = None) -> dict[str, Any]:
    """Pull workplace-type hints out of a source payload (Lever/Ashby/Workable/SmartRecruiters/...)."""
    hints: dict[str, Any] = {}
    if source and source.lower() in REMOTE_ONLY_SOURCES:
        hints["remote_only_source"] = True

    def visit(obj: Any, depth: int) -> None:
        if depth > 2 or not isinstance(obj, dict):
            return
        for k, v in obj.items():
            lk = str(k).lower()
            if lk in _HINT_KEYS:
                if isinstance(v, bool):
                    if v and lk in ("isremote", "is_remote", "remote", "telecommuting", "remoteok"):
                        hints.setdefault("workplace_type", "remote")
                    elif v and lk == "hybrid":
                        hints["workplace_type"] = "hybrid"
                    elif v and lk in ("on_site", "onsite"):
                        hints.setdefault("workplace_type", "onsite")
                elif isinstance(v, str):
                    val = v.lower().replace("-", "").replace("_", "").replace(" ", "")
                    if val in ("remote", "fullyremote", "remoteonly", "telecommute"):
                        hints["workplace_type"] = "remote"
                    elif val in ("hybrid", "flexible"):
                        hints["workplace_type"] = "hybrid"
                    elif val in ("onsite", "office", "inoffice", "inperson"):
                        hints["workplace_type"] = "onsite"
            elif isinstance(v, dict):
                visit(v, depth + 1)

    visit(raw, 0)
    return hints


_DESC_REMOTE = [
    (re.compile(r"\b(?:fully|100\s?%|completely|entirely|permanently)[- ]remote\b", re.I), 2),
    (re.compile(r"\b(?:this|the)\s+(?:role|position|job|opportunity)\s+is\s+(?:a\s+)?(?:fully\s+)?remote\b", re.I), 3),
    (re.compile(r"\bremote[- ](?:role|position|job|opportunity)\b", re.I), 2),
    (re.compile(r"\bwork(?:ing)?\s+(?:fully\s+)?remotely\b", re.I), 1),
    (re.compile(r"\bwork\s+from\s+anywhere\b", re.I), 2),
    (re.compile(r"\bremote[- ]first\b", re.I), 1),
    (re.compile(r"\bwork\s+from\s+home\b", re.I), 1),
    (re.compile(r"\b(?:location|workplace|work\s+model|work\s+type)\s*:\s*remote\b", re.I), 3),
]
_DESC_HYBRID = [
    (re.compile(r"\bhybrid\b", re.I), 2),
    (re.compile(r"\b(?:\d|one|two|three|four)\s+(?:days?|x)\s+(?:a|per|each)\s+week\s+(?:in|at|from)\s+(?:the|our)\s+"
                r"(?:office|hq|studio)\b", re.I), 2),
    (re.compile(r"\b(?:\d|one|two|three|four)\s+days?\s+(?:a\s+|per\s+)?week\s+in[- ]office\b", re.I), 2),
    (re.compile(r"\bpartly\s+remote\b", re.I), 2),
]
_DESC_ONSITE = [
    (re.compile(r"\b(?:this|the)\s+(?:role|position|job)\s+is\s+(?:fully\s+|100%\s+)?(?:on[- ]?site|in[- ]office|"
                r"office[- ]based|in[- ]person)\b", re.I), 3),
    (re.compile(r"\b(?:fully|100%)\s+(?:on[- ]?site|in[- ]office|office[- ]based)\b", re.I), 3),
    (re.compile(r"\b(?:on[- ]?site|in[- ]office|office[- ]based|in[- ]person)\s+(?:role|position|job|work)\b", re.I), 2),
    (re.compile(r"\b(?:not|no)\s+(?:a\s+)?remote(?:\s+(?:role|position|work|option))?\b", re.I), 3),
    (re.compile(r"\bremote\s+(?:work\s+)?is\s+not\s+(?:possible|available|an\s+option|offered)\b", re.I), 3),
    (re.compile(r"\b(?:five|5)\s+days\s+(?:a|per)\s+week\s+(?:in|at)\s+(?:the|our)\s+office\b", re.I), 3),
    (re.compile(r"\b(?:location|workplace|work\s+model)\s*:\s*(?:on[- ]?site|office)\b", re.I), 3),
]


def detect_remote_type(
    location_raw: str | None,
    description: str | None = None,
    hints: dict[str, Any] | None = None,
    title: str | None = None,
) -> tuple[RemoteType, list[dict[str, Any]]]:
    """Onsite / hybrid / remote from structured hints, the location string, the title and the description."""
    scores = {RemoteType.REMOTE: 0.0, RemoteType.HYBRID: 0.0, RemoteType.ONSITE: 0.0}
    ev: dict[RemoteType, list[dict[str, Any]]] = {k: [] for k in scores}
    hints = hints or {}
    wt = hints.get("workplace_type")
    if wt in ("remote", "hybrid", "onsite"):
        rt = RemoteType(wt)
        scores[rt] += 4
        ev[rt].append(evidence(f"workplace type: {wt}", "ats_field"))
    if hints.get("remote_only_source"):
        scores[RemoteType.REMOTE] += 3
        ev[RemoteType.REMOTE].append(evidence("listed on a remote-only job board", "source"))
    for text, source in ((location_raw or "", "location"), (title or "", "title")):
        if not text:
            continue
        for rt, rx in ((RemoteType.REMOTE, _REMOTE_LOC_RE), (RemoteType.HYBRID, _HYBRID_LOC_RE),
                       (RemoteType.ONSITE, _ONSITE_LOC_RE)):
            m = rx.search(text)
            if m:
                if rt == RemoteType.REMOTE and re.search(r"\b(?:not|no|non)[- ]remote\b", text, re.I):
                    scores[RemoteType.ONSITE] += 3
                    continue
                scores[rt] += 3.5 if source == "location" else 3
                ev[rt].append(evidence(text if source == "location" else snippet(text, m.start(), m.end()), source))
    desc = description or ""
    for rt, patterns in ((RemoteType.REMOTE, _DESC_REMOTE), (RemoteType.HYBRID, _DESC_HYBRID),
                         (RemoteType.ONSITE, _DESC_ONSITE)):
        for rx, weight in patterns:
            for m in rx.finditer(desc):
                if rt != RemoteType.ONSITE and negated_before(desc, m.start(), 25):
                    scores[RemoteType.ONSITE] += weight
                    ev[RemoteType.ONSITE].append(evidence(snippet(desc, m.start(), m.end()), "description"))
                    continue
                # "hybrid" inside "hybrid cloud" / "hybrid search" is not a work model
                if rt == RemoteType.HYBRID and re.match(r"hybrid\s+(?:cloud|search|retrieval|model|approach|"
                                                        r"architecture|app)", desc[m.start():m.end() + 14], re.I):
                    continue
                scores[rt] += weight
                ev[rt].append(evidence(snippet(desc, m.start(), m.end()), "description"))
                break
    best = max(scores, key=lambda k: scores[k])
    if scores[best] <= 0:
        return RemoteType.UNKNOWN, []
    # a remote location label with a hybrid/onsite description keeps "remote" unless the description is explicit
    if best == RemoteType.REMOTE and scores[RemoteType.HYBRID] >= scores[RemoteType.REMOTE] > 0:
        best = RemoteType.HYBRID
    return best, dedupe_evidence(ev[best], 3)


# --------------------------------------------------------------------------------------------------
# Timezones
# --------------------------------------------------------------------------------------------------


@dataclass
class TimezoneReq:
    label: str
    kind: str  # window | overlap | hours
    min_offset: float | None
    max_offset: float | None
    quote: str

    def distance_from(self, offset: float) -> float | None:
        if self.min_offset is None or self.max_offset is None:
            return None
        if self.min_offset <= offset <= self.max_offset:
            return 0.0
        return min(abs(offset - self.min_offset), abs(offset - self.max_offset))


_TZ_NAMES = "|".join(sorted((re.escape(k) for k in TZ_OFFSETS), key=len, reverse=True))
_OFF = r"[+\-−–]\s?\d{1,2}(?::?[0-5]\d)?"
_TZ_PLUSMINUS_RE = re.compile(
    rf"\b(?P<zone>{_TZ_NAMES})\s*(?:time\s*zone|time)?\s*(?:\+\s*/\s*-|\+-|±|plus\s*(?:or|/)\s*minus)\s*"
    rf"(?P<n>\d{{1,2}})\s*(?:hours?|hrs?|h)?\b", re.I)
_TZ_WITHIN_RE = re.compile(
    rf"\bwithin\s+(?P<n>\d{{1,2}}|one|two|three|four|five)\s+hours?\s+of\s+(?P<zone>{_TZ_NAMES})\b", re.I)
_TZ_RANGE_RE = re.compile(
    rf"\b(?:UTC|GMT)\s*(?P<a>{_OFF})\s*(?:to|through|until|and|-|–|—)\s*(?:UTC|GMT)?\s*(?P<b>{_OFF})", re.I)
_TZ_SINGLE_RE = re.compile(rf"\b(?:UTC|GMT)\s*(?P<a>{_OFF}|±\s?\d{{1,2}})(?!\s*(?:to|-|–)\s*(?:UTC|GMT|[+\-]))",
                           re.I)
_TZ_OVERLAP_RE = re.compile(
    rf"\b(?:(?P<h>\d{{1,2}})\+?\s*(?:hours?|hrs?)\s+(?:of\s+)?)?overlap(?:ping)?\s+(?:with\s+)?(?:the\s+)?"
    rf"(?P<zone>{_TZ_NAMES}|US|U\.S\.|European|EU|Europe|EMEA|APAC|North American|Americas|UK|Asian)\b", re.I)
_TZ_REGION_RE = re.compile(
    r"\b(?:in|within|across|from|on)\s+(?:the\s+)?(?:a\s+)?(?P<reg>US|U\.S\.|North American?|American|European|"
    r"Europe|EU|UK|EMEA|APAC|Asian?|South Asian?|LATAM|Latin American|South American|Americas|African|Australian|"
    r"Canadian|Middle East)\s+(?:or\s+\w+\s+)?time\s?zones?\b", re.I)
_TZ_HOURS_RE = re.compile(
    rf"\b(?P<zone>{_TZ_NAMES}|US|U\.S\.|European|UK)\s+(?:business|working|office|core)\s+hours\b", re.I)
_NUM_WORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6}


def _off(s: str) -> float:
    s = s.replace("−", "-").replace("–", "-").replace(" ", "")
    sign = -1 if s.startswith("-") else 1
    s = s.lstrip("+-")
    if ":" in s:
        h, m = s.split(":", 1)
        return sign * (int(h) + int(m) / 60)
    if len(s) > 2:
        return sign * (int(s[:-2]) + int(s[-2:]) / 60)
    return sign * int(s)


def _zone_offset(name: str) -> float | None:
    return TZ_OFFSETS.get(name.lower())


def detect_timezone_requirements(text: str | None) -> list[TimezoneReq]:
    if not text:
        return []
    out: list[TimezoneReq] = []
    for m in _TZ_RANGE_RE.finditer(text):
        a, b = _off(m.group("a")), _off(m.group("b"))
        lo, hi = min(a, b), max(a, b)
        out.append(TimezoneReq(f"UTC{lo:+g} to UTC{hi:+g}", "window", lo, hi, snippet(text, m.start(), m.end())))
    for m in _TZ_PLUSMINUS_RE.finditer(text):
        base = _zone_offset(m.group("zone"))
        if base is None:
            continue
        n = int(m.group("n"))
        out.append(TimezoneReq(f"{m.group('zone').upper()} ±{n}h", "window", base - n, base + n,
                               snippet(text, m.start(), m.end())))
    for m in _TZ_WITHIN_RE.finditer(text):
        base = _zone_offset(m.group("zone"))
        n_raw = m.group("n").lower()
        n = _NUM_WORDS.get(n_raw) or int(n_raw)
        if base is None:
            continue
        out.append(TimezoneReq(f"{m.group('zone').upper()} ±{n}h", "window", base - n, base + n,
                               snippet(text, m.start(), m.end())))
    if not out:
        for m in _TZ_SINGLE_RE.finditer(text):
            raw = m.group("a")
            if raw.startswith("±"):
                n = int(raw[1:].strip())
                out.append(TimezoneReq(f"UTC±{n}", "window", -n, n, snippet(text, m.start(), m.end())))
            else:
                v = _off(raw)
                out.append(TimezoneReq(f"UTC{v:+g}", "window", v, v, snippet(text, m.start(), m.end())))
        if re.search(r"\bPKT\b|\bPakistan(?:\s+Standard)?\s+Time\b", text):
            m2 = re.search(r"\bPKT\b|\bPakistan(?:\s+Standard)?\s+Time\b", text)
            assert m2 is not None
            out.append(TimezoneReq("PKT (UTC+5)", "window", 5, 5, snippet(text, m2.start(), m2.end())))
    for m in _TZ_REGION_RE.finditer(text):
        reg = m.group("reg").lower().replace("u.s.", "us")
        rng = TZ_REGIONS.get(reg) or TZ_REGIONS.get(reg.rstrip("n"))
        if rng:
            out.append(TimezoneReq(f"{m.group('reg')} time zones", "window", rng[0], rng[1],
                                   snippet(text, m.start(), m.end())))
    for m in _TZ_OVERLAP_RE.finditer(text):
        zone = m.group("zone")
        off = _zone_offset(zone)
        rng = (off, off) if off is not None else TZ_REGIONS.get(zone.lower().replace("u.s.", "us"))
        hours = f"{m.group('h')}h " if m.group("h") else ""
        out.append(TimezoneReq(f"{hours}overlap with {zone}", "overlap", rng[0] if rng else None,
                               rng[1] if rng else None, snippet(text, m.start(), m.end())))
    for m in _TZ_HOURS_RE.finditer(text):
        zone = m.group("zone")
        off = _zone_offset(zone)
        rng = (off, off) if off is not None else TZ_REGIONS.get(zone.lower().replace("u.s.", "us"))
        out.append(TimezoneReq(f"{zone} working hours", "hours", rng[0] if rng else None, rng[1] if rng else None,
                               snippet(text, m.start(), m.end())))
    # dedupe by label
    seen: set[str] = set()
    uniq = []
    for r in out:
        if r.label not in seen:
            seen.add(r.label)
            uniq.append(r)
    return uniq


# --------------------------------------------------------------------------------------------------
# Remote scope
# --------------------------------------------------------------------------------------------------


@dataclass
class RemoteScope:
    kind: str = "unknown"  # worldwide | countries | regions | timezone | unknown
    label: str | None = None
    countries: list[str] = field(default_factory=list)
    regions: list[str] = field(default_factory=list)
    excluded_countries: list[str] = field(default_factory=list)
    worldwide: bool = False
    timezones: list[TimezoneReq] = field(default_factory=list)
    implied: bool = False  # derived from office locations, not an explicit restriction
    evidence: list[dict[str, Any]] = field(default_factory=list)

    @property
    def timezone_requirement(self) -> str | None:
        return "; ".join(t.label for t in self.timezones)[:200] or None


_WORLDWIDE_RES = [
    re.compile(r"\banywhere\s+in\s+the\s+world\b", re.I),
    re.compile(r"\bwork\s+(?:remotely\s+)?from\s+anywhere\b(?!\s+(?:in|within|across)\s+(?!the\s+world))", re.I),
    re.compile(r"\bremote\s*[\s,:(\-–]\s*(?:worldwide|global(?:ly)?|anywhere)\b", re.I),
    re.compile(r"\b(?:worldwide|globally|anywhere)\s*[\s,:)\-–]\s*remote\b", re.I),
    re.compile(r"\b(?:hire|hiring|recruit(?:ing)?|open\s+to\s+(?:candidates|applicants|talent|people)|"
               r"accept(?:ing)?\s+applications?)\s+(?:from\s+|in\s+)?(?:anywhere|worldwide|globally|all\s+over\s+the\s+"
               r"world|any\s+country|any\s+location|across\s+the\s+(?:globe|world))\b", re.I),
    re.compile(r"\b(?:location|based)\s*[:\-–]\s*(?:worldwide|anywhere|global)\b", re.I),
    re.compile(r"\bfrom\s+any\s+(?:country|location|time\s?zone)\b", re.I),
    re.compile(r"\bno\s+(?:location|geographic(?:al)?|geo)\s+(?:restrictions?|requirements?|limitations?)\b", re.I),
    re.compile(r"\bregardless\s+of\s+(?:your\s+)?(?:location|where\s+you\s+(?:live|are\s+based))\b", re.I),
    re.compile(r"\b(?:fully|100%)\s+remote,?\s+(?:worldwide|globally|anywhere)\b", re.I),
]
_RESTRICT_RES = [
    re.compile(r"\b(?:must|should|need\s+to|needs\s+to|required\s+to|have\s+to|has\s+to|will\s+need\s+to|"
               r"are\s+required\s+to|is\s+required\s+to)\s+(?:currently\s+|already\s+|permanently\s+|legally\s+)*"
               r"(?:be\s+)?(?:currently\s+|already\s+|permanently\s+|physically\s+)?(?:based|located|living|residing|"
               r"resident|reside|live|domiciled|situated)\s+(?:in|within|inside)\b", re.I),
    re.compile(r"\b(?:open|available|limited|restricted)\s+(?:only\s+)?to\s+(?:candidates|applicants|residents|people|"
               r"those|individuals|talent|engineers)\s+(?:who\s+(?:are|live|reside)\s+)?(?:currently\s+)?"
               r"(?:based|located|living|residing)?\s*(?:in|from|within)\b", re.I),
    re.compile(r"\b(?:only|exclusively)\s+(?:hiring|hire|recruiting|accepting\s+applications|considering\s+"
               r"(?:candidates|applicants))\s+(?:candidates\s+|applicants\s+|people\s+)?(?:who\s+are\s+)?"
               r"(?:based\s+|located\s+|residing\s+)?(?:in|from|within)\b", re.I),
    re.compile(r"\bwe\s+(?:can|are\s+able\s+to)\s+only\s+(?:hire|employ|consider|accept)\s+(?:candidates\s+|applicants\s+|"
               r"people\s+)?(?:who\s+are\s+)?(?:based\s+|located\s+|residing\s+)?(?:in|from|within)\b", re.I),
    re.compile(r"\bremote\s*(?:\(|-|–|,|:)?\s*(?:within|in|across|from|throughout|anywhere\s+in)\s+(?!the\s+world)", re.I),
    re.compile(r"\bwork\s+(?:remotely\s+)?from\s+anywhere\s+(?:in|within|across)\s+(?!the\s+world)", re.I),
    re.compile(r"\b(?:this|the)\s+(?:role|position|job|opportunity)\s+is\s+(?:only\s+)?(?:open|available)\s+(?:only\s+)?"
               r"(?:to\s+(?:candidates|applicants|residents)\s+)?(?:in|from|within)\b", re.I),
    re.compile(r"\b(?:hire|hiring|employ)\s+(?:only\s+)?in\s+the\s+following\s+(?:countries|locations|regions)\s*:?", re.I),
    re.compile(r"\b(?:eligible|available|supported)\s+(?:countries|locations)\s*:", re.I),
]
_EXCLUDE_RES = [
    re.compile(r"\b(?:cannot|can\s*not|can['’]t|unable\s+to|do\s+not|don['’]t|are\s+not\s+able\s+to|aren['’]t\s+able\s+to|"
               r"won['’]t|will\s+not|not\s+able\s+to)\s+(?:currently\s+)?(?:hire|employ|consider|accept|engage|work\s+with|"
               r"support|pay)\s+(?:candidates\s+|applicants\s+|people\s+|anyone\s+|employees\s+|contractors\s+|talent\s+)?"
               r"(?:who\s+(?:are\s+|live\s+|reside\s+)?)?(?:based\s+|located\s+|living\s+|residing\s+)?(?:in|from)\b", re.I),
    re.compile(r"\b(?:excluding|except(?:\s+for)?|with\s+the\s+exception\s+of|not\s+available\s+in|not\s+open\s+to\s+"
               r"(?:candidates|applicants)\s+(?:in|from))\b", re.I),
]
_BASED_RE = re.compile(
    r"(?P<place>\b[A-Z][\w.]*(?:[ /][A-Z][\w.]*)?)[- ]based\s+(?:candidates?|applicants?|engineers?|developers?|"
    r"talent|hires?|employees?|team\s+members?|individuals|professionals|contractors?|freelancers?|remote)\b")
_ONLY_RE = re.compile(r"\bonly\b", re.I)
_LOCATION_LINE_RE = re.compile(r"(?im)^\s*(?:job\s+)?(?:location|locations|work\s+location|based\s+in)\s*[:\-–]\s*(?P<rest>.+)$")
_SOFT_RE = re.compile(r"\b(?:preferred|preferably|ideally|a\s+plus|bonus|nice\s+to\s+have|strongly\s+preferred)\b", re.I)


def _fragment(text: str, start: int, max_len: int = 90) -> str:
    end = min(clause_end(text, start, max_len), len(text))
    # extend across commas inside place lists ("the UK, Germany, or the Netherlands")
    m = re.search(r"[.;\n!?]", text[start:start + max_len])
    hard_end = start + m.start() if m else min(len(text), start + max_len)
    return text[start:max(end, hard_end)]


def detect_remote_scope(location_raw: str | None, description: str | None = None,
                        title: str | None = None) -> RemoteScope:
    scope = RemoteScope()
    loc = parse_location(location_raw)
    desc = description or ""
    restrict_c: list[str] = []
    restrict_r: list[str] = []
    ev: list[dict[str, Any]] = []

    # location string
    if loc.worldwide and not (loc.remote_places or loc.remote_regions):
        scope.worldwide = True
        ev.append(evidence(location_raw or "", "location"))
    if loc.remote and (loc.remote_places or loc.remote_regions):
        restrict_c += loc.remote_places
        restrict_r += loc.remote_regions
        ev.append(evidence(location_raw or "", "location"))
    if title:
        tl = parse_location(" ".join(re.findall(r"\(([^)]*)\)", title)) or None)
        if tl.remote and (tl.remote_places or tl.remote_regions):
            restrict_c += tl.remote_places
            restrict_r += tl.remote_regions
        if tl.worldwide:
            scope.worldwide = True

    # "Location: Remote (US)" lines in the description
    for m in _LOCATION_LINE_RE.finditer(desc):
        li = parse_location(m.group("rest")[:150])
        if li.worldwide and li.remote:
            scope.worldwide = True
            ev.append(evidence(snippet(desc, m.start("rest"), m.end("rest")), "description"))
        elif li.remote and (li.remote_places or li.remote_regions):
            restrict_c += li.remote_places
            restrict_r += li.remote_regions
            ev.append(evidence(snippet(desc, m.start("rest"), m.end("rest")), "description"))

    for rx in _WORLDWIDE_RES:
        m = rx.search(desc)
        if m and not negated_before(desc, m.start(), 30):
            scope.worldwide = True
            ev.append(evidence(snippet(desc, m.start(), m.end()), "description"))
            break

    def _add_restriction(m_start: int, m_end: int, frag: str) -> None:
        if _SOFT_RE.search(desc[clause_start(desc, m_start):clause_end(desc, m_end)]):
            return
        if re.match(r"\s*(?:the\s+)?(?:country|countries|state|city|location)\s+(?:where|in\s+which|you)", frag, re.I) \
                or re.match(r"\s*(?:your|their|his|her)\s+(?:country|state|location)", frag, re.I):
            return
        cs, rs, ww = places_in_text(frag)
        if ww and not cs and not rs:
            scope.worldwide = True
            ev.append(evidence(snippet(desc, m_start, m_end), "description"))
            return
        if cs or rs:
            restrict_c.extend(cs)
            restrict_r.extend(rs)
            ev.append(evidence(snippet(desc, m_start, m_end + len(frag)), "description"))

    for rx in _RESTRICT_RES:
        for m in rx.finditer(desc):
            if negated_before(desc, m.start(), 25):
                continue
            _add_restriction(m.start(), m.end(), _fragment(desc, m.end()))
    for m in _BASED_RE.finditer(desc):
        cs, rs, _ = places_in_text(m.group("place"))
        if cs or rs:
            restrict_c.extend(cs)
            restrict_r.extend(rs)
            ev.append(evidence(snippet(desc, m.start(), m.end()), "description"))
    for m in _ONLY_RE.finditer(desc):
        lo = max(clause_start(desc, m.start(), 50), m.start() - 45)
        window = desc[lo:m.start()]
        if not re.search(r"(?:[A-Z]{2,}|[A-Z][a-z]+|residents|citizens|candidates|based|applicants)[\s\-)/]*$", window):
            continue
        tail = re.search(r"(?:\(|\bfor\b|\bin\b|\bremote\b|\bto\b|[-–:,])\s*([^()]*)$", window, re.I)
        frag = tail.group(1) if tail else window
        cs, rs, _ = places_in_text(frag)
        if cs or rs:
            restrict_c.extend(cs)
            restrict_r.extend(rs)
            ev.append(evidence(snippet(desc, lo, m.end()), "description"))
    excluded: list[str] = []
    for rx in _EXCLUDE_RES:
        for m in rx.finditer(desc):
            cs, rs, _ = places_in_text(_fragment(desc, m.end(), 80))
            for c in cs:
                if c not in excluded:
                    excluded.append(c)
            if cs:
                ev.append(evidence(snippet(desc, m.start(), m.end()), "description"))

    scope.countries = [c for c in dict.fromkeys(restrict_c) if c not in excluded]
    scope.regions = list(dict.fromkeys(restrict_r))
    scope.excluded_countries = excluded
    scope.timezones = detect_timezone_requirements(desc) + detect_timezone_requirements(location_raw)
    if not scope.countries and not scope.regions and loc.remote and loc.countries and not scope.worldwide:
        scope.countries = list(loc.countries)
        scope.implied = True
    scope.evidence = dedupe_evidence(ev, 5)
    # kind + label
    if scope.countries or scope.regions:
        scope.kind = "regions" if scope.regions and not scope.countries else "countries"
        parts = [REGIONS[r]["label"] for r in scope.regions if r in REGIONS] + [
            "UK" if c == "GB" else c for c in scope.countries]
        if len(parts) == 1 and scope.countries:
            scope.label = f"{parts[0]} only" if not scope.implied else parts[0]
        else:
            scope.label = ", ".join(parts[:5]) + (f" +{len(parts) - 5}" if len(parts) > 5 else "")
    elif scope.worldwide:
        scope.kind = "worldwide"
        scope.label = "worldwide" + (f" (excl. {', '.join(excluded)})" if excluded else "")
    elif scope.timezones:
        scope.kind = "timezone"
        scope.label = scope.timezones[0].label
    return scope


# --------------------------------------------------------------------------------------------------
# Pakistan eligibility
# --------------------------------------------------------------------------------------------------

_PK_LOCAL_RE = re.compile(r"\b(?:Islamabad|Lahore|Karachi|Rawalpindi|Pakistan|Faisalabad|Peshawar|Multan)\b", re.I)
_PK_EXCLUDED_RE = re.compile(
    r"\b(?:(?:cannot|can['’]t|can\s+not|unable\s+to|do\s+not|don['’]t|not\s+able\s+to)\s+(?:hire|employ|consider|accept|"
    r"pay)[^.\n]{0,60}\bPakistan\b|(?:excluding|except(?:\s+for)?)[^.\n]{0,60}\bPakistan\b|"
    r"\bPakistan\b[^.\n]{0,30}\b(?:is\s+)?(?:not\s+(?:eligible|supported|available)|excluded))", re.I)
_PK_INCLUDED_RE = re.compile(
    r"\b(?:including|incl\.?|such\s+as|open\s+to|hire\s+in|hiring\s+in|candidates\s+(?:in|from)|based\s+in|"
    r"countries\s*:)[^.\n]{0,80}\bPakistan\b", re.I)
_EOR_RE = re.compile(r"\b(?:Deel|Remote\.com|Oyster|Rippling\s+EOR|Velocity\s+Global|employer\s+of\s+record|EOR)\b")
_RANK = {Eligibility.NO: 0, Eligibility.UNCLEAR: 1, Eligibility.LIKELY: 2, Eligibility.YES: 3}


def _tz_eligibility(tzs: list[TimezoneReq]) -> tuple[Eligibility, TimezoneReq] | None:
    best: tuple[Eligibility, TimezoneReq] | None = None
    for tz in tzs:
        d = tz.distance_from(PK_UTC_OFFSET)
        if d is None:
            continue
        if tz.kind == "window":
            elig = (Eligibility.YES if d == 0 else Eligibility.LIKELY if d <= 1 else
                    Eligibility.UNCLEAR if d <= 3 else Eligibility.NO)
        else:  # overlap / working hours: a schedule constraint, not a residency rule
            elig = Eligibility.LIKELY if d <= 4 else Eligibility.UNCLEAR
        if best is None or _RANK[elig] < _RANK[best[0]]:
            best = (elig, tz)
    return best


def assess_pakistan_eligibility(job: Any, description: str | None = None) -> tuple[Eligibility, list[dict]]:
    """Can a candidate living in Pakistan be hired for this role as described?

    ``job`` is a mapping or object exposing any of: ``title, location_raw, remote_type, countries, scope``
    (a :class:`RemoteScope`), ``visa_sponsorship, visa_evidence, relocation, relocation_evidence,
    hires_in_pakistan``. Missing pieces are derived from the text. Returns ``(eligibility, evidence)`` where
    every quote is a verbatim substring of the location string, title or description.
    """
    desc = description if description is not None else (get_field(job, "description_text") or "")
    title = get_field(job, "title") or ""
    location_raw = get_field(job, "location_raw") or ""
    loc = parse_location(location_raw)
    countries = list(get_field(job, "countries") or loc.countries)
    remote_type = get_field(job, "remote_type")
    if remote_type in (None, RemoteType.UNKNOWN, RemoteType.UNKNOWN.value):
        remote_type, _ = detect_remote_type(location_raw, desc, title=title)
    remote_type = RemoteType(remote_type)
    scope = get_field(job, "scope")
    if not isinstance(scope, RemoteScope):
        scope = detect_remote_scope(location_raw, desc, title)
    visa = get_field(job, "visa_sponsorship")
    visa_ev = get_field(job, "visa_evidence") or []
    reloc = get_field(job, "relocation")
    reloc_ev = get_field(job, "relocation_evidence") or []
    if visa is None or reloc is None:
        from app.intel import visa as visa_mod  # local import: visa uses geo helpers

        if visa is None:
            visa, visa_ev = visa_mod.extract_visa(desc, job)
        if reloc is None:
            reloc, reloc_ev = visa_mod.extract_relocation(desc)
    visa = SponsorshipStatus(visa)
    reloc = RelocationStatus(reloc)

    # 1. explicit exclusion of Pakistan
    m = _PK_EXCLUDED_RE.search(desc)
    if m:
        return Eligibility.NO, [evidence(snippet(desc, m.start(), m.end()), "description")]
    if PAKISTAN in scope.excluded_countries:
        return Eligibility.NO, scope.evidence[:2]

    # 2. Pakistan-based role, or Pakistan explicitly listed
    is_remote = remote_type == RemoteType.REMOTE
    pk_loc = PAKISTAN in countries
    if pk_loc and (not is_remote or not (scope.countries or scope.regions) or PAKISTAN in scope.countries):
        m = _PK_LOCAL_RE.search(location_raw)
        quote = location_raw if location_raw else title
        if m is None and not location_raw:
            m2 = _PK_LOCAL_RE.search(desc)
            if m2:
                return Eligibility.YES, [evidence(snippet(desc, m2.start(), m2.end()), "description")]
        return Eligibility.YES, [evidence(quote, "location" if location_raw else "title")]
    m = _PK_INCLUDED_RE.search(desc)
    if m:
        return Eligibility.YES, [evidence(snippet(desc, m.start(), m.end()), "description")]

    abroad = bool(countries) and PAKISTAN not in countries

    if is_remote:
        if scope.countries or scope.regions:
            levels = []
            if PAKISTAN in scope.countries:
                levels.append(Eligibility.YES)
            for r in scope.regions:
                levels.append(REGIONS[r]["pk"] if r in REGIONS else Eligibility.UNCLEAR)
            if scope.countries and PAKISTAN not in scope.countries:
                levels.append(Eligibility.UNCLEAR if scope.implied else Eligibility.NO)
            best = max(levels, key=lambda e: _RANK[e])
            return best, scope.evidence[:3]
        if visa == SponsorshipStatus.NOT_OFFERED and visa_ev and not scope.worldwide:
            # "must be authorised to work in the US" on a remote role ⇒ not open to Pakistan
            return Eligibility.NO, visa_ev[:2]
        if scope.worldwide:
            return Eligibility.YES, scope.evidence[:3]
        tz = _tz_eligibility(scope.timezones)
        if tz is not None:
            return tz[0], [evidence(tz[1].quote, "description")]
        m = _EOR_RE.search(desc)
        if m:
            return Eligibility.LIKELY, [evidence(snippet(desc, m.start(), m.end()), "description")]
        hires_pk = get_field(job, "hires_in_pakistan")
        if hires_pk in (Eligibility.YES, Eligibility.YES.value):
            return Eligibility.LIKELY, []
        return Eligibility.UNCLEAR, []

    # onsite / hybrid / unknown work model
    if abroad or remote_type in (RemoteType.ONSITE, RemoteType.HYBRID):
        if visa == SponsorshipStatus.CONFIRMED:
            return Eligibility.YES, visa_ev[:2]
        if visa == SponsorshipStatus.NOT_OFFERED:
            return Eligibility.NO, visa_ev[:2]
        if visa == SponsorshipStatus.LIKELY:
            return Eligibility.LIKELY, visa_ev[:2]
        if reloc == RelocationStatus.CONFIRMED:
            return Eligibility.LIKELY, reloc_ev[:2]
        return Eligibility.UNCLEAR, []
    # nothing known about location or work model
    if scope.worldwide:
        return Eligibility.YES, scope.evidence[:2]
    if visa == SponsorshipStatus.CONFIRMED:
        return Eligibility.YES, visa_ev[:2]
    if visa == SponsorshipStatus.NOT_OFFERED:
        return Eligibility.NO, visa_ev[:2]
    return Eligibility.UNCLEAR, []


def location_label(locations: list[dict[str, Any]], remote_type: str | None = None) -> str:
    """Short human label: ``"Berlin (DE)"``, ``"London (GB) +2"``, ``"Remote"``."""
    if not locations:
        return "Remote" if remote_type == RemoteType.REMOTE.value else "Location unknown"
    first = locations[0]
    name = first.get("city") or first.get("region") or first.get("country") or "?"
    code = first.get("country_code")
    label = f"{name} ({code})" if code and name != first.get("country") else str(name)
    if len(locations) > 1:
        label += f" +{len(locations) - 1}"
    return label

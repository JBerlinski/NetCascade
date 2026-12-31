"""All Polish user-facing texts of the plugin in one place.

Rule of the project: code in English, everything the user reads in Polish, and
every such text lives here, so wording can be changed without touching the logic.
Contents, top to bottom: names and the model note; labels of the capacity settings and stop
reasons; values of the role field that mean "source"; labels of node kinds, states, edge
states, station origins, profiles and OSM verdicts; layer names (``LAYER_NAMES``) and layer
descriptions shown in the layer properties (``LAYER_ABSTRACTS``, they also list the fields);
message-box texts (``MSG_*``); chart titles and labels (``CHART_*``) and log messages of the
betweenness. Texts with ``{…}`` are filled with ``str.format``.
"""

PLUGIN_NAME = "NetCascade"
PANEL_TITLE = "NetCascade – awaria w sieci"
MENU_ENTRY = "NetCascade – symulacja awarii w sieci"

MODEL_DISCLAIMER = (
    "Model topologiczny: liczy się tylko to, czy stacja ma połączenie ze źródłem zasilania. "
    "Model pojemnościowy: obciążenie = liczba najkrótszych tras przez połączenie. "
    "To nie jest rozpływ mocy ani model ruchu."
)
MODE_LABELS = {
    "topological": "topologiczny (czy jest połączenie ze źródłem)",
    "capacity": "pojemnościowy (przeciążenia, fale kaskady)",
}
OVERLOAD_LABELS = {
    "remove": "wyłączane (Motter–Lai)",
    "degrade": "degradowane – dłuższa droga, odwracalnie (Crucitti)",
}
FLOW_LABELS = {
    "sources_to_stations": "od źródeł (elektrownie, węzły graniczne) do stacji",
    "stations": "między wszystkimi stacjami",
    "all_pairs": "między wszystkimi węzłami (model oryginalny)",
}
STOP_LABELS = {
    "no_new_failures": "brak nowych przeciążeń / sieć się ustabilizowała",
    "max_steps": "osiągnięto limit fal",
    "collapse": "w sieci nie zostało żadne połączenie",
    "oscillation": "oscylacja – przepływ przeskakuje między tymi samymi trasami (stan się powtórzył)",
}
TIP_ALPHA = (
    "α – zapas pojemności: każde połączenie uniesie (1 + α) razy tyle tras, ile miało przed awarią. "
    "0,2 = 20 % zapasu. Małe α → łatwa kaskada, duże α → awaria zostaje lokalna."
)
TIP_OVERLOAD = (
    "Co się dzieje z przeciążonym połączeniem w następnej fali. Wyłączane: znika na stałe "
    "(zabezpieczenie wyłącza linię). Degradowane: zostaje, ale jego długość dla tras rośnie "
    "L/C razy, więc trasy uciekają na inne połączenia; gdy obciążenie spadnie, wraca do normy."
)
TIP_WAVE = "Stan sieci po wybranej fali kaskady: 0 = sama awaria inicjująca."

#: values of the role field that count as a source node
SOURCE_VALUES = {
    "source",
    "generation",
    "plant",
    "city",
    "zrodlo",
    "źródło",
    "elektrownia",
    "1",
    "true",
    "tak",
}

KIND_LABELS = {
    "station": "stacja",
    "boundary": "węzeł graniczny (zasilanie z zewnątrz)",
    "junction": "rozgałęzienie linii",
}
#: legend of the failure node layer (field ``sym``), in drawing-priority order
STATE_SYMBOL_LABELS = {
    "initial": "stacja wyłączona (awaria)",
    "cut": "stacja odcięta od źródła",
    "nosource": "bez źródła już przed awarią",
    "boundary": "węzeł graniczny (zasilanie z zewnątrz)",
    "ok": "zasilany (pokazany w warstwie miary)",
}
STATE_EDGE_LABELS = {
    "ok": "zasilane",
    "initial": "wyłączone razem ze stacją",
    "overload_off": "wyłączone z przeciążenia (kaskada)",
    "overloaded": "przeciążone (obciążenie > pojemność)",
    "cut": "w części odciętej od źródła",
    "nosource": "bez źródła już przed awarią",
}
#: label of a station by where it came from (node attribute ``origin``)
STATION_ORIGIN_LABELS = {
    "stations_layer": "stacja",
    "line_end": "stacja bez nazwy (koniec linii bez punktu w warstwie stacji)",
    "osm": "stacja rozpoznana w OSM",
}
#: name shown for an OSM station without a name tag
OSM_UNNAMED_STATION = "stacja bez nazwy w OSM ({osm_type})"
PROFILE_LABELS = {
    "power": "sieć elektroenergetyczna",
    "road": "sieć drogowa",
    "other": "inna sieć (bez kontroli w OSM)",
}
#: verdicts of the OSM dead-end check (osm_check.py)
CHECK_LABELS = {
    "near_station": "koniec linii tuż obok stacji z grafu – dołączony do niej",
    "station": "w OSM jest tu stacja – nazwana",
    "boundary": "koniec linii na granicy obszaru bez stacji – węzeł graniczny (zasilanie od sąsiada)",
    "gap": "w OSM linia biegnie dalej (brak jej w danych) – punkt zostaje rozgałęzieniem linii",
    "end": "w OSM nic nie biegnie dalej – koniec sieci, stacja bez nazwy",
    "unknown": "nie sprawdzono (brak połączenia z OSM)",
}
STATE_LABELS = {
    "ok": "zasilany",
    "initial": "awaria (wyłączony)",
    "cut": "odcięty od źródła",
    "nosource": "bez źródła już przed awarią (odłączony fragment)",
}

LAYER_NAMES = {
    "net_nodes": "Sieć – węzły (stacje, graniczne, rozgałęzienia)",
    "net_edges": "Sieć – połączenia",
    "state_nodes": "Awaria – stan węzłów",
    "state_edges": "Awaria – stan połączeń",
    "state_bc": "Awaria – betweenness stacji zasilanych [0–1]",
    "state_cc": "Awaria – closeness stacji zasilanych [1/km]",
    "state_bc_before": "Przed awarią – betweenness stacji [0–1] (ta sama legenda)",
    "state_cc_before": "Przed awarią – closeness stacji [1/km] (ta sama legenda)",
    "syn_stations": "Syntetyczne – stacje (seed {seed})",
    "syn_lines": "Syntetyczne – linie (seed {seed})",
}
LAYER_ABSTRACTS = {
    "state_bc": (
        "Betweenness (pośrednictwo) stacji w sieci po awarii: jaka część najkrótszych tras między parami "
        "węzłów przechodzi przez stację. Liczony względem par z sieci przed awarią, więc wartości przed "
        "i po są porównywalne. Tylko stacje zasilane (wyłączone i odcięte pokazuje warstwa stanu węzłów). "
        "5 klas metodą naturalnych przerw (Jenks), ciemniejszy niebieski = więcej tras. "
        "Pola: bc_before, bc_after, bc_delta."
    ),
    "state_cc": (
        "Closeness (bliskość) stacji w sieci po awarii: odwrotność średniej długości trasy do węzłów, do "
        "których da się dojść, razy udział sieci, do którego da się dojść (sieć przed awarią = 100 %). "
        "Jednostka 1/km (0,01 ≈ średnio 100 km). Tylko stacje zasilane. 5 klas (Jenks), "
        "ciemniejszy niebieski = bliżej reszty sieci. "
        "Pola: cc_before, cc_after, cc_delta."
    ),
    "state_bc_before": (
        "Betweenness stacji w sieci przed awarią (sieć nietknięta) – mapa do porównania z mapą po awarii. "
        "Wszystkie stacje sieci. Te same granice 5 klas co w warstwie „Awaria – betweenness stacji zasilanych” "
        "(Jenks liczony na wartościach obu map razem), więc ten sam kolor = ten sam przedział na obu mapach. "
        "Wartość odniesienia, nie wynik ani ranking. Pole: bc_before."
    ),
    "state_cc_before": (
        "Closeness stacji w sieci przed awarią – mapa do porównania z mapą po awarii. Wszystkie stacje sieci. "
        "Te same granice 5 klas co w warstwie „Awaria – closeness stacji zasilanych”. Pole: cc_before."
    ),
    "synthetic": (
        "Fikcyjna sieć wygenerowana losowo (deterministycznie dla danego seeda) do testów wtyczki: "
        "stacje z kilkoma elektrowniami, szkielet + połączenia nadmiarowe, linie wychodzące poza obszar, "
        "dwa końce linii nie dochodzące do stacji, jedno odgałęzienie typu T i jedna linia urwana w polu."
    ),
    "net_nodes": (
        "Węzły grafu zbudowanego z linii: stacja (niebieskie kółko; dopasowana do warstwy stacji w tolerancji), "
        "stacja bez nazwy (białe kółko z niebieską obwódką; linia kończy się w środku obszaru bez punktu w warstwie "
        "stacji – nie jest źródłem), węzeł graniczny (zielony romb; linia ucięta granicą obszaru – zasilanie "
        "z zewnątrz), rozgałęzienie (mały szary kwadrat). Pole role = source oznacza źródło. Pole absorbed: "
        "obiekty wchłonięte przez elektrownię-źródło; pole merged: węzły scalone w ten węzeł (skrzyżowanie)."
    ),
    "net_edges": "Połączenia grafu: odcinki linii scalone między węzłami (po usunięciu węzłów technicznych stopnia 2). line_ids = oryginalne linie.",
    "state_nodes": (
        "Stan węzłów po awarii (pole sym): stacja wyłączona – pomarańczowo-czerwony trójkąt; stacja odcięta "
        "od źródła – pomarańczowe kółko; bez źródła już przed awarią – jasnoszare kółko; węzeł graniczny – zielony "
        "romb. Stacje zasilane nie są tu rysowane – pokazują je warstwy betweenness / closeness. "
        "Pola bc_* i cc_*: miary przed awarią, po awarii i różnica."
    ),
    "state_edges_capacity": (
        "Połączenia po wybranej fali kaskady (pole wave), tylko kolorem: wyłączone razem ze stacją, "
        "wyłączone z przeciążenia (purpurowe), przeciążone – obciążenie powyżej pojemności (jasnopurpurowe; "
        "w trybie wyłączania padną w następnej fali, w trybie degradacji są wydłużone), w części odciętej, "
        "zasilane. Pola: load_ratio = obciążenie / pojemność w tej fali, load_0 = obciążenie przed awarią "
        "(liczba najkrótszych tras), capacity = (1 + α)·load_0, failed_step, overload_step (pierwsza fala "
        "przeciążenia), max_load_ratio, zero_load = połączenie bez tras przed awarią (np. linia rezerwowa): pojemność 0, "
        "więc pierwsza przekierowana trasa je przeciąża (cecha modelu Mottera–Laia); load_ratio = 9999."
    ),
    "state_edges": "Połączenia po awarii, tylko kolorem (linie ciągłe): zasilane – szare, wyłączone razem ze stacją – pomarańczowo-czerwone, w części odciętej – pomarańczowe, bez źródła już przed awarią – jasnoszare.",
}

MSG_NO_LAYERS = "Wskaż warstwę linii i warstwę stacji (punkty)."
MSG_GEOGRAPHIC_CRS = "Układ współrzędnych projektu nie jest metryczny. Ustaw w projekcie układ metryczny (np. EPSG:2180)."
MSG_SLOW_CAPACITY = (
    "Model pojemnościowy: {origins} stacji wysyła trasy przez sieć {nodes} węzłów. Jedna fala potrwa ok. {wave}, "
    "cała kaskada (do {waves} fal) nawet {total}, a QGIS w tym czasie nie odpowiada.\n\n"
    "Szybciej: model topologiczny, mniej fal albo warstwa stacji z mniejszą liczbą punktów "
    "(np. tylko miejscowości zamiast wszystkich skrzyżowań). Uruchomić mimo to?"
)
#: above this estimated time of one capacity wave [s] the panel asks before running
SLOW_WAVE_S = 30
MSG_BUILD_FIRST = "Najpierw zbuduj sieć (krok 1)."
MSG_NO_SELECTION = "Zaznacz na mapie stację w warstwie „Sieć – węzły” (albo w warstwie stacji wejściowych) lub użyj „Wylosuj”, i uruchom ponownie."
MSG_OSM_FAILED = (
    "Nie udało się połączyć z OpenStreetMap (Overpass). Sprawdź internet i spróbuj ponownie."
)
MSG_RANDOM_EMPTY = "Sieć nie ma stacji połączonych ze źródłem – nie ma czego losować."
MSG_RANDOM_CAPPED = (
    "Uwaga: chciano {n} stacji, a do losowania jest tylko {pool} – wylosowano wszystkie."
)
TIP_RANDOM_PICK = (
    "Losuje podaną liczbę stacji (każda z tym samym prawdopodobieństwem) i zaznacza je w warstwie "
    "„Sieć – węzły”. Losowane są tylko stacje połączone ze źródłem przed awarią (stacje we fragmentach "
    "bez źródła nie mogą niczego odciąć). Zaznaczenie można poprawić ręcznie przed symulacją. "
    "Liczba, seed i pula trafiają do run_metadata.json."
)
#: connections with L(0) = 0 counted on the network before the failure
MSG_ZERO_LOAD = (
    "Uwaga: przed awarią {n} z {total} połączeń nie leży na żadnej najkrótszej trasie przepływu "
    "(L(0) = 0, np. linie rezerwowe), więc ich pojemność = 0 i pierwsza trasa, która na nie trafi, "
    "je przeciąża (cecha modelu Mottera–Laia). W tej awarii: wyłączone razem z awarią inicjującą {initial}, "
    "wyłączone z przeciążenia {off}. Pole zero_load w warstwie połączeń."
)
#: supply rule not active: said before the result, in run_metadata.json and on the charts
MSG_SUPPLY_OFF = (
    "Uwaga: reguła źródła jest wyłączona – nikt nie jest liczony jako odcięty od źródła; "
    "wynik pokazuje tylko rozpad sieci na składowe spójne. Zaznacz „reguła źródła”, żeby liczyć "
    "stacje odcięte."
)
MSG_SUPPLY_NO_SOURCES = (
    "Uwaga: sieć nie ma żadnego źródła (elektrowni ani węzła granicznego), więc reguła źródła nie "
    "działa – nikt nie jest liczony jako odcięty od źródła; wynik pokazuje tylko rozpad sieci na "
    "składowe spójne."
)
#: field ``supply_rule_note`` of run_metadata.json and the note under the charts
SUPPLY_NOTES = {
    "off": "reguła źródła wyłączona – nikt nie jest liczony jako odcięty; "
    "pokazany tylko rozpad na składowe spójne",
    "no_sources": "sieć bez źródeł – reguła źródła nie działa, nikt nie jest liczony jako "
    "odcięty; pokazany tylko rozpad na składowe spójne",
}
#: added inside the brackets of the summary chart title when the rule is not active
CHART_SUPPLY_TAG = {
    "off": "; reguła źródła wyłączona",
    "no_sources": "; sieć bez źródeł",
}
#: note above the summary chart and the lower panel of the waves chart when the rule is not
#: active; the chart shows no components any more, so no word about them
CHART_SUPPLY_NOTES = {
    "off": "reguła źródła wyłączona – nikt nie jest liczony jako odcięty od źródła; "
    "0 odciętych to skutek ustawienia, nie awarii",
    "no_sources": "sieć bez źródeł – reguła źródła nie działa, nikt nie jest liczony jako "
    "odcięty od źródła; 0 odciętych to skutek danych, nie awarii",
}
MSG_NO_DEAD_ENDS = "Sieć nie ma końców linii do sprawdzenia."
MSG_NO_SOURCES = (
    "Sieć nie ma żadnego źródła (elektrownia ani węzeł graniczny) – reguła odcięcia nie zadziała."
)

#: chart titles: "<what> [<unit>]: awaria <stations> (<model>)"; the chart breaks
#: the line after the colon
CHART_TITLE = "{what}: awaria {names} ({model}{tag})"
CHART_MODEL = {
    "topological": "topologiczny",
    "capacity": "pojemnościowy, α = {alpha}, {overload}",
}
#: way of handling an overload in a chart title (short form of ``OVERLOAD_LABELS``)
CHART_OVERLOAD = {"remove": "wyłączanie", "degrade": "degradacja"}
#: more failed stations than this: "A, B, C (+2)"
CHART_MAX_NAMES = 3
CHART_TITLE_SUMMARY = "Liczba stacji według stanu po awarii"
CHART_SUMMARY_BARS = [
    "stacje zasilane",
    "stacje wyłączone\n(awaria)",
    "stacje odcięte\nprzez tę awarię",
    "bez źródła już\nprzed awarią",
]
CHART_SUMMARY_YLABEL = "liczba stacji [szt.]"
CHART_TITLE_WAVES = "Kaskada przeciążeń w kolejnych falach"
CHART_WAVES_OFF = "Liczba połączeń wyłączonych w danej fali"
CHART_WAVES_DEGRADED = "Liczba połączeń przeciążonych (wydłużonych) w danej fali"
CHART_WAVES_CUT = "Liczba stacji odciętych (narastająco)"
CHART_WAVES_EDGES_YLABEL = "połączenia [szt.]"
CHART_WAVES_CUT_YLABEL = "stacje [szt.]"
CHART_WAVES_XLABEL = "fala kaskady (0 = wyłączenie stacji)"
CHART_TITLE_BC = "Betweenness przed i po awarii – {rows}"
CHART_TITLE_CC = "Closeness przed i po awarii [1/km] – {rows}"
#: the list is full (``top`` stations) / shorter: every station that gains (loses) is shown
CHART_ROWS_BC = ("{n} {stations} o największym wzroście", "stacje ze wzrostem ({n})")
CHART_ROWS_CC = ("{n} {stations} o największym spadku", "stacje ze spadkiem ({n})")
#: "1 stacja", "2 stacje", "10 stacji"
STATION_FORMS = ("stacja", "stacje", "stacji")
CHART_BC_XLABEL = "betweenness (udział najkrótszych tras przez stację, 0–1)"
CHART_BC_XLABEL_APPROX = (
    "betweenness (udział najkrótszych tras przez stację, 0–1; wartości szacowane z próby węzłów)"
)
CHART_CC_XLABEL = "closeness [1/km]"
CHART_BEFORE = "przed awarią"
CHART_AFTER = "po awarii"
CHART_NO_BC_GAIN = "Żadna stacja nie zyskuje betweenness po tej awarii."
#: chart window (``dock_widget.ChartDialog``): chart key → (tab label, file name in the ZIP
#: export after the tab number)
CHART_WINDOW_TITLE = "NetCascade – skutki awarii"
CHART_TABS = {
    "summary": ("Skutki awarii", "skutki_awarii"),
    "waves": ("Fale kaskady", "fale_kaskady"),
    "betweenness": ("Betweenness przed i po", "betweenness"),
    "closeness": ("Closeness przed i po", "closeness"),
}
CHART_WITH_TITLES = "Z tytułami"
TIP_CHART_WITH_TITLES = (
    "Odznaczone: wykresy w ZIP-ie bez tytułu rysunku (np. do pracy, gdzie opis daje podpis pod "
    "rysunkiem). Tytuły paneli wykresu fal i ostrzeżenie o wyłączonej regule źródła zostają zawsze. "
    "Wykresy w tym oknie i w folderze wyników się nie zmieniają."
)
CHART_EXPORT_BUTTON = "Eksportuj wykresy do ZIP…"
CHART_EXPORT_DIALOG = "Zapisz wykresy do pliku ZIP"
CHART_EXPORT_FILTER = "Archiwum ZIP (*.zip)"
#: default ZIP name: "<output folder name>_wykresy.zip"
CHART_EXPORT_FILE = "{folder}_wykresy.zip"
CHART_EXPORT_HOW = {True: "z tytułami", False: "bez tytułów"}
MSG_CHARTS_SAVED = "Zapisano wykresy ({how}): {path}"
MSG_CHARTS_SAVE_FAILED = "Nie udało się zapisać wykresów do {path}: {error}"
LABEL_PLANT_AREAS = "Obrysy elektrowni (opcjonalnie)"
LABEL_SOURCE_BUFFER = "Promień wokół elektrowni [m]"
SOURCE_BUFFER_OFF = "wyłączony"
TIP_SOURCE_BUFFER = (
    "Obiekty warstwy stacji i końce linii w tej odległości od obrysu elektrowni-źródła (bez obrysu – od jej "
    "punktu) należą do węzła elektrowni. 0 m = sam obrys (wybrane analizą wrażliwości); "
    "większy promień wchłania też stacje sieciowe obok elektrowni. „wyłączony” = bez tego kroku."
)
LABEL_JUNCTION_MERGE = "Scalanie węzłów skrzyżowania [m]"
JUNCTION_MERGE_OFF = "wyłączone"
TIP_JUNCTION_MERGE = (
    "Połączenia nie dłuższe niż ta wartość są ściągane w punkt: węzły jednego złożonego skrzyżowania "
    "(rondo, skrzyżowanie dróg dwujezdniowych, węzeł drogowy) stają się jednym węzłem (Boeing 2025, "
    "„node consolidation”). Scalane są tylko węzły połączone ze sobą, więc nie powstaje żadne nowe połączenie. "
    "Domyślnie tylko dla dróg (60 m – najmniejsza wartość, przy której rondo Daszyńskiego jest jednym węzłem; "
    "założenie robocze). „wyłączone” = bez tego kroku."
)
MSG_JUNCTION_MERGE_OFF = "Scalanie węzłów skrzyżowania: wyłączone."
MSG_JUNCTION_MERGE = (
    "Scalanie węzłów skrzyżowania (połączenia ≤ {x} m): {groups} grup → po jednym węźle, ubyło {nodes} węzłów; "
    "połączenia wewnątrz skrzyżowań: {inside} ({km} km) – usunięte. Lista scalonych węzłów: pole „merged”."
)
TIP_PLANT_AREAS = (
    "Warstwa poligonów z obrysami elektrowni (w danych z fetch_osm_power.py: plant_areas), ten sam "
    "identyfikator co w warstwie stacji (node_id). Wokół elektrowni-źródła liczony jest bufor z profilu "
    "sieci: obiekty i końce linii w buforze należą do węzła elektrowni. Bez obrysu bufor liczy się od punktu."
)
MSG_SOURCE_BUFFER_OFF = "Bufor wokół elektrowni-źródeł: wyłączony (pole „Promień wokół elektrowni” albo rodzaj sieci bez elektrowni)."
MSG_SOURCE_BUFFER = (
    "Bufor wokół elektrowni-źródeł: {x} m od obrysu (bez obrysu – od punktu). Obrysy: {n_out} z {n_src} "
    "źródeł{layer}. Końce linii w buforach: {ends}; wchłonięte obiekty: {n_abs}."
)
MSG_SOURCE_BUFFER_POINT = "Bez obrysu – bufor liczony od punktu elektrowni: {names}."
MSG_SOURCE_ABSORBED = "  {source}: wchłonięte {items}."
MSG_BC_REFERENCE = (
    "Liczę betweenness i closeness sieci przed awarią – punkt odniesienia do porównania z wartościami "
    "po awarii (pola bc_before, cc_before w warstwach awarii)…"
)
MSG_BC_APPROX = (
    "Sieć ma ponad {limit} węzłów: betweenness szacowany z {k} losowych węzłów startowych "
    "(stały seed – wynik powtarzalny), bliskość pominięta."
)
MSG_PLANT_NO_OUTPUT = (
    "    elektrownia bez tagu mocy (plant:output:electricity) – nie jest źródłem (próg {limit} MW, "
    "tak samo jak w skrypcie pobierania danych)"
)
MSG_PLANT_OUTPUT = "    elektrownia {mw} MW (próg {limit} MW): {verdict}"
LABEL_MIN_PLANT_MW = "Minimalna moc elektrowni-źródła [MW]"
TIP_MIN_PLANT_MW = (
    "Elektrownia jest źródłem od tej mocy (tag plant:output:electricity); bez tagu mocy – nie jest źródłem. "
    "Używa jej kontrola końców linii w OSM (elektrownie znalezione w OSM). Domyślnie 10 MW – ta sama wartość "
    "co w skrypcie pobierania danych (--min-plant-mw), który nadaje role elektrowniom w warstwie stacji; "
    "założenie robocze. Wartość trafia do logu i do run_metadata.json."
)
MSG_MIN_PLANT_MW = (
    "Próg mocy elektrowni-źródła: {panel} MW (pole w panelu – kontrola OSM). Role elektrowni w warstwie "
    "stacji: {layer}."
)
MSG_MIN_PLANT_MW_SCRIPT = "nadane skryptem pobierania z progiem {mw} MW"
MSG_MIN_PLANT_MW_UNKNOWN = (
    "z pola roli (warstwa nie pochodzi ze skryptu pobierania – progu nie znam)"
)
MSG_MIN_PLANT_MW_DIFFERENT = (
    "Uwaga: próg w panelu ({panel} MW) jest inny niż w skrypcie, który przygotował warstwę stacji "
    "({mw} MW). Elektrownie z warstwy stacji mają role według progu skryptu; próg z panelu dotyczy tylko "
    "elektrowni znalezionych przez kontrolę OSM. Żeby zmienić też warstwę, pobierz dane ponownie "
    "(fetch_osm_power.py --min-plant-mw {cli})."
)
MSG_OSM_MIN_PLANT_MW = "Elektrownia znaleziona w OSM jest źródłem od {mw} MW (pole w panelu)."
PLANT_VERDICTS = {True: "źródło", False: "poniżej progu – nie jest źródłem"}

# --- boundary nodes on the border of the study area
LABEL_REGION = "Granica obszaru (opcjonalnie)"
TIP_REGION = (
    "Warstwa poligonowa z granicą obszaru, do której przycięto linie (w danych z fetch_osm_power.py: "
    "warstwa region). Węzeł graniczny = ślepy koniec linii leżący na tej granicy (tolerancja {tol} m): "
    "tam linia przechodzi do sąsiedniego obszaru. Pole wypełnia się samo, gdy plik linii ma warstwę "
    "region. Puste = reguła awaryjna: pas „Strefa graniczna obszaru” przy krawędzi prostokąta danych."
)
LABEL_MARGIN = "Strefa graniczna obszaru (awaryjnie)"
TIP_MARGIN = (
    "Reguła awaryjna, gdy nie ma warstwy granicy obszaru (dane syntetyczne, cudze pliki): ślepe końce "
    "linii w tym pasie przy krawędzi prostokąta wokół danych to węzły graniczne. Prostokąt to nie "
    "granica – przy danych z warstwą region pole nie jest używane."
)
MSG_REGION_LOADED = "Granica obszaru: dodano do projektu warstwę „{name}” z pliku linii ({path})."
MSG_BOUNDARY_AREA = (
    "Węzły graniczne: ślepe końce na granicy obszaru (warstwa „{layer}”, tolerancja {tol} m) – {n}. "
    "Końce linii na granicy (nieprzesuwane przy łączeniu): {ends}."
)
MSG_BOUNDARY_MARGIN = (
    "Węzły graniczne: brak warstwy granicy obszaru – reguła awaryjna: ślepe końce w pasie {pct} % "
    "przy krawędzi prostokąta danych – {n}. Prostokąt to nie granica obszaru; jeśli masz jej warstwę, "
    "wskaż ją w polu „Granica obszaru”."
)
MSG_STATIONLESS = (
    "Usunięte składowe bez żadnej stacji (same węzły graniczne i rozgałęzienia, np. kawałek linii "
    "biegnącej wzdłuż granicy): {n} ({nodes} węzłów, {km} km)."
)
MSG_STATIONLESS_NONE = "Składowe bez żadnej stacji: brak."
# step 7c of the builder, also after the OSM check
MSG_CHAIN_JUNCTIONS = (
    "Rozgałęzienia z dwoma sąsiadami po połączeniu linii równoległych (np. jedna linia przechodząca "
    "w kilka równoległych) – usunięte, połączenia sklejone: {n}."
)
# OSM check, near_station: the connection of the dead end to the station it joins
MSG_STATION_LOOPS = (
    "Połączenia końca linii ze stacją, do której go dołączono – po dołączeniu pętla w stacji, usunięte: "
    "{n} ({lines} linii, {km} km)."
)
MSG_STATION_LOOPS_NONE = "Pętle w stacji po dołączeniu końców linii: brak."
MSG_OSM_LEAVES_AREA = "„Linia wychodzi z obszaru” liczone względem granicy obszaru (wielokąt)."
MSG_OSM_LEAVES_EXTENT = (
    "„Linia wychodzi z obszaru” liczone względem prostokąta danych (brak warstwy granicy obszaru)."
)
MSG_OSM_BOUNDARY_NOT_LEAVING = (
    "Uwaga: przy {n} węzłach granicznych OSM nie pokazuje dziś linii wychodzącej poza obszar "
    "(mapa zmieniła się od pobrania danych?): {ids}. Zostają węzłami granicznymi – linia była przycięta "
    "na granicy."
)

# --- OSM check: disk cache and background task
LABEL_OSM_REFRESH = "Odśwież z OSM (pytaj na żywo, nie z pamięci)"
TIP_OSM_REFRESH = (
    "Odpowiedzi OSM są zapisywane obok danych (plik <dane>_osm_check_cache.json) i przy kolejnej "
    "kontroli czytane stamtąd – bez internetu i bez czekania; w logu jest data odpowiedzi. "
    "Zaznacz, żeby zapytać Overpass od nowa o wszystkie końce (odpowiedzi w pamięci zostaną zastąpione)."
)
LABEL_OSM_CANCEL = "Przerwij"
TASK_OSM_CHECK = "NetCascade: kontrola końców linii w OSM"
MSG_OSM_CACHE_FILE = (
    "Pamięć odpowiedzi OSM: {path} (wpisów: {n}); końce, których tam nie ma – zapytanie na żywo."
)
MSG_OSM_CACHE_REFRESH = "Odśwież z OSM: wszystkie końce pytane na żywo; odpowiedzi zastąpią wpisy w {path} (wpisów: {n})."
MSG_OSM_FROM_CACHE = "Odpowiedzi z pamięci z dnia {dates}: {n} końców ({path})."
MSG_OSM_LIVE = "Odpowiedzi na żywo: {n} końców – {servers}."
#: "Przerwij" ends the check at once; the query already sent is given up
MSG_OSM_CANCELLED = (
    "Kontrola OSM przerwana – sieć bez zmian. Odpowiedzi z zapytań zakończonych przed przerwaniem "
    "są w pamięci i przy następnym kliknięciu zostaną użyte."
)
#: a server whose copy of OSM is older than this [days] is named in the log
OSM_STALE_DAYS = 7
MSG_OSM_STALE = (
    "Uwaga: serwer {server} ma dane OSM z {date} ({days} dni temu) – wynik może się różnić od aktualnej mapy "
    "(07.11.2026 tak było z overpass.kumi.systems: dane z 24.07). Zaznacz „Odśwież z OSM” i spróbuj później."
)

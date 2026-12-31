# NetCascade – wtyczka QGIS do symulacji awarii w sieciach

Kod do pracy inżynierskiej *Modelowanie awarii kaskadowych w sieciach infrastruktury krytycznej
z wykorzystaniem narzędzi GIS* (WAT, inżynieria geoprzestrzenna).

NetCascade buduje sieć (graf) z warstwy linii i warstwy stacji, np. z danych OpenStreetMap,
i symuluje awarię wybranej stacji: pokazuje, które stacje tracą połączenie ze źródłem, jak zmienia
się betweenness i closeness pozostałych stacji oraz (w modelu pojemnościowym) jak przebiega kaskada
przeciążeń. Wyniki trafiają na mapę, do wykresów i do folderu wyników (`results.gpkg`,
`node_states.csv`, `run_metadata.json`, `figures/`). Oba tryby symulacji są modelami
strukturalnymi, nie obliczeniami rozpływu mocy ani ruchu.

## Zawartość

| Folder / plik | Co |
|---|---|
| `netcascade/` | kod wtyczki QGIS (`core/` – rdzeń bez QGIS: budowa sieci, kaskada, miary) |
| `scripts/` | instalacja wtyczki, pobieranie danych z OSM, analizy użyte w pracy |
| `tests/` | testy pytest (rdzeń oraz testy wtyczki uruchamiane w Pythonie z QGIS) |
| `data/osm/` | dane OSM użyte w pracy |
| `.github/workflows/ci.yml` | automatyczne testy na GitHubie |
| `pyproject.toml`, `uv.lock`, `.python-version` | środowisko programistyczne (uv, Python 3.11+) |

## Wymagania

- QGIS 3.34 lub nowszy (testowane na 3.42),
- [uv](https://docs.astral.sh/uv/) – do instalacji wtyczki i uruchamiania testów,
- internet przy instalacji (skrypt pobiera bibliotekę NetworkX, której QGIS nie zawiera).

## Instalacja wtyczki

```powershell
git clone https://github.com/JBerlinski/NetCascade.git
cd NetCascade
uv sync --dev
uv run python scripts/install_plugin.py
```

Skrypt kopiuje folder `netcascade/` do profilu użytkownika QGIS (domyślnie `default`; inny:
`--profile nazwa`) i dodaje do niego kopię NetworkX. Następnie w QGIS: *Wtyczki → Zarządzaj
wtyczkami → Zainstalowane* i zaznaczyć **NetCascade**. Panel wtyczki otwiera się przyciskiem na pasku narzędzi albo z menu
*Wtyczki → NetCascade*.

Krótko o użyciu: wczytać `data/osm/zachodniopomorskie_power_raw.gpkg` (warstwy `nodes`, `edges`,
`plant_areas`), w panelu wybrać warstwę linii, warstwę stacji i pole roli (`role`), kliknąć
**Zbuduj sieć**, zaznaczyć stację na mapie i kliknąć **Symuluj awarię**.

## Dane

Pliki w `data/osm/` pochodzą z OpenStreetMap i zostały pobrane skryptami z `scripts/`
(zapytania do Overpass API, bez ręcznych poprawek):

| Plik | Co | Skrypt |
|---|---|---|
| `zachodniopomorskie_power_raw.gpkg` | sieć elektroenergetyczna ≥ 110 kV, woj. zachodniopomorskie (pobrana 26.10.2026; data i serwer w warstwie `metadata`) | `fetch_osm_power.py` |
| `mazowieckie_roads.gpkg` | drogi główne, woj. mazowieckie | `fetch_osm_roads.py` |
| `zachodniopomorskie_power_raw_osm_check.json` | zapisane odpowiedzi OSM z przebiegu sprawdzenia końców linii z 26.10.2026 | – |
| `zachodniopomorskie_power_raw_osm_check_cache.json` | pamięć odpowiedzi OSM dla przycisku *Sprawdź końce linii w OSM* – sprawdzenie działa bez internetu i daje wyniki z pracy | `seed_osm_cache.py` |

Ponowne pobranie danych (wynik zależy od bieżącego stanu OSM):

```powershell
uv run python scripts/fetch_osm_power.py --region "województwo zachodniopomorskie" --out data/osm/zachodniopomorskie_power_raw.gpkg
uv run python scripts/fetch_osm_roads.py --region "województwo mazowieckie" --out data/osm/mazowieckie_roads.gpkg
```

Inny obszar: `fetch_osm_power.py --admin-level` (np. 2 = cała Polska, z `--po-wojewodztwach` – 16 zapytań po
województwach); parametry `--timeout` i `--maxsize` – opis na początku skryptu. Domyślne wywołanie daje to samo
zapytanie co przy danych z 26.10.2026.

Skrypty analiz (`control_numbers.py`, `capacity_alpha_analysis.py`, `source_buffer_analysis.py`,
`junction_merge_analysis.py`) wymagają Pythona z QGIS (np. OSGeo4W Shell); sposób uruchomienia
jest opisany na początku każdego pliku.

## Testy

```powershell
uv run ruff check .
uv run pytest
```

Testy wtyczki (potrzebują Pythona z QGIS, np. OSGeo4W Shell):

```powershell
python -m pytest tests/test_qgis_runner.py tests/test_qgis_dock.py
```

Te same testy uruchamia CI (`.github/workflows/ci.yml`) przy każdym wypchnięciu zmian.

## Licencja danych

Dane w `data/osm/` oraz dane pobierane przez wtyczkę i skrypty:
© OpenStreetMap contributors, udostępniane na licencji
[Open Database License (ODbL) 1.0](https://opendatacommons.org/licenses/odbl/1-0/).
Szczegóły: <https://www.openstreetmap.org/copyright>.

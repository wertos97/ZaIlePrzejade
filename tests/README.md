# Testy

Testy weryfikują logikę wyliczania cen oraz wyszukiwania tras (dokładne enumeracje, awaryjne przeszukiwanie i fallback minimalnej liczby przejazdów) oraz działanie endpointów HTTP.

## Uruchamianie

Z poziomu katalogu głównego repozytorium:

```bash
python -m unittest discover -s tests -v
```

Wymagania:
- Python 3.10+ (tylko biblioteka standardowa).
- Katalog `processed/` z wygenerowanymi danymi GTFS (`python process_gtfs.py`). Testy
  integracyjne ładują rzeczywiste przystanki, trasy i krawędzie grafu.

Stan: **172 testów**. Na Windows działa bez dodatkowych shimów (`resource` ma
fallback w `pathfinding.py`); jeden test socketu keep-alive jest tam pomijany
(Windows zwraca `ConnectionAbortedError` przy zamykaniu gniazda z nieprzeczytanym ciałem).

## Struktura

- `test_cost.py` — jednostkowe testy modułu `server.cost`:
  - `calculate_cost(distance)` — koszt pojedynczego biletu (baza + segmenty co 0,5 km,
    limit pojedynczego biletu 9/4,50 zł, zaokrąglanie w górę częściowego segmentu,
    dystans ≤ 0 → 0).
  - `calculate_route_cost(segments)` — suma kosztów segmentów z limitem dziennym
    20/10 zł; segment z `billed_distance` jest wyceniany z niego (oficjalna linia
    prosta), inaczej z `distance`; pusty zestaw lub brak dystansu → 0.

- `test_pathfinding.py` — jednostkowe (haversine) i integracyjne testy `server.pathfinding`:
  - poprawność i symetria `haversine_km`;
  - `find_shortest_path` zwraca `(result, error)`;
  - `find_route_between_groups` zwraca parę `(convenient, cheap)` dla
    `mode='both'` i pojedynczą parę dla wybranego trybu;
  - dokładność obu trybów względem brute-force oracle liczonego **w linii
    prostej** (w tym trasy 4-przejazdowe i fallback 5+ przejazdów);
  - trasa do tego samego przystanka → dystans 0;
  - **unikalność grup przystanków** na trasie i pozycje rzeczywistych peronów;
  - każdy segment niesie `stop_positions`, `distance` = suma rzeczywistych
    krawędzi GTFS, a `billed_distance`/`cost_regular` = oficjalna linia prosta
    między grupami przystanków;
  - cache sqlite: round-trip, odchudzony payload (bez `stop_positions`);
  - nieistniejąca grupa → błąd.

- `test_handler.py` — end-to-end HTTP: podnosi prawdziwy `ThreadedHTTPServer` na
  losowym porcie i sprawdza:
  - `/api/stops/search` (tablica wyników, zapytania < 2 znaki, wyszukiwanie po kodzie);
  - `/api/cost` (poprawne i błędne parametry);
  - kompresja gzip + nagłówek `Vary`;
  - brak rate-limitu na tanich endpointach (regresja „pusta mapa");
  - `/api/og-image` (SVG, tryby, nieistniejące przystanki);
  - `/api/find-route` (wszystkie tryby, tania ≤ krótka, `group_id` na trasie,
    błąd dla złych grup);
  - `/api/health`, `/api/status` (wersja, uptime, metryki cache);
  - `/api/version` (numer wersji aplikacji).

- `test_security.py` — bezpieczeństwo i zachowanie cache **bez gniazd sieciowych**
  (żądania są podawane handlerowi przez `BytesIO`, więc testy działają w każdym
  środowisku i w ułamku sekundy):
  - path traversal — próby wyjścia poza `public/` (403/404), `.env` zablokowany,
    legalne pliki nadal serwowane;
  - rate limiting — bucket „expensive" wyczerpuje się i odracza żądania;
  - nieudane wyszukiwania (timeout/błąd) nigdy nie trafiają do cache
    (regresja „zatrutej pary");
  - przepisywanie meta OG jest oparte na nazwie tagu, nie na dokładnym tekście;
  - `/api/status` nie ujawnia metryk hosta (load, RSS, CPU, liczniki).

## Uwagi

- Testy integracyjne korzystają z realnych danych w `processed/`; po zmianie GTFS
  uruchom `python process_gtfs.py`, by je odświeżyć.
- Nie wymagają sieci ani zewnętrznych zależności.

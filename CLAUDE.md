# CLAUDE.md — OSM Tile Renderer (roboczo: `osm-tilegen`)

> **Język projektu: rozmawiamy po polsku i odpowiadamy po polsku.**
> Kod, identyfikatory, komentarze w kodzie i commity po angielsku.

## 1. Cel projektu

Aplikacja dla **Debiana 13 (trixie)**, **amd64 i arm64** (zwykły PC oraz
Raspberry Pi 4/5 z 64-bitowym systemem). Działa w tle jako usługa systemowa i
przez interfejs webowy pozwala:

1. wgrać jeden lub wiele plików `.osm.pbf` (biblioteka map),
2. zobaczyć zarys obszaru, który obejmuje dany plik,
3. wybrać styl mapy (widok) i obejrzeć go w podglądzie,
4. wybrać docelowy poziom zoomu i rozmiar kafelka,
5. zaznaczyć klikaniem kwadraty siatki kafelków obszaru, który ma zostać
   wygenerowany,
6. wygenerować kafelki rastrowe (PNG/JPG) do użycia jako **mapa offline na
   karcie SD lub dysku** w różnych urządzeniach.

**Całość działa bez internetu.** Wszystkie zasoby (style, fonty, ikony,
biblioteki JS, polygony mórz) są w pakiecie. Podgląd jest renderowany
wyłącznie z wgranych plików.

## 2. Ustalenia (decyzje użytkownika)

| # | Temat | Decyzja |
|---|---|---|
| 1 | Format | **PNG domyślnie** (de facto standard kafelków OSM). Do wyboru JPG z regulowaną jakością. Opcjonalnie PNG 8-bit z paletą (mniejsze pliki na SD). |
| 2 | Zastosowanie | Mapa offline na SD lub dysku w różnych urządzeniach, więc struktura katalogów `z/x/y.ext`. |
| 3 | Widoki | Plik `.osm.pbf` zawiera **same dane** (punkty, linie, relacje z tagami) i nie zawiera stylów. „Widoki” to style dostarczane z aplikacją. Użytkownik wybiera styl i widzi go w podglądzie. |
| 4 | Zoom | Użytkownik ustawia poziom wyjściowy (opcjonalnie zakres min–max). Siatka zaznaczania służy do precyzyjnego określenia obszaru, żeby nie generować zbędnych kafelków. |
| 5 | Rozmiar kafelka | **256 px domyślnie** (konwencja OSM). Do wyboru 128 px i 512 px (retina). |
| 6 | Sprzęt | Raspberry Pi i zwykły PC z Debianem. |
| 7 | Internet | Brak. Działamy tylko na zaimportowanych plikach. |
| 8 | Mapy | Wiele map (biblioteka). |
| 9 | Dostęp | Jeden użytkownik, bez logowania. |
| 10 | Wyniki | Zostają na dysku serwera, z historią i możliwością pobrania. |
| 11 | System | Debian 13 trixie, amd64 i arm64. |

## 3. Kluczowe założenia techniczne

- **Siatka kafelków = siatka wyjściowa.** Schemat Slippy Map / XYZ (Web
  Mercator EPSG:3857, `z/x/y`). Kwadrat w UI na poziomie `z` to dokładnie
  kafelek `z/x/y`.
- **Rozmiar kafelka a siatka.** Przy 512 px jeden kafelek pokrywa ten sam
  obszar co kafelek 256 px na tym samym `z`, tylko w podwójnej rozdzielczości.
  Przy 128 px jest to połowa rozdzielczości. Siatka geograficzna się nie
  zmienia, zmienia się tylko skala renderu (pixel ratio 0.5 / 1 / 2).
- **Opcja numeracji Y: XYZ (domyślnie) lub TMS**, bo część urządzeń oczekuje
  TMS (odwrócone y).
- **Długie operacje (import, render) idą w tle** jako zadania z postępem i
  możliwością anulowania.

## 4. Silnik renderujący — decyzja

**Wariant główny (A): tilemaker → wektorowe MBTiles → raster przez MapLibre
Native.**

- `tilemaker` jest w oficjalnym repozytorium Debiana 13 (pakiet `tilemaker`
  3.0.0) dla amd64 i arm64. Nie wymaga bazy danych, więc nadaje się na RPi.
- Domyślnie generuje schemat **OpenMapTiles**, do którego istnieje wiele
  otwartych stylów MapLibre. To daje użytkownikowi kilka widoków z tych samych
  danych, np.:
  - **OSM Bright** (klasyczny, kolorowy),
  - **Positron** (jasny, minimalistyczny),
  - **Dark Matter** (ciemny),
  - **OSM Liberty** (bliski wyglądowi OSM),
  - własny styl „uproszczony / wysoki kontrast” (do małych wyświetlaczy).
  Licencje stylów do weryfikacji przed dołączeniem.
- Podgląd w przeglądarce: **MapLibre GL JS** renderuje bezpośrednio z
  wektorowych MBTiles serwowanych przez backend, więc przełączanie stylów jest
  natychmiastowe.
- Render do plików: **MapLibre Native** (headless).
  - **Ryzyko:** gotowe binaria `@maplibre/maplibre-gl-native` są budowane pod
    Ubuntu (amd64/arm64), a na Linuksie headless zwykle potrzebny jest `xvfb`
    lub EGL/OSMesa.
  - Alternatywa: wrapper Pythona `mlnative` (Linux x64/ARM64, Python 3.12+),
    a jeśli żadna z gotowych binarek nie zadziała, budowa `mbgl-render` ze
    źródeł i dołączenie do pakietu.
  - Do sprawdzenia w spike'u M0.5 na obu architekturach.
  - Kafelki renderujemy z marginesem (metatile, np. 2×2 lub 4×4), żeby
    etykiety nie były ucinane na krawędziach.

**Wariant zapasowy (B): osm2pgsql + PostGIS + Mapnik + openstreetmap-carto.**
Wygląd 1:1 z openstreetmap.org, ale wymaga bazy danych, dużo RAM i dysku oraz
długiego importu na RPi. Projektujemy interfejs `RenderEngine`, żeby B dało
się dodać później bez zmian w reszcie systemu.

### Morza i linia brzegowa

Pliki `.osm.pbf` nie zawierają gotowych poligonów mórz. Bez nich morze
renderuje się jak ląd. Rozwiązanie: dołączamy do pakietu (lub jako osobny
pakiet `osm-tilegen-data`) przycięte **water polygons** i **land polygons
dla niskich zoomów**, które tilemaker ładuje jako shapefile. Do ustalenia, czy
pakujemy cały świat (~1 GB), czy tylko Europę.

## 5. Architektura

```
┌──────────────────── przeglądarka ─────────────────────┐
│ SPA (Vite + TS): MapLibre GL JS, siatka kafelków,     │
│ upload, wybór stylu/zoomu/rozmiaru/formatu, zadania   │
└───────────────▲───────────────────────────────────────┘
                │ HTTP/JSON + SSE (postęp)
┌───────────────┴───────────────────────────────────────┐
│ Backend: Python 3.13 (Debian 13), FastAPI + uvicorn   │
│  api/     upload (porcjami), maps, styles, selections,│
│           jobs, outputs, serwowanie MBTiles do podglądu
│  jobs/    kolejka w SQLite + osobny proces worker     │
│  db       SQLite (SQLModel)                           │
└──────┬───────────────┬─────────────────┬──────────────┘
       │               │                 │
  ┌────▼─────┐   ┌─────▼──────┐   ┌──────▼─────────────┐
  │ pyosmium │   │ tilemaker  │   │ renderer (A):      │
  │ /osmium- │   │ pbf→MBTiles│   │ MapLibre Native    │
  │ tool     │   │ (wektor)   │   │ → PNG/JPG (Pillow) │
  └──────────┘   └────────────┘   └────────────────────┘
```

## 6. Przepływ użytkownika

1. **Biblioteka map:** lista wgranych map (nazwa, rozmiar, data, obszar,
   status importu) z możliwością usunięcia.
2. **Upload** `.osm.pbf`: porcjami i wznawialny (pliki krajów mają GB),
   walidacja nagłówka PBF, kontrola wolnego miejsca.
3. **Import (zadanie w tle):**
   - bbox z nagłówka (`osmium fileinfo`), a jeśli go brak, liczymy go z danych,
   - **maska pokrycia:** zbiór kafelków na z10–z12, w których są dane,
     zapisany jako GeoJSON (obrys + lista kafelków),
   - `tilemaker` tworzy wektorowe MBTiles (do podglądu i renderu).
4. **Podgląd:** mapa z obrysem obszaru. Kafelki poza danymi są wyszarzone i
   nie da się ich zaznaczyć. Przełącznik stylów zmienia podgląd na żywo.
5. **Parametry wyjścia:** zoom wyjściowy (lub zakres), rozmiar 128/256/512,
   format PNG / PNG-8 / JPG (jakość), numeracja XYZ/TMS.
6. **Zaznaczanie:**
   - poziom siatki zaznaczania jest wybierany niezależnie i wynosi co najwyżej
     tyle, co zoom wyjściowy (gruba siatka do szybkiego zaznaczania dużego
     obszaru, drobna do precyzji),
   - klik przełącza kwadrat, przeciągnięcie zaznacza prostokąt, Shift/prawy
     przycisk odznacza,
   - zmiana poziomu siatki zachowuje zaznaczenie: przy przejściu w górę kwadrat
     dzieli się na 4^Δz, przy przejściu w dół rodzic jest zaznaczony, jeśli
     zawiera zaznaczone dzieci (do ustalenia: całe czy częściowe),
   - na żywo widać liczbę kafelków wyjściowych, szacowany rozmiar na dysku i
     szacowany czas,
   - zaznaczenia można zapisać i nazwać, żeby użyć ich ponownie.
7. **Generowanie:** zadanie w tle, postęp przez SSE, anulowanie, wznowienie
   po restarcie usługi (pomija gotowe kafelki).
8. **Wyniki:** zostają w `/var/lib/osm-tilegen/output/<job>/z/x/y.ext` razem
   z `metadata.json` (bbox, zoomy, styl, rozmiar, format, źródło, licencja
   ODbL). Pobieranie jako ZIP (strumieniowo) i przeglądanie wyniku w UI.
   Opcjonalnie eksport do MBTiles (raster).

## 7. Struktura repozytorium

```
osm-tilegen/
├── CLAUDE.md
├── backend/
│   ├── app/
│   │   ├── main.py
│   │   ├── api/          # uploads, maps, styles, selections, jobs, outputs, preview
│   │   ├── core/         # config (TOML), ścieżki, logowanie
│   │   ├── tiles/        # matematyka XYZ/TMS, maski, operacje na zbiorach kafelków
│   │   ├── osm/          # analiza pbf, bbox, maska pokrycia
│   │   ├── importer/     # wywołanie tilemakera, konfiguracja, shapefile mórz
│   │   ├── render/       # RenderEngine (interfejs), maplibre_native.py, (mapnik.py)
│   │   ├── jobs/         # kolejka, worker, postęp, anulowanie, wznawianie
│   │   └── db.py
│   └── tests/
├── frontend/             # Vite + TypeScript + MapLibre GL JS (bez CDN)
├── styles/               # style MapLibre + sprite'y + glify (fonty PBF), lokalnie
├── data/                 # skrypty przygotowania water/land polygons
├── packaging/
│   ├── debian/           # control, rules, postinst, prerm, postrm, conffiles
│   ├── systemd/          # osm-tilegen.service, osm-tilegen-worker.service
│   └── config.toml.example
└── scripts/              # dev: make dev, pobranie małego pbf testowego
```

## 8. Instalacja i działanie w systemie

- Pakiety `.deb` budowane osobno dla **amd64 i arm64** (MapLibre Native jest
  natywny).
- Zależności wyłącznie z Debiana: `python3-fastapi`, `python3-uvicorn`,
  `python3-pil`, `tilemaker`, `osmium-tool`, oraz `xvfb` lub biblioteki EGL
  (zależnie od wyniku spike'u). **Bez venv i bez pip w pakiecie**, więc
  instalacja działa offline. Baza danych to stdlib `sqlite3` (bez ORM).
- Kod backendu w `/usr/lib/osm-tilegen/app`, UI w `/usr/share/osm-tilegen/ui`,
  style w `/usr/share/osm-tilegen/styles`. Użytkownik systemowy `osmtile`.
- API startuje przez `python3 -m app` (host i port z `config.toml`).
- Dane w `/var/lib/osm-tilegen/` (`uploads/`, `maps/`, `output/`,
  `db.sqlite`), konfiguracja w `/etc/osm-tilegen/config.toml`, logi w journald.
- systemd: `osm-tilegen.service` (API + UI) oraz
  `osm-tilegen-worker.service` (import/render), `Restart=on-failure`,
  `Nice=10`, `MemoryMax` z konfiguracji.
- Nasłuch domyślnie na `0.0.0.0:8080`, bez logowania (zgodnie z decyzją).
  Ostrzeżenie w README: tylko sieć lokalna.
- `apt purge` usuwa konfigurację. Dane map i wyniki usuwa tylko po
  potwierdzeniu (debconf).

### Profile wydajności

- **RPi:** worker z 1–2 wątkami renderu, tilemaker z `--store` na dysku
  (mniej RAM), ostrzeżenie w UI przy dużych plikach.
- **PC:** liczba wątków = liczba rdzeni, tilemaker w RAM.

## 9. Etapy

1. **M0 — Szkielet:** FastAPI + statyczny frontend, konfiguracja, SQLite,
   `make dev`, testy matematyki kafelków.
2. **M0.5 — Spike renderu (krytyczny):** na Debianie 13 amd64 i arm64 (RPi):
   tilemaker na małym pbf, potem render PNG 128/256/512 przez MapLibre Native
   headless. Wybór sposobu dostarczenia renderera. Pomiar czasu i RAM.
3. **M1 — Upload i import:** wznawialny upload, biblioteka map, bbox, maska
   pokrycia, tilemaker, obrys na mapie.
4. **M2 — Podgląd i style:** serwowanie MBTiles, lokalne style/fonty/sprite'y,
   przełącznik stylów.
5. **M3 — Siatka i zaznaczanie:** nakładka siatki, poziom siatki ≤ zoom
   wyjściowy, klik/drag, zapis zaznaczeń, liczniki i szacunki.
6. **M4 — Render i wyniki:** kolejka, metatile, PNG/PNG-8/JPG, XYZ/TMS,
   postęp, anulowanie, wznawianie, ZIP, historia wyników.
7. **M5 — Pakiety Debiana:** `.deb` amd64/arm64, systemd, postinst, test
   instalacji na czystym Debianie 13 i na RPi.
8. **M6 — Dodatki:** eksport raster MBTiles, scalanie map
   (`osmium merge`) dla obszarów na styku plików, własne style, sprzątanie
   dysku, wariant B (Mapnik).

## 10. Konwencje

- Python: `ruff` + `black`, typowanie (`mypy --strict` w `tiles/`, `osm/`),
  `pytest`. Matematyka kafelków w 100% pokryta testami.
- Frontend: TypeScript, wszystkie zależności lokalnie, żadnych CDN ani
  zewnętrznych URL-i. To jest test akceptacyjny: aplikacja działa z odłączonym
  kablem sieciowym.
- Nie ufamy nazwom plików z uploadu. Ścieżki zawsze bierzemy z konfiguracji.
- API nigdy nie blokuje się na długiej operacji, wszystko idzie przez kolejkę.
- Plik testowy: mały wycinek z Geofabrik (np. jedno województwo albo Monako),
  przechowywany lokalnie w `scripts/`.
- Atrybucja „© OpenStreetMap contributors” w podglądzie i w `metadata.json`.

## 11. Otwarte kwestie

- [x] Wynik spike'u M0.5 (amd64): npm `@maplibre/maplibre-gl-native` 6.4.1 + biblioteki z
      Ubuntu 24.04 w `renderer/lib`, headless przez `xvfb-run` (GLX). arm64/RPi do sprawdzenia.
- [ ] Zakres poligonów mórz w pakiecie (świat / Europa / osobny pakiet).
- [ ] Zachowanie zaznaczenia przy przejściu na grubszą siatkę (całe vs
      częściowe pokrycie).
- [ ] Czy zoom wyjściowy to jeden poziom, czy zakres (domyślnie jeden poziom,
      zakres jako opcja).
- [ ] Czy można zaznaczać obszar obejmujący kilka map naraz (wymaga scalenia).

## 12. Stan projektu (aktualizuj po każdym etapie)

**M0 gotowe** (17 testów `pytest` przechodzi, frontend buduje się `tsc` + `vite`):

- `backend/app/tiles/xyz.py`: matematyka XYZ/TMS, regrid, szacunki (testy w
  `tests/test_xyz.py`). Lustrzana wersja dla UI w `frontend/src/tiles.ts`.
  **Zmiany wprowadzaj w obu plikach.**
- Upload porcjami po 8 MiB: `POST /api/uploads` → `PUT /api/uploads/{id}?offset=`
  → `POST /api/uploads/{id}/complete`. Przy złym offsecie serwer zwraca 409 z
  oczekiwanym offsetem (wznowienie).
- Kolejka zadań w SQLite (`jobs/queue.py`) i osobny proces `app.jobs.worker`.
  Handlery: `import` (osmium bbox → tilemaker → `coverage.json` z indeksu
  MBTiles na z10) oraz `render` (wznawianie: pomija istniejące pliki, zapis
  przez `.part`).
- Maska pokrycia jest liczona z indeksu kafelków MBTiles tilemakera, a nie
  przez skanowanie węzłów w Pythonie (za wolne dla dużych plików).
- Podgląd: `/api/exports/{id}/tiles/{z}/{x}/{y}.pbf?v=<mtime>` oraz
  `/api/exports/{id}/style/{style}.json` (style z przepisanymi źródłami, glifami i
  sprite'ami na lokalne URL-e; `?v=` unieważnia cache przeglądarki po nowym eksporcie).
- Styl wbudowany `styles/basic` (schemat OpenMapTiles, bez etykiet, więc nie
  potrzebuje fontów).
- Silnik `debug` (ramka + z/x/y) pozwala testować cały pipeline end-to-end.
- Postęp zadań: UI odpytuje `/api/jobs` co 2 s (SSE odłożone na później).
- ZIP strumieniowy (`ZIP_STORED`, bez kompresji, bo PNG/JPG już są
  skompresowane).
- `packaging/build-deb.sh` buduje pakiet, są gotowe usługi systemd.

**Biblioteka map i profile importu** (po M0, przed etykietami):

- **Model: źródło → eksporty.** Wgrany `.osm.pbf` to *źródło* (tabela `maps`, `maps/<id>/source.osm.pbf`,
  nic się nie importuje automatycznie). Z jednego źródła powstaje dowolnie wiele *eksportów*
  (tabela `exports`, `importer/exports.py`): każdy ma własny folder
  `maps/<id>/exports/<export_id>/{vector.mbtiles,coverage.json,import.log,meta.json}` i własny
  profil/moduły/obszar. Eksporty są równorzędne (brak „aktywnego” i archiwum). Podgląd, siatka i render
  działają na eksporcie (`export_id` w `/api/jobs/render`, w `metadata.json` wyniku i w `jobs.export_id`).
  Wyniki renderu leżą osobno w `output/<job>/` (z `map_id` i `export_id`) i nigdy nie są usuwane bez zgody.
- API: `POST /api/maps/{id}/exports` `{name?, profile, modules?, bboxes?}` (kilka prostokątów, nakładające się
  łączą się; zastąpiło scalanie i reimport), `DELETE /api/exports/{id}?outputs=`, `GET /api/exports/{id}/{coverage,log}`,
  `GET /api/maps/{id}/contents`, `DELETE /api/maps/{id}/parts/source` (eksporty zostają). Nieudany eksport zostaje
  ze statusem `failed` i logiem, aż użytkownik go usunie.
- **Migracja ze starego układu** (`exports.migrate_legacy`, przy starcie API i workera, z blokadą
  `data/migrate-exports.lock`): aktywny import i `imports/<id>/` każdej mapy są *przenoszone* do folderów
  eksportów, nic nie jest kasowane. Wyniki sprzed zmiany nie mają `export_id` i w UI są „bez eksportu”.
- **Profile importu** to katalogi `tilemaker/profiles/<id>/{profile.json,config.json,process.lua}`
  (`importer/profiles.py`). Są `classic` (domyślny, z warstwami `place` i
  `transportation_name`) oraz `tourist` (+ szlaki `hiking`, `mountain_peak`, schroniska
  w `poi`). `tourist/process.lua` jest kopią classic z dodatkami: zmiany wprowadzaj w obu.
- Przy podanym obszarze PBF jest najpierw wycinany `osmium extract --strategy smart`, więc szlaki
  w okolicy, a nie w całym kraju. Eksport zapamiętuje `profile`, `modules`, `region` i `regions`.
- **Próbka przed importem:** zadanie `sample` robi mały import (max ok. 10×10 km, wokół środka
  obszaru lub widoku) do `maps/<id>/sample.mbtiles`, serwowany jako `/api/maps/{id}/sample/{tiles,style}`. Nie tworzy
  ani nie zmienia eksportów. UI pokazuje ją z pasem „Utwórz eksport z tym profilem”.
- Styl może wymagać profilu: `metadata["osm-tilegen"].profiles` w `style.json`
  (pusta lista = działa z każdym). UI pokazuje tylko style zgodne z profilem mapy.
- Profil `full` = niezmieniona kopia oficjalnego `process-openmaptiles.lua` z tilemakera
  v3.0.0 (aktualizuj z upstreamu, nie edytuj ręcznie) + `config.json` bez warstw z
  shapefile'ami (ocean, urban_areas, ice_shelf, glacier). Wymagają go style
  `bright`, `positron`, `darkmatter`, `liberty` (pobrane z oficjalnych repozytoriów, licencje
  w `styles/<id>/LICENSE.md`, opis zmian w `styles/README.md`). Atrybucja w podglądzie:
  „© OpenMapTiles © OpenStreetMap contributors”.
- Fonty: `styles/fonts/` (Noto Sans Regular/Bold/Italic, glify PBF, OFL). Style
  trzecie mają fonty Metropolis/Roboto zamienione na Noto Sans.
- Mamy tylko część zakresów glifów. Brakujący zakres silnik renderu zwraca jako 204 (znaki są pomijane);
  404 przerywało cały render w MapLibre Native.
- Style `classic` (domyślny) i `tourist` mają etykiety; `basic` jest bez etykiet.
- Profil `tourist` (rozszerzony wg legend OpenTopoMap/OpenHikingMap): POI w warstwie `poi`
  (klasy hut, shelter, viewpoint, spring, water, saddle, camp, parking, info, castle, shrine,
  cave, waterfall), landcover rock/scree/scrub/wetland/glacier/sand, ścieżki wg `sac_scale`,
  obrys obszarów chronionych. Nie przetestowane z prawdziwym tilemakerem (brak go na Windows).
  Brak: warstnic i cieniowania (wymagają DEM/SRTM, OSM ich nie zawiera).
- `classic` i `tourist` (porównanie z OSM Carto): obwódki dróg, mosty/tunele (`brunnel`), tramwaje/metro/kolej
  wąskotorowa, promy, pasy startowe, więcej `landuse` (cmentarze, przemysł, szkoły, boiska, lotniska...),
  nazwy rzek i jezior (`water_name`), numery domów (`housenumber`), wyspy, ogólne POI (stacje, szpitale,
  sklepy, gastronomia...) w funkcji `general_poi()` (**ta sama w obu `process.lua`, zmieniaj w obu**),
  granice admin. 5–8. Nie testowane z prawdziwym tilemakerem.
- **Obszary** (`importer/regions.py`): `merge_bboxes` łączy nakładające się prostokąty, `outline` daje obrys.
  `osmium extract` dostaje jeden `--bbox` albo `--polygon` (MultiPolygon z rozłącznych prostokątów).
- **Profil `custom` (moduły do wyboru)** (`importer/modules.py`, `tilemaker/profiles/custom/`): UI pokazuje checkboxy
  (`GET /api/modules`), import przyjmuje `modules` (tylko dla `profile=custom`). `process.lua` to szablon z flagami
  `M.<moduł>`; przy imporcie backend dopisuje `MODULES = {...}` i generuje `config.json` tylko z potrzebnymi warstwami
  (warstwa w Lua musi być w configu, test pilnuje zgodności). Zawsze: drogi, woda, cieki, landcover. Moduły zapisują się
  w `exports.modules` i `meta.json` eksportu. Logika zduplikowana z classic/tourist: zmiany w obu miejscach.
  Nie testowane z prawdziwym tilemakerem.
- Wciąż brak: poligonów mórz (shapefile do tilemakera); granic administracyjnych z relacji (moduł `boundaries` bierze tylko linie z tagiem). Profil `tourist` nie rozszerza `full`.

**Wyszukiwarka adresów (offline)** (`backend/app/osm/search.py`, `frontend/src/search.ts`):

- Indeks `maps/<id>/exports/<export_id>/search.sqlite` (SQLite FTS5, stdlib, bez nowych zależności) powstaje z PBF
  obciętego do obszaru eksportu: `osmium tags-filter` → `osmium export -f geojsonseq` → agregacja w Pythonie.
  Rodzaje wpisów: `place`, `street` (segmenty o tej samej nazwie łączone, jeśli leżą blisko siebie, więc „Kościelna”
  z dwóch wsi to dwie ulice), `postcode`, `address` (ulica + numer), `poi`. Tekst jest składany bez diakrytyków
  (`fold`), więc „zolkiewskiego” znajduje „Żółkiewskiego”; kod pocztowy działa z myślnikiem i bez.
- Indeks buduje się na końcu zadania `import` (parametr `search`, domyślnie true, checkbox w oknie eksportu).
  Jego błąd **nie** psuje eksportu (tylko wpis w `import.log`). Istniejące eksporty: `POST /api/exports/{id}/search/index`
  (zadanie `geocode`, przycisk w polu wyszukiwania). `GET /api/exports/{id}/search?q=&limit=` (409 bez indeksu);
  `ExportInfo.search` mówi, czy indeks jest.
- Pomiar (Małopolska, 200 MB, Debian 13 w WSL): 82 s, indeks 271 MB, 1,5 mln wpisów, zapytanie 2–300 ms. Szczyt RAM
  ok. 2,3 GB pochodzi z `osmium tags-filter`, nie z Pythona. Na RPi dla dużych plików odznacz indeks.
- Testy: `backend/tests/test_search.py` (w tym prawdziwy `tatry.osm.pbf`, gdy jest `osmium`).
- Znane: przy bardzo wąskim oknie (mapa o zerowej szerokości, np. 420 px) `fitBounds` w `selectExport` rzuca
  `Invalid LngLat (NaN)`. To błąd istniejący wcześniej, niezwiązany z wyszukiwaniem.

**Eksport raster MBTiles** (z M6, dla aplikacji aprs-station i innych przeglądarek map):

- `backend/app/tiles/mbtiles.py`: `pack()` czyta gotowy wynik `output/<job>/z/x/y.ext` i zapisuje
  `output/<job>/<job>.mbtiles` (przez `.part`). `tile_row` zawsze TMS, numeracja plików z `metadata.json`
  (`scheme`). Metadane: `format` (png8 → png), `minzoom`/`maxzoom`, `bounds` i `center` z kafelków
  najwyższego zoomu, atrybucja oraz niestandardowe `tile_size` (128/256/512).
- Zadanie `mbtiles` w kolejce (`handle_mbtiles`, postęp, anulowanie). API: `POST /api/outputs/{id}/mbtiles`
  (409 przed końcem renderu, ponowne wywołanie buduje plik od nowa), `GET /api/outputs/{id}/mbtiles`
  (404, gdy brak). `GET /api/outputs` podaje `mbtiles_bytes` (null = brak pliku). ZIP pomija `.mbtiles`.
- UI: przy wyniku przycisk „→ MBTiles”, po spakowaniu link „MBTiles”.
- Testy: `tests/test_mbtiles.py` (XYZ i TMS, `bounds`, pomijanie `.part`, anulowanie) i przebieg w
  `test_render_job_and_zip`.

**Renderer MapLibre Native (M0.5, amd64)** (`backend/app/render/maplibre_native.py`, `renderer/`):

- `renderer/helper.js`: długo żyjący proces node z `@maplibre/maplibre-gl-native` (wersja przypięta w
  `renderer/package.json`). Protokół ramek na stdin/stdout (`u32 len | JSON | u32 len | payload`).
  Helper nie czyta dysku ani sieci: każde zapytanie o zasób (kafelek, glify, sprite) obsługuje Python.
  Styl jest przepisywany przez `preview.build_style` na `http://osm-tilegen.invalid/...`.
- Gotowa binarka jest budowana pod Ubuntu 24.04. Na Debianie 13 brakuje ICU 74, libjpeg8 i
  **dokładnie libpng 1.6.43** (inna wersja = `abort`). `scripts/fetch-renderer.sh` (`make renderer`)
  robi `npm ci` i wypakowuje te biblioteki z oficjalnych paczek Ubuntu (amd64: archive, arm64: ports) do
  `renderer/lib`, który silnik dodaje do `LD_LIBRARY_PATH` tylko helperowi. `build-deb.sh` kopiuje
  `renderer/` do `/usr/lib/osm-tilegen/renderer`. Zależności `.deb`: nodejs, libopengl0, libgl1,
  libuv1t64, libcurl4t64, libwebp7, xvfb, **xauth** (bez niego `xvfb-run` nie działa).
- Bez `$DISPLAY` helper startuje przez `xvfb-run -a`. Sprawdzone też w środowisku tylko do
  odczytu z prywatnym `/tmp` (jak `ProtectSystem=strict` + `PrivateTmp` w usłudze).
- **Tryb `static`, nie `tile`:** w trybie `tile` MapLibre ładuje tylko kafelek wektorowy pod środkiem
  widoku, więc margines jest pusty, a etykiety ucinają się na krawędziach metatile'i.
- Metatile `[render] metatile = 4` (kafelki) + margines `buffer = 256` (px logiczne). Przy mniejszym
  marginesie sąsiednie metatile'e różnie rozstrzygają kolizje etykiet i etykiety są ucinane. Margines
  jest przycinany przy biegunach (`metatile_view`), inaczej MapLibre przesuwa widok. z0 = render
  świata na zoomie 0 (512 px) i zmniejszenie. Zoom MapLibre = z − 1, pixel ratio = tile_px/256.
- Worker sortuje plan przez `metatile_order`. Silnik trzyma w pamięci 4 ostatnie metatile'e.
- `/api/health` podaje `render_problem`, a UI pokazuje ostrzeżenie przy silniku `debug` albo
  brakującym rendererze. Domyślny silnik to teraz `maplibre` (także w `config.dev.toml`).
- Pomiar (WSL, Debian 13, amd64, llvmpipe): ok. 10 ms/kafelek 256 px, helper ok. 250 MB RAM.
- Testy: `tests/test_render_maplibre.py` (geometria, resolver, a jeśli jest node i
  `scripts/testdata/tatry.mbtiles`, to prawdziwy render 128/256/512 i zgodność metatile vs pojedynczy kafelek).
- Profile `classic`/`tourist`/`custom`: `ele` zaokrąglane do pełnych metrów (float32 w MVT dawał
  „1205.699951171875 m”).

**Wielowątkowy render** (`render/pool.py`): `worker_threads` wątków, każdy z własnym silnikiem (helper + Xvfb),
pobiera całe metatile ze wspólnej kolejki. Limit: 8 silników i ok. 400 MB wolnego RAM na każdy. Silniki otwierane
po kolei (równoległe `xvfb-run -a` może się ścigać o numer ekranu). Pomiar (WSL, 16 rdzeni, 2048 kafelków z16,
classic, PNG 256): 1 → 10–13 ms/kafelek, 4–8 → ok. 3,7 ms, 12 → 4,4–4,8 ms. Osobne procesy zamiast wątków dały
tylko ok. 3,0 ms przy 8. Testy: `tests/test_render_pool.py`. Niesprawdzone na RPi.

**Następne kroki:**

1. **M0.5 na RPi (arm64):** `make renderer` + `pytest tests/test_render_maplibre.py`, pomiar czasu/RAM.
   Sprawdzić, czy binarka arm64 też wymaga libpng 1.6.43.
2. Poligony mórz dla tilemakera (konfiguracja `config-openmaptiles.json` +
   shapefile).
3. Zapisywanie i wczytywanie nazwanych zaznaczeń w UI (API już jest).

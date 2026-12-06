# Uitzichtkaart

Webapp om op een 3D-kaart te zien vanaf welke plekken een doel zichtbaar is (of wat je vanaf een standplaats ziet), rekening houdend met terrein, bos, gebouwen, masten en de kromming van de aarde.

## Starten

```powershell
.\start.ps1
```

Dat start `python -m http.server` op poort 8765 en opent http://localhost:8765/. Een webserver is nodig omdat de pagina tegels en bosdata van andere sites haalt; als `file://` werkt dat niet overal.

## Verbinding (grondstation ↔ drone)

In de modus **Verbinding** kies je grondstation A (antennehoogte in m) en de plek van drone B, met een vlieghoogte
tot 14.500 ft, in voet of meter, boven de grond (AGL) of boven zeeniveau (AMSL). Je krijgt: vrij zicht ja/nee
(en waar het blokkeert), het hoogteprofiel met terrein, bomen en gebouwen/masten (en wat precies blokkeert), afstand en richting (graden en mil), de minimale
vlieghoogte voor zicht (AGL en AMSL), en met een frequentie ook de eerste Fresnelzone (60% vrij) en het
vrije-ruimteverlies. De aardkromming telt mee met k = 4/3. De gele kaart toont waar de drone op de ingestelde hoogte
zicht op A heeft. B moet binnen de straal rond A liggen.

## Gemeten boomhoogtes

Per gebied haal je vooraf echte boomhoogtes op (Meta & WRI, ~1 m, CC BY 4.0):

```powershell
.oomhoogte.ps1 lauterbrunnen "46.58,7.92" 10
```

Dat schrijft `boom/14/{x}/{y}.png` (grijswaarde = hoogte in m, max van 8×8 bronpixels, ~6–7 m per pixel) en `boom/gebieden.json`. De app tekent die gebieden met een groene stippellijn en gebruikt daar de gemeten hoogte; elders valt hij terug op OSM-bos met één vaste hoogte. In de app geeft "Kopieer opdracht" de juiste regel voor het gekozen punt. Een gebied van 20×20 km kost ongeveer 2 minuten en 5 MB.

Waarom vooraf: de bronbestanden staan op AWS zonder CORS, dus een browser mag ze niet rechtstreeks lezen.

## Bronnen

- **Kaart en 3D:** MapLibre GL JS 4.7.1 (jsDelivr), met 3D-terrein en heuvelschaduw.
- **Hoogte (DEM):** Terrarium-tegels van AWS Open Data (`elevation-tiles-prod`), samengesteld uit o.a. SRTM, Copernicus/EU-DEM, en in sommige landen nationale lidar. Analyse op zoom 12–14 (ongeveer 10–30 m per cel).
- **Bos:** OpenStreetMap (`landuse=forest`, `natural=wood`) via de Overpass API, met één instelbare boomhoogte.
- **Gebouwen en masten:** ook uit OpenStreetMap via Overpass: gebouwen, hoogspanningsmasten en -palen, zendmasten, torens, schoorstenen, watertorens, silo's, windturbines en kabelbaanmasten. Hoogte uit de tag `height`, anders uit `building:levels` (3 m per verdieping + 2 m dak), anders een vaste waarde per soort (woonhuis 8 m, kerk 20 m, hoogspanningsmast 35 m, zendmast 40 m, windturbine 150 m). Masten tellen als één massieve rastercel; draden tussen masten tellen niet mee. Gebouwen kleiner dan een rastercel kunnen wegvallen.
- **Overpass-servers:** in Zwitserland eerst `overpass.osm.ch` (snel), daarna `overpass-api.de`, `maps.mail.ru` en nog twee reserves. Lukt geen enkele, dan meldt de app dat bos/gebouwen niet zijn meegeteld (ook in het verbindingsresultaat onder "Meegeteld").
- **Ondergrond:** OpenTopoMap, Esri World Imagery (luchtfoto), OpenStreetMap.
- **Zoeken:** Nominatim (OpenStreetMap). Coördinaten in MGRS (bv. `32T MS 20444 54204`) of graden (`46.5367, 7.9625`) kiezen het punt meteen.
- **MGRS:** npm-pakket `mgrs` 2.1.0 (jsDelivr). Het raster (100 km, 10 km, 1 km of 100 m, afhankelijk van de zoom) wordt zelf uit UTM berekend; labels met lettertypen van demotiles.maplibre.org.

## Hoe de berekening werkt

Rond het gekozen punt wordt een raster gemaakt (straal 1–25 km). Vanaf het punt gaan duizenden stralen naar buiten. Per straal wordt de steilste hoek tot nu toe bijgehouden (terrein plus bomen, min aardkromming met 13% straalbreking). Een cel is zichtbaar als de lijn naar die cel (grond + hoogte) daar niet onder ligt.

Zichtlijnen zijn symmetrisch, dus "vanwaar zie ik het doel" rekent vanaf het doel (op doelhoogte) naar elke cel (op ooghoogte). Bij "standplaats" is het andersom.

Bos telt alleen als obstakel tussen beide punten. Wie aan de bosrand staat, kan dus wel kijken. Wie diep in het bos staat, ziet niets.

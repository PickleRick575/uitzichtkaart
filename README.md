# Uitzichtkaart

Webapp om op een 3D-kaart te zien vanaf welke plekken een doel zichtbaar is (of wat je vanaf een standplaats ziet), rekening houdend met terrein, bos en de kromming van de aarde.

## Starten

```powershell
.\start.ps1
```

Dat start `python -m http.server` op poort 8765 en opent http://localhost:8765/. Een webserver is nodig omdat de pagina tegels en bosdata van andere sites haalt; als `file://` werkt dat niet overal.

## Bronnen

- **Kaart en 3D:** MapLibre GL JS 4.7.1 (jsDelivr), met 3D-terrein en heuvelschaduw.
- **Hoogte (DEM):** Terrarium-tegels van AWS Open Data (`elevation-tiles-prod`), samengesteld uit o.a. SRTM, Copernicus/EU-DEM, en in sommige landen nationale lidar. Analyse op zoom 12–14 (ongeveer 10–30 m per cel).
- **Bos:** OpenStreetMap (`landuse=forest`, `natural=wood`) via de Overpass API, met één instelbare boomhoogte.
- **Ondergrond:** OpenTopoMap, Esri World Imagery (luchtfoto), OpenStreetMap.
- **Zoeken:** Nominatim (OpenStreetMap). Coördinaten in MGRS (bv. `32T MS 20444 54204`) of graden (`46.5367, 7.9625`) kiezen het punt meteen.
- **MGRS:** npm-pakket `mgrs` 2.1.0 (jsDelivr). Het raster (100 km, 10 km, 1 km of 100 m, afhankelijk van de zoom) wordt zelf uit UTM berekend; labels met lettertypen van demotiles.maplibre.org.
- **3D-bomen:** three.js r170 (jsDelivr) als eigen MapLibre-laag: kegelboompjes op het bosraster van de laatste berekening, alleen rond het midden van het beeld vanaf zoom 12,5.

## Hoe de berekening werkt

Rond het gekozen punt wordt een raster gemaakt (straal 1–25 km). Vanaf het punt gaan duizenden stralen naar buiten. Per straal wordt de steilste hoek tot nu toe bijgehouden (terrein plus bomen, min aardkromming met 13% straalbreking). Een cel is zichtbaar als de lijn naar die cel (grond + hoogte) daar niet onder ligt.

Zichtlijnen zijn symmetrisch, dus "vanwaar zie ik het doel" rekent vanaf het doel (op doelhoogte) naar elke cel (op ooghoogte). Bij "standplaats" is het andersom.

Bos telt alleen als obstakel tussen beide punten. Wie aan de bosrand staat, kan dus wel kijken. Wie diep in het bos staat, ziet niets.

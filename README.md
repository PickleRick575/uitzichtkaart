# Dronebereik

Webapp die laat zien of er vrije zichtlijn is van een grondstation (A) naar een drone (B), over terrein, bomen, gebouwen en masten, met de kromming van de aarde. Na de berekening verschijnt onderin een groot hoogteprofiel met de zichtlijn, de Fresnelzone en precies wat er blokkeert.

(Voorheen "Uitzichtkaart", met zichtkaarten voor doel en standplaats. Die zijn eruit gehaald; alleen de verbinding A → drone en de dekkingscirkel rond A zijn gebleven.)

**Online:** https://picklerick575.github.io/uitzichtkaart/ (GitHub Pages). Op de iPhone: open in Safari, dan Deel → Zet op beginscherm.

## Starten

```powershell
.\start.ps1
```

Dat start `python -m http.server` op poort 8765 en opent http://localhost:8765/. Een webserver is nodig omdat de pagina tegels en bosdata van andere sites haalt; als `file://` werkt dat niet overal.

## Gebruik

1. Tik op de kaart voor grondstation A (of ◎ voor je eigen locatie, of typ MGRS/graden in het zoekveld).
2. Tik voor de plek van drone B. De berekening start meteen.
3. Tik opnieuw om B te verplaatsen, of sleep A of B. "Wissel A en B" draait ze om.

Instellingen: antennehoogte A (m), vlieghoogte B tot 14.500 ft (voet of meter, AGL of AMSL), de frequentie en de **boomhoogte** (0–45 m, snelknoppen 10–30 m). De boomhoogte geldt voor bos waar geen gemeten hoogte is (overal buiten de gebieden uit `boomhoogte.ps1`); blokkeren zulke bomen, dan staat er "geschat" bij. Hoogte en frequentie wijzigen rekent direct opnieuw, zonder nieuwe data.

**Dekkingscirkel:** zodra A gekozen is, kleurt de kaart binnen de ingestelde straal (1–20 km, standaard 5) geel waar de drone op de ingestelde hoogte vrij zicht op A heeft, en donker waar niet. Daarvoor tellen terrein, aardkromming, bomen, gebouwen en masten mee (bos en masten in de hele cirkel uit OSM, gebouwen tot 3 km van A: verder weg zijn het er in bebouwd gebied zo veel dat de app op de telefoon vastliep). Hoogte of antenne veranderen rekent de cirkel direct opnieuw. Uit te zetten met "Dekkingscirkel rond A tonen".

Het resultaat onderin toont:
- **oordeel:** vrij zicht, Fresnelzone beperkt, of geblokkeerd door terrein/bomen/een gebouw/een hoogspanningsmast enz., met afstand en hoeveel het boven de zichtlijn uitsteekt;
- **kerncijfers:** afstand, richting (graden en mil), kleinste marge, minimale vlieghoogte van B, benodigde antennehoogte bij A, vrije-ruimteverlies;
- **profiel:** terrein, bomen (groen), gebouwen en masten (donkerrood), de zichtlijn (groen, rood waar iets erdoor steekt), de Fresnelzone (oranje, 60%-grens gestippeld), de mast bij A, de drone bij B en de minimale vlieghoogte. Beweeg of tik in het profiel om de waarden op die plek te zien; een oranje stip toont dezelfde plek op de kaart. **Inzoomen:** scrollwiel, knijpen of de knoppen −/+, slepen schuift, dubbelklik of "Hele lijn" zoomt uit, "Naar de blokkade" springt naar het knelpunt. De hoogte-as past zich aan het zichtbare stuk aan en het stuk zelf staat oranje op de kaart;
- **meegeteld:** welke lagen echt geladen zijn. Lukt de OSM-server niet, dan staat dat er vet bij.

## Hoe de berekening werkt

Rond de lijn A–B wordt een raster gemaakt (zo fijn als de hoogtedata toelaat, tot ~1,6 m per cel; bij lange afstanden grover, maximaal ~2600 cellen per zijde). Langs de lijn wordt elke halve cel de grondhoogte (bilineair), de bolling van de aarde (k = 4/3) en het hoogste obstakel bepaald: gemeten boomhoogte, anders OSM-bos met de ingestelde hoogte, en gebouwen/masten. De zichtlijn is de rechte lijn van de antennetop naar de drone. Obstakels in de eigen cel van A en B tellen niet mee.

## Gemeten boomhoogtes

Per gebied haal je vooraf echte boomhoogtes op (Meta & WRI, ~1 m, CC BY 4.0):

```powershell
.\boomhoogte.ps1 lauterbrunnen "46.58,7.92" 10
```

Dat schrijft `boom/14/{x}/{y}.png` (grijswaarde = hoogte in m, max van 8×8 bronpixels, ~6–7 m per pixel) en `boom/gebieden.json`. De app tekent die gebieden met een groene stippellijn en gebruikt daar de gemeten hoogte; elders valt hij terug op OSM-bos met één vaste hoogte. In de app geeft "Boomhoogtes ophalen" (onder het profiel) de juiste regel voor de lijn A–B. Een gebied van 20×20 km kost ongeveer 2 minuten en 5 MB.

Waarom vooraf: de bronbestanden staan op AWS zonder CORS, dus een browser mag ze niet rechtstreeks lezen.

## Offline pakketten

Met een pakket rekent de app zonder internet: hoogtes en obstakels komen dan van het toestel zelf in plaats van van Mapterhorn en Overpass. Een pakket is een of meer `.pmtiles`-bestanden:

- `<naam>-terrein.pmtiles`: grondhoogte, Terrarium-gecodeerd (512 px), afgerond op 0,25 m;
- `<naam>-obstakels.pmtiles`: gemeten obstakels op ~6 m (pixelzoom 14), rood = hoogte in m, groen = soort (0 bomen, 1 gebouw, 11 onbekend).

Maken (eenmalig `pip install numpy rasterio pmtiles pillow`):

```powershell
python tools\pakket.py utrecht --punt 52.09,5.12 --straal 15
python tools\pakket.py nederland --land NL
```

Bronnen nu: terrein uit Copernicus GLO-30 (30 m, wereldwijd, van AWS Open Data; ook eigen GeoTIFF's zoals AHN, die erover heen gaan) en bomen uit Meta & WRI. De bestanden komen in `pakketten/` (staat niet in git). Een gebied van 15×10 km is ongeveer 3 MB.

In de app: **Offline pakketten → Bestand kiezen** (of een adres invullen). De app bewaart ze in zijn eigen opslag (OPFS; vraagt de browser om ze niet op te ruimen) en tekent hun gebied met een paarse stippellijn. Binnen dat gebied gebruikt hij alleen het pakket; fijner dan het pakket wordt opgeschaald. **Geen internet gebruiken** slaat alle online bronnen over, zodat er bij zwak bereik niet op time-outs gewacht wordt. Ook de app zelf (MapLibre, MGRS, PMTiles en het lettertype staan in `lib/` en `fonts/`) werkt na één bezoek zonder internet.

Nog niet offline: de ondergrondkaart (komt van internet; zonder bereik zie je alleen het reliëf), en gebouwen en masten (die komen nog uit OSM; een pakket met AHN-hoogtes, dat gebouwen meteen meemeet, volgt).

## Bronnen

- **Kaart en 3D:** MapLibre GL JS 4.7.1 (in `lib/`), met 3D-terrein en heuvelschaduw. Offline pakketten via PMTiles 4.5 (`lib/pmtiles.js`).
- **Hoogte (DEM):** Mapterhorn-tegels (Terrarium-codering, 512 px): wereldwijd Copernicus GLO-30, in veel Europese landen fijner uit nationale lidar (Zwitserland tot ~1,6 m). Ontbreekt een fijne tegel, dan wordt de grovere opgeschaald.
- **Bos:** OpenStreetMap (`landuse=forest`, `natural=wood`) via de Overpass API in het hele raster, met één instelbare boomhoogte.
- **Gebouwen en masten:** ook uit OpenStreetMap via Overpass, alleen in een strook van enkele tientallen meters langs de lijn: gebouwen, hoogspanningsmasten en -palen, zendmasten, torens, schoorstenen, watertorens, silo's, windturbines en kabelbaanmasten. Hoogte uit de tag `height`, anders uit `building:levels` (3 m per verdieping + 2 m dak), anders een vaste waarde per soort (woonhuis 8 m, kerk 20 m, hoogspanningsmast 35 m, zendmast 40 m, windturbine 150 m). Masten tellen als één massieve rastercel; draden tussen masten tellen niet mee. Gebouwen kleiner dan een rastercel kunnen wegvallen.
- **Overpass-servers:** in Zwitserland eerst `overpass.osm.ch` (snel), daarna `overpass-api.de`, `maps.mail.ru` en nog twee reserves. Lukt geen enkele, dan meldt de app dat bos/gebouwen niet zijn meegeteld (onder "Meegeteld" in het resultaat).
- **Ondergrond:** OpenTopoMap, Esri World Imagery (luchtfoto), OpenStreetMap.
- **Zoeken:** Nominatim (OpenStreetMap). Coördinaten in MGRS (bv. `32T MS 20444 54204`) of graden (`46.5367, 7.9625`) kiezen het punt meteen.
- **MGRS:** npm-pakket `mgrs` 2.1.0 (in `lib/`). Het raster (100 km, 10 km, 1 km of 100 m, afhankelijk van de zoom) wordt zelf uit UTM berekend; labels in Noto Sans Medium (`fonts/`, SIL Open Font License, uit protomaps/basemaps-assets).

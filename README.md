# Natmaaien Editor (QGIS-plugin)

Eén paneel om slootdelen te bewerken voor een bestek natmaaien.

## Wat het doet
- Selecteren op de kaart (Ctrl+klik voegt toe), zoeken op Nr.
- Snelknoppen: Rijdend, Varend, Handmatig, Afvoer ja/nee, Particulier/Openbaar.
- Kenmerken invullen voor de hele selectie (maaimethode, bereikbaarheid, afvoer, afspraak, maaizijde, kenmerk, opmerking).
- Knippen op een klikpunt (S010 → S010a + S010b), lengte wordt herberekend.
- Samenvoegen van geselecteerde slootdelen, met keuze van welk deel Nr en gegevens blijven.
- Nieuwe sloot tekenen (snapt aan bestaande lijnen), krijgt het eerstvolgende vrije Nr.
- Nr wijzigen en verwijderen. Alles via de QGIS-bewerkingsmodus: Ctrl+Z werkt tot je opslaat.

## Verwachte velden
`Nr`, `maaimethode`, `bereikbaar`, `afvoer`, `lengte_m` (optioneel: `afspraak`, `afspr_kenm`, `maaizijde`, `opmerking`, `berm_m`).

## Installeren
Plugins → Plugins beheren en installeren → Installeren vanuit ZIP.

## Licentie
GPL-2.0-or-later, zie LICENSE.

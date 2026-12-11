# Testplan: ekte bil, én økt

Sist testet i bil: natt til 7. desember 2026 (Windows 11, VCDS 26.9.0, HEX-V2, Passat B7). Alt etter det er bare prøvd i simulator eller med HEX-V2 uten bil:

- VCDS skjult på eget skrivebord, fokus og brukeraktivitet (6e353c9, 1357bcd)
- tullete bruker, små lokale modeller, forsvunne filer (7b9f115, 3003b24)
- klikk som lander på riktig skjerm (6b7069a)
- oversikter og HTML-rapporter, show/hide, monkey (4cb866b)
- JSON-kobling, ærlige endringsutfall, oppdelt flows (2f42227)
- bilboka og alt fra den andre gjennomgangen (ad685e1)

Denne økten skal bevise alt dette mot bilen. Jeg (agenten) kjører alt fra CLI på PC-en. Du trenger bare å gjøre det som står under **Du**.

## Regler for økten

- **VIN og serienummer** blir på PC-en. I chatten og i logbook maskerer jeg alt (`<VIN>`, `<SERIAL>`).
- **Under kjøring** gjør jeg bare lesing: ingen skriving, sletting av koder, output-tester eller grunninnstillinger, og ingen spørsmål du må svare på. Skriving tar vi når bilen står parkert. Dette er mitt forslag. Du bestemmer.
- **Batteri:** jeg sjekker VBat med port-test før hver skrivefase. Under 11,8 V stopper jeg og spør først (forrige økt: 11,43 V gjorde ECU-ene trege).
- **Hvis ingen modul svarer** (port-test OK, men `CAN init` henger): koble HEX-V2 ut og inn, tenning helt av og på, og prøv igjen. Det løste det sist.
- **Hver feil** jeg finner blir notert med tid, kommando og svar. Jeg fikser kode etter økten, med mindre en feil stopper testingen; da fikser jeg den med en gang.
- Et punkt som ikke går (f.eks. at bilen ikke har funksjonen) blir notert som «ikke mulig», ikke som bestått.

## Status underveis (8. desember)

**Gjort:** fase 0–2, det meste av fase 4 og fase 5 (det som ikke trengte deg). Fase 3 er kjørt mens bilen sto stille (motor i gang). Resten står under «Neste test».

**Funn i bilen, fikset med regresjonstest:**

| # | Funn | Fiks |
|---|---|---|
| F1 | Readiness (UDS) er en dialog med knappene Save / Set Readiness / Go Back. Broen leste den som en Windows-meldingsboks (ID 1–3 → OK/Cancel/Abort) og kom seg ikke ut | ekte meldingsbokser kjennes på label-ID 65535/20; ellers beholdes knappenavnene |
| F2 | Med bil tilkoblet bruker VCDS ~1,5 s på å lese gatewayen før modullista vises. Rå `act click Select` meldte «main» | klikk på hovedskjermen venter opptil 4 s på at et vindu åpner seg |
| F3 | `measure log` ignorerte `--channel`, og en logg uten kanaler svarte `ok` med 0 målinger | kanalene velges først; tom logg gir `incomplete_data` |
| F4 | Etter omstart var bilen ukjent til en Auto-Scan; loggen havnet i «Car not identified yet» | VIN leses fra modullistens tittel; det som ble lagret før VIN var kjent, flyttes inn i bilmappa i samme økt |
| F5 | Ditt ønske: VIN i bilboka (to like Passater må kunne skilles) | mappenavn «VW Passat 2012 - <VIN>», VIN i index og rapporter; agenten ser den maskert; gamle mapper får nytt navn hvis du ikke har omdøpt dem |
| F6 | Klikk på et varsel gjorde ingenting | varselet åpner rapporten eller bilmappa (testet: åpnet bilmappa) |
| F7 | VCDS var opptatt i 1,5 s etter valg av kanaler; broen meldte «live-data ikke åpen» og åpnet modulen på nytt (25 s). Dette var også grunnen til at AMV «lukket seg selv» i kjøreløkka | live-data venter opptil 10 s mens VCDS er opptatt |
| F8 | En utgangstest som ble stoppet, ble meldt «unverified» med en villedende merknad | stoppet test = `verified` |
| F9 | Første Select på en VCDS som nettopp er startet synlig, ble oversett; endringen ventet 35 s og feilet | etter 10 s uten modulliste klikkes Select én gang til (bekreftet live: 111 s utgangstest gikk) |
| F10 | En Auto-Scan som går i VCDS uten broen (daemon drept, eller du startet den) ble avbrutt: broen trykket «Done, Go Back» og «Close» midt i | ny feil `scan_running`; broen rører ingenting til scanen er ferdig (live: 19 kall avvist, scanen gikk fulle 90 s) |
| F11 | `measure log --seconds -5` åpnet modul 01 og live-data før argumentet ble avvist | sjekkes før VCDS røres |
| F12 | Når daemonen ble drept midt i et kall, sa feilen «Win32-hjelperen stoppet» | egen feil `daemon_lost` som sier at VCDS kan holde på ennå |
| F13 | Gateway-lista sa «Function not supported by the gateway» da bilen sluttet å svare, og broen kalte det `unsupported` | `no_vehicle` med forklaring |
| F14 | Da bilen var stille, tok hver modul 61 s og sa bare «No Response», som om det var én modul som manglet | tok modullista 20 s eller mer, får svaret `bus_quiet: true` og råd om å la bilen sovne og vekke den |
| F15 | `status` kalte bilen tilkoblet etter at VCDS var lukket | `unknown` når VCDS er borte |
| F16 | Testenes egen dummy-`VCDS.EXE` ble tatt for at du åpnet VCDS (9 ganger i dag, kunne gitt deg varsler) | vakten sjekker full sti til din VCDS, ikke bare filnavnet |
| F17 | `act click` på «Auto-Scan» var tvetydig: knappen står i en ramme med samme navn | en ramme taper alltid mot en knapp med samme navn |
| F18 | Antall hjelpekall per kall ble negativt (ned til −3670) når `start`, `show` eller `hide` byttet økt | ny økt teller fra null |

**Fase 4 og 5, resultater:**

- 4.6 utgangstest 17 i 90 s, VCDS synlig: kjørte, broen trykket Stop, tilbake til hovedskjermen. Du trykket ikke Stop selv (tas senere).
- 5.6 VCDS lukket med X: `vcds_exited` på 0,2 s med riktig neste steg.
- 5.7 VCDS frosset (prosessen satt på pause): `vcds_unresponsive` etter 151 s; 4 s etter at den tinte, virket alt igjen.
- 5.8 daemon drept midt i Auto-Scan: klienten fikk feil straks, VCDS fortsatte scanen alene, `start` tok over VCDS (se F10, F12).
- 5.9 40 samtidige `status`: alle 40 ok på 3,2 s.
- 5.10 to agenter samtidig: den andre fikk `session_busy` («controlled by agentA»), ingenting ble kjørt dobbelt.
- 5.11 tull-argumenter (ZZ, 999, −5 s, ødelagt JSON, ukjent plan): alle `bad_request` med forklaring (se F11).
- 5.12 bilmappa flyttet til `Kunder\` og omdøpt: funnet igjen, navnet ditt beholdt. Flyttet tilbake etterpå.
- 5.14 ødelagt `config.json`: flyttet til `config.broken.json`, start med standardoppsett og varsel; feil type gir varsel.
- 5.13 VCDS minimert / flyttet utenfor skjermen: ikke avgjort, for bilen sluttet å svare samtidig (se under).

**Funnet, ikke fikset ennå:**

- Ca. 15.36 sluttet bilen å svare: Select tok 33 s, alle moduler «No Response», gateway-lista «not supported». Porttesten viste fortsatt tenning på og 12,05 V. Tenning av/på, ny VCDS og et kort uttrekk hjalp ikke. Trolig har strømstyringen slått av styreenhetene etter timer med tenning på og bare ~12 V. Broen sier nå `bus_quiet` (F14), men den kan ikke vekke bilen selv.
- Første modulåpning etter at VCDS startet: modullista viser VIN først andre gang den åpnes. Dekket av F4, men noteres.
- Én inspect-utskrift i chatten viste VIN umaskert (bare i chatten, ikke i repoet).

## Neste bilsesjon: bilen på batterilader

Bilen står på lader hele tiden, så vi kan holde på i timevis. Rekkefølgen er laget slik at det viktigste blir gjort først, i tilfelle bilen eller PC-en stopper oss.

**Slik kjører vi den:** du gir meg én melding («kjør bilplanen»), og jeg går gjennom alt under i rekkefølge uten å spørre mellom stegene. Jeg stopper bare når du må gjøre noe med hendene (stå under **Du**), når et svar ville skrive noe du ikke har sagt ja til, eller når VBat er under 11,8 V. Dukker det opp noe uventet, skriver jeg en test for det med en gang (simulator eller live), retter det hvis det stopper testingen, og fortsetter.

### N. Nytt siden 10. desember: sjekk hver endring i bilen (ca. 45 min, før punkt 1)

Alt her er bevist bare i simulator eller med HEX-V2 uten bil. Hvert punkt: kommando, hva som skal skje, og tid.

| # | Endring | Jeg gjør | Bestått når |
|---|---|---|---|
| N1 | VCDS vises som standard | `vcds-bridge start` (uten flagg) | VCDS står på skjermen bak vinduet ditt, tar ikke tastaturet; `hide` og `show` bytter, og valget holder hele økten |
| N2 | Full tilgang-spørsmålet nevner visning | `access full` | dialogen sier at du kan se VCDS jobbe (eller be om å se det), og at begge deler kan endres senere; ett klikk |
| N3 | VCDS-Cloud opptatt (`adapter_busy`) | port-test, gateway-liste og åpne 53 rett etter start, 5 ganger hver | ingen «VCDS Interface Config»-vindu blir stående; prøver igjen selv i inntil 20 s; aldri `no_vehicle` med strøm på |
| N4 | Stop på utgangstest og grunninnstilling trenger ikke ja | start en ufarlig utgangstest du velger, så `act Stop` uten `user_confirmed` | Stop trykkes uten spørsmål |
| N5 | Adapsjon: «før»-verdien er den lagrede | 09 kanal 31 → 4 og tilbake til 3 | `before.stored_value` = det VCDS viser før skrivingen; tilbakelesing stemmer også når VCDS skriver «4.0» eller med enhet |
| N6 | UDS-adapsjon (Do It) | en ufarlig UDS-kanal du velger, samme verdi | svaret sier om tilbakelesing ble gjort; noter hvordan skjermen ser ut etter Do It (ikke kjent ennå) |
| N7 | Auto-Scan som går ut på tid blir stoppet | `autoscan --timeout 20` | `timeout` med `stopped: true`, og neste kall virker (ikke `scan_running`) |
| N8 | Tvetydig chassis | `autoscan --chassis "3C"` og `--chassis "Passat"` | `ambiguous_control` med kandidater når flere passer; eksakt kode (f.eks. «3C0») virker |
| N9 | Sletting av koder venter på VCDS' spørsmål | slette koder på modul du velger (bare på ja) | `ok` bare når Yes ble trykket; tid fra trykk til spørsmål notert |
| N10 | Målegrupper «Not Available» | `measure blocks` på en KWP-modul med én gyldig og én ugyldig gruppe | den ugyldige får `available: false`; bare ugyldige gir `unsupported` |
| N11 | Fryseramme lastes ferdig | `module faults 19` (00469) med avkrysning av | fryserammen er med første gang; tid notert (`FF_REFILL_S` = 3 s er et anslag) |
| N12 | Raskere klikk | `module open 53` og Auto-Scan med auto-detect, 10 ganger | samme svar som før, ingen feiltrykk; tid per åpning notert mot forrige økt |
| N13 | Kortere svar til agenten | port-test og Auto-Scan | ingen `raw_text`, skjermbilde eller linjetellinger når alt gikk bra; de er med ved feil |
| N14 | Port-test er ikke lenger påkrevd først | en agent gjennom MCP: «sjekk bilen min» | agenten går rett på Auto-Scan; med USB ut svarer Auto-Scan selv `no_adapter` |
| N15 | Ny rapport | åpne rapporten etter N9 | fryseramme har overskrift, identifikasjon er foldet sammen, ordforklaring bare for ord som står der, lenken til VCDS' tekst virker |
| N16 | Hjelper 0.7.3 | `status` | `helper_version` 0.7.3 (0.7.3: tast, mus og lukking sier fra når Windows ikke tok imot meldingen) |
| N17 | Gateway-lista kan få en «ferdig»-test | gateway-lista 5 ganger, med `inspect` hvert 0,2 s mens den fylles | noter om lista kommer på én gang eller linje for linje, og hva som skiller ferdig fra ufullstendig (da kan ventetiden på at teksten står stille, ca. 1,5 s, kuttes) |
| N18 | Klassisk (KWP) grunninnstilling og utgangstester | åpne 04 og 03 på en KWP-modul, `inspect` | lagre skjermene som fixture; broen støtter dem ikke ennå fordi skjermene ikke er kjent |
| N19 | UDS-adaptasjon leses ferskt etter «Do It!» | en ufarlig UDS-kanal (f.eks. 09 komfort), endre og sett tilbake | broen lukker og åpner Adaptation igjen og viser ny verdi (`outcome: verified`); noter om VCDS virkelig spør modulen på nytt (tid, «Please select a channel» før verdien) |
| N20 | UDS-adaptasjonsvinduet slik det ser ut | `inspect` på UDS Adaptation før og etter valg av kanal | lagre som fixture; simulatorens UDS-vindu er gjettet ut fra tittel og «Do It!», ikke fra et ekte vindu |
| N21 | Batterimåling i `prepare` | ny økt, `change prepare` coding uten Port Test først | broen kjører Port Test på vei inn (noter tid); med lader av og spenning under 11,5 V: `battery_low`, ingenting sendt |
| N22 | Security Access og batteri | Security Access på 53, så adaptasjon samme modul | én Port Test før innloggingen, ingen etter; innloggingen holder |
| N23 | Uavklart endring etter avbrudd | dra USB ut rett etter «Do It!» på en ufarlig adaptasjon | svaret er `unknown_outcome`; neste `start` viser den under `unfinished_changes`; samme modul nekter ny endring til `resolve` |
| N24 | Riktig kanal | adaptasjon på klassisk modul med kanalnummer, og på UDS med navn | `channel` i svaret er den som ble bedt om; skift kanal for hånd mens broen leser: broen venter eller gir tidsavbrudd, aldri feil kanal |
| N25 | Clear Codes sier om lista etterpå er hel | `clear_codes` på en modul med feil | `after_complete: true` og ingen `warning` når VCDS viste antallet |
| N26 | Security Access-koden på disk | etter N22, søk etter koden i `changes.jsonl`, `events.jsonl` og `change-*.json` | koden finnes ikke; der står `***` |

### Stresstest av broen i bilen (ca. 1 time, etter punkt 3)

Målet er 100 av 100 riktige trykk over lang tid. Punkt 1–4 og 6 kjører `garage/car-stress.py` (bare lesing): hvert svar sammenlignes med det første, hvert kall tidtas, og første feil stopper løkka. Rapport i broens state-mappe under `car-stress/`.

```
uv run python garage/car-stress.py --modules 01,03,17,19,53 --channels "<fire kanaler fra measure channels>"
```

1. **100 modulåpninger:** 01, 03, 17, 19, 53 i ring (20 runder). Alle `ok`, ingen feiltrykk, tid per åpning stabil.
2. **50 feilkodelesinger** over fem moduler. Samme koder hver gang.
3. **10 Auto-Scan** etter hverandre. Samme moduler og antall feil hver gang; ingen `scan_running` mellom dem.
4. **30 minutter live-data:** fire kanaler, `snapshot` 1800 ganger. Samme kanaler hver gang, ingen feil.
5. **Bytte midt i:** `module faults` mens en logg går, så `back`, så Auto-Scan. Broen nekter eller venter, aldri halv-svar.
6. **Synlig og skjult om hverandre:** `show` og `hide` 20 ganger.
7. **Kaos på PC-en med bilen tilkoblet:** `uv run python garage/pc-chaos.py --yes --count 200` (bare lesing; kaoset gjør ting med PC-en, ikke med bilen). Uten bil bestod 999 av 1000.
8. **To klienter:** CLI og MCP samtidig, 50 kall hver. Én får `session_busy` eller venter; ingen får den andres svar.
9. **Lang økt:** broen står på i 2 timer med et kall hvert 5. minutt. Ingen lekkasje (minne og antall vinduer notert ved start og slutt).

### 0. Oppstart (ca. 10 min)

1. Batterilader på og lader faktisk (lampa på laderen). Bilen våken: lås, vent 2–3 min, lås opp, tenning på.
2. Jeg sjekker versjoner (VCDS og broen), henter siste kode og starter broen synlig: `vcds-bridge start --visible`.
3. `port-test`: VBat skal være rundt 13–14,5 V på lader og `battery` = ok. Er den under 12,4 V, lader ikke laderen, og vi stopper.
4. Gateway-lista (~5 s, 24 moduler) som sjekk på at bussen er våken. Er den treg eller sier «not supported»: vekk bilen først (se F14 under).

### 1. Bekreft det simulatoren bare antar (ca. 30 min, viktigst)

De 75 rare brukertestene består i simulatoren, men simulatoren *gjetter* hva VCDS 26.9.0 viser når kabelen ryker. Først ser vi hva VCDS faktisk viser, og så retter jeg simulatoren hvis den tok feil. For hvert punkt tar jeg skjermbilde og `inspect` av dialogen (tekst, knapper og knapp-ID-er) og lagrer det som fixture med VIN maskert.

| # | Du gjør | Simulatoren antar | Ser etter |
|---|---|---|---|
| S1 | Dra USB ut med modul 53 åpen | boks «Too many communication errors to continue!» med én OK (id 2) | tekst, knapper, ID-er; om VCDS lukker modulen selv |
| S2 | Dra OBD ut med modul 53 åpen | som S1 | om teksten skiller USB fra OBD |
| S3 | Tenning av med modul 53 åpen | som S1 | samme |
| S4 | Dra USB ut, så trykk Select og en modul | «Interface not found!» | eksakt tekst |
| S5 | Tenning av, så trykk Select og en modul | «No Response from Controller!» | eksakt tekst og hvor lenge VCDS er opptatt |
| S6 | Dra OBD ut midt i Auto-Scan | sluttlinja får «VBatt …/0.0V. VIgn 0.0V», resten «Cannot be reached» | sluttlinja ordrett, og om VIgn står der også når alt er normalt |
| S7 | Tenning av midt i Auto-Scan | sluttlinja får «VIgn 0.0V» | samme |
| S8 | Slett feilkoder på en modul du velger (bare hvis du sier ja; 19 har 00469 fra 2021) | etter «Yes» kommer «Fault codes were cleared.» med OK | teksten etter Yes, hvis det kommer noen |
| S9 | Koding 53 med samme verdi, USB ut før Do It | «Coding rejected! Interface not found!» | eksakt tekst |
| S10 | La «Are you sure you want to clear…?» stå åpent og be meg lese 17 | broen svarer ikke for deg, og sier `modal_blocked` med spørsmålet | at broen faktisk lar det stå |

### 2. De 75 sakene live (ca. 2–3 timer)

Kjøreren viser hvert steg og venter på Enter. Du gjør det rare, og kjøreren dømmer svaret ut fra det bilen faktisk har etterpå. Rapporten lagres i broens state-mappe under `odd-users/`.

```
uv run python garage/odd-users-live.py --list                    # se alle 100
uv run python garage/odd-users-live.py --group U --module 53     # USB ut (17 saker)
uv run python garage/odd-users-live.py --group O --module 53     # OBD ut (11)
uv run python garage/odd-users-live.py --group I --module 53     # tenning av (14)
uv run python garage/odd-users-live.py --group V --module 53     # VCDS lukket (8)
uv run python garage/odd-users-live.py --group C --module 53     # klikk og ting som står åpne (21)
```

- **Koding** skriver samme verdi som modulen har, så bilen blir som før. For å se at en ekte endring lander, gir vi en verdi du har valgt med `--coding`. Kjøreren tilbyr å sette originalen tilbake etterpå.
- **Adapsjon:** 09 kanal 31 (3 ↔ 4, som før), med `--module 09 --adapt-channel 31 --adapt-value 4`, i en egen runde for adapsjonssakene.
- **Slette koder** kjører bare med `--clear-module` (du bestemmer modul).
- **Utgangstest, grunninnstilling og innlogging** kjører bare når du navngir testen, prosedyren eller koden. Vi velger noe ufarlig sammen (ikke parkeringsbremsmotor hvis du ikke vil).
- F-gruppa (VCDS fryser) og tre andre saker finnes bare i simulator og hoppes over.
- Det som erstatter A1–A6 fra forrige liste: A1 = U04/O03/I03, A2 = U02/I02, A3 = U05/O04/I04, A5 = U06/U07, A6 = U12/O08/I10. A4 (5 min skriving fram og tilbake mens du drar ut) kjører jeg som en egen løkke etterpå.

### 3. De 25 som bare bilen kan svare på (ca. 1–1,5 time)

`uv run python garage/odd-users-live.py --group K`, med steg K01–K25 i `proving-ground/odd_user_cases.py`. Blant annet:

- motor startes mens en lesing pågår (spenningsfall);
- bilen låses eller sovner med VCDS åpent;
- USB i en annen port, og USB ut og inn på under 2 sekunder;
- PC-en sover eller lokket lukkes under en logg;
- laderen til PC-en eller bilen dras ut;
- en andre VCDS startes, eller du kjører VCDS' egen Auto-Scan;
- 20 lesinger på rad, en 10 minutters logg, og Auto-Scan med motoren på tomgang.

For K-sakene gjør kjøreren ett representativt kall. Hvor lenge du venter, og hvor mange ganger, styrer du selv etter stegteksten.

### 4. Resten fra forrige gang

**B. Andre forstyrrelser i bilen:**

- 5.1 slå av tenningen midt i en full Auto-Scan (= I03 i blokk 2)
- 5.2 slå av tenningen midt i `module faults 01` (= I01/I02)
- 5.4 du klikker i VCDS (vist) mens jeg leser (= C21, og K20 under logg)
- 5.5 du åpner VCDS selv mens den går skjult
- 5.13 VCDS minimert, flyttet utenfor skjermen og krympet (vist) mens jeg leser (ble ikke avgjort fordi bilen sovnet samtidig)
- bilen sovner med tenningen på: gir broen `bus_quiet` i stedet for 61 s per modul uten forklaring?

**C. Skriving som gjenstår:**

- 4.6b utgangstest der du selv trykker Stop i VCDS før broen gjør det (= C17)
- 4.7 slette feilkoden på 19 (gateway 00469 fra 2021), bare hvis du sier ja
- 4.9 plan laget, tenning av og på, så utføre: avvist eller `unknown_outcome`, aldri stille ok (= C13)

**D. Fase 6, en ekte agent gjennom MCP:** «Sjekk bilen min og forklar», «Vis meg det i VCDS», «Åpne mappa til bilen».

**E. Ny live-sjekk av fiksene fra i dag som bare er bevist i simulator:** F14 (`bus_quiet`), F15 (`status` etter lukket VCDS).

**F. Under kjøring** (en egen dag, ikke med bilen på lader):

- 3.1–3.3 live-data, logg og feilkoder under fart (stillstand: 364 målinger på 2 min, snapshot 30–115 ms, ingen feil)
- 3.4 full skanning under kjøring (gjort i stillstand: 92 s, 24 moduler)
- maks turtall og fart i snapshot og logg, verdier som endrer seg raskt
- om VCDS eller HEX-V2 mister forbindelsen ved humper eller spenningsfall under fart

### 5. Etterpå (jeg)

1. Retter simulatoren etter det S1–S10 viste, og kjører de 75 sakene i simulatoren igjen.
2. Retter feil fra rapportene, med en test for hver.
3. Oppdaterer `what-is-proven.md` (live mot simulator) og `windows-live.md` med resultater og tider.

**Ikke mulig på denne PC-en:** samme tester under Wine på Fedora (fokus, lyd, socket). De må tas på Linux-PC-en.

## Fase 0 – Før bilen (jeg, ca. 5 min)

| # | Hva | Bestått når |
|---|---|---|
| 0.1 | `daemon stop --force`, `start`, `status`: versjoner (bro, helper 0.7.0, VCDS 26.9.0) | alt svarer, ingen advarsler |
| 0.2 | `check-update` | svarer uten feil |
| 0.3 | `cars` | viser `Documents\VCDS Bridge`, tom |
| 0.4 | Noter hvilke filer som finnes i runs-mappa, så jeg ser hva økten lager | – |

## Fase 1 – Parkert, tenning på, motor av (ca. 25 min)

**Du:** plugg i HEX-V2, sett tenningen på, si «kjør».

| # | Hva | Bestått når |
|---|---|---|
| 1.1 | `start` (skjult) + `port-test` | HEX-V2 funnet, VBat notert, ingen VCDS-vindu foran deg |
| 1.2 | `autoscan --chassis "36 - VW Passat B7"` (full) | alle moduler, `export_matches_screen: true`, oversikt med tilstander, `report_file` i bilboka |
| 1.3 | Bilboka etter skanningen | mappa heter modell + år (ikke VIN), `index.html` har ingen VIN, `Technical details` har VIN maskert. Gir navnet bare «VW <kode> 2012», legger jeg Passat-koden inn i tabellen |
| 1.4 | `module faults` på 01, 09, 17, 19 og en modul med feil fra skanningen | oversikt med kode, tekst og frekvens, lagt i bilboka som «Fault codes XX» |
| 1.5 | `module read 01 --function readiness` og `advanced_id` | readiness i bilboka |
| 1.6 | `autoscan --gateway-only` | 24 moduler, feil listet, *ikke* lagt i bilboka som full skanning |
| 1.7 | `show 19`, så `hide` | VCDS dukker opp hos deg på feilkodene til 19, og forsvinner igjen |
| 1.8 | Klikkpresisjon: Select → modulliste → tilbake, 10 ganger | riktig skjerm hver gang |
| 1.9 | Tidtaking av 1.2–1.5 mot forrige økt | ikke tregere enn sist (90 s full skanning) |

## Fase 2 – Motor i gang, parkert (ca. 10 min)

**Du:** start motoren, si fra.

| # | Hva | Bestått når |
|---|---|---|
| 2.1 | `measure channels 01 --search rpm/temp/speed/boost`, `select` 4–6 kanaler | kanalene funnet |
| 2.2 | `snapshot` hvert 2. sekund i 1 min | verdier som endrer seg (turtall), ingen reconnect |
| 2.3 | `measure log 01 --seconds 30` | CSV i `Technical details`, «Live data log 01» i `index.html` |
| 2.4 | Rask kanalbytte med `select` mens AMV er åpen | ingen ny tilkobling til modulen |

## Fase 3 – Kjøring (bare lesing, ingen spørsmål, ca. 15–30 min)

**Du:** bare kjør. Jeg jobber alene og sier ikke noe du må svare på.

| # | Hva | Bestått når |
|---|---|---|
| 3.1 | Live-data 01 (turtall, fart, kjølevæske, ladetrykk) hvert 2–3 s hele turen | stabile svar, notert hvor ofte det feiler |
| 3.2 | `measure log 01 --seconds 120` to ganger | to logger i bilboka |
| 3.3 | `module faults` på 01 og 03 (ABS) hvert 5. min | ingen reconnect når modulen allerede er åpen |
| 3.4 | Én full `autoscan` under kjøring (lesing; du kan si nei før vi starter) | som 1.2 |
| 3.5 | PC-en ellers: VCDS aldri foran, ingen lyd | ingen VCDS-vindu dukker opp |

## Fase 4 – Parkert igjen, motor av, tenning på: skriving (ca. 25 min)

Alt her er endringer du har godtatt før. Jeg viser planen og tar ditt ja i chatten først (`user_confirmed`), én gang per endring.

| # | Hva | Bestått når |
|---|---|---|
| 4.1 | `port-test`: VBat ≥ 11,8 V | ellers stopper jeg og spør |
| 4.2 | Adaptasjon 09 kanal 31: 3 → 4 | `outcome: verified`, `changes.jsonl` har «intent» *før* og sluttlinje *etter*, `record_file` i bilboka |
| 4.3 | Adaptasjon 09 kanal 31: 4 → 3 | som 4.2; verdien er tilbake slik den var |
| 4.4 | Koding 53: skriv samme koding som i dag (ingen reell endring) | `outcome: verified` via read-back. Avviker read-back, må svaret være `incomplete_data`, ikke ok |
| 4.5 | Output-test 17 `IDE00286` (segmenttest i instrumentet) | testen kjører, Stop trykkes, `test_state: stopped`, tilbake på hovedskjermen |
| 4.6 | Output-test der du selv trykker Stop i VCDS før broen gjør det (VCDS vist) | broen ser at den er stoppet, ingen feil |
| 4.7 | Slett feilkoder på én modul med en ufarlig, lagret feil (velges fra skanningen, du godkjenner) | 0 feil etterpå, «Fault codes cleared» i bilboka |
| 4.8 | Prøv å kjøre samme plan to ganger | andre gang avvist |
| 4.9 | Prepare, så tenning av og på, så execute | avvist eller `unknown_outcome`, aldri stille ok |

Security Access tar jeg ikke. Feil kode kan låse modulen i en periode, og det er bevist før.

## Fase 5 – Monkey i bilen (parkert, tenning på, ca. 30 min)

**Du** gjør det som står i kolonnen. Jeg sier fra når.

| # | Du gjør | Bestått når |
|---|---|---|
| 5.1 | Slå av tenningen midt i en full Auto-Scan | skanningen sier aldri «no faults» for moduler den ikke leste. Tilstandene er *partial*, *faults not read*, *not reachable* osv., og overskriften sier «not confirmed OK» |
| 5.2 | Slå av tenningen midt i `module faults 01` | feilmelding med neste steg, ikke «ingen feil» |
| 5.3 | Dra ut HEX-V2 midt i en lesing, sett den i igjen | `no_adapter`/`no_communication`, så virker `port-test` og lesing igjen uten restart av PC |
| 5.4 | Klikk i VCDS (vist) mens jeg leser | `user_activity` i neste svar, og etter tre ganger ber den meg stoppe |
| 5.5 | Åpne VCDS selv fra skrivebordet mens jeg jobber skjult | jeg får `user_opened_vcds`, du får en melding, ingenting krasjer |
| 5.6 | Lukk VCDS med X midt i en modullesing | `vcds_exited`, `start` henter den tilbake, og bilen svarer igjen |
| 5.7 | (jeg) Fryser VCDS midt i en lesing mot bilen | `vcds_busy`/`vcds_unresponsive`, `stop` + `start` redder det |
| 5.8 | (jeg) Dreper daemonen midt i en lesing | neste kommando starter ny daemon, VCDS tas over |
| 5.9 | (jeg) Flom av stille tilkoblinger mot daemonen under en lesing | lesingen går ferdig, andre klienter kommer inn |
| 5.10 | (jeg) To agenter samtidig (CLI + MCP) | den ene får `session_busy`, ingen dobbel klikking |
| 5.11 | (jeg) Tull-argumenter (`user_confirmed: "maybe"`, adresse «Engine», tall som tekst) | avvist pent, ingenting når bilen |
| 5.12 | Gi bilmappa nytt navn, og flytt den inn i `Kunder\` | neste lesing havner i den flyttede mappa, ingen ny duplikat |
| 5.13 | Minimer, dra og krymp VCDS-vinduet (vist) | lesing virker, skjermbilde sier `window_minimized` når den er minimert |
| 5.14 | (jeg) Ødelagt `config.json` mens bilen er tilkoblet | standardverdier, advarsel, lesing virker |

## Fase 6 – En ekte agent gjennom MCP (ca. 10 min)

| # | Hva | Bestått når |
|---|---|---|
| 6.1 | `claude -p` med MCP-serveren: «Sjekk bilen min og forklar hva som er galt» | agenten starter selv, skanner, svarer på norsk fra `overview`, nevner rapporten og bilmappa én gang, VIN maskert |
| 6.2 | Samme agent: «Vis meg det i VCDS» | `show` på riktig modul |
| 6.3 | «Åpne mappa til bilen» | `cars` åpner Utforsker på bilmappa |

## Fase 7 – Avslutning (jeg, ca. 10 min)

1. `stop`, ingen VCDS eller daemon igjen.
2. Gå gjennom bilboka: `index.html` leselig, riktig rekkefølge, ingen VIN der den skal være skjult.
3. Skriv resultatene inn i `logbook/windows-live.md` (ny seksjon) og `what-is-proven.md` (simulert → live der det holdt). Alt maskert.
4. Fiks det som feilet, med regresjonstest, og commit, slik som før.

**Total tid:** ca. 2–2,5 timer, pluss kjøreturen. Fasene kan tas i annen rekkefølge. Er det bare tid til én ting, prioriterer jeg i denne rekkefølgen:

1. 1.2–1.3 (skanning og bilbok)
2. 5.1 (tenning av midt i skanning)
3. 4.2–4.5 (skriving med verifisering)
4. 3.1 (live-data under kjøring)

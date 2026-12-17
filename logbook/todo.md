# To-do

## Nybegynnervennlig – uten å ta noe fra de erfarne

Reglene for alt i denne delen:

- Broen spør aldri «er du nybegynner?». Alle får de samme funksjonene og den samme kontrollen.
- Hjelp for nybegynnere er gode standardvalg, forklaringer med vanlige ord og et klart neste steg. Den er aldri en sperre. En erfaren bruker kan hoppe over den eller skru den av.
- Brukeren bestemmer alltid, også om endringer. Broen forklarer og spør, men nekter ikke det brukeren har sagt ja til. Unntaket er de harde sperrene som verner bilen: batteri, read-only og uavklarte endringer. Brukeren kan selv løfte dem.

Første ekte nybegynner er en Audi A3 (8P, ca. 2010) på hans egen PC. Han gjør det selv, og vi får ikke sett skjermen hans. Punktene merket **før A3** bør være på plass før han starter.

### Komme i gang

- [x] **før A3**: et `vcds-bridge doctor` som sjekker alt og sier med vanlige ord hva som mangler:
  - VCDS er installert, og versjonen er kjent;
  - VCDS kjører ikke som administrator;
  - grensesnittet er funnet og hjelperen virker;
  - Claude Desktop har MCP-oppsettet.

  Gjort 11. des. Den finner også Claude Desktop fra Microsoft Store og Claude Code. Den sjekker ennå ikke grensesnittet; det gjør `port-test`.
- [ ] **før A3**: installasjon uten å kunne Python eller uv: én installasjonsfil eller én kommando som også legger inn MCP-oppsettet i Claude Desktop. Den skal spørre før den endrer `claude_desktop_config.json`.
  Delvis gjort 11. des.: `vcds-bridge setup-claude` legger inn MCP-oppsettet etter et ja og tar kopi av fila. Det gjenstår én installasjonsfil; i dag er det to PowerShell-linjer (winget uv, uv tool install).
- [x] **før A3**: Claude Desktop avbryter et verktøykall etter ca. 60 s og har ingen innstilling for det, mens en Auto-Scan tar 1–3 min. Gjort 11. des.: et kall som går over 50 s svarer med en jobb, og agenten henter resultatet med `vcds_status(job=...)`. Ikke prøvd i Claude Desktop ennå.
- [x] **før A3**: en kort «Kom i gang» på norsk og engelsk, adskilt fra den tekniske README-en:
  - kabel i, tenning på og motor av;
  - start Claude og skriv «sjekk bilen min»;
  - hvor rapporten havner;
  - hvordan man stopper alt.
- [x] **før A3**: når grensesnitt eller bil ikke svarer ved start, skal svaret si hva man gjør, i rekkefølge: USB, tenning, VCDS Options → Test. «no_adapter» alene sier ingenting til en nybegynner.
- [ ] Varsle om VIN-grensa på grensesnittet før første kontakt med en ny bil, hvis VCDS viser at det er en Enthusiast-versjon med begrenset antall VIN. Broen skal bare si fra, ikke stoppe.

### Når han står alene

- [x] **før A3**: en supportpakke, `vcds-bridge support-bundle`. Den lager én zip med økt-logg, skjermtre og versjoner der VIN og koder er maskert, som han kan sende til deg. Vi får ikke se PC-en hans, så det er det eneste sporet vi får.
- [x] **før A3**: hver feilkode i `errors.py` skal ha et `next_step` med vanlige ord. Lag en test som feiler når en kode mangler det.
- [x] **før A3**: en tydelig nødstopp i «Kom i gang»: skru av tenningen, eller skriv «stopp» til agenten (`vcds-bridge stop`). Si også hva som skjer med en endring som er i gang da: den blir stående som uavklart og vises ved neste start.
- [ ] Skjermer broen ikke kjenner (ny bil, ny modul) skal gi et svar som forklarer seg selv. Eksempel: «denne skjermen kjenner ikke broen ennå; den er lagret slik at den kan læres».
- [x] Fremdrift på lange operasjoner (Auto-Scan tar 1–2 min): agenten bør kunne si «skanner, 7 av 20 moduler», ikke bare vente. Gjort 17. des.: mens en jobb går, viser `vcds_status(job=...)` hva den gjør (`progress`, f.eks. antall linjer i skannelista). Antall moduler vet broen ikke før scanen er ferdig, så det er linjer.
- [ ] Auto-Scan mot en død buss brukte 6 min og 4000 hjelperkall før den ga opp (17. des.). Pausen etter `bus_quiet` stopper de neste forsøkene, men ikke den første. Vurder å avbryte tidlig når de første modulene alle er uten svar. Må måles i bilen først.

### Forstå svaret

- [ ] Hvor alvorlig en feil er, med vanlige ord: kan kjøre, bør sjekkes eller stopp. Vurderingen skal bare bygge på det VCDS viser, og si tydelig at den er et anslag. Ellers blir den feil diagnostikk.
- [ ] Rapporten på brukerens språk, eller i det minste med norsk ordforklaring. I dag er overskrifter og ordliste på engelsk.
- [ ] Måleverdier med enhet og normalområde når VCDS viser det, så en nybegynner ser om 14,2 V er bra.
- [x] Når bilen ikke har noen feil, skal svaret si det rett ut først: «Ingen feil i noen moduler». Er allerede slik: overskriften i `overview` sier «no faults».

### Før en endring

- [ ] Planen brukeren sier ja til, skal ha vanlige ord i tillegg til de tekniske:
  - hva endres;
  - hva merker man i bilen;
  - hvordan settes det tilbake;
  - hva kan gå galt.
  Det tekniske står fortsatt der for den som vil se det.
- [ ] Clear Codes: før ja, si at feilene forsvinner for verkstedet også, men at broen har tatt vare på dem og fryserammene i rapporten.
- [ ] `battery_low` og `battery_unknown`: forklar hvorfor, og si «sett bilen på lader» i stedet for spenningsgrenser alene.
- [ ] Uavklarte endringer: `resolve` skal forklare hva man sjekker først, for eksempel «les kanalen og se om verdien er den gamle eller den nye».
- [x] Et valgfritt standardvalg i config for den som vil starte i read-only hver gang (`access = "read_only"`). Finnes: `"read_only": true` i config.json eller `VCDS_BRIDGE_READ_ONLY=1` (står i README). Standarden forblir «ask», og det spørres ikke om noe.
- [ ] Sjekk at MCP-instruksjonene får agenten til å vise planen i chatten før den sender `user_confirmed=true`. Ask-modus beholdes slik du vil ha den.

### Personvern

- [ ] Si én gang, i «Kom i gang», at car book ligger på PC-en med full VIN, og hvordan man sletter en bil derfra.

## Fra fjerde gjennomgang (ChatGPT, 11. des.) – ikke gjort ennå

- [ ] G01: VC-Scope og TDI Timing Checker er egne programmer som hjelperen ikke styrer i dag. Den slipper bare til VCDS.EXE og LCode.exe. Det trengs vinduslister fra et ekte oppsett først.
- [ ] G02: «Clear all DTCs» fra Auto-Scan-skjermen som egen endring med plan. Codes og fryserammer skal leses fra alle moduler før og etter.
- [ ] G03: sekvensielle utgangstester (Start, Next, Activate). Skjermene må lagres fra bilen først (bilplan N18).
- [ ] P02/P03: ta vare på AMV-kanallista per modulåpning i stedet for å lese den før og etter hvert valg. Hastigheten bør måles på bilen før og etter.
- [ ] P04: målelogger leser hele CSV-fila. Les fra kjent posisjon når fila er stor.
- [ ] P05: rapporten lages både i runs-mappa og i car book. Gjenbruk den ene.
- [ ] Token: valgbart detaljnivå på Auto-Scan, og kortere søkesvar i AMV (opptil 500 kanaler i dag).
- [ ] Benchmark: broen mot Computer Use med samme modell og samme oppgaver. Mål tokens, tid, antall kall, riktig svar og feiltrykk.
- [ ] Funksjoner uten egen flyt: Single Reading, Login/Coding II, Transport Mode, Restore Adaptations, Controller Channel Maps og SFD. De kan brukes via inspect/act i dag, men er ikke bevist.

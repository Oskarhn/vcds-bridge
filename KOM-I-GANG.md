# Kom i gang

For deg som vil la Claude lese bilen din med VCDS, uten å kunne VCDS eller programmering. Den tekniske beskrivelsen står i [README.md](README.md). [English version](GETTING-STARTED.md).

## Raskeste vei: releasen

Åpne PowerShell og lim inn denne ene linjen. Den installerer broen, kobler den til Claude Desktop, Claude Code og Codex (de du har) og skillen, og spør før hvert steg. Start agent-appen på nytt etterpå.

```powershell
iwr https://github.com/Oskarhn/vcds-bridge/releases/latest/download/install.ps1 -OutFile install.ps1; powershell -ExecutionPolicy Bypass -File .\install.ps1
```

Eller for hånd, med zip-filen:

Har du fått `vcds-bridge-skill-<versjon>.zip`? Pakk den ut i `C:\Users\<ditt navn>\.claude\skills` (Claude Code) eller `.codex\skills` (Codex), så det blir en mappe `vcds-bridge`. Si til agenten din: **«Les SKILL.md i vcds-bridge-mappa og sett opp broen»**. Den forklarer hva den gjør, spør deg først, og installerer og kobler alt selv. Du trenger bare VCDS, grensesnittet og en bil. Resten av denne guiden er den samme veien for hånd.

## Det du trenger

- En Windows-PC med VCDS fra Ross-Tech installert.
- Grensesnittet til VCDS (HEX-V2), med USB-kabel.
- Claude Desktop, logget inn.
- Mappa `vcds-bridge`, fra den som ga deg broen.

## Første gang: installer broen

1. **VCDS:** Installer VCDS som vanlig. På den siste siden tilbyr installasjonen å starte VCDS: la være, eller lukk den VCDS-en med en gang. Den kjører som administrator, og da får ikke broen styre den.
2. **Broen:** Åpne PowerShell og skriv én linje om gangen. Bytt ut `C:\vcds-bridge` med der mappa ligger:

   ```powershell
   winget install --id astral-sh.uv -e
   ```

   Lukk PowerShell og åpne et nytt vindu, så det finner `uv`:

   ```powershell
   uv tool install C:\vcds-bridge
   ```

   (Har du bare zip-filen og ikke hele mappa, hopp over dette og de to neste stegene: kjør `install.ps1` fra zip-mappa, eller la agenten din gjøre det.) Lukk PowerShell igjen og åpne et nytt vindu.
3. **Koble til Claude:** Avslutt Claude Desktop helt først, også fra ikonet nede ved klokka. Så:

   ```powershell
   vcds-bridge setup-claude
   ```

   Svar `j`. Broen tar en kopi av Claude-innstillingene dine før den endrer noe. Start Claude Desktop igjen.
4. **Sjekk:**

   ```powershell
   vcds-bridge doctor
   ```

   Hver linje med `"ok": false` har en `fix` som sier hva du gjør.

## Hver gang

1. Motoren av og tenningen på. Til lange økter bør bilen stå på lader, fordi batteriet må ha over 11,5 V for at broen skal endre noe.
2. Sett grensesnittet i OBD-kontakten under rattet og USB-kabelen rett i PC-en, uten hub.
3. Skriv til Claude: **«Sjekk bilen min»**.

   Første gang spør Claude om lov til å bruke verktøyene fra vcds-bridge; svar ja. VCDS åpner seg på skjermen så du kan følge med, men du trenger ikke klikke i det. En Auto-Scan tar 1–3 minutter.

Svaret kommer i chatten, med vanlige ord. Hele rapporten havner i **Dokumenter\VCDS Bridge\\<bilmodell og år>**. Der ligger alt som er gjort med bilen, nyeste først, og du kan åpne rapportene i nettleseren eller skrive dem ut. Claude kan åpne mappa for deg.

Andre ting du kan be om:

- «Hva betyr feilkodene?»
- «Vis meg live-verdier for motoren.»
- «Bare se, ikke endre noe i dag.» Da kan ingenting som endrer bilen sendes, før du selv klikker ja i en boks på skjermen.

## Endringer på bilen

Claude spør deg hver gang før noe som kan endre bilen, med mindre du selv har gitt full tilgang for økta i en boks på skjermen. Det gjelder å slette feilkoder, koding, tilpasning og testkjøring av deler. Er du usikker, svar nei eller spør hva det betyr. Å lese endrer aldri noe.

Ved testkjøring av deler (Output Tests og Basic Settings) skal bilen stå i P eller fri med håndbrekket på, og ingen skal ha hendene i motorrommet.

## Nødstopp

Det sikreste er å **skru av tenningen**. Da stopper alt som går mot bilen.

Andre måter:

- Skriv **«stopp»** til Claude. Da avslutter den økten og lukker VCDS.
- Skriv `vcds-bridge daemon stop --force` i PowerShell. Det gjør det samme uten Claude, også når Claude er midt i noe. Står VCDS fortsatt åpent etterpå, lukk det selv.

Ble en endring avbrutt underveis, husker broen det. Ved neste start sier Claude at endringen er uavklart. Den modulen leses før den kan endres igjen.

## Når noe ikke virker

| Claude sier | Gjør dette, i rekkefølge |
|---|---|
| Finner ikke grensesnittet | 1) USB-kabelen godt inn i begge ender, prøv en annen USB-port, ingen hub. 2) Grensesnittet i OBD-kontakten med tenningen på, så lyset på det er tent. 3) Be Claude kjøre porttesten på nytt. |
| Bilen svarer ikke | 1) Tenningen på. 2) Trykk grensesnittet godt inn i OBD-kontakten. 3) Sjekk batteriet. 4) Ta ut grensesnittet, tenningen helt av i 10 sekunder, så på igjen. |
| VCDS kjører som administrator | Lukk VCDS og la Claude starte det. |
| Noe annet | Kjør `vcds-bridge doctor`, og gjør det som står under `fix`. |

Står du fast, kjør dette i PowerShell:

```powershell
vcds-bridge support-bundle
```

Den lager én zip-fil og skriver hvor den ligger. Send den til den som hjelper deg. VIN, serienumre og brukernavnet ditt er maskert, og skjermbilder er ikke med. Se gjerne i den før du sender. Broen sender aldri noe selv.

## Om VIN og personvern

Rapportene i Dokumenter viser bilens VIN, fordi de er dine. I chatten med Claude er VIN-en skjult, med mindre du ber om å se den.

"""Screen identification, control selectors and the safety classification.

A *screen* is a VCDS top-level window classified by its title and content.
A *control* is identified by hwnd plus a signature (class, ctrl id, text,
owning window) that is re-validated before every action, so an id taken
from an old snapshot can never hit a different control.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from .errors import BridgeError

# (pattern on title or button text, screen id, risk level of the screen)
# risk: read = reads only; navigate = moves between screens; config = local
# VCDS settings; write = can change the car's state.
SCREEN_RULES: list[tuple[re.Pattern[str], str, str]] = [
    (re.compile(pat, re.I), sid, risk) for pat, sid, risk in [
        (r"Main Screen|Hauptmenü|Hauptbildschirm|Écran Principal|Pantalla Principal|Ekran Główny|Hoofdscherm", "main", "read"),
        (r"Program Options|Einstellungen|Options du programme|Opciones|Opcje|Instellingen", "options", "config"),
        (r"^VCDS(?: (?:Release|DRV|FRM|EST|AKP|NEZ|PRI) [\d.]+)?:\s+(?:Port Test|Anschlusstest|Test du port|Prueba de puerto)", "port_test_result", "read"),
        (r"Select Control Module|Steuergeräte?auswahl|Sélection du calculateur|Selección de módulo|Wybór sterownika", "select_module", "navigate"),
        (r"Auto-?Scan", "autoscan", "read"),
        (r"Fault Codes?|Fehlerspeicher|Codes? Défauts?|Códigos? de Avería|Kody Błędów|Foutcodes?", "fault_codes", "read"),
        (r"Adv(anced|\.)\s*Meas|Erweiterte\s+Messwerte|Mesures\s+Avancées|Valores\s+de\s+Medición\s+Avanz|Pomiary\s+rozszerzone", "amv", "read"),
        # "Measuring Blocks / Basic Settings" is one window: match write first (mode check in classify_window).
        (r"Basic Settings|Grundeinstellung|Réglages? de base|Ajuste Básico|Nastawy Podstawowe|Basisinstellingen", "basic_settings", "write"),
        (r"Measuring Blocks|Messwertblöcke|Blocs de mesure|Bloques de medición|Bloki pomiarowe|Meetwaardeblokken", "measuring_blocks", "read"),
        (r"^Session Log$|^Sitzungsprotokoll$", "session_log", "read"),  # viewer of the file Auto-Scan Save wrote
        (r"Advanced Identification|Adv\.?\s*ID|Erweiterte\s+Identifikation|Identification\s+avancée", "advanced_id", "read"),
        (r"Readiness|Readinesscode|Test de conformité|Preparación|Gotowość", "readiness", "read"),
        (r"Supported Codes|Supp\.? Codes|Unterstützte\s+Codes", "supported_codes", "read"),
        (r"Single Reading|Einzelmesswert|Lecture individuelle", "single_reading", "read"),
        (r"Installation List|Verbauliste|Liste d'installation|Lista de instalación|Lista połączeń", "installation_list", "read"),
        (r"Controller Channels Map|Control Module Map|Steuergeräte-Abbild|:\s+Maps$", "channels_map", "write"),
        (r"Generic OBD-?2|Generic OBD-II", "obd2", "read"),
        (r"^About VCDS$|^VCDS(?: (?:Release|DRV|FRM|EST|AKP|NEZ|PRI) [\d.]+)?:\s+(?:About|Über|À propos|Acerca de)$", "about", "read"),
        (r"Long Coding Helper|Long Coding\s*-\s*\d+\s*Bytes?|Assistent für lange Codierung|Assistant codage long", "long_coding", "write"),
        (r"Coding|Recode Module|Codierung|Codage|Codificación|Kodowanie|Codering", "coding", "write"),
        (r"Adaptation|Anpassung|Adaptación|Adaptacja|Aanpassing", "adaptation", "write"),
        (r"Output Tests?|Stellglieddiagnose|Test des actionneurs|Test de actuadores|Test elementów wykonawczych", "output_tests", "write"),
        (r"Security Access|Login|Zugriffsberechtigung|Accès sécurisé|Acceso de seguridad|Dostęp upoważniony", "security_access", "write"),
        (r"Service Reminder|SRI|Service Rückstellung|Remise à zéro", "service_reset", "write"),
        (r"Applications|Anwendungen|Aplicaciones|Aplikacje|Toepassingen", "applications", "write"),
        (r"OBD-?II", "obd2", "write"),
        (r"\b(?:Log|Protokoll|Journal)\b", "log", "read"),  # after write rules so e.g. "Adaptation Log" stays write
        (r"Open Controller|Controller Info|Steuergerät öffnen|Ouvrir calculateur|Abrir módulo", "controller", "navigate"),
    ]
]

CLOSE_CONTROLLER_RE = re.compile(r"close controller,? go back", re.I)
# Titled dialogs count as plain messages only with these buttons; Yes/Retry/Continue stay unknown (fail closed).
MESSAGE_BUTTONS = {"ok", "no", "cancel", "close"}

# Buttons that only move back or dismiss, allowed on every screen.
NAV_BUTTONS = re.compile(
    r"^(done,? go back|go back|close controller,? go back.*|close|cancel|done,? close|back|exit|about|"
    r"expand window|copy( codes)?|print( codes)?|help|"
    r"fertig,? zurück|zurück|steuergerät schließen.*|schließen|abbrechen|beenden|über|kopieren|drucken|hilfe|"
    r"fermer|annuler|retour|quitter|copier|imprimer|aide|"
    r"volver|cerrar|cancelar|salir|copiar|imprimir|ayuda|"
    r"powrót|zamknij|anuluj|zakończ|kopiuj|drukuj|sluiten|terug|annuleren)$", re.I)

# Buttons that open another VCDS screen from the controller screen: opening
# the screen is navigation; commits inside that screen are gated there.
OPEN_FUNCTION_BUTTONS = re.compile(
    r"^(fault codes|meas\.? blocks|adv\.? meas\.? values|basic settings|coding|coding ii|adaptation|"
    r"long adaptation|output tests|security access|login|advanced id|readiness|supp\.? codes|"
    r"single reading|installation list|long coding helper)( - [0-9a-f]{2})?$", re.I)

CLEAR_CODES = re.compile(
    r"(clear|erase)\s+(all\s+)?(fault\s+|diagnostic\s+trouble\s+)?(dtcs?|codes?)|"
    r"fehler(?:speicher|codes?)?\s*löschen|alle\s*fehler.*löschen|"
    r"effacer\s*(?:tous\s*les\s*)?(?:codes?\s*)?défauts?|"
    r"borrar\s*(?:todos\s*los\s*)?(?:códigos|averías)|"
    r"kasuj\s*błędy|foutcodes?\s*wissen", re.I)

# Read-only tools that live on screens otherwise classed as write (seen on 26.9.0 Applications).
READ_TOOLS = re.compile(r"^(gateway installation list|controller channels? map|history data)$", re.I)

ALWAYS_WRITE = re.compile(
    r"switch to basic settings|^do it!?$|^transfer|^save coding|^start output|^next output|"
    r"^activate|^reset|^test$|^on/off|^apply$|^set readiness", re.I)

# Push buttons that only open a screen, read, or write a local file on VCDS's read screens (seen live on
# 26.9.0 or described by Ross-Tech). Any other button is treated as a commit: fail closed.
READ_SCREEN_BUTTONS = re.compile(
    r"^(select|auto-?scan|sri reset|obd-?ii|applications|options|go!?|up|dn|graph|log|add to log|marker|"
    r"browse|start|stop|resume|save( codes)?|view/print|display freeze frame data|show location)$", re.I)
# SAE J1979 modes VCDS offers that only read (mode 04 clears and is caught by CLEAR_CODES; 08 controls).
OBD_READ_MODES = re.compile(r"^mode (1|1-01|2|3|5|6|7|9|a)\b", re.I)
# Buttons that are harmless only on one screen (seen live on 26.9.0 or described by Ross-Tech).
SCREEN_BUTTONS = {
    "autoscan": {"clear"}, "amv_selector": {"clear"},  # Ross-Tech: [Clear] only empties the view/filter
    "options": {"test"},  # port test only; Save/Apply change local VCDS config and stay gated as write
    "session_log_close": {"yes", "no"},  # closes or keeps the local log file
    "port_test_result": {"ok"},  # information window (see plain_box below)
    "save_dialog": {"ok"},  # its exact shape is checked in classify_window
    "coding": {"long coding helper"},  # read-only bit calculator; Do It! still commits
}
PLAIN_BOX_SCREENS = ("port_test_result",)  # their OK counts only on an exactly plain box


def plain_box(screen: "Screen") -> bool:
    """Only OK/Cancel, static/edit/push controls, and no commit words in the message."""
    return (all(c.kind in ("static", "edit", "push", "groupbox") for c in screen.controls)
            and {c.label.lower() for c in screen.controls if c.kind == "push"} <= {"ok", "cancel"}
            and not CONFIRM_WORDS.search(" ".join(c.text for c in screen.controls if c.kind == "static")))

# Words in a dialog that make its OK/Yes a commit (English + German/French/Spanish/Nordic/Polish).
NO_RESPONSE = re.compile(
    r"no response|not respond|can'?t (find|connect)|cannot be reached|unable to (connect|open)|"
    r"controller not found|no communication|too many communications? errors|session unreliable|"
    r"keine antwort|nicht erreichbar|steuergerät antwortet nicht|"
    r"aucune réponse|impossible à contacter|pas de réponse|"
    r"sin respuesta|no se puede acceder|brak odpowiedzi|nie można osiągnąć|geen antwoord|niet bereikbaar",
    re.I,
)
NO_ADAPTER = re.compile(
    r"interface\s+not found|failure to communicate|no interface|port (status:)? *(error|not)|hex-?v2 not found|"
    r"interface\s+nicht gefunden|kein interface|interface\s+introuvable|interface\s+no encontrado|nie znaleziono interfejsu",
    re.I,
)


# Live 2026-12-10, HEX-V2 on USB: "The HEX-NET interface is busy talking to VCDS-Cloud. Please try again in a
# few seconds." VCDS shows it on a module, the gateway list or a port test while the adapter syncs online.
CLOUD_BUSY = re.compile(r"busy talking to VCDS-Cloud", re.I)


def link_error_code(text: str) -> str | None:
    """A VCDS message that says the interface or the car is gone: no_adapter or no_communication."""
    if NO_ADAPTER.search(text or ""):
        return "no_adapter"
    if NO_RESPONSE.search(text or ""):
        return "no_communication"
    return None


CONFIRM_WORDS = re.compile(
    r"clear|erase|delete|reset|write|code|coding|adapt|save|transfer|activate|basic setting|output test|"
    r"proceed|continue|start|run|procedure|learn|calibrat|flash|restore|default|"
    r"löschen|speichern|codier|anpass|zurücksetz|grundeinstellung|stellglied|"
    r"effacer|enregistrer|codage|réinitialis|borrar|guardar|codific|restablec|wyczyść|zapisz", re.I)

# Language-independent Win32 Control IDs verified on Ross-Tech VCDS 26.9.0 (EN + DE DRV).
# Ross-Tech compiles every localized VCDS build from the same dialog templates with identical control IDs.
BUTTON_IDS: dict[tuple[str, str], int] = {
    ("main", "select"): 1017, ("main", "auto-scan"): 1015, ("main", "sri reset"): 1016,
    ("main", "obd-ii"): 1022, ("main", "applications"): 1032, ("main", "options"): 1029,
    ("main", "about"): 1034, ("main", "exit"): 1026,
    ("options", "save"): 1084, ("options", "apply"): 1085, ("options", "cancel"): 1086, ("options", "test"): 1080,
    ("select_module", "go!"): 1248, ("select_module", "go back"): 1249,
    ("controller", "fault codes - 02"): 1095, ("controller", "meas. blocks - 08"): 1098,
    ("controller", "adv. meas. values"): 1310, ("controller", "output tests - 03"): 1096,
    ("controller", "readiness - 15"): 1097, ("controller", "advanced id - 1a"): 1110,
    ("controller", "basic settings - 04"): 1103, ("controller", "coding - 07"): 1102,
    ("controller", "supp. codes - 18"): 1104, ("controller", "coding ii - 11"): 1101,
    ("controller", "adaptation - 10"): 1100, ("controller", "security access - 16"): 1107,
    ("controller", "close controller, go back - 06"): 1301, ("controller", "close controller, go back"): 1301,
    ("autoscan", "start"): 1256, ("autoscan", "stop"): 1257, ("autoscan", "gateway installation list"): 1113,
    ("autoscan", "copy"): 1117, ("autoscan", "print"): 1111, ("autoscan", "save"): 1130,
    ("autoscan", "clear"): 1112, ("autoscan", "expand window"): 1118, ("autoscan", "close"): 8,
    ("autoscan", "clear all dtcs"): 1114,
    ("applications", "gateway installation list"): 1251, ("applications", "erase all dtcs"): 1250,
    ("applications", "controller channel map"): 1254, ("applications", "history data"): 1260,
    ("applications", "done, go back"): 2,
    ("about", "go back"): 1,
    ("channels_map", "done, go back"): 2,
    ("message", "ok"): 1, ("message", "cancel"): 2, ("message", "yes"): 6, ("message", "no"): 7,
    ("port_test_result", "ok"): 1,
}

# Language-independent risk classification by Win32 Control ID (fail-closed: unlisted IDs stay write).
CLEAR_CODES_IDS: dict[str, set[int]] = {
    "autoscan": {1114},
    "applications": {1250},
}
SAFE_NAV_IDS: dict[str, set[int]] = {
    "main": {1017, 1015, 1016, 1022, 1032, 1029, 1034, 1026},
    "options": {1080, 1086},  # Test + Cancel only; Save (1084) & Apply (1085) stay write!
    "select_module": {1248, 1249},
    "controller": {1095, 1098, 1310, 1096, 1097, 1110, 1103, 1102, 1104, 1101, 1100, 1107, 1301},
    "autoscan": {1256, 1257, 1113, 1117, 1111, 1130, 1112, 1118, 8},
    "applications": {1251, 1254, 1260, 2},
    "channels_map": {2},
}


def norm(text: str) -> str:
    """Strip accelerators and collapse whitespace."""
    return re.sub(r"\s+", " ", text.replace("&&", "\0").replace("&", "").replace("\0", "&")).strip()


def parse_ref(ref: str) -> int:
    """Parse a control or window ref ('c12345') into its integer hwnd."""
    s = "".join(str(ref).split()).lower() if isinstance(ref, (str, int)) and not isinstance(ref, bool) else ""
    s = s[1:] if s.startswith("c") else s
    hwnd = int(s) if s.isascii() and s.isdigit() and len(s) <= 20 else 0
    if not 0 < hwnd < 2 ** 64:
        raise BridgeError("bad_request", f"bad ref {ref!r}",
                          next_step="Use a ref exactly as vcds_inspect gives it, like 'c12345'; "
                                    "or pass selector {text} with the control's label.")
    return hwnd


AMV_SELECTOR_TITLE = "<- Click for Expand, Selection Save/Load"
# Auto-Scan Save dialog, live 26.9.0: OK writes the local log file. Recognised only by this exact shape.
SAVE_DIALOG_TITLE = "VCDS: Enter Vehicle Data"
SAVE_DIALOG_STATICS = {"VIN (Chassis Number):", "License Plate:", "Repair Order Number:", "Mileage:",
                       "Log file location:"}
SESSION_LOG_CLOSE_RE = re.compile(r"^do you really want to permanently close the session log\?$", re.I)


def classify_window(title: str, control_texts: list[str], *, control_kinds: list[str] | None = None,
                    message: str = "", control_ids: set[int] | None = None,
                    push_ids: set[int] | None = None) -> tuple[str, str]:
    t = norm(title)
    texts = [norm(x) for x in control_texts]
    # Untitled measuring-value Log dialog (Ross-Tech: Start/Stop/Resume, Marker, Browse, Done, Close only
    # write a local CSV). Recognised by its exact button set, never by the empty title alone.
    labels = {x.lower() for x in texts}
    if (not t and "done, close" in labels and labels & {"start", "stop", "resume"}
            and labels <= {"done, close", "start", "stop", "resume", "marker", "browse"}
            and set(control_kinds or []) <= {"push", "edit", "static", "checkbox"}):
        return "log", "read"
    if (t == SAVE_DIALOG_TITLE and sorted(x.lower() for x in texts) == ["browse", "ok"]
            and set(control_kinds or []) <= {"static", "edit", "push"}
            and {norm(x) for x in message.splitlines() if x.strip()} == SAVE_DIALOG_STATICS):
        return "save_dialog", "read"
    # AMV channel selector (Ross-Tech: [Clear] only removes the filter; checkboxes pick what is shown).
    if (t == AMV_SELECTOR_TITLE and [x.lower() for x in texts] == ["clear"]
            and set(control_kinds or []) <= {"edit", "listview", "sysheader32", "push", "static"}):
        return "amv_selector", "read"
    # Exactly VCDS's prompt for closing the local session log file, with only Yes/No: no car access.
    if (SESSION_LOG_CLOSE_RE.match(norm(message)) and sorted(x.lower() for x in texts) == ["no", "yes"]
            and set(control_kinds or []) <= {"static", "push"}):
        return "session_log_close", "navigate"
    for pat, sid, risk in SCREEN_RULES:
        if pat.search(t):
            # Only the toggle button proves the shared window is in read-only Measuring Blocks mode.
            if sid == "basic_settings" and "switch to basic settings" in (x.lower() for x in texts):
                return "measuring_blocks", "read"
            return sid, risk
    if any(CLOSE_CONTROLLER_RE.match(x) for x in texts):
        return "controller", "navigate"
    # Fallback by control fingerprint: keeps working if a future VCDS update changes a window title.
    kinds = set(control_kinds or [])
    if {"select", "auto-scan", "options"} <= labels:
        return "main", "read"
    if "switch to basic settings" in labels:
        return "measuring_blocks", "read"
    if "switch to meas. blocks" in labels or "switch to measuring blocks" in labels:
        return "basic_settings", "write"
    if {"read", "test", "save"} <= labels and "combobox" in kinds:
        return "adaptation", "write"
    if "do it!" in labels and "long coding helper" in labels:
        return "coding", "write"
    if any(CLEAR_CODES.match(x) for x in labels) and ("done, go back" in labels or "copy codes" in labels):
        return "fault_codes", "read"
    if "start" in labels and "clear" in labels and ("save" in labels or "copy" in labels) and "combobox" in kinds:
        return "autoscan", "read"
    if "log" in labels and "listview" in kinds and "done, go back" in labels:
        return "amv", "read"
    if "gateway installation list" in labels or "controller channel map" in labels:
        return "applications", "write"
    if "restore adaptations" in labels:
        return "channels_map", "write"
    # Language-independent Win32 Control ID fingerprints (identical across EN/DE/FR/ES/PL/NL/DK/SE VCDS builds).
    ids = control_ids or set()
    if {1017, 1015, 1029, 1032} <= ids:
        return "main", "read"
    if {1084, 1085, 1086, 1080} <= ids or {1080, 1081, 1076, 1331} <= ids:
        return "options", "config"
    if {1331, 1330, 1248, 1249} <= ids:
        return "select_module", "navigate"
    if {1095, 1102, 1100, 1301} <= ids:
        return "controller", "navigate"
    if {1256, 1257, 1304, 1303, 1114} <= ids:
        return "autoscan", "read"
    if {1251, 1250, 1254} <= ids:
        return "applications", "write"
    if {1579, 1580, 1513, 1514} <= ids:
        return "channels_map", "write"
    low_texts = [x.lower() for x in texts if x]
    # Standard Win32 MessageBox (titled or untitled, any language): only Statics and standard IDOK/IDCANCEL/IDNO.
    pids = push_ids or set()
    if control_kinds and all(k in ("static", "push") for k in control_kinds):
        if (low_texts and all(x in MESSAGE_BUTTONS for x in low_texts)) or (pids and pids <= {1, 2, 7}):
            return "message", "navigate"
    return "unknown", "unknown"


@dataclass
class Control:
    hwnd: int
    window: int
    cls: str
    text: str
    id: int
    visible: bool
    enabled: bool
    rect: list[int]
    kind: str | None = None  # push | checkbox | radio | groupbox | edit | list | tab | static ...
    checked: int | None = None
    context: str = ""
    extra: dict = field(default_factory=dict)

    @property
    def ref(self) -> str:
        return f"c{self.hwnd}"

    @property
    def label(self) -> str:
        return norm(self.text)

    def signature(self) -> tuple:
        # Text is part of the signature only for buttons/statics; edits and
        # lists change their text without being a different control.
        stable_text = self.label if self.cls.lower() in ("button",) else ""
        return (self.window, self.cls.lower(), self.id, stable_text)


# Windows draws the buttons of a standard message box (class #32770) in the OS display language, not VCDS's:
# on a Norwegian Windows "Are you sure you want to erase DTCs?" offers "Ja"/"Nei" (live 2026-12-07).
# The ids are fixed (IDOK..IDNO, IDTRYAGAIN, IDCONTINUE), so they give the English meaning back.
MSGBOX_ID_LABELS = {1: "OK", 2: "Cancel", 3: "Abort", 4: "Retry", 5: "Ignore", 6: "Yes", 7: "No",
                    10: "Try Again", 11: "Continue"}
_ENGLISH_MSGBOX_LABELS = {v.lower() for v in MSGBOX_ID_LABELS.values()}
MSGBOX_TEXT_ID, MSGBOX_ICON_ID = 0xFFFF, 20


def canonical_msgbox_labels(window_class: str, controls: list[Control]) -> None:
    """Rename OS-translated message box buttons to English by their standard id; keep what was shown.
    Only plain boxes (statics and buttons) qualify, and a button already in English is left alone,
    so an "OK" that VCDS gave IDCANCEL stays "OK"."""
    if window_class != "#32770":
        return
    visible = [c for c in controls if c.visible]
    pushes = [c for c in visible if c.kind == "push"]
    if (not pushes or any(c.kind not in ("push", "static") for c in visible)
            or any(c.id not in MSGBOX_ID_LABELS for c in pushes)):
        return
    # MessageBoxW gives its text static id 0xFFFF and its icon id 20. A VCDS dialog of buttons and labels, such as
    # UDS Readiness ("Save" id 1, "Go Back" id 3), has labels with ids of their own: it is not a message box
    # (live 2026-12-08: its Go Back read as "Abort", and the bridge could not leave the screen).
    if any(c.kind == "static" and c.id not in (MSGBOX_TEXT_ID, MSGBOX_ICON_ID) for c in visible):
        return
    for c in pushes:
        if c.label.lower() not in _ENGLISH_MSGBOX_LABELS:
            c.extra["shown_text"] = c.text
            c.text = MSGBOX_ID_LABELS[c.id]


def control_from_raw(raw: dict, window: int) -> Control:
    cls = raw.get("class", "")
    low = cls.lower()
    if low == "button":
        kind = raw.get("button_kind", "push")
    elif low in ("edit", "richedit20w", "richedit20a", "richedit50w"):
        kind = "edit"
    elif low == "syslistview32":
        kind = "listview"
    elif low in ("listbox",):
        kind = "listbox"
    elif low == "combobox":
        kind = "combobox"
    elif low == "systabcontrol32":
        kind = "tab"
    elif low == "static":
        kind = "static"
    elif low == "#32770":
        kind = "page"
    else:
        kind = low
    extra = {k: raw[k] for k in ("items", "selected", "top_index", "per_page", "owner_data", "columns", "tabs")
             if k in raw}
    return Control(hwnd=raw["hwnd"], window=window, cls=cls, text=raw.get("text", ""), id=raw.get("id", 0),
                   visible=raw.get("visible", False), enabled=raw.get("enabled", False),
                   rect=raw.get("rect", [0, 0, 0, 0]), kind=kind, checked=raw.get("checked"), extra=extra)


def assign_context(controls: list[Control]) -> None:
    """Context = label of the smallest visible group box containing the control's centre."""
    groups = [c for c in controls if c.kind == "groupbox" and c.visible]
    for c in controls:
        if c.kind == "groupbox":
            continue
        cx = (c.rect[0] + c.rect[2]) / 2
        cy = (c.rect[1] + c.rect[3]) / 2
        best = None
        for g in groups:
            if g.rect[0] <= cx <= g.rect[2] and g.rect[1] <= cy <= g.rect[3]:
                area = (g.rect[2] - g.rect[0]) * (g.rect[3] - g.rect[1])
                if best is None or area < best[0]:
                    best = (area, g.label)
        c.context = best[1] if best else ""


@dataclass
class Screen:
    hwnd: int
    title: str
    screen_id: str
    risk: str
    owner: int
    enabled: bool
    modal_over: int | None
    controls: list[Control]
    message_text: str = ""

    def summary(self) -> dict:
        return {"hwnd": self.hwnd, "title": self.title, "screen": self.screen_id, "risk": self.risk,
                "enabled": self.enabled, "modal_over": self.modal_over,
                **({"message": self.message_text} if self.message_text else {})}


def control_risk(screen: Screen, c: Control) -> str:
    """read | navigate | staging | clear_codes | write."""
    label = c.label
    if c.kind in ("static", "groupbox", "page"):
        return "read"
    if c.kind in ("edit", "listbox", "combobox", "tab", "listview", "checkbox", "checkbox3", "radio"):
        # Staging fields only stage on known write screens; on an unclassified window we can't tell.
        return {"write": "staging", "unknown": "write"}.get(screen.risk, "navigate")
    # push buttons
    if CLEAR_CODES.search(label) or c.id in CLEAR_CODES_IDS.get(screen.screen_id, ()):
        return "clear_codes"
    if screen.screen_id == "message":
        push_btns = [b for b in screen.controls if b.kind == "push" and b.visible]
        # The only way out of the box, and it carries IDCANCEL (2): pressing it is what Escape does. Live 26.3.0
        # "Session Unreliable" ("Too Many Communications Errors to Continue!") has exactly one such OK button.
        if push_btns == [c] and c.id == 2:
            return "navigate"
        # Any two-choice dialog (OK/Cancel, Yes/No) is a decision; OK/Yes also fails closed on confirm words.
        if (label.lower() in ("ok", "yes") or c.id in (1, 6)) and (
                len(push_btns) > 1 or CONFIRM_WORDS.search(screen.message_text)):
            return "write"
        return "navigate"
    # VCDS reuses control ids across controllers, so an id only makes a button safe when its label is not a write
    if NAV_BUTTONS.match(label) or READ_TOOLS.match(label) or (
            c.id in SAFE_NAV_IDS.get(screen.screen_id, ()) and not ALWAYS_WRITE.search(label)):
        return "navigate"
    if screen.screen_id in ("output_tests", "basic_settings") and label.lower() in ("stop", "abort"):
        return "navigate"  # ends a running test or procedure: the agent must never need a yes to stop one
    if ALWAYS_WRITE.search(label) and not (screen.screen_id == "options" and label.lower() == "test"):
        return "write"
    if screen.screen_id == "controller" and OPEN_FUNCTION_BUTTONS.match(label):
        return "navigate"
    if screen.screen_id == "select_module" and re.match(r"^[0-9a-f]{2}-", label, re.I):
        return "navigate"
    if screen.screen_id == "coding" and label.lower() == "long coding helper":
        return "navigate"
    if (screen.risk in ("read", "navigate") and READ_SCREEN_BUTTONS.match(label)) or (
            screen.risk in ("read", "navigate", "config") and (
                (label.lower() in SCREEN_BUTTONS.get(screen.screen_id, ())
                 and (screen.screen_id not in PLAIN_BOX_SCREENS or plain_box(screen)))
                or (screen.screen_id == "obd2" and OBD_READ_MODES.match(label)))):
        return "navigate"
    if screen.screen_id == "adaptation" and adaptation_reads(screen, c):
        return "navigate"
    return "write"  # any other push button, and every one on write or unknown screens, is a commit


def adaptation_reads(screen: Screen, c: Control) -> bool:
    """Adaptation (Ross-Tech manual): Read, and the Up/Dn on the Channel row, only pick and read a channel.
    The Up/Dn on the New value row stage a value for Test/Save, so they stay write."""
    label = c.label.lower()
    if label == "read":
        return True
    box = next((g for g in screen.controls if g.kind == "groupbox" and g.label.lower() == "channel"), None)
    cy = (c.rect[1] + c.rect[3]) / 2
    return label in ("up", "dn") and box is not None and box.rect[1] <= cy <= box.rect[3] and c.rect[0] >= box.rect[2]


SELECTOR_KEYS = {"text", "kind", "screen", "context", "class", "id", "include_hidden"}


def clean_selector(selector: dict) -> dict:
    """The keyword arguments of resolve() for an agent's selector dict, or bad_request for anything else."""
    bad = sorted(set(selector) - SELECTOR_KEYS)
    if bad:
        raise BridgeError("bad_request", f"unknown selector key(s): {', '.join(bad)}")
    if "include_hidden" in selector and not isinstance(selector["include_hidden"], bool):
        raise BridgeError("bad_request", "selector.include_hidden must be a boolean")
    if any(not isinstance(v, str) for k, v in selector.items() if k not in ("id", "include_hidden")) or (
            "id" in selector and (isinstance(selector["id"], bool) or not isinstance(selector["id"], int))):
        raise BridgeError("bad_request", "selector text/kind/screen/context/class are strings and id is a number")
    return {("cls" if k == "class" else k): v for k, v in selector.items()}


def resolve(screens: list[Screen], *, text: str | None = None, cls: str | None = None,
            kind: str | None = None, context: str | None = None, screen: str | None = None,
            include_hidden: bool = False, id: int | None = None) -> Control:  # noqa: A002 - the selector key is "id"
    cands: list[tuple[Screen, Control]] = []
    for s in screens:
        if screen and s.screen_id != screen and norm(s.title).lower() != screen.lower():
            continue
        for c in s.controls:
            if not include_hidden and not c.visible:
                continue
            if cls and c.cls.lower() != cls.lower():
                continue
            if id is not None and c.id != id:
                continue
            if kind and c.kind != kind:
                continue
            if context and context.lower() not in c.context.lower():
                continue
            cands.append((s, c))
    if text is not None:
        want = norm(text).lower()
        exact = [(s, c) for s, c in cands if c.label.lower() == want]
        pref = [(s, c) for s, c in cands if c.label.lower().startswith(want)]
        if exact or pref:
            cands = exact or pref
        else:
            # Language-independent fallback: match by known Ross-Tech Win32 Control ID on this screen.
            id_hits = [(s, c) for s, c in cands if c.id > 0 and BUTTON_IDS.get((s.screen_id, want)) == c.id]
            cands = id_hits
    if not cands:
        raise BridgeError("not_found", f"no control matches text={text!r} class={cls!r} kind={kind!r}")
    if len(cands) > 1 and len(framed := [x for x in cands if x[1].kind != "groupbox"]) == 1:
        cands = framed  # live 2026-12-08: a frame named "Auto-Scan" around the Auto-Scan button; a frame does nothing
    if len(cands) > 1:
        raise BridgeError("ambiguous_control", f"{len(cands)} controls match {text!r}",
                          candidates=[{"ref": c.ref, "screen": s.screen_id, "class": c.cls, "kind": c.kind,
                                       "text": c.label, "context": c.context, "rect": c.rect}
                                      for s, c in cands[:20]])
    return cands[0][1]

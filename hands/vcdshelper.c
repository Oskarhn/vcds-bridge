/*
 * vcdshelper.exe - Win32 inspection/activation helper for the VCDS bridge.
 *
 * Runs inside the same Wine prefix, wineserver and desktop as VCDS.EXE.
 * Protocol: one JSON object per line on stdin, one JSON object per line on
 * stdout. Diagnostics go to stderr. The helper never injects code into VCDS
 * and never modifies VCDS files; it only uses documented Win32 messages,
 * MSAA and UI Automation.
 *
 * Every window operation is bound to the process id given with "bind" so a
 * stray window from another program can never be targeted.
 */
#define COBJMACROS
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <commctrl.h>
#include <tlhelp32.h>
#include <oleacc.h>
#include <uiautomation.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <wchar.h>

#define HELPER_VERSION "0.7.1"
#define MSG_TIMEOUT_MS 1500

static DWORD g_pid = 0;
static HANDLE g_proc = NULL;

/* ------------------------------------------------------------------ output */

typedef struct { char *buf; size_t len, cap; } sbuf;

static void sb_put(sbuf *s, const char *t, size_t n) {
    if (!n) return;
    if (s->len + n + 1 > s->cap) {
        size_t nc = s->cap ? s->cap * 2 : 4096;
        while (nc < s->len + n + 1) nc *= 2;
        char *nb = realloc(s->buf, nc);
        if (!nb) return;
        s->buf = nb;
        s->cap = nc;
    }
    memcpy(s->buf + s->len, t, n);
    s->len += n;
    s->buf[s->len] = 0;
}
static void sb_puts(sbuf *s, const char *t) { sb_put(s, t, strlen(t)); }
static void sb_printf(sbuf *s, const char *fmt, ...) {
    char tmp[512];
    va_list ap;
    va_start(ap, fmt);
    int n = vsnprintf(tmp, sizeof tmp, fmt, ap);
    va_end(ap);
    if (n > 0) sb_put(s, tmp, (size_t)(n < (int)sizeof tmp ? n : (int)sizeof tmp - 1));
}
/* JSON string from a UTF-16 buffer (batches plain ASCII runs). */
static void sb_wstr(sbuf *s, const WCHAR *w) {
    sb_puts(s, "\"");
    if (w) {
        char run[256];
        size_t rlen = 0;
        for (; *w; w++) {
            WCHAR c = *w;
            if (c >= 0x20 && c < 0x80 && c != L'"' && c != L'\\') {
                run[rlen++] = (char)c;
                if (rlen == sizeof run) { sb_put(s, run, rlen); rlen = 0; }
                continue;
            }
            if (rlen) { sb_put(s, run, rlen); rlen = 0; }
            if (c == L'"') sb_puts(s, "\\\"");
            else if (c == L'\\') sb_puts(s, "\\\\");
            else if (c == L'\n') sb_puts(s, "\\n");
            else if (c == L'\r') sb_puts(s, "\\r");
            else if (c == L'\t') sb_puts(s, "\\t");
            else sb_printf(s, "\\u%04x", c);
        }
        if (rlen) sb_put(s, run, rlen);
    }
    sb_puts(s, "\"");
}
static void sb_astr(sbuf *s, const char *a) {
    if (!a) { sb_puts(s, "\"\""); return; }
    WCHAR w[2048];
    int n = MultiByteToWideChar(CP_UTF8, 0, a, -1, w, 2048);
    if (n <= 0) {
        size_t alen = strlen(a);
        if (alen > 2047) alen = 2047;
        n = MultiByteToWideChar(CP_UTF8, 0, a, (int)alen, w, 2047);
        w[n > 0 ? n : 0] = 0;
    } else {
        w[2047] = 0;
    }
    sb_wstr(s, w);
}
static void emit(sbuf *s) {
    fwrite(s->buf, 1, s->len, stdout);
    fputc('\n', stdout);
    fflush(stdout);
    free(s->buf);
}
static void reply_error(const char *code, const char *msg) {
    sbuf s = {0};
    sb_puts(&s, "{\"ok\":false,\"error\":");
    sb_astr(&s, code);
    sb_puts(&s, ",\"message\":");
    sb_astr(&s, msg);
    sb_puts(&s, "}");
    emit(&s);
}

/* ------------------------------------------------------------------- input */
/* Flat-JSON reader: scans top-level "key": tokens while skipping string values. */

static const char *skip_jstr(const char *p) {
    if (*p != '"') return p;
    p++;
    while (*p && *p != '"') {
        if (*p == '\\' && p[1]) p += 2;
        else p++;
    }
    return *p == '"' ? p + 1 : p;
}
static const char *jfind(const char *line, const char *key) {
    size_t klen = strlen(key);
    const char *p = line;
    int depth = 0;
    while (*p) {
        if (*p == '{' || *p == '[') { depth++; p++; continue; }
        if (*p == '}' || *p == ']') { if (depth > 0) depth--; p++; continue; }
        if (*p == '"') {
            const char *start = p + 1;
            const char *end = skip_jstr(p);
            const char *after = end;
            while (*after == ' ' || *after == '\t') after++;
            if (depth == 1 && *after == ':') {
                if (end > start && (size_t)(end - start - 1) == klen && !memcmp(start, key, klen)) {
                    after++;
                    while (*after == ' ' || *after == '\t') after++;
                    return after;
                }
                p = after + 1;
                continue;
            }
            p = end;
            continue;
        }
        p++;
    }
    return NULL;
}
static int is_hex(char c) {
    return (c >= '0' && c <= '9') || (c >= 'a' && c <= 'f') || (c >= 'A' && c <= 'F');
}
static int jstr(const char *line, const char *key, WCHAR *out, int cap) {
    if (!out || cap <= 0) return 0;
    out[0] = 0;
    const char *p = jfind(line, key);
    if (!p || *p != '"') return 0;
    p++;
    char tmp[8192];
    int n = 0;
    while (*p && *p != '"' && n < (int)sizeof tmp - 8) {
        if (*p == '\\' && p[1]) {
            p++;
            switch (*p) {
            case 'n': tmp[n++] = '\n'; break;
            case 'r': tmp[n++] = '\r'; break;
            case 't': tmp[n++] = '\t'; break;
            case 'b': tmp[n++] = '\b'; break;
            case 'f': tmp[n++] = '\f'; break;
            case 'u': {
                if (is_hex(p[1]) && is_hex(p[2]) && is_hex(p[3]) && is_hex(p[4])) {
                    unsigned v = 0;
                    sscanf(p + 1, "%4x", &v);
                    p += 4;
                    WCHAR wc[2] = {(WCHAR)v, 0};
                    n += WideCharToMultiByte(CP_UTF8, 0, wc, 1, tmp + n, 4, NULL, NULL);
                }
                break;
            }
            default: tmp[n++] = *p;
            }
            p++;
        } else tmp[n++] = *p++;
    }
    tmp[n] = 0;
    int got = MultiByteToWideChar(CP_UTF8, 0, tmp, -1, out, cap);
    if (got <= 0) {
        int trunc = n < cap - 1 ? n : cap - 1;
        got = trunc > 0 ? MultiByteToWideChar(CP_UTF8, 0, tmp, trunc, out, cap - 1) : 0;
        out[got > 0 && got < cap ? got : 0] = 0;
    } else {
        out[cap - 1] = 0;
    }
    return 1;
}
static long long jint(const char *line, const char *key, long long def) {
    const char *p = jfind(line, key);
    if (!p) return def;
    if (*p == '"') p++;
    char *end;
    long long v = strtoll(p, &end, 10);
    return end == p ? def : v;
}

/* --------------------------------------------------------------- utilities */

static WCHAR g_vcds_dir[MAX_PATH] = {0};

static int bound_alive(void) {
    DWORD code = 0;
    return g_pid && g_proc && GetExitCodeProcess(g_proc, &code) && code == STILL_ACTIVE;
}

static int is_vcds_window(HWND h) {
    DWORD pid = 0;
    if (!h || !IsWindow(h) || !bound_alive()) return 0;
    GetWindowThreadProcessId(h, &pid);
    return pid == g_pid;
}

static int is_lcode_pid(DWORD pid) {
    if (!pid || !bound_alive()) return 0;
    HANDLE p = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, FALSE, pid);
    if (!p) return 0;
    WCHAR path[MAX_PATH];
    DWORD n = MAX_PATH;
    int ok = 0;
    if (QueryFullProcessImageNameW(p, 0, path, &n) && n > 0) {
        WCHAR *base = wcsrchr(path, L'\\');
        if (base && !_wcsicmp(base + 1, L"LCode.exe")) {
            /* Exact directory match (reject subdirectories and prefix lookalikes). */
            size_t dlen = wcslen(g_vcds_dir);
            if (dlen > 0 && (size_t)(base - path + 1) == dlen && !_wcsnicmp(path, g_vcds_dir, dlen)) ok = 1;
        }
    }
    CloseHandle(p);
    return ok;
}

static int owned(HWND h) {
    DWORD pid = 0;
    if (!h || !IsWindow(h) || !bound_alive()) return 0;
    GetWindowThreadProcessId(h, &pid);
    return pid == g_pid || is_lcode_pid(pid);
}

static int root_enabled(HWND h) {
    HWND root = GetAncestor(h, GA_ROOT);
    return !root || IsWindowEnabled(root);
}
static HWND hwnd_arg(const char *line) {
    return (HWND)(ULONG_PTR)jint(line, "hwnd", 0);
}
#define MAX_TEXT_WCHARS 524288

/* Set when VCDS's UI thread stops answering (it blocks while connecting to an ECU). A snapshot then skips
   every further message for that window instead of waiting MSG_TIMEOUT_MS per control. */
static int g_quiet;

static int send_to(HWND h, UINT msg, WPARAM wp, LPARAM lp, LRESULT *res) {
    DWORD_PTR r = 0;
    if (g_quiet) return 0;
    if (!SendMessageTimeoutW(h, msg, wp, lp, SMTO_ABORTIFHUNG | SMTO_BLOCK, MSG_TIMEOUT_MS, &r)) {
        g_quiet = 1;
        return 0;
    }
    if (res) *res = (LRESULT)r;
    return 1;
}
static void get_text(HWND h, WCHAR *buf, int cap) {
    DWORD_PTR got = 0;
    buf[0] = 0;
    if (g_quiet || !SendMessageTimeoutW(h, WM_GETTEXT, cap, (LPARAM)buf,
                                        SMTO_ABORTIFHUNG | SMTO_BLOCK, MSG_TIMEOUT_MS, &got)) {
        if (!g_quiet) g_quiet = 1;
        buf[0] = 0;
    }
    buf[cap - 1] = 0;
}
/* Read full control text; uses stack_buf for small strings, heap for large Auto-Scan/Fault edits. */
static WCHAR *get_text_dyn(HWND h, WCHAR *stack_buf, int stack_cap, int *heap_out) {
    *heap_out = 0;
    LRESULT len = 0;
    if (send_to(h, WM_GETTEXTLENGTH, 0, 0, &len)) {
        if (len == 0) {
            stack_buf[0] = 0;
            return stack_buf;
        }
        if (len >= stack_cap) {
            int cap = (int)(len + 2 > MAX_TEXT_WCHARS ? MAX_TEXT_WCHARS : len + 2);
            WCHAR *big = malloc((size_t)cap * sizeof(WCHAR));
            if (big) {
                get_text(h, big, cap);
                *heap_out = 1;
                return big;
            }
        }
    }
    get_text(h, stack_buf, stack_cap);
    return stack_buf;
}
static const char *button_kind(LONG style) {
    switch (style & BS_TYPEMASK) {
    case BS_CHECKBOX: case BS_AUTOCHECKBOX: return "checkbox";
    case BS_3STATE: case BS_AUTO3STATE: return "checkbox3";
    case BS_RADIOBUTTON: case BS_AUTORADIOBUTTON: return "radio";
    case BS_GROUPBOX: return "groupbox";
    default: return "push";
    }
}

/* -------------------------------------------- cross-process memory helper */

typedef struct { HANDLE proc; void *remote; SIZE_T size; } rmem;

static int rmem_open(rmem *m, SIZE_T size) {
    m->proc = OpenProcess(PROCESS_VM_OPERATION | PROCESS_VM_READ | PROCESS_VM_WRITE |
                              PROCESS_QUERY_INFORMATION, FALSE, g_pid);
    if (!m->proc) return 0;
    m->remote = VirtualAllocEx(m->proc, NULL, size, MEM_COMMIT | MEM_RESERVE, PAGE_READWRITE);
    m->size = size;
    if (!m->remote) { CloseHandle(m->proc); return 0; }
    return 1;
}
static void rmem_close(rmem *m) {
    if (m->remote) VirtualFreeEx(m->proc, m->remote, 0, MEM_RELEASE);
    if (m->proc) CloseHandle(m->proc);
}
static int rmem_write(rmem *m, SIZE_T off, const void *src, SIZE_T n) {
    SIZE_T done = 0;
    return WriteProcessMemory(m->proc, (char *)m->remote + off, src, n, &done) && done == n;
}
static int rmem_read(rmem *m, SIZE_T off, void *dst, SIZE_T n) {
    SIZE_T done = 0;
    return ReadProcessMemory(m->proc, (char *)m->remote + off, dst, n, &done) && done == n;
}

/* ------------------------------------------------------- control details */

static void describe_listview(sbuf *s, HWND h) {
    LRESULT count = -1, top = -1, per_page = -1;
    send_to(h, LVM_GETITEMCOUNT, 0, 0, &count);
    send_to(h, LVM_GETTOPINDEX, 0, 0, &top);
    send_to(h, LVM_GETCOUNTPERPAGE, 0, 0, &per_page);
    LONG style = GetWindowLongW(h, GWL_STYLE);
    HWND header = NULL;
    LRESULT hr = 0;
    if (send_to(h, LVM_GETHEADER, 0, 0, &hr)) header = (HWND)hr;
    LRESULT cols = 0;
    if (header) send_to(header, HDM_GETITEMCOUNT, 0, 0, &cols);
    sb_printf(s, ",\"items\":%lld,\"top_index\":%lld,\"per_page\":%lld,\"owner_data\":%s,\"columns\":%lld",
              (long long)count, (long long)top, (long long)per_page,
              (style & LVS_OWNERDATA) ? "true" : "false", (long long)cols);
}
static void describe_list(sbuf *s, HWND h, int combo) {
    LRESULT count = -1, sel = -1, top = -1;
    send_to(h, combo ? CB_GETCOUNT : LB_GETCOUNT, 0, 0, &count);
    send_to(h, combo ? CB_GETCURSEL : LB_GETCURSEL, 0, 0, &sel);
    if (!combo) send_to(h, LB_GETTOPINDEX, 0, 0, &top);
    sb_printf(s, ",\"items\":%lld,\"selected\":%lld", (long long)count, (long long)sel);
    if (!combo) sb_printf(s, ",\"top_index\":%lld", (long long)top);
}
static void describe_tab(sbuf *s, HWND h) {
    LRESULT count = 0, sel = -1;
    send_to(h, TCM_GETITEMCOUNT, 0, 0, &count);
    send_to(h, TCM_GETCURSEL, 0, 0, &sel);
    sb_printf(s, ",\"selected\":%lld,\"tabs\":[", (long long)sel);
    rmem m = {0};
    if (count > 0 && is_vcds_window(h) && rmem_open(&m, sizeof(TCITEMW) + 512)) {
        for (int i = 0; i < count && i < 64; i++) {
            TCITEMW it = {0};
            it.mask = TCIF_TEXT;
            it.pszText = (LPWSTR)((char *)m.remote + sizeof(TCITEMW));
            it.cchTextMax = 250;
            WCHAR zero = 0, txt[256] = {0};
            rmem_write(&m, 0, &it, sizeof it);
            rmem_write(&m, sizeof(TCITEMW), &zero, sizeof zero);
            LRESULT ok = 0;
            send_to(h, TCM_GETITEMW, i, (LPARAM)m.remote, &ok);
            rmem_read(&m, sizeof(TCITEMW), txt, sizeof txt);
            txt[255] = 0;
            if (i) sb_puts(s, ",");
            sb_wstr(s, txt);
        }
        rmem_close(&m);
    }
    sb_puts(s, "]");
}

/* One control as a JSON object (no children). */
static void describe(sbuf *s, HWND h, int depth) {
    WCHAR cls[128] = {0}, text_stack[4096];
    int text_heap = 0;
    GetClassNameW(h, cls, 128);
    WCHAR *text = get_text_dyn(h, text_stack, 4096, &text_heap);
    LONG style = GetWindowLongW(h, GWL_STYLE);
    RECT r = {0};
    GetWindowRect(h, &r);
    HWND parent = GetAncestor(h, GA_PARENT);
    sb_printf(s, "{\"hwnd\":%llu,\"parent\":%llu,\"depth\":%d,\"class\":",
              (unsigned long long)(ULONG_PTR)h, (unsigned long long)(ULONG_PTR)parent, depth);
    sb_wstr(s, cls);
    sb_puts(s, ",\"text\":");
    sb_wstr(s, text);
    if (text_heap) free(text);
    sb_printf(s, ",\"id\":%d,\"style\":%ld,\"visible\":%s,\"enabled\":%s,\"rect\":[%ld,%ld,%ld,%ld]",
              GetDlgCtrlID(h), (long)style, IsWindowVisible(h) ? "true" : "false",
              IsWindowEnabled(h) ? "true" : "false", r.left, r.top, r.right, r.bottom);
    if (!_wcsicmp(cls, L"Button")) {
        const char *kind = button_kind(style);
        sb_printf(s, ",\"button_kind\":\"%s\"", kind);
        if (strcmp(kind, "push") && strcmp(kind, "groupbox")) {
            LRESULT st = 0;
            send_to(h, BM_GETCHECK, 0, 0, &st);
            sb_printf(s, ",\"checked\":%lld", (long long)st);
        }
    } else if (!_wcsicmp(cls, L"SysListView32")) {
        describe_listview(s, h);
    } else if (!_wcsicmp(cls, L"ListBox")) {
        describe_list(s, h, 0);
    } else if (!_wcsicmp(cls, L"ComboBox")) {
        describe_list(s, h, 1);
    } else if (!_wcsicmp(cls, L"SysTabControl32")) {
        describe_tab(s, h);
    }
    sb_puts(s, "}");
}

/* ------------------------------------------------------------- operations */

static WCHAR g_desktop[128] = L"";  /* the bridge's own hidden desktop, or "" for the user's desktop */

static void op_ping(void) {
    sbuf s = {0};
    sb_printf(&s, "{\"ok\":true,\"version\":\"%s\",\"helper_pid\":%lu,\"bound_pid\":%lu,\"desktop\":",
              HELPER_VERSION, GetCurrentProcessId(), g_pid);
    sb_wstr(&s, g_desktop);
    sb_puts(&s, "}");
    emit(&s);
}

/* VCDS_BRIDGE_DESKTOP names a desktop the bridge created so VCDS runs where the user never sees it and it can
   never take focus. EnumWindows only lists the calling thread's desktop, so the helper moves there first,
   before COM or anything else gives this thread a window. */
static int use_bridge_desktop(void) {
    DWORD n = GetEnvironmentVariableW(L"VCDS_BRIDGE_DESKTOP", g_desktop, 128);
    if (!n) return 1;
    if (n >= 128) { g_desktop[0] = 0; return 0; }
    HDESK d = OpenDesktopW(g_desktop, 0, FALSE, GENERIC_ALL);
    if (!d || !SetThreadDesktop(d)) {
        fprintf(stderr, "vcdshelper: cannot use desktop (error %lu)\n", GetLastError());
        return 0;
    }
    return 1;
}

static void op_processes(const char *line) {
    WCHAR want[260] = {0};
    jstr(line, "name", want, 260);
    HANDLE snap = CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0);
    PROCESSENTRY32W pe = {.dwSize = sizeof pe};
    sbuf s = {0};
    sb_puts(&s, "{\"ok\":true,\"processes\":[");
    int first = 1;
    if (snap != INVALID_HANDLE_VALUE && Process32FirstW(snap, &pe)) {
        do {
            if (want[0] && _wcsicmp(pe.szExeFile, want)) continue;
            if (!first) sb_puts(&s, ",");
            first = 0;
            sb_printf(&s, "{\"pid\":%lu,\"exe\":", pe.th32ProcessID);
            sb_wstr(&s, pe.szExeFile);
            sb_puts(&s, "}");
        } while (Process32NextW(snap, &pe));
    }
    if (snap != INVALID_HANDLE_VALUE) CloseHandle(snap);
    sb_puts(&s, "]}");
    emit(&s);
}

static int pid_is_vcds(DWORD pid) {
    HANDLE snap = CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0);
    PROCESSENTRY32W pe = {.dwSize = sizeof pe};
    int found = 0;
    if (snap != INVALID_HANDLE_VALUE && Process32FirstW(snap, &pe)) {
        do {
            if (pe.th32ProcessID == pid && !_wcsicmp(pe.szExeFile, L"VCDS.EXE")) found = 1;
        } while (!found && Process32NextW(snap, &pe));
    }
    if (snap != INVALID_HANDLE_VALUE) CloseHandle(snap);
    return found;
}

static void op_bind(const char *line) {
    DWORD pid = (DWORD)jint(line, "pid", 0);
    if (!pid_is_vcds(pid)) { reply_error("not_vcds", "pid is not a VCDS.EXE process"); return; }
    HANDLE p = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, FALSE, pid);
    if (!p) { reply_error("no_process", "cannot open process"); return; }
    DWORD code = 0;
    GetExitCodeProcess(p, &code);
    WCHAR dir[MAX_PATH] = {0};
    if (code == STILL_ACTIVE) {
        WCHAR path[MAX_PATH];
        DWORD n = MAX_PATH;
        if (QueryFullProcessImageNameW(p, 0, path, &n) && n > 0) {
            WCHAR *slash = wcsrchr(path, L'\\');
            if (slash) {
                slash[1] = 0;
                wcsncpy(dir, path, MAX_PATH - 1);
                dir[MAX_PATH - 1] = 0;
            }
        }
    }
    if (code != STILL_ACTIVE) { CloseHandle(p); reply_error("no_process", "process has exited"); return; }
    if (g_proc) CloseHandle(g_proc);
    g_proc = p;
    g_pid = pid;
    wcsncpy(g_vcds_dir, dir, MAX_PATH - 1);
    g_vcds_dir[MAX_PATH - 1] = 0;
    op_ping();
}

typedef struct { sbuf *s; int first; DWORD busy_tid; } topctx;

static BOOL CALLBACK top_cb(HWND h, LPARAM lp) {
    topctx *c = (topctx *)lp;
    if (!owned(h)) return TRUE;
    WCHAR title[512] = {0}, cls[128] = {0};
    GetWindowTextW(h, title, 512);
    GetClassNameW(h, cls, 128);
    RECT r = {0};
    GetWindowRect(h, &r);
    HWND owner = GetWindow(h, GW_OWNER);
    if (!c->first) sb_puts(c->s, ",");
    c->first = 0;
    sb_printf(c->s, "{\"hwnd\":%llu,\"owner\":%llu,\"title\":", (unsigned long long)(ULONG_PTR)h,
              (unsigned long long)(ULONG_PTR)owner);
    sb_wstr(c->s, title);
    sb_puts(c->s, ",\"class\":");
    sb_wstr(c->s, cls);
    sb_printf(c->s, ",\"visible\":%s,\"enabled\":%s,\"foreground\":%s,\"rect\":[%ld,%ld,%ld,%ld]}",
              IsWindowVisible(h) ? "true" : "false", IsWindowEnabled(h) ? "true" : "false",
              GetForegroundWindow() == h ? "true" : "false", r.left, r.top, r.right, r.bottom);
    return TRUE;
}

static void op_windows(void) {
    if (!g_pid) { reply_error("not_bound", "bind to a VCDS pid first"); return; }
    sbuf s = {0};
    topctx c = {&s, 1, 0};
    sb_puts(&s, "{\"ok\":true,\"windows\":[");
    EnumWindows(top_cb, (LPARAM)&c);
    sb_puts(&s, "]}");
    emit(&s);
}

typedef struct { sbuf *s; HWND root; int first; int count; } treectx;

static int depth_of(HWND h, HWND root) {
    int d = 0;
    while (h && h != root && d < 32) { h = GetAncestor(h, GA_PARENT); d++; }
    return d;
}
static BOOL CALLBACK tree_cb(HWND h, LPARAM lp) {
    treectx *c = (treectx *)lp;
    if (!c->first) sb_puts(c->s, ",");
    c->first = 0;
    describe(c->s, h, depth_of(h, c->root));
    c->count++;
    return c->count < 2000;
}

static void op_tree(const char *line) {
    HWND h = hwnd_arg(line);
    if (!owned(h)) { reply_error("stale_view", "window no longer exists or is not owned by bound VCDS"); return; }
    sbuf s = {0};
    treectx c = {&s, h, 1, 0};
    sb_puts(&s, "{\"ok\":true,\"window\":");
    describe(&s, h, 0);
    sb_puts(&s, ",\"controls\":[");
    EnumChildWindows(h, tree_cb, (LPARAM)&c);
    sb_printf(&s, "],\"count\":%d}", c.count);
    emit(&s);
}

static BOOL CALLBACK snap_cb(HWND h, LPARAM lp) {
    topctx *c = (topctx *)lp;
    if (!owned(h) || !IsWindowVisible(h)) return TRUE;
    WCHAR cls[128] = {0};
    GetClassNameW(h, cls, 128);
    if (!_wcsicmp(cls, L"IME") || !_wcsicmp(cls, L"Wine IME")) return TRUE;
    WCHAR title[512] = {0};
    GetWindowTextW(h, title, 512);
    RECT r = {0};
    GetWindowRect(h, &r);
    HWND owner = GetWindow(h, GW_OWNER);
    if (!c->first) sb_puts(c->s, ",");
    c->first = 0;
    sb_printf(c->s, "{\"hwnd\":%llu,\"owner\":%llu,\"title\":", (unsigned long long)(ULONG_PTR)h,
              (unsigned long long)(ULONG_PTR)owner);
    sb_wstr(c->s, title);
    sb_puts(c->s, ",\"class\":");
    sb_wstr(c->s, cls);
    sb_printf(c->s, ",\"visible\":true,\"enabled\":%s,\"foreground\":%s,\"rect\":[%ld,%ld,%ld,%ld],\"controls\":[",
              IsWindowEnabled(h) ? "true" : "false", GetForegroundWindow() == h ? "true" : "false",
              r.left, r.top, r.right, r.bottom);
    /* Probe once per UI thread: a blocked VCDS then costs one MSG_TIMEOUT_MS per snapshot,
       not one per control. A thread that is merely slow still answers within the same limit. */
    DWORD tid = GetWindowThreadProcessId(h, NULL);
    DWORD_PTR ignored = 0;
    if (tid == c->busy_tid)
        g_quiet = 1;
    else if (!SendMessageTimeoutW(h, WM_NULL, 0, 0, SMTO_ABORTIFHUNG | SMTO_BLOCK, MSG_TIMEOUT_MS, &ignored)) {
        g_quiet = 1;
        c->busy_tid = tid;
    }
    treectx tc = {c->s, h, 1, 0};
    EnumChildWindows(h, tree_cb, (LPARAM)&tc);
    sb_printf(c->s, "],\"busy\":%s}", g_quiet ? "true" : "false");
    g_quiet = 0;
    return TRUE;
}

static void op_snapshot(void) {
    if (!g_pid) { reply_error("not_bound", "bind to a VCDS pid first"); return; }
    sbuf s = {0};
    topctx c = {&s, 1, 0};
    sb_puts(&s, "{\"ok\":true,\"windows\":[");
    EnumWindows(snap_cb, (LPARAM)&c);
    sb_puts(&s, "]}");
    emit(&s);
}

static void op_describe(const char *line) {
    HWND h = hwnd_arg(line);
    if (!owned(h)) { reply_error("stale_view", "control no longer exists"); return; }
    sbuf s = {0};
    sb_puts(&s, "{\"ok\":true,\"control\":");
    describe(&s, h, 0);
    sb_puts(&s, "}");
    emit(&s);
}

static void ok_simple(const char *extra) {
    sbuf s = {0};
    sb_puts(&s, "{\"ok\":true");
    if (extra) sb_puts(&s, extra);
    sb_puts(&s, "}");
    emit(&s);
}

static void op_click(const char *line) {
    HWND h = hwnd_arg(line);
    if (!owned(h)) { reply_error("stale_view", "control no longer exists"); return; }
    if (!IsWindowVisible(h) || !IsWindowEnabled(h) || !root_enabled(h)) {
        reply_error("not_actionable", "control or its window is hidden or disabled"); return;
    }
    /* Posted, not sent: a click that opens a modal dialog would otherwise block. */
    if (!PostMessageW(h, BM_CLICK, 0, 0)) { reply_error("post_failed", "PostMessage failed"); return; }
    ok_simple(",\"delivery\":\"posted\"");
}

static void op_command(const char *line) {
    /* WM_COMMAND to a window, e.g. a menu item id or IDOK/IDCANCEL on a dialog. */
    HWND h = hwnd_arg(line);
    if (!owned(h)) { reply_error("stale_view", "window no longer exists"); return; }
    if (!root_enabled(h)) { reply_error("not_actionable", "window is disabled"); return; }
    WPARAM id = (WPARAM)jint(line, "id", 0);
    if (!PostMessageW(h, WM_COMMAND, MAKEWPARAM(id, 0), 0)) { reply_error("post_failed", "PostMessage failed"); return; }
    ok_simple(",\"delivery\":\"posted\"");
}

static void op_set_text(const char *line) {
    HWND h = hwnd_arg(line);
    WCHAR text[4096] = {0};
    if (!owned(h)) { reply_error("stale_view", "control no longer exists"); return; }
    if (!IsWindowVisible(h) || !IsWindowEnabled(h) || !root_enabled(h)) {
        reply_error("not_actionable", "control or its window is hidden or disabled"); return;
    }
    WCHAR cls[64] = {0};
    GetClassNameW(h, cls, 64);
    if ((!_wcsicmp(cls, L"Edit") || !_wcsnicmp(cls, L"RichEdit", 8)) &&
        (GetWindowLongW(h, GWL_STYLE) & ES_READONLY)) {
        reply_error("not_actionable", "edit control is read-only"); return;
    }
    if (!jstr(line, "text", text, 4096)) { reply_error("bad_request", "missing text"); return; }
    LRESULT r = 0;
    if (!send_to(h, WM_SETTEXT, 0, (LPARAM)text, &r)) { reply_error("unknown_outcome", "WM_SETTEXT timed out"); return; }
    WCHAR back[4096];
    get_text(h, back, 4096);
    sbuf s = {0};
    sb_puts(&s, "{\"ok\":true,\"readback\":");
    sb_wstr(&s, back);
    sb_puts(&s, "}");
    emit(&s);
}

static void op_select(const char *line) {
    HWND h = hwnd_arg(line);
    if (!owned(h)) { reply_error("stale_view", "control no longer exists"); return; }
    if (!IsWindowVisible(h) || !IsWindowEnabled(h) || !root_enabled(h)) {
        reply_error("not_actionable", "control or its window is hidden or disabled"); return;
    }
    int idx = (int)jint(line, "index", -1);
    if (idx < 0) { reply_error("bad_request", "index must be >= 0"); return; }
    WCHAR cls[64] = {0};
    GetClassNameW(h, cls, 64);
    HWND parent = GetParent(h);
    int id = GetDlgCtrlID(h);
    LRESULT r = -1;
    if (!_wcsicmp(cls, L"SysTabControl32")) {
        if (!is_vcds_window(h)) { reply_error("unsupported", "cross-process tab select only supported for VCDS"); return; }
        /* VCDS swaps the page only on a click: TCM_SETCURFOCUS moves the selection, but VCDS never sees
           the change under Wine. So click the middle of the tab itself, synchronously. */
        RECT rc = {0};
        rmem m = {0};
        LRESULT found = 0;
        if (!rmem_open(&m, sizeof rc)) { reply_error("memory", "VirtualAllocEx failed"); return; }
        int ok_rect = send_to(h, TCM_GETITEMRECT, idx, (LPARAM)m.remote, &found);
        rmem_read(&m, 0, &rc, sizeof rc);
        rmem_close(&m);
        if (!ok_rect) { reply_error("unknown_outcome", "timeout"); return; }
        if (!found) { reply_error("bad_request", "no tab at that index"); return; }
        LPARAM pos = MAKELPARAM((rc.left + rc.right) / 2, (rc.top + rc.bottom) / 2);
        if (!send_to(h, WM_LBUTTONDOWN, MK_LBUTTON, pos, &r) || !send_to(h, WM_LBUTTONUP, 0, pos, &r)) {
            reply_error("unknown_outcome", "timeout"); return;
        }
        send_to(h, TCM_GETCURSEL, 0, 0, &r);
    } else if (!_wcsicmp(cls, L"ListBox")) {
        if (!send_to(h, LB_SETCURSEL, idx, 0, &r)) { reply_error("unknown_outcome", "timeout"); return; }
        if (r == LB_ERR) { reply_error("bad_request", "invalid ListBox index"); return; }
        PostMessageW(parent, WM_COMMAND, MAKEWPARAM(id, LBN_SELCHANGE), (LPARAM)h);
        send_to(h, LB_GETCURSEL, 0, 0, &r);
    } else if (!_wcsicmp(cls, L"ComboBox")) {
        if (!send_to(h, CB_SETCURSEL, idx, 0, &r)) { reply_error("unknown_outcome", "timeout"); return; }
        if (r == CB_ERR) { reply_error("bad_request", "invalid ComboBox index"); return; }
        PostMessageW(parent, WM_COMMAND, MAKEWPARAM(id, CBN_SELCHANGE), (LPARAM)h);
        send_to(h, CB_GETCURSEL, 0, 0, &r);
    } else if (!_wcsicmp(cls, L"SysListView32")) {
        if (!is_vcds_window(h)) { reply_error("unsupported", "cross-process ListView select only supported for VCDS"); return; }
        rmem m = {0};
        if (!rmem_open(&m, sizeof(LVITEMW))) { reply_error("memory", "VirtualAllocEx failed"); return; }
        LVITEMW it = {0};
        it.stateMask = LVIS_SELECTED | LVIS_FOCUSED;
        it.state = LVIS_SELECTED | LVIS_FOCUSED;
        rmem_write(&m, 0, &it, sizeof it);
        send_to(h, LVM_SETITEMSTATE, idx, (LPARAM)m.remote, &r);
        send_to(h, LVM_ENSUREVISIBLE, idx, FALSE, NULL);
        rmem_close(&m);
        send_to(h, LVM_GETNEXTITEM, -1, LVNI_SELECTED, &r);
    } else { reply_error("unsupported", "control type has no selection"); return; }
    sbuf s = {0};
    sb_printf(&s, "{\"ok\":true,\"selected\":%lld}", (long long)r);
    emit(&s);
}

static void op_items(const char *line) {
    HWND h = hwnd_arg(line);
    if (!owned(h)) { reply_error("stale_view", "control no longer exists"); return; }
    int off = (int)jint(line, "offset", 0), lim = (int)jint(line, "limit", 200);
    if (off < 0) off = 0;
    if (lim < 0) lim = 0;
    if (lim > 2000) lim = 2000;
    WCHAR cls[64] = {0};
    GetClassNameW(h, cls, 64);
    sbuf s = {0};
    LRESULT count = 0;
    if (!_wcsicmp(cls, L"ListBox") || !_wcsicmp(cls, L"ComboBox")) {
        int combo = !_wcsicmp(cls, L"ComboBox");
        send_to(h, combo ? CB_GETCOUNT : LB_GETCOUNT, 0, 0, &count);
        sb_printf(&s, "{\"ok\":true,\"source\":\"%s\",\"total\":%lld,\"offset\":%d,\"rows\":[",
                  combo ? "CB_GETLBTEXT" : "LB_GETTEXT", (long long)count, off);
        for (int i = off; i < count && (i - off) < lim; i++) {
            if (g_quiet) break;
            LRESULT len = 0;
            send_to(h, combo ? CB_GETLBTEXTLEN : LB_GETTEXTLEN, i, 0, &len);
            WCHAR *buf = calloc((size_t)(len > 0 ? len : 0) + 2, sizeof(WCHAR));
            if (buf && len >= 0) send_to(h, combo ? CB_GETLBTEXT : LB_GETTEXT, i, (LPARAM)buf, NULL);
            if (i > off) sb_puts(&s, ",");
            sb_puts(&s, "[");
            sb_wstr(&s, buf ? buf : L"");
            sb_puts(&s, "]");
            free(buf);
        }
        sb_puts(&s, g_quiet ? "],\"truncated\":true}" : "]}");
        emit(&s);
        return;
    }
    if (_wcsicmp(cls, L"SysListView32")) { free(s.buf); reply_error("unsupported", "not a list control"); return; }
    /* ListView: LVM_* are not marshalled, so LVITEMW and its text buffer must live in VCDS. */
    send_to(h, LVM_GETITEMCOUNT, 0, 0, &count);
    HWND header = NULL;
    LRESULT hr = 0, cols = 1;
    if (send_to(h, LVM_GETHEADER, 0, 0, &hr)) header = (HWND)hr;
    if (header) send_to(header, HDM_GETITEMCOUNT, 0, 0, &cols);
    if (cols < 1) cols = 1;
    LONG style = GetWindowLongW(h, GWL_STYLE);
    const SIZE_T textcap = 1024;
    if (!is_vcds_window(h)) {
        free(s.buf); reply_error("unsupported", "cross-process ListView read only supported for VCDS"); return;
    }
    rmem m = {0};
    if (!rmem_open(&m, sizeof(LVITEMW) + sizeof(HDITEMW) + textcap * sizeof(WCHAR))) {
        free(s.buf); reply_error("memory", "VirtualAllocEx failed"); return;
    }
    WCHAR *remote_text = (WCHAR *)((char *)m.remote + sizeof(LVITEMW) + sizeof(HDITEMW));
    SIZE_T text_off = sizeof(LVITEMW) + sizeof(HDITEMW);
    sb_printf(&s, "{\"ok\":true,\"source\":\"LVM_GETITEMTEXTW\",\"owner_data\":%s,\"total\":%lld,\"offset\":%d,\"columns\":[",
              (style & LVS_OWNERDATA) ? "true" : "false", (long long)count, off);
    for (int c = 0; c < cols && header; c++) {
        HDITEMW hd = {0};
        hd.mask = HDI_TEXT;
        hd.pszText = remote_text;
        hd.cchTextMax = (int)textcap - 1;
        WCHAR zero = 0;
        rmem_write(&m, text_off, &zero, sizeof zero);
        rmem_write(&m, sizeof(LVITEMW), &hd, sizeof hd);
        send_to(header, HDM_GETITEMW, c, (LPARAM)((char *)m.remote + sizeof(LVITEMW)), NULL);
        WCHAR txt[1024] = {0};
        rmem_read(&m, text_off, txt, sizeof txt);
        txt[1023] = 0;
        if (c) sb_puts(&s, ",");
        sb_wstr(&s, txt);
    }
    sb_puts(&s, "],\"rows\":[");
    for (int i = off; i < count && (i - off) < lim; i++) {
        if (g_quiet) break;
        if (i > off) sb_puts(&s, ",");
        sb_puts(&s, "[");
        for (int c = 0; c < cols; c++) {
            LVITEMW it = {0};
            it.iSubItem = c;
            it.pszText = remote_text;
            it.cchTextMax = (int)textcap - 1;
            rmem_write(&m, 0, &it, sizeof it);
            LRESULT n = 0;
            send_to(h, LVM_GETITEMTEXTW, i, (LPARAM)m.remote, &n);
            WCHAR txt[1024];
            txt[0] = 0;
            if (n > 0) {
                SIZE_T got = (SIZE_T)n >= textcap ? textcap - 1 : (SIZE_T)n;
                if (rmem_read(&m, text_off, txt, (got + 1) * sizeof(WCHAR)))
                    txt[got] = 0;
                else
                    txt[0] = 0;
            }
            if (c) sb_puts(&s, ",");
            sb_wstr(&s, txt);
        }
        sb_puts(&s, "]");
    }
    sb_puts(&s, "]");
    /* Checkbox lists (AMV channel selector): state image 2 = checked, 1 = unchecked. */
    LRESULT ex = 0;
    send_to(h, LVM_GETEXTENDEDLISTVIEWSTYLE, 0, 0, &ex);
    if (ex & LVS_EX_CHECKBOXES) {
        sb_puts(&s, ",\"checked\":[");
        for (int i = off; i < count && (i - off) < lim; i++) {
            if (g_quiet) break;
            LRESULT st = 0;
            send_to(h, LVM_GETITEMSTATE, i, LVIS_STATEIMAGEMASK, &st);
            sb_printf(&s, "%s%d", i > off ? "," : "", ((st & LVIS_STATEIMAGEMASK) >> 12) == 2);
        }
        sb_puts(&s, "]");
    }
    if (g_quiet) sb_puts(&s, ",\"truncated\":true");
    sb_puts(&s, "}");
    rmem_close(&m);
    emit(&s);
}

/* Tick or untick one row of a checkbox list view. The list view itself notifies VCDS
   (LVN_ITEMCHANGED), as a mouse click on the box would; the state is read back. */
static void op_check(const char *line) {
    HWND h = hwnd_arg(line);
    if (!owned(h)) { reply_error("stale_view", "control no longer exists"); return; }
    WCHAR cls[64] = {0};
    GetClassNameW(h, cls, 64);
    LRESULT ex = 0, count = 0, st = 0;
    if (_wcsicmp(cls, L"SysListView32") || !send_to(h, LVM_GETEXTENDEDLISTVIEWSTYLE, 0, 0, &ex) ||
        !(ex & LVS_EX_CHECKBOXES)) { reply_error("unsupported", "not a checkbox list view"); return; }
    if (!is_vcds_window(h)) { reply_error("unsupported", "cross-process ListView check only supported for VCDS"); return; }
    if (!IsWindowVisible(h) || !IsWindowEnabled(h) || !root_enabled(h)) {
        reply_error("not_actionable", "control or its window is hidden or disabled"); return;
    }
    int idx = (int)jint(line, "index", -1), want = jint(line, "checked", 1) ? 2 : 1;
    send_to(h, LVM_GETITEMCOUNT, 0, 0, &count);
    if (idx < 0 || idx >= count) { reply_error("bad_request", "index out of range"); return; }
    rmem m = {0};
    if (!rmem_open(&m, sizeof(LVITEMW))) { reply_error("memory", "VirtualAllocEx failed"); return; }
    LVITEMW it = {0};
    it.stateMask = LVIS_STATEIMAGEMASK;
    it.state = INDEXTOSTATEIMAGEMASK(want);
    rmem_write(&m, 0, &it, sizeof it);
    LRESULT r = 0;
    int sent = send_to(h, LVM_SETITEMSTATE, idx, (LPARAM)m.remote, &r);
    rmem_close(&m);
    if (!sent) { reply_error("unknown_outcome", "timeout"); return; }
    send_to(h, LVM_GETITEMSTATE, idx, LVIS_STATEIMAGEMASK, &st);
    sbuf s = {0};
    sb_printf(&s, "{\"ok\":true,\"checked\":%d}", ((st & LVIS_STATEIMAGEMASK) >> 12) == 2);
    emit(&s);
}

static void op_scroll(const char *line) {
    HWND h = hwnd_arg(line);
    if (!owned(h)) { reply_error("stale_view", "control no longer exists"); return; }
    int index = (int)jint(line, "index", 0);
    WCHAR cls[64] = {0};
    GetClassNameW(h, cls, 64);
    LRESULT r = 0;
    if (!_wcsicmp(cls, L"SysListView32")) send_to(h, LVM_ENSUREVISIBLE, index, FALSE, &r);
    else if (!_wcsicmp(cls, L"ListBox")) send_to(h, LB_SETTOPINDEX, index, 0, &r);
    else send_to(h, WM_VSCROLL, MAKEWPARAM(SB_THUMBPOSITION, index), 0, &r);
    ok_simple(NULL);
}

static void op_key(const char *line) {
    HWND h = hwnd_arg(line);
    if (!owned(h)) { reply_error("stale_view", "control no longer exists"); return; }
    if (!IsWindowVisible(h) || !IsWindowEnabled(h) || !root_enabled(h)) {
        reply_error("not_actionable", "control or its window is hidden or disabled"); return;
    }
    UINT vk = (UINT)jint(line, "vk", 0);
    PostMessageW(h, WM_KEYDOWN, vk, 1);
    PostMessageW(h, WM_KEYUP, vk, (LPARAM)0xC0000001);
    ok_simple(",\"delivery\":\"posted\"");
}

static void op_mouse(const char *line) {
    /* Window-scoped fallback for controls without semantic support. Client coordinates. */
    HWND h = hwnd_arg(line);
    if (!owned(h)) { reply_error("stale_view", "control no longer exists"); return; }
    if (!IsWindowVisible(h) || !IsWindowEnabled(h) || !root_enabled(h)) {
        reply_error("not_actionable", "control or its window is hidden or disabled"); return;
    }
    int x = (int)jint(line, "x", 0), y = (int)jint(line, "y", 0);
    int dbl = (int)jint(line, "double", 0);
    LPARAM pos = MAKELPARAM(x, y);
    PostMessageW(h, WM_LBUTTONDOWN, MK_LBUTTON, pos);
    PostMessageW(h, WM_LBUTTONUP, 0, pos);
    if (dbl) {
        PostMessageW(h, WM_LBUTTONDBLCLK, MK_LBUTTON, pos);
        PostMessageW(h, WM_LBUTTONUP, 0, pos);
    }
    ok_simple(",\"delivery\":\"posted\"");
}

static void op_close(const char *line) {
    HWND h = hwnd_arg(line);
    if (!owned(h)) { reply_error("stale_view", "window no longer exists"); return; }
    PostMessageW(h, WM_CLOSE, 0, 0);
    ok_simple(",\"delivery\":\"posted\"");
}

/* 0.7.1: another program hid VCDS's window (SW_HIDE). The helper runs on the bridge's desktop, so it can show it
 * there again without focus; the bridge's own thread cannot (it is on the user's desktop). */
static void op_unhide(const char *line) {
    HWND h = hwnd_arg(line);
    if (!owned(h)) { reply_error("stale_view", "window no longer exists"); return; }
    if (GetAncestor(h, GA_ROOT) != h) { reply_error("bad_request", "not a top-level window"); return; }
    ShowWindowAsync(h, SW_SHOWNOACTIVATE);  /* async: a hung VCDS must not hang the helper */
    Sleep(150);
    ok_simple(IsWindowVisible(h) ? ",\"visible\":true" : ",\"visible\":false");
}

static void op_menu(const char *line) {
    HWND h = hwnd_arg(line);
    if (!owned(h)) { reply_error("stale_view", "window no longer exists"); return; }
    HMENU menu = GetMenu(h);
    sbuf s = {0};
    sb_puts(&s, "{\"ok\":true,\"items\":[");
    int first = 1;
    /* Two levels are enough for VCDS; submenu items carry their command id. */
    for (int i = 0; menu && i < GetMenuItemCount(menu); i++) {
        WCHAR name[256] = {0};
        GetMenuStringW(menu, i, name, 256, MF_BYPOSITION);
        HMENU sub = GetSubMenu(menu, i);
        for (int j = 0; sub && j < GetMenuItemCount(sub); j++) {
            WCHAR item[256] = {0};
            GetMenuStringW(sub, j, item, 256, MF_BYPOSITION);
            UINT id = GetMenuItemID(sub, j);
            UINT st = GetMenuState(sub, j, MF_BYPOSITION);
            if (!first) sb_puts(&s, ",");
            first = 0;
            sb_puts(&s, "{\"menu\":");
            sb_wstr(&s, name);
            sb_puts(&s, ",\"item\":");
            sb_wstr(&s, item);
            sb_printf(&s, ",\"id\":%u,\"enabled\":%s,\"checked\":%s}", id,
                      (st & (MF_GRAYED | MF_DISABLED)) ? "false" : "true",
                      (st & MF_CHECKED) ? "true" : "false");
        }
    }
    sb_puts(&s, "]}");
    emit(&s);
}

/* Window-bounded capture to a 24-bit BMP; PNG conversion happens on Linux. */
static void op_capture(const char *line) {
    HWND h = hwnd_arg(line);
    WCHAR path[1024] = {0};
    if (!owned(h)) { reply_error("stale_view", "window no longer exists"); return; }
    if (!jstr(line, "path", path, 1024)) { reply_error("bad_request", "path required"); return; }
    RECT r;
    GetWindowRect(h, &r);
    int w = r.right - r.left, ht = r.bottom - r.top;
    if (w <= 0 || ht <= 0 || w > 8192 || ht > 8192) { reply_error("bad_window", "empty window rect"); return; }
    HDC screen = GetDC(NULL);
    HDC mem = CreateCompatibleDC(screen);
    BITMAPINFO bi = {0};
    bi.bmiHeader.biSize = sizeof(BITMAPINFOHEADER);
    bi.bmiHeader.biWidth = w;
    bi.bmiHeader.biHeight = ht;
    bi.bmiHeader.biPlanes = 1;
    bi.bmiHeader.biBitCount = 24;
    bi.bmiHeader.biCompression = BI_RGB;
    void *bits = NULL;
    HBITMAP bmp = CreateDIBSection(screen, &bi, DIB_RGB_COLORS, &bits, NULL, 0);
    if (!bmp || !bits) {
        if (bmp) DeleteObject(bmp);
        DeleteDC(mem);
        ReleaseDC(NULL, screen);
        reply_error("io", "CreateDIBSection failed");
        return;
    }
    HGDIOBJ old = SelectObject(mem, bmp);
    int stride = ((w * 3) + 3) & ~3;
    const char *method = "PrintWindow";
    int painted = PrintWindow(h, mem, 0);
    GdiFlush();
    if (painted) {
        /* Wine's PrintWindow can return TRUE while leaving the DIB all-zero; fall back to BitBlt. */
        const unsigned char *p = (const unsigned char *)bits;
        size_t total = (size_t)stride * (size_t)ht;
        int nonzero = 0;
        for (size_t i = 0; i < total; i++) {
            if (p[i]) { nonzero = 1; break; }
        }
        painted = nonzero;
    }
    if (!painted) {
        method = "BitBlt-screen";
        BitBlt(mem, 0, 0, w, ht, screen, r.left, r.top, SRCCOPY);
        GdiFlush();
    }
    BITMAPFILEHEADER fh = {0};
    fh.bfType = 0x4D42;
    fh.bfOffBits = sizeof fh + sizeof(BITMAPINFOHEADER);
    fh.bfSize = fh.bfOffBits + (DWORD)(stride * ht);
    HANDLE f = CreateFileW(path, GENERIC_WRITE, 0, NULL, CREATE_ALWAYS, 0, NULL);
    int ok = 0;
    if (f != INVALID_HANDLE_VALUE) {
        DWORD wr;
        ok = WriteFile(f, &fh, sizeof fh, &wr, NULL) &&
             WriteFile(f, &bi.bmiHeader, sizeof(BITMAPINFOHEADER), &wr, NULL) &&
             WriteFile(f, bits, (DWORD)(stride * ht), &wr, NULL);
        CloseHandle(f);
    }
    SelectObject(mem, old);
    DeleteObject(bmp);
    DeleteDC(mem);
    ReleaseDC(NULL, screen);
    if (!ok) { reply_error("io", "could not write bitmap"); return; }
    sbuf s = {0};
    sb_printf(&s, "{\"ok\":true,\"width\":%d,\"height\":%d,\"method\":\"%s\"}", w, ht, method);
    emit(&s);
}

/* ------------------------------------------------- MSAA and UI Automation */

static void msaa_walk(sbuf *s, IAccessible *acc, int depth, int *count) {
    if (depth > 6 || *count > 1500) return;
    long n = 0;
    IAccessible_get_accChildCount(acc, &n);
    if (n <= 0) return;
    VARIANT *kids = calloc((size_t)n, sizeof(VARIANT));
    long got = 0;
    if (SUCCEEDED(AccessibleChildren(acc, 0, n, kids, &got))) {
        for (long i = 0; i < got; i++) {
            IAccessible *child = NULL;
            VARIANT self;
            VariantInit(&self);
            if (kids[i].vt == VT_DISPATCH && kids[i].pdispVal) {
                IDispatch_QueryInterface(kids[i].pdispVal, &IID_IAccessible, (void **)&child);
                self.vt = VT_I4; self.lVal = CHILDID_SELF;
            } else if (kids[i].vt == VT_I4) {
                child = acc; IAccessible_AddRef(acc);
                self = kids[i];
            }
            if (child) {
                BSTR name = NULL, action = NULL;
                VARIANT role, state;
                VariantInit(&role); VariantInit(&state);
                IAccessible_get_accName(child, self, &name);
                IAccessible_get_accRole(child, self, &role);
                IAccessible_get_accState(child, self, &state);
                IAccessible_get_accDefaultAction(child, self, &action);
                if (*count) sb_puts(s, ",");
                (*count)++;
                sb_printf(s, "{\"depth\":%d,\"role\":%ld,\"state\":%ld,\"name\":", depth,
                          role.vt == VT_I4 ? role.lVal : -1L, state.vt == VT_I4 ? state.lVal : -1L);
                sb_wstr(s, name);
                sb_puts(s, ",\"default_action\":");
                sb_wstr(s, action);
                sb_puts(s, "}");
                SysFreeString(name);
                SysFreeString(action);
                if (kids[i].vt == VT_DISPATCH) msaa_walk(s, child, depth + 1, count);
                IAccessible_Release(child);
            }
            VariantClear(&kids[i]);
        }
    }
    free(kids);
}

typedef struct { sbuf *s; int count; } msaactx;

/* Per-control MSAA: the client object of each child window, CHILDID_SELF. */
static BOOL CALLBACK msaa_ctl_cb(HWND h, LPARAM lp) {
    msaactx *c = (msaactx *)lp;
    IAccessible *acc = NULL;
    VARIANT self, role, state;
    VariantInit(&role); VariantInit(&state);
    self.vt = VT_I4; self.lVal = CHILDID_SELF;
    BSTR name = NULL, action = NULL;
    HRESULT hr = AccessibleObjectFromWindow(h, (DWORD)OBJID_CLIENT, &IID_IAccessible, (void **)&acc);
    if (c->count) sb_puts(c->s, ",");
    c->count++;
    sb_printf(c->s, "{\"hwnd\":%llu", (unsigned long long)(ULONG_PTR)h);
    if (SUCCEEDED(hr) && acc) {
        IAccessible_get_accName(acc, self, &name);
        IAccessible_get_accRole(acc, self, &role);
        IAccessible_get_accState(acc, self, &state);
        IAccessible_get_accDefaultAction(acc, self, &action);
        sb_printf(c->s, ",\"role\":%ld,\"state\":%ld,\"name\":", role.vt == VT_I4 ? role.lVal : -1L,
                  state.vt == VT_I4 ? state.lVal : -1L);
        sb_wstr(c->s, name);
        sb_puts(c->s, ",\"default_action\":");
        sb_wstr(c->s, action);
        SysFreeString(name);
        SysFreeString(action);
        IAccessible_Release(acc);
    } else {
        sb_printf(c->s, ",\"hresult\":%ld", (long)hr);
    }
    sb_puts(c->s, "}");
    return c->count < 2000;
}

static void op_msaa_controls(const char *line) {
    HWND h = hwnd_arg(line);
    if (!owned(h)) { reply_error("stale_view", "window no longer exists"); return; }
    sbuf s = {0};
    msaactx c = {&s, 0};
    sb_puts(&s, "{\"ok\":true,\"source\":\"MSAA-per-control\",\"nodes\":[");
    EnumChildWindows(h, msaa_ctl_cb, (LPARAM)&c);
    sb_printf(&s, "],\"count\":%d}", c.count);
    emit(&s);
}

static void op_msaa(const char *line) {
    HWND h = hwnd_arg(line);
    if (!owned(h)) { reply_error("stale_view", "window no longer exists"); return; }
    IAccessible *acc = NULL;
    HRESULT hr = AccessibleObjectFromWindow(h, (DWORD)OBJID_CLIENT, &IID_IAccessible, (void **)&acc);
    if (FAILED(hr) || !acc) { reply_error("msaa_unavailable", "AccessibleObjectFromWindow failed"); return; }
    sbuf s = {0};
    int count = 0;
    sb_puts(&s, "{\"ok\":true,\"source\":\"MSAA\",\"nodes\":[");
    msaa_walk(&s, acc, 1, &count);
    sb_printf(&s, "],\"count\":%d}", count);
    IAccessible_Release(acc);
    emit(&s);
}

#ifndef __IUIAutomation_INTERFACE_DEFINED__
/* Older MinGW (e.g. 8.1 bundled with Code::Blocks) ships uiautomation.h without the C interfaces.
   UIA is a diagnostic fallback only, so build without it rather than demand a newer compiler. */
static void op_uia(const char *line) {
    (void)line;
    reply_error("uia_unavailable", "helper was built without UI Automation headers");
}
#else
static void op_uia(const char *line) {
    HWND h = hwnd_arg(line);
    if (!owned(h)) { reply_error("stale_view", "window no longer exists"); return; }
    IUIAutomation *uia = NULL;
    HRESULT hr = CoCreateInstance(&CLSID_CUIAutomation, NULL, CLSCTX_INPROC_SERVER,
                                  &IID_IUIAutomation, (void **)&uia);
    if (FAILED(hr) || !uia) { reply_error("uia_unavailable", "CUIAutomation not available"); return; }
    IUIAutomationElement *root = NULL;
    hr = IUIAutomation_ElementFromHandle(uia, h, &root);
    if (FAILED(hr) || !root) { IUIAutomation_Release(uia); reply_error("uia_unavailable", "ElementFromHandle failed"); return; }
    IUIAutomationCondition *cond = NULL;
    IUIAutomation_CreateTrueCondition(uia, &cond);
    IUIAutomationElementArray *arr = NULL;
    hr = IUIAutomationElement_FindAll(root, TreeScope_Descendants, cond, &arr);
    sbuf s = {0};
    sb_puts(&s, "{\"ok\":true,\"source\":\"UIA\",\"nodes\":[");
    int len = 0, emitted = 0;
    if (SUCCEEDED(hr) && arr) {
        IUIAutomationElementArray_get_Length(arr, &len);
        for (int i = 0; i < len && i < 1500; i++) {
            IUIAutomationElement *el = NULL;
            IUIAutomationElementArray_GetElement(arr, i, &el);
            if (!el) continue;
            BSTR name = NULL;
            CONTROLTYPEID type = 0;
            BOOL enabled = FALSE;
            IUIAutomationElement_get_CurrentName(el, &name);
            IUIAutomationElement_get_CurrentControlType(el, &type);
            IUIAutomationElement_get_CurrentIsEnabled(el, &enabled);
            IUnknown *invoke = NULL;
            IUIAutomationElement_GetCurrentPattern(el, UIA_InvokePatternId, &invoke);
            if (emitted++) sb_puts(&s, ",");
            sb_printf(&s, "{\"control_type\":%d,\"enabled\":%s,\"invoke\":%s,\"name\":", type,
                      enabled ? "true" : "false", invoke ? "true" : "false");
            sb_wstr(&s, name);
            sb_puts(&s, "}");
            if (invoke) IUnknown_Release(invoke);
            SysFreeString(name);
            IUIAutomationElement_Release(el);
        }
        IUIAutomationElementArray_Release(arr);
    }
    sb_printf(&s, "],\"count\":%d}", len);
    if (cond) IUIAutomationCondition_Release(cond);
    IUIAutomationElement_Release(root);
    IUIAutomation_Release(uia);
    emit(&s);
}
#endif

/* ------------------------------------------------------------------- main */

int main(void) {
    if (!use_bridge_desktop()) return 3;
    char *line = malloc(65536);
    CoInitializeEx(NULL, COINIT_APARTMENTTHREADED);
    setvbuf(stdout, NULL, _IOFBF, 1 << 16);
    fprintf(stderr, "vcdshelper %s ready\n", HELPER_VERSION);
    while (fgets(line, 65536, stdin)) {
        size_t llen = strlen(line);
        if (llen == 65535 && line[llen - 1] != '\n') {
            int ch;
            while ((ch = fgetc(stdin)) != EOF && ch != '\n') {}
            reply_error("bad_request", "request line exceeds 64KB limit");
            continue;
        }
        WCHAR op[64] = {0};
        if (!jstr(line, "op", op, 64)) { reply_error("bad_request", "missing op"); continue; }
        g_quiet = 0;  /* every op starts by talking to VCDS normally */
        if (!wcscmp(op, L"ping")) op_ping();
        else if (!wcscmp(op, L"processes")) op_processes(line);
        else if (!wcscmp(op, L"bind")) op_bind(line);
        else if (!wcscmp(op, L"windows")) op_windows();
        else if (!wcscmp(op, L"tree")) op_tree(line);
        else if (!wcscmp(op, L"snapshot")) op_snapshot();
        else if (!wcscmp(op, L"describe")) op_describe(line);
        else if (!wcscmp(op, L"click")) op_click(line);
        else if (!wcscmp(op, L"command")) op_command(line);
        else if (!wcscmp(op, L"set_text")) op_set_text(line);
        else if (!wcscmp(op, L"select")) op_select(line);
        else if (!wcscmp(op, L"check")) op_check(line);
        else if (!wcscmp(op, L"items")) op_items(line);
        else if (!wcscmp(op, L"scroll")) op_scroll(line);
        else if (!wcscmp(op, L"key")) op_key(line);
        else if (!wcscmp(op, L"mouse")) op_mouse(line);
        else if (!wcscmp(op, L"close")) op_close(line);
        else if (!wcscmp(op, L"unhide")) op_unhide(line);
        else if (!wcscmp(op, L"menu")) op_menu(line);
        else if (!wcscmp(op, L"capture")) op_capture(line);
        else if (!wcscmp(op, L"msaa")) op_msaa(line);
        else if (!wcscmp(op, L"msaa_controls")) op_msaa_controls(line);
        else if (!wcscmp(op, L"uia")) op_uia(line);
        else if (!wcscmp(op, L"quit")) { ok_simple(NULL); break; }
        else reply_error("bad_request", "unknown op");
    }
    CoUninitialize();
    return 0;
}

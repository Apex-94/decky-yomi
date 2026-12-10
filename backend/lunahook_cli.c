/* Headless Win32/Win64 CLI host for LunaHost32.dll / LunaHost64.dll.
 *
 * Speaks TextractorCLI-compatible UTF-16LE stdin/stdout lines so Decky Yomi's
 * Proton runner can use LunaHook's 250+ engine matchers (and H-codes) under Wine/Proton.
 */
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <fcntl.h>
#include <io.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <wchar.h>

typedef struct {
    DWORD processId;
    uint64_t addr;
    uint64_t ctx;
    uint64_t ctx2;
} ThreadParam;

#if defined(__STDC_VERSION__) && __STDC_VERSION__ >= 201112L
_Static_assert(sizeof(ThreadParam) == 32, "ThreadParam size must match MSVC ABI");
#endif

typedef enum {
    HOSTINFO_Console = 0,
    HOSTINFO_Warning = 1,
    HOSTINFO_EmuWarning = 2,
    HOSTINFO_EmuConnected = 3,
    HOSTINFO_EngineType = 4,
} HOSTINFO;

typedef void (*ProcessEvent)(DWORD pid);
typedef void (*ThreadEvent_maybe_embed)(const wchar_t *hookcode, const char *hookname, ThreadParam tp, bool isembedable);
typedef void (*ThreadEvent)(const wchar_t *hookcode, const char *hookname, ThreadParam tp);
typedef void (*OutputCallback)(const wchar_t *hookcode, const char *hookname, ThreadParam tp, const wchar_t *text);
typedef void (*HostInfoHandler)(HOSTINFO type, const wchar_t *log);
typedef void (*HookInsertHandler)(DWORD pid, uint64_t address, const wchar_t *hookcode);
typedef void (*EmbedCallback)(const wchar_t *text, ThreadParam tp);
typedef wchar_t *(*I18NQueryCallback)(const wchar_t *text);
typedef void (*EmuGameInfoCallback)(const wchar_t *id, const wchar_t *title, const wchar_t *version);

typedef void (*FnLunaStart)(
    ProcessEvent,
    ProcessEvent,
    ThreadEvent_maybe_embed,
    ThreadEvent,
    OutputCallback,
    HostInfoHandler,
    HookInsertHandler,
    EmbedCallback,
    I18NQueryCallback,
    EmuGameInfoCallback
);
typedef void (*FnLunaSettings)(int, int, int, int, bool);
typedef void (*FnLunaConnectProcess)(DWORD);
typedef bool (*FnLunaCheckIfNeedInject)(DWORD);
typedef void (*FnLunaDetachProcess)(DWORD);
typedef void (*FnLunaInsertHookCode)(DWORD, LPCWSTR);

static CRITICAL_SECTION g_out_cs;
static volatile LONG g_attached_pid = 0;
static volatile LONG g_exiting = 0;

static void print_console(DWORD pid, const wchar_t *msg) {
    if (!msg) return;
    EnterCriticalSection(&g_out_cs);
    wprintf(L"[0:%lX:FFFFFFFFFFFFFFFF:FFFFFFFFFFFFFFFF:FFFFFFFFFFFFFFFF:Console:HB0@0] LunaHook: %ls\n",
            (unsigned long)pid, msg);
    fflush(stdout);
    LeaveCriticalSection(&g_out_cs);
}

static void shutdown_now(DWORD pid) {
    if (InterlockedCompareExchange(&g_exiting, 1, 0) != 0) {
        return;
    }
    print_console(pid, L"process disconnected");
    Sleep(30);
    ExitProcess(0);
}

static DWORD WINAPI target_watch_thread(LPVOID param) {
    HANDLE proc = (HANDLE)param;
    DWORD pid = (DWORD)g_attached_pid;
    WaitForSingleObject(proc, INFINITE);
    CloseHandle(proc);
    shutdown_now(pid);
    return 0;
}

static bool start_target_watch(DWORD pid) {
    InterlockedExchange(&g_attached_pid, (LONG)pid);
    HANDLE proc = OpenProcess(SYNCHRONIZE, FALSE, pid);
    if (!proc) return false;
    HANDLE th = CreateThread(NULL, 0, target_watch_thread, (LPVOID)proc, 0, NULL);
    if (th) {
        CloseHandle(th);
        return true;
    }
    CloseHandle(proc);
    return false;
}

static void on_connect(DWORD pid) {
    print_console(pid, L"pipe connected");
}

static void on_disconnect(DWORD pid) {
    if (pid != 0 && (DWORD)g_attached_pid == pid) {
        shutdown_now(pid);
    } else {
        print_console(pid, L"process disconnected");
    }
}

static void on_thread_create(const wchar_t *hookcode, const char *hookname, ThreadParam tp, bool isembedable) {
    (void)hookcode;
    (void)hookname;
    (void)tp;
    (void)isembedable;
}

static void on_thread_destroy(const wchar_t *hookcode, const char *hookname, ThreadParam tp) {
    (void)hookcode;
    (void)hookname;
    (void)tp;
}

static void on_output(const wchar_t *hookcode, const char *hookname, ThreadParam tp, const wchar_t *text) {
    if (!text || !text[0]) return;
    wchar_t wname[128];
    if (!hookname || !hookname[0]) {
        wcscpy(wname, L"Unknown");
    } else {
        int n = MultiByteToWideChar(CP_UTF8, 0, hookname, -1, wname, 128);
        if (n <= 0) {
            MultiByteToWideChar(CP_ACP, 0, hookname, -1, wname, 128);
        }
        wname[127] = L'\0';
    }

    size_t len = wcslen(text);
    wchar_t *san = (wchar_t *)malloc((len + 1) * sizeof(wchar_t));
    if (!san) return;
    size_t out_i = 0;
    for (size_t i = 0; i < len; i++) {
        wchar_t c = text[i];
        if (c == L'\r') continue;
        if (c == L'\n') {
            san[out_i++] = (wchar_t)0x2028; /* Line Separator -> restored to \n in Python */
        } else {
            san[out_i++] = c;
        }
    }
    san[out_i] = L'\0';

    uint64_t handle = tp.addr ^ (tp.ctx << 1) ^ (tp.ctx2 << 2);
    if (handle == 0) handle = 1;

    EnterCriticalSection(&g_out_cs);
    wprintf(L"[%I64X:%lX:%I64X:%I64X:%I64X:%ls:%ls] %ls\n",
            (unsigned long long)handle,
            (unsigned long)tp.processId,
            (unsigned long long)tp.addr,
            (unsigned long long)tp.ctx,
            (unsigned long long)tp.ctx2,
            wname,
            hookcode ? hookcode : L"",
            san);
    fflush(stdout);
    LeaveCriticalSection(&g_out_cs);
    free(san);
}

static void on_host_info(HOSTINFO type, const wchar_t *log) {
    if (!log || !log[0]) return;
    if (type == HOSTINFO_EngineType) {
        wchar_t buf[512];
        _snwprintf(buf, 511, L"engine:%ls", log);
        buf[511] = L'\0';
        print_console(0, buf);
    } else {
        print_console(0, log);
    }
}

static void on_hook_insert(DWORD pid, uint64_t address, const wchar_t *hookcode) {
    wchar_t buf[512];
    _snwprintf(buf, 511, L"inserting hook: %ls (@0x%I64X)",
               hookcode ? hookcode : L"", (unsigned long long)address);
    buf[511] = L'\0';
    print_console(pid, buf);
}

static void on_embed(const wchar_t *text, ThreadParam tp) {
    (void)text;
    (void)tp;
}

static wchar_t *on_i18n(const wchar_t *text) {
    (void)text;
    return NULL;
}

static void on_emu_info(const wchar_t *id, const wchar_t *title, const wchar_t *version) {
    (void)id;
    (void)title;
    (void)version;
}

static bool inject_hook_dll(DWORD pid, const wchar_t *dll_path) {
    HANDLE proc = OpenProcess(
        PROCESS_CREATE_THREAD | PROCESS_QUERY_INFORMATION |
        PROCESS_VM_OPERATION | PROCESS_VM_WRITE | PROCESS_VM_READ,
        FALSE, pid
    );
    if (!proc) return false;
    size_t bytes = (wcslen(dll_path) + 1) * sizeof(wchar_t);
    LPVOID remote = VirtualAllocEx(proc, NULL, bytes, MEM_RESERVE | MEM_COMMIT, PAGE_READWRITE);
    bool ok = false;
    if (remote) {
        if (WriteProcessMemory(proc, remote, dll_path, bytes, NULL)) {
            LPTHREAD_START_ROUTINE load_lib = (LPTHREAD_START_ROUTINE)(void *)GetProcAddress(
                GetModuleHandleW(L"kernel32.dll"), "LoadLibraryW"
            );
            if (load_lib) {
                HANDLE th = CreateRemoteThread(proc, NULL, 0, load_lib, remote, 0, NULL);
                if (th) {
                    WaitForSingleObject(th, 10000);
                    CloseHandle(th);
                    ok = true;
                }
            }
        }
        VirtualFreeEx(proc, remote, 0, MEM_RELEASE);
    }
    CloseHandle(proc);
    return ok;
}

int main(void) {
    InitializeCriticalSection(&g_out_cs);
    _setmode(_fileno(stdout), _O_U16TEXT);
    _setmode(_fileno(stdin), _O_U16TEXT);

    wchar_t exe_dir[MAX_PATH];
    DWORD n = GetModuleFileNameW(NULL, exe_dir, MAX_PATH);
    if (n == 0 || n >= MAX_PATH) {
        fwprintf(stderr, L"Failed to resolve module path\n");
        return 1;
    }
    wchar_t *slash = wcsrchr(exe_dir, L'\\');
    if (slash) *(slash + 1) = L'\0';

#ifdef _WIN64
    const wchar_t *host_name = L"LunaHost64.dll";
    const wchar_t *hook_name = L"LunaHook64.dll";
#else
    const wchar_t *host_name = L"LunaHost32.dll";
    const wchar_t *hook_name = L"LunaHook32.dll";
#endif

    wchar_t host_path[MAX_PATH];
    wchar_t hook_path[MAX_PATH];
    _snwprintf(host_path, MAX_PATH - 1, L"%ls%ls", exe_dir, host_name);
    host_path[MAX_PATH - 1] = L'\0';
    _snwprintf(hook_path, MAX_PATH - 1, L"%ls%ls", exe_dir, hook_name);
    hook_path[MAX_PATH - 1] = L'\0';

    HMODULE host = LoadLibraryW(host_path);
    if (!host) {
        print_console(0, L"Failed to load LunaHost DLL");
        return 2;
    }

    FnLunaStart Luna_Start = (FnLunaStart)(void *)GetProcAddress(host, "Luna_Start");
    FnLunaSettings Luna_Settings = (FnLunaSettings)(void *)GetProcAddress(host, "Luna_Settings");
    FnLunaConnectProcess Luna_ConnectProcess = (FnLunaConnectProcess)(void *)GetProcAddress(host, "Luna_ConnectProcess");
    FnLunaCheckIfNeedInject Luna_CheckIfNeedInject = (FnLunaCheckIfNeedInject)(void *)GetProcAddress(host, "Luna_CheckIfNeedInject");
    FnLunaDetachProcess Luna_DetachProcess = (FnLunaDetachProcess)(void *)GetProcAddress(host, "Luna_DetachProcess");
    FnLunaInsertHookCode Luna_InsertHookCode = (FnLunaInsertHookCode)(void *)GetProcAddress(host, "Luna_InsertHookCode");

    if (!Luna_Start || !Luna_Settings || !Luna_ConnectProcess || !Luna_CheckIfNeedInject || !Luna_InsertHookCode) {
        print_console(0, L"Missing LunaHost exports");
        return 3;
    }

    Luna_Start(
        on_connect, on_disconnect, on_thread_create, on_thread_destroy,
        on_output, on_host_info, on_hook_insert, on_embed, on_i18n, on_emu_info
    );
    /* flushDelay=100ms, defaultCodepage=932 (Shift-JIS fallback), maxBufferSize=3000, maxHistory=1M, enablePCHooks=true */
    Luna_Settings(100, 932, 3000, 1000000, true);

    wprintf(L"Usage: {'attach'|'detach'|hookcode} -Pprocessid\n");
    fflush(stdout);

    wchar_t line[1024];
    while (fgetws(line, 1024, stdin)) {
        wchar_t cmd[512] = {0};
        DWORD pid = 0;
        if (swscanf(line, L"%511ls -P%lu", cmd, &pid) != 2 || pid == 0) {
            break;
        }
        if (_wcsicmp(cmd, L"attach") == 0) {
            if (!start_target_watch(pid)) {
                shutdown_now(pid);
                break;
            }
            Luna_ConnectProcess(pid);
            if (Luna_CheckIfNeedInject(pid)) {
                if (!inject_hook_dll(pid, hook_path)) {
                    print_console(pid, L"DLL injection failed");
                }
            }
        } else if (_wcsicmp(cmd, L"detach") == 0) {
            if (Luna_DetachProcess) Luna_DetachProcess(pid);
            break;
        } else {
            Luna_InsertHookCode(pid, cmd);
        }
    }
    return 0;
}

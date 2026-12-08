// wmic ???????? CTP ?????????????????? wmic ????? + ???
// ? wmic ? Windows 11 24H2+ ???? PowerShell Get-CimInstance ??????
#include <windows.h>
#include <stdio.h>
#include <string.h>

static int run_ps(const char *cls, const char *prop, const char *header) {
    char cmd[1024];
    snprintf(cmd, sizeof(cmd),
        "powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -Command "
        "\"Get-CimInstance -ClassName %s | Select-Object -ExpandProperty %s\"", cls, prop);
    SECURITY_ATTRIBUTES sa = { sizeof(sa), NULL, TRUE };
    HANDLE rd = NULL, wr = NULL;
    if (!CreatePipe(&rd, &wr, &sa, 0)) return 1;
    SetHandleInformation(rd, HANDLE_FLAG_INHERIT, 0);
    STARTUPINFOA si; memset(&si, 0, sizeof(si)); si.cb = sizeof(si);
    si.dwFlags = STARTF_USESTDHANDLES | STARTF_USESHOWWINDOW; si.wShowWindow = SW_HIDE;
    si.hStdOutput = wr; si.hStdError = wr; si.hStdInput = GetStdHandle(STD_INPUT_HANDLE);
    PROCESS_INFORMATION pi; memset(&pi, 0, sizeof(pi));
    if (!CreateProcessA(NULL, cmd, NULL, NULL, TRUE, CREATE_NO_WINDOW, NULL, NULL, &si, &pi)) { CloseHandle(rd); CloseHandle(wr); return 1; }
    CloseHandle(wr);
    char buf[4096]; DWORD n; char out[16384]; size_t len = 0;
    while (ReadFile(rd, buf, sizeof(buf), &n, NULL) && n > 0) { if (len + n < sizeof(out)) { memcpy(out + len, buf, n); len += n; } }
    out[len] = 0;
    WaitForSingleObject(pi.hProcess, 15000);
    DWORD code = 1; GetExitCodeProcess(pi.hProcess, &code);
    CloseHandle(pi.hProcess); CloseHandle(pi.hThread); CloseHandle(rd);
    // wmic ???????? + ??????????????????
    printf("%s  \r\n", header);
    char *line = strtok(out, "\r\n");
    while (line) { while (*line == ' ') line++; if (*line) printf("%s  \r\n", line); line = strtok(NULL, "\r\n"); }
    printf("\r\n");
    return (int)code;
}

int main(int argc, char **argv) {
    if (argc >= 4 && !_stricmp(argv[1], "diskdrive") && !_stricmp(argv[2], "get") && !_stricmp(argv[3], "serialnumber"))
        return run_ps("Win32_DiskDrive", "SerialNumber", "SerialNumber");
    if (argc >= 4 && !_stricmp(argv[1], "cpu") && !_stricmp(argv[2], "get") && !_stricmp(argv[3], "processorid"))
        return run_ps("Win32_Processor", "ProcessorId", "ProcessorId");
    if (argc >= 4 && !_stricmp(argv[1], "bios") && !_stricmp(argv[2], "get") && !_stricmp(argv[3], "serialnumber"))
        return run_ps("Win32_BIOS", "SerialNumber", "SerialNumber");
    fprintf(stderr, "wmic shim: unsupported arguments\r\n");
    return 1;
}

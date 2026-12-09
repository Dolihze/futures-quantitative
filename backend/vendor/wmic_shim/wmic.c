// wmic 兼容垫片：CTP 采集库登录时只会执行下面三条 wmic 命令取序列号，
// Windows 11 24H2+ 起系统不再带 wmic.exe，这里用 PowerShell Get-CimInstance 取同一份 WMI 数据，输出格式与原生 wmic 一致。
//
//   wmic CPU get ProcessorID
//   wmic bios get serialnumber
//   wmic diskdrive get serialnumber
//
// BIOS 序列号的特殊处理：DIY 组装机的 SMBIOS 整机序列号字段没人写入，保留的是 BIOS 出厂占位符
// （System Serial Number / Default string / To be filled by O.E.M. 等），监管系统会当成没采集到。
// Win32_BIOS.SerialNumber 是占位符时，依次回退到：
//   1. Win32_BaseBoard.SerialNumber（主板序列号）
//   2. Win32_ComputerSystemProduct.UUID（系统 UUID）
// 值是真实序列号（品牌整机）时原样输出，不做任何改动。
//
// 编译（需要 MSVC，vcvars64.bat 环境下）：cl /nologo /O2 /utf-8 wmic.c /Fe:wmic.exe
#include <windows.h>
#include <stdio.h>
#include <string.h>

#define OUT_MAX 16384

// 执行 PowerShell 取 WMI 属性。返回子进程退出码，输出（每行一个值，已去掉空行 / 行首空格）写入 out。
static int query_wmi(const char *cls, const char *prop, char *out, size_t out_size) {
    char cmd[1024];
    snprintf(cmd, sizeof(cmd),
        "powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -Command "
        "\"Get-CimInstance -ClassName %s | Select-Object -ExpandProperty %s\"", cls, prop);
    SECURITY_ATTRIBUTES sa = { sizeof(sa), NULL, TRUE };
    HANDLE rd = NULL, wr = NULL;
    out[0] = 0;
    if (!CreatePipe(&rd, &wr, &sa, 0)) return 1;
    SetHandleInformation(rd, HANDLE_FLAG_INHERIT, 0);
    STARTUPINFOA si; memset(&si, 0, sizeof(si)); si.cb = sizeof(si);
    si.dwFlags = STARTF_USESTDHANDLES | STARTF_USESHOWWINDOW; si.wShowWindow = SW_HIDE;
    si.hStdOutput = wr; si.hStdError = wr; si.hStdInput = GetStdHandle(STD_INPUT_HANDLE);
    PROCESS_INFORMATION pi; memset(&pi, 0, sizeof(pi));
    if (!CreateProcessA(NULL, cmd, NULL, NULL, TRUE, CREATE_NO_WINDOW, NULL, NULL, &si, &pi)) {
        CloseHandle(rd); CloseHandle(wr); return 1;
    }
    CloseHandle(wr);
    char buf[4096]; DWORD n; static char raw[OUT_MAX]; size_t len = 0;
    while (ReadFile(rd, buf, sizeof(buf), &n, NULL) && n > 0) {
        if (len + n < sizeof(raw)) { memcpy(raw + len, buf, n); len += n; }
    }
    raw[len] = 0;
    WaitForSingleObject(pi.hProcess, 15000);
    DWORD code = 1; GetExitCodeProcess(pi.hProcess, &code);
    CloseHandle(pi.hProcess); CloseHandle(pi.hThread); CloseHandle(rd);

    // 规整成「每行一个值」：去掉空行和行首空格
    size_t o = 0;
    char *save = NULL;
    for (char *line = strtok_s(raw, "\r\n", &save); line; line = strtok_s(NULL, "\r\n", &save)) {
        while (*line == ' ') line++;
        if (!*line) continue;
        size_t l = strlen(line);
        if (o + l + 2 >= out_size) break;
        memcpy(out + o, line, l); o += l; out[o++] = '\n';
    }
    out[o] = 0;
    return (int)code;
}

// wmic 输出格式：表头行 + 每个值一行 + 空行，行尾带两个空格
static void print_wmic(const char *header, const char *values) {
    printf("%s  \r\n", header);
    const char *p = values;
    while (*p) {
        const char *e = strchr(p, '\n');
        size_t l = e ? (size_t)(e - p) : strlen(p);
        if (l) printf("%.*s  \r\n", (int)l, p);
        p += l + (e ? 1 : 0);
    }
    printf("\r\n");
}

static int run_ps(const char *cls, const char *prop, const char *header) {
    static char out[OUT_MAX];
    int code = query_wmi(cls, prop, out, sizeof(out));
    print_wmic(header, out);
    return code;
}

static int ieq(const char *a, const char *b) { return _stricmp(a, b) == 0; }

// 是否是 BIOS / 主板厂商没填写时的占位符（或空值）
static int is_placeholder(const char *v) {
    char s[256]; size_t i = 0, j = 0;
    while (v[i] == ' ' || v[i] == '\t') i++;
    for (; v[i] && j < sizeof(s) - 1; i++) s[j++] = v[i];
    while (j > 0 && (s[j - 1] == ' ' || s[j - 1] == '\t' || s[j - 1] == '\r' || s[j - 1] == '\n')) j--;
    s[j] = 0;
    if (!*s) return 1;
    static const char *fake[] = {
        "System Serial Number", "Default string", "To be filled by O.E.M.", "To Be Filled By O.E.M.",
        "None", "N/A", "NA", "Not Specified", "Not Applicable", "Not Available", "Unknown",
        "SerialNumber", "Serial Number", "0", "00000000", "0000000000", "123456789", "1234567890",
        "xxxxxxxxxxxxxxxxxxxxxxxx", "Chassis Serial Number", "Base Board Serial Number", NULL
    };
    for (int k = 0; fake[k]; k++) if (ieq(s, fake[k])) return 1;
    // 全是同一个字符（0000.../FFFF...）也视为无效
    int same = 1;
    for (size_t k = 1; s[k]; k++) if (s[k] != s[0]) { same = 0; break; }
    if (same && strlen(s) >= 4) return 1;
    return 0;
}

// 取第一行（值本身可能有多行，序列号只看第一行）
static void first_line(const char *src, char *dst, size_t size) {
    size_t i = 0;
    while (src[i] && src[i] != '\n' && i < size - 1) { dst[i] = src[i]; i++; }
    dst[i] = 0;
}

static int run_bios_serial(void) {
    static char out[OUT_MAX], alt[OUT_MAX];
    char first[256];
    int code = query_wmi("Win32_BIOS", "SerialNumber", out, sizeof(out));
    first_line(out, first, sizeof(first));
    if (code == 0 && !is_placeholder(first)) {          // 真实序列号：原样输出
        print_wmic("SerialNumber", out);
        return 0;
    }
    // 占位符：回退主板序列号，再回退系统 UUID
    static const char *fallbacks[][2] = {
        { "Win32_BaseBoard", "SerialNumber" },
        { "Win32_ComputerSystemProduct", "UUID" },
    };
    for (int k = 0; k < 2; k++) {
        if (query_wmi(fallbacks[k][0], fallbacks[k][1], alt, sizeof(alt)) != 0) continue;
        first_line(alt, first, sizeof(first));
        if (!is_placeholder(first)) {
            print_wmic("SerialNumber", first);
            return 0;
        }
    }
    print_wmic("SerialNumber", out);                    // 都没有真实值：保持原样
    return code;
}

int main(int argc, char **argv) {
    if (argc >= 4 && !_stricmp(argv[1], "diskdrive") && !_stricmp(argv[2], "get") && !_stricmp(argv[3], "serialnumber"))
        return run_ps("Win32_DiskDrive", "SerialNumber", "SerialNumber");
    if (argc >= 4 && !_stricmp(argv[1], "cpu") && !_stricmp(argv[2], "get") && !_stricmp(argv[3], "processorid"))
        return run_ps("Win32_Processor", "ProcessorId", "ProcessorId");
    if (argc >= 4 && !_stricmp(argv[1], "bios") && !_stricmp(argv[2], "get") && !_stricmp(argv[3], "serialnumber"))
        return run_bios_serial();
    fprintf(stderr, "wmic shim: unsupported arguments\r\n");
    return 1;
}

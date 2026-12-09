"""重新编译 backend/vendor/eval/vnpy_ctp（评测版）的 Python 绑定（vnctptd / vnctpmd .pyd）并更新 ctp_constant.py。

为什么需要它：vnpy 官方的 vnpy_ctp 没有 CTP 看穿式监管「评测版」（6.7.10 CP）对应的发布，
评测版 API 的结构体 / 接口和官方 vnpy_ctp 6.7.11.x 不一致，所以要以 vnpy_ctp 源码为基础，对着评测版头文件重新编译绑定。
换 CTP API 版本、换 Python 版本（.pyd 文件名带 cpXY）时都要重跑本脚本。

用法（Windows，需要 Visual Studio Build Tools 的 C++ 工具集和 pybind11：pip install pybind11）：
    python scripts/build_ctp_pyd.py --api-dir <官方包里的 64 位 Windows 目录>
    例：python scripts/build_ctp_pyd.py --api-dir "C:\\Users\\me\\Desktop\\v6.7.10_CP_20250415_traderapi\\v6.7.10_CP_20250415_winApi\\traderapi\\20250415_traderapi64_se_windows"

--api-dir 目录里必须有：ThostFtdcTraderApi.h / ThostFtdcMdApi.h / ThostFtdcUserApiStruct.h / ThostFtdcUserApiDataType.h、
thosttraderapi_se.dll / thostmduserapi_se.dll 和对应的 .lib。

做了什么：
  1. 下载 vnpy_ctp 6.7.11.4 源码包（PyPI sdist），解压到 .build/ctp_pyd/ 下（已 gitignore）；
  2. 把官方头文件换进去（GBK 转 UTF-8），对 C++ 绑定源码打补丁，去掉 6.7.10 CP 没有的接口：
     - UserSession 查询（6.7.11 才有）；
     - 登录应答里的 LastLoginTime / ReserveInfo、申请单里的 ApplySrc（6.7.10 CP 没有这些字段）；
     - CreateFtdcTraderApi / CreateFtdcMdApi 的 bIsProductionMode 参数（6.7.10 CP 没有，评测 / 生产由前置自动区分）。
     Python 侧仍保留 production_mode 形参，网关代码不用改；
  3. 用 MSVC 编译两个 .pyd（/MT /std:c++17 /utf-8，不要加 /DWIN32，会引入 stdafx）；
  4. 用 sdist 里的生成器按官方头文件重新生成 ctp_constant.py；
  5. 把 .pyd、DLL、ctp_constant.py 复制进 backend/vendor/eval/vnpy_ctp/，并核对 API 版本串。

补丁里每一处都要求恰好命中一次，源码结构变了会直接报错，不会悄悄编出一个错的版本。
"""
import argparse
import glob
import io
import os
import re
import shutil
import subprocess
import sys
import tarfile
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WORK = os.path.join(ROOT, ".build", "ctp_pyd")
VENDOR_API = os.path.join(ROOT, "backend", "vendor", "eval", "vnpy_ctp", "api")

SDIST_VERSION = "6.7.11.4"
SDIST_URL = ("https://files.pythonhosted.org/packages/d2/9d/11a64ae00c45c72a9b5527189261fca2ece06f189a7a88b763b7e31c04ff/"
             f"vnpy_ctp-{SDIST_VERSION}.tar.gz")
EXPECT_VERSION_PREFIX = "v6.7.10_CP_"      # 装配后核对的 API 版本串前缀

HEADERS = ("ThostFtdcTraderApi.h", "ThostFtdcMdApi.h", "ThostFtdcUserApiStruct.h", "ThostFtdcUserApiDataType.h")
BINARIES = ("thosttraderapi_se.dll", "thostmduserapi_se.dll", "thosttraderapi_se.lib", "thostmduserapi_se.lib")


def step(msg):
    print(f"\n==> {msg}", flush=True)


def read_text(path):
    raw = open(path, "rb").read()
    for enc in ("utf-8", "gbk"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    raise SystemExit(f"无法识别编码：{path}")


def write_text(path, text):
    with open(path, "w", encoding="utf-8", newline="") as f:
        f.write(text)


def patch_once(text, old, new, what):
    """old 必须恰好出现一次，否则报错（源码结构变了说明补丁需要重新核对）。"""
    n = text.count(old)
    if n != 1:
        raise SystemExit(f"补丁失败：{what} 期望命中 1 次，实际 {n} 次")
    return text.replace(old, new)


def remove_block(text, start_pat, what):
    """删除以 start_pat（正则，匹配一个函数 / 语句头）开头的、花括号配平的整个块（含末尾可选分号）。恰好命中一次。"""
    ms = list(re.finditer(start_pat, text))
    if len(ms) != 1:
        raise SystemExit(f"补丁失败：{what} 期望命中 1 次，实际 {len(ms)} 次")
    i = text.index("{", ms[0].end() - 1) if text[ms[0].end() - 1] != "{" else ms[0].end() - 1
    depth, j = 0, i
    while True:
        c = text[j]
        depth += c == "{"
        depth -= c == "}"
        j += 1
        if depth == 0:
            break
    if text[j:j + 1] == ";":
        j += 1
    while text[j:j + 2] == "\r\n":      # 吃掉块后面的一个空行，避免留下连续空行
        j += 2
        break
    return text[:ms[0].start()] + text[j:]


def remove_lines(text, pattern, what, count=1):
    """删除整行匹配 pattern 的行，要求命中次数等于 count。"""
    lines = text.split("\r\n")
    keep = [ln for ln in lines if not re.search(pattern, ln)]
    got = len(lines) - len(keep)
    if got != count:
        raise SystemExit(f"补丁失败：{what} 期望删除 {count} 行，实际 {got} 行")
    return "\r\n".join(keep)


def fetch_sdist():
    src = os.path.join(WORK, f"vnpy_ctp-{SDIST_VERSION}")
    if os.path.isdir(src):
        print(f"已有源码包解压目录：{src}")
        return src
    os.makedirs(WORK, exist_ok=True)
    tgz = os.path.join(WORK, "sdist.tar.gz")
    if not os.path.exists(tgz) or os.path.getsize(tgz) < 10_000_000:
        print(f"下载 {SDIST_URL}（约 12MB，网络慢时需要几分钟）")
        urllib.request.urlretrieve(SDIST_URL, tgz)
    with tarfile.open(tgz) as t:
        t.extractall(WORK)
    return src


def install_headers(api_dir, src):
    """官方头文件（GBK）转 UTF-8 放进 sdist 的 include/ctp，生成器和编译都从这里读。"""
    inc = os.path.join(src, "vnpy_ctp", "api", "include", "ctp")
    for h in HEADERS:
        write_text(os.path.join(inc, h), read_text(os.path.join(api_dir, h)).replace("\r\n", "\n").replace("\n", "\r\n"))
    return inc


def patch_sources(src):
    base = os.path.join(src, "vnpy_ctp", "api", "vnctp")
    td_cpp, td_h = os.path.join(base, "vnctptd", "vnctptd.cpp"), os.path.join(base, "vnctptd", "vnctptd.h")
    md_cpp, md_h = os.path.join(base, "vnctpmd", "vnctpmd.cpp"), os.path.join(base, "vnctpmd", "vnctpmd.h")

    # ---- 交易 ----
    t = read_text(td_cpp)
    # UserSession 查询（6.7.11 才有）：回调入口、任务分发、处理函数、请求函数、pybind 跳板与导出
    t = remove_block(t, r"void TdApi::OnRspQryUserSession\([^)]*\)\r?\n\{", "OnRspQryUserSession")
    t = remove_block(t, r"\t\t\tcase ONRSPQRYUSERSESSION:\r?\n\t\t\t\{", "switch case ONRSPQRYUSERSESSION")
    t = remove_block(t, r"void TdApi::processRspQryUserSession\(Task\* task\)\r?\n\{", "processRspQryUserSession")
    t = remove_block(t, r"int TdApi::reqQryUserSession\([^)]*\)\r?\n\{", "reqQryUserSession")
    t = remove_block(t, r"\tvoid onRspQryUserSession\([^)]*\) override\r?\n\t\{", "PyTdApi.onRspQryUserSession 跳板")
    t = remove_lines(t, r'\.def\("reqQryUserSession"', ".def reqQryUserSession")
    t = remove_lines(t, r'\.def\("onRspQryUserSession"', ".def onRspQryUserSession")
    # 6.7.11 才有的字段
    t = remove_lines(t, r'data\["LastLoginTime"\]', "LastLoginTime", 1)
    t = remove_lines(t, r'data\["ReserveInfo"\] = toUtf\(task_data->ReserveInfo\)', "ReserveInfo", 1)
    t = remove_lines(t, r'data\["ApplySrc"\]', "ApplySrc", 2)
    # 6.7.10 CP 的 CreateFtdcTraderApi 只有一个参数；Python 侧形参保留（网关不用改），C++ 忽略它
    t = patch_once(t, "CThostFtdcTraderApi::CreateFtdcTraderApi(pszFlowPath.c_str(), bIsProductionMode)",
                   "CThostFtdcTraderApi::CreateFtdcTraderApi(pszFlowPath.c_str())", "CreateFtdcTraderApi")
    write_text(td_cpp, t)

    h = read_text(td_h)
    h = remove_lines(h, r"#define ONRSPQRYUSERSESSION ", "ONRSPQRYUSERSESSION 宏")
    h = remove_lines(h, r"virtual void OnRspQryUserSession\(", "OnRspQryUserSession 声明")
    h = remove_lines(h, r"void processRspQryUserSession\(", "processRspQryUserSession 声明")
    h = remove_lines(h, r"virtual void onRspQryUserSession\(", "onRspQryUserSession 声明")
    h = remove_lines(h, r"int reqQryUserSession\(", "reqQryUserSession 声明")
    write_text(td_h, h)

    # ---- 行情 ----
    m = read_text(md_cpp)
    m = remove_lines(m, r'data\["LastLoginTime"\]', "md LastLoginTime", 1)
    m = remove_lines(m, r'data\["ReserveInfo"\] = toUtf\(task_data->ReserveInfo\)', "md ReserveInfo", 1)
    # 6.7.10 CP 的 CreateFtdcMdApi(path, bIsUsingUdp, bIsMulticast)：没有 bIsProductionMode
    m = patch_once(m, "CreateFtdcMdApi(pszFlowPath.c_str(), false, false, bIsProductionMode)",
                   "CreateFtdcMdApi(pszFlowPath.c_str(), false, false)", "CreateFtdcMdApi")
    write_text(md_cpp, m)
    print("补丁完成：交易 / 行情绑定源码已对齐 6.7.10 CP")


def generate_constants(src):
    """用 sdist 自带的生成器，按官方头文件重新生成 ctp_constant.py（生成器靠相对路径读 ../include/ctp，必须在其目录里运行）。"""
    gen = os.path.join(src, "vnpy_ctp", "api", "generator")
    subprocess.run([sys.executable, "-X", "utf8", "generate_data_type.py"], cwd=gen, check=True)
    out = os.path.join(gen, "ctp_constant.py")
    if os.path.getsize(out) < 10_000:
        raise SystemExit("生成的 ctp_constant.py 为空，检查头文件编码")
    return out


def msvc_env():
    """取得 vcvars64 之后的环境变量。"""
    vswhere = os.path.join(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"),
                           "Microsoft Visual Studio", "Installer", "vswhere.exe")
    if not os.path.exists(vswhere):
        raise SystemExit("找不到 vswhere.exe：请安装 Visual Studio Build Tools（含「使用 C++ 的桌面开发」）")
    inst = subprocess.check_output([vswhere, "-latest", "-products", "*", "-requires",
                                    "Microsoft.VisualStudio.Component.VC.Tools.x86.x64", "-property", "installationPath"],
                                   text=True).strip()
    vcvars = os.path.join(inst, "VC", "Auxiliary", "Build", "vcvars64.bat")
    if not os.path.exists(vcvars):
        raise SystemExit(f"找不到 {vcvars}")
    out = subprocess.check_output(f'cmd /c ""{vcvars}" >nul && set"', text=True, shell=True, errors="ignore")
    return dict(line.split("=", 1) for line in out.splitlines() if "=" in line)


def build_pyd(src, api_dir, env):
    import pybind11
    import sysconfig
    py_inc = sysconfig.get_paths()["include"]
    py_libs = os.path.join(sys.base_prefix, "libs")
    tag = "cp%d%d-win_amd64" % sys.version_info[:2]
    base = os.path.join(src, "vnpy_ctp", "api")
    inc = [os.path.join(base, "include"), os.path.join(base, "vnctp"), pybind11.get_include(), py_inc]
    out = os.path.join(WORK, "out")
    os.makedirs(out, exist_ok=True)
    # Windows 的 CreateProcess 不会按传入 env 的 PATH 查找可执行文件，要先解析出 cl.exe 的完整路径
    cl = shutil.which("cl", path=env.get("PATH") or env.get("Path"))
    if not cl:
        raise SystemExit("vcvars64 之后仍找不到 cl.exe：请确认安装了 MSVC x64 工具集")
    for name, sub in (("vnctptd", "thosttraderapi_se"), ("vnctpmd", "thostmduserapi_se")):
        cpp = os.path.join(base, "vnctp", name, f"{name}.cpp")
        pyd = os.path.join(out, f"{name}.{tag}.pyd")
        cmd = [cl, "/nologo", "/LD", "/MT", "/O2", "/EHsc", "/std:c++17", "/utf-8", "/bigobj", "/w",
               *[f"/I{p}" for p in inc], cpp, f"/Fo{out}\\{name}.obj", f"/Fe{pyd}",
               "/link", f"/LIBPATH:{py_libs}", f"/LIBPATH:{api_dir}", f"{sub}.lib", f"/IMPLIB:{out}\\{name}.lib"]
        step(f"编译 {name}（几分钟）")
        r = subprocess.run(cmd, env=env, cwd=out)
        if r.returncode != 0:
            raise SystemExit(f"{name} 编译失败")
    return out, tag


def assemble(out, tag, api_dir, constants):
    step("装配到 backend/vendor/eval/vnpy_ctp/api")
    for name in ("vnctptd", "vnctpmd"):
        shutil.copy2(os.path.join(out, f"{name}.{tag}.pyd"), os.path.join(VENDOR_API, f"{name}.{tag}.pyd"))
    for dll in ("thosttraderapi_se.dll", "thostmduserapi_se.dll"):
        shutil.copy2(os.path.join(api_dir, dll), os.path.join(VENDOR_API, dll))
    shutil.copy2(constants, os.path.join(VENDOR_API, "ctp_constant.py"))


def verify():
    """在独立进程里加载 vendor 版，核对 API 版本串。"""
    step("核对加载结果")
    code = ("import sys;sys.path.insert(0,r'%s');from vnpy_ctp.api import TdApi;v=TdApi().getApiVersion();print(v)"
            % os.path.join(ROOT, "backend", "vendor", "eval"))
    v = subprocess.check_output([sys.executable, "-c", code], text=True).strip()
    print(f"交易 API 版本：{v}")
    if not v.startswith(EXPECT_VERSION_PREFIX):
        raise SystemExit(f"版本串不是 {EXPECT_VERSION_PREFIX}*，请确认 --api-dir 指向的是 6.7.10 CP 评测版")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--api-dir", required=True, help="官方评测版 API 包里的 64 位 Windows 目录")
    ap.add_argument("--no-install", action="store_true", help="只编译到 .build/ctp_pyd/out，不覆盖 vendor（试编译用）")
    args = ap.parse_args()
    api_dir = os.path.abspath(args.api_dir)
    missing = [f for f in HEADERS + BINARIES if not os.path.exists(os.path.join(api_dir, f))]
    if missing:
        raise SystemExit(f"--api-dir 缺少文件：{', '.join(missing)}")
    if os.name != "nt":
        raise SystemExit("只支持 Windows")

    step("准备 vnpy_ctp 源码包")
    src = fetch_sdist()
    # 每次都从干净的源码开始，避免重复打补丁
    shutil.rmtree(src)
    src = fetch_sdist()

    step("替换官方头文件并打补丁")
    install_headers(api_dir, src)
    patch_sources(src)

    step("生成 ctp_constant.py")
    constants = generate_constants(src)

    out, tag = build_pyd(src, api_dir, msvc_env())
    if args.no_install:
        print(f"\n试编译完成，产物在 {out}（vendor 未改动）")
        return
    assemble(out, tag, api_dir, constants)
    verify()
    print("\n完成。请运行：python -m pytest tests/test_ctp_vendor.py tests/test_ctp_collect_env.py -q")


if __name__ == "__main__":
    main()

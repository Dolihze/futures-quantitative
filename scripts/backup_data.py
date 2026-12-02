"""命令行：数据整体导出 / 导入（换电脑、备份、给新电脑初始化）。不需要启动软件界面。

用法：
    python scripts/backup_data.py export 备份.zip                 # 导出（不含行情数据）
    python scripts/backup_data.py export 备份.zip --with-depth    # 导出，并带上历史行情数据（体积大）
    python scripts/backup_data.py inspect 备份.zip                # 只看导出包里有什么，不改任何数据
    python scripts/backup_data.py import 备份.zip                 # 导入（默认「合并」：两边都保留，重复的以导出包为准）
    python scripts/backup_data.py import 备份.zip --replace       # 导入（「覆盖」：数据库以导出包为准，适合新电脑初始化）

数据放在哪：默认 %LOCALAPPDATA%\\futures-quantitative\\（行情库 depth_files、复盘文件 review_files 也在这里）。
想指定别的位置，设置环境变量 LOCALAPPDATA（数据目录）/ DEPTH_FILES_DIR / REVIEW_FILES_DIR，和软件本体的规则一致。

安全说明：
  * 导出不包含登录密码（它与本机 Windows 账户绑定，换电脑无法使用）和未平仓的反网格轮次，到新电脑重新登录即可；
  * 导入前自动把本机现有的数据库和复盘文件备份到 backups/ 目录，导错了可以手动恢复；
  * 软件正在运行时拒绝导入（运行中的程序缓存着数据，脚本改了它读不到）；请先关闭软件再导入。导出不受影响；
  * 退出码：0 成功，1 失败（原因打印在屏幕上），2 参数错误。
"""
import argparse
import os
import socket
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)


def _fmt_size(n):
    for unit, step in (("GB", 1 << 30), ("MB", 1 << 20), ("KB", 1 << 10)):
        if n >= step:
            return f"{n / step:.1f} {unit}"
    return f"{n} B"


def backend_ports():
    """要检查的端口：开发版默认 5000，加上环境变量 BACKEND_PORT 指定的（打包版端口是随机的，检测不到）。"""
    ports = [5000]
    try:
        p = int(os.environ.get("BACKEND_PORT", ""))
        if p not in ports:
            ports.append(p)
    except ValueError:
        pass
    return ports


def backend_running():
    """软件是否在运行：它的后端监听 127.0.0.1:<端口>，返回检测到的端口，没有返回 None。
    只能检测默认端口和环境变量指定的端口；检测不到时不能保证软件没开，所以导入前仍会让用户确认已关闭。"""
    for p in backend_ports():
        s = socket.socket()
        s.settimeout(0.3)
        try:
            if s.connect_ex(("127.0.0.1", p)) == 0:
                return p
        finally:
            s.close()
    return None


def cmd_export(args):
    from backend.services import backup_service as bs
    dest = os.path.abspath(args.file)
    if os.path.exists(dest) and not args.force:
        print(f"文件已存在：{dest}\n如要覆盖请加 --force")
        return 1
    last = {"label": ""}

    def progress(done, total, label):
        print(f"\r  [{done}/{total}] {label[:60]:<60}", end="", flush=True)
        last["label"] = label

    print(f"导出到：{dest}（{'含' if args.with_depth else '不含'}行情数据）")
    manifest = bs.export_backup(dest, include_depth=args.with_depth, progress=progress)
    print(f"\n完成：{_fmt_size(os.path.getsize(dest))}；复盘文件 {manifest['counts']['reviewFiles']} 个，"
          f"行情数据 {manifest['counts']['depthFiles']} 份")
    print("提示：登录密码不在导出包里，换电脑后请重新登录。")
    return 0


def cmd_inspect(args):
    from backend.services import backup_service as bs
    info = bs.describe_package(os.path.abspath(args.file))
    m = info["manifest"]
    print(f"导出时间：{m['exportedAt']}    软件版本：{m['appVersion']}    格式：v{m['formatVersion']}")
    print("数据库：")
    for name, d in m["databases"].items():
        print(f"  - {d['label']}（{name}，{_fmt_size(d['size'])}）")
    print(f"复盘文件：{info['reviewFiles']['count']} 个（本机已有同名 {info['reviewFiles']['overlap']} 个）")
    print(f"行情数据：{'%d 份' % info['depthFiles']['count'] if m['includesDepth'] else '未包含'}")
    print("不包含：")
    for name, why in m["excluded"].items():
        print(f"  - {name}：{why}")
    return 0


def cmd_import(args):
    from backend.services import backup_service as bs
    path = os.path.abspath(args.file)
    bs.read_manifest(path)                       # 先校验：包不对就不必往下问了
    port = backend_running()
    if port:
        print(f"检测到软件的后端正在运行（端口 {port}）。请先关闭软件再导入。")
        return 1
    if not args.yes:
        mode_text = "覆盖（本机的设置、跟单记录等会被导出包替换）" if args.replace else "合并（两边都保留）"
        print(f"即将导入：{path}\n方式：{mode_text}\n导入前会自动备份本机现有数据。")
        if input("确认软件已关闭并继续？输入 yes 继续：").strip().lower() != "yes":
            print("已取消。")
            return 1

    def progress(done, total, label):
        print(f"\r  [{done}/{total}] {label[:60]:<60}", end="", flush=True)

    result = bs.import_backup(path, mode=bs.REPLACE if args.replace else bs.MERGE, progress=progress)
    f = result["files"]
    print(f"\n完成：复盘文件新增 {f['reviewWritten']}、跳过 {f['reviewSkipped']}；"
          f"行情数据新增 {f['depthWritten']}、跳过 {f['depthSkipped']}")
    print(f"导入前的本机数据已备份到：{result['backupPath']}")
    print(f"提示：{result['credentialsNotice']}")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description="数据整体导出 / 导入")
    sub = ap.add_subparsers(dest="cmd", required=True)
    e = sub.add_parser("export", help="导出数据")
    e.add_argument("file", help="导出包路径（.zip）")
    e.add_argument("--with-depth", action="store_true", help="同时导出历史行情数据（体积大）")
    e.add_argument("--force", action="store_true", help="目标文件已存在时覆盖")
    i = sub.add_parser("inspect", help="查看导出包的内容（不改任何数据）")
    i.add_argument("file")
    m = sub.add_parser("import", help="导入数据")
    m.add_argument("file")
    m.add_argument("--replace", action="store_true", help="覆盖模式（默认合并）")
    m.add_argument("--yes", action="store_true", help="不再询问确认（用于脚本；仍会检测软件是否在运行）")
    args = ap.parse_args(argv)

    from backend.services import backup_service as bs
    try:
        return {"export": cmd_export, "inspect": cmd_inspect, "import": cmd_import}[args.cmd](args)
    except bs.BackupError as e:
        print(f"失败：{e}")
        return 1
    except OSError as e:
        print(f"失败：{e}")
        return 1


if __name__ == "__main__":
    sys.exit(main())

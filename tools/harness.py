"""Run the local GBFR checks for Tweyen without modifying a shared harness or another project."""

import argparse
from datetime import datetime
import json
import os
from pathlib import Path
import sys
import traceback
from zipfile import ZipFile

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
from build_checks import Verify, Write
from inputs import Audit, Load, Require, SafeGameName, Unique
from overlap import Compare, Cross, Scan

Root = Path(__file__).resolve().parents[1]
Identity = dict(id="pl2300", character="Tweyen", modId="gbfr.reversebunny.tweyen")
Rules = dict(
    app="granblue_fantasy_relink.exe",
    manager="gbfrelink.utility.manager",
    ignoredFolders={".git", ".vscode", ".idea", "dist", "out", ".local", "build", "__pycache__", "archives", "private"},
)

def Parse():
    Parser = argparse.ArgumentParser(description=__doc__)
    Parser.add_argument("action", choices=["audit", "check", "verify", "review", "test"])
    Parser.add_argument("--dev", "-Dev", action="store_true", help="Verify a local candidate")
    Parser.add_argument("--blender", help="Explicit path to blender.exe")
    Parser.add_argument("--reloaded", type=Path, default=os.getenv("GBFR_RELOADED_DIR") or None)
    Parser.add_argument("--reports", type=Path, default=Root / "out/reports")
    Parser.add_argument("--compare", type=Path, action="append", default=[], help="An additional GBFR ZIP to compare")
    Parser.add_argument("--timeout", type=int, default=600)
    Arguments = [Arg for Arg in sys.argv[1:] if Arg.casefold() != "-action"]
    Options = Parser.parse_args(Arguments)

    if Options.dev and Options.action not in ("verify", "review"):
        Parser.error("--dev is for verify or review")

    if Options.compare and Options.action not in ("verify", "review"):
        Parser.error("--compare needs a verified archive")

    return Options

def ReadComparison(FilePath):
    import hashlib

    Resources = {}
    Paths = set()

    with ZipFile(FilePath) as Archive:
        Entries = [Entry for Entry in Archive.infolist() if not Entry.is_dir()]
        Manifests = [Entry for Entry in Entries if Entry.filename.endswith("/ModConfig.json")]
        Require(len(Manifests) == 1, f"Expected one manifest in {FilePath}")
        Manifest = json.loads(Archive.read(Manifests[0]), object_pairs_hook=Unique)
        Prefix = Manifest["ModId"] + "/"
        Require(Manifests[0].filename == Prefix + "ModConfig.json", "Wrong ZIP root")

        for Entry in Entries:

            if Entry == Manifests[0]:
                continue

            Require(Entry.filename.startswith(Prefix), "Unexpected extra root")
            Relative = Entry.filename[len(Prefix):]
            Key = SafeGameName(Relative)
            Require(Key not in Paths, "Duplicate comparison path")
            Paths.add(Key)

            with Archive.open(Entry) as Stream:
                Resources[Relative] = hashlib.file_digest(Stream, "sha256").hexdigest()

    Require(Resources, "Empty comparison package")
    return dict(mod=Manifest, reference=Resources, textures={})

def Report(Result, Key):
    Row = Result["projects"][Key]
    Lines = [
        "# 索恩离线验证", "",
        f"{Result['time']} · {Result['action']} · **{Result['status']}**", "",
        "|模式|L0 源资产|L1 自测|L2 包回读|L3 几何采样|L4 游戏|", "|---|---|---|---|---|---|",
        "|" + "|".join([Row.get("mode", "—"), *[Row[f"L{Index}"] for Index in range(5)]]) + "|", "",
    ]

    if "inputs" in Row:
        Data = Row["inputs"]
        Lines += [
            f"- {Data['modId']} · {Data['name']} · {Data['description']} · {Data['author']} · {Data['version']}",
            f"- 社区基准 {Data['baselineResources']} 项，当前工程 {Data['gameResources']} 项，单档 LOD0。",
        ]

    if "changes" in Row:
        Changes = Row["changes"]
        Lines.append(
            f"- Blender {Row['blenderVersion']} · {Row['buildSeconds']} 秒。相对社区版增加 {len(Changes['added'])} 项，"
            f"移除 {len(Changes['removed'])} 项，修改 {len(Changes['modified'])} 项。[构建日志](build.log)"
        )

    if "archive" in Row:
        Pack = Row["archive"]
        Lines.append(f"- {Pack['file']}，含清单共 {Pack['entries']} 项，SHA-256 `{Pack['sha256']}`。")

    if "geometry" in Row:
        Test = Row["geometry"]
        Lines += [
            f"- [姿势图](LOD.png) · [几何测量](poses.json)。从左到右按帧 {Test['poses']}，每帧视角 {Test['angles']}。",
            "- 第一组为绑定姿态，第二组为双臂下放、单侧屈髋屈膝。仅作几何诊断，颜色与透明度另行复核。",
        ]

    if "installed" in Row:
        Local = Row["installed"]
        Lines += [
            f"- 同 ID 副本 {len(Local['copies'])} 份，启用位置 {Local['enabledPosition'] or '未启用'}。"
            f"缺失或未启用的依赖 {Local['missingDependencies'] or '无'}。"
        ]

        for Hit in Local["copies"] + Local["conflicts"]:
            Lines.append(
                f"- {Hit['id'] or Hit['folder']} · {Hit.get('state', 'SAME_ID')} · 重叠 {Hit['overlap']} 项，"
                f"内容不同 {len(Hit['different'])} 项，尚未导出比对 {len(Hit['unverified'])} 项。"
            )

    for Pair in Result["comparisons"]:
        Lines.append(
            f"- {' / '.join(Pair['packages'])} 同名同内容 {len(Pair['sameData'])} 项，"
            f"同名异内容 {len(Pair['differentData'])} 项。"
        )

    for Message in Result["attention"] + Result["errors"]:
        Lines.append("- " + Message)

    Lines += ["", f"安装清单检查 {Result['installation']}。[完整检查记录](result.json)"]

    if Row.get("error"):
        Lines.append("[错误详情](error.log)")

    return "\n".join(Lines)

def Execute(Options):

    if Options.action == "test":
        import unittest
        import test_harness

        Suite = unittest.defaultTestLoader.loadTestsFromModule(test_harness)
        return 0 if unittest.TextTestRunner(verbosity=2).run(Suite).wasSuccessful() else 1

    Now = datetime.now().astimezone()
    Target = Options.reports.resolve() / Now.strftime("%Y%m%d-%H%M%S-%f")
    Target.mkdir(parents=True, exist_ok=False)
    print("Report", Target, flush=True)
    Key = Root.name
    Row = {f"L{Index}": "NOT_RUN" for Index in range(5)}
    Result = dict(
        time=Now.isoformat(), action=Options.action, candidate=Options.dev, projects={Key: Row}, comparisons=[],
        installation="NOT_RUN", errors=[], attention=[],
    )

    try:
        Row["L0"] = "FAIL"
        Project = Audit(Root, Identity, Rules)
        Row["inputs"] = Project["details"]
        Row["L0"] = "PASS"

        if Options.action != "audit":
            Verify(Project, Options, Target, Row)

        if Options.compare:
            Result["comparisons"] = Cross([Project, *[ReadComparison(PathName) for PathName in Options.compare]])

            for Pair in Result["comparisons"]:

                if Pair["sameId"] or Pair["sameData"] or Pair["differentData"]:
                    Result["errors"].append(f"包 ID 或游戏路径重复 {Pair['packages']}")

        if Options.reloaded:
            Result["installation"] = "FAIL"
            Installed = Compare(Project, Scan(Options.reloaded.resolve(strict=True), Rules))
            Row["installed"] = Installed
            Result["installation"] = "READ"

            if Installed["missingDependencies"] or Installed["multipleCopies"]:
                Result["attention"].append("检查加载器依赖和同 ID 副本。")

            if any(Hit["state"] != "DISABLED" for Hit in Installed["conflicts"]):
                Result["attention"].append("检测到已启用或状态未知的路径重叠，不能仅凭启用顺序判断实际生效文件。")

            if any(Copy["different"] or Copy["missing"] or Copy["extra"] or Copy["fields"] for Copy in Installed["copies"]):
                Result["attention"].append("已安装副本与本次比对输入有差异。")

        if Row["L3"] == "REVIEW":
            Result["attention"].append("包围盒差异超出提示阈值，请检查姿势图。")

        if Row.get("changes") and any(Row["changes"].values()) and Row["mode"] != "Release":
            Result["attention"].append("相对社区版的变化需核对范围。")
    except Exception as Error:
        Row["error"] = str(Error)
        Result["errors"].append(f"验证失败，{Error}")
        Write(Target / "error.log", traceback.format_exc())
        print("ERROR", Error, file=sys.stderr)

    Status = "FAIL" if Result["errors"] else "REVIEW" if Result["attention"] else "PASS"
    Result["status"] = Status
    Write(Target / "result.json", json.dumps(Result, indent=2, ensure_ascii=False, allow_nan=False))
    Write(Target / "Report.md", Report(Result, Key))
    print(Status, Target / "Report.md", flush=True)
    return {"PASS": 0, "FAIL": 1, "REVIEW": 2}[Status]

if __name__ == "__main__":
    sys.exit(Execute(Parse()))

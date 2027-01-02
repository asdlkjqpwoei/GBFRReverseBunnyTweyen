"""Compose local Reloaded-II native packages from verified, read-only GBFR build outputs."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile

Root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Root / "tools"))
from settings import Load, Unique

Native = "GBFRFabricLoader.dll"
Addon = "GBFRFabricLighting.addon64"
Runtime = "ReShade64.asi"
Shader = "GBFR/data/shader/ps/model/foward/lookdev/ps_elementallookdev.pso"
Game = "granblue_fantasy_relink.exe"

def Require(Condition, Message):

    if not Condition:
        raise ValueError(Message)

def Digest(Data):
    return hashlib.sha256(Data).hexdigest()

def FileDigest(File):

    with File.open("rb") as Stream:
        return hashlib.file_digest(Stream, "sha256").hexdigest()

def WriteText(PathName, Text):
    PathName.write_bytes((Text.replace("\r\n", "\n").rstrip("\n") + "\n").replace("\n", "\r\n").encode("utf-8"))

def Prepare(Output, Source):
    Output.mkdir(exist_ok=True, parents=True)
    Policy = Load("plugin/reloaded.yaml")
    Require(FileDigest(Source) == Policy["runtimeSha256"], "Expected verified ReShade 6.9.1 Full Add-On x64")
    Lines = ["#pragma once", "struct FileInfo { unsigned long Size; unsigned char Hash[32]; };"]

    for Name, File in (("Lighting", Output.parent / Addon), ("Runtime", Source)):
        Checksum = ", ".join(f"0x{Byte:02x}" for Byte in bytes.fromhex(FileDigest(File)))
        Lines.append(f"constexpr FileInfo {Name}File = {{{File.stat().st_size}, {{{Checksum}}}}};")

    WriteText(Output / "FabricFiles.hpp", "\n".join(Lines))

def InspectModel(Archive):
    Report = json.loads(Archive.with_suffix(".json").read_bytes(), object_pairs_hook=Unique)
    Checksum = FileDigest(Archive)
    Require(Report["file"] == Archive.name and Report["sha256"] == Checksum and
            Report["size"] == Archive.stat().st_size, "Build report mismatch")
    Require(Archive.with_suffix(".sha256").read_text().split() == [Checksum, Archive.name], "Bad SHA-256")
    Files = Report["hashes"]
    Require("ModConfig.json" in Files and Shader in Files and
            len(Files) == Report["game_files"] + 1, "Incomplete resource input")
    Require(len({Name.casefold() for Name in Files}) == len(Files), "Duplicate resource paths")

    for Name in Files:
        Require(Name == "ModConfig.json" or re.fullmatch(r"GBFR/data/(?:[A-Za-z0-9_-]+/)*[A-Za-z0-9_-]+[.][A-Za-z0-9_]+", Name),
                f"Unexpected game path {Name}")

    with zipfile.ZipFile(Archive) as Source:
        Entries = Source.namelist()
        ModId = Entries[0].split("/")[0]
        Require(re.fullmatch(r"gbfr\.reversebunny\.(tweyen|zeta|beatrix)", ModId), "Unexpected mod")
        Require(len(Entries) == len(Files) and set(Entries) == {ModId + "/" + Name for Name in Files},
                "Unexpected ZIP entries")
        Manifest = Source.read(ModId + "/ModConfig.json")
        Require(Digest(Manifest) == Files["ModConfig.json"], "ModConfig digest")
        Config = json.loads(Manifest, object_pairs_hook=Unique)
        Require(Config["ModId"] == ModId and Config["SupportedAppId"] == [Game] and
                Config["ModDependencies"] == ["gbfrelink.utility.manager"] and not Config["ModDll"] and
                not Config.get("ModNativeDll64"), "Expected pure Reloaded-II model")
        Config["ModNativeDll64"] = Native
        Config["CanUnload"] = False
        ConfigBytes = (json.dumps(Config, ensure_ascii=False, indent=2) + "\n").replace("\n", "\r\n").encode("utf-8")

    return {"id": ModId, "version": Config["ModVersion"], "file": Archive, "hash": Checksum,
            "config": ConfigBytes, "files": Files}

def Contents(Output, Source):
    Policy = Load("plugin/reloaded.yaml")
    Files = {
        Native: (Output / Native).read_bytes(),
        "Fabric/" + Addon: (Output.parent / Addon).read_bytes(),
        "Fabric/Runtime/" + Runtime: Source.read_bytes(),
        "Fabric/ReShade-LICENSE.md": (Root / "tools/vendor/reshade/LICENSE.md").read_bytes(),
        "Fabric/Installation.md": Policy["guide"].replace("\n", "\r\n").encode("utf-8"),
    }
    Require(Digest(Files["Fabric/Runtime/" + Runtime]) == Policy["runtimeSha256"], "Unexpected runtime")
    Require(b"ReloadedStart\0" in Files[Native], "Missing native export")

    for File in (Native, "Fabric/" + Addon, "Fabric/Runtime/" + Runtime):
        Data = Files[File]
        Offset = int.from_bytes(Data[60:64], "little")
        Require(Data[:2] == b"MZ" and Data[Offset:Offset + 6] == b"PE\0\0\x64\x86" and
                Data[Offset + 23] & 32, f"Not an x64 DLL {File}")
        Require(str(Root).lower().encode() not in Data.lower() and
                str(Root).lower().encode("utf-16-le") not in Data.lower(), "Local path in binary")

    return Files

def WriteEntry(Stream, Name, Data):
    Stream.writestr(zipfile.ZipInfo(Name), Data, compress_type=zipfile.ZIP_DEFLATED, compresslevel=4)
    return Digest(Data)

def Compose(Model, Extra, Temp):
    Expected = {}

    with zipfile.ZipFile(Temp, "x") as Target:

        Prefix = Model["id"] + "/"

        with zipfile.ZipFile(Model["file"]) as Source:

            for Name, Checksum in sorted(Model["files"].items()):
                Key = Prefix + Name

                if Name == "ModConfig.json":
                    Data = Model["config"]
                else:
                    Data = Source.read(Key)
                    Require(Digest(Data) == Checksum, f"Resource mismatch {Key}")

                Expected[Key] = WriteEntry(Target, Key, Data)

        for Name, Data in Extra.items():
            Expected[Prefix + Name] = WriteEntry(Target, Prefix + Name, Data)

    with zipfile.ZipFile(Temp) as Check:
        Require(Check.namelist() == list(Expected), "Unexpected output layout")

        for Name, Checksum in Expected.items():
            Require(Digest(Check.read(Name)) == Checksum, f"ZIP readback failed {Name}")

    DigestValue = FileDigest(Temp)
    Label = Model["id"] + "-" + Model["version"]
    Name = f"{Label}-reloaded-dev-{DigestValue[:10]}.zip"
    return {"file": Name, "sha256": DigestValue, "size": Temp.stat().st_size, "hashes": Expected,
            "inputs": {Model["file"].name: Model["hash"]},
            "game_files": len(Model["files"]) - 1}

def Exercise(Output, Area, Packages, Models):
    App = Area / "Test App"
    Mods = Area / "模拟 安装" / "Mods"
    App.mkdir()
    Host = App / "CheckReloaded.exe"
    shutil.copyfile(Output / Host.name, Host)
    Roots = [Mods / Model["id"] for Model in Models]
    Results = {}

    for Archive, Report in Packages:
        Require(FileDigest(Archive) == Report["sha256"], "Test archive mismatch")

        with zipfile.ZipFile(Archive) as Stream:
            Stream.extractall(Mods)

    def Test(Label, Chosen, Existing=None, Fallback=False):
        Mode = "fallback" if Fallback else "test"
        Command = [Host, Mode, Existing or "-"]

        for Folder in Chosen:
            Config = json.loads((Folder / "ModConfig.json").read_bytes(), object_pairs_hook=Unique)
            Require(Config["ModNativeDll64"] == Native and not Config["CanUnload"], "Native manifest")
            Command.extend([Folder / Config["ModNativeDll64"], Folder / Shader])

        Run = subprocess.run(Command, cwd=App, capture_output=True, timeout=50)
        Record = (Run.stdout + Run.stderr).decode("utf-8", errors="replace")
        Startup = [(Folder / "FabricLoader.log").read_text("utf-8").strip() for Folder in Chosen]
        WriteText(Output / (Label + ".log"), Record + "\n".join(Startup))
        Require(Run.returncode == 0, f"{Label} failed {Run.returncode} {Record} {Startup}")
        Require(list(App.iterdir()) == [Host], "Unexpected files in test application")
        Require(FileDigest(Host) == FileDigest(Output / Host.name), "Unexpected host modification")

        if Fallback:
            Require("runtimes=0 addons=0" in Record and "Resource only." in Startup[0], Label)
        else:
            Expected = "Reusing active" if Existing else "Using bundled"
            Require(Expected in Startup[0] and all("already loaded" in Line for Line in Startup[1:]), Label)
            Require(Record.count("HDR=1 dual=1 restored=1") == len(Chosen) * 2, Label)
            LogDir = Existing.parent if Existing else Chosen[0] / "Fabric/Runtime"
            Log = (LogDir / "ReShade.log").read_text("utf-8", errors="replace")
            Lines = [Line.split("GBFR fabric: ", 1)[1] for Line in Log.splitlines() if "GBFR fabric: " in Line]
            Exit = f"replaced={len(Chosen)} attempted={len(Chosen) * 2} restored={len(Chosen)} conflicts=0"
            Require(sum(Exit in Line for Line in Lines if "exit frame=" in Line) == 2, f"{Label}: {Lines}")
            Require(Log.count('Registered add-on "GBFR Fabric Lighting"') == 1, "Duplicate registration")
            WriteText(Output / (Label + ".log"), Record + "\n".join(Startup + Lines))

        Results[Label] = {"startup": Startup, "device": Record.splitlines()}
        print("PASS", Label, len(Chosen), flush=True)

    for Folder in Roots:
        Test(Folder.name, [Folder])

    if len(Roots) > 1:
        Test("combined", Roots)
        Test("reversed", Roots[::-1])
        Test("pair", Roots[-2:])

    First = Roots[0]
    External = Area / "Existing ReShade" / "dxgi.dll"
    External.parent.mkdir()
    Local = First / "Fabric/Runtime" / Runtime
    shutil.copyfile(Local, External)
    Preset = External.parent / "UserPreset.ini"
    WriteText(Preset, "[UserSettings]\nPreserve=1")
    Original = FileDigest(Preset)
    Test("existing", Roots, External)
    Require(Original == FileDigest(Preset) and FileDigest(External) == FileDigest(Local), "Existing installation changed")

    # Only mutate the verified disposable extraction, after the positive cases.
    Local.write_bytes(b"Invalid runtime")
    Test("changed-runtime", [First], Fallback=True)
    shutil.copyfile(External, Local)
    (First / "Fabric" / Addon).unlink()
    Test("missing-addon", [First], Fallback=True)
    return Results

def Publish(Temp, Report):
    Destination = Root / "dist/Reloaded"
    Destination.mkdir(exist_ok=True, parents=True)
    Archive = Destination / Report["file"]

    if Archive.exists():
        Require(FileDigest(Archive) == Report["sha256"], "Output name collision")
    else:
        Temp.rename(Archive)

    Require(FileDigest(Archive) == Report["sha256"], "Published digest mismatch")
    WriteText(Archive.with_suffix(".sha256"), Report["sha256"] + "  " + Archive.name)
    WriteText(Archive.with_suffix(".json"), json.dumps(Report, ensure_ascii=False, indent=2))
    print("Verified", Archive.name, Report["sha256"], flush=True)

def Verify(Output, Source, Archives):
    Require(1 <= len(Archives) <= 3, "Supply one to three model ZIPs")
    Models = [InspectModel(Archive) for Archive in Archives]
    Require(len({Model["id"] for Model in Models}) == len(Models), "Duplicate character")
    Require(Output.resolve() == Output, "Unsafe working directory")
    Extra = Contents(Output, Source)

    with tempfile.TemporaryDirectory(dir=Output) as Directory:
        Area = Path(Directory).resolve()
        Require(Area.parent == Output, "Unexpected scratch path")
        Packages = []

        for Index, Model in enumerate(Models):
            Temp = Area / f"{Index}.zip"
            Packages.append((Temp, Compose(Model, Extra, Temp)))

        Results = Exercise(Output, Area, Packages, Models)
        WriteText(Output / "tests.json", json.dumps(Results, indent=2))

        if Output.parent.name == "Release":

            for Temp, Report in Packages:
                Publish(Temp, Report)

def Main():
    Parser = argparse.ArgumentParser(description=__doc__)
    Parser.add_argument("action", choices=("prepare", "verify"))
    Parser.add_argument("mode", choices=("Debug", "Release"))
    Parser.add_argument("runtime", type=Path)
    Parser.add_argument("archives", nargs="*")
    Options = Parser.parse_args()
    Output = Root / "out/plugin" / Options.mode / "Reloaded"

    if Options.action == "prepare":
        Prepare(Output, Options.runtime)
    else:
        Verify(Output, Options.runtime, [Path(Item) for Item in Options.archives if Item])

if __name__ == "__main__":
    Main()

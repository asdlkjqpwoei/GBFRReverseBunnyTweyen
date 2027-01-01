"""Independent L0 checks and ZIP readback. Never import a project's executable code."""

from collections import Counter
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import struct
import sys
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parent / "vendor"))
import yaml

def Require(Condition, Message):

    if not Condition:
        raise ValueError(Message)

def Digest(FilePath):
    with FilePath.open("rb") as Stream:
        import hashlib

        return hashlib.file_digest(Stream, "sha256").hexdigest()

class StrictLoader(yaml.SafeLoader):

    def construct_mapping(self, node, deep=False):
        Value = super().construct_mapping(node, deep)
        Require(len(Value) == len(node.value), f"Repeated YAML key near line {node.start_mark.line + 1}")
        return Value

def Unique(Pairs):
    Result = dict(Pairs)
    Require(len(Result) == len(Pairs), "Duplicate JSON key")
    return Result

def Load(FilePath):
    Raw = FilePath.read_text(encoding="utf-8-sig")

    if FilePath.suffix == ".yaml":
        return yaml.load(Raw, Loader=StrictLoader)

    return json.loads(Raw, object_pairs_hook=Unique)

def CheckText(FilePath):
    Text = FilePath.read_bytes().decode("utf-8")
    Require(not Text.startswith("\ufeff"), f"BOM in {FilePath}")
    Require(Text.endswith("\r\n") and not re.search(r"(?<!\r)\n|\r(?!\n)", Text), f"Expected CRLF in {FilePath}")

def SafeGameName(Name):
    Parts = Name.split("/")
    Require(
        Name.startswith("GBFR/data/")
        and all(
            Part not in ("", ".", "..") and not Part.endswith((" ", ".")) and "\\" not in Part and ":" not in Part
            for Part in Parts
        ),
        f"Unsafe game path {Name}",
    )
    return Name.casefold()

def FileKeys(Root, Suffix):
    return {
        InputFile.relative_to(Root).with_suffix("").as_posix()
        for InputFile in Root.rglob("*" + Suffix)
        if InputFile.is_file()
    }

def CheckTree(Root, Ignored):
    Count = 0
    Parsed = {}

    for Folder, Directories, Files in os.walk(Root):
        Base = Path(Folder)
        Directories[:] = [Name for Name in Directories if Name not in Ignored]

        for Name in Directories + Files:
            Source = Base / Name
            Require(Source.resolve(strict=True) == Source, f"External link {Source}")

        if (Root / "tools/vendor") in (Base, *Base.parents):
            continue

        for Name in Files:
            FilePath = Base / Name
            Require(
                FilePath.suffix.casefold() not in (".ps1", ".psm1", ".cmd"),
                f"Expected a BAT entry point: {FilePath}",
            )

            if FilePath.suffix.casefold() == ".bat":
                Content = FilePath.read_text(encoding="utf-8")
                Require(
                    not re.search(r"(?im)^(?![ \t]*@?(?:rem\s|::))[^\r\n]*\b(?:powershell|pwsh)(?:\.exe)?\b", Content),
                    f"PowerShell invocation inside batch file: {FilePath}",
                )

            if Name in (".gitignore", ".gitattributes", ".editorconfig") or FilePath.suffix.lower() in {
                ".yaml",
                ".json",
                ".py",
                ".bat",
                ".md",
                ".txt",
                ".csv",
                ".hlsl",
            }:
                CheckText(FilePath)
                Count += 1

            if FilePath.suffix.lower() in (".yaml", ".json"):
                Parsed[FilePath] = Load(FilePath)

            if FilePath.suffix.lower() in (".py", ".bat", ".yaml", ".json"):
                Content = FilePath.read_text(encoding="utf-8")
                Require(
                    not re.search(r"(?<![A-Za-z0-9_])[A-Za-z]:[\\/]", Content),
                    f"Machine-specific drive path in {FilePath}",
                )

            if Base.relative_to(Root).parts[:1] in (("config",), ("formats",), ("source",)):

                if FilePath.suffix.lower() in {".json", ".yml", ".toml", ".ini"}:
                    Require(
                        FilePath == Root / "config/ModConfig.json", f"Unexpected custom configuration {FilePath}"
                    )

    return Count, Parsed

def ShaderReference(Base, Policy):
    """Read both shader inputs independently and expose only the runtime asset."""
    Lock = Policy["fabricShader"]
    Folder = Base / "shaders"
    Source = Folder / "ps_elementallookdev.hlsl"
    Object = Folder / "ps_elementallookdev.pso"
    Require(Folder.is_dir() and set(Folder.iterdir()) == {Source, Object}, "Unexpected fabric shader inventory")
    CheckText(Source)
    Require(Digest(Source) == Lock["hlslSha256"], "Fabric shader source hash mismatch")
    Program = Object.read_bytes()
    Hash = sha256(Program).hexdigest()
    Require(Hash == Lock["psoSha256"], "Fabric pixel shader hash mismatch")
    Require(
        len(Program) >= 36 and Program[:4] == b"DXBC" and struct.unpack_from("<I", Program, 24)[0] == len(Program),
        "Invalid fabric DXBC length or signature",
    )
    Count = struct.unpack_from("<I", Program, 28)[0]
    Require(0 < Count <= (len(Program) - 32) // 4, "Invalid DXBC directory")
    Versions = []

    for Offset in struct.unpack_from(f"<{Count}I", Program, 32):
        Require(32 + 4 * Count <= Offset <= len(Program) - 8, "Invalid DXBC chunk offset")
        Kind, Size = struct.unpack_from("<4sI", Program, Offset)
        Require(Offset + 8 + Size <= len(Program), "Invalid DXBC chunk length")

        if Kind in (b"SHEX", b"SHDR"):
            Require(Size >= 8, "Missing shader token stream")
            Versions.append(struct.unpack_from("<I", Program, Offset + 8)[0])

    Require(Versions == [0x50], "Expected exactly one ps_5_0 program")
    return {"GBFR/data/shader/ps/model/foward/lookdev/ps_elementallookdev.pso": Hash}

def MaterialHash(File, Index, Theme, Locked, Policy):
    Hash = Digest(File)
    Expected = Locked if Theme == "community" else Policy["fabricShader"]["materialSha256"]
    Require(Expected[Index] == Hash, f"Changed {Theme} material {Index}")
    return Hash

def Audit(Root, Expected, Rules):
    Require(Root.is_dir() and Root.resolve() == Root, f"Missing or linked project {Root}")

    Texts, Parsed = CheckTree(Root, Rules["ignoredFolders"])

    for Area in ("source", "config", "formats", "textures"):
        Require((Root / Area).is_dir(), f"Missing {Area}")

    for File in (
        "AGENTS.md",
        "build.bat",
        "release.bat",
        "tools/find_blender.bat",
        "tools/harness.bat",
        "tools/check_lod.bat",
        "tools/build.py",
        "tools/gbfr_compat.py",
        "tools/vendor/yaml/__init__.py",
        "tools/vendor/PyYAML-LICENSE.txt",
        "config/community.yaml",
        "tools/inputs.py",
        "tools/review.py",
        "tools/build_checks.py",
        "tools/harness.py",
        "tools/overlap.py",
        "tools/check_lod.py",
        "config/colors.yaml",
        "config/acceptance.yaml",
        "config/baseline.yaml",
    ):
        Require((Root / File).is_file(), f"Missing {File}")

    LocalRules = (Root / ".gitignore").read_text(encoding="utf-8").splitlines()

    for Pattern in ("/Notice.md", "/docs/"):
        Require(Pattern in LocalRules, f"Missing local exclusion {Pattern}")

    Policy = Parsed[Root / "config/acceptance.yaml"]
    Actor = Parsed[Root / "config/actor.yaml"]
    Manifest = Parsed[Root / "config/ModConfig.json"]
    ActorKey = Actor["id"]
    Character = Actor["package"]["character"]

    Require(ActorKey == Expected["id"] and Character == Expected["character"], "Wrong character")
    Require(
        Manifest["ModId"] == Expected["modId"] and Rules["app"] in Manifest["SupportedAppId"], "Wrong ID or app"
    )

    Require(
        Manifest["ModDependencies"] == [Rules["manager"]]
        and not Manifest["ModDll"]
        and not Manifest["IsLibrary"],
        "Unexpected package type or dependency",
    )
    Require(
        Manifest["ModName"] == Policy["namePrefix"] + Character and not re.search(r"\s", Manifest["ModName"]),
        "Mod name mismatch",
    )
    Require(
        Manifest["ModDescription"] == Policy["descriptionPrefix"] + " " + Character, "Mod description mismatch"
    )
    Require(re.fullmatch(r"[\w.-]+", Manifest["ModVersion"]), "Invalid version")

    Require(
        Manifest["ModAuthor"] == Policy["modAuthor"] == "Unknown & nameerror"
        and Manifest["ModName"] == "ReverseBunnyTweyen"
        and Manifest["ModDescription"] == "Reverse Bunny Tweyen", "Wrong name, description or author"
    )
    Colors = Parsed[Root / "config/colors.yaml"]
    Locked = Parsed[Root / "config/community.yaml"]
    Require(
        Colors == {str(Index): {4: "black", 5: "white"}.get(Index, "community") for Index in range(11)}
        and {Key for Key, Value in Colors.items() if Value == "community"} == set(Locked)
        and Policy["blackColor"] == "4" and Policy["whiteColor"] == "5", "Unexpected color mapping"
    )
    Base = Root / "source" / ActorKey
    Scene = Base / (ActorKey + ".blend")

    Require(list((Root / "source").rglob("*.blend")) == [Scene] and Scene.is_file(), "Expected one role source")
    Require(
        {InputFile.name for InputFile in (Root / "source").iterdir() if InputFile.is_dir()} == {ActorKey},
        "Extra source directory",
    )

    for File in ("model.minfo", "model.skeleton"):
        Require((Base / File).is_file(), f"Missing {File}")

    Layout = Parsed[Base / "layout.yaml"]
    Require(Layout["actor"] == ActorKey and len(Layout["levels"]) == Policy["lodCount"], "Wrong LOD layout")
    Require(len(FileKeys(Base / "materials", ".mmat")) == Policy["materials"], "MMAT count mismatch")

    Require(
        Policy["lodCount"] == 1 and Layout["levels"][0]["collection"] == "LOD0", "Expected a single LOD0"
    )
    Model = f"GBFR/data/model/pl/{ActorKey}/"
    Mesh = f"GBFR/data/model_streaming/lod0/{ActorKey}.mmesh"
    Skeleton = Model + ActorKey + ".skeleton"
    Info = Model + ActorKey + ".minfo"
    Reference = {Mesh: None, Skeleton: Digest(Base / "model.skeleton"), Info: Digest(Base / "model.minfo")}
    Require(Reference[Info] == Layout["metadata_hash"], "MINFO differs from layout")

    Reference.update(ShaderReference(Base, Policy))

    for Index, Theme in Colors.items():
        File = Base / "materials" / Theme / (Index + ".mmat")
        Reference[Model + "vars/" + Index + ".mmat"] = MaterialHash(File, Index, Theme, Locked, Policy)

    Inventory = Parsed[Root / "formats/textures.yaml"]
    DdsNames = FileKeys(Root / "textures", ".dds")
    Headers = FileKeys(Root / "formats/wtb", ".bin")
    Missing = sorted(set(Inventory) - (Headers & DdsNames))
    Extras = sorted((Headers | DdsNames) - set(Inventory))

    Require(not Missing and not Extras, f"DDS/WTB inventory mismatch. Missing {Missing}, extra {Extras}")
    Tiers = Counter(TextureName.split("/")[0] for TextureName in Inventory)
    Require(Tiers == {Tier: Policy["texturesPerTier"] for Tier in Policy["textureTiers"]}, "Tier mismatch")
    Baseline = Parsed[Root / "config/baseline.yaml"]
    Require(Reference[Skeleton] == Baseline[Skeleton], "Original skeleton changed")
    Sources = {}

    for Name, Entry in Inventory.items():
        DdsPath = Root / "textures" / (Name + ".dds")
        Header = Root / "formats/wtb" / (Name + ".bin")
        Require(
            DdsPath.stat().st_size == Entry["bytes"] and Digest(Header) == Entry["header"],
            f"DDS size or WTB header mismatch {Name}",
        )
        Wrapper = Header.read_bytes()
        Data = DdsPath.read_bytes()
        Size = 148 if Data[84:88] == b"DX10" else 128
        Require(
            len(Wrapper) == 4096 and Wrapper[:4] == b"WTB\0" and Data[:4] == b"DDS "
            and struct.unpack_from("<I", Wrapper, 32)[0] == 4096
            and struct.unpack_from("<I", Wrapper, 64)[0] == len(Data)
            and struct.unpack_from("<II", Data, 12) == (Entry["height"], Entry["width"])
            and sha256(Data[:Size]).hexdigest() == Entry["dds_header"]
            and 0 <= Entry["padding"] < 4096, f"Invalid native texture {Name}"
        )
        Sources[Name] = sha256(Data).hexdigest()
        Target = f"GBFR/data/texture/{Name}.texture"
        Container = sha256(Wrapper)
        Container.update(Data)
        Container.update(bytes(Entry["padding"]))
        Reference[Target] = Container.hexdigest()
        Require(Target not in Baseline or Reference[Target] == Baseline[Target], f"Community texture changed {Name}")

    Require(
        len({SafeGameName(Name) for Name in Reference}) == len(Reference) == Policy["gameResources"],
        "Payload path collision or size error",
    )
    Require(
        len({SafeGameName(ResourceName) for ResourceName in Baseline})
        == len(Baseline)
        == Policy["communityResources"],
        "Baseline path collision or size error",
    )
    Require(
        all(re.fullmatch("[a-f0-9]{64}", HashValue) for HashValue in Baseline.values()), "Invalid resource digest"
    )

    Details = dict(
        actor=ActorKey,
        modId=Manifest["ModId"],
        name=Manifest["ModName"],
        description=Manifest["ModDescription"],
        version=Manifest["ModVersion"],
        texts=Texts,
        sceneSha256=Digest(Scene),
        author=Manifest["ModAuthor"],
        gameResources=len(Reference),
        baselineResources=len(Baseline),
        releaseConfigured=(Root / "config/release.yaml").is_file(),
        textureTiers=dict(Tiers),
        layoutLods=Policy["lodCount"],
    )

    return dict(
        root=Root,
        scene=Scene,
        baseline=Baseline,
        mod=Manifest,
        details=Details,
        textures=Sources,
        reference=Reference,
        policy=Policy,
    )

def CheckArchive(Project, FileName, Checksum, IsDev, Changes):
    Manifest = Project["mod"]
    Accepted = Project["reference"]
    Expected = Manifest["ModId"] + "-" + Manifest["ModVersion"]
    Suffix = r"-dev-[0-9a-f]{10}" if IsDev else ""
    Require(re.fullmatch(re.escape(Expected) + Suffix + r"\.zip", FileName), "Unexpected output name")

    FilePath = Project["root"] / "dist" / FileName
    Require(FilePath.resolve() == FilePath and Checksum == Digest(FilePath), "Missing or stale archive")
    Require(
        FilePath.with_suffix(".sha256").read_text(encoding="utf-8").strip() == Checksum + "  " + FileName,
        "Sidecar SHA mismatch",
    )

    Report = Load(FilePath.with_suffix(".json"))
    Require(
        Report["sha256"] == Checksum
        and Report["size"] == FilePath.stat().st_size
        and Report["file"] == FileName
        and Report["game_files"] == len(Accepted),
        "Stale build report",
    )

    Prefix = Manifest["ModId"] + "/"
    Actual = {}
    with ZipFile(FilePath) as Archive:
        Names = sorted(Prefix + Name for Name in [*Accepted, "ModConfig.json"])
        Require(sorted(Archive.namelist()) == Names, "ZIP paths missing, duplicated or unexpected")

        for Name in Names:
            Value = Archive.read(Name)
            Actual[Name.removeprefix(Prefix)] = sha256(Value).hexdigest()

            if Name == Prefix + "ModConfig.json":
                Require(json.loads(Value, object_pairs_hook=Unique) == Manifest, "Wrong embedded ModConfig")

    Require(Actual == Report["hashes"], "Per-file hash differs")

    if IsDev:
        # Build appends ModConfig after its sorted game paths.
        Ordered = {PathName: Actual[PathName] for PathName in sorted(Actual) if PathName != "ModConfig.json"}
        Ordered["ModConfig.json"] = Actual["ModConfig.json"]
        Json = json.dumps(Ordered, ensure_ascii=False, indent=2, allow_nan=False)
        Require(FileName.endswith("-dev-" + sha256((Json + "\n").encode()).hexdigest()[:10] + ".zip"), "Dev ID mismatch")
    else:
        Require(Actual == Load(Project["root"] / "config/release.yaml"), "Unapproved release contents")

    Actual.pop("ModConfig.json")
    Baseline = Project["baseline"]
    Diff = dict(
        added=sorted(Actual.keys() - Baseline.keys()),
        removed=sorted(Baseline.keys() - Actual.keys()),
        modified=sorted(Name for Name in Actual.keys() & Baseline.keys() if Actual[Name] != Baseline[Name]),
    )
    Changed = sorted(Diff["added"] + Diff["removed"] + Diff["modified"])
    Require(Diff == Report["baseline_diff"] == Changes, "Incorrect community delta")
    Require(Changed == Report["changed_from_baseline"], "Stale changed list")
    Require(Actual == Accepted, "Archive differs from the inspected sources or exported model")

    Project["reference"] = Actual
    return dict(file=FileName, sha256=Checksum, entries=len(Actual) + 1, changes=Changed)

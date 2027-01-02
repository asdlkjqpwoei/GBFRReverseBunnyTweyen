"""Run with Blender in background mode. No game, add-on, network or user profile required."""

from pathlib import Path
import argparse
import hashlib
import os
import re
import sys
import tempfile
import zipfile

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))

import bpy
import mesh
from mesh import Digest, Require
from settings import Root, Read, Load, Project
from fabric_release import ComposeLighting
from assets import JsonBytes, Token, Materials, FabricShaderPath

def VertexCount(SceneObject):
    return len(SceneObject.data.vertices)

def Export(Actor, Recompute=False, SelfTest=False):
    Name = Token(Actor["id"])
    Base = "source/" + Name + "/"
    Layout = Load(Base + "layout.yaml")

    Require(
        Layout["actor"] == Name and len(Layout["levels"]) == Load("config/acceptance.yaml")["lodCount"],
        Name + " invalid layout",
    )

    Blend = Root / Base / (Name + ".blend")
    Require(Blend.resolve(strict=True) == Blend, "Unexpected Blender path")

    bpy.ops.wm.open_mainfile(filepath=str(Blend), load_ui=False, use_scripts=False)
    Scene = bpy.context.scene
    Scene.frame_set(1)
    bpy.context.view_layer.update()

    Require(
        not bpy.data.libraries and not bpy.utils.blend_paths(absolute=False, packed=False, local=True),
        "Pack all external data before building " + Name,
    )

    for Image in bpy.data.images:

        if Image.packed_file:
            Require(
                Image.filepath_raw.startswith("//")
                and ".." not in Image.filepath_raw.replace(chr(92), "/").split("/"),
                "Absolute or parent image path",
            )

    Armature = Scene.objects[Name]
    Require(Armature.type == "ARMATURE" and Armature.parent is None, Name + " invalid armature")
    Require(Armature.matrix_world.is_identity, Name + " transformed armature")
    mesh.CheckRig(Armature, Layout["rig"])

    Palette = {Bone: Index for Index, Bone in enumerate(Layout["palette"])}
    Require(
        len(Palette) == len(Layout["palette"]) and set(Palette) <= set(Layout["rig"]),
        Name + " invalid bone palette",
    )

    Raw = Read(Base + "model.minfo")
    Require(Digest(Raw) == Layout["metadata_hash"], Name + " metadata mismatch")

    Limits = []
    Output = {f"model/pl/{Name}/{Name}.skeleton": Read(Base + "model.skeleton")}

    for Index, Row in enumerate(Layout["levels"]):
        Group = bpy.data.collections[Row["collection"]]
        LevelArguments = (Group, Row, Palette, Armature, Recompute)
        Data, LowerBound, UpperBound = mesh.PackLevel(*LevelArguments)

        Require(len(Data) == Row["vertices"] * 48 + Row["triangles"] * 12, "Stream size mismatch")

        Output[f"model_streaming/lod{Index}/{Name}.mmesh"] = Data
        Limits.append((LowerBound, UpperBound))
        print(
            Name,
            Group.name,
            Row["vertices"],
            "vertices",
            Row["triangles"],
            "triangles",
            Digest(Data),
            flush=True,
        )

        if Index == 0 and SelfTest:
            # Prove the export follows a real vertex edit and can be reversed without saving.
            TestObject = min(Group.objects, key=VertexCount)
            Vertex = TestObject.data.vertices[0]
            Previous = Vertex.co.copy()

            try:
                Vertex.co.x += 0.0001
                TestObject.data.update()
                Altered = mesh.PackLevel(*LevelArguments)[0]
                Require(Altered != Data, "Geometry edit did not reach the model stream")
            finally:
                Vertex.co = Previous
                TestObject.data.update()

            Require(mesh.PackLevel(*LevelArguments)[0] == Data, "Round-trip mismatch")
            print(Name, "in-memory vertex edit and undo verified", flush=True)

    Output["model/pl/" + Name + "/" + Name + ".minfo"] = mesh.Bounds(Raw, Layout, Limits)
    return Output

def FileDigest(FilePath):

    with FilePath.open("rb") as Stream:
        return hashlib.file_digest(Stream, "sha256").hexdigest()

def WriteArchive(Payload, Config, Hashes, Changes, IsDev=True):
    Key = Token(Config["ModId"])
    Version = Token(Config["ModVersion"])
    Suffix = "-dev-" + Digest(JsonBytes(Hashes))[:10] if IsDev else ""
    Stem = Key + "-" + Version + Suffix

    Target = Root / "dist"

    if "GBFRFabricLoader.dll" in Payload:
        Target = Target / "Reloaded"

    Require(Target.resolve() == Target, "Output directory cannot be a symbolic link")
    Target.mkdir(exist_ok=True)

    with tempfile.TemporaryDirectory(dir=Target) as Scratch:
        TempArchive = Path(Scratch) / str(Stem + ".zip")

        with zipfile.ZipFile(TempArchive, "x", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as Archive:

            for FilePath, Raw in sorted(Payload.items()):
                Item = zipfile.ZipInfo(Key + "/" + FilePath, date_time=(1980, 1, 1, 0, 0, 0))
                Item.create_system = 3
                Item.external_attr = 0o100644 << 16
                Archive.writestr(Item, Raw, compress_type=zipfile.ZIP_DEFLATED, compresslevel=6)

        with zipfile.ZipFile(TempArchive) as Archive:
            Require(
                Archive.namelist() == [Key + "/" + ResourcePath for ResourcePath in sorted(Payload)],
                "Unexpected ZIP entries",
            )

            for FilePath, AssetHash in Hashes.items():
                Require(
                    Digest(Archive.read(Key + "/" + FilePath)) == AssetHash, "ZIP readback failed: " + FilePath
                )

        ArchiveHash = FileDigest(TempArchive)
        Report = dict(
            file=TempArchive.name,
            sha256=ArchiveHash,
            size=TempArchive.stat().st_size,
            game_files=sum(Name.startswith("GBFR/") for Name in Hashes),
            changed_from_baseline=sorted(Changes["modified"] + Changes["added"] + Changes["removed"]),
            baseline_diff=Changes,
            hashes=Hashes,
        )
        TempArchive.with_suffix(".json").write_bytes(JsonBytes(Report))
        TempArchive.with_suffix(".sha256").write_text(
            ArchiveHash + "  " + TempArchive.name + "\n", encoding="ascii", newline="\n"
        )

        # Refuse to overwrite different output for the same version.
        for StagedFile in Path(Scratch).iterdir():
            OutputFile = Target / StagedFile.name
            Require(
                OutputFile.resolve() == OutputFile
                and (not OutputFile.exists() or FileDigest(StagedFile) == FileDigest(OutputFile)),
                "Different local artifact exists. Move it aside or change the version: " + str(OutputFile),
            )

        for StagedFile in sorted(Path(Scratch).iterdir()):
            OutputFile = Target / StagedFile.name

            if not OutputFile.exists():
                os.replace(StagedFile, OutputFile)

    print("Verified", TempArchive.name, ArchiveHash, flush=True)

def Assemble(Actor, Recalculate=False, SelfTest=False):
    Model = Export(Actor, Recalculate, SelfTest)
    Game = Materials(Actor)

    Require(not Game.keys() & Model.keys(), "Duplicate game asset")
    Game.update(Model)

    return {"GBFR/data/" + FilePath: Raw for FilePath, Raw in Game.items()}

def CheckPaths(Key, Policy, Payload):
    Require(len(Payload) == Policy["gameResources"], Key + " unexpected resource count")
    Require(len({Name.casefold() for Name in Payload}) == len(Payload), "Overlapping asset paths")

    Model = f"GBFR/data/model/pl/{Key}/"
    Expected = {Model + Key + Suffix for Suffix in (".minfo", ".skeleton")}
    Expected.update(Model + f"vars/{Index}.mmat" for Index in range(Policy["materials"]))
    Expected.update(
        f"GBFR/data/model_streaming/lod{Index}/{Key}.mmesh" for Index in range(Policy["lodCount"])
    )
    Expected.add("GBFR/data/" + FabricShaderPath)
    Require(Expected <= Payload.keys(), "Missing mesh, rig, metadata, material variant or fabric shader")
    Tiers = {f"GBFR/data/texture/{Token(Tier)}" for Tier in Policy["textureTiers"]}
    Found = set()

    for Name in Payload.keys() - Expected:
        Folder, _, Texture = Name.rpartition("/")
        Require(Folder in Tiers and Token(Texture).endswith(".texture"), "Unexpected game resource " + Name)
        Found.add(Folder)

    Require(Found == Tiers, "Missing texture tier")

def Compare(Key, Hashes, Baseline):
    Skeleton = f"GBFR/data/model/pl/{Key}/{Key}.skeleton"
    Require(Hashes[Skeleton] == Baseline[Skeleton], "The original skeleton must be preserved")

    for PathName, Value in Baseline.items():
        Require(PathName.startswith("GBFR/data/") and re.fullmatch("[a-f0-9]{64}", Value), "Invalid baseline")

    Result = {
        "added": sorted(Hashes.keys() - Baseline.keys()),
        "removed": sorted(Baseline.keys() - Hashes.keys()),
        "modified": sorted(Name for Name in Hashes.keys() & Baseline.keys() if Hashes[Name] != Baseline[Name]),
    }

    for Label, Paths in Result.items():
        print(Label, len(Paths), Paths, flush=True)

    return Result

def Main(CommandLine):
    Parser = argparse.ArgumentParser()
    Mode = Parser.add_mutually_exclusive_group()
    Mode.add_argument("--release", action="store_true", help="Reproduce an explicitly accepted release")
    Mode.add_argument("--dev", action="store_true", help="Build an isolated content-addressed candidate")
    Parser.add_argument("--self-test", action="store_true", help="Test reversible edits in memory")
    Parser.add_argument("--recalculate", action="store_true", help="Recompute all shading frames")
    Parser.add_argument("--actor", help="Optional identity check for batch calls")

    Parser.add_argument("--integrated", action="store_true", help="Package approved Reloaded-II components")
    Arguments = Parser.parse_args(CommandLine)
    Require(
        not Arguments.integrated or Arguments.release or Arguments.dev,
        "Use -Integrated with -Mode Dev or -Mode Release",
    )

    Actor, Config, Policy = Project()
    Key = Token(Actor["id"])
    Token(Config["ModId"])
    Require(
        Key == "pl2300" and Config["ModId"] == "gbfr.reversebunny.tweyen"
        and Config["ModName"] == "ReverseBunnyTweyen" and Config["ModDescription"] == "Reverse Bunny Tweyen"
        and Config["ModAuthor"] == Policy["modAuthor"] == "Unknown & nameerror", "Unexpected Tweyen package identity"
    )

    if Arguments.release:
        Require(
            (Root / "config/release.yaml").is_file(),
            "No approved config/release.yaml. Use Dev until a release has been accepted.",
        )
        Approved = Load("config/release.yaml")

    Require(not Arguments.actor or Arguments.actor == Key, "This project belongs to " + Key)
    Require(Config["ModId"].rsplit(".", 1)[-1] == Actor["package"]["character"].casefold(), "Mod ID mismatch")

    print("Blender", bpy.app.version_string, flush=True)
    print("Blender executable", bpy.app.binary_path, flush=True)
    print("Package", Config["ModId"], Config["ModName"], Config["ModDescription"], flush=True)

    Baseline = Load("config/baseline.yaml")
    Require(len(Baseline) == Policy["communityResources"], "Invalid community baseline size")
    Payload = Assemble(Actor, Arguments.recalculate, Arguments.self_test)
    CheckPaths(Key, Policy, Payload)

    Hashes = {FilePath: Digest(Data) for FilePath, Data in sorted(Payload.items())}
    print("Model metadata", Hashes[f"GBFR/data/model/pl/{Key}/{Key}.minfo"], flush=True)
    Changes = Compare(Key, Hashes, Baseline)
    print(Key, "verified", len(Hashes), "game resources against", len(Baseline), "community files", flush=True)

    Payload["ModConfig.json"] = JsonBytes(Config)
    Hashes["ModConfig.json"] = Digest(Payload["ModConfig.json"])

    if Arguments.release:
        Require(Approved == Hashes, "Release differs from the accepted resource or manifest hashes. Use Dev.")

    if Arguments.integrated:
        Native, NativeHashes = ComposeLighting(Config)
        Payload.update(Native)
        Hashes.update(NativeHashes)

    if Arguments.dev or Arguments.release:
        WriteArchive(Payload, Config, Hashes, Changes, Arguments.dev)
    else:
        print("Dry run finished. No outputs written.")

if __name__ == "__main__":
    Main(sys.argv[sys.argv.index("--") + 1 :])

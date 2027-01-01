"""Invoke the same project batch file that artists use and require fresh evidence."""

import ast
import os
from pathlib import Path
import re
import subprocess
import time

from inputs import CheckArchive, Digest, Load, Require

def Write(FilePath, Value):
    Text = Value.replace("\r\n", "\n").replace("\r", "\n").rstrip("\n")
    FilePath.write_bytes((Text + "\n").replace("\n", "\r\n").encode("utf-8"))

def Invoke(Command, Root, Log, Options):
    Environment = dict(os.environ, PYTHONUTF8="1", PYTHONIOENCODING="utf-8")

    if Options.blender:
        Environment["BLENDER_BIN"] = str(Path(Options.blender).resolve(strict=True))

    Start = time.monotonic()
    try:
        Process = subprocess.run(
            Command,
            cwd=Root,
            env=Environment,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            timeout=Options.timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as Error:
        Write(Log, (Error.stdout or b"").decode("utf-8", "replace") + "\nTIMEOUT")
        raise RuntimeError(f"Timeout after {Options.timeout}s. See {Log.name}") from Error

    Output = Process.stdout.decode("utf-8", "replace")
    Write(Log, Output)

    Require(Process.returncode == 0, f"Exit {Process.returncode}, see {Log.name}")
    return Output, round(time.monotonic() - Start, 2)

def Verify(Project, Options, Folder, Row):
    Key = Project["details"]["actor"]
    Root = Project["root"]
    Mode = "Check" if Options.action == "check" else "Dev" if Options.dev else "Release"
    Row["mode"] = Mode
    Row["L1"] = "FAIL"

    Log, Seconds = Invoke(
        ["cmd.exe", "/d", "/c", "build.bat", "-Mode", Mode, "-SelfTest"], Root, Folder / "build.log", Options
    )
    Row["buildSeconds"] = Seconds

    Require(f"{Key} in-memory vertex edit and undo verified" in Log, "Incomplete self-test")
    Summary = re.findall(rf"^{Key} verified (\d+) game resources against (\d+) community files", Log, re.M)
    Require(
        Summary == [(str(len(Project["reference"])), str(len(Project["baseline"])))],
        "Missing resource summary or inventory mismatch",
    )
    Stream = re.findall(rf"^{Key} LOD0 \d+ vertices \d+ triangles ([a-f0-9]{{64}})", Log, re.M)
    Metadata = re.findall(r"^Model metadata ([a-f0-9]{64})", Log, re.M)
    Require(len(Stream) == len(Metadata) == 1, "Missing mesh or metadata digest")
    Project["reference"][f"GBFR/data/model_streaming/lod0/{Key}.mmesh"] = Stream[0]
    Project["reference"][f"GBFR/data/model/pl/{Key}/{Key}.minfo"] = Metadata[0]
    Changes = {}

    for Label in ("added", "modified", "removed"):
        Metrics = re.findall(rf"^{Label} (\d+) (.*)$", Log, re.M)
        Require(len(Metrics) == 1, f"Missing {Label} summary")
        Count, Names = Metrics[0]
        Paths = ast.literal_eval(Names.strip())
        Require(isinstance(Paths, list) and len(Paths) == int(Count), f"Invalid {Label} count")
        Changes[Label] = Paths

    Current, Before = Project["reference"], Project["baseline"]
    Require(
        Changes["added"] == sorted(Current.keys() - Before.keys())
        and Changes["removed"] == sorted(Before.keys() - Current.keys())
        and Changes["modified"] == sorted(Name for Name in Current.keys() & Before.keys() if Current[Name] != Before[Name]),
        "Inconsistent source comparison",
    )
    Row["changes"] = Changes
    Row["blenderVersion"] = re.search(r"^Blender ([0-9.]+)", Log, re.M).group(1)
    Require(Digest(Project["scene"]) == Project["details"]["sceneSha256"], "Source scene changed during build")

    if Mode == "Check":
        Require("Dry run finished. No outputs written." in Log, "Expected Check")
        Row["L1"] = "PASS"
        return

    Row["L1"] = "PASS"
    Row["L2"] = "FAIL"

    ArchiveMatches = re.findall(r"^Verified (\S+\.zip) ([a-f0-9]{64})\s*$", Log, re.M)
    Require(len(ArchiveMatches) == 1, "Missing fresh Verified line")
    Row["archive"] = CheckArchive(Project, *ArchiveMatches[0], Options.dev, Changes)
    Row["L2"] = "PASS"

    if Options.action != "review":
        return

    Row["L3"] = "FAIL"
    Executable = Path(re.search(r"^Blender executable (.*)$", Log, re.M).group(1).strip())
    Require(
        Executable.is_absolute() and Executable.name.lower() == "blender.exe" and Executable.is_file(),
        "Cannot locate the Blender used for the build",
    )

    Script = Path(__file__).resolve().with_name("review.py")
    _, RenderTime = Invoke(
        [
            Executable,
            "--background",
            "--factory-startup",
            "--disable-autoexec",
            Project["scene"],
            "--python-exit-code",
            "1",
            "--python",
            Script,
            "--",
            Root,
            Folder,
        ],
        Root,
        Folder / "review.log",
        Options,
    )

    Require(Digest(Project["scene"]) == Project["details"]["sceneSha256"], "Source scene changed during review")

    Evidence = Load(Folder / "poses.json")
    ReviewOptions = Project["policy"]["review"]
    Require(
        Evidence["actor"] == Key
        and Evidence["frames"] == ReviewOptions["frames"]
        and Evidence["angles"] == ReviewOptions["angles"]
        and len(Evidence["samples"]) == Project["policy"]["lodCount"] * len(ReviewOptions["frames"]),
        "Incomplete pose coverage",
    )

    ImagePath = Folder / "LOD.png"
    with ImagePath.open("rb") as Stream:
        Require(Stream.read(8) == b"\x89PNG\r\n\x1a\n", "No PNG evidence")
    Row["geometry"] = dict(
        poses=Evidence["frames"],
        angles=Evidence["angles"],
        samples=len(Evidence["samples"]),
        maxBoundsDrift=Evidence["maxDrift"],
        reviewThreshold=Evidence["threshold"],
        seconds=RenderTime,
        imageSha256=Digest(ImagePath),
        visual="MANUAL",
        game="NOT_RUN",
    )
    Row["L3"] = "REVIEW" if Evidence["maxDrift"] > ReviewOptions["maxLodBoundsDrift"] else "MEASURED"

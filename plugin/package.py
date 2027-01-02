"""Build and verify the optional graphics add-on separately from the Reloaded data ZIP."""
import argparse
import hashlib
from pathlib import Path
import struct
import sys
import zipfile

Root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Root / "tools"))
from compile_fabric import Compile, Source, Packaged
from settings import Load

def Require(Condition, Message):

    if not Condition:
        raise ValueError(Message)

def Digest(Data):
    return hashlib.sha256(Data).hexdigest()

def Bytes(Data):
    return ",".join(f"0x{Byte:02x}" for Byte in Data)

def Prepare(Output):
    Output.mkdir(parents=True, exist_ok=True)
    Policy = Load("config/acceptance.yaml")["fabricShader"]
    Normal = Packaged.read_bytes()
    Require(Digest(Source.read_bytes()) == Policy["hlslSha256"], "Unexpected source")
    Require(Digest(Normal) == Policy["psoSha256"] and Compile(Source) == Normal, "Resource PSO mismatch")
    Variant = Output / "Lighting.hlsl"
    Variant.write_bytes(b"#define FABRIC_BRIDGE 1\r\n" + Source.read_bytes())
    Shader = Compile(Variant)
    Require(Shader != Normal, "No lighting variant")

    Data = Load("plugin/programs.yaml")
    Require(Digest(Shader) == Data["bridgeSha256"], "Unexpected lighting shader")
    Data["previousFabric"].append([len(Normal), Normal[4:20].hex()])
    Header = [
        "#pragma once",
        "struct Program { size_t Size; unsigned char Identifier[16]; };",
        "constexpr Program Programs[] = {",
    ]
    Seen = set()

    for Size, Key in Data["previousFabric"]:
        Signature = bytes.fromhex(Key)
        Require(len(Signature) == 16 and Size > 32 and Key not in Seen, "Invalid program list")
        Seen.add(Key)
        Header.append(f"    {{{Size}, {{{Bytes(Signature)}}}}},")

    Header.extend(["};", "constexpr unsigned char LightingCode[] = {"])

    for Index in range(0, len(Shader), 32):
        Header.append("    " + Bytes(Shader[Index:Index + 32]) + ",")

    Header.append("};")
    (Output / "Programs.hpp").write_bytes(("\r\n".join(Header) + "\r\n").encode())
    print("Embedded DXBC", Digest(Shader), "recognized programs", len(Seen))

def Verify(Output, Release):
    Binary = Output / "GBFRFabricLighting.addon64"
    Data = Binary.read_bytes()
    Offset = struct.unpack_from("<I", Data, 60)[0]
    Require(Data[Offset:Offset + 6] == b"PE\0\0\x64\x86", "Expected PE x64")
    Require(struct.unpack_from("<H", Data, Offset + 22)[0] & 0x2000, "Expected a DLL")
    Require(Compile(Output / "Lighting.hlsl") in Data, "Embedded DXBC missing")
    Require(str(Root).lower().encode() not in Data.lower(), "Private build path in binary")
    print(Binary, len(Data), Digest(Data))

    if not Release:
        return

    Version = Load("config/ModConfig.json")["ModVersion"]
    Files = {
        Binary.name: Data,
        "ReShade-LICENSE.md": (Root / "tools/vendor/reshade/LICENSE.md").read_bytes(),
        "Installation.md": Load("plugin/installation.yaml")["guide"].replace("\n", "\r\n").encode("utf-8"),
    }
    Dist = Root / "dist"
    Dist.mkdir(exist_ok=True)
    Temp = Output / "Candidate.zip"

    with zipfile.ZipFile(Temp, "w", zipfile.ZIP_DEFLATED) as Stream:

        for Name, Content in Files.items():
            Stream.writestr(zipfile.ZipInfo(Name), Content, compress_type=zipfile.ZIP_DEFLATED)

    with zipfile.ZipFile(Temp) as Stream:
        Require(Stream.namelist() == list(Files), "Invalid add-on inventory")
        Require(all(Stream.read(Name) == Content for Name, Content in Files.items()), "Invalid add-on contents")

    Hash = Digest(Temp.read_bytes())
    Archive = Dist / f"GBFRFabricLighting-{Version}-dev-{Hash[:10]}.zip"

    if Archive.exists():
        Require(Temp.read_bytes() == Archive.read_bytes(), "Archive already exists with different contents")
        Temp.unlink()
    else:
        Temp.rename(Archive)

    Require(Hash == Digest(Archive.read_bytes()), "Archive digest mismatch")
    Archive.with_suffix(".sha256").write_bytes(f"{Hash}  {Archive.name}\r\n".encode())
    print("Verified", Archive, Hash)

def Main():
    Parser = argparse.ArgumentParser(description=__doc__)
    Parser.add_argument("action", choices=["prepare", "verify"])
    Parser.add_argument("mode", choices=["Debug", "Release"])
    Options = Parser.parse_args()
    Output = Root / "out/plugin" / Options.mode

    if Options.action == "prepare":
        Prepare(Output)
    else:
        Verify(Output, Options.mode == "Release")

if __name__ == "__main__":
    Main()

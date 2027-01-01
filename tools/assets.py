"""Read lossless material inputs and turn the working DDS files into game containers."""

import json
import re
import struct
import numpy as np
from settings import Read, Load
from mesh import Digest, Require

def JsonBytes(Item):
    return (json.dumps(Item, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8")

def Token(Value):
    Require(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]*", Value), f"Invalid asset ID: {Value}")
    return Value

def InspectMaterial(Blob, Positions=None, CheckSheer=False):
    """Walk the MMAT FlatBuffer without an add-on or code generator."""

    def Number(Format, Offset):
        Require(Offset >= 0, "Negative MMAT address")
        return struct.unpack_from("<" + Format, Blob, Offset)[0]

    def Field(Base, Index):
        VTable = Base - Number("i", Base)
        Offset = 4 + 2 * Index

        Require(VTable >= 0 and Offset + 2 <= Number("H", VTable), "Missing table entry")
        Delta = Number("H", VTable + Offset)
        Require(Delta > 0, "Missing material field")

        return Base + Delta

    def ReadTarget(Offset):
        return Offset + Number("I", Offset)

    def Tables(Base, Index):
        StringOffset = ReadTarget(Field(Base, Index))
        Length = Number("I", StringOffset)
        Require(0 < Length <= 128, "Invalid material list")
        return [ReadTarget(StringOffset + 4 * (SlotKey + 1)) for SlotKey in range(Length)]

    RootTable = ReadTarget(0)
    Require(Number("I", Field(RootTable, 0)) == 20230727, "Unsupported material format")

    MaterialSlots = []

    for MaterialOffset in Tables(RootTable, 1):
        Maps = {}

        for Link in Tables(MaterialOffset, 1):
            TextureSlot = Number("I", Field(Link, 0))
            StringOffset = ReadTarget(Field(Link, 1))
            End = StringOffset + 4 + Number("I", StringOffset)

            Require(StringOffset + 4 <= End < len(Blob) and Blob[End] == 0, "Unterminated material name")
            Require(TextureSlot not in Maps, "Duplicate MMAT texture slot")

            Maps[TextureSlot] = Blob[StringOffset + 4 : End].decode("utf8")

            if Positions is not None:
                Positions.append((StringOffset + 4, End, Maps[TextureSlot]))

        if CheckSheer and len(MaterialSlots) in (11, 12, 13):
            Values = ReadTarget(Field(MaterialOffset, 0))
            Pairs = Number("I", Values)
            Require(0 < Pairs <= 128, "Invalid fabric shader parameters")
            Settings = dict(struct.iter_unpack("<II", Blob[Values + 4 : Values + 4 + Pairs * 8]))
            Require(
                Pairs == 3 and Settings == {0x2AEDA6AD: 0, 0x2B5C866C: 0, 0x93D9F63A: 1}
                and [Number("B", Field(MaterialOffset, Index)) for Index in (5, 6)] == [7, 11],
                "Expected the alpha-blended material pass without depth writes",
            )
            Require(
                set(Maps) == {0x35091AFA, 0x3F2B4D59, 0x847A6CBD, 0xADBA7C37}
                and Maps[0x847A6CBD] == Maps[0x3F2B4D59],
                "Mask1 must read the alpha channel of the matching fabric map",
            )
            Banks = Tables(RootTable, 2)
            Indices = ReadTarget(Field(MaterialOffset, 2))
            Require(Number("I", Indices) == 2, "Expected the element pixel and vertex buffers")
            Pixel, Vertex = struct.unpack_from("<2H", Blob, Indices + 4)
            Require(Pixel < len(Banks) and Vertex < len(Banks), "Invalid gauze parameter index")
            PixelData = ReadTarget(Field(Banks[Pixel], 0))
            VertexData = ReadTarget(Field(Banks[Vertex], 0))
            IsWhite = Maps[0x847A6CBD].endswith("_w_lod0_albd")
            FabricTint = (2.15, 2.48, 2.68) if IsWhite else (.01, .009, .008)
            FabricRim = (0.94, 1.09, 1.18) if IsWhite else FabricTint
            FabricExponent = 0.22 if IsWhite else 1
            Gain = 1 if IsWhite else 0
            ExpectedId = 0x921CC009 if IsWhite else 0xEF0FDBA9
            Require(
                Number("I", PixelData) == 28 and Number("I", VertexData) == 8
                and Number("I", Field(Banks[Pixel], 1)) == ExpectedId
                and Number("I", Field(Banks[Vertex], 1)) == 0xDE01D0FF,
                "Incorrect element buffer layout or identifier",
            )
            ExpectedPixel = struct.pack(
                "<28f", 1, 1, 0, 0, 0, 0, 1, 1, *FabricTint, FabricExponent, *FabricRim, 0,
                1, 1, Gain, 2300, 5 if IsWhite else 4, -2300, 0, 0, 0, 0, 0, 0
            )
            Require(
                Blob[PixelData + 4 : PixelData + 116] == ExpectedPixel
                and Blob[VertexData + 4 : VertexData + 36] == struct.pack("<8f", 0, 0, 1, 1, 0, 0, 0, 0),
                "Incorrect gauze tint, coverage, shader marker, clipping or vertex offset",
            )

        MaterialSlots.append(Maps)

    return MaterialSlots

def CheckGauze(Output, Actor):
    """All three fabric maps use fractional coverage across the entire shared mip chain."""

    for Theme in ("black", "white"):

        Names = Actor["albedo"][Theme]
        Require(len({Names[Key] for Key in ("11", "12", "13")}) == 3, "Expected independent inner and outer maps")

        for Slot in ("11", "12", "13"):
            Name = Actor["albedo"][Theme][Slot]
            Small = memoryview(Output[f"texture/2k/{Name}.texture"])[4096:]
            Large = memoryview(Output[f"texture/4k/{Name}.texture"])[4096:]
            End = struct.unpack_from("<I", Output[f"texture/4k/{Name}.texture"], 64)[0]
            SmallEnd = struct.unpack_from("<I", Output[f"texture/2k/{Name}.texture"], 64)[0]

            for Data, Size in ((Small, 2048), (Large, 4096)):
                Require(
                    struct.unpack_from("<II", Data, 12) == (Size, Size)
                    and struct.unpack_from("<I", Data, 28)[0] == Size.bit_length()
                    and struct.unpack_from("<I", Data, 128)[0] == 99, "Missing BC7 sRGB mips on " + Name
                )

            Require(Small[148:SmallEnd] == Large[148 + 4096 * 4096 : End], "Inconsistent gauze tiers on " + Name)
            Blocks = np.frombuffer(Large[148:End], "<u8").reshape(-1, 2)
            Require(np.all(Blocks[:, 0] & 127 == 64), "Expected BC7 mode 6 for " + Name)
            # Both endpoints of each mode 6 block are fractional. Every interpolated
            # texel is therefore fractional, including the last 1 x 1 level.
            Low = ((Blocks[:, 0] >> 49) & 127) * 2 + (Blocks[:, 0] >> 63)
            High = ((Blocks[:, 0] >> 56) & 127) * 2 + (Blocks[:, 1] & 1)
            Require(
                min(Low.min(), High.min()) >= 2 and max(Low.max(), High.max()) <= 253,
                "Fully transparent or opaque fabric block on " + Name
            )

def CheckSkin(Output, Actor, Tiers):
    """Only the inherited upper-leg correction may differ from community skin."""
    for Tier in Tiers:
        Prefix = "texture/" + Tier + "/"
        Original = Output[Prefix + "pl2300_skin_lod0_albd.texture"]
        for Theme in ("black", "white"):
            Name = Actor["albedo"][Theme]["9"]
            Current = Output[Prefix + Name + ".texture"]
            Start = 4096 + 148
            End = Start + 4096 * 4096
            Require(Current[:Start] == Original[:Start] and Current[End:] == Original[End:],
                    "Unexpected community skin format or padding")
            Source = np.frombuffer(Original[Start:End], "V16")
            Target = np.frombuffer(Current[Start:End], "V16")
            Changed = np.flatnonzero(Source != Target).astype("<u4")
            Require(len(Changed) == 58509 and Digest(Changed.tobytes()) == "38d7ee97af2c2229f88788b6f545109ca7e2a9063b2337a634924483b8c6c375",
                    "Skin differences must be confined to the original upper-leg correction")

FabricShaderPath = "shader/ps/model/foward/lookdev/ps_elementallookdev.pso"

def FabricShader(ActorId, Lock):
    """Check both local inputs. Only the compiled pixel shader goes into the package."""
    Source = f"source/{ActorId}/shaders/ps_elementallookdev"
    Code = Read(Source + ".hlsl")
    Program = Read(Source + ".pso")
    Require(Digest(Code) == Lock["hlslSha256"], "Fabric shader source changed")
    Require(Digest(Program) == Lock["psoSha256"], "Fabric pixel shader changed")
    Require(
        len(Program) >= 36 and Program[:4] == b"DXBC" and struct.unpack_from("<I", Program, 24)[0] == len(Program),
        "Invalid fabric shader container",
    )
    return Program

def Materials(Actor):
    """Read the stored MMATs and assemble the original WTB bytes, including per-file padding."""
    Colors = Load("config/colors.yaml")
    Policy = Load("config/acceptance.yaml")
    Baseline = Load("config/baseline.yaml")
    Inventory = Load("formats/textures.yaml")
    Locked = Load("config/community.yaml")
    Output = {}
    Used = set()
    Tiers = Policy["textureTiers"]
    Expected = {str(Index): {4: "black", 5: "white"}.get(Index, "community") for Index in range(11)}
    Require(Colors == Expected and len(Colors) == Policy["materials"], "Only colors 4 and 5 may be replaced")
    ActorId = Token(Actor["id"])
    Lock = Policy["fabricShader"]
    Output[FabricShaderPath] = FabricShader(ActorId, Lock)

    for Color, Theme in Colors.items():
        Data = Read(f"source/{ActorId}/materials/{Theme}/{Color}.mmat")
        Slots = InspectMaterial(Data, CheckSheer=Theme != "community")
        Require(len(Slots) == 19, "Expected 19 material slots")
        Target = f"model/pl/{ActorId}/vars/{Color}.mmat"

        if Theme == "community":
            Require(Digest(Data) == Locked[Color], f"Community color {Color} changed")

            for Slot, Original in enumerate((0, 0, 0, 0, 0, 0, 2, 9), 11):
                Require(Slots[Slot] == Slots[Original], f"Color {Color} changed material {Slot}")
        else:

            Require(Digest(Data) == Lock["materialSha256"][Color], "Unexpected fabric material " + Color)
            Require(
                Slots[18] == {
                    0x3F2B4D59: "pl2300_skin_lod0_albd",
                    0xADBA7C37: "pl2300_skin_lod0_nrml",
                    0x847A6CBD: "pl2300_skin_lod0_msk1",
                    0x6137BA13: "pl2300_skin_lod0_msk2",
                    0x5A2C820C: "pre_outline",
                } and Slots[9] == {**Slots[18], 0x3F2B4D59: Actor["albedo"][Theme]["9"]},
                "The upper body and arms must use the original community skin",
            )

            for Slot, Name in Actor["albedo"][Theme].items():
                Require(Slots[int(Slot)][0x3F2B4D59] == Name, f"Wrong albedo on color {Color} slot {Slot}")

        for Links in Slots:

            for Name in Links.values():
                Token(Name)

                if Name.startswith(("pre_", "common_")):
                    continue

                Require(Name.startswith((ActorId + "_", "tw4_", "tw5_")), "Unexpected texture " + Name)

                for Tier in Tiers:
                    Key = Tier + "/" + Name
                    Native = "GBFR/data/texture/" + Key + ".texture"

                    if Key in Inventory:
                        Used.add(Key)
                    else:
                        Require(
                            Name.startswith(ActorId + "_") and not Name.startswith(ActorId + "_rb")
                            and Native not in Baseline, "Missing texture " + Key
                        )

        Output[Target] = Data

    Require(Used == set(Inventory), "Unreferenced texture in project")

    for Tier in Tiers:
        Count = sum(Key.startswith(Tier + "/") for Key in Inventory)
        Require(Count == Policy["texturesPerTier"], Tier + " texture count differs")

    for Key, Spec in Inventory.items():
        Header = Read(f"formats/wtb/{Key}.bin")
        Dds = Read(f"textures/{Key}.dds")
        Size = 148 if Dds[84:88] == b"DX10" else 128
        Require(
            Header[:4] == b"WTB\0" and Digest(Header) == Spec["header"]
            and struct.unpack_from("<I", Header, 32)[0] == len(Header) == 4096
            and struct.unpack_from("<I", Header, 64)[0] == len(Dds) == Spec["bytes"],
            Key + " invalid container or size"
        )
        Require(
            Dds[:4] == b"DDS " and Digest(Dds[:Size]) == Spec["dds_header"]
            and struct.unpack_from("<II", Dds, 12) == (Spec["height"], Spec["width"])
            and 0 <= Spec["padding"] < 4096, Key + " DDS format, dimensions or mip layout changed"
        )
        Target = f"texture/{Key}.texture"
        Container = Header + Dds + bytes(Spec["padding"])
        Source = "GBFR/data/" + Target

        if Source in Baseline:
            Require(Digest(Container) == Baseline[Source], "Original texture changed " + Key)

        Output[Target] = Container

    CheckSkin(Output, Actor, Tiers)
    CheckGauze(Output, Actor)
    return Output

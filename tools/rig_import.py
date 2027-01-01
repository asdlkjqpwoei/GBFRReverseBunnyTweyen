"""Read Tweyen's bind skeleton and deform palette directly from the two native FlatBuffers."""

from pathlib import Path
from struct import unpack_from

import bpy
from mathutils import Matrix, Quaternion

GameToBlender = Matrix(((1, 0, 0, 0), (0, 0, -1, 0), (0, 1, 0, 0), (0, 0, 0, 1)))
NoParent = 65535

class NativeTable:
    def __init__(self, PathName, Magic):
        self.Data = Path(PathName).read_bytes()
        self.Root = self.Target(0)

        if self.Number("I", self.Field(self.Root, 0)) != Magic:
            raise ValueError(f"Unsupported format in {PathName}")

    def Number(self, Format, Offset):
        return unpack_from("<" + Format, self.Data, Offset)[0]

    def Target(self, Offset):
        return Offset + self.Number("I", Offset)

    def Field(self, Table, Slot, Optional=False):
        VTable = Table - self.Number("i", Table)
        Entry = 4 + Slot * 2
        Delta = self.Number("H", VTable + Entry) if Entry < self.Number("H", VTable) else 0

        if Delta:
            return Table + Delta

        if not Optional:
            raise ValueError(f"Missing field {Slot} at {Table}")

        return None

    def Vector(self, Table, Slot):
        Address = self.Target(self.Field(Table, Slot))
        return Address + 4, self.Number("I", Address)

def BindPose(SkeletonPath):
    Skeleton = NativeTable(SkeletonPath, 20230729)
    Start, Count = Skeleton.Vector(Skeleton.Root, 1)
    Pose = []
    Names = set()

    for Index in range(Count):
        Bone = Skeleton.Target(Start + Index * 4)
        Address = Skeleton.Field(Bone, 1, Optional=True)
        Parent = Skeleton.Number("H", Address) if Address is not None else 0
        Offset, Size = Skeleton.Vector(Bone, 2)
        Name = Skeleton.Data[Offset : Offset + Size].decode("ascii")

        if not Name or Name in Names or (Parent != NoParent and Parent >= Index):
            raise ValueError(f"Invalid bone {Index} / {Name} with parent {Parent}")

        Names.add(Name)
        Position = unpack_from("<3f", Skeleton.Data, Skeleton.Field(Bone, 3))
        X, Y, Z, W = unpack_from("<4f", Skeleton.Data, Skeleton.Field(Bone, 4))
        Scale = unpack_from("<3f", Skeleton.Data, Skeleton.Field(Bone, 5))
        Rotation = Quaternion((W, X, Y, Z))

        if Scale != (1.0, 1.0, 1.0) or abs(Rotation.magnitude - 1.0) > 1e-5:
            raise ValueError(f"Expected a rigid rest transform on {Name}")

        Local = Rotation.normalized().to_matrix().to_4x4()
        Local.translation = Position
        ParentMatrix = GameToBlender if Parent == NoParent else Pose[Parent][2]
        Pose.append((Name, Parent, ParentMatrix @ Local))

    return Pose

def ImportRig(SkeletonPath, MInfoPath):
    """Create the rest rig in object space. MMESH indices address Palette, independent of Blender order."""
    Pose = BindPose(SkeletonPath)
    Model = NativeTable(MInfoPath, 20240213)
    Start, Count = Model.Vector(Model.Root, 6)
    IDs = unpack_from(f"<{Count}H", Model.Data, Start)

    if not IDs or len(set(IDs)) != Count or max(IDs) >= len(Pose):
        raise ValueError("Invalid deform palette")

    Palette = [Pose[Index][0] for Index in IDs]
    Context = bpy.context
    Name = "pl2300.Rig"

    if Context.mode != "OBJECT" or Name in bpy.data.objects:
        raise ValueError(f"Create {Name} once in Object mode")

    Active = Context.view_layer.objects.active
    Selected = list(Context.selected_objects)
    Data = bpy.data.armatures.new(Name)
    Data.display_type = "STICK"
    Rig = bpy.data.objects.new(Name, Data)
    Context.scene.collection.objects.link(Rig)

    try:

        for Object in Selected:
            Object.select_set(False)

        Rig.select_set(True)
        Context.view_layer.objects.active = Rig
        bpy.ops.object.mode_set(mode="EDIT")
        Bones = []

        for BoneName, Parent, Bind in Pose:
            Bone = Data.edit_bones.new(BoneName)

            if Parent != NoParent:
                Bone.parent = Bones[Parent]

            Bone.tail = (0, 0.05, 0)
            Bone.matrix = Bind
            Group = Data.collections.get(BoneName[:2]) or Data.collections.new(BoneName[:2])
            Group.assign(Bone)
            Bones.append(Bone)

        bpy.ops.object.mode_set(mode="OBJECT")
        Context.view_layer.update()

        for BoneName, Parent, Bind in Pose:
            Bone = Data.bones[BoneName]
            Actual = Bone.matrix_local
            ExpectedParent = None if Parent == NoParent else Data.bones[Pose[Parent][0]]
            Error = max(abs(Actual[I][J] - Bind[I][J]) for I in range(4) for J in range(4))

            if Bone.parent != ExpectedParent or Error > 1e-5:
                raise ValueError(f"Bind mismatch on {BoneName}, maximum error {Error}")

        Rig.select_set(False)
    except Exception:

        if Rig.mode != "OBJECT":
            bpy.ops.object.mode_set(mode="OBJECT")

        bpy.data.objects.remove(Rig, do_unlink=True)
        bpy.data.armatures.remove(Data)
        raise
    finally:
        Context.view_layer.objects.active = Active

        for Object in Selected:
            Object.select_set(True)

    return Rig, Palette

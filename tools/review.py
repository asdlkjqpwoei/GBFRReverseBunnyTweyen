"""Render static technical views of evaluated LODs, without saving the .blend."""

import json
import math
from pathlib import Path
import sys

import bpy
from mathutils import Matrix
import numpy as np

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent / "vendor"))
from settings import Load

def DiagnosticPose(Actor, Frame, ReviewSettings):
    # Evaluate a repeatable shoulder and hip test only on the second preview frame.
    Rig = bpy.context.scene.objects[Actor]

    for Name, Axis, Degrees in ReviewSettings["poseRotations"]:
        Bone = Rig.pose.bones[Name]
        Rest = Bone.bone.matrix_local.to_3x3()
        Rotation = Matrix.Rotation(math.radians(Degrees if Frame == ReviewSettings["poseFrame"] else 0), 3, Axis)
        Bone.matrix_basis = (Rest.inverted() @ Rotation @ Rest).to_4x4()

def Evaluate(Scene, Levels, Frames, Suffix, Actor, ReviewSettings):

    for Group in Levels:
        Group.hide_viewport = False
        Group.hide_render = False

    Faces = [
        SourceObject
        for SourceObject in Scene.objects
        if SourceObject.type == "MESH" and SourceObject.name.endswith(Suffix)
    ]
    Data = []
    Samples = []

    for Frame in Frames:

        if not Scene.frame_start <= Frame <= Scene.frame_end:
            raise ValueError(f"Frame outside range: {Frame}")

        Scene.frame_set(Frame)
        DiagnosticPose(Actor, Frame, ReviewSettings)
        bpy.context.view_layer.update()
        Graph = bpy.context.evaluated_depsgraph_get()

        for Index, Group in enumerate(Levels):
            Objects = []
            Vertices = []
            Triangles = 0

            for SourceObject in [*Group.objects, *Faces]:
                Evaluated = SourceObject.evaluated_get(Graph)
                Mesh = bpy.data.meshes.new_from_object(Evaluated, depsgraph=Graph)
                Mesh.transform(Evaluated.matrix_world)
                Mesh.materials.clear()
                Objects.append((Mesh, SourceObject.name))

                if SourceObject in Faces:
                    continue

                Positions = np.empty(3 * len(Mesh.vertices), dtype=np.float32)
                Mesh.vertices.foreach_get("co", Positions)
                Vertices.append(Positions.reshape((-1, 3)))
                Triangles += len(Mesh.loop_triangles)

            Positions = np.concatenate(Vertices)

            if not np.isfinite(Positions).all() or not Triangles:
                raise ValueError(f"Invalid evaluated geometry {Frame} {Group.name}")

            Bounds = np.stack([Positions.min(0), Positions.max(0)])

            if Index == 0:
                Reference = Bounds

            Height = float(Reference[1, 2] - Reference[0, 2])

            if Height <= 0:
                raise ValueError("Degenerate pose")

            Drift = float(np.max(np.abs(Bounds - Reference))) / Height

            Samples.append(
                dict(
                    frame=Frame,
                    level=Group.name,
                    vertices=len(Positions),
                    triangles=Triangles,
                    bounds=Bounds.tolist(),
                    boundsDrift=Drift,
                )
            )
            Data.append((Frame, Index, Objects))

    return Data, Samples

def Draw(Data, Samples, Levels, ReviewSettings, Target):
    Board = bpy.data.scenes.new("GBFR geometry review")
    Board.render.engine = "BLENDER_WORKBENCH"
    Board.world = bpy.data.worlds.new("Review background")
    Board.world.color = (0.039, 0.054, 0.077)
    Board.view_settings.view_transform = "Standard"

    Shading = Board.display.shading
    Shading.light = "STUDIO"
    Shading.color_type = "OBJECT"
    Shading.background_type = "WORLD"
    Shading.show_cavity = True
    Shading.cavity_type = "WORLD"
    Shading.show_specular_highlight = False
    Shading.show_shadows = False

    Board.display.render_aa = "8"
    Board.render.image_settings.file_format = "PNG"
    Board.render.resolution_percentage = 100

    Angles = ReviewSettings["angles"]
    Frames = ReviewSettings["frames"]
    Columns = len(Angles) * len(Frames)
    Rows = len(Levels)
    Board.render.resolution_x = Columns * ReviewSettings["tileWidth"]
    Board.render.resolution_y = Rows * ReviewSettings["tileHeight"]

    Center = np.array(ReviewSettings["cameraCenter"])
    Step = ReviewSettings["worldHeight"]
    Width = Step * ReviewSettings["tileWidth"] / ReviewSettings["tileHeight"]

    for Sample in Samples:
        Radius = np.max(np.abs(np.array(Sample["bounds"]) - Center), axis=0)

        for Angle in Angles:
            Radians = math.radians(Angle)
            Horizontal = abs(math.cos(Radians)) * Radius[0] + abs(math.sin(Radians)) * Radius[1]

            if Horizontal >= Width / 2 or Radius[2] >= Step / 2:
                raise ValueError(f"Pose exceeds the fixed review frame: {Sample['frame']} {Sample['level']}")

    Camera = bpy.data.cameras.new("Orthographic")
    Camera.type = "ORTHO"
    Camera.ortho_scale = max(Columns * Width, Rows * Step)
    Board.camera = bpy.data.objects.new("Camera", Camera)
    Board.collection.objects.link(Board.camera)
    Board.camera.location = (0, -10, 0)
    Board.camera.rotation_euler = (math.pi / 2, 0, 0)

    for Frame, Row, Objects in Data:

        for Column, Angle in enumerate(Angles):
            HorizontalOffset = (Frames.index(Frame) * len(Angles) + Column - (Columns - 1) / 2) * Width
            VerticalOffset = ((Rows - 1) / 2 - Row) * Step
            Transform = (
                Matrix.Translation((HorizontalOffset, 0, VerticalOffset))
                @ Matrix.Rotation(math.radians(Angle), 4, "Z")
                @ Matrix.Translation(-Center)
            )

            for Mesh, Name in Objects:
                ViewObject = bpy.data.objects.new(Name, Mesh)
                Board.collection.objects.link(ViewObject)
                ViewObject.matrix_world = Transform
                ViewObject.color = (
                    (0.30, 0.60, 0.72, 1)
                    if Name.startswith(tuple(ReviewSettings["accentPrefixes"]))
                    else (0.63, 0.69, 0.78, 1)
                )

    Board.render.filepath = str(Target)

    if "FINISHED" not in bpy.ops.render.render(write_still=True, scene=Board.name):
        raise ValueError("Unable to render comparison")

    if not Target.is_file() or Target.stat().st_size < 1024:
        raise ValueError("Missing comparison image")

def Main():
    Root, Folder = map(Path, sys.argv[sys.argv.index("--") + 1 :])
    Policy = Load("config/acceptance.yaml")
    Actor = Load("config/actor.yaml")["id"]
    Layout = Load(f"source/{Actor}/layout.yaml")

    if Path(bpy.data.filepath).resolve() != (Root / f"source/{Actor}/{Actor}.blend").resolve():
        raise ValueError("Unexpected file")

    Levels = [bpy.data.collections[Level["collection"]] for Level in Layout["levels"]]
    ReviewSettings = Policy["review"]

    if (
        len(
            [
                SourceObject
                for SourceObject in bpy.context.scene.objects
                if SourceObject.type == "MESH" and SourceObject.name.endswith(ReviewSettings["previewFaceSuffix"])
            ]
        )
        != 1
    ):
        raise ValueError("Expected one preview face")

    if (
        not ReviewSettings["frames"]
        or not ReviewSettings["angles"]
        or len(set(ReviewSettings["frames"])) != len(ReviewSettings["frames"])
    ):
        raise ValueError("Expected a unique set of review frames and at least one viewing angle")

    Data, Samples = Evaluate(
        bpy.context.scene, Levels, ReviewSettings["frames"], ReviewSettings["previewFaceSuffix"], Actor, ReviewSettings
    )

    for Item in Samples:
        Level = next(LodLayout for LodLayout in Layout["levels"] if LodLayout["collection"] == Item["level"])

        if any(Item[Key] != Level[Key] for Key in ("vertices", "triangles")):
            raise ValueError("Evaluated topology differs from layout")

    Folder.mkdir(exist_ok=True)
    Draw(Data, Samples, Levels, ReviewSettings, Folder / "LOD.png")

    Result = dict(
        setup=ReviewSettings,
        actor=Actor,
        samples=Samples,
        frames=ReviewSettings["frames"],
        angles=ReviewSettings["angles"],
        maxDrift=max(Item["boundsDrift"] for Item in Samples),
        threshold=ReviewSettings["maxLodBoundsDrift"],
    )

    (Folder / "poses.json").write_text(json.dumps(Result, indent=2) + "\n", encoding="utf-8", newline="\r\n")
    print("MEASURED", len(Samples), "exports, max bounds drift", Result["maxDrift"])

if __name__ == "__main__":
    Main()

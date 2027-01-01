"""Compare sources, packaged resource paths and local Reloaded-II installations."""

from itertools import combinations
from inputs import Digest, Load, Require, SafeGameName

def PathsByKey(Project):
    return {SafeGameName(Name): Value for Name, Value in Project["reference"].items()}

def Cross(Projects):
    Comparisons = []

    for LeftProject, RightProject in combinations(Projects, 2):
        Left = PathsByKey(LeftProject)
        Right = PathsByKey(RightProject)
        LeftTextures = LeftProject["textures"]
        RightTextures = RightProject["textures"]
        Shared = sorted(LeftTextures.keys() & RightTextures.keys())
        Collisions = sorted(Left.keys() & Right.keys())
        Comparisons.append(
            dict(
                packages=[LeftProject["mod"]["ModId"], RightProject["mod"]["ModId"]],
                sameId=LeftProject["mod"]["ModId"].casefold() == RightProject["mod"]["ModId"].casefold(),
                sharedSourceCount=len(Shared),
                sharedSourceDeltas=[
                    ResourceKey
                    for ResourceKey in Shared
                    if LeftTextures[ResourceKey] != RightTextures[ResourceKey]
                ],
                sameData=[ResourceKey for ResourceKey in Collisions if Left[ResourceKey] == Right[ResourceKey]],
                differentData=[
                    ResourceKey for ResourceKey in Collisions if Left[ResourceKey] != Right[ResourceKey]
                ],
            )
        )

    return Comparisons

def Scan(Root, Rules):
    Active = Load(Root / "Apps" / Rules["app"] / "AppConfig.json")["EnabledMods"]
    Require(isinstance(Active, list), "Invalid EnabledMods")

    Order = {Name.casefold(): PositionIndex for PositionIndex, Name in enumerate(Active, 1)}
    Require(len(Order) == len(Active), "Duplicate enabled mod")

    Mods = []

    for Folder in sorted((Root / "Mods").iterdir()):

        if not Folder.is_dir():
            continue

        FilePath = Folder / "ModConfig.json"
        Base = Folder / "GBFR/data"

        if not FilePath.is_file() and not Base.is_dir():
            continue

        Metadata = Load(FilePath) if FilePath.is_file() else {}
        Key = Metadata.get("ModId")
        Files = {}

        if Base.is_dir():

            for Item in Base.rglob("*"):

                if Item.is_file():
                    Relative = Item.relative_to(Folder).as_posix()
                    Name = SafeGameName(Relative)
                    Require(Name not in Files, f"Duplicate local path {Relative}")
                    Files[Name] = Item

        Position = Order.get(Key.casefold()) if Key else None
        Mods.append(dict(id=Key, folder=Folder.name, order=Position, meta=Metadata, files=Files))

    return Mods, Order

def Compare(Project, Inventory):
    Mods, Order = Inventory
    Current = Project["mod"]
    Key = Current["ModId"].casefold()
    Paths = PathsByKey(Project)

    Copies = []
    Conflicts = []
    Missing = []

    for Dependency in Current["ModDependencies"]:

        if Dependency.casefold() not in Order or not any(
            (InstalledMod["id"] or "").casefold() == Dependency.casefold() for InstalledMod in Mods
        ):
            Missing.append(Dependency)

    for Mod in Mods:
        Files = Mod["files"]
        Selected = (Mod["id"] or "").casefold() == Key
        Overlap = sorted(Paths.keys() & Files.keys())

        if not (Selected or Overlap):
            continue

        Pending = [Name for Name in Overlap if Paths[Name] is None]
        Changes = [Name for Name in Overlap if Name not in Pending and Digest(Files[Name]) != Paths[Name]]
        Summary = dict(
            id=Mod["id"],
            folder=Mod["folder"],
            position=Mod["order"],
            overlap=len(Overlap),
            same=len(Overlap) - len(Changes) - len(Pending),
            unverified=Pending,
            different=Changes,
        )

        if Selected:
            Raw = Mod["meta"]
            Summary.update(
                missing=sorted(Paths.keys() - Files.keys()),
                extra=sorted(Files.keys() - Paths.keys()),
                fields=[
                    FieldName
                    for FieldName in Current
                    if FieldName not in Raw or Raw[FieldName] != Current[FieldName]
                ],
                loaderFields=sorted(set(Raw) - set(Current)),
            )
            Copies.append(Summary)
        else:

            if not Mod["id"]:
                State = "UNKNOWN"
            elif not Mod["order"]:
                State = "DISABLED"
            elif Key in Order:
                State = "BOTH_ENABLED"
            else:
                State = "OTHER_ENABLED"

            Summary.update(state=State, paths=Overlap)
            Conflicts.append(Summary)

    return dict(
        enabledPosition=Order.get(Key),
        missingDependencies=Missing,
        copies=Copies,
        conflicts=Conflicts,
        multipleCopies=len(Copies) > 1,
    )

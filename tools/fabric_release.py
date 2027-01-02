"""Validate the offline native inputs and compose one standalone Reloaded-II mod."""
import hashlib
import json
from settings import Load, Read

Loader = "GBFRFabricLoader.dll"
Components = {
    Loader: Loader,
    "Fabric/Runtime/ReShade64.asi": "ReShade64.asi",
    "Fabric/GBFRFabricLighting.addon64": "GBFRFabricLighting.addon64",
    "Fabric/ReShade-LICENSE.md": "ReShade-LICENSE.md",
}

def ComposeLighting(Config):
    Approved = Load("config/fabric_release.yaml")
    Manifest = dict(Config, ModNativeDll64=Loader, CanUnload=False)
    Content = json.dumps(Manifest, indent=2, ensure_ascii=False, allow_nan=False)
    Files = {
        "ModConfig.json": (Content + "\n").replace("\n", "\r\n").encode("utf-8"),
        "Fabric/Installation.md": Approved["guide"].replace("\n", "\r\n").encode("utf-8"),
    }

    for OutputName, InputName in Components.items():
        Files[OutputName] = Read("tools/vendor/fabric/" + InputName)

    Digests = {Name: hashlib.sha256(Data).hexdigest() for Name, Data in Files.items()}

    if Approved["files"] != Digests:
        raise ValueError("Unexpected Reloaded-II manifest, runtime, add-on, license or installation guide")

    return Files, Digests

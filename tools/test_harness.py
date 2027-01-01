"""Offline regression suite. Everything created here is confined to temporary fixtures."""

import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from zipfile import ZipFile

Home = Path(__file__).resolve().parent
sys.path.insert(0, str(Home))
from build_checks import Write
from inputs import CheckArchive, CheckText, CheckTree, Digest, Load, SafeGameName
from inputs import MaterialHash, ShaderReference
from overlap import Compare, Cross, Scan

def Fingerprint(Data):
    return hashlib.sha256(Data).hexdigest()

class PipelineCase(unittest.TestCase):

    def setUp(self):
        self.TemporaryFolder = tempfile.TemporaryDirectory(prefix="GBFR fixtures ")
        self.addCleanup(self.TemporaryFolder.cleanup)
        self.Root = Path(self.TemporaryFolder.name).resolve()

        self.Name = "GBFR/data/model_streaming/lod0/pl1234.mmesh"
        self.Manifest = dict(ModId="sample.a", ModDependencies=["manager"], ModVersion="1", ModName="Sample")
        self.Payload = b"first"
        self.Base = {self.Name: Fingerprint(self.Payload)}
        self.Project = dict(
            mod=self.Manifest,
            root=self.Root,
            baseline=self.Base,
            reference=self.Base,
            textures={"2k/common": "1"},
        )

        self.ArchivePath = self.Root / "dist/sample.a-1.zip"
        self.ArchivePath.parent.mkdir()

    def MakeZip(self, Payload=None, Extra=False, Omit=False, Wrong=False, IsDev=False):

        Payload = self.Payload if Payload is None else Payload
        Fields = dict(self.Manifest)

        if Wrong:
            Fields["ModName"] = "Something else"

        Items = {"ModConfig.json": json.dumps(Fields).encode()}

        if not Omit:
            Items[self.Name] = Payload

        if Extra:
            Items[self.Name.upper()] = b"ambiguous"

        Manifest = Fingerprint(Items["ModConfig.json"])
        Hashes = {self.Name: Fingerprint(Payload), "ModConfig.json": Manifest}

        if IsDev:
            Encoded = (json.dumps(Hashes, indent=2) + "\n").encode()
            self.ArchivePath = self.ArchivePath.with_name("sample.a-1-dev-" + Fingerprint(Encoded)[:10] + ".zip")
            self.Project["reference"] = {self.Name: Fingerprint(Payload)}
        else:
            Approved = dict(self.Base, **{"ModConfig.json": Fingerprint(json.dumps(self.Manifest).encode())})
            (self.Root / "config").mkdir(exist_ok=True)
            Write(self.Root / "config/release.yaml", json.dumps(Approved))

        self.Changes = dict(added=[], removed=[], modified=[self.Name] if Payload != self.Payload else [])

        with ZipFile(self.ArchivePath, "w") as Output:

            for Key, Raw in Items.items():
                Output.writestr("sample.a/" + Key, Raw)

        Checksum = Digest(self.ArchivePath)
        Write(self.ArchivePath.with_suffix(".sha256"), Checksum + "  " + self.ArchivePath.name)

        Report = dict(
            file=self.ArchivePath.name,
            size=self.ArchivePath.stat().st_size,
            sha256=Checksum,
            game_files=1,
            baseline_diff=self.Changes,
            changed_from_baseline=[self.Name] if Payload != self.Payload else [],
            hashes={ItemKey: Fingerprint(ItemValue) for ItemKey, ItemValue in Items.items()},
        )

        Write(self.ArchivePath.with_suffix(".json"), json.dumps(Report))
        return Checksum

    def test_release(self):
        Result = CheckArchive(self.Project, self.ArchivePath.name, self.MakeZip(), False, self.Changes)
        self.assertEqual(Result["entries"], 2)

    def test_missing_release(self):
        Checksum = self.MakeZip()
        (self.Root / "config/release.yaml").unlink()

        with self.assertRaises(FileNotFoundError):
            CheckArchive(self.Project, self.ArchivePath.name, Checksum, False, self.Changes)

    def test_pending_mesh(self):
        Report = dict(self.Project, reference={self.Name: None})
        Current = dict(
            id="sample.b", folder="old", order=2, meta={}, files={self.Name.casefold(): self.Root / "no-file"}
        )
        Value = Compare(Report, ([Current], {}))["conflicts"][0]
        self.assertEqual(Value["unverified"], [self.Name.casefold()])
        self.assertFalse(Value["same"] or Value["different"])

    def test_bad_manifest(self):
        with self.assertRaisesRegex(ValueError, "ModConfig"):
            CheckArchive(self.Project, self.ArchivePath.name, self.MakeZip(Wrong=True), False, self.Changes)

    def test_missing_asset(self):
        with self.assertRaisesRegex(ValueError, "ZIP paths"):
            CheckArchive(self.Project, self.ArchivePath.name, self.MakeZip(Omit=True), False, self.Changes)

    def test_case_collision(self):
        with self.assertRaisesRegex(ValueError, "ZIP paths"):
            CheckArchive(self.Project, self.ArchivePath.name, self.MakeZip(Extra=True), False, self.Changes)

    def test_reject_release_change(self):
        with self.assertRaisesRegex(ValueError, "Unapproved"):
            CheckArchive(self.Project, self.ArchivePath.name, self.MakeZip(b"edit"), False, self.Changes)

    def test_report_dev_change(self):
        Checksum = self.MakeZip(b"edit", IsDev=True)
        Result = CheckArchive(self.Project, self.ArchivePath.name, Checksum, True, self.Changes)

        self.assertEqual(Result["changes"], [self.Name])
        self.assertEqual(self.Project["baseline"], {self.Name: Fingerprint(b"first")})

    def test_stale_report(self):
        Checksum = self.MakeZip()
        Data = Load(self.ArchivePath.with_suffix(".json"))
        Data["hashes"][self.Name] = "0" * 64
        Write(self.ArchivePath.with_suffix(".json"), json.dumps(Data))

        with self.assertRaisesRegex(ValueError, "Per-file"):
            CheckArchive(self.Project, self.ArchivePath.name, Checksum, False, self.Changes)

    def test_stale_sidecar(self):
        Checksum = self.MakeZip()
        Write(self.ArchivePath.with_suffix(".sha256"), "0" * 64 + "  " + self.ArchivePath.name)
        with self.assertRaisesRegex(ValueError, "Sidecar"):
            CheckArchive(self.Project, self.ArchivePath.name, Checksum, False, self.Changes)

    def test_unsafe_relative_path(self):

        for Part in ("../x", "/x", "A" + ":/file", "a\\file", "x. /y"):
            with self.subTest(part=Part), self.assertRaises(ValueError):
                SafeGameName("GBFR/data/" + Part)

    def test_text(self):
        File = self.Root / "notice.md"

        for Bad in (b"\xef\xbb\xbfabc\r\n", b"no-final", b"LF\n", b"mixed\nx\r\n", b"\xff\r\n"):
            File.write_bytes(Bad)
            with self.subTest(bad=Bad), self.assertRaises(ValueError):
                CheckText(File)

        Write(File, "正确")
        CheckText(File)

    def test_batch_only(self):

        for FileName, Content in (
            ("setup.ps1", "example"),
            ("test.cmd", "@echo off"),
            ("task.bat", "pwsh.exe -File task.ps1"),
        ):
            with tempfile.TemporaryDirectory(dir=self.Root) as Folder:
                File = Path(Folder) / FileName
                Write(File, Content)
                with self.subTest(name=FileName), self.assertRaises(ValueError):
                    CheckTree(Path(Folder), [])

    def test_absolute_path(self):
        Config = self.Root / "options.yaml"
        Write(Config, "asset: 'D" + ":/sample.blend'")
        with self.assertRaisesRegex(ValueError, "Machine-specific"):
            CheckTree(self.Root, [])

    def test_repeated_key(self):

        for FileName, Content in [
            ("sample.yaml", "nested:\n  one: a\n  one: b"),
            ("sample.json", '{"one": 1, "one": 2}'),
        ]:
            File = self.Root / FileName
            Write(File, Content)
            with self.subTest(name=FileName), self.assertRaises(ValueError):
                Load(File)

    def test_shared_source_vs_output(self):
        Other = dict(
            self.Project,
            mod={"ModId": "sample.b"},
            textures={"2k/common": "2"},
            reference={"GBFR/data/model_streaming/lod0/pl4321.mmesh": "x"},
        )
        Row = Cross([self.Project, Other])[0]
        self.assertEqual(Row["sharedSourceDeltas"], ["2k/common"])
        self.assertFalse(Row["differentData"] or Row["sameData"])

        Other["reference"] = {self.Name.replace("pl1234", "PL1234"): "x"}
        self.assertEqual(len(Cross([self.Project, Other])[0]["differentData"]), 1)
        self.assertTrue(Cross([self.Project, self.Project])[0]["sameId"])

    def test_loader_states(self):
        AppConfig = self.Root / "Apps/test.exe/AppConfig.json"
        AppConfig.parent.mkdir(parents=True)

        for Folder, Key, Data in [
            ("first", "sample.a", self.Payload),
            ("candidate", "sample.b", b"other"),
            ("helper", "manager", None),
        ]:
            Root = self.Root / "Mods" / Folder
            Root.mkdir(parents=True)
            Write(Root / "ModConfig.json", json.dumps(dict(self.Manifest, ModId=Key)))

            if Data:
                FilePath = Root / self.Name
                FilePath.parent.mkdir(parents=True)
                FilePath.write_bytes(Data)

        for Enabled, Expected in [
            (["sample.a"], "DISABLED"),
            (["sample.a", "sample.b"], "BOTH_ENABLED"),
            (["sample.b"], "OTHER_ENABLED"),
        ]:
            Write(AppConfig, json.dumps(dict(EnabledMods=["manager", *Enabled])))
            Data = Compare(self.Project, Scan(self.Root, {"app": "test.exe"}))
            self.assertEqual(Data["conflicts"][0]["state"], Expected)
            self.assertEqual(Data["copies"][0]["same"], 1)
            self.assertFalse(Data["missingDependencies"])

    def test_log_added_is_not_redirect(self):

        Manifest = Load(Home.parent / "config/ModConfig.json")
        Actor = Load(Home.parent / "config/actor.yaml")
        ModId = Manifest["ModId"]
        Log = self.Root / "test.txt"
        Manager = "[gbfrelink.utility.manager] "
        Target = f"model_streaming/lod0/{Actor['id']}.mmesh"
        Added = f"{Manager}- {ModId}: Added {Target} as new external file"
        Wrong = f"{Manager}Redirect: mods/another/gbfr/data/{Target}"
        Right = f"{Manager}Redirect: mods/{ModId}/gbfr/data/{Target}"

        for Index, State in enumerate(["NO TRACE", "NOT OBSERVED", "ROUTED"]):
            Write(Log, "\n".join([Added, Wrong, Right][: Index + 1]))
            Process = subprocess.run(
                [sys.executable, "-I", "-B", "-X", "utf8", Home / "check_lod.py", Log],
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=True,
            )
            self.assertIn("LOD0 " + State, Process.stdout)
            self.assertIn("LOD0 Added lines=[1]", Process.stdout)

class FabricCase(unittest.TestCase):

    def setUp(self):
        Temporary = tempfile.TemporaryDirectory(prefix="Fabric checks ")
        self.addCleanup(Temporary.cleanup)
        self.Base = Path(Temporary.name)
        self.Policy = Load(Home.parent / "config/acceptance.yaml")
        self.Source = Home.parent / "source/pl2300"
        Folder = self.Base / "shaders"
        Folder.mkdir()

        for Name in ("ps_elementallookdev.hlsl", "ps_elementallookdev.pso"):
            (Folder / Name).write_bytes((self.Source / "shaders" / Name).read_bytes())

    def test_shader_inventory(self):
        Expected = "GBFR/data/shader/ps/model/foward/lookdev/ps_elementallookdev.pso"
        self.assertEqual(ShaderReference(self.Base, self.Policy), {Expected: self.Policy["fabricShader"]["psoSha256"]})
        (self.Base / "shaders/extra.pso").write_bytes(b"extra")
        with self.assertRaisesRegex(ValueError, "inventory"):
            ShaderReference(self.Base, self.Policy)

    def test_shader_source_lock(self):
        (self.Base / "shaders/ps_elementallookdev.hlsl").write_bytes(b"// changed\r\n")
        with self.assertRaisesRegex(ValueError, "source hash"):
            ShaderReference(self.Base, self.Policy)

    def test_shader_binary_lock(self):
        Object = self.Base / "shaders/ps_elementallookdev.pso"
        Object.write_bytes(Object.read_bytes()[:-1])
        with self.assertRaisesRegex(ValueError, "pixel shader hash"):
            ShaderReference(self.Base, self.Policy)

        self.Policy["fabricShader"]["psoSha256"] = Digest(Object)
        with self.assertRaisesRegex(ValueError, "DXBC length"):
            ShaderReference(self.Base, self.Policy)

    def test_fabric_material_locks(self):

        for Index, Theme in (("4", "black"), ("5", "white")):
            File = self.Source / f"materials/{Theme}/{Index}.mmat"
            self.assertEqual(MaterialHash(File, Index, Theme, {}, self.Policy), Digest(File))
            Copy = self.Base / (Index + ".mmat")
            Copy.write_bytes(File.read_bytes()[:-1])

            with self.assertRaisesRegex(ValueError, f"Changed {Theme} material"):
                MaterialHash(Copy, Index, Theme, {}, self.Policy)

if __name__ == "__main__":
    unittest.main(verbosity=2)

"""Keep runtime dependency manifests and release smoke checks in sync."""
from pathlib import Path
import runpy
import sys
import tomllib
import unittest
from unittest.mock import Mock, patch
from xml.etree import ElementTree

from packaging.requirements import Requirement


ROOT = Path(__file__).resolve().parents[1]


class PackagingConfiguration(unittest.TestCase):
    def test_runtime_requirements_match_package_metadata(self):
        metadata = tomllib.loads((ROOT / "pyproject.toml").read_text())
        requirements = [line.strip() for line in (ROOT / "requirements.txt").read_text().splitlines()
                        if line.strip() and not line.startswith("#")]
        self.assertEqual({str(Requirement(r)) for r in requirements},
                         {str(Requirement(r)) for r in metadata["project"]["dependencies"]})
        names = {Requirement(r).name.lower() for r in requirements}
        self.assertTrue({"abtem", "ase", "dask", "threadpoolctl"} <= names)
        self.assertNotIn("pyinstaller", names)
        self.assertNotIn("pywebview", names)

    def test_local_modules_and_smoke_test_are_present(self):
        metadata = tomllib.loads((ROOT / "pyproject.toml").read_text())
        modules = metadata["tool"]["setuptools"]["py-modules"]
        self.assertTrue({"CrysDiS_abtem", "CrysDiS_abtem_backend", "CrysDiS_scene"} <= set(modules))
        for name in modules:
            self.assertTrue((ROOT / f"{name}.py").is_file(), name)
        self.assertTrue((ROOT / "tests/smoke_abtem_bundle.py").is_file())
        workflow = (ROOT / ".github/workflows/build-macos.yml").read_text()
        self.assertIn("python tests/smoke_abtem_bundle.py", workflow)

    def test_macos_packager_collects_scientific_data_and_dynamic_imports(self):
        text = (ROOT / "package_macos.sh").read_text(encoding="utf-8").replace('"', "").replace(",", "")
        for option in ("--collect-all abtem", "--collect-data ase", "--collect-data dask",
                       "--copy-metadata abtem", "--copy-metadata ase", "--copy-metadata numpy",
                       "--hidden-import scipy._external.array_api_compat.numpy.fft"):
            with self.subTest(option=option):
                self.assertIn(option, text)

    def test_windows_packager_collects_scientific_data_and_dynamic_imports(self):
        recipe = ROOT / "packaging/windows.spec.in"
        self.assertIn(r"packaging\windows.spec.in", (ROOT / "package_windows.ps1").read_text(encoding="utf-8"))
        hooks = Mock()
        hooks.collect_all.side_effect = lambda name: ([("data", name)], [("binary", name)], [name])
        hooks.collect_data_files.side_effect = lambda name: [("data", name)]
        hooks.copy_metadata.side_effect = lambda name: [("metadata", name)]
        hooks.collect_delvewheel_libs_directory.side_effect = lambda name, datas, binaries: (datas, binaries)
        build = {name: Mock() for name in ("Analysis", "PYZ", "EXE", "COLLECT")}
        with patch.dict(sys.modules, {"PyInstaller.utils.hooks": hooks}), patch.object(Path, "cwd", return_value=ROOT):
            runpy.run_path(str(recipe), init_globals=build)
        kwargs = build["Analysis"].call_args.kwargs
        for name in ("abtem", "ase", "dask"):
            self.assertIn(("data", name), kwargs["datas"])
        self.assertIn(("binary", "abtem"), kwargs["binaries"])
        for name in ("abtem", "ase", "numpy", "scipy"):
            self.assertIn(("metadata", name), kwargs["datas"])
        self.assertIn("scipy._external.array_api_compat.numpy.fft", kwargs["hiddenimports"])

    def test_windows_gui_config_allows_downloaded_assemblies(self):
        config = ElementTree.parse(ROOT / "packaging/CrysDiS.exe.config")
        self.assertIsNotNone(config.find("./runtime/loadFromRemoteSources[@enabled='true']"))


if __name__ == "__main__":
    unittest.main()

"""Keep runtime dependency manifests and release smoke checks in sync."""
from pathlib import Path
import tomllib
import unittest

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

    def test_packagers_collect_scientific_data_and_dynamic_imports(self):
        for script in ("package_macos.sh", "package_windows.ps1"):
            text = (ROOT / script).read_text().replace('"', "").replace(",", "")
            for option in ("--collect-all abtem", "--collect-data ase", "--collect-data dask",
                           "--copy-metadata abtem", "--copy-metadata ase", "--copy-metadata numpy",
                           "--hidden-import scipy._external.array_api_compat.numpy.fft"):
                with self.subTest(script=script, option=option):
                    self.assertIn(option, text)


if __name__ == "__main__":
    unittest.main()

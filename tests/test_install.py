"""install / uninstall: fresh installs, upgrades from older releases, BSIPA fixes, the checks that
must fail before the instance is changed, and prefix creation."""
import shutil
import unittest

from fixture import ENGINES, PINS, PROTON_TAGS, Fixture


class InstallTests(Fixture):
    def test_fresh_reinstall_and_uninstall(self):
        self.run_installer("install")
        self.run_installer("install")
        for name in ("ucrtbs64.dll", "vcruntime140.dll", "msvcp140.dll"):
            self.assertEqual((self.instance / name).read_bytes(), (self.artifacts / name).read_bytes())
        added = (self.instance / ".bs-arm64/added").read_text().splitlines()
        self.assertEqual(added.count("ucrtbs64.dll"), 1)
        self.assert_prefix_unchanged()
        self.run_installer("uninstall")
        self.assert_uninstalled()

    def test_every_tested_proton_build_is_accepted(self):
        for tag in PROTON_TAGS:
            self.set_proton(tag)
            self.run_installer("install")
            self.assertEqual((self.prefix / "pfx/drive_c/bs-arm64/proton-version").read_text().strip(),
                             f"{tag}-arm64")

    def test_untested_proton_build_fails_before_changing_instance(self):
        self.write(self.proton / "version", b"0 GE-Proton11-7\n")
        self.assertIn("Proton is GE-Proton11-7", self.run_installer("install", success=False))
        self.assertFalse((self.instance / ".bs-arm64").exists())
        self.assert_prefix_unchanged()

    def test_other_unity_engine_fails_before_changing_instance(self):
        self.write(self.instance / "Beat Saber_Data/globalgamemanagers", b"\0" + b"2022.3.33f1\0 1.40.8_7400")
        self.assertIn("Unity 2022.3.33f1", self.run_installer("install", success=False))
        self.assertFalse((self.instance / ".bs-arm64").exists())
        self.assert_prefix_unchanged()

    def test_each_supported_engine_gets_its_own_player_and_openxr_plugin(self):
        # A game build for every engine a release may list (this fork lists 6000.0.40f1 only)
        builds = {"6000.0.40f1": "1.44.1_20239", "6000.3.19f1": "1.45.2_28848"}
        self.assertLessEqual(set(ENGINES), set(builds))
        for version, engine in ENGINES.items():
            with self.subTest(engine=version):
                self.set_game(version, builds[version])
                self.run_installer("install")
                player = self.cache / f"unity-{version}/Variations/win_arm64_player_nondevelopment_mono"
                openxr = self.cache / f'unity-openxr-{engine["OPENXR_VERSION"]}/UnityOpenXR.dll'
                self.assertEqual((self.instance / "Beat Saber.exe").read_bytes(),
                                 (player / "WindowsPlayer.exe").read_bytes())
                self.assertEqual((self.instance / "UnityPlayer.dll").read_bytes(),
                                 (player / "UnityPlayer.dll").read_bytes())
                self.assertEqual((self.instance / "Beat Saber_Data/Plugins/ARM64/UnityOpenXR.dll").read_bytes(),
                                 openxr.read_bytes())
                self.assertEqual((self.instance / ".bs-arm64/installed").read_text().strip(),
                                 builds[version].split("_")[0])
                self.run_installer("uninstall")
                self.assert_uninstalled()

    def test_other_unity_engine_error_names_the_supported_ones(self):
        self.set_game("2022.3.33f1", "1.40.8_7400")
        output = self.run_installer("install", success=False)
        for version in ENGINES:
            self.assertIn(version, output)

    def test_reinstall_after_an_installed_file_was_removed(self):
        self.run_installer("install")
        (self.instance / "vcruntime140.dll").unlink()
        self.run_installer("install")
        self.run_installer("uninstall")
        self.assert_uninstalled()

    def test_missing_runtime_fails_before_changing_instance(self):
        (self.artifacts / "ucrtbs64.dll").unlink()
        self.run_installer("install", success=False)
        self.assertEqual((self.instance / "Beat Saber.exe").read_bytes(), self.originals["Beat Saber.exe"])
        self.assertFalse((self.instance / ".bs-arm64").exists())

    def test_missing_prefix_is_created_with_proton(self):
        shutil.rmtree(self.prefix)
        self.assertIn("creating the Wine prefix", self.run_installer("install"))
        self.assertTrue((self.prefix / "pfx/drive_c/bs-arm64/proton-version").is_file())

    def test_failed_prefix_creation_fails_before_changing_instance(self):
        shutil.rmtree(self.prefix)
        env = dict(self.env(), BS_TEST_PROTON_FAILS="1")
        result = self.run_cli("install", "--no-mods", env=env, success=False)
        self.assertIn("could not create the Wine prefix", result.stderr)
        self.assertEqual((self.instance / "Beat Saber.exe").read_bytes(), self.originals["Beat Saber.exe"])
        self.assertFalse((self.instance / ".bs-arm64").exists())

    def test_not_a_beat_saber_folder(self):
        (self.instance / "Beat Saber_Data/globalgamemanagers").unlink()
        self.assertIn("not a Beat Saber folder", self.run_installer("install", success=False))

    def test_only_the_doorstop_of_bsipa_is_replaced(self):
        # Mods need a MonoMod.Core with a Windows ARM64 ABI (1.3.4 or newer), which BSIPA ships since
        # 4.3.8. An older, unknown or missing one gets a warning that names the version to install.
        core = "Libs/MonoMod.Core.dll"
        self.originals["winhttp.dll"] = b"original BSIPA Doorstop"
        self.write(self.artifacts / "winhttp.dll", b"ARM64 Doorstop")
        advice = f'install BSIPA {" or ".join(PINS["BSIPA_VERSIONS"].strip(chr(34)).split())}'
        for monomod, supported in ((b"MonoMod.Core 1.3.5+d798a2d11", True),    # BSIPA 4.3.8
                                   (b"MonoMod.Core 1.10.0+0123456789", True),
                                   (b"MonoMod.Core 1.3.3+aa4a84749", False),   # BSIPA 4.3.7
                                   (b"MonoMod.Core 1.2.0+0123456789", False),
                                   (b"a build without a version", False)):
            with self.subTest(monomod=monomod):
                self.originals[core] = monomod
                for name in ("winhttp.dll", core):
                    self.write(self.instance / name, self.originals[name])
                output = self.run_installer("install", mods=True)
                self.assertEqual(advice in output, not supported, output)
                self.assertEqual((self.instance / "winhttp.dll").read_bytes(), b"ARM64 Doorstop")
                self.assertEqual((self.instance / core).read_bytes(), monomod)
                self.assertFalse((self.instance / ".bs-arm64/backup" / core).exists())
                self.assertNotIn(advice, self.run_installer("install"))
                self.run_installer("uninstall")
                self.assert_uninstalled()
        with self.subTest("no MonoMod.Core"):
            del self.originals[core]
            (self.instance / core).unlink()
            output = self.run_installer("install", mods=True)
            self.assertIn(f"{core} is missing", output)
            self.assertIn(advice, output)
            self.assertFalse((self.instance / core).exists())


if __name__ == "__main__":
    unittest.main()

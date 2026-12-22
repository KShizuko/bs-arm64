"""The install record: backups that stay complete and current, and an uninstall that stays inside the
instance, whatever an interrupted run, a BSIPA or game update, or someone else's folder left there."""
import shutil
import unittest
from pathlib import Path
from unittest import mock

from fixture import Fixture

from bs_arm64.errors import Error
from bs_arm64.instance import Instance

X64, ARM64 = 0x8664, 0xAA64

MONOMOD_CORE = "Libs/MonoMod.Core.dll"
BSIPA_437_MONOMOD = b"MonoMod.Core 1.3.3+aa4a84749"
# What older bs-arm64 releases put in its place: upstream's 1.3.4, and a patched 1.3.3 in early ones
OLDER_RELEASES_MONOMOD = (b"MonoMod.Core 1.3.4+69fdc9deb", b"MonoMod.Core 1.3.3-alpha.dev+aa4a84749")


def pe(machine: int, content: bytes) -> bytes:
    """The start of a Windows program for a machine type, then content."""
    return b"MZ" + bytes(58) + (64).to_bytes(4, "little") + b"PE\0\0" + machine.to_bytes(2, "little") + content


class BackupTests(Fixture):
    def setUp(self):
        super().setUp()
        self.write(self.artifacts / "winhttp.dll", pe(ARM64, b"ARM64 Doorstop"))
        self.originals["winhttp.dll"] = pe(X64, b"Doorstop 1")
        self.originals["Beat Saber.exe"] = pe(X64, b"player 1")
        self.write_originals()

    def write_originals(self):
        for name, data in self.originals.items():
            self.write(self.instance / name, data)

    def update_bsipa(self):
        """What IPA.exe does: BSIPA's x64 files are back, here from a newer version."""
        self.originals["winhttp.dll"] = pe(X64, b"Doorstop 2")
        self.write(self.instance / "winhttp.dll", self.originals["winhttp.dll"])

    def test_uninstall_restores_the_updated_bsipa(self):
        self.run_installer("install", mods=True)
        self.update_bsipa()
        self.run_installer("install", mods=True)
        self.assertEqual((self.instance / "winhttp.dll").read_bytes(), pe(ARM64, b"ARM64 Doorstop"))
        self.run_installer("uninstall")
        self.assert_uninstalled()

    def test_uninstall_keeps_a_bsipa_updated_since_the_install(self):
        self.run_installer("install", mods=True)
        self.update_bsipa()
        self.run_installer("uninstall")
        self.assert_uninstalled()

    def test_no_mods_keeps_the_updated_bsipa(self):
        self.run_installer("install", mods=True)
        self.update_bsipa()
        self.run_installer("install")
        self.assertEqual((self.instance / "winhttp.dll").read_bytes(), self.originals["winhttp.dll"])
        self.run_installer("uninstall")
        self.assert_uninstalled()

    def install_with_older_release(self, monomod: bytes) -> None:
        """An instance with BSIPA 4.3.7 as releases up to 0.5.2.1 left it: they also replaced its
        MonoMod.Core, with a backup. This release's install can't produce that state any more."""
        self.write_originals()
        self.write(self.instance / MONOMOD_CORE, BSIPA_437_MONOMOD)
        self.run_installer("install", mods=True)
        older = self.root / "older release/MonoMod.Core.dll"
        self.write(older, monomod)
        Instance(self.instance).install_file(older, MONOMOD_CORE)

    def test_monomod_replaced_by_an_older_release_is_restored(self):
        for monomod in OLDER_RELEASES_MONOMOD:
            for reinstalls in ((), ("mods",), ("no mods",), ("no mods", "mods")):
                with self.subTest(monomod=monomod, reinstalls=reinstalls):
                    self.originals.pop(MONOMOD_CORE, None)
                    self.install_with_older_release(monomod)
                    expected = monomod
                    for step in reinstalls:
                        self.run_installer("install", mods=step == "mods")
                        # Kept with mods, because it works on ARM64; without mods BSIPA's own is back
                        expected = BSIPA_437_MONOMOD if step == "no mods" else expected
                        self.assertEqual((self.instance / MONOMOD_CORE).read_bytes(), expected)
                    self.originals[MONOMOD_CORE] = BSIPA_437_MONOMOD
                    self.run_installer("uninstall")
                    self.assert_uninstalled()

    def test_monomod_of_the_updated_bsipa_is_kept(self):
        # MonoMod.Core has no machine type. Updated from BSIPA 4.3.7 to 4.3.8, then each way back
        for before, after in (((), ()), ((), ("mods",)), ((), ("no mods",)),
                              (("no mods",), ()), (("no mods",), ("no mods",))):
            with self.subTest(before_update=before, after_update=after):
                self.install_with_older_release(OLDER_RELEASES_MONOMOD[0])
                for step in before:
                    self.run_installer("install", mods=step == "mods")
                self.originals[MONOMOD_CORE] = b"MonoMod.Core 1.3.5+d798a2d11"
                self.write(self.instance / MONOMOD_CORE, self.originals[MONOMOD_CORE])
                for step in after:
                    self.run_installer("install", mods=step == "mods")
                    self.assertEqual((self.instance / MONOMOD_CORE).read_bytes(), self.originals[MONOMOD_CORE])
                self.run_installer("uninstall")
                self.assert_uninstalled()

    def test_a_partial_backup_from_an_older_release_is_never_restored(self):
        core = MONOMOD_CORE
        self.originals[core] = BSIPA_437_MONOMOD
        self.write_originals()
        for name in ("Beat Saber.exe", "winhttp.dll", core):
            self.write(self.instance / ".bs-arm64/backup" / name, self.originals[name][:5])
        self.run_installer("install", mods=True)
        self.run_installer("uninstall")
        self.assert_uninstalled()

    def test_an_x64_crash_handler_from_unity_is_not_taken_for_the_original(self):
        handler = "UnityCrashHandler64.exe"
        self.originals[handler] = pe(X64, b"the game's")
        self.write_originals()
        instance = Instance(self.instance)
        unity = self.root / "unity" / handler
        self.write(unity, pe(X64, b"Unity's"))
        for _ in range(2):
            instance.install_file(unity, handler)
        instance.restore_all(())
        self.assertEqual((self.instance / handler).read_bytes(), self.originals[handler])

    def test_uninstall_restores_the_updated_game(self):
        self.run_installer("install")
        self.originals["Beat Saber.exe"] = pe(X64, b"player 2")
        self.write(self.instance / "Beat Saber.exe", self.originals["Beat Saber.exe"])
        self.run_installer("install")
        self.assertNotEqual((self.instance / "Beat Saber.exe").read_bytes(), self.originals["Beat Saber.exe"])
        self.run_installer("uninstall")
        self.assert_uninstalled()

    def test_an_original_that_replaced_an_added_file_is_restored(self):
        self.run_installer("install")
        self.originals["dxgi.dll"] = pe(X64, b"from the game or the user")
        self.write(self.instance / "dxgi.dll", self.originals["dxgi.dll"])
        self.run_installer("install")
        self.assertNotIn("dxgi.dll", (self.instance / ".bs-arm64/added").read_text().splitlines())
        self.run_installer("uninstall")
        self.assert_uninstalled()

    def test_interrupted_backup_leaves_the_original_and_no_backup(self):
        def fill_the_disk(src, dst):
            Path(dst).write_bytes(Path(src).read_bytes()[:10])
            raise OSError("No space left on device")

        instance = Instance(self.instance)
        with mock.patch("bs_arm64.instance.shutil.copy2", fill_the_disk), self.assertRaises(OSError):
            instance.install_file(self.artifacts / "dxgi.dll", "Beat Saber.exe")
        self.assertEqual((self.instance / "Beat Saber.exe").read_bytes(), self.originals["Beat Saber.exe"])
        self.assertFalse((instance.backup / "Beat Saber.exe").exists())

        self.run_installer("install")
        self.run_installer("uninstall")
        self.assert_uninstalled()


class ConfinementTests(Fixture):
    """An instance from someone else brings its own .bs-arm64 record."""

    def setUp(self):
        super().setUp()
        self.outside = self.root / "outside"
        self.precious = self.outside / "precious.txt"
        self.write(self.precious, b"user data")
        self.run_installer("install")
        self.state = self.instance / ".bs-arm64"

    def assert_outside_unchanged(self):
        self.assertEqual([p.name for p in self.outside.iterdir()], ["precious.txt"])
        self.assertEqual(self.precious.read_bytes(), b"user data")

    def test_added_paths_outside_the_instance_are_skipped(self):
        (self.instance / "link").symlink_to(self.outside)
        with (self.state / "added").open("a") as f:
            f.write(f"../outside/precious.txt\n{self.precious}\nlink/precious.txt\n")
        self.assertEqual(self.run_installer("uninstall").count("leads out of"), 3)
        self.assert_outside_unchanged()
        self.assert_uninstalled()

    def test_backups_are_not_written_outside_the_instance(self):
        (self.instance / "link").symlink_to(self.outside)
        self.write(self.state / "backup/link/precious.txt", b"changed")
        self.write(self.state / "backup/link/new.txt", b"new")
        self.assertEqual(self.run_installer("uninstall").count("leads out of"), 2)
        self.assert_outside_unchanged()
        self.assert_uninstalled()

    def test_a_record_linked_from_elsewhere_is_refused(self):
        shutil.move(self.state, self.root / "record")
        self.state.symlink_to(self.root / "record")
        self.assertIn("leads out of", self.run_installer("uninstall", success=False))
        self.assertIn("leads out of", self.run_installer("install", success=False))
        self.assertTrue((self.root / "record/installed").is_file())

    def test_install_does_not_follow_a_linked_folder(self):
        self.run_installer("uninstall")
        for folder in ("Beat Saber_Data/Plugins", "Libs"):
            with self.subTest(folder=folder):
                link = self.instance / folder
                shutil.rmtree(link, ignore_errors=True)
                link.symlink_to(self.outside)
                self.assertIn("leads out of", self.run_installer("install", success=False))
                self.assert_outside_unchanged()
                self.assert_uninstalled()   # nothing was changed before the check
                link.unlink()

    def test_target(self):
        instance = Instance(self.instance)
        self.assertEqual(instance._target("Libs/a.dll"), self.instance / "Libs/a.dll")
        for rel in ("..", ".", "../a", "Libs/../../a", "/etc/passwd", "a\0b"):
            with self.subTest(rel=rel), self.assertRaises(Error):
                instance._target(rel)


if __name__ == "__main__":
    unittest.main()

"""A Beat Saber folder (e.g. a BSManager instance): its versions, and the record of what we changed.

The record lives in <instance>/.bs-arm64/ (BSManager reads installed, mods and proton-version):
  backup/<path>    the original file for every file we replaced
  added            files we added (one relative path per line), removed on uninstall
  installed        Beat Saber version at install time; present = installed
  mods             1 = installed with the BSIPA fix, 0 = without mods
  proton-version   Proton build the instance was installed with
  release          bs-arm64 release that installed it (the tarball's VERSION; "dev" from a checkout)
  tmp              a file being written; left over only by an interrupted run
"""
import os
import re
import shutil
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from .errors import Code, Error
from .output import out

STATE_DIR = ".bs-arm64"
GAME_DATA = "Beat Saber_Data/globalgamemanagers"

# Unity's build string, e.g. "1.44.1_20239" (as BSManager reads it), and engine, e.g. "6000.0.40f1"
_GAME_VERSION = re.compile(rb"[0-9]+\.[0-9]+\.[0-9]+_[0-9]+")
_ENGINE_VERSION = re.compile(rb"[0-9]{4}\.[0-9]+\.[0-9]+f[0-9]+")

_PE_MACHINE_X64 = 0x8664

# MonoMod.Core's informational version, e.g. "1.3.5+d798a2d11", and those of the builds that older
# bs-arm64 releases put in place of BSIPA 4.3.7's: upstream's 1.3.4 (up to 0.5.2.1), and a patched
# 1.3.3 (early ones). This release replaces none, but must still put the backups of those back.
_MONOMOD_VERSION = re.compile(rb"[0-9]+\.[0-9]+\.[0-9]+(?:-[0-9A-Za-z.]+)?\+[0-9a-f]{9}")
_OUR_MONOMOD_VERSIONS = (b"1.3.4+", b"1.3.3-alpha.dev+")


def _is_x64(path: Path) -> bool:
    """Whether a file is an x64 Windows program or DLL, from its PE header."""
    try:
        with path.open("rb") as f:
            dos_header = f.read(64)
            if len(dos_header) < 64 or dos_header[:2] != b"MZ":
                return False
            f.seek(int.from_bytes(dos_header[60:64], "little"))
            pe_header = f.read(6)
    except OSError:
        return False
    return pe_header == b"PE\0\0" + _PE_MACHINE_X64.to_bytes(2, "little")


def _is_original(path: Path) -> bool:
    """Whether the file in one of our places certainly isn't ours, but the game's or BSIPA's.

    We install ARM64 files, so an x64 one is an original. MonoMod.Core is managed code for any machine;
    there the version tells, because BSIPA ships neither of the builds older releases put there. The crash
    handler is left out: whether the one in Unity's ARM64 package is ARM64 itself isn't checked."""
    if path.name == "UnityCrashHandler64.exe":
        return False
    if path.name != "MonoMod.Core.dll":
        return _is_x64(path)
    try:
        version = _MONOMOD_VERSION.search(path.read_bytes())
    except OSError:
        return False
    return bool(version) and not version.group().startswith(_OUR_MONOMOD_VERSIONS)


@dataclass(frozen=True)
class Instance:
    path: Path

    @property
    def state(self) -> Path:
        return self.path / STATE_DIR

    @property
    def backup(self) -> Path:
        return self.state / "backup"

    def is_beat_saber(self) -> bool:
        return (self.path / GAME_DATA).is_file()

    def _game_data(self) -> bytes:
        try:
            return (self.path / GAME_DATA).read_bytes()
        except OSError:
            return b""

    def game_version(self) -> str:
        """E.g. "1.44.1". BeatSaberVersion.txt only exists after the game or BSIPA ran once."""
        match = _GAME_VERSION.search(self._game_data())
        if match:
            return match.group().decode().split("_")[0]
        return self.read_file("BeatSaberVersion.txt").split("_")[0] or "unknown"

    def engine_version(self) -> str | None:
        """Unity engine the game was built with. The native runtime (player, mono, plugins) is
        engine-specific, not Beat Saber-version specific, so this is what install checks."""
        match = _ENGINE_VERSION.search(self._game_data())
        return match.group().decode() if match else None

    def has_bsipa(self) -> bool:
        """BSIPA's Doorstop (winhttp.dll) is the mod loader's entry point."""
        return (self.path / "winhttp.dll").is_file()

    def read_file(self, rel: str) -> str:
        try:
            return (self.path / rel).read_text().strip()
        except OSError:
            return ""

    # --- install record ---------------------------------------------------------------------

    def is_installed(self) -> bool:
        return (self.state / "installed").is_file()

    def read_state(self, name: str) -> str | None:
        try:
            return (self.state / name).read_text().strip()
        except OSError:
            return None

    def write_state(self, name: str, value: str) -> None:
        self._write_record(name, value + "\n")

    def _write_record(self, name: str, text: str) -> None:
        """Never leaves a partial file: uninstall relies on "added", launchers on the others."""
        tmp = self._temporary()
        with tmp.open("w") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, self.state / name)

    def mods_enabled(self) -> bool:
        """Installed with mod support; an install from before the "mods" record had it."""
        return self.read_state("mods") != "0"

    def added(self) -> list[str]:
        return [line for line in (self.read_state("added") or "").splitlines() if line]

    def _set_added(self, files: list[str]) -> None:
        self._write_record("added", "".join(f"{f}\n" for f in files))

    # --- changing files ----------------------------------------------------------------------

    def _target(self, rel: str) -> Path:
        """Where rel is in the instance. An instance can come from someone else (BSManager imports
        folders), with its own record and links: neither may lead us to files outside it."""
        path = self.path / rel
        parts = PurePosixPath(rel)
        inside = not parts.is_absolute() and ".." not in parts.parts and "\0" not in rel
        try:
            inside = inside and path.parent.resolve().is_relative_to(self.path.resolve())
        except (OSError, RuntimeError):  # links in a circle
            inside = False
        if not inside:
            raise Error(Code.NOT_AN_INSTANCE, f"{rel!r} leads out of {self.path}")
        return path

    def check_targets(self, *rels: str) -> None:
        """Fails if a file or its backup would end up outside the instance."""
        for rel in rels:
            self._target(rel)
            self._backup_of(rel)

    def _backup_of(self, rel: str) -> Path:
        return self._target(f"{STATE_DIR}/backup/{rel}")

    def _temporary(self) -> Path:
        """A new file to fill and then move into place. It's in the record's folder, so on the same
        file system, and what an interrupted run leaves is never taken for a backup."""
        tmp = self._target(f"{STATE_DIR}/tmp")
        tmp.parent.mkdir(parents=True, exist_ok=True)
        tmp.unlink(missing_ok=True)
        return tmp

    def _target_or_warn(self, rel: str) -> Path | None:
        """For uninstall, which must still restore everything else."""
        try:
            return self._target(rel)
        except Error as e:
            out.warn(f"skipped: {e.message}")
            return None

    def _copy(self, src: Path, dst: Path) -> None:
        """Copy so that dst is either untouched or complete, also after a crash or on a full disk: a
        partial backup would be trusted by the next install, which then overwrites the original."""
        tmp = self._temporary()
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, tmp)
        with tmp.open("rb") as f:
            os.fsync(f.fileno())
        os.replace(tmp, dst)

    def install_file(self, src: Path, rel: str) -> None:
        """Put src at rel, after backing up the original or recording the file as ours.

        If an original is back although there is a backup, BSIPA or the game was updated or repaired:
        back it up again, or uninstalling would bring back the older version. A file that isn't
        certainly an original is only taken for one if we never touched it."""
        dst, bak = self._target(rel), self._backup_of(rel)
        added = self.added()
        known = rel in added or bak.exists()
        if dst.exists():
            if _is_original(dst) or not known:
                self._copy(dst, bak)
                if rel in added:
                    self._set_added([file for file in added if file != rel])
        elif not known:
            self._set_added([*added, rel])
        self._copy(src, dst)

    def restore(self, rel: str) -> bool:
        """Copy the backup of rel back if ours is in its place. True if it did."""
        bak, dst = self._backup_of(rel), self._target(rel)
        if (bak.is_file() and dst.is_file() and not _is_original(dst)
                and bak.read_bytes() != dst.read_bytes()):
            self._copy(bak, dst)
            return True
        return False

    def restore_all(self, skip_missing: tuple[str, ...]) -> None:
        """Uninstall: copy every backup back, remove the files we added, drop the record.
        Files in skip_missing are only restored while they still exist (BSIPA's own files:
        uninstalling BSIPA removes them). An original that is back already (see install_file) stays."""
        self._backup_of("any")  # refuses a record that is itself a link out of the instance
        backups = [bak.relative_to(self.backup).as_posix() for bak in sorted(self.backup.rglob("*"))
                   if bak.is_file() and not bak.is_symlink()]
        for rel in backups:
            dst = self._target_or_warn(rel)
            if dst and not _is_original(dst) and (dst.exists() or rel not in skip_missing):
                self._copy(self.backup / rel, dst)
        for rel in self.added():
            dst = self._target_or_warn(rel)
            if dst and rel not in backups and dst.is_file() and not _is_original(dst):
                dst.unlink()
        try:
            (self.path / "Beat Saber_Data/Plugins/ARM64").rmdir()
        except OSError:
            pass
        # First: if removing the rest is cut off, the instance must not count as installed
        (self.state / "installed").unlink(missing_ok=True)
        shutil.rmtree(self.state)

"""install / uninstall: swap the x64 game files for ARM64 ones (with a backup), set up the prefix."""
import re
import sys

from . import pins as release
from .config import Setup
from .errors import Code, Error
from .fetch import fetch
from .instance import Instance
from .output import out
from .pins import Engine, Pins

PLUGINS = "Beat Saber_Data/Plugins/ARM64"   # where the ARM64 player looks for native plugins

# Built by build.sh; every release has them.
ARTIFACTS = ("lsteamclient_a64.dll", "wineopenxr_a64.dll", "steam_api64.dll", "openxr_loader.dll",
             "dxgi.dll", "d3d11.dll", "MonoPosixHelper.dll", "LIV_Bridge.dll",
             "ucrtbs64.dll", "vcruntime140.dll", "msvcp140.dll")

# BSIPA's files we replace; uninstalling BSIPA removes them, so only restore them while present.
# Releases up to 0.5.2.1 also replaced BSIPA 4.3.7's MonoMod.Core; their backup is still put back.
MONOMOD_CORE = "Libs/MonoMod.Core.dll"
BSIPA_FILES = ("winhttp.dll", MONOMOD_CORE)

# The first MonoMod.Core with a Windows ARM64 ABI. With an older one Harmony can't patch anything.
MONOMOD_CORE_ARM64 = (1, 3, 4)


def install(instance: Instance, setup: Setup, mods: bool) -> None:
    pins, proton, prefix = setup.pins, setup.proton, setup.prefix
    # Everything that can fail is checked before the instance is changed.
    engine = supported_engine(instance, pins)
    # lsteamclient_a64/wineopenxr_a64 talk to this Proton's unix libraries: only tested builds.
    if not proton.is_tested(pins.proton_tags):
        raise Error(Code.PROTON_UNTESTED,
                    f"Proton is {proton.build}, but this release was tested with {' '.join(pins.proton_tags)} "
                    "only; wait for a release that supports it")
    for name in ARTIFACTS:
        if not (setup.artifacts / name).is_file():
            raise Error(Code.ARTIFACT_MISSING,
                        f"{setup.artifacts / name} missing; run build.sh first (or pass --artifacts)")
    proton.require_arm64()
    mono = "MonoBleedingEdge/EmbedRuntime"
    instance.check_targets("Beat Saber.exe", f"{mono}/mono-2.0-bdwgc.dll",
                           f"{PLUGINS}/steam_api64.dll", *BSIPA_FILES)
    if not prefix.exists():
        out.log(f"creating the Wine prefix in {prefix.compatdata}")
        proton.create_prefix(prefix.compatdata, setup.steam_root)
    prefix.wait_idle()
    fetched = fetch(setup.cache, engine, setup.unity_src, setup.openxr_src)

    out.log(f"installing into {instance.path}")
    a = setup.artifacts
    # Unity engine (ARM64 player of the same Unity version the game was built with)
    instance.install_file(fetched.player / "WindowsPlayer.exe", "Beat Saber.exe")
    instance.install_file(fetched.player / "UnityPlayer.dll", "UnityPlayer.dll")
    instance.install_file(fetched.player / "UnityCrashHandler64.exe", "UnityCrashHandler64.exe")
    instance.install_file(fetched.player / mono / "mono-2.0-bdwgc.dll", f"{mono}/mono-2.0-bdwgc.dll")
    instance.install_file(a / "MonoPosixHelper.dll", f"{mono}/MonoPosixHelper.dll")
    # Graphics (app dir wins over the ARM64EC DXVK Proton puts in system32)
    instance.install_file(a / "dxgi.dll", "dxgi.dll")
    instance.install_file(a / "d3d11.dll", "d3d11.dll")
    # Private Wine CRT: the wrappers import ucrtbs64 instead of the shared ucrtbase.
    # No runtime registry overrides or Proton/prefix DLL replacement are needed.
    for name in ("ucrtbs64.dll", "vcruntime140.dll", "msvcp140.dll"):
        instance.install_file(a / name, name)
    # Native plugins, looked up by the ARM64 player in Plugins/ARM64
    instance.install_file(a / "steam_api64.dll", f"{PLUGINS}/steam_api64.dll")
    # The game's LIV SDK has an x64-only bridge; without this stub it throws every frame
    instance.install_file(a / "LIV_Bridge.dll", f"{PLUGINS}/LIV_Bridge.dll")
    instance.install_file(fetched.openxr, f"{PLUGINS}/UnityOpenXR.dll")
    instance.install_file(a / "openxr_loader.dll", f"{PLUGINS}/openxr_loader.dll")
    # UnityOpenXR (UWP build) loads the loader by bare name: must be next to the exe
    instance.install_file(a / "openxr_loader.dll", "openxr_loader.dll")

    if mods:
        _install_bsipa_fix(instance, setup)
    else:
        _restore_bsipa_files(instance)
    instance.write_state("mods", "1" if mods else "0")
    prefix.setup_runtime(proton, setup.artifacts)
    instance.write_state("proton-version", proton.build)
    # Which release did this, for launchers and bug reports: also known when the installer was
    # run by hand (e.g. over SSH) and not by the launcher that shows it.
    instance.write_state("release", release.version())
    instance.write_state("installed", instance.game_version())
    out.log("done")
    if sys.stdout.isatty():  # run by hand, not from a launcher such as BSManager
        out.log(f"start with: bs-arm64.sh launch '{instance.path}'")


def supported_engine(instance: Instance, pins: Pins) -> Engine:
    """The instance's Unity engine, which decides the player and OpenXR plugin to use."""
    version = instance.engine_version()
    engine = pins.engine(version)
    if not engine:
        raise Error(Code.UNSUPPORTED_ENGINE,
                    f"instance is Unity {version or 'unknown'} (Beat Saber {instance.game_version()}); "
                    f"this release supports Unity {pins.engine_versions()}")
    return engine


def uninstall(instance: Instance, setup: Setup) -> None:
    if not instance.is_installed():
        raise Error(Code.NOT_INSTALLED, f"{instance.path} has no bs-arm64 install")
    setup.prefix.wait_idle()
    out.log(f"restoring x64 files in {instance.path}")
    instance.restore_all(skip_missing=BSIPA_FILES)
    out.log(f"done (the prefix runtime in {setup.prefix.runtime} is left in place)")


def _install_bsipa_fix(instance: Instance, setup: Setup) -> None:
    """BSIPA's (mod loader) Doorstop, winhttp.dll: its x64 build can't load into the ARM64 player.
    Applied only when BSIPA is installed. Run install again after (re)installing BSIPA, since
    IPA.exe copies its x64 file back."""
    if not instance.has_bsipa():
        return
    a = setup.artifacts
    if not (a / "winhttp.dll").is_file():
        raise Error(Code.ARTIFACT_MISSING, f"BSIPA is installed but {a / 'winhttp.dll'} is missing; run build.sh")
    out.log("BSIPA found: installing the ARM64 Doorstop (winhttp.dll)")
    instance.install_file(a / "winhttp.dll", "winhttp.dll")

    # Only a warning: the game itself runs, and mods that don't use Harmony may too. Uninstalling BSIPA
    # first is part of the advice because installing over it can leave this file: mod managers may skip
    # a version that is already there (whose file a release up to 0.5.2.1 can have put back) or not run
    # IPA.exe on an update.
    core = instance.path / MONOMOD_CORE
    version = _monomod_core_version(core.read_bytes()) if core.is_file() else None
    if not version or version < MONOMOD_CORE_ARM64:
        found = ".".join(map(str, version)) if version else "an unknown version" if core.is_file() else "missing"
        out.warn(f"{MONOMOD_CORE} is {found}, but most mods need {'.'.join(map(str, MONOMOD_CORE_ARM64))} or "
                 "newer on ARM64. Uninstall BSIPA in your mod manager, install BSIPA "
                 f"{' or '.join(setup.pins.bsipa_versions)}, then run install again")


def _monomod_core_version(dll: bytes) -> tuple[int, ...] | None:
    """MonoMod.Core's informational version (e.g. b"1.3.5+d798a2d11"); None if not found."""
    match = re.search(rb"(\d+)\.(\d+)\.(\d+)(?:-[0-9A-Za-z.]+)?\+[0-9a-f]{9}", dll)
    return tuple(map(int, match.groups())) if match else None


def _restore_bsipa_files(instance: Instance) -> None:
    """--no-mods after an install with mods: put BSIPA's own files back."""
    for rel in BSIPA_FILES:
        if instance.restore(rel):
            out.log(f"no mods: restoring BSIPA's {rel}")

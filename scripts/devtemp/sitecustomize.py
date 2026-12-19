"""Interpreter-startup shim for restricted/sandboxed environments.

Problem
-------
``tempfile.mkdtemp()``, ``os.makedirs(..., mode=0o700)`` and ``pathlib``'s
``Path.mkdir(mode=0o700)`` all create directories with no group/other access.
Some file sandboxes (including the one used while this project was authored)
refuse *any* write into a directory created that way, which breaks
``ensurepip``, ``pip``, ``pytest``'s ``tmp_path`` fixture -- anything that needs
a scratch directory.

What this does
--------------
On startup it probes whether a ``0o700`` directory is writable. If it is, the
shim does nothing at all. If it is not, it forces every directory creation to
use the default permissive mode. Nothing else changes: names, uniqueness,
existence checks and cleanup all behave normally.

It is installed purely via ``PYTHONPATH`` (see ``scripts/setup.ps1`` and
``scripts/run.ps1``), so it never becomes part of the application itself.
"""

from __future__ import annotations

import os
import sys
import tempfile

_PROBE_ROOT = os.path.join(tempfile.gettempdir(), ".mutsumi-mode-probe")


def _needs_patch() -> bool:
    """True when 0o700 directories are not writable here.

    The probe creates a directory with mode 0o700. If that directory turns out
    to be unwritable, it is *also* undeletable -- so the probe would litter one
    directory per interpreter start. Guard against that: if the probe
    directory is still sitting there from a previous run, we already know the
    answer and skip the probe entirely.
    """
    if os.path.isdir(_PROBE_ROOT):
        return True

    strict = os.path.join(_PROBE_ROOT, "strict")
    try:
        os.makedirs(_PROBE_ROOT, exist_ok=True)
        if not os.path.isdir(strict):
            os.mkdir(strict, 0o700)
        with open(os.path.join(strict, "probe"), "w", encoding="utf-8") as fh:
            fh.write("ok")
    except OSError:
        return True

    # Probe succeeded -- clean up after ourselves.
    try:
        os.remove(os.path.join(strict, "probe"))
        os.rmdir(strict)
        os.rmdir(_PROBE_ROOT)
    except OSError:
        pass
    return False


def _patch() -> None:
    real_mkdir = os.mkdir

    def permissive_mkdir(path: str, mode: int = 0o777, *args: object, **kwargs: object) -> None:
        # 0o700 / 0o600 etc. would produce a directory this sandbox refuses to
        # write into. Everything else is passed through untouched.
        if not mode & 0o077:
            mode = 0o777
        real_mkdir(path, mode, *args, **kwargs)  # type: ignore[arg-type]

    os.mkdir = permissive_mkdir  # type: ignore[assignment]
    # os.makedirs resolves `mkdir` from the module globals at call time, so the
    # patch above already covers it. Path.mkdir likewise delegates to os.mkdir.


if _needs_patch():
    _patch()
    # Stay silent by default: anything printed at interpreter startup pollutes
    # every child process's stdout and confuses shells that treat stderr as
    # a failure.
    if os.environ.get("MUTSUMI_SHIM_VERBOSE"):
        print("[sandbox shim] os.mkdir patched (0o700 dirs are not writable here)", file=sys.stderr)

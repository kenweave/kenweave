"""The guarded load of the paid folder ``ee/``.

The core never imports from ``ee/`` as a package (part 3 of the open-source release
plan). The package inside the folder is ``kenweave_ee``, not ``ee``: the name ``ee``
collides with the Google Earth Engine package, which other code imports as ``ee``.
This loader is the one seam: it loads ``kenweave_ee`` with a guarded dynamic import, so
the store works also when the folder is absent (the public release of kenweave holds
no ``ee/`` folder), and it asks it to register its pages and commands through the
hook. The import happens once per process; the registration happens on every build,
because the gate of the paid features reads the license of the moment.
"""

from __future__ import annotations

import importlib

_module = None
_tried = False


def _get_module():
    global _module, _tried
    if not _tried:
        _tried = True
        try:
            _module = importlib.import_module("kenweave_ee")
        except ImportError:
            _module = None
    return _module


def register() -> None:
    """Load ``ee`` when it is present, and let it register through the hook.

    The hook is cleared by the caller before the call, so a register sees only what
    this build registered.
    """
    module = _get_module()
    if module is not None:
        module.register()

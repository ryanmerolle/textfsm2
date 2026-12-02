"""Process-wide import alias from ``textfsm`` to ``textfsm2``."""

from __future__ import annotations

import importlib
import importlib.abc
import importlib.machinery
import importlib.util
import sys
import threading
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Sequence
    from types import ModuleType

_SRC_PREFIX = "textfsm"
_DST_PREFIX = "textfsm2"


def _target_for(fullname: str) -> str | None:
    """Return the ``textfsm2`` module name corresponding to ``fullname``, if any."""
    if fullname == _SRC_PREFIX:
        return _DST_PREFIX
    if fullname.startswith(f"{_SRC_PREFIX}."):
        return f"{_DST_PREFIX}{fullname[len(_SRC_PREFIX) :]}"
    return None


class _AliasLoader(importlib.abc.Loader):
    """Import loader that resolves ``textfsm.*`` imports to ``textfsm2.*``."""

    def __init__(self, target_name: str) -> None:
        """Initialise the loader for a target ``textfsm2`` module name."""
        self._target_name = target_name
        self._original_spec: importlib.machinery.ModuleSpec | None = None

    def create_module(
        self,
        spec: importlib.machinery.ModuleSpec,
    ) -> ModuleType:
        """Import and return the target ``textfsm2`` module."""
        module = importlib.import_module(self._target_name)
        self._original_spec = getattr(module, "__spec__", None)
        return module

    def exec_module(self, module: ModuleType) -> None:
        """Restore the target module's original ``__spec__`` after aliasing."""
        if self._original_spec is not None:
            module.__spec__ = self._original_spec


class _AliasFinder(importlib.abc.MetaPathFinder):
    """Meta-path finder that redirects ``textfsm`` imports to ``textfsm2``."""

    def find_spec(
        self,
        fullname: str,
        path: Sequence[str] | None,
        target: ModuleType | None = None,
    ) -> importlib.machinery.ModuleSpec | None:
        """Return a module spec aliasing ``textfsm.*`` to ``textfsm2.*``."""
        target_name = _target_for(fullname)
        if target_name is None:
            return None
        try:
            target_spec = importlib.util.find_spec(target_name)
        except (ImportError, ValueError):
            return None
        if target_spec is None:
            return None
        is_pkg = target_spec.submodule_search_locations is not None
        spec = importlib.machinery.ModuleSpec(
            fullname,
            _AliasLoader(target_name),
            is_package=is_pkg,
        )
        if is_pkg and target_spec.submodule_search_locations is not None:
            spec.submodule_search_locations = list(
                target_spec.submodule_search_locations,
            )
        return spec


_FINDER = _AliasFinder()
_LOCK = threading.Lock()


def alias_textfsm() -> None:
    """Alias ``textfsm`` (and its submodules) to ``textfsm2`` process-wide.

    Intended for application entrypoints when third-party libraries (such as
    ``ntc-templates`` or ``netmiko``) still ``import textfsm``. Call this once
    at startup before ``textfsm`` is imported; raises ``RuntimeError`` if a
    different ``textfsm`` module is already present in ``sys.modules``.
    """
    with _LOCK:
        for name, mod in list(sys.modules.items()):
            target_name = _target_for(name)
            if target_name is not None:
                existing = sys.modules.get(target_name)
                if existing is None or mod is not existing:
                    msg = (
                        "textfsm is already imported; call textfsm2.alias_textfsm() "
                        "at application startup before importing textfsm or libraries "
                        "that depend on it."
                    )
                    raise RuntimeError(msg)

        if _FINDER not in sys.meta_path:
            sys.meta_path.insert(0, _FINDER)

        for name, mod in list(sys.modules.items()):
            if name == _DST_PREFIX or name.startswith(f"{_DST_PREFIX}."):
                alias_name = f"{_SRC_PREFIX}{name[len(_DST_PREFIX) :]}"
                sys.modules[alias_name] = mod

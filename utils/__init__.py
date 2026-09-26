"""Copyright (C) 2021-2025 Katelynn Cadwallader.

This file is part of Kuma Kuma.

Kuma Kuma is free software; you can redistribute it and/or modify
it under the terms of the GNU General Public License as published by
the Free Software Foundation; either version 3, or (at your option)
any later version.

Kuma Kuma is distributed in the hope that it will be useful, but WITHOUT
ANY WARRANTY; without even the implied warranty of MERCHANTABILITY
or FITNESS FOR A PARTICULAR PURPOSE.  See the GNU General Public
License for more details.

You should have received a copy of the GNU General Public License
along with Kuma Kuma; see the file COPYING.  If not, write to the Free
Software Foundation, 51 Franklin Street - Fifth Floor, Boston, MA
02110-1301, USA.
"""

from __future__ import annotations

import importlib
import sys
import types
from types import ModuleType
from typing import TYPE_CHECKING, Optional

from .animation import *
from .codeblocks import *
from .cog import *
from .context import *
from .embeds import *
from .error import *
from .help import *
from .history import *
from .ui import *

if TYPE_CHECKING:
    from ._types import *


def reload_module_dependencies(
    module_path: str,
    /,
    *,
    package_root: str = "utils",
    seen: Optional[set[str]] = None,
) -> set[str]:
    """Reload every project-owned module that `module_path` imports, leaf-first.

    Python caches imports in `sys.modules`. When discord.py reloads an extension it only re-executes
    that single file, and the modules it imports (e.g. `utils.embeds`) come back from the cache
    unchanged. This walks the dependency graph of `module_path` and reloads each dependency under
    `package_root` in bottom-up order, then the package `__init__` so `from utils import X` sees the
    new names.

    .. note::
        `module_path` itself is only reloaded when it lives under `package_root`. An extension is left
        to `bot.reload_extension()`, which re-executes it anyway; reloading it here ran its imports
        before the package `__init__` had the new names, so a newly exported name failed to import.

    Parameters
    ----------
    module_path : :class:`str`
        The module whose dependencies to reload, dot-qualified (e.g. `"extensions.sonarr_radarr"`).
    package_root : :class:`str`, optional
        Only modules whose name starts with this prefix are reloaded. This keeps us from reloading
        stdlib / discord.py / third-party modules, which is both pointless and dangerous, by default `"utils"`.
    seen : :class:`Optional[set[str]]`, optional
        Modules already visited by a prior call. Pass the same set across a batch of reloads (e.g. a
        `reload` with no args) so shared dependencies like `utils.ui` are reloaded exactly once.
        Otherwise each call creates a new generation of classes and `isinstance` silently fails
        between extensions that got different generations. Mutated in place, by default `None`.

    Returns
    -------
    :class:`set[str]`
        The names of every module that was reloaded.

    Raises
    ------
    ModuleNotFoundError
        You passed an invalid module path.

    """
    root: ModuleType = importlib.import_module(name=module_path)

    # Post-order DFS: append a module to `ordered` only *after* visiting all of
    # its dependencies, so the list ends up leaf-first (deps before dependents).
    ordered: list[ModuleType] = []
    if seen is None:
        seen = set()

    def visit(module: ModuleType) -> None:
        # Guard against re-visiting and circular imports (A imports B, B imports
        # A) - mark `seen` *before* recursing.
        if module.__name__ in seen:
            return

        seen.add(module.__name__)

        # Inspect this module's namespace for references to other modules we own.
        for value in vars(module).values():
            dependency: Optional[ModuleType] = None

            if isinstance(value, types.ModuleType):
                # A direct `import utils.embeds` style reference.
                dependency = value
            elif hasattr(value, "__module__"):
                # A `from utils.embeds import KumaEmbed` style reference: the
                # class/function isn't a module, but its `__module__` tells us
                # which module to reload.
                dependency = sys.modules.get(getattr(value, "__module__", None) or "")

            if dependency is not None and dependency.__name__.startswith(package_root):
                visit(dependency)

        ordered.append(module)

    visit(root)

    # Only our package's submodules get reloaded here, in dependency order. The package `__init__`
    # comes after them, and anything outside the package (the extension) is left to discord.py.
    reloaded: set[str] = set()
    for module in ordered:
        if module.__name__.startswith(f"{package_root}.") is False:
            continue

        importlib.reload(module=module)
        reloaded.add(module.__name__)

    # The package `__init__` still holds the *old* names from its `from .submod import *` lines, so
    # it has to be re-run before anything does `from utils import X`, or a new name isn't there yet.
    package_init: Optional[ModuleType] = sys.modules.get(package_root)
    if package_init is not None and len(reloaded) > 0:
        importlib.reload(module=package_init)
        reloaded.add(package_init.__name__)

    return reloaded

import importlib
import pkgutil

from .base import Reader, Source  # noqa: F401


def all_readers(home: str):
    """One instance of every reader found in this package."""
    out = []
    for m in pkgutil.iter_modules(__path__):
        if m.name == "base":
            continue
        mod = importlib.import_module(__name__ + "." + m.name)
        for cls in getattr(mod, "READERS", [getattr(mod, "READER", None)]):
            if cls:
                out.append(cls(home))
    return out

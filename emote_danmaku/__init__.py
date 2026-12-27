"""Public entry points for the ``emote-danmaku`` command.

Heavy dependencies (Pillow via :mod:`ass` / :mod:`vectorize`) are loaded
lazily so lightweight submodules such as ``emote_danmaku.upload`` can be
imported in environments without Pillow.
"""

from importlib import metadata as _metadata

try:
    __version__ = _metadata.version("emote-danmaku")
except _metadata.PackageNotFoundError:  # running from a source checkout
    __version__ = "1.1.0"

_LAZY = {
    "AssDocument": (".ass", "AssDocument"),
    "Event": (".ass", "Event"),
    "RenderOptions": (".ass", "RenderOptions"),
    "Style": (".ass", "Style"),
    "TextMetrics": (".ass", "TextMetrics"),
    "TransformStats": (".ass", "TransformStats"),
    "read_ass": (".ass", "read_ass"),
    "transform": (".ass", "transform"),
    "write_ass": (".ass", "write_ass"),
    "EmoteLibrary": (".library", "EmoteLibrary"),
    "LibraryError": (".library", "LibraryError"),
    "TraceError": (".vectorize", "TraceError"),
    "VectorEmote": (".vectorize", "VectorEmote"),
    "trace_image": (".vectorize", "trace_image"),
}

__all__ = [
    "AssDocument",
    "EmoteLibrary",
    "Event",
    "LibraryError",
    "RenderOptions",
    "Style",
    "TextMetrics",
    "TraceError",
    "TransformStats",
    "VectorEmote",
    "read_ass",
    "trace_image",
    "transform",
    "write_ass",
]


def __getattr__(name: str):
    target = _LAZY.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    import importlib

    module_name, attr = target
    module = importlib.import_module(module_name, __name__)
    value = getattr(module, attr)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))

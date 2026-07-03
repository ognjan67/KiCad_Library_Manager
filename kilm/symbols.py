"""Reading symbols from .kicad_sym libraries."""

from dataclasses import dataclass
from pathlib import Path

from .sexpr import children, parse


@dataclass
class SymbolInfo:
    lib_file: Path
    name: str
    footprint: str = ""
    datasheet: str = ""
    description: str = ""


def read_symbols(path):
    """Return a list of SymbolInfo from a single .kicad_sym file."""
    text = path.read_text(encoding="utf-8", errors="replace")
    tree = parse(text)
    out = []
    if not tree or tree[0] != "kicad_symbol_lib":
        return out
    for node in children(tree, "symbol"):
        name = node[1] if len(node) > 1 and isinstance(node[1], str) else "?"
        props = {}
        for p in children(node, "property"):
            if len(p) >= 3 and isinstance(p[1], str) and isinstance(p[2], str):
                props[p[1]] = p[2]
        out.append(SymbolInfo(
            lib_file=path,
            name=name,
            footprint=props.get("Footprint", ""),
            datasheet=props.get("Datasheet", ""),
            description=props.get("Description", ""),
        ))
    return out

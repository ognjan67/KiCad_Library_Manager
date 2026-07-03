"""Minimal S-expression parser for KiCad files (.kicad_sym, .kicad_mod...).

parse(text) returns nested lists; atoms and strings are str.
E.g. '(symbol "X" (property "Footprint" "lib:fp"))'
  -> ['symbol', 'X', ['property', 'Footprint', 'lib:fp']]
"""


def parse(text):
    root = []
    stack = [root]
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if c.isspace():
            i += 1
        elif c == "(":
            new = []
            stack[-1].append(new)
            stack.append(new)
            i += 1
        elif c == ")":
            if len(stack) > 1:
                stack.pop()
            i += 1
        elif c == '"':
            buf = []
            j = i + 1
            while j < n:
                ch = text[j]
                if ch == "\\" and j + 1 < n:
                    buf.append(text[j + 1])
                    j += 2
                elif ch == '"':
                    break
                else:
                    buf.append(ch)
                    j += 1
            stack[-1].append("".join(buf))
            i = j + 1
        else:
            j = i
            while j < n and not text[j].isspace() and text[j] not in '()"':
                j += 1
            stack[-1].append(text[i:j])
            i = j
    return root[0] if root else []


def children(node, tag):
    """All sub-lists with the given tag."""
    return [x for x in node if isinstance(x, list) and x and x[0] == tag]


def match_paren(text, start):
    """Index just past the ')' matching the '(' at position start."""
    depth = 0
    i, n = start, len(text)
    while i < n:
        c = text[i]
        if c == '"':
            i += 1
            while i < n and text[i] != '"':
                if text[i] == "\\":
                    i += 1
                i += 1
        elif c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
            if depth == 0:
                return i + 1
        i += 1
    return n


def find_blocks(text, tag):
    """Blocks '(tag "Name" ...)' directly under the file root.

    Returns a list of (name, start, end) where text[start:end] is the block.
    """
    out = []
    depth = 0
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if c == '"':
            i += 1
            while i < n and text[i] != '"':
                if text[i] == "\\":
                    i += 1
                i += 1
            i += 1
        elif c == "(":
            if depth == 1:
                j = i + 1
                while j < n and text[j].isspace():
                    j += 1
                k = j
                while k < n and not text[k].isspace() and text[k] not in '()"':
                    k += 1
                if text[j:k] == tag:
                    m = k
                    while m < n and text[m].isspace():
                        m += 1
                    name = None
                    if m < n and text[m] == '"':
                        e = m + 1
                        buf = []
                        while e < n and text[e] != '"':
                            if text[e] == "\\":
                                e += 1
                            buf.append(text[e])
                            e += 1
                        name = "".join(buf)
                    end = match_paren(text, i)
                    out.append((name, i, end))
                    i = end
                    continue
            depth += 1
            i += 1
        elif c == ")":
            depth -= 1
            i += 1
        else:
            i += 1
    return out

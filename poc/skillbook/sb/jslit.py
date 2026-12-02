"""Read constant literals (objects, arrays, strings, string concatenation) out of a template's JavaScript.

The templates keep worker-facing wording (criteria, questions, trait descriptions) in JS constants.
Parsing them keeps that wording verbatim instead of copying it by hand.
"""
import re


class _Parser:
    def __init__(self, src, pos):
        self.s, self.i = src, pos

    def ws(self):
        while self.i < len(self.s):
            c = self.s[self.i]
            if c in " \t\r\n":
                self.i += 1
            elif self.s.startswith("//", self.i):
                self.i = self.s.find("\n", self.i) if "\n" in self.s[self.i:] else len(self.s)
            elif self.s.startswith("/*", self.i):
                self.i = self.s.index("*/", self.i) + 2
            else:
                break

    def value(self):
        self.ws()
        v = self.atom()
        self.ws()
        while self.i < len(self.s) and self.s[self.i] == "+":   # 'a' + 'b'
            self.i += 1
            self.ws()
            v = v + self.atom()
            self.ws()
        return v

    def atom(self):
        c = self.s[self.i]
        if c in "'\"":
            return self.string()
        if c == "{":
            return self.obj()
        if c == "[":
            return self.arr()
        m = re.compile(r"-?\d+(\.\d+)?|true|false|null").match(self.s, self.i)
        if not m:
            raise ValueError(f"unsupported literal at {self.s[self.i:self.i + 40]!r}")
        self.i = m.end()
        t = m.group(0)
        if t in ("true", "false", "null"):
            return {"true": True, "false": False, "null": None}[t]
        return float(t) if "." in t else int(t)

    def string(self):
        q = self.s[self.i]
        self.i += 1
        out = []
        while self.s[self.i] != q:
            c = self.s[self.i]
            if c == "\\":
                nxt = self.s[self.i + 1]
                out.append({"n": "\n", "t": "\t"}.get(nxt, nxt))
                self.i += 2
            else:
                out.append(c)
                self.i += 1
        self.i += 1
        return "".join(out)

    def key(self):
        self.ws()
        if self.s[self.i] in "'\"":
            return self.string()
        m = re.compile(r"[A-Za-z_$][\w$]*").match(self.s, self.i)
        self.i = m.end()
        return m.group(0)

    def obj(self):
        self.i += 1
        out = {}
        while True:
            self.ws()
            if self.s[self.i] == "}":
                self.i += 1
                return out
            k = self.key()
            self.ws()
            assert self.s[self.i] == ":", self.s[self.i:self.i + 30]
            self.i += 1
            out[k] = self.value()
            self.ws()
            if self.s[self.i] == ",":
                self.i += 1

    def arr(self):
        self.i += 1
        out = []
        while True:
            self.ws()
            if self.s[self.i] == "]":
                self.i += 1
                return out
            out.append(self.value())
            self.ws()
            if self.s[self.i] == ",":
                self.i += 1


def js_const(js, name):
    """Value of `var NAME = <literal>;` (first declaration)."""
    m = re.search(r"\bvar\s+%s\s*=\s*" % re.escape(name), js)
    if not m:
        raise KeyError(name)
    return _Parser(js, m.end()).value()

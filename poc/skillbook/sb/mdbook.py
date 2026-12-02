"""The reference final markdown skillbooks (skillbook_md_pkg/, received 11-17) as rule lists for render.prompt.

Each file is the "# Annotation guide" body: the fixed guide head, a blank line, then one "- " bullet per rule.
Rules are numbered M1.. in file order so the case study can name them.
"""
from functools import lru_cache

from .common import dataset_of, DS_B, ROOT, T
from .render import GUIDE_HEAD

MD_DIR = ROOT / "skillbook_md_pkg" / "skillbook_md"


def path(task):
    return MD_DIR / f"{dataset_of(task)}_{task}.md"


@lru_cache(maxsize=None)
def rules(task):
    """-> [(rid, text)] in file order. Raises if the file is not exactly head + bullets."""
    text = path(task).read_text(encoding="utf-8").rstrip("\n")
    head, _, body = text.partition("\n\n")
    if head != GUIDE_HEAD:
        raise ValueError(f"{path(task)}: unexpected guide head")
    lines = body.split("\n")
    if not all(ln.startswith("- ") for ln in lines):
        raise ValueError(f"{path(task)}: a line is not a bullet")
    return [(f"M{i + 1}", ln[2:]) for i, ln in enumerate(lines)]


def texts(task, drop=(), only=None):
    """Rule texts for the prompt. drop: rids left out. only: keep just these rids."""
    return [t for r, t in rules(task) if r not in drop and (only is None or r in only)]


def check():
    """Render the reference example item both ways and compare with skillbook_md/example/ (character level)."""
    from . import render
    from .common import units
    ex = MD_DIR / "example"
    want = {"w": (ex / f"{DS_B['dir']}_{T['b3']}_prompt_w_skillbook.txt").read_text(encoding="utf-8"),
            "wo": (ex / f"{DS_B['dir']}_{T['b3']}_prompt_wo_skillbook.txt").read_text(encoding="utf-8")}
    marker = "Reason:\n"
    reason = want["w"].split(marker, 1)[1].split("\n", 1)[0]
    found = None
    for split in ("train", "test"):
        for u in units(T["b3"], split):
            for c in render.calls(T["b3"], u):
                if reason in c.item:
                    found = c
                    break
            if found:
                break
        if found:
            break
    if not found:
        raise SystemExit("example item not found in the data")
    got = {"w": render.prompt(found, texts(T["b3"])), "wo": render.prompt(found, None)}
    for k in ("w", "wo"):
        a, b = got[k].rstrip("\n"), want[k].rstrip("\n")
        same = a == b
        print(f"{k}: {'same' if same else 'DIFFERENT'} ({found.call_id})")
        if not same:
            for i, (x, y) in enumerate(zip(a, b)):
                if x != y:
                    print("  first diff at", i, repr(a[max(0, i - 60):i + 60]), "vs", repr(b[max(0, i - 60):i + 60]))
                    break
            else:
                print("  lengths", len(a), len(b))
    for t in (T["a1"], T["a2"], T["a3"],
              T["b1"], T["b2"], T["b3"], T["b4"]):
        print(t, len(rules(t)), "rules")

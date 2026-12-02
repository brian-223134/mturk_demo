"""Paths, model settings and small helpers shared by the PoC pipeline (v2 data)."""
import json
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent          # poc/skillbook
DATA = ROOT / "handoff_v2"
RUNS = ROOT / "runs"
REF = ROOT / "ref"
ONTOLOGY = ROOT / "ontology"

# Dataset and task names live in tasks.local.json (git-ignored); tasks.example.json shows the format.
#   A = grounding judgments: a1 subquery covered by pre-selected facts (one label per call),
#       a2 fact grounded in a chunk, a3 subquery covered by a chunk (a list of names per call)
#   B = 1-5 rating tasks b1..b4 (three workers per item)
TASKS_FILE = ROOT / "tasks.local.json"
_TASKCFG = json.loads((TASKS_FILE if TASKS_FILE.exists() else ROOT / "tasks.example.json").read_text())
DS_A, DS_B = _TASKCFG["A"], _TASKCFG["B"]
T = {**DS_A["tasks"], **DS_B["tasks"]}      # alias -> task name
GROUND_TASKS = list(DS_A["tasks"].values())
RATING_TASKS = list(DS_B["tasks"].values())
LIST_TASKS = (T["a2"], T["a3"])             # the label is a list of the names that are grounded / covered
TASKS = GROUND_TASKS + RATING_TASKS

# Model and provider names live in models.local.json (git-ignored); models.example.json shows the format.
MODELS_FILE = ROOT / "models.local.json"
_MODELS = json.loads((MODELS_FILE if MODELS_FILE.exists() else ROOT / "models.example.json").read_text())

# Labeling settings shared by every labeler: temperature 0, reasoning off, JSON output, token logprobs.
LABEL_BASE = {
    "temperature": 0,
    "max_tokens": 1500,
    "reasoning": {"enabled": False},
    "response_format": {"type": "json_object"},
    "logprobs": True,
    "top_logprobs": 5,
    "usage": {"include": True},
}
# Labelers in config order. The first one is the primary labeler: its label is the AI label everywhere,
# and its runs keep the original folder names (X_C, Y_E5, Y_E10).
LABELERS = {k: {**v, **LABEL_BASE} for k, v in _MODELS["labelers"].items()}
PRIMARY = next(iter(LABELERS))
LABELER = LABELERS[PRIMARY]

# Skillbook generator (edit, repair) and the weak-spot note writer.
GENERATOR = {
    **_MODELS["generator"],
    "temperature": 0,
    "max_tokens": 32000,
    "response_format": {"type": "json_object"},
    "usage": {"include": True},
}
CHECKER = (_MODELS.get("checker") or {}).get("checkpoint")     # local claim-vs-document checker (E2)

BUDGET_USD = float(os.environ.get("SB_BUDGET_USD", "20"))   # hard stop for the whole runs/ folder


def dataset_of(task):
    return DS_A["dir"] if task in GROUND_TASKS else DS_B["dir"]


def dataset_name(task):
    return DS_A["name"] if task in GROUND_TASKS else DS_B["name"]


def read_jsonl(path):
    with open(path, encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def write_jsonl(path, rows):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        for row in rows:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")


def append_jsonl(path, row):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")


def data_file(task, split):
    return DATA / "data" / dataset_of(task) / f"{task}_{split}.jsonl"


_UNITS = {}


def units(task, split):
    key = (task, split)
    if key not in _UNITS:
        _UNITS[key] = read_jsonl(data_file(task, split))
    return _UNITS[key]


def env(name, default=None):
    value = os.environ.get(name, default)
    if value is None:
        raise SystemExit(f"environment variable {name} is not set")
    return value

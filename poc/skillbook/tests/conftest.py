"""The generator's prompt templates are local data. Without them the tests use templates that hold only the placeholders."""
import pytest

from sb import ext_book

TEMPLATES = {"skillbook_edit_prompt.md": ("TASK_INSTRUCTIONS", "CURRENT_SKILLBOOK", "ERROR_SUMMARY", "MISLABELED_ITEMS", "CORRECT_ITEMS", "REJECTED_EDITS"),
             "repair_prompt.md": ("TASK_INSTRUCTIONS", "SKILLBOOK", "FIXED_ITEMS", "BROKEN_ITEMS")}


@pytest.fixture(autouse=True)
def templates(tmp_path_factory, monkeypatch):
    if (ext_book.DATA / "method").exists():
        return
    root = tmp_path_factory.mktemp("handoff")
    (root / "method").mkdir()
    for name, parts in TEMPLATES.items():
        (root / "method" / name).write_text("\n\n".join(f"# {p.replace('_', ' ').capitalize()}\n{{{p}}}" for p in parts), encoding="utf-8")
    monkeypatch.setattr(ext_book, "DATA", root)

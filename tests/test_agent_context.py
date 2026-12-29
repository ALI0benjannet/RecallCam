"""Exercise lookup against isolated Markdown, including in images without project docs."""

import runpy
from pathlib import Path

import pytest

CLI = runpy.run_path(str(Path(__file__).resolve().parents[1] / "scripts" / "context.py"))
lookup = CLI["lookup"]


@pytest.fixture
def project(tmp_path):
    docs = tmp_path / "docs"
    docs.mkdir()
    for name, content in {
        "Team_Work_Split": (
            "| Ons | Primary role |\n| Ali | Primary role |\n"
            "| P12 | Ons | Generate summaries |\n| P09 | Ali | Select inputs |\n"
            "### Mohamed Elgheith implementation priority\nP16 last\n"
            "### Required evaluation scope\nEvaluation"
        ),
        "Feature_Status": (
            "| P12 | Ons | **Partial** | Fixtures | Live unverified |\n"
            "| P09 | Ali | **Implemented** | Start | Scope limited |"
        ),
        "Agent_Context": "| P12 | Summaries | P09 | M6 |\n| P09 | Events | - | M2 |",
        "RecallCam_Cahier_des_Charges": "### M2 Perception\n### M6 Answers",
        "Summaries": "# Guide\n## First\n```\n## Fake\n```\n### Nested\nBody\n## Last\nOther",
        "Events": "# Events",
    }.items():
        (docs / f"{name}.md").write_text(content, encoding="utf-8")
    return tmp_path


def test_task_preserves_evidence_and_limits_related_context(project):
    assert "2 tasks" in lookup(project, "check", [])
    result = lookup(project, "task", ["p12", "P12"])
    assert result.count("Generate summaries") == 1
    assert "Fixtures" in result and "Live unverified" in result
    assert "P09 Ali (Implemented)" in result and "Scope limited" not in result
    assert "Scope limited" in lookup(project, "task", ["P12", "P09"])
    assert "P12" in lookup(project, "find", ["summaries"])
    assert "P09" not in lookup(project, "owner", ["Ons"])
    with pytest.raises(ValueError, match="full team name"):
        lookup(project, "owner", ["Gheith"])
    with pytest.raises(ValueError, match="Unknown"):
        lookup(project, "task", ["P99"])


@pytest.mark.parametrize(
    ("before", "after", "error"),
    [
        ("Ons", "Ali", "owner mismatch"),
        ("| P09", "| P08", "coverage"),
        ("Fixtures", "A | B", "invalid task row"),
        ("| P09", "| P12", "duplicate"),
    ],
)
def test_detect_tracker_drift(project, before, after, error):
    path = project / "docs/Feature_Status.md"
    path.write_text(path.read_text().replace(before, after))
    with pytest.raises(ValueError, match=error):
        lookup(project, "check", [])


def test_section_boundaries_and_missing_guide(project):
    files = CLI["guides"](project)
    read = CLI["document"]
    result = read(files, "Summaries#first")
    assert "Body" in result and "Other" not in result
    assert "Fake" not in read(files, "Summaries")
    assert result == read(files, "Summaries#2")
    assert "M2" not in read(files, "spec#M6")
    with pytest.raises(ValueError, match="heading"):
        read(files, "Summaries#unknown")
    (project / "docs/Events.md").unlink()
    with pytest.raises(ValueError, match="missing guide"):
        lookup(project, "check", [])

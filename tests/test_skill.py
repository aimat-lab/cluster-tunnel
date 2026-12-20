"""The agent skill's front matter, which other tools read."""

from __future__ import annotations

import re
from pathlib import Path

import yaml

SKILL = Path(__file__).parents[1] / "skill" / "SKILL.md"


def test_skill_has_a_version() -> None:
    front_matter = yaml.safe_load(SKILL.read_text(encoding="utf-8").split("---\n")[1])
    assert re.fullmatch(r"\d+\.\d+\.\d+", front_matter["metadata"]["version"])

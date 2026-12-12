"""Parse the deliberately small GOAL.md format; never execute its contents."""
from dataclasses import dataclass
from pathlib import Path
import re
import shlex


@dataclass(frozen=True)
class Goal:
    text: str
    description: str
    done_when: tuple[str, ...]
    verifier_commands: tuple[tuple[str, ...], ...]

    @classmethod
    def read(cls, path: Path) -> "Goal":
        text = path.read_text(encoding="utf-8")
        sections: dict[str, list[str]] = {}
        current = None
        for line in text.splitlines():
            heading = re.fullmatch(r"#{1,2}\s+(.+?)\s*", line)
            if heading:
                current = heading[1].casefold()
                if current in sections:
                    raise ValueError(f"Duplicate goal section: {current}")
                sections[current] = []
            elif current:
                sections[current].append(line)
        description = "\n".join(sections.get("goal", [])).strip()
        criteria = tuple(m[1].strip() for line in sections.get("done when", [])
                         if (m := re.fullmatch(r"- \[[ xX]\]\s+(.+)", line)))
        commands = []
        for line in sections.get("verifier", []):
            if not line.strip():
                continue
            match = re.fullmatch(r"- command:\s*`([^`]+)`\s*", line)
            if not match:
                raise ValueError("Verifier entries must use - command: `executable args`")
            args = tuple(shlex.split(match[1]))
            if not args:
                raise ValueError("Empty verifier command")
            commands.append(args)
        if not description or not criteria or not commands:
            raise ValueError("Goal, Done when checkboxes, and Verifier commands are required")
        return cls(text, description, criteria, tuple(commands))

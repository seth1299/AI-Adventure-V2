"""Content and per-profile progress for the application's UI tutorial."""

from __future__ import annotations

from contextlib import suppress
from dataclasses import dataclass, field
import json
import logging
from pathlib import Path
import re
from shutil import copyfileobj
from tempfile import NamedTemporaryFile


LOGGER = logging.getLogger(__name__)
BUNDLED_SCRIPT = Path(__file__).resolve().parents[1] / "data" / "tutorial" / "tutorial.json"
HELP_SECTIONS = {
    "main_menu": "Main Menu and Saves",
    "setup": "New Game Setup",
    "in_game": "In-Game Interface",
}
_BUILDS = {"all", "standard", "playtesting"}
_ID = re.compile(r"[a-z][a-z0-9_]*")


@dataclass(frozen=True)
class TutorialCard:
    id: str
    title: str
    targets: tuple[str, ...]
    text: str
    build: str


@dataclass(frozen=True)
class TutorialTopic:
    id: str
    section: str
    title: str
    cards: tuple[TutorialCard, ...]


def _field(record: dict, name: str) -> str:
    value = record.get(name)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"Expected nonempty text for {name}")
    return value.strip()


def _identifier(value: object) -> str:
    if not isinstance(value, str) or not _ID.fullmatch(value):
        raise ValueError(f"Invalid tutorial ID {value!r}")
    return value


def _records(value: object) -> list[dict]:
    if not isinstance(value, list) or any(not isinstance(record, dict) for record in value):
        raise ValueError("Expected a list of tutorial records")
    ids = [_identifier(record.get("id")) for record in value]
    if len(ids) != len(set(ids)):
        raise ValueError("Duplicate tutorial IDs")
    return value


def _read_script(path: Path) -> dict[str, TutorialTopic]:
    script = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(script, dict):
        raise ValueError("Expected a tutorial catalog")

    topics = {}
    for record in _records(script.get("topics")):
        section = _field(record, "section")
        if section not in HELP_SECTIONS:
            raise ValueError(f"Unknown Help section {section!r}")
        cards = []
        for entry in _records(record.get("cards")):
            targets = entry.get("targets")
            if not isinstance(targets, list) or not targets:
                raise ValueError("A tutorial card needs at least one target")
            target_ids = tuple(_identifier(target) for target in targets)
            if len(set(target_ids)) != len(target_ids):
                raise ValueError("Duplicate tutorial targets")
            build = entry.get("build", "all")
            if not isinstance(build, str) or build not in _BUILDS:
                raise ValueError(f"Unknown tutorial build {build!r}")
            cards.append(TutorialCard(
                entry["id"], _field(entry, "title"), target_ids, _field(entry, "text"), build
            ))
        topic_id = record["id"]
        topics[topic_id] = TutorialTopic(topic_id, section, _field(record, "title"), tuple(cards))
    return topics


class TutorialCatalog:
    def __init__(self, local_script: Path, *, playtesting: bool) -> None:
        self.local_script = local_script
        try:
            bundled = _read_script(BUNDLED_SCRIPT)
        except (OSError, ValueError) as error:
            LOGGER.warning("Could not load the bundled tutorial script: %s", error)
            bundled = {}

        try:
            local = _read_script(local_script)
        except FileNotFoundError:
            local = {}
        except (OSError, ValueError) as error:
            LOGGER.warning("Could not load the local tutorial script: %s", error)
            local = {}

        build = "playtesting" if playtesting else "standard"
        self.topics: dict[str, TutorialTopic] = {}
        for topic_id in dict.fromkeys([*local, *bundled]):
            base = bundled.get(topic_id)
            topic = local[topic_id] if topic_id in local else bundled[topic_id]
            cards = {card.id: card for card in topic.cards}
            if base is not None and topic is not base:
                for card in base.cards:
                    cards.setdefault(card.id, card)
            visible = tuple(card for card in cards.values() if card.build in {"all", build})
            if visible:
                self.topics[topic_id] = TutorialTopic(topic.id, topic.section, topic.title, visible)

    def editable_script(self) -> Path:
        """Create the editable copy on demand, preserving any existing edits."""
        if not self.local_script.exists():
            self.local_script.parent.mkdir(parents=True, exist_ok=True)
            with BUNDLED_SCRIPT.open("rb") as source:
                try:
                    with self.local_script.open("xb") as destination:
                        copyfileobj(source, destination)
                except FileExistsError:
                    pass
        return self.local_script


def _saved_ids(value: object) -> set[str]:
    return {item for item in value if isinstance(item, str)} if isinstance(value, list) else set()


@dataclass
class TutorialProgress:
    path: Path
    enabled: bool = True
    seen_cards: set[str] = field(default_factory=set)
    used_targets: set[str] = field(default_factory=set)

    @classmethod
    def load(cls, path: Path) -> TutorialProgress:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                raise ValueError("Expected a tutorial progress object")
        except FileNotFoundError:
            return cls(path)
        except (OSError, ValueError) as error:
            LOGGER.warning("Could not load tutorial progress: %s", error)
            return cls(path)

        enabled = data.get("enabled")
        return cls(
            path,
            enabled if isinstance(enabled, bool) else True,
            _saved_ids(data.get("seen_cards")),
            _saved_ids(data.get("used_targets")),
        )

    def save(self) -> None:
        temporary = None
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with NamedTemporaryFile(
                mode="w", encoding="utf-8", dir=self.path.parent, delete=False
            ) as output:
                temporary = Path(output.name)
                json.dump({
                    "enabled": self.enabled,
                    "seen_cards": sorted(self.seen_cards),
                    "used_targets": sorted(self.used_targets),
                }, output, indent=2)
            temporary.replace(self.path)
        except OSError as error:
            LOGGER.warning("Could not save tutorial progress: %s", error)
        finally:
            if temporary is not None:
                with suppress(OSError):
                    temporary.unlink(missing_ok=True)

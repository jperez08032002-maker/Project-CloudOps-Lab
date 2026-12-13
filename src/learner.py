"""Installation-local learner display preference, independent of simulated IAM."""
import json
import os
import tempfile
from pathlib import Path

DEFAULT_LEARNER_NAME = "Engineer"
NAME_LIMIT = 60
SETTINGS_FILE = "learner-settings.json"
MAX_SETTINGS_BYTES = 4096


def settings_path(database_path):
    return Path(database_path).parent / SETTINGS_FILE


def validate_learner_name(value):
    if not isinstance(value, str) or not value.isprintable():
        raise ValueError("Learner display name must contain printable text.")
    name = value.strip()
    if not 1 <= len(name) <= NAME_LIMIT:
        raise ValueError(f"Learner display name must contain 1–{NAME_LIMIT} characters.")
    return name


def load_learner_name(database_path):
    """Missing, unreadable or malformed local settings never prevent offline use."""
    try:
        with settings_path(database_path).open("rb") as handle:
            payload = handle.read(MAX_SETTINGS_BYTES + 1)
        if len(payload) > MAX_SETTINGS_BYTES:
            return DEFAULT_LEARNER_NAME
        document = json.loads(payload.decode("utf-8"))
        if not isinstance(document, dict) or set(document) != {"display_name"}:
            return DEFAULT_LEARNER_NAME
        return validate_learner_name(document["display_name"])
    except (OSError, ValueError, RecursionError):
        return DEFAULT_LEARNER_NAME


def save_learner_name(database_path, value):
    """Validate before replacing the file atomically; keep previous settings on failure."""
    name = validate_learner_name(value)
    target = settings_path(database_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", newline="\n",
                                         dir=target.parent, prefix=".learner-settings-",
                                         suffix=".tmp", delete=False) as handle:
            temporary = Path(handle.name)
            json.dump({"display_name": name}, handle, ensure_ascii=False)
            handle.write("\n")
        os.replace(temporary, target)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return name

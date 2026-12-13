"""Presentation-only names for resources from pre-V0.9 incident runs."""
import re
from .database import connect
from .ticket_numbers import format_number


class LegacyResourceNames:
    def __init__(self, path):
        with connect(path) as conn:
            rows = conn.execute("""
                SELECT DISTINCT r.id, n.number FROM incident_runs r
                JOIN ticket_numbers n ON n.ticket_id=r.ticket_id
                JOIN incident_resources f ON f.run_id=r.id
                WHERE substr(f.display_name,1,length('northstar-lab-' || r.id || '-'))
                      = 'northstar-lab-' || r.id || '-'
            """)
            self.prefixes = {"northstar-lab-" + row["id"] + "-":
                             "northstar-" + format_number(row["number"]).lower() + "-"
                             for row in rows}

    def label(self, name):
        if not isinstance(name, str):
            return name
        for old, short in self.prefixes.items():
            if name.startswith(old) and len(name) > len(old):
                return short + name[len(old):] + " (legacy)"
        return name

    def hint_text(self, text):
        """Annotate only standalone legacy names; never alter exact ARNs or commands."""
        if not self.prefixes or "Policy name:" in text:
            return text
        def annotate(match):
            name = match.group()
            label = self.label(name)
            return name if label == name else f"{label} [technical name: {name}]"
        return re.sub(r"(?<![A-Za-z0-9_:/.-])northstar-lab-[0-9a-f]{32}-[A-Za-z0-9_-]+", annotate, text)

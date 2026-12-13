"""Read-only summaries of local ticket records, independent of Flask and SQLite."""
from .ticketing import DIFFICULTIES, SERVICES


def summarize_training(tickets):
    """Derive progress from one environment's ticket snapshot.

    Legacy tickets count toward totals but are explicitly uncategorized when
    metadata is missing. Completion is self-recorded, not a skills score.
    """
    rows = list(tickets)
    counts = {"total": len(rows), "assigned": 0, "in_progress": 0, "completed": 0,
              "with_notes": 0}
    states = {"open": "assigned", "in_progress": "in_progress", "resolved": "completed"}

    def group_rows(labels, fallback):
        return {label: {"label": label, "total": 0, "completed": 0}
                for label in (*labels, fallback)}

    services = group_rows(SERVICES, "Uncategorized")
    difficulties = group_rows(DIFFICULTIES, "Not recorded")

    for ticket in rows:
        status = ticket["status"]
        counts[states[status]] += 1
        completed = status == "resolved"
        if (ticket.get("investigation_notes") or "").strip():
            counts["with_notes"] += 1
        for groups, field, fallback in ((services, "service", "Uncategorized"),
                                        (difficulties, "difficulty", "Not recorded")):
            group = groups.get(ticket.get(field), groups[fallback])
            group["total"] += 1
            group["completed"] += int(completed)

    counts["completion_percent"] = counts["completed"] * 100 // counts["total"] if counts["total"] else 0
    # Ticket times are normalized UTC ISO strings; activity is completion, start,
    # or assignment time. Legacy undated records appear at the bottom.
    records = sorted(rows, key=lambda t: (t.get("completed_at") or t.get("started_at")
                                         or t.get("assigned_at") or "", t["id"]), reverse=True)
    return {"counts": counts,
            "services": [group for group in services.values() if group["total"]],
            "difficulties": [group for group in difficulties.values() if group["total"]],
            "records": records}

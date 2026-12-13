"""Display helpers; stored timestamps remain in UTC."""
from datetime import datetime, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

try:
    DISPLAY_ZONE = ZoneInfo("America/Los_Angeles")
except ZoneInfoNotFoundError:
    DISPLAY_ZONE = timezone.utc


def pacific_time(value):
    """Format a stored ISO timestamp in Pacific time, or explicitly labeled UTC."""
    if not value:
        return "—"
    try:
        stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (AttributeError, ValueError):
        return str(value)
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    return stamp.astimezone(DISPLAY_ZONE).strftime("%b %d, %Y · %I:%M:%S %p %Z")


TICKETS_PER_PAGE = 10
RESOURCES_PER_PAGE = 10
INVENTORY_SERVICES = ("S3", "EC2")


def _paginate(rows, requested_page, per_page):
    """Slice already-filtered, ordered rows and describe compact page navigation."""
    matching = len(rows)
    pages = max(1, (matching + per_page - 1) // per_page)
    # Avoid enormous integer conversions from untrusted query parameters.
    if isinstance(requested_page, str) and requested_page.isascii() and requested_page.isdigit():
        digits = requested_page.lstrip("0") or "0"
        page = min(int(digits), pages) if len(digits) <= len(str(pages)) else pages
        page = max(1, page)
    else:
        page = 1
    offset = (page - 1) * per_page
    end = min(offset + per_page, matching)
    numbers = sorted({1, pages, *range(max(1, page - 2), min(pages, page + 2) + 1)})
    return rows[offset:end], {
        "page": page, "pages": pages, "start": offset + 1 if matching else 0,
        "end": end, "matching": matching, "numbers": numbers,
    }


def paginate_tickets(rows, requested_page="1"):
    """Keep the existing ticket ordering and ten-ticket page size."""
    return _paginate(rows, requested_page, TICKETS_PER_PAGE)


def inventory_page(rows, *, search="", service="", requested_page="1", label=lambda name: name):
    """Filter the complete, already-authorized inventory before slicing a page."""
    if service not in ("", *INVENTORY_SERVICES):
        raise ValueError("Choose a supported inventory service.")
    if len(search) > 120:
        raise ValueError("Inventory search must be 120 characters or fewer.")
    query = search.strip().casefold()
    matches = [
        row for row in rows
        if (not service or row["service"] == service)
        and (not query or any(query in value.casefold()
                             for value in (row["name"], row["id"], label(row["name"]))))
    ]
    # Include the canonical ID as a tie-breaker, even for identical instance names.
    matches.sort(key=lambda row: (row["service"], row["name"], row["id"]))
    return _paginate(matches, requested_page, RESOURCES_PER_PAGE)

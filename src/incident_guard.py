"""Protect indispensable active training fixtures from irreversible deletion.

Provider checks run inside their existing write transactions. Compatibility
with older/standalone provider databases is intentional: no incident table
means no protected resources.
"""


def _has_tables(conn):
    return conn.execute(
        "SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name IN ('incident_runs','incident_resources')"
    ).fetchone()[0] == 2


def has_active_incident(conn, ticket_id):
    return _has_tables(conn) and conn.execute(
        "SELECT 1 FROM incident_runs WHERE ticket_id=? AND finished_at IS NULL", (ticket_id,)
    ).fetchone() is not None


def protect_active_fixture(conn, kinds, resource_id, error_type):
    """Reject deletion of a tracked required fixture while its incident is active."""
    if not _has_tables(conn):
        return
    if isinstance(kinds, str):
        kinds = (kinds,)
    # Kinds are internal constants, and IDs remain parameterized.
    placeholders = ",".join("?" for _ in kinds)
    row = conn.execute(f"""
        SELECT 1 FROM incident_resources f JOIN incident_runs r ON r.id=f.run_id
        WHERE r.finished_at IS NULL AND f.kind IN ({placeholders}) AND f.resource_id=?
    """, (*kinds, resource_id)).fetchone()
    if row:
        raise error_type("This resource is required by an active incident. Complete the incident before permanently removing it.")

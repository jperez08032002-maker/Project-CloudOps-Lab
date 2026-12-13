"""Shared presentation data; can be tested without Flask."""
def summarize(resources, tickets):
    return {
        "resources": len(resources),
        "healthy": sum(item["status"] == "healthy" for item in resources),
        "open": sum(item["status"] != "resolved" for item in tickets),
        "resolved": sum(item["status"] == "resolved" for item in tickets),
    }

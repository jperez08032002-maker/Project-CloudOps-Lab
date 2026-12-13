"""Provider boundary: keep the website independent of the resource implementation."""
from abc import ABC, abstractmethod
import json
from .database import connect

class CloudProvider(ABC):
    """Read contract for V0.1. Mutation operations arrive in V0.2."""
    @abstractmethod
    def list_resources(self):
        raise NotImplementedError

    @abstractmethod
    def get_resource(self, resource_id):
        raise NotImplementedError

class SimulatedProvider(CloudProvider):
    """Reads only local simulated resources; never invokes AWS."""
    def __init__(self, database_path):
        self.database_path = database_path

    @staticmethod
    def _resource(row):
        resource = dict(row)
        resource["configuration"] = json.loads(resource.pop("config_json"))
        return resource

    def list_resources(self):
        with connect(self.database_path) as conn:
            return [self._resource(row) for row in conn.execute("SELECT * FROM resources ORDER BY service, name")]

    def get_resource(self, resource_id):
        with connect(self.database_path) as conn:
            row = conn.execute("SELECT * FROM resources WHERE id = ?", (resource_id,)).fetchone()
            return self._resource(row) if row else None

"""In-memory module store for cross-compiler interchange tests."""

from src.compiler.python.artifacts.cache import CompilerCache, ModuleUnitArtifacts


class RecordingCache(CompilerCache):
    """Exchange module payloads with the self-host driver without sharing a disk cache."""

    def load_artifacts(self, *args, **kwargs):
        return None

    def store_artifacts(self, *args, **kwargs):
        return None

    def __init__(self, records=None):
        super().__init__()
        self.records = dict(records or {})

    def load_module_unit(self, identity, input_path=None):
        return tuple(self.records[identity][:2]) if identity in self.records else None

    def load_module_artifacts(self, identity, input_path=None):
        return ModuleUnitArtifacts(*self.records[identity]) if identity in self.records else None

    def store_module_unit(
        self,
        identity,
        record,
        text,
        input_path=None,
        *,
        interface_header="",
        link_plan_fragment="",
    ):
        self.records[identity] = [record, text]
        if interface_header or link_plan_fragment:
            self.records[identity].extend([interface_header, link_plan_fragment])

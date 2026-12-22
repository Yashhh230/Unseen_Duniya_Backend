"""Object storage behind a small interface. Local disk now; swap for S3-compatible later (SRS section 8)."""
from functools import lru_cache
from pathlib import Path

from .config import get_settings


class LocalStorage:
    def __init__(self, root: str):
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)

    def _path(self, key: str) -> Path:
        p = (self.root / key).resolve()
        if self.root not in p.parents:  # keys are server-generated, but never trust a path join
            raise ValueError("invalid storage key")
        return p

    def put(self, key: str, data: bytes) -> str:
        p = self._path(key)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
        return key

    def local_path(self, key: str) -> Path:
        return self._path(key)

    def get(self, key: str) -> bytes:
        return self._path(key).read_bytes()

    def delete(self, key: str) -> None:
        try:
            self._path(key).unlink()
        except FileNotFoundError:
            pass


@lru_cache
def get_storage() -> LocalStorage:
    return LocalStorage(get_settings().storage_dir)


def purge_scene_files(scene) -> None:
    for a in scene.assets:
        if a.storage_key:
            get_storage().delete(a.storage_key)
    if scene.voiceover and scene.voiceover.storage_key:
        get_storage().delete(scene.voiceover.storage_key)

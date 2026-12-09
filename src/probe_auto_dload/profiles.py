"""JSON-backed configuration preset persistence for ProbeAutoDLoad."""

from __future__ import annotations

import json
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


class ProfileStore:
    """Stores and retrieves named FlashJobConfig presets in a local JSON file."""

    def __init__(self, file_path: Path) -> None:
        self._path = file_path
        self._lock = threading.Lock()

    def _load_raw(self) -> dict[str, Any]:
        if not self._path.is_file():
            return {"profiles": {}, "last_draft": None}
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                data.setdefault("profiles", {})
                data.setdefault("last_draft", None)
                return data
        except Exception:
            pass
        return {"profiles": {}, "last_draft": None}

    def _save_raw(self, payload: dict[str, Any]) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self._path)

    def list_profiles(self) -> list[dict[str, Any]]:
        with self._lock:
            data = self._load_raw()
            profiles = data.get("profiles", {})
            return [
                {"name": name, **entry}
                for name, entry in sorted(profiles.items(), key=lambda kv: kv[0].lower())
            ]

    def save_profile(self, name: str, job_dict: dict[str, Any]) -> dict[str, Any]:
        clean_name = name.strip()
        if not clean_name:
            raise ValueError("Profile name cannot be empty")
        now = datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")
        record = {"updated_at": now, "job": job_dict}
        with self._lock:
            data = self._load_raw()
            data["profiles"][clean_name] = record
            self._save_raw(data)
        return {"name": clean_name, **record}

    def delete_profile(self, name: str) -> bool:
        clean_name = name.strip()
        with self._lock:
            data = self._load_raw()
            existed = clean_name in data["profiles"]
            if existed:
                del data["profiles"][clean_name]
                self._save_raw(data)
            return existed

    def save_last_draft(self, job_dict: dict[str, Any]) -> None:
        with self._lock:
            data = self._load_raw()
            data["last_draft"] = job_dict
            self._save_raw(data)

    def get_last_draft(self) -> dict[str, Any] | None:
        with self._lock:
            data = self._load_raw()
            draft = data.get("last_draft")
            return draft if isinstance(draft, dict) else None

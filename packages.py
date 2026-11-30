"""Versioned declarative plugins. Only the two exact lab packages are accepted."""
import hashlib
import io
import json
import os
from pathlib import Path
import threading
import time
import uuid
import zipfile

VERSION = "0.2.0"
CATALOG = {
    "hizlipdf.normal": {"name": "HızlıPDF · Normal referans", "variant": "normal"},
    "hizlipdf.education": {"name": "HızlıPDF · Eğitim eklentisi", "variant": "education"},
}


def definition(plugin_id):
    if plugin_id not in CATALOG:
        raise ValueError("Bilinmeyen laboratuvar eklentisi.")
    meta = CATALOG[plugin_id]
    manifest = {"id": plugin_id, "name": meta["name"], "version": VERSION,
                "api_version": 1, "engine": "declarative-v1", "entry": "pipeline.json"}
    steps = ["analyze_docx", "convert_pdf"]
    if meta["variant"] == "education":
        steps.append("synthetic_lab_probe")
    return manifest, {"steps": steps}


def build_package(plugin_id):
    manifest, pipeline = definition(plugin_id)
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, value in [("manifest.json", manifest), ("pipeline.json", pipeline)]:
            info = zipfile.ZipInfo(name, date_time=(2026, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(info, json.dumps(value, ensure_ascii=False, sort_keys=True).encode())
    return stream.getvalue()


def read_package(data):
    if not data or len(data) > 32768:
        raise ValueError("Eklenti paketi boş veya 32 KiB sınırını aşıyor.")
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            entries = archive.infolist()
            if (len(entries) != 2 or set(archive.namelist()) != {"manifest.json", "pipeline.json"}
                    or sum(e.file_size for e in entries) > 16384):
                raise ValueError("Paket yalnızca manifest.json ve pipeline.json içermelidir.")
            manifest = json.loads(archive.read("manifest.json"))
            pipeline = json.loads(archive.read("pipeline.json"))
        if not isinstance(manifest, dict):
            raise ValueError("Geçersiz manifest.")
        expected_manifest, expected_pipeline = definition(manifest.get("id"))
        if type(manifest.get("api_version")) is not int or manifest != expected_manifest or pipeline != expected_pipeline:
            raise ValueError("Paket kimliği, sürümü veya işlem planı güvenilen laboratuvar tanımıyla eşleşmiyor.")
        return {"manifest": manifest, "pipeline": pipeline, "variant": CATALOG[manifest["id"]]["variant"],
                "sha256": hashlib.sha256(data).hexdigest()}
    except (zipfile.BadZipFile, KeyError, RuntimeError, UnicodeError, TypeError) as exc:
        raise ValueError("Eklenti arşivi okunamıyor.") from exc


class PluginStore:
    def __init__(self, folder):
        self.folder = Path(folder)
        self.folder.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()

    def path(self, plugin_id):
        definition(plugin_id)
        return self.folder / (plugin_id + ".zip")

    def install(self, data):
        return self._install(data, "file_upload")

    def install_catalog(self, plugin_id):
        return self._install(build_package(plugin_id), "catalog")

    def _install(self, data, source):
        info = read_package(data)
        manifest = info["manifest"]
        with self.lock:
            target = self.path(manifest["id"])
            try:
                previous = target.read_bytes()
            except FileNotFoundError:
                previous = None
            action = "install" if previous is None else "reinstall" if previous == data else "replace"
            event_id = uuid.uuid4().hex
            event = {
                "id": event_id, "installed_at": time.time(), "action": action, "source": source,
                "plugin_id": manifest["id"], "name": manifest["name"], "version": manifest["version"],
                "sha256": info["sha256"],
            }
            directory = self.folder / "history"
            directory.mkdir(exist_ok=True)
            package_temp = self.folder / (event_id + ".tmp")
            previous_temp = self.folder / (event_id + ".bak")
            event_temp = directory / (event_id + ".tmp")
            try:
                package_temp.write_bytes(data)
                if previous is not None:
                    previous_temp.write_bytes(previous)
                event_temp.write_text(json.dumps(event, ensure_ascii=False), encoding="utf-8")
                os.replace(package_temp, target)
                try:
                    os.replace(event_temp, directory / (event_id + ".json"))
                except OSError:
                    if previous is None:
                        target.unlink()
                    else:
                        os.replace(previous_temp, target)
                    raise
            finally:
                package_temp.unlink(missing_ok=True)
                previous_temp.unlink(missing_ok=True)
                event_temp.unlink(missing_ok=True)
        return info

    def history(self):
        with self.lock:
            events = []
            for path in (self.folder / "history").glob("*.json"):
                try:
                    event = json.loads(path.read_text(encoding="utf-8"))
                    if isinstance(event, dict) and isinstance(event.get("installed_at"), (int, float)):
                        events.append(event)
                except (OSError, ValueError):
                    continue
            return sorted(events, key=lambda event: event["installed_at"], reverse=True)

    def resolve(self, plugin_id):
        with self.lock:
            try:
                data = self.path(plugin_id).read_bytes()
                info = read_package(data)
                if info["manifest"]["id"] != plugin_id:
                    raise ValueError("Kurulu paket kimliği eşleşmiyor.")
                return info, data
            except OSError as exc:
                raise ValueError("Eklenti kurulu değil. Önce Eklentiler ekranından kurun.") from exc

    def uninstall(self, plugin_id):
        with self.lock:
            self.path(plugin_id).unlink(missing_ok=True)

    def listing(self):
        result = []
        with self.lock:
            for plugin_id in CATALOG:
                manifest, _ = definition(plugin_id)
                row = {**manifest, "variant": CATALOG[plugin_id]["variant"], "installed": False,
                       "download_url": f"/api/plugins/{plugin_id}/package"}
                if self.path(plugin_id).exists():
                    try:
                        info, _ = self.resolve(plugin_id)
                        row.update(installed=True, sha256=info["sha256"])
                    except ValueError as exc:
                        row["error"] = str(exc)
                result.append(row)
        return result

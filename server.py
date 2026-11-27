#!/usr/bin/env python3
"""Panel local de batería: API HTTP, captura ADB y ciclos persistentes."""

import csv
import importlib.util
import io
import json
import os
import re
import shutil
import stat
import subprocess
import threading
import uuid
import zipfile
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse


ROOT = Path(__file__).resolve().parent
DATA = Path(os.environ.get("BATTERY_DATA", str(ROOT / "data"))).resolve()
SCRIPT = Path(os.environ.get("BATTERY_SCRIPT", str(ROOT / "diagnostico_bateria.py"))).resolve()
HOST = os.environ.get("BATTERY_HOST", "127.0.0.1")
PORT = int(os.environ.get("BATTERY_PORT", "8080"))
MAX_TRANSFER_BYTES = 40 * 1024 * 1024
MAX_UNPACKED_BYTES = 80 * 1024 * 1024
CAPTURE_FILES = set(diag_name for diag_name in (
    "bateria.txt", "estadisticas_bateria.txt", "energia.txt", "reposo.txt",
    "pantalla.txt", "temperatura.txt", "paquetes_uid.txt", "historial.txt",
    "propiedades.txt", "ajustes.txt", "tiempo_dispositivo.txt",
    "INFORME.md", "LINEA_TIEMPO.md", "LINEA_TIEMPO.csv",
))


def load_diagnostics():
    spec = importlib.util.spec_from_file_location("diagnostico_bateria", SCRIPT)
    if not spec or not spec.loader:
        raise RuntimeError(f"No se encuentra el script: {SCRIPT}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


diag = load_diagnostics()


def read_state():
    path = DATA / "ciclos.json"
    if not path.exists():
        return {"active": None, "completed": []}
    state = json.loads(path.read_text(encoding="utf-8"))
    return {"active": state.get("active"), "completed": state.get("completed", [])}


def save_state(state):
    DATA.mkdir(mode=0o700, parents=True, exist_ok=True)
    temp = DATA / f".ciclos-{uuid.uuid4().hex}.tmp"
    try:
        temp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
        temp.chmod(0o600)
        os.replace(temp, DATA / "ciclos.json")
    finally:
        temp.unlink(missing_ok=True)


def export_start(state):
    active = state.get("active")
    if not active:
        raise ValueError("No hay un ciclo inicial para exportar")
    folder = (DATA / active["initial"]).resolve()
    if folder.parent != DATA or not folder.is_dir():
        raise ValueError("No se encuentra la captura inicial")
    manifest = {"format": "voltio-inicio-v1", "active": active}
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
        archive.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False))
        for file in sorted(folder.iterdir()):
            if file.name in CAPTURE_FILES and file.is_file() and not file.is_symlink():
                archive.write(file, f"capture/{file.name}")
    if buffer.tell() > MAX_TRANSFER_BYTES:
        raise ValueError("El archivo comprimido supera el límite de transferencia (40 MB)")
    return buffer.getvalue()


def import_start(blob, state):
    if state.get("active"):
        raise ValueError("Ya tienes un ciclo activo. Termínalo antes de importar otro")
    if not blob or len(blob) > MAX_TRANSFER_BYTES:
        raise ValueError("El archivo de transferencia está vacío o supera 40 MB")
    try:
        with zipfile.ZipFile(io.BytesIO(blob)) as archive:
            members = archive.infolist()
            names = [item.filename for item in members]
            if len(names) != len(set(names)) or len(names) > len(CAPTURE_FILES) + 1:
                raise ValueError("El archivo contiene entradas duplicadas o inesperadas")
            allowed = {"manifest.json"} | {f"capture/{name}" for name in CAPTURE_FILES}
            required = {"manifest.json", "capture/INFORME.md", "capture/bateria.txt", "capture/estadisticas_bateria.txt"}
            if not required.issubset(names) or not set(names).issubset(allowed):
                raise ValueError("El archivo no corresponde a una captura inicial de Voltio")
            if sum(item.file_size for item in members) > MAX_UNPACKED_BYTES or any(
                item.file_size > MAX_TRANSFER_BYTES or item.is_dir() or stat.S_ISLNK(item.external_attr >> 16)
                for item in members
            ):
                raise ValueError("El archivo contiene entradas demasiado grandes o no regulares")
            manifest = json.loads(archive.read("manifest.json"))
            active = manifest.get("active")
            if manifest.get("format") != "voltio-inicio-v1" or not isinstance(active, dict):
                raise ValueError("Formato de transferencia no compatible")
            if not re.fullmatch(r"[a-f0-9]{32}", str(active.get("id", ""))) or not re.fullmatch(
                r"[\w.:-]{1,128}", str(active.get("serial", ""))
            ) or active["id"] in {item["id"] for item in state["completed"]}:
                raise ValueError("Identificador de ciclo o dispositivo no válido")
            if not isinstance(active.get("level"), int) or not 95 <= active["level"] <= 100:
                raise ValueError("Nivel inicial no válido")
            payloads = {item.filename.removeprefix("capture/"): archive.read(item.filename)
                        for item in members if item.filename.startswith("capture/")}
    except (zipfile.BadZipFile, json.JSONDecodeError, UnicodeDecodeError, KeyError) as exc:
        raise ValueError("No se pudo leer el archivo de transferencia") from exc

    folder = DATA / f"importado-{uuid.uuid4().hex}"
    folder.mkdir(mode=0o700, parents=True, exist_ok=False)
    try:
        for name, content in payloads.items():
            target = folder / name
            target.write_bytes(content)
            target.chmod(0o600)
        summary = capture_summary(folder.name)
        if summary["serial"] != active["serial"] or summary["level"] != active["level"] or summary["time"] != active.get("started"):
            raise ValueError("Los datos del archivo no coinciden con el ciclo declarado")
        imported = {"id": active["id"], "serial": active["serial"], "initial": folder.name,
                    "started": active["started"], "level": active["level"], "imported": True}
        state["active"] = imported
        save_state(state)
    except Exception:
        shutil.rmtree(folder)
        raise
    return imported


def phone_status():
    devices = diag.devices("adb")
    ready = [serial for serial, status in devices if status == "device"]
    result = {"devices": [{"serial": serial, "status": status} for serial, status in devices],
              "connected": len(ready) == 1, "serial": ready[0] if len(ready) == 1 else None,
              "level": None, "charging": None, "model": None}
    if len(ready) == 1:
        output, error = diag.adb_run("adb", ready[0], ["shell", "dumpsys", "battery"], 12)
        if not error:
            fields = diag.battery_fields(output)
            try:
                result["level"] = int(fields["level"])
            except (KeyError, ValueError):
                pass
            result["charging"] = fields.get("status") in ("2", "5")
        model, _ = diag.adb_run("adb", ready[0], ["shell", "getprop", "ro.product.model"], 8)
        result["model"] = model.strip() or None
    return result


def capture_summary(folder):
    path = (DATA / folder).resolve()
    if path.parent != DATA or not path.is_dir():
        raise ValueError("Captura fuera del directorio de datos")
    _, files = diag.load_capture(path)
    when, serial, battery = diag.capture_meta(files)
    stats = files["estadisticas_bateria.txt"]
    device_time_file = path / "tiempo_dispositivo.txt"
    device_time = device_time_file.read_text(encoding="utf-8").strip() if device_time_file.is_file() else None
    return {"folder": folder, "time": when.isoformat() if when else None,
            "deviceTime": device_time, "serial": serial, "level": int(battery["level"]),
            "durations": diag.parse_durations(stats), "discharge": diag.parse_discharge(stats),
            "energy": diag.parse_energy_split(stats)}


def recommendations(metrics):
    advice = []
    def add(title, detail, kind="tip"):
        advice.append({"title": title, "detail": detail, "kind": kind})
    if metrics["offRate"] is not None and metrics["offRate"] >= 1.3:
        add("Consumo elevado con pantalla apagada",
            f"Perdiste ~{metrics['offRate']:.2f} puntos/h en ese estado. Revisa la actividad en segundo plano y repite una noche sin reproducir audio.", "alert")
    if metrics["oosHours"] >= 1:
        add("Tramos sin señal móvil",
            f"El móvil estuvo {metrics['oosHours']:.1f} h sin servicio. Comprueba si coincide con trayectos o lugares de mala cobertura.", "attention")
    if metrics["topOff"]:
        app = metrics["topOff"][0]
        if app["mah"] > 40:
            add("Actividad de aplicaciones con pantalla apagada",
                f"{app['name']} aumentó ~{app['mah']:.0f} mAh estimados con pantalla apagada. Comprueba si ese uso fue esperado (audio, llamadas o sincronización).", "attention")
    if metrics["offRate"] is not None and metrics["offRate"] < 1 and not advice:
        add("Reposo relativamente estable", "En este ciclo, la descarga con pantalla apagada fue inferior a 1 punto/h. Compara brillo, redes y aplicaciones durante el uso activo.")
    if not advice:
        add("Sigue acumulando ciclos", "Un ciclo aislado depende del brillo, la cobertura y el tipo de uso. Repite una medición similar para comparar tendencias.")
    return advice


def cycle_details(cycle):
    initial = capture_summary(cycle["initial"])
    final = capture_summary(cycle["final"])
    path = DATA / cycle["final"]
    _, before = diag.load_capture(DATA / cycle["initial"])
    _, after = diag.load_capture(path)
    a, b = before["estadisticas_bateria.txt"], after["estadisticas_bateria.txt"]
    restarted = diag.cycle_baseline_restarted(before, after)
    if restarted:
        a = ""
    durations_a, durations_b = diag.parse_durations(a), diag.parse_durations(b)
    losses_a, losses_b = diag.parse_discharge(a), diag.parse_discharge(b)

    def delta(start, end, key):
        return end[key] - start[key] if key in start and key in end else (end.get(key) if restarted else None)

    on = delta(durations_a, durations_b, "Pantalla encendida")
    off = delta(durations_a, durations_b, "Pantalla apagada en batería")
    on_loss = delta(losses_a, losses_b, "Descarga pantalla encendida (%)")
    off_loss = delta(losses_a, losses_b, "Descarga pantalla apagada (%)")
    apps_a = {uid: value for uid, value, _ in diag.parse_screen_off_apps(a)}
    apps_b = {uid: value for uid, value, _ in diag.parse_screen_off_apps(b)}
    packages = diag.parse_packages(after.get("paquetes_uid.txt", ""))
    top = []
    for uid, value in apps_b.items():
        if (uid in apps_a or restarted) and value > apps_a.get(uid, 0):
            names = diag.packages_for_uid(uid, packages)
            top.append({"name": names[0] if names else uid, "mah": round(value - apps_a.get(uid, 0), 1)})
    top.sort(key=lambda item: item["mah"], reverse=True)
    no_signal = delta(durations_a, durations_b, "Sin servicio móvil") or 0
    off_rate = off_loss / (off / 3600) if off and off_loss is not None else None
    metrics = {"onHours": round(on / 3600, 2) if on is not None else None,
               "offHours": round(off / 3600, 2) if off is not None else None,
               "onLoss": on_loss, "offLoss": off_loss,
               "onRate": round(on_loss / (on / 3600), 2) if on and on_loss is not None else None,
               "offRate": round(off_rate, 2) if off_rate is not None else None,
               "oosHours": round(no_signal / 3600, 2), "topOff": top[:8]}
    timeline = []
    csv_path = path / "LINEA_TIEMPO.csv"
    if csv_path.exists():
        begin = datetime.fromisoformat(initial["deviceTime"] or initial["time"]).replace(tzinfo=None)
        end = datetime.fromisoformat(final["deviceTime"] or final["time"]).replace(tzinfo=None)
        with csv_path.open(encoding="utf-8", newline="") as file:
            for row in csv.DictReader(file):
                moment = datetime.fromisoformat(row["hora"])
                if begin <= moment <= end:
                    timeline.append({"time": row["hora"], "level": int(row["nivel"]),
                                     "screen": row["pantalla"], "status": row["estado"]})
    return {**cycle, "start": initial, "end": final, "metrics": metrics,
            "timeline": timeline, "recommendations": recommendations(metrics),
            "comparisonAvailable": (path / "COMPARACION.md").exists()}


class Application:
    def __init__(self):
        self.lock = threading.RLock()
        self.job = None

    def overview(self):
        with self.lock:
            state = read_state()
            return {"phone": phone_status(), "active": state["active"],
                    "completed": list(reversed(state["completed"])), "job": self.job}

    def launch(self, action):
        with self.lock:
            if self.job and self.job["state"] == "running":
                raise ValueError("Ya hay un diagnóstico en curso")
            state = read_state()
            if action == "start" and state["active"]:
                raise ValueError("Ya existe un ciclo iniciado; termina su medición antes de comenzar otro")
            if action == "finish" and not state["active"]:
                raise ValueError("Primero registra una captura inicial al 100 %")
            phone = phone_status()
            if not phone["connected"] or phone["level"] is None:
                raise ValueError("Conecta y autoriza exactamente un teléfono con ADB")
            if action == "start" and phone["level"] < 95:
                raise ValueError(f"Carga al 100 % antes de comenzar (nivel actual: {phone['level']} %)")
            if action == "finish":
                if phone["serial"] != state["active"]["serial"]:
                    raise ValueError("El teléfono no coincide con el de la captura inicial")
                if not 10 <= phone["level"] <= 25:
                    raise ValueError(f"Haz la captura final entre 10 y 25 % (ahora: {phone['level']} %)")
            job_id = uuid.uuid4().hex
            self.job = {"id": job_id, "action": action, "state": "running", "message": "Recogiendo datos del teléfono..."}
            threading.Thread(target=self._execute, args=(action, job_id, phone["serial"]), daemon=True).start()
            return self.job.copy()

    def transfer_in(self, blob):
        with self.lock:
            if self.job and self.job["state"] == "running":
                raise ValueError("Espera a que termine el diagnóstico actual")
            imported = import_start(blob, read_state())
            self.job = None
            return imported

    def discard_active(self):
        with self.lock:
            if self.job and self.job["state"] == "running":
                raise ValueError("Espera a que termine el diagnóstico actual")
            state = read_state()
            if not state["active"]:
                raise ValueError("No hay un ciclo activo")
            state["active"] = None
            save_state(state)
            self.job = None

    def _execute(self, action, job_id, serial):
        try:
            result = subprocess.run(["python3", str(SCRIPT), "--serial", serial,
                                     "--salida", str(DATA), "--historial"],
                                    capture_output=True, text=True, timeout=200, check=False)
            if result.returncode:
                raise RuntimeError(result.stderr.strip() or result.stdout.strip() or "Falló la captura")
            match = re.search(r"^Informe: (.+)/INFORME\.md$", result.stdout, re.M)
            if not match:
                raise RuntimeError("No se encontró el informe generado")
            folder = Path(match.group(1)).resolve()
            if folder.parent != DATA:
                raise RuntimeError("Ruta de salida inesperada")
            summary = capture_summary(folder.name)
            if summary["serial"] != serial:
                raise RuntimeError("El dispositivo cambió durante la captura")
            with self.lock:
                state = read_state()
                if action == "start":
                    if summary["level"] < 95:
                        raise ValueError("La batería bajó del umbral de inicio durante la captura")
                    state["active"] = {"id": uuid.uuid4().hex, "serial": serial,
                                       "initial": folder.name, "started": summary["time"],
                                       "level": summary["level"]}
                else:
                    active = state["active"]
                    if not active or active["serial"] != serial:
                        raise RuntimeError("La captura inicial ya no está disponible")
                    if not 10 <= summary["level"] <= 25 or summary["level"] >= active["level"]:
                        raise ValueError("La batería cambió fuera del intervalo final permitido")
                    check = subprocess.run(["python3", str(SCRIPT), "--comparar",
                                            str(DATA / active["initial"]), str(folder)],
                                           capture_output=True, text=True, timeout=45, check=False)
                    if check.returncode:
                        raise RuntimeError(check.stderr.strip() or "No se pudieron comparar las capturas")
                    cycle = {**active, "final": folder.name, "finished": summary["time"],
                             "endLevel": summary["level"]}
                    cycle["summary"] = cycle_details(cycle)["metrics"]
                    state["completed"].append(cycle)
                    state["active"] = None
                save_state(state)
                self.job = {"id": job_id, "action": action, "state": "done", "message": "Diagnóstico completado",
                            "cycleId": state["active"]["id"] if action == "start" else cycle["id"]}
        except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired) as exc:
            with self.lock:
                self.job = {"id": job_id, "action": action, "state": "error", "message": str(exc)}


APP = Application()


class Handler(BaseHTTPRequestHandler):
    def respond(self, code, payload):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = urlparse(self.path).path
        try:
            if path == "/api/status":
                return self.respond(200, APP.overview())
            if path == "/api/cycles/active/export":
                with APP.lock:
                    archive = export_start(read_state())
                self.send_response(200)
                self.send_header("Content-Type", "application/zip")
                self.send_header("Content-Disposition", "attachment; filename=voltio-inicio.zip")
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Content-Length", str(len(archive)))
                self.end_headers()
                return self.wfile.write(archive)
            if path.startswith("/api/cycles/"):
                suffix = path.removeprefix("/api/cycles/")
                cycle_id, _, resource = suffix.partition("/")
                if not re.fullmatch(r"[a-f0-9]{32}", cycle_id):
                    return self.respond(404, {"error": "Ciclo no encontrado"})
                state = read_state()
                cycle = next((item for item in state["completed"] if item["id"] == cycle_id), None)
                if not cycle:
                    return self.respond(404, {"error": "Ciclo no encontrado"})
                if resource in ("report", "timeline.csv"):
                    name = "COMPARACION.md" if resource == "report" else "LINEA_TIEMPO.csv"
                    content = (DATA / cycle["final"] / name).read_bytes()
                    self.send_response(200)
                    self.send_header("Content-Type", "text/markdown; charset=utf-8" if resource == "report" else "text/csv; charset=utf-8")
                    self.send_header("Content-Disposition", "inline" if resource == "report" else "attachment; filename=linea-tiempo.csv")
                    self.send_header("X-Content-Type-Options", "nosniff")
                    self.send_header("Content-Length", str(len(content)))
                    self.end_headers()
                    return self.wfile.write(content)
                return self.respond(200, cycle_details(cycle)) if not resource else self.respond(404, {"error": "Recurso no encontrado"})
            files = {"/": ("index.html", "text/html"), "/app.js": ("app.js", "text/javascript"),
                     "/style.css": ("style.css", "text/css"), "/trend.css": ("trend.css", "text/css")}
            if path in files:
                name, mime = files[path]
                content = (ROOT / "static" / name).read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", mime + "; charset=utf-8")
                self.send_header("Content-Length", str(len(content)))
                self.send_header("Cache-Control", "no-cache")
                self.end_headers()
                return self.wfile.write(content)
            self.respond(404, {"error": "Página no encontrada"})
        except ValueError as exc:
            self.respond(400, {"error": str(exc)})
        except (OSError, RuntimeError, KeyError) as exc:
            self.respond(500, {"error": str(exc)})

    def do_POST(self):
        path = urlparse(self.path).path
        if path not in ("/api/cycles/start", "/api/cycles/finish", "/api/cycles/import", "/api/cycles/discard"):
            return self.respond(404, {"error": "Operación no encontrada"})
        if self.headers.get("X-Voltio-Request") != "local":
            return self.respond(403, {"error": "Solicitud no autorizada"})
        limit = MAX_TRANSFER_BYTES if path.endswith("/import") else 1024
        size = int(self.headers.get("Content-Length", "0"))
        if size > limit:
            return self.respond(413, {"error": "Solicitud demasiado grande"})
        try:
            if path.endswith("/import"):
                if self.headers.get("Content-Type", "").split(";")[0] != "application/zip":
                    raise ValueError("Selecciona un archivo ZIP de inicio exportado por Voltio")
                return self.respond(200, APP.transfer_in(self.rfile.read(size)))
            if path.endswith("/discard"):
                APP.discard_active()
                return self.respond(200, {"message": "Ciclo activo retirado de este computador"})
            job = APP.launch(path.rsplit("/", 1)[1])
            self.respond(202, job)
        except (OSError, ValueError, RuntimeError) as exc:
            self.respond(400, {"error": str(exc)})


def main():
    DATA.mkdir(parents=True, exist_ok=True, mode=0o700)
    print(f"Panel: http://{HOST}:{PORT} · Datos: {DATA} · Script: {SCRIPT}", flush=True)
    ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()


if __name__ == "__main__":
    main()

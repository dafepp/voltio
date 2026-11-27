#!/usr/bin/env python3
"""Diagnóstico de batería Android de solo lectura mediante ADB (Python 3.9+)."""

import argparse
import csv
import datetime as dt
import os
import re
import subprocess
import sys
from pathlib import Path


COMMANDS = {
    "bateria.txt": (["shell", "dumpsys", "battery"], 20),
    "estadisticas_bateria.txt": (["shell", "dumpsys", "batterystats", "--charged"], 90),
    "energia.txt": (["shell", "dumpsys", "power"], 30),
    "reposo.txt": (["shell", "dumpsys", "deviceidle"], 30),
    "pantalla.txt": (["shell", "dumpsys", "display"], 30),
    "temperatura.txt": (["shell", "dumpsys", "thermalservice"], 30),
    "paquetes_uid.txt": (["shell", "pm", "list", "packages", "-U"], 30),
}

PROPERTIES = (
    "ro.product.manufacturer", "ro.product.model", "ro.product.device",
    "ro.build.version.release", "ro.build.version.sdk", "ro.build.version.security_patch",
    "ro.build.display.id", "ro.boot.bootreason",
)
SETTINGS = {
    "brillo_automatico": ("system", "screen_brightness_mode"),
    "brillo": ("system", "screen_brightness"),
    "tiempo_apagado_pantalla_ms": ("system", "screen_off_timeout"),
    "always_on_display": ("secure", "doze_always_on"),
    "frecuencia_maxima_hz": ("system", "peak_refresh_rate"),
    "frecuencia_minima_hz": ("system", "min_refresh_rate"),
    "ahorro_bateria": ("global", "low_power"),
    "datos_moviles_siempre_activos": ("global", "mobile_data_always_on"),
}


def adb_run(adb, serial, args, timeout=30):
    try:
        result = subprocess.run(
            [adb, "-s", serial, *args], capture_output=True, text=True,
            errors="replace", timeout=timeout, check=False,
        )
        return result.stdout, (result.stderr.strip() or f"código {result.returncode}") if result.returncode else None
    except subprocess.TimeoutExpired:
        return "", f"tiempo de espera agotado ({timeout} s)"
    except OSError as exc:
        return "", str(exc)


def devices(adb):
    try:
        result = subprocess.run([adb, "devices", "-l"], capture_output=True, text=True,
                                timeout=12, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RuntimeError(f"No se pudo ejecutar adb: {exc}") from exc
    if result.returncode:
        raise RuntimeError(result.stderr.strip() or "adb devices falló")
    found = []
    for line in result.stdout.splitlines()[1:]:
        columns = line.split()
        if len(columns) >= 2:
            found.append((columns[0], columns[1]))
    return found


def match_line(text, pattern):
    found = re.search(pattern, text, re.IGNORECASE | re.MULTILINE)
    return found.group(1).strip() if found else None


def duration_seconds(value):
    """Convierte duraciones de batterystats (p. ej. 1d 2h 3m 4s 50ms)."""
    units = {"d": 86400, "h": 3600, "m": 60, "s": 1, "ms": .001}
    pairs = re.findall(r"(\d+(?:\.\d+)?)\s*(ms|d|h|m|s)(?![a-z])", value, re.I)
    return sum(float(number) * units[unit.lower()] for number, unit in pairs) if pairs else None


def fmt_time(seconds):
    minutes = round(seconds / 60)
    return f"{minutes // 60} h {minutes % 60:02d} min"


def battery_fields(text):
    fields = {}
    for key in ("level", "scale", "status", "health", "temperature", "voltage",
                "AC powered", "USB powered", "Wireless powered", "Dock powered",
                "Charge counter"):
        value = match_line(text, rf"^\s*{re.escape(key)}:\s*(\S+)")
        if value is not None:
            fields[key] = value
    return fields


def summary_section(text):
    # El resumen agregado termina antes de las secciones por UID y del historial.
    start = re.search(r"^\s*Statistics since last charge:", text, re.I | re.M)
    if not start:
        return text[:45000]
    tail = text[start.start():]
    end = re.search(r"^\s*(?:Per-app battery use|Statistics since last unplugged|UID \S+|Battery History)",
                    tail[30:], re.I | re.M)
    return tail[:end.start() + 30] if end else tail[:60000]


def parse_durations(text):
    section = summary_section(text)
    labels = {
        "Pantalla encendida": r"^\s*Screen on:\s*([^\n]+)",
        "Pantalla apagada en batería": r"^\s*(?:Time on battery screen off|Screen off):\s*([^\n]+)",
        "Tiempo en batería": r"^\s*Time on battery:\s*([^\n]+)",
        "Radio móvil activa": r"^\s*(?:Mobile active time|Mobile radio active):\s*([^\n]+)",
        "Wi-Fi escaneando": r"^\s*scanning\s+([^\n]+)",
        "Bluetooth escaneando": r"^\s*Bluetooth scan time:\s*([^\n]+)",
        "Sin servicio móvil": r"^\s*oos\s+([^\n]+)",
        "Wakelocks parciales": r"^\s*Total partial wakelock time:\s*([^\n]+)",
        "GPS activo": r"^\s*GPS on:\s*([^\n]+)",
        "Despierto": r"^\s*Awake:\s*([^\n]+)",
        "Doze ligero": r"^\s*Light doze:\s*([^\n]+)",
        "Doze profundo": r"^\s*Deep doze:\s*([^\n]+)",
    }
    found = {}
    for label, pattern in labels.items():
        line = match_line(section, pattern)
        if line is not None:
            seconds = duration_seconds(line.split("(")[0])
            if seconds is not None:
                found[label] = seconds
    return found


def parse_discharge(text):
    section = summary_section(text)
    patterns = {
        "Descarga pantalla encendida (%)": r"^\s*Amount discharged while screen on:\s*(\d+)",
        "Descarga pantalla apagada (%)": r"^\s*Amount discharged while screen off:\s*(\d+)",
        "Descarga total (puntos %)": r"^\s*Amount discharged:\s*(\d+)",
    }
    return {label: int(value) for label, pattern in patterns.items()
            if (value := match_line(section, pattern)) is not None}


def parse_energy_split(text):
    section = summary_section(text)
    patterns = {
        "Descarga con pantalla encendida (mAh)": r"^\s*Screen on discharge:\s*([\d.]+)\s*mAh",
        "Descarga con pantalla apagada (mAh)": r"^\s*Screen off discharge:\s*([\d.]+)\s*mAh",
        "Descarga acumulada (mAh)": r"^\s*Discharge:\s*([\d.]+)\s*mAh",
    }
    return {label: float(value) for label, pattern in patterns.items()
            if (value := match_line(section, pattern)) is not None}


def parse_power(text):
    # Samsung incluye subtablas de red (ms/paquete) más adelante: jamás son mAh.
    start = re.search(r"^\s*Estimated power use \(mAh\):", text, re.I | re.M)
    if not start:
        return [], {}
    end = re.search(r"^\s*(?:Per-app mobile ms per packet|All partial wake locks|Statistics since last unplugged|Battery History):",
                    text[start.end():], re.I | re.M)
    section = text[start.end():start.end() + end.start()] if end else text[start.end():]
    entries, totals = [], {}
    global_table = False
    for line in section.splitlines():
        uid = re.match(r"^\s{2,4}UID\s+(\S+):\s*([\d.]+)(?:\s|$)", line, re.I)
        if uid:
            entries.append((uid.group(1), float(uid.group(2))))
            global_table = False
            continue
        if re.match(r"^\s*Global\s*$", line):
            global_table = True
            continue
        if re.match(r"^\s*\(on battery|^\s*\(not on battery", line, re.I):
            global_table = False
        if global_table:
            component = re.match(r"^\s{4,6}([a-z_]+):\s*([\d.]+)(?:\s|$)", line)
            if component:
                totals[component.group(1)] = float(component.group(2))
        # Formato antiguo: entradas de energía planas, sin bloque Global.
        elif not re.search(r"^\s*Global\s*$", section, re.M):
            legacy = re.match(r"^\s{2,6}([A-Z][\w ]+):\s*([\d.]+)\s*$", line)
            if legacy:
                totals[legacy.group(1)] = float(legacy.group(2))
    return sorted(entries, key=lambda item: item[1], reverse=True), totals


def parse_screen_off_apps(text):
    start = re.search(r"^\s*Estimated power use \(mAh\):", text, re.I | re.M)
    if not start:
        return []
    end = re.search(r"^\s*Per-app mobile ms per packet:", text[start.end():], re.I | re.M)
    section = text[start.end():start.end() + end.start()] if end else text[start.end():]
    current_uid, entries = None, []
    for line in section.splitlines():
        uid = re.match(r"^\s{2,4}UID\s+(\S+):\s*[\d.]+", line, re.I)
        if uid:
            current_uid = uid.group(1)
        elif current_uid and "(on battery, screen off/doze)" in line:
            fields = {name: float(value) for name, value in re.findall(
                r"(?<![\w:])(cpu|camera|audio|video|mobile_radio|wifi|bluetooth|wakelock|gnss|sensors)=([\d.]+)", line)}
            if fields:
                entries.append((current_uid, round(sum(fields.values()), 2), fields))
    return sorted(entries, key=lambda item: item[1], reverse=True)


def parse_packages(text):
    mapping = {}
    for package, uid in re.findall(r"^package:(\S+)\s+uid:(\d+)", text, re.M):
        mapping.setdefault(uid, []).append(package)
    return mapping


def packages_for_uid(uid, mapping):
    # El formato u0a123 codifica appId=10123; varias apps pueden compartir UID.
    found = re.fullmatch(r"u(\d+)a(\d+)", uid, re.I)
    if found:
        numeric = int(found.group(1)) * 100000 + 10000 + int(found.group(2))
        return mapping.get(str(numeric), [])
    return mapping.get(uid, []) if uid.isdigit() else []


def load_capture(directory):
    directory = directory.expanduser().resolve()
    if not directory.is_dir() or not (directory / "estadisticas_bateria.txt").is_file():
        raise ValueError(f"Falta una captura válida en {directory}")
    data = {name: (directory / name).read_text(encoding="utf-8", errors="replace")
            for name in (*COMMANDS, "propiedades.txt", "ajustes.txt", "tiempo_dispositivo.txt", "INFORME.md")
            if (directory / name).is_file()}
    return directory, data


def capture_meta(data):
    report = data.get("INFORME.md", "")
    timestamp = match_line(report, r"^Fecha: (.+)$")
    when = dt.datetime.strptime(timestamp, "%Y-%m-%d %H:%M:%S %z") if timestamp else None
    return when, match_line(report, r"ADB: `([^`]+)`"), battery_fields(data.get("bateria.txt", ""))


def cycle_baseline_restarted(before, after):
    """Detecta el reset normal de batterystats al desenchufar una carga completa."""
    a, b = before.get("estadisticas_bateria.txt", ""), after.get("estadisticas_bateria.txt", "")
    stamp_a = match_line(a, r"^\s*Start clock time:\s*(\S+)")
    stamp_b = match_line(b, r"^\s*Start clock time:\s*(\S+)")
    if not stamp_a or not stamp_b or stamp_a == stamp_b:
        return False
    try:
        level = int(battery_fields(before.get("bateria.txt", ""))["level"])
        reset = dt.datetime.strptime(stamp_b, "%Y-%m-%d-%H-%M-%S")
        device_time = before.get("tiempo_dispositivo.txt", "").strip()
        initial_time = (dt.datetime.fromisoformat(device_time).replace(tzinfo=None)
                        if device_time else capture_meta(before)[0].replace(tzinfo=None))
        gap = (reset - initial_time).total_seconds()
        return level >= 95 and -300 <= gap <= 1800
    except (KeyError, TypeError, ValueError):
        return False


def compare_captures(before, after):
    stats_a, stats_b = before.get("estadisticas_bateria.txt", ""), after.get("estadisticas_bateria.txt", "")
    when_a, serial_a, battery_a = capture_meta(before)
    when_b, serial_b, battery_b = capture_meta(after)
    try:
        # Entre computadores, la hora del propio móvil es una referencia más
        # consistente que los relojes de los dos sistemas anfitriones.
        device_a = dt.datetime.fromisoformat(before["tiempo_dispositivo.txt"].strip())
        device_b = dt.datetime.fromisoformat(after["tiempo_dispositivo.txt"].strip())
        when_a, when_b = device_a, device_b
    except (KeyError, ValueError):
        pass
    if not when_a or not when_b or when_b <= when_a:
        raise ValueError("Las capturas necesitan informes con fechas válidas en orden cronológico")
    if not serial_a or not serial_b or serial_a != serial_b:
        raise ValueError("Las capturas deben pertenecer al mismo dispositivo (serial ADB)")
    started_a = match_line(stats_a, r"^\s*Start clock time:\s*(\S+)")
    started_b = match_line(stats_b, r"^\s*Start clock time:\s*(\S+)")
    reset_at_full = cycle_baseline_restarted(before, after)
    if started_a and started_b and started_a != started_b and not reset_at_full:
        raise ValueError("batterystats se reinició entre capturas; no es válido restar sus contadores. Inicia un par nuevo tras el reinicio")
    if reset_at_full:
        # Los contadores finales comienzan al desenchufar: la captura inicial
        # define el nivel/hora, no aporta contadores comparables para restar.
        stats_a = ""
    duration_a, duration_b = parse_durations(stats_a), parse_durations(stats_b)
    loss_a, loss_b = parse_discharge(stats_a), parse_discharge(stats_b)
    energy_a, energy_b = parse_energy_split(stats_a), parse_energy_split(stats_b)
    apps_a, power_a = parse_power(stats_a)
    apps_b, power_b = parse_power(stats_b)
    off_a = {uid: (value, fields) for uid, value, fields in parse_screen_off_apps(stats_a)}
    off_b = {uid: (value, fields) for uid, value, fields in parse_screen_off_apps(stats_b)}

    def difference(start, end, label):
        if label not in start or label not in end:
            return end.get(label) if reset_at_full else None
        delta = end[label] - start[label]
        if delta < -0.001:
            raise ValueError(f"El contador {label} disminuyó: se reiniciaron estadísticas o cambió su ventana")
        return delta

    # Si no aparece Start clock time, estos contadores son la comprobación mínima.
    elapsed = difference(duration_a, duration_b, "Tiempo en batería")
    if elapsed is None or elapsed <= 0:
        raise ValueError("No hay tiempo en batería creciente entre capturas")
    on = difference(duration_a, duration_b, "Pantalla encendida")
    off = difference(duration_a, duration_b, "Pantalla apagada en batería")
    if on is not None and off is not None and abs(on + off - elapsed) > max(300, elapsed * .1):
        raise ValueError("Los tiempos de pantalla y batería son inconsistentes entre capturas")
    try:
        level_a, level_b = int(battery_a["level"]), int(battery_b["level"])
    except (KeyError, ValueError) as exc:
        raise ValueError("Faltan niveles de batería válidos en las dos capturas") from exc
    if level_b >= level_a:
        raise ValueError("El nivel final debe ser menor que el inicial; compara una descarga sin recargar")
    on_loss = difference(loss_a, loss_b, "Descarga pantalla encendida (%)")
    off_loss = difference(loss_a, loss_b, "Descarga pantalla apagada (%)")
    if on_loss is not None and off_loss is not None and abs(on_loss + off_loss - (level_a - level_b)) > 8:
        raise ValueError("La descarga acumulada no coincide con la caída de nivel: hubo carga parcial o cambio de estadísticas")
    packages = parse_packages(after.get("paquetes_uid.txt", ""))
    if not packages:
        packages = parse_packages(before.get("paquetes_uid.txt", ""))
    lines = ["# Comparación de batería entre dos capturas", "",
             f"Dispositivo: `{serial_a}` · {when_a.isoformat()} → {when_b.isoformat()}", "",
             f"- Nivel: {level_a} % → {level_b} % (−{level_a - level_b} puntos)",
             f"- Intervalo de reloj: {fmt_time((when_b - when_a).total_seconds())}",
             f"- Tiempo descargando: {fmt_time(elapsed)}", ""]
    if reset_at_full:
        lines.append("**Nota:** Android reinició batterystats al desconectar el 100 %. Se usan contadores desde ese reinicio (hasta 30 minutos después de la primera captura); el tramo previo puede faltar.")
    if abs((when_b - when_a).total_seconds() - elapsed) > 600:
        lines.append("**Aviso:** el tiempo en batería no coincide con el intervalo de reloj (>10 min): revisa si hubo una recarga o desconexión de ADB durante la prueba.")
    if battery_a.get("status") != "3" or battery_b.get("status") != "3":
        lines.append("**Aviso:** alguna captura se tomó conectado/cargando; desconecta pronto y evita que ADB cargue el teléfono durante el intervalo.")
    for label, seconds in (("Pantalla encendida", on), ("Pantalla apagada", off)):
        if seconds is not None:
            lines.append(f"- {label}: {fmt_time(seconds)}")
    for label, value in (("Pantalla encendida", on_loss), ("Pantalla apagada", off_loss)):
        if value is not None:
            time = on if label == "Pantalla encendida" else off
            rate = f" (~{value / (time / 3600):.2f} puntos/h)" if time and value else ""
            lines.append(f"- Descarga con {label.lower()}: {value:g} puntos{rate}")
    for label in ("Descarga con pantalla encendida (mAh)", "Descarga con pantalla apagada (mAh)"):
        value = difference(energy_a, energy_b, label)
        if value is not None:
            lines.append(f"- {label}: ~{value:.0f}")
    lines.extend(["", "## Factores de actividad durante el intervalo", ""])
    for label in ("Sin servicio móvil", "Radio móvil activa", "Wi-Fi escaneando", "Bluetooth escaneando", "Wakelocks parciales"):
        value = difference(duration_a, duration_b, label)
        if value is not None:
            lines.append(f"- {label}: {fmt_time(value)}")
    lines.extend(["", "## Componentes estimados que más aumentaron", ""])
    for key, value in sorted(((key, difference(power_a, power_b, key)) for key in power_b),
                             key=lambda item: item[1] if item[1] is not None else -1, reverse=True)[:12]:
        if value is not None and value > 0:
            lines.append(f"- {key}: ~{value:.1f} mAh")
    lines.extend(["", "## Aplicaciones con mayor aumento estimado", ""])
    old_apps, new_apps = dict(apps_a), dict(apps_b)
    ranked = sorted(((uid, difference(old_apps, new_apps, uid)) for uid in new_apps),
                    key=lambda item: item[1] if item[1] is not None else -1, reverse=True)
    for uid, value in ranked[:15]:
        if value is not None and value > 0:
            names = ", ".join(packages_for_uid(uid, packages)[:3]) or uid
            parts = ""
            if uid in off_a and uid in off_b:
                off_delta = difference({uid: off_a[uid][0]}, {uid: off_b[uid][0]}, uid)
                parts = f"; pantalla apagada ~{off_delta:.1f} mAh" if off_delta is not None else ""
            lines.append(f"- {names} (`{uid}`): ~{value:.1f} mAh{parts}")
    lines.extend(["", "Los mAh y su reparto entre UID son estimaciones de Android. La caída de porcentaje y los tiempos de pantalla son las referencias principales; los tiempos de escaneo no implican actividad de radio constante.", ""])
    return "\n".join(lines)


def parse_history(text, year):
    """Extrae cambios de nivel con hora civil; estado de pantalla solo en el instante."""
    reset = re.search(r"\bRESET:TIME:\s*(\d{4})-(\d{2})-", text)
    if reset:
        year = int(reset.group(1))
    rows = []
    screen = None
    status = None
    last_level = None
    last_month = None
    for line in text.splitlines():
        found = re.match(r"^\s*(\d{2})-(\d{2}) (\d{2}:\d{2}:\d{2}\.\d{3})\s+(\d{3})\s*(.*)", line)
        if not found:
            continue
        month, day, time, level, details = found.groups()
        month_number = int(month)
        if last_month is not None and month_number < last_month - 6:
            year += 1
        last_month = month_number
        try:
            moment = dt.datetime.strptime(f"{year}-{month}-{day} {time}", "%Y-%m-%d %H:%M:%S.%f")
        except ValueError:
            continue
        new_status = re.search(r"\bstatus=(\w+)", details)
        if new_status:
            status = new_status.group(1)
        if re.search(r"(?<!\S)\+screen(?!\w)", details):
            screen = "encendida"
        if re.search(r"(?<!\S)-screen(?!\w)", details):
            screen = "apagada"
        level = int(level)
        if level != last_level:
            temperature = match_line(details, r"(?:^|\s)temp=(\d+)")
            rows.append({"hora": moment, "nivel": level, "estado": status or "desconocido",
                         "pantalla": screen or "desconocida",
                         "temperatura_C": f"{int(temperature) / 10:.1f}" if temperature else ""})
            last_level = level
    return rows


def render_timeline(rows):
    lines = ["# Línea de tiempo de batería", "",
             "Cada fila es un cambio observado de nivel (%). El estado de pantalla es el del instante registrado, no necesariamente el de todo el intervalo anterior.",
             "Las horas son las del dispositivo; la historia puede haber descartado eventos antiguos. No atribuye mAh exactos a aplicaciones.", "",
             "| Hora local del móvil | Nivel | Cambio respecto al anterior | Pantalla al registrar | Estado |",
             "|---|---:|---:|---|---|"]
    previous = None
    for row in rows:
        gap = (row["hora"] - previous["hora"]).total_seconds() if previous else None
        difference = row["nivel"] - previous["nivel"] if previous else None
        interval = f"{difference:+d} puntos en {fmt_time(gap)}" if gap is not None else "inicio registrado"
        lines.append(f"| {row['hora']:%Y-%m-%d %H:%M:%S} | {row['nivel']} % | {interval} | {row['pantalla']} | {row['estado']} |")
        previous = row
    if not rows:
        lines.append("| Sin eventos de nivel disponibles | | | | |")
    lines.extend(["", "Los cambios de 1 % no son una medición continua de potencia: Android redondea el nivel y puede saltar registros o incluir recargas.", ""])
    return "\n".join(lines)


def write_timeline(output, data):
    history = data.get("historial.txt")
    if not history:
        return
    timestamp = match_line(data.get("INFORME.md", ""), r"^Fecha: (.+)$")
    year = int(timestamp[:4]) if timestamp else dt.datetime.now().year
    rows = parse_history(history, year)
    (output / "LINEA_TIEMPO.md").write_text(render_timeline(rows), encoding="utf-8")
    with (output / "LINEA_TIEMPO.csv").open("w", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, fieldnames=("hora", "nivel", "estado", "pantalla", "temperatura_C"))
        writer.writeheader()
        for row in rows:
            writer.writerow({**row, "hora": row["hora"].isoformat(sep=" ")})
    for name in ("LINEA_TIEMPO.md", "LINEA_TIEMPO.csv"):
        (output / name).chmod(0o600)


def render_report(serial, data, errors, timestamp):
    stats = data.get("estadisticas_bateria.txt", "")
    battery = battery_fields(data.get("bateria.txt", ""))
    durations = parse_durations(stats)
    discharge = parse_discharge(stats)
    energy = parse_energy_split(stats)
    apps, power = parse_power(stats)
    off_apps = parse_screen_off_apps(stats)
    packages = parse_packages(data.get("paquetes_uid.txt", ""))
    props = data.get("propiedades.txt", "")
    settings = data.get("ajustes.txt", "")
    model = match_line(props, r"^ro.product.model:\s*(.*)$") or "desconocido"
    version = match_line(props, r"^ro.build.version.release:\s*(.*)$") or "desconocida"
    lines = ["# Diagnóstico de batería Android", "", f"Fecha: {timestamp}",
             f"Modelo: {model} · Android {version} · ADB: `{serial}`", "",
             "## Estado actual", ""]
    if "level" in battery:
        lines.append(f"- Nivel: {battery['level']} %")
    if "temperature" in battery:
        try:
            lines.append(f"- Temperatura de batería: {int(battery['temperature']) / 10:.1f} °C")
        except ValueError:
            pass
    if "voltage" in battery:
        lines.append(f"- Voltaje: {battery['voltage']} mV")
    if "health" in battery:
        lines.append(f"- Código de salud Android: {battery['health']} (no equivale a porcentaje de capacidad)")
    if "status" in battery:
        lines.append(f"- Código de estado Android: {battery['status']} (2=cargando, 3=descargando, 5=llena)")
    if "Charge counter" in battery:
        lines.append(f"- Contador de carga instantánea: {battery['Charge counter']} µAh (si el fabricante lo expone; no indica salud)")
    lines.extend(["", "## Hallazgos principales", ""])
    off_hours = durations.get("Pantalla apagada en batería", 0) / 3600
    off_loss = discharge.get("Descarga pantalla apagada (%)", 0)
    if off_hours and off_loss:
        lines.append(f"- En reposo/pantalla apagada: {off_loss} puntos en {off_hours:.1f} h (~{off_loss / off_hours:.2f} puntos/h); si no hubo audio, llamadas u otra actividad prevista, merece investigar.")
    oos = durations.get("Sin servicio móvil")
    if oos and oos > 3600:
        lines.append(f"- Sin servicio móvil durante {fmt_time(oos)}; comprueba si coincide con zonas sin cobertura o modo avión.")
    if off_apps:
        name = ", ".join(packages_for_uid(off_apps[0][0], packages)[:2]) or off_apps[0][0]
        lines.append(f"- Mayor estimación por UID con pantalla apagada: {name} (~{off_apps[0][1]:.0f} mAh de componentes); revisa su actividad en segundo plano.")
    if not lines[-1].startswith("-"):
        lines.append("No hay suficientes estadísticas para generar señales iniciales.")
    lines.extend(["", "## Uso desde la última carga (según batterystats)", ""])
    if not stats or "Statistics since last charge" not in stats:
        lines.append("ADB no proporcionó un resumen completo; consulta el registro original.")
    for label, seconds in durations.items():
        lines.append(f"- {label}: {fmt_time(seconds)}")
    for label, amount in discharge.items():
        lines.append(f"- {label}: {amount}")
    for label, amount in energy.items():
        lines.append(f"- {label}: {amount:g}")
    on = durations.get("Pantalla encendida")
    off = durations.get("Pantalla apagada en batería")
    on_pct = discharge.get("Descarga pantalla encendida (%)")
    off_pct = discharge.get("Descarga pantalla apagada (%)")
    if on and on_pct:
        lines.append(f"- Ritmo observado con pantalla encendida: {on_pct / (on / 3600):.1f} puntos porcentuales/h (aproximado)")
    if off and off_pct:
        lines.append(f"- Ritmo observado con pantalla apagada: {off_pct / (off / 3600):.2f} puntos porcentuales/h (aproximado)")
    if on and energy.get("Descarga con pantalla encendida (mAh)"):
        lines.append(f"- Corriente media aproximada con pantalla encendida: {energy['Descarga con pantalla encendida (mAh)'] / (on / 3600):.0f} mA")
    if off and energy.get("Descarga con pantalla apagada (mAh)"):
        lines.append(f"- Corriente media aproximada con pantalla apagada: {energy['Descarga con pantalla apagada (mAh)'] / (off / 3600):.0f} mA")
    total_pct = discharge.get("Descarga pantalla encendida (%)", 0) + discharge.get("Descarga pantalla apagada (%)", 0)
    if total_pct > 105:
        lines.append(f"- ATENCIÓN: {total_pct} puntos porcentuales acumulados; incluye más de una descarga/recargas parciales. No interpretes las horas anteriores como las de una sola carga.")
    lines.extend(["", "## Consumo estimado por componentes (mAh)", ""])
    excluded = {"Capacity", "Computed drain", "Actual drain"}
    components = sorted(((key, val) for key, val in power.items() if key not in excluded),
                        key=lambda item: item[1], reverse=True)
    for label, value in components[:20]:
        lines.append(f"- {label}: {value:.1f} mAh")
    if not components:
        lines.append("No disponible en esta versión/registro de Android.")
    lines.extend(["", "## UID/aplicaciones con mayor consumo estimado", ""])
    for uid, value in apps[:20]:
        names = packages_for_uid(uid, packages)
        description = ", ".join(names[:5]) if names else "sin correspondencia de paquete"
        if len(names) > 5:
            description += f" (+{len(names) - 5} paquetes)"
        lines.append(f"- {uid} — {description}: {value:.1f} mAh")
    if not apps:
        lines.append("No disponible: algunos fabricantes no publican desglose por UID en batterystats.")
    lines.extend(["", "## Aplicaciones activas con pantalla apagada (estimación de componentes)", ""])
    for uid, value, fields in off_apps[:10]:
        names = packages_for_uid(uid, packages)
        description = ", ".join(names[:3]) if names else uid
        main = sorted(fields.items(), key=lambda item: item[1], reverse=True)[:3]
        lines.append(f"- {description}: ~{value:.0f} mAh; principalmente " +
                     ", ".join(f"{name} {amount:.0f}" for name, amount in main) + " mAh")
    if not off_apps:
        lines.append("Sin desglose por aplicación para pantalla apagada.")
    lines.extend(["", "## Ajustes relevantes", "", "```text", settings.strip() or "No disponibles", "```", "",
                  "## Interpretación y límites", "",
                  "- Las horas de pantalla de otras personas no son comparables sin brillo, cobertura, tipo de red, uso y duración de la descarga.",
                  "- Las cifras mAh de batterystats son **estimaciones** del modelo de energía de Android; no suman necesariamente el gasto real.",
                  "- El desglose de pantalla apagada suma componentes estimados por UID; no es una medida independiente y puede omitir energía del sistema.",
                  "- Los tiempos de escaneo Wi-Fi/Bluetooth no representan por sí solos radio activa constante ni prueban una avería.",
                  "- La ventana de estadísticas puede incluir cargas parciales o reinicios; no equivale necesariamente a un ciclo completo de 100 % a 0 %.",
                  "- `health` de `dumpsys battery` no mide la capacidad real. Una evaluación física requiere una medición fiable de capacidad/ciclos.",
                  "- Para un resultado representativo: carga al 100 %, desconecta, usa el móvil normalmente hasta ~15–20 % y vuelve a ejecutar el script antes de recargar. Anota cobertura (Wi-Fi/5G), brillo y horas de pantalla de Ajustes > Batería.",
                  "- Los archivos originales pueden contener nombres de aplicaciones y detalles de uso: mantenlos privados.", ""])
    if errors:
        lines.extend(["## Comandos no disponibles o incompletos", ""])
        lines.extend(f"- {name}: {error}" for name, error in errors.items())
        lines.append("")
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description="Revisa batería Android por ADB sin modificar el teléfono")
    parser.add_argument("--serial", help="Identificador de adb devices; obligatorio si hay varios")
    parser.add_argument("--salida", type=Path, default=Path.home() / "diagnosticos_bateria",
                        help="Directorio padre de informes (predeterminado: ~/diagnosticos_bateria)")
    parser.add_argument("--adb", default="adb", help="Ruta al ejecutable adb")
    parser.add_argument("--analizar", type=Path, help="Regenera informes desde una captura anterior, sin ADB")
    parser.add_argument("--comparar", nargs=2, type=Path, metavar=("INICIO", "FIN"),
                        help="Compara dos capturas del mismo ciclo y escribe COMPARACION.md en FIN")
    parser.add_argument("--historial", action="store_true", help="Captura eventos cronológicos detallados (archivo grande y privado)")
    args = parser.parse_args()
    if args.comparar:
        try:
            _, before = load_capture(args.comparar[0])
            end_dir, after = load_capture(args.comparar[1])
            result = compare_captures(before, after)
        except ValueError as exc:
            parser.exit(1, f"Error: {exc}\n")
        report_path = end_dir / "COMPARACION.md"
        report_path.write_text(result, encoding="utf-8")
        report_path.chmod(0o600)
        print(f"Comparación: {report_path}")
        return 0
    if args.analizar:
        output = args.analizar.expanduser().resolve()
        if not output.is_dir() or not (output / "estadisticas_bateria.txt").is_file():
            parser.exit(1, "Error: falta el directorio de captura o estadisticas_bateria.txt\n")
        data = {name: (output / name).read_text(encoding="utf-8", errors="replace")
                for name in (*COMMANDS, "propiedades.txt", "ajustes.txt", "historial.txt") if (output / name).is_file()}
        old = (output / "INFORME.md").read_text(encoding="utf-8") if (output / "INFORME.md").exists() else ""
        serial = match_line(old, r"ADB: `([^`]+)`") or "desconocido"
        timestamp = match_line(old, r"^Fecha: (.+)$") or dt.datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S %z")
        (output / "INFORME.md").write_text(render_report(serial, data, {}, timestamp), encoding="utf-8")
        (output / "INFORME.md").chmod(0o600)
        data["INFORME.md"] = (output / "INFORME.md").read_text(encoding="utf-8")
        write_timeline(output, data)
        print(f"Informe: {output / 'INFORME.md'}")
        return 0
    try:
        connected = devices(args.adb)
        active = [serial for serial, status in connected if status == "device"]
        if args.serial and args.serial not in active:
            raise RuntimeError(f"Dispositivo {args.serial!r} no autorizado/conectado; estados: {connected}")
        if not args.serial and len(active) != 1:
            raise RuntimeError(f"Se necesita exactamente un dispositivo autorizado (o --serial). Detectados: {connected}. Activa depuración USB, acepta la huella RSA y comprueba `adb devices -l`.")
        serial = args.serial or active[0]
    except RuntimeError as exc:
        parser.exit(1, f"Error: {exc}\n")

    timestamp = dt.datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S %z")
    dirname = dt.datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    parent = args.salida.expanduser().resolve()
    previous_umask = os.umask(0o077)
    try:
        output = parent / dirname
        output.mkdir(parents=True, exist_ok=False, mode=0o700)
        data, errors = {}, {}
        for filename, (command, timeout) in COMMANDS.items():
            print(f"Recogiendo {filename}...", flush=True)
            text, error = adb_run(args.adb, serial, command, timeout)
            data[filename] = text
            (output / filename).write_text(text, encoding="utf-8")
            if error:
                errors[filename] = error
        if args.historial:
            print("Recogiendo historial cronológico...", flush=True)
            history, error = adb_run(args.adb, serial, ["shell", "dumpsys", "batterystats", "--history"], 120)
            data["historial.txt"] = history
            (output / "historial.txt").write_text(history, encoding="utf-8")
            if error:
                errors["historial.txt"] = error
        for filename, pairs in (("propiedades.txt", [(key, ["shell", "getprop", key]) for key in PROPERTIES]),
                                ("ajustes.txt", [(name, ["shell", "settings", "get", *path]) for name, path in SETTINGS.items()])):
            rows = []
            for name, command in pairs:
                text, error = adb_run(args.adb, serial, command, 10)
                rows.append(f"{name}: {text.strip() or '(no disponible)'}")
                if error:
                    errors[name] = error
            data[filename] = "\n".join(rows) + "\n"
            (output / filename).write_text(data[filename], encoding="utf-8")
        device_time, error = adb_run(args.adb, serial, ["shell", "date", "+%Y-%m-%dT%H:%M:%S%z"], 10)
        if not error and device_time.strip():
            (output / "tiempo_dispositivo.txt").write_text(device_time.strip() + "\n", encoding="utf-8")
        report = render_report(serial, data, errors, timestamp)
        (output / "INFORME.md").write_text(report, encoding="utf-8")
        data["INFORME.md"] = report
        write_timeline(output, data)
    finally:
        os.umask(previous_umask)
    print(f"\nInforme: {output / 'INFORME.md'}")
    if args.historial:
        print(f"Línea de tiempo: {output / 'LINEA_TIEMPO.md'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

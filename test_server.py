import io
import json
import subprocess
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

import server


def fixture(folder, when, level, on, off, on_loss, off_loss, app, start_clock="2026-11-27-08-00-00"):
    folder.mkdir()
    (folder / "INFORME.md").write_text(f"Fecha: {when}\nModelo: SM-S938B · ADB: `ABC`\n")
    (folder / "bateria.txt").write_text(f"level: {level}\nstatus: 3\n")
    (folder / "tiempo_dispositivo.txt").write_text(when.replace(" ", "T", 1).replace(" -0500", "-0500"))
    (folder / "paquetes_uid.txt").write_text("package:com.whatsapp uid:10529\n")
    (folder / "estadisticas_bateria.txt").write_text(f"""Statistics since last charge:
  Start clock time: {start_clock}
  Time on battery: {on + off}m 0s realtime
  Time on battery screen off: {off}m 0s realtime
  Screen on: {on}m 0s
  Amount discharged while screen on: {on_loss}
  Amount discharged while screen off: {off_loss}
  Estimated power use (mAh):
    Global
    cpu: {app} apps: {app}
      (on battery, screen on)
    UID u0a529: {app} fg: 2
      (on battery, screen off/doze) cpu={app} cpu:bg={app}
  Per-app mobile ms per packet:
""")


class ServerTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.data = Path(self.temp.name)
        self.patcher = patch.object(server, "DATA", self.data)
        self.patcher.start()
        self.addCleanup(self.patcher.stop)

    def test_persist_state_and_completed_cycle(self):
        fixture(self.data / "one", "2026-11-27 08:00:00 -0500", 100, 0, 0, 0, 0, 10)
        fixture(self.data / "two", "2026-11-27 10:00:00 -0500", 80, 40, 80, 12, 8, 100)
        (self.data / "two" / "LINEA_TIEMPO.csv").write_text(
            "hora,nivel,estado,pantalla,temperatura_C\n"
            "2026-11-27 08:10:00,98,discharging,encendida,32.0\n"
            "2026-11-27 09:00:00,90,discharging,apagada,31.0\n")
        cycle = {"id": "a" * 32, "initial": "one", "final": "two",
                 "started": "2026-11-27T08:00:00-05:00", "finished": "2026-11-27T10:00:00-05:00",
                 "level": 100, "endLevel": 80, "serial": "ABC"}
        server.save_state({"active": None, "completed": [cycle]})
        self.assertEqual(server.read_state()["completed"][0]["id"], cycle["id"])
        details = server.cycle_details(cycle)
        self.assertEqual(details["metrics"]["offRate"], 6.0)
        self.assertEqual(details["metrics"]["topOff"][0]["name"], "com.whatsapp")
        self.assertEqual(len(details["timeline"]), 2)
        self.assertTrue(any(item["kind"] == "alert" for item in details["recommendations"]))

    def test_refuse_start_before_full_charge(self):
        app = server.Application()
        with patch.object(server, "phone_status", return_value={"connected": True, "level": 20, "serial": "ABC"}):
            with self.assertRaisesRegex(ValueError, "Carga al 100"):
                app.launch("start")

    def test_complete_cycle_persists_across_jobs(self):
        fixture(self.data / "one", "2026-11-27 08:00:00 -0500", 100, 0, 0, 0, 0, 10)
        fixture(self.data / "two", "2026-11-27 16:00:00 -0500", 20, 180, 300, 50, 30, 210)
        outcomes = [subprocess.CompletedProcess([], 0, "Informe: " + str(self.data / "one" / "INFORME.md") + "\n", ""),
                    subprocess.CompletedProcess([], 0, "Informe: " + str(self.data / "two" / "INFORME.md") + "\n", ""),
                    subprocess.CompletedProcess([], 0, "Comparación: lista\n", "")]
        app = server.Application()
        with patch.object(server.subprocess, "run", side_effect=outcomes):
            app._execute("start", "job1", "ABC")
            self.assertEqual(app.job["state"], "done")
            self.assertEqual(server.read_state()["active"]["level"], 100)
            app._execute("finish", "job2", "ABC")
        state = server.read_state()
        self.assertIsNone(state["active"])
        self.assertEqual(len(state["completed"]), 1)
        self.assertEqual(state["completed"][0]["summary"]["offRate"], 6.0)

    def test_transfer_initial_capture_to_second_computer(self):
        fixture(self.data / "one", "2026-11-27 08:00:00 -0500", 100, 0, 0, 0, 0, 10)
        active = {"id": "a" * 32, "serial": "ABC", "initial": "one",
                  "started": "2026-11-27T08:00:00-05:00", "level": 100}
        archive = server.export_start({"active": active, "completed": []})
        with tempfile.TemporaryDirectory() as home:
            with patch.object(server, "DATA", Path(home)):
                imported = server.import_start(archive, {"active": None, "completed": []})
                self.assertEqual(imported["id"], active["id"])
                self.assertTrue(imported["imported"])
                self.assertEqual(server.capture_summary(imported["initial"])["level"], 100)
                self.assertEqual(server.read_state()["active"], imported)
                with self.assertRaisesRegex(ValueError, "ciclo activo"):
                    server.import_start(archive, server.read_state())

    def test_transfer_rejects_unexpected_paths_and_does_not_change_state(self):
        stream = io.BytesIO()
        with zipfile.ZipFile(stream, "w") as archive:
            archive.writestr("manifest.json", "{}")
            archive.writestr("capture/../ciclos.json", "{}")
            archive.writestr("capture/INFORME.md", "x")
            archive.writestr("capture/bateria.txt", "x")
            archive.writestr("capture/estadisticas_bateria.txt", "x")
        with self.assertRaisesRegex(ValueError, "no corresponde"):
            server.import_start(stream.getvalue(), {"active": None, "completed": []})
        self.assertIsNone(server.read_state()["active"])


if __name__ == "__main__":
    unittest.main()

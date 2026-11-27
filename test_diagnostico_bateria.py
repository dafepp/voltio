"""Pruebas de comparación de capturas sin necesidad de conectar el teléfono."""

import unittest

from diagnostico_bateria import compare_captures, parse_history, parse_power, render_timeline


def capture(date, level, on, off, screen_loss, idle_loss, start="2026-11-27-10-00-00"):
    stats = f"""Statistics since last charge:
  Start clock time: {start}
  Time on battery: {on + off}m 0s realtime
  Time on battery screen off: {off}m 0s realtime
  Screen on: {on}m 0s (30%)
  Amount discharged while screen on: {screen_loss}
  Amount discharged while screen off: {idle_loss}
  Screen on discharge: {screen_loss * 50} mAh
  Screen off discharge: {idle_loss * 50} mAh
  Estimated power use (mAh):
    Capacity: 5000, Computed drain: 100
    Global
    screen: {on * 2} apps: 1
    cpu: {on * 3} apps: 1
      (on battery, screen on)
    UID u0a529: {on * 4} fg: 1
      (on battery, screen off/doze) cpu=10 cpu:bg=10 audio={idle_loss * 2} audio:bg=2
  Per-app mobile ms per packet:
    Uid u0a124: 100000 (100 packets) 4x
"""
    return {"estadisticas_bateria.txt": stats,
            "bateria.txt": f"level: {level}\nstatus: 3\n",
            "paquetes_uid.txt": "package:com.whatsapp uid:10529\n",
            "INFORME.md": f"Fecha: {date}\nModelo: SM-S938B · ADB: `ABC`\n"}


class ComparisonTest(unittest.TestCase):
    def setUp(self):
        self.begin = capture("2026-11-27 10:00:00 -0500", 100, 5, 10, 2, 1)
        self.end = capture("2026-11-27 12:00:00 -0500", 80, 45, 90, 14, 9)

    def test_differences_and_no_network_table_as_mah(self):
        report = compare_captures(self.begin, self.end)
        self.assertIn("100 % → 80 %", report)
        self.assertIn("Pantalla encendida: 0 h 40 min", report)
        self.assertIn("Descarga con pantalla apagada: 8 puntos", report)
        self.assertIn("com.whatsapp", report)
        self.assertNotIn("u0a124", report)
        self.assertEqual(parse_power(self.end["estadisticas_bateria.txt"])[0], [("u0a529", 180.0)])

    def test_reset_rejected(self):
        self.end["estadisticas_bateria.txt"] = self.end["estadisticas_bateria.txt"].replace(
            "2026-11-27-10-00-00", "2026-11-27-11-00-00")
        with self.assertRaisesRegex(ValueError, "reinició"):
            compare_captures(self.begin, self.end)

    def test_reset_immediately_after_full_charge_uses_new_counters(self):
        self.end["estadisticas_bateria.txt"] = self.end["estadisticas_bateria.txt"].replace(
            "2026-11-27-10-00-00", "2026-11-27-10-03-00")
        report = compare_captures(self.begin, self.end)
        self.assertIn("reinició batterystats al desconectar", report)
        self.assertIn("Pantalla encendida: 0 h 45 min", report)

    def test_different_computer_clocks_use_phone_time(self):
        self.begin["INFORME.md"] = self.begin["INFORME.md"].replace("10:00:00", "18:00:00")
        self.begin["tiempo_dispositivo.txt"] = "2026-11-27T10:00:00-0500\n"
        self.end["tiempo_dispositivo.txt"] = "2026-11-27T12:00:00-0500\n"
        report = compare_captures(self.begin, self.end)
        self.assertIn("100 % → 80 %", report)

    def test_partial_charge_rejected(self):
        self.end["bateria.txt"] = "level: 102\nstatus: 3\n"
        with self.assertRaisesRegex(ValueError, "menor"):
            compare_captures(self.begin, self.end)

    def test_different_phone_rejected(self):
        self.end["INFORME.md"] = self.end["INFORME.md"].replace("`ABC`", "`OTHER`")
        with self.assertRaisesRegex(ValueError, "mismo dispositivo"):
            compare_captures(self.begin, self.end)

    def test_chronological_battery_events(self):
        history = """Battery History [Format: 2]:
  11-27 10:00:00.000 100 status=discharging +screen temp=320
  11-27 10:01:00.000 100 +job=u0a123:job
  11-27 10:30:00.000 099 -screen temp=310
  11-27 11:30:00.000 098 status=discharging temp=300
  11-27 12:00:00.000 098 status=charging plug=usb
  11-27 12:10:00.000 099 status=charging temp=300
"""
        rows = parse_history(history, 2026)
        self.assertEqual([row["nivel"] for row in rows], [100, 99, 98, 99])
        self.assertEqual(rows[1]["pantalla"], "apagada")
        self.assertEqual(rows[-1]["estado"], "charging")
        self.assertIn("1 h 00 min", render_timeline(rows))


if __name__ == "__main__":
    unittest.main()

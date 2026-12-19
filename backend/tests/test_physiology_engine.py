import math
import os
import sys
import unittest
from datetime import datetime, timedelta
from types import SimpleNamespace

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import physiology_engine as phys
import scientific_references as refs
import workout_generator


class TestScientificPhysiologyEngine(unittest.TestCase):
    def test_coggan_30s_rolling_np_differs_from_unsmoothed_microintervals(self):
        """Verifica que NP usa media móvil exacta de 30s (estándar GoldenCheetah/Coggan) y kJ usa potencia mecánica."""
        ftp = 300
        bloques = [
            {
                "tipo": "intervalos",
                "etiqueta": "Rønnestad 30/15s",
                "repeticiones": 10,
                "trabajo_min": 0.5,
                "trabajo_ftp_pct": 120,
                "recuperacion_min": 0.25,
                "recuperacion_ftp_pct": 50,
            }
        ]
        m = phys.calcular_metricas_exactas_bloques(bloques, ftp=ftp, peso=70.0)
        # Sin media móvil 30s sería ((360^4 * 2/3 + 150^4 * 1/3) ** 0.25) ≈ 326W; con media móvil 30s es notablemente menor
        self.assertLess(m["np"], 320)
        self.assertGreater(m["np"], m["ap"])
        # Potencia media exacta: (360*30 + 150*15)/45 = 290W; trabajo 450s * 290W = 130.5 kJ -> round(130.5)=130
        self.assertEqual(m["ap"], 290)
        self.assertEqual(m["kj"], 130)
        self.assertAlmostEqual(m["kj_kg"], 1.9, places=1)

    def test_w_prime_bal_goldencheetah_differential(self):
        """Verifica gasto por encima de CP y reconstitución asíntotica por debajo de CP (Froncioni/Clarke)."""
        ftp = 300
        bloques = [
            {"tipo": "continuo", "etiqueta": "Esfuerzo supra-CP", "duracion_min": 2, "ftp_pct": 120},  # 360W, +60W*120s = 7200 J
            {"tipo": "continuo", "etiqueta": "Recuperación", "duracion_min": 3, "ftp_pct": 50},
        ]
        sim = phys.simular_w_prime_bal(bloques, ftp=ftp, cp=300, w_prime=20000, peso=70.0)
        # Al final de 2 min a 360W con CP=300 y W'=20000 J -> W'bal mín = 20000 - 7200 = 12800 J (64.0%)
        self.assertEqual(sim["min_w_bal_j"], 12800)
        self.assertAlmostEqual(sim["min_w_bal_pct"], 64.0, places=1)
        self.assertTrue(sim["factible"])

    def test_w_prime_auto_calibration_prevents_impossible_workout(self):
        """Si un ciclista tiene W' bajo (10 kJ), el generador debe auto-calibrar VO2max para no vaciar W'bal < 6%."""
        bloques = phys.generar_estructura_cientifica(
            "Rønnestad 30/15s VO2max",
            duracion_total=75,
            niveles={"vo2max": 8.0},
            ftp=300,
            cp=295,
            w_prime=10000,
            peso=65.0,
        )
        self.assertIsNotNone(bloques)
        sim = phys.simular_w_prime_bal(bloques, ftp=300, cp=295, w_prime=10000, peso=65.0)
        self.assertGreaterEqual(sim["min_w_bal_pct"], 6.0)
        self.assertTrue(sim["factible"])

    def test_treff_2019_polarization_index(self):
        """Verifica fórmula exacta Treff et al. (2019): PI = log10((Z1/Z2) * Z3 * 100)."""
        pol = phys.calcular_polarization_index_treff(80, 5, 15)
        self.assertAlmostEqual(pol["polarization_index"], round(math.log10((0.80 / 0.05) * 0.15 * 100), 2), places=2)
        self.assertTrue(pol["es_polarizado"])

        pyr = phys.calcular_polarization_index_treff(80, 15, 5)
        self.assertLess(pyr["polarization_index"], 2.0)
        self.assertFalse(pyr["es_polarizado"])

    def test_tid_uses_real_zone_times_json(self):
        """Verifica extracción de tiempo real en zona (icu_zone_times) mapeado a Seiler 3 zonas."""
        act = SimpleNamespace(
            moving_time=3600,
            normalized_power=240,
            zone_times_json="[1000, 2000, 100, 100, 300, 100, 0]",  # Z1=3000s(83%), Z2=200s(6%), Z3=400s(11%)
        )
        tid = phys.extraer_tid_real_actividades([act], ftp=300)
        self.assertEqual(tid["z1_z2_pct"], 83)
        self.assertEqual(tid["z3_z4_pct"], 6)
        self.assertEqual(tid["z5_pct"], 11)
        self.assertTrue(tid["es_polarizado"])
        self.assertIn("Tiempo real en zona", tid["fuente_tid"])

    def test_foster_1998_monotony_and_strain(self):
        """Verifica Monotonía > 2.0 en cargas uniformes y < 1.5 con polarización duro/suave."""
        uniforme = phys.calcular_monotonia_y_strain_foster([60, 62, 58, 60, 61, 59, 60])
        self.assertGreater(uniforme["monotonia"], 2.0)
        self.assertTrue(uniforme["alerta"])

        polarizado = phys.calcular_monotonia_y_strain_foster([0, 110, 45, 0, 120, 40, 180])
        self.assertLess(polarizado["monotonia"], 1.5)
        self.assertFalse(polarizado["alerta"])

    def test_plews_hrv_swc_and_cv(self):
        """Verifica detección de fatiga autonómica con ln(rMSSD) 60d SWC y CV% semanal."""
        # 53 días estables alrededor de 70ms, luego 7 días caídos y volátiles
        wellness = [{"hrv": 70.0 + (i % 3), "restingHR": 46, "ctl": 60 + i * 0.1} for i in range(53)]
        wellness += [
            {"hrv": 42.0, "restingHR": 52, "ctl": 66.0},
            {"hrv": 58.0, "restingHR": 50, "ctl": 66.5},
            {"hrv": 38.0, "restingHR": 53, "ctl": 67.0},
            {"hrv": 55.0, "restingHR": 51, "ctl": 67.5},
            {"hrv": 36.0, "restingHR": 54, "ctl": 68.0},
            {"hrv": 48.0, "restingHR": 52, "ctl": 68.5},
            {"hrv": 35.0, "restingHR": 54, "ctl": 69.0},
        ]
        r = phys.calcular_readiness_plews_altini(wellness, ctl=69.0, atl=85.0, tsb=-16.0, sleep_hours=5.5)
        self.assertLess(r["score"], 50)
        self.assertEqual(r["veredicto"], "REST OR Z1")
        self.assertIsNotNone(r["hrv_cv_7d_pct"])

    def test_banister_pmc_projection(self):
        """Verifica las ecuaciones exponenciales recursivas CTL (τ=42) y ATL (τ=7)."""
        hoy = datetime.now().date()
        sesiones = [
            {"fecha": (hoy + timedelta(days=i)).strftime("%Y-%m-%d"), "tss": tss}
            for i, tss in enumerate([0, 90, 50, 100, 0, 140, 160])
        ]
        proy = phys.proyectar_pmc_semanal(ctl_inicial=60.0, atl_inicial=60.0, sesiones=sesiones)
        self.assertGreater(proy["ctl_proyectado"], 60.0)
        self.assertGreater(proy["atl_proyectado"], 60.0)
        self.assertEqual(len(proy["serie_diaria"]), 7)

    def test_bosquet_exponential_taper_phases(self):
        """Verifica diferenciación de Taper Exponencial Fase 1 (8-14d) y Fase 2 (0-7d)."""
        hoy = datetime.now().date()
        r_ok = {"ramp_rate": 2.0, "monotonia_foster": 1.2, "veredicto": "TRAIN HARD"}
        ctx_f1 = phys.calcular_contexto_carga_semanal(70.0, -5.0, r_ok, hoy + timedelta(days=11), "L=1.5h, M=1.5h")
        ctx_f2 = phys.calcular_contexto_carga_semanal(70.0, 2.0, r_ok, hoy + timedelta(days=4), "L=1.5h, M=1.5h")
        self.assertEqual(ctx_f1["fase_taper"], 1)
        self.assertEqual(ctx_f2["fase_taper"], 2)
        self.assertLess(ctx_f2["tss_objetivo_max"], ctx_f1["tss_objetivo_max"])

    def test_true_over_unders_and_zwo_export(self):
        """Verifica que Over-Unders genera bloques alternos reales (105%/90%) y exporta XML .ZWO válido."""
        bloques = phys.generar_estructura_cientifica("Over-Unders Umbral", 75, {"umbral_ftp": 5.5}, ftp=300)
        intervalos = [b for b in bloques if b.get("tipo") == "intervalos"]
        self.assertGreaterEqual(len(intervalos), 2)
        self.assertGreater(intervalos[0]["trabajo_ftp_pct"], 100)
        self.assertEqual(intervalos[0]["recuperacion_ftp_pct"], 90)

        xml_zwo = workout_generator.generar_zwo("Over-Unders", "Test científico", bloques)
        self.assertIn("<workout_file>", xml_zwo)
        self.assertIn("<IntervalsT", xml_zwo)

    def test_scientific_references_complete(self):
        """Verifica que cada protocolo apunta a citas reales con DOI/URL y autores."""
        for proto_id in refs.PROTOCOLOS_EVIDENCIA.keys():
            ev = refs.obtener_evidencia_protocolo(proto_id)
            self.assertGreaterEqual(len(ev["citas"]), 1)
            for c in ev["citas"]:
                self.assertTrue(c["autores"])
                self.assertTrue(c["doi"])
                self.assertTrue(c["url"].startswith("https://"))

    def test_auditar_y_blindar_semana_end_to_end(self):
        """Verifica guardrails completos: Seiler (nunca 2 días duros seguidos), W'bal, nutrición y citas."""
        hoy = phys.hoy_local()
        # Ventana explícita de 3 días hacia adelante para aislar la regla de días consecutivos
        sesiones_propuestas = [
            {"fecha": (hoy + timedelta(days=1)).strftime("%Y-%m-%d"), "tipo_sesion": "Rønnestad 30/15s VO2max", "entorno": "Indoor", "duracion_minutos": 75, "nota_entrenador": "VO2"},
            {"fecha": (hoy + timedelta(days=2)).strftime("%Y-%m-%d"), "tipo_sesion": "Seiler 4x8m VO2max", "entorno": "Indoor", "duracion_minutos": 80, "nota_entrenador": "VO2 consecutivo"},
            {"fecha": (hoy + timedelta(days=3)).strftime("%Y-%m-%d"), "tipo_sesion": "Base Aeróbica Z2 (FatMax)", "entorno": "Outdoor", "duracion_minutos": 120, "nota_entrenador": "Base"},
        ]
        readiness_ok = {"score": 82, "veredicto": "TRAIN HARD", "ramp_rate": 2.0, "monotonia_foster": 1.2}
        ctx = phys.calcular_contexto_carga_semanal(65.0, -4.0, readiness_ok, hoy + timedelta(days=90), "L=2h, M=2h, X=2h, J=2h, V=0h, S=4h, D=4h")
        niveles = {"resistencia_z2": 5.0, "tempo_torque": 4.5, "sweet_spot": 5.0, "umbral_ftp": 5.0, "vo2max": 5.5, "durabilidad_kj": 5.0}

        res, audit = phys.auditar_y_blindar_semana(
            sesiones_raw=sesiones_propuestas,
            ftp=300,
            niveles=niveles,
            readiness=readiness_ok,
            contexto_carga=ctx,
            disponibilidad_str="L=2h, M=2h, X=2h, J=2h, V=0h, S=4h, D=4h",
            cp=294,
            w_prime=20000,
            peso=70.0,
            fecha_min=hoy,
            fecha_max=hoy + timedelta(days=6),
        )
        self.assertEqual(len(res), 3)
        # El segundo día duro consecutivo DEBE convertirse a Z2 FatMax por regla Seiler
        self.assertEqual(res[0]["clase"], "vo2max")
        self.assertEqual(res[1]["clase"], "endurance")
        self.assertTrue(any("48h" in a for a in audit))
        # Cada sesión debe llevar evidencia DOI, nutrición y simulación W'bal factible
        for s in res:
            self.assertTrue(s["w_bal_sim"]["factible"])
            self.assertGreaterEqual(len(s["evidencia"]["citas"]), 1)
            self.assertIn("cho_rango", s["nutricion"])

    def test_rejects_past_days_next_week_and_duplicates(self):
        """
        Regresión: simula sábado (ej. 2026-12-19) donde el LLM propone:
        - Viernes (ayer, pasado) -> debe descartarse
        - Dos entrenamientos distintos para el sábado -> debe quedar solo 1
        - Domingo -> debe conservarse
        - Lunes siguiente (otra semana) -> debe descartarse
        """
        from datetime import date

        sabado = date(2026, 12, 19)
        viernes_ayer = date(2026, 12, 18)
        domingo = date(2026, 12, 20)
        lunes_siguiente = date(2026, 12, 21)

        sesiones_llm = [
            {"fecha": viernes_ayer.strftime("%Y-%m-%d"), "tipo_sesion": "Z2 FatMax", "entorno": "Indoor", "duracion_minutos": 60, "nota_entrenador": "Ayer"},
            {"fecha": sabado.strftime("%Y-%m-%d"), "tipo_sesion": "Sweet Spot Progresivo", "entorno": "Indoor", "duracion_minutos": 75, "nota_entrenador": "Primera"},
            {"fecha": sabado.strftime("%Y-%m-%d"), "tipo_sesion": "Fondo Z2 + Durabilidad", "entorno": "Outdoor", "duracion_minutos": 180, "nota_entrenador": "Duplicada"},
            {"fecha": domingo.strftime("%Y-%m-%d"), "tipo_sesion": "Base Aeróbica Z2 (FatMax)", "entorno": "Outdoor", "duracion_minutos": 150, "nota_entrenador": "Domingo"},
            {"fecha": lunes_siguiente.strftime("%Y-%m-%d"), "tipo_sesion": "Rønnestad 30/15s", "entorno": "Indoor", "duracion_minutos": 60, "nota_entrenador": "Semana siguiente"},
        ]
        readiness_ok = {"score": 80, "veredicto": "TRAIN HARD", "ramp_rate": 2.0, "monotonia_foster": 1.2}
        ctx = phys.calcular_contexto_carga_semanal(65.0, -3.0, readiness_ok, sabado + timedelta(days=90), "L=2h, M=2h, X=2h, J=2h, V=0h, S=5h, D=6h")
        niveles = {"resistencia_z2": 5.0, "tempo_torque": 4.5, "sweet_spot": 5.0, "umbral_ftp": 5.0, "vo2max": 5.0, "durabilidad_kj": 5.0}

        res, audit = phys.auditar_y_blindar_semana(
            sesiones_raw=sesiones_llm,
            ftp=300,
            niveles=niveles,
            readiness=readiness_ok,
            contexto_carga=ctx,
            disponibilidad_str="L=2h, M=2h, X=2h, J=2h, V=0h, S=5h, D=6h",
            fecha_min=sabado,
            fecha_max=domingo,
        )
        fechas_res = [r["fecha"] for r in res]
        self.assertEqual(fechas_res, ["2026-12-19", "2026-12-20"])
        self.assertTrue(any("fecha pasada" in a for a in audit))
        self.assertTrue(any("excede el límite" in a for a in audit))
        self.assertTrue(any("duplicada" in a for a in audit))

    def test_chat_intent_router_never_replans_on_questions(self):
        """Verifica que dudas/consultas jamás activan herramientas de escritura del calendario."""
        consultas = [
            "¿Por qué me has puesto Z2 hoy?",
            "¿Qué estrategia de carbohidratos y sodio sigo el fin de semana?",
            "Tengo una duda sobre el W'bal, ¿cómo funciona?",
            "Audita científicamente mi estado actual (PI, W'bal, Foster y estudios)",
            "¿Crees que debería salir mañana o descansar?",
            "¿Por qué cambiaste mi entrenamiento a Z2?",
            "¿Cómo planificas las semanas de tapering según Bosquet?",
            "¿Qué cadencia llevo en los puertos largos?",
        ]
        for q in consultas:
            self.assertEqual(phys.clasificar_intencion_chat(q), "consulta", f"Debía ser consulta: {q}")

        cambios_semana = [
            "Planifícame la semana según mi bloque activo",
            "Hoy siento las piernas cargadas, adapta mi sesión de hoy",
            "Cámbiame el entreno de mañana a 1 hora de rodillo",
            "Ponme descanso hoy",
            "Quita el entrenamiento del domingo",
            "Replanifica la semana que viene",
            "Sí, cámbiamelo en la agenda",
        ]
        for c in cambios_semana:
            self.assertEqual(phys.clasificar_intencion_chat(c), "planificar_semana", f"Debía ser planificar_semana: {c}")

        cambios_macro = [
            "Estructúrame el plan por bloques para mi objetivo",
            "Quiero añadir un objetivo secundario (carrera B) a la temporada",
            "Crea mi macrociclo para la Quebrantahuesos",
        ]
        for m in cambios_macro:
            self.assertEqual(phys.clasificar_intencion_chat(m), "planificar_macrociclo", f"Debía ser planificar_macrociclo: {m}")

        # Confirmación corta solo activa planificación si la IA lo ofreció explícitamente
        self.assertEqual(
            phys.clasificar_intencion_chat("Sí", "Si quieres que te lo cambie en la Agenda, dímelo y lo actualizo."),
            "planificar_semana",
        )
        self.assertEqual(
            phys.clasificar_intencion_chat("Sí", "La zona 2 estimula la biogénesis mitocondrial."),
            "consulta",
        )

    def test_availability_zero_hours_forces_rest_and_parses_variants(self):
        """Verifica que 0h en disponibilidad convierte en Descanso obligatorio y parsea variantes."""
        from datetime import date

        mapa = phys.parsear_disponibilidad_diaria("L=0h, M=1.5h, X=0h, J=2h, V=0h, S=4h, D=0h (Máx: 7.5h/sem)")
        self.assertEqual(mapa, {0: 0, 1: 90, 2: 0, 3: 120, 4: 0, 5: 240, 6: 0})

        mapa_nombres = phys.parsear_disponibilidad_diaria("Lunes: descanso, Sábado: 3.5h, Domingo: no puedo")
        self.assertEqual(mapa_nombres[0], 0)
        self.assertEqual(mapa_nombres[5], 210)
        self.assertEqual(mapa_nombres[6], 0)

        sabado = date(2026, 12, 19)
        domingo = date(2026, 12, 20)
        sesiones_llm = [
            {"fecha": "2026-12-19", "tipo_sesion": "Fondo Z2", "entorno": "Outdoor", "duracion_minutos": 300, "nota_entrenador": "Largo"},
            {"fecha": "2026-12-20", "tipo_sesion": "Sweet Spot Progresivo", "entorno": "Indoor", "duracion_minutos": 90, "nota_entrenador": "Domingo"},
        ]
        readiness_ok = {"score": 82, "veredicto": "TRAIN HARD", "ramp_rate": 2.0, "monotonia_foster": 1.2}
        ctx = phys.calcular_contexto_carga_semanal(65.0, -3.0, readiness_ok, sabado + timedelta(days=90), "L=0h, M=1.5h, X=0h, J=2h, V=0h, S=4h, D=0h")
        niveles = {"resistencia_z2": 5.0, "tempo_torque": 4.5, "sweet_spot": 5.0, "umbral_ftp": 5.0, "vo2max": 5.0, "durabilidad_kj": 5.0}

        res, audit = phys.auditar_y_blindar_semana(
            sesiones_raw=sesiones_llm,
            ftp=300,
            niveles=niveles,
            readiness=readiness_ok,
            contexto_carga=ctx,
            disponibilidad_str="L=0h, M=1.5h, X=0h, J=2h, V=0h, S=4h, D=0h (Máx: 7.5h/sem)",
            fecha_min=sabado,
            fecha_max=domingo,
        )
        # Sábado recortado de 300m a 240m (4h) y Domingo (0h) forzado a Descanso Total (0m, 0 TSS)
        self.assertEqual(res[0]["duracion_minutos"], 240)
        self.assertEqual(res[1]["duracion_minutos"], 0)
        self.assertEqual(res[1]["tss"], 0)
        self.assertEqual(res[1]["tipo_sesion"], "Descanso Total")
        self.assertEqual(res[1]["entorno"], "Descanso")
        self.assertIsNone(res[1]["bloques"])


if __name__ == "__main__":
    unittest.main()

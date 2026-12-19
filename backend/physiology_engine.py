import math
import re
import statistics
from datetime import datetime, timedelta
from typing import Dict, List, Optional, Tuple


# ============================================================================
# 1. READINESS CIENTÍFICO: PLEWS / ALTINI (60d SWC) + GABBETT ACWR + RAMP RATE
# ============================================================================
def calcular_readiness_plews_altini(
    wellness_60d: List[dict],
    ctl: float,
    atl: float,
    tsb: float,
    sleep_hours: Optional[float] = None,
) -> dict:
    """
    Implementa la metodología validada de Plews et al. (2013) y Marco Altini:
    - Transformación logarítmica ln(rMSSD) para normalizar la distribución de HRV.
    - Línea base personal de 60 días (media y desviación estándar) y banda SWC (±0.5 SD).
    - Comparación de la media móvil de 7 días (ln_rMSSD_7d) y del valor agudo de hoy.
    - Integración con FC en reposo (RHR), ACWR de Gabbett (ATL/CTL) y CTL Ramp Rate.
    """
    acwr = round(atl / max(15.0, ctl), 2) if ctl > 0 else 1.0

    # Extraer series válidas ordenadas cronológicamente
    ln_hrv_series: List[float] = []
    hrv_raw_series: List[float] = []
    rhr_series: List[float] = []
    ctl_series: List[float] = []

    for w in wellness_60d or []:
        if not isinstance(w, dict):
            continue
        hrv_v = w.get("hrv")
        if hrv_v is not None:
            try:
                hv = float(hrv_v)
                if 5.0 <= hv <= 300.0:
                    hrv_raw_series.append(hv)
                    ln_hrv_series.append(math.log(hv))
            except (TypeError, ValueError):
                pass

        rhr_v = w.get("restingHR")
        if rhr_v is not None:
            try:
                rv = float(rhr_v)
                if 30.0 <= rv <= 110.0:
                    rhr_series.append(rv)
            except (TypeError, ValueError):
                pass

        ctl_v = w.get("ctl")
        if ctl_v is not None:
            try:
                ctl_series.append(float(ctl_v))
            except (TypeError, ValueError):
                pass

    # CTL Ramp Rate (cambio de CTL en los últimos 7 días)
    ramp_rate = 0.0
    if len(ctl_series) >= 8:
        ramp_rate = round(ctl_series[-1] - ctl_series[-8], 1)
    elif len(ctl_series) >= 2:
        ramp_rate = round(ctl_series[-1] - ctl_series[0], 1)

    # Cálculo Plews/Altini si tenemos al menos 14 registros de HRV en los últimos 60 días
    usa_hrv = len(ln_hrv_series) >= 14
    hrv_7d = round(statistics.mean(hrv_raw_series[-7:]), 1) if hrv_raw_series else None
    hrv_60d = round(statistics.mean(hrv_raw_series), 1) if hrv_raw_series else None
    rhr_7d = round(statistics.mean(rhr_series[-7:]), 1) if rhr_series else None
    rhr_60d = round(statistics.mean(rhr_series), 1) if rhr_series else None
    hrv_zscore = None
    rhr_zscore = None
    estado_autonomico = "Sin datos HRV (evaluado por carga PMC/ACWR)"

    score = 78.0
    alertas: List[str] = []

    if usa_hrv:
        mu_60 = statistics.mean(ln_hrv_series)
        sd_60 = max(0.03, statistics.stdev(ln_hrv_series))
        swc = 0.5 * sd_60  # Smallest Worthwhile Change (Plews/Altini)

        mu_7 = statistics.mean(ln_hrv_series[-7:])
        hoy_ln = ln_hrv_series[-1]
        hrv_zscore = round((mu_7 - mu_60) / sd_60, 2)
        hoy_z = (hoy_ln - mu_60) / sd_60

        if mu_7 < mu_60 - (1.0 * sd_60):
            score -= 32
            estado_autonomico = "Supresión parasimpática marcada (HRV 7d < -1.0 SD)"
            alertas.append("HRV 7d muy por debajo de tu base de 60 días")
        elif mu_7 < mu_60 - swc:
            score -= 18
            estado_autonomico = "Fatiga autonómica leve (HRV 7d por debajo del SWC)"
            alertas.append("Tendencia HRV por debajo del rango normal (SWC)")
        elif hoy_z < -1.5:
            score -= 15
            estado_autonomico = "Caída aguda de HRV hoy (< -1.5 SD)"
            alertas.append("Caída puntual fuerte de HRV esta mañana")
        elif mu_7 >= mu_60 + swc:
            score += 10
            estado_autonomico = "Supercompensación parasimpática (HRV 7d > +SWC)"
        else:
            score += 5
            estado_autonomico = "Sistema nervioso equilibrado dentro de SWC"

    if len(rhr_series) >= 14:
        rhr_mu_60 = statistics.mean(rhr_series)
        rhr_sd_60 = max(1.0, statistics.stdev(rhr_series))
        rhr_mu_7 = statistics.mean(rhr_series[-7:])
        rhr_zscore = round((rhr_mu_7 - rhr_mu_60) / rhr_sd_60, 2)
        if rhr_zscore > 1.0:
            score -= 14
            alertas.append(f"FC reposo elevada ({rhr_7d} vs base {rhr_60d} bpm)")
        elif rhr_zscore > 0.5:
            score -= 6

    # Factor TSB (Coggan)
    if tsb >= 5:
        score += 10
    elif tsb >= -10:
        score += 3
    elif tsb >= -22:
        score -= 10
    else:
        score -= 24
        alertas.append(f"TSB profundo ({tsb})")

    # Factor ACWR (Gabbett: zona óptima 0.80 - 1.30, peligro > 1.45)
    if acwr > 1.45:
        score -= 20
        alertas.append(f"ACWR elevado ({acwr} > 1.45)")
    elif acwr > 1.30:
        score -= 10
        alertas.append(f"ACWR en alerta ({acwr})")
    elif 0.80 <= acwr <= 1.25:
        score += 4

    # Factor CTL Ramp Rate (seguro <= 6-7 pts/semana)
    if ramp_rate > 8.0:
        score -= 14
        alertas.append(f"Ramp Rate agresivo (+{ramp_rate} CTL/sem)")
    elif ramp_rate > 6.5:
        score -= 6

    # Factor Sueño
    if sleep_hours is not None:
        if sleep_hours >= 7.5:
            score += 6
        elif sleep_hours < 6.0:
            score -= 14
            alertas.append(f"Déficit de sueño ({sleep_hours}h)")

    score_int = int(max(15, min(99, round(score))))
    fuente = "Plews/Altini HRV (60d SWC) + PMC" if usa_hrv else "PMC + ACWR (Gabbett) + Ramp Rate"

    if score_int >= 75:
        veredicto = "TRAIN HARD"
        color = "#10b981"
        mult_carga = 1.0
        consejo = (
            f"Luz verde fisiológica ({score_int}%). {estado_autonomico}. "
            f"TSB {tsb}, ACWR {acwr}, Ramp {ramp_rate:+.1f}. Día óptimo para cumplir las series clave."
        )
    elif score_int >= 48:
        veredicto = "TRAIN MODERATE"
        color = "#f59e0b"
        mult_carga = 0.85
        extra = f" Alertas: {'; '.join(alertas)}." if alertas else ""
        consejo = (
            f"Carga acumulada moderada ({score_int}%). {estado_autonomico}.{extra} "
            f"Prioriza Z2/Tempo controlado evitando picos máximos en Z5/Z6."
        )
    else:
        veredicto = "REST OR Z1"
        color = "#f43f5e"
        mult_carga = 0.55
        extra = f" Motivos: {'; '.join(alertas)}." if alertas else ""
        consejo = (
            f"Alerta de fatiga ({score_int}%). {estado_autonomico}.{extra} "
            f"El cuerpo necesita asimilar carga: cambia hoy a Z1 Regenerativo o descanso total."
        )

    return {
        "score": score_int,
        "veredicto": veredicto,
        "color": color,
        "acwr": acwr,
        "ramp_rate": ramp_rate,
        "fuente": fuente,
        "estado_autonomico": estado_autonomico,
        "hrv_7d": hrv_7d,
        "hrv_60d": hrv_60d,
        "hrv_zscore": hrv_zscore,
        "rhr_7d": rhr_7d,
        "rhr_60d": rhr_60d,
        "rhr_zscore": rhr_zscore,
        "multiplicador_carga": mult_carga,
        "alertas": alertas,
        "consejo": consejo,
    }


# ============================================================================
# 2. ANÁLISIS DE EFICIENCIA AERÓBICA (EF) Y DESACOPLAMIENTO (Pw:Hr - FRIEL)
# ============================================================================
def calcular_eficiencia_aerobica(actividades: list, ftp: int) -> dict:
    """
    Evalúa la calidad de la base aeróbica usando:
    - Eficiencia (EF = NP / HR_media) y su tendencia (últimos 14d vs 15-45d previos).
    - Desacoplamiento aeróbico (Pw:Hr %) en salidas de resistencia Z2 (>75 min).
    """
    ahora = datetime.now()
    ef_reciente: List[float] = []
    ef_previo: List[float] = []
    pw_hr_z2: List[float] = []
    ftp_ref = max(120, int(ftp or 250))

    for a in actividades:
        if not a.start_date_local:
            continue
        dur_min = (a.moving_time or 0) / 60.0
        np_w = a.normalized_power or 0
        hr = a.average_heartrate or 0
        if_val = (np_w / ftp_ref) if np_w > 0 else 0

        ef = getattr(a, "efficiency_factor", None)
        if not ef and np_w > 0 and hr > 80:
            ef = round(np_w / hr, 3)

        if ef and dur_min >= 45:
            dias = (ahora - a.start_date_local).days
            if dias <= 14:
                ef_reciente.append(float(ef))
            elif dias <= 45:
                ef_previo.append(float(ef))

        dec = getattr(a, "decoupling", None)
        if dec is not None and dur_min >= 75 and 0.55 <= if_val <= 0.80:
            try:
                dec_f = float(dec)
                if -5.0 <= dec_f <= 25.0:
                    pw_hr_z2.append(dec_f)
            except (TypeError, ValueError):
                pass

    ef_actual = round(statistics.mean(ef_reciente), 2) if ef_reciente else (
        round(statistics.mean(ef_previo), 2) if ef_previo else None
    )
    ef_tendencia_pct = None
    if ef_reciente and ef_previo:
        base_ef = statistics.mean(ef_previo)
        if base_ef > 0:
            ef_tendencia_pct = round(((statistics.mean(ef_reciente) - base_ef) / base_ef) * 100.0, 1)

    decoupling_medio = round(statistics.mean(pw_hr_z2), 1) if pw_hr_z2 else None

    if decoupling_medio is None:
        estado_base = "Sin datos suficientes de Pw:Hr en fondos >75 min"
    elif decoupling_medio <= 5.0:
        estado_base = f"Base aeróbica sólida (Pw:Hr medio {decoupling_medio}% <= 5%): listo para progresar en Umbral/VO2max"
    elif decoupling_medio <= 7.5:
        estado_base = f"Base en consolidación (Pw:Hr {decoupling_medio}%): mantener volumen Z2 estable"
    else:
        estado_base = f"Deriva cardíaca alta (Pw:Hr {decoupling_medio}% > 7.5%): priorizar Z2 FatMax y nutrición/hidratación"

    return {
        "ef_actual": ef_actual,
        "ef_tendencia_pct": ef_tendencia_pct,
        "desacoplamiento_z2_pct": decoupling_medio,
        "muestras_z2": len(pw_hr_z2),
        "estado_base_aerobica": estado_base,
    }


# ============================================================================
# 3. CÁLCULO MATEMÁTICO EXACTO DE BLOQUES (COGGAN NP / IF / TSS / kJ)
# ============================================================================
def calcular_metricas_exactas_bloques(estructura: Optional[List[dict]], ftp: int) -> dict:
    """Calcula NP (4ª potencia), IF, TSS, kJ y duración exacta directamente desde los bloques."""
    if not estructura:
        return {"duracion_min": 0, "np": 0, "if_val": 0.0, "tss": 0, "kj": 0}

    ftp_ref = max(120, int(ftp or 250))
    total_min = 0.0
    suma_w4 = 0.0
    total_kj = 0.0

    for b in estructura:
        if b.get("tipo") == "intervalos":
            reps = int(b.get("repeticiones", 1))
            t_trab = float(b.get("trabajo_min", 0))
            w_trab = ftp_ref * (float(b.get("trabajo_ftp_pct", 90)) / 100.0)
            t_rec = float(b.get("recuperacion_min", 0))
            w_rec = ftp_ref * (float(b.get("recuperacion_ftp_pct", 55)) / 100.0)

            d_trab = reps * t_trab
            d_rec = reps * t_rec
            total_min += d_trab + d_rec
            suma_w4 += (w_trab ** 4) * d_trab + (w_rec ** 4) * d_rec
            total_kj += (w_trab * d_trab * 60.0 + w_rec * d_rec * 60.0) / 1000.0
        else:
            d = float(b.get("duracion_min", 0))
            w = ftp_ref * (float(b.get("ftp_pct", 68)) / 100.0)
            total_min += d
            suma_w4 += (w ** 4) * d
            total_kj += (w * d * 60.0) / 1000.0

    if total_min <= 0:
        return {"duracion_min": 0, "np": 0, "if_val": 0.0, "tss": 0, "kj": 0}

    np_val = round((suma_w4 / total_min) ** 0.25)
    if_val = round(np_val / ftp_ref, 2)
    tss_val = round((total_min / 60.0) * (if_val ** 2) * 100.0)

    return {
        "duracion_min": round(total_min),
        "np": np_val,
        "if_val": if_val,
        "tss": tss_val,
        "kj": round(total_kj),
    }


# ============================================================================
# 4. GENERADOR PROGRESIVO DE BLOQUES CALIBRADO POR NIVEL FISIOLÓGICO (1.0 - 9.5)
# ============================================================================
def clasificar_intensidad_sesion(tipo_sesion: str, duracion_min: int) -> str:
    """Clasifica una sesión en: 'rest', 'recovery', 'endurance', 'tempo', 'threshold', 'vo2max'."""
    if duracion_min <= 0:
        return "rest"
    t = (tipo_sesion or "").lower()
    if "descanso" in t or "rest" in t:
        return "rest"
    if any(k in t for k in ["recupera", "regenera", "soltura", "z1"]):
        return "recovery"
    if any(k in t for k in ["vo2", "hiit", "seiler", "30/15", "ronnestad", "rønnestad", "4x8", "anaer", "sprint"]):
        return "vo2max"
    if any(k in t for k in ["umbral", "threshold", "ftp", "over", "under", "sweet", "ss", "durabilidad"]):
        return "threshold"
    if any(k in t for k in ["torque", "fuerza", "tempo", "z3", "progresivo", "surge", "cadencia", "drill", "activacion", "opener"]):
        return "tempo"
    return "endurance"


def generar_estructura_cientifica(
    tipo_sesion: str,
    duracion_total: int,
    niveles: Optional[dict] = None,
) -> Optional[List[dict]]:
    """
    Construye bloques fisiológicos exactos aplicando sobrecarga progresiva de Tiempo en Zona (TiZ)
    en función de los niveles reales del ciclista (1.0 a 9.5).
    """
    dur = int(duracion_total or 0)
    if dur <= 0 or "descanso" in (tipo_sesion or "").lower():
        return None

    niveles = niveles or {}
    lvl_ss = float(niveles.get("sweet_spot", 4.5))
    lvl_ftp = float(niveles.get("umbral_ftp", 4.2))
    lvl_vo2 = float(niveles.get("vo2max", 3.8))
    lvl_torque = float(niveles.get("tempo_torque", 4.5))

    texto = (tipo_sesion or "").lower()
    cal = min(20, max(10, round(dur * 0.14)))
    enf = min(15, max(8, round(dur * 0.10)))
    cuerpo = max(15, dur - cal - enf)

    # 1. Activación / Openers pre-competición (Tapering)
    if any(k in texto for k in ["opener", "activacion", "activación", "taper"]):
        reps = 4 if cuerpo >= 25 else 3
        usado = reps * 4
        resto_z2 = max(5, cuerpo - usado)
        return _cuadrar_duracion([
            {"tipo": "continuo", "etiqueta": "Calentamiento suave Z1/Z2", "duracion_min": cal, "ftp_pct": 58, "cadencia": "90 rpm"},
            {"tipo": "intervalos", "etiqueta": "Openers Neuromusculares", "repeticiones": reps, "trabajo_min": 1, "trabajo_ftp_pct": 108, "trabajo_cadencia": "100 rpm", "recuperacion_min": 3, "recuperacion_ftp_pct": 55},
            {"tipo": "continuo", "etiqueta": "Soltura aeróbica Z2", "duracion_min": resto_z2, "ftp_pct": 64, "cadencia": "92 rpm"},
            {"tipo": "continuo", "etiqueta": "Enfriamiento Z1", "duracion_min": enf, "ftp_pct": 50, "cadencia": "85 rpm"},
        ], dur)

    # 2. Micro-intervalos Rønnestad 30/15s (calibrado por nivel VO2max)
    if any(k in texto for k in ["30/15", "ronnestad", "rønnestad", "micro"]):
        reps_bloque = 10 if lvl_vo2 < 5.0 else (12 if lvl_vo2 < 7.0 else 13)
        n_bloques = 2 if cuerpo >= 36 else 1
        bloques = [
            {"tipo": "continuo", "etiqueta": "Calentamiento progresivo + 2 aceleraciones", "duracion_min": cal, "ftp_pct": 62, "cadencia": "90 rpm"},
        ]
        for idx in range(n_bloques):
            bloques.append({
                "tipo": "intervalos",
                "etiqueta": f"Rønnestad 30/15s Bloque {idx + 1}",
                "repeticiones": reps_bloque,
                "trabajo_min": 0.5,
                "trabajo_ftp_pct": 120,
                "trabajo_cadencia": "100-105 rpm",
                "recuperacion_min": 0.25,
                "recuperacion_ftp_pct": 52,
            })
            if idx < n_bloques - 1:
                bloques.append({"tipo": "continuo", "etiqueta": "Recuperación entre series Z1", "duracion_min": 6, "ftp_pct": 52, "cadencia": "85 rpm"})
        bloques.append({"tipo": "continuo", "etiqueta": "Base aeróbica Z2 complementaria", "duracion_min": 10, "ftp_pct": 65, "cadencia": "90 rpm"})
        bloques.append({"tipo": "continuo", "etiqueta": "Enfriamiento Z1", "duracion_min": enf, "ftp_pct": 50, "cadencia": "85 rpm"})
        return _cuadrar_duracion(bloques, dur)

    # 3. Seiler 4x8m o VO2max clásico (progresión por nivel VO2max)
    if any(k in texto for k in ["vo2", "hiit", "seiler", "4x8", "series"]):
        es_seiler = "seiler" in texto or "4x8" in texto or lvl_vo2 >= 6.0
        if es_seiler and cuerpo >= 48:
            reps = 4 if cuerpo >= 48 else 3
            trab_m = 6 if lvl_vo2 < 5.5 else 8
            rec_m = 4
            pct_t = 107
            etiqueta = f"Protocolo Seiler ({reps}x{trab_m}m)"
        else:
            reps = 4 if lvl_vo2 < 5.0 else (5 if cuerpo >= 42 else 4)
            trab_m = 3 if lvl_vo2 < 4.0 else 4
            rec_m = trab_m
            pct_t = 112 if trab_m == 4 else 115
            etiqueta = f"Capacidad Aeróbica VO2max ({reps}x{trab_m}m)"

        bloques = [
            {"tipo": "continuo", "etiqueta": "Calentamiento progresivo Z2", "duracion_min": cal, "ftp_pct": 62, "cadencia": "90 rpm"},
            {"tipo": "intervalos", "etiqueta": etiqueta, "repeticiones": reps, "trabajo_min": trab_m, "trabajo_ftp_pct": pct_t, "trabajo_cadencia": "95-102 rpm", "recuperacion_min": rec_m, "recuperacion_ftp_pct": 52},
            {"tipo": "continuo", "etiqueta": "Rodaje aeróbico Z2", "duracion_min": 10, "ftp_pct": 66, "cadencia": "90 rpm"},
            {"tipo": "continuo", "etiqueta": "Enfriamiento regenerativo Z1", "duracion_min": enf, "ftp_pct": 50, "cadencia": "85 rpm"},
        ]
        return _cuadrar_duracion(bloques, dur)

    # 4. Durabilidad en pre-fatiga (tirada larga Z2 + bloque Sweet Spot/Umbral al final)
    if "durabilidad" in texto and dur >= 120:
        z2_previo = max(60, round(cuerpo * 0.65))
        trab_m = 12 if lvl_ss < 5.5 else 15
        reps = 2 if (cuerpo - z2_previo) < 35 else 3
        return _cuadrar_duracion([
            {"tipo": "continuo", "etiqueta": "Calentamiento progresivo", "duracion_min": cal, "ftp_pct": 60, "cadencia": "90 rpm"},
            {"tipo": "continuo", "etiqueta": "Pre-fatiga aeróbica Z2 (FatMax)", "duracion_min": z2_previo, "ftp_pct": 68, "cadencia": "90 rpm"},
            {"tipo": "intervalos", "etiqueta": "Durabilidad en Fatiga (Sweet Spot)", "repeticiones": reps, "trabajo_min": trab_m, "trabajo_ftp_pct": 90, "trabajo_cadencia": "85-90 rpm", "recuperacion_min": 5, "recuperacion_ftp_pct": 58},
            {"tipo": "continuo", "etiqueta": "Vuelta a la calma Z1", "duracion_min": enf, "ftp_pct": 50, "cadencia": "85 rpm"},
        ], dur)

    # 5. Over-Unders / Umbral FTP (progresión por nivel FTP)
    if any(k in texto for k in ["over", "under", "umbral", "threshold", "ftp"]):
        es_ou = "over" in texto or "under" in texto
        reps = 3 if (cuerpo >= 42 and lvl_ftp >= 4.5) else 2
        trab_m = 10 if lvl_ftp < 4.5 else (12 if lvl_ftp < 6.5 else 15)
        trab_m = min(trab_m, max(8, (cuerpo // reps) - 5))
        pct_t = 100 if es_ou else 98
        return _cuadrar_duracion([
            {"tipo": "continuo", "etiqueta": "Calentamiento progresivo Z2", "duracion_min": cal, "ftp_pct": 64, "cadencia": "90 rpm"},
            {"tipo": "intervalos", "etiqueta": "Over-Unders Aclaramiento Lactato" if es_ou else "Cruceros en Umbral (FTP)", "repeticiones": reps, "trabajo_min": trab_m, "trabajo_ftp_pct": pct_t, "trabajo_cadencia": "90-95 rpm", "recuperacion_min": 5, "recuperacion_ftp_pct": 55},
            {"tipo": "continuo", "etiqueta": "Base aeróbica Z2", "duracion_min": 10, "ftp_pct": 66, "cadencia": "90 rpm"},
            {"tipo": "continuo", "etiqueta": "Enfriamiento Z1", "duracion_min": enf, "ftp_pct": 50, "cadencia": "85 rpm"},
        ], dur)

    # 6. Fuerza-Resistencia / Torque (60-65 rpm en Z3/SS)
    if any(k in texto for k in ["fuerza", "torque", "baja cadencia"]):
        reps = 4 if lvl_torque >= 5.0 else 3
        trab_m = 6 if lvl_torque < 4.5 else (8 if lvl_torque < 6.5 else 10)
        return _cuadrar_duracion([
            {"tipo": "continuo", "etiqueta": "Calentamiento progresivo Z2", "duracion_min": cal, "ftp_pct": 60, "cadencia": "92 rpm"},
            {"tipo": "intervalos", "etiqueta": "Torque Específico Baja Cadencia", "repeticiones": reps, "trabajo_min": trab_m, "trabajo_ftp_pct": 85, "trabajo_cadencia": "60-65 rpm", "recuperacion_min": 4, "recuperacion_ftp_pct": 55},
            {"tipo": "continuo", "etiqueta": "Transferencia aeróbica Z2 ágil", "duracion_min": 15, "ftp_pct": 68, "cadencia": "92-95 rpm"},
            {"tipo": "continuo", "etiqueta": "Enfriamiento Z1", "duracion_min": enf, "ftp_pct": 50, "cadencia": "85 rpm"},
        ], dur)

    # 7. Sweet Spot / Tempo Z3 (progresión TiZ según lvl_ss)
    if any(k in texto for k in ["sweet", "ss", "tempo", "z3", "progresivo", "surge"]):
        es_tempo = "tempo" in texto or "z3" in texto or "surge" in texto
        pct_t = 83 if es_tempo else 90
        reps = 3 if (cuerpo >= 45 and lvl_ss >= 4.5) else 2
        trab_m = 12 if lvl_ss < 5.0 else (15 if lvl_ss < 7.0 else 20)
        trab_m = min(trab_m, max(8, (cuerpo // reps) - 4))
        return _cuadrar_duracion([
            {"tipo": "continuo", "etiqueta": "Calentamiento progresivo", "duracion_min": cal, "ftp_pct": 62, "cadencia": "90 rpm"},
            {"tipo": "intervalos", "etiqueta": "Tempo Sostenido Z3" if es_tempo else "Sweet Spot Progresivo (88-93%)", "repeticiones": reps, "trabajo_min": trab_m, "trabajo_ftp_pct": pct_t, "trabajo_cadencia": "88-92 rpm", "recuperacion_min": 4, "recuperacion_ftp_pct": 56},
            {"tipo": "continuo", "etiqueta": "Base aeróbica Z2", "duracion_min": 12, "ftp_pct": 68, "cadencia": "90 rpm"},
            {"tipo": "continuo", "etiqueta": "Enfriamiento suave Z1", "duracion_min": enf, "ftp_pct": 50, "cadencia": "85 rpm"},
        ], dur)

    # 8. Drills de Cadencia / Eficiencia Neuromuscular
    if any(k in texto for k in ["cadencia", "drill", "sprint"]):
        reps = 5 if cuerpo >= 45 else 4
        return _cuadrar_duracion([
            {"tipo": "continuo", "etiqueta": "Calentamiento progresivo", "duracion_min": cal, "ftp_pct": 58, "cadencia": "90 rpm"},
            {"tipo": "intervalos", "etiqueta": "Drills de Cadencia Alta (Eficiencia)", "repeticiones": reps, "trabajo_min": 4, "trabajo_ftp_pct": 70, "trabajo_cadencia": "102-108 rpm", "recuperacion_min": 4, "recuperacion_ftp_pct": 62},
            {"tipo": "continuo", "etiqueta": "Base aeróbica Z2 (FatMax)", "duracion_min": 20, "ftp_pct": 68, "cadencia": "90 rpm"},
            {"tipo": "continuo", "etiqueta": "Enfriamiento suave Z1", "duracion_min": enf, "ftp_pct": 50, "cadencia": "85 rpm"},
        ], dur)

    # 9. Recuperación Activa / Z1
    if any(k in texto for k in ["recupera", "regenera", "soltura", "z1"]):
        return _cuadrar_duracion([
            {"tipo": "continuo", "etiqueta": "Activación suave Z1", "duracion_min": cal, "ftp_pct": 48, "cadencia": "90 rpm"},
            {"tipo": "continuo", "etiqueta": "Rodaje regenerativo oxigenación", "duracion_min": cuerpo, "ftp_pct": 54, "cadencia": "92-95 rpm"},
            {"tipo": "continuo", "etiqueta": "Soltar piernas", "duracion_min": enf, "ftp_pct": 46, "cadencia": "85 rpm"},
        ], dur)

    # 10. Base Aeróbica Z2 / FatMax (Iñigo San Millán: 65-72% FTP estable)
    return _cuadrar_duracion([
        {"tipo": "continuo", "etiqueta": "Calentamiento progresivo", "duracion_min": cal, "ftp_pct": 58, "cadencia": "90 rpm"},
        {"tipo": "continuo", "etiqueta": "Base aeróbica continua Z2 (FatMax)", "duracion_min": cuerpo, "ftp_pct": 68, "cadencia": "90-94 rpm"},
        {"tipo": "continuo", "etiqueta": "Enfriamiento regenerativo", "duracion_min": enf, "ftp_pct": 50, "cadencia": "85 rpm"},
    ], dur)


def _cuadrar_duracion(bloques: List[dict], duracion_objetivo: int) -> List[dict]:
    """Ajusta el bloque Z2/continuo principal para que la suma de bloques coincida exactamente con duracion_objetivo."""
    total = sum(
        b["duracion_min"] if b["tipo"] == "continuo"
        else b["repeticiones"] * (b["trabajo_min"] + b["recuperacion_min"])
        for b in bloques
    )
    diff = round(duracion_objetivo - total)
    if diff == 0:
        return bloques

    # Preferimos ajustar un bloque Z2/continuo intermedio (no calentamiento/enfriamiento si hay alternativa)
    candidatos = [b for b in bloques if b["tipo"] == "continuo" and "calentamiento" not in b["etiqueta"].lower() and "enfriamiento" not in b["etiqueta"].lower()]
    if not candidatos:
        candidatos = [b for b in bloques if b["tipo"] == "continuo"]

    if candidatos:
        target = max(candidatos, key=lambda x: x["duracion_min"])
        if target["duracion_min"] + diff >= 5:
            target["duracion_min"] += diff
        elif target["duracion_min"] + diff <= 0 and len(bloques) > 2:
            # Si sobra tiempo negativo y ese bloque era solo relleno, lo eliminamos y reajustamos
            bloques.remove(target)
            return _cuadrar_duracion(bloques, duracion_objetivo)
        else:
            target["duracion_min"] = 5
    elif diff > 0:
        bloques.insert(1, {"tipo": "continuo", "etiqueta": "Rodaje Z2 complementario", "duracion_min": diff, "ftp_pct": 66, "cadencia": "90 rpm"})

    return bloques


# ============================================================================
# 5. GUARDRAILS FISIOLÓGICOS Y AUDITORÍA SEMANAL (SEILER / GABBETT / MUJIKA)
# ============================================================================
def parsear_disponibilidad_diaria(texto_disp: Optional[str]) -> Dict[int, int]:
    """
    Convierte un resumen como 'L=2h, M=2h, X=2h, J=2h, V=0h, S=5h, D=6h' en minutos máximos
    indexados por weekday (0=Lunes ... 6=Domingo).
    """
    if not texto_disp:
        return {}
    mapa_letras = {"L": 0, "M": 1, "X": 2, "J": 3, "V": 4, "S": 5, "D": 6}
    resultado: Dict[int, int] = {}
    for letra, val_str in re.findall(r"\b([LMXJVSD])\s*=\s*(\d+(?:\.\d+)?)\s*h", texto_disp.upper()):
        resultado[mapa_letras[letra]] = int(round(float(val_str) * 60))
    return resultado


def calcular_contexto_carga_semanal(
    ctl: float,
    tsb: float,
    readiness: dict,
    fecha_meta_a: Optional[datetime.date],
    disponibilidad_str: Optional[str],
) -> dict:
    """Calcula el corredor seguro de TSS semanal, si toca descarga o Taper (Mujika & Padilla)."""
    hoy = datetime.now().date()
    dias_meta = (fecha_meta_a - hoy).days if fecha_meta_a else None
    es_taper = dias_meta is not None and 0 <= dias_meta <= 14

    acwr = readiness.get("acwr", 1.0)
    ramp = readiness.get("ramp_rate", 0.0)
    es_descarga = (
        not es_taper and (
            tsb < -22.0
            or acwr > 1.42
            or ramp > 7.5
            or readiness.get("veredicto") == "REST OR Z1"
        )
    )

    disp_map = parsear_disponibilidad_diaria(disponibilidad_str)
    horas_sem_disp = sum(disp_map.values()) / 60.0 if disp_map else 10.0

    # TSS base semanal equivalente al CTL actual (CTL * 7)
    tss_base_ctl = ctl * 7.0 if ctl >= 20 else horas_sem_disp * 52.0

    if es_taper:
        # Mujika & Padilla (2003): recorte 40-50% volumen/carga manteniendo intensidad corta
        tss_min = round(tss_base_ctl * 0.48)
        tss_max = round(tss_base_ctl * 0.65)
        max_dias_calidad = 2
        fase_regla = f"TAPER PRE-OBJETIVO (faltan {dias_meta} días): recorte de carga al 55% con activaciones cortas."
    elif es_descarga:
        tss_min = round(tss_base_ctl * 0.60)
        tss_max = round(tss_base_ctl * 0.78)
        max_dias_calidad = 1
        fase_regla = "SEMANA DE DESCARGA / ASIMILACIÓN (fatiga elevada): reducción de TSS al 70% para supercompensación."
    else:
        # Carga progresiva segura (+3 a +6 CTL/sem equivale aprox a 1.05x - 1.15x CTL*7)
        tss_min = round(tss_base_ctl * 0.95)
        tss_max = round(tss_base_ctl * 1.16)
        max_dias_calidad = 2 if horas_sem_disp < 10 else 3
        fase_regla = "SEMANA DE CARGA PRODUCTIVA: progresión segura (+3 a +6 CTL/sem) respetando regla duro/suave."

    return {
        "dias_para_objetivo_a": dias_meta,
        "es_taper": es_taper,
        "es_semana_descarga": es_descarga,
        "tss_objetivo_min": max(150, tss_min),
        "tss_objetivo_max": max(240, tss_max),
        "max_dias_calidad": max_dias_calidad,
        "horas_semanales_disponibles": round(horas_sem_disp, 1),
        "fase_regla": fase_regla,
    }


def auditar_y_blindar_semana(
    sesiones_raw: List[dict],
    ftp: int,
    niveles: dict,
    readiness: dict,
    contexto_carga: dict,
    disponibilidad_str: Optional[str],
    eficiencia: Optional[dict] = None,
) -> Tuple[List[dict], List[str]]:
    """
    Audita las sesiones propuestas por el LLM y aplica las reglas de fisiología deportiva:
    1. Topes horarios L-D reales del usuario.
    2. Semáforo Readiness de hoy (si hoy es REST OR Z1, rebaja intensidad).
    3. Regla Seiler: nunca 3 días duros seguidos ni más de `max_dias_calidad` por semana.
    4. Regla Taper / Descarga: convierte excesos en Z2 o Openers.
    5. Generación exacta de bloques calibrados y cálculo matemático real de TSS/NP/IF.
    6. Techo seguro de TSS semanal para evitar sobreentrenamiento.
    """
    hoy_str = datetime.now().strftime("%Y-%m-%d")
    disp_map = parsear_disponibilidad_diaria(disponibilidad_str)
    max_calidad = contexto_carga["max_dias_calidad"]
    es_taper = contexto_carga["es_taper"]
    es_descarga = contexto_carga["es_semana_descarga"]
    veredicto_hoy = readiness.get("veredicto", "TRAIN HARD")
    dec_z2 = (eficiencia or {}).get("desacoplamiento_z2_pct")

    sesiones_ordenadas = sorted(sesiones_raw, key=lambda x: x.get("fecha", ""))
    resultado: List[dict] = []
    auditoria: List[str] = []

    consecutivos_duros = 0
    total_duros = 0

    for s in sesiones_ordenadas:
        fecha_str = s["fecha"].strip()
        fecha_obj = datetime.strptime(fecha_str, "%Y-%m-%d").date()
        wd = fecha_obj.weekday()

        dur = int(s.get("duracion_minutos", 0))
        tipo = str(s.get("tipo_sesion", "Descanso" if dur == 0 else "Base Aeróbica Z2")).strip()
        entorno = str(s.get("entorno", "Indoor" if dur <= 120 else "Outdoor")).strip()
        nota = str(s.get("nota_entrenador") or "").strip()

        # 1. Respetar tope diario de disponibilidad si está configurado
        if wd in disp_map:
            tope_min = disp_map[wd]
            if tope_min == 0 and dur > 0:
                auditoria.append(f"{fecha_str}: ajustado a Descanso por tu disponibilidad (0h).")
                dur = 0
                tipo = "Descanso Total"
            elif dur > tope_min:
                auditoria.append(f"{fecha_str}: duración recortada de {dur}m a {tope_min}m por tope diario.")
                dur = tope_min

        clase = clasificar_intensidad_sesion(tipo, dur)
        es_dura = clase in ("vo2max", "threshold")

        # 2. Protección Readiness hoy (Plews/Altini)
        if fecha_str == hoy_str and veredicto_hoy == "REST OR Z1" and es_dura:
            auditoria.append(f"{fecha_str} (Hoy): intensidad rebajada a Z1/Z2 por Readiness en alerta ({readiness['score']}%).")
            dur = min(dur, 60)
            tipo = "Z1/Z2 Regenerativo (Protección Readiness)"
            clase = "recovery"
            es_dura = False
            nota = f"[Readiness {readiness['score']}%] Rebajado a regenerativo para proteger el sistema nervioso. {nota}".strip()

        # 3. Protección Tapering (Mujika & Padilla)
        if es_taper and clase in ("vo2max", "threshold") and dur > 75:
            auditoria.append(f"{fecha_str}: adaptado a formato Taper (máx 65m con Openers cortos).")
            dur = min(dur, 65)
            tipo = "Activación Taper + Openers Neuromusculares"
            clase = "tempo"
            es_dura = False

        # 4. Protección Semana de Descarga o Deriva Aeróbica Alta
        if es_descarga and es_dura and total_duros >= 1:
            auditoria.append(f"{fecha_str}: convertido a Z2 FatMax (semana de descarga/asimilación).")
            tipo = "Base Aeróbica Z2 (Asimilación)"
            dur = min(dur, 90)
            clase = "endurance"
            es_dura = False

        # 5. Regla Seiler: nunca 2-3 días duros consecutivos ni superar el cupo semanal
        if es_dura:
            if consecutivos_duros >= 2 or total_duros >= max_calidad:
                auditoria.append(f"{fecha_str}: '{tipo}' convertido a Z2 FatMax para respetar recuperación 48h y reparto 80/20.")
                tipo = "Base Aeróbica Z2 (FatMax)"
                clase = "endurance"
                es_dura = False
                consecutivos_duros = 0
            else:
                consecutivos_duros += 1
                total_duros += 1
        else:
            consecutivos_duros = 0

        # Si el desacoplamiento Z2 es muy alto (>7.5%), evitamos VO2max puro y priorizamos eficiencia Z2/Tempo
        if dec_z2 is not None and dec_z2 > 7.5 and clase == "vo2max" and total_duros > 1:
            auditoria.append(f"{fecha_str}: sustituido VO2max por Tempo/Z2 debido a deriva cardíaca Pw:Hr={dec_z2}%.")
            tipo = "Base Aeróbica Z2 + Tempo Controlado"
            clase = "tempo"

        # 6. Construir bloques calibrados por progresión y calcular TSS/NP/IF matemáticos exactos
        bloques = generar_estructura_cientifica(tipo, dur, niveles) if dur > 0 else None
        metricas = calcular_metricas_exactas_bloques(bloques, ftp)

        resultado.append({
            "fecha": fecha_str,
            "fecha_obj": fecha_obj,
            "tipo_sesion": tipo,
            "entorno": entorno,
            "duracion_minutos": metricas["duracion_min"] if dur > 0 else 0,
            "tss": metricas["tss"],
            "np": metricas["np"],
            "if_val": metricas["if_val"],
            "kj": metricas["kj"],
            "nota_entrenador": nota or "Sesión calibrada a tus zonas Coggan y nivel de progresión.",
            "bloques": bloques,
            "clase": clase,
        })

    # 7. Techo global de TSS semanal (Gabbett Safe Ramp Rate)
    # Escalado proporcional al número de días planificados en esta semana
    factor_dias = max(0.35, min(1.0, len(resultado) / 7.0))
    techo_tss = round(contexto_carga["tss_objetivo_max"] * factor_dias)
    tss_total = sum(r["tss"] for r in resultado)

    if tss_total > techo_tss * 1.15 and tss_total > 0:
        ratio_reduccion = techo_tss / float(tss_total)
        auditoria.append(
            f"Techo seguro Ramp Rate aplicado: TSS semanal ajustado de {tss_total} a ~{techo_tss} TSS para evitar sobreentrenamiento."
        )
        for r in resultado:
            if r["duracion_minutos"] >= 60:
                nueva_dur = max(45, int(round((r["duracion_minutos"] * ratio_reduccion) / 5.0) * 5))
                r["duracion_minutos"] = nueva_dur
                r["bloques"] = generar_estructura_cientifica(r["tipo_sesion"], nueva_dur, niveles)
                m_new = calcular_metricas_exactas_bloques(r["bloques"], ftp)
                r["tss"] = m_new["tss"]
                r["np"] = m_new["np"]
                r["if_val"] = m_new["if_val"]
                r["kj"] = m_new["kj"]

    if not auditoria:
        auditoria.append("Plan validado 100%: cumple reparto Seiler, recuperación entre días clave y techo seguro de TSS.")

    return resultado, auditoria


# ============================================================================
# 6. AUDITORÍA POST-ENTRENO DE ACTIVIDAD REALIZADA (VI, EF, Pw:Hr, CUMPLIMIENTO)
# ============================================================================
def analizar_ejecucion_actividad(act, sesion_planeada, ftp: int) -> dict:
    """Evalúa objetivamente una salida real contra el estándar fisiológico y la sesión programada."""
    ftp_ref = max(120, int(ftp or 250))
    dur_min = round((act.moving_time or 0) / 60)
    np_w = int(act.normalized_power or 0)
    ap_w = int(getattr(act, "average_watts", None) or 0)
    hr = int(act.average_heartrate or 0)
    tss = int(round(act.tss or 0))
    if_val = round(np_w / ftp_ref, 2) if np_w > 0 else 0.0
    vi = round(getattr(act, "variability_index", None) or (np_w / ap_w if ap_w > 0 else 1.0), 2)
    ef = round(getattr(act, "efficiency_factor", None) or (np_w / hr if hr > 70 and np_w > 0 else 0.0), 2)
    dec = getattr(act, "decoupling", None)
    kj = int(round(getattr(act, "work_kj", None) or ((np_w * (act.moving_time or 0)) / 1000.0)))

    observaciones: List[str] = []
    if vi > 1.12:
        observaciones.append(f"Pacing muy irregular (VI={vi}): muchos picos y bajones de potencia; intenta pedalear más constante en llano y subidas.")
    elif vi <= 1.05 and np_w > 0:
        observaciones.append(f"Excelente control de pacing (VI={vi}): entrega de potencia muy limpia y constante.")

    if dec is not None:
        if dec <= 5.0:
            observaciones.append(f"Desacoplamiento aeróbico óptimo (Pw:Hr={round(dec, 1)}% <= 5%): tu sistema cardiovascular sostuvo la potencia sin deriva.")
        else:
            observaciones.append(f"Deriva aeróbica detectada (Pw:Hr={round(dec, 1)}% > 5%): posible fatiga residual, calor o falta de carbohidratos/hidratación.")

    cumplimiento_pct = None
    if sesion_planeada and (sesion_planeada.tss_planeado or 0) > 0:
        cumplimiento_pct = round((tss / float(sesion_planeada.tss_planeado)) * 100)
        if 85 <= cumplimiento_pct <= 115:
            observaciones.append(f"Cumplimiento exacto del plan ({cumplimiento_pct}% del TSS objetivo: {tss}/{sesion_planeada.tss_planeado} TSS).")
        elif cumplimiento_pct > 115:
            observaciones.append(f"Sobrecarga respecto al plan ({cumplimiento_pct}%: {tss} vs {sesion_planeada.tss_planeado} TSS). Vigila la recuperación de mañana.")
        else:
            observaciones.append(f"Sesión más ligera que lo planificado ({cumplimiento_pct}%: {tss} vs {sesion_planeada.tss_planeado} TSS).")

    return {
        "actividad_id": str(act.id),
        "nombre": act.name,
        "duracion_min": dur_min,
        "tss": tss,
        "np": np_w,
        "if_val": if_val,
        "vi": vi,
        "ef": ef,
        "decoupling_pct": round(dec, 1) if dec is not None else None,
        "kj": kj,
        "cumplimiento_pct": cumplimiento_pct,
        "observaciones": observaciones,
    }
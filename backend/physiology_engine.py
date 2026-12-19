import math
import os
import re
import statistics
from datetime import date, datetime, timedelta, timezone
from typing import Dict, List, Optional, Tuple
try:
    from zoneinfo import ZoneInfo
except ImportError:
    ZoneInfo = None  # type: ignore

import scientific_references as refs


def ahora_local() -> datetime:
    """Devuelve la fecha/hora local del atleta (por defecto Europe/Madrid) como datetime naive consistente."""
    tz_name = os.getenv("APP_TIMEZONE", "Europe/Madrid")
    if ZoneInfo is not None:
        try:
            return datetime.now(ZoneInfo(tz_name)).replace(tzinfo=None)
        except Exception:
            pass
    return datetime.now(timezone(timedelta(hours=1))).replace(tzinfo=None)


def hoy_local() -> date:
    """Devuelve la fecha local de hoy (evita desfases UTC de Render frente a España)."""
    return ahora_local().date()


# ============================================================================
# 0. MONOTONÍA Y STRAIN DE FOSTER (1998) — DOI: 10.1097/00005768-199807000-00023
# ============================================================================
def calcular_monotonia_y_strain_foster(cargas_diarias_7d: Optional[List[float]]) -> dict:
    """
    Calcula Monotonía y Strain semanales según Carl Foster (1998):
    - Monotonía = Media(carga diaria 7d) / Desviación Estándar(carga diaria 7d)
    - Strain = Carga Total Semanal × Monotonía
    Valores de Monotonía > 2.0 indican baja polarización duro/suave y mayor riesgo
    de sobrealcance no funcional o infección respiratoria.
    """
    if not cargas_diarias_7d:
        return {
            "carga_semanal_tss": 0,
            "monotonia": None,
            "strain": None,
            "estado": "Sin historial diario de 7 días",
            "alerta": False,
        }

    ventana = [max(0.0, float(x or 0.0)) for x in cargas_diarias_7d[-7:]]
    while len(ventana) < 7:
        ventana.insert(0, 0.0)

    total = sum(ventana)
    if total <= 1.0:
        return {
            "carga_semanal_tss": 0,
            "monotonia": 0.0,
            "strain": 0,
            "estado": "Descanso completo (sin carga semanal)",
            "alerta": False,
        }

    media = statistics.mean(ventana)
    sd = statistics.stdev(ventana) if len(ventana) >= 2 else 0.0
    # Evitar explosión numérica si todos los días son idénticos
    monotonia = round(media / max(10.0, sd), 2)
    strain = round(total * monotonia)

    if monotonia > 2.0 and total >= 220:
        estado = f"Alta ({monotonia} > 2.0): falta contraste duro/suave (riesgo sobrealcance — Foster 1998)"
        alerta = True
    elif monotonia > 1.5:
        estado = f"Moderada ({monotonia}): margen para separar más días suaves y días clave"
        alerta = False
    else:
        estado = f"Óptima ({monotonia} ≤ 1.5): excelente contraste entre carga y recuperación"
        alerta = False

    return {
        "carga_semanal_tss": round(total),
        "monotonia": monotonia,
        "strain": strain,
        "estado": estado,
        "alerta": alerta,
    }


# ============================================================================
# 1. READINESS CIENTÍFICO: PLEWS/ALTINI (60d SWC + CV%) + FOSTER + PMC
# ============================================================================
def calcular_readiness_plews_altini(
    wellness_60d: List[dict],
    ctl: float,
    atl: float,
    tsb: float,
    sleep_hours: Optional[float] = None,
    tss_diarios_7d: Optional[List[float]] = None,
) -> dict:
    """
    Implementa la metodología validada de Plews et al. (2013, Sports Med & IJSPP),
    Marco Altini, Foster (1998) y el marco crítico de Impellizzeri et al. (2020):
    - Transformación logarítmica ln(rMSSD) y banda personal SWC (±0.5 SD de 60d).
    - Media móvil de 7 días y Coeficiente de Variación semanal (lnRMSSD CV%).
    - Frecuencia cardíaca en reposo (RHR 7d vs 60d).
    - Monotonía y Strain semanales de Foster (1998).
    - CTL Ramp Rate absoluto + TSB (Banister/Coggan).
    - ACWR (ATL/CTL) mostrado como contexto descriptivo con advertencia de acoplamiento
      matemático (Impellizzeri et al., 2020), nunca como predictor aislado.
    """
    acwr = round(atl / max(15.0, ctl), 2) if ctl > 0 else 1.0
    foster = calcular_monotonia_y_strain_foster(tss_diarios_7d)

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

    # CTL Ramp Rate (cambio neto de CTL en los últimos 7 días)
    ramp_rate = 0.0
    if len(ctl_series) >= 8:
        ramp_rate = round(ctl_series[-1] - ctl_series[-8], 1)
    elif len(ctl_series) >= 2:
        ramp_rate = round(ctl_series[-1] - ctl_series[0], 1)

    usa_hrv = len(ln_hrv_series) >= 14
    hrv_7d = round(statistics.mean(hrv_raw_series[-7:]), 1) if hrv_raw_series else None
    hrv_60d = round(statistics.mean(hrv_raw_series), 1) if hrv_raw_series else None
    rhr_7d = round(statistics.mean(rhr_series[-7:]), 1) if rhr_series else None
    rhr_60d = round(statistics.mean(rhr_series), 1) if rhr_series else None
    hrv_zscore = None
    hrv_cv_7d_pct = None
    rhr_zscore = None
    estado_autonomico = "Sin datos HRV suficientes (evaluado por PMC + Ramp Rate + Foster)"

    score = 78.0
    alertas: List[str] = []

    if len(ln_hrv_series) >= 4:
        ventana_ln = ln_hrv_series[-7:]
        mu_v = statistics.mean(ventana_ln)
        if mu_v > 0:
            hrv_cv_7d_pct = round((statistics.stdev(ventana_ln) / mu_v) * 100.0, 1)

    if usa_hrv:
        mu_60 = statistics.mean(ln_hrv_series)
        sd_60 = max(0.03, statistics.stdev(ln_hrv_series))
        swc = 0.5 * sd_60

        mu_7 = statistics.mean(ln_hrv_series[-7:])
        hoy_ln = ln_hrv_series[-1]
        hrv_zscore = round((mu_7 - mu_60) / sd_60, 2)
        hoy_z = (hoy_ln - mu_60) / sd_60

        if mu_7 < mu_60 - (1.0 * sd_60):
            score -= 32
            estado_autonomico = "Supresión parasimpática marcada (lnRMSSD 7d < -1.0 SD)"
            alertas.append("HRV 7d muy por debajo de tu base de 60 días (Plews 2013)")
        elif mu_7 < mu_60 - swc:
            score -= 18
            estado_autonomico = "Fatiga autonómica leve (lnRMSSD 7d < -SWC)"
            alertas.append("Tendencia HRV por debajo de la banda normal (SWC ±0.5 SD)")
        elif hoy_z < -1.5:
            score -= 15
            estado_autonomico = "Caída aguda de HRV hoy (< -1.5 SD)"
            alertas.append("Caída puntual marcada de HRV esta mañana")
        elif mu_7 >= mu_60 + swc:
            score += 10
            estado_autonomico = "Supercompensación parasimpática (lnRMSSD 7d > +SWC)"
        else:
            score += 5
            estado_autonomico = "Sistema nervioso autónomo equilibrado dentro de SWC"

        # Plews et al. (2013 IJSPP): CV% elevado junto a tendencia negativa indica inestabilidad autonómica
        if hrv_cv_7d_pct is not None and hrv_cv_7d_pct > 7.5 and (hrv_zscore or 0) < 0:
            score -= 10
            alertas.append(f"Inestabilidad autonómica (lnRMSSD CV={hrv_cv_7d_pct}% > 7.5%)")
        elif hrv_cv_7d_pct is not None and hrv_cv_7d_pct <= 4.5 and (hrv_zscore or 0) >= 0:
            score += 3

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

    # Factor TSB (Banister / Coggan)
    if tsb >= 5:
        score += 10
    elif tsb >= -10:
        score += 3
    elif tsb >= -22:
        score -= 10
    else:
        score -= 24
        alertas.append(f"TSB profundo ({tsb})")

    # Factor CTL Ramp Rate (progresión crónica segura <= 5-7 pts CTL/semana)
    if ramp_rate > 8.0:
        score -= 16
        alertas.append(f"Ramp Rate agresivo (+{ramp_rate} CTL/sem)")
    elif ramp_rate > 6.5:
        score -= 8
        alertas.append(f"Ramp Rate exigente (+{ramp_rate} CTL/sem)")

    # Factor Monotonía de Foster (1998)
    if foster["alerta"]:
        score -= 9
        alertas.append(f"Monotonía alta ({foster['monotonia']} > 2.0 — Foster 1998)")

    # Ratio ATL/CTL (contexto descriptivo; ponderación moderada por crítica de Impellizzeri et al. 2020)
    if acwr > 1.50 and ctl >= 25:
        score -= 12
        alertas.append(f"Repunte agudo ATL/CTL ({acwr}; evaluar junto a Ramp Rate y HRV)")
    elif acwr > 1.35 and ctl >= 25:
        score -= 5

    # Factor Sueño
    if sleep_hours is not None:
        if sleep_hours >= 7.5:
            score += 6
        elif sleep_hours < 6.0:
            score -= 14
            alertas.append(f"Déficit de sueño ({sleep_hours}h)")

    score_int = int(max(15, min(99, round(score))))
    fuente = "Plews/Altini HRV (60d SWC + CV%) + Foster + PMC" if usa_hrv else "Banister PMC + Ramp Rate + Foster Monotony"

    if score_int >= 75:
        veredicto = "TRAIN HARD"
        color = "#10b981"
        mult_carga = 1.0
        consejo = (
            f"Buenas sensaciones fisiológicas ({score_int}%). {estado_autonomico}. "
            "Hoy es un buen día para afrontar las series clave con calidad."
        )
    elif score_int >= 48:
        veredicto = "TRAIN MODERATE"
        color = "#f59e0b"
        mult_carga = 0.85
        extra = f" Ojo con: {'; '.join(alertas)}." if alertas else ""
        consejo = (
            f"Fatiga acumulada moderada ({score_int}%).{extra} "
            "Mejor priorizar rodaje aeróbico Z2 o Tempo controlado sin forzar picos máximos."
        )
    else:
        veredicto = "REST OR Z1"
        color = "#f43f5e"
        mult_carga = 0.55
        extra = f" Motivos: {'; '.join(alertas)}." if alertas else ""
        consejo = (
            f"Tu cuerpo pide recuperación ({score_int}%).{extra} "
            "Cambia la sesión de hoy a rodaje regenerativo muy suave (Z1) o descanso total."
        )

    return {
        "score": score_int,
        "veredicto": veredicto,
        "color": color,
        "acwr": acwr,
        "acwr_nota": "Ratio descriptivo ATL/CTL; según Impellizzeri et al. (2020) no predice lesiones por sí solo y se interpreta junto a Ramp Rate, Monotonía y HRV.",
        "ramp_rate": ramp_rate,
        "fuente": fuente,
        "estado_autonomico": estado_autonomico,
        "hrv_7d": hrv_7d,
        "hrv_60d": hrv_60d,
        "hrv_zscore": hrv_zscore,
        "hrv_cv_7d_pct": hrv_cv_7d_pct,
        "rhr_7d": rhr_7d,
        "rhr_60d": rhr_60d,
        "rhr_zscore": rhr_zscore,
        "monotonia_foster": foster["monotonia"],
        "strain_foster": foster["strain"],
        "monotonia_estado": foster["estado"],
        "multiplicador_carga": mult_carga,
        "alertas": alertas,
        "consejo": consejo,
    }


# ============================================================================
# 2. DISTRIBUCIÓN DE INTENSIDAD (SEILER 3 ZONAS) + POLARIZATION INDEX (TREFF 2019)
# ============================================================================
def calcular_polarization_index_treff(z1_pct: float, z2_pct: float, z3_pct: float) -> dict:
    """
    Calcula el Polarization-Index (PI) de Treff et al. (2019, Front Physiol 10:707):
        PI = log10( (Z1 / Z2) * Z3 * 100 )
    donde Z1, Z2, Z3 son proporciones [0..1] del tiempo total en el modelo de 3 zonas
    fisiológicas (Z1 < LT1, Z2 entre LT1 y LT2, Z3 > LT2).
    PI > 2.00 a.U. (con Z1 > Z3 > Z2) define objetivamente una TID polarizada.
    """
    total = max(1e-6, z1_pct + z2_pct + z3_pct)
    f1 = max(0.0, z1_pct / total)
    f2 = max(0.0, z2_pct / total)
    f3 = max(0.0, z3_pct / total)

    if f3 <= 0.001 or f3 > f1:
        pi = 0.0
    else:
        val = (f1 / max(0.01, f2)) * f3 * 100.0
        pi = round(math.log10(max(1.0, val)), 2)

    if pi > 2.0 and f1 > f3 and f3 > f2:
        modelo = "Polarizado (PI > 2.0 — Seiler/Treff)"
    elif f1 >= 0.68 and f2 >= f3:
        modelo = "Piramidal Científico"
    elif f2 >= 0.28:
        modelo = "Umbral / Zona Gris (revisar polarización)"
    else:
        modelo = "Mixto / En Transición"

    return {
        "polarization_index": pi,
        "es_polarizado": bool(pi > 2.0 and f1 > f3 and f3 > f2),
        "modelo": modelo,
    }


def extraer_tid_real_actividades(actividades: list, ftp: int) -> dict:
    """
    Calcula la Distribución de Intensidad (TID) de los últimos entrenamientos usando
    tiempo real por zona (`zone_times_json` de Intervals.icu) cuando existe, mapeado al
    modelo fisiológico de 3 zonas de Seiler:
      - Seiler Z1 (<LT1): Coggan Z1 + Z2
      - Seiler Z2 (LT1–LT2): Coggan Z3 + Z4
      - Seiler Z3 (>LT2): Coggan Z5 + Z6 + Z7
    Fallback transparente a clasificación por IF cuando no hay `zone_times_json`.
    """
    import json

    ftp_ref = max(120, int(ftp or 250))
    s_z1 = 0.0
    s_z2 = 0.0
    s_z3 = 0.0
    usando_tiz_real = 0

    for a in actividades or []:
        zt_raw = getattr(a, "zone_times_json", None)
        zt = None
        if zt_raw:
            try:
                parsed = json.loads(zt_raw) if isinstance(zt_raw, str) else zt_raw
                if isinstance(parsed, list) and len(parsed) >= 5:
                    zt = [float(v.get("secs", 0) if isinstance(v, dict) else (v or 0)) for v in parsed]
            except Exception:
                zt = None

        if zt and sum(zt) > 60:
            usando_tiz_real += 1
            s_z1 += sum(zt[:2])
            s_z2 += sum(zt[2:4])
            s_z3 += sum(zt[4:])
        else:
            dur_s = float(a.moving_time or 0)
            np_act = float(a.normalized_power or (ftp_ref * 0.66))
            if_act = np_act / ftp_ref
            if if_act < 0.76:
                s_z1 += dur_s
            elif if_act <= 0.96:
                s_z1 += dur_s * 0.55
                s_z2 += dur_s * 0.45
            else:
                s_z1 += dur_s * 0.45
                s_z2 += dur_s * 0.25
                s_z3 += dur_s * 0.30

    total_s = max(1.0, s_z1 + s_z2 + s_z3)
    z1_pct = round((s_z1 / total_s) * 100)
    z2_pct = round((s_z2 / total_s) * 100)
    z3_pct = max(0, 100 - z1_pct - z2_pct)

    pi_info = calcular_polarization_index_treff(z1_pct, z2_pct, z3_pct)
    fuente = (
        f"Tiempo real en zona (Intervals.icu, {usando_tiz_real}/{len(actividades or [])} salidas)"
        if usando_tiz_real > 0
        else "Estimación por IF medio (pulsa Sync ICU para importar TiZ real)"
    )

    return {
        "z1_z2_pct": z1_pct,
        "z3_z4_pct": z2_pct,
        "z5_pct": z3_pct,
        "polarization_index": pi_info["polarization_index"],
        "es_polarizado": pi_info["es_polarizado"],
        "modelo": pi_info["modelo"],
        "fuente_tid": fuente,
    }


# ============================================================================
# 3. EFICIENCIA AERÓBICA (EF), Pw:Hr Y DURABILIDAD NORMALIZADA EN kJ/kg
#    (Maunder et al. 2021 & Mateo-March et al. 2024)
# ============================================================================
def calcular_eficiencia_aerobica(actividades: list, ftp: int, peso: float = 70.0) -> dict:
    """
    Evalúa la calidad de la base aeróbica y la durabilidad fisiológica:
    - Eficiencia (EF = NP / HR_media) y tendencia (14d vs 15-45d previos).
    - Desacoplamiento aeróbico (Pw:Hr %) en salidas de resistencia Z2 (>75 min).
    - Durabilidad normalizada al peso corporal en kJ/kg (Maunder 2021; Mateo-March 2024).
    """
    ahora = ahora_local()
    ef_reciente: List[float] = []
    ef_previo: List[float] = []
    pw_hr_z2: List[float] = []
    pw_hr_fatigado: List[float] = []
    kj_kg_list: List[float] = []
    ftp_ref = max(120, int(ftp or 250))
    peso_ref = max(42.0, float(peso or 70.0))

    for a in actividades or []:
        if not a.start_date_local:
            continue
        dur_min = (a.moving_time or 0) / 60.0
        np_w = a.normalized_power or 0
        ap_w = getattr(a, "average_watts", None) or np_w
        hr = a.average_heartrate or 0
        if_val = (np_w / ftp_ref) if np_w > 0 else 0
        kj = getattr(a, "work_kj", None) or ((ap_w * (a.moving_time or 0)) / 1000.0)
        kj_kg = round(kj / peso_ref, 1) if kj > 0 else 0.0
        if kj_kg > 0:
            kj_kg_list.append(kj_kg)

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
        if dec is not None and dur_min >= 75 and 0.55 <= if_val <= 0.82:
            try:
                dec_f = float(dec)
                if -5.0 <= dec_f <= 25.0:
                    pw_hr_z2.append(dec_f)
                    if kj_kg >= 18.0:
                        pw_hr_fatigado.append(dec_f)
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
    decoupling_fatigado = round(statistics.mean(pw_hr_fatigado), 1) if pw_hr_fatigado else None
    max_kj_kg = round(max(kj_kg_list), 1) if kj_kg_list else 0.0
    salidas_20_kj_kg = sum(1 for x in kj_kg_list if x >= 20.0)
    salidas_30_kj_kg = sum(1 for x in kj_kg_list if x >= 30.0)

    if decoupling_medio is None:
        estado_base = "Sin muestras suficientes de Pw:Hr en fondos >75 min"
    elif decoupling_medio <= 5.0:
        estado_base = f"Base aeróbica sólida (Pw:Hr {decoupling_medio}% ≤ 5%): listo para progresar en Umbral/VO2max"
    elif decoupling_medio <= 7.5:
        estado_base = f"Base en consolidación (Pw:Hr {decoupling_medio}%): mantener volumen Z2 FatMax estable"
    else:
        estado_base = f"Deriva cardíaca alta (Pw:Hr {decoupling_medio}% > 7.5%): priorizar Z2 (<LT1) y nutrición/hidratación"

    if max_kj_kg >= 35.0:
        durabilidad_resumen = f"Durabilidad Alta (máx {max_kj_kg} kJ/kg, {salidas_30_kj_kg} salidas ≥30 kJ/kg — Maunder/Mateo-March)"
    elif max_kj_kg >= 22.0:
        durabilidad_resumen = f"Durabilidad Intermedia (máx {max_kj_kg} kJ/kg, {salidas_20_kj_kg} salidas ≥20 kJ/kg)"
    else:
        durabilidad_resumen = f"Durabilidad en construcción (máx {max_kj_kg} kJ/kg; aumentar fondos progresivos)"

    return {
        "ef_actual": ef_actual,
        "ef_tendencia_pct": ef_tendencia_pct,
        "desacoplamiento_z2_pct": decoupling_medio,
        "desacoplamiento_fatigado_pct": decoupling_fatigado,
        "muestras_z2": len(pw_hr_z2),
        "max_kj_kg": max_kj_kg,
        "salidas_20_kj_kg": salidas_20_kj_kg,
        "salidas_30_kj_kg": salidas_30_kj_kg,
        "durabilidad_resumen": durabilidad_resumen,
        "estado_base_aerobica": estado_base,
    }


# ============================================================================
# 4. MODELO DE POTENCIA CRÍTICA (CP / W') Y FENOTIPO COGGAN
#    (Monod & Scherrer 1965 / Morton 1996 / Allen & Coggan)
# ============================================================================
def analizar_perfil_potencia_cp(
    power_curve: Optional[dict],
    ftp: int,
    peso: float,
    w_prime_usuario: Optional[int] = None,
) -> dict:
    """
    Estima o lee Potencia Crítica (CP), reserva anaeróbica W' (Julios) y perfil de
    fenotipo de potencia (5s, 1m, 5m, 20m en W/kg) a partir de la curva MMP de Intervals.icu.
    Si no hay curva MMP, estima parámetros fisiológicos conservadores desde FTP y peso.
    """
    ftp_ref = max(120, int(ftp or 250))
    peso_ref = max(42.0, float(peso or 70.0))

    cp_est = round(ftp_ref * 0.98)
    w_prime_est = int(w_prime_usuario) if (w_prime_usuario and w_prime_usuario >= 5000) else round(peso_ref * 280)
    fuente_cp = "Estimado desde FTP/peso (sincroniza Intervals.icu para curva MMP real)"
    mmp_w: Dict[str, Optional[int]] = {"5s": None, "1m": None, "5m": None, "20m": None}
    mmp_wkg: Dict[str, Optional[float]] = {"5s": None, "1m": None, "5m": None, "20m": None}

    if isinstance(power_curve, dict):
        if power_curve.get("cp") and float(power_curve["cp"]) > 100:
            cp_est = round(float(power_curve["cp"]))
            fuente_cp = "Curva MMP 42d Intervals.icu (Modelo CP/W')"
        if power_curve.get("w_prime") and float(power_curve["w_prime"]) >= 5000:
            w_prime_est = round(float(power_curve["w_prime"]))

        secs = power_curve.get("secs") or []
        watts = power_curve.get("watts") or []
        if secs and watts and len(secs) == len(watts):
            mapa = {int(s): float(w) for s, w in zip(secs, watts) if w and float(w) > 0}

            def buscar_cercano(target_s: int, tol: int = 5) -> Optional[int]:
                if target_s in mapa:
                    return round(mapa[target_s])
                cand = [s for s in mapa.keys() if abs(s - target_s) <= tol]
                if cand:
                    return round(mapa[min(cand, key=lambda x: abs(x - target_s))])
                return None

            mmp_w["5s"] = buscar_cercano(5, 1)
            mmp_w["1m"] = buscar_cercano(60, 2)
            mmp_w["5m"] = buscar_cercano(300, 10)
            mmp_w["20m"] = buscar_cercano(1200, 30)

            for k, val in mmp_w.items():
                if val:
                    mmp_wkg[k] = round(val / peso_ref, 2)

            # Ajuste lineal Trabajo-Tiempo Monod & Scherrer: W(t) = CP*t + W' usando 3m–20m si faltó CP
            if not power_curve.get("cp"):
                puntos = [(t, mapa[t] * t) for t in (180, 300, 720, 1200) if t in mapa]
                if len(puntos) >= 2:
                    t_mean = statistics.mean(p[0] for p in puntos)
                    w_mean = statistics.mean(p[1] for p in puntos)
                    num = sum((t - t_mean) * (w - w_mean) for t, w in puntos)
                    den = sum((t - t_mean) ** 2 for t, _ in puntos)
                    if den > 0:
                        slope_cp = num / den
                        intercept_wp = w_mean - slope_cp * t_mean
                        if 100 < slope_cp < 600 and 5000 <= intercept_wp <= 45000:
                            cp_est = round(slope_cp)
                            w_prime_est = round(intercept_wp)
                            fuente_cp = "Ajuste Lineal 2-Parámetros Monod-Scherrer (MMP 3–20m)"

    # Fenotipo de potencia relativo a referencias Allen & Coggan
    fenotipo = "All-Rounder Aeróbico"
    limitante = "Construcción equilibrada de FTP y durabilidad"
    if mmp_wkg["5s"] and mmp_wkg["5m"] and mmp_wkg["20m"]:
        idx_sprint = mmp_wkg["5s"] / 15.0
        idx_vo2 = mmp_wkg["5m"] / 5.0
        idx_ftp = mmp_wkg["20m"] / 4.2
        if idx_sprint > max(idx_vo2, idx_ftp) + 0.12:
            fenotipo = "Sprinter / Puncheur Explosivo"
            limitante = "Sostenibilidad aeróbica (Z2 FatMax + Umbral/TTE)"
        elif idx_vo2 > idx_ftp + 0.10:
            fenotipo = "Perseguidor / Clasicómano (Alto VO2max)"
            limitante = "Utilización fraccional (Sweet Spot / Umbral FTP)"
        elif idx_ftp >= idx_vo2:
            fenotipo = "Escalador / Contrarrelojista (Diésel)"
            limitante = "Techo aeróbico VO2max (bloques Rønnestad 30/15s o Seiler 4×8m)"

    return {
        "cp_w": cp_est,
        "w_prime_j": w_prime_est,
        "w_prime_kj": round(w_prime_est / 1000.0, 1),
        "w_prime_j_kg": round(w_prime_est / peso_ref, 1),
        "fuente_cp": fuente_cp,
        "mmp_watts": mmp_w,
        "mmp_wkg": mmp_wkg,
        "fenotipo": fenotipo,
        "limitante_principal": limitante,
    }


# ============================================================================
# 5. MOTOR BIOENERGÉTICO 1Hz: COGGAN NP (30s) + GOLDENCHEETAH W'bal DIFERENCIAL
# ============================================================================
def simular_serie_potencia_bloques(estructura: Optional[List[dict]], ftp: int) -> List[float]:
    """Expande los bloques estructurados a una serie de potencia 1 Hz (vatios por segundo)."""
    if not estructura:
        return []

    ftp_ref = max(120, int(ftp or 250))
    serie: List[float] = []

    for b in estructura:
        if b.get("tipo") == "intervalos":
            reps = max(1, int(b.get("repeticiones", 1)))
            s_trab = max(1, round(float(b.get("trabajo_min", 0)) * 60))
            w_trab = ftp_ref * (float(b.get("trabajo_ftp_pct", 90)) / 100.0)
            s_rec = max(0, round(float(b.get("recuperacion_min", 0)) * 60))
            w_rec = ftp_ref * (float(b.get("recuperacion_ftp_pct", 55)) / 100.0)
            for _ in range(reps):
                serie.extend([w_trab] * s_trab)
                if s_rec > 0:
                    serie.extend([w_rec] * s_rec)
        else:
            s_dur = max(1, round(float(b.get("duracion_min", 0)) * 60))
            w = ftp_ref * (float(b.get("ftp_pct", 68)) / 100.0)
            serie.extend([w] * s_dur)

    return serie


def calcular_metricas_exactas_bloques(
    estructura: Optional[List[dict]],
    ftp: int,
    peso: float = 70.0,
) -> dict:
    """
    Calcula métricas exactas según estándar GoldenCheetah / Coggan (1 Hz):
    - NP: media móvil exacta de 30 segundos elevada a la 4ª potencia y raíz 4ª.
    - AP: potencia media mecánica real.
    - VI: NP / AP.
    - IF: NP / FTP.
    - TSS: (dur_s * NP * IF) / (FTP * 3600) * 100.
    - kJ: trabajo mecánico real (sum(watts) / 1000) y kJ/kg.
    - Tiempo exacto en las 3 zonas de Seiler (Z1 <76%, Z2 76-105%, Z3 >105%).
    """
    if not estructura:
        return {
            "duracion_min": 0,
            "ap": 0,
            "np": 0,
            "vi": 1.0,
            "if_val": 0.0,
            "tss": 0,
            "kj": 0,
            "kj_kg": 0.0,
            "seiler_z1_min": 0.0,
            "seiler_z2_min": 0.0,
            "seiler_z3_min": 0.0,
        }

    ftp_ref = max(120, int(ftp or 250))
    peso_ref = max(42.0, float(peso or 70.0))
    serie = simular_serie_potencia_bloques(estructura, ftp_ref)
    n = len(serie)
    if n == 0:
        return {
            "duracion_min": 0,
            "ap": 0,
            "np": 0,
            "vi": 1.0,
            "if_val": 0.0,
            "tss": 0,
            "kj": 0,
            "kj_kg": 0.0,
            "seiler_z1_min": 0.0,
            "seiler_z2_min": 0.0,
            "seiler_z3_min": 0.0,
        }

    total_j = sum(serie)
    ap_val = total_j / n

    # Media móvil exacta de 30 segundos con sumas prefijas O(N) (estándar Coggan / GoldenCheetah)
    if n >= 30:
        pref = [0.0] * (n + 1)
        acc = 0.0
        for i, p in enumerate(serie):
            acc += p
            pref[i + 1] = acc
        suma_r4 = 0.0
        ventanas = n - 29
        for i in range(29, n):
            r30 = (pref[i + 1] - pref[i - 29]) / 30.0
            suma_r4 += r30 ** 4
        np_exact = (suma_r4 / ventanas) ** 0.25
    else:
        np_exact = (sum(p ** 4 for p in serie) / n) ** 0.25

    if_exact = np_exact / ftp_ref
    tss_exact = (n * np_exact * if_exact) / (ftp_ref * 3600.0) * 100.0
    vi_val = round(np_exact / max(1.0, ap_val), 2)
    kj_val = total_j / 1000.0

    # Tiempo en 3 zonas fisiológicas de Seiler
    lim_lt1 = ftp_ref * 0.755
    lim_lt2 = ftp_ref * 1.055
    s1 = sum(1 for p in serie if p <= lim_lt1)
    s3 = sum(1 for p in serie if p > lim_lt2)
    s2 = n - s1 - s3

    return {
        "duracion_min": round(n / 60.0),
        "ap": round(ap_val),
        "np": round(np_exact),
        "vi": vi_val,
        "if_val": round(if_exact, 2),
        "tss": round(tss_exact),
        "kj": round(kj_val),
        "kj_kg": round(kj_val / peso_ref, 1),
        "seiler_z1_min": round(s1 / 60.0, 1),
        "seiler_z2_min": round(s2 / 60.0, 1),
        "seiler_z3_min": round(s3 / 60.0, 1),
    }


def simular_w_prime_bal(
    estructura: Optional[List[dict]],
    ftp: int,
    cp: Optional[int] = None,
    w_prime: Optional[int] = None,
    peso: float = 70.0,
) -> dict:
    """
    Simula W'bal segundo a segundo mediante la ecuación diferencial Froncioni/Clarke
    implementada en GoldenCheetah (`WPrime.cpp`, basado en Skiba et al. 2015,
    DOI: 10.1123/ijspp.2013-0471):
      - Si P(t) > CP:  W'bal(t) = W'bal(t-1) - (P(t) - CP)
      - Si P(t) <= CP: W'bal(t) = W'bal(t-1) + (CP - P(t)) * (W' - W'bal(t-1)) / W'
    Valida si la sesión es fisiológicamente completable sin vaciar W' (<0 J).
    """
    ftp_ref = max(120, int(ftp or 250))
    cp_val = float(cp) if (cp and cp > 100) else round(ftp_ref * 0.98)
    wp_val = float(w_prime) if (w_prime and w_prime >= 5000) else float(round(max(42.0, peso or 70.0) * 280))

    if not estructura:
        return {
            "cp_w": round(cp_val),
            "w_prime_j": round(wp_val),
            "min_w_bal_j": round(wp_val),
            "min_w_bal_pct": 100.0,
            "max_depletion_pct": 0.0,
            "tiempo_sobre_cp_s": 0,
            "factible": True,
            "veredicto": "Sin gasto anaeróbico (100% aeróbico / descanso)",
        }

    serie = simular_serie_potencia_bloques(estructura, ftp_ref)
    w_bal = wp_val
    min_w_bal = wp_val
    sobre_cp_s = 0

    for p in serie:
        if p > cp_val:
            sobre_cp_s += 1
            w_bal -= (p - cp_val)
        else:
            w_bal += (cp_val - p) * (wp_val - w_bal) / wp_val
            if w_bal > wp_val:
                w_bal = wp_val
        if w_bal < min_w_bal:
            min_w_bal = w_bal

    min_pct = round((min_w_bal / wp_val) * 100.0, 1)
    max_dep = round(max(0.0, 100.0 - min_pct), 1)

    if min_pct < 5.0:
        factible = False
        veredicto = f"Excede reserva anaeróbica W' (mín {min_pct}%): riesgo alto de fallo antes de completar las series"
    elif min_pct < 25.0:
        factible = True
        veredicto = f"Estímulo severo óptimo (vacía {max_dep}% de W', mínimo restante {min_pct}%)"
    elif max_dep >= 10.0:
        factible = True
        veredicto = f"Estímulo controlado sobre CP (vacía {max_dep}% de W', mínimo restante {min_pct}%)"
    else:
        factible = True
        veredicto = f"Sesión predominantemente aeróbica (W'bal mínimo {min_pct}%)"

    return {
        "cp_w": round(cp_val),
        "w_prime_j": round(wp_val),
        "min_w_bal_j": round(max(0.0, min_w_bal)),
        "min_w_bal_pct": max(0.0, min_pct),
        "max_depletion_pct": min(100.0, max_dep),
        "tiempo_sobre_cp_s": sobre_cp_s,
        "factible": factible,
        "veredicto": veredicto,
    }


# ============================================================================
# 6. NUTRICIÓN CIENTÍFICA (JEUKENDRUP 2014 + PODLOGAR 2022 + THOMAS/ACSM 2016)
# ============================================================================
def calcular_nutricion_cientifica(
    duracion_min: int,
    if_val: float,
    kj: int,
    peso: float = 70.0,
) -> dict:
    """
    Prescripción nutricional intra y post-entrenamiento basada en:
    - Jeukendrup (2014, Sports Med, DOI 10.1007/s40279-014-0148-z)
    - Podlogar et al. (2022, EJAP, DOI 10.1007/s00421-022-05019-w)
    - Thomas, Erdman & Burke (2016, ACSM/AND/DC, DOI 10.1016/j.jand.2015.12.006)
    """
    dur = int(duracion_min or 0)
    peso_ref = max(42.0, float(peso or 70.0))
    kj_kg = round((kj or 0) / peso_ref, 1)

    if dur <= 0:
        return {
            "cho_g_h": 0,
            "cho_rango": "0 g/h",
            "cho_total_g": 0,
            "ratio_cho": "Alimentación diaria equilibrada",
            "hidratacion_ml_h": "Hidratación libre",
            "sodio_mg_h": 0,
            "post_cho_g": 0,
            "post_proteina_g": round(peso_ref * 0.35),
            "resumen": "Día de reposición de glucógeno y síntesis muscular (1.6–2.0 g/kg proteína diaria).",
        }

    horas = dur / 60.0
    if dur <= 45 and if_val < 0.85:
        cho_g_h = 0
        cho_rango = "0–15 g/h (Agua + Sales)"
        ratio = "No requiere CHO exógeno (Jeukendrup 2014)"
        hidr = "500 ml/h"
        sodio = 400
    elif dur <= 75:
        cho_g_h = 35 if if_val >= 0.85 else 25
        cho_rango = "30–45 g/h" if if_val >= 0.85 else "20–30 g/h (o enjuague bucal)"
        ratio = "Glucosa / Maltodextrina simple"
        hidr = "550–650 ml/h"
        sodio = 500
    elif dur <= 120:
        cho_g_h = 60 if if_val >= 0.78 else 45
        cho_rango = "60 g/h" if if_val >= 0.78 else "40–55 g/h"
        ratio = "Glucosa/Maltodextrina o 2:1"
        hidr = "650–750 ml/h"
        sodio = 600
    elif dur <= 155:
        cho_g_h = 75 if if_val >= 0.75 else 60
        cho_rango = "60–80 g/h"
        ratio = "Multitransportables 2:1 o 1:0.8"
        hidr = "700–800 ml/h"
        sodio = 650
    else:
        cho_g_h = 90
        cho_rango = "80–90 g/h (hasta 100–120 g/h en Gut Training)"
        ratio = "Ratio 1:0.8 Maltodextrina:Fructosa (Podlogar 2022)"
        hidr = "750–900 ml/h"
        sodio = 750

    cho_total = round(cho_g_h * horas)
    alta_deplecion = kj_kg >= 16.0 or if_val >= 0.86 or dur >= 120
    post_cho_g = round(peso_ref * (1.1 if alta_deplecion else 0.7))
    post_prot_g = round(peso_ref * 0.35)

    return {
        "cho_g_h": cho_g_h,
        "cho_rango": cho_rango,
        "cho_total_g": cho_total,
        "ratio_cho": ratio,
        "hidratacion_ml_h": f"{hidr} ({sodio} mg Na+/h)",
        "sodio_mg_h": sodio,
        "post_cho_g": post_cho_g,
        "post_proteina_g": post_prot_g,
        "resumen": f"Intra: {cho_rango} ({ratio}) + {hidr}. Post (30–60m): {post_cho_g}g CHO + {post_prot_g}g proteína (Thomas/ACSM 2016).",
    }


# ============================================================================
# 7. GENERADOR PROGRESIVO DE BLOQUES + AUTO-CALIBRACIÓN W'bal + CITAS DOI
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
    if any(k in t for k in ["torque", "fuerza", "tempo", "z3", "progresivo", "surge", "cadencia", "drill", "activacion", "activación", "opener", "taper"]):
        return "tempo"
    return "endurance"


def identificar_protocolo_cientifico(tipo_sesion: str, duracion_min: int) -> str:
    """Mapea el nombre de la sesión a su clave exacta en `scientific_references.PROTOCOLOS_EVIDENCIA`."""
    if int(duracion_min or 0) <= 0 or "descanso" in (tipo_sesion or "").lower():
        return "descanso"
    t = (tipo_sesion or "").lower()
    if any(k in t for k in ["opener", "activacion", "activación", "taper"]):
        return "taper_openers"
    if any(k in t for k in ["30/15", "ronnestad", "rønnestad", "micro"]):
        return "ronnestad_30_15"
    if any(k in t for k in ["seiler", "4x8"]):
        return "seiler_4x8"
    if any(k in t for k in ["vo2", "hiit", "series"]):
        return "vo2max_clasico"
    if "durabilidad" in t:
        return "durabilidad"
    if any(k in t for k in ["over", "under"]):
        return "over_unders"
    if any(k in t for k in ["umbral", "threshold", "ftp"]):
        return "umbral_ftp"
    if any(k in t for k in ["fuerza", "torque", "baja cadencia"]):
        return "torque_fuerza"
    if any(k in t for k in ["sweet", "ss", "tempo", "z3", "progresivo", "surge"]):
        return "sweet_spot"
    if any(k in t for k in ["cadencia", "drill", "sprint"]):
        return "cadencia_drills"
    if any(k in t for k in ["recupera", "regenera", "soltura", "z1"]):
        return "recuperacion_z1"
    return "z2_fatmax"


def _calibrar_bloques_con_w_prime(
    bloques: List[dict],
    ftp: int,
    cp: Optional[int],
    w_prime: Optional[int],
    peso: float,
) -> List[dict]:
    """
    Guardrail bioenergético Skiba/GoldenCheetah: si una sesión HIIT/VO2max vacía W'bal
    por debajo del 6%, ajusta progresivamente la intensidad de trabajo (-3% por iteración)
    para garantizar que el ciclista pueda completar las series con calidad fisiológica.
    """
    for _ in range(4):
        sim = simular_w_prime_bal(bloques, ftp=ftp, cp=cp, w_prime=w_prime, peso=peso)
        if sim["min_w_bal_pct"] >= 6.0:
            break
        hubo_cambio = False
        for b in bloques:
            if b.get("tipo") == "intervalos" and float(b.get("trabajo_ftp_pct", 0)) > 103:
                b["trabajo_ftp_pct"] = max(102, round(float(b["trabajo_ftp_pct"]) - 3))
                hubo_cambio = True
        if not hubo_cambio:
            break
    return bloques


def generar_estructura_cientifica(
    tipo_sesion: str,
    duracion_total: int,
    niveles: Optional[dict] = None,
    ftp: int = 250,
    cp: Optional[int] = None,
    w_prime: Optional[int] = None,
    peso: float = 70.0,
) -> Optional[List[dict]]:
    """
    Construye bloques fisiológicos exactos basados en protocolos revisados por pares
    (Rønnestad 2020, Seiler 2013, San-Millán 2018, Maunder 2021, Bosquet 2007),
    calibrados por niveles de progresión (1.0–9.5) y verificados con W'bal (GoldenCheetah).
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

    # 1. Activación / Openers pre-competición (Bosquet et al., 2007)
    if any(k in texto for k in ["opener", "activacion", "activación", "taper"]):
        reps = 4 if cuerpo >= 25 else 3
        usado = reps * 4
        resto_z2 = max(5, cuerpo - usado)
        bloques = _cuadrar_duracion([
            {"tipo": "continuo", "etiqueta": "Calentamiento progresivo Z1/Z2", "duracion_min": cal, "ftp_pct": 58, "cadencia": "90 rpm"},
            {"tipo": "intervalos", "etiqueta": "Openers Neuromusculares (Bosquet 2007)", "repeticiones": reps, "trabajo_min": 1, "trabajo_ftp_pct": 108, "trabajo_cadencia": "100 rpm", "recuperacion_min": 3, "recuperacion_ftp_pct": 55},
            {"tipo": "continuo", "etiqueta": "Soltura aeróbica Z2", "duracion_min": resto_z2, "ftp_pct": 64, "cadencia": "92 rpm"},
            {"tipo": "continuo", "etiqueta": "Enfriamiento Z1", "duracion_min": enf, "ftp_pct": 50, "cadencia": "85 rpm"},
        ], dur)
        return _calibrar_bloques_con_w_prime(bloques, ftp, cp, w_prime, peso)

    # 2. Micro-intervalos Rønnestad 30/15s (DOI 10.1111/sms.13627: hasta 3x13 con 3m entre series)
    if any(k in texto for k in ["30/15", "ronnestad", "rønnestad", "micro"]):
        if lvl_vo2 < 4.5:
            n_bloques, reps_bloque, pct_on = (2 if cuerpo >= 32 else 1), 10, 116
        elif lvl_vo2 < 6.5:
            n_bloques, reps_bloque, pct_on = (3 if cuerpo >= 42 else 2), 10, 118
        else:
            n_bloques, reps_bloque, pct_on = (3 if cuerpo >= 45 else 2), 13, 120

        bloques = [
            {"tipo": "continuo", "etiqueta": "Calentamiento progresivo + 2 aceleraciones", "duracion_min": cal, "ftp_pct": 62, "cadencia": "90 rpm"},
        ]
        for idx in range(n_bloques):
            bloques.append({
                "tipo": "intervalos",
                "etiqueta": f"Rønnestad 30/15s Serie {idx + 1} (30s ON / 15s OFF)",
                "repeticiones": reps_bloque,
                "trabajo_min": 0.5,
                "trabajo_ftp_pct": pct_on,
                "trabajo_cadencia": "100-105 rpm",
                "recuperacion_min": 0.25,
                "recuperacion_ftp_pct": 55,
            })
            if idx < n_bloques - 1:
                bloques.append({"tipo": "continuo", "etiqueta": "Recuperación entre series Z1 (3m — Rønnestad)", "duracion_min": 3, "ftp_pct": 52, "cadencia": "85 rpm"})
        bloques.append({"tipo": "continuo", "etiqueta": "Base aeróbica Z2 complementaria", "duracion_min": 8, "ftp_pct": 65, "cadencia": "90 rpm"})
        bloques.append({"tipo": "continuo", "etiqueta": "Enfriamiento Z1", "duracion_min": enf, "ftp_pct": 50, "cadencia": "85 rpm"})
        bloques = _cuadrar_duracion(bloques, dur)
        return _calibrar_bloques_con_w_prime(bloques, ftp, cp, w_prime, peso)

    # 3. Seiler 4x8m (DOI 10.1111/j.1600-0838.2011.01351.x: ratio 4:1, 2m recup) o VO2max clásico
    if any(k in texto for k in ["vo2", "hiit", "seiler", "4x8", "series"]):
        es_seiler = "seiler" in texto or "4x8" in texto or lvl_vo2 >= 5.5
        if es_seiler and cuerpo >= 36:
            trab_m = 6 if lvl_vo2 < 5.0 else 8
            rec_m = 2  # Ratio 4:1 exacto del estudio Seiler et al. (2013)
            reps = 4 if cuerpo >= (4 * (trab_m + rec_m)) else 3
            pct_t = 105 if trab_m == 8 else 107
            etiqueta = f"Protocolo Seiler ({reps}×{trab_m}m / {rec_m}m rec)"
        else:
            reps = 4 if lvl_vo2 < 5.0 else (5 if cuerpo >= 40 else 4)
            trab_m = 3 if lvl_vo2 < 4.0 else 4
            rec_m = trab_m
            pct_t = 112 if trab_m == 4 else 115
            etiqueta = f"Intervalos VO2máx ({reps}×{trab_m}m)"

        bloques = _cuadrar_duracion([
            {"tipo": "continuo", "etiqueta": "Calentamiento progresivo Z2", "duracion_min": cal, "ftp_pct": 62, "cadencia": "90 rpm"},
            {"tipo": "intervalos", "etiqueta": etiqueta, "repeticiones": reps, "trabajo_min": trab_m, "trabajo_ftp_pct": pct_t, "trabajo_cadencia": "95-102 rpm", "recuperacion_min": rec_m, "recuperacion_ftp_pct": 52},
            {"tipo": "continuo", "etiqueta": "Rodaje aeróbico Z2", "duracion_min": 10, "ftp_pct": 66, "cadencia": "90 rpm"},
            {"tipo": "continuo", "etiqueta": "Enfriamiento regenerativo Z1", "duracion_min": enf, "ftp_pct": 50, "cadencia": "85 rpm"},
        ], dur)
        return _calibrar_bloques_con_w_prime(bloques, ftp, cp, w_prime, peso)

    # 4. Durabilidad en pre-fatiga (Maunder 2021 & Mateo-March 2024: pre-carga Z2 kJ/kg + bloque final)
    if "durabilidad" in texto and dur >= 120:
        z2_previo = max(65, round(cuerpo * 0.68))
        trab_m = 12 if lvl_ss < 5.5 else 15
        reps = 2 if (cuerpo - z2_previo) < 35 else 3
        return _cuadrar_duracion([
            {"tipo": "continuo", "etiqueta": "Calentamiento progresivo", "duracion_min": cal, "ftp_pct": 60, "cadencia": "90 rpm"},
            {"tipo": "continuo", "etiqueta": "Pre-fatiga aeróbica Z2 (acumulación kJ/kg)", "duracion_min": z2_previo, "ftp_pct": 68, "cadencia": "90 rpm"},
            {"tipo": "intervalos", "etiqueta": "Durabilidad en Fatiga (Sweet Spot / Umbral)", "repeticiones": reps, "trabajo_min": trab_m, "trabajo_ftp_pct": 90, "trabajo_cadencia": "86-92 rpm", "recuperacion_min": 5, "recuperacion_ftp_pct": 58},
            {"tipo": "continuo", "etiqueta": "Vuelta a la calma Z1", "duracion_min": enf, "ftp_pct": 50, "cadencia": "85 rpm"},
        ], dur)

    # 5A. Over-Unders REALES alternando 105% / 90% FTP (aclaramiento lactato MCT1/MCT4)
    if any(k in texto for k in ["over", "under"]):
        n_sets = 3 if (cuerpo >= 46 and lvl_ftp >= 5.5) else 2
        ciclos_por_set = 2 if lvl_ftp < 5.0 else 3  # cada ciclo = 2m @ 105% + 3m @ 90% = 5m
        bloques = [
            {"tipo": "continuo", "etiqueta": "Calentamiento progresivo Z2", "duracion_min": cal, "ftp_pct": 64, "cadencia": "90 rpm"},
        ]
        for idx in range(n_sets):
            bloques.append({
                "tipo": "intervalos",
                "etiqueta": f"Over-Unders Serie {idx + 1} (2m 105% / 3m 90%)",
                "repeticiones": ciclos_por_set,
                "trabajo_min": 2,
                "trabajo_ftp_pct": 105,
                "trabajo_cadencia": "92-96 rpm",
                "recuperacion_min": 3,
                "recuperacion_ftp_pct": 90,
            })
            if idx < n_sets - 1:
                bloques.append({"tipo": "continuo", "etiqueta": "Recuperación entre series Z1", "duracion_min": 5, "ftp_pct": 55, "cadencia": "88 rpm"})
        bloques.append({"tipo": "continuo", "etiqueta": "Base aeróbica Z2", "duracion_min": 10, "ftp_pct": 66, "cadencia": "90 rpm"})
        bloques.append({"tipo": "continuo", "etiqueta": "Enfriamiento Z1", "duracion_min": enf, "ftp_pct": 50, "cadencia": "85 rpm"})
        bloques = _cuadrar_duracion(bloques, dur)
        return _calibrar_bloques_con_w_prime(bloques, ftp, cp, w_prime, peso)

    # 5B. Cruceros en Umbral FTP (96–100% FTP)
    if any(k in texto for k in ["umbral", "threshold", "ftp"]):
        reps = 3 if (cuerpo >= 42 and lvl_ftp >= 4.5) else 2
        trab_m = 10 if lvl_ftp < 4.5 else (12 if lvl_ftp < 6.5 else 15)
        trab_m = min(trab_m, max(8, (cuerpo // reps) - 5))
        return _cuadrar_duracion([
            {"tipo": "continuo", "etiqueta": "Calentamiento progresivo Z2", "duracion_min": cal, "ftp_pct": 64, "cadencia": "90 rpm"},
            {"tipo": "intervalos", "etiqueta": "Cruceros en Umbral (MLSS / FTP)", "repeticiones": reps, "trabajo_min": trab_m, "trabajo_ftp_pct": 98, "trabajo_cadencia": "90-95 rpm", "recuperacion_min": 5, "recuperacion_ftp_pct": 55},
            {"tipo": "continuo", "etiqueta": "Base aeróbica Z2", "duracion_min": 10, "ftp_pct": 66, "cadencia": "90 rpm"},
            {"tipo": "continuo", "etiqueta": "Enfriamiento Z1", "duracion_min": enf, "ftp_pct": 50, "cadencia": "85 rpm"},
        ], dur)

    # 6. Torque específico en subida (60-65 rpm en Z3; con nota científica de Hansen & Rønnestad 2017)
    if any(k in texto for k in ["fuerza", "torque", "baja cadencia"]):
        reps = 4 if lvl_torque >= 5.0 else 3
        trab_m = 6 if lvl_torque < 4.5 else (8 if lvl_torque < 6.5 else 10)
        return _cuadrar_duracion([
            {"tipo": "continuo", "etiqueta": "Calentamiento progresivo Z2", "duracion_min": cal, "ftp_pct": 60, "cadencia": "92 rpm"},
            {"tipo": "intervalos", "etiqueta": "Torque Subida (60-65 rpm, complementar con fuerza gym)", "repeticiones": reps, "trabajo_min": trab_m, "trabajo_ftp_pct": 84, "trabajo_cadencia": "60-65 rpm", "recuperacion_min": 4, "recuperacion_ftp_pct": 55},
            {"tipo": "continuo", "etiqueta": "Transferencia aeróbica Z2 ágil", "duracion_min": 15, "ftp_pct": 68, "cadencia": "92-95 rpm"},
            {"tipo": "continuo", "etiqueta": "Enfriamiento Z1", "duracion_min": enf, "ftp_pct": 50, "cadencia": "85 rpm"},
        ], dur)

    # 7. Sweet Spot / Tempo Z3 (progresión TiZ según lvl_ss)
    if any(k in texto for k in ["sweet", "ss", "tempo", "z3", "progresivo", "surge"]):
        es_tempo = "tempo" in texto or "z3" in texto or "surge" in texto
        pct_t = 82 if es_tempo else 90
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
            {"tipo": "continuo", "etiqueta": "Rodaje regenerativo oxigenación (<55% FTP)", "duracion_min": cuerpo, "ftp_pct": 53, "cadencia": "92-95 rpm"},
            {"tipo": "continuo", "etiqueta": "Soltar piernas", "duracion_min": enf, "ftp_pct": 46, "cadencia": "85 rpm"},
        ], dur)

    # 10. Base Aeróbica Z2 / FatMax (San-Millán & Brooks 2018: 65-72% FTP estable)
    return _cuadrar_duracion([
        {"tipo": "continuo", "etiqueta": "Calentamiento progresivo", "duracion_min": cal, "ftp_pct": 58, "cadencia": "90 rpm"},
        {"tipo": "continuo", "etiqueta": "Base aeróbica continua Z2 / FatMax (<LT1)", "duracion_min": cuerpo, "ftp_pct": 68, "cadencia": "90-94 rpm"},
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

    candidatos = [
        b for b in bloques
        if b["tipo"] == "continuo"
        and "calentamiento" not in b["etiqueta"].lower()
        and "enfriamiento" not in b["etiqueta"].lower()
        and "entre series" not in b["etiqueta"].lower()
    ]
    if not candidatos:
        candidatos = [b for b in bloques if b["tipo"] == "continuo" and "entre series" not in b["etiqueta"].lower()]

    if candidatos:
        target = max(candidatos, key=lambda x: x["duracion_min"])
        if target["duracion_min"] + diff >= 5:
            target["duracion_min"] += diff
        elif target["duracion_min"] + diff <= 0 and len(bloques) > 2:
            bloques.remove(target)
            return _cuadrar_duracion(bloques, duracion_objetivo)
        else:
            target["duracion_min"] = 5
    elif diff > 0:
        bloques.insert(1, {"tipo": "continuo", "etiqueta": "Rodaje Z2 complementario", "duracion_min": diff, "ftp_pct": 66, "cadencia": "90 rpm"})

    return bloques


# ============================================================================
# 8. PROYECCIÓN PMC BANISTER / COGGAN (τ_CTL=42d, τ_ATL=7d)
# ============================================================================
def proyectar_pmc_semanal(
    ctl_inicial: float,
    atl_inicial: float,
    sesiones: List[dict],
) -> dict:
    """
    Proyecta día a día CTL, ATL y TSB con las ecuaciones recursivas exponenciales de
    Banister / Coggan (τ_CTL=42, τ_ATL=7) + Monotonía proyectada de Foster (1998).
    """
    ctl = float(ctl_inicial or 0.0)
    atl = float(atl_inicial or 0.0)
    if not sesiones:
        tsb = round(ctl - atl, 1)
        return {
            "ctl_proyectado": round(ctl, 1),
            "atl_proyectado": round(atl, 1),
            "tsb_proyectado": tsb,
            "ramp_rate_proyectado": 0.0,
            "monotonia_proyectada": None,
            "serie_diaria": [],
        }

    mapa_tss: Dict[str, float] = {}
    fechas = []
    for s in sesiones:
        f_str = str(s.get("fecha") or "").strip()
        if not f_str:
            continue
        try:
            f_obj = datetime.strptime(f_str, "%Y-%m-%d").date()
            fechas.append(f_obj)
            mapa_tss[f_str] = mapa_tss.get(f_str, 0.0) + float(s.get("tss") or 0.0)
        except ValueError:
            continue

    if not fechas:
        return {
            "ctl_proyectado": round(ctl, 1),
            "atl_proyectado": round(atl, 1),
            "tsb_proyectado": round(ctl - atl, 1),
            "ramp_rate_proyectado": 0.0,
            "monotonia_proyectada": None,
            "serie_diaria": [],
        }

    f_ini = min(fechas)
    f_fin = max(fechas)
    dias_span = min(14, max(1, (f_fin - f_ini).days + 1))

    serie_diaria = []
    cargas_7d: List[float] = []
    ctl_start = ctl

    for offset in range(dias_span):
        d = f_ini + timedelta(days=offset)
        d_str = d.strftime("%Y-%m-%d")
        tss_d = mapa_tss.get(d_str, 0.0)
        tsb_entrada = round(ctl - atl, 1)  # Frescura entrando al entrenamiento del día
        ctl = ctl + (tss_d - ctl) / 42.0
        atl = atl + (tss_d - atl) / 7.0
        cargas_7d.append(tss_d)
        serie_diaria.append({
            "fecha": d_str,
            "tss": round(tss_d),
            "ctl": round(ctl, 1),
            "atl": round(atl, 1),
            "tsb_inicio": tsb_entrada,
            "tsb_fin": round(ctl - atl, 1),
        })

    foster_proy = calcular_monotonia_y_strain_foster(cargas_7d[-7:])
    return {
        "ctl_proyectado": round(ctl, 1),
        "atl_proyectado": round(atl, 1),
        "tsb_proyectado": round(ctl - atl, 1),
        "ramp_rate_proyectado": round(ctl - ctl_start, 1),
        "monotonia_proyectada": foster_proy["monotonia"],
        "strain_proyectado": foster_proy["strain"],
        "monotonia_estado": foster_proy["estado"],
        "serie_diaria": serie_diaria,
    }


# ============================================================================
# 9. GUARDRAILS FISIOLÓGICOS Y AUDITORÍA SEMANAL (SEILER / BOSQUET / FOSTER / SKIBA)
# ============================================================================
def parsear_disponibilidad_diaria(texto_disp: Optional[str]) -> Dict[int, int]:
    """
    Convierte configuraciones de disponibilidad en minutos máximos por weekday (0=L..6=D).
    Soporta tanto el formato estándar ('L=2h, M=0h, X=1.5h, ...') como variantes con
    dos puntos, espacios o nombres completos ('Lunes: descanso', 'Domingo=0h').
    """
    if not texto_disp:
        return {}
    txt = str(texto_disp).upper()
    txt = (
        txt.replace("Á", "A")
        .replace("É", "E")
        .replace("Í", "I")
        .replace("Ó", "O")
        .replace("Ú", "U")
    )
    mapa_letras = {"L": 0, "M": 1, "X": 2, "J": 3, "V": 4, "S": 5, "D": 6}
    mapa_nombres = {
        "LUNES": 0,
        "MARTES": 1,
        "MIERCOLES": 2,
        "JUEVES": 3,
        "VIERNES": 4,
        "SABADO": 5,
        "DOMINGO": 6,
    }
    resultado: Dict[int, int] = {}

    # 1. Formato estándar por inicial: L=2h, V=0h, S: 3.5h, D=descanso
    for letra, val_str in re.findall(r"\b([LMXJVSD])\s*[:=]\s*(\d+(?:[.,]\d+)?)\s*H?\b", txt):
        resultado[mapa_letras[letra]] = int(round(float(val_str.replace(",", ".")) * 60))
    for letra in re.findall(r"\b([LMXJVSD])\s*[:=]\s*(?:DESCANSO|NO|OFF|LIBRE)\b", txt):
        resultado[mapa_letras[letra]] = 0

    # 2. Formato con nombre completo del día: Lunes=0h, Viernes: descanso
    for nombre, val_str in re.findall(
        r"\b(LUNES|MARTES|MIERCOLES|JUEVES|VIERNES|SABADO|DOMINGO)\s*[:=]?\s*(\d+(?:[.,]\d+)?)\s*H\b",
        txt,
    ):
        resultado[mapa_nombres[nombre]] = int(round(float(val_str.replace(",", ".")) * 60))
    for nombre in re.findall(
        r"\b(LUNES|MARTES|MIERCOLES|JUEVES|VIERNES|SABADO|DOMINGO)\s*[:=]?\s*(?:DESCANSO|NO\s+PUEDO|NO|OFF|LIBRE|0\s*H?)\b",
        txt,
    ):
        resultado[mapa_nombres[nombre]] = 0

    return resultado


def calcular_contexto_carga_semanal(
    ctl: float,
    tsb: float,
    readiness: dict,
    fecha_meta_a: Optional[datetime.date],
    disponibilidad_str: Optional[str],
) -> dict:
    """
    Calcula el corredor seguro de TSS semanal, Semana de Descarga y Taper Exponencial
    según el meta-análisis de Bosquet et al. (2007, DOI 10.1249/mss.0b013e31806010e0):
    - Taper Fase 1 (8–14 días): reducción al 65–78% volumen manteniendo intensidad y frecuencia.
    - Taper Fase 2 (0–7 días): reducción exponencial al 42–58% volumen con Openers cortos.
    """
    hoy = hoy_local()
    dias_meta = (fecha_meta_a - hoy).days if fecha_meta_a else None
    es_taper_f2 = dias_meta is not None and 0 <= dias_meta <= 7
    es_taper_f1 = dias_meta is not None and 8 <= dias_meta <= 14
    es_taper = es_taper_f1 or es_taper_f2

    ramp = readiness.get("ramp_rate", 0.0)
    monotonia = readiness.get("monotonia_foster") or 0.0
    es_descarga = (
        not es_taper and (
            tsb < -22.0
            or ramp > 7.5
            or monotonia > 2.2
            or readiness.get("veredicto") == "REST OR Z1"
        )
    )

    disp_map = parsear_disponibilidad_diaria(disponibilidad_str)
    horas_sem_disp = sum(disp_map.values()) / 60.0 if disp_map else 10.0

    tss_base_ctl = ctl * 7.0 if ctl >= 20 else horas_sem_disp * 52.0

    if es_taper_f2:
        tss_min = round(tss_base_ctl * 0.42)
        tss_max = round(tss_base_ctl * 0.58)
        max_dias_calidad = 1
        fase_regla = f"TAPER EXPONENCIAL FASE 2 (faltan {dias_meta}d — Bosquet 2007): recorte 45–55% volumen manteniendo frecuencia y Openers."
    elif es_taper_f1:
        tss_min = round(tss_base_ctl * 0.64)
        tss_max = round(tss_base_ctl * 0.78)
        max_dias_calidad = 2
        fase_regla = f"TAPER EXPONENCIAL FASE 1 (faltan {dias_meta}d — Bosquet 2007): recorte 25–35% volumen preservando intensidad específica."
    elif es_descarga:
        tss_min = round(tss_base_ctl * 0.60)
        tss_max = round(tss_base_ctl * 0.76)
        max_dias_calidad = 1
        fase_regla = "SEMANA DE ASIMILACIÓN / DESCARGA (Plews/Foster): reducción de TSS al ~68% para disipar fatiga y supercompensar."
    else:
        tss_min = round(tss_base_ctl * 0.95)
        tss_max = round(tss_base_ctl * 1.15)
        max_dias_calidad = 2 if horas_sem_disp < 10 else 3
        fase_regla = "SEMANA DE CARGA PRODUCTIVA (Seiler 80/20): progresión segura (+3 a +6 CTL/sem) con contraste duro/suave."

    return {
        "dias_para_objetivo_a": dias_meta,
        "es_taper": es_taper,
        "fase_taper": 2 if es_taper_f2 else (1 if es_taper_f1 else 0),
        "es_semana_descarga": es_descarga,
        "tss_objetivo_min": max(140, tss_min),
        "tss_objetivo_max": max(220, tss_max),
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
    cp: Optional[int] = None,
    w_prime: Optional[int] = None,
    peso: float = 70.0,
    fecha_min: Optional[date] = None,
    fecha_max: Optional[date] = None,
) -> Tuple[List[dict], List[str]]:
    """
    Audita las sesiones propuestas por el LLM con guardrails fisiológicos deterministas:
    0. Ventana temporal estricta [fecha_min .. fecha_max] (nunca días pasados ni semana siguiente por error)
       y deduplicación estricta (máximo 1 sesión por fecha).
    1. Topes horarios L–D reales del usuario.
    2. Semáforo Readiness de hoy (Plews/Altini lnRMSSD 60d SWC + CV%).
    3. Regla Seiler (2010): nunca 2 días duros seguidos ni superar cupo semanal.
    4. Regla Taper Exponencial (Bosquet et al., 2007) y Semana de Descarga.
    5. Generación exacta de bloques calibrados + validación bioenergética W'bal (Skiba/GoldenCheetah).
    6. Cálculo 1 Hz de NP (media móvil 30s), IF, TSS, kJ/kg, Nutrición (Jeukendrup/Podlogar) y Citas DOI.
    7. Techo seguro de TSS semanal (Ramp Rate controlado) y control de Monotonía (Foster 1998).
    """
    hoy_obj = hoy_local()
    hoy_str = hoy_obj.strftime("%Y-%m-%d")
    if fecha_min is None:
        fecha_min = hoy_obj
    if fecha_max is None:
        fecha_max = hoy_obj + timedelta(days=(6 - hoy_obj.weekday()))

    disp_map = parsear_disponibilidad_diaria(disponibilidad_str)
    max_calidad = contexto_carga["max_dias_calidad"]
    es_taper = contexto_carga["es_taper"]
    es_descarga = contexto_carga["es_semana_descarga"]
    veredicto_hoy = readiness.get("veredicto", "TRAIN HARD")
    dec_z2 = (eficiencia or {}).get("desacoplamiento_z2_pct")

    auditoria: List[str] = []

    # 0. Filtrado estricto de ventana temporal + deduplicación (máximo 1 sesión por día)
    por_fecha: Dict[str, dict] = {}
    for s in sesiones_raw or []:
        f_raw = str(s.get("fecha") or "").strip()
        if not f_raw:
            continue
        try:
            f_obj = datetime.strptime(f_raw, "%Y-%m-%d").date()
        except ValueError:
            auditoria.append(f"'{f_raw}': fecha inválida descartada.")
            continue

        if f_obj < fecha_min:
            auditoria.append(f"{f_raw}: descartada por ser fecha pasada (anterior a {fecha_min.strftime('%Y-%m-%d')}).")
            continue
        if f_obj > fecha_max:
            auditoria.append(f"{f_raw}: descartada porque excede el límite de la semana activa (hasta {fecha_max.strftime('%Y-%m-%d')}).")
            continue

        if f_raw in por_fecha:
            prev = por_fecha[f_raw]
            prev_dur = int(prev.get("duracion_minutos") or 0)
            curr_dur = int(s.get("duracion_minutos") or 0)
            # Conservamos la sesión estructurada principal (no-descanso) o la más reciente válida
            if curr_dur > 0 and (prev_dur == 0 or curr_dur >= prev_dur):
                por_fecha[f_raw] = s
            auditoria.append(f"{f_raw}: eliminada sesión duplicada para mantener un único entrenamiento por día.")
        else:
            por_fecha[f_raw] = s

    sesiones_ordenadas = [por_fecha[k] for k in sorted(por_fecha.keys())]
    resultado: List[dict] = []

    consecutivos_duros = 0
    total_duros = 0

    for s in sesiones_ordenadas:
        fecha_str = s["fecha"].strip()
        fecha_obj = datetime.strptime(fecha_str, "%Y-%m-%d").date()
        wd = fecha_obj.weekday()

        dur = int(s.get("duracion_minutos", 0))
        tipo = str(s.get("tipo_sesion", "Descanso" if dur == 0 else "Base Aeróbica Z2 (FatMax)")).strip()
        entorno = str(s.get("entorno", "Indoor" if dur <= 120 else "Outdoor")).strip()
        nota = str(s.get("nota_entrenador") or "").strip()

        # 1. Respetar tope diario de disponibilidad (inviolable: 0h = Descanso obligatorio)
        if wd in disp_map:
            tope_min = disp_map[wd]
            if tope_min == 0:
                if dur > 0 or "descanso" not in tipo.lower():
                    auditoria.append(f"{fecha_str}: ajustado a Descanso porque ese día tienes 0h disponibles.")
                dur = 0
                tipo = "Descanso Total"
                entorno = "Descanso"
                nota = "Día sin bicicleta según tu disponibilidad semanal configurada."
            elif dur > tope_min:
                auditoria.append(f"{fecha_str}: duración recortada de {dur}m a {tope_min}m por tu tope diario.")
                dur = tope_min

        clase = clasificar_intensidad_sesion(tipo, dur)
        es_dura = clase in ("vo2max", "threshold")

        # 2. Protección Readiness hoy (Plews/Altini)
        if fecha_str == hoy_str and veredicto_hoy == "REST OR Z1" and es_dura:
            auditoria.append(f"{fecha_str} (Hoy): intensidad rebajada a Z1/Z2 por Readiness en alerta ({readiness['score']}% — Plews 2013).")
            dur = min(dur, 60)
            tipo = "Z1/Z2 Regenerativo (Protección Readiness)"
            clase = "recovery"
            es_dura = False
            nota = f"[Readiness {readiness['score']}%] Rebajado a regenerativo para recuperación parasimpática. {nota}".strip()

        # 3. Protección Tapering Exponencial (Bosquet 2007)
        if es_taper and clase in ("vo2max", "threshold") and dur > 75:
            auditoria.append(f"{fecha_str}: adaptado a formato Taper Exponencial (máx 65m con Openers — Bosquet 2007).")
            dur = min(dur, 65)
            tipo = "Activación Taper + Openers Neuromusculares"
            clase = "tempo"
            es_dura = False

        # 4. Protección Semana de Descarga
        if es_descarga and es_dura and total_duros >= 1:
            auditoria.append(f"{fecha_str}: convertido a Z2 FatMax (semana de descarga/asimilación).")
            tipo = "Base Aeróbica Z2 (Asimilación)"
            dur = min(dur, 90)
            clase = "endurance"
            es_dura = False

        # 5. Regla Seiler (2010): evitar días duros consecutivos o exceso de sesiones clave
        if es_dura:
            if consecutivos_duros >= 1 or total_duros >= max_calidad:
                auditoria.append(f"{fecha_str}: '{tipo}' convertido a Z2 FatMax para respetar recuperación ≥48h y polarización Seiler (80/20).")
                tipo = "Base Aeróbica Z2 (FatMax)"
                clase = "endurance"
                es_dura = False
                consecutivos_duros = 0
            else:
                consecutivos_duros += 1
                total_duros += 1
        else:
            consecutivos_duros = 0

        # Deriva cardíaca Z2 elevada (>7.5%): priorizar eficiencia aeróbica sobre VO2max adicional
        if dec_z2 is not None and dec_z2 > 7.5 and clase == "vo2max" and total_duros > 1:
            auditoria.append(f"{fecha_str}: sustituido VO2máx por Z2/Tempo debido a deriva aeróbica Pw:Hr={dec_z2}%.")
            tipo = "Base Aeróbica Z2 + Tempo Controlado"
            clase = "tempo"

        # 6. Bloques calibrados + métricas exactas 1Hz + W'bal GoldenCheetah + Nutrición + Evidencia DOI
        bloques = generar_estructura_cientifica(
            tipo, dur, niveles, ftp=ftp, cp=cp, w_prime=w_prime, peso=peso
        ) if dur > 0 else None
        metricas = calcular_metricas_exactas_bloques(bloques, ftp, peso=peso)
        wbal = simular_w_prime_bal(bloques, ftp=ftp, cp=cp, w_prime=w_prime, peso=peso)
        nutricion = calcular_nutricion_cientifica(metricas["duracion_min"], metricas["if_val"], metricas["kj"], peso=peso)
        proto_id = identificar_protocolo_cientifico(tipo, metricas["duracion_min"])
        evidencia = refs.obtener_evidencia_protocolo(proto_id)

        resultado.append({
            "fecha": fecha_str,
            "fecha_obj": fecha_obj,
            "tipo_sesion": tipo,
            "entorno": entorno,
            "duracion_minutos": metricas["duracion_min"] if dur > 0 else 0,
            "tss": metricas["tss"],
            "ap": metricas["ap"],
            "np": metricas["np"],
            "vi": metricas["vi"],
            "if_val": metricas["if_val"],
            "kj": metricas["kj"],
            "kj_kg": metricas["kj_kg"],
            "seiler_z1_min": metricas["seiler_z1_min"],
            "seiler_z2_min": metricas["seiler_z2_min"],
            "seiler_z3_min": metricas["seiler_z3_min"],
            "w_bal_sim": wbal,
            "nutricion": nutricion,
            "evidencia": evidencia,
            "nota_entrenador": nota or evidencia["mecanismo"],
            "bloques": bloques,
            "clase": clase,
        })

    # 7. Techo global de TSS semanal (Ramp Rate controlado)
    factor_dias = max(0.35, min(1.0, len(resultado) / 7.0))
    techo_tss = round(contexto_carga["tss_objetivo_max"] * factor_dias)
    tss_total = sum(r["tss"] for r in resultado)

    if tss_total > techo_tss * 1.15 and tss_total > 0:
        ratio_reduccion = techo_tss / float(tss_total)
        auditoria.append(
            f"Techo seguro Ramp Rate aplicado: TSS ajustado de {tss_total} a ~{techo_tss} TSS para evitar sobrecarga crónica."
        )
        for r in resultado:
            if r["duracion_minutos"] >= 60:
                nueva_dur = max(45, int(round((r["duracion_minutos"] * ratio_reduccion) / 5.0) * 5))
                r["duracion_minutos"] = nueva_dur
                r["bloques"] = generar_estructura_cientifica(
                    r["tipo_sesion"], nueva_dur, niveles, ftp=ftp, cp=cp, w_prime=w_prime, peso=peso
                )
                m_new = calcular_metricas_exactas_bloques(r["bloques"], ftp, peso=peso)
                r["tss"] = m_new["tss"]
                r["ap"] = m_new["ap"]
                r["np"] = m_new["np"]
                r["vi"] = m_new["vi"]
                r["if_val"] = m_new["if_val"]
                r["kj"] = m_new["kj"]
                r["kj_kg"] = m_new["kj_kg"]
                r["seiler_z1_min"] = m_new["seiler_z1_min"]
                r["seiler_z2_min"] = m_new["seiler_z2_min"]
                r["seiler_z3_min"] = m_new["seiler_z3_min"]
                r["w_bal_sim"] = simular_w_prime_bal(r["bloques"], ftp=ftp, cp=cp, w_prime=w_prime, peso=peso)
                r["nutricion"] = calcular_nutricion_cientifica(nueva_dur, m_new["if_val"], m_new["kj"], peso=peso)

    # 8. Auditoría de Monotonía proyectada (Foster 1998)
    foster_plan = calcular_monotonia_y_strain_foster([r["tss"] for r in resultado])
    if foster_plan["alerta"]:
        auditoria.append(f"Aviso Monotonía planificada ({foster_plan['monotonia']} > 2.0 — Foster 1998): procura mantener los días suaves estrictamente en Z1/Z2.")

    if not auditoria:
        auditoria.append("Plan auditado 100%: cumple polarización Seiler (2010), recuperación ≥48h entre días clave, factibilidad W'bal (Skiba/GoldenCheetah) y Ramp Rate seguro.")

    return resultado, auditoria


# ============================================================================
# 10. AUDITORÍA POST-ENTRENO DE ACTIVIDAD REALIZADA (VI, EF, Pw:Hr, kJ/kg, CUMPLIMIENTO)
# ============================================================================
def analizar_ejecucion_actividad(act, sesion_planeada, ftp: int, peso: float = 70.0) -> dict:
    """Evalúa objetivamente una salida real contra el estándar fisiológico y la sesión programada."""
    ftp_ref = max(120, int(ftp or 250))
    peso_ref = max(42.0, float(peso or 70.0))
    dur_min = round((act.moving_time or 0) / 60)
    np_w = int(act.normalized_power or 0)
    ap_w = int(getattr(act, "average_watts", None) or 0)
    hr = int(act.average_heartrate or 0)
    tss = int(round(act.tss or 0))
    if_val = round(np_w / ftp_ref, 2) if np_w > 0 else 0.0
    vi = round(getattr(act, "variability_index", None) or (np_w / ap_w if ap_w > 0 else 1.0), 2)
    ef = round(getattr(act, "efficiency_factor", None) or (np_w / hr if hr > 70 and np_w > 0 else 0.0), 2)
    dec = getattr(act, "decoupling", None)
    base_w = ap_w if ap_w > 0 else np_w
    kj = int(round(getattr(act, "work_kj", None) or ((base_w * (act.moving_time or 0)) / 1000.0)))
    kj_kg = round(kj / peso_ref, 1) if kj > 0 else 0.0

    observaciones: List[str] = []
    if vi > 1.12:
        observaciones.append(f"Ritmo irregular (VI={vi}): muchos picos de potencia aumentan la fatiga; intenta pedalear más constante.")
    elif vi <= 1.05 and np_w > 0:
        observaciones.append(f"Excelente control de ritmo (VI={vi}): entrega de potencia muy constante y eficiente.")

    if dec is not None:
        if dec <= 5.0:
            observaciones.append(f"Muy buena estabilidad cardíaca (Pw:Hr={round(dec, 1)}% ≤ 5%): sostuviste la potencia sin deriva.")
        else:
            observaciones.append(f"Deriva cardíaca detectada (Pw:Hr={round(dec, 1)}% > 5%): vigila hidratación, carbohidratos (60–90 g/h) o fatiga acumulada.")

    if kj_kg >= 30.0:
        observaciones.append(f"Gran carga de fondo acumulado ({kj_kg} kJ/kg): prioriza recuperar con ~{round(peso_ref * 1.1)}g de carbohidratos y ~{round(peso_ref * 0.35)}g de proteína.")
    elif kj_kg >= 20.0:
        observaciones.append(f"Buen estímulo de fondo acumulado ({kj_kg} kJ/kg).")

    cumplimiento_pct = None
    if sesion_planeada and (sesion_planeada.tss_planeado or 0) > 0:
        cumplimiento_pct = round((tss / float(sesion_planeada.tss_planeado)) * 100)
        if 85 <= cumplimiento_pct <= 115:
            observaciones.append(f"Cumplimiento exacto del plan ({cumplimiento_pct}%: {tss}/{sesion_planeada.tss_planeado} TSS).")
        elif cumplimiento_pct > 115:
            observaciones.append(f"Más carga de la prevista ({cumplimiento_pct}%: {tss} vs {sesion_planeada.tss_planeado} TSS). Cuida el descanso de mañana.")
        else:
            observaciones.append(f"Sesión más suave de lo planificado ({cumplimiento_pct}%: {tss} vs {sesion_planeada.tss_planeado} TSS).")

    return {
        "actividad_id": str(act.id),
        "nombre": act.name,
        "duracion_min": dur_min,
        "tss": tss,
        "np": np_w,
        "ap": ap_w,
        "if_val": if_val,
        "vi": vi,
        "ef": ef,
        "decoupling_pct": round(dec, 1) if dec is not None else None,
        "kj": kj,
        "kj_kg": kj_kg,
        "cumplimiento_pct": cumplimiento_pct,
        "observaciones": observaciones,
    }


# ============================================================================
# 11. ROUTER DETERMINISTA DE INTENCIÓN DEL CHAT (EVITA REPLANIFICAR ANTE DUDAS)
# ============================================================================
def clasificar_intencion_chat(texto_usuario: str, ultimo_mensaje_ia: Optional[str] = None) -> str:
    """
    Clasifica la intención del mensaje del ciclista de forma determinista ANTES de pasar
    tools al LLM:
      - 'consulta': dudas, explicaciones, auditorías, nutrición, consejos (NUNCA modifica BD).
      - 'planificar_semana': petición explícita de planificar, replanificar, adaptar o cambiar sesiones.
      - 'planificar_macrociclo': petición explícita de estructurar temporada/macrociclo o añadir objetivo.
    """
    t = (texto_usuario or "").strip().lower()
    if not t:
        return "consulta"

    # Normalización ligera de tildes para robustez ante escritura rápida en móvil
    t_norm = (
        t.replace("á", "a")
        .replace("é", "e")
        .replace("í", "i")
        .replace("ó", "o")
        .replace("ú", "u")
        .replace("ñ", "n")
    )

    # 1. Macrociclo / Temporada / Objetivos A-B-C (solo ante verbos de acción explícitos)
    patrones_macro = [
        r"\b(estructura|estructurame|crea|creame|disena|diseña|monta|genera|actualiza|rehaz)\b.{0,40}\b(macrociclo|temporada|bloques|fases|plan por bloques)\b",
        r"\b(anade|anadir|agrega|agregar|pon|ponme|crea|crear|registra|registrar)\b.{0,35}\b(objetivo|carrera\s*[abc]|reto|prueba)\b",
        r"\bquiero\s+anadir\s+un\s+objetivo\b",
        r"\bplan\s+por\s+bloques\b",
    ]
    if any(re.search(p, t_norm) for p in patrones_macro):
        return "planificar_macrociclo"

    # 2. Planificar / Replanificar / Adaptar calendario semanal (verbos imperativos o acción explícita)
    patrones_semana = [
        r"\b(planifica|planificame|replanifica|replanificame|programa|programame)\b",
        r"\b(adapta|adaptame|ajusta|ajustame|cambia|cambiame|modifica|modificame|reajusta|reajustame|sustituye|sustituyeme|reemplaza|actualiza|actualizame)\b.{0,40}\b(sesion|entreno|entrenamiento|semana|agenda|calendario|hoy|manana|lunes|martes|miercoles|jueves|viernes|sabado|domingo)\b",
        r"\b(pon|ponme|anade|anademe|quita|quitame|borra|borrame|elimina|eliminame|mueve|mueveme|pasa|pasame)\b.{0,35}\b(sesion|entreno|entrenamiento|descanso|rodillo|series|z1|z2|dia|hoy|manana)\b",
        r"\b(hazme|generame|creame|montame|preparame)\b.{0,35}\b(semana|entrenamiento|entreno|sesion|plan\s+semanal|agenda)\b",
        r"\b(si|dale|ok|perfecto|vale)\b.{0,25}\b(cambialo|cambiamelo|aplicalo|guardalo|actualiza|planificalo|haz\s+el\s+cambio|ponlo)\b",
        r"\b(actualiza|guarda|aplica)\s+(en\s+)?(la\s+agenda|el\s+calendario|el\s+plan)\b",
    ]
    if any(re.search(p, t_norm) for p in patrones_semana):
        # Protección extra: si es una pregunta pura ("¿por qué cambiaste...?", "¿cómo planificas...?"), sigue siendo consulta
        if re.search(r"^(por\s+que|como\s+funciona|que\s+es|que\s+significa|explicame\s+por\s+que)\b", t_norm.lstrip("¿? ")):
            return "consulta"
        return "planificar_semana"

    # 3. Confirmación corta explícita tras propuesta de cambio del coach
    if re.fullmatch(r"(si|si,?\s*por\s+favor|ok|vale|adelante|hazlo|perfecto,?\s*hazlo)[.!]*", t_norm):
        ia_prev = (ultimo_mensaje_ia or "").lower()
        if any(k in ia_prev for k in ["¿quieres que te lo cambie", "¿quieres que actualice", "puedo actualizar tu agenda", "dímelo y lo actualizo"]):
            return "planificar_semana"

    # Por defecto SIEMPRE 'consulta' (solo lectura, cero modificaciones accidentales de BD)
    return "consulta"

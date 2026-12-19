from fastapi import FastAPI, Depends, Response, Header, Query, HTTPException
from fastapi.responses import HTMLResponse
from fastapi.middleware.cors import CORSMiddleware
import os
import re
import json
import hashlib
import secrets
from urllib.parse import urlencode
import httpx
from datetime import datetime, timedelta
from sqlalchemy import text
from sqlalchemy.orm import Session
from pydantic import BaseModel
from groq import Groq
from typing import List, Optional, Dict

from database import SessionLocal, engine, Base, get_db
import models
import physiology_engine as phys
import scientific_references as refs
import workout_generator

app = FastAPI(title="AI Cycling Coach Scientific Multi-User API")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

models.Base.metadata.create_all(bind=engine)


def asegurar_columnas_nuevas():
    migraciones = [
        "ALTER TABLE entrenamientos_programados ADD COLUMN IF NOT EXISTS estructura TEXT",
        "ALTER TABLE entrenamientos_programados ADD COLUMN IF NOT EXISTS tss_real INTEGER",
        "ALTER TABLE entrenamientos_programados ADD COLUMN IF NOT EXISTS actividad_completada_id VARCHAR",
        "ALTER TABLE usuarios ADD COLUMN IF NOT EXISTS peso_actual FLOAT DEFAULT 71.0",
        "ALTER TABLE usuarios ADD COLUMN IF NOT EXISTS lthr INTEGER DEFAULT 178",
        "ALTER TABLE usuarios ADD COLUMN IF NOT EXISTS max_hr INTEGER DEFAULT 200",
        "ALTER TABLE usuarios ADD COLUMN IF NOT EXISTS w_prime INTEGER",
        "ALTER TABLE usuarios ADD COLUMN IF NOT EXISTS cp_actual INTEGER",
        "ALTER TABLE usuarios ADD COLUMN IF NOT EXISTS power_curve_json TEXT",
        "ALTER TABLE usuarios ADD COLUMN IF NOT EXISTS disponibilidad_json TEXT",
        "ALTER TABLE usuarios ADD COLUMN IF NOT EXISTS password_hash VARCHAR",
        "ALTER TABLE usuarios ADD COLUMN IF NOT EXISTS token_sesion VARCHAR",
        "ALTER TABLE objetivos ADD COLUMN IF NOT EXISTS prioridad VARCHAR DEFAULT 'A'",
        "ALTER TABLE objetivos ADD COLUMN IF NOT EXISTS tipo_evento VARCHAR",
        "ALTER TABLE objetivos ADD COLUMN IF NOT EXISTS detalles_evento TEXT",
        "ALTER TABLE objetivos ADD COLUMN IF NOT EXISTS disponibilidad_semanal TEXT",
        "ALTER TABLE activities ADD COLUMN IF NOT EXISTS average_watts FLOAT",
        "ALTER TABLE activities ADD COLUMN IF NOT EXISTS variability_index FLOAT",
        "ALTER TABLE activities ADD COLUMN IF NOT EXISTS intensity_factor FLOAT",
        "ALTER TABLE activities ADD COLUMN IF NOT EXISTS efficiency_factor FLOAT",
        "ALTER TABLE activities ADD COLUMN IF NOT EXISTS decoupling FLOAT",
        "ALTER TABLE activities ADD COLUMN IF NOT EXISTS work_kj FLOAT",
        "ALTER TABLE activities ADD COLUMN IF NOT EXISTS zone_times_json TEXT",
    ]
    for sql in migraciones:
        try:
            with engine.begin() as conn:
                conn.execute(text(sql))
        except Exception:
            sql_simple = sql.replace(" IF NOT EXISTS", "")
            try:
                with engine.begin() as conn:
                    conn.execute(text(sql_simple))
            except Exception:
                pass


def sincronizar_secuencias():
    tablas = ["usuarios", "objetivos", "entrenamientos_programados", "fases_macrociclo"]
    for tabla in tablas:
        try:
            with engine.begin() as conn:
                conn.execute(text(f"""
                    SELECT setval(
                        pg_get_serial_sequence('{tabla}', 'id'),
                        COALESCE((SELECT MAX(id) FROM {tabla}), 1),
                        true
                    );
                """))
        except Exception:
            pass


asegurar_columnas_nuevas()
sincronizar_secuencias()

client = Groq(api_key=os.getenv("GROQ_API_KEY"), timeout=25.0)

DEFAULT_ATHLETE_ID = os.getenv("INTERVALS_ATHLETE_ID")
DEFAULT_API_KEY = os.getenv("INTERVALS_API_KEY")
INTERVALS_CLIENT_ID = os.getenv("INTERVALS_CLIENT_ID", "").strip()
INTERVALS_CLIENT_SECRET = os.getenv("INTERVALS_CLIENT_SECRET", "").strip()
BACKEND_PUBLIC_URL = os.getenv("BACKEND_PUBLIC_URL", "https://ai-cycling-coach-822a.onrender.com").strip().rstrip("/")
INTERVALS_REDIRECT_URI = os.getenv("INTERVALS_REDIRECT_URI", "").strip()
BASE_URL = "https://intervals.icu/api/v1/athlete"

_TELEMETRIA_CACHE: Dict[int, dict] = {}
_OAUTH_PENDING_STATES: Dict[str, dict] = {}


def hash_password(password: str) -> str:
    salt = "velocoach_pro_salt_2026"
    return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), 100000).hex()


def serializar_usuario(u: models.Usuario) -> dict:
    ath_id = u.intervals_athlete_id or (DEFAULT_ATHLETE_ID if u.id == 1 else "")
    has_key = bool(u.intervals_api_key or (DEFAULT_API_KEY if u.id == 1 else None))
    return {
        "id": u.id,
        "email": u.email,
        "nombre": u.nombre,
        "ftp_actual": u.ftp_actual or 250,
        "peso_actual": u.peso_actual or 70.0,
        "lthr": u.lthr or 175,
        "max_hr": u.max_hr or 195,
        "w_prime": u.w_prime,
        "cp_actual": getattr(u, "cp_actual", None),
        "intervals_athlete_id": ath_id or "",
        "intervals_conectado": bool(ath_id and has_key),
        "disponibilidad": u.disponibilidad_json,
    }


def limpiar_duplicados_calendario(db: Session, usuario_id: Optional[int] = None) -> int:
    """
    Elimina filas duplicadas en `entrenamientos_programados` para el mismo (usuario_id, fecha_programada).
    Conserva una única sesión por día (priorizando 'Completado' y, en empate, el ID más reciente).
    """
    q = db.query(models.EntrenamientoProgramado)
    if usuario_id is not None:
        q = q.filter(models.EntrenamientoProgramado.usuario_id == usuario_id)
    filas = q.order_by(models.EntrenamientoProgramado.id.desc()).all()

    vistos: Dict[tuple, models.EntrenamientoProgramado] = {}
    a_borrar: List[models.EntrenamientoProgramado] = []
    for fila in filas:
        clave = (fila.usuario_id, fila.fecha_programada)
        if clave not in vistos:
            vistos[clave] = fila
        else:
            prev = vistos[clave]
            # Si la fila actual está completada y la previa no, intercambiamos cuál conservamos
            if fila.estado == "Completado" and prev.estado != "Completado":
                a_borrar.append(prev)
                vistos[clave] = fila
            else:
                a_borrar.append(fila)

    for dup in a_borrar:
        db.delete(dup)
    if a_borrar:
        db.commit()
    return len(a_borrar)


@app.on_event("startup")
def asegurar_usuario_inicial():
    db = SessionLocal()
    try:
        usuario_principal = db.query(models.Usuario).filter(models.Usuario.id == 1).first()
        if not usuario_principal:
            nuevo_usuario = models.Usuario(
                id=1,
                email="diego@allue.com",
                nombre="Diego Allue",
                password_hash=hash_password("123456"),
                token_sesion="token_diego_inicial",
                intervals_athlete_id=DEFAULT_ATHLETE_ID,
                intervals_api_key=DEFAULT_API_KEY,
                ftp_actual=305,
                peso_actual=71.0,
                lthr=178,
                max_hr=200
            )
            db.add(nuevo_usuario)
            db.commit()
        else:
            if not usuario_principal.password_hash:
                usuario_principal.password_hash = hash_password("123456")
            if not usuario_principal.intervals_athlete_id and DEFAULT_ATHLETE_ID:
                usuario_principal.intervals_athlete_id = DEFAULT_ATHLETE_ID
            if not usuario_principal.intervals_api_key and DEFAULT_API_KEY:
                usuario_principal.intervals_api_key = DEFAULT_API_KEY
            db.commit()
        limpiar_duplicados_calendario(db)
        sincronizar_secuencias()
    except Exception as e:
        print(f"Nota sobre el usuario inicial: {e}")
    finally:
        db.close()


def obtener_usuario_actual(
    authorization: Optional[str] = Header(None),
    token_query: Optional[str] = Query(None, alias="token"),
    db: Session = Depends(get_db)
) -> models.Usuario:
    token = None
    if authorization and authorization.startswith("Bearer "):
        token = authorization.replace("Bearer ", "").strip()
    elif token_query:
        token = token_query.strip()

    if token:
        usuario = db.query(models.Usuario).filter(models.Usuario.token_sesion == token).first()
        if usuario:
            return usuario
        raise HTTPException(status_code=401, detail="Sesión expirada o inválida. Vuelve a iniciar sesión.")

    usuario_default = db.query(models.Usuario).filter(models.Usuario.id == 1).first()
    if not usuario_default:
        raise HTTPException(status_code=401, detail="No hay sesión activa. Inicia sesión primero.")
    return usuario_default


class RegistroPayload(BaseModel):
    nombre: str
    email: str
    password: str
    ftp_actual: Optional[int] = 250
    peso_actual: Optional[float] = 70.0
    lthr: Optional[int] = 175
    max_hr: Optional[int] = 195
    intervals_athlete_id: Optional[str] = None
    intervals_api_key: Optional[str] = None


class LoginPayload(BaseModel):
    email: str
    password: str


class ActualizarPerfilPayload(BaseModel):
    nombre: Optional[str] = None
    ftp_actual: Optional[int] = None
    peso_actual: Optional[float] = None
    lthr: Optional[int] = None
    max_hr: Optional[int] = None
    intervals_athlete_id: Optional[str] = None
    intervals_api_key: Optional[str] = None


class MensajeHistorial(BaseModel):
    rol: str
    texto: str


class MensajeChat(BaseModel):
    texto: str
    historial: Optional[List[MensajeHistorial]] = []


class CheckinDiarioPayload(BaseModel):
    fecha: Optional[str] = None
    sensacion_piernas: str = "normales"
    minutos_disponibles: int = 90
    entorno: str = "Indoor"
    notas: Optional[str] = None


class DisponibilidadPayload(BaseModel):
    horas_por_dia: Dict[str, float]


class NuevoObjetivoPayload(BaseModel):
    nombre: str
    fecha_meta: str
    prioridad: str = "B"
    tipo_evento: Optional[str] = "Gran Fondo"
    detalles_evento: Optional[str] = None


DIAS_ES = ["lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo"]


def nombre_dia(fecha) -> str:
    return DIAS_ES[fecha.weekday()]


def credenciales_intervals(usuario: models.Usuario):
    ath_id = (usuario.intervals_athlete_id or "").strip()
    api_k = (usuario.intervals_api_key or "").strip()
    if not ath_id and usuario.id == 1:
        ath_id = DEFAULT_ATHLETE_ID or ""
    if not api_k and usuario.id == 1:
        api_k = DEFAULT_API_KEY or ""

    if not ath_id or not api_k:
        return "", {}

    if api_k.startswith("BEARER:"):
        token_oauth = api_k.replace("BEARER:", "", 1).strip()
        return ath_id, {"headers": {"Authorization": f"Bearer {token_oauth}"}}

    return ath_id, {"auth": ("API_KEY", api_k)}


def _obtener_tss_diarios_7d(db: Session, usuario_id: int) -> List[float]:
    """Construye la serie diaria de TSS de los últimos 7 días (incluyendo 0 en días de descanso) para Foster (1998)."""
    hoy = phys.hoy_local()
    hace_7d = datetime.combine(hoy - timedelta(days=6), datetime.min.time())
    acts_7d = db.query(models.Activity).filter(
        models.Activity.usuario_id == usuario_id,
        models.Activity.start_date_local >= hace_7d
    ).all()
    por_dia: Dict[str, float] = {}
    for a in acts_7d:
        if not a.start_date_local:
            continue
        f_key = a.start_date_local.strftime("%Y-%m-%d")
        por_dia[f_key] = por_dia.get(f_key, 0.0) + float(a.tss or 0.0)
    return [por_dia.get((hoy - timedelta(days=6 - i)).strftime("%Y-%m-%d"), 0.0) for i in range(7)]


def obtener_telemetria_intervals_en_vivo(db: Session, usuario: models.Usuario, forzar: bool = False):
    """Consulta perfil, 60 días de Wellness y curva MMP 42d en Intervals.icu para Plews/Altini + CP/W' + Foster + PMC."""
    ahora = phys.ahora_local()
    uid = usuario.id
    cache_usr = _TELEMETRIA_CACHE.get(uid)
    if (
        not forzar
        and cache_usr
        and cache_usr.get("data") is not None
        and cache_usr.get("timestamp") is not None
        and (ahora - cache_usr["timestamp"]).total_seconds() < 300
    ):
        return cache_usr["data"]

    act_con_ftp = db.query(models.Activity).filter(
        models.Activity.usuario_id == uid,
        models.Activity.icu_ftp.isnot(None)
    ).order_by(models.Activity.start_date_local.desc()).first()

    ftp = (usuario.ftp_actual if usuario.ftp_actual else None) or (act_con_ftp.icu_ftp if act_con_ftp else 250)
    peso = (usuario.peso_actual if usuario.peso_actual else 70.0)
    lthr = (usuario.lthr if usuario.lthr else 175)
    max_hr = (usuario.max_hr if usuario.max_hr else 195)
    w_prime = usuario.w_prime
    cp_live = getattr(usuario, "cp_actual", None)
    power_curve_data = None
    if getattr(usuario, "power_curve_json", None):
        try:
            power_curve_data = json.loads(usuario.power_curve_json)
        except Exception:
            power_curve_data = None

    hrv_rmssd = None
    resting_hr = None
    sleep_hours = None
    peso_api = None
    ctl_live = round(act_con_ftp.icu_ctl, 1) if (act_con_ftp and act_con_ftp.icu_ctl) else 0.0
    atl_live = round(act_con_ftp.icu_atl, 1) if (act_con_ftp and act_con_ftp.icu_atl) else 0.0
    wellness_60d: List[dict] = []

    ath_id, auth_kwargs = credenciales_intervals(usuario)

    if ath_id and auth_kwargs:
        try:
            with httpx.Client(timeout=6.0) as client_http:
                resp_ath = client_http.get(f"{BASE_URL}/{ath_id}", **auth_kwargs)
                if resp_ath.status_code == 200:
                    data = resp_ath.json()
                    if data.get("name") and (not usuario.nombre or usuario.nombre.startswith("Ciclista")):
                        usuario.nombre = data["name"]
                    peso_api = data.get("icu_weight") or data.get("weight")
                    if peso_api:
                        peso = round(float(peso_api), 1)
                    if data.get("icu_resting_hr"):
                        resting_hr = int(data["icu_resting_hr"])

                    sport_settings = data.get("sportSettings") or []
                    if isinstance(sport_settings, dict):
                        sport_settings = list(sport_settings.values())

                    for s in sport_settings:
                        if not isinstance(s, dict):
                            continue
                        tipos = s.get("types") or []
                        if "Ride" in tipos or "VirtualRide" in tipos or s.get("ftp"):
                            if s.get("ftp"):
                                ftp = int(s["ftp"])
                            elif s.get("indoor_ftp"):
                                ftp = int(s["indoor_ftp"])
                            if s.get("lthr"):
                                lthr = int(s["lthr"])
                            if s.get("max_hr"):
                                max_hr = int(s["max_hr"])
                            if s.get("w_prime"):
                                w_prime = int(s["w_prime"])
                            break

                # Ventana de 60 días para algoritmo Plews/Altini (lnRMSSD 7d vs 60d SWC + CV%)
                oldest_w = (ahora - timedelta(days=60)).strftime("%Y-%m-%d")
                newest_w = ahora.strftime("%Y-%m-%d")
                resp_well = client_http.get(
                    f"{BASE_URL}/{ath_id}/wellness",
                    params={"oldest": oldest_w, "newest": newest_w},
                    **auth_kwargs
                )
                if resp_well.status_code == 200:
                    well_list = resp_well.json()
                    if isinstance(well_list, list) and well_list:
                        wellness_60d = well_list
                        for w in reversed(well_list):
                            if not isinstance(w, dict):
                                continue
                            if w.get("weight") and not peso_api:
                                peso = round(float(w["weight"]), 1)
                            if w.get("hrv") and hrv_rmssd is None:
                                hrv_rmssd = round(float(w["hrv"]), 1)
                            if w.get("restingHR") and resting_hr is None:
                                resting_hr = int(w["restingHR"])
                            if w.get("sleepSecs") and sleep_hours is None:
                                sleep_hours = round(float(w["sleepSecs"]) / 3600.0, 1)
                            if w.get("ctl") is not None and ctl_live == 0.0:
                                ctl_live = round(float(w["ctl"]), 1)
                            if w.get("atl") is not None and atl_live == 0.0:
                                atl_live = round(float(w["atl"]), 1)

                # Curva de potencia MMP 42d para Potencia Crítica (CP), W' y Fenotipo Coggan
                try:
                    resp_pc = client_http.get(
                        f"{BASE_URL}/{ath_id}/power-curves.json",
                        params={"curves": "42d", "type": "Ride"},
                        **auth_kwargs
                    )
                    if resp_pc.status_code == 200:
                        pc_raw = resp_pc.json()
                        pc_item = None
                        if isinstance(pc_raw, dict):
                            if isinstance(pc_raw.get("list"), list) and pc_raw["list"]:
                                pc_item = pc_raw["list"][0]
                            elif pc_raw.get("secs") or pc_raw.get("watts") or pc_raw.get("cp"):
                                pc_item = pc_raw
                        elif isinstance(pc_raw, list) and pc_raw:
                            pc_item = pc_raw[0]

                        if isinstance(pc_item, dict):
                            # Extraer solo puntos clave para mantener el JSON compacto en BD
                            secs_all = pc_item.get("secs") or []
                            watts_all = pc_item.get("watts") or pc_item.get("values") or []
                            puntos_clave = [1, 5, 15, 30, 60, 180, 300, 600, 720, 1200, 1800, 3600]
                            secs_sel, watts_sel = [], []
                            if secs_all and watts_all and len(secs_all) == len(watts_all):
                                mapa_pc = {int(s): float(w) for s, w in zip(secs_all, watts_all) if w}
                                for t in puntos_clave:
                                    if t in mapa_pc:
                                        secs_sel.append(t)
                                        watts_sel.append(round(mapa_pc[t], 1))
                            power_curve_data = {
                                "secs": secs_sel,
                                "watts": watts_sel,
                                "cp": pc_item.get("cp") or (pc_item.get("mmp_model") or {}).get("cp"),
                                "w_prime": pc_item.get("w_prime") or (pc_item.get("mmp_model") or {}).get("wPrime"),
                            }
                            if power_curve_data.get("cp"):
                                cp_live = round(float(power_curve_data["cp"]))
                            if power_curve_data.get("w_prime"):
                                w_prime = round(float(power_curve_data["w_prime"]))
                            usuario.power_curve_json = json.dumps(power_curve_data)
                except Exception:
                    pass

            usuario.ftp_actual = ftp
            usuario.peso_actual = peso
            usuario.lthr = lthr
            usuario.max_hr = max_hr
            if w_prime:
                usuario.w_prime = w_prime
            if cp_live:
                usuario.cp_actual = cp_live
            db.commit()
        except Exception as e:
            print(f"Aviso telemetría Intervals.icu usuario {uid}: {e}")

    perfil_potencia = phys.analizar_perfil_potencia_cp(
        power_curve=power_curve_data,
        ftp=int(ftp),
        peso=float(peso),
        w_prime_usuario=w_prime,
    )
    cp_efectivo = cp_live or perfil_potencia["cp_w"]
    wp_efectivo = w_prime or perfil_potencia["w_prime_j"]

    tss_diarios_7d = _obtener_tss_diarios_7d(db, uid)
    tsb_live = round(ctl_live - atl_live, 1)
    readiness = phys.calcular_readiness_plews_altini(
        wellness_60d=wellness_60d,
        ctl=ctl_live,
        atl=atl_live,
        tsb=tsb_live,
        sleep_hours=sleep_hours,
        tss_diarios_7d=tss_diarios_7d,
    )

    resultado = {
        "ftp": int(ftp),
        "cp": int(cp_efectivo),
        "peso": float(peso),
        "wkg": round(float(ftp) / max(40.0, float(peso)), 2),
        "lthr": int(lthr),
        "max_hr": int(max_hr),
        "w_prime": int(wp_efectivo),
        "hrv": hrv_rmssd,
        "resting_hr": resting_hr,
        "sleep_hours": sleep_hours,
        "ctl": ctl_live,
        "atl": atl_live,
        "tsb": tsb_live,
        "readiness": readiness,
        "perfil_potencia": perfil_potencia,
    }
    _TELEMETRIA_CACHE[uid] = {"timestamp": ahora, "data": resultado}
    return resultado


def calcular_niveles_progresion(db: Session, usuario_id: int, ftp: int, peso: float = 70.0):
    hace_42d = datetime.now() - timedelta(days=42)
    acts = db.query(models.Activity).filter(
        models.Activity.usuario_id == usuario_id,
        models.Activity.start_date_local >= hace_42d
    ).all()

    if not acts:
        return {
            "resistencia_z2": 4.0,
            "tempo_torque": 3.8,
            "sweet_spot": 4.2,
            "umbral_ftp": 3.8,
            "vo2max": 3.2,
            "durabilidad_kj": 3.9,
            "distribucion": {
                "z1_z2_pct": 78,
                "z3_z4_pct": 16,
                "z5_pct": 6,
                "polarization_index": 1.47,
                "es_polarizado": False,
                "modelo": "Piramidal Base",
                "fuente_tid": "Sin actividades recientes (base inicial)",
            }
        }

    peso_ref = max(42.0, float(peso or 70.0))
    horas_totales = sum(((a.moving_time or 0) / 3600.0) for a in acts)
    horas_sem = horas_totales / 6.0
    max_horas = max(((a.moving_time or 0) / 3600.0) for a in acts)
    desnivel_medio_salida = sum((a.total_elevation_gain or 0) for a in acts) / max(1, len(acts))

    # TID real (icu_zone_times si disponible) + Polarization-Index de Treff et al. (2019)
    tid = phys.extraer_tid_real_actividades(acts, ftp)

    salidas_ss = 0
    salidas_umbral = 0
    salidas_vo2 = 0
    salidas_durabilidad_22 = 0
    salidas_durabilidad_30 = 0

    for a in acts:
        np_act = a.normalized_power or (ftp * 0.66)
        ap_act = getattr(a, "average_watts", None) or np_act
        if_act = np_act / max(150, ftp)
        kj_act = getattr(a, "work_kj", None) or ((ap_act * (a.moving_time or 0)) / 1000.0)
        kj_kg = kj_act / peso_ref
        if kj_kg >= 22.0:
            salidas_durabilidad_22 += 1
        if kj_kg >= 30.0:
            salidas_durabilidad_30 += 1

        if 0.76 <= if_act <= 0.94:
            salidas_ss += 1
        elif 0.94 < if_act <= 1.03:
            salidas_umbral += 1
        elif if_act > 1.03:
            salidas_vo2 += 1

    z5_pct = tid["z5_pct"]
    lvl_z2 = round(min(9.5, max(2.5, 3.2 + (horas_sem * 0.42) + min(2.2, max_horas * 0.35))), 1)
    lvl_torque = round(min(9.4, max(2.5, 3.0 + (desnivel_medio_salida / 420.0) * 1.4 + min(2.0, salidas_ss * 0.25))), 1)
    lvl_ss = round(min(9.4, max(2.5, 3.4 + min(4.8, salidas_ss * 0.55))), 1)
    lvl_ftp = round(min(9.2, max(2.4, 3.0 + min(4.5, salidas_umbral * 0.85) + min(1.5, salidas_ss * 0.18))), 1)
    lvl_vo2 = round(min(9.2, max(2.2, 2.8 + min(5.2, salidas_vo2 * 0.95) + (z5_pct * 0.12))), 1)
    lvl_durabilidad = round(min(9.5, max(2.5, 3.2 + min(3.8, salidas_durabilidad_22 * 0.60) + min(2.0, salidas_durabilidad_30 * 0.75))), 1)

    return {
        "resistencia_z2": lvl_z2,
        "tempo_torque": lvl_torque,
        "sweet_spot": lvl_ss,
        "umbral_ftp": lvl_ftp,
        "vo2max": lvl_vo2,
        "durabilidad_kj": lvl_durabilidad,
        "distribucion": tid,
    }


def cargar_estructura(texto):
    if not texto:
        return None
    try:
        datos = json.loads(texto)
    except (ValueError, TypeError):
        return None
    return datos if isinstance(datos, list) and datos else None


def estructura_a_texto_intervals(estructura):
    def cadencia(valor):
        limpio = str(valor or "").lower().replace("rpm", "").replace(" ", "").strip()
        return f" {limpio}rpm" if limpio else ""

    def tiempo(minutos):
        segundos = round(float(minutos) * 60)
        mins, segs = divmod(segundos, 60)
        if mins and segs:
            return f"{mins}m{segs}s"
        return f"{mins}m" if mins else f"{segs}s"

    lineas = []
    for b in estructura:
        lineas.append("")
        if b.get("tipo") == "intervalos":
            lineas.append(f"{b['etiqueta']} {b['repeticiones']}x")
            lineas.append(f"- {tiempo(b['trabajo_min'])} {b['trabajo_ftp_pct']}%{cadencia(b.get('trabajo_cadencia'))}")
            if b["recuperacion_min"] > 0:
                lineas.append(f"- {tiempo(b['recuperacion_min'])} {b['recuperacion_ftp_pct']}%")
        else:
            lineas.append(b["etiqueta"])
            lineas.append(f"- {tiempo(b['duracion_min'])} {b['ftp_pct']}%{cadencia(b.get('cadencia'))}")
    return "\n".join(lineas).strip()


def extraer_sesiones_de_json_truncado(error_str: str):
    if "failed_generation" not in error_str and '"sesiones"' not in error_str:
        return None
    objetos_sesion = []
    partes = error_str.split('"fecha"')
    for p in partes[1:]:
        fragmento = '{"fecha"' + p
        idx_cierre = fragmento.find('{"fecha"', 1)
        if idx_cierre != -1:
            fragmento = fragmento[:idx_cierre]
        fragmento_limpio = fragmento.replace('\\n', '\n').replace('\\"', '"')
        m_fecha = re.search(r'"fecha"\s*:\s*"(\d{4}-\d{2}-\d{2})"', fragmento_limpio)
        m_tipo = re.search(r'"tipo_sesion"\s*:\s*"([^"]+)"', fragmento_limpio)
        m_entorno = re.search(r'"entorno"\s*:\s*"([^"]+)"', fragmento_limpio)
        m_dur = re.search(r'"duracion_minutos"\s*:\s*(\d+)', fragmento_limpio)
        m_tss = re.search(r'"tss"\s*:\s*(\d+)', fragmento_limpio)
        m_nota = re.search(r'"nota_entrenador"\s*:\s*"([^"]+)"', fragmento_limpio)
        if m_fecha and m_tipo and m_dur:
            objetos_sesion.append({
                "fecha": m_fecha.group(1),
                "tipo_sesion": m_tipo.group(1),
                "entorno": m_entorno.group(1) if m_entorno else "Outdoor",
                "duracion_minutos": int(m_dur.group(1)),
                "tss": int(m_tss.group(1)) if m_tss else 0,
                "nota_entrenador": m_nota.group(1) if m_nota else "Sesión estructurada para el bloque activo."
            })
    return objetos_sesion if objetos_sesion else None


def formatear_respuesta_semanal_markdown(
    guardado: list,
    ftp: int,
    auditoria: Optional[List[str]] = None,
    pmc_proyeccion: Optional[dict] = None,
) -> str:
    tarjetas_dia = []
    tss_total = 0

    for s in guardado:
        dia_cap = s["dia"].capitalize()
        dur_h = f"{s['duracion_min'] // 60}h {s['duracion_min'] % 60:02d}m" if s["duracion_min"] >= 60 else f"{s['duracion_min']}m"
        tss_total += s["tss"]

        pasos_txt = []
        for b in s.get("bloques", []):
            if b.get("tipo") == "intervalos":
                w_trab = round(ftp * (b["trabajo_ftp_pct"] / 100.0))
                w_rec = round(ftp * (b["recuperacion_ftp_pct"] / 100.0))
                pasos_txt.append(
                    f"{b['repeticiones']}x {b['trabajo_min']} min a ~{w_trab}W ({b['trabajo_ftp_pct']}%) con {b['recuperacion_min']} min suaves a {w_rec}W"
                )
            else:
                w_cont = round(ftp * (b["ftp_pct"] / 100.0))
                pasos_txt.append(f"{b['etiqueta']}: {b['duracion_min']} min a ~{w_cont}W")

        encabezado_dia = f"**{dia_cap} ({s['fecha'][5:]}) · {s['sesion']}**"
        if s["duracion_min"] <= 0:
            tarjetas_dia.append(f"{encabezado_dia}\nDescanso total para asimilar la carga y recuperar piernas.")
        else:
            detalle = " → ".join(pasos_txt) if pasos_txt else "Rodaje aeróbico constante."
            tarjetas_dia.append(
                f"{encabezado_dia}\n"
                f"{s['entorno']} · {dur_h} · {s['tss']} TSS\n"
                f"{detalle}"
            )

    bloque_pmc = ""
    if pmc_proyeccion and pmc_proyeccion.get("ctl_proyectado") is not None:
        bloque_pmc = (
            f"\n\n### Cómo acabarás la semana\n"
            f"Terminarás con una forma (CTL) de **{pmc_proyeccion['ctl_proyectado']}** "
            f"({pmc_proyeccion['ramp_rate_proyectado']:+.1f} esta semana) y frescura (TSB) de **{pmc_proyeccion['tsb_proyectado']:+.1f}**."
        )

    ajustes_relevantes = [a for a in (auditoria or []) if not a.startswith("Plan auditado 100%")]
    bloque_audit = ""
    if ajustes_relevantes:
        bloque_audit = "\n\n### Ajustes aplicados automáticamente\n" + "\n".join(f"- {a}" for a in ajustes_relevantes)

    return (
        f"He actualizado tu agenda con **{tss_total} TSS** repartidos así (referencia FTP {ftp}W):\n\n"
        + "\n\n".join(tarjetas_dia)
        + bloque_pmc
        + bloque_audit
        + "\n\n### Consejos clave\n"
        "- En salidas de 75–120 min apunta a **60 g de carbohidratos/hora**; si superas las 2h 30m sube a **80–90 g/h** con hidratación y sales.\n"
        "- En los bloques suaves Z2 mantén un pedaleo constante sin picos para construir eficiencia sin acumular fatiga extra."
    )


# ============================================================================
# ENDPOINTS OAUTH2 OFICIAL DE INTERVALS.ICU + GESTIÓN DE CUENTA
# ============================================================================
@app.get("/api/auth/intervals/login-url")
def obtener_url_oauth_intervals(
    authorization: Optional[str] = Header(None),
    db: Session = Depends(get_db)
):
    state = secrets.token_urlsafe(24)
    usuario_id_actual = None
    if authorization and authorization.startswith("Bearer "):
        tok = authorization.replace("Bearer ", "").strip()
        u_actual = db.query(models.Usuario).filter(models.Usuario.token_sesion == tok).first()
        if u_actual:
            usuario_id_actual = u_actual.id

    _OAUTH_PENDING_STATES[state] = {
        "status": "pending",
        "created_at": phys.ahora_local(),
        "usuario_id": usuario_id_actual,
    }

    if not INTERVALS_CLIENT_ID:
        return {
            "oauth_configurado": False,
            "state": state,
            "mensaje": "Falta configurar INTERVALS_CLIENT_ID en las variables de entorno de Render.",
            "registro_intervals_url": "https://intervals.icu/"
        }

    redirect_uri = INTERVALS_REDIRECT_URI or f"{BACKEND_PUBLIC_URL}/api/auth/intervals/callback"
    scope = "ACTIVITY:READ,WELLNESS:READ,CALENDAR:WRITE,SETTINGS:READ"
    query_str = urlencode({
        "client_id": INTERVALS_CLIENT_ID,
        "redirect_uri": redirect_uri,
        "scope": scope,
        "state": state,
    })
    authorize_url = f"https://intervals.icu/oauth/authorize?{query_str}"
    return {
        "oauth_configurado": True,
        "state": state,
        "redirect_uri": redirect_uri,
        "authorize_url": authorize_url,
        "registro_intervals_url": "https://intervals.icu/"
    }


@app.get("/api/auth/intervals/callback", response_class=HTMLResponse)
@app.get("/callback", response_class=HTMLResponse)
def oauth_intervals_callback(
    code: Optional[str] = None,
    state: Optional[str] = None,
    error: Optional[str] = None,
    db: Session = Depends(get_db)
):
    if error or not code:
        if state and state in _OAUTH_PENDING_STATES:
            _OAUTH_PENDING_STATES[state] = {"status": "error", "detail": error or "Cancelado"}
        return """
        <html><body style="background:#020617;color:#f8fafc;font-family:sans-serif;text-align:center;padding:50px;">
            <h2 style="color:#f43f5e;">Autorización cancelada</h2>
            <p>Puedes cerrar esta ventana y volver a VeloCoach Pro.</p>
        </body></html>
        """

    try:
        with httpx.Client(timeout=10.0) as client_http:
            resp = client_http.post(
                "https://intervals.icu/api/oauth/token",
                data={
                    "client_id": INTERVALS_CLIENT_ID,
                    "client_secret": INTERVALS_CLIENT_SECRET,
                    "code": code,
                }
            )

        if resp.status_code != 200:
            raise Exception(f"Fallo canjeando token OAuth: {resp.text}")

        token_data = resp.json()
        access_token = token_data.get("access_token")
        athlete_info = token_data.get("athlete") or {}
        athlete_id = str(athlete_info.get("id") or "").strip()
        athlete_name = athlete_info.get("name") or "Ciclista Intervals"
        athlete_email = (athlete_info.get("email") or f"{athlete_id}@intervals.icu").lower()

        if not access_token or not athlete_id:
            raise Exception("Intervals.icu no devolvió athlete_id o access_token.")

        pending_info = _OAUTH_PENDING_STATES.get(state) if state else None
        usuario = None
        if pending_info and pending_info.get("usuario_id"):
            usuario = db.query(models.Usuario).filter(models.Usuario.id == pending_info["usuario_id"]).first()

        if not usuario:
            usuario = db.query(models.Usuario).filter(
                models.Usuario.intervals_athlete_id == athlete_id
            ).first() or db.query(models.Usuario).filter(
                models.Usuario.email == athlete_email
            ).first()

        sincronizar_secuencias()
        token_sesion = secrets.token_urlsafe(32)

        if not usuario:
            usuario = models.Usuario(
                email=athlete_email,
                nombre=athlete_name,
                intervals_athlete_id=athlete_id,
                intervals_api_key=f"BEARER:{access_token}",
                token_sesion=token_sesion,
                ftp_actual=250,
                peso_actual=70.0,
                lthr=175,
                max_hr=195,
            )
            db.add(usuario)
        else:
            usuario.nombre = athlete_name or usuario.nombre
            usuario.intervals_athlete_id = athlete_id
            usuario.intervals_api_key = f"BEARER:{access_token}"
            usuario.token_sesion = token_sesion

        db.commit()
        db.refresh(usuario)
        obtener_telemetria_intervals_en_vivo(db, usuario, forzar=True)

        if state:
            _OAUTH_PENDING_STATES[state] = {
                "status": "completed",
                "token": token_sesion,
                "usuario": serializar_usuario(usuario),
                "created_at": datetime.now()
            }

        return f"""
        <html><body style="background:#020617;color:#f8fafc;font-family:sans-serif;text-align:center;padding:50px;">
            <div style="max-width:400px;margin:0 auto;background:#0f172a;padding:30px;border-radius:20px;border:1px solid #10b981;">
                <div style="font-size:42px;">🚴‍♂️✅</div>
                <h2 style="color:#10b981;">¡Hola, {usuario.nombre}!</h2>
                <p style="color:#cbd5e1;line-height:1.5;">Tu cuenta de <b>Intervals.icu ({athlete_id})</b> se ha vinculado automáticamente con VeloCoach IA.</p>
                <p style="color:#38bdf8;font-weight:bold;margin-top:20px;">Ya puedes volver a la aplicación.</p>
            </div>
        </body></html>
        """
    except Exception as e:
        if state:
            _OAUTH_PENDING_STATES[state] = {"status": "error", "detail": str(e)}
        return f"""
        <html><body style="background:#020617;color:#f8fafc;font-family:sans-serif;text-align:center;padding:50px;">
            <h2 style="color:#f43f5e;">Error al vincular con Intervals.icu</h2>
            <p>{str(e)}</p>
        </body></html>
        """


@app.get("/api/auth/intervals/poll/{state}")
def consultar_estado_oauth(state: str):
    info = _OAUTH_PENDING_STATES.get(state)
    if not info:
        return {"status": "not_found"}
    if info.get("status") == "completed":
        datos = _OAUTH_PENDING_STATES.pop(state, info)
        return {"status": "completed", "token": datos["token"], "usuario": datos["usuario"]}
    return {"status": info.get("status", "pending"), "detail": info.get("detail")}


@app.post("/api/auth/register")
def registrar_usuario(payload: RegistroPayload, db: Session = Depends(get_db)):
    email_limpio = payload.email.strip().lower()
    if not email_limpio or not payload.password or len(payload.password) < 4:
        raise HTTPException(status_code=400, detail="Introduce un email válido y una contraseña de al menos 4 caracteres.")

    existente = db.query(models.Usuario).filter(models.Usuario.email == email_limpio).first()
    if existente:
        raise HTTPException(status_code=400, detail="Este email ya está registrado. Inicia sesión con tu cuenta.")

    token = secrets.token_urlsafe(32)
    nuevo = models.Usuario(
        email=email_limpio,
        nombre=payload.nombre.strip() or "Ciclista",
        password_hash=hash_password(payload.password),
        token_sesion=token,
        ftp_actual=payload.ftp_actual or 250,
        peso_actual=payload.peso_actual or 70.0,
        lthr=payload.lthr or 175,
        max_hr=payload.max_hr or 195,
        intervals_athlete_id=(payload.intervals_athlete_id or "").strip() or None,
        intervals_api_key=(payload.intervals_api_key or "").strip() or None,
    )
    try:
        db.add(nuevo)
        db.commit()
    except Exception:
        db.rollback()
        sincronizar_secuencias()
        try:
            db.add(nuevo)
            db.commit()
        except Exception as e2:
            db.rollback()
            raise HTTPException(status_code=400, detail=f"Error en el registro: {str(e2)}")

    db.refresh(nuevo)

    if nuevo.intervals_athlete_id and nuevo.intervals_api_key:
        obtener_telemetria_intervals_en_vivo(db, nuevo, forzar=True)

    return {"status": "success", "token": token, "usuario": serializar_usuario(nuevo)}


@app.post("/api/auth/login")
def login_usuario(payload: LoginPayload, db: Session = Depends(get_db)):
    email_limpio = payload.email.strip().lower()
    usuario = db.query(models.Usuario).filter(models.Usuario.email == email_limpio).first()
    if not usuario:
        raise HTTPException(status_code=401, detail="No existe ninguna cuenta con ese email.")

    hash_intento = hash_password(payload.password)
    if usuario.password_hash and usuario.password_hash != hash_intento:
        raise HTTPException(status_code=401, detail="Contraseña incorrecta.")

    if not usuario.password_hash:
        usuario.password_hash = hash_intento

    token = secrets.token_urlsafe(32)
    usuario.token_sesion = token
    db.commit()
    db.refresh(usuario)
    return {"status": "success", "token": token, "usuario": serializar_usuario(usuario)}


@app.get("/api/auth/me")
def obtener_perfil_actual(
    usuario: models.Usuario = Depends(obtener_usuario_actual),
    db: Session = Depends(get_db)
):
    return {"status": "success", "usuario": serializar_usuario(usuario)}


@app.put("/api/auth/perfil")
def actualizar_perfil_usuario(
    payload: ActualizarPerfilPayload,
    usuario: models.Usuario = Depends(obtener_usuario_actual),
    db: Session = Depends(get_db)
):
    if payload.nombre is not None and payload.nombre.strip():
        usuario.nombre = payload.nombre.strip()
    if payload.ftp_actual is not None and payload.ftp_actual > 50:
        usuario.ftp_actual = int(payload.ftp_actual)
    if payload.peso_actual is not None and payload.peso_actual > 30:
        usuario.peso_actual = float(payload.peso_actual)
    if payload.lthr is not None and payload.lthr > 80:
        usuario.lthr = int(payload.lthr)
    if payload.max_hr is not None and payload.max_hr > 100:
        usuario.max_hr = int(payload.max_hr)
    if payload.intervals_athlete_id is not None:
        usuario.intervals_athlete_id = payload.intervals_athlete_id.strip() or None
    if payload.intervals_api_key is not None and payload.intervals_api_key.strip():
        usuario.intervals_api_key = payload.intervals_api_key.strip()

    db.commit()
    db.refresh(usuario)
    obtener_telemetria_intervals_en_vivo(db, usuario, forzar=True)
    return {"status": "success", "usuario": serializar_usuario(usuario)}


@app.get("/")
def read_root():
    return {"status": "ok", "message": "Backend VeloCoach Pro Scientific Engine activo"}


# ============================================================================
# SINCRONIZACIÓN INTERVALS.ICU (CON Pw:Hr, EF, VI, kJ Y CONCILIACIÓN REAL)
# ============================================================================
@app.post("/sync")
async def sync_activities(
    usuario: models.Usuario = Depends(obtener_usuario_actual),
    db: Session = Depends(get_db)
):
    ath_id, auth_kwargs = credenciales_intervals(usuario)
    if not ath_id or not auth_kwargs:
        return {"status": "no_credentials", "message": "Conecta tu cuenta con Intervals.icu primero."}

    oldest = "2022-01-01T00:00:00"
    newest = datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
    url = f"{BASE_URL}/{ath_id}/activities"
    params = {"oldest": oldest, "newest": newest}

    try:
        async with httpx.AsyncClient(timeout=15.0) as client_http:
            response = await client_http.get(url, params=params, **auth_kwargs)

        if response.status_code != 200:
            return {"status": "cached", "message": "Usando datos locales (Intervals.icu no responde)"}
    except Exception:
        return {"status": "cached", "message": "Usando datos locales (Error de conexión)"}

    activities_data = response.json()
    inserted_count = 0
    updated_count = 0
    auto_completed_sessions = 0

    for act in activities_data:
        if act.get("type") == "Ride" and not act.get("device_watts"):
            continue

        raw_id = str(act.get("id"))
        act_pk = raw_id if usuario.id == 1 else f"u{usuario.id}_{raw_id}"

        existing_act = db.query(models.Activity).filter(models.Activity.id == act_pk).first()
        act_db = existing_act or models.Activity(id=act_pk, usuario_id=usuario.id)

        act_db.usuario_id = usuario.id
        act_db.icu_ctl = act.get("icu_ctl")
        act_db.icu_atl = act.get("icu_atl")
        act_db.name = act.get("name")
        act_db.type = act.get("type")

        if act.get("start_date_local"):
            act_db.start_date_local = datetime.fromisoformat(act.get("start_date_local").replace("Z", ""))

        act_db.moving_time = act.get("moving_time")
        act_db.distance = act.get("distance")
        act_db.total_elevation_gain = act.get("total_elevation_gain")
        act_db.tss = act.get("icu_training_load")
        act_db.normalized_power = act.get("icu_weighted_avg_watts")
        act_db.average_watts = act.get("icu_average_watts") or act.get("average_watts")
        act_db.average_heartrate = act.get("average_heartrate")
        act_db.icu_ftp = act.get("icu_ftp")
        act_db.is_race = act.get("race", False)

        # Métricas científicas avanzadas (Pw:Hr, EF, VI, IF, kJ)
        act_db.decoupling = act.get("decoupling")
        act_db.variability_index = act.get("icu_variability_index")
        if not act_db.variability_index and act_db.normalized_power and act_db.average_watts and act_db.average_watts > 0:
            act_db.variability_index = round(act_db.normalized_power / act_db.average_watts, 2)

        raw_if = act.get("icu_intensity")
        if raw_if is not None:
            act_db.intensity_factor = round(float(raw_if) / 100.0, 2) if float(raw_if) > 3.0 else round(float(raw_if), 2)

        act_db.efficiency_factor = act.get("icu_efficiency_factor")
        if not act_db.efficiency_factor and act_db.normalized_power and act_db.average_heartrate and act_db.average_heartrate > 70:
            act_db.efficiency_factor = round(act_db.normalized_power / act_db.average_heartrate, 3)

        raw_joules = act.get("icu_joules")
        if raw_joules:
            act_db.work_kj = round(float(raw_joules) / 1000.0, 1)
        elif act_db.average_watts and act_db.moving_time:
            act_db.work_kj = round((act_db.average_watts * act_db.moving_time) / 1000.0, 1)
        elif act_db.normalized_power and act_db.moving_time:
            act_db.work_kj = round((act_db.normalized_power * act_db.moving_time) / 1000.0, 1)

        raw_zone_times = act.get("icu_zone_times")
        if isinstance(raw_zone_times, list) and len(raw_zone_times) >= 5:
            try:
                act_db.zone_times_json = json.dumps(raw_zone_times)
            except Exception:
                pass

        if existing_act:
            updated_count += 1
        else:
            db.add(act_db)
            inserted_count += 1

        if act_db.start_date_local and (act_db.moving_time or 0) > 900:
            fecha_act = act_db.start_date_local.date()
            sesion_prog = db.query(models.EntrenamientoProgramado).filter(
                models.EntrenamientoProgramado.usuario_id == usuario.id,
                models.EntrenamientoProgramado.fecha_programada == fecha_act
            ).first()
            if sesion_prog and sesion_prog.duracion_minutos_planeada > 0:
                sesion_prog.estado = "Completado"
                sesion_prog.tss_real = int(act_db.tss or 0)
                sesion_prog.actividad_completada_id = act_pk
                auto_completed_sessions += 1

    db.commit()
    limpiar_duplicados_calendario(db, usuario.id)
    obtener_telemetria_intervals_en_vivo(db, usuario, forzar=True)

    return {
        "status": "success",
        "inserted": inserted_count,
        "updated": updated_count,
        "auto_completed": auto_completed_sessions,
        "total_processed": len(activities_data)
    }


@app.get("/api/actividad/{activity_id}/analisis")
def analizar_actividad_post_entreno(
    activity_id: str,
    usuario: models.Usuario = Depends(obtener_usuario_actual),
    db: Session = Depends(get_db)
):
    """Analizador post-entreno basado en VI, Pw:Hr, EF y cumplimiento frente a lo programado."""
    act = db.query(models.Activity).filter(
        models.Activity.id == activity_id,
        models.Activity.usuario_id == usuario.id
    ).first()
    if not act:
        raise HTTPException(status_code=404, detail="Actividad no encontrada.")

    telemetria = obtener_telemetria_intervals_en_vivo(db, usuario)
    sesion_prog = None
    if act.start_date_local:
        sesion_prog = db.query(models.EntrenamientoProgramado).filter(
            models.EntrenamientoProgramado.usuario_id == usuario.id,
            models.EntrenamientoProgramado.fecha_programada == act.start_date_local.date()
        ).first()

    return phys.analizar_ejecucion_actividad(act, sesion_prog, telemetria["ftp"], peso=telemetria["peso"])


@app.get("/api/ciencia/referencias")
def obtener_referencias_cientificas():
    """Devuelve toda la bibliografía revisada por pares (con DOIs) y modelos open-source integrados."""
    return {
        "status": "success",
        "modelos_open_source": [
            {
                "nombre": "GoldenCheetah (WPrime.cpp & Coggan.cpp)",
                "repositorio": "https://github.com/GoldenCheetah/GoldenCheetah",
                "algoritmos": "Ecuación diferencial W'bal Froncioni/Clarke, Potencia Normalizada (media móvil 30s^4), Banister PMC",
            },
            {
                "nombre": "Intervals.icu REST API",
                "repositorio": "https://intervals.icu/",
                "algoritmos": "Telemetría en vivo: icu_zone_times (TiZ real), power-curves MMP 42d (CP/W'), Wellness HRV/RHR 60d",
            },
        ],
        "estudios": refs.listar_bibliografia_completa(),
    }


@app.post("/api/disponibilidad")
def guardar_disponibilidad_semanal(
    payload: DisponibilidadPayload,
    usuario: models.Usuario = Depends(obtener_usuario_actual),
    db: Session = Depends(get_db)
):
    orden = ["L", "M", "X", "J", "V", "S", "D"]
    partes = []
    total_h = 0.0
    for d in orden:
        h = max(0.0, round(float(payload.horas_por_dia.get(d, 0)), 1))
        total_h += h
        h_str = f"{int(h)}h" if h.is_integer() else f"{h}h"
        partes.append(f"{d}={h_str}")
    resumen_disp = f"{', '.join(partes)} (Máx: {round(total_h, 1)}h/sem)"

    usuario.disponibilidad_json = resumen_disp
    obj = db.query(models.Objetivo).filter(
        models.Objetivo.usuario_id == usuario.id,
        models.Objetivo.activo == True
    ).order_by(models.Objetivo.prioridad.asc()).first()
    if obj:
        obj.disponibilidad_semanal = resumen_disp

    # Aplicar de inmediato la nueva disponibilidad a las sesiones futuras pendientes ya programadas
    disp_map = phys.parsear_disponibilidad_diaria(resumen_disp)
    hoy_l = phys.hoy_local()
    pendientes_futuras = db.query(models.EntrenamientoProgramado).filter(
        models.EntrenamientoProgramado.usuario_id == usuario.id,
        models.EntrenamientoProgramado.fecha_programada >= hoy_l,
        models.EntrenamientoProgramado.estado != "Completado",
        models.EntrenamientoProgramado.actividad_completada_id.is_(None),
    ).all()

    ajustadas = 0
    if pendientes_futuras and disp_map:
        telemetria = obtener_telemetria_intervals_en_vivo(db, usuario)
        niveles = calcular_niveles_progresion(db, usuario.id, telemetria["ftp"], peso=telemetria["peso"])
        for ses in pendientes_futuras:
            wd = ses.fecha_programada.weekday()
            if wd not in disp_map:
                continue
            tope_min = disp_map[wd]
            if tope_min == 0 and (ses.duracion_minutos_planeada or 0) > 0:
                ses.tipo_sesion = "Descanso Total"
                ses.entorno = "Descanso"
                ses.duracion_minutos_planeada = 0
                ses.tss_planeado = 0
                ses.estructura = None
                ses.motivo_adaptacion = "Día ajustado a descanso según tu disponibilidad semanal."
                ajustadas += 1
            elif tope_min > 0 and (ses.duracion_minutos_planeada or 0) > tope_min:
                bloques = phys.generar_estructura_cientifica(
                    ses.tipo_sesion,
                    tope_min,
                    niveles,
                    ftp=telemetria["ftp"],
                    cp=telemetria["cp"],
                    w_prime=telemetria["w_prime"],
                    peso=telemetria["peso"],
                )
                m_new = phys.calcular_metricas_exactas_bloques(bloques, telemetria["ftp"], peso=telemetria["peso"])
                ses.duracion_minutos_planeada = m_new["duracion_min"]
                ses.tss_planeado = m_new["tss"]
                ses.estructura = json.dumps(bloques, ensure_ascii=False) if bloques else None
                ses.motivo_adaptacion = f"Duración recortada a {tope_min} min según tu disponibilidad semanal."
                ajustadas += 1

    db.commit()
    return {"status": "success", "disponibilidad": resumen_disp, "sesiones_ajustadas": ajustadas}


@app.post("/api/objetivos")
def crear_o_actualizar_objetivo(
    payload: NuevoObjetivoPayload,
    usuario: models.Usuario = Depends(obtener_usuario_actual),
    db: Session = Depends(get_db)
):
    if not payload.nombre or not payload.nombre.strip():
        raise HTTPException(status_code=400, detail="Introduce un nombre válido para el objetivo.")
    try:
        fecha_dt = datetime.strptime(payload.fecha_meta.strip(), "%Y-%m-%d").date()
    except ValueError:
        raise HTTPException(status_code=400, detail="Formato de fecha inválido. Usa YYYY-MM-DD (ej. 2027-06-20).")

    try:
        sincronizar_secuencias()
        prio = (payload.prioridad or "B").upper()[:1]
        nuevo = models.Objetivo(
            usuario_id=usuario.id,
            nombre=payload.nombre.strip(),
            fecha_meta=fecha_dt,
            prioridad=prio,
            tipo_evento=payload.tipo_evento,
            detalles_evento=payload.detalles_evento,
            activo=True
        )
        db.add(nuevo)
        db.commit()
        db.refresh(nuevo)
        return {"status": "success", "id": nuevo.id, "nombre": nuevo.nombre, "prioridad": nuevo.prioridad}
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=500, detail=f"Error guardando objetivo: {str(e)}")


@app.delete("/api/objetivos/{objetivo_id}")
def eliminar_objetivo(
    objetivo_id: int,
    usuario: models.Usuario = Depends(obtener_usuario_actual),
    db: Session = Depends(get_db)
):
    obj = db.query(models.Objetivo).filter(
        models.Objetivo.id == objetivo_id,
        models.Objetivo.usuario_id == usuario.id
    ).first()
    if not obj:
        return {"error": "Objetivo no encontrado"}
    obj.activo = False
    db.commit()
    return {"status": "success"}


@app.post("/api/checkin")
def checkin_diario_adaptativo(
    payload: CheckinDiarioPayload,
    usuario: models.Usuario = Depends(obtener_usuario_actual),
    db: Session = Depends(get_db)
):
    try:
        sincronizar_secuencias()
        hoy_l = phys.hoy_local()
        fecha_obj = (
            datetime.strptime(payload.fecha.strip(), "%Y-%m-%d").date()
            if payload.fecha else hoy_l
        )
        if fecha_obj < hoy_l:
            fecha_obj = hoy_l

        limpiar_duplicados_calendario(db, usuario.id)
        telemetria = obtener_telemetria_intervals_en_vivo(db, usuario)
        niveles = calcular_niveles_progresion(db, usuario.id, telemetria["ftp"], peso=telemetria["peso"])
        readiness = telemetria["readiness"]
        cp_actual = telemetria["cp"]
        w_prime_actual = telemetria["w_prime"]
        peso_actual = telemetria["peso"]

        obj = db.query(models.Objetivo).filter(
            models.Objetivo.usuario_id == usuario.id,
            models.Objetivo.activo == True
        ).order_by(models.Objetivo.prioridad.asc()).first()

        existentes_dia = db.query(models.EntrenamientoProgramado).filter(
            models.EntrenamientoProgramado.usuario_id == usuario.id,
            models.EntrenamientoProgramado.fecha_programada == fecha_obj
        ).order_by(models.EntrenamientoProgramado.id.desc()).all()

        sesion_db = existentes_dia[0] if existentes_dia else None
        for extra_dup in existentes_dia[1:]:
            db.delete(extra_dup)

        if not sesion_db:
            sesion_db = models.EntrenamientoProgramado(
                usuario_id=usuario.id,
                objetivo_id=obj.id if obj else None,
                fecha_programada=fecha_obj,
                estado="Pendiente"
            )
            db.add(sesion_db)

        min_disp = max(0, int(payload.minutos_disponibles))
        sensacion = (payload.sensacion_piernas or "normales").lower()
        entorno = payload.entorno or "Indoor"

        # Si el Readiness Plews/Altini está en rojo, protegemos aunque el ciclista pulse "frescas"
        if readiness["veredicto"] == "REST OR Z1" and sensacion == "frescas":
            sensacion = "cargadas"

        if min_disp == 0 or sensacion == "agotadas":
            tipo_nuevo = "Descanso Total (Adaptado por Check-in)"
            bloques = None
            nota_adapt = "Check-in diario: Descanso pasivo y supercompensación."
        elif sensacion == "cargadas":
            min_disp = min(min_disp, 65)
            tipo_nuevo = f"Z1/Z2 Regenerativo Activo ({min_disp}m)"
            bloques = phys.generar_estructura_cientifica(tipo_nuevo, min_disp, niveles, ftp=telemetria["ftp"], cp=cp_actual, w_prime=w_prime_actual, peso=peso_actual)
            nota_adapt = f"Check-in diario (fatiga / Readiness {readiness['score']}%): Rodaje regenerativo suave."
        elif sensacion == "frescas":
            if min_disp <= 70:
                tipo_nuevo = f"Rønnestad 30/15s VO2max ({min_disp}m)"
            elif min_disp <= 130:
                tipo_nuevo = f"Sweet Spot Progresivo + Z2 ({min_disp}m)"
            else:
                tipo_nuevo = f"Fondo Z2 + Durabilidad Sweet Spot ({min_disp}m)"
            bloques = phys.generar_estructura_cientifica(tipo_nuevo, min_disp, niveles, ftp=telemetria["ftp"], cp=cp_actual, w_prime=w_prime_actual, peso=peso_actual)
            nota_adapt = f"Check-in diario (piernas frescas, Readiness {readiness['score']}%): Estímulo calibrado a tus niveles y verificado con W'bal."
        else:
            nombre_base = (sesion_db.tipo_sesion or "Base Aeróbica Z2 (FatMax)").split("(")[0].strip()
            if "descanso" in nombre_base.lower():
                nombre_base = "Base Aeróbica Z2 (FatMax)"
            tipo_nuevo = f"{nombre_base} ({min_disp}m)"
            bloques = phys.generar_estructura_cientifica(tipo_nuevo, min_disp, niveles, ftp=telemetria["ftp"], cp=cp_actual, w_prime=w_prime_actual, peso=peso_actual)
            nota_adapt = f"Check-in diario: Sesión reajustada matemáticamente a {min_disp} min en {entorno}."

        metricas = phys.calcular_metricas_exactas_bloques(bloques, telemetria["ftp"], peso=peso_actual)
        sesion_db.tipo_sesion = tipo_nuevo
        sesion_db.duracion_minutos_planeada = metricas["duracion_min"]
        sesion_db.tss_planeado = metricas["tss"]
        sesion_db.entorno = entorno
        sesion_db.estructura = json.dumps(bloques, ensure_ascii=False) if bloques else None
        sesion_db.motivo_adaptacion = nota_adapt

        db.commit()
        return {"status": "success", "sesion": sesion_db.tipo_sesion, "duracion": sesion_db.duracion_minutos_planeada, "tss": sesion_db.tss_planeado}
    except HTTPException:
        db.rollback()
        raise
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=500, detail=f"Error al adaptar la sesión: {str(e)}")


# ============================================================================
# DIRECTOR DEPORTIVO IA CON GUARDRAILS FISIOLÓGICOS DETERMINISTAS
# ============================================================================
@app.post("/chat")
def chat_entrenador(
    mensaje: MensajeChat,
    usuario: models.Usuario = Depends(obtener_usuario_actual),
    db: Session = Depends(get_db)
):
    try:
        sincronizar_secuencias()
        hoy_dt = phys.ahora_local()
        hoy_date = hoy_dt.date()
        uid = usuario.id

        # Ventana temporal estricta: por defecto SOLO desde HOY hasta el DOMINGO de esta semana.
        # Solo planifica la semana siguiente si el usuario lo solicita explícitamente.
        txt_usr_lower = (mensaje.texto or "").lower()
        pide_proxima_semana = any(
            k in txt_usr_lower
            for k in ["semana que viene", "próxima semana", "proxima semana", "siguiente semana", "próximo lunes", "proximo lunes"]
        )
        domingo_esta_semana = hoy_date + timedelta(days=(6 - hoy_date.weekday()))
        if pide_proxima_semana:
            fecha_min_plan = domingo_esta_semana + timedelta(days=1)
            fecha_max_plan = fecha_min_plan + timedelta(days=6)
        else:
            fecha_min_plan = hoy_date
            fecha_max_plan = domingo_esta_semana

        telemetria = obtener_telemetria_intervals_en_vivo(db, usuario)
        ftp_actual = telemetria["ftp"]
        cp_actual = telemetria["cp"]
        w_prime_actual = telemetria["w_prime"]
        perfil_potencia = telemetria["perfil_potencia"]
        peso_actual = telemetria["peso"]
        wkg_actual = telemetria["wkg"]
        lthr_actual = telemetria["lthr"]
        ctl_actual = telemetria["ctl"]
        atl_actual = telemetria["atl"]
        tsb_actual = telemetria["tsb"]
        readiness = telemetria["readiness"]

        niveles = calcular_niveles_progresion(db, uid, ftp_actual, peso=peso_actual)

        hace_un_ano = hoy_dt - timedelta(days=365)
        hace_4_semanas = hoy_dt - timedelta(days=28)

        acts_ano = db.query(models.Activity).filter(
            models.Activity.usuario_id == uid,
            models.Activity.start_date_local >= hace_un_ano
        ).all()

        eficiencia = phys.calcular_eficiencia_aerobica(acts_ano, ftp_actual, peso=peso_actual)

        horas_ultimo_ano = round(sum((a.moving_time or 0) for a in acts_ano) / 3600, 1)
        desnivel_ultimo_ano = int(sum((a.total_elevation_gain or 0) for a in acts_ano))

        salida_mas_larga_h = 0.0
        salida_mas_larga_desnivel = 0
        if acts_ano:
            act_record = max(acts_ano, key=lambda x: (x.total_elevation_gain or 0))
            salida_mas_larga_h = round((act_record.moving_time or 0) / 3600, 1)
            salida_mas_larga_desnivel = int(act_record.total_elevation_gain or 0)

        acts_recientes = [a for a in acts_ano if a.start_date_local and a.start_date_local >= hace_4_semanas]
        media_horas_ultimas_4_sem = round(sum((a.moving_time or 0) for a in acts_recientes) / 3600 / 4, 1)

        objetivos_activos = db.query(models.Objetivo).filter(
            models.Objetivo.usuario_id == uid,
            models.Objetivo.activo == True
        ).order_by(models.Objetivo.prioridad.asc(), models.Objetivo.fecha_meta.asc()).all()

        obj_principal = objetivos_activos[0] if objetivos_activos else None
        disponibilidad_guardada = (
            (usuario.disponibilidad_json if usuario.disponibilidad_json else None)
            or (obj_principal.disponibilidad_semanal if obj_principal and obj_principal.disponibilidad_semanal else None)
            or "No especificada aún"
        )

        contexto_carga = phys.calcular_contexto_carga_semanal(
            ctl=ctl_actual,
            tsb=tsb_actual,
            readiness=readiness,
            fecha_meta_a=obj_principal.fecha_meta if obj_principal else None,
            disponibilidad_str=disponibilidad_guardada,
        )

        fases_db = []
        fase_activa_hoy = None
        if obj_principal:
            fases_db = db.query(models.FaseMacrociclo).filter(
                models.FaseMacrociclo.usuario_id == uid,
                models.FaseMacrociclo.objetivo_id == obj_principal.id
            ).order_by(models.FaseMacrociclo.orden.asc()).all()
            for f in fases_db:
                if f.fecha_inicio <= hoy_date <= f.fecha_fin:
                    fase_activa_hoy = f
                    break
            if not fase_activa_hoy and fases_db:
                fase_activa_hoy = fases_db[0]

        sesiones_proximas = db.query(models.EntrenamientoProgramado).filter(
            models.EntrenamientoProgramado.usuario_id == uid,
            models.EntrenamientoProgramado.fecha_programada >= hoy_date,
            models.EntrenamientoProgramado.fecha_programada <= fecha_max_plan
        ).order_by(models.EntrenamientoProgramado.fecha_programada.asc()).limit(7).all()

        def estructurar_macrociclo(
            objetivo,
            fecha_meta,
            resumen_estrategico,
            fases=[],
            prioridad="A",
            tipo_evento=None,
            disponibilidad_semanal=None
        ):
            try:
                fecha_meta_dt = datetime.strptime(fecha_meta.strip(), "%Y-%m-%d").date()
                prio_limpia = (prioridad or "A").upper()[:1]

                obj = db.query(models.Objetivo).filter(
                    models.Objetivo.usuario_id == uid,
                    models.Objetivo.activo == True,
                    models.Objetivo.prioridad == prio_limpia
                ).first()

                if not obj and prio_limpia == "A":
                    obj = db.query(models.Objetivo).filter(
                        models.Objetivo.usuario_id == uid,
                        models.Objetivo.activo == True
                    ).first()

                if not obj:
                    obj = models.Objetivo(
                        usuario_id=uid,
                        nombre=objetivo,
                        fecha_meta=fecha_meta_dt,
                        prioridad=prio_limpia,
                        tipo_evento=tipo_evento,
                        disponibilidad_semanal=disponibilidad_semanal,
                        activo=True
                    )
                    db.add(obj)
                    db.commit()
                    db.refresh(obj)
                else:
                    obj.nombre = objetivo
                    obj.fecha_meta = fecha_meta_dt
                    obj.prioridad = prio_limpia
                    if tipo_evento:
                        obj.tipo_evento = tipo_evento
                    if disponibilidad_semanal and not phys.parsear_disponibilidad_diaria(usuario.disponibilidad_json) and phys.parsear_disponibilidad_diaria(disponibilidad_semanal):
                        obj.disponibilidad_semanal = disponibilidad_semanal

                if disponibilidad_semanal and not phys.parsear_disponibilidad_diaria(usuario.disponibilidad_json) and phys.parsear_disponibilidad_diaria(disponibilidad_semanal):
                    usuario.disponibilidad_json = disponibilidad_semanal

                if fases:
                    db.query(models.FaseMacrociclo).filter(
                        models.FaseMacrociclo.usuario_id == uid,
                        models.FaseMacrociclo.objetivo_id == obj.id
                    ).delete()

                    for idx, f in enumerate(fases):
                        nueva_fase = models.FaseMacrociclo(
                            usuario_id=uid,
                            objetivo_id=obj.id,
                            orden=idx + 1,
                            nombre=f.get("nombre", f"Fase {idx + 1}"),
                            fecha_inicio=datetime.strptime(f["fecha_inicio"].strip(), "%Y-%m-%d").date(),
                            fecha_fin=datetime.strptime(f["fecha_fin"].strip(), "%Y-%m-%d").date(),
                            descripcion=f.get("descripcion", ""),
                            foco_fisiologico=f.get("foco_fisiologico", ""),
                            resumen_estrategico=resumen_estrategico if idx == 0 else None
                        )
                        db.add(nueva_fase)

                db.commit()
                return {
                    "resultado": f"Macrociclo para '{objetivo}' (Prioridad {prio_limpia}, meta {fecha_meta}) guardado en BD con {len(fases)} bloques."
                }
            except Exception as e:
                db.rollback()
                return {"error": str(e)}

        def actualizar_calendario(objetivo=None, fecha_meta=None, disponibilidad_semanal=None, sesiones=[]):
            try:
                obj = obj_principal
                if not obj:
                    fecha_dt = (
                        datetime.strptime(fecha_meta.strip(), "%Y-%m-%d").date()
                        if fecha_meta else (hoy_date + timedelta(days=120))
                    )
                    obj = models.Objetivo(
                        usuario_id=uid,
                        nombre=objetivo or "Objetivo Principal",
                        fecha_meta=fecha_dt,
                        prioridad="A",
                        disponibilidad_semanal=disponibilidad_semanal,
                        activo=True
                    )
                    db.add(obj)
                    db.commit()
                    db.refresh(obj)
                else:
                    if objetivo:
                        obj.nombre = objetivo
                    if fecha_meta:
                        obj.fecha_meta = datetime.strptime(fecha_meta.strip(), "%Y-%m-%d").date()

                # NUNCA dejar que el LLM sobrescriba la disponibilidad guardada del usuario con texto libre no parseable.
                # La disponibilidad guardada en Temporada (L-D) es siempre la fuente de verdad.
                disp_map_guardada = phys.parsear_disponibilidad_diaria(disponibilidad_guardada)
                disp_map_llm = phys.parsear_disponibilidad_diaria(disponibilidad_semanal)
                if disp_map_guardada:
                    disp_efectiva = disponibilidad_guardada
                elif disp_map_llm:
                    disp_efectiva = disponibilidad_semanal
                    usuario.disponibilidad_json = disponibilidad_semanal
                    if obj:
                        obj.disponibilidad_semanal = disponibilidad_semanal
                else:
                    disp_efectiva = disponibilidad_guardada

                sesiones_blindadas, auditoria = phys.auditar_y_blindar_semana(
                    sesiones_raw=sesiones,
                    ftp=ftp_actual,
                    niveles=niveles,
                    readiness=readiness,
                    contexto_carga=contexto_carga,
                    disponibilidad_str=disp_efectiva,
                    eficiencia=eficiencia,
                    cp=cp_actual,
                    w_prime=w_prime_actual,
                    peso=peso_actual,
                    fecha_min=fecha_min_plan,
                    fecha_max=fecha_max_plan,
                )

                # Limpiar posibles duplicados previos en BD y sesiones pasadas no completadas de esta semana
                limpiar_duplicados_calendario(db, uid)
                inicio_sem_actual = hoy_date - timedelta(days=hoy_date.weekday())
                if not pide_proxima_semana:
                    db.query(models.EntrenamientoProgramado).filter(
                        models.EntrenamientoProgramado.usuario_id == uid,
                        models.EntrenamientoProgramado.fecha_programada >= inicio_sem_actual,
                        models.EntrenamientoProgramado.fecha_programada < hoy_date,
                        models.EntrenamientoProgramado.estado != "Completado",
                        models.EntrenamientoProgramado.actividad_completada_id.is_(None),
                    ).delete(synchronize_session=False)

                resumen_guardado = []
                fechas_procesadas = set()
                for s in sesiones_blindadas:
                    fecha_obj = s["fecha_obj"]
                    if fecha_obj in fechas_procesadas:
                        continue
                    fechas_procesadas.add(fecha_obj)

                    existentes = db.query(models.EntrenamientoProgramado).filter(
                        models.EntrenamientoProgramado.usuario_id == uid,
                        models.EntrenamientoProgramado.fecha_programada == fecha_obj
                    ).order_by(models.EntrenamientoProgramado.id.desc()).all()

                    if existentes:
                        sesion_db = existentes[0]
                        # NUNCA sobrescribir una sesión ya completada (o conciliada con salida real de Intervals.icu)
                        if sesion_db.estado == "Completado" or sesion_db.actividad_completada_id:
                            auditoria.append(
                                f"{s['fecha']}: sesión ya completada respetada (no sobrescrita)."
                            )
                            for extra_dup in existentes[1:]:
                                db.delete(extra_dup)
                            resumen_guardado.append({
                                "fecha": s["fecha"],
                                "dia": nombre_dia(fecha_obj),
                                "entorno": sesion_db.entorno,
                                "sesion": f"{sesion_db.tipo_sesion} (Completada)",
                                "duracion_min": sesion_db.duracion_minutos_planeada,
                                "tss": sesion_db.tss_real or sesion_db.tss_planeado or 0,
                                "bloques": cargar_estructura(sesion_db.estructura) or [],
                            })
                            continue
                        sesion_db.objetivo_id = obj.id
                        for extra_dup in existentes[1:]:
                            db.delete(extra_dup)
                    else:
                        sesion_db = models.EntrenamientoProgramado(
                            usuario_id=uid,
                            objetivo_id=obj.id,
                            fecha_programada=fecha_obj
                        )
                        db.add(sesion_db)

                    sesion_db.tipo_sesion = s["tipo_sesion"]
                    sesion_db.entorno = s["entorno"]
                    sesion_db.duracion_minutos_planeada = s["duracion_minutos"]
                    sesion_db.tss_planeado = s["tss"]
                    sesion_db.estado = "Pendiente"
                    sesion_db.estructura = json.dumps(s["bloques"], ensure_ascii=False) if s["bloques"] else None
                    sesion_db.motivo_adaptacion = s["nota_entrenador"]

                    resumen_guardado.append({
                        "fecha": s["fecha"],
                        "dia": nombre_dia(fecha_obj),
                        "entorno": sesion_db.entorno,
                        "sesion": sesion_db.tipo_sesion,
                        "duracion_min": sesion_db.duracion_minutos_planeada,
                        "tss": sesion_db.tss_planeado,
                        "np": s["np"],
                        "if_val": s["if_val"],
                        "kj_kg": s["kj_kg"],
                        "w_bal_sim": s["w_bal_sim"],
                        "nutricion": s["nutricion"],
                        "evidencia": s["evidencia"],
                        "bloques": s["bloques"] or []
                    })
                db.commit()
                pmc_proy = phys.proyectar_pmc_semanal(ctl_actual, atl_actual, resumen_guardado)
                return {
                    "resultado": "Sesiones auditadas científicamente (Coggan 30s NP, W'bal GoldenCheetah, Seiler, Foster, Bosquet) y guardadas en BD.",
                    "auditoria": auditoria,
                    "pmc_proyeccion": pmc_proy,
                    "guardado": resumen_guardado
                }
            except Exception as e:
                db.rollback()
                return {"error": str(e)}

        tools = [
            {
                "type": "function",
                "function": {
                    "name": "estructurar_macrociclo",
                    "description": "Crea o actualiza un objetivo de la temporada y su plan completo de preparación por bloques/fases (Base, Construcción, Pico, Taper).",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "objetivo": {"type": "string"},
                            "fecha_meta": {"type": "string", "description": "YYYY-MM-DD"},
                            "prioridad": {"type": "string", "enum": ["A", "B", "C"]},
                            "disponibilidad_semanal": {"type": "string"},
                            "resumen_estrategico": {"type": "string"},
                            "bloques": {
                                "type": "array",
                                "items": {
                                    "type": "object",
                                    "properties": {
                                        "nombre": {"type": "string"},
                                        "fecha_inicio": {"type": "string"},
                                        "fecha_fin": {"type": "string"},
                                        "descripcion": {"type": "string"},
                                        "foco_fisiologico": {"type": "string"}
                                    },
                                    "required": ["nombre", "fecha_inicio", "fecha_fin", "descripcion"]
                                }
                            }
                        },
                        "required": ["objetivo", "fecha_meta", "resumen_estrategico", "bloques"]
                    }
                }
            },
            {
                "type": "function",
                "function": {
                    "name": "actualizar_calendario",
                    "description": "Guarda en la base de datos las sesiones de la semana. El motor fisiológico de Python generará los bloques exactos y auditará la carga.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "sesiones": {
                                "type": "array",
                                "items": {
                                    "type": "object",
                                    "properties": {
                                        "fecha": {"type": "string", "description": "YYYY-MM-DD"},
                                        "tipo_sesion": {"type": "string", "description": "Protocolo exacto: 'Seiler 4x8m VO2max', 'Rønnestad 30/15s', 'Over-Unders Umbral', 'Sweet Spot Progresivo', 'Torque 65rpm', 'Fondo Z2 + Durabilidad', 'Z2 FatMax', 'Z1 Regenerativo', 'Descanso'."},
                                        "entorno": {"type": "string", "description": "'Indoor' o 'Outdoor'"},
                                        "duracion_minutos": {"type": "integer"},
                                        "nota_entrenador": {"type": "string"}
                                    },
                                    "required": ["fecha", "tipo_sesion", "duracion_minutos", "nota_entrenador"]
                                }
                            }
                        },
                        "required": ["sesiones"]
                    }
                }
            }
        ]

        num_dias_plan = (fecha_max_plan - fecha_min_plan).days + 1
        fechas_validas = [fecha_min_plan + timedelta(days=i) for i in range(num_dias_plan)]
        disp_map_prompt = phys.parsear_disponibilidad_diaria(disponibilidad_guardada)
        fechas_validas_detalle = []
        for d in fechas_validas:
            wd = d.weekday()
            if wd in disp_map_prompt:
                mins_d = disp_map_prompt[wd]
                if mins_d == 0:
                    tag_disp = "0h → DESCANSO OBLIGATORIO (NO PONER ENTRENO)"
                else:
                    h_d = round(mins_d / 60.0, 1)
                    h_txt = f"{int(h_d)}h" if h_d.is_integer() else f"{h_d}h"
                    tag_disp = f"máx {h_txt} ({mins_d}m)"
                fechas_validas_detalle.append(f"{d.strftime('%Y-%m-%d')} ({nombre_dia(d)}: {tag_disp})")
            else:
                fechas_validas_detalle.append(f"{d.strftime('%Y-%m-%d')} ({nombre_dia(d)})")
        fechas_validas_str = ", ".join(fechas_validas_detalle)

        txt_objetivos = (
            " | ".join(f"[Prioridad {o.prioridad}] {o.nombre} ({o.fecha_meta})" for o in objetivos_activos)
            if objetivos_activos else "Ninguno configurado aún."
        )
        txt_bloque_hoy = (
            f"Bloque activo hoy: '{fase_activa_hoy.nombre}' ({fase_activa_hoy.fecha_inicio} a {fase_activa_hoy.fecha_fin}) - Foco: {fase_activa_hoy.foco_fisiologico or fase_activa_hoy.descripcion}"
            if fase_activa_hoy else "Sin bloques de macrociclo activos aún."
        )
        txt_sesiones_bd = (
            "; ".join(f"{s.fecha_programada} ({nombre_dia(s.fecha_programada)}): {s.tipo_sesion} ({s.duracion_minutos_planeada}m, {s.tss_planeado} TSS, {s.estado})" for s in sesiones_proximas)
            if sesiones_proximas else "Ninguna sesión programada para esta semana."
        )

        # Router determinista de intención: evita que una duda/consulta replanifique el calendario por error
        ultimo_msg_ia = None
        if mensaje.historial:
            for msg_h in reversed(mensaje.historial):
                if msg_h.rol == "ia":
                    ultimo_msg_ia = msg_h.texto
                    break
        intencion = phys.clasificar_intencion_chat(mensaje.texto, ultimo_msg_ia)

        tool_macrociclo = tools[0]
        tool_calendario = tools[1]
        if intencion == "planificar_semana":
            tools_activas = [tool_calendario]
            reglas_modo = (
                "MODO ACTIVO: PLANIFICACIÓN SEMANAL (el ciclista ha pedido explícitamente modificar o crear sesiones).\n"
                f"1. OBLIGATORIO: llama a 'actualizar_calendario' con EXACTAMENTE UNA sesión por día y ÚNICAMENTE para estas fechas válidas: [{fechas_validas_str}]. PROHIBIDO incluir días pasados, días fuera de ese rango o dos sesiones en la misma fecha.\n"
                "2. Indica un 'tipo_sesion' claro ('Seiler 4x8m VO2max', 'Rønnestad 30/15s', 'Over-Unders Umbral', 'Sweet Spot Progresivo', 'Torque 65rpm', 'Fondo Z2 + Durabilidad', 'Z2 FatMax', 'Z1 Regenerativo', 'Descanso'). El motor de Python generará los bloques y calculará el TSS exacto.\n"
                "3. ESTILO VISUAL PARA MÓVIL (MUY IMPORTANTE):\n"
                "   - PROHIBIDO usar tablas Markdown (| col | col |). En móvil se leen mal.\n"
                "   - NO cites nombres de estudios, años ni DOIs salvo que el usuario lo pida expresamente.\n"
                "   - Usa párrafos cortos, limpios y bien separados por líneas en blanco. Para cada día escribe un bloque breve en negrita (ej: **Sábado · Rodillo · 1h 15m · 68 TSS**) seguido de 1–2 frases claras explicando vatios y objetivo, y termina con 2 consejos prácticos cortos."
            )
        elif intencion == "planificar_macrociclo":
            tools_activas = [tool_macrociclo]
            reglas_modo = (
                "MODO ACTIVO: ESTRUCTURA DE TEMPORADA / MACROCICLO.\n"
                "1. Llama a 'estructurar_macrociclo' con fases fisiológicas realistas (Base → Construcción → Especificidad → Taper 14 días).\n"
                "2. Presenta el plan en párrafos cortos y claros para móvil (sin tablas Markdown ni citas académicas salvo que el usuario pregunte por estudios)."
            )
        else:
            tools_activas = []
            reglas_modo = (
                "MODO ACTIVO: CONSULTA (SOLO LECTURA — NO MODIFICAR AGENDA).\n"
                "1. Responde DIRECTAMENTE a la duda del ciclista de forma clara, cercana, profesional y fácil de leer en móvil.\n"
                "2. ESTILO VISUAL PARA MÓVIL (MUY IMPORTANTE):\n"
                "   - Usa párrafos cortos (2–4 líneas cada uno) separados por líneas en blanco y, si ayuda, 2–4 viñetas breves.\n"
                "   - PROHIBIDO usar tablas Markdown.\n"
                "   - NO menciones nombres de autores, años de papers ni DOIs en tu respuesta salvo que el usuario pregunte explícitamente por estudios científicos; aplica la ciencia de forma natural y práctica.\n"
                "3. NO replanifiques ni modifiques el calendario. Si ves que convendría ajustar alguna sesión, cierra con una frase breve como: 'Si quieres que te aplique este cambio en la Agenda, dímelo y lo actualizo.'"
            )

        dist_info = niveles.get("distribucion") or {}
        system_prompt = (
            f"Hoy es {nombre_dia(hoy_dt)} {hoy_dt.strftime('%Y-%m-%d')}.\n"
            f"Eres el Director Deportivo y Fisiólogo Jefe de {usuario.nombre}. Todas tus decisiones están estrictamente basadas en evidencia científica revisada por pares y algoritmos validados (GoldenCheetah / Banister / Coggan).\n\n"
            "📊 TELEMETRÍA CIENTÍFICA EN VIVO:\n"
            f"- Ciclista: {usuario.nombre} | FTP: {ftp_actual}W | CP: {cp_actual}W | W': {perfil_potencia['w_prime_kj']} kJ ({perfil_potencia['w_prime_j_kg']} J/kg) | Peso: {peso_actual} kg ({wkg_actual} W/kg) | LTHR: {lthr_actual} bpm | FC Máx: {telemetria['max_hr']} bpm.\n"
            f"- Fenotipo & Limitante: {perfil_potencia['fenotipo']} | Limitante: {perfil_potencia['limitante_principal']} ({perfil_potencia['fuente_cp']}).\n"
            f"- Banister PMC: CTL {ctl_actual} | ATL {atl_actual} | TSB {tsb_actual} | Ramp Rate {readiness['ramp_rate']:+.1f} CTL/sem | Monotonía Foster: {readiness.get('monotonia_foster')} (Strain: {readiness.get('strain_foster')}) | Ratio ATL/CTL descriptivo: {readiness['acwr']} (nota Impellizzeri 2020: no usar aislado).\n"
            f"- Readiness ({readiness['fuente']}): {readiness['veredicto']} ({readiness['score']}%) — {readiness['estado_autonomico']} (HRV CV 7d: {readiness.get('hrv_cv_7d_pct')}%).\n"
            f"- Eficiencia y Durabilidad: EF={eficiencia['ef_actual'] or 'N/A'} (tendencia {eficiencia['ef_tendencia_pct'] or 0:+.1f}%) | {eficiencia['estado_base_aerobica']} | {eficiencia['durabilidad_resumen']}.\n"
            f"- TID 42d (Seiler 3 Zonas): {dist_info.get('z1_z2_pct')}% Z1 / {dist_info.get('z3_z4_pct')}% Z2 / {dist_info.get('z5_pct')}% Z3 | Polarization-Index (Treff 2019): {dist_info.get('polarization_index')} a.U. ({dist_info.get('modelo')}).\n"
            f"- Niveles de Progresión (1.0-9.5): Z2={niveles['resistencia_z2']} | Torque={niveles['tempo_torque']} | Sweet Spot={niveles['sweet_spot']} | FTP={niveles['umbral_ftp']} | VO2max={niveles['vo2max']} | Durabilidad(kJ/kg)={niveles['durabilidad_kj']}.\n"
            f"- Últimos 365 días: {horas_ultimo_ano} h y {desnivel_ultimo_ano:,} m | Récord: {salida_mas_larga_h} h ({salida_mas_larga_desnivel:,} m) | Últimas 4 sem: {media_horas_ultimas_4_sem} h/sem.\n\n"
            "🛡️ GUARDRAILS ACTIVOS ESTA SEMANA:\n"
            f"- Estado del ciclo: {contexto_carga['fase_regla']}\n"
            f"- Rango seguro TSS semanal: {contexto_carga['tss_objetivo_min']}–{contexto_carga['tss_objetivo_max']} TSS | Máx sesiones duras (Z4/Z5): {contexto_carga['max_dias_calidad']}/sem.\n\n"
            "📚 BIBLIOGRAFÍA PERMITIDA (PROHIBIDO INVENTAR ESTUDIOS O DOIs):\n"
            "- Seiler (2010, IJSPP; 2013 4×8m, SJMSS) | Stöggl & Sperlich (2014, Front Physiol) | Treff et al. (2019 Polarization-Index, Front Physiol)\n"
            "- Rønnestad et al. (2014 Block Periodization; 2020 30/15s, SJMSS) | Rønnestad & Mujika (2014 Fuerza pesada, SJMSS) | Hansen & Rønnestad (2017 Baja cadencia, IJSPP)\n"
            "- Skiba et al. (2015 W'bal, IJSPP) + GoldenCheetah WPrime/Coggan | Banister (1975) / Allen & Coggan (2019)\n"
            "- Plews et al. (2013 lnRMSSD 60d SWC & CV%, Sports Med / IJSPP) | Foster (1998 Monotony/Strain, MSSE) | Impellizzeri et al. (2020 crítica ACWR, IJSPP)\n"
            "- San-Millán & Brooks (2018 Z2/Lactate Shuttle, Sports Med) | Maunder et al. (2021 Durability, Sports Med) | Mateo-March et al. (2024 kJ/kg, JSAMS)\n"
            "- Bosquet et al. (2007 Taper exponencial 14d, MSSE) | Jeukendrup (2014 CHO, Sports Med) | Podlogar et al. (2022 1:0.8 CHO, EJAP) | Thomas/ACSM (2016 Recuperación).\n\n"
            "🧠 MEMORIA EN BASE DE DATOS:\n"
            f"- Objetivos: {txt_objetivos}\n"
            f"- Disponibilidad semanal: {disponibilidad_guardada}\n"
            f"- {txt_bloque_hoy}\n"
            f"- Agenda actual: {txt_sesiones_bd}\n\n"
            f"{reglas_modo}"
        )

        mensajes = [{"role": "system", "content": system_prompt}]
        if mensaje.historial:
            for msg in mensaje.historial[-4:]:
                role = "assistant" if msg.rol == "ia" else "user"
                texto_recortado = msg.texto[:600] + "..." if len(msg.texto) > 600 else msg.texto
                mensajes.append({"role": role, "content": texto_recortado})
        mensajes.append({"role": "user", "content": mensaje.texto})

        herramienta_ejecutada = False
        accion_realizada = "consulta"
        ultimo_guardado = None
        ultima_auditoria = None
        ultima_proyeccion = None

        max_vueltas = 2 if tools_activas else 1
        for _ in range(max_vueltas):
            try:
                kwargs_groq = {
                    "model": "openai/gpt-oss-120b" if not herramienta_ejecutada else "openai/gpt-oss-20b",
                    "messages": mensajes,
                    "max_tokens": 1800,
                }
                if not herramienta_ejecutada and tools_activas:
                    kwargs_groq["tools"] = tools_activas
                    kwargs_groq["tool_choice"] = "auto"

                respuesta_ia = client.chat.completions.create(**kwargs_groq)
            except Exception as err_groq:
                err_str = str(err_groq)
                if intencion == "planificar_semana":
                    sesiones_rescatadas = extraer_sesiones_de_json_truncado(err_str)
                    if sesiones_rescatadas:
                        res_emergencia = actualizar_calendario(sesiones=sesiones_rescatadas)
                        return {
                            "accion_realizada": "calendario_actualizado",
                            "respuesta": formatear_respuesta_semanal_markdown(
                                res_emergencia.get("guardado", []),
                                ftp_actual,
                                res_emergencia.get("auditoria"),
                                res_emergencia.get("pmc_proyeccion"),
                            )
                        }
                if ultimo_guardado:
                    return {
                        "accion_realizada": "calendario_actualizado",
                        "respuesta": formatear_respuesta_semanal_markdown(ultimo_guardado, ftp_actual, ultima_auditoria, ultima_proyeccion),
                    }
                raise err_groq

            msg_ia = respuesta_ia.choices[0].message
            mensajes.append(msg_ia.model_dump(exclude_unset=True))

            if not msg_ia.tool_calls or not tools_activas:
                return {
                    "accion_realizada": accion_realizada,
                    "respuesta": msg_ia.content or "Consulta completada.",
                }

            for tool_call in msg_ia.tool_calls:
                func_name = tool_call.function.name
                try:
                    args = json.loads(tool_call.function.arguments)
                except json.JSONDecodeError:
                    if ultimo_guardado:
                        return {
                            "accion_realizada": "calendario_actualizado",
                            "respuesta": formatear_respuesta_semanal_markdown(ultimo_guardado, ftp_actual, ultima_auditoria, ultima_proyeccion),
                        }
                    return {"error_interno": "La IA se atascó al procesar los datos. Inténtalo de nuevo."}

                if func_name == "estructurar_macrociclo" and intencion == "planificar_macrociclo":
                    resultado = estructurar_macrociclo(
                        objetivo=args.get("objetivo"),
                        fecha_meta=args.get("fecha_meta"),
                        resumen_estrategico=args.get("resumen_estrategico"),
                        fases=args.get("bloques") or args.get("fases") or [],
                        prioridad=args.get("prioridad", "A"),
                        tipo_evento=args.get("tipo_evento"),
                        disponibilidad_semanal=args.get("disponibilidad_semanal")
                    )
                    if "error" not in resultado:
                        accion_realizada = "macrociclo_actualizado"
                elif func_name == "actualizar_calendario" and intencion == "planificar_semana":
                    resultado = actualizar_calendario(
                        objetivo=args.get("objetivo"),
                        fecha_meta=args.get("fecha_meta"),
                        disponibilidad_semanal=args.get("disponibilidad_semanal"),
                        sesiones=args.get("sesiones", [])
                    )
                    ultimo_guardado = resultado.get("guardado")
                    ultima_auditoria = resultado.get("auditoria")
                    ultima_proyeccion = resultado.get("pmc_proyeccion")
                    if ultimo_guardado:
                        accion_realizada = "calendario_actualizado"
                else:
                    resultado = {"aviso": "Acción no permitida en modo consulta; responde solo al usuario sin modificar la BD."}

                mensajes.append({
                    "role": "tool",
                    "tool_call_id": tool_call.id,
                    "name": func_name,
                    "content": json.dumps(resultado, ensure_ascii=False)
                })
                herramienta_ejecutada = True

        if ultimo_guardado:
            return {
                "accion_realizada": "calendario_actualizado",
                "respuesta": formatear_respuesta_semanal_markdown(ultimo_guardado, ftp_actual, ultima_auditoria, ultima_proyeccion),
            }
        return {
            "accion_realizada": accion_realizada,
            "respuesta": "He actualizado tu estructura de entrenamiento.",
        }
    except Exception as e:
        return {"error_interno": f"Fallo en la matriz: {str(e)}"}


# ============================================================================
# ESTADÍSTICAS DEL LABORATORIO (PMC + EF + Pw:Hr + PLEWS/ALTINI + NIVELES)
# ============================================================================
@app.get("/stats")
def obtener_estadisticas_dashboard(
    usuario: models.Usuario = Depends(obtener_usuario_actual),
    db: Session = Depends(get_db)
):
    try:
        telemetria = obtener_telemetria_intervals_en_vivo(db, usuario)
        ftp = telemetria["ftp"]
        peso = telemetria["peso"]
        readiness = telemetria["readiness"]
        perfil_potencia = telemetria["perfil_potencia"]
        niveles = calcular_niveles_progresion(db, usuario.id, ftp, peso=peso)

        hace_60d = phys.ahora_local() - timedelta(days=60)
        acts_60d = db.query(models.Activity).filter(
            models.Activity.usuario_id == usuario.id,
            models.Activity.start_date_local >= hace_60d
        ).all()
        eficiencia = phys.calcular_eficiencia_aerobica(acts_60d, ftp, peso=peso)

        fecha_limite = phys.ahora_local() - timedelta(days=30)
        historial = db.query(models.Activity).filter(
            models.Activity.usuario_id == usuario.id,
            models.Activity.icu_ctl.isnot(None),
            models.Activity.start_date_local >= fecha_limite
        ).order_by(models.Activity.start_date_local.asc()).all()

        if not historial:
            ultima_act = db.query(models.Activity).filter(
                models.Activity.usuario_id == usuario.id,
                models.Activity.icu_ctl.isnot(None)
            ).order_by(models.Activity.start_date_local.desc()).first()
            ctl = round(ultima_act.icu_ctl, 1) if ultima_act else telemetria["ctl"]
            atl = round(ultima_act.icu_atl, 1) if ultima_act else telemetria["atl"]
            tsb = round(ctl - atl, 1)
            grafica_ctl = [{"value": ctl, "label": "Hoy"}] if ctl > 0 else []
            grafica_atl = [{"value": atl, "label": "Hoy"}] if atl > 0 else []
        else:
            ultima_act = historial[-1]
            ctl = round(ultima_act.icu_ctl, 1)
            atl = round(ultima_act.icu_atl, 1)
            tsb = round(ctl - atl, 1)
            grafica_ctl = [{"value": round(act.icu_ctl, 1), "label": act.start_date_local.strftime("%d/%m")} for act in historial]
            grafica_atl = [{"value": round(act.icu_atl, 1), "label": act.start_date_local.strftime("%d/%m")} for act in historial]

        dist_info = niveles.get("distribucion") or {}
        prompt = (
            f"El ciclista {usuario.nombre} tiene CTL={ctl}, ATL={atl}, TSB={tsb}, Ramp Rate={readiness['ramp_rate']:+.1f} CTL/sem, "
            f"Monotonía={readiness.get('monotonia_foster')}. "
            f"Potencia: FTP={ftp}W ({telemetria['wkg']} W/kg), CP={telemetria['cp']}W, W'={perfil_potencia['w_prime_kj']} kJ, Fenotipo={perfil_potencia['fenotipo']} (Limitante: {perfil_potencia['limitante_principal']}). "
            f"Readiness: {readiness['veredicto']} ({readiness['score']}%), {readiness['estado_autonomico']}. "
            f"Distribución 42d: {dist_info.get('z1_z2_pct')}% Z1-Z2 / {dist_info.get('z3_z4_pct')}% Z3-Z4 / {dist_info.get('z5_pct')}% Z5+. "
            f"Eficiencia y Durabilidad: EF={eficiencia['ef_actual']} (tendencia {eficiencia['ef_tendencia_pct']}%), {eficiencia['estado_base_aerobica']}, {eficiencia['durabilidad_resumen']}. "
            "Escribe un diagnóstico claro, directo y fácil de leer en móvil (2 párrafos cortos separados por una línea en blanco) sobre su estado de forma actual, su principal limitante y qué debería priorizar los próximos 7 días. "
            "No uses tablas, no pongas saludos y no incluyas citas académicas ni nombres de estudios entre paréntesis."
        )

        explicacion_texto = (
            f"Estado actual ({readiness['veredicto']}, {readiness['score']}%): CTL {ctl} / ATL {atl} / TSB {tsb:+.1f} "
            f"(Ramp {readiness['ramp_rate']:+.1f} CTL/sem). {eficiencia['estado_base_aerobica']}. "
            f"Perfil {perfil_potencia['fenotipo']} (CP {telemetria['cp']}W, W' {perfil_potencia['w_prime_kj']} kJ): "
            f"prioriza {perfil_potencia['limitante_principal']} respetando el reparto {dist_info.get('modelo', 'Seiler')}."
        )
        try:
            response = client.chat.completions.create(
                model="openai/gpt-oss-20b",
                messages=[{"role": "user", "content": prompt}],
                max_tokens=1000
            )
            if response.choices and response.choices[0].message.content:
                explicacion_texto = response.choices[0].message.content
        except Exception as err_llm:
            print(f"Fallback diagnóstico /stats (Groq no disponible): {err_llm}")

        return {
            "usuario_nombre": usuario.nombre,
            "fitness_ctl": ctl,
            "fatiga_atl": atl,
            "frescura_tsb": tsb,
            "ftp_actual": ftp,
            "cp_actual": telemetria["cp"],
            "w_prime_actual": telemetria["w_prime"],
            "peso_actual": peso,
            "wkg_actual": telemetria["wkg"],
            "lthr_actual": telemetria["lthr"],
            "max_hr_actual": telemetria["max_hr"],
            "hrv_actual": telemetria.get("hrv"),
            "sleep_hours": telemetria.get("sleep_hours"),
            "resting_hr": telemetria.get("resting_hr"),
            "readiness": readiness,
            "perfil_potencia": perfil_potencia,
            "eficiencia_aerobica": eficiencia,
            "niveles_progresion": niveles,
            "referencias_cientificas": refs.listar_bibliografia_completa(),
            "explicacion_ia": explicacion_texto,
            "grafica_ctl": grafica_ctl,
            "grafica_atl": grafica_atl
        }
    except Exception as e:
        return {"error": str(e)}


# ============================================================================
# EXPORTACIÓN A INTERVALS.ICU / GARMIN / WAHOO / .FIT
# ============================================================================
@app.post("/api/exportar/nube/{sesion_id}")
async def exportar_a_nube(
    sesion_id: int,
    usuario: models.Usuario = Depends(obtener_usuario_actual),
    db: Session = Depends(get_db)
):
    try:
        ath_id, auth_kwargs = credenciales_intervals(usuario)
        if not ath_id or not auth_kwargs:
            return {"error": "Conecta primero tu cuenta con Intervals.icu."}

        sesion = db.query(models.EntrenamientoProgramado).filter(
            models.EntrenamientoProgramado.id == sesion_id,
            models.EntrenamientoProgramado.usuario_id == usuario.id
        ).first()
        if not sesion:
            return {"error": "Sesión no encontrada"}

        estructura = cargar_estructura(sesion.estructura)
        if not estructura and sesion.duracion_minutos_planeada > 0:
            estructura = phys.generar_estructura_cientifica(sesion.tipo_sesion, sesion.duracion_minutos_planeada)

        workout_text = estructura_a_texto_intervals(estructura) if estructura else "60m 68%"
        obj = db.query(models.Objetivo).filter(models.Objetivo.id == sesion.objetivo_id).first()
        nombre_objetivo = obj.nombre if obj else "tu objetivo"

        payload = {
            "start_date_local": f"{sesion.fecha_programada}T00:00:00",
            "type": "Ride",
            "category": "WORKOUT",
            "name": f"AI Coach: {sesion.tipo_sesion[:24]}",
            "description": f"Sesión científica VeloCoach Pro para {nombre_objetivo}.\n\n{workout_text}",
            "indoor": True if "indoor" in (sesion.entorno or "").lower() else False
        }

        url = f"{BASE_URL}/{ath_id}/events"
        async with httpx.AsyncClient() as client_http:
            response = await client_http.post(url, json=payload, **auth_kwargs)

        if response.status_code == 200:
            return {"status": "success"}
        return {"error": f"Error {response.status_code}: {response.text}"}
    except Exception as e:
        return {"error": str(e)}


@app.get("/api/exportar/archivo/{sesion_id}")
async def exportar_archivo_fit(
    sesion_id: int,
    usuario: models.Usuario = Depends(obtener_usuario_actual),
    db: Session = Depends(get_db)
):
    try:
        ath_id, auth_kwargs = credenciales_intervals(usuario)
        if not ath_id or not auth_kwargs:
            return {"error": "Conecta tu cuenta de Intervals.icu para compilar archivos .FIT"}

        sesion = db.query(models.EntrenamientoProgramado).filter(
            models.EntrenamientoProgramado.id == sesion_id,
            models.EntrenamientoProgramado.usuario_id == usuario.id
        ).first()
        if not sesion:
            return {"error": "Sesión no encontrada"}

        estructura = cargar_estructura(sesion.estructura)
        if not estructura and sesion.duracion_minutos_planeada > 0:
            estructura = phys.generar_estructura_cientifica(sesion.tipo_sesion, sesion.duracion_minutos_planeada)

        workout_text = estructura_a_texto_intervals(estructura) if estructura else "60m 68%"
        payload = {
            "start_date_local": f"{sesion.fecha_programada}T00:00:00",
            "type": "Ride",
            "category": "WORKOUT",
            "name": f"AI Coach: {sesion.tipo_sesion[:24]}",
            "description": workout_text
        }
        url_events = f"{BASE_URL}/{ath_id}/events"

        async with httpx.AsyncClient() as client_http:
            resp_post = await client_http.post(url_events, json=payload, **auth_kwargs)
            if resp_post.status_code != 200:
                return {"error": "Fallo en la compilación"}

            evento_id = resp_post.json().get("id")
            url_fit = f"{BASE_URL}/{ath_id}/events/{evento_id}/download.fit"
            resp_fit = await client_http.get(url_fit, **auth_kwargs)

            return Response(
                content=resp_fit.content,
                media_type="application/vnd.ant.fit",
                headers={"Content-Disposition": f'attachment; filename="{sesion.tipo_sesion[:10]}.fit"'}
            )
    except Exception as e:
        return {"error": str(e)}


@app.get("/api/exportar/zwo/{sesion_id}")
def exportar_archivo_zwo(
    sesion_id: int,
    usuario: models.Usuario = Depends(obtener_usuario_actual),
    db: Session = Depends(get_db)
):
    """Compila directamente un archivo .ZWO universal (Zwift / MyWhoosh / Rouvy) sin depender de terceros."""
    sesion = db.query(models.EntrenamientoProgramado).filter(
        models.EntrenamientoProgramado.id == sesion_id,
        models.EntrenamientoProgramado.usuario_id == usuario.id
    ).first()
    if not sesion:
        raise HTTPException(status_code=404, detail="Sesión no encontrada")

    estructura = cargar_estructura(sesion.estructura)
    if not estructura and (sesion.duracion_minutos_planeada or 0) > 0:
        estructura = phys.generar_estructura_cientifica(sesion.tipo_sesion, sesion.duracion_minutos_planeada)

    proto_id = phys.identificar_protocolo_cientifico(sesion.tipo_sesion, sesion.duracion_minutos_planeada or 0)
    ev = refs.obtener_evidencia_protocolo(proto_id)
    desc = f"{sesion.motivo_adaptacion or ev['mecanismo']} | Base científica: {ev['nombre_cientifico']}"
    xml_content = workout_generator.generar_zwo(sesion.tipo_sesion, desc, estructura or [])
    safe_name = re.sub(r"[^a-zA-Z0-9_-]", "_", sesion.tipo_sesion[:24]).lower()
    return Response(
        content=xml_content.encode("utf-8"),
        media_type="application/xml",
        headers={"Content-Disposition": f'attachment; filename="{safe_name}.zwo"'}
    )


# ============================================================================
# AGENDA, TEMPORADA Y READINESS EN VIVO
# ============================================================================
@app.get("/api/calendario")
def get_calendario(
    usuario: models.Usuario = Depends(obtener_usuario_actual),
    db: Session = Depends(get_db)
):
    try:
        hoy = phys.hoy_local()
        uid = usuario.id
        limpiar_duplicados_calendario(db, uid)
        telemetria = obtener_telemetria_intervals_en_vivo(db, usuario)
        readiness = telemetria["readiness"]
        niveles = calcular_niveles_progresion(db, uid, telemetria["ftp"], peso=telemetria["peso"])

        objetivos = db.query(models.Objetivo).filter(
            models.Objetivo.usuario_id == uid,
            models.Objetivo.activo == True
        ).order_by(models.Objetivo.prioridad.asc(), models.Objetivo.fecha_meta.asc()).all()

        obj = objetivos[0] if objetivos else None

        fases_db = []
        if obj and hasattr(models, "FaseMacrociclo"):
            try:
                fases_db = db.query(models.FaseMacrociclo).filter(
                    models.FaseMacrociclo.usuario_id == uid,
                    models.FaseMacrociclo.objetivo_id == obj.id
                ).order_by(models.FaseMacrociclo.orden.asc()).all()
            except Exception:
                fases_db = []

        fases_formateadas = []
        fase_activa_info = None
        resumen_estrategico = None

        for idx, f in enumerate(fases_db):
            if idx == 0 and f.resumen_estrategico:
                resumen_estrategico = f.resumen_estrategico

            dias_totales = max(1, (f.fecha_fin - f.fecha_inicio).days + 1)
            if hoy < f.fecha_inicio:
                estado_fase = "pendiente"
                dias_restantes = (f.fecha_fin - f.fecha_inicio).days + 1
                progreso = 0
            elif hoy > f.fecha_fin:
                estado_fase = "completada"
                dias_restantes = 0
                progreso = 100
            else:
                estado_fase = "activa"
                dias_restantes = (f.fecha_fin - hoy).days + 1
                dias_transcurridos = (hoy - f.fecha_inicio).days + 1
                progreso = min(100, max(5, int((dias_transcurridos / dias_totales) * 100)))

            item_fase = {
                "id": f.id,
                "orden": f.orden,
                "nombre": f.nombre,
                "fecha_inicio": f.fecha_inicio.strftime("%Y-%m-%d"),
                "fecha_fin": f.fecha_fin.strftime("%Y-%m-%d"),
                "descripcion": f.descripcion,
                "foco": f.foco_fisiologico,
                "estado": estado_fase,
                "dias_restantes": dias_restantes,
                "progreso": progreso
            }
            fases_formateadas.append(item_fase)
            if estado_fase == "activa":
                fase_activa_info = item_fase

        if not fase_activa_info and fases_formateadas:
            fase_activa_info = fases_formateadas[0]

        inicio_semana = hoy - timedelta(days=hoy.weekday())
        fin_semana = inicio_semana + timedelta(days=6)
        sesiones = db.query(models.EntrenamientoProgramado).filter(
            models.EntrenamientoProgramado.usuario_id == uid,
            models.EntrenamientoProgramado.fecha_programada >= inicio_semana,
            models.EntrenamientoProgramado.fecha_programada <= fin_semana
        ).order_by(
            models.EntrenamientoProgramado.fecha_programada.asc(),
            models.EntrenamientoProgramado.id.desc()
        ).all()

        hace_45d = phys.ahora_local() - timedelta(days=45)
        acts_recientes = db.query(models.Activity).filter(
            models.Activity.usuario_id == uid,
            models.Activity.start_date_local >= hace_45d
        ).order_by(models.Activity.start_date_local.desc()).limit(40).all()

        eficiencia = phys.calcular_eficiencia_aerobica(acts_recientes, telemetria["ftp"], peso=telemetria["peso"])

        mapa_actividades_por_fecha = {}
        actividades_formateadas = []
        ftp_ref = max(150, telemetria["ftp"])
        peso_ref = max(42.0, float(telemetria["peso"] or 70.0))

        for a in acts_recientes:
            if not a.start_date_local:
                continue
            fecha_str = a.start_date_local.strftime("%Y-%m-%d")
            dur_min = round((a.moving_time or 0) / 60)
            dist_km = round((a.distance or 0) / 1000.0, 1)
            desnivel_m = int(a.total_elevation_gain or 0)
            np_w = int(a.normalized_power or 0)
            ap_w = int(getattr(a, "average_watts", None) or 0)
            hr_avg = int(a.average_heartrate or 0)
            tss_act = int(round(a.tss or 0))
            if_act = round(np_w / ftp_ref, 2) if np_w > 0 else 0.0
            base_w = ap_w if ap_w > 0 else np_w
            kj_act = int(round(getattr(a, "work_kj", None) or ((base_w * (a.moving_time or 0)) / 1000.0))) if base_w > 0 else 0
            kj_kg_act = round(kj_act / peso_ref, 1) if kj_act > 0 else 0.0

            item_act = {
                "id": str(a.id),
                "fecha": fecha_str,
                "nombre": a.name or "Salida en bicicleta",
                "tipo": a.type or "Ride",
                "duracion_min": dur_min,
                "distancia_km": dist_km,
                "desnivel_m": desnivel_m,
                "tss": tss_act,
                "np": np_w,
                "ap": ap_w,
                "if_val": if_act,
                "hr_avg": hr_avg,
                "kj": kj_act,
                "kj_kg": kj_kg_act,
                "vi": getattr(a, "variability_index", None),
                "ef": getattr(a, "efficiency_factor", None),
                "decoupling_pct": round(a.decoupling, 1) if getattr(a, "decoupling", None) is not None else None,
            }
            actividades_formateadas.append(item_act)
            if fecha_str not in mapa_actividades_por_fecha or dur_min > mapa_actividades_por_fecha[fecha_str]["duracion_min"]:
                mapa_actividades_por_fecha[fecha_str] = item_act

        nombre_obj = obj.nombre if obj else "Configura tu Objetivo"
        fecha_obj = obj.fecha_meta.strftime("%Y-%m-%d") if (obj and obj.fecha_meta) else None
        disp_actual = (
            (usuario.disponibilidad_json if usuario.disponibilidad_json else None)
            or (obj.disponibilidad_semanal if obj else None)
        )

        contexto_carga = phys.calcular_contexto_carga_semanal(
            ctl=telemetria["ctl"],
            tsb=telemetria["tsb"],
            readiness=readiness,
            fecha_meta_a=obj.fecha_meta if obj else None,
            disponibilidad_str=disp_actual,
        )

        sesiones_salida = []
        fechas_emitidas = set()
        hubo_autopoblado = False
        for s in sesiones:
            f_str = s.fecha_programada.strftime("%Y-%m-%d")
            if f_str in fechas_emitidas:
                continue
            act_asociada = mapa_actividades_por_fecha.get(f_str)
            estado_final = "Completado" if (s.estado == "Completado" or act_asociada) else s.estado

            # No mostrar sesiones pasadas (anteriores a hoy) que nunca se completaron ni tienen actividad real
            if s.fecha_programada < hoy and estado_final != "Completado":
                continue

            fechas_emitidas.add(f_str)
            tss_real_final = getattr(s, "tss_real", None) or (act_asociada["tss"] if act_asociada else None)

            est_cargada = cargar_estructura(getattr(s, "estructura", None))
            if not est_cargada and (s.duracion_minutos_planeada or 0) > 0:
                est_cargada = phys.generar_estructura_cientifica(
                    s.tipo_sesion,
                    s.duracion_minutos_planeada,
                    niveles,
                    ftp=telemetria["ftp"],
                    cp=telemetria["cp"],
                    w_prime=telemetria["w_prime"],
                    peso=telemetria["peso"],
                )
                if est_cargada:
                    s.estructura = json.dumps(est_cargada, ensure_ascii=False)
                    hubo_autopoblado = True

            metricas_s = phys.calcular_metricas_exactas_bloques(est_cargada, telemetria["ftp"], peso=telemetria["peso"])
            wbal_s = phys.simular_w_prime_bal(
                est_cargada,
                ftp=telemetria["ftp"],
                cp=telemetria["cp"],
                w_prime=telemetria["w_prime"],
                peso=telemetria["peso"],
            )
            nutricion_s = phys.calcular_nutricion_cientifica(
                metricas_s["duracion_min"] or (s.duracion_minutos_planeada or 0),
                metricas_s["if_val"],
                metricas_s["kj"],
                peso=telemetria["peso"],
            )
            proto_id = phys.identificar_protocolo_cientifico(s.tipo_sesion, s.duracion_minutos_planeada or 0)
            evidencia_s = refs.obtener_evidencia_protocolo(proto_id)

            sesiones_salida.append({
                "id": s.id,
                "fecha": f_str,
                "sesion": s.tipo_sesion,
                "entorno": s.entorno,
                "duracion": s.duracion_minutos_planeada,
                "tss": s.tss_planeado or metricas_s["tss"],
                "tss_real": tss_real_final,
                "np": metricas_s["np"],
                "if_val": metricas_s["if_val"],
                "kj": metricas_s["kj"],
                "kj_kg": metricas_s["kj_kg"],
                "estado": estado_final,
                "nota": s.motivo_adaptacion,
                "estructura": est_cargada,
                "w_bal_sim": wbal_s,
                "nutricion": nutricion_s,
                "evidencia": evidencia_s,
                "actividad_real": act_asociada
            })

        if hubo_autopoblado:
            db.commit()

        pmc_proyeccion = phys.proyectar_pmc_semanal(telemetria["ctl"], telemetria["atl"], sesiones_salida)

        return {
            "usuario": serializar_usuario(usuario),
            "telemetria": {
                "ftp": telemetria["ftp"],
                "cp": telemetria["cp"],
                "w_prime": telemetria["w_prime"],
                "peso": telemetria["peso"],
                "lthr": telemetria["lthr"],
                "max_hr": telemetria["max_hr"],
                "ctl": telemetria["ctl"],
                "atl": telemetria["atl"],
                "tsb": telemetria["tsb"],
                "hrv": telemetria.get("hrv"),
                "resting_hr": telemetria.get("resting_hr"),
                "sleep_hours": telemetria.get("sleep_hours"),
                "objetivo": nombre_obj,
                "fecha_meta": fecha_obj,
                "rest_or_train": readiness,
                "perfil_potencia": telemetria["perfil_potencia"],
                "eficiencia_aerobica": eficiencia,
                "guardrails_semana": contexto_carga,
                "pmc_proyeccion": pmc_proyeccion,
            },
            "macrociclo": {
                "objetivo": nombre_obj,
                "fecha_meta": fecha_obj,
                "disponibilidad": disp_actual,
                "objetivos_temporada": [
                    {
                        "id": o.id,
                        "nombre": o.nombre,
                        "fecha_meta": o.fecha_meta.strftime("%Y-%m-%d") if o.fecha_meta else None,
                        "prioridad": o.prioridad or "A",
                        "tipo_evento": o.tipo_evento
                    } for o in objetivos
                ],
                "total_fases": len(fases_formateadas),
                "resumen_estrategico": resumen_estrategico,
                "fase_activa": fase_activa_info,
                "fases": fases_formateadas
            },
            "sesiones": sesiones_salida,
            "actividades_realizadas": actividades_formateadas
        }
    except Exception as e:
        print(f"Error protegido en get_calendario: {e}")
        return {
            "telemetria": {"ftp": 250, "peso": 70.0, "lthr": 175, "max_hr": 195, "objetivo": "Configura tu Objetivo", "fecha_meta": None},
            "macrociclo": {"objetivo": "Configura tu Objetivo", "fecha_meta": None, "total_fases": 0, "resumen_estrategico": None, "fase_activa": None, "fases": []},
            "sesiones": [],
            "actividades_realizadas": []
        }


@app.post("/api/calendario/toggle/{sesion_id}")
def toggle_estado_sesion(
    sesion_id: int,
    usuario: models.Usuario = Depends(obtener_usuario_actual),
    db: Session = Depends(get_db)
):
    sesion = db.query(models.EntrenamientoProgramado).filter(
        models.EntrenamientoProgramado.id == sesion_id,
        models.EntrenamientoProgramado.usuario_id == usuario.id
    ).first()
    if not sesion:
        return {"error": "Sesión no encontrada"}

    sesion.estado = "Completado" if sesion.estado != "Completado" else "Pendiente"
    db.commit()
    return {"status": "success", "nuevo_estado": sesion.estado}
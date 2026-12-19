import re
import xml.etree.ElementTree as ET
from xml.dom import minidom
from typing import List, Optional


def _parsear_cadencia(valor: Optional[str]) -> Optional[str]:
    if not valor:
        return None
    nums = re.findall(r"\d+", str(valor))
    if not nums:
        return None
    if len(nums) >= 2:
        return str(round((int(nums[0]) + int(nums[1])) / 2))
    return nums[0]


def generar_zwo(nombre: str, descripcion: str, bloques: list) -> str:
    """
    Genera un archivo XML en formato .ZWO compatible con Zwift / Rouvy / MyWhoosh.
    Soporta tanto el esquema legado (`Warmup`, `SteadyState`, `IntervalsT`) como la
    estructura científica estándar de VeloCoach (`continuo`, `intervalos`).
    """
    workout_file = ET.Element("workout_file")

    ET.SubElement(workout_file, "author").text = "VeloCoach Pro Scientific Engine"
    ET.SubElement(workout_file, "name").text = nombre
    ET.SubElement(workout_file, "description").text = descripcion
    ET.SubElement(workout_file, "sportType").text = "bike"

    workout = ET.SubElement(workout_file, "workout")

    for bloque in bloques or []:
        tipo = bloque.get("tipo")

        if tipo == "Warmup":
            ET.SubElement(
                workout,
                "Warmup",
                Duration=str(bloque["duracion_segundos"]),
                PowerLow=str(bloque["potencia_inicio"]),
                PowerHigh=str(bloque["potencia_fin"]),
            )
        elif tipo == "Cooldown":
            ET.SubElement(
                workout,
                "Cooldown",
                Duration=str(bloque["duracion_segundos"]),
                PowerLow=str(bloque["potencia_inicio"]),
                PowerHigh=str(bloque["potencia_fin"]),
            )
        elif tipo == "SteadyState":
            ET.SubElement(
                workout,
                "SteadyState",
                Duration=str(bloque["duracion_segundos"]),
                Power=str(bloque["potencia_inicio"]),
            )
        elif tipo == "IntervalsT":
            ET.SubElement(
                workout,
                "IntervalsT",
                Repeat=str(bloque["repeticiones"]),
                OnDuration=str(bloque["duracion_on"]),
                OffDuration=str(bloque["duracion_off"]),
                OnPower=str(bloque["potencia_on"]),
                OffPower=str(bloque["potencia_off"]),
            )
        elif tipo == "intervalos":
            attrs = {
                "Repeat": str(int(bloque.get("repeticiones", 1))),
                "OnDuration": str(max(1, round(float(bloque.get("trabajo_min", 1)) * 60))),
                "OffDuration": str(max(0, round(float(bloque.get("recuperacion_min", 0)) * 60))),
                "OnPower": f"{float(bloque.get('trabajo_ftp_pct', 95)) / 100.0:.2f}",
                "OffPower": f"{float(bloque.get('recuperacion_ftp_pct', 55)) / 100.0:.2f}",
            }
            cad = _parsear_cadencia(bloque.get("trabajo_cadencia"))
            if cad:
                attrs["Cadence"] = cad
            ET.SubElement(workout, "IntervalsT", **attrs)
        elif tipo == "continuo":
            etiqueta = str(bloque.get("etiqueta", "")).lower()
            dur_s = str(max(1, round(float(bloque.get("duracion_min", 10)) * 60)))
            pct = float(bloque.get("ftp_pct", 65)) / 100.0
            cad = _parsear_cadencia(bloque.get("cadencia"))
            if "calentamiento" in etiqueta:
                attrs = {"Duration": dur_s, "PowerLow": f"{max(0.42, pct - 0.12):.2f}", "PowerHigh": f"{pct:.2f}"}
                if cad:
                    attrs["Cadence"] = cad
                ET.SubElement(workout, "Warmup", **attrs)
            elif "enfriamiento" in etiqueta or "calma" in etiqueta or "soltar" in etiqueta:
                attrs = {"Duration": dur_s, "PowerLow": f"{pct:.2f}", "PowerHigh": f"{max(0.40, pct - 0.10):.2f}"}
                if cad:
                    attrs["Cadence"] = cad
                ET.SubElement(workout, "Cooldown", **attrs)
            else:
                attrs = {"Duration": dur_s, "Power": f"{pct:.2f}"}
                if cad:
                    attrs["Cadence"] = cad
                ET.SubElement(workout, "SteadyState", **attrs)

    xmlstr = minidom.parseString(ET.tostring(workout_file)).toprettyxml(indent="  ")
    return xmlstr

"""
core/config.py
----------------
Maneja la carpeta de datos de la aplicación (multi-emisor) y el archivo config.json
de cada emisor.

Estructura en disco:

    Factura MELI/
        emisores/
            ocello-emanuel/
                config.json
                certificados/
                    produccion/
                        privada.key
                        factura_meli.csr
                        certificado.crt
                        ta_wsfe.xml
                facturas/
                    2026-08-000001.pdf
                    ...
            otro-emisor/
                ...

La carpeta raíz se ubica en un lugar estándar por sistema operativo:
    Windows  -> %APPDATA%\\Factura MELI
    macOS    -> ~/Library/Application Support/Factura MELI
    Linux    -> ~/.local/share/Factura MELI
"""
from __future__ import annotations

import json
import platform
import dataclasses
from pathlib import Path
from typing import Optional


APP_FOLDER_NAME = "Factura MELI"

_EMISOR_DIR: Optional[Path] = None  # se setea al elegir el emisor al arrancar


# --------------------------------------------------------------------------
# Carpeta raíz de la app y carpeta de emisores
# --------------------------------------------------------------------------

def get_root_dir() -> Path:
    """Carpeta raíz de la app (contiene la subcarpeta 'emisores')."""
    system = platform.system()
    home = Path.home()

    if system == "Windows":
        import os
        base = Path(os.environ.get("APPDATA", home))
    elif system == "Darwin":
        base = home / "Library" / "Application Support"
    else:
        base = home / ".local" / "share"

    root = base / APP_FOLDER_NAME
    root.mkdir(parents=True, exist_ok=True)
    return root


def emisores_dir() -> Path:
    d = get_root_dir() / "emisores"
    d.mkdir(parents=True, exist_ok=True)
    return d


def listar_emisores() -> list[str]:
    """Nombres de carpeta de los emisores ya configurados."""
    return sorted(p.name for p in emisores_dir().iterdir() if p.is_dir())


def crear_emisor(nombre_carpeta: str) -> Path:
    """Crea la carpeta de un emisor nuevo. Falla si ya existe, para no
    pisar accidentalmente datos de un emisor existente."""
    d = emisores_dir() / nombre_carpeta
    d.mkdir(parents=True, exist_ok=False)
    (d / "certificados").mkdir()
    (d / "facturas").mkdir()
    return d


def seleccionar_emisor(nombre_carpeta: str) -> None:
    """Se llama una vez al elegir/crear el emisor. A partir de acá, todas
    las funciones de este módulo (get_data_dir, key_path, load_config, etc.)
    resuelven rutas dentro de la carpeta de este emisor."""
    global _EMISOR_DIR
    d = emisores_dir() / nombre_carpeta
    if not d.exists():
        raise FileNotFoundError(f"No existe la carpeta de emisor: {d}")
    _EMISOR_DIR = d


def deseleccionar_emisor() -> None:
    """Limpia el emisor activo. Se usa al volver al selector de emisor
    (por ejemplo desde el botón 'Cambiar de emisor'), para que ninguna
    función de config pueda seguir operando por error sobre el emisor
    anterior."""
    global _EMISOR_DIR
    _EMISOR_DIR = None


def emisor_actual_nombre() -> Optional[str]:
    return _EMISOR_DIR.name if _EMISOR_DIR else None


def _dir_actual() -> Path:
    if _EMISOR_DIR is None:
        raise RuntimeError(
            "No se seleccionó ningún emisor. Llamá a cfg.seleccionar_emisor() "
            "antes de usar cualquier otra función de config."
        )
    return _EMISOR_DIR


def get_data_dir() -> Path:
    """Carpeta de datos del emisor activo (antes era una carpeta única)."""
    d = _dir_actual()
    (d / "certificados").mkdir(parents=True, exist_ok=True)
    (d / "facturas").mkdir(parents=True, exist_ok=True)
    return d


def get_cert_dir() -> Path:
    return get_data_dir() / "certificados"


def get_facturas_dir() -> Path:
    return get_data_dir() / "facturas"


def get_config_path() -> Path:
    return get_data_dir() / "config.json"


# --------------------------------------------------------------------------
# Rutas de certificación — mismas firmas que ya usa el resto del código
# --------------------------------------------------------------------------

def key_path(ambiente: str) -> Path:
    d = get_cert_dir() / ambiente
    d.mkdir(parents=True, exist_ok=True)
    return d / "privada.key"


def csr_path(ambiente: str) -> Path:
    d = get_cert_dir() / ambiente
    d.mkdir(parents=True, exist_ok=True)
    return d / "factura_meli.csr"


def cert_path(ambiente: str) -> Path:
    d = get_cert_dir() / ambiente
    d.mkdir(parents=True, exist_ok=True)
    return d / "certificado.crt"


def ta_path(ambiente: str, service: str = "wsfe") -> Path:
    d = get_cert_dir() / ambiente
    d.mkdir(parents=True, exist_ok=True)
    return d / f"ta_{service}.xml"


# --------------------------------------------------------------------------
# AppConfig — igual que antes, ni un campo cambia
# --------------------------------------------------------------------------

@dataclasses.dataclass
class AppConfig:
    cuit: str = ""
    razon_social: str = ""
    domicilio_comercial: str = ""
    punto_venta: int = 1
    tipo_comprobante_default: str = "C"
    emisor_condicion_iva: str = "Monotributo"
    ambiente: str = "produccion"
    configurado: bool = False
    fecha_configuracion: Optional[str] = None

    # Precarga del formulario de "Emitir factura" con el último cliente
    ultimo_receptor_doc_tipo: str = "CUIT"
    ultimo_receptor_doc_nro: str = ""
    ultimo_receptor_razon_social: str = ""
    ultimo_receptor_condicion_iva: str = "IVA responsable inscripto"
    ultimo_receptor_domicilio: str = ""
    ultimo_receptor_email: str = ""

    # Precarga de patente/vehículo por defecto en "Origen de los viajes"
    ultima_patente: str = ""
    ultimo_vehiculo: str = ""

    # Configuración de envío de mail (una cuenta SMTP por emisor, así cada
    # negocio manda las facturas desde su propia casilla).
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: str = ""
    mail_destinatario_default: str = ""

    def to_dict(self) -> dict:
        return dataclasses.asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "AppConfig":
        campos = {f.name for f in dataclasses.fields(cls)}
        return cls(**{k: v for k, v in d.items() if k in campos})


def config_exists() -> bool:
    return get_config_path().exists()


def load_config() -> AppConfig:
    path = get_config_path()
    if not path.exists():
        return AppConfig()
    with open(path, "r", encoding="utf-8") as f:
        return AppConfig.from_dict(json.load(f))


def save_config(config: AppConfig) -> None:
    path = get_config_path()
    with open(path, "w", encoding="utf-8") as f:
        json.dump(config.to_dict(), f, ensure_ascii=False, indent=2)
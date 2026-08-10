"""
Configuración central del pipeline de facturación.
Todos los valores sensibles se cargan desde variables de entorno (.env)
para no dejar credenciales hardcodeadas en el código.
"""
import os
from pathlib import Path

from dotenv import load_dotenv

# python-dotenv, si se lo llama sin argumentos, intenta "adivinar" dónde
# está el .env recorriendo la pila de llamadas (sys._getframe) con su
# find_dotenv() interno. Esa búsqueda asume una pila de llamadas "normal"
# de un script corrido directo, y explota con AssertionError dentro del
# entorno empaquetado por `flet build` (ahí la pila de llamadas es la de
# serious_python, no la de un script común). Le pasamos la ruta
# explícita para evitar esa búsqueda automática por completo.
#
# En desarrollo: busca .env al lado de este archivo (comportamiento de
# siempre). Empaquetado: ese archivo no existe en la carpeta temporal
# donde corre la app -> load_dotenv() simplemente no carga nada y todo
# sigue con los valores por defecto de cada os.getenv(...) de abajo, sin
# romper. Si en algún momento necesitás que el .exe SÍ lea variables de
# entorno (por ejemplo para credenciales que no quieras hardcodear como
# default), avisame y lo resolvemos aparte -> ese archivo tendría que
# vivir en una carpeta persistente y con permisos de escritura, no al
# lado del código fuente empaquetado (que es de solo lectura).
_ENV_PATH = Path(__file__).resolve().parent / ".env"
load_dotenv(dotenv_path=_ENV_PATH)

APP_NAME = "Factura MELI"


def _is_bundled() -> bool:
    """True cuando corre como .exe empaquetado con flet build (no en dev)."""
    return bool(os.environ.get("FLET_ASSETS_DIR"))


def _assets_dir() -> Path:
    """Carpeta de solo lectura con los recursos embebidos (tesseract, etc.)."""
    assets_dir = os.environ.get("FLET_ASSETS_DIR")
    if assets_dir:
        return Path(assets_dir)
    return Path(__file__).resolve().parent / "assets"


def _writable_data_dir() -> Path:
    """
    Carpeta persistente CON permisos de escritura para el usuario actual.
    - Empaquetado (Windows): %LOCALAPPDATA%\\Factura MELI
    - Desarrollo: ./data, junto al proyecto
    """
    if _is_bundled():
        base = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA")
        if base:
            return Path(base) / APP_NAME
    return Path(__file__).resolve().parent / "data"


class EmisorConfig:
    """Datos del emisor (quien factura). Sin valores reales por defecto:
    si falta EMISOR_* en el .env, quedan vacíos en vez de exponer datos
    de una persona/empresa real en el código fuente."""
    RAZON_SOCIAL = os.getenv("EMISOR_RAZON_SOCIAL", "")
    CUIT = os.getenv("EMISOR_CUIT", "")
    DOMICILIO = os.getenv("EMISOR_DOMICILIO", "")
    CONDICION_IVA = os.getenv("EMISOR_CONDICION_IVA", "Responsable Monotributo")
    PUNTO_VENTA = int(os.getenv("EMISOR_PUNTO_VENTA", "1"))
    TIPO_CBTE = int(os.getenv("EMISOR_TIPO_CBTE", "11"))  # 11 = Factura C


class ReceptorConfig:
    """Datos del receptor por defecto (se puede sobreescribir por corrida).
    Sin valores reales por defecto, por el mismo motivo que EmisorConfig."""
    RAZON_SOCIAL = os.getenv("RECEPTOR_RAZON_SOCIAL", "")
    CUIT = os.getenv("RECEPTOR_CUIT", "")
    DOMICILIO = os.getenv("RECEPTOR_DOMICILIO", "")
    CONDICION_IVA = os.getenv("RECEPTOR_CONDICION_IVA", "IVA Responsable Inscripto")
    CONDICION_VENTA = os.getenv("RECEPTOR_CONDICION_VENTA", "Transferencia Bancaria")


class MailConfig:
    SMTP_HOST = os.getenv("SMTP_HOST", "smtp.gmail.com")
    SMTP_PORT = int(os.getenv("SMTP_PORT", "587"))
    SMTP_USER = os.getenv("SMTP_USER", "")
    SMTP_PASSWORD = os.getenv("SMTP_PASSWORD", "")
    FROM_ADDR = os.getenv("MAIL_FROM", SMTP_USER)
    DEFAULT_TO = os.getenv("MAIL_DEFAULT_TO", "")  # destinatario por defecto


class PathConfig:
    # Carpeta de salida (PDFs generados, etc.): persistente y escribible.
    OUTPUT_DIR = os.getenv("OUTPUT_DIR", "") or str(_writable_data_dir() / "output")

    # Tesseract: si el usuario lo define explícitamente en .env, se respeta
    # (útil en Linux/Mac de desarrollo con tesseract instalado por el SO).
    # Si no, se usa el binario embebido dentro de assets/tesseract.
    _tess_dir = _assets_dir() / "tesseract"
    TESSERACT_CMD = os.getenv("TESSERACT_CMD", "") or str(_tess_dir / "tesseract.exe")
    TESSDATA_PREFIX = os.getenv("TESSDATA_PREFIX", "") or str(_tess_dir / "tessdata")
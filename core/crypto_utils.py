"""
core/crypto_utils.py
---------------------
Todo lo que en la mayoría de las guías se hace invocando al binario de
OpenSSL (`openssl genrsa`, `openssl req`, `openssl smime -sign`) se hace
acá directamente con la librería `cryptography`, que ya viaja empaquetada
adentro del .exe final. No hace falta que el usuario tenga OpenSSL
instalado ni que exista un `openssl.exe` embebido aparte.

Provee:
    - generar_clave_privada()   -> clave RSA 2048 bits
    - generar_csr()             -> CSR (Certificate Signing Request) con
                                    el Subject que espera ARCA/AFIP
    - firmar_tra_cms()          -> firma CMS/PKCS7 "no detached" del TRA,
                                    equivalente a `openssl smime -sign -nodetach`
    - cargar_clave_privada() / cargar_certificado()
    - dias_para_vencimiento()   -> para el aviso de renovación
"""
from __future__ import annotations

from pathlib import Path
from datetime import datetime, timezone

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.serialization import pkcs7
from cryptography.x509.oid import NameOID


def generar_clave_privada() -> rsa.RSAPrivateKey:
    """Genera un par de claves RSA de 2048 bits (mínimo exigido por ARCA)."""
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def guardar_clave_privada(clave: rsa.RSAPrivateKey, destino: Path) -> None:
    pem = clave.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.TraditionalOpenSSL,
        encryption_algorithm=serialization.NoEncryption(),
    )
    destino.write_bytes(pem)


def cargar_clave_privada(origen: Path) -> rsa.RSAPrivateKey:
    return serialization.load_pem_private_key(origen.read_bytes(), password=None)


def generar_csr(
    clave: rsa.RSAPrivateKey,
    cuit: str,
    razon_social: str,
    nombre_comun: str = "Factura MELI",
    pais: str = "AR",
) -> bytes:
    """
    Genera el CSR con el Subject en el formato que pide ARCA para
    'Administración de Certificados Digitales':
        C  = AR
        O  = Razón social
        CN = Nombre identificatorio del certificado
        serialNumber = "CUIT 20XXXXXXXXX"

    Devuelve el CSR en formato PEM (texto), listo para subir tal cual
    en el portal.
    """
    cuit_limpio = cuit.replace("-", "").strip()

    subject = x509.Name([
        x509.NameAttribute(NameOID.COUNTRY_NAME, pais),
        x509.NameAttribute(NameOID.ORGANIZATION_NAME, razon_social or "Contribuyente"),
        x509.NameAttribute(NameOID.COMMON_NAME, nombre_comun),
        x509.NameAttribute(NameOID.SERIAL_NUMBER, f"CUIT {cuit_limpio}"),
    ])

    csr = (
        x509.CertificateSigningRequestBuilder()
        .subject_name(subject)
        .sign(clave, hashes.SHA256())
    )
    return csr.public_bytes(serialization.Encoding.PEM)


def guardar_csr(csr_pem: bytes, destino: Path) -> None:
    destino.write_bytes(csr_pem)


def cargar_certificado(origen: Path) -> x509.Certificate:
    data = origen.read_bytes()
    # Acepta tanto PEM como DER, por si el usuario descarga el .crt en
    # cualquiera de los dos formatos desde el portal de ARCA.
    try:
        return x509.load_pem_x509_certificate(data)
    except ValueError:
        return x509.load_der_x509_certificate(data)


def dias_para_vencimiento(certificado: x509.Certificate) -> int:
    """Días restantes hasta que venza el certificado (puede ser negativo)."""
    vencimiento = certificado.not_valid_after_utc
    ahora = datetime.now(timezone.utc)
    return (vencimiento - ahora).days


def firmar_tra_cms(clave: rsa.RSAPrivateKey, certificado: x509.Certificate, tra_xml: bytes) -> bytes:
    """
    Firma el TRA (Ticket de Requerimiento de Acceso) con CMS/PKCS7,
    incluyendo el contenido (equivalente a `openssl smime -sign -nodetach
    -outform DER`), tal como lo exige el WSAA. Devuelve el mensaje CMS
    en DER, listo para mandar en base64 al método LoginCms.
    """
    firma = (
        pkcs7.PKCS7SignatureBuilder()
        .set_data(tra_xml)
        .add_signer(certificado, clave, hashes.SHA256())
        .sign(serialization.Encoding.DER, [pkcs7.PKCS7Options.Binary])
    )
    return firma

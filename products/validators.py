import os

from django.core.exceptions import ValidationError
from django.utils.translation import gettext_lazy as _

from utils.uploads import content_matches_extension, file_extension, read_header, sniff_family
from utils.video_codec import detect_video_codecs

IMAGE_EXTENSIONS = ['.jpg', '.jpeg', '.png', '.webp']
VIDEO_EXTENSIONS = ['.mp4', '.mov', '.webm']

MAX_IMAGE_SIZE = 5 * 1024 * 1024
MAX_VIDEO_SIZE = 80 * 1024 * 1024


def validate_media_extension(value):
    """
    Validate that a product media file has an allowed image or video extension.
    """
    ext = os.path.splitext(value.name)[1].lower()
    valid_extensions = IMAGE_EXTENSIONS + VIDEO_EXTENSIONS
    if ext not in valid_extensions:
        raise ValidationError(_(
            f"Extensión de archivo no válida: {ext}. Extensiones permitidas: "
            f"{', '.join(IMAGE_EXTENSIONS)} (imágenes), {', '.join(VIDEO_EXTENSIONS)} (video)."
        ))


def validate_media_size(value):
    """
    Validate that a product media file does not exceed the max size for its
    type (image or video), inferred from the file extension.
    """
    ext = os.path.splitext(value.name)[1].lower()
    filesize = value.size
    if ext in VIDEO_EXTENSIONS:
        if filesize > MAX_VIDEO_SIZE:
            raise ValidationError(_("El video supera el peso máximo permitido. Máximo permitido: 80MB."))
    elif filesize > MAX_IMAGE_SIZE:
        raise ValidationError(_("La imagen supera el peso máximo permitido. Máximo permitido: 5MB."))


def validate_media_content(value):
    """
    Valida que los magic bytes del archivo coincidan con su extensión
    (el Content-Type del cliente no es confiable), p. ej. un HTML llamado x.mp4.
    """
    if not content_matches_extension(value, IMAGE_EXTENSIONS + VIDEO_EXTENSIONS):
        raise ValidationError(_("El contenido del archivo no coincide con su extensión."))


# Códecs de video dentro de MP4/MOV que reproducen todos los navegadores (H.264).
BROWSER_SAFE_VIDEO_CODECS = {'avc1', 'avc3'}
HEVC_CODECS = {'hvc1', 'hev1', 'dvh1', 'dvhe'}

COMPATIBLE_VIDEO_HINT = (
    "Sube el video en MP4 con códec H.264. En iPhone: Ajustes > Cámara > Formatos > "
    "«Más compatible», o expórtalo con un conversor antes de subirlo."
)


def validate_video_codec(value):
    """
    Rechaza MP4/MOV cuyo video no sea H.264 (p. ej. HEVC/H.265 del iPhone),
    que muchos navegadores no pueden reproducir. WebM no se inspecciona.
    Los archivos que no son MP4/MOV reales los rechaza `validate_media_content`.
    """
    if file_extension(value) not in ('.mp4', '.mov') or sniff_family(read_header(value)) != 'isobmff':
        return
    codecs = detect_video_codecs(value)
    if codecs is None:
        raise ValidationError(_("No se pudo leer el video. " + COMPATIBLE_VIDEO_HINT))
    if not codecs:
        raise ValidationError(_("El archivo no contiene una pista de video."))
    if any(codec in HEVC_CODECS for codec in codecs):
        raise ValidationError(_(
            "El video está en formato HEVC (H.265), que muchos navegadores no pueden reproducir. "
            + COMPATIBLE_VIDEO_HINT
        ))
    if not set(codecs) <= BROWSER_SAFE_VIDEO_CODECS:
        raise ValidationError(_(
            "El formato del video no es compatible con todos los navegadores. " + COMPATIBLE_VIDEO_HINT
        ))


def validate_image_content(value):
    """Igual que `validate_media_content` pero solo admite imágenes."""
    if not content_matches_extension(value, IMAGE_EXTENSIONS):
        raise ValidationError(_("El contenido del archivo no coincide con su extensión."))


def validate_image_extension_only(value):
    ext = os.path.splitext(value.name)[1].lower()
    if ext not in IMAGE_EXTENSIONS:
        raise ValidationError(_(
            f"Extensión de archivo no válida: {ext}. Extensiones permitidas: {', '.join(IMAGE_EXTENSIONS)}."
        ))


MAX_MODEL_3D_SIZE = 25 * 1024 * 1024

GLB_MAGIC = b'glTF'
ZIP_MAGIC = b'PK\x03\x04'


def _max_model_3d_label():
    return f'{MAX_MODEL_3D_SIZE // (1024 * 1024)}MB'


def _validate_model_3d(value, ext, magic, label):
    """
    Shared GLB/USDZ check: extension, size and magic bytes. Browser MIME types
    are unreliable for these formats, so the file header is inspected instead.
    """
    if os.path.splitext(value.name)[1].lower() != ext:
        raise ValidationError(_(f"El archivo {label} debe tener la extensión {ext}."))
    if value.size > MAX_MODEL_3D_SIZE:
        raise ValidationError(_(
            f"El archivo {label} supera el peso máximo permitido. Máximo permitido: {_max_model_3d_label()}."
        ))
    try:
        value.seek(0)
        header = value.read(len(magic))
    finally:
        value.seek(0)
    if header != magic:
        raise ValidationError(_(f"El archivo no es un {label} válido."))


def validate_glb_file(value):
    _validate_model_3d(value, '.glb', GLB_MAGIC, 'GLB')


def validate_usdz_file(value):
    _validate_model_3d(value, '.usdz', ZIP_MAGIC, 'USDZ')

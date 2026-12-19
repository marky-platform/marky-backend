"""Detección del códec de video en archivos MP4/MOV (ISO BMFF / QuickTime).

Las extensiones .mp4/.mov son solo contenedores: el mismo archivo puede llevar
H.264 (reproducible en todos los navegadores) o HEVC/H.265 (el formato por
defecto del iPhone, que Chrome/Firefox no reproducen en muchos equipos).
Aquí se recorren los átomos hasta `moov/trak/mdia/minf/stbl/stsd` para leer el
fourcc de cada pista de video, sin cargar el `mdat` (los datos) en memoria.
"""
import struct

# El átomo `moov` (índice/metadatos) suele pesar KB; un tope evita leer
# en memoria un archivo malformado que declare un `moov` gigante.
MAX_MOOV_BYTES = 32 * 1024 * 1024

_CONTAINERS = {b'trak', b'mdia', b'minf', b'stbl'}


def _iter_boxes(buf, start, end):
    """Itera (tipo, inicio_payload, fin_payload) de los átomos en buf[start:end]."""
    off = start
    while off + 8 <= end:
        size, typ = struct.unpack('>I4s', buf[off:off + 8])
        header = 8
        if size == 1:
            if off + 16 > end:
                return
            size = struct.unpack('>Q', buf[off + 8:off + 16])[0]
            header = 16
        elif size == 0:
            size = end - off
        if size < header or off + size > end:
            return
        yield typ, off + header, off + size
        off += size


def _read_moov(value):
    """Devuelve los bytes del payload de `moov`, o None si no se encuentra."""
    value.seek(0, 2)
    file_end = value.tell()
    off = 0
    while off + 8 <= file_end:
        value.seek(off)
        head = value.read(16)
        if len(head) < 8:
            return None
        size, typ = struct.unpack('>I4s', head[:8])
        header = 8
        if size == 1:
            if len(head) < 16:
                return None
            size = struct.unpack('>Q', head[8:16])[0]
            header = 16
        elif size == 0:
            size = file_end - off
        if size < header:
            return None
        if typ == b'moov':
            length = size - header
            if length > MAX_MOOV_BYTES:
                return None
            value.seek(off + header)
            data = value.read(length)
            return data if len(data) == length else None
        off += size
    return None


def _track_video_codecs(buf, start, end, found):
    handler = None
    stsd = None
    stack = [(b'trak', start, end)]
    while stack:
        parent, s, e = stack.pop()
        for typ, ps, pe in _iter_boxes(buf, s, e):
            # Solo el `hdlr` de `mdia` dice el tipo de pista; QuickTime trae otro
            # dentro de `minf` (data handler, p. ej. 'alis') que no cuenta.
            if typ == b'hdlr' and parent == b'mdia' and pe - ps >= 12:
                # version/flags (4) + pre_defined/component_type (4) + handler_type (4)
                handler = buf[ps + 8:ps + 12]
            elif typ == b'stsd':
                stsd = (ps, pe)
            elif typ in _CONTAINERS:
                stack.append((typ, ps, pe))
    if handler != b'vide' or stsd is None:
        return
    ps, pe = stsd
    # version/flags (4) + entry_count (4), luego entradas [size(4) + format(4) ...]
    for fmt, _s, _e in _iter_boxes(buf, ps + 8, pe):
        found.append(fmt.decode('latin-1'))


def detect_video_codecs(value):
    """
    Lista los fourcc de las pistas de video (p. ej. ['avc1'] o ['hvc1']).
    Devuelve None si no se puede leer la estructura del archivo.
    Deja el archivo rebobinado.
    """
    try:
        moov = _read_moov(value)
    except (OSError, struct.error):
        moov = None
    finally:
        value.seek(0)
    if moov is None:
        return None
    found = []
    for typ, ps, pe in _iter_boxes(moov, 0, len(moov)):
        if typ == b'trak':
            _track_video_codecs(moov, ps, pe, found)
    return found

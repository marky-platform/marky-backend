"""Stable public product URLs: `/<business_id>/<readable-name>-<code>`.

The code (6 chars, lowercase alphanumerics without look-alikes) is allocated
once when the product is created and never changes. It is what identifies the
product; the readable prefix follows the current name and only decorates the
URL, so a stale prefix resolves to the same product and the clients redirect
to the canonical path.

The last hyphen separates the code, so names with several hyphens work. This
module imports no models so migrations can use it with historical models.
"""
import secrets

from django.utils.text import slugify

PUBLIC_CODE_LENGTH = 6
# No 0/o, 1/l/i: codes get read aloud and typed from printed QRs.
PUBLIC_CODE_ALPHABET = 'abcdefghjkmnpqrstuvwxyz23456789'
PUBLIC_SLUG_PREFIX_MAX_LENGTH = 80
PUBLIC_SLUG_FALLBACK_PREFIX = 'producto'
MAX_CODE_ATTEMPTS = 10


def generate_public_code():
    return ''.join(secrets.choice(PUBLIC_CODE_ALPHABET) for _ in range(PUBLIC_CODE_LENGTH))


def is_valid_public_code(code):
    return (
        isinstance(code, str)
        and len(code) == PUBLIC_CODE_LENGTH
        and all(char in PUBLIC_CODE_ALPHABET for char in code)
    )


def public_slug_prefix(name):
    """Readable URL prefix for `name` ('Panetone Chocolate!' -> 'panetone-chocolate')."""
    prefix = slugify(name or '')[:PUBLIC_SLUG_PREFIX_MAX_LENGTH].strip('-')
    return prefix or PUBLIC_SLUG_FALLBACK_PREFIX


def build_public_path(name, code):
    """`<prefix>-<code>`, the last URL segment of a product; None while it has no code."""
    if not code:
        return None
    return f'{public_slug_prefix(name)}-{code}'


def split_public_path(segment):
    """`'panetone-chocolate-8f3k2z'` -> `('panetone-chocolate', '8f3k2z')`; None if malformed."""
    if not isinstance(segment, str) or '-' not in segment:
        return None
    prefix, _, code = segment.rpartition('-')
    if not prefix or not is_valid_public_code(code):
        return None
    return prefix, code

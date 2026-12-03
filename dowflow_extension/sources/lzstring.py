"""Small, dependency-free decoder for lz-string URI-safe payloads.

DMM publishes a hash list as ``compressToEncodedURIComponent(JSON.stringify(...))``
in a URL fragment (``.../hashlist#<payload>``) or in a ``lists/<uuid>.txt``
file.  Python's standard library has no lz-string decoder, and DowFlow must not
pull a Node.js runtime or a server-side package just to read a shared list.

This is an independent implementation of the format, not a copy of DMM's
TypeScript or of the JavaScript lz-string package.  It implements only the
decoder used by DMM; compression is deliberately absent.

The URI-safe alphabet is ``A-Z a-z 0-9 + - $`` and a literal space in a copied
URL is treated as ``+``, matching the browser behaviour DMM relies on.
"""

from __future__ import annotations

URI_SAFE_ALPHABET = (
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+-$"
)
_BASE = {character: index for index, character in enumerate(URI_SAFE_ALPHABET)}
MAX_DECODED = 64 * 1024 * 1024


class LzStringError(ValueError):
    """The payload is not a valid lz-string URI-safe value."""


def _base_value(character: str) -> int:
    # ``str.charAt`` past the end is ``""`` and ``indexOf("")`` is 0 in the
    # JavaScript implementation; callers never intentionally read that far,
    # but matching it keeps malformed input from raising a Python-only error.
    if not character:
        return 0
    return _BASE.get(character, -1)


def decompress_from_encoded_uri_component(value: str) -> str:
    """Decode one lz-string URI-safe payload.

    Raises :class:`LzStringError` for characters outside the alphabet and for
    truncated payloads, so a malformed hash list is reported as malformed
    rather than silently returning an empty list.
    """
    if value is None:
        raise LzStringError("payload lz-string absent")
    if not isinstance(value, str):
        raise LzStringError("payload lz-string non textuel")
    text = value.replace(" ", "+")
    if not text:
        raise LzStringError("payload lz-string vide")
    for character in text:
        if character not in _BASE:
            raise LzStringError("caractère hors alphabet lz-string")
    return _decompress(text)


def _decompress(text: str) -> str:
    length = len(text)
    reset_value = 32
    data_value = _base_value(text[0]) if text else 0
    data_position = reset_value
    data_index = 1

    def next_value() -> int:
        nonlocal data_value, data_position, data_index
        character = text[data_index] if data_index < length else ""
        data_index += 1
        return _base_value(character)

    def read_bits(count: int) -> int:
        nonlocal data_value, data_position
        bits = 0
        power = 1
        max_power = 1 << count
        while power != max_power:
            resb = data_value & data_position
            data_position >>= 1
            if data_position == 0:
                data_position = reset_value
                data_value = next_value()
            if resb > 0:
                bits |= power
            power <<= 1
        return bits

    # The first two bits select the width of the first literal.
    marker = read_bits(2)
    if marker == 0:
        character = chr(read_bits(8))
    elif marker == 1:
        character = chr(read_bits(16))
    else:
        raise LzStringError("payload lz-string vide")

    dictionary: list[str | None] = [None, None, None, character]
    enlarge_in = 4
    dict_size = 4
    num_bits = 3
    word = character
    result: list[str] = [character]
    decoded_size = len(character)

    while True:
        # A truncated payload must never be accepted as a shorter list.
        if data_index > length:
            raise LzStringError("payload lz-string tronqué")

        code = read_bits(num_bits)
        if code == 0:
            dictionary.append(chr(read_bits(8)))
            code = dict_size
            dict_size += 1
            enlarge_in -= 1
        elif code == 1:
            dictionary.append(chr(read_bits(16)))
            code = dict_size
            dict_size += 1
            enlarge_in -= 1
        elif code == 2:
            return "".join(result)

        if enlarge_in == 0:
            enlarge_in = 1 << num_bits
            num_bits += 1

        if code < len(dictionary) and dictionary[code] is not None:
            entry = dictionary[code]
        elif code == dict_size:
            entry = word + word[0]
        else:
            raise LzStringError("dictionnaire lz-string incohérent")

        decoded_size += len(entry)
        if decoded_size > MAX_DECODED:
            raise LzStringError("payload lz-string trop volumineux")
        result.append(entry)
        dictionary.append(word + entry[0])
        dict_size += 1
        enlarge_in -= 1
        word = entry

        if enlarge_in == 0:
            enlarge_in = 1 << num_bits
            num_bits += 1


__all__ = [
    "LzStringError",
    "MAX_DECODED",
    "URI_SAFE_ALPHABET",
    "decompress_from_encoded_uri_component",
]

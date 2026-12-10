import base64
import struct
import zlib


def build_simple_flowchart_data_url():
    width = 240
    height = 120
    pixels = bytearray([255] * width * height * 3)

    def set_black(x, y):
        offset = (y * width + x) * 3
        pixels[offset:offset + 3] = b"\x00\x00\x00"

    def draw_rectangle(left, top, right, bottom):
        for x in range(left, right + 1):
            set_black(x, top)
            set_black(x, bottom)
        for y in range(top, bottom + 1):
            set_black(left, y)
            set_black(right, y)

    draw_rectangle(15, 35, 85, 85)
    draw_rectangle(155, 35, 225, 85)

    for x in range(86, 155):
        set_black(x, 60)
    for offset in range(10):
        set_black(154 - offset, 60 - offset)
        set_black(154 - offset, 60 + offset)

    raw_rows = b"".join(
        b"\x00" + bytes(
            pixels[y * width * 3:(y + 1) * width * 3]
        )
        for y in range(height)
    )

    def png_chunk(chunk_type, data):
        return (
            struct.pack(">I", len(data))
            + chunk_type
            + data
            + struct.pack(
                ">I",
                zlib.crc32(chunk_type + data) & 0xFFFFFFFF
            )
        )

    png = (
        b"\x89PNG\r\n\x1a\n"
        + png_chunk(
            b"IHDR",
            struct.pack(
                ">IIBBBBB",
                width,
                height,
                8,
                2,
                0,
                0,
                0
            )
        )
        + png_chunk(b"IDAT", zlib.compress(raw_rows))
        + png_chunk(b"IEND", b"")
    )

    encoded = base64.b64encode(png).decode("ascii")
    return f"data:image/png;base64,{encoded}"

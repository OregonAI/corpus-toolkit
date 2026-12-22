"""A minimal PDF writer for tests of the font checks (tests/test_pdf_ligature_glyphs.py, corpus-toolkit#267): a page of text in fonts whose codes, ToUnicode maps and widths the test
chooses. No font program is embedded (the checks read dictionaries and content streams only), so `pdftotext` is not asked
to read these."""
from __future__ import annotations


def cmap(mapping: dict[int, str], width: int = 2) -> bytes:
    rows = "\n".join(f"<{code:0{width * 2}X}> <{text.encode('utf-16-be').hex().upper()}>" for code, text in mapping.items())
    data = (f"/CIDInit /ProcSet findresource begin 12 dict begin begincmap\n1 begincodespacerange <{0:0{width * 2}X}> "
            f"<{'F' * width * 2}> endcodespacerange\n{len(mapping)} beginbfchar\n{rows}\nendbfchar\nendcmap end end").encode()
    return f"<< /Length {len(data)} >>\nstream\n".encode() + data + b"\nendstream"


def type0_font(base: str, widths: dict[int, int], to_unicode: dict[int, str] | None, dw: int = 1000) -> list[str | bytes]:
    """Objects (as text, `{n}` is replaced by the object's own number for the ToUnicode stream) of a Type0 / Identity-H font."""
    w = " ".join(f"{c} [{v}]" for c, v in sorted(widths.items()))
    objs: list[str | bytes] = [
        f"<< /Type /Font /Subtype /Type0 /BaseFont /{base} /Encoding /Identity-H /DescendantFonts [{{+1}} 0 R]"
        + (" /ToUnicode {+2} 0 R" if to_unicode is not None else "") + " >>",
        f"<< /Type /Font /Subtype /CIDFontType2 /BaseFont /{base} /CIDSystemInfo << /Registry (Adobe) /Ordering (Identity) "
        f"/Supplement 0 >> /DW {dw} /W [{w}] >>"]
    if to_unicode is not None:
        objs.append(cmap(to_unicode))
    return objs


def simple_font(base: str, first: int, widths: list[int], to_unicode: dict[int, str] | None) -> list[str | bytes]:
    objs: list[str | bytes] = [f"<< /Type /Font /Subtype /TrueType /BaseFont /{base} /FirstChar {first} /LastChar {first + len(widths) - 1} "
                               f"/Widths [{' '.join(str(w) for w in widths)}]"
                               + (" /ToUnicode {+1} 0 R" if to_unicode is not None else "") + " >>"]
    if to_unicode is not None:
        objs.append(cmap(to_unicode, width=1))
    return objs


def pdf(pages: list[tuple[dict[str, list[str | bytes]], str]], form: tuple[str, dict[str, list[str | bytes]], str] | None = None,
        inherit: bool = False) -> bytes:
    """A PDF of `pages`: each is ({font resource name: font objects}, content stream text). `form` is (name, fonts, content)
    of a form XObject that page 1 draws with `/name Do` (its content is the stream text; its fonts are its own). `inherit` puts the
    resources of the pages on the page tree node, as a PDF may, instead of on each page."""
    objs: list[str | bytes] = []            # object n is objs[n - 1]

    def add(group: list[str | bytes]) -> int:
        first = len(objs) + 1
        for o in group:
            objs.append(o.replace("{+1}", str(first + 1)).replace("{+2}", str(first + 2)) if isinstance(o, str) else o)
        return first

    def stream(data: bytes | str, extra: str = "") -> bytes:
        data = data.encode("latin1") if isinstance(data, str) else data
        return f"<< /Length {len(data)} {extra}>>\nstream\n".encode() + data + b"\nendstream"

    objs.append("<< /Type /Catalog /Pages 2 0 R >>")
    objs.append("")                                         # the page tree, written last
    kids = []
    for n, (fonts, content) in enumerate(pages, 1):
        res = {}
        for name, group in fonts.items():
            res[name] = add(group)
        xobj = ""
        if form and n == 1:
            fres = {name: add(group) for name, group in form[1].items()}
            fonts_txt = " ".join(f"/{k} {v} 0 R" for k, v in fres.items())
            objs.append(stream(form[2], f"/Type /XObject /Subtype /Form /BBox [0 0 600 800] /Resources << /Font << {fonts_txt} >> >> "))
            xobj = f"/XObject << /{form[0]} {len(objs)} 0 R >>"
        objs.append(stream(content))
        content_no = len(objs)
        fonts_txt = " ".join(f"/{k} {v} 0 R" for k, v in res.items())
        resources = f"/Resources << /Font << {fonts_txt} >> {xobj} >>"
        inherited = resources if inherit else ""
        objs.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 600 800] /Contents {content_no} 0 R "
                    f"{'' if inherit else resources} >>")
        kids.append(len(objs))
    objs[1] = f"<< /Type /Pages /Kids [{' '.join(f'{k} 0 R' for k in kids)}] /Count {len(kids)} {inherited} >>"
    out = bytearray(b"%PDF-1.7\n")
    offsets = []
    for i, o in enumerate(objs, 1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n".encode() + (o.encode("latin1") if isinstance(o, str) else o) + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    for off in offsets:
        out += f"{off:010d} 00000 n \n".encode()
    out += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return bytes(out)


def hexstr(*codes: int, width: int = 2) -> str:
    return "<" + "".join(f"{c:0{width * 2}X}" for c in codes) + ">"

"""按页生成只读预览。解析进程只接收文件字节和格式，不接收路径、登录态或远程链接。"""
import base64
import csv
import hashlib
import io
import json
import os
import subprocess
import sys
import threading
from itertools import islice
from pathlib import Path
from zipfile import ZipFile

SLOTS = threading.BoundedSemaphore(2)
MAX_SIZE = 50 * 1024 * 1024
TEXT = {"txt", "md", "markdown", "json", "py", "sql", "js", "ts", "css", "html", "xml", "yaml", "yml", "log", "sh"}
RASTER = {"png", "jpg", "jpeg", "webp", "gif", "bmp"}
TABLE = {"xlsx", "xls", "csv", "tsv"}
OFFICE = {"doc", "docx", "ppt", "pptx"}
SUPPORTED = TEXT | TABLE | RASTER | OFFICE | {"pdf"}


def _parse(ext, content, page, sheet, agent, thumbnails):
    result = subprocess.run(
        [sys.executable, "-I", str(Path(__file__).resolve()), ext, str(page), str(sheet),
         str(int(agent)), str(int(thumbnails))],
        input=content, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, cwd="/", timeout=15,
        env={"PATH": os.defpath, "OPENBLAS_NUM_THREADS": "1"},
    )
    if result.returncode:
        raise Unavailable("未能读取文件，请检查文件是否完整、加密或过于复杂。可下载原件查看")
    return json.loads(result.stdout)


def preview(filename, content, *, page=1, sheet=0, agent=False, user_id=0, thumbnails=False, layout=None):
    from app.core.response import bad_request, BizError
    ext = Path(filename).suffix.lower()[1:]
    if ext not in SUPPORTED:
        raise bad_request("暂不支持这种格式的在线预览，可以下载原件查看")
    if not content or len(content) > MAX_SIZE:
        raise bad_request("仅可预览非空且不超过 50 MB 的文件")
    if not (1 <= page <= 10000 and 0 <= sheet < 1000):
        raise bad_request("页码或工作表超出范围")
    if not SLOTS.acquire(timeout=2):
        raise BizError(42901, "当前预览较多，请稍后重试")
    try:
        data = None
        # 已进入简版的文档翻页、引用都沿用原分段。排版服务恢复后仍由用户选择重新排版。
        if ext in OFFICE and not (layout is False and ext in {"docx", "pptx"}):
            from app.services.xiaoju_office_render import office_pdf, RenderUnavailable
            try:
                pdf = office_pdf(ext, content, user_id)
                kind = "office-slides" if ext.startswith("ppt") else "office-document"
                data = _parse(kind, pdf, page, sheet, agent, thumbnails)
            except (RenderUnavailable, Unavailable, subprocess.TimeoutExpired, ValueError):
                if layout:
                    raise bad_request("原版式暂不可用，请重新预览并核对页码后再引用") from None
                if ext in {"doc", "ppt"}:
                    raise bad_request("排版暂时不可用，请稍后重试") from None
        if data is None:
            data = _parse(ext, content, page, sheet, agent, thumbnails)
        if "error" in data:
            raise bad_request(data["error"])
        if not agent:
            data["file_revision"] = hashlib.sha256(content).hexdigest()
        return {"filename": filename, "size": len(content), **data}
    except Unavailable as exc:
        raise bad_request(str(exc)) from None
    except (subprocess.TimeoutExpired, OSError, ValueError):
        raise bad_request("预览超时或文件过于复杂，可以下载原件查看") from None
    finally:
        SLOTS.release()


def recognize_visual_page(filename, content, *, page, user_id):
    """Transcribe one authorized attachment page with the configured vision service."""
    from app.core.response import bad_request
    from app.integration import llm
    from app.services.kb_extract import _vision_pages

    if not llm.vision_enabled():
        raise bad_request("此页为图片或扫描件，服务器尚未配置图像识别。")
    rendered = preview(filename, content, page=page, user_id=user_id)
    if not rendered.get("image"):
        raise bad_request("当前文件没有可识别的图像。")
    pages = rendered.get("pages", 1)
    text = _vision_pages([(page, base64.b64decode(rendered["image"]))], pages)[page]
    return text, pages


def _quote_json(value, budget=6000):
    """在单元格、段落或字符边界截取，不把未闭合的 JSON 当作引用传给模型。"""
    text = json.dumps(value, ensure_ascii=False)
    if len(text) <= budget:
        return text, False
    if isinstance(value, str):
        low, high = 0, min(len(value), budget)
        while low < high:
            end = (low + high + 1) // 2
            if len(json.dumps(value[:end], ensure_ascii=False)) <= budget:
                low = end
            else:
                high = end - 1
        return json.dumps(value[:low], ensure_ascii=False), True
    # 引用由行、列映射或系统生成的段落列表组成，优先保留完整项。
    mapping = isinstance(value, dict)
    opening, closing = ("{", "}") if mapping else ("[", "]")
    chunks, remaining = [], budget - 2
    for key, child in (value.items() if mapping else enumerate(value)):
        prefix = json.dumps(key, ensure_ascii=False) + ": " if mapping else ""
        entry = json.dumps(child, ensure_ascii=False)
        if len(prefix) + len(entry) > remaining:
            if not chunks and remaining > len(prefix) + 2:
                chunks.append(prefix + _quote_json(child, remaining - len(prefix))[0])
            break
        chunks.append(prefix + entry)
        remaining -= len(prefix) + len(entry) + 2
    return opening + ", ".join(chunks) + closing, True


def excerpt(filename, content, *, page, sheet, row=None, user_id=0, layout=None, file_revision=None):
    """仅在发送引用时从原文件重读。引用行号对应界面页码，不受筛选、排序影响。"""
    from app.core.response import bad_request, conflict
    if file_revision and hashlib.sha256(content).hexdigest() != file_revision:
        raise conflict("文件已更新，请重新预览并选择要引用的内容")
    ext = Path(filename).suffix.lower()[1:]
    # 简版 Word 的界面每段 65 个内容块，不能按模型每段 10 个内容块的页码重新定位。
    agent = ext in RASTER | OFFICE | {"pdf"} and not (ext in {"docx", "pptx"} and layout is False)
    item = preview(filename, content, page=page, sheet=sheet, user_id=user_id, agent=agent, layout=layout)
    if row is not None and item["kind"] != "table":
        raise bad_request("只能引用表格中的原始行号")
    reference = {"filename": filename, "page": page, "kind": item["kind"]}
    if item["kind"] == "table":
        # 模型每页行数小于界面，引用使用物理行号而非界面页码。
        reference.pop("page")
        reference["sheet"] = item["sheets"][sheet]
        if row is not None:
            index = row - item["start"] - 1
            if not 0 <= index < len(item["rows"]):
                raise bad_request("引用行已变化，请重新打开文件")
            reference["row"] = row
            from openpyxl.utils import get_column_letter
            value = {f"{get_column_letter(n)}{row}": cell for n, cell in enumerate(item["rows"][index], 1)}
            reference["row_numbering"] = "按原表从 1 起编号，包含表头。单元格坐标已经定位到所选行。"
            first = item if page == 1 else preview(filename, content, page=1, sheet=sheet, user_id=user_id)
            if first["rows"] and row != 1:
                reference["first_row"] = [v[:80] for v in first["rows"][0][:40]]
        else:
            reference["start_row"] = item["start"] + 1
            value = {str(n): cells for n, cells in enumerate(item["rows"][:12], item["start"] + 1)}
    else:
        value = item.get("text") or item.get("blocks") or item.get("note") or "当前页未提取出正文"
    if item.get("layout") is False and item["kind"] == "document":
        reference["segment"] = reference.pop("page")
        reference["note"] = item["note"]
    reference["excerpt"], truncated = _quote_json(value)
    reference["partial"] = bool(page > 1 or item.get("more") or item.get("clipped") or truncated
                                or item["kind"] == "table" and (row or len(item["rows"]) > 12))
    return reference


class Unavailable(Exception):
    pass


def _decode(content):
    if content.startswith((b"\xff\xfe", b"\xfe\xff")):
        return content.decode("utf-16")
    try:
        return content.decode("utf-8-sig")
    except UnicodeError:
        return content.decode("gb18030", errors="replace")


def _check_office(content):
    with ZipFile(io.BytesIO(content)) as archive:
        entries = archive.infolist()
        if len(entries) > 5000 or sum(i.file_size for i in entries) > 128 * 1024 * 1024:
            raise Unavailable("文件解压后过大，请下载原件查看")


def _grid(ext, content, page, sheet, agent):
    size, width, length = (12, 40, 300) if agent else (80, 80, 600)
    start = (page - 1) * size
    names, total, cols = ["数据"], None, 0
    if ext == "xlsx":
        from openpyxl import load_workbook
        book = load_workbook(io.BytesIO(content), read_only=True, data_only=True, keep_links=False)
        names = [s.title for s in book.worksheets]
        if sheet >= len(names):
            raise Unavailable("找不到该工作表")
        ws = book.worksheets[sheet]
        total, cols = ws.max_row, ws.max_column or 0
        rows = ws.iter_rows(min_row=start + 1, max_row=start + size + 1, max_col=min(cols or width, width), values_only=True)
    elif ext == "xls":
        import xlrd
        book = xlrd.open_workbook(file_contents=content, on_demand=True)
        names = book.sheet_names()
        if sheet >= len(names):
            raise Unavailable("找不到该工作表")
        ws = book.sheet_by_index(sheet)
        total, cols = ws.nrows, ws.ncols

        def value(c):
            if c.ctype == xlrd.XL_CELL_DATE:
                return xlrd.xldate_as_datetime(c.value, book.datemode)
            return c.value

        rows = ([value(c) for c in ws.row_slice(i, 0, width)] for i in range(start, min(total, start + size + 1)))
    else:
        reader = csv.reader(io.StringIO(_decode(content), newline=""), delimiter="," if ext == "csv" else "\t")
        rows = islice(reader, start, start + size + 1)
    if sheet >= len(names):
        raise Unavailable("找不到该工作表")
    table, more, clipped = [], False, cols > width or len(names) > 1000
    for row in rows:
        if len(table) == size:
            more = True
            break
        cells = []
        clipped |= len(row) > width
        for v in row[:width]:
            text = "" if v is None else str(v)
            clipped |= len(text) > length
            cells.append(text[:length] + ("…" if len(text) > length else ""))
        table.append(cells)
    if not table and start:
        raise Unavailable("已到表格末尾")
    return dict(kind="table", sheets=names[:1000], sheet=sheet, rows=table, start=start, total=total if total is not None or more else start + len(table),
                more=more, clipped=clipped, note="显示已保存的值，未计算的公式可能为空" if ext == "xlsx" else "")


def _document(content, page, agent):
    from docx import Document
    from docx.text.paragraph import Paragraph
    doc = Document(io.BytesIO(content))
    blocks, clipped = [], False
    limit = 10 if agent else 65
    start = (page - 1) * limit
    for block in doc.iter_inner_content():
        if isinstance(block, Paragraph):
            if not block.text.strip():
                continue
            name = block.style.name if block.style else ""
            text = block.text.strip()
            clipped |= len(text) > 6000
            blocks.append(dict(kind="heading" if name.startswith(("Title", "Heading", "标题")) else "text", text=text[:6000]))
        else:
            for row in block.rows:
                cells = row.cells
                clipped |= len(cells) > 32
                values = [c.text.strip() for c in cells[:32]]
                clipped |= any(len(v) > 500 for v in values)
                blocks.append(dict(kind="row", cells=[v[:500] for v in values]))
                if len(blocks) > start + limit:
                    break
        if len(blocks) > start + limit:
            break
    return dict(kind="document", blocks=blocks[start:start + limit], more=len(blocks) > start + limit,
                clipped=clipped, layout=False, note="排版未完成，暂时仅显示文字和表格，分段与原页码不同。")


def _slides(content, page):
    from pptx import Presentation
    deck = Presentation(io.BytesIO(content))
    if page > len(deck.slides):
        raise Unavailable("页码超出范围")
    slide = deck.slides[page - 1]
    blocks = []

    def visit(shapes):
        for shape in shapes:
            if hasattr(shape, "shapes"):
                yield from visit(shape.shapes)
            elif shape.has_text_frame and shape.text.strip():
                yield dict(kind="heading" if shape == slide.shapes.title else "text", text=shape.text.strip()[:6000])
            elif shape.has_table:
                for row in shape.table.rows:
                    yield dict(kind="row", cells=[c.text[:500] for c in list(row.cells)[:32]])

    blocks.extend(islice(visit(slide.shapes), 101))
    return dict(kind="slides", pages=len(deck.slides), blocks=blocks[:100], clipped=len(blocks) > 100,
                layout=False, note="排版未完成，暂时仅显示幻灯片文字和表格。")


def _office_page(content, page, kind, agent, thumbnails):
    import pymupdf
    with pymupdf.open(stream=content, filetype="pdf") as doc:
        if doc.needs_pass or page > len(doc):
            raise Unavailable("该文档已加密或页码超出范围")
        item = doc[page - 1]
        rect = item.rect
        text = item.get_text(sort=True).strip()
        limit = 6000 if agent else 24000
        result = dict(kind=kind, layout=True, pages=len(doc), text=text[:limit], text_clipped=len(text) > limit,
                      width=round(rect.width, 2), height=round(rect.height, 2))
        if agent:
            result["clipped"] = result["text_clipped"]
            result["note"] = "只提取本页文字层，不能据此推断未识别的图片内容。"
            return result

        def raster(target, longest, quality):
            scale = min(6, longest / max(target.rect.width, target.rect.height))
            pixmap = target.get_pixmap(matrix=pymupdf.Matrix(scale, scale), colorspace=pymupdf.csRGB, alpha=False)
            return base64.b64encode(pixmap.tobytes("jpg", jpg_quality=quality)).decode()

        result["image"] = raster(item, 2600, 95)
        if thumbnails and len(doc) > 1:
            start = ((page - 1) // 6) * 6
            result["thumbnails"] = [{"page": i + 1, "image": raster(doc[i], 176, 80)}
                                    for i in range(start, min(start + 6, len(doc)))]
        return result


def _render(ext, content, page, sheet, agent, thumbnails=False):
    if ext in {"office-document", "office-slides"}:
        return _office_page(content, page, ext.removeprefix("office-"), agent, thumbnails)
    if ext in {"docx", "xlsx", "pptx"}:
        _check_office(content)
    if ext in TABLE:
        return _grid(ext, content, page, sheet, agent)
    if ext in TEXT:
        text = _decode(content)
        if "\0" in text:
            raise Unavailable("文件包含二进制数据，无法作为文本预览")
        size = 1500 if agent else 60000
        start = (page - 1) * size
        return dict(kind="markdown" if ext in {"md", "markdown"} else "text", text=text[start:start + size],
                    pages=max(1, (len(text) + size - 1) // size))
    if ext == "docx":
        return _document(content, page, agent)
    if ext == "pptx":
        return _slides(content, page)
    if ext == "pdf":
        import pymupdf
        with pymupdf.open(stream=content, filetype="pdf") as doc:
            if doc.needs_pass:
                raise Unavailable("这是加密 PDF，请下载原件后输入密码查看")
            if page > len(doc):
                raise Unavailable("页码超出范围")
            item = doc[page - 1]
            if agent:
                text = item.get_text(sort=True).strip()
                return dict(kind="pdf", pages=len(doc), text=text[:1500], clipped=len(text) > 1500,
                            note="" if text else "本页没有可提取的文字，不能推断扫描内容")
            scale = min(2.5, 2000 / max(item.rect.width, item.rect.height))
            pix = item.get_pixmap(matrix=pymupdf.Matrix(scale, scale), alpha=False)
            return dict(kind="pdf", pages=len(doc), image=base64.b64encode(pix.tobytes("jpg", jpg_quality=90)).decode())
    if ext in RASTER:
        from PIL import Image, ImageOps
        with Image.open(io.BytesIO(content), formats=["PNG", "JPEG", "GIF", "WEBP", "BMP"]) as source:
            if source.width * source.height > 36000000:
                raise Unavailable("图片分辨率过大，请下载原件查看")
            width, height = source.size
            if source.getexif().get(274) in {5, 6, 7, 8}:
                width, height = height, width
            data = dict(kind="image", width=width, height=height)
            if agent:
                return {**data, "note": "仅取得图片尺寸，未识别图中文字。请使用已授权的图像识别功能。"}
            source.thumbnail((2200, 2200))
            img = ImageOps.exif_transpose(source).convert("RGBA")
            canvas = Image.new("RGB", img.size, "white")
            canvas.paste(img, mask=img.getchannel("A"))
            out = io.BytesIO()
            canvas.save(out, "JPEG", quality=90)
            return {**data, "image": base64.b64encode(out.getvalue()).decode()}
    raise Unavailable("暂不支持预览")


if __name__ == "__main__":
    import resource
    resource.setrlimit(resource.RLIMIT_CPU, (10, 11))
    if sys.platform.startswith("linux"):
        resource.setrlimit(resource.RLIMIT_AS, (512 * 1024**2,) * 2)
    try:
        index = int(sys.argv[2])
        limit = 96 * 1024**2 if sys.argv[1].startswith("office-") else MAX_SIZE
        result = _render(sys.argv[1], sys.stdin.buffer.read(limit + 1), index, int(sys.argv[3]),
                         bool(int(sys.argv[4])), bool(int(sys.argv[5])))
        if index > result.get("pages", index):
            raise Unavailable("页码超出范围")
        result["page"] = index
        result.setdefault("more", index < result.get("pages", index))
    except Unavailable as exc:
        result = {"error": str(exc)}
    print(json.dumps(result, ensure_ascii=False))

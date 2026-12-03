"""四类文档离线解析器：PDF / Word / PPT / Excel → Document IR。

所有解析都在本地完成，不调用模型；输出统一 IR 供按需检索与分块。
"""
from __future__ import annotations

from pathlib import Path

from ..context.manager import count_tokens
from .ir import Block, DocumentIR, OutlineNode, new_block_id

EXT_TYPE = {
    ".pdf": "pdf",
    ".docx": "docx",
    # 老版 .doc 是 OLE2 复合文档，python-docx 打不开；在 parse_document 里单独拦截提示
    ".pptx": "pptx",
    ".ppt": "pptx",
    ".xlsx": "xlsx",
    ".xlsm": "xlsx",
    ".xls": "xlsx",
    ".txt": "text",
    ".md": "text",
}


def detect_type(path: Path) -> str:
    return EXT_TYPE.get(path.suffix.lower(), "unknown")


def parse_document(path: Path) -> DocumentIR:
    """统一入口：按扩展名分派解析器。"""
    if not path.exists():
        raise FileNotFoundError(f"文件不存在：{path}")
    # 老版 .doc 是 OLE2 复合文档，python-docx 必然失败；明确拒绝并给出可行路径
    if path.suffix.lower() == ".doc":
        raise ValueError(
            "暂不支持老版 .doc 格式：请先用 Word 另存为 .docx 再上传；"
            "或直接让助手用 read 工具读取该文件（Word COM 通道，需本机装有 Word）"
        )
    dtype = detect_type(path)
    parser = {
        "pdf": _parse_pdf,
        "docx": _parse_docx,
        "pptx": _parse_pptx,
        "xlsx": _parse_xlsx,
        "text": _parse_text,
    }.get(dtype)
    if not parser:
        raise ValueError(f"不支持的文件类型：{path.suffix}（支持 PDF/Word/PPT/Excel/TXT/MD）")
    ir = parser(path)
    ir.meta["file_size"] = path.stat().st_size
    ir.meta["file_name"] = path.name
    return ir


# ---------- PDF ----------
def _parse_pdf(path: Path) -> DocumentIR:
    import fitz  # PyMuPDF

    doc = fitz.open(str(path))
    ir = DocumentIR(source=str(path), type="pdf", meta={"pages": len(doc)})
    for page_idx, page in enumerate(doc):
        page_no = page_idx + 1
        text = page.get_text("text").strip()
        if text:
            for para in _split_paragraphs(text):
                ir.blocks.append(Block(
                    id=new_block_id(), type="text", content=para,
                    page=page_no, tokens=count_tokens(para),
                ))
        # 表格检测
        try:
            tables = page.find_tables()
            for t in tables.tables:
                rows = t.extract()
                table_text = _table_to_text(rows)
                if table_text.strip():
                    ir.blocks.append(Block(
                        id=new_block_id(), type="table", content=table_text,
                        page=page_no, title=f"表格（第{page_no}页）",
                    ))
        except Exception:
            pass
        # 图片登记；无文本层的扫描页走 OCR 降级（§3.4 / P3），失败原因写入 meta 不静默
        for img in page.get_images(full=True):
            ir.assets.append({"page": page_no, "xref": img[0],
                              "type": "image", "ocr_text": ""})
        if not text:
            from .ocr import ocr_image_bytes, ocr_status
            ocr_text, ocr_err = "", ""
            try:
                pix = page.get_pixmap(dpi=150)
                ocr_text, ocr_err = ocr_image_bytes(pix.tobytes("png"))
            except Exception as e:
                ocr_err = f"页面渲染失败：{e}"
            if ocr_text.strip():
                ir.blocks.append(Block(
                    id=new_block_id(), type="text", content=ocr_text,
                    page=page_no, title=f"OCR（第{page_no}页）",
                    tokens=count_tokens(ocr_text),
                ))
                ir.assets.append({"page": page_no, "type": "ocr", "ocr_text": ocr_text[:500]})
            state = ir.meta.setdefault(
                "ocr", {"available": False, "engine": None, "pages": 0, "errors": []})
            state["engine"] = ocr_status().get("engine")
            state["available"] = bool(state["available"]) or bool(ocr_text.strip())
            state["pages"] = int(state["pages"]) + 1
            if ocr_err and len(state["errors"]) < 3:
                state["errors"].append(ocr_err[:200])
    doc.close()
    _build_outline(ir)
    return ir


# ---------- Word ----------
def _parse_docx(path: Path) -> DocumentIR:
    from docx import Document

    doc = Document(str(path))
    ir = DocumentIR(source=str(path), type="docx", meta={"paragraphs": len(doc.paragraphs)})
    for para in doc.paragraphs:
        text = para.text.strip()
        if not text:
            continue
        style = (para.style.name or "").lower()
        is_heading = "heading" in style or "标题" in style
        ir.blocks.append(Block(
            id=new_block_id(),
            type="heading" if is_heading else "text",
            content=text,
            title=text if is_heading else "",
            tokens=count_tokens(text),
        ))
    for t_idx, table in enumerate(doc.tables):
        rows = [[cell.text.strip() for cell in row.cells] for row in table.rows]
        ir.blocks.append(Block(
            id=new_block_id(), type="table", content=_table_to_text(rows),
            title=f"表格 {t_idx + 1}",
        ))
    _build_outline(ir)
    return ir


# ---------- PPT ----------
def _parse_pptx(path: Path) -> DocumentIR:
    from pptx import Presentation

    prs = Presentation(str(path))
    ir = DocumentIR(source=str(path), type="pptx", meta={"slides": len(prs.slides)})
    for s_idx, slide in enumerate(prs.slides):
        slide_no = s_idx + 1
        title = ""
        for shape in slide.shapes:
            if shape.has_text_frame:
                txt = shape.text_frame.text.strip()
                if not txt:
                    continue
                # 首个文本常为标题
                if not title and len(txt) < 80:
                    title = txt
                ir.blocks.append(Block(
                    id=new_block_id(), type="text", content=txt,
                    page=slide_no, title=title if txt == title else "",
                ))
            if getattr(shape, "has_table", False):
                rows = [[cell.text.strip() for cell in row.cells] for row in shape.table.rows]
                ir.blocks.append(Block(
                    id=new_block_id(), type="table", content=_table_to_text(rows),
                    page=slide_no, title=f"幻灯片 {slide_no} 表格",
                ))
    _build_outline(ir)
    return ir


# ---------- Excel ----------
def _parse_xlsx(path: Path) -> DocumentIR:
    import openpyxl

    wb = openpyxl.load_workbook(str(path), data_only=True, read_only=True)
    ir = DocumentIR(source=str(path), type="xlsx", meta={"sheets": wb.sheetnames})
    for sheet in wb.worksheets:
        rows = []
        for row in sheet.iter_rows(values_only=True):
            vals = ["" if v is None else str(v) for v in row]
            if any(v.strip() for v in vals):
                rows.append(vals)
            if len(rows) >= 500:  # 防止超大表爆内存
                rows.append(["... [超过 500 行，已截断]"])
                break
        ir.blocks.append(Block(
            id=new_block_id(), type="table", content=_table_to_text(rows),
            title=f"工作表：{sheet.title}",
        ))
    wb.close()
    _build_outline(ir)
    return ir


# ---------- 纯文本 ----------
def _parse_text(path: Path) -> DocumentIR:
    text = path.read_text(encoding="utf-8", errors="ignore")
    ir = DocumentIR(source=str(path), type="text")
    for para in _split_paragraphs(text):
        ir.blocks.append(Block(id=new_block_id(), type="text", content=para))
    _build_outline(ir)
    return ir


# ---------- 工具 ----------
def _split_paragraphs(text: str) -> list[str]:
    return [p.strip() for p in text.split("\n\n") if p.strip()]


def _table_to_text(rows: list[list[str]]) -> str:
    lines = []
    for row in rows:
        lines.append(" | ".join(str(c) for c in row))
    return "\n".join(lines)


def _build_outline(ir: DocumentIR) -> None:
    """从标题块 + 文件名构建大纲。"""
    nodes: list[OutlineNode] = []
    for b in ir.blocks:
        if b.type == "heading" or b.title:
            nodes.append(OutlineNode(title=b.title or b.content[:40], block_ids=[b.id]))
    if not nodes:
        nodes.append(OutlineNode(
            title=ir.meta.get("file_name", Path(ir.source).name),
            block_ids=[b.id for b in ir.blocks[:10]],
        ))
    ir.outline = nodes

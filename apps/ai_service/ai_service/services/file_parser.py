from __future__ import annotations

import csv
import io
from pathlib import Path
from typing import Literal

from openpyxl import load_workbook
from pydantic import BaseModel, Field

InputKind = Literal["text", "txt", "md", "csv", "xlsx"]

SUPPORTED_CONVERSION_EXTS: frozenset[str] = frozenset({".txt", ".csv", ".xlsx"})
SUPPORTED_KNOWLEDGE_EXTS: frozenset[str] = frozenset({".txt", ".md", ".csv", ".xlsx"})


class ParsedSourceInput(BaseModel):
    kind: InputKind
    filename: str = ""
    raw_text: str
    table_rows: list[dict[str, str]] = Field(default_factory=list)
    source_summary: str


def _decode_bytes(content: bytes) -> str:
    for encoding in ("utf-8-sig", "utf-8", "gb18030", "gbk"):
        try:
            return content.decode(encoding)
        except UnicodeDecodeError:
            continue
    return content.decode("utf-8", errors="replace")


def _rows_to_table_text(rows: list[list[str]]) -> tuple[list[dict[str, str]], str]:
    non_empty = [r for r in rows if any(cell.strip() for cell in r)]
    if not non_empty:
        return [], ""

    headers = [h.strip() or f"col_{idx + 1}" for idx, h in enumerate(non_empty[0])]
    dict_rows: list[dict[str, str]] = []
    lines: list[str] = ["\t".join(headers)]
    for raw_row in non_empty[1:]:
        padded = list(raw_row) + [""] * max(0, len(headers) - len(raw_row))
        row_map = {headers[i]: padded[i].strip() for i in range(len(headers))}
        if any(row_map.values()):
            dict_rows.append(row_map)
            lines.append("\t".join(row_map[h] for h in headers))
    return dict_rows, "\n".join(lines)


def _parse_csv_bytes(content: bytes) -> tuple[list[dict[str, str]], str]:
    text = _decode_bytes(content)
    reader = csv.reader(io.StringIO(text))
    rows = [[str(cell or "").strip() for cell in row] for row in reader]
    return _rows_to_table_text(rows)


def _parse_xlsx_bytes(content: bytes) -> tuple[list[dict[str, str]], str]:
    wb = load_workbook(io.BytesIO(content), read_only=True, data_only=True)
    try:
        sheet = wb.active
        if sheet is None:
            return [], ""
        rows: list[list[str]] = []
        for raw_row in sheet.iter_rows(values_only=True):
            rows.append(["" if cell is None else str(cell).strip() for cell in raw_row])
        return _rows_to_table_text(rows)
    finally:
        wb.close()


def parse_unstructured_input(
    *,
    raw_text: str | None = None,
    filename: str | None = None,
    file_bytes: bytes | None = None,
    allow_markdown: bool = False,
) -> ParsedSourceInput:
    """Parse pasted text or uploaded .txt/.csv/.xlsx(.md) into uniform text + optional rows."""
    cleaned_text = (raw_text or "").strip()
    if file_bytes is not None and filename:
        ext = Path(filename).suffix.lower()
        allowed = SUPPORTED_KNOWLEDGE_EXTS if allow_markdown else SUPPORTED_CONVERSION_EXTS
        if ext not in allowed:
            allowed_str = "/".join(sorted(allowed))
            raise ValueError(f"不支持的文件格式「{ext or '未知'}」，仅支持 {allowed_str}")

        if ext in (".txt", ".md"):
            parsed_text = _decode_bytes(file_bytes).strip()
            combined = f"{cleaned_text}\n{parsed_text}".strip() if cleaned_text else parsed_text
            if not combined:
                raise ValueError("上传文本文件内容为空")
            kind: InputKind = "md" if ext == ".md" else "txt"
            return ParsedSourceInput(
                kind=kind,
                filename=filename,
                raw_text=combined,
                table_rows=[],
                source_summary=f"文件 {filename}（{len(combined)} 字符）",
            )

        if ext == ".csv":
            table_rows, table_text = _parse_csv_bytes(file_bytes)
            combined = f"{cleaned_text}\n{table_text}".strip() if cleaned_text else table_text
            if not combined:
                raise ValueError("上传 CSV 文件不包含有效数据行")
            return ParsedSourceInput(
                kind="csv",
                filename=filename,
                raw_text=combined,
                table_rows=table_rows,
                source_summary=f"CSV 文件 {filename}（{len(table_rows)} 行数据）",
            )

        if ext == ".xlsx":
            try:
                table_rows, table_text = _parse_xlsx_bytes(file_bytes)
            except Exception as exc:
                raise ValueError(f"无法解析 Excel 文件 {filename}：{exc}") from exc
            combined = f"{cleaned_text}\n{table_text}".strip() if cleaned_text else table_text
            if not combined:
                raise ValueError("上传 Excel 文件不包含有效数据行")
            return ParsedSourceInput(
                kind="xlsx",
                filename=filename,
                raw_text=combined,
                table_rows=table_rows,
                source_summary=f"Excel 文件 {filename}（{len(table_rows)} 行数据）",
            )

    if not cleaned_text:
        raise ValueError("请粘贴文本内容或上传支持的文件")

    return ParsedSourceInput(
        kind="text",
        filename="",
        raw_text=cleaned_text,
        table_rows=[],
        source_summary=f"粘贴文本（{len(cleaned_text)} 字符）",
    )

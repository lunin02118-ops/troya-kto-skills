# -*- coding: utf-8 -*-
"""
ckm_check.py — Нормоконтроль чертежей деталей ЦКМ (PDF) + интеграция с 300-DPI RapidOCR (troya-eskd-audit).

Проверяет специфические правила стандарта ЦКМ КТО «TROYA»:
  1. Отсутствие металлообрабатывающего ГОСТ 30893 на плитных деталях (ERROR).
  2. Отсутствие устаревшего ГОСТ 32289-2013 (ERROR — должен быть ГОСТ 32289-2025).
  3. Наличие ГОСТ 6449.5-82 в технических требованиях (ERROR).
  4. Наличие таблицы/указания кромления (ГОСТ 2.310 / К2 / К1 / К0,4) и направления текстуры (WARN/ERROR).
  5. Отсутствие порчи шрифта GOST type A (Ш5/Ш8/Ш15 вместо Ø5/Ø8/Ø15) (ERROR).
  6. Опционально запускает troya-eskd-audit/scripts/eskd_audit.py --dpi 300 --ocr.
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

import pymupdf

sys.stdout.reconfigure(encoding="utf-8", line_buffering=True)


def _find_eskd_audit() -> Path:
    candidates = [
        Path(__file__).resolve().parent.parent.parent / "troya-eskd-audit" / "scripts" / "eskd_audit.py",
        Path.home() / ".gemini" / "config" / "skills" / "troya-eskd-audit" / "scripts" / "eskd_audit.py",
        Path.home() / ".claude" / "skills" / "troya-eskd-audit" / "scripts" / "eskd_audit.py",
        Path.home() / ".codex" / "skills" / "troya-eskd-audit" / "scripts" / "eskd_audit.py",
    ]
    for p in candidates:
        if p.is_file():
            return p
    return candidates[0]


ESKD_AUDIT = _find_eskd_audit()


def decode_sw_gost_text(raw: str) -> str:
    """SOLIDWORKS exports GOST type A Cyrillic glyphs as Latin-1 bytes of cp1251; decode them cleanly."""
    out_lines = []
    for line in raw.splitlines():
        out_lines.append(line)
        try:
            rec = line.encode("latin1").decode("cp1251")
            if rec != line:
                out_lines.append(rec)
        except Exception:
            pass
    return "\n".join(out_lines)


def check_pdf_ckm(pdf_path: Path) -> dict:
    doc = pymupdf.open(str(pdf_path))
    raw_text = "\n".join(page.get_text("text") for page in doc)
    doc.close()
    full_text = decode_sw_gost_text(raw_text)

    errors: list[str] = []
    warns: list[str] = []

    if re.search(r"30893", full_text):
        errors.append("CKM_WRONG_TOLERANCE_GOST: найден металлообрабатывающий ГОСТ 30893 вместо ГОСТ 6449.5-82")
    if re.search(r"32289\s*[-–—]\s*2013", full_text):
        errors.append("CKM_OBSOLETE_LDSP_GOST: найден устаревший ГОСТ 32289-2013 вместо ГОСТ 32289-2025")
    if not re.search(r"6449\.5", full_text):
        errors.append("CKM_MISSING_GOST_6449: в ТТ отсутствует ссылка на ГОСТ 6449.5-82")
    if not re.search(r"(Кромк|К2|К1|К0,4|2\.310)", full_text, re.IGNORECASE):
        errors.append("CKM_MISSING_EDGE_BANDING: не найдено указание или таблица кромления (ГОСТ 2.310)")
    if not re.search(r"(Текстур|Без направления)", full_text, re.IGNORECASE):
        warns.append("CKM_MISSING_TEXTURE: не найдено указание направления текстуры (или 'Без направления')")
    # Catch GOST type A corrupted diameter glyphs like "Ш5", "Ш8", "Ш15" in callouts (excluding side codes Ш1/Ш2!)
    bad_diam = re.findall(r"(?<![А-Яа-яA-Za-z0-9])Ш(?:[3-9]|1[0-9]|2[0-9]|3[0-5])\b", full_text)
    if bad_diam:
        errors.append(f"CKM_GOST_FONT_DIAM_CORRUPT: обнаружены битые знаки диаметра {bad_diam} (используйте <MOD-DIAM>)")

    status = "FAIL" if errors else "PASS"
    return {
        "file": pdf_path.name,
        "status": status,
        "errors": errors,
        "warns": warns,
    }


def main():
    ap = argparse.ArgumentParser(description="TROYA CKM Drawing Norm-Control + 300-DPI OCR Audit")
    ap.add_argument("target", type=Path, help="PDF file or directory of PDFs")
    ap.add_argument("--out", type=Path, default=None, help="Output directory for audit reports")
    ap.add_argument("--skip-ocr", action="store_true", help="Run only CKM checks without 300-DPI OCR")
    args = ap.parse_args()

    pdfs = [args.target] if args.target.is_file() else sorted(args.target.glob("*.pdf"))
    if not pdfs:
        print(f"No PDFs found in {args.target}", file=sys.stderr)
        sys.exit(1)

    results = [check_pdf_ckm(p) for p in pdfs]
    total_err = sum(len(r["errors"]) for r in results)
    total_warn = sum(len(r["warns"]) for r in results)

    print(f"=== CKM Norm-Control ({len(results)} PDF) | ERROR={total_err} | WARN={total_warn} ===")
    for r in results:
        print(f"  [{r['status']}] {r['file']} (E={len(r['errors'])}, W={len(r['warns'])})")
        for e in r["errors"]:
            print(f"       ERROR: {e}")
        for w in r["warns"]:
            print(f"       WARN:  {w}")

    if args.out:
        args.out.mkdir(parents=True, exist_ok=True)
        (args.out / "ckm_check_summary.json").write_text(
            json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8"
        )

    ocr_rc = 0
    if not args.skip_ocr and ESKD_AUDIT.exists():
        out_dir = args.out or (args.target.parent / "_ckm_audit" if args.target.is_file() else args.target / "_ckm_audit")
        cmd = [sys.executable, str(ESKD_AUDIT), "--dpi", "300", "--ocr", "--out", str(out_dir)]
        if args.target.is_file():
            cmd.extend(["--pdf", str(args.target)])
        else:
            cmd.extend(["--pdf-dir", str(args.target)])
        print("\n=== Running troya-eskd-audit (300-DPI RapidOCR) ===")
        proc = subprocess.run(cmd)
        ocr_rc = proc.returncode

    sys.exit(1 if (total_err > 0 or ocr_rc != 0) else 0)


if __name__ == "__main__":
    main()

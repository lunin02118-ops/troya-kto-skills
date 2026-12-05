# -*- coding: utf-8 -*-
"""
ckm_drw.py — Единый боевой генератор и инспектор рабочих чертежей деталей ЦКМ «TROYA» (SOLIDWORKS 2025).
Часть навыка troya-ckm-drawings (ГОСТ Р 2.109-2023, ГОСТ 2.310-2022, ГОСТ 2.318-81, ГОСТ 2.303-68, ГОСТ 6449.5-82).

Режимы запуска:
  python ckm_drw.py --inspect <part.SLDPRT>
  python ckm_drw.py --spec <job.json>
  python ckm_drw.py --demo --out <output_dir>
  python ckm_drw.py --update-templates
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from collections import Counter
from pathlib import Path
from typing import Any

import pymupdf
import pythoncom
import win32com.client

sys.stdout.reconfigure(encoding="utf-8", line_buffering=True)
sys.path.insert(0, r"<WORK>\99_Служебное\Утилиты")
from sw_session import SolidWorksSession  # noqa: E402

SKILL_ROOT = Path(__file__).resolve().parent.parent
TPL_DIR = SKILL_ROOT / "assets" / "templates"
TPL_PRT = TPL_DIR / "Деталь_ЦКМ.PRTDOT"
TPL_DRW = TPL_DIR / "Чертеж_ЦКМ.DRWDOT"
TPL_HOLES = TPL_DIR / "TROYA_CKM_Holes.sldholtbt"
A3_FMT = r"<вид>\02_Библиотека проектирования\_инструменты_конструктора\02_Шаблоны_и_Форматки\Основные надписи\A3-A-1.slddrt"


def _v(x):
    return x() if (callable(x) and not hasattr(x, "_oleobj_")) else x


def _ref():
    return win32com.client.VARIANT(pythoncom.VT_BYREF | pythoncom.VT_I4, 0)


def _null_disp():
    return win32com.client.VARIANT(pythoncom.VT_DISPATCH, None)


def gost_safe(s: str, sw_tags: bool = False) -> str:
    """Protect text from GOST type A font glyph corruption (×->4, ²->і, Ø->Ш, ±->missing)."""
    res = s.replace("×", "х").replace("²", "2").replace("—", "-").replace("–", "-")
    if sw_tags:
        res = res.replace("Ø", "<MOD-DIAM>").replace("±", "<MOD-PM>").replace("+-", "<MOD-PM>")
    return res


def set_prop(doc, name: str, val: Any, cfg: str = ""):
    cpm = doc.Extension.CustomPropertyManager(cfg)
    cpm.Add3(name, 30, gost_safe(str(val)), 2)


def set_part_all_props(prt, props: dict[str, Any]):
    """Write properties to BOTH global '' and active configuration so SWPlus/ESKD title block fills 100%."""
    active_cfg = ""
    try:
        active_cfg = str(_v(_v(prt.ConfigurationManager.ActiveConfiguration).Name))
    except Exception:
        active_cfg = "По умолчанию"
    for k, v in props.items():
        set_prop(prt, k, v, "")
        if active_cfg:
            set_prop(prt, k, v, active_cfg)


def edge_thickness_mm(edge_str: str) -> float:
    s = (edge_str or "").upper().replace(",", ".")
    if not s or s.strip() in ("-", "—", "НЕТ"):
        return 0.0
    if "К2" in s or "2.0" in s or "2Х" in s or "2X" in s:
        return 2.0
    if "К1" in s or "1.0" in s or "1Х" in s or "1X" in s:
        return 1.0
    if "К0.4" in s or "0.4" in s:
        return 0.4
    return 0.0


def calc_cutting_props(L_mm: float, W_mm: float, S_mm: float, d1: str, d2: str, w1: str, w2: str) -> dict[str, str]:
    k_d1, k_d2 = edge_thickness_mm(d1), edge_thickness_mm(d2)
    k_w1, k_w2 = edge_thickness_mm(w1), edge_thickness_mm(w2)
    l_pil = round(L_mm - k_w1 - k_w2, 1)
    w_pil = round(W_mm - k_d1 - k_d2, 1)
    area = round((L_mm * W_mm) / 1_000_000.0, 3)

    def _perim(target: float) -> float:
        p = 0.0
        if abs(k_d1 - target) < 0.05:
            p += L_mm
        if abs(k_d2 - target) < 0.05:
            p += L_mm
        if abs(k_w1 - target) < 0.05:
            p += W_mm
        if abs(k_w2 - target) < 0.05:
            p += W_mm
        return round(p / 1000.0, 2)

    def _fmt(v: float, dec: int = 1) -> str:
        if dec == 0 or (dec == 1 and abs(v - round(v)) < 1e-6):
            return str(int(round(v)))
        return f"{v:.{dec}f}".replace(".", ",")

    return {
        "Габарит_чистовой": f"{_fmt(L_mm, 1)}х{_fmt(W_mm, 1)}х{_fmt(S_mm, 1)}",
        "Габарит_пильный": f"{_fmt(l_pil, 1)}х{_fmt(w_pil, 1)}",
        "Площадь_м2": f"{area:.3f}".replace(".", ","),
        "Периметр_К2_м": f"{_perim(2.0):.2f}".replace(".", ","),
        "Периметр_К04_м": f"{_perim(0.4):.2f}".replace(".", ","),
    }


def ensure_ckm_layers(drw):
    """Ensure all 4 CKM layers exist and are printable: Кромка, Кромка_04, База_ЧПУ, Осевая."""
    lm = _v(drw.GetLayerManager)
    if not lm:
        return
    specs = [
        ("Кромка", "Кромка ПВХ 2/1 мм ГОСТ 2.310", 16711680, 0, 1),     # blue solid 0.25
        ("Кромка_04", "Кромка ПВХ 0,4 мм ГОСТ 2.310", 32768, 1, 0),    # green dashed thin
        ("База_ЧПУ", "Текстура и база ЧПУ", 255, 0, 0),                 # red thin
        ("Осевая", "Осевые линии ГОСТ 2.303", 0, 2, 0),                 # black dash-dot thin
    ]
    for name, desc, color, style, width in specs:
        try:
            lm.AddLayer(name, desc, color, style, width)
        except Exception:
            pass
        try:
            lyr = lm.GetLayer(name)
            if lyr:
                lyr.Color = color
                lyr.Style = style
                lyr.Width = width
                lyr.Printable = True
                lyr.Visible = True
        except Exception:
            pass


def make_free_note(drw, text: str, x_m: float, y_m: float, height_m: float = 0.0025, bold: bool = False, layer: str = ""):
    drw.ClearSelection2(True)
    n = drw.InsertNote(gost_safe(text, sw_tags=True))
    if n:
        ann = _v(n.GetAnnotation)
        if ann:
            try:
                ann.SetLeader3(0, 0, True, False, False, False)
            except Exception:
                pass
            tf = _v(ann.GetTextFormat(0))
            if tf:
                tf.CharHeight = height_m
                tf.Bold = bold
                ann.SetTextFormat(0, False, tf)
            if layer:
                ann.Layer = layer
            ann.SetPosition2(x_m, y_m, 0.0)
    return n


def add_centermarks_for_view(drw, view, L_m: float, W_m: float, S_m: float, scale_s: float, is_side: bool = False) -> int:
    """Draw crisp ГОСТ 2.303 thin dash-dot centermarks (+) on layer 'Осевая' for every circular hole."""
    comps = list(_v(view.GetVisibleComponents) or [])
    if not comps:
        comps = [_null_disp()]
    seen_pts: list[tuple[float, float, float, float]] = []
    for comp in comps:
        edges = _v(view.GetVisibleEntities2(comp, 1)) or []
        for ent in edges:
            try:
                crv = _v(ent.GetCurve)
                if not crv or not _v(crv.IsCircle):
                    continue
                cp = list(_v(crv.CircleParams))
                cx, cy, cz, r = cp[0], cp[1], cp[2], cp[6]
                # Skip large outer corner fillets (e.g. R30)
                if r > 0.022:
                    continue
                merged = False
                for idx, (px, py, pz, pr) in enumerate(seen_pts):
                    if abs(cx - px) < 1e-4 and abs(cy - py) < 1e-4 and abs(cz - pz) < 1e-4:
                        if r > pr:
                            seen_pts[idx] = (cx, cy, cz, r)
                        merged = True
                        break
                if not merged:
                    seen_pts.append((cx, cy, cz, r))
            except Exception:
                pass

    drw.ActivateView(view.GetName2)
    sm = drw.SketchManager
    prev_db = sm.AddToDB
    sm.AddToDB = True
    drw.SetCurrentLayer("Осевая")
    hx, hy, hz = L_m / 2.0, W_m / 2.0, S_m / 2.0
    for (cx, cy, cz, r) in seen_pts:
        arm = r + 0.0018 / scale_s
        if is_side:
            u = -(cz + hz)
            v = cy - hy
            sm.CreateLine(u - arm, v, 0.0, u + arm, v, 0.0)
        else:
            u = cx - hx
            v = cy - hy
            sm.CreateLine(u - arm, v, 0.0, u + arm, v, 0.0)
            sm.CreateLine(u, v - arm, 0.0, u, v + arm, 0.0)
    drw.SetCurrentLayer("")
    sm.AddToDB = prev_db
    return len(seen_pts)


def draw_edge_mark_in_view(drw, m_x1, m_y1, m_x2, m_y2, edge_val: str, offset_dir, scale_s: float):
    ev = (edge_val or "").strip()
    if not ev or ev in ("-", "—"):
        return None
    is_k2 = ("К2" in ev) or ("2х" in ev) or ("2×" in ev) or ("2,0" in ev)
    is_k04 = ("К0,4" in ev) or ("0,4" in ev)
    layer = "Кромка_04" if is_k04 else "Кромка"
    tag = "К2" if is_k2 else ("К0,4" if is_k04 else "К1")
    dx, dy = offset_dir
    d1 = 0.0020 / scale_s
    d2 = 0.0033 / scale_s
    sm = drw.SketchManager
    drw.SetCurrentLayer(layer)
    sm.CreateLine(m_x1 + dx * d1, m_y1 + dy * d1, 0, m_x2 + dx * d1, m_y2 + dy * d1, 0)
    if is_k2:
        sm.CreateLine(m_x1 + dx * d2, m_y1 + dy * d2, 0, m_x2 + dx * d2, m_y2 + dy * d2, 0)
    drw.SetCurrentLayer("")
    return (tag, layer)


def draw_texture_in_view(drw, m_cx: float, m_cy: float, tex_str: str, scale_s: float):
    tl = (tex_str or "").lower()
    if "без направления" in tl:
        return
    sm = drw.SketchManager
    drw.SetCurrentLayer("База_ЧПУ")
    half = 0.014 / scale_s
    ah_l = 0.0035 / scale_s
    ah_w = 0.0018 / scale_s
    if "вдоль w" in tl:
        sm.CreateLine(m_cx, m_cy - half, 0, m_cx, m_cy + half, 0)
        sm.CreateLine(m_cx, m_cy + half, 0, m_cx - ah_w, m_cy + half - ah_l, 0)
        sm.CreateLine(m_cx, m_cy + half, 0, m_cx + ah_w, m_cy + half - ah_l, 0)
        sm.CreateLine(m_cx, m_cy - half, 0, m_cx - ah_w, m_cy - half + ah_l, 0)
        sm.CreateLine(m_cx, m_cy - half, 0, m_cx + ah_w, m_cy - half + ah_l, 0)
    else:
        sm.CreateLine(m_cx - half, m_cy, 0, m_cx + half, m_cy, 0)
        sm.CreateLine(m_cx + half, m_cy, 0, m_cx + half - ah_l, m_cy + ah_w, 0)
        sm.CreateLine(m_cx + half, m_cy, 0, m_cx + half - ah_l, m_cy - ah_w, 0)
        sm.CreateLine(m_cx - half, m_cy, 0, m_cx - half + ah_l, m_cy + ah_w, 0)
        sm.CreateLine(m_cx - half, m_cy, 0, m_cx - half + ah_l, m_cy - ah_w, 0)
    drw.SetCurrentLayer("")


def insert_ckm_edge_table(drw, x_m: float, y_m: float):
    drw.ClearSelection2(True)
    tbl = drw.InsertTableAnnotation2(False, x_m, y_m, 1, "", 7, 3)
    if not tbl:
        return None
    tbl.SetColumnWidth(0, 0.034, 0)
    tbl.SetColumnWidth(1, 0.052, 0)
    tbl.SetColumnWidth(2, 0.068, 0)
    for c, h in enumerate(["Сторона", "Кромка (ГОСТ 2.310)", "Параметры раскроя ЦКМ"]):
        tbl.Text2(0, c, True, h)
    rows = [
        ("Д1 (перед)",   '$PRPSHEET:"Кромка_Д1"', 'Чистовой: $PRPSHEET:"Габарит_чистовой" мм'),
        ("Д2 (зад)",     '$PRPSHEET:"Кромка_Д2"', 'Пильный (спр.): $PRPSHEET:"Габарит_пильный" мм'),
        ("Ш1 (лево)",    '$PRPSHEET:"Кромка_Ш1"', 'Площадь: $PRPSHEET:"Площадь_м2" кв.м'),
        ("Ш2 (право)",   '$PRPSHEET:"Кромка_Ш2"', 'Периметр К2: $PRPSHEET:"Периметр_К2_м" м'),
        ("Текстура",     '$PRPSHEET:"Текстура"',  'Периметр К0,4: $PRPSHEET:"Периметр_К04_м" м'),
        ("Пласть (вид)", '$PRPSHEET:"Лицевая_пласть"', 'Участок: $PRPSHEET:"Участок"'),
    ]
    for r_i, vals in enumerate(rows, start=1):
        for c_i, val in enumerate(vals):
            tbl.Text2(r_i, c_i, True, val)
    tf = _v(tbl.GetTextFormat)
    if tf:
        tf.CharHeight = 0.0023
        tbl.SetTextFormat(False, tf)
    for r_i in range(7):
        tbl.SetRowHeight(r_i, 0.0058, 0)
    return tbl


def insert_hole_table_for_view(
    drw, sh, view, bbox, start_letter: str, x_tbl: float, y_tbl: float,
    is_edge: bool = False, desc_map: list[tuple[str, str]] | None = None
):
    drw.ActivateSheet(sh.GetName)
    x1, y1, x2, y2 = bbox
    drw.ClearSelection2(True)
    ok_v = drw.Extension.SelectByID2("", "VERTEX", x1, y1, 0.0, False, 1, _null_disp(), 0)
    fx = (x1 + x2) / 2.0 if is_edge else (x1 + 0.24 * (x2 - x1))
    fy = (y1 + y2) / 2.0 if is_edge else (y1 + 0.36 * (y2 - y1))
    ok_f = drw.Extension.SelectByID2("", "FACE", fx, fy, 0.0, True, 2, _null_disp(), 0)
    ht = None
    if ok_v and ok_f:
        ht = view.InsertHoleTable2(False, x_tbl, y_tbl, 1, start_letter, str(TPL_HOLES))
    if not ht and not is_edge:
        # Rounded corner fallback: pick pre-created bottom-left SKETCHPOINT(0;0)
        drw.ClearSelection2(True)
        ok_p = drw.Extension.SelectByID2("", "SKETCHPOINT", x1, y1, 0.0, False, 1, _null_disp(), 0)
        ok_f2 = drw.Extension.SelectByID2("", "FACE", fx, fy, 0.0, True, 2, _null_disp(), 0)
        if ok_p and ok_f2:
            ht = view.InsertHoleTable2(False, x_tbl, y_tbl, 1, start_letter, str(TPL_HOLES))
    if not ht:
        print(f"    WARN: HoleTable({start_letter}) returned None")
        drw.ClearSelection2(True)
        return None

    has_5th = False
    if desc_map:
        try:
            # swTableItemInsertPosition_After = 3 -> appends strictly after col 3!
            has_5th = bool(ht.InsertColumn2(3, 3, "Назначение", 0))
        except Exception:
            pass
    tf = _v(ht.GetTextFormat)
    if tf:
        tf.CharHeight = 0.0020
        ht.SetTextFormat(False, tf)
    nrows = _v(ht.RowCount)
    ncols = _v(ht.ColumnCount)
    if is_edge:
        ht.Text2(0, 0, True, "Торец Ш2")
        ht.Text2(0, 1, True, "X (пласть)")
        ht.Text2(0, 2, True, "Y (от Д1)")
        ht.Text2(0, 3, True, "Размер")
    else:
        ht.Text2(0, 0, True, "Пласть")
        ht.Text2(0, 1, True, "X, мм")
        ht.Text2(0, 2, True, "Y, мм")
        ht.Text2(0, 3, True, "Размер")
    if has_5th and ncols >= 5:
        ht.Text2(0, 4, True, "Назначение / фурнитура")
        try:
            ht.SetColumnWidth(0, 0.017, 0)
            ht.SetColumnWidth(1, 0.020, 0)
            ht.SetColumnWidth(2, 0.018, 0)
            ht.SetColumnWidth(3, 0.036, 0)
            ht.SetColumnWidth(4, 0.075, 0)
        except Exception:
            pass
    else:
        try:
            ht.SetColumnWidth(0, 0.020, 0)
            ht.SetColumnWidth(1, 0.024, 0)
            ht.SetColumnWidth(2, 0.022, 0)
            ht.SetColumnWidth(3, 0.098, 0)
        except Exception:
            pass
    row_h = 0.0038 if nrows > 7 else 0.0044
    for ri in range(nrows):
        ht.SetRowHeight(ri, row_h, 0)
        if ri > 0 and desc_map and has_5th and ncols >= 5:
            cur = str(ht.DisplayedText(ri, 3))
            tag = str(ht.DisplayedText(ri, 0))
            for key, desc in desc_map:
                if key in cur or key == tag[:1]:
                    ht.Text2(ri, 4, True, gost_safe(desc, sw_tags=True))
                    break
    drw.ClearSelection2(True)
    return ht


def view_bbox_sheet(v, L_m: float, W_m: float, S_m: float, is_side: bool = False):
    vx, vy = list(_v(v.Position))
    sc = _v(v.ScaleDecimal)
    s = float(sc[0]) if isinstance(sc, (tuple, list)) else float(sc)
    w = (S_m if is_side else L_m) * s
    h = W_m * s
    return (vx - w / 2.0, vy - h / 2.0, vx + w / 2.0, vy + h / 2.0), s


def inspect_part(part_path: Path) -> dict[str, Any]:
    """Read-only geometric inspection of a CKM .SLDPRT part."""
    with SolidWorksSession(wait_timeout=180, visible=False, label="ckm_inspect") as sw:
        doc = sw.OpenDoc6(str(part_path), 1, 1, "", _ref(), _ref())
        if not doc:
            raise RuntimeError(f"Failed to open {part_path}")
        box = [round(v * 1000.0, 2) for v in _v(doc.GetPartBox(True))]
        dims = sorted([round(box[3] - box[0], 2), round(box[4] - box[1], 2), round(box[5] - box[2], 2)], reverse=True)
        L_mm, W_mm, S_mm = dims[0], dims[1], dims[2]
        cyls = []
        r2_fillets = 0
        for b in (_v(doc.GetBodies2(0, True)) or []):
            for f in (_v(b.GetFaces) or []):
                s = _v(f.GetSurface)
                if s and _v(s.IsCylinder):
                    cp = list(_v(s.CylinderParams))
                    d = round(cp[6] * 2000.0, 2)
                    ax = [round(cp[3], 2), round(cp[4], 2), round(cp[5], 2)]
                    fb = [round(v * 1000.0, 2) for v in _v(f.GetBox)]
                    depth = round(max(fb[3] - fb[0], fb[4] - fb[1], fb[5] - fb[2]), 2)
                    if abs(d - 4.0) < 0.1 and depth > 40.0:
                        r2_fillets += 1
                    else:
                        cyls.append({"d_mm": d, "axis": ax, "depth_mm": depth})
        sw.CloseDoc(doc.GetTitle)

    summary = Counter((c["d_mm"], tuple(c["axis"]), c["depth_mm"]) for c in cyls)
    warnings = []
    if r2_fillets > 0:
        warnings.append(f"Обнаружено {r2_fillets} продольных скруглений R2: при авторазмеривании убедитесь, что берутся внешние силуэты (рекомендация ЦКМ — не моделировать R2 на 3D-плитах).")
    for c in cyls:
        if c["d_mm"] >= 12.0 and c["depth_mm"] < S_mm and (S_mm - c["depth_mm"]) < 3.0:
            warnings.append(f"ОПАСНО: глухое отверстие Ø{c['d_mm']} глубиной {c['depth_mm']} мм в плите {S_mm} мм оставляет стенку {S_mm - c['depth_mm']:.1f} мм (< 3,0 мм)!")
    verdict = "БЧ (чертёж не требуется)" if len(cyls) == 0 else "Требуется рабочий чертёж ЦКМ (.SLDDRW + .PDF)"
    return {
        "file": str(part_path),
        "box_mm": box,
        "dims_LWS_mm": [L_mm, W_mm, S_mm],
        "cyl_count": len(cyls),
        "holes_grouped": [
            {"d_mm": k[0], "axis": list(k[1]), "depth_mm": k[2], "qty": v}
            for k, v in summary.items()
        ],
        "warnings": warnings,
        "verdict": verdict,
    }


def build_drawing_from_spec(sw, part_path: Path, spec: dict[str, Any], out_dir: Path, png_dir: Path | None = None):
    """Build a full native ESKD/CKM A3 drawing for any CKM .SLDPRT according to spec dict."""
    prt = sw.OpenDoc6(str(part_path), 1, 1, "", _ref(), _ref())
    if not prt:
        raise RuntimeError(f"Cannot open part: {part_path}")
    prt_title = prt.GetTitle
    box = [float(v) for v in _v(prt.GetPartBox(True))]
    L_m = spec.get("L_m", box[3] - box[0])
    W_m = spec.get("W_m", box[4] - box[1])
    S_m = spec.get("S_m", box[5] - box[2])

    props = dict(spec.get("props", {}))
    # Auto-calculate cutting parameters if edges provided and cutting props omitted
    if "Габарит_чистовой" not in props:
        props.update(calc_cutting_props(
            L_m * 1000.0, W_m * 1000.0, S_m * 1000.0,
            props.get("Кромка_Д1", ""), props.get("Кромка_Д2", ""),
            props.get("Кромка_Ш1", ""), props.get("Кромка_Ш2", ""),
        ))
    set_part_all_props(prt, props)
    prt.Save3(1, _ref(), _ref())

    drw = sw.NewDocument(str(TPL_DRW), 0, 0, 0)
    drw_title = drw.GetTitle
    sw.ActivateDoc3(drw_title, False, 2, _ref())
    sh = _v(drw.GetCurrentSheet)
    scale_den = int(spec.get("scale_den", 5 if L_m <= 0.75 else 10))
    drw.SetupSheet5(sh.GetName, 12, 12, 1, scale_den, False, A3_FMT, 0.420, 0.297, "По умолчанию", True)
    ensure_ckm_layers(drw)

    main_x = float(spec.get("main_x", 0.115))
    main_y = float(spec.get("main_y", 0.205))
    side_x = float(spec.get("side_x", 0.210))
    main_view_name = spec.get("main_view", "*Спереди")

    v_main = drw.CreateDrawViewFromModelView3(str(part_path), main_view_name, main_x, main_y, 0.0)
    v_main.UseSheetScale = 1
    v_main.SetDisplayMode3(False, 2, False, True)
    v_side = drw.CreateDrawViewFromModelView3(str(part_path), "*Справа", side_x, main_y, 0.0)
    if v_side:
        v_side.UseSheetScale = 1
        v_side.SetDisplayMode3(False, 2, False, True)
    drw.ForceRebuild3(True)
    drw.ViewZoomtofit2()

    mbox, s_main = view_bbox_sheet(v_main, L_m, W_m, S_m, is_side=False)
    sbox, _ = view_bbox_sheet(v_side, L_m, W_m, S_m, is_side=True) if v_side else (None, None)
    x1, y1, x2, y2 = mbox
    hx, hy = L_m / 2.0, W_m / 2.0

    # Overall native dimensions L, W, S
    drw.ActivateSheet(sh.GetName)
    drw.ClearSelection2(True)
    if (drw.Extension.SelectByID2("", "EDGE", x1, (y1 + y2) / 2, 0, False, 0, _null_disp(), 0) and
            drw.Extension.SelectByID2("", "EDGE", x2, (y1 + y2) / 2, 0, True, 0, _null_disp(), 0)):
        drw.AddDimension2((x1 + x2) / 2, y2 + 0.018, 0.0)
        drw.SetPickMode()
    drw.ClearSelection2(True)
    if (drw.Extension.SelectByID2("", "EDGE", (x1 + x2) / 2, y1, 0, False, 0, _null_disp(), 0) and
            drw.Extension.SelectByID2("", "EDGE", (x1 + x2) / 2, y2, 0, True, 0, _null_disp(), 0)):
        drw.AddDimension2(x1 - 0.024, (y1 + y2) / 2, 0.0)
        drw.SetPickMode()
    if v_side and sbox:
        sx1, sy1, sx2, sy2 = sbox
        drw.ClearSelection2(True)
        if (drw.Extension.SelectByID2("", "EDGE", sx1, (sy1 + sy2) / 2, 0, False, 0, _null_disp(), 0) and
                drw.Extension.SelectByID2("", "EDGE", sx2, (sy1 + sy2) / 2, 0, True, 0, _null_disp(), 0)):
            drw.AddDimension2((sx1 + sx2) / 2, sy2 + 0.012, 0.0)
            drw.SetPickMode()
    drw.ClearSelection2(True)

    # Optional native cropped Section View А-А (2:1)
    sec_cfg = spec.get("section")
    v_sec = None
    if sec_cfg:
        drw.ActivateView(v_main.GetName2)
        sm = drw.SketchManager
        prev_db = sm.AddToDB
        sm.AddToDB = True
        sec_y_m = -hy + float(sec_cfg.get("y_mm", 50.0)) / 1000.0
        seg = sm.CreateLine(-hx - 0.012, sec_y_m, 0.0, hx + 0.012, sec_y_m, 0.0)
        sm.AddToDB = prev_db
        drw.ClearSelection2(True)
        if seg:
            seg.Select4(False, _null_disp())
            sec_x = float(sec_cfg.get("sec_x", 0.106))
            sec_y = float(sec_cfg.get("sec_y", 0.107))
            sec_span = float(sec_cfg.get("sec_span_m", 0.054))
            v_sec = drw.CreateSectionViewAt5(sec_x, sec_y, 0.0, "А", 0, None, 0.0)
            if v_sec:
                v_sec.UseSheetScale = 0
                v_sec.ScaleDecimal = 2.0
                v_sec.SetDisplayMode3(False, 2, False, True)
                drw.ForceRebuild3(True)
                try:
                    _v(v_sec.RemoveAlignment)
                except Exception:
                    pass
                drw.ActivateView(v_sec.GetName2)
                sm_s = drw.SketchManager
                prev_db2 = sm_s.AddToDB
                sm_s.AddToDB = True
                crop_segs = sm_s.CreateCornerRectangle(hx - sec_span, -0.013, 0.0, hx + 0.006, 0.013, 0.0)
                sm_s.AddToDB = prev_db2
                drw.ClearSelection2(True)
                if crop_segs:
                    for cs in crop_segs:
                        cs.Select4(True, _null_disp())
                    _v(v_sec.Crop)
                drw.ActivateSheet(sh.GetName)
                u_center = hx - sec_span / 2.0 + 0.003
                pos_x_shifted = sec_x - u_center * 2.0
                v_sec.Position = win32com.client.VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_R8, [pos_x_shifted, sec_y])
                drw.ForceRebuild3(True)

    # Edge markings, texture arrow, bottom-left origin SketchPoint
    drw.ActivateView(v_main.GetName2)
    sm = drw.SketchManager
    prev_db = sm.AddToDB
    sm.AddToDB = True
    sm.CreatePoint(-hx, -hy, 0.0)
    e_d1 = draw_edge_mark_in_view(drw, -hx, -hy, hx, -hy, props.get("Кромка_Д1", ""), (0, -1), s_main)
    e_d2 = draw_edge_mark_in_view(drw, -hx, hy, hx, hy, props.get("Кромка_Д2", ""), (0, 1), s_main)
    e_w1 = draw_edge_mark_in_view(drw, -hx, -hy, -hx, hy, props.get("Кромка_Ш1", ""), (-1, 0), s_main)
    e_w2 = draw_edge_mark_in_view(drw, hx, -hy, hx, hy, props.get("Кромка_Ш2", ""), (1, 0), s_main)
    tex_cx_m = float(spec.get("tex_cx_m", 0.0))
    draw_texture_in_view(drw, tex_cx_m, -0.004 / s_main, props.get("Текстура", ""), s_main)
    sm.AddToDB = prev_db

    # ГОСТ 2.303 centermarks (+) on every hole + centerline on Торец Ш2
    add_centermarks_for_view(drw, v_main, L_m, W_m, S_m, s_main, is_side=False)
    if v_side:
        add_centermarks_for_view(drw, v_side, L_m, W_m, S_m, s_main, is_side=True)
        if spec.get("has_edge_holes", False):
            drw.ActivateView(v_side.GetName2)
            sm_side = drw.SketchManager
            prev_db_s = sm_side.AddToDB
            sm_side.AddToDB = True
            drw.SetCurrentLayer("Осевая")
            sm_side.CreateLine(0.0, -hy - 0.004 / s_main, 0.0, 0.0, hy + 0.004 / s_main, 0.0)
            drw.SetCurrentLayer("")
            sm_side.AddToDB = prev_db_s

    # Native Hole Table(s): Face (A/B) + optional Edge Ш2 (T/U)
    insert_hole_table_for_view(
        drw, sh, v_main, mbox, "A",
        float(spec.get("ht_face_x", 0.240)), float(spec.get("ht_face_y", 0.289)),
        is_edge=False, desc_map=spec.get("face_desc_map"),
    )
    if v_side and sbox and spec.get("has_edge_holes", False):
        insert_hole_table_for_view(
            drw, sh, v_side, sbox, "T",
            float(spec.get("ht_edge_x", 0.240)), float(spec.get("ht_edge_y", 0.185)),
            is_edge=True, desc_map=spec.get("edge_desc_map"),
        )

    # Nudge any tag near section arrow
    drw.ActivateSheet(sh.GetName)
    if sec_cfg:
        for n in (_v(v_main.GetNotes) or []):
            try:
                if str(_v(n.GetText)).strip() == "A3":
                    ann = _v(n.GetAnnotation)
                    if ann:
                        p = list(_v(ann.GetPosition))
                        ann.SetPosition2(p[0] - 0.017, p[1] + 0.012, 0.0)
            except Exception:
                pass

    # Annotate Section View А-А (2:1) with ГОСТ 2.303 centerlines & native dimensions (8, 34/35, Ø5/Ø15, 12.5, Ø8)
    if v_sec and sec_cfg:
        sec_x = float(sec_cfg.get("sec_x", 0.106))
        sec_y = float(sec_cfg.get("sec_y", 0.107))
        sec_span = float(sec_cfg.get("sec_span_m", 0.054))
        sec_kind = sec_cfg.get("kind", "euroscrew")
        make_free_note(drw, "А-А (2:1)", sec_x - 0.014, sec_y + 0.035, 0.0045, False)

        x_edge = sec_x + (sec_span / 2.0 - 0.003) * 2.0
        half_s_sh = S_m  # at 2:1 scale, half thickness S/2 * 2 = S_m on sheet!
        y_top = sec_y + half_s_sh
        y_bot = sec_y - half_s_sh

        drw.ActivateView(v_sec.GetName2)
        sm_cl = drw.SketchManager
        prev_db_cl = sm_cl.AddToDB
        sm_cl.AddToDB = True
        drw.SetCurrentLayer("Осевая")
        if sec_kind == "euroscrew":
            cl_h = sm_cl.CreateLine(hx - 0.040, 0.0, 0.0, hx + 0.004, 0.0, 0.0)
            cl_v = None
        else:
            cup_x = float(sec_cfg.get("cup_offset_mm", 34.0)) / 1000.0
            cl_h = sm_cl.CreateLine(hx - cup_x - 0.011, 0.0, 0.0, hx + 0.004, 0.0, 0.0)
            cl_v = sm_cl.CreateLine(hx - cup_x, -0.011, 0.0, hx - cup_x, 0.008, 0.0)
        drw.SetCurrentLayer("")
        sm_cl.AddToDB = prev_db_cl
        drw.ForceRebuild3(True)
        drw.ActivateView(v_sec.GetName2)

        if cl_h:
            drw.ClearSelection2(True)
            if (drw.Extension.SelectByID2("", "EDGE", x_edge - 0.025, y_bot, 0, False, 0, _null_disp(), 0) and
                    cl_h.Select4(True, _null_disp())):
                drw.AddDimension2(x_edge + 0.011, (sec_y + y_bot) / 2.0, 0.0)
                drw.SetPickMode()

        if sec_kind == "euroscrew":
            bore_depth = float(sec_cfg.get("bore_depth_mm", 35.0)) / 1000.0
            bore_r = float(sec_cfg.get("bore_dia_mm", 5.0)) / 2000.0
            drw.ClearSelection2(True)
            if (drw.Extension.SelectByID2("", "EDGE", x_edge - bore_depth * 2.0, sec_y, 0, False, 0, _null_disp(), 0) and
                    drw.Extension.SelectByID2("", "EDGE", x_edge, y_top - 0.004, 0, True, 0, _null_disp(), 0)):
                drw.AddDimension2(x_edge - bore_depth, y_top + 0.007, 0.0)
                drw.SetPickMode()
            drw.ClearSelection2(True)
            if (drw.Extension.SelectByID2("", "EDGE", x_edge - bore_depth, sec_y + bore_r * 2.0, 0, False, 0, _null_disp(), 0) and
                    drw.Extension.SelectByID2("", "EDGE", x_edge - bore_depth, sec_y - bore_r * 2.0, 0, True, 0, _null_disp(), 0)):
                d_dia = drw.AddDimension2(x_edge + 0.024, sec_y + 0.009, 0.0)
                if d_dia:
                    try:
                        d_dia.SetText(1, "<MOD-DIAM>")
                    except Exception:
                        pass
                drw.SetPickMode()
        elif sec_kind == "minifix":
            cup_x = float(sec_cfg.get("cup_offset_mm", 34.0)) / 1000.0
            cup_r = float(sec_cfg.get("cup_dia_mm", 15.0)) / 2000.0
            cup_h = float(sec_cfg.get("cup_depth_mm", 12.5)) / 1000.0
            ch_r = float(sec_cfg.get("channel_dia_mm", 8.0)) / 2000.0
            drw.ClearSelection2(True)
            if (drw.Extension.SelectByID2("", "EDGE", x_edge - (cup_x + cup_r) * 2.0, y_bot + 0.004, 0, False, 0, _null_disp(), 0) and
                    drw.Extension.SelectByID2("", "EDGE", x_edge - (cup_x - cup_r) * 2.0, y_bot + 0.004, 0, True, 0, _null_disp(), 0)):
                d_cup = drw.AddDimension2(x_edge - cup_x * 2.0, y_top + 0.007, 0.0)
                if d_cup:
                    try:
                        d_cup.SetText(1, "<MOD-DIAM>")
                    except Exception:
                        pass
                drw.SetPickMode()
            if cl_v:
                drw.ClearSelection2(True)
                if (drw.Extension.SelectByID2("", "EDGE", x_edge, y_bot + 0.004, 0, False, 0, _null_disp(), 0) and
                        cl_v.Select4(True, _null_disp())):
                    drw.AddDimension2(x_edge - cup_x, y_bot - 0.008, 0.0)
                    drw.SetPickMode()
            drw.ClearSelection2(True)
            if (drw.Extension.SelectByID2("", "EDGE", x_edge - cup_x * 2.0, y_bot + cup_h * 2.0, 0, False, 0, _null_disp(), 0) and
                    drw.Extension.SelectByID2("", "EDGE", x_edge - 0.095, y_bot, 0, True, 0, _null_disp(), 0)):
                drw.AddDimension2(x_edge - 0.119, sec_y, 0.0)
                drw.SetPickMode()
            drw.ClearSelection2(True)
            if (drw.Extension.SelectByID2("", "EDGE", x_edge - 0.025, sec_y + ch_r * 2.0, 0, False, 0, _null_disp(), 0) and
                    drw.Extension.SelectByID2("", "EDGE", x_edge - 0.025, sec_y - ch_r * 2.0, 0, True, 0, _null_disp(), 0)):
                d_ch = drw.AddDimension2(x_edge + 0.024, sec_y + 0.009, 0.0)
                if d_ch:
                    try:
                        d_ch.SetText(1, "<MOD-DIAM>")
                    except Exception:
                        pass
                drw.SetPickMode()
        drw.ClearSelection2(True)
        drw.ActivateSheet(sh.GetName)
        if sec_cfg.get("callout"):
            cap_y = sec_y - 0.032 if sec_kind == "minifix" else sec_y - 0.025
            make_free_note(drw, sec_cfg["callout"], 0.026, cap_y, 0.0022, False)

    # Sheet-space clean edge & texture labels
    drw.ActivateSheet(sh.GetName)
    tex_sheet_x = (x1 + x2) / 2.0 + tex_cx_m * s_main
    if e_d1:
        make_free_note(drw, f"Д1: {e_d1[0]}", (x1 + x2) / 2 - 0.008, y1 - 0.0065, 0.0024, True, e_d1[1])
    if e_d2:
        make_free_note(drw, f"Д2: {e_d2[0]}", (x1 + x2) / 2 - 0.008, y2 + 0.0085, 0.0024, True, e_d2[1])
    if e_w1:
        make_free_note(drw, f"Ш1: {e_w1[0]}", x1 - 0.017, y1 + (y2 - y1) * 0.78, 0.0024, True, e_w1[1])
    if e_w2:
        make_free_note(drw, f"Ш2: {e_w2[0]}", x2 + 0.004, y1 + (y2 - y1) * 0.78, 0.0024, True, e_w2[1])
    make_free_note(drw, f"Текстура: {props.get('Текстура', 'Вдоль L')}", tex_sheet_x - 0.019, (y1 + y2) / 2 + 0.011, 0.0022, False)
    make_free_note(drw, str(props.get("Лицевая_пласть", "Внутренняя пласть (присадка)")), tex_sheet_x - 0.023, (y1 + y2) / 2 + 0.005, 0.0022, False)
    if v_side and sbox and spec.get("side_label"):
        make_free_note(drw, spec["side_label"], sbox[0] - 0.007, sbox[1] - 0.008, 0.0023, True)

    insert_ckm_edge_table(drw, 0.024, 0.068)

    default_tt = (
        "1. * Размеры для справок. Габаритные размеры указаны с учётом кромки.\r\n"
        "2. Раскрой выполнять с вычетом толщины кромки и прифуговки по техкарте ЦКМ.\r\n"
        "3. Неуказанные предельные отклонения - по среднему классу ГОСТ 6449.5-82.\r\n"
        "4. Межосевые координаты присадки ЧПУ (DRILLTEQ / KDT) - ±0,2 мм от базы (0; 0).\r\n"
        "5. Кромки облицевать ПВХ по таблице кромления (ГОСТ 2.310-2022), острые рёбра притупить.\r\n"
        "6. Плита класса эмиссии формальдегида не выше Е1 (ГОСТ 32289-2025); сколы не допускаются."
    )
    make_free_note(drw, spec.get("tt_text", default_tt), 0.232, 0.095, height_m=0.0024, bold=False)

    drw.ForceRebuild3(True)
    out_dir.mkdir(parents=True, exist_ok=True)
    stem = spec.get("out_stem", part_path.stem)
    out_slddrw = out_dir / f"{stem}.SLDDRW"
    out_pdf = out_dir / f"{stem}.pdf"
    drw.Extension.SaveAs(str(out_slddrw), 0, 1, _null_disp(), _ref(), _ref())
    drw.Extension.SaveAs(str(out_pdf), 0, 1, _null_disp(), _ref(), _ref())
    sw.CloseDoc(drw_title)
    try:
        sw.CloseDoc(prt_title)
    except Exception:
        pass

    out_png = None
    if png_dir is not None:
        png_dir.mkdir(parents=True, exist_ok=True)
        out_png = png_dir / f"{stem}.png"
        pdf_doc = pymupdf.open(str(out_pdf))
        pdf_doc[0].get_pixmap(dpi=220).save(str(out_png))
        pdf_doc.close()
    print(f"SAVED: {out_slddrw} | {out_pdf}" + (f" | {out_png}" if out_png else ""))
    return out_slddrw, out_pdf, out_png


def update_templates():
    """Safely update skill's Деталь_ЦКМ.PRTDOT & Чертеж_ЦКМ.DRWDOT via NewDocument -> SaveAs (silent)."""
    q = chr(34)
    with SolidWorksSession(wait_timeout=180, visible=False, label="ckm_update_templates") as sw:
        prt = sw.NewDocument(str(TPL_PRT), 0, 0, 0)
        sw.ActivateDoc3(prt.GetTitle, False, 2, _ref())
        set_part_all_props(prt, {
            "Раздел": "Детали",
            "Участок": "ЦКМ: Раскрой, Кромление, ЧПУ",
            "Контора": f"ТОО {q}Троя{q}",
            "Конструктор": "",
            "Обозначение": "",
            "Наименование": "",
            "Наименование_ФБ": "",
            "Материал": "ЛДСП-16 ГОСТ 32289-2025",
            "Материал_ФБ": "ЛДСП-16 ГОСТ 32289-2025",
            "Масса_ФБ": "",
            "Кромка_Д1": "К2 (ПВХ 2х19)",
            "Кромка_Д2": "К0,4 (ПВХ 0,4х19)",
            "Кромка_Ш1": "К0,4 (ПВХ 0,4х19)",
            "Кромка_Ш2": "К0,4 (ПВХ 0,4х19)",
            "Текстура": "Вдоль L",
            "Лицевая_пласть": "Внутренняя пласть (присадка)",
            "Габарит_чистовой": "",
            "Габарит_пильный": "",
            "Площадь_м2": "",
            "Периметр_К2_м": "",
            "Периметр_К04_м": "",
        })
        prt.Extension.SaveAs(str(TPL_PRT), 0, 1, _null_disp(), _ref(), _ref())
        sw.CloseDoc(prt.GetTitle)
        print(f"UPDATED: {TPL_PRT}")

        drw = sw.NewDocument(str(TPL_DRW), 0, 0, 0)
        sw.ActivateDoc3(drw.GetTitle, False, 2, _ref())
        ensure_ckm_layers(drw)
        drw.Extension.SaveAs(str(TPL_DRW), 0, 1, _null_disp(), _ref(), _ref())
        sw.CloseDoc(drw.GetTitle)
        print(f"UPDATED: {TPL_DRW}")


def main():
    ap = argparse.ArgumentParser(description="TROYA CKM Drawing Builder & Inspector (SOLIDWORKS)")
    ap.add_argument("--inspect", type=Path, help="Inspect .SLDPRT geometry & hole wall thickness")
    ap.add_argument("--spec", type=Path, help="Build drawing from JSON specification file")
    ap.add_argument("--update-templates", action="store_true", help="Refresh skill PRTDOT/DRWDOT templates")
    args = ap.parse_args()

    if args.inspect:
        res = inspect_part(args.inspect)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return
    if args.update_templates:
        update_templates()
        return
    if args.spec:
        spec = json.loads(args.spec.read_text(encoding="utf-8"))
        part_path = Path(spec["part"])
        out_dir = Path(spec.get("out_dir", part_path.parent))
        png_dir = Path(spec["png_dir"]) if spec.get("png_dir") else out_dir / "_preview"
        with SolidWorksSession(wait_timeout=180, visible=False, label="ckm_drw_spec") as sw:
            build_drawing_from_spec(sw, part_path, spec, out_dir, png_dir)
        return
    ap.print_help()


if __name__ == "__main__":
    main()

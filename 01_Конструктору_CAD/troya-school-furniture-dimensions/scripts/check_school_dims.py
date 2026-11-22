# -*- coding: utf-8 -*-
"""Быстрая проверка функциональных размеров ученических столов и стульев по ростовой группе и рынку.

Данные — references/school-norms-check.json рядом с навыком (снимок норм с пунктами, страницами и SHA PDF).
Только чтение; ничего не пишет, кроме файла --out.

Команды:
  norms    --market RK --group 5 [--item table|chair|legroom|all]
           все нормы рынка для группы: значение, пункт, страница.
  table    --market RF --group 5 --h1 701 [--t1 500 --w1 600 --leg-width 532]
  chair    --market RK --group 5 --h8 430 [--t4 380 --b3 360]
  template --system gost35278 --group 5 [--regulated 5-7] [--h4 350]
           вершины шаблона пространства для ног (t — глубина от передней кромки, h — высота от пола), мм.
  legroom  --input случаи.json [--systems gost35278,en1729] [--out итог.json]
           помехи шаблону: на сколько шаблон не входит (сдвиг вперёд кромки или назад помехи)
           и на сколько поднять элемент; сравнение нарисованного шаблона с нормой.

Формат случаи.json (координаты чертежа или модели, мм):
{
 "cases": [{
   "name": "стол 1, гр. 5", "group": 5, "market": "RF", "regulated": "5-7",
   "front_x": -1879.08, "floor_y": -26.0, "depth_dir": 1,      # t = (x - front_x)*depth_dir, h = y - floor_y
   "systems": ["gost35278"],                                  # необязательно, иначе по рынку
   "assume": {"gost11015": {"h4": 350}},                       # допущение там, где норма молчит
   "obstacles": [{"name": "экран", "count": true,             # count=false — боковая опора: показать, не считать
                  "segments": [[x1,y1,x2,y2], ...], "points": [[x,y], ...],
                  "circles": [[xc,yc,r], ...],
                  "arcs": [{"xc":..,"yc":..,"r":..,"x1":..,"y1":..,"x2":..,"y2":..,"sweep":"short|ccw|cw"}]}],
   "drawn_templates": [{"name": "шаблон на чертеже", "system": "en1729", "points": [[x,y], ...]}]
 }]
}
"""
import argparse
import json
import math
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
NORMS = os.path.join(HERE, "..", "references", "school-norms-check.json")
STEP = 0.25  # шаг дискретизации контуров помех, мм
EPS = 1e-6


def load_norms(path=NORMS):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


# ---------------------------------------------------------------- значения норм

def fmt_req(v):
    if v is None:
        return "—"
    k = v.get("kind")
    tol = v.get("tolerance")
    if k == "info":
        return "в норме не задано"
    if k == "minimum":
        return f"≥ {v['min']:g}"
    if k == "maximum":
        return f"≤ {v['max']:g}"
    if k == "range":
        s = f"{v['min']:g}…{v['max']:g}"
        if v.get("nominal") is not None:
            s += f" (ном. {v['nominal']:g})"
        return s
    if k == "nominal":
        if isinstance(tol, (int, float)):
            return f"{v['value']:g} ± {tol:g}"
        if isinstance(tol, dict):
            return f"{v['value']:g} (+{tol.get('plus', 0):g}/−{tol.get('minus', 0):g})"
        return f"{v['value']:g} (допуск в норме не задан)"
    return json.dumps(v, ensure_ascii=False)


def judge(v, actual):
    """Возвращает (статус, пояснение). Статусы: OK, НЕТ, СВЕРИТЬ."""
    if v is None or actual is None:
        return "—", ""
    k = v.get("kind")
    tol = v.get("tolerance")
    if k == "info":
        return "—", "в норме не задано"
    if k == "minimum":
        d = actual - v["min"]
        return ("OK" if d >= -EPS else "НЕТ"), f"{d:+.1f}"
    if k == "maximum":
        d = v["max"] - actual
        return ("OK" if d >= -EPS else "НЕТ"), f"{-d:+.1f}"
    if k == "range":
        lo, hi = v["min"], v["max"]
        if lo - EPS <= actual <= hi + EPS:
            return "OK", ""
        return "НЕТ", f"{(actual - lo) if actual < lo else (actual - hi):+.1f}"
    if k == "nominal":
        d = actual - v["value"]
        if isinstance(tol, (int, float)):
            return ("OK" if abs(d) <= tol + EPS else "НЕТ"), f"{d:+.1f}"
        if isinstance(tol, dict):
            ok = -tol.get("minus", 0) - EPS <= d <= tol.get("plus", 0) + EPS
            return ("OK" if ok else "НЕТ"), f"{d:+.1f}"
        return ("OK" if abs(d) < 0.5 else "СВЕРИТЬ"), f"{d:+.1f}; допуск не задан"
    return "СВЕРИТЬ", ""


def group_row(norms, system_id, group):
    sysd = norms["systems"][system_id]
    for row in sysd["groups"]:
        if row["group"] == group:
            return row
    return None


TABLE_FIELDS = [("tableHeight", "h1", "высота крышки стола"),
                ("tableDepth", "t1", "глубина крышки"),
                ("tableFrontWidth", "w1", "ширина крышки на одно место")]
CHAIR_FIELDS = [("seatHeight", "h8", "высота сиденья"),
                ("seatDepth", "t4", "эффективная глубина сиденья"),
                ("seatWidth", "b3", "ширина сиденья")]


def leg_width_req(norms, legroom_id, group, regulated=None):
    lr = norms["legroom"][legroom_id]
    if legroom_id == "gost11015":
        # п. 2.5: в регулируемом столе всё, кроме h1 и h2, — как у номера-базы (7 или 5), в том числе b2
        base = (lr.get("regulated", {}).get("ranges") or {}).get(regulated) if regulated else None
        row = lr["groups"].get(str(base or group))
        if not row:
            return None
        note = f"; регулируемый {regulated} — по п. 2.5 как у номера {base}" if base else ""
        return {"kind": "minimum", "min": row["b2"], "tolerance": None,
                "reference": "ГОСТ 11015-93, табл. 2, b2 (между опорными элементами на одно место); PDF стр. 3" + note}
    w = lr.get("legWidthPerSeat")
    if not w:
        return None
    ref = f"{lr['title']}, {w.get('where', '')}"
    if group in (w.get("notSetForGroups") or []):
        return {"kind": "info", "min": None, "tolerance": None,
                "reference": ref + f"; для группы {group} в норме прочерк — ширина не задана"}
    note = ""
    red = w.get("reducedByAgreement")
    if red and group in red["groups"]:
        note = f"; по согласованию с заказчиком до {red['min']}"
    rt = w.get("reducedIfTeachingRequires")
    if rt and group in (w.get("reducedGroups") or []):
        note = f"; до {rt} только если этого требуют условия обучения"
    return {"kind": "minimum", "min": w["min"], "tolerance": None, "reference": ref + note}


def market_info(norms, market):
    m = norms["markets"].get(market)
    if not m:
        sys.exit(f"Неизвестный рынок {market}; есть: {', '.join(norms['markets'])}")
    return m


def print_rows(rows):
    widths = [max(len(str(r[i])) for r in rows) for i in range(len(rows[0]))]
    for r in rows:
        print("  " + "  ".join(str(c).ljust(w) for c, w in zip(r, widths)))


def cmd_norms(a, norms):
    m = market_info(norms, a.market)
    print(f"Рынок {a.market} ({m['label']}), группа {a.group}. {m['note']}")
    ids = list(m["systems"]) + list(m.get("reference", []))
    for sid in ids:
        sysd = norms["systems"][sid]
        row = group_row(norms, sid, a.group)
        hist = " — СПРАВКА, не действует на рынке" if sysd.get("historical") else ""
        print(f"\n[{sid}] {sysd['label']}{hist}")
        if not row:
            print("  группы нет в этой системе")
            continue
        print(f"  цвет стола {row.get('tableColor')}, рост (стол) {row.get('tableStature')}; "
              f"цвет стула {row.get('chairColor')}, рост (стул) {row.get('chairStature')}")
        rows = [("обозн.", "параметр", "норма, мм", "источник")]
        fields = []
        if a.item in ("table", "all"):
            fields += TABLE_FIELDS
        if a.item in ("chair", "all"):
            fields += CHAIR_FIELDS
        for key, sym, label in fields:
            v = row.get(key)
            rows.append((sym, label, fmt_req(v), (v or {}).get("reference", "—")))
        print_rows(rows)
    if a.item in ("legroom", "all", "table"):
        print("\nПространство для ног (шаблон, вид сбоку):")
        for lid in list(m["legroom"]) + list(m.get("legroomReference", [])):
            try:
                tpl = template_for(norms, lid, a.group, a.regulated, {}, strict=False)
            except ValueError as e:
                print(f"  [{lid}] {e}")
                continue
            ref = " (справка)" if lid in m.get("legroomReference", []) else ""
            print(f"  [{lid}]{ref} {tpl['title']}: {tpl['shape']}; " +
                  ", ".join(f"{k}={v:g}" for k, v in tpl["values"].items()) +
                  f"; {tpl['where']}")
            for w in tpl["warnings"]:
                print(f"     ! {w}")
            lw = leg_width_req(norms, lid, a.group, a.regulated)
            if lw:
                print(f"     ширина между опорами на место {fmt_req(lw)} — {lw['reference']}")
    if a.market == "RK" and a.item in ("table", "chair", "all"):
        san = [g for g in norms["sanitary76"]["groups"] if g["group"] == a.group]
        print("\nСанитарные правила РК (ДСМ-76, прил. 5) — номера не равны номерам ГОСТ/EN автоматически:")
        if san:
            s = san[0]
            print(f"  номер {a.group}: стол {fmt_req(s['tableHeight'])}, сиденье {fmt_req(s['seatHeight'])}")
        else:
            print(f"  номера {a.group} в ДСМ-76 нет (там номера 1–6)")


def cmd_check(a, norms, fields, actuals):
    m = market_info(norms, a.market)
    ids = list(m["systems"]) + list(m.get("reference", []))
    if getattr(a, "system", None):
        if a.system not in norms["systems"]:
            sys.exit(f"нет системы {a.system}; есть: {', '.join(norms['systems'])}")
        ids = [a.system]
    print(f"Рынок {a.market} ({m['label']}), группа {a.group}.")
    if len(m["systems"]) > 1 and not getattr(a, "system", None):
        print("  На рынке несколько систем — итог по каждой отдельно; какую применять, решает ТЗ (--system).")
    verdicts = []
    for sid in ids:
        sysd = norms["systems"][sid]
        row = group_row(norms, sid, a.group)
        hist = " — справка" if sysd.get("historical") else ""
        print(f"\n[{sid}] {sysd['label']}{hist}")
        if not row:
            print("  группы нет")
            continue
        found = []
        rows = [("обозн.", "норма", "факт", "итог", "откл.", "источник")]
        for key, sym, label in fields:
            act = actuals.get(sym)
            if act is None:
                continue
            v = row.get(key)
            st, d = judge(v, act)
            found.append(st)
            rows.append((sym, fmt_req(v), f"{act:g}", st, d, (v or {}).get("reference", "—")))
        if actuals.get("leg") is not None:
            src = (row.get("tableHeight") or {}).get("sourceId")
            for lid in m["legroom"] + m.get("legroomReference", []):
                if norms["legroom"][lid]["sourceId"] != src:
                    continue
                lw = leg_width_req(norms, lid, a.group, getattr(a, "regulated", None))
                if lw:
                    st, d = judge(lw, actuals["leg"])
                    found.append(st)
                    rows.append(("b (ноги)", fmt_req(lw), f"{actuals['leg']:g}", st, d, lw["reference"]))
        print_rows(rows)
        worst = "НЕТ" if "НЕТ" in found else ("СВЕРИТЬ" if "СВЕРИТЬ" in found else "OK")
        print(f"  итог [{sid}]: {worst}{hist}")
        verdicts.append((sid, worst, bool(sysd.get("historical"))))
    print("\nИтог: " + "; ".join(f"{sid} — {w}" + (" (справка)" if h else "") for sid, w, h in verdicts))


# ---------------------------------------------------------------- шаблон

def template_for(norms, legroom_id, group, regulated=None, assume=None, strict=True):
    """Шаблон нормы для группы. strict=False — вернуть значения и без вершин, если в норме чего-то нет."""
    lr = norms["legroom"].get(legroom_id)
    if not lr:
        raise ValueError(f"нет шаблона {legroom_id}; есть: {', '.join(norms['legroom'])}")
    groups = lr["groups"]
    if str(group) not in groups:
        raise ValueError(f"группы {group} нет в {lr['title']}")
    vals = dict(groups[str(group)])
    warnings = []
    src_note = ""
    reg = lr.get("regulated", {})
    if regulated and "ranges" in reg:
        base = reg["ranges"].get(regulated)
        if base is None:
            warnings.append(f"диапазон {regulated} не предусмотрен {reg.get('clause')} ({', '.join(reg['ranges'])})")
        else:
            other = dict(groups[str(base)])
            for k in list(vals):
                if k not in reg.get("perGroup", []):
                    vals[k] = other.get(k)
            warnings.append(f"{reg['clause']}: h2 по группе {group}, остальные размеры — по группе {base}")
            src_note = f" (по {reg['clause']} берётся от группы {base})"
    elif regulated and reg.get("clause"):
        warnings.append(f"{reg['clause']}: {reg['text']}")
    for k, v in (assume or {}).items():
        if vals.get(k) is None:
            vals[k] = v
            warnings.append(f"{k}={v:g} — ДОПУЩЕНИЕ: в норме значения нет")
        elif vals[k] != v:
            warnings.append(f"{k}: в норме {vals[k]:g}, задано {v:g} — не применено")
    missing = [k for k in ("h2", "h3", "h4", "t2", "t3") if k in vals and vals[k] is None]
    verts = None
    if missing:
        msg = (f"{', '.join(missing)} в норме не задан{src_note} — задайте допущение "
               f"(--{missing[0]} или assume) и укажите его в отчёте как допущение")
        if strict:
            raise ValueError(f"{lr['title']}, группа {group}: {msg}")
        warnings.append(msg)
    else:
        verts = []
        for t, h in lr["vertices"]:
            p = (float(vals[t]) if isinstance(t, str) else float(t),
                 float(vals[h]) if isinstance(h, str) else float(h))
            if not verts or verts[-1] != p:  # ГОСТ 11015 № 1: h2 = h3 — без повтора точки
                verts.append(p)
    vals.pop("b2", None)
    return {"id": legroom_id, "title": lr["title"], "shape": lr["shape"], "where": lr["where"],
            "values": {k: v for k, v in vals.items() if v is not None},
            "vertices": verts, "warnings": warnings, "placement": lr.get("placement", "")}


def edges_of(poly):
    """Рёбра замкнутого многоугольника [(t, h), ...]."""
    n = len(poly)
    return [(poly[i], poly[(i + 1) % n]) for i in range(n)]


def depth_at(edges, h):
    """Наибольшая глубина t контура на высоте h (0, если h вне)."""
    best = None
    for (t1, h1), (t2, h2) in edges:
        lo, hi = min(h1, h2), max(h1, h2)
        if hi - lo < EPS:
            if abs(h - h1) < EPS:
                c = max(t1, t2)
                best = c if best is None else max(best, c)
            continue
        if lo - EPS <= h <= hi + EPS:
            c = t1 + (t2 - t1) * (h - h1) / (h2 - h1)
            best = c if best is None else max(best, c)
    return best if best is not None else 0.0


def front_at(edges, h):
    """Наименьшая глубина t контура на высоте h (передняя кромка шаблона), None — вне."""
    best = None
    for (t1, h1), (t2, h2) in edges:
        lo, hi = min(h1, h2), max(h1, h2)
        if hi - lo < EPS:
            if abs(h - h1) < EPS:
                c = min(t1, t2)
                best = c if best is None else min(best, c)
            continue
        if lo - EPS <= h <= hi + EPS:
            c = t1 + (t2 - t1) * (h - h1) / (h2 - h1)
            best = c if best is None else min(best, c)
    return best


def top_at(edges, t):
    """Высота верха контура на глубине t (0, если t вне)."""
    best = None
    for (t1, h1), (t2, h2) in edges:
        lo, hi = min(t1, t2), max(t1, t2)
        if hi - lo < EPS:
            if abs(t - t1) < EPS:
                c = max(h1, h2)
                best = c if best is None else max(best, c)
            continue
        if lo - EPS <= t <= hi + EPS:
            c = h1 + (h2 - h1) * (t - t1) / (t2 - t1)
            best = c if best is None else max(best, c)
    return best if best is not None else 0.0


def inside(edges, hmax, t, h):
    """Точка строго внутри шаблона нормы (передняя кромка t=0, низ h=0)."""
    if h < EPS or h > hmax - EPS or t < EPS:
        return False
    return t < depth_at(edges, h) - EPS


# ---------------------------------------------------------------- помехи

def sample_obstacle(ob):
    pts = []
    for p in ob.get("points", []):
        pts.append((float(p[0]), float(p[1])))
    for s in ob.get("segments", []):
        x1, y1, x2, y2 = map(float, s[:4])
        L = math.hypot(x2 - x1, y2 - y1)
        n = max(1, int(L / STEP))
        for i in range(n + 1):
            pts.append((x1 + (x2 - x1) * i / n, y1 + (y2 - y1) * i / n))
    for c in ob.get("circles", []):
        xc, yc, r = map(float, c[:3])
        n = max(16, int(2 * math.pi * r / STEP))
        for i in range(n):
            a = 2 * math.pi * i / n
            pts.append((xc + r * math.cos(a), yc + r * math.sin(a)))
    for arc in ob.get("arcs", []):
        xc, yc, r = float(arc["xc"]), float(arc["yc"]), float(arc.get("r", arc.get("rad")))
        a1 = math.atan2(arc["y1"] - yc, arc["x1"] - xc)
        a2 = math.atan2(arc["y2"] - yc, arc["x2"] - xc)
        sweep = arc.get("sweep", "short")
        d = (a2 - a1) % (2 * math.pi)  # против часовой
        if sweep == "cw" or (sweep == "short" and d > math.pi):
            d = d - 2 * math.pi
        n = max(4, int(abs(d) * r / STEP))
        for i in range(n + 1):
            a = a1 + d * i / n
            pts.append((xc + r * math.cos(a), yc + r * math.sin(a)))
    return pts


def to_local(case, pts):
    fx, fy, dd = float(case["front_x"]), float(case["floor_y"]), float(case.get("depth_dir", 1))
    return [((x - fx) * dd, y - fy) for x, y in pts]


def analyse_obstacle(poly, loc):
    """shift — на сколько шаблон не входит по глубине (сдвинуть помеху назад или кромку вперёд);
    raise — на сколько поднять помеху, чтобы она прошла над шаблоном."""
    edges = edges_of(poly)
    hmax = max(p[1] for p in poly)
    shift, shift_pt = None, None
    raise_, raise_pt = 0.0, None
    for t, h in loc:
        if -EPS <= h < hmax - EPS:
            s = depth_at(edges, h) - t
            if shift is None or s > shift + 1e-9:
                shift, shift_pt = s, (t, h)
        if inside(edges, hmax, t, h):
            r = top_at(edges, t) - h
            if r > raise_ + 1e-9:
                raise_, raise_pt = r, (t, h)
    if shift is None:  # помеха целиком выше шаблона
        return {"intrudes": False, "shift": 0.0, "shift_at": None, "clearance": None,
                "raise": 0.0, "raise_at": None, "above": True}
    return {"intrudes": shift > 0.05, "shift": round(max(shift, 0.0), 1), "shift_at": rnd(shift_pt),
            "clearance": round(-shift, 1) if shift <= 0.05 else None,
            "raise": round(raise_, 1), "raise_at": rnd(raise_pt), "above": False}


def rnd(p):
    return None if p is None else [round(p[0], 1), round(p[1], 1)]


def compare_drawn(norm_poly, drawn_edges):
    """Нарисованный шаблон против нормы: размеры — от его собственного переднего края и низа;
    установка — смещение переднего края от кромки стола и низа от пола."""
    pts = [p for e in drawn_edges for p in e]
    front = min(p[0] for p in pts)
    base = min(p[1] for p in pts)
    top = max(p[1] for p in pts)
    own = [((a[0] - front, a[1] - base), (b[0] - front, b[1] - base)) for a, b in drawn_edges]
    nedges = edges_of(norm_poly)
    hn = max(p[1] for p in norm_poly)
    hd = top - base
    short, short_h, big, big_h = 0.0, None, 0.0, None
    miss_area = extra_area = 0.0
    h = 0.5  # середины полос по 1 мм
    while h <= max(hn, hd):
        dn = depth_at(nedges, h) if h < hn else 0.0
        dd = depth_at(own, h) if h < hd else 0.0
        if dn - dd > short + 1e-9:
            short, short_h = dn - dd, h
        if dd - dn > big + 1e-9:
            big, big_h = dd - dn, h
        miss_area += max(dn - dd, 0.0)
        extra_area += max(dd - dn, 0.0)
        h += 1.0
    return {"front_t": round(front, 1), "base_h": round(base, 1), "height": round(hd, 1), "norm_height": hn,
            "short_of_norm": round(short, 1), "short_at_h": short_h,
            "bigger_than_norm": round(big, 1), "bigger_at_h": big_h,
            "missing_area_cm2": round(miss_area / 100, 1), "extra_area_cm2": round(extra_area / 100, 1),
            "depth_at_floor": round(depth_at(own, 1e-3), 1), "norm_depth_at_floor": round(depth_at(nedges, 1e-3), 1)}


def cmd_template(a, norms):
    assume = {k: getattr(a, k) for k in ("h4",) if getattr(a, k) is not None}
    tpl = template_for(norms, a.system, a.group, a.regulated, assume)
    print(f"{tpl['title']} — {tpl['shape']}, группа {a.group}"
          + (f", регулируемый {a.regulated}" if a.regulated else ""))
    print("  где: " + tpl["where"])
    print("  значения: " + ", ".join(f"{k}={v:g}" for k, v in tpl["values"].items()))
    print("  вершины (t, h), мм: " + " → ".join(f"({t:g}, {h:g})" for t, h in tpl["vertices"]))
    print("  установка: " + tpl["placement"])
    for w in tpl["warnings"]:
        print("  ! " + w)


def cmd_legroom(a, norms):
    data = json.load(open(a.input, encoding="utf-8"))
    result = {"input": os.path.abspath(a.input), "normsBuiltAt": norms.get("builtAt"), "cases": []}
    for case in data["cases"]:
        market = case.get("market")
        systems = case.get("systems") or (a.systems.split(",") if a.systems else None)
        if not systems:
            m = market_info(norms, market)
            systems = m["legroom"] + m.get("legroomReference", [])
        print(f"\n=== {case['name']} (группа {case['group']}"
              + (f", {case.get('regulated')}" if case.get("regulated") else "") + ")")
        cres = {"name": case["name"], "group": case["group"], "systems": []}
        obstacles = [(ob, to_local(case, sample_obstacle(ob))) for ob in case.get("obstacles", [])]
        drawn = []
        for d in case.get("drawn_templates", []):
            if d.get("segments"):
                e = [tuple(to_local(case, [(s[0], s[1]), (s[2], s[3])])) for s in d["segments"]]
            else:
                e = edges_of(to_local(case, [tuple(map(float, p)) for p in d["points"]]))
            drawn.append((d, e))
        for sid in systems:
            assume = (case.get("assume") or {}).get(sid, {})
            try:
                tpl = template_for(norms, sid, case["group"], case.get("regulated"), assume)
            except ValueError as e:
                print(f"  [{sid}] {e}")
                cres["systems"].append({"id": sid, "error": str(e)})
                continue
            poly = tpl["vertices"]
            print(f"  [{sid}] {tpl['title']} ({tpl['shape']}): " +
                  " → ".join(f"({t:g},{h:g})" for t, h in poly))
            for w in tpl["warnings"]:
                print(f"     ! {w}")
            sres = {"id": sid, "title": tpl["title"], "vertices": poly, "values": tpl["values"],
                    "warnings": tpl["warnings"], "obstacles": [], "drawn": []}
            need = 0.0
            for ob, loc in obstacles:
                r = analyse_obstacle(poly, loc)
                r["name"] = ob.get("name", "?")
                r["counted"] = bool(ob.get("count", True))
                sres["obstacles"].append(r)
                tag = "" if r["counted"] else " (боковая опора — не считается)"
                if r["intrudes"]:
                    if r["counted"]:
                        need = max(need, r["shift"])
                    print(f"     {r['name']}{tag}: НЕ ВХОДИТ на {r['shift']:.1f} мм по глубине "
                          f"(точка t={r['shift_at'][0]}, h={r['shift_at'][1]})"
                          + (f"; либо поднять на {r['raise']:.1f} мм" if r['raise'] > 0.05 else ""))
                elif r["above"]:
                    print(f"     {r['name']}{tag}: свободно (целиком выше шаблона)")
                else:
                    print(f"     {r['name']}{tag}: свободно, запас {r['clearance']:.1f} мм по глубине "
                          f"(точка t={r['shift_at'][0]}, h={r['shift_at'][1]})")
            sres["need_shift"] = round(need, 1)
            sres["verdict"] = "OK" if need <= 0.05 else "НЕ СООТВЕТСТВУЕТ"
            print(f"     ИТОГ: {sres['verdict']}" + (f", не хватает {need:.1f} мм глубины" if need > 0.05 else ""))
            for d, dl in drawn:
                if d.get("system") and d["system"] != sid:
                    continue
                c = compare_drawn(poly, dl)
                c["name"] = d.get("name", "нарисованный")
                sres["drawn"].append(c)
                print(f"     нарисованный «{c['name']}»: передний край от кромки стола t={c['front_t']:+g}, "
                      f"низ от пола {c['base_h']:+g}; высота {c['height']:g} (норма {c['norm_height']:g}), "
                      f"по полу {c['depth_at_floor']:g} (норма {c['norm_depth_at_floor']:g}); "
                      f"меньше нормы до {c['short_of_norm']:g} мм"
                      + (f" (h={c['short_at_h']:g}), недобор площади {c['missing_area_cm2']:g} см²"
                         if c['short_of_norm'] > 0.05 else "")
                      + f"; больше нормы до {c['bigger_than_norm']:g} мм"
                      + (f" (h={c['bigger_at_h']:g}), лишняя площадь {c['extra_area_cm2']:g} см²"
                         if c['bigger_than_norm'] > 0.05 else ""))
            cres["systems"].append(sres)
        result["cases"].append(cres)
    if a.out:
        json.dump(result, open(a.out, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
        print(f"\nзаписано: {a.out}")


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--norms", default=NORMS, help="путь к school-norms-check.json")
    sp = p.add_subparsers(dest="cmd", required=True)

    s = sp.add_parser("norms")
    s.add_argument("--market", required=True, choices=["RF", "RK", "EU"])
    s.add_argument("--group", required=True, type=int)
    s.add_argument("--item", default="all", choices=["table", "chair", "legroom", "all"])
    s.add_argument("--regulated", help="диапазон регулируемого стола, напр. 5-7 (для ГОСТ 11015 п. 2.5)")

    s = sp.add_parser("table")
    s.add_argument("--market", required=True, choices=["RF", "RK", "EU"])
    s.add_argument("--group", required=True, type=int)
    s.add_argument("--h1", type=float)
    s.add_argument("--t1", type=float)
    s.add_argument("--w1", type=float)
    s.add_argument("--leg-width", type=float, dest="leg", help="ширина между опорами на одно место")
    s.add_argument("--regulated", help="диапазон регулируемого стола, напр. 3-5 (ГОСТ 11015 п. 2.5: b2 от номера-базы)")
    s.add_argument("--system", help="одна система из ТЗ: rf_gost2026, rk_gost93, rk_en2019, eu_en2015")

    s = sp.add_parser("chair")
    s.add_argument("--market", required=True, choices=["RF", "RK", "EU"])
    s.add_argument("--group", required=True, type=int)
    s.add_argument("--h8", type=float, help="высота сиденья (ГОСТ h5 / EN h8)")
    s.add_argument("--t4", type=float, help="эффективная глубина сиденья")
    s.add_argument("--b3", type=float, help="ширина сиденья")
    s.add_argument("--system", help="одна система из ТЗ: rf_gost2026, rk_gost93, rk_en2019, eu_en2015")

    s = sp.add_parser("template")
    s.add_argument("--system", required=True)
    s.add_argument("--group", required=True, type=int)
    s.add_argument("--regulated")
    s.add_argument("--h4", type=float, help="допущение, если h4 в норме нет")

    s = sp.add_parser("legroom")
    s.add_argument("--input", required=True)
    s.add_argument("--systems")
    s.add_argument("--out")

    a = p.parse_args()
    norms = load_norms(a.norms)
    if a.cmd == "norms":
        cmd_norms(a, norms)
    elif a.cmd == "table":
        cmd_check(a, norms, TABLE_FIELDS, {"h1": a.h1, "t1": a.t1, "w1": a.w1, "leg": a.leg})
    elif a.cmd == "chair":
        cmd_check(a, norms, CHAIR_FIELDS, {"h8": a.h8, "t4": a.t4, "b3": a.b3})
    elif a.cmd == "template":
        cmd_template(a, norms)
    elif a.cmd == "legroom":
        cmd_legroom(a, norms)


if __name__ == "__main__":
    try:
        main()
    except ValueError as e:
        sys.exit(f"ОШИБКА: {e}")

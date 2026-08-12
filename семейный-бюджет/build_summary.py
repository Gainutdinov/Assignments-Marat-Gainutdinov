#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Пересборка сводной книги из экспорта Google Sheets (xlsx)."""

from __future__ import annotations

import argparse
import csv
import re
from collections import OrderedDict, defaultdict
from datetime import date, datetime
from pathlib import Path

from openpyxl import Workbook, load_workbook
from openpyxl.chart import BarChart, PieChart, Reference
from openpyxl.chart.label import DataLabelList
from openpyxl.formatting.rule import ColorScaleRule
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

MONTHS_RU = {
    1: "Январь",
    2: "Февраль",
    3: "Март",
    4: "Апрель",
    5: "Май",
    6: "Июнь",
    7: "Июль",
    8: "Август",
    9: "Сентябрь",
    10: "Октябрь",
    11: "Ноябрь",
    12: "Декабрь",
}

CATEGORIES = [
    "Продукты и быт",
    "Кафе и рестораны",
    "Транспорт",
    "Авто",
    "Здоровье и красота",
    "Маркетплейсы",
    "Одежда",
    "ЖКХ и подписки",
    "Налоги и обязательные",
    "Благотворительность",
    "Подарки",
    "Развлечения",
    "Дом и техника",
    "Спорт",
    "Образование",
    "Фамилия/документы",
    "Другое",
]

CAT_RULES = [
    (r"садак|благотвор|курбан", "Благотворительность"),
    (r"продукт|супермаркет|фикс.?прайс|фрукты|хоз.?блок|хозтовар|бытов.?хим|улыбка.?радуги", "Продукты и быт"),
    (r"ресторан|кафе|фастфуд|столовая|вак.?бэлеш", "Кафе и рестораны"),
    (r"такси|бла.?бла|транспорт|обществен|местн|платн(ая|ые)?.?дорог|^от$|^то$|то карта|\bот\b|\bто\b", "Транспорт"),
    (r"заправк|мойк|автоуслуг|автосалон", "Авто"),
    (
        r"аптек|врач|анализ|дерматолог|здоров|тонометр|химчист|электроэпил|спа.?девич|красот|бьюти|золот.?яблок|подружк|стрижк|ателье|ирригатор",
        "Здоровье и красота",
    ),
    (r"озон|вб\b|wildberries|маркетплейс|маркетплес|алиэкспресс|цифров|шкаф.?вб", "Маркетплейсы"),
    (r"одежд", "Одежда"),
    (r"жкх|связ|мегафон|подписк|уведомлен|т.?банк|сбер|сервер|платн.?канал|услуг.?банк|услуга.?т", "ЖКХ и подписки"),
    (r"налог|штраф|гос.?услуг|нотариус|страхов", "Налоги и обязательные"),
    (r"подар|цвет|открытк|кофе.?машин|подушк|лемана", "Подарки"),
    (r"развлеч|кино|футбол|прокат|велосипед|катамаран|сап|прогулк|аренд.?велосипед", "Развлечения"),
    (r"ремонт|мебель|морозил|фильтр.?для.?вод|техник|роутер", "Дом и техника"),
    (r"курс|образован", "Образование"),
    (r"спортзал|абонемент", "Спорт"),
    (r"фамилия", "Фамилия/документы"),
]


def eval_expr(expr: str) -> float | None:
    expr = str(expr).strip()
    if expr.startswith("="):
        expr = expr[1:]
    expr = expr.replace(" ", "")
    if not re.fullmatch(r"[\d\.\+\-\*/\(\)]+", expr):
        return None
    try:
        return float(eval(expr, {"__builtins__": {}}, {}))
    except Exception:
        return None


def cell_value(v) -> float | None:
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return float(v)
    if isinstance(v, str):
        s = v.strip()
        if not s:
            return None
        if s.startswith("="):
            if re.search(r"[A-Za-z]", s[1:]):
                return None
            return eval_expr(s)
        try:
            return float(s.replace(",", "."))
        except ValueError:
            return None
    return None


def is_total_label(s) -> bool:
    return isinstance(s, str) and "итого" in s.strip().lower()


def is_week_header(a, c):
    texts = []
    for x in (a, c):
        if isinstance(x, datetime):
            return True, x.strftime("%d.%m.%Y")
        if isinstance(x, str) and x.strip():
            texts.append(x.strip())
    joined = " ".join(texts)
    if re.search(r"\d{1,2}\.\d{1,2}", joined) and not is_total_label(joined):
        return True, joined
    return False, None


def normalize_cat(raw: str) -> str:
    s = re.sub(r"\s+", " ", raw.strip().lower())
    for pat, cat in CAT_RULES:
        if re.search(pat, s):
            return cat
    return "Другое"


def parse_week_period(label: str):
    m = re.search(r"(\d{1,2})\.(\d{1,2})(?:\.(\d{2,4}))?", label)
    if not m:
        return label, None, None
    d, mo, y = int(m.group(1)), int(m.group(2)), m.group(3)
    year = int(y) if y else 2026
    if year < 100:
        year += 2000
    start = date(year, mo, d)
    return label.strip(), start, f"{MONTHS_RU[mo]} {year}"


def parse_transactions(src_path: Path):
    wb = load_workbook(src_path, data_only=False)
    if "Лист2" not in wb.sheetnames:
        raise SystemExit("В файле нет листа «Лист2»")
    ws = wb["Лист2"]
    rows = list(ws.iter_rows(min_row=1, max_row=ws.max_row, max_col=7, values_only=True))

    transactions = []
    current_week = current_start = current_month = None
    person_left, person_right = "Я", "Диана"
    week_order = []

    for i, row in enumerate(rows, start=1):
        a, b, c, d, *_ = (list(row) + [None] * 7)[:7]
        is_h, _label = is_week_header(a, c)
        if is_h:
            if i == 1:
                current_week, current_start, current_month = parse_week_period(str(a))
                if isinstance(c, str) and c.strip():
                    person_right = c.strip()
                if current_week not in week_order:
                    week_order.append(current_week)
                continue
            week_src = a if (isinstance(a, str) and re.search(r"\d", str(a))) or isinstance(a, datetime) else c
            if isinstance(week_src, datetime):
                week_src = week_src.strftime("%d.%m.%Y")
            ws_label = str(week_src)
            if "13.07" in ws_label and "19.08" in ws_label:
                ws_label = ws_label.replace("19.08", "19.07")
            current_week, current_start, current_month = parse_week_period(ws_label)
            if current_week not in week_order:
                week_order.append(current_week)
            continue

        if is_total_label(a) or is_total_label(c):
            continue
        if current_week is None:
            continue

        if isinstance(a, str) and a.strip() and not is_total_label(a):
            val = cell_value(b)
            if val is not None and abs(val) > 1e-9:
                transactions.append(
                    {
                        "week": current_week,
                        "date": current_start,
                        "month": current_month,
                        "person": person_left,
                        "raw": a.strip(),
                        "category": normalize_cat(a),
                        "amount": round(val, 2),
                    }
                )
        if isinstance(c, str) and c.strip() and not is_total_label(c):
            val = cell_value(d)
            if val is not None and abs(val) > 1e-9:
                transactions.append(
                    {
                        "week": current_week,
                        "date": current_start,
                        "month": current_month,
                        "person": person_right,
                        "raw": c.strip(),
                        "category": normalize_cat(c),
                        "amount": round(val, 2),
                    }
                )

    transactions.sort(key=lambda t: (t["date"] or date(2099, 1, 1), t["person"], t["category"]))
    return transactions, person_left, person_right, week_order


def build_workbook(transactions, person_left, person_right, week_order, out_xlsx: Path, out_csv: Path):
    categories = list(CATEGORIES)
    for t in transactions:
        if t["category"] not in categories:
            categories.append(t["category"])

    month_first = {}
    for t in transactions:
        if t["month"] and t["date"]:
            month_first.setdefault(t["month"], t["date"])
    months_order = sorted(month_first.keys(), key=lambda m: month_first[m])

    title_font = Font(name="Calibri", size=18, bold=True, color="1F4E79")
    header_font = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
    section_font = Font(name="Calibri", size=13, bold=True, color="1F4E79")
    kpi_font = Font(name="Calibri", size=22, bold=True, color="1F4E79")
    kpi_label = Font(name="Calibri", size=10, color="666666")
    normal = Font(name="Calibri", size=11)
    money_format = '#,##0.00 ₽'
    pct_format = "0.0%"
    thin = Border(
        left=Side(style="thin", color="D9D9D9"),
        right=Side(style="thin", color="D9D9D9"),
        top=Side(style="thin", color="D9D9D9"),
        bottom=Side(style="thin", color="D9D9D9"),
    )
    header_fill = PatternFill("solid", fgColor="1F4E79")
    alt_fill = PatternFill("solid", fgColor="EAF1F8")
    kpi_fill = PatternFill("solid", fgColor="F2F7FB")
    orange_fill = PatternFill("solid", fgColor="FFF2CC")
    red_soft = PatternFill("solid", fgColor="FCE4D6")
    total_fill = PatternFill("solid", fgColor="D6E3F0")

    def style_header_row(ws, row, start_col, end_col):
        for col in range(start_col, end_col + 1):
            cell = ws.cell(row=row, column=col)
            cell.font = header_font
            cell.fill = header_fill
            cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
            cell.border = thin

    def money_cell(cell):
        cell.number_format = money_format
        cell.border = thin
        cell.alignment = Alignment(horizontal="right")

    wb = Workbook()

    # Инструкция
    ws0 = wb.active
    ws0.title = "Инструкция"
    ws0["B2"] = "Семейный бюджет — сводная таблица"
    ws0["B2"].font = title_font
    ws0["B3"] = "Собрано из недельных записей листа «Лист2»"
    ws0["B3"].font = Font(name="Calibri", size=11, italic=True, color="666666")
    ws0["B5"] = "Как пользоваться"
    ws0["B5"].font = section_font
    instructions = [
        ("Операции", "Все траты в едином формате. Добавляйте новые строки — сводки обновятся."),
        ("Сводка", "KPI, структура по категориям, месяцы, топ трат. Формулы SUMIF/SUMIFS."),
        ("По категориям", "Матрица категория × месяц."),
        ("По неделям", "Недельные итоги по каждому человеку и вместе."),
        ("Справочник", "Категории и имена. Категорию в «Операциях» лучше брать отсюда."),
    ]
    for i, (name, desc) in enumerate(instructions):
        r = 6 + i
        ws0.cell(row=r, column=2, value=name).font = Font(name="Calibri", size=11, bold=True, color="1F4E79")
        ws0.cell(row=r, column=3, value=desc).font = normal
        ws0.merge_cells(start_row=r, start_column=3, end_row=r, end_column=6)
    ws0.column_dimensions["B"].width = 18
    ws0.column_dimensions["C"].width = 70

    # Операции
    ws_op = wb.create_sheet("Операции")
    headers = ["№", "Дата недели", "Неделя", "Месяц", "Кто", "Исходная статья", "Категория", "Сумма"]
    for col, h in enumerate(headers, 1):
        ws_op.cell(row=1, column=col, value=h)
    style_header_row(ws_op, 1, 1, 8)
    ws_op.freeze_panes = "A2"
    ws_op.auto_filter.ref = f"A1:H{len(transactions) + 1}"

    for i, t in enumerate(transactions, 1):
        row = i + 1
        ws_op.cell(row=row, column=1, value=i).border = thin
        cdate = ws_op.cell(row=row, column=2, value=t["date"])
        cdate.number_format = "DD.MM.YYYY"
        cdate.border = thin
        ws_op.cell(row=row, column=3, value=t["week"]).border = thin
        ws_op.cell(row=row, column=4, value=t["month"]).border = thin
        ws_op.cell(row=row, column=5, value=t["person"]).border = thin
        ws_op.cell(row=row, column=6, value=t["raw"]).border = thin
        ws_op.cell(row=row, column=7, value=t["category"]).border = thin
        amt = ws_op.cell(row=row, column=8, value=t["amount"])
        money_cell(amt)
        if i % 2 == 0:
            for col in range(1, 9):
                ws_op.cell(row=row, column=col).fill = alt_fill

    last_op = len(transactions) + 1
    total_row = last_op + 1
    ws_op.cell(row=total_row, column=6, value="ИТОГО").font = Font(bold=True)
    ws_op.cell(row=total_row, column=8, value=f"=SUM(H2:H{last_op})")
    money_cell(ws_op.cell(row=total_row, column=8))
    ws_op.cell(row=total_row, column=8).font = Font(bold=True)
    ws_op.cell(row=total_row, column=8).fill = total_fill
    for i, w in enumerate([6, 14, 28, 14, 10, 28, 22, 14], 1):
        ws_op.column_dimensions[get_column_letter(i)].width = w

    # Справочник
    ws_ref = wb.create_sheet("Справочник")
    ws_ref["A1"] = "Категории"
    ws_ref["A1"].font = section_font
    ws_ref["A2"] = "Категория"
    ws_ref["B2"] = "Примеры исходных статей"
    style_header_row(ws_ref, 2, 1, 2)
    examples = defaultdict(set)
    for t in transactions:
        examples[t["category"]].add(t["raw"])
    for i, cat in enumerate(categories, 1):
        ws_ref.cell(row=2 + i, column=1, value=cat).border = thin
        ws_ref.cell(row=2 + i, column=2, value=", ".join(sorted(examples.get(cat, []))[:8])).border = thin
    ws_ref.column_dimensions["A"].width = 24
    ws_ref.column_dimensions["B"].width = 80
    ws_ref["D1"] = "Люди"
    ws_ref["D1"].font = section_font
    ws_ref["D2"] = "Имя"
    style_header_row(ws_ref, 2, 4, 4)
    ws_ref["D3"] = person_left
    ws_ref["D4"] = person_right
    ws_ref["D3"].border = thin
    ws_ref["D4"].border = thin
    ws_ref["F1"] = "Месяцы"
    ws_ref["F1"].font = section_font
    ws_ref["F2"] = "Месяц"
    style_header_row(ws_ref, 2, 6, 6)
    for i, m in enumerate(months_order, 1):
        ws_ref.cell(row=2 + i, column=6, value=m).border = thin

    # Сводка
    ws_s = wb.create_sheet("Сводка", 1)
    ws_s["B2"] = "Сводка семейного бюджета"
    ws_s["B2"].font = title_font
    ws_s["B3"] = (
        f'Период: {transactions[0]["date"].strftime("%d.%m.%Y")} — '
        f'{transactions[-1]["date"].strftime("%d.%m.%Y")} · операций: {len(transactions)}'
    )
    ws_s["B3"].font = Font(name="Calibri", size=11, italic=True, color="666666")

    ws_s["B5"] = "Всего расходов"
    ws_s["B5"].font = kpi_label
    ws_s["B6"] = f"=SUM(Операции!H2:H{last_op})"
    ws_s["B6"].font = kpi_font
    money_cell(ws_s["B6"])
    ws_s["B6"].fill = kpi_fill

    ws_s["D5"] = f"Расходы: {person_left}"
    ws_s["D5"].font = kpi_label
    ws_s["D6"] = f"=SUMIF(Операции!E2:E{last_op},Справочник!D3,Операции!H2:H{last_op})"
    ws_s["D6"].font = kpi_font
    money_cell(ws_s["D6"])
    ws_s["D6"].fill = kpi_fill

    ws_s["F5"] = f"Расходы: {person_right}"
    ws_s["F5"].font = kpi_label
    ws_s["F6"] = f"=SUMIF(Операции!E2:E{last_op},Справочник!D4,Операции!H2:H{last_op})"
    ws_s["F6"].font = kpi_font
    money_cell(ws_s["F6"])
    ws_s["F6"].fill = kpi_fill

    ws_s["H5"] = "Среднее за неделю"
    ws_s["H5"].font = kpi_label
    ws_s["H6"] = f"=B6/{max(len(week_order), 1)}"
    ws_s["H6"].font = kpi_font
    money_cell(ws_s["H6"])
    ws_s["H6"].fill = kpi_fill

    ws_s["J5"] = "Недель"
    ws_s["J5"].font = kpi_label
    ws_s["J6"] = len(week_order)
    ws_s["J6"].font = kpi_font
    ws_s["J6"].fill = kpi_fill
    ws_s["J6"].border = thin

    ws_s["B8"] = "Структура расходов по категориям"
    ws_s["B8"].font = section_font
    for col, h in enumerate(["Категория", "Сумма", "Доля", person_left, person_right, "Среднее / нед"], 2):
        ws_s.cell(row=9, column=col, value=h)
    style_header_row(ws_s, 9, 2, 7)

    cat_start = 10
    for i, cat in enumerate(categories):
        row = cat_start + i
        ws_s.cell(row=row, column=2, value=cat).border = thin
        money_cell(ws_s.cell(row=row, column=3, value=f"=SUMIF(Операции!$G$2:$G${last_op},B{row},Операции!$H$2:$H${last_op})"))
        cell = ws_s.cell(row=row, column=4)
        cell.number_format = pct_format
        cell.border = thin
        money_cell(
            ws_s.cell(
                row=row,
                column=5,
                value=f"=SUMIFS(Операции!$H$2:$H${last_op},Операции!$G$2:$G${last_op},B{row},Операции!$E$2:$E${last_op},Справочник!$D$3)",
            )
        )
        money_cell(
            ws_s.cell(
                row=row,
                column=6,
                value=f"=SUMIFS(Операции!$H$2:$H${last_op},Операции!$G$2:$G${last_op},B{row},Операции!$E$2:$E${last_op},Справочник!$D$4)",
            )
        )
        money_cell(ws_s.cell(row=row, column=7, value=f"=C{row}/$J$6"))
        if i % 2 == 1:
            for col in range(2, 8):
                ws_s.cell(row=row, column=col).fill = alt_fill

    cat_end = cat_start + len(categories) - 1
    total_cat_row = cat_end + 1
    for i in range(len(categories)):
        row = cat_start + i
        ws_s.cell(row=row, column=4).value = f"=IF($C${total_cat_row}=0,0,C{row}/$C${total_cat_row})"

    ws_s.cell(row=total_cat_row, column=2, value="ИТОГО").font = Font(bold=True)
    ws_s.cell(row=total_cat_row, column=2).fill = total_fill
    for col, formula in [
        (3, f"=SUM(C{cat_start}:C{cat_end})"),
        (4, f"=SUM(D{cat_start}:D{cat_end})"),
        (5, f"=SUM(E{cat_start}:E{cat_end})"),
        (6, f"=SUM(F{cat_start}:F{cat_end})"),
        (7, f"=SUM(G{cat_start}:G{cat_end})"),
    ]:
        cell = ws_s.cell(row=total_cat_row, column=col, value=formula)
        cell.font = Font(bold=True)
        cell.fill = total_fill
        if col == 4:
            cell.number_format = pct_format
            cell.border = thin
        else:
            money_cell(cell)
            cell.fill = total_fill

    month_block_row = total_cat_row + 3
    ws_s.cell(row=month_block_row, column=2, value="Расходы по месяцам").font = section_font
    for col, h in enumerate(["Месяц", "Сумма", "Доля", person_left, person_right, "Δ к пред. месяцу"], 2):
        ws_s.cell(row=month_block_row + 1, column=col, value=h)
    style_header_row(ws_s, month_block_row + 1, 2, 7)

    m_start = month_block_row + 2
    for i, m in enumerate(months_order):
        row = m_start + i
        ws_s.cell(row=row, column=2, value=m).border = thin
        money_cell(ws_s.cell(row=row, column=3, value=f"=SUMIF(Операции!$D$2:$D${last_op},B{row},Операции!$H$2:$H${last_op})"))
        cell = ws_s.cell(row=row, column=4)
        cell.number_format = pct_format
        cell.border = thin
        money_cell(
            ws_s.cell(
                row=row,
                column=5,
                value=f"=SUMIFS(Операции!$H$2:$H${last_op},Операции!$D$2:$D${last_op},B{row},Операции!$E$2:$E${last_op},Справочник!$D$3)",
            )
        )
        money_cell(
            ws_s.cell(
                row=row,
                column=6,
                value=f"=SUMIFS(Операции!$H$2:$H${last_op},Операции!$D$2:$D${last_op},B{row},Операции!$E$2:$E${last_op},Справочник!$D$4)",
            )
        )
        if i == 0:
            cell = ws_s.cell(row=row, column=7, value="—")
            cell.border = thin
            cell.alignment = Alignment(horizontal="center")
        else:
            money_cell(ws_s.cell(row=row, column=7, value=f"=C{row}-C{row-1}"))

    m_end = m_start + len(months_order) - 1
    m_total = m_end + 1
    for i in range(len(months_order)):
        row = m_start + i
        ws_s.cell(row=row, column=4).value = f"=IF($C${m_total}=0,0,C{row}/$C${m_total})"

    ws_s.cell(row=m_total, column=2, value="ИТОГО").font = Font(bold=True)
    ws_s.cell(row=m_total, column=2).fill = total_fill
    for col, formula in [
        (3, f"=SUM(C{m_start}:C{m_end})"),
        (4, f"=SUM(D{m_start}:D{m_end})"),
        (5, f"=SUM(E{m_start}:E{m_end})"),
        (6, f"=SUM(F{m_start}:F{m_end})"),
    ]:
        cell = ws_s.cell(row=m_total, column=col, value=formula)
        cell.font = Font(bold=True)
        cell.fill = total_fill
        if col == 4:
            cell.number_format = pct_format
            cell.border = thin
        else:
            money_cell(cell)
            cell.fill = total_fill

    top_row = m_total + 3
    ws_s.cell(row=top_row, column=2, value="Топ-15 крупных трат").font = section_font
    for col, h in enumerate(["Неделя", "Кто", "Статья", "Категория", "Сумма"], 2):
        ws_s.cell(row=top_row + 1, column=col, value=h)
    style_header_row(ws_s, top_row + 1, 2, 6)
    for i, t in enumerate(sorted(transactions, key=lambda x: -x["amount"])[:15]):
        row = top_row + 2 + i
        ws_s.cell(row=row, column=2, value=t["week"]).border = thin
        ws_s.cell(row=row, column=3, value=t["person"]).border = thin
        ws_s.cell(row=row, column=4, value=t["raw"]).border = thin
        ws_s.cell(row=row, column=5, value=t["category"]).border = thin
        cell = ws_s.cell(row=row, column=6, value=t["amount"])
        money_cell(cell)
        if t["amount"] >= 15000:
            cell.fill = red_soft
        elif t["amount"] >= 8000:
            cell.fill = orange_fill

    for i, cat in enumerate(categories):
        ws_s.cell(row=9 + i, column=12, value=f"=B{cat_start + i}")
        money_cell(ws_s.cell(row=9 + i, column=13, value=f"=C{cat_start + i}"))
    ws_s.cell(row=8, column=12, value="Категория")
    ws_s.cell(row=8, column=13, value="Сумма")
    pie = PieChart()
    pie.title = "Структура расходов"
    labels = Reference(ws_s, min_col=12, min_row=9, max_row=8 + len(categories))
    data = Reference(ws_s, min_col=13, min_row=8, max_row=8 + len(categories))
    pie.add_data(data, titles_from_data=True)
    pie.set_categories(labels)
    pie.dataLabels = DataLabelList()
    pie.dataLabels.showPercent = True
    pie.width = 16
    pie.height = 10
    ws_s.add_chart(pie, "I8")
    ws_s.column_dimensions["L"].hidden = True
    ws_s.column_dimensions["M"].hidden = True
    for col, w in [("A", 3), ("B", 22), ("C", 14), ("D", 12), ("E", 12), ("F", 12), ("G", 14), ("H", 14), ("I", 12), ("J", 10)]:
        ws_s.column_dimensions[col].width = w

    # По категориям
    ws_m = wb.create_sheet("По категориям")
    ws_m["A1"] = "Категории × месяцы"
    ws_m["A1"].font = title_font
    ws_m.cell(row=4, column=1, value="Категория")
    style_header_row(ws_m, 4, 1, 1)
    for j, m in enumerate(months_order):
        cell = ws_m.cell(row=4, column=2 + j, value=m)
        cell.font = header_font
        cell.fill = header_fill
        cell.border = thin
    tot_col = 2 + len(months_order)
    share_col = tot_col + 1
    ws_m.cell(row=4, column=tot_col, value="Итого").font = header_font
    ws_m.cell(row=4, column=tot_col).fill = header_fill
    ws_m.cell(row=4, column=tot_col).border = thin
    ws_m.cell(row=4, column=share_col, value="Доля").font = header_font
    ws_m.cell(row=4, column=share_col).fill = header_fill
    ws_m.cell(row=4, column=share_col).border = thin

    for i, cat in enumerate(categories):
        row = 5 + i
        ws_m.cell(row=row, column=1, value=cat).border = thin
        for j in range(len(months_order)):
            col = 2 + j
            formula = (
                f"=SUMIFS(Операции!$H$2:$H${last_op},Операции!$G$2:$G${last_op},$A{row},"
                f"Операции!$D$2:$D${last_op},{get_column_letter(col)}$4)"
            )
            money_cell(ws_m.cell(row=row, column=col, value=formula))
        money_cell(ws_m.cell(row=row, column=tot_col, value=f"=SUM(B{row}:{get_column_letter(1 + len(months_order))}{row})"))
        ws_m.cell(row=row, column=tot_col).fill = total_fill

    grand_row = 5 + len(categories)
    for i in range(len(categories)):
        row = 5 + i
        cell = ws_m.cell(
            row=row,
            column=share_col,
            value=f"=IF(${get_column_letter(tot_col)}${grand_row}=0,0,{get_column_letter(tot_col)}{row}/${get_column_letter(tot_col)}${grand_row})",
        )
        cell.number_format = pct_format
        cell.border = thin

    ws_m.cell(row=grand_row, column=1, value="ИТОГО").font = Font(bold=True)
    ws_m.cell(row=grand_row, column=1).fill = total_fill
    for j in range(len(months_order)):
        col = 2 + j
        cell = ws_m.cell(row=grand_row, column=col, value=f"=SUM({get_column_letter(col)}5:{get_column_letter(col)}{grand_row - 1})")
        money_cell(cell)
        cell.font = Font(bold=True)
        cell.fill = total_fill
    cell = ws_m.cell(
        row=grand_row,
        column=tot_col,
        value=f"=SUM({get_column_letter(tot_col)}5:{get_column_letter(tot_col)}{grand_row - 1})",
    )
    money_cell(cell)
    cell.font = Font(bold=True)
    cell.fill = total_fill
    cell = ws_m.cell(
        row=grand_row,
        column=share_col,
        value=f"=SUM({get_column_letter(share_col)}5:{get_column_letter(share_col)}{grand_row - 1})",
    )
    cell.number_format = pct_format
    cell.font = Font(bold=True)
    cell.fill = total_fill
    cell.border = thin
    ws_m.column_dimensions["A"].width = 24
    for j in range(len(months_order) + 2):
        ws_m.column_dimensions[get_column_letter(2 + j)].width = 14
    ws_m.freeze_panes = "B5"
    ws_m.conditional_formatting.add(
        f"B5:{get_column_letter(1 + len(months_order))}{grand_row - 1}",
        ColorScaleRule(
            start_type="min",
            start_color="FFFFFF",
            mid_type="percentile",
            mid_value=50,
            mid_color="BDD7EE",
            end_type="max",
            end_color="1F4E79",
        ),
    )

    # По неделям
    ws_w = wb.create_sheet("По неделям")
    ws_w["A1"] = "Сводка по неделям"
    ws_w["A1"].font = title_font
    for col, h in enumerate(["№", "Дата начала", "Неделя", "Месяц", person_left, person_right, "Вместе", "Доля от всего"], 1):
        ws_w.cell(row=4, column=col, value=h)
    style_header_row(ws_w, 4, 1, 8)

    week_meta = OrderedDict()
    for t in transactions:
        if t["week"] not in week_meta:
            week_meta[t["week"]] = (t["date"], t["month"])

    for i, (week, (dt, month)) in enumerate(week_meta.items(), 1):
        row = 4 + i
        ws_w.cell(row=row, column=1, value=i).border = thin
        c = ws_w.cell(row=row, column=2, value=dt)
        c.number_format = "DD.MM.YYYY"
        c.border = thin
        ws_w.cell(row=row, column=3, value=week).border = thin
        ws_w.cell(row=row, column=4, value=month).border = thin
        money_cell(
            ws_w.cell(
                row=row,
                column=5,
                value=f"=SUMIFS(Операции!$H$2:$H${last_op},Операции!$C$2:$C${last_op},$C{row},Операции!$E$2:$E${last_op},Справочник!$D$3)",
            )
        )
        money_cell(
            ws_w.cell(
                row=row,
                column=6,
                value=f"=SUMIFS(Операции!$H$2:$H${last_op},Операции!$C$2:$C${last_op},$C{row},Операции!$E$2:$E${last_op},Справочник!$D$4)",
            )
        )
        money_cell(ws_w.cell(row=row, column=7, value=f"=E{row}+F{row}"))
        cell = ws_w.cell(row=row, column=8)
        cell.number_format = pct_format
        cell.border = thin

    w_end = 4 + len(week_meta)
    w_total = w_end + 1
    for i in range(len(week_meta)):
        row = 5 + i
        ws_w.cell(row=row, column=8).value = f"=IF($G${w_total}=0,0,G{row}/$G${w_total})"

    ws_w.cell(row=w_total, column=3, value="ИТОГО").font = Font(bold=True)
    for col, formula in [
        (5, f"=SUM(E5:E{w_end})"),
        (6, f"=SUM(F5:F{w_end})"),
        (7, f"=SUM(G5:G{w_end})"),
        (8, f"=SUM(H5:H{w_end})"),
    ]:
        cell = ws_w.cell(row=w_total, column=col, value=formula)
        cell.font = Font(bold=True)
        cell.fill = total_fill
        if col == 8:
            cell.number_format = pct_format
            cell.border = thin
        else:
            money_cell(cell)
            cell.fill = total_fill

    bar = BarChart()
    bar.type = "col"
    bar.title = "Расходы по неделям"
    data = Reference(ws_w, min_col=7, min_row=4, max_row=w_end)
    cats = Reference(ws_w, min_col=2, min_row=5, max_row=w_end)
    bar.add_data(data, titles_from_data=True)
    bar.set_categories(cats)
    bar.width = 18
    bar.height = 10
    ws_w.add_chart(bar, "A" + str(w_total + 3))
    for col, w in enumerate([5, 12, 28, 14, 14, 14, 14, 12], 1):
        ws_w.column_dimensions[get_column_letter(col)].width = w
    ws_w.freeze_panes = "A5"

    order = ["Инструкция", "Сводка", "Операции", "По категориям", "По неделям", "Справочник"]
    for i, name in enumerate(order):
        wb.move_sheet(name, offset=i - wb.sheetnames.index(name))

    out_xlsx.parent.mkdir(parents=True, exist_ok=True)
    wb.save(out_xlsx)

    with out_csv.open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.writer(f, delimiter=";")
        writer.writerow(["№", "Дата недели", "Неделя", "Месяц", "Кто", "Исходная статья", "Категория", "Сумма"])
        for i, t in enumerate(transactions, 1):
            writer.writerow(
                [
                    i,
                    t["date"].isoformat() if t["date"] else "",
                    t["week"],
                    t["month"],
                    t["person"],
                    t["raw"],
                    t["category"],
                    f"{t['amount']:.2f}".replace(".", ","),
                ]
            )

    return len(transactions), sum(t["amount"] for t in transactions)


def main():
    parser = argparse.ArgumentParser(description="Сборка сводной таблицы семейного бюджета")
    parser.add_argument(
        "--source",
        default="/tmp/budget.xlsx",
        help="Путь к xlsx-экспорту Google Sheets",
    )
    parser.add_argument(
        "--outdir",
        default=str(Path(__file__).resolve().parent),
        help="Папка для результата",
    )
    args = parser.parse_args()
    src = Path(args.source)
    outdir = Path(args.outdir)
    transactions, person_left, person_right, week_order = parse_transactions(src)
    n, total = build_workbook(
        transactions,
        person_left,
        person_right,
        week_order,
        outdir / "Семейный_бюджет_сводка.xlsx",
        outdir / "операции.csv",
    )
    print(f"OK: {n} операций, итого {total:,.2f} ₽ → {outdir}")


if __name__ == "__main__":
    main()

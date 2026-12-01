# -*- coding: utf-8 -*-
"""Тесты двойного формата штрафа и якоря окраски (Задача №9, v0.12.0).

fmt_fine — двойной формат «N мин · H ч [M мин]» (Приложение Б.1 паспорта);
compute_color_anchor — якорь единой шкалы max(floor, P95 nearest-rank)
(Приложение Б.2, DECISIONS 25) с негативными проверками: выброс не задаёт
якорь, пустое окно -> floor; fine_gain в build_chart_data — прирост/сгорание
штрафа за вечер; рендер payload color_anchor и data-fine-разметки.
"""

import math
import re
import sqlite3
from datetime import date, timedelta

import app as app_module
from core import MAX_BURN_PER_DAY, compute_state

TODAY = date(2026, 11, 22)   # явная today для якоря (даты не от часов сервера)
W = app_module.COLOR_WINDOW_DAYS


def _rec(days_ago, fine):
    """Запись state: вечер TODAY - days_ago (level 0) со штрафом fine."""
    return {"input_day": (TODAY - timedelta(days=days_ago)).isoformat(),
            "input_bedtime": "23:00", "level": 0, "fine_after": fine}


def test_fmt_fine_cases():
    """Двойной формат: все кейсы §2.8.1 паспорта (units v2: «м» в паре ч/м)."""
    cases = [(0, "0 мин"), (45, "45 мин"), (59, "59 мин"), (60, "60 мин · 1 ч"),
             (120, "120 мин · 2 ч"), (2676, "2676 мин · 44 ч 36 м"),
             (3639, "3639 мин · 60 ч 39 м")]
    for m, expected in cases:
        assert app_module.fmt_fine(m) == expected


def test_fmt_fine_parts_cases():
    """fmt_fine_parts (§2.8.2): строка 1 «N мин», hm пуст при m < 60."""
    cases = [(0, ("0 мин", "")), (45, ("45 мин", "")), (60, ("60 мин", "1 ч")),
             (120, ("120 мин", "2 ч")), (2676, ("2676 мин", "44 ч 36 м"))]
    for m, expected in cases:
        parts = app_module.fmt_fine_parts(m)
        assert (parts["min"], parts["hm"]) == expected


def _seed_history(db_path, count=25):
    """Наполняет временную БД count вечерними записями (23:30, без cap)."""
    conn = sqlite3.connect(db_path)
    try:
        conn.executemany(
            "INSERT INTO sleep_entries (day, bedtime) VALUES (?, ?)",
            [("2026-10-%02d" % d, "23:30") for d in range(1, count + 1)])
        conn.commit()
    finally:
        conn.close()


def test_index_show_count_default_and_invalid(app_client, empty_db):
    """Порция истории (§2.8.3, Б.2): отсутствие/мусор/0 -> HISTORY_STEP."""
    _seed_history(empty_db)
    for query in ("", "?show_count=abc", "?show_count=0"):
        html = app_client.get("/" + query).get_data(as_text=True)
        assert html.count('data-fine="') == app_module.HISTORY_STEP


def test_index_show_count_explicit_and_all(app_client, empty_db):
    """show_count=20 -> 20 строк; show_all=1 -> все 25, ссылка «еще» скрыта."""
    _seed_history(empty_db)
    html = app_client.get("/?show_count=20").get_data(as_text=True)
    assert html.count('data-fine="') == 20
    html = app_client.get("/?show_all=1").get_data(as_text=True)
    assert html.count('data-fine="') == 25
    assert "?show_count=" not in html


def test_index_renders_pagination_links_and_fine_parts(app_client, empty_db):
    """GET / (§2.9.1): обе кнопки в .more-bar, data-fine-min/-hm, pointsToggle."""
    _seed_history(empty_db)
    html = app_client.get("/").get_data(as_text=True)
    assert 'href="?show_count=20"' in html      # 10 + HISTORY_STEP
    assert "Показать еще 10" in html
    assert 'href="?show_all=1"' in html
    assert 'class="more-bar"' in html           # разметка Б.1 (кнопки в баре)
    assert " · <a" not in html                  # разделителя « · » больше нет
    assert 'data-fine-min="' in html            # карточка «Текущий штраф», стр. 1
    assert 'data-fine-hm="' in html             # строка 2 (приглушённая)
    assert 'id="pointsToggle"' in html          # переключатель «Точки»
    # data-fine в ячейках истории сохранён (полный формат одной строкой)
    assert html.count('data-fine="') == app_module.HISTORY_STEP


def test_index_renders_cap_info_only_for_capped(app_client, empty_db):
    """ⓘ у «(cap)» (§2.9.2): только у capped-записи, без нативного title.

    22:00 при штрафе 150 (delta -60 < MAX, сгорает часть, не до нуля) —
    uncapped; 20:00 при штрафе 90 (delta -180 > MAX) — capped.
    """
    app_client.post("/save", data={"day": "2026-10-20", "bedtime": "01:30"})
    app_client.post("/save", data={"day": "2026-10-21", "bedtime": "22:00"})
    app_client.post("/save", data={"day": "2026-10-22", "bedtime": "20:00"})
    html = app_client.get("/").get_data(as_text=True)
    assert html.count('class="cap-info"') == 1, "cap-info не у одной записи"
    assert "(cap)" in html
    assert "не больше %d минут" % MAX_BURN_PER_DAY in html
    assert 'title="Сгорание' not in html        # дублирующий тултип убран


def test_index_renders_night_badge_with_tooltip(app_client, empty_db):
    """Тег «ночь» (§2.9.3): data-tip только у level-1, у level-0 badge нет.

    Записи вставляются напрямую в БД: 01:30 (ночь вечера 10-19) и 23:30
    (вечер 10-19) — один вечер, через /save правило «один отбой на вечер»
    заменило бы одну записи другой.
    """
    conn = sqlite3.connect(empty_db)
    try:
        conn.executemany(
            "INSERT INTO sleep_entries (day, bedtime) VALUES (?, ?)",
            [("2026-10-20", "01:30"),   # ночь вечера 10-19 (level 1)
             ("2026-10-19", "23:30")])  # вечер 10-19 (level 0)
        conn.commit()
    finally:
        conn.close()
    html = app_client.get("/").get_data(as_text=True)
    assert 'class="badge-night"' in html
    assert 'data-tip="Отбой после полуночи' in html
    assert html.count('class="badge-night"') == 1, "badge не у одной записи"


def test_fragment_returns_only_new_rows(app_client, empty_db):
    """Fragment-режим (§2.4.1): ровно НОВЫЕ строки, не полная страница.

    25 записей, показано 10, клик «еще 10»: GET /?fragment=1&show_count=20
    &shown=10 -> state[5:15] reversed — 10 строк, которых не было.
    """
    _seed_history(empty_db)
    html = app_client.get(
        "/?fragment=1&show_count=20&shown=10").get_data(as_text=True)
    assert html.count('data-fine="') == 10, "fragment отдал не 10 строк"
    assert "<!DOCTYPE" not in html              # это не полная страница
    assert "Показать" not in html               # блока подгрузки нет
    assert 'data-fine-min' not in html          # карточек нет


def test_fragment_shown_zero_boundary(app_client, empty_db):
    """Граница shown=0 (§2.4.2): последние show_count строк; мусор -> то же.

    state[-n:-0] был бы пуст — срез строится положительными индексами;
    shown не коэрсится через _show_count: 0 легален («ничего не показано»).
    """
    _seed_history(empty_db)
    html = app_client.get(
        "/?fragment=1&show_count=10&shown=0").get_data(as_text=True)
    assert html.count('data-fine="') == 10
    html = app_client.get(
        "/?fragment=1&show_count=10&shown=abc").get_data(as_text=True)
    assert html.count('data-fine="') == 10


def test_fragment_shown_at_or_beyond_count_empty(app_client, empty_db):
    """shown >= show_count (§2.4.3): новых строк нет — пустой fragment."""
    _seed_history(empty_db)
    html = app_client.get(
        "/?fragment=1&show_count=10&shown=10").get_data(as_text=True)
    assert 'data-fine="' not in html


def test_index_more_bar_data_attributes(app_client, empty_db):
    """data-атрибуты .more-bar (§2.4.4): JS читает shown/total/step."""
    _seed_history(empty_db)
    html = app_client.get("/").get_data(as_text=True)
    assert 'data-shown="10"' in html
    assert 'data-total="25"' in html
    assert 'data-step="10"' in html


def test_anchor_empty_state_returns_floor():
    """Пустой state -> floor."""
    assert app_module.compute_color_anchor([], today=TODAY) \
        == app_module.COLOR_FLOOR_MIN


def test_anchor_all_zero_fines_return_floor():
    """Все штрафы окна 0 -> floor (P95 = 0, max с floor)."""
    state = [_rec(i, 0) for i in range(10)]
    assert app_module.compute_color_anchor(state, today=TODAY) \
        == app_module.COLOR_FLOOR_MIN


def test_anchor_ignores_records_outside_window():
    """Записи старше окна исключаются; пустое окно -> floor (не рекорд)."""
    state = [_rec(W + 5, 5000), _rec(W + 1, 3000)]
    assert app_module.compute_color_anchor(state, today=TODAY) \
        == app_module.COLOR_FLOOR_MIN


def test_anchor_window_boundary_inclusive():
    """Граница окна: today-(W-1) включается, today-W — нет."""
    in_window = [_rec(W - 1, 400)]
    assert app_module.compute_color_anchor(in_window, today=TODAY) == 400
    out_of_window = [_rec(W, 400)]
    assert app_module.compute_color_anchor(out_of_window, today=TODAY) \
        == app_module.COLOR_FLOOR_MIN


def test_anchor_p95_nearest_rank_no_outlier():
    """P95 nearest-rank: 21 запись (0x11 + 60..600) -> якорь 540 (§2.8.2)."""
    state = [_rec(i, 0) for i in range(11)]
    for i, v in enumerate([60, 120, 180, 240, 300, 360, 420, 480, 540, 600]):
        state.append(_rec(20 + i, v))
    assert len(state) == 21
    expected = state[math.ceil(0.95 * 21) - 1]["fine_after"]
    assert expected == 540
    assert app_module.compute_color_anchor(state, today=TODAY) == 540


def test_anchor_outlier_record_ignored():
    """Негативная проверка якоря: единичный рекорд 3639 НЕ задаёт якорь."""
    state = [_rec(i, 0) for i in range(11)]
    for i, v in enumerate([60, 120, 180, 240, 300, 360, 420, 480, 540, 600]):
        state.append(_rec(20 + i, v))
    state.append(_rec(0, 3639))              # выброс в окне
    assert app_module.compute_color_anchor(state, today=TODAY) == 600
    assert app_module.compute_color_anchor(state, today=TODAY) != 3639


def test_anchor_night_record_uses_effective_evening():
    """Ночная запись относится к предыдущему вечеру — как в build_chart_data.

    Запись 2026-11-23 01:30 (level 1) — вечер 2026-11-22 = TODAY: попадает
    в окно; по календарной дате input_day была бы «в будущем» и отпала.
    """
    state = [{"input_day": "2026-11-23", "input_bedtime": "01:30",
              "level": 1, "fine_after": 400}]
    assert app_module.compute_color_anchor(state, today=TODAY) == 400


def test_fine_gain_late_evening():
    """Вечер с опозданием: fine_gain == delta > 0."""
    state = compute_state([{"day": "2026-10-20", "bedtime": "23:30"}])
    data = app_module.build_chart_data(state)
    assert data[0]["delta"] == 30
    assert data[0]["fine_gain"] == data[0]["delta"] > 0


def test_fine_gain_burn_capped_minus_max():
    """Граница лимита (§2.8.5): |delta| == MAX_BURN_PER_DAY -> gain = -max."""
    entries = [
        {"day": "2026-10-20", "bedtime": "01:30"},   # ночь вечера 10-19: +150
        {"day": "2026-10-20", "bedtime": "21:00"},   # delta -120, сгорает 120
    ]
    state = compute_state(entries)
    row = [r for r in state if r["day"] == "2026-10-20"
           and r["input_bedtime"] == "21:00"][0]
    assert row["fine_before"] == 150
    assert row["delta"] == -MAX_BURN_PER_DAY
    data = app_module.build_chart_data(state)
    gain = [d for d in data if d["full_date"] == "2026-10-20"
            and d["bedtime_min"] == 21 * 60][0]["fine_gain"]
    assert gain == -MAX_BURN_PER_DAY


def test_fine_gain_burn_exceeds_cap():
    """Превышение лимита (§2.8.5, ревью №9): |delta| > MAX -> сгорает max.

    Отбой 20:00 (delta -180) при штрафе 150: сгорает ровно
    MAX_BURN_PER_DAY (120), не вся дельта; fine_gain == -MAX_BURN_PER_DAY.
    """
    entries = [
        {"day": "2026-10-20", "bedtime": "01:30"},   # ночь вечера 10-19: +150
        {"day": "2026-10-20", "bedtime": "20:00"},   # delta -180, сгорает 120
    ]
    state = compute_state(entries)
    row = [r for r in state if r["day"] == "2026-10-20"
           and r["input_bedtime"] == "20:00"][0]
    assert row["delta"] == -180
    assert row["capped"] is True
    data = app_module.build_chart_data(state)
    gain = [d for d in data if d["full_date"] == "2026-10-20"
            and d["bedtime_min"] == 20 * 60][0]["fine_gain"]
    assert gain == -MAX_BURN_PER_DAY


def test_fine_gain_early_at_zero_fine():
    """Ранний отбой при штрафе 0: gain = 0 (сжигать нечего)."""
    state = compute_state([{"day": "2026-10-20", "bedtime": "22:00"}])
    data = app_module.build_chart_data(state)
    assert data[0]["delta"] < 0
    assert data[0]["fine_gain"] == 0


def test_index_renders_color_anchor_and_data_fine(app_client, empty_db):
    """GET /: payload color_anchor, data-fine в истории; классов больше нет.

    До v0.12.0 цвет штрафа задавал сервер классами fine_class/fine_class_row;
    теперь сервер отдаёт якорь одним полем, красит JS. Мёртвого кода
    (gradientColors) в разметке быть не должно.
    """
    app_client.post("/save", data={"day": "2026-10-20", "bedtime": "23:30"})
    app_client.post("/save", data={"day": "2026-10-21", "bedtime": "01:30"})
    resp = app_client.get("/")
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    m = re.search(r"const COLOR_ANCHOR = (\d+);", html)
    assert m, "COLOR_ANCHOR отсутствует в payload"
    assert int(m.group(1)) >= app_module.COLOR_FLOOR_MIN
    assert 'data-fine="' in html, "data-fine нет в ячейках/карточке"
    assert "fine_class" not in html and "fine_class_row" not in html
    assert "gradientColors" not in html
    assert "SleepTracker v" + app_module.VERSION in html


def test_chart_data_full_date_iso():
    """build_chart_data отдаёт full_date (ISO) — источник года для
    карточек дат в JS (№14, §2.1)."""
    state = app_module.core.compute_state(
        [{"day": TODAY.isoformat(), "bedtime": "23:30"}])
    cd = app_module.build_chart_data(state)
    assert cd, "chart_data пуст"
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", cd[0]["full_date"]), \
        "full_date не ISO-дата"


def test_chart_data_gaps_between_records():
    """build_chart_data: «пусто»-точки для дней строго между соседними
    записями; null-значения и признак gap (№15, DECISIONS 29)."""
    state = app_module.core.compute_state([
        {"day": "2026-11-10", "bedtime": "23:30"},
        {"day": "2026-11-13", "bedtime": "22:40"}])
    cd = app_module.build_chart_data(state)
    gaps = [p for p in cd if p.get("gap")]
    assert [p["full_date"] for p in gaps] == ["2026-11-11", "2026-11-12"]
    assert all(p["fine"] is None and p["bedtime_min"] is None
               and p["delta"] is None and p["fine_gain"] is None
               for p in gaps)
    real = [p for p in cd if not p.get("gap")]
    assert [p["full_date"] for p in real] == ["2026-11-10", "2026-11-13"]


def test_history_renders_gap_rows(app_client, empty_db):
    """История: «пусто»-строки между записями, обе в окне показа; тег с
    подсказкой и inline-форма OK с идеальным временем (№15)."""
    conn = sqlite3.connect(empty_db)
    try:
        conn.executemany(
            "INSERT INTO sleep_entries (day, bedtime) VALUES (?, ?)",
            [("2026-11-10", "23:30"), ("2026-11-13", "22:40")])
        conn.commit()
    finally:
        conn.close()
    html = app_client.get("/").get_data(as_text=True)
    assert html.count('class="badge-gap"') == 2
    assert "11.11.2026" in html and "12.11.2026" in html
    assert "Дата не заполнялась, применены значения по умолчанию" in html
    assert 'name="day" value="2026-11-11"' in html   # форма OK дня пропуска
    assert html.count('value="23:00">') == 2         # идеал в обеих формах


def test_history_gap_needs_both_neighbors(app_client, empty_db):
    """«Пусто»-строка показывается, только если ОБЕ записи пары в окне:
    show_count=1 -> пропусков нет (правило «не висит», №15)."""
    conn = sqlite3.connect(empty_db)
    try:
        conn.executemany(
            "INSERT INTO sleep_entries (day, bedtime) VALUES (?, ?)",
            [("2026-11-10", "23:30"), ("2026-11-13", "22:40")])
        conn.commit()
    finally:
        conn.close()
    html = app_client.get("/?show_count=1").get_data(as_text=True)
    assert 'class="badge-gap"' not in html
    assert "11.11.2026" not in html


def test_history_fragment_boundary_gaps(app_client, empty_db):
    """Fragment: пропуски граничной пары ровно один раз, до первой новой
    строки; порядок показа — от поздних к ранним (№15)."""
    conn = sqlite3.connect(empty_db)
    try:
        conn.executemany(
            "INSERT INTO sleep_entries (day, bedtime) VALUES (?, ?)",
            [("2026-11-10", "23:30"), ("2026-11-13", "22:40"),
             ("2026-11-15", "23:10")])
        conn.commit()
    finally:
        conn.close()
    page = app_client.get("/?show_count=2").get_data(as_text=True)
    assert page.count('class="badge-gap"') == 1      # пара (13.11, 15.11): 14.11
    frag = app_client.get(
        "/?fragment=1&show_count=3&shown=2").get_data(as_text=True)
    assert frag.count('class="badge-gap"') == 2      # граничная пара: 12.11, 11.11
    assert frag.index("12.11") < frag.index("11.11")  # от поздних к ранним
    assert "13.11" not in frag                       # уже показана, дубля нет
    assert "10.11" in frag                           # первая новая строка


def test_gap_row_ok_creates_record(app_client, empty_db):
    """OK на «пусто»-строке: POST /save (дата пропуска + идеал 23:00)
    создаёт реальную запись, пропуск исчезает (№15, DECISIONS 29)."""
    conn = sqlite3.connect(empty_db)
    try:
        conn.executemany(
            "INSERT INTO sleep_entries (day, bedtime) VALUES (?, ?)",
            [("2026-11-10", "23:30"), ("2026-11-13", "22:40")])
        conn.commit()
    finally:
        conn.close()
    resp = app_client.post("/save", data={"day": "2026-11-11",
                                          "bedtime": "23:00"})
    assert resp.status_code == 302
    html = app_client.get("/").get_data(as_text=True)
    assert html.count('class="badge-gap"') == 1      # остался только 12.11
    assert 'data-fine="30"' in html                  # 23:00 -> delta 0, штраф не растёт


def test_index_renders_gaps_card_and_chart_markers(app_client, empty_db):
    """Карточка «Пустых записей (в периоде)» и JS-маркеры пропусков:
    spanGaps: false, clip: 8, realRows, CSS gap-row (№15)."""
    app_client.post("/save", data={"day": "2026-11-10", "bedtime": "23:30"})
    app_client.post("/save", data={"day": "2026-11-13", "bedtime": "22:40"})
    html = app_client.get("/").get_data(as_text=True)
    assert 'id="gapsCountValue"' in html
    assert "Пустых записей (в периоде)" in html
    assert "spanGaps: false" in html
    assert "clip: 8" in html
    assert "realRows" in html
    assert "tr.gap-row" in html


def test_save_replace_evening_with_night_flashes(app_client, empty_db):
    """Замена вечерняя→ночная (№16, DECISIONS 30): сохранение ночной
    записи (16.10, 00:19) поверх занятого вечера 15.10 даёт flash с
    «заменена» и старым временем; в БД одна запись вечера — (16.10,
    00:19). Конвенция: дата в форме — календарная дата момента отбоя."""
    conn = sqlite3.connect(empty_db)
    try:
        conn.execute("INSERT INTO sleep_entries (day, bedtime) VALUES (?, ?)",
                     ("2026-10-15", "22:40"))
        conn.commit()
    finally:
        conn.close()
    html = app_client.post("/save", data={"day": "2026-10-16",
                                          "bedtime": "00:19"},
                           follow_redirects=True).get_data(as_text=True)
    assert "заменена" in html
    assert "22:40" in html
    conn = sqlite3.connect(empty_db)
    try:
        rows = conn.execute(
            "SELECT day, bedtime FROM sleep_entries").fetchall()
    finally:
        conn.close()
    assert rows == [("2026-10-16", "00:19")]


def test_save_replace_night_with_evening_flashes(app_client, empty_db):
    """Замена ночная→вечерняя (№16): симметричный случай — flash содержит
    «заменена» и старое время; в БД только вечерняя запись."""
    conn = sqlite3.connect(empty_db)
    try:
        conn.execute("INSERT INTO sleep_entries (day, bedtime) VALUES (?, ?)",
                     ("2026-10-16", "00:19"))
        conn.commit()
    finally:
        conn.close()
    html = app_client.post("/save", data={"day": "2026-10-15",
                                          "bedtime": "22:40"},
                           follow_redirects=True).get_data(as_text=True)
    assert "заменена" in html
    assert "00:19" in html
    conn = sqlite3.connect(empty_db)
    try:
        rows = conn.execute(
            "SELECT day, bedtime FROM sleep_entries").fetchall()
    finally:
        conn.close()
    assert rows == [("2026-10-15", "22:40")]


def test_edit_same_evening_no_flash(app_client, empty_db):
    """Правка времени в том же вечере (№16) — не замена: flash о замене
    не появляется, запись обновилась."""
    conn = sqlite3.connect(empty_db)
    try:
        conn.execute("INSERT INTO sleep_entries (day, bedtime) VALUES (?, ?)",
                     ("2026-10-15", "22:40"))
        conn.commit()
    finally:
        conn.close()
    html = app_client.post(
        "/save", data={"old_day": "2026-10-15", "old_bedtime": "22:40",
                       "day": "2026-10-15", "bedtime": "23:30"},
        follow_redirects=True).get_data(as_text=True)
    assert "заменена" not in html
    conn = sqlite3.connect(empty_db)
    try:
        rows = conn.execute(
            "SELECT day, bedtime FROM sleep_entries").fetchall()
    finally:
        conn.close()
    assert rows == [("2026-10-15", "23:30")]


def test_replacement_keeps_gap_layer(app_client, empty_db):
    """Замена не трогает gap-слой №15: после замены в вечере 10.11
    «пусто»-строки и график работают как в v0.15.0 (№16, регресс)."""
    conn = sqlite3.connect(empty_db)
    try:
        conn.executemany(
            "INSERT INTO sleep_entries (day, bedtime) VALUES (?, ?)",
            [("2026-11-10", "23:30"), ("2026-11-11", "22:40"),
             ("2026-11-14", "23:00")])
        conn.commit()
    finally:
        conn.close()
    html = app_client.post("/save", data={"day": "2026-11-11",
                                          "bedtime": "00:19"},
                           follow_redirects=True).get_data(as_text=True)
    assert "заменена" in html and "23:30" in html    # заменён вечер 10.11
    assert html.count('class="badge-gap"') == 2      # 12.11 и 13.11
    assert "spanGaps: false" in html                 # маркеры v0.15.0 целы
    conn = sqlite3.connect(empty_db)
    try:
        rows = conn.execute(
            "SELECT day, bedtime FROM sleep_entries ORDER BY day").fetchall()
    finally:
        conn.close()
    assert rows == [("2026-11-11", "00:19"), ("2026-11-11", "22:40"),
                    ("2026-11-14", "23:00")]

# --- №18 (v0.17.0, DECISIONS 32): подстрока «пропусков всего» в карточке
# «Записей» — серверный слой отображения на основе эффективных вечеров.


def _insert_canonical_rows(empty_db):
    """Каноническая картина данных (№18): 145 вечеров 01.08–24.12.2026,
    пропуски 09.08 и 24–26.08.2026 — 141 запись, «пропусков всего» = 4."""
    skip = {"2026-08-09", "2026-08-24", "2026-08-25", "2026-08-26"}
    start = date(2026, 8, 1)
    days = [(start + timedelta(days=i)).isoformat() for i in range(145)]
    rows = [(d, "23:00") for d in days if d not in skip]
    assert len(rows) == 141 and len(skip) == 4
    conn = sqlite3.connect(empty_db)
    try:
        conn.executemany(
            "INSERT INTO sleep_entries (day, bedtime) VALUES (?, ?)", rows)
        conn.commit()
    finally:
        conn.close()


def test_records_card_gaps_total_canonical(app_client, empty_db):
    """Каноническая картина: подстрока «пропусков всего: 4», счётчик
    «Записей» = 141 (№18, DECISIONS 32; пропуски 09.08, 24–26.08)."""
    _insert_canonical_rows(empty_db)
    html = app_client.get("/").get_data(as_text=True)
    assert "пропусков всего: 4" in html
    assert '<div class="value">141</div>' in html


def test_records_card_gaps_total_empty_db(app_client, empty_db):
    """Пустая БД: «пропусков всего: 0», «Записей» = 0; подстрока —
    серверный HTML, литералов новых данных в JS-блоках нет (урок №16:
    валидационный тест chartData остаётся зелёным)."""
    html = app_client.get("/").get_data(as_text=True)
    assert "пропусков всего: 0" in html
    assert '<div class="value">0</div>' in html
    scripts = re.findall(r"<script.*?</script>", html, flags=re.S)
    assert scripts, "JS-блоки в html ожидаемы"
    assert all("пропусков всего" not in s and "gaps_total" not in s
               for s in scripts), "подстрока — только серверный HTML"


def test_records_card_gaps_total_single_record(app_client, empty_db):
    """Одна запись: «пропусков всего: 0» — между концами диапазона нет
    вечеров без записи (№18)."""
    app_client.post("/save", data={"day": "2026-11-10", "bedtime": "23:30"})
    html = app_client.get("/").get_data(as_text=True)
    assert "пропусков всего: 0" in html
    assert '<div class="value">1</div>' in html


def test_records_card_gaps_total_period_independent(app_client, empty_db):
    """Подстрока «пропусков всего» не зависит от выбранного периода:
    рендер / и /?show_all=1 даёт одинаковое N (№18, DECISIONS 32)."""
    _insert_canonical_rows(empty_db)
    n1 = app_client.get("/").get_data(as_text=True)
    n2 = app_client.get("/", query_string={"show_all": "1"}).get_data(
        as_text=True)
    assert "пропусков всего: 4" in n1 and "пропусков всего: 4" in n2


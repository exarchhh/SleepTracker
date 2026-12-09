# -*- coding: utf-8 -*-
"""Тесты расширенной статистики app.py (compute_avg_bedtime_period).

Средний отбой в едином формате «ЧЧ:ММ» с переносом через полночь
(avg %= 1440) и округлением half-up (как Math.round в JS, v0.18.0) —
Python показывает то же, что и JS.
"""

import pytest

import app as app_module


def test_avg_single_night_entry():
    """Ночная запись lvl1 00:19 -> среднее «00:19» (перенос через полночь).

    00:19 на шкале вечера: 19 + 24*60 = 1459 минут; до v0.8.0 Python
    выводил «24:19», теперь — «00:19», как JS.
    """
    state = [{"input_day": "2026-07-26", "input_bedtime": "00:19",
              "level": 1}]
    assert app_module.compute_avg_bedtime_period(state) == "00:19"


def test_avg_wraps_over_midnight():
    """Среднее >1440 минут -> «ЧЧ:ММ» следующего дня (< 24:00).

    Ожидание «00:55» (среднее 1494.5 -> 1495) — half-up, как Math.round
    в JS; причина обновления — согласование семантики округления
    Python/JS (аудит 12.2026). Прежний комментарий «среднее 1494.5 -> 1494»
    был «свидетелем» банковского округления Python и старого расхождения
    с JS: падение этого теста до правки app.py — ожидаемое поведение,
    а не регрессия.
    """
    state = [
        # 00:19 -> 1459 мин; 01:30 -> 1530 мин (25:30); среднее 1494.5 -> 1495
        {"input_day": "2026-07-26", "input_bedtime": "00:19", "level": 1},
        {"input_day": "2026-07-27", "input_bedtime": "01:30", "level": 1},
    ]
    result = app_module.compute_avg_bedtime_period(state)
    assert result == "00:55"
    assert result < "24:00"


@pytest.mark.parametrize("bedtimes, expected", [
    # среднее 1380.5 -> 1381 («23:01»); банковское округление дало бы 1380
    (["23:00", "23:01"], "23:01"),
    # среднее 720.5 -> 721 («12:01»); банковское округление дало бы 720
    (["12:00", "12:01"], "12:01"),
])
def test_avg_half_up_rounding(bedtimes, expected):
    """Среднее, оканчивающееся на 0.5, округляется вверх — half-up.

    Аудит 12.2026 (§5.3): Python round() (банковское) и JS Math.round
    расходились на средних X.5 — карточка «Средний отбой» зависела от
    пути расчёта. Функция не входит в список стабильных ядровых
    (BACKLOG, правило 3), семантика приведена к JS. Входные значения
    всегда неотрицательные.
    """
    state = [{"input_day": "2026-07-26", "input_bedtime": b, "level": 0}
             for b in bedtimes]
    assert app_module.compute_avg_bedtime_period(state) == expected

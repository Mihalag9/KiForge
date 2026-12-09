"""Батч-эксперименты размещения и таблицы отчёта (лаб. работа №6).

Модуль ДОБАВЛЯЕТ статистический прогон поверх существующего размещения
парными перестановками (``core/pairwise_placement.py``) и не изменяет
сам алгоритм. Плата не модифицируется: все прогоны выполняются с
``apply=False`` на неизменном снимке платы, поэтому результаты разных
комбинаций параметров сопоставимы между собой.

Что считает модуль
------------------
Для каждой комбинации (реализация алгоритма × метрика d × способ выбора
директивного элемента × число потоков) выполняется заданное число
прогонов, после чего результаты усредняются. Для каждого прогона
фиксируются два этапа, как в отчёте:

- «Результаты размещения» — после этапа парных перестановок;
- «Результаты оптимизации» — после этапа локальной оптимизации (доводки).

Для обоих этапов длина связей измеряется в обеих метриках (евклидовой
и манхэттенской) независимо от метрики d, использованной при
оптимизации. Метрика длины — суммарная длина MST цепей по геометрическим
центрам корпусов (сопоставимая метрика проекта, мм). Проценты: на этапе
размещения — относительно исходной длины; на этапе оптимизации —
относительно значения после перестановок (как в таблицах отчёта).

Классические варианты (``matrix_classic``, ``ordered_classic``)
последовательны, число потоков на них не влияет — в таблице отчёта
колонка «Кол-во потоков» отсутствует. Модифицированные варианты
(``matrix_extended``, ``ordered_extended``) детерминированы: метрики не
зависят от числа потоков, поэтому в таблице для потоков > 1 приводится
только время (как в отчёте-примере).

Экспорт
-------
``rows_to_markdown`` — таблицы в формате отчёта (Markdown);
``rows_to_csv`` — плоская таблица с разделителем «;» для Excel
(записывать в кодировке utf-8-sig, чтобы Excel корректно открывал
кириллицу).
"""
from __future__ import annotations

from dataclasses import dataclass

from .board import Board
from .pairwise_placement import (
    DistanceMetric,
    DirectiveElement,
    InitialMode,
    LocalOptimization,
    Variant,
    pairwise_place_board,
)

# Подписи вариантов как в отчёте по лабораторной работе.
REPORT_VARIANT_LABELS: dict[str, str] = {
    "matrix_classic": "Сапрыкин классический",
    "matrix_extended": "Сапрыкин модифицированный",
    "ordered_classic": "Селютин классический",
    "ordered_extended": "Селютин модифицированный",
}

# Классические варианты: последовательные, без колонки «Кол-во потоков».
CLASSIC_VARIANTS: tuple[Variant, ...] = ("matrix_classic", "ordered_classic")
EXTENDED_VARIANTS: tuple[Variant, ...] = (
    "matrix_extended",
    "ordered_extended",
)

METRIC_LABELS: dict[str, str] = {"euclidean": "Евкл.", "manhattan": "Манх."}
DIRECTIVE_LABELS: dict[str, str] = {
    "largest": "Размер",
    "most_connected": "Связ.",
    "none": "—",
}

LOCAL_OPT_LABELS: dict[str, str] = {
    "off": "отключена",
    "C": "доводка с шагом d = C",
    "C/2": "доводка с шагом d = C/2",
    "C/4": "доводка с шагом d = C/4",
}


# ----------------------------------------------------------------------
# Параметры и строки результатов
# ----------------------------------------------------------------------
@dataclass
class StatsParams:
    """Общие параметры всех прогонов эксперимента (кроме перебираемых)."""

    board_margin_mm: float = 5.0          # A — отступ от контура платы
    min_clearance_mm: float = 1.0         # B — зазор между корпусами
    grid_step_mm: float = 1.27            # C — шаг сетки
    local_optimization: LocalOptimization = "C/2"
    max_iterations: int = 50
    initial_mode: InitialMode = "grid_fill"
    chain_lambda: int = 0
    neighbors: int = 8
    max_grid_positions: int = 100_000


@dataclass
class StatsRow:
    """Усреднённый результат одной комбинации параметров.

    ``euclid_*`` / ``manh_*`` — суммарная длина MST цепей (мм) в
    соответствующей метрике; значения усреднены по ``runs`` прогонам.
    Проценты вычисляются по правилу отчёта: после перестановок —
    относительно исходной длины; после оптимизации — относительно
    значения после перестановок.
    """

    variant: str
    metric: str                     # метрика d, использованная при оптимизации
    directive: str                  # способ выбора директивного элемента
    workers: int
    runs: int
    initial_euclid_mm: float
    initial_manh_mm: float
    euclid_after_swaps_mm: float
    manh_after_swaps_mm: float
    swaps_time_ms: float
    euclid_final_mm: float
    manh_final_mm: float
    local_time_ms: float
    total_time_ms: float

    def euclid_swaps_percent(self) -> float:
        return _percent(self.euclid_after_swaps_mm, self.initial_euclid_mm)

    def manh_swaps_percent(self) -> float:
        return _percent(self.manh_after_swaps_mm, self.initial_manh_mm)

    def euclid_final_percent(self) -> float:
        return _percent(self.euclid_final_mm, self.euclid_after_swaps_mm)

    def manh_final_percent(self) -> float:
        return _percent(self.manh_final_mm, self.manh_after_swaps_mm)


def _percent(after: float, before: float) -> float:
    """Относительное изменение after к before, % (0 — если before ≈ 0)."""
    if abs(before) < 1e-12:
        return 0.0
    return (after - before) / before * 100.0


def board_summary(board: Board) -> dict[str, int]:
    """Краткая характеристика платы: корпуса и цепи (≥ 2 корпусов)."""
    net_modules: dict[int, set[int]] = {}
    for idx, fp in enumerate(board.modules):
        for pad in fp.pads:
            if int(pad.net) > 0:
                net_modules.setdefault(int(pad.net), set()).add(idx)
    multi_nets = sum(
        1 for mods in net_modules.values() if len(mods) >= 2
    )
    return {"modules": len(board.modules), "nets": multi_nets}


# ----------------------------------------------------------------------
# Прогон эксперимента
# ----------------------------------------------------------------------
def run_stats_experiment(
    board: Board,
    variants: tuple[Variant, ...],
    metrics: tuple[DistanceMetric, ...],
    directives: tuple[DirectiveElement, ...],
    workers_list: tuple[int, ...],
    params: StatsParams,
    runs: int = 1,
    progress_cb=None,
    cancel_cb=None,
) -> tuple[list[StatsRow], float, float]:
    """Прогнать все комбинации параметров и усреднить результаты.

    Возвращает ``(строки результатов, Евкл. до, Манх. до)``. Плата не
    изменяется. Классическим вариантам соответствует один прогон-поток
    (workers = 1): алгоритм последовательный, остальные значения
    числа потоков для них пропускаются. ``progress_cb(float)`` получает
    долю выполнения 0…1; ``cancel_cb() → bool`` позволяет прервать
    эксперимент между прогонами.
    """
    runs = max(1, int(runs))
    combos: list[tuple[Variant, str, str, int]] = []
    for variant in variants:
        ws = workers_list if variant in EXTENDED_VARIANTS else (1,)
        for metric in metrics:
            for directive in directives:
                for workers in ws:
                    combos.append((variant, metric, directive, workers))

    rows: list[StatsRow] = []
    initial_euclid = 0.0
    initial_manh = 0.0

    total = max(1, len(combos) * runs)
    done = 0
    cancelled = False

    for variant, metric, directive, workers in combos:
        if cancel_cb is not None and cancel_cb():
            cancelled = True
            break

        euclid_swaps: list[float] = []
        manh_swaps: list[float] = []
        swap_times: list[float] = []
        euclid_final: list[float] = []
        manh_final: list[float] = []
        local_times: list[float] = []
        total_times: list[float] = []
        init_e: list[float] = []
        init_m: list[float] = []

        for _ in range(runs):
            if cancel_cb is not None and cancel_cb():
                cancelled = True
                break
            result = pairwise_place_board(
                board,
                variant=variant,
                directive_element=directive,
                distance_metric=metric,
                board_margin_mm=params.board_margin_mm,
                min_clearance_mm=params.min_clearance_mm,
                grid_step_mm=params.grid_step_mm,
                local_optimization=params.local_optimization,
                max_iterations=params.max_iterations,
                initial_mode=params.initial_mode,
                chain_lambda=params.chain_lambda,
                neighbors=params.neighbors,
                max_grid_positions=params.max_grid_positions,
                max_workers=workers,
                apply=False,
            )
            init_e.append(result.initial_euclid_mm)
            init_m.append(result.initial_manh_mm)
            euclid_swaps.append(result.after_swaps_euclid_mm)
            manh_swaps.append(result.after_swaps_manh_mm)
            swap_times.append(result.swaps_time_sec * 1000.0)
            euclid_final.append(result.final_euclid_mm)
            manh_final.append(result.final_manh_mm)
            local_times.append(result.local_opt_time_sec * 1000.0)
            total_times.append(result.execution_time_sec * 1000.0)
            done += 1
            if progress_cb is not None:
                progress_cb(done / total)

        if cancelled and not euclid_swaps:
            break

        n = len(euclid_swaps)
        rows.append(StatsRow(
            variant=variant,
            metric=metric,
            directive=directive,
            workers=workers,
            runs=n,
            initial_euclid_mm=sum(init_e) / n,
            initial_manh_mm=sum(init_m) / n,
            euclid_after_swaps_mm=sum(euclid_swaps) / n,
            manh_after_swaps_mm=sum(manh_swaps) / n,
            swaps_time_ms=sum(swap_times) / n,
            euclid_final_mm=sum(euclid_final) / n,
            manh_final_mm=sum(manh_final) / n,
            local_time_ms=sum(local_times) / n,
            total_time_ms=sum(total_times) / n,
        ))

    if rows:
        initial_euclid = rows[0].initial_euclid_mm
        initial_manh = rows[0].initial_manh_mm
    return rows, initial_euclid, initial_manh


# ----------------------------------------------------------------------
# Формирование таблиц отчёта
# ----------------------------------------------------------------------
def _len_cell(value_mm: float, base_mm: float) -> str:
    """Ячейка длины вида «1511.53 (-7.7 %)» (проценты — к base_mm)."""
    pct = _percent(value_mm, base_mm)
    if abs(base_mm) < 1e-12:
        return f"{value_mm:.2f}"
    return f"{value_mm:.2f} ({pct:+.1f} %)"


def _conditions_header(
    params: StatsParams,
    runs: int,
    initial_euclid_values: list[float],
    initial_manh_values: list[float],
    summary: dict[str, int] | None,
) -> list[str]:
    """Шапка отчёта: плата, начальные длины, условия эксперимента.

    При ``grid_fill`` начальная укладка зависит от метрики d и выбора
    директивного элемента, поэтому начальные длины приводятся диапазоном;
    точные значения каждой комбинации — в CSV и в процентах таблиц.
    """

    def _range(values: list[float]) -> str:
        uniq = sorted({round(v, 2) for v in values})
        if not uniq:
            return "0.00 мм"
        if len(uniq) == 1:
            return f"{uniq[0]:.2f} мм"
        return f"{uniq[0]:.2f}…{uniq[-1]:.2f} мм (зависит от комбинации)"

    lines = []
    if summary is not None:
        lines.append(
            f"Плата: корпусов — {summary['modules']}, "
            f"цепей (с 2 и более корпусами) — {summary['nets']}."
        )
    lines.append(
        f"Длина связей до размещения: {_range(initial_euclid_values)} "
        f"(Евкл.), {_range(initial_manh_values)} (Манх.)."
    )
    lines.append(
        f"Условия: A = {params.board_margin_mm:.2f} мм, "
        f"B = {params.min_clearance_mm:.2f} мм, "
        f"C = {params.grid_step_mm:.3f} мм; локальная оптимизация — "
        f"{LOCAL_OPT_LABELS.get(params.local_optimization, '?')}; "
        f"лимит итераций — {params.max_iterations}; "
        f"прогонов на комбинацию — {runs}."
    )
    if params.initial_mode == "grid_fill":
        lines.append(
            "Начальное размещение — произвольная сетка: узлы занимаются "
            "в порядке удаления от центра по метрике d, директивный "
            "корпус размещается первым, поэтому исходная длина связей "
            "своя для каждой комбинации (колонки «До:» в таблицах, "
            "«Евкл_до_мм»/«Манх_до_мм» в CSV)."
        )
    lines.append(
        "Метрика таблиц — суммарная длина MST цепей по геометрическим "
        "центрам корпусов (мм). Колонки идут слева направо по этапам: "
        "«До» — исходная длина до перестановок, «Размещение:» — после "
        "этапа парных перестановок, «Оптимизация:» — после локальной "
        "доводки. Проценты: этап размещения — относительно колонки «До», "
        "этап оптимизации — относительно значения после перестановок."
    )
    return lines


_CLASSIC_COLUMNS = [
    "Метрика",
    "Выбор фикс. эл.",
    "До: Евкл. (мм)",
    "До: Манх. (мм)",
    "Размещение: Евкл. (мм)",
    "Размещение: Манх. (мм)",
    "Размещение: Время (мс)",
    "Оптимизация: Евкл. (мм)",
    "Оптимизация: Манх. (мм)",
    "Оптимизация: Время (мс)",
]

_EXTENDED_COLUMNS = [
    "Метрика",
    "Выбор фикс. эл.",
    "Потоки",
    "До: Евкл. (мм)",
    "До: Манх. (мм)",
    "Размещение: Евкл. (мм)",
    "Размещение: Манх. (мм)",
    "Размещение: Время (мс)",
    "Оптимизация: Евкл. (мм)",
    "Оптимизация: Манх. (мм)",
    "Оптимизация: Время (мс)",
]


def _classic_row(row: StatsRow) -> list[str]:
    return [
        METRIC_LABELS.get(row.metric, row.metric),
        DIRECTIVE_LABELS.get(row.directive, row.directive),
        f"{row.initial_euclid_mm:.2f}",
        f"{row.initial_manh_mm:.2f}",
        _len_cell(row.euclid_after_swaps_mm, row.initial_euclid_mm),
        _len_cell(row.manh_after_swaps_mm, row.initial_manh_mm),
        f"{row.swaps_time_ms:.1f}",
        _len_cell(row.euclid_final_mm, row.euclid_after_swaps_mm),
        _len_cell(row.manh_final_mm, row.manh_after_swaps_mm),
        f"{row.local_time_ms:.1f}",
    ]


def _extended_row(row: StatsRow, first_in_group: bool) -> list[str]:
    """Строка модифицированного варианта: метрики только для первого
    значения потоков группы (результат детерминирован), далее — время."""
    if first_in_group:
        return [
            METRIC_LABELS.get(row.metric, row.metric),
            DIRECTIVE_LABELS.get(row.directive, row.directive),
            str(row.workers),
            f"{row.initial_euclid_mm:.2f}",
            f"{row.initial_manh_mm:.2f}",
            _len_cell(row.euclid_after_swaps_mm, row.initial_euclid_mm),
            _len_cell(row.manh_after_swaps_mm, row.initial_manh_mm),
            f"{row.swaps_time_ms:.1f}",
            _len_cell(row.euclid_final_mm, row.euclid_after_swaps_mm),
            _len_cell(row.manh_final_mm, row.manh_after_swaps_mm),
            f"{row.local_time_ms:.1f}",
        ]
    return [
        "",
        "",
        str(row.workers),
        "",
        "",
        "",
        "",
        f"{row.swaps_time_ms:.1f}",
        "",
        "",
        f"{row.local_time_ms:.1f}",
    ]


def rows_to_markdown(
    rows: list[StatsRow],
    params: StatsParams,
    runs: int,
    summary: dict[str, int] | None = None,
) -> str:
    """Таблицы отчёта: по одной на реализацию алгоритма.

    Классические варианты — таблица без колонки «Потоки»; модифицированные
    — с колонкой «Потоки», где метрики приводятся для первого значения
    потоков группы, а для остальных — только время.
    """
    lines: list[str] = ["# Статистика размещения парными перестановками"]
    lines.append("")
    lines.extend(_conditions_header(
        params,
        runs,
        [r.initial_euclid_mm for r in rows],
        [r.initial_manh_mm for r in rows],
        summary,
    ))
    lines.append("")

    for variant in REPORT_VARIANT_LABELS:
        variant_rows = [r for r in rows if r.variant == variant]
        if not variant_rows:
            continue
        lines.append(f"## Таблица — {REPORT_VARIANT_LABELS[variant]}")
        lines.append("")
        if variant in CLASSIC_VARIANTS:
            columns = _CLASSIC_COLUMNS
            lines.append("| " + " | ".join(columns) + " |")
            lines.append("|" + "---|" * len(columns))
            for row in variant_rows:
                lines.append("| " + " | ".join(_classic_row(row)) + " |")
        else:
            columns = _EXTENDED_COLUMNS
            lines.append("| " + " | ".join(columns) + " |")
            lines.append("|" + "---|" * len(columns))
            seen_groups: set[tuple[str, str]] = set()
            for row in variant_rows:
                key = (row.metric, row.directive)
                first = key not in seen_groups
                if first:
                    seen_groups.add(key)
                lines.append(
                    "| " + " | ".join(_extended_row(row, first)) + " |"
                )
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def rows_to_csv(
    rows: list[StatsRow],
    params: StatsParams,
    runs: int,
) -> str:
    """Плоская CSV-таблица с разделителем «;» (для Excel).

    Колонки идут слева направо по этапам: начальные длины каждой
    комбинации («Евкл_до_мм»/«Манх_до_мм») стоят левее значений после
    перестановок, значения после перестановок — левее итоговых. Значения
    метрик повторяются в каждой строке (в том числе для потоков > 1) —
    так удобнее строить сводные таблицы. Записывать в кодировке
    utf-8-sig.
    """
    lines = [
        "Вариант;Метрика d;Директивный;Потоки;Евкл_до_мм;Манх_до_мм;"
        "Евкл_перест_мм;Евкл_перест_проц;Манх_перест_мм;Манх_перест_проц;"
        "Время_перест_мс;"
        "Евкл_итог_мм;Евкл_итог_проц;Манх_итог_мм;Манх_итог_проц;"
        "Время_ЛО_мс;Время_всего_мс"
    ]
    for row in rows:
        lines.append(
            f"{REPORT_VARIANT_LABELS.get(row.variant, row.variant)};"
            f"{METRIC_LABELS.get(row.metric, row.metric)};"
            f"{DIRECTIVE_LABELS.get(row.directive, row.directive)};"
            f"{row.workers};"
            f"{row.initial_euclid_mm:.2f};{row.initial_manh_mm:.2f};"
            f"{row.euclid_after_swaps_mm:.2f};"
            f"{row.euclid_swaps_percent():.1f};"
            f"{row.manh_after_swaps_mm:.2f};"
            f"{row.manh_swaps_percent():.1f};"
            f"{row.swaps_time_ms:.1f};"
            f"{row.euclid_final_mm:.2f};"
            f"{row.euclid_final_percent():.1f};"
            f"{row.manh_final_mm:.2f};"
            f"{row.manh_final_percent():.1f};"
            f"{row.local_time_ms:.1f};"
            f"{row.total_time_ms:.1f}"
        )
    return "\n".join(lines) + "\n"

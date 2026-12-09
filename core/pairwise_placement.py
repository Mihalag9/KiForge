"""Итерационное размещение корпусов парными перестановками (лаб. работа №6).

Модуль ДОБАВЛЯЕТ новый вариант авторазмещения и никак не изменяет
существующий алгоритм размещения по связности (``core/auto_placement.py``).

Реализуются 4 варианта алгоритма парных перестановок по ТЗ:

1. ``matrix_classic``  — матричный классический: групповой (батчевый) обмен
   независимых неконфликтующих пар геометрических центров корпусов за одну
   итерацию. Кандидаты отбираются по приращениям ΔL без перемещения
   элементов в пустые узлы сетки; на одной итерации применяется максимальный
   набор непересекающихся пар.
2. ``matrix_extended`` — матричный обновлённый: на каждой итерации
   одновременно оцениваются парные обмены центров и перенос отдельных
   корпусов в свободные узлы сетки с шагом C; жадно применяется пакет
   неконфликтующих и несвязанных ходов.
3. ``ordered_classic`` — упорядоченный классический: последовательный обход
   подвижных компонентов, отсортированных по убыванию взвешенной связности;
   очередной корпус ищет лучший обмен центрами среди ближайших соседей
   (без переноса в пустоты).
4. ``ordered_extended`` — тот же упорядоченный обход, но для каждого корпуса
   дополнительно рассматривается перенос в свободные узлы дискретной сетки
   с шагом C.

Критерий оптимизации — суммарная длина минимальных связывающих деревьев
(MST) цепей по геометрическим центрам корпусов; метрика расстояний d
(евклидова или манхэттенская) задаёт и метрику MST. Приращение любого
хода (обмен пары, перенос в свободный узел, микросмещение при доводке)
считается как изменение этой длины:

    ΔL = Σ_цепей (MST_после − MST_до),

где в сумму входят все цепи, содержащие хотя бы один из перемещаемых
корпусов. Отрицательное ΔL — ход уменьшает суммарную длину связей.
Решения принимаются ровно по тому же критерию, который попадает в
таблицы отчёта, поэтому ни этап парных перестановок, ни этап локальной
оптимизации не могут ухудшить исходное размещение.

Реализация ΔL — чистые функции ``swap_delta_mst`` и ``move_delta_mst``
(векторизованный алгоритм Прима), тесты — ``tests/test_pairwise_mst.py``.

Директивный элемент (ТЗ: способ фиксации неподвижного компонента) —
``none`` / ``largest`` (по площади bbox) / ``most_connected`` (по сумме
связей). Фиксированный корпус не участвует ни в обменах, ни в переносах.

Локальная оптимизация (доводка) выполняется после завершения перестановок:
микросмещения центров на d ∈ {C, C/2, C/4} по четырём направлениям;
принимаются только улучшающие (по выбранному критерию ΔL) и геометрически
допустимые смещения.

Многопоточность: от 1 до 12 потоков (базовые сценарии ТЗ — 1, 2 и 4).
Параллелятся только чистые пакетные
расчёты (матрицы расстояний до свободных узлов, блоки оценок переносов);
применение решений всегда последовательное, порядок применения фиксирован,
поэтому результат детерминирован и не зависит от числа потоков.

Геометрические ограничения (ТЗ): A — отступ bbox корпуса от контура платы
Edge.Cuts, B — минимальный зазор между bbox корпусов, C — шаг сетки
монтажного пространства. Обмены выполняются геометрическими центрами
корпусов (не origin): origin пересчитывается как ``центр − смещение центра
относительно origin`` для каждого корпуса индивидуально.
"""
from __future__ import annotations

import math
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Callable, Literal

import numpy as np

from .auto_placement import AutoPlacer
from .board import Board, Footprint

Variant = Literal[
    "matrix_classic",
    "matrix_extended",
    "ordered_classic",
    "ordered_extended",
]

VARIANTS: tuple[Variant, ...] = (
    "matrix_classic",
    "matrix_extended",
    "ordered_classic",
    "ordered_extended",
)

VARIANT_LABELS: dict[str, str] = {
    "matrix_classic": "Сапрыкин классический",
    "matrix_extended": "Сапрыкин модифицированный",
    "ordered_classic": "Селютин классический",
    "ordered_extended": "Селютин модифицированный",
}

DirectiveElement = Literal["none", "largest", "most_connected"]
DIRECTIVE_LABELS: dict[str, str] = {
    "none": "Отсутствует",
    "largest": "Самый крупногабаритный (по площади bbox)",
    "most_connected": "Самый связанный (по сумме связей)",
}

DistanceMetric = Literal["euclidean", "manhattan"]

LocalOptimization = Literal["off", "C", "C/2", "C/4"]
_LOCAL_STEP_FACTOR: dict[str, float] = {
    "off": 0.0,
    "C": 1.0,
    "C/2": 0.5,
    "C/4": 0.25,
}

InitialMode = Literal["grid_fill", "keep_current"]

# Порог улучшения критерия, мм (как в существующем авторазмещении).
_EPS_MM = 0.01
# Допуск при проверке границ (как в AutoPlacer._in_bounds).
_BOUNDS_EPS_MM = 0.01
# Машинный допуск при проверке пересечений bbox.
_GEOM_EPS = 1e-9
# Минимальный размер блока кандидатов, передаваемого одному потоку.
_CHUNK_MIN = 512
# Верхняя граница числа рабочих потоков (диалоги предлагают 1–12).
_MAX_WORKERS_LIMIT = 12
# Максимальное число попыток уменьшить шаг сетки при нехватке узлов.
_MAX_GRID_REFINEMENTS = 8


# ----------------------------------------------------------------------
# Чистые функции критерия (экспортируются для тестов и документации)
# ----------------------------------------------------------------------
def swap_delta_mst(
    centers: np.ndarray,
    net_members,
    module_nets,
    pairs: np.ndarray,
    metric: DistanceMetric = "euclidean",
) -> np.ndarray:
    """ΔL обменов пар (m, 2) по сумме MST затронутых цепей.

    Затронутыми для пары (i, j) считаются все цепи, в которых участвует
    хотя бы один из обмениваемых корпусов. Возвращается (m,) значений
    ΔL = Σ_цепей (MST_после − MST_до); отрицательное значение — обмен
    уменьшает суммарную длину MST затронутых цепей.

    net_members — список массивов индексов корпусов каждой цепи (только
    цепи с двумя и более корпусами); module_nets — список списков
    индексов цепей для каждого корпуса (в сквозной индексации цепей).
    Цепь, содержащая оба корпуса, учитывается один раз и оценивается
    при одновременной перестановке обоих.
    """
    centers = np.asarray(centers, dtype=np.float64).reshape(-1, 2)
    pairs = np.asarray(pairs, dtype=np.int64).reshape(-1, 2)
    total = np.zeros(len(pairs), dtype=np.float64)
    before = np.zeros(len(pairs), dtype=np.float64)
    if not len(pairs):
        return total

    affected: dict[int, list[int]] = {}
    for t, (i, j) in enumerate(pairs):
        for c in set(module_nets[int(i)]) | set(module_nets[int(j)]):
            affected.setdefault(int(c), []).append(t)

    for c in sorted(affected):
        members = [int(m) for m in net_members[c]]
        base = centers[members]                        # (k, 2)
        rows = affected[c]
        before[rows] += AutoPlacer._mst_length(base, metric)
        batch = np.repeat(base[None, :, :], len(rows), axis=0)
        for row, t in enumerate(rows):
            i, j = int(pairs[t, 0]), int(pairs[t, 1])
            for pos_m, member in enumerate(members):
                if member == i:
                    batch[row, pos_m] = centers[j]
                elif member == j:
                    batch[row, pos_m] = centers[i]
        total[rows] += AutoPlacer._mst_length_batch(batch, metric)
    return total - before


def move_delta_mst(
    centers: np.ndarray,
    net_members,
    module_nets,
    idx: int,
    positions: np.ndarray,
    metric: DistanceMetric = "euclidean",
) -> np.ndarray:
    """ΔL переносов корпуса idx в набор позиций по сумме MST его цепей.

    Возвращается (m,) значений ΔL_(idx→f) = Σ_цепей(idx)
    (MST_после − MST_до); отрицательное значение — перенос уменьшает
    суммарную длину MST затронутых цепей.
    """
    centers = np.asarray(centers, dtype=np.float64).reshape(-1, 2)
    positions = np.asarray(positions, dtype=np.float64).reshape(-1, 2)
    deltas = np.zeros(len(positions), dtype=np.float64)
    if not len(positions):
        return deltas
    idx = int(idx)
    for c in sorted(set(module_nets[idx])):
        members = [int(m) for m in net_members[c]]
        if idx not in members:
            continue
        base = centers[members]                        # (k, 2)
        fixed = np.array(
            [p for m, p in zip(members, base) if m != idx],
            dtype=np.float64,
        ).reshape(-1, 2)
        before_c = AutoPlacer._mst_length(base, metric)
        after = AutoPlacer._mst_length_one_moving_batch(
            fixed, positions, metric
        )
        deltas += after - before_c
    return deltas


def _distance_matrix(
    a: np.ndarray, b: np.ndarray, metric: DistanceMetric = "euclidean"
) -> np.ndarray:
    """Матрица попарных расстояний (len(a), len(b)) в выбранной метрике."""
    a = np.asarray(a, dtype=np.float64).reshape(-1, 2)
    b = np.asarray(b, dtype=np.float64).reshape(-1, 2)
    dx = a[:, None, 0] - b[None, :, 0]
    dy = a[:, None, 1] - b[None, :, 1]
    if metric == "manhattan":
        return np.abs(dx) + np.abs(dy)
    return np.hypot(dx, dy)


# ----------------------------------------------------------------------
# Геометрия корпуса (та же семантика, что в AutoPlacer)
# ----------------------------------------------------------------------
def _local_bbox(fp: Footprint) -> tuple[float, float, float, float] | None:
    """Локальный bbox корпуса относительно origin (контур + габариты падов).

    Логика повторяет ``AutoPlacer._local_bbox``: центры падов проходят
    трансформацию корпуса, полуразмеры падов берутся в координатах платы.
    """
    angle = fp.po_rotation / 10.0
    mirrored = fp.po_layer == 0

    points: list[tuple[float, float]] = []
    for line in fp.lines:
        for x, y in ((line.x1, line.y1), (line.x2, line.y2)):
            points.append(AutoPlacer._transform_point(x, y, angle, mirrored))

    for circle in fp.circles:
        radius = circle.radius
        for x, y in (
            (circle.cx - radius, circle.cy - radius),
            (circle.cx + radius, circle.cy + radius),
        ):
            points.append(AutoPlacer._transform_point(x, y, angle, mirrored))

    for arc in fp.arcs:
        radius = math.hypot(arc.sx - arc.cx, arc.sy - arc.cy)
        for x, y in (
            (arc.cx - radius, arc.cy - radius),
            (arc.cx + radius, arc.cy + radius),
        ):
            points.append(AutoPlacer._transform_point(x, y, angle, mirrored))

    for pad in fp.pads:
        cx, cy = AutoPlacer._transform_point(
            float(pad.x), float(pad.y), angle, mirrored
        )
        half_x, half_y = AutoPlacer._pad_half_extents(pad)
        points.append((cx - half_x, cy - half_y))
        points.append((cx + half_x, cy + half_y))

    if not points:
        return None
    xs = [p[0] for p in points]
    ys = [p[1] for p in points]
    return min(xs), min(ys), max(xs), max(ys)


def _module_display_name(fp: Footprint) -> str:
    """Обозначение компонента (R1, DD4…), затем имя корпуса в библиотеке."""
    for text in getattr(fp, "texts", ()):
        if getattr(text, "kind", "") != "reference":
            continue
        label = str(getattr(text, "text", "")).strip()
        if label and label != "REF**":
            return label
    return fp.name


# ----------------------------------------------------------------------
# Результат размещения
# ----------------------------------------------------------------------
@dataclass
class PairwisePlacementResult:
    """Итоги размещения парными перестановками.

    ``*_score_mm`` — критерий L = ½·ΣΣ r_ij·d_ij (мм, выбранная метрика d).
    ``*_mst_mm`` — сопоставимая метрика существующего авторазмещения
    (сумма MST по центрам корпусов каждой цепи, евклидова) для сравнения
    двух алгоритмов между собой.
    """

    variant: str
    execution_time_sec: float
    component_count: int
    movable_count: int
    fixed_name: str = ""
    distance_metric: str = "euclidean"
    initial_mode: str = "grid_fill"
    local_optimization: str = "off"
    initial_score_mm: float = 0.0
    after_swaps_score_mm: float = 0.0
    final_score_mm: float = 0.0
    initial_mst_mm: float = 0.0
    final_mst_mm: float = 0.0
    # Длина связей (сумма MST по цепям, мм) в обеих метриках по фазам —
    # для таблиц статистики отчёта («Евкл. после» / «Манх. после»):
    # метрики вычисляются для одного и того же размещения независимо
    # от метрики d, выбранной для оптимизации.
    initial_euclid_mm: float = 0.0
    initial_manh_mm: float = 0.0
    after_swaps_euclid_mm: float = 0.0
    after_swaps_manh_mm: float = 0.0
    final_euclid_mm: float = 0.0
    final_manh_mm: float = 0.0
    # Времена фаз (сек): этап парных перестановок и этап локальной
    # оптимизации; execution_time_sec по-прежнему — полное время.
    swaps_time_sec: float = 0.0
    local_opt_time_sec: float = 0.0
    iterations: int = 0
    swaps_applied: int = 0
    moves_applied: int = 0
    local_opt_applied: int = 0
    score_history: list[float] = field(default_factory=list)
    final_origins: list[tuple[float, float]] = field(default_factory=list)
    applied: bool = False

    @property
    def swaps_reduction_mm(self) -> float:
        """Уменьшение критерия за итерации парных перестановок."""
        return self.initial_score_mm - self.after_swaps_score_mm

    @property
    def local_opt_reduction_mm(self) -> float:
        """Уменьшение критерия за локальную оптимизацию (доводку)."""
        return self.after_swaps_score_mm - self.final_score_mm

    @property
    def total_reduction_mm(self) -> float:
        return self.initial_score_mm - self.final_score_mm

    @property
    def improvement_percent(self) -> float:
        if abs(self.initial_score_mm) < 1e-12:
            return 0.0
        return self.total_reduction_mm / self.initial_score_mm * 100.0

    @property
    def mst_reduction_percent(self) -> float:
        """Сопоставление с MST-метрикой существующего авторазмещения."""
        if abs(self.initial_mst_mm) < 1e-12:
            return 0.0
        return (self.initial_mst_mm - self.final_mst_mm) / self.initial_mst_mm * 100.0


# ----------------------------------------------------------------------
# Размещатель
# ----------------------------------------------------------------------
class PairwisePlacer:
    """Итерационное размещение парными перестановками (4 варианта).

    Размещатель работает с внутренней копией координат: плата не изменяется,
    пока не вызван ``run(apply=True)``. Это позволяет выполнять сравнение
    вариантов (``compare_variants``) без побочных эффектов.
    """

    def __init__(
        self,
        board: Board,
        variant: Variant = "matrix_classic",
        directive_element: DirectiveElement = "none",
        distance_metric: DistanceMetric = "euclidean",
        board_margin_mm: float = 5.0,
        min_clearance_mm: float = 1.0,
        grid_step_mm: float = 1.27,
        local_optimization: LocalOptimization = "off",
        max_workers: int = 1,
        max_iterations: int = 50,
        neighbors: int = 8,
        chain_lambda: int = 0,
        initial_mode: InitialMode = "grid_fill",
        max_grid_positions: int = 100_000,
        max_free_candidates: int = 2000,
        max_local_passes: int = 20,
        progress: Callable[[str, float], None] | None = None,
    ):
        if variant not in VARIANTS:
            raise ValueError(
                "variant должен быть одним из: " + ", ".join(VARIANTS)
            )
        if directive_element not in DIRECTIVE_LABELS:
            raise ValueError(
                "directive_element должен быть одним из: "
                + ", ".join(DIRECTIVE_LABELS)
            )
        if distance_metric not in ("euclidean", "manhattan"):
            raise ValueError(
                "distance_metric должен быть 'euclidean' или 'manhattan'"
            )
        if local_optimization not in _LOCAL_STEP_FACTOR:
            raise ValueError(
                "local_optimization должен быть 'off', 'C', 'C/2' или 'C/4'"
            )
        if not 1 <= int(max_workers) <= _MAX_WORKERS_LIMIT:
            raise ValueError(
                "max_workers должен быть в диапазоне от 1 до "
                f"{_MAX_WORKERS_LIMIT}; результат детерминирован "
                "при любом числе потоков"
            )
        if not math.isfinite(float(grid_step_mm)) or grid_step_mm <= 0:
            raise ValueError("grid_step_mm должен быть конечным числом больше нуля")
        if not math.isfinite(float(board_margin_mm)) or board_margin_mm < 0:
            raise ValueError("board_margin_mm должен быть неотрицательным числом")
        if not math.isfinite(float(min_clearance_mm)) or min_clearance_mm < 0:
            raise ValueError("min_clearance_mm должен быть неотрицательным числом")
        if int(max_iterations) < 1:
            raise ValueError("max_iterations должен быть не меньше 1")
        if int(neighbors) < 1:
            raise ValueError("neighbors должен быть не меньше 1")
        if int(chain_lambda) < -1:
            raise ValueError("chain_lambda должен быть не меньше -1")
        if initial_mode not in ("grid_fill", "keep_current"):
            raise ValueError(
                "initial_mode должен быть 'grid_fill' или 'keep_current'"
            )
        if int(max_grid_positions) < 1:
            raise ValueError("max_grid_positions должен быть не меньше 1")
        if int(max_free_candidates) < 0:
            raise ValueError("max_free_candidates должен быть не меньше 0")
        if int(max_local_passes) < 1:
            raise ValueError("max_local_passes должен быть не меньше 1")

        self.board = board
        self.modules: list[Footprint] = list(board.modules)
        self.n = len(self.modules)

        self.variant: Variant = variant
        self.directive_element: DirectiveElement = directive_element
        self.metric: DistanceMetric = distance_metric
        self.margin = float(board_margin_mm)          # A
        self.clearance = float(min_clearance_mm)      # B
        self.grid_step = float(grid_step_mm)          # C
        self.local_optimization: LocalOptimization = local_optimization
        self.local_step_factor = _LOCAL_STEP_FACTOR[local_optimization]
        self.max_workers = int(max_workers)
        self.max_iterations = int(max_iterations)
        self.neighbors = int(neighbors)
        self.chain_lambda = int(chain_lambda)
        self.initial_mode: InitialMode = initial_mode
        self.max_grid_positions = int(max_grid_positions)
        self.max_free_candidates = int(max_free_candidates)
        self.max_local_passes = int(max_local_passes)
        self.progress = progress

        # --- состояние размещения (заполняется в run) -------------------
        self.R = np.zeros((self.n, self.n), dtype=np.float64)
        self.nets_per_module: list[set[int]] = [set() for _ in range(self.n)]
        self.net_modules: dict[int, list[int]] = {}
        # Компактные структуры цепей для MST-критерия (заполняются в
        # _build_connectivity_matrix): члены каждой цепи (ρ ≥ 2) и список
        # цепей каждого корпуса в сквозной индексации 0..M-1.
        self._net_members: list[np.ndarray] = []
        self._module_nets: list[list[int]] = []
        self.offset = np.zeros((self.n, 2), dtype=np.float64)
        self.half = np.zeros((self.n, 2), dtype=np.float64)
        self.area = np.zeros(self.n, dtype=np.float64)
        self.origin = np.zeros((self.n, 2), dtype=np.float64)
        self.center = np.zeros((self.n, 2), dtype=np.float64)
        self.fixed = np.zeros(self.n, dtype=bool)
        self.fixed_idx: int | None = None
        self.node_xy = np.zeros((0, 2), dtype=np.float64)
        self.node_of = np.full(self.n, -1, dtype=int)
        self.free_mask = np.zeros(0, dtype=bool)

        self._pool: ThreadPoolExecutor | None = None
        self.score_history: list[float] = []

    # ------------------------------------------------------------------
    # Инфраструктура многопоточности (детерминированная)
    # ------------------------------------------------------------------
    def _shared_pool(self) -> ThreadPoolExecutor:
        """Ленивый пул потоков; создаётся только при max_workers > 1."""
        if self._pool is None:
            self._pool = ThreadPoolExecutor(
                max_workers=self.max_workers,
                thread_name_prefix="pairwise-placement",
            )
        return self._pool

    def _map_chunks(self, fn, items):
        """Детерминированный параллельный map по блокам элементов.

        Элементы делятся на ``max_workers`` непрерывных блоков (np.array_split),
        каждый блок обрабатывается чистой функцией ``fn``, результаты
        склеиваются в исходном порядке. Порядок и значения результата не
        зависят от числа потоков. При max_workers == 1 или маленьком объёме
        данных вычисление выполняется последовательно.
        """
        items = list(items)
        if not items:
            return []
        if self.max_workers == 1 or len(items) < 2 * _CHUNK_MIN:
            return [fn(items)]
        chunks = [c for c in np.array_split(items, self.max_workers) if len(c)]
        pool = self._shared_pool()
        return list(pool.map(fn, chunks))

    def _report(self, stage: str, fraction: float) -> None:
        if self.progress is not None:
            self.progress(stage, min(1.0, max(0.0, fraction)))

    # ------------------------------------------------------------------
    # Подготовка данных
    # ------------------------------------------------------------------
    def _build_connectivity_matrix(self) -> None:
        """Матрица связности r_ij — формула (3.3.2), как в AutoPlacer.

        ρ_s — число различных корпусов цепи s, P_s — число падов цепи,
        ω_s = P_s / P_ср, вклад цепи: ((ρ_s + λ) / ρ_s) · ω_s.
        """
        net_to_modules: dict[int, list[int]] = {}
        net_pad_count: dict[int, int] = {}
        self.nets_per_module = []

        for module_idx, footprint in enumerate(self.modules):
            module_nets: set[int] = set()
            for pad in footprint.pads:
                net = int(pad.net)
                if net <= 0:
                    continue
                module_nets.add(net)
                net_pad_count[net] = net_pad_count.get(net, 0) + 1
            self.nets_per_module.append(module_nets)
            for net in module_nets:
                net_to_modules.setdefault(net, []).append(module_idx)

        self.net_modules = {
            net: mods for net, mods in net_to_modules.items() if len(mods) >= 2
        }

        # Компактная индексация цепей для MST-критерия: 0..M-1, только
        # цепи с двумя и более корпусами (у одиночных MST = 0 всегда).
        nets_sorted = sorted(self.net_modules)
        net_index = {net: c for c, net in enumerate(nets_sorted)}
        self._net_members = [
            np.array(sorted(self.net_modules[net]), dtype=np.int64)
            for net in nets_sorted
        ]
        self._module_nets = [
            [
                net_index[net]
                for net in sorted(self.nets_per_module[i])
                if net in net_index
            ]
            for i in range(self.n)
        ]

        pad_counts = [c for c in net_pad_count.values() if c > 0]
        average_pads = (
            float(sum(pad_counts)) / len(pad_counts) if pad_counts else 0.0
        )

        self.R.fill(0.0)
        for net, module_indices in net_to_modules.items():
            rho = len(module_indices)
            if rho < 2:
                continue
            omega = (
                net_pad_count[net] / average_pads if average_pads > 0 else 1.0
            )
            weight = ((rho + self.chain_lambda) / rho) * omega
            for a in range(rho):
                i = module_indices[a]
                for b in range(a + 1, rho):
                    j = module_indices[b]
                    self.R[i, j] += weight
                    self.R[j, i] += weight

    def _build_geometry(self) -> None:
        """Смещение центра bbox относительно origin и полуразмеры bbox."""
        for idx, fp in enumerate(self.modules):
            bbox = _local_bbox(fp)
            if bbox is None:
                # Заглушка ±5 мм — как в AutoPlacer._get_component_bbox.
                self.offset[idx] = (0.0, 0.0)
                self.half[idx] = (5.0, 5.0)
                self.area[idx] = 100.0
                continue
            x1, y1, x2, y2 = bbox
            self.offset[idx] = ((x1 + x2) / 2.0, (y1 + y2) / 2.0)
            self.half[idx] = ((x2 - x1) / 2.0, (y2 - y1) / 2.0)
            self.area[idx] = max(0.0, (x2 - x1) * (y2 - y1))

    def _board_bounds(self) -> tuple[float, float, float, float]:
        """Границы платы по слою Edge.Cuts (fallback — как в AutoPlacer)."""
        edge = [d for d in self.board.drawings if d.layer == "Edge.Cuts"]
        if not edge:
            if self.modules:
                xs = [float(fp.po_x) for fp in self.modules]
                ys = [float(fp.po_y) for fp in self.modules]
                min_x, max_x = min(xs), max(xs)
                min_y, max_y = min(ys), max(ys)
                if math.isclose(min_x, max_x):
                    min_x -= 50.0
                    max_x += 50.0
                if math.isclose(min_y, max_y):
                    min_y -= 50.0
                    max_y += 50.0
                return min_x, min_y, max_x, max_y
            return 0.0, 0.0, 100.0, 100.0

        xs: list[float] = []
        ys: list[float] = []
        for drawing in edge:
            if drawing.shape in (1, 2):
                radius = math.hypot(
                    drawing.x2 - drawing.x1, drawing.y2 - drawing.y1
                )
                xs.extend((drawing.x1 - radius, drawing.x1 + radius))
                ys.extend((drawing.y1 - radius, drawing.y1 + radius))
            else:
                xs.extend((drawing.x1, drawing.x2))
                ys.extend((drawing.y1, drawing.y2))
        return min(xs), min(ys), max(xs), max(ys)

    def _build_grid(self) -> None:
        """Узлы монтажного пространства: сетка с шагом C внутри A-отступа."""
        min_x, min_y, max_x, max_y = self._board_bounds()
        x_min = min_x + self.margin
        y_min = min_y + self.margin
        x_max = max_x - self.margin
        y_max = max_y - self.margin
        if x_max < x_min - _BOUNDS_EPS_MM or y_max < y_min - _BOUNDS_EPS_MM:
            raise ValueError(
                "Отступ A не оставляет монтажного пространства: "
                "уменьшите A или увеличьте контур платы."
            )

        step = self.grid_step
        nodes = np.zeros((0, 2), dtype=np.float64)
        for _ in range(_MAX_GRID_REFINEMENTS + 1):
            nodes = AutoPlacer._generate_grid_points(
                x_min, x_max, y_min, y_max, step, self.max_grid_positions
            )
            if len(nodes) >= self.n:
                break
            # Узлов меньше, чем корпусов, — уменьшаем шаг сетки вдвое.
            step /= 2.0
        if len(nodes) < self.n:
            raise ValueError(
                "Не удалось построить сетку монтажного пространства, "
                f"содержащую {self.n} узлов (шаг C={self.grid_step} мм). "
                "Уменьшите шаг C или отступ A."
            )

        self.node_xy = np.asarray(nodes, dtype=np.float64)
        self.free_mask = np.ones(len(self.node_xy), dtype=bool)
        self.node_of = np.full(self.n, -1, dtype=int)

    # ------------------------------------------------------------------
    # Начальное размещение
    # ------------------------------------------------------------------
    def _choose_fixed_module(self) -> None:
        """Директивный элемент: фиксируется и не участвует в перестановках."""
        self.fixed.fill(False)
        self.fixed_idx = None
        if self.n == 0:
            return
        if self.directive_element == "largest":
            self.fixed_idx = int(np.argmax(self.area))
        elif self.directive_element == "most_connected":
            scores = self.R.sum(axis=1)
            self.fixed_idx = int(np.argmax(scores))
        if self.fixed_idx is not None:
            self.fixed[self.fixed_idx] = True

    def _initial_placement(self) -> None:
        """Начальное размещение на узлах сетки.

        ``grid_fill`` — произвольное начальное размещение: модули занимают
        узлы сетки в порядке удаления от центра платы (без учёта связей);
        директивный корпус размещается первым.

        ``keep_current`` — минимальное возмущение текущего состояния: каждый
        корпус притягивается к ближайшему свободному узлу, у которого прошло
        геометрические проверки. Корпус, не нашедший допустимого узла,
        остаётся на текущей непрерывной позиции (без узла).
        """
        self.origin = np.array(
            [[float(fp.po_x), float(fp.po_y)] for fp in self.modules],
            dtype=np.float64,
        ).reshape(self.n, 2)
        self.center = self.origin + self.offset

        if self.n == 0:
            return

        self._choose_fixed_module()

        min_x, min_y, max_x, max_y = self._board_bounds()
        board_center = np.array(
            [(min_x + max_x) / 2.0, (min_y + max_y) / 2.0],
            dtype=np.float64,
        )

        if self.initial_mode == "grid_fill":
            distances = _distance_matrix(
                self.node_xy, board_center[None, :], self.metric
            )[:, 0]
            node_order = sorted(
                range(len(self.node_xy)),
                key=lambda k: (float(distances[k]), k),
            )
            order = list(range(self.n))
            if self.fixed_idx is not None:
                order.remove(self.fixed_idx)
                order.insert(0, self.fixed_idx)

            assigned: dict[int, int] = {}
            for idx in order:
                placed = False
                for node_i in node_order:
                    if node_i in assigned:
                        continue
                    candidate = self.node_xy[node_i]
                    if not self._positions_ok(idx, candidate[None, :])[0]:
                        continue
                    self.origin[idx] = candidate - self.offset[idx]
                    self.center[idx] = candidate
                    self.node_of[idx] = node_i
                    self.free_mask[node_i] = False
                    assigned[node_i] = idx
                    placed = True
                    break
                if not placed:
                    raise ValueError(
                        "Не удалось разместить корпус "
                        f"{_module_display_name(self.modules[idx])} на сетке "
                        "монтажного пространства без нарушения отступа A "
                        "и зазора B. Уменьшите A/B или шаг C."
                    )
        else:  # keep_current
            order = list(range(self.n))
            if self.fixed_idx is not None:
                order.remove(self.fixed_idx)
                order.insert(0, self.fixed_idx)

            for idx in order:
                deltas = _distance_matrix(
                    self.node_xy, self.center[idx][None, :], self.metric
                )[:, 0]
                node_order = sorted(
                    range(len(self.node_xy)),
                    key=lambda k: (float(deltas[k]), k),
                )
                for node_i in node_order:
                    if not self.free_mask[node_i]:
                        continue
                    candidate = self.node_xy[node_i]
                    if not self._positions_ok(idx, candidate[None, :])[0]:
                        continue
                    self.origin[idx] = candidate - self.offset[idx]
                    self.center[idx] = candidate
                    self.node_of[idx] = node_i
                    self.free_mask[node_i] = False
                    break
                # Не нашёл допустимый узел — остаётся на текущей позиции.

    # ------------------------------------------------------------------
    # Геометрическая допустимость
    # ------------------------------------------------------------------
    def _positions_ok(
        self,
        idx: int,
        centers: np.ndarray,
        exclude: int = -1,
    ) -> np.ndarray:
        """Допустимость позиций корпуса idx (вектор по блоку кандидатов).

        Проверяются отступ A (bbox внутри контура, сжатого на A) и зазор B
        (расширенные на B/2 bbox не пересекаются с bbox остальных корпусов).
        Логика повторяет ``AutoPlacer._in_bounds`` и ``_check_overlap``.
        """
        centers = np.asarray(centers, dtype=np.float64).reshape(-1, 2)
        ok = np.ones(len(centers), dtype=bool)

        hx, hy = self.half[idx]
        min_x, min_y, max_x, max_y = self._board_bounds()
        margin = self.margin
        eps = _BOUNDS_EPS_MM
        ok &= (
            (centers[:, 0] - hx >= min_x + margin - eps)
            & (centers[:, 1] - hy >= min_y + margin - eps)
            & (centers[:, 0] + hx <= max_x - margin + eps)
            & (centers[:, 1] + hy <= max_y - margin + eps)
        )

        others = [
            k for k in range(self.n) if k != idx and k != exclude
        ]
        if others and ok.any():
            other_centers = self.center[others]              # (m,2)
            sum_x = self.half[others, 0] + hx + self.clearance
            sum_y = self.half[others, 1] + hy + self.clearance

            for start in range(0, len(centers), 256):
                block = centers[start:start + 256]
                dx = np.abs(block[None, :, 0] - other_centers[:, None, 0])
                dy = np.abs(block[None, :, 1] - other_centers[:, None, 1])
                overlap = (dx < sum_x[:, None] - _GEOM_EPS) & (
                    dy < sum_y[:, None] - _GEOM_EPS
                )
                ok[start:start + 256] &= ~overlap.any(axis=0)

        return ok

    def _swap_legal(self, i: int, j: int) -> bool:
        """Обмен центрами i и j допустим по A и B (партнёр исключается)."""
        if not self._positions_ok(i, self.center[j][None, :], exclude=j)[0]:
            return False
        return self._positions_ok(j, self.center[i][None, :], exclude=i)[0]

    def _move_legal(self, idx: int, position: np.ndarray) -> bool:
        """Перенос корпуса idx в позицию допустим по A и B."""
        return bool(self._positions_ok(idx, np.asarray(position)[None, :])[0])

    # ------------------------------------------------------------------
    # Критерий и MST-метрика
    # ------------------------------------------------------------------
    def _score(self) -> float:
        """Текущее значение критерия оптимизации.

        Суммарная длина MST цепей в рабочей метрике — тот же критерий,
        по которому принимаются решения и который попадает в таблицы
        отчёта.
        """
        if self.n < 2:
            return 0.0
        return self._mst_score(self.metric)

    def _mst_score(self, metric: DistanceMetric = "euclidean") -> float:
        """Сопоставимая метрика: сумма MST цепей по центрам корпусов.

        Один центр на корпус — как в отчёте существующего авторазмещения
        (``PlacementResult``). Метрика расстояния выбирается параметром:
        таблицы статистики используют и евклидов, и манхэттенский варианты.
        """
        if self.n < 2:
            return 0.0
        total = 0.0
        for mods in self.net_modules.values():
            points = [tuple(self.center[i]) for i in mods]
            if len(points) >= 2:
                total += AutoPlacer._mst_length(points, metric)
        return total

    # ------------------------------------------------------------------
    # Приращения
    # ------------------------------------------------------------------
    def _free_node_positions(self) -> np.ndarray:
        """Координаты свободных узлов сетки (m,2)."""
        free_indices = np.flatnonzero(self.free_mask)
        if not len(free_indices):
            return np.zeros((0, 2), dtype=np.float64)
        return self.node_xy[free_indices]

    def _free_node_indices(self) -> np.ndarray:
        return np.flatnonzero(self.free_mask)

    def _free_node_order_for_module(
        self, idx: int, free_positions: np.ndarray
    ) -> np.ndarray:
        """Свободные узлы, рассматриваемые для корпуса idx.

        Не более ``max_free_candidates`` ближайших к корпусу узлов
        (0 — без ограничения); порядок детерминированный.
        """
        total = len(free_positions)
        cap = self.max_free_candidates
        if cap and total > cap:
            dist = _distance_matrix(
                free_positions, self.center[idx][None, :], self.metric
            )[:, 0]
            return np.argsort(dist, kind="stable")[:cap]
        return np.arange(total)

    def _swap_mst_deltas_for_pairs(self, pairs: np.ndarray) -> np.ndarray:
        """ΔL обменов пар по сумме MST затронутых цепей."""
        return swap_delta_mst(
            self.center,
            self._net_members,
            self._module_nets,
            pairs,
            self.metric,
        )

    def _move_mst_deltas_for_module(
        self, idx: int, positions: np.ndarray
    ) -> np.ndarray:
        """ΔL переносов корпуса idx по сумме MST его цепей."""
        positions = np.asarray(positions, dtype=np.float64)
        if not len(positions):
            return np.zeros(0, dtype=np.float64)
        pieces = self._map_chunks(
            lambda block: move_delta_mst(
                self.center,
                self._net_members,
                self._module_nets,
                idx,
                block,
                self.metric,
            ),
            list(positions),
        )
        return np.concatenate(pieces)

    # ------------------------------------------------------------------
    # Применение действий
    # ------------------------------------------------------------------
    def _apply_swap(self, i: int, j: int) -> None:
        """Обмен геометрическими центрами корпусов i и j.

        Origin пересчитывается индивидуально: origin_new = центр_приёмник −
        смещение центра корпуса относительно собственного origin.
        """
        center_i = self.center[i].copy()
        center_j = self.center[j].copy()
        self.center[i] = center_j
        self.center[j] = center_i
        self.origin[i] = center_j - self.offset[i]
        self.origin[j] = center_i - self.offset[j]
        self.node_of[i], self.node_of[j] = self.node_of[j], self.node_of[i]

    def _apply_move(self, idx: int, position: np.ndarray) -> None:
        """Перенос корпуса idx в позицию (узел сетки или точка доводки)."""
        old_node = self.node_of[idx]
        if old_node >= 0:
            self.free_mask[old_node] = True
        self.center[idx] = np.asarray(position, dtype=np.float64)
        self.origin[idx] = self.center[idx] - self.offset[idx]
        self.node_of[idx] = -1
        # Если новая позиция точно совпадает со свободным узлом — занять его.
        if len(self.node_xy):
            node = int(np.argmin(
                ((self.node_xy - self.center[idx]) ** 2).sum(axis=1)
            ))
            if math.isclose(
                float(((self.node_xy[node] - self.center[idx]) ** 2).sum()),
                0.0,
                abs_tol=1e-9,
            ) and self.free_mask[node]:
                self.node_of[idx] = node
                self.free_mask[node] = False

    # ------------------------------------------------------------------
    # Вариант «матричный» (классический / обновлённый)
    # ------------------------------------------------------------------
    def _run_matrix(self, extended: bool) -> tuple[int, int]:
        """Батчевые итерации матричного варианта. Возвращает (обмены, переносы)."""
        swaps = 0
        moves = 0

        for iteration in range(self.max_iterations):
            candidates: list[tuple[float, int, int, int]] = []

            # ΔL обменов по сумме MST затронутых цепей: пары с
            # директивным корпусом исключаются маской; отрицательное
            # значение — выигрыш.
            rows, cols = np.triu_indices(self.n, k=1)
            open_pair = ~(self.fixed[rows] | self.fixed[cols])
            pairs = np.stack(
                (rows[open_pair], cols[open_pair]), axis=1
            )
            values = self._swap_mst_deltas_for_pairs(pairs)
            for k in np.flatnonzero(values < -_EPS_MM):
                candidates.append(
                    (float(values[k]), 0,
                     int(pairs[k, 0]), int(pairs[k, 1]))
                )

            if extended:
                free_positions = self._free_node_positions()
                if len(free_positions):
                    free_indices = self._free_node_indices()
                    movable_indices = [
                        i for i in range(self.n) if not self.fixed[i]
                    ]
                    # ΔL переносов по сумме MST цепей корпуса
                    # (не более max_free_candidates ближайших узлов).
                    for idx in movable_indices:
                        order = self._free_node_order_for_module(
                            idx, free_positions
                        )
                        if not len(order):
                            continue
                        deltas = self._move_mst_deltas_for_module(
                            idx, free_positions[order]
                        )
                        for k in np.flatnonzero(deltas < -_EPS_MM):
                            candidates.append(
                                (float(deltas[k]), 1, idx,
                                 int(free_indices[order[k]]))
                            )

            if not candidates:
                break

            # Жадный отбор максимального набора независимых ходов: пары
            # сортируются по возрастанию ΔL (наибольшее улучшение первым);
            # модули кандидата не должны пересекаться с уже принятыми и не
            # должны быть связаны с ними (r = 0) — учебник, РАЗДЕЛ 3.5.
            candidates.sort(key=lambda c: (c[0], c[1], c[2], c[3]))
            used_modules: set[int] = set()
            accepted_modules: set[int] = set()
            used_targets: set[int] = set()
            applied_here = 0

            for value, kind, a, b in candidates:
                mods = (a, b) if kind == 0 else (a,)
                if any(m in used_modules for m in mods):
                    continue
                if kind == 1 and (b in used_targets or not self.free_mask[b]):
                    continue
                if any(
                    self.R[m, c] > 0.0
                    for m in mods
                    for c in accepted_modules
                    if c != m
                ):
                    continue
                if kind == 0:
                    if not self._swap_legal(a, b):
                        continue
                    self._apply_swap(a, b)
                    swaps += 1
                else:
                    if not self._move_legal(a, self.node_xy[b]):
                        continue
                    self._apply_move(a, self.node_xy[b])
                    moves += 1
                used_modules.update(mods)
                accepted_modules.update(mods)
                applied_here += 1
                if kind == 1:
                    used_targets.add(b)

            self.score_history.append(self._score())
            self._report(
                f"Итерация {iteration + 1} ({VARIANT_LABELS[self.variant]})",
                0.15 + 0.7 * (iteration + 1) / self.max_iterations,
            )
            if applied_here == 0:
                break

        return swaps, moves

    # ------------------------------------------------------------------
    # Вариант «упорядоченный» (классический / обновлённый)
    # ------------------------------------------------------------------
    def _ordered_order(self) -> list[int]:
        """Подвижные корпуса по убыванию взвешенной связности (3.4.6)."""
        movable = [i for i in range(self.n) if not self.fixed[i]]
        return sorted(
            movable, key=lambda i: (-float(self.R[i].sum()), i)
        )

    def _nearest_neighbors(self, idx: int) -> list[int]:
        """K ближайших подвижных соседей корпуса (детерминированный порядок)."""
        others = [i for i in range(self.n) if i != idx and not self.fixed[i]]
        if not others:
            return []
        others_arr = np.array(others, dtype=np.int64)
        dist = _distance_matrix(
            self.center[others_arr], self.center[idx][None, :], self.metric
        )[:, 0]
        ranked = sorted(
            range(len(others)), key=lambda k: (float(dist[k]), int(others[k]))
        )
        return [int(others[k]) for k in ranked[: self.neighbors]]

    def _run_ordered(self, extended: bool) -> tuple[int, int]:
        """Проходы упорядоченного варианта. Возвращает (обмены, переносы)."""
        swaps = 0
        moves = 0
        order = self._ordered_order()

        for iteration in range(self.max_iterations):
            changed = False
            for idx in order:
                candidates: list[tuple[float, int, int]] = []

                neighbors = self._nearest_neighbors(idx)
                if neighbors:
                    pairs = np.array(
                        [(idx, j) for j in neighbors], dtype=np.int64
                    ).reshape(-1, 2)
                    values = self._swap_mst_deltas_for_pairs(pairs)
                    for k, j in enumerate(neighbors):
                        if values[k] < -_EPS_MM:
                            candidates.append(
                                (float(values[k]), 0, int(j))
                            )

                if extended:
                    free_positions = self._free_node_positions()
                    if len(free_positions):
                        deltas = self._move_mst_deltas_for_module(
                            idx, free_positions
                        )
                        free_indices = self._free_node_indices()
                        if self.max_free_candidates and len(deltas) > (
                            self.max_free_candidates
                        ):
                            dist_to_module = _distance_matrix(
                                free_positions,
                                self.center[idx][None, :],
                                self.metric,
                            )[:, 0]
                            allowed = sorted(
                                range(len(deltas)),
                                key=lambda k: (
                                    float(dist_to_module[k]), k
                                ),
                            )[: self.max_free_candidates]
                        else:
                            allowed = list(range(len(deltas)))
                        for k in allowed:
                            if deltas[k] < -_EPS_MM:
                                candidates.append(
                                    (float(deltas[k]), 1,
                                     int(free_indices[k]))
                                )

                if not candidates:
                    continue

                # Лучшее улучшающее действие среди соседей/узлов; при
                # равенстве значений — детерминированный порядок (тип,
                # индекс). Недопустимые по геометрии пропускаются.
                candidates.sort(key=lambda c: (c[0], c[1], c[2]))
                applied = False
                for value, kind, target in candidates:
                    if kind == 0:
                        if self._swap_legal(idx, target):
                            self._apply_swap(idx, target)
                            swaps += 1
                            applied = True
                            break
                    else:
                        if self.free_mask[target] and self._move_legal(
                            idx, self.node_xy[target]
                        ):
                            self._apply_move(idx, self.node_xy[target])
                            moves += 1
                            applied = True
                            break
                if applied:
                    changed = True

            self.score_history.append(self._score())
            self._report(
                f"Проход {iteration + 1} ({VARIANT_LABELS[self.variant]})",
                0.15 + 0.7 * (iteration + 1) / self.max_iterations,
            )
            if not changed:
                break

        return swaps, moves

    # ------------------------------------------------------------------
    # Локальная оптимизация (доводка)
    # ------------------------------------------------------------------
    def _local_optimization(self) -> int:
        """Доводка микросмещениями d ∈ {C, C/2, C/4}. Число применённых шагов."""
        if self.local_step_factor <= 0.0 or self.n == 0:
            return 0
        step = self.local_step_factor * self.grid_step
        offsets = (
            (step, 0.0), (-step, 0.0), (0.0, step), (0.0, -step)
        )
        applied = 0

        for _ in range(self.max_local_passes):
            changed = False
            for idx in self._ordered_order():
                base = self.center[idx]
                block = np.array(
                    [base + np.array(off) for off in offsets],
                    dtype=np.float64,
                )
                deltas = self._move_mst_deltas_for_module(idx, block)
                ranked = sorted(
                    range(len(offsets)),
                    key=lambda k: (float(deltas[k]), k),
                )
                for k in ranked:
                    if deltas[k] >= -_EPS_MM:
                        break
                    candidate = block[k]
                    if self._move_legal(idx, candidate):
                        self._apply_move(idx, candidate)
                        applied += 1
                        changed = True
                        break
            self._report("Локальная оптимизация", 0.9)
            if not changed:
                break

        return applied

    # ------------------------------------------------------------------
    # Основной цикл
    # ------------------------------------------------------------------
    def run(self, apply: bool = True) -> PairwisePlacementResult:
        """Выполнить размещение; при apply=True записать координаты в плату."""
        started = time.perf_counter()

        result = PairwisePlacementResult(
            variant=self.variant,
            execution_time_sec=0.0,
            component_count=self.n,
            movable_count=max(0, self.n),
            distance_metric=self.metric,
            initial_mode=self.initial_mode,
            local_optimization=self.local_optimization,
        )

        if self.n == 0:
            result.execution_time_sec = time.perf_counter() - started
            return result

        self._report("Подготовка данных", 0.02)
        self._build_connectivity_matrix()
        self._build_geometry()
        result.movable_count = self.n - (
            1 if self.directive_element != "none" else 0
        )
        self._build_grid()
        self._report("Начальное размещение", 0.1)
        self._initial_placement()

        result.initial_score_mm = self._score()
        result.initial_mst_mm = self._mst_score()
        result.initial_euclid_mm = self._mst_score("euclidean")
        result.initial_manh_mm = self._mst_score("manhattan")
        self.score_history = [result.initial_score_mm]
        result.iterations = 0

        if self.n == 1 or result.movable_count == 0:
            result.after_swaps_score_mm = result.initial_score_mm
            result.final_score_mm = result.initial_score_mm
            result.final_mst_mm = result.initial_mst_mm
            result.after_swaps_euclid_mm = result.initial_euclid_mm
            result.after_swaps_manh_mm = result.initial_manh_mm
            result.final_euclid_mm = result.initial_euclid_mm
            result.final_manh_mm = result.initial_manh_mm
            result.final_origins = [
                (float(x), float(y)) for x, y in self.origin
            ]
            if apply:
                self._write_origins()
                result.applied = True
            result.execution_time_sec = time.perf_counter() - started
            self._report("Готово", 1.0)
            return result

        swaps_started = time.perf_counter()
        if self.variant in ("matrix_classic", "matrix_extended"):
            swaps, moves = self._run_matrix(
                extended=self.variant == "matrix_extended"
            )
        else:
            swaps, moves = self._run_ordered(
                extended=self.variant == "ordered_extended"
            )
        result.swaps_time_sec = time.perf_counter() - swaps_started
        result.iterations = len(self.score_history) - 1
        result.swaps_applied = swaps
        result.moves_applied = moves
        result.after_swaps_score_mm = self.score_history[-1]
        result.after_swaps_euclid_mm = self._mst_score("euclidean")
        result.after_swaps_manh_mm = self._mst_score("manhattan")

        local_started = time.perf_counter()
        local_applied = self._local_optimization()
        result.local_opt_time_sec = time.perf_counter() - local_started
        result.local_opt_applied = local_applied
        result.final_score_mm = self._score()
        result.final_mst_mm = self._mst_score()
        result.final_euclid_mm = self._mst_score("euclidean")
        result.final_manh_mm = self._mst_score("manhattan")
        result.final_origins = [
            (float(x), float(y)) for x, y in self.origin
        ]
        result.fixed_name = (
            _module_display_name(self.modules[self.fixed_idx])
            if self.fixed_idx is not None
            else ""
        )

        if apply:
            self._write_origins()
            result.applied = True

        result.execution_time_sec = time.perf_counter() - started
        self._report("Готово", 1.0)
        return result

    def _write_origins(self) -> None:
        """Записать рассчитанные origins в корпуса платы (мм)."""
        for idx, fp in enumerate(self.modules):
            fp.po_x = float(self.origin[idx, 0])
            fp.po_y = float(self.origin[idx, 1])

    def close(self) -> None:
        """Освободить пул потоков (для повторного использования процесса)."""
        if self._pool is not None:
            self._pool.shutdown(wait=True)
            self._pool = None


# ----------------------------------------------------------------------
# Публичные обёртки
# ----------------------------------------------------------------------
def pairwise_place_board(
    board: Board,
    variant: Variant = "matrix_classic",
    directive_element: DirectiveElement = "none",
    distance_metric: DistanceMetric = "euclidean",
    board_margin_mm: float = 5.0,
    min_clearance_mm: float = 1.0,
    grid_step_mm: float = 1.27,
    local_optimization: LocalOptimization = "off",
    max_workers: int = 1,
    max_iterations: int = 50,
    neighbors: int = 8,
    chain_lambda: int = 0,
    initial_mode: InitialMode = "grid_fill",
    max_grid_positions: int = 100_000,
    max_free_candidates: int = 2000,
    max_local_passes: int = 20,
    apply: bool = True,
    progress: Callable[[str, float], None] | None = None,
) -> PairwisePlacementResult:
    """Публичная обёртка над PairwisePlacer.run()."""
    placer = PairwisePlacer(
        board=board,
        variant=variant,
        directive_element=directive_element,
        distance_metric=distance_metric,
        board_margin_mm=board_margin_mm,
        min_clearance_mm=min_clearance_mm,
        grid_step_mm=grid_step_mm,
        local_optimization=local_optimization,
        max_workers=max_workers,
        max_iterations=max_iterations,
        neighbors=neighbors,
        chain_lambda=chain_lambda,
        initial_mode=initial_mode,
        max_grid_positions=max_grid_positions,
        max_free_candidates=max_free_candidates,
        max_local_passes=max_local_passes,
        progress=progress,
    )
    try:
        return placer.run(apply=apply)
    finally:
        placer.close()


def compare_variants(
    board: Board,
    variants: tuple[Variant, ...] = VARIANTS,
    **common_params,
) -> list[PairwisePlacementResult]:
    """Прогнать несколько вариантов на одинаковых начальных условиях.

    Плата не изменяется (apply=False); все варианты стартуют с одного и
    того же начального размещения, заданного параметрами common_params.
    """
    results: list[PairwisePlacementResult] = []
    for variant in variants:
        results.append(
            pairwise_place_board(board, variant=variant, apply=False,
                                 **common_params)
        )
    return results

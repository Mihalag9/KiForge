"""Диалог настроек и результатов размещения парными перестановками.

Модуль ДОБАВЛЯЕТ отдельный пункт инструментов и не изменяет существующий
диалог авторазмещения (``ui/auto_placement_dialog.py``).
"""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFormLayout,
    QHeaderView,
    QLabel,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from core.pairwise_placement import (
    DIRECTIVE_LABELS,
    VARIANT_LABELS,
    PairwisePlacementResult,
)


class PairwisePlacementSettingsDialog(QDialog):
    """Настройки варианта парных перестановок, геометрии и потоков."""

    COMPARE_ALL = "__compare_all__"

    def __init__(self, parent=None, module_count: int = 0):
        super().__init__(parent)
        self.setWindowTitle("Размещение парными перестановками")
        self.setModal(True)
        self.setMinimumWidth(580)

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 16, 16, 16)
        root.setSpacing(12)

        description = QLabel(
            "Итерационное улучшение размещения: обмен геометрическими "
            "центрами корпусов и перенос в свободные узлы сетки по матрице "
            "выигрышей ΔL (4 варианта по ТЗ). Существующее авторазмещение "
            "по связности остаётся доступным в исходном виде."
        )
        description.setWordWrap(True)
        root.addWidget(description)

        form = QFormLayout()
        form.setSpacing(9)
        root.addLayout(form)

        self.variant_combo = QComboBox()
        for key, label in VARIANT_LABELS.items():
            self.variant_combo.addItem(label, key)
        self.variant_combo.addItem(
            "Сравнить все четыре варианта", self.COMPARE_ALL
        )
        self.variant_combo.setToolTip(
            "Матричные варианты на каждой итерации применяют пакет "
            "независимых обменов по матрице ΔL; упорядоченные обходят "
            "корпуса по убыванию связности и ищут лучший обмен среди "
            "ближайших соседей. «Обновлённые» варианты дополнительно "
            "переносят корпуса в свободные узлы сетки."
        )
        form.addRow("Реализация алгоритма:", self.variant_combo)

        self.initial_combo = QComboBox()
        self.initial_combo.addItem(
            "Разместить с нуля (произвольная сетка)", "grid_fill"
        )
        self.initial_combo.addItem(
            "Улучшить текущее размещение (притянуть к сетке)", "keep_current"
        )
        self.initial_combo.setToolTip(
            "Произвольное начальное размещение — лабораторный сценарий "
            "(улучшение «случайной» укладки). «Улучшить текущее» полезно "
            "после размещения по связности: корпуса переносятся к ближайшим "
            "узлам сетки и затем оптимизируются перестановками."
        )
        form.addRow("Начальное размещение:", self.initial_combo)

        self.directive_combo = QComboBox()
        for key, label in DIRECTIVE_LABELS.items():
            self.directive_combo.addItem(label, key)
        self.directive_combo.setToolTip(
            "Директивный элемент фиксируется: он не участвует в обменах и "
            "переносах. Способ выбора — по площади bbox или по сумме "
            "взвешенных связей (строке матрицы r_ij)."
        )
        form.addRow("Директивный (неподвижный) элемент:", self.directive_combo)

        self.distance_combo = QComboBox()
        self.distance_combo.addItem("Евклидова", "euclidean")
        self.distance_combo.addItem("Манхэттенская", "manhattan")
        form.addRow("Метрика расстояния d:", self.distance_combo)

        self.margin_spin = QDoubleSpinBox()
        self.margin_spin.setRange(0.0, 100.0)
        self.margin_spin.setDecimals(2)
        self.margin_spin.setSingleStep(0.5)
        self.margin_spin.setValue(5.0)
        self.margin_spin.setSuffix(" мм")
        self.margin_spin.setToolTip(
            "A — отступ физического Bounding Box корпуса от контура платы "
            "Edge.Cuts."
        )
        form.addRow("A — отступ от контура платы:", self.margin_spin)

        self.clearance_spin = QDoubleSpinBox()
        self.clearance_spin.setRange(0.0, 50.0)
        self.clearance_spin.setDecimals(2)
        self.clearance_spin.setSingleStep(0.25)
        self.clearance_spin.setValue(1.0)
        self.clearance_spin.setSuffix(" мм")
        self.clearance_spin.setToolTip(
            "B — минимальный зазор между Bounding Box соседних корпусов."
        )
        form.addRow("B — зазор между корпусами:", self.clearance_spin)

        self.grid_step_spin = QDoubleSpinBox()
        self.grid_step_spin.setRange(0.05, 100.0)
        self.grid_step_spin.setDecimals(3)
        self.grid_step_spin.setSingleStep(0.25)
        self.grid_step_spin.setValue(1.27)
        self.grid_step_spin.setSuffix(" мм")
        self.grid_step_spin.setToolTip(
            "C — шаг дискретной сетки монтажного пространства. Узлы сетки — "
            "кандидатные позиции центров корпусов; «обновлённые» варианты "
            "переносят корпуса в свободные узлы этой сетки."
        )
        form.addRow("C — шаг сетки:", self.grid_step_spin)

        self.local_opt_combo = QComboBox()
        self.local_opt_combo.addItem("Отключена", "off")
        self.local_opt_combo.addItem("Доводка с шагом d = C", "C")
        self.local_opt_combo.addItem("Доводка с шагом d = C/2", "C/2")
        self.local_opt_combo.addItem("Доводка с шагом d = C/4", "C/4")
        self.local_opt_combo.setToolTip(
            "Локальная оптимизация выполняется после завершения перестановок: "
            "каждый корпус смещается на d ∈ {C, C/2, C/4} по четырём "
            "направлениям, принимаются только улучшающие допустимые шаги."
        )
        form.addRow("Локальная оптимизация:", self.local_opt_combo)

        self.workers_spin = QSpinBox()
        self.workers_spin.setRange(1, 12)
        self.workers_spin.setValue(1)
        self.workers_spin.setToolTip(
            "Количество рабочих потоков: 1–12. Параллелятся только "
            "пакетные оценки кандидатов; применение решений последовательное, "
            "результат детерминирован и не зависит от числа потоков. "
            "Для маленьких плат большие значения не дают выигрыша — "
            "растут только накладные расходы."
        )
        form.addRow("Количество потоков:", self.workers_spin)

        self.iterations_spin = QSpinBox()
        self.iterations_spin.setRange(1, 500)
        self.iterations_spin.setValue(50)
        self.iterations_spin.setToolTip(
            "Максимальное число итераций (проходов). Алгоритм останавливается "
            "раньше, если улучшения исчерпаны."
        )
        form.addRow("Лимит итераций:", self.iterations_spin)

        hint = QLabel(
            "Критерий — суммарная взвешенная длина связей между "
            "геометрическими центрами корпусов: L = ½·ΣΣ r_ij·d_ij "
            "(формула 3.5.3); приращения обменов — по матрице выигрышей "
            "ΔL_ij = 2·r_ij·d_ij + q_ij (3.5.8). Для сопоставления с "
            "авторазмещением по связности дополнительно приводится метрика "
            "суммы MST по цепям."
        )
        hint.setWordWrap(True)
        hint.setStyleSheet("color: #8A93A8;")
        root.addWidget(hint)

        self.buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok
            | QDialogButtonBox.StandardButton.Cancel
        )
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setText(
            "Запустить"
        )
        self.buttons.button(QDialogButtonBox.StandardButton.Cancel).setText(
            "Отмена"
        )
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        root.addWidget(self.buttons)

    def compare_mode(self) -> bool:
        return self.variant_combo.currentData() == self.COMPARE_ALL

    def settings(self) -> dict[str, object]:
        """Параметры в форме, ожидаемой pairwise_place_board()."""
        return {
            "directive_element": self.directive_combo.currentData(),
            "distance_metric": self.distance_combo.currentData(),
            "board_margin_mm": self.margin_spin.value(),
            "min_clearance_mm": self.clearance_spin.value(),
            "grid_step_mm": self.grid_step_spin.value(),
            "local_optimization": self.local_opt_combo.currentData(),
            "max_workers": self.workers_spin.value(),
            "max_iterations": self.iterations_spin.value(),
            "initial_mode": self.initial_combo.currentData(),
        }


class PairwiseResultsDialog(QDialog):
    """Таблица результатов по вариантам размещения."""

    COLUMNS = [
        "Вариант",
        "L до (мм)",
        "L после перестановок (мм)",
        "L итоговое (мм)",
        "Улучшение",
        "MST до (мм)",
        "MST после (мм)",
        "Обменов",
        "Переносов",
        "Итераций",
        "Шагов ЛО",
        "Время (с)",
    ]

    def __init__(
        self,
        results: list[PairwisePlacementResult],
        parent=None,
        note: str = "",
    ):
        super().__init__(parent)
        self.setWindowTitle("Результаты размещения парными перестановками")
        self.setModal(True)
        self.resize(980, 380)

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 16, 16, 16)
        root.setSpacing(10)

        if note:
            note_label = QLabel(note)
            note_label.setWordWrap(True)
            root.addWidget(note_label)

        table = QTableWidget(len(results), len(self.COLUMNS), self)
        table.setHorizontalHeaderLabels(self.COLUMNS)
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        table.horizontalHeader().setSectionResizeMode(
            QHeaderView.ResizeMode.ResizeToContents
        )
        table.horizontalHeader().setStretchLastSection(True)

        best = min(
            (r.final_score_mm for r in results), default=0.0
        )
        for row, r in enumerate(results):
            values = [
                VARIANT_LABELS.get(r.variant, r.variant),
                f"{r.initial_score_mm:.2f}",
                f"{r.after_swaps_score_mm:.2f}",
                f"{r.final_score_mm:.2f}",
                f"{r.improvement_percent:+.1f} %",
                f"{r.initial_mst_mm:.2f}",
                f"{r.final_mst_mm:.2f}",
                str(r.swaps_applied),
                str(r.moves_applied),
                str(r.iterations),
                str(r.local_opt_applied),
                f"{r.execution_time_sec:.3f}",
            ]
            for col, text in enumerate(values):
                item = QTableWidgetItem(text)
                if col == 0:
                    item.setTextAlignment(Qt.AlignmentFlag.AlignLeft
                                          | Qt.AlignmentFlag.AlignVCenter)
                else:
                    item.setTextAlignment(Qt.AlignmentFlag.AlignRight
                                          | Qt.AlignmentFlag.AlignVCenter)
                if len(results) > 1 and abs(r.final_score_mm - best) < 1e-9:
                    item.setBackground(Qt.GlobalColor.darkGreen)
                    item.setForeground(Qt.GlobalColor.white)
                table.setItem(row, col, item)
        root.addWidget(table)

        summary_lines = []
        for r in results:
            fixed = (
                f", неподвижный: {r.fixed_name}" if r.fixed_name else ""
            )
            summary_lines.append(
                f"{VARIANT_LABELS.get(r.variant, r.variant)}: "
                f"{r.initial_score_mm:.2f} → {r.final_score_mm:.2f} мм "
                f"({r.improvement_percent:+.1f} %), обменов "
                f"{r.swaps_applied}, переносов {r.moves_applied}, "
                f"итераций {r.iterations}, начальное размещение — "
                f"{'сетка' if r.initial_mode == 'grid_fill' else 'текущее'}"
                f"{fixed}"
            )
        summary = QLabel("\n".join(summary_lines))
        summary.setWordWrap(True)
        root.addWidget(summary)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Закрыть")
        buttons.accepted.connect(self.accept)
        root.addWidget(buttons)

"""Диалог сбора статистики размещения и формирования таблиц отчёта.

Модуль ДОБАВЛЯЕТ отдельный пункт инструментов: прогон батч-экспериментов
поверх ``core/placement_stats.py`` с выводом таблиц в формате отчёта по
лабораторной работе (Markdown) и экспортом CSV для Excel. Плата не
изменяется — все прогоны выполняются с ``apply=False``.
"""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QThread, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from core.board import Board
from core.placement_stats import (
    DIRECTIVE_LABELS,
    METRIC_LABELS,
    REPORT_VARIANT_LABELS,
    StatsParams,
    StatsRow,
    board_summary,
    rows_to_csv,
    rows_to_markdown,
    run_stats_experiment,
)


class StatsWorker(QThread):
    """Фоновый прогон эксперимента (прогресс и отмена — через сигналы)."""

    progress = Signal(float)
    finished_ok = Signal(object, float, float)
    failed = Signal(str)

    def __init__(
        self,
        board: Board,
        params: StatsParams,
        variants: tuple[str, ...],
        metrics: tuple[str, ...],
        directives: tuple[str, ...],
        workers_list: tuple[int, ...],
        runs: int,
    ) -> None:
        super().__init__()
        self.board = board
        self.params = params
        self.variants = variants
        self.metrics = metrics
        self.directives = directives
        self.workers_list = workers_list
        self.runs = runs
        self._cancelled = False

    def cancel(self) -> None:
        self._cancelled = True

    def run(self) -> None:
        try:
            rows, euclid0, manh0 = run_stats_experiment(
                self.board,
                self.variants,
                self.metrics,
                self.directives,
                self.workers_list,
                self.params,
                runs=self.runs,
                progress_cb=self.progress.emit,
                cancel_cb=lambda: self._cancelled,
            )
            self.finished_ok.emit(rows, euclid0, manh0)
        except Exception as exc:  # noqa: BLE001 — покажем пользователю
            import traceback

            traceback.print_exc()
            self.failed.emit(str(exc))


class PlacementStatsDialog(QDialog):
    """Настройки эксперимента, таблицы отчёта и экспорт CSV/Markdown."""

    def __init__(self, board: Board, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.board = board
        self.worker: StatsWorker | None = None
        self._rows: list[StatsRow] = []
        self._initial_euclid = 0.0
        self._initial_manh = 0.0
        self._params: StatsParams | None = None
        self._runs = 1

        self.setWindowTitle("Статистика размещения (таблицы отчёта)")
        self.resize(1120, 860)

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 16, 16, 16)
        root.setSpacing(10)

        description = QLabel(
            "Перебор реализаций алгоритма, метрики d, способа выбора "
            "директивного элемента и числа потоков с усреднением по "
            "заданному числу прогонов. Плата не изменяется. Результат — "
            "таблицы отчёта: этап размещения (после перестановок) и этап "
            "оптимизации (после доводки), длина связей в обеих метриках."
        )
        description.setWordWrap(True)
        root.addWidget(description)

        form = QFormLayout()
        form.setSpacing(8)
        root.addLayout(form)

        self._spin_a = QDoubleSpinBox()
        self._spin_a.setRange(0.0, 100.0)
        self._spin_a.setDecimals(2)
        self._spin_a.setSuffix(" мм")
        self._spin_a.setValue(2.0)
        form.addRow("A — отступ от контура платы:", self._spin_a)

        self._spin_b = QDoubleSpinBox()
        self._spin_b.setRange(0.0, 100.0)
        self._spin_b.setDecimals(2)
        self._spin_b.setSuffix(" мм")
        self._spin_b.setValue(1.0)
        form.addRow("B — зазор между корпусами:", self._spin_b)

        self._spin_c = QDoubleSpinBox()
        self._spin_c.setRange(0.05, 100.0)
        self._spin_c.setDecimals(3)
        self._spin_c.setSuffix(" мм")
        self._spin_c.setValue(1.27)
        form.addRow("C — шаг сетки:", self._spin_c)

        self._combo_local = QComboBox()
        self._combo_local.addItem("Отключена", "off")
        self._combo_local.addItem("Доводка с шагом d = C", "C")
        self._combo_local.addItem("Доводка с шагом d = C/2", "C/2")
        self._combo_local.addItem("Доводка с шагом d = C/4", "C/4")
        self._combo_local.setCurrentIndex(2)
        form.addRow("Локальная оптимизация:", self._combo_local)

        self._combo_initial = QComboBox()
        self._combo_initial.addItem(
            "Разместить с нуля (произвольная сетка)", "grid_fill"
        )
        self._combo_initial.addItem(
            "Улучшить текущее размещение (притянуть к сетке)", "keep_current"
        )
        form.addRow("Начальное размещение:", self._combo_initial)

        self._spin_iterations = QSpinBox()
        self._spin_iterations.setRange(1, 500)
        self._spin_iterations.setValue(50)
        form.addRow("Лимит итераций:", self._spin_iterations)

        self._spin_runs = QSpinBox()
        self._spin_runs.setRange(1, 100)
        self._spin_runs.setValue(3)
        self._spin_runs.setToolTip(
            "Число прогонов каждой комбинации; результаты усредняются. "
            "Времена выполнения заметно флуктуируют — для устойчивых "
            "средних рекомендуется 3–10 прогонов."
        )
        form.addRow("Прогонов на комбинацию:", self._spin_runs)

        grid = QHBoxLayout()

        box_variants = QGroupBox("Реализации алгоритма")
        va = QVBoxLayout(box_variants)
        self._chk_variants: dict[str, QCheckBox] = {}
        for key, label in REPORT_VARIANT_LABELS.items():
            cb = QCheckBox(label)
            cb.setChecked(True)
            va.addWidget(cb)
            self._chk_variants[key] = cb
        grid.addWidget(box_variants)

        box_metrics = QGroupBox("Метрика d")
        vm = QVBoxLayout(box_metrics)
        self._chk_euclid = QCheckBox("Евклидова")
        self._chk_euclid.setChecked(True)
        vm.addWidget(self._chk_euclid)
        self._chk_manh = QCheckBox("Манхэттенская")
        self._chk_manh.setChecked(True)
        vm.addWidget(self._chk_manh)
        grid.addWidget(box_metrics)

        box_directive = QGroupBox("Директивный элемент")
        vd = QVBoxLayout(box_directive)
        self._chk_largest = QCheckBox("Размер (крупнейший по площади)")
        self._chk_largest.setChecked(True)
        vd.addWidget(self._chk_largest)
        self._chk_connected = QCheckBox("Связность (самый связанный)")
        self._chk_connected.setChecked(True)
        vd.addWidget(self._chk_connected)
        self._chk_none = QCheckBox("Отсутствует")
        self._chk_none.setChecked(False)
        vd.addWidget(self._chk_none)
        grid.addWidget(box_directive)

        box_workers = QGroupBox("Потоки (модифиц. варианты)")
        vw = QVBoxLayout(box_workers)
        self._chk_workers: dict[int, QCheckBox] = {}
        for n in (1, 2, 4, 6, 8, 12):
            cb = QCheckBox(str(n))
            cb.setChecked(n in (1, 2, 4))
            vw.addWidget(cb)
            self._chk_workers[n] = cb
        grid.addWidget(box_workers)

        root.addLayout(grid)

        self._progress = QProgressBar()
        self._progress.setRange(0, 100)
        root.addWidget(self._progress)

        self._result_view = QTextEdit()
        self._result_view.setReadOnly(True)
        self._result_view.setStyleSheet(
            "QTextEdit { background-color: #101418; "
            "border: 1px solid #2a3138; "
            "font-family: Consolas, monospace; font-size: 12px; }"
        )
        root.addWidget(self._result_view, 1)

        self._result_table: QTableWidget | None = None

        btn_row = QHBoxLayout()
        self._btn_run = QPushButton("Запустить")
        self._btn_run.clicked.connect(self._on_run)
        btn_row.addWidget(self._btn_run)

        self._btn_cancel = QPushButton("Прервать")
        self._btn_cancel.setVisible(False)
        self._btn_cancel.clicked.connect(self._on_cancel_run)
        btn_row.addWidget(self._btn_cancel)
        btn_row.addStretch(1)

        self._btn_csv = QPushButton("Сохранить CSV для Excel…")
        self._btn_csv.setEnabled(False)
        self._btn_csv.clicked.connect(self._on_save_csv)
        btn_row.addWidget(self._btn_csv)

        self._btn_md = QPushButton("Сохранить Markdown…")
        self._btn_md.setEnabled(False)
        self._btn_md.clicked.connect(self._on_save_md)
        btn_row.addWidget(self._btn_md)

        self._btn_close = QPushButton("Закрыть")
        self._btn_close.clicked.connect(self.reject)
        btn_row.addWidget(self._btn_close)

        root.addLayout(btn_row)

    # ------------------------------------------------------------------
    # Сбор параметров и запуск
    # ------------------------------------------------------------------
    def _selected_variants(self) -> tuple[str, ...]:
        return tuple(
            key for key, cb in self._chk_variants.items() if cb.isChecked()
        )

    def _selected_metrics(self) -> tuple[str, ...]:
        metrics = []
        if self._chk_euclid.isChecked():
            metrics.append("euclidean")
        if self._chk_manh.isChecked():
            metrics.append("manhattan")
        return tuple(metrics)

    def _selected_directives(self) -> tuple[str, ...]:
        directives = []
        if self._chk_largest.isChecked():
            directives.append("largest")
        if self._chk_connected.isChecked():
            directives.append("most_connected")
        if self._chk_none.isChecked():
            directives.append("none")
        return tuple(directives)

    def _selected_workers(self) -> tuple[int, ...]:
        return tuple(
            n for n, cb in self._chk_workers.items() if cb.isChecked()
        )

    def _on_run(self) -> None:
        variants = self._selected_variants()
        metrics = self._selected_metrics()
        directives = self._selected_directives()
        workers_list = self._selected_workers()

        if not variants:
            QMessageBox.warning(
                self, "Статистика", "Не выбрана ни одна реализация алгоритма."
            )
            return
        if not metrics:
            QMessageBox.warning(
                self, "Статистика", "Не выбрана ни одна метрика d."
            )
            return
        if not directives:
            QMessageBox.warning(
                self,
                "Статистика",
                "Не выбран ни один способ выбора директивного элемента.",
            )
            return
        if not workers_list:
            QMessageBox.warning(
                self, "Статистика", "Не выбрано ни одно число потоков."
            )
            return
        if not self.board.modules:
            QMessageBox.information(
                self, "Статистика", "На плате нет корпусов."
            )
            return

        self._params = StatsParams(
            board_margin_mm=self._spin_a.value(),
            min_clearance_mm=self._spin_b.value(),
            grid_step_mm=self._spin_c.value(),
            local_optimization=self._combo_local.currentData(),
            max_iterations=self._spin_iterations.value(),
            initial_mode=self._combo_initial.currentData(),
        )
        self._runs = self._spin_runs.value()

        self._btn_run.setEnabled(False)
        self._btn_csv.setEnabled(False)
        self._btn_md.setEnabled(False)
        self._btn_cancel.setVisible(True)
        self._btn_cancel.setEnabled(True)
        self._progress.setValue(0)
        self._result_view.clear()

        self.worker = StatsWorker(
            self.board,
            self._params,
            variants,
            metrics,
            directives,
            workers_list,
            self._runs,
        )
        self.worker.progress.connect(
            lambda value: self._progress.setValue(int(value * 100))
        )
        self.worker.finished_ok.connect(self._on_finished)
        self.worker.failed.connect(self._on_failed)
        self.worker.start()

    def _on_cancel_run(self) -> None:
        if self.worker is not None:
            self.worker.cancel()
            self._btn_cancel.setEnabled(False)

    # ------------------------------------------------------------------
    # Отображение результатов
    # ------------------------------------------------------------------
    def _on_finished(self, rows, euclid0: float, manh0: float) -> None:
        self._btn_run.setEnabled(True)
        self._btn_cancel.setVisible(False)
        self._btn_csv.setEnabled(bool(rows))
        self._btn_md.setEnabled(bool(rows))

        self._rows = list(rows)
        self._initial_euclid = euclid0
        self._initial_manh = manh0

        if self._params is None:
            return

        markdown = rows_to_markdown(
            self._rows,
            self._params,
            self._runs,
            board_summary(self.board),
        )
        self._result_view.setPlainText(markdown)
        self._fill_table(self._rows)

    def _on_failed(self, message: str) -> None:
        QMessageBox.critical(self, "Ошибка статистики", message)
        self._btn_run.setEnabled(True)
        self._btn_cancel.setVisible(False)

    def _fill_table(self, rows: list[StatsRow]) -> None:
        """Компактная сводная таблица усреднённых значений под текстом.

        Колонки идут слева направо по этапам: «До» — до перестановок,
        «Размещение» — после перестановок, «Оптимизация» — после доводки.
        """
        columns = [
            "Вариант",
            "Метрика d",
            "Директивный",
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
        table = QTableWidget(len(rows), len(columns), self)
        table.setHorizontalHeaderLabels(columns)
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        table.setSelectionBehavior(
            QAbstractItemView.SelectionBehavior.SelectRows
        )
        table.horizontalHeader().setSectionResizeMode(
            QHeaderView.ResizeMode.ResizeToContents
        )
        table.horizontalHeader().setStretchLastSection(True)
        table.setMaximumHeight(220)

        for row_idx, row in enumerate(rows):
            values = [
                REPORT_VARIANT_LABELS.get(row.variant, row.variant),
                METRIC_LABELS.get(row.metric, row.metric),
                DIRECTIVE_LABELS.get(row.directive, row.directive),
                str(row.workers),
                f"{row.initial_euclid_mm:.2f}",
                f"{row.initial_manh_mm:.2f}",
                f"{row.euclid_after_swaps_mm:.2f}",
                f"{row.manh_after_swaps_mm:.2f}",
                f"{row.swaps_time_ms:.1f}",
                f"{row.euclid_final_mm:.2f}",
                f"{row.manh_final_mm:.2f}",
                f"{row.local_time_ms:.1f}",
            ]
            for col_idx, text in enumerate(values):
                table.setItem(row_idx, col_idx, QTableWidgetItem(text))

        old = self._result_table
        self._result_table = table
        layout = self.layout()
        index = layout.indexOf(self._result_view)
        if old is not None:
            layout.removeWidget(old)
            old.deleteLater()
        layout.insertWidget(index, table)

    # ------------------------------------------------------------------
    # Экспорт
    # ------------------------------------------------------------------
    def _on_save_csv(self) -> None:
        if self._params is None or not self._rows:
            return
        path, _ = QFileDialog.getSaveFileName(
            self, "Сохранить CSV", "", "CSV (*.csv);;Все файлы (*)"
        )
        if not path:
            return
        target = Path(path)
        if target.suffix.lower() != ".csv":
            target = target.with_suffix(".csv")
        try:
            text = rows_to_csv(
                self._rows,
                self._params,
                self._runs,
            )
            # utf-8-sig — Excel корректно открывает кириллицу.
            target.write_text(text, encoding="utf-8-sig")
        except OSError as exc:
            QMessageBox.critical(self, "Ошибка записи", str(exc))
            return
        self._btn_csv.setText("Сохранено ✓")
        from PySide6.QtCore import QTimer

        QTimer.singleShot(
            1500,
            lambda: self._btn_csv.setText("Сохранить CSV для Excel…"),
        )

    def _on_save_md(self) -> None:
        if self._params is None or not self._rows:
            return
        path, _ = QFileDialog.getSaveFileName(
            self, "Сохранить Markdown", "", "Markdown (*.md);;Все файлы (*)"
        )
        if not path:
            return
        target = Path(path)
        if target.suffix.lower() != ".md":
            target = target.with_suffix(".md")
        try:
            markdown = rows_to_markdown(
                self._rows,
                self._params,
                self._runs,
                board_summary(self.board),
            )
            target.write_text(markdown, encoding="utf-8")
        except OSError as exc:
            QMessageBox.critical(self, "Ошибка записи", str(exc))
            return
        self._btn_md.setText("Сохранено ✓")
        from PySide6.QtCore import QTimer

        QTimer.singleShot(
            1500, lambda: self._btn_md.setText("Сохранить Markdown…")
        )

    def closeEvent(self, event) -> None:  # noqa: N802 — Qt-имя
        if self.worker is not None and self.worker.isRunning():
            self.worker.cancel()
            self.worker.wait(3000)
        super().closeEvent(event)

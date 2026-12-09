"""Окно просмотра legacy-платы KiCad."""
from __future__ import annotations

from pathlib import Path
import traceback

from PySide6.QtCore import Qt
from PySide6.QtGui import QAction, QCursor
from PySide6.QtWidgets import (
    QDockWidget,
    QFileDialog,
    QDialog,
    QMainWindow,
    QMessageBox,
)

from core.board import Board
from core.auto_placement import auto_place_board
from core.commands import CommandStack, MoveModulesCommand
from core.pairwise_placement import pairwise_place_board
from io_kicad import board_reader
from io_kicad import board_writer
from ui.auto_placement_dialog import AutoPlacementSettingsDialog
from ui.board_canvas import BoardView
from ui.canvas import DEFAULT_LAYER_COLOR, LAYER_COLORS
from ui.layers_panel import LayersPanel
from ui.pairwise_placement_dialog import PairwisePlacementSettingsDialog
from ui.placement_stats_dialog import PlacementStatsDialog

BOARD_LAYERS: list[tuple[str, str]] = [
    (name, LAYER_COLORS.get(name, DEFAULT_LAYER_COLOR))
    for name in (
        ["B.Cu"] + [f"In{i}.Cu" for i in range(1, 15)] + ["F.Cu"] + [
            "B.Adhes", "F.Adhes", "B.Paste", "F.Paste",
            "B.SilkS", "F.SilkS", "B.Mask", "F.Mask",
            "Dwgs.User", "Cmts.User", "Eco1.User", "Eco2.User",
            "Edge.Cuts", "Margin", "B.CrtYd", "F.CrtYd",
        ]
    )
]

BOARD_DEFAULT_VISIBLE = {
    "F.Cu", "B.Cu", "F.SilkS", "B.SilkS", "Edge.Cuts"
}


class BoardWindow(QMainWindow):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("KiForge — плата")
        self.resize(1200, 800)

        self.board: Board | None = None
        self.current_path: Path | None = None

        self.view = BoardView(self)
        self.setCentralWidget(self.view)

        self.layers = LayersPanel(
            self,
            layers=BOARD_LAYERS,
            default_visible=BOARD_DEFAULT_VISIBLE,
        )
        self.layers.visibility_changed.connect(self._on_layers_changed)

        self.dock_layers = QDockWidget("Слои", self)
        self.dock_layers.setWidget(self.layers)
        self.addDockWidget(Qt.RightDockWidgetArea, self.dock_layers)
        self.view.set_visible_layers(self.layers.visible_layers())

        self._commands = CommandStack()

        self._build_menu()
        self._commands.on_change = self._update_undo_actions

        self.statusBar().showMessage("Плата не открыта")

    def _build_menu(self):
        menu = self.menuBar().addMenu("Файл")
        menu.addAction("Открыть плату…", self.open_file)

        # Сохранение платы в .brd — как у pbcad: Ctrl+S / Ctrl+Shift+S.
        # После авторазмещения экспорт фиксирует новые координаты корпусов.
        self.act_save = QAction("Сохранить", self)
        self.act_save.setShortcuts(["Ctrl+S"])
        self.act_save.triggered.connect(self.save_file)
        menu.addAction(self.act_save)

        self.act_save_as = QAction("Сохранить как…", self)
        self.act_save_as.setShortcuts(["Ctrl+Shift+S"])
        self.act_save_as.triggered.connect(self.save_file_as)
        menu.addAction(self.act_save_as)

        menu.addSeparator()
        menu.addAction("Закрыть", self.close)

        menu = self.menuBar().addMenu("Правка")
        self.act_undo = QAction("Отменить авторазмещение", self)
        self.act_undo.setShortcuts(["Ctrl+Z"])
        self.act_undo.setEnabled(False)
        self.act_undo.triggered.connect(self.undo)
        menu.addAction(self.act_undo)

        self.act_redo = QAction("Повторить авторазмещение", self)
        self.act_redo.setShortcuts(["Ctrl+Y", "Ctrl+Shift+Z"])
        self.act_redo.setEnabled(False)
        self.act_redo.triggered.connect(self.redo)
        menu.addAction(self.act_redo)

        menu = self.menuBar().addMenu("Вид")
        self.act_ratsnest = QAction("Связи", self)
        self.act_ratsnest.setCheckable(True)
        self.act_ratsnest.setChecked(True)
        self.act_ratsnest.toggled.connect(self.view.set_ratsnest_visible)
        menu.addAction(self.act_ratsnest)

        self.act_grid = QAction("Сетка", self)
        self.act_grid.setCheckable(True)
        self.act_grid.setChecked(True)
        self.act_grid.toggled.connect(self.view.set_grid_visible)
        menu.addAction(self.act_grid)

        menu.addSeparator()
        menu.addAction("Приблизить", self.view.zoom_in)
        menu.addAction("Отдалить", self.view.zoom_out)
        menu.addAction("Сброс масштаба", self.view.reset_zoom)

        menu = self.menuBar().addMenu("Инструменты")
        self.act_auto_place = QAction("Авторазмещение компонентов…", self)
        self.act_auto_place.triggered.connect(self.auto_place)
        menu.addAction(self.act_auto_place)

        # Новое размещение парными перестановками — добавочный вариант:
        # авторазмещение по связности остаётся в меню без изменений.
        self.act_pairwise_place = QAction(
            "Размещение парными перестановками…", self
        )
        self.act_pairwise_place.triggered.connect(self.pairwise_place)
        menu.addAction(self.act_pairwise_place)

        # Статистика размещения: батч-эксперименты и таблицы отчёта
        # (по формату лаб. работы №6); плата не изменяется.
        self.act_placement_stats = QAction(
            "Статистика размещения (таблицы отчёта)…", self
        )
        self.act_placement_stats.triggered.connect(self.placement_stats)
        menu.addAction(self.act_placement_stats)

    def open_file(self):
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Открыть плату",
            "",
            "Платы KiCad (*.brd);;Все файлы (*)",
        )
        if path:
            self.load_file(Path(path))

    def load_file(self, path: Path) -> bool:
        try:
            text = Path(path).read_text(
                encoding="utf-8",
                errors="replace",
            )
            board = board_reader.read(text)
        except Exception as error:
            QMessageBox.critical(
                self,
                "Ошибка",
                f"Не удалось прочитать плату:\n{error}",
            )
            return False

        self.board = board
        self.current_path = Path(path)
        self._commands.clear()
        self.setWindowTitle(f"KiForge — плата: {Path(path).name}")
        self.view.set_board(board)
        self.view.set_visible_layers(self.layers.visible_layers())

        pad_count = sum(len(module.pads) for module in board.modules)
        net_count = len([net for net in board.nets if net > 0])
        self.statusBar().showMessage(
            f"Модули: {len(board.modules)}  |  "
            f"Пады: {pad_count}  |  "
            f"Дорожки: {len(board.tracks)}  |  "
            f"Цепи: {net_count}"
        )
        return True

    def _on_layers_changed(self):
        self.view.set_visible_layers(self.layers.visible_layers())

    # ------------------------------------------------------------------
    # Экспорт платы в .brd
    # ------------------------------------------------------------------

    def save_file(self):
        """Сохранить плату в текущий файл .brd (Ctrl+S)."""
        if self.board is None:
            QMessageBox.warning(
                self,
                "Сохранение",
                "Сначала откройте плату (.brd файл).",
            )
            return
        if self.current_path is None:
            self.save_file_as()
            return
        self._save_brd(self.current_path)

    def save_file_as(self):
        """Сохранить плату в новый файл .brd (Ctrl+Shift+S)."""
        if self.board is None:
            QMessageBox.warning(
                self,
                "Сохранение",
                "Сначала откройте плату (.brd файл).",
            )
            return
        start = ""
        if self.current_path is not None:
            start = str(
                self.current_path.with_name(
                    self.current_path.stem + "_placed.brd"
                )
            )
        path, _ = QFileDialog.getSaveFileName(
            self,
            "Сохранить плату",
            start,
            "Платы KiCad (*.brd);;Все файлы (*)",
        )
        if not path:
            return
        target = Path(path)
        if target.suffix.lower() != ".brd":
            target = target.with_suffix(".brd")
        self._save_brd(target)

    def _save_brd(self, path: Path):
        """Записать текущее состояние платы (координаты корпусов) в .brd."""
        try:
            text = board_writer.write(self.board)
            path.write_text(text, encoding="utf-8")
        except Exception as error:
            QMessageBox.critical(
                self,
                "Ошибка сохранения",
                f"Не удалось сохранить плату:\n{error}",
            )
            traceback.print_exc()
            return
        self.current_path = path
        self.setWindowTitle(f"KiForge — плата: {path.name}")
        self.statusBar().showMessage(f"Сохранено: {path}", 5000)

    def auto_place(self):
        if self.board is None:
            QMessageBox.warning(
                self,
                "Авторазмещение",
                "Сначала откройте плату (.brd файл).",
            )
            return

        if not self.board.modules:
            QMessageBox.warning(
                self,
                "Авторазмещение",
                "На плате нет компонентов для размещения.",
            )
            return

        dialog = AutoPlacementSettingsDialog(self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return

        settings = dialog.settings()

        confirmation = QMessageBox.question(
            self,
            "Авторазмещение компонентов",
            f"Будет размещено {len(self.board.modules)} корпусов.\n"
            "Текущие координаты корпусов будут изменены.\n\n"
            f"Критерий выбора: {dialog.criteria_combo.currentText()}\n"
            f"Метрика d: {dialog.distance_combo.currentText()}\n"
            f"Параметр связности λ: {settings['chain_lambda']}\n"
            f"Количество потоков: {settings['max_workers']}\n\n"
            "Продолжить?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if confirmation != QMessageBox.StandardButton.Yes:
            return

        modules = list(self.board.modules)
        old_positions = [(float(fp.po_x), float(fp.po_y)) for fp in modules]

        self.setCursor(QCursor(Qt.CursorShape.WaitCursor))
        try:
            result = auto_place_board(
                board=self.board,
                neighbor_offset_mm=15.0,
                **settings,
            )

            # Результат авторазмещения — одна команда редактора: можно
            # отменить (Ctrl+Z) и повторить (Ctrl+Y).
            new_positions = [
                (float(fp.po_x), float(fp.po_y)) for fp in modules
            ]
            moves = [
                (fp, old, new)
                for fp, old, new in zip(modules, old_positions, new_positions)
                if new != old
            ]
            if moves:
                self._commands.push(MoveModulesCommand(moves))

            self.view.set_board(self.board)
            self.view.update()

            initial_label = (
                "Исходная длина связей: "
                f"{result.initial_connection_length_mm:.2f} мм"
            )
            placement_label = (
                "После последовательного размещения: "
                f"{result.after_placement_connection_length_mm:.2f} мм"
            )
            local_label = (
                "После локальной оптимизации: "
                f"{result.after_local_optimization_connection_length_mm:.2f} мм"
            )
            placement_gain = (
                f"Изменение после размещения: "
                f"{result.placement_reduction_mm:+.2f} мм "
                f"({result.placement_improvement_percent:+.2f} %)"
            )
            local_gain = (
                f"Изменение после ЛО: "
                f"{result.local_optimization_reduction_mm:+.2f} мм "
                f"({result.local_optimization_improvement_percent:+.2f} %)"
            )

            metric_name = (
                "Манхэттенская"
                if settings["distance_metric"] == "manhattan"
                else "Евклидова"
            )

            status_prefix = "Авторазмещение выполнено! "

            self.statusBar().showMessage(
                f"{status_prefix}"
                f"Время: {result.execution_time_sec:.3f} с  |  "
                f"Связей: {result.connection_count}  |  "
                f"После ЛО: "
                f"{result.after_local_optimization_connection_length_mm:.2f} мм  |  "
                f"Размещено: {result.placed_count}/{result.component_count}",
                10000,
            )

            details = (
                "Авторазмещение завершено.\n\n"
                + f"Время выполнения: {result.execution_time_sec:.4f} сек\n"
                f"Корпусов размещено: {result.placed_count} из {result.component_count}\n"
                f"Воздушных связей: {result.connection_count} "
                f"(пар корпусов: {result.connection_pairs_count})\n"
                f"Фиксированный корпус (якорь): {result.anchor_name or '—'}\n\n"
                "Метрика длины — сумма MST по геометрическим центрам "
                "корпусов, подключённых к каждой цепи (каждый корпус "
                "учитывается один раз; это не длина медных дорожек):\n"
                f"  {initial_label}\n"
                f"  {placement_label}\n"
                f"  {local_label}\n"
                f"  {placement_gain}\n"
                f"  {local_gain}\n\n"
                f"Метрика d: {metric_name}\n"
                f"Параметр связности λ: {settings['chain_lambda']}\n"
                f"A — отступ от контура: {settings['board_margin_mm']:.2f} мм\n"
                f"B — минимальный зазор: {settings['min_clearance_mm']:.2f} мм\n"
                f"C — шаг сетки: {settings['grid_step_mm']:.3f} мм\n"
                f"Лимит кандидатных позиций: {settings['max_grid_positions']}\n"
                f"Максимальное количество потоков: {settings['max_workers']}\n\n"
                "Порядок размещения:\n"
                + ", ".join(result.placement_order)
                + "\n\n"
                "Результат в файл не записан автоматически: сохраните плату "
                "через Файл → Сохранить (Ctrl+S) — новые координаты "
                "корпусов будут экспортированы в .brd."
            )

            if result.failed_to_place:
                details += (
                    "\n\nНе удалось разместить без пересечений:\n"
                    + ", ".join(result.failed_to_place)
                )

            QMessageBox.information(
                self,
                "Авторазмещение завершено",
                details,
            )

        except Exception as error:
            QMessageBox.critical(
                self,
                "Ошибка авторазмещения",
                f"Произошла ошибка:\n{error}",
            )
            traceback.print_exc()
        finally:
            self.unsetCursor()

    def pairwise_place(self):
        """Размещение парными перестановками (новый добавочный вариант)."""
        if self.board is None:
            QMessageBox.warning(
                self,
                "Размещение парными перестановками",
                "Сначала откройте плату (.brd файл).",
            )
            return

        if not self.board.modules:
            QMessageBox.warning(
                self,
                "Размещение парными перестановками",
                "На плате нет компонентов для размещения.",
            )
            return

        dialog = PairwisePlacementSettingsDialog(self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return

        settings = dialog.settings()
        variant_label = dialog.variant_combo.currentText()

        confirmation = QMessageBox.question(
            self,
            "Размещение парными перестановками",
            f"Будет обработано {len(self.board.modules)} корпусов.\n"
            "Текущие координаты корпусов будут изменены (отмена — Ctrl+Z).\n\n"
            f"Вариант: {variant_label}\n"
            f"Начальное размещение: {dialog.initial_combo.currentText()}\n"
            f"Метрика d: {dialog.distance_combo.currentText()}\n"
            f"A = {settings['board_margin_mm']:.2f} мм, "
            f"B = {settings['min_clearance_mm']:.2f} мм, "
            f"C = {settings['grid_step_mm']:.3f} мм\n"
            f"Локальная оптимизация: {dialog.local_opt_combo.currentText()}\n"
            f"Потоки: {settings['max_workers']}\n\n"
            "Продолжить?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if confirmation != QMessageBox.StandardButton.Yes:
            return

        modules = list(self.board.modules)
        old_positions = [(float(fp.po_x), float(fp.po_y)) for fp in modules]

        self.setCursor(QCursor(Qt.CursorShape.WaitCursor))
        try:
            result = pairwise_place_board(
                self.board,
                variant=dialog.variant_combo.currentData(),
                **settings,
            )

            # Результат — одна команда редактора: отменяется Ctrl+Z.
            new_positions = [
                (float(fp.po_x), float(fp.po_y)) for fp in modules
            ]
            moves = [
                (fp, old, new)
                for fp, old, new in zip(
                    modules, old_positions, new_positions
                )
                if new != old
            ]
            if moves:
                self._commands.push(MoveModulesCommand(moves))

            self.view.set_board(self.board)
            self.view.update()

            status_prefix = "Размещение парными перестановками выполнено! "

            self.statusBar().showMessage(
                f"{status_prefix}"
                f"Время: {result.execution_time_sec:.3f} с  |  "
                f"L: {result.final_score_mm:.2f} мм "
                f"({result.improvement_percent:+.1f} %)  |  "
                f"MST: {result.final_mst_mm:.2f} мм",
                10000,
            )

            metric_name = (
                "Манхэттенская"
                if settings["distance_metric"] == "manhattan"
                else "Евклидова"
            )

            details = (
                "Размещение парными перестановками завершено.\n\n"
                + f"Время выполнения: {result.execution_time_sec:.4f} сек\n"
                f"Вариант: {variant_label}\n"
                f"Начальное размещение: "
                f"{dialog.initial_combo.currentText()}\n"
                f"Директивный (неподвижный) элемент: "
                f"{result.fixed_name or '—'}\n"
                f"Корпусов обработано: {result.component_count} "
                f"(подвижных: {result.movable_count})\n"
                f"Обменов центрами: {result.swaps_applied}, "
                f"переносов в свободные узлы: {result.moves_applied}\n"
                f"Итераций (проходов): {result.iterations}\n\n"
                "Критерий L = ½·ΣΣ r_ij·d_ij (формула 3.5.3), мм:\n"
                f"  L до: {result.initial_score_mm:.2f}\n"
                f"  L после перестановок: "
                f"{result.after_swaps_score_mm:.2f}\n"
                f"  L итоговое (после доводки): "
                f"{result.final_score_mm:.2f}\n"
                f"  Изменение за перестановки: "
                f"{result.swaps_reduction_mm:+.2f} мм\n"
                f"  Изменение за локальную оптимизацию: "
                f"{result.local_opt_reduction_mm:+.2f} мм\n"
                f"  Общее улучшение: {result.total_reduction_mm:+.2f} мм "
                f"({result.improvement_percent:+.2f} %)\n\n"
                "Метрика длины для сопоставления — сумма MST по "
                "геометрическим центрам корпусов, подключённых к каждой "
                "цепи (каждый корпус учитывается один раз; это не длина "
                "медных дорожек):\n"
                f"  MST до: {result.initial_mst_mm:.2f} мм\n"
                f"  MST после: {result.final_mst_mm:.2f} мм "
                f"({result.mst_reduction_percent:+.2f} %)\n\n"
                f"Метрика d: {metric_name}\n"
                f"A — отступ от контура: {settings['board_margin_mm']:.2f} мм\n"
                f"B — минимальный зазор: "
                f"{settings['min_clearance_mm']:.2f} мм\n"
                f"C — шаг сетки: {settings['grid_step_mm']:.3f} мм\n"
                f"Локальная оптимизация: "
                f"{dialog.local_opt_combo.currentText()}\n"
                f"Лимит итераций: {settings['max_iterations']}\n"
                f"Максимальное количество потоков: {settings['max_workers']}\n\n"
                "Результат в файл не записан автоматически: сохраните плату "
                "через Файл → Сохранить (Ctrl+S) — новые координаты "
                "корпусов будут экспортированы в .brd."
            )

            QMessageBox.information(
                self,
                "Размещение парными перестановками завершено",
                details,
            )

        except Exception as error:
            QMessageBox.critical(
                self,
                "Ошибка размещения парными перестановками",
                f"Произошла ошибка:\n{error}",
            )
            traceback.print_exc()
        finally:
            self.unsetCursor()

    def placement_stats(self):
        """Статистика размещения: таблицы отчёта и экспорт CSV/Markdown."""
        if self.board is None:
            QMessageBox.warning(
                self,
                "Статистика размещения",
                "Сначала откройте плату (.brd файл).",
            )
            return

        if not self.board.modules:
            QMessageBox.warning(
                self,
                "Статистика размещения",
                "На плате нет компонентов для размещения.",
            )
            return

        dialog = PlacementStatsDialog(self.board, self)
        dialog.exec()

    def undo(self):
        """Отменить последнее авторазмещение."""
        if self.board is None:
            return
        if self._commands.undo():
            self.view.refresh_board()
            self.statusBar().showMessage(
                "Отменено: авторазмещение компонентов", 5000
            )

    def redo(self):
        """Повторить отменённое авторазмещение."""
        if self.board is None:
            return
        if self._commands.redo():
            self.view.refresh_board()
            self.statusBar().showMessage(
                "Повторено: авторазмещение компонентов", 5000
            )

    def _update_undo_actions(self):
        self.act_undo.setEnabled(self._commands.can_undo())
        self.act_redo.setEnabled(self._commands.can_redo())

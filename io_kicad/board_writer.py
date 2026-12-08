"""Запись Board в legacy-файл платы KiCad (``PCBNEW-BOARD Version 1``).

Экспорт «как есть»: файл, прочитанный ``io_kicad.board_reader.read()``,
после записи отличается от исходного только датой в заголовке,
комментарием ``# Created by`` и пересчитанными счётчиками в ``$GENERAL``.
Координаты модулей берутся текущие (``po_x``/``po_y`` в мм), поэтому
экспорт после авторазмещения или парных перестановок фиксирует результат
размещения в .brd, который открывается и в KiCad, и в pbcad.

Файл всегда пишется в формате V1 (целые координаты в 1/10000 дюйма,
1 unit = 0.00254 мм) — KiCad читает его без предупреждений, а позиции,
прочитанные из V1, восстанавливаются точно. Ограничение: составной номер
слоя переходного отверстия (via) reader сворачивает до имени одного слоя,
поэтому для плат с via слой via при экспорте может упроститься (в
лабораторных платах дорожек и via нет; редактирования дорожек в KiForge
тоже нет — на сценарий размещения это не влияет).
"""
from __future__ import annotations

from datetime import datetime

from core.board import Board, BoardDrawing, BoardText, BoardTrack  # noqa: F401
from core.board import module_pad_position
from core.footprint import Footprint
from .layers import BOARD_LAYER_NUM_TO_NAME
from .units import mm_to_units
from . import writer as mod_writer

# Обратная таблица «имя слоя платы -> номер legacy-платы» (0 = B.Cu,
# 15 = F.Cu): нумерация меди в legacy-плате обратна .mod-библиотеке.
_BOARD_NAME_TO_NUM: dict[str, int] = {
    v: k for k, v in BOARD_LAYER_NUM_TO_NAME.items()
}


def board_name_to_num(name: str) -> int:
    """Имя слоя платы -> номер; неизвестные reader именует ``L<номер>``."""
    if name in _BOARD_NAME_TO_NUM:
        return _BOARD_NAME_TO_NUM[name]
    if name.startswith("L") and name[1:].isdigit():
        return int(name[1:])
    return 21  # F.SilkS — запасное значение, как в layers.name_to_num


def write(board: Board) -> str:
    """Собрать текст .brd из модели платы (экспорт после размещения)."""
    out: list[str] = []
    date = datetime.now().strftime("%d.%m.%Y %H:%M:%S")
    version = board.version if board.version in (1, 2) else 1
    out.append(f"PCBNEW-BOARD Version {version} date {date}")
    out.append("")
    out.append("# Created by KiForge")
    out.append("")

    out.extend(_general_lines(board))
    out.append("")
    out.extend(_sheet_lines(board))
    out.append("")
    out.extend(_setup_lines(board))
    out.append("")
    out.extend(_equipot_lines(board))
    out.append("")
    out.extend(_netclass_lines(board))
    out.append("")

    for fp in board.modules:
        out.extend(_module_block(fp))
        out.append("")

    for d in board.drawings:
        out.extend(_drawsegment_lines(d))
        out.append("")

    for t in board.texts:
        out.extend(_textpcb_lines(t))
        out.append("")

    out.append("$TRACK")
    for tr in board.tracks:
        out.extend(_track_lines(tr))
    out.append("$EndTRACK")
    out.append("")

    out.append("$ZONE")
    for tr in board.zone_segments:
        out.extend(_track_lines(tr))
    out.append("$EndZONE")
    out.append("")

    for z in board.zone_outlines:
        out.extend(_czone_lines(z))
        out.append("")

    for raw in board.unknown_blocks:
        out.append(raw)
        out.append("")

    out.append("$EndBOARD")
    return "\n".join(out) + "\n"


# --------------------------------------------------------------------------
# Шапка: $GENERAL / $SHEETDESCR / $SETUP / $EQUIPOT / $NCLASS
# --------------------------------------------------------------------------

def _units_bbox(board: Board):
    """Габариты платы в units по падам, графике и текстам (для Di)."""
    xs: list[float] = []
    ys: list[float] = []
    for fp in board.modules:
        for pad in fp.pads:
            x, y = module_pad_position(fp, pad)
            xs.append(x)
            ys.append(y)
    for d in board.drawings:
        xs.extend([d.x1, d.x2])
        ys.extend([d.y1, d.y2])
    for t in board.texts:
        xs.append(t.x)
        ys.append(t.y)
    if not xs:
        return None
    return (mm_to_units(min(xs)), mm_to_units(min(ys)),
            mm_to_units(max(xs)), mm_to_units(max(ys)))


def _links_count(board: Board) -> int:
    """Число связей в ratsnest: по цепи из n падов — n-1 звеньев."""
    by_net: dict[int, int] = {}
    for fp in board.modules:
        for pad in fp.pads:
            if pad.net > 0:
                by_net[pad.net] = by_net.get(pad.net, 0) + 1
    return sum(n - 1 for n in by_net.values() if n >= 2)


def _general_lines(board: Board) -> list[str]:
    bbox = _units_bbox(board)
    di = (" ".join(str(v) for v in bbox) if bbox
          else board.general.get("Di", "0 0 0 0"))
    n_draw = len(board.drawings)
    n_track = sum(1 for t in board.tracks if t.is_track)
    n_module = len(board.modules)
    n_nets = len(board.nets)

    if board.general:
        # Файл был прочитан: ключи и порядок сохраняем, пересчитываем
        # только счётчики графики и Di. Links/NoConn не трогаем —
        # размещение меняет координаты, но не связность.
        gen = dict(board.general)
        gen["Di"] = di
        gen["Ndraw"] = str(n_draw)
        gen["Ntrack"] = str(n_track)
        gen["Nmodule"] = str(n_module)
        gen["Nnets"] = str(n_nets)
    else:
        # Плата создана программно — минимальная стандартная шапка.
        gen = {
            "encoding": "utf-8",
            "LayerCount": "2",
            "Ly": "1FFF8001",
            "EnabledLayers": "1FFF8001",
            "Links": str(_links_count(board)),
            "NoConn": "0",
            "Di": di,
            "Ndraw": str(n_draw),
            "Ntrack": str(n_track),
            "Nzone": "0",
            "BoardThickness": "630",
            "Nmodule": str(n_module),
            "Nnets": str(n_nets),
        }

    lines = ["$GENERAL"]
    lines.extend(f"{k} {v}" if v else k for k, v in gen.items())
    lines.append("$EndGENERAL")
    return lines


def _sheet_lines(board: Board) -> list[str]:
    sheet = board.sheet or {
        "Sheet": "A4 11700 8267",
        "Title": '""', "Date": '""', "Rev": '""', "Comp": '""',
        "Comment1": '""', "Comment2": '""',
        "Comment3": '""', "Comment4": '""',
    }
    lines = ["$SHEETDESCR"]
    lines.extend(f"{k} {v}" if v else k for k, v in sheet.items())
    lines.append("$EndSHEETDESCR")
    return lines


_DEFAULT_SETUP = """$SETUP
InternalUnit 0.000100 INCH
Layers 2
Layer[0] Back signal
Layer[15] Front signal
TrackWidth 197
TrackClearence 100
ZoneClearence 200
TrackMinWidth 80
DrawSegmWidth 150
EdgeSegmWidth 150
ViaSize 350
ViaDrill 250
AuxiliaryAxisOrg 0 0
$EndSETUP"""


def _setup_lines(board: Board) -> list[str]:
    if board.setup_lines:
        return ["$SETUP", *board.setup_lines, "$EndSETUP"]
    return _DEFAULT_SETUP.split("\n")


_DEFAULT_NETCLASS = """$NCLASS
Name "Default"
Desc ""
Clearance 100
TrackWidth 197
ViaDia 350
ViaDrill 250
uViaDia 200
uViaDrill 50
$EndNCLASS"""


def _netclass_lines(board: Board) -> list[str]:
    if board.netclass_lines:
        return ["$NCLASS", *board.netclass_lines, "$EndNCLASS"]
    return _DEFAULT_NETCLASS.split("\n")


def _equipot_lines(board: Board) -> list[str]:
    lines: list[str] = []
    for num in sorted(board.nets):
        lines.append("$EQUIPOT")
        lines.append(f'Na {num} "{board.nets[num]}"')
        lines.append("St ~")
        lines.append("$EndEQUIPOT")
    return lines


# --------------------------------------------------------------------------
# Модули и графика платы
# --------------------------------------------------------------------------

def _module_block(fp: Footprint) -> list[str]:
    """$MODULE для платы: переиспользуем .mod-writer, кроме строки Po.

    В .mod ``po_x``/``po_y`` лежат в file units и пишутся как есть; в
    плате reader кладёт туда мм — конвертируем обратно в units.
    """
    lines = mod_writer._module_lines(fp)
    po = (f"Po {mm_to_units(fp.po_x)} {mm_to_units(fp.po_y)} "
          f"{fp.po_rotation} {fp.po_layer} {fp.po_tstamp} {fp.po_flags}")
    if fp.po_misc:
        po += f" {fp.po_misc}"
    lines[1] = po
    return lines


def _drawsegment_lines(d: BoardDrawing) -> list[str]:
    return [
        "$DRAWSEGMENT",
        (f"Po {d.shape} {mm_to_units(d.x1)} {mm_to_units(d.y1)} "
         f"{mm_to_units(d.x2)} {mm_to_units(d.y2)} {mm_to_units(d.width)}"),
        (f"De {board_name_to_num(d.layer)} {int(round(d.angle * 10))} "
         f"{d.timestamp or 0} {d.status or 0}"),
        "$EndDRAWSEGMENT",
    ]


def _track_lines(t: BoardTrack) -> list[str]:
    return [
        (f"Po 0 {mm_to_units(t.x1)} {mm_to_units(t.y1)} "
         f"{mm_to_units(t.x2)} {mm_to_units(t.y2)} "
         f"{mm_to_units(t.width)} -1"),
        (f"De {board_name_to_num(t.layer)} {t.kind} {t.net} "
         f"{t.timestamp or 0} {t.status or 0}"),
    ]


def _textpcb_lines(t: BoardText) -> list[str]:
    # reader: mirror = (токен == "0"), поэтому «0» воспроизводит mirrored.
    mirror = "0" if t.mirror else "1"
    return [
        "$TEXTPCB",
        f'Te "{t.text}"',
        (f"Po {mm_to_units(t.x)} {mm_to_units(t.y)} "
         f"{mm_to_units(t.width)} {mm_to_units(t.height)} 0 "
         f"{int(round(t.rotation * 10))}"),
        f"De {board_name_to_num(t.layer)} {mirror} N 0 {t.style}",
        "$EndTEXTPCB",
    ]


def _czone_lines(z: dict) -> list[str]:
    lines = [
        "$CZONE_OUTLINE",
        f'ZInfo 0 1 "{z.get("net", "")}"',
        f"ZLayer {board_name_to_num(z.get('layer', 'F.Cu'))}",
    ]
    for poly in z.get("corners", []):
        for k, (x, y) in enumerate(poly):
            closed = 1 if k == len(poly) - 1 else 0
            lines.append(f"ZCorner {mm_to_units(x)} {mm_to_units(y)} {closed}")
    lines.append("$EndCZONE_OUTLINE")
    return lines

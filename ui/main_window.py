"""
ui/main_window.py — главное окно AeroOpt v4.0 (патч-версия).

Изменения относительно исходного файла (без потери функционала):
 1. Полётные условия (скорость/высота/AoA/ISA/пресеты) перенесены в
    config/flight_conditions.py. Узел дерева 'Flight Conditions' удалён.
    Вся информация теперь отображается в 'Global Definitions' как
    QGroupBox 'Полётные условия'.
 2. Убран узел 'Active Parts' в дереве (Active Parts больше не дублируют
    таблицу bodies_table).
 3. Все вызовы self.plotter.reset_camera() удалены — камера больше НЕ
    перескакивает при действиях пользователя.
 4. Добавлена кнопка 'Готово: Применить' для выбора количества ядер CPU.
    Значение применяется только после нажатия.
 5. Память отображается через ctypes (Windows) / resource (Unix) —
    без зависимости от psutil.
 6. Длинные подсказки в QFormLayout (Fuselage/Wing/Stabilizers) перенесены
    в setToolTip каждого виджета; текст лейблов сокращён.

Все остальные классы и методы (CADNavigationEventFilter, SU2FirstLaunchDialog,
SU2InstallWorker, AeroPlotCanvas, оптимизация, sweep, mesh, лечение STL,
балансировка, экспорт CSV/Paraview, диалоги, ...) сохранены без изменений.
"""

from __future__ import annotations

import os
import socket
import threading
import sys
import csv
import io
import math
import json
import time
import shutil
import ctypes
# `resource` существует только на Unix; на Windows PyInstaller-бандл падает
# на этом импорте, поэтому импортируем опционально.
try:
    import resource as _resource  # type: ignore
except ImportError:  # Windows и прочие без POSIX resource
    _resource = None
from datetime import datetime

# High DPI (ТЗ 2.4 / п.10): включаем до создания QApplication
os.environ["QT_AUTO_SCREEN_SCALE_FACTOR"] = "1"

import numpy as np
import pyvista as pv
from pyvistaqt import QtInteractor
# preset_table_params определён в ui/analysis_pages.py. Раньше он импортировался
# локально внутри __init__ и был доступен только там; export_config_preset и
# apply_imported_preset (другие методы) не могли его найти — apply_imported_preset
# падал с NameError вне try/except. Перенесён на уровень модуля.
from ui.results import ResultsMixin
from ui.analysis_pages import preset_table_params
from PyQt5.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QPushButton, QLabel, QTextEdit, QGroupBox, QFileDialog, QMessageBox,
    QProgressBar, QGridLayout, QTableWidget, QTableWidgetItem, QCheckBox,
    QSpinBox, QDoubleSpinBox, QFormLayout, QRadioButton, QButtonGroup,
    QTabWidget, QLineEdit, QDialog, QDialogButtonBox, QMenu,
    QSplitter, QScrollArea, QTreeWidget, QTreeWidgetItem, QStackedWidget,
    QToolTip, QSlider, QInputDialog, QSizePolicy, QFrame,
)
from PyQt5.QtCore import (Qt, QTimer, QThread, pyqtSignal, QObject, QLockFile,
                          QStandardPaths, QEvent)
from PyQt5.QtGui import QColor, QFont, QFontMetrics, QMouseEvent

from config.settings import (
    ROLES, ROLE_COLORS, MESH_QUALITY, WORK_DIR_BASE, RESULTS_DIR,
    MESH_FILE, PREVIEW_MESH, config,
)
from config.flight_conditions import (
    FlightConditions,
    FLIGHT_PRESETS,
    list_flight_presets,
)
from optimization.rules import (
    Rule, RuleSet, RuleType, RuleOperator, RuleSeverity, PRESETS,
)
from physics.atmosphere import isa_atmosphere, sutherland_viscosity
from physics.airfoils import generate_naca4_section
from geometry.stl_healer import heal_stl_mesh, HealReportDialog
from geometry.generators import (
    create_primitive, generate_wing_mesh, generate_flaps_mesh,
    generate_slats_mesh, cad_to_stl, cad_detect_units, CAD_EXTENSIONS,
    generate_vertical_stabilizer_geometry,
)
from mesh.gmsh_generator import generate_mesh_impl
from mesh.mesh_worker import MeshWorker, MeshAdaptWorker
from solver.workers import (
    SU2Worker, SweepWorker, OptimizationWorker, SessionRunner,
    hidden_subprocess_kwargs, _mesh_npoin, mesh_quality_note,
)
from solver.session import CalculationSession

# Официальные кейсы SU2 (встроенные конфиги + 3D-сетки). Вспомогательный
# stdlib-пакет; если его нет (частичная сборка), кнопка загрузки официальной
# геометрии просто не появится.
try:
    import official_cases
except Exception:                                        # pragma: no cover
    official_cases = None

# === T6: лицензирование (опционально — не падает, если модуль недоступен)
_LICENSE_ERROR = ""

# Варианты масштаба при импорте CAD. Вынесены на уровень модуля: линт
# требует, чтобы каждый self.<attr> где-то присваивался, а это константа,
# а не состояние окна.
_CAD_SCALE_CHOICES = [
    ("Миллиметры → метры (×0.001)", 0.001),
    ("Сантиметры → метры (×0.01)", 0.01),
    ("Метры — оставить координаты как есть (×1)", 1.0),
    ("Дюймы → метры (×0.0254)", 0.0254),
]
try:
    from license_client.license_checker import LicenseChecker, LicenseStatus
    _LICENSE_AVAILABLE = True
    print("[AeroOpt] license_client import OK")
except Exception as _lic_err:
    _LICENSE_AVAILABLE = False
    LicenseChecker = None
    LicenseStatus = None
    _LICENSE_ERROR = str(_lic_err)
    print(f"[AeroOpt] license_checker ERROR: {_lic_err}")
    import traceback
    traceback.print_exc()
# ====================================================================
from matplotlib.backends.backend_qt5agg import FigureCanvasQTAgg as FigureCanvas
from matplotlib.figure import Figure

SU2_EXE = config.su2_exe


# ---------------------------------------------------------------------------
# ТЗ п.6 / 5 — CAD-навигация: ПКМ = Pan, СКМ = Zoom, ЛКМ = вращение
# ---------------------------------------------------------------------------
class CADNavigationEventFilter(QObject):
    """Фильтр событий для переопределения навигации в 3D (ТЗ 5):

    ЛКМ — вращение; ПКМ — панорама (превращаем в среднюю кнопку VTK);
    СКМ/колесо — зум (превращаем в правую кнопку VTK)."""

    def __init__(self, interactor):
        super().__init__()
        self.interactor = interactor
        self._inside = False  # защита от рекурсии

    def eventFilter(self, obj, event):
        if self._inside:
            return False
        if event.type() in (QMouseEvent.MouseButtonPress,
                            QMouseEvent.MouseButtonRelease,
                            QMouseEvent.MouseMove):
            if hasattr(event, "button") and hasattr(event, "buttons"):
                button = event.button()
                buttons = event.buttons()
                new_button = button
                if button == Qt.RightButton:
                    new_button = Qt.MiddleButton
                elif button == Qt.MiddleButton:
                    new_button = Qt.RightButton
                new_buttons = buttons
                if buttons & Qt.RightButton:
                    new_buttons = (buttons & ~Qt.RightButton) | Qt.MiddleButton
                elif buttons & Qt.MiddleButton:
                    new_buttons = (buttons & ~Qt.MiddleButton) | Qt.RightButton
                try:
                    new_event = QMouseEvent(
                        event.type(), event.localPos(), event.windowPos(),
                        event.screenPos(), new_button, new_buttons,
                        event.modifiers(), event.source())
                except TypeError:
                    new_event = QMouseEvent(
                        event.type(), event.localPos(), event.windowPos(),
                        event.screenPos(), new_button, new_buttons,
                        event.modifiers())
                self._inside = True
                try:
                    QApplication.sendEvent(obj, new_event)
                finally:
                    self._inside = False
                return True
        return super().eventFilter(obj, event)


# ---------------------------------------------------------------------------
# Диалог первого запуска (ТЗ 2.2)
# ---------------------------------------------------------------------------
class SU2FirstLaunchDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("AeroOpt v4.0 — Первоначальная настройка решателя")
        self.setMinimumWidth(550)
        self.setMinimumHeight(280)
        layout = QVBoxLayout(self)
        banner = QLabel("Добро пожаловать в AeroOpt v4.0!")
        banner.setStyleSheet("font-size: 16px; font-weight: bold; color: #22384A;")
        layout.addWidget(banner)
        desc = QLabel(
            "Для проведения численного аэродинамического анализа (CFD) программе требуется\n"
            "расчетный модуль SU2 (SU2_CFD.exe). Пожалуйста, выберите действие:")
        desc.setStyleSheet("font-size: 11px; line-height: 1.4;")
        layout.addWidget(desc)
        layout.addSpacing(15)
        self.btn_auto = QPushButton("СКАЧАТЬ И УСТАНОВИТЬ АВТОМАТИЧЕСКИ (Рекомендуется)")
        self.btn_auto.setStyleSheet("background-color: #2E5A78; color: #FBFBFC; font-weight: bold; font-size: 11px; padding: 10px;")
        self.btn_auto.clicked.connect(self.on_auto_clicked)
        layout.addWidget(self.btn_auto)
        self.btn_manual = QPushButton("Указать путь к существующему SU2_CFD.exe на диске")
        self.btn_manual.setStyleSheet("background-color: #2E5A78; color: #FBFBFC; font-weight: bold; font-size: 11px; padding: 10px;")
        self.btn_manual.clicked.connect(self.on_manual_clicked)
        layout.addWidget(self.btn_manual)
        layout.addSpacing(15)
        self.lbl_status = QLabel("Статус: не настроено")
        self.lbl_status.setStyleSheet("color: #9B2C2C; font-weight: bold;")
        layout.addWidget(self.lbl_status)
        self.choice = None
        self.manual_path = None

    def on_auto_clicked(self):
        self.choice = "auto"
        self.accept()

    def on_manual_clicked(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "Выберите исполняемый файл SU2_CFD.exe", "",
            "Исполняемые файлы (*SU2_CFD.exe *SU2_CFD)")
        if path:
            self.manual_path = path
            self.choice = "manual"
            self.accept()


class SU2InstallWorker(QThread):
    progress_signal = pyqtSignal(int, str)   # процент, статус
    finished_signal = pyqtSignal(bool, str)  # успех, путь или ошибка

    def __init__(self, install_dir):
        super().__init__()
        self.install_dir = install_dir

    def run(self):
        try:
            import urllib.request
            import zipfile
            import hashlib
            import platform
            if sys.platform not in ("win32", "linux") or platform.machine().lower() not in ("amd64", "x86_64"):
                raise RuntimeError("Укажите сборку SU2 для вашей платформы вручную.")
            windows = sys.platform == "win32"
            system = "win64" if windows else "linux64"
            digest = ("4bc28b656def415b4d22c8274af2473dd719aa5ebfa6bc1c95c08b1bac26508c" if windows else
                      "b306dcb7e76caec54e376542916aae14a32abd6c2f6fa8b871ec10ffe80b41ac")
            url = ("https://github.com/su2code/SU2/releases/download/v8.6.0/"
                   f"SU2_v8.6.0_{system}-omp.zip")
            zip_path = os.path.join(self.install_dir, "su2_temp.zip")
            self.progress_signal.emit(5, "Скачивание SU2 v8.6.0 OpenMP...")

            def report_hook(block_num, block_size, total_size):
                if total_size > 0:
                    percent = int((block_num * block_size / total_size) * 80) + 5
                    self.progress_signal.emit(percent, f"Скачивание SU2: {percent - 5}%")

            urllib.request.urlretrieve(url, zip_path, reporthook=report_hook)
            with open(zip_path, "rb") as source:
                if hashlib.sha256(source.read()).hexdigest() != digest:
                    raise RuntimeError("Контрольная сумма архива SU2 не совпадает.")
            self.progress_signal.emit(85, "Распаковка архива...")
            with zipfile.ZipFile(zip_path, 'r') as zip_ref:
                zip_ref.extractall(self.install_dir)
            try:
                os.remove(zip_path)
            except Exception:
                pass
            self.progress_signal.emit(95, "Поиск исполняемого файла...")
            su2_cfd_path = os.path.join(self.install_dir, "bin", "SU2_CFD.exe" if windows else "SU2_CFD")
            if os.path.isfile(su2_cfd_path):
                if not windows:
                    os.chmod(su2_cfd_path, 0o755)
                self.finished_signal.emit(True, su2_cfd_path)
            else:
                self.finished_signal.emit(False, "Не удалось найти SU2_CFD в распакованной папке.")
        except Exception as e:
            self.finished_signal.emit(False, str(e))


# ---------------------------------------------------------------------------
# Память процесса (без psutil)
# ---------------------------------------------------------------------------
def _get_process_rss_bytes():
    """Возвращает RSS текущего процесса в байтах. Без зависимостей."""
    try:
        if sys.platform == "win32":
            # Windows: GetProcessMemoryInfo
            class PROCESS_MEMORY_COUNTERS(ctypes.Structure):
                _fields_ = [
                    ("cb", ctypes.c_ulong),
                    ("PageFaultCount", ctypes.c_ulong),
                    ("PeakWorkingSetSize", ctypes.c_size_t),
                    ("WorkingSetSize", ctypes.c_size_t),
                    ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                    ("PagefileUsage", ctypes.c_size_t),
                    ("PeakPagefileUsage", ctypes.c_size_t),
                ]
            counters = PROCESS_MEMORY_COUNTERS()
            counters.cb = ctypes.sizeof(PROCESS_MEMORY_COUNTERS)
            psapi = ctypes.windll.psapi
            kernel32 = ctypes.windll.kernel32
            handle = kernel32.GetCurrentProcess()
            if psapi.GetProcessMemoryInfo(handle, ctypes.byref(counters),
                                          counters.cb):
                return int(counters.WorkingSetSize)
            return 0
        else:
            # Unix: ru_maxrss в килобайтах
            if _resource is None:
                return 0
            usage = _resource.getrusage(_resource.RUSAGE_SELF)
            return int(usage.ru_maxrss) * 1024
    except Exception:
        return 0


def format_memory_size(num_bytes: int) -> str:
    if num_bytes <= 0:
        return "Memory: --"
    mb = num_bytes / (1024 * 1024)
    if mb > 1024:
        return f"Memory: {mb / 1024:.2f} GB"
    return f"Memory: {mb:.1f} MB"


# ---------------------------------------------------------------------------
# Реальное количество ядер CPU
# ---------------------------------------------------------------------------
def _format_duration(seconds: float) -> str:
    """Человеческий формат длительности: '45 с', '2 мин 15 с', '1 ч 12 мин'."""
    try:
        seconds = max(0, int(round(float(seconds))))
    except Exception:
        return "—"
    if seconds < 60:
        return f"{seconds} с"
    m, s = divmod(seconds, 60)
    if m < 60:
        return f"{m} мин {s} с"
    h, m = divmod(m, 60)
    return f"{h} ч {m} мин"


def _detect_cpu_cores() -> dict:
    """Возвращает dict с информацией о доступных ядрах.

    Поля:
      physical       — физические ядра (без гиперпоточности)
      logical        — логические ядра (с HT/SMT)
      mpi_max        — безопасный максимум для mpiexec
      recommended    — рекомендуемое значение по умолчанию
    """
    physical = os.cpu_count() or 1
    logical = physical
    # psutil: точные физические
    try:
        import psutil  # type: ignore
        physical = psutil.cpu_count(logical=False) or physical
        logical = psutil.cpu_count(logical=True) or logical
    except Exception:
        # psutil нет — фоллбэк: считаем, что HT нет, physical == logical
        pass
    # mpiexec / Microsoft MPI (Windows): по умолчанию до 64 процессов
    # без HPC Pack. На практике безопаснее physical.
    # На Linux OpenMPI / MPICH — без жёсткого лимита, но physical
    # почти всегда лучше.
    mpi_max = min(physical, 64)
    recommended = max(1, min(physical, 8))
    return {
        "physical": physical,
        "logical": logical,
        "mpi_max": mpi_max,
        "recommended": recommended,
    }


# ---------------------------------------------------------------------------
# 2D-графики результатов
# ---------------------------------------------------------------------------
def decimate_keep_topology(mesh, target_reduction):
    """Прореживание с сохранением топологии (замкнутости) поверхности.

    pyvista 0.45+ убрал kwarg preserve_topology — тогда топологию
    гарантируем прямым vtkDecimatePro.PreserveTopologyOn(). Замкнутость
    важна: телооблекающая сетка строится по замкнутому объединению тел.
    """
    try:
        return mesh.decimate(target_reduction=target_reduction,
                             preserve_topology=True)
    except TypeError:
        pass
    except Exception:
        raise
    from vtkmodules.vtkFiltersCore import vtkDecimatePro
    _d = vtkDecimatePro()
    _d.SetInputData(mesh)
    _d.SetTargetReduction(float(target_reduction))
    _d.PreserveTopologyOn()
    _d.Update()
    return pv.PolyData(_d.GetOutput())


class _McpInvoker(QObject):
    """Мост потоков MCP → Qt: вызов обработчиков ТОЛЬКО в главном потоке.

    TCP-тред MCP-сервера эмитит trigger(request, queue); связь queued —
    слот исполняется в потоке MainWindow, результат кладётся в queue,
    из которого его забирает TCP-тред.
    """
    trigger = pyqtSignal(object, object)
    log_message = pyqtSignal(str)

    def __init__(self, window):
        super().__init__(window)
        self._window = window

    def dispatch(self, name, args):
        """Выполняет инструмент в главном потоке, возвращает dict."""
        import queue as _queue
        q = _queue.Queue(maxsize=1)
        self.trigger.emit({"name": name, "args": args}, q)
        try:
            return q.get(timeout=900.0)
        except Exception:
            return {"error": "Таймаут выполнения инструмента %s" % name}


class McpTcpServer(threading.Thread):
    """TCP-сервер MCP: 127.0.0.1, line-delimited JSON-RPC.

    Живёт в приложении; каждый клиент получает собственную MCP-сессию,
    чтобы долгоживущий мост не блокировал проверку связи и других агентов.
    """

    def __init__(self, invoker, host="127.0.0.1", port=8765, log=None):
        super().__init__(daemon=True, name="AeroMcpTcp")
        self._invoker = invoker
        self._host = host
        self._port = int(port)
        self._log = log or (lambda *a: None)
        self._sock = None
        self._stopping = False
        self._clients = set()
        self._clients_lock = threading.Lock()
        self._ready = threading.Event()
        self._start_error = None
        self.port = self._port

    def run(self):
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            self._sock.bind((self._host, self._port))
        except OSError as exc:
            self._start_error = "Не удалось занять порт %d: %s" % (self._port, exc)
            self._ready.set()
            self._log("MCP: " + self._start_error)
            self._sock.close()
            return
        self._sock.listen(16)
        self._sock.settimeout(0.5)
        self.port = self._sock.getsockname()[1]
        self._ready.set()
        self._log("MCP: сервер на %s:%d — инструменты: %d"
                  % (self._host, self.port, len(_mcp_tools_list())))
        try:
            while not self._stopping:
                try:
                    conn, addr = self._sock.accept()
                except socket.timeout:
                    continue
                except OSError:
                    break
                if self._stopping:
                    conn.close()
                    break
                # Один долгоживущий stdio-мост не должен блокировать
                # диагностику или другого агента. Состояние MCP — на клиента.
                with self._clients_lock:
                    self._clients.add(conn)
                threading.Thread(target=self._serve_client, args=(conn, addr),
                                 daemon=True, name="AeroMcpClient").start()
        finally:
            self._sock.close()

    def _serve_client(self, conn, addr):
        from mcp.server import AeroMcpServer
        srv = AeroMcpServer(
            executor=lambda name, args: self._invoker.dispatch(name, args))
        try:
            with conn:
                self._serve(conn, srv, addr)
        except OSError as exc:
            if not self._stopping:
                self._log("MCP: ошибка соединения %s: %s" % (addr, exc))
        except Exception as exc:
            self._log("MCP: ошибка соединения %s: %s" % (addr, exc))
        finally:
            with self._clients_lock:
                self._clients.discard(conn)

    def _serve(self, conn, srv, addr):
        if addr[0] not in ("127.0.0.1", "::1", "localhost"):
            self._log("MCP: соединение с %s отклонено (только localhost)"
                      % addr[0])
            return
        conn.settimeout(900.0)
        with conn.makefile("r", encoding="utf-8", newline="\n") as f:
            for line in f:
                if self._stopping:
                    break
                line = line.strip()
                if not line:
                    continue
                try:
                    reply = srv.handle_line(line)
                except Exception as exc:
                    self._log("MCP: обработчик упал: %s" % exc)
                    reply = None
                if reply:
                    conn.sendall((reply + "\n").encode("utf-8"))

    def stop(self):
        self._stopping = True
        if self._sock:
            self._sock.close()
        with self._clients_lock:
            for conn in tuple(self._clients):
                try:
                    conn.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass


def _mcp_tools_list():
    from mcp.server import TOOL_REGISTRY
    return list(TOOL_REGISTRY)


class AeroPlotCanvas(FigureCanvas):
    def __init__(self, parent=None, width=5, height=3, dpi=100):
        fig = Figure(figsize=(width, height), dpi=dpi, facecolor='#FAFAFB')
        self.axes1 = fig.add_subplot(121)
        self.axes2 = fig.add_subplot(122)
        super().__init__(fig)
        self.setParent(parent)
        self.setup_plot()

    def setup_plot(self):
        self.axes1.set_title("Поляра: CL vs CD", fontsize=9, fontweight='bold', color='#22384A')
        self.axes1.set_xlabel("CD (сопротивление)", fontsize=8)
        self.axes1.set_ylabel("CL (подъемная сила)", fontsize=8)
        self.axes1.grid(True, linestyle='--', alpha=0.5)
        self.axes1.tick_params(labelsize=8)
        self.axes2.set_title("Подъемная сила: CL vs AoA", fontsize=9, fontweight='bold', color='#22384A')
        self.axes2.set_xlabel("AoA (угол атаки, град)", fontsize=8)
        self.axes2.set_ylabel("CL (подъемная сила)", fontsize=8)
        self.axes2.grid(True, linestyle='--', alpha=0.5)
        self.axes2.tick_params(labelsize=8)
        self.figure.tight_layout()

    def update_plots(self, results):
        self.axes1.clear()
        self.axes2.clear()
        self.setup_plot()
        valid_res = [r for r in results if not r.get("error", True)
                     and r.get("converged") is not False]
        if not valid_res:
            self.draw()
            return
        aoas = [r["aoa"] for r in valid_res]
        cls = [r["cl"] for r in valid_res]
        cds = [r["cd"] for r in valid_res]
        order = np.argsort(aoas)
        aoas_sorted = np.array(aoas)[order]
        cls_sorted = np.array(cls)[order]
        cds_sorted = np.array(cds)[order]
        self.axes1.plot(cds_sorted, cls_sorted, 'o-r', linewidth=1.5, label="Поляра")
        self.axes2.plot(aoas_sorted, cls_sorted, 'o-b', linewidth=1.5, label="CL")
        self.axes1.legend(fontsize=7)
        self.axes2.legend(fontsize=7)
        self.draw()


# ---------------------------------------------------------------------------
# Главное окно
# ---------------------------------------------------------------------------
class _ButtonTextFitFilter(QObject):
    """Wrap labels using actual font metrics and keep the original text."""
    def eventFilter(self, obj, event):
        if event.type() in (QEvent.Show, QEvent.Resize, QEvent.FontChange, QEvent.Paint) and isinstance(obj, QPushButton):
            if obj.text() and obj.width() > 0:
                self._fit(obj)
        return False

    @staticmethod
    def _fit(btn):
        if getattr(btn, '_fitting', False):
            return
        key = (btn.text(),btn.width(),btn.font().key(),bool(btn.menu()),btn.icon().isNull())
        if key == getattr(btn, '_fit_key', None):
            return
        btn._fitting = True
        try:
            if btn.text() != getattr(btn,'_wrapped',None):
                btn._original = btn.text()
                btn._min_height = btn.minimumHeight()
            metrics = btn.fontMetrics()
            padding = 26 + (16 if btn.menu() else 0)
            longest = max((metrics.horizontalAdvance(t) for t in btn._original.split()),default=0)
            required = min(btn.maximumWidth(),longest+padding+4)
            if btn.minimumWidth() < required:
                btn.setMinimumWidth(required)
            width = btn.width()-padding
            if not btn.icon().isNull():
                width -= btn.iconSize().width()+5
            if width < 18:
                return
            lines = []
            for part in btn._original.split('\n'):
                line = ''
                for word in part.split():
                    candidate = (line+' '+word).strip()
                    if line and metrics.horizontalAdvance(candidate)>width:
                        lines.append(line)
                        line = ''
                    while len(word)>1 and metrics.horizontalAdvance(word)>width:
                        n = len(word)-1
                        while n>1 and metrics.horizontalAdvance(word[:n])>width:
                            n -= 1
                        lines.append(word[:n])
                        word = word[n:]
                    line = (line+' '+word).strip()
                lines.append(line)
            btn._wrapped = '\n'.join(lines)
            if btn.text()!=btn._wrapped:
                btn.setText(btn._wrapped)
            height = max(btn._min_height,metrics.lineSpacing()*len(lines)+14)
            if btn.maximumHeight() < height and len(lines)>1:
                btn.setMaximumHeight(height)
            btn.setMinimumHeight(min(height,btn.maximumHeight()))
            btn._fit_key = (btn.text(),*key[1:])
        finally:
            btn._fitting = False


from ui.model_tools import ModelTools, hint
from ui import workspace
from ui import materials
from geometry.materials import step_materials, obj_material, estimate
from ui.i18n import Combo as QComboBox, tr
from ui import studio


# ---------------------------------------------------------------------------
# Единицы значений правил (как в COMSOL): хранение в базовых единицах
# (м, °, кг), отображение — в выбранных пользователем.
# ---------------------------------------------------------------------------
RULE_UNIT_TABLE = {
    "length": ("Длина", (("м", 1.0), ("мм", 0.001), ("см", 0.01),
                         ("дюйм", 0.0254))),
    "angle": ("Углы", (("°", 1.0), ("рад", 57.29577951308232))),
    "mass": ("Масса", (("кг", 1.0), ("т", 1000.0), ("г", 0.001))),
}

RULE_PARAM_DIMENSION = {
    "span": "length", "chord_root": "length", "chord_tip": "length",
    "sweep": "angle", "twist": "angle", "mass": "mass",
}

DEFAULT_RULE_UNITS = {"length": "м", "angle": "°", "mass": "кг"}


def rule_display_value(value, dimension, unit):
    """Значение правила в выбранной единице (строкой, с суффиксом).

    ``value`` хранится в базовой единице размерности (м, °, кг);
    отображаем value / фактор выбранной единицы.
    """
    spec = RULE_UNIT_TABLE.get(dimension)
    if spec is None:
        return str(value)
    factors = dict(spec[1])
    if unit not in factors:
        unit = spec[1][0][0]
    factor = factors[unit]

    def _one(v):
        try:
            v = float(v) / factor
        except (TypeError, ValueError):
            return str(v)
        if abs(v - round(v)) < 1e-9 and abs(v) < 1e6:
            return "%g" % round(v)
        return "%.6g" % v

    if isinstance(value, (list, tuple)):
        return "[%s, %s] %s" % (_one(value[0]), _one(value[1]), unit)
    return "%s %s" % (_one(value), unit)


class MainWindow(ModelTools, QMainWindow, ResultsMixin):
    model_edges = False

    def __init__(self):
        super().__init__()
        self.setAcceptDrops(True)
        self.setWindowTitle("AeroOpt v4.0")
        screen = QApplication.primaryScreen().availableGeometry()
        self.resize(min(1560,screen.width()-18),min(960,screen.height()-58))
        self.move(screen.center()-self.rect().center())
        # Перенос подписей на кнопках в окне и диалогах.
        _app = QApplication.instance()
        if _app is not None:
            self._btn_fit_filter = _ButtonTextFitFilter(self)
            _app.installEventFilter(self._btn_fit_filter)

        # ------------------------ данные -------------------------------
        # Полётные условия — теперь единый объект
        self.beam_settings = {}
        self.flight = FlightConditions()

        self.bodies = []
        # Единицы модели: множитель, уже применённый к координатам
        # загруженной геометрии. 1.0 = метры. Меняется в Design Rules
        # (метод apply_model_units), а не только при импорте CAD.
        self._model_unit_factor = 1.0
        self.next_body_id = 0
        self.all_results = []
        self._measurement_rows = []
        self._run_geometry_ref = None
        self._run_flap_angle = None
        self.worker = None
        self.sweep_worker = None
        self.opt_worker = None
        self._last_aeroelastic = None
        self.session = None
        self.session_runner = None
        self.current_selected_body_index = -1
        self.flow_arrow_actor = None
        self._stale_flow_session = None
        self.current_surface_mesh = None
        self.surface_path = None
        # Камера запоминается между перерисовками карты поля. Сбрасывается
        # только при загрузке НОВОГО результата: тогда вид надо подобрать
        # заново, а при смене отображаемой величины — оставить как есть.
        self._flow_scene_ready = False
        self.current_volume_mesh = None
        self.latest_case_dir = None
        self.wing_box_actor = None
        self.rule_set = RuleSet()
        self.mesh_ready = False
        self.paused_case_dir = None
        self.pause_requested = False
        self.generation_history = []
        self._mesh_worker = None
        self._meshing = False
        self._mesh_start_time = None
        self._opt_running = False
        self._eta_ema = None
        # Объявлены здесь, а не в местах первого использования: атрибут,
        # впервые присваиваемый внутри другого метода, существует только
        # после его вызова. Именно так SessionRunner упал с
        # AttributeError: '_mesh_note_shown' — атрибут был объявлен в
        # чужом классе. Сейчас все четыре читаются только после
        # присваивания, но гарантируется это случайно, а не кодом.
        self._install_worker = None
        self._mem_install_worker = None
        self._last_logged_pct = -1
        self._sym_clip_planes = []
        # Значение ядер, реально применяемое в расчёте.
        # Источник истины — физические ядра, не os.cpu_count() (тот
        # возвращает логические и завышает для HT-машин).
        cpu_info = _detect_cpu_cores()
        self._cpu_cores_pending = cpu_info["recommended"]
        # Гибридный GPU-режим: какой вычислитель и доля GPU.
        # Применяются через кнопку «Готово: Применить» (apply_load_level) и
        # передаются в CalculationSession при следующем запуске.
        self._compute_device_pending = "cpu"     # "cpu" | "cpu_gpu"
        self._gpu_percent_pending = 0            # 0..100
        self._gpu_percent_last_applied = 0       # для лога «откат на CPU»

        # === T6: инициализация LicenseChecker (если доступен) ===========
        # Сервер лицензий и HMAC-ключ берутся из переменных окружения
        # или из config.settings (если добавите). По умолчанию — публичный
        # сервер разработки. В прод-сборке подмените через .env.
        self._license = None
        if _LICENSE_AVAILABLE:
            try:
# URL по умолчанию: raw.githubusercontent.com (в license_checker.py)
                # Кастомный URL можно задать через переменную окружения
                server = os.environ.get("AEROOPT_LICENSE_SERVER", None)
                self._license = LicenseChecker(
                    server_url=server,
                    app_version="4.1.0",
                )
                status = self._license.bootstrap()
                if status == LicenseStatus.ACTIVE:
                    pass  # всё ок — без шума
                elif status == LicenseStatus.GRACE:
                    print(f"[AeroOpt] License: grace period "
                          f"({self._license.get_status_text()})")
                else:
                    print(f"[AeroOpt] License: {self._license.get_status_text()}")
            except Exception as _e:
                print(f"[AeroOpt] License init error: {_e}")
                self._license = None
        # =================================================================

        # ==================== МЕНЮ (Файл) ==============================
        menu_bar = self.menuBar()
        file_menu = menu_bar.addMenu("Файл")
        open_action = file_menu.addAction("Открыть проект")
        open_action.triggered.connect(self.load_project)
        save_action = file_menu.addAction("Сохранить проект")
        self._project_path = None
        save_action.setShortcut("Ctrl+S")
        save_action.triggered.connect(self.save_project)
        save_as_action = file_menu.addAction("Сохранить как...")
        save_as_action.setShortcut("Ctrl+Shift+S")
        save_as_action.triggered.connect(self.save_project_as)
        self.run_history = []
        self._recent = file_menu.addMenu("Недавние проекты")
        self._setup_results(menu_bar, file_menu)
        file_menu.addSeparator()
        reset_action = file_menu.addAction("Сбросить интерфейс")
        reset_action.triggered.connect(self.reset_interface)

        # === T6: меню «Лицензия» ========================================
        license_menu = menu_bar.addMenu("Лицензия")
        license_menu.addAction("Тарифы AeroOpt…", self._pricing)
        license_menu.addAction("Начать Trial на 14 дней…", self._start_trial)
        license_menu.addAction("Перенести лицензию…", self._transfer_license)
        act_activate = license_menu.addAction("Активировать ключ...")
        act_activate.triggered.connect(self._show_activate_dialog)
        act_status = license_menu.addAction("Статус лицензии")
        act_status.triggered.connect(self._show_license_status)
        act_deactivate = license_menu.addAction("Отвязать эту машину")
        act_deactivate.triggered.connect(self._deactivate_license)
        # =================================================================

        main_central_widget = QWidget()
        self.setCentralWidget(main_central_widget)
        main_layout = QVBoxLayout(main_central_widget)
        main_layout.setContentsMargins(5, 5, 5, 5)

        workspace.toolbar(self, main_layout)

        # ==================== ОСНОВНОЙ СПЛИТТЕР =======================
        self.outer_splitter = QSplitter(Qt.Horizontal)
        main_layout.addWidget(self.outer_splitter, 1)

        self.left_panel_splitter = QSplitter(Qt.Horizontal)
        self.outer_splitter.addWidget(self.left_panel_splitter)

        # 1. Дерево Model Builder (слева)
        self.tree = QTreeWidget()
        self.tree.setHeaderLabel("Проект")
        self.tree.setMinimumWidth(260)
        self.tree.setMaximumWidth(350)
        self.left_panel_splitter.addWidget(self.tree)
        root_item = QTreeWidgetItem(self.tree, ["aeroopt_project.aop (root)"])
        self.tree.addTopLevelItem(root_item)
        root_item.setExpanded(True)
        # Global Definitions — теперь содержит И полётные условия, И правила
        global_defs = QTreeWidgetItem(root_item, ["Global Definitions"])
        self.item_global_defs = global_defs
        # Узел 'Flight Conditions' больше не нужен — страница объединена
        self.item_rules = QTreeWidgetItem(global_defs, ["Design Rules (Правила проектирования)"])
        # «Формат конфигурации» — это настройка расчёта, а не результат,
        # поэтому узел живёт в Global Definitions.
        self.item_presets = QTreeWidgetItem(
            global_defs, ["Config Presets (Формат конфигурации)"])
        global_defs.setExpanded(True)
        component = QTreeWidgetItem(root_item, ["Component 1 (comp1)"])
        self.item_component = component
        component.setExpanded(True)
        geom = component
        self.item_components = QTreeWidgetItem(geom, ["Component List (Список деталей)"])
        self.item_fuselage = QTreeWidgetItem(geom, ["Fuselage Generator"])
        self.item_wing = QTreeWidgetItem(geom, ["Wing Generator"])
        self.item_flaps_slats = QTreeWidgetItem(geom, ["Flaps & Slats"])
        self.item_stabilizers = QTreeWidgetItem(geom, ["Stabilizers & Tail"])
        # Узел 'Active Parts' убран — дублировал таблицу bodies_table
        geom.setExpanded(True)
        self.item_mesh = QTreeWidgetItem(component, ["Mesh 1"])
        study = QTreeWidgetItem(root_item, ["Study 1"])
        self.item_study = study
        self.item_solver = QTreeWidgetItem(study, ["Solver Settings"])
        self.item_opt = QTreeWidgetItem(study, ["Multipoint Optimization"])
        # ТЗ: аэроупругость (средний приоритет) и прочность (низкий)
        self.item_aeroelastic = QTreeWidgetItem(
            study, ["Aeroelasticity (Флатер и дивергенция)"])
        self.item_structural = QTreeWidgetItem(
            study, ["Strength (Прочность корневого сечения)"])
        study.setExpanded(True)
        results_node = QTreeWidgetItem(root_item, ["Results"])
        self.item_results = results_node
        # Старая страница-заглушка «Trim & Balancing» объединена с полной
        # механикой: один раздел «Массы, центровка и балансировка».
        self.item_balance = QTreeWidgetItem(
            results_node,
            ["Trim & Balance (Массы, центровка, балансировка)"])
        self.item_flow_viz = QTreeWidgetItem(results_node, ["Flow Visualization (Поле обтекания)"])
        self.item_history = QTreeWidgetItem(results_node, ["Generation History"])
        # ТЗ: «Спецфункции» и «Формат конфигурации»
        self.item_specials = QTreeWidgetItem(
            results_node, ["Special Functions (Поляра и отчёты)"])
        results_node.setExpanded(True)

        # 2. Панель настроек (посередине)
        self.settings_container = QWidget()
        self.settings_container.setMinimumWidth(320)
        self.settings_container.setMaximumWidth(420)
        settings_outer_lay = QVBoxLayout(self.settings_container)
        settings_outer_lay.setContentsMargins(0, 0, 0, 0)
        settings_outer_lay.setSpacing(0)
        header_widget = QWidget()
        header_widget.setObjectName("inspectorTitle")
        header_layout = QHBoxLayout(header_widget)
        header_layout.setContentsMargins(10, 6, 10, 6)
        self.lbl_settings_header = QLabel("AeroOpt")
        self.lbl_settings_header.setStyleSheet("font-weight: bold; color: #2c4257; font-size: 11px;")
        header_layout.addWidget(self.lbl_settings_header)
        settings_outer_lay.addWidget(header_widget)
        self.settings_stack = workspace.Pages()
        # Страницы с длинными подписями кнопок (например «Формат
        # конфигурации») растягивали стек, и вся панель настроек
        # разъезжалась при переключении. Стек больше не влияет на
        # ширину панели, а широкое содержимое уходит в прокрутку.
        self.settings_stack.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self._settings_scroll = QScrollArea()
        self._settings_scroll.setWidgetResizable(True)
        self._settings_scroll.setFrameShape(QFrame.NoFrame)
        self._settings_scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarAsNeeded)
        self._settings_scroll.setWidget(self.settings_stack)
        self.settings_stack.currentChanged.connect(self.settings_stack.sync)
        settings_outer_lay.addWidget(self._settings_scroll)
        self.left_panel_splitter.addWidget(self.settings_container)
        self.left_panel_splitter.setSizes([260, 340])

        # ==================== СТРАНИЦЫ НАСТРОЕК =======================

        # Page Global Definitions: Полётные условия + Design Rules
        self.page_global_defs = QWidget()
        gd_lay = QVBoxLayout(self.page_global_defs)
        gd_lay.setContentsMargins(10, 10, 10, 10)

        # --- QGroupBox: Полётные условия (всё, что раньше было на page_conditions)
        fc_group = QGroupBox("Полётные условия (Flight Conditions)")
        fc_lay = QFormLayout(fc_group)

        fc_lay.setVerticalSpacing(12)
        fc_lay.addRow(hint("Пресет задаёт пример режима SU2. Выберите «Вручную» для своих значений. Скорость и высота определяют число Маха, угол атаки задаёт направление потока."))
        self.combo_flight_preset = QComboBox()
        for name in list_flight_presets():
            self.combo_flight_preset.addItem(name)
        for i in range(self.combo_flight_preset.count()):
            preset = FLIGHT_PRESETS[self.combo_flight_preset.itemText(i)]
            self.combo_flight_preset.setItemData(i, f"{preset.speed_m_s:g} м/с · {preset.altitude_m:g} м · {preset.aoa_deg:g}°", Qt.ToolTipRole)
        self.combo_flight_preset.setCurrentIndex(self.combo_flight_preset.count()-1)
        self.combo_flight_preset.currentTextChanged.connect(self.on_flight_preset_changed)
        fc_lay.addRow("Пресет:", self.combo_flight_preset)

        self.input_speed = QDoubleSpinBox()
        self.input_speed.setRange(1, 500)
        self.input_speed.setValue(self.flight.speed_m_s)
        self.input_speed.setSuffix(" м/с")
        self.input_speed.setToolTip(
            "Скорость набегающего потока в м/с. Из неё вместе с высотой "
            "автоматически считается число Маха и параметры ISA-атмосферы."
        )
        fc_lay.addRow("Скорость:", self.input_speed)

        self.input_alt = QSpinBox()
        self.input_alt.setRange(0, 20000)
        self.input_alt.setValue(int(self.flight.altitude_m))
        self.input_alt.setSuffix(" м")
        self.input_alt.setToolTip(
            "Высота полёта над уровнем моря (м). До 11 000 м используется "
            "стандартная атмосфера ISA; выше — экстраполяция по тропопаузе."
        )
        fc_lay.addRow("Высота полёта:", self.input_alt)

        self.input_aoa = QDoubleSpinBox()
        self.input_aoa.setRange(-15, 25)
        self.input_aoa.setValue(self.flight.aoa_deg)
        self.input_aoa.setSuffix(" °")
        self.input_aoa.setToolTip(
            "Угол атаки в градусах — угол между хордой крыла и направлением "
            "набегающего потока. Используется как AOA в config.cfg SU2."
        )
        fc_lay.addRow("Угол атаки:", self.input_aoa)

        self.lbl_isa = QLabel("—")
        self.lbl_isa.setWordWrap(True)
        self.lbl_isa.setStyleSheet("color:#2E5A78; font-weight:bold;")
        self.lbl_isa.setToolTip(
            "Параметры стандартной атмосферы для текущей высоты: "
            "T — температура, P — давление, ρ — плотность, M — число Маха."
        )
        fc_lay.addRow("Атмосфера (ISA):", self.lbl_isa)

        self.input_speed.valueChanged.connect(self.on_flight_field_changed)
        self.input_alt.valueChanged.connect(self.on_flight_field_changed)
        self.input_aoa.valueChanged.connect(self.on_flight_field_changed)

        # Кнопка применения — без неё изменения в self.flight не пишутся
        # (раньше изменения подхватывались сразу; теперь явный «commit»)
        self.btn_apply_flight = QPushButton("Применить условия полёта")
        self.btn_apply_flight.setToolTip(
            "Применить введённые скорость/высоту/AoA к текущей сессии расчёта. "
            "До нажатия изменения только отображаются в полях."
        )
        self.btn_apply_flight.clicked.connect(self.apply_flight_conditions)
        fc_lay.addRow(self.btn_apply_flight)

        gd_lay.addWidget(fc_group)

        # --- QGroupBox: Design Rules (содержимое бывшей page_rules)
        rules_group = QGroupBox("Правила проектирования (Design Rules)")
        rules_lay = QVBoxLayout(rules_group)

        # =================================================================

        preset_group = QGroupBox("Готовые наборы (пресеты)")
        pg_lay = QHBoxLayout(preset_group)
        self.combo_preset = QComboBox()
        for name in PRESETS.keys():
            self.combo_preset.addItem(name)
        btn_load_preset_rules = QPushButton("Загрузить")
        btn_load_preset_rules.clicked.connect(self.load_rule_preset)
        pg_lay.addWidget(self.combo_preset)
        pg_lay.addWidget(btn_load_preset_rules)
        rules_lay.addWidget(preset_group)
        # Единицы значений правил (как в COMSOL): отдельные селекторы
        # для длины, углов и массы + «Применить». Не QGroupBox: группа
        # без гидов ломает контракт контекстной справки (guideInfo).
        units_group = QWidget()
        _ug = QVBoxLayout(units_group)
        _ug.setContentsMargins(0, 0, 0, 0)
        _ug.addWidget(QLabel("Единицы значений правил"))
        uf = QFormLayout()
        _ug.addLayout(uf)
        combo_len = QComboBox()
        combo_len.addItems([u for u, _f in RULE_UNIT_TABLE["length"][1]])
        combo_ang = QComboBox()
        combo_ang.addItems([u for u, _f in RULE_UNIT_TABLE["angle"][1]])
        combo_mas = QComboBox()
        combo_mas.addItems([u for u, _f in RULE_UNIT_TABLE["mass"][1]])
        _cur = getattr(self, "_rule_units", dict(DEFAULT_RULE_UNITS))
        if _cur.get("length") in ("м", "мм", "см", "дюйм"):
            combo_len.setCurrentText(_cur["length"])
        if _cur.get("angle") in ("°", "рад"):
            combo_ang.setCurrentText(_cur["angle"])
        if _cur.get("mass") in ("кг", "т", "г"):
            combo_mas.setCurrentText(_cur["mass"])
        uf.addRow("Длина:", combo_len)
        uf.addRow("Углы:", combo_ang)
        uf.addRow("Масса:", combo_mas)
        btn_apply_units = QPushButton("Применить")
        btn_apply_units.setObjectName("primary")
        btn_apply_units.clicked.connect(
            lambda: self.apply_rule_units(combo_len.currentText(),
                                          combo_ang.currentText(),
                                          combo_mas.currentText()))
        uf.addRow(btn_apply_units)
        units_group.setToolTip(
            "В каких единицах показывать значения правил длины, углов и "
            "массы. Хранение всегда в базовых (м, °, кг) — проверки и "
            "оптимизация от выбора не зависят.")
        rules_lay.addWidget(units_group)

        rule_help = hint("")
        def show_rules(name):
            rules = PRESETS[name]().rules
            rule_help.setText(tr("«Загрузить» заменит текущие ограничения. В набор входят") + " " +
                              ", ".join(tr(r.name) for r in rules) + ".")
        self.refresh_rules_hint = show_rules
        if self.combo_preset.count():
            self.combo_preset.currentTextChanged.connect(show_rules)
            show_rules(self.combo_preset.currentText())
        rules_lay.addWidget(rule_help)

        self.rules_table = QTableWidget(0, 6)
        self.rules_table.setHorizontalHeaderLabels(["Имя", "Параметр", "Условие", "Значение", "Тип", "Вкл"])
        self.rules_table.horizontalHeader().setStretchLastSection(True)
        # Множественное выделение — Ctrl/Shift по строкам, чтобы можно было
        # удалить сразу несколько правил одной кнопкой.
        self.rules_table.setSelectionBehavior(QTableWidget.SelectRows)
        self.rules_table.setSelectionMode(QTableWidget.ExtendedSelection)
        rules_lay.addWidget(self.rules_table)

        rules_btn_lay = QHBoxLayout()
        btn_add_rule = QPushButton("Добавить")
        btn_add_rule.clicked.connect(self.add_rule_dialog)
        btn_rem_rule = QPushButton("Удалить")
        btn_rem_rule.clicked.connect(self.remove_selected_rule)
        btn_check_rules = QPushButton("Проверить")
        btn_check_rules.clicked.connect(self.check_rules_consistency)
        btn_goals_rule = QPushButton("Цели крыла…")
        btn_goals_rule.setToolTip(
            "Мастер «Какое крыло хочешь?»: цели проектирования "
            "(крейсер, посадка, габариты) превращаются в правила")
        btn_goals_rule.clicked.connect(self.show_goals_dialog)
        rules_btn_lay.addWidget(btn_goals_rule)
        rules_btn_lay.addWidget(btn_add_rule)
        rules_btn_lay.addWidget(btn_rem_rule)
        rules_btn_lay.addWidget(btn_check_rules)
        rules_lay.addLayout(rules_btn_lay)

        rules_io_lay = QHBoxLayout()
        btn_save_rules = QPushButton("Сохранить")
        btn_save_rules.clicked.connect(self.save_rule_set)
        btn_load_rules = QPushButton("Открыть")
        btn_load_rules.clicked.connect(self.load_rule_set)
        btn_validate_now = QPushButton("Готово: Проверить")
        btn_validate_now.clicked.connect(self.validate_current_design)
        rules_io_lay.addWidget(btn_save_rules)
        rules_io_lay.addWidget(btn_load_rules)
        rules_io_lay.addWidget(btn_validate_now)
        rules_lay.addLayout(rules_io_lay)

        gd_lay.addWidget(rules_group)
        gd_lay.addStretch()

        self.settings_stack.addWidget(self.page_global_defs)

        # Page 3: Component List
        self.page_components = QWidget()
        lay3 = QVBoxLayout(self.page_components)
        lay3.setContentsMargins(10, 10, 10, 10)
        wizard_group = QGroupBox("Помощник импорта (Import Wizard)")
        wiz_lay = QVBoxLayout(wizard_group)
        # Сокращённый текст + кнопка «? Помощь» с подробной подсказкой
        wiz_short = self.wizard_hint = hint("Загрузите геометрию, задайте роль компонента и откройте «Сетка». STL или CAD можно перетащить в окно.")
        wiz_short.setStyleSheet("font-size: 10px; color: #2c4257;")
        wiz_lay.addWidget(wiz_short)
        btn_wiz_help = QPushButton("Помощь")
        btn_wiz_help.setToolTip(
            "Шаг 1: Нажмите «Фюзеляж» или «STL» и выберите файл. Помимо "
            "STL принимаются CAD-форматы — STEP, IGES, Parasolid, ACIS, "
            "BREP, NASTRAN, PLY, OBJ, OFF; они триангулируются через "
            "gmsh автоматически.\n"
            "Шаг 2: В таблице ниже выберите роль детали из выпадающего списка "
            "(для полной модели используйте «Произвольный самолет»/«Другое»).\n"
            "Шаг 3: Выберите в дереве слева узел «Сетка» и нажмите "
            "«Построить расчётную сетку»."
        )
        btn_wiz_help.clicked.connect(
            lambda checked=False: QToolTip.showText(
                btn_wiz_help.mapToGlobal(btn_wiz_help.rect().bottomRight()),
                btn_wiz_help.toolTip()
            )
        )
        wiz_lay.addWidget(btn_wiz_help)
        lay3.addWidget(wizard_group)
        btn_load_lay = QHBoxLayout()
        self.btn_add_import = QPushButton("Импорт")
        self.btn_add_import.clicked.connect(self.load_stl_import)
        self.btn_add_primitive = QPushButton("Примитив")
        menu = QMenu()
        menu.addAction("Куб", lambda: self._create_primitive("Куб"))
        menu.addAction("Цилиндр", lambda: self._create_primitive("Цилиндр"))
        menu.addAction("Сфера", lambda: self._create_primitive("Сфера"))
        self.btn_add_primitive.setMenu(menu)
        btn_load_lay.addWidget(self.btn_add_import)
        btn_load_lay.addWidget(self.btn_add_primitive)
        # Кнопка загрузки официальной геометрии SU2 (ONERA M6 и др.).
        # Список случаев собирается из official_cases; если пакет недоступен,
        # кнопка всё равно создаётся, но остаётся выключенной.
        self.btn_add_official = QPushButton("Официальная геометрия")
        self.btn_add_official.setToolTip(
            "Добавить геометрию из официального тест-кейса SU2 (ONERA M6, "
            "NACA0012, RAE2822 и др.) как компонент. 3D-сетка при "
            "необходимости скачивается из официального репозитория SU2. "
            "Незамкнутая поверхность (2D-профиль, полу-модель) автоматически "
            "доводится до тела; сетка строится своя, расчёт запускается "
            "вручную — автозапуска официального кейса больше нет.")
        if official_cases is None:
            self.btn_add_official.setEnabled(False)
        else:
            official_menu = QMenu()
            self._official_menu_actions = []
            for cid in self._downloadable_official_ids():
                try:
                    case = official_cases.get_case(cid)
                except Exception:
                    continue
                act = official_menu.addAction(
                    "%s — %s" % (cid, case.name),
                    lambda checked=False, c=cid: self.load_official_geometry(c))
                self._official_menu_actions.append(act)
            if official_menu.actions():
                self.btn_add_official.setMenu(official_menu)
            else:
                self.btn_add_official.setEnabled(False)
                self.btn_add_official.setToolTip(
                    "Нет официальных 3D-кейсов с доступной сеткой.")
        lay3.addLayout(btn_load_lay)
        lay3.addWidget(self.btn_add_official)
        simplify_layout = QHBoxLayout()
        self.btn_simplify = QPushButton("Упростить или уплотнить…")
        self.btn_simplify.setToolTip(
            "Выберите компонент в таблице и задайте ползунком целевое число "
            "граней: влево — меньше полигонов (быстрее сетка), вправо — "
            "плотнее поверхность. Официальные кейсы (ONERA M6 и пр.) идут "
            "с крупными сетками — уменьшите их здесь перед построением.")
        self.btn_simplify.clicked.connect(self.simplify_geometry_dialog)
        simplify_layout.addWidget(self.btn_simplify)
        lay3.addLayout(simplify_layout)
        self.btn_union_bodies = QPushButton("Объединить пересекающиеся тела")
        self.btn_union_bodies.setToolTip(
            "Разрезает тела по линиям пересечения и отбрасывает то, что "
            "оказалось внутри другого тела: из набора деталей получается "
            "одна замкнутая оболочка.\n\n"
            "Результат показывается вместо отдельных деталей и "
            "сохраняется как unified_model.stl. Список компонентов не "
            "меняется, повторное нажатие возвращает раздельный вид.\n\n"
            "На расчётную сетку это не влияет: сетка и так строится по "
            "объединённой поверхности.")
        self.btn_union_bodies.clicked.connect(self.union_bodies)
        lay3.addWidget(self.btn_union_bodies)
        self.unified_mesh = None
        self.unified_actor = None
        self.unified_path = None
        self.bodies_table = QTableWidget(0, 3)
        self.bodies_table.setHorizontalHeaderLabels(["Компонент", "Роль", "кг"])
        from PyQt5.QtWidgets import QHeaderView
        self.bodies_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        self.bodies_table.setColumnWidth(1, 95)
        self.bodies_table.setColumnWidth(2, 70)
        # Растёт с числом строк, но не раздувается при одной детали.
        self.bodies_table.setMinimumHeight(64)
        self.bodies_table.setMaximumHeight(200)
        self.bodies_table.setSelectionBehavior(QTableWidget.SelectRows)
        self.bodies_table.setSelectionMode(QTableWidget.ExtendedSelection)
        self.bodies_table.cellClicked.connect(self.on_table_click)
        lay3.addWidget(self.bodies_table)
        self.mass_summary = QLabel()
        self.mass_summary.hide()
        lay3.addWidget(self.mass_summary)
        tool_layout = QHBoxLayout()
        self.btn_remove = QPushButton("Удалить")
        self.btn_remove.clicked.connect(self.remove_body)
        self.material_button = QPushButton("Материал…")
        self.material_button.clicked.connect(lambda: materials.edit(self))
        tool_layout.addWidget(self.material_button)
        tool_layout.addWidget(self.btn_remove)
        lay3.addLayout(tool_layout)
        self.transform_controls(lay3)
        cad_group = QGroupBox("Direct CAD Import (STEP/IGES/BREP…)")
        cad_lay = QVBoxLayout(cad_group)
        self.chk_cad_split = QCheckBox("Разбирать сборку на отдельные детали")
        self.chk_cad_split.setChecked(True)
        self.chk_cad_split.setToolTip(
            "Многодетальная сборка (несколько тел в STEP/IGES) будет "
            "импортирована как несколько компонентов с собственными "
            "именами — их можно скрывать и назначать им разные роли.\n"
            "Если выключить — вся сборка импортируется одной деталью "
            "(«сборка как деталь»).")
        self.lbl_cad_info = QLabel("Требует gmsh. Поддерживаются: STEP, "
                                   "IGES, BREP, Parasolid, ACIS, PLY, OBJ.")
        self.lbl_cad_info.setWordWrap(True)
        self.lbl_cad_info.setStyleSheet("color:#666; font-size:10px;")
        cad_lay.addWidget(self.chk_cad_split)
        cad_lay.addWidget(self.lbl_cad_info)
        lay3.addWidget(cad_group)
        # === Единицы модели: задать или изменить в любой момент =========
        units_group = QGroupBox("Единицы модели")
        units_lay = QVBoxLayout(units_group)
        units_lay.addWidget(hint("Выберите исходные единицы файла. Применение переводит координаты в метры. Повторный выбор тех же единиц масштаб не меняет."))
        units_row = QVBoxLayout()
        self.combo_model_units = QComboBox()
        for _lbl, _f in _CAD_SCALE_CHOICES:
            self.combo_model_units.addItem(_lbl, _f)
        # По умолчанию метры - координаты читаются как есть.
        self.combo_model_units.setCurrentIndex(
            max(0, [f for _l, f in _CAD_SCALE_CHOICES].index(1.0)))
        self.btn_apply_units = QPushButton("Применить ко всей геометрии")
        self.btn_apply_units.setToolTip(
            "Пересчитать координаты всех загруженных тел под выбранные\n"
            "единицы. Сетка после этого считается устаревшей.")
        self.btn_apply_units.clicked.connect(self.apply_model_units)
        units_row.addWidget(self.combo_model_units, 1)
        units_row.addWidget(self.btn_apply_units)
        units_lay.addLayout(units_row)
        self.lbl_model_units = hint("Геометрия не загружена.")
        self.lbl_model_units.setStyleSheet("color: #4A4A4A; font-size: 10px;")
        units_lay.addWidget(self.lbl_model_units)
        lay3.addWidget(units_group)

        self.settings_stack.addWidget(self.page_components)

        # Page 4: Fuselage
        self.page_fuselage = QWidget()
        lay4 = QFormLayout(self.page_fuselage)
        lay4.setContentsMargins(10, 10, 10, 10)
        self.f_length = QDoubleSpinBox(); self.f_length.setRange(2, 30); self.f_length.setValue(8); self.f_length.setSuffix(" м")
        self.f_length.setToolTip("Полная длина фюзеляжа от носа до хвоста в метрах.")
        self.f_diameter = QDoubleSpinBox(); self.f_diameter.setRange(0.5, 5); self.f_diameter.setValue(1.2); self.f_diameter.setSuffix(" м")
        self.f_diameter.setToolTip("Максимальный диаметр (или высота) поперечного сечения фюзеляжа.")
        self.f_nose_ratio = QDoubleSpinBox(); self.f_nose_ratio.setRange(0.1, 0.5); self.f_nose_ratio.setValue(0.25)
        self.f_nose_ratio.setToolTip("Доля длины, занимаемая носовой частью (скругление).")
        self.f_tail_ratio = QDoubleSpinBox(); self.f_tail_ratio.setRange(0.1, 0.5); self.f_tail_ratio.setValue(0.3)
        self.f_tail_ratio.setToolTip("Доля длины, занимаемая хвостовым сужением.")
        self.f_pos_x = QDoubleSpinBox(); self.f_pos_x.setRange(-50, 50); self.f_pos_x.setValue(0)
        self.f_pos_x.setToolTip("Смещение фюзеляжа по X относительно начала координат (м).")
        self.f_pos_y = QDoubleSpinBox(); self.f_pos_y.setRange(-50, 50); self.f_pos_y.setValue(0)
        self.f_pos_y.setToolTip("Смещение фюзеляжа по Y (м).")
        self.f_pos_z = QDoubleSpinBox(); self.f_pos_z.setRange(-50, 50); self.f_pos_z.setValue(0)
        self.f_pos_z.setToolTip("Смещение фюзеляжа по Z (м); обычно совпадает с осью симметрии модели.")
        lay4.addRow("Длина:", self.f_length)
        lay4.addRow("Диаметр:", self.f_diameter)
        lay4.addRow("Доля носа:", self.f_nose_ratio)
        lay4.addRow("Доля хвоста:", self.f_tail_ratio)
        lay4.addRow("X:", self.f_pos_x)
        lay4.addRow("Y:", self.f_pos_y)
        lay4.addRow("Z:", self.f_pos_z)
        self.btn_gen_fuselage = QPushButton("Сгенерировать фюзеляж")
        self.btn_gen_fuselage.clicked.connect(self.generate_fuselage)
        self.btn_export_fuselage = QPushButton("Экспорт фюзеляжа")
        self.btn_export_fuselage.clicked.connect(self.export_fuselage)
        lay4.addRow(self.btn_gen_fuselage)
        lay4.addRow(self.btn_export_fuselage)
        self.settings_stack.addWidget(self.page_fuselage)

        # Page 5: Wing
        scroll_wing_inner = QWidget()
        lay5 = QFormLayout(scroll_wing_inner)
        lay5.setRowWrapPolicy(QFormLayout.WrapLongRows)
        lay5.setContentsMargins(10, 10, 10, 10)
        self.w_span = QDoubleSpinBox(); self.w_span.setRange(0.5, 50); self.w_span.setValue(10)
        self.w_span.setToolTip("Полный размах крыла от законцовки до законцовки (м).")
        self.w_chord_root = QDoubleSpinBox(); self.w_chord_root.setRange(0.1, 15); self.w_chord_root.setValue(1.8)
        self.w_chord_root.setToolTip("Хорда крыла в корневом сечении (м).")
        self.w_chord_tip = QDoubleSpinBox(); self.w_chord_tip.setRange(0.1, 15); self.w_chord_tip.setValue(0.9)
        self.w_chord_tip.setToolTip("Хорда крыла в концевом сечении (м).")
        self.w_sweep = QDoubleSpinBox(); self.w_sweep.setRange(-45, 60); self.w_sweep.setValue(12)
        self.w_sweep.setToolTip("Стреловидность по передней кромке, градусы. >0 — назад.")
        self.w_twist = QDoubleSpinBox(); self.w_twist.setRange(-10, 10); self.w_twist.setValue(2)
        self.w_twist.setToolTip("Геометрическая крутка концевого сечения относительно корневого, градусы.")
        self.w_naca = QLineEdit("2412")
        self.w_naca.setToolTip("Профиль NACA 4-значного кода. Примеры: 0012, 2412, 4412.")
        self.w_pos_x = QDoubleSpinBox(); self.w_pos_x.setRange(-50, 50); self.w_pos_x.setValue(3)
        self.w_pos_x.setToolTip("X-координата корневой хорды крыла (м).")
        self.w_pos_y = QDoubleSpinBox(); self.w_pos_y.setRange(-50, 50); self.w_pos_y.setValue(0)
        self.w_pos_y.setToolTip("Y-координата корневой хорды (м).")
        self.w_pos_z = QDoubleSpinBox(); self.w_pos_z.setRange(-50, 50); self.w_pos_z.setValue(0)
        self.w_pos_z.setToolTip("Z-координата корневой хорды (м).")
        self.chk_kink = QCheckBox("Включить излом крыла")
        self.chk_kink.setChecked(False)
        self.chk_kink.setToolTip("Включить излом крыла (двухсекционная консоль с переменным углом стреловидности).")
        self.w_kink_pos = QDoubleSpinBox(); self.w_kink_pos.setRange(0.1, 0.9); self.w_kink_pos.setValue(0.4); self.w_kink_pos.setEnabled(False)
        self.w_kink_pos.setToolTip("Положение излома в долях полуразмаха.")
        self.w_chord_kink = QDoubleSpinBox(); self.w_chord_kink.setRange(0.1, 15); self.w_chord_kink.setValue(1.3); self.w_chord_kink.setEnabled(False)
        self.w_chord_kink.setToolTip("Хорда в сечении излома (м).")
        self.w_sweep_outer = QDoubleSpinBox(); self.w_sweep_outer.setRange(-45, 60); self.w_sweep_outer.setValue(8.0); self.w_sweep_outer.setEnabled(False)
        self.w_sweep_outer.setToolTip("Стреловидность внешней секции (после излома), град.")
        self.chk_kink.stateChanged.connect(self._toggle_kink_controls)
        lay5.addRow("Размах:", self.w_span)
        lay5.addRow("Корневая хорда:", self.w_chord_root)
        lay5.addRow("Концевая хорда:", self.w_chord_tip)
        lay5.addRow("Стреловидность (внутр):", self.w_sweep)
        lay5.addRow("Крутка:", self.w_twist)
        lay5.addRow("Профиль NACA:", self.w_naca)
        lay5.addRow("X:", self.w_pos_x)
        lay5.addRow("Y:", self.w_pos_y)
        lay5.addRow("Z:", self.w_pos_z)
        lay5.addRow(self.chk_kink)
        lay5.addRow("Излом (доля):", self.w_kink_pos)
        lay5.addRow("Хорда в изломе:", self.w_chord_kink)
        lay5.addRow("Стреловидность (внеш):", self.w_sweep_outer)
        wbox_group = QGroupBox("Область генерации (Wing Box)")
        wb_lay = QFormLayout(wbox_group)
        self.wbox_cx = QDoubleSpinBox(); self.wbox_cx.setRange(-100, 100); self.wbox_cx.setValue(2.5)
        self.wbox_cy = QDoubleSpinBox(); self.wbox_cy.setRange(-100, 100); self.wbox_cy.setValue(0.0)
        self.wbox_cz = QDoubleSpinBox(); self.wbox_cz.setRange(-100, 100); self.wbox_cz.setValue(0.0)
        self.wbox_lx = QDoubleSpinBox(); self.wbox_lx.setRange(0.1, 100); self.wbox_lx.setValue(2.0); self.wbox_lx.setSuffix(" м")
        self.wbox_ly = QDoubleSpinBox(); self.wbox_ly.setRange(0.1, 200); self.wbox_ly.setValue(10.0); self.wbox_ly.setSuffix(" м")
        self.wbox_lz = QDoubleSpinBox(); self.wbox_lz.setRange(0.1, 100); self.wbox_lz.setValue(1.0); self.wbox_lz.setSuffix(" м")
        self.chk_wing_auto_from_box = QCheckBox("Авторазмеры крыла из области")
        self.chk_wing_auto_from_box.setChecked(True)
        btn_box_from_fuselage = QPushButton("Взять область из фюзеляжа")
        btn_box_from_fuselage.clicked.connect(self.fill_wing_box_from_fuselage)
        btn_box_preview = self.box_preview = QPushButton("Показать область")
        btn_box_preview.clicked.connect(self.preview_wing_box)
        wb_lay.addRow("Центр X:", self.wbox_cx)
        wb_lay.addRow("Центр Y:", self.wbox_cy)
        wb_lay.addRow("Центр Z:", self.wbox_cz)
        wb_lay.addRow("Размер X:", self.wbox_lx)
        wb_lay.addRow("Размер Y:", self.wbox_ly)
        wb_lay.addRow("Размер Z:", self.wbox_lz)
        wb_lay.addRow(self.chk_wing_auto_from_box)
        wb_lay.addRow(btn_box_from_fuselage)
        wb_lay.addRow(btn_box_preview)
        lay5.addRow(wbox_group)
        self.btn_gen_wing = QPushButton("Сгенерировать крыло")
        self.btn_gen_wing.clicked.connect(self._generate_current_wing)
        self.btn_auto_wing = QPushButton("Автоподбор крыла по фюзеляжу")
        self.btn_auto_wing.setToolTip("Сначала создайте фюзеляж или назначьте эту роль импортированной детали.")
        self.btn_auto_wing.clicked.connect(self.auto_suggest_wing_params)
        self.btn_export_wing = QPushButton("Экспорт крыла")
        self.btn_export_wing.clicked.connect(self.export_wing)
        btn_full_aircraft = QPushButton("Сгенерировать ВЕСЬ САМОЛЁТ")
        btn_full_aircraft.clicked.connect(self.generate_full_aircraft)
        lay5.addRow(self.btn_gen_wing)
        lay5.addRow(self.btn_auto_wing)
        self.wing_feedback = hint("")
        lay5.addRow(self.wing_feedback)
        lay5.addRow(self.btn_export_wing)
        lay5.addRow(btn_full_aircraft)
        self.page_wing = scroll_wing_inner
        self.settings_stack.addWidget(self.page_wing)

        # Page 6: Flaps & Slats
        self.page_flaps_slats = QWidget()
        lay6 = QVBoxLayout(self.page_flaps_slats)
        lay6.setContentsMargins(10, 10, 10, 10)
        def device_help(layout, target):
            button = QPushButton("Как настроить?")
            button.clicked.connect(lambda: workspace.start_tour(self, target=target))
            layout.addRow(button)
            return button

        flap_group = QGroupBox("Закрылки")
        flap_lay = QFormLayout(flap_group)
        self.flap_enabled = QCheckBox("Включить закрылки")
        self.flap_enabled.setChecked(False)
        self.flap_deflection = QDoubleSpinBox(); self.flap_deflection.setRange(0, 45); self.flap_deflection.setValue(15); self.flap_deflection.setSuffix("°"); self.flap_deflection.setEnabled(False)
        self.flap_deflection.setToolTip("Угол отклонения закрылка вниз, градусы.")
        self.flap_span_ratio = QDoubleSpinBox(); self.flap_span_ratio.setRange(0.1, 0.8); self.flap_span_ratio.setValue(0.5); self.flap_span_ratio.setEnabled(False)
        self.flap_span_ratio.setToolTip("Конец панели в долях полуразмаха. Начало на 0,05.")
        self.flap_chord_ratio = QDoubleSpinBox(); self.flap_chord_ratio.setRange(0.1, 0.4); self.flap_chord_ratio.setValue(0.25); self.flap_chord_ratio.setEnabled(False)
        self.flap_chord_ratio.setToolTip("Расстояние от задней кромки до оси в долях корневой хорды.")
        self.flap_hinge_depth = QDoubleSpinBox(); self.flap_hinge_depth.setRange(0, 1); self.flap_hinge_depth.setSingleStep(0.05); self.flap_hinge_depth.setValue(0.5); self.flap_hinge_depth.setEnabled(False)
        self.flap_hinge_depth.setToolTip("Ось по толщине носка закрылка: 0 — низ, 1 — верх.")
        self.flap_slide = QDoubleSpinBox(); self.flap_slide.setRange(0.0, 0.3); self.flap_slide.setValue(0.06); self.flap_slide.setEnabled(False)
        self.flap_slide.setToolTip("Выдвижение закрылка типа Фаулер назад (доля хорды).")
        self.flap_help = device_help(flap_lay, self.flap_enabled)
        flap_lay.addRow(self.flap_enabled)
        flap_lay.addRow("Угол отклонения:", self.flap_deflection)
        flap_lay.addRow("Конец по полуразмаху:", self.flap_span_ratio)
        flap_lay.addRow("Ось от задней кромки:", self.flap_chord_ratio)
        self.flap_kind = QComboBox(); self.flap_kind.addItem("Простой отклоняемый", "plain"); self.flap_kind.addItem("Щелевой (сдвиг + поворот)", "slotted")
        self.flap_kind.setEnabled(False)
        self.flap_kind.currentIndexChanged.connect(lambda: self.flap_slide.setEnabled(
            self.flap_enabled.isChecked() and self.flap_kind.currentData() == "slotted"))
        self.flap_gap = QDoubleSpinBox(); self.flap_gap.setRange(0.001, 0.1); self.flap_gap.setDecimals(4); self.flap_gap.setSingleStep(0.001); self.flap_gap.setValue(0.010); self.flap_gap.setSuffix(" м")
        self.flap_radius = QDoubleSpinBox(); self.flap_radius.setRange(0, 0.02); self.flap_radius.setDecimals(4); self.flap_radius.setSingleStep(0.0005); self.flap_radius.setValue(0.0005); self.flap_radius.setSuffix(" м")
        self.w_te_min = QDoubleSpinBox(); self.w_te_min.setRange(0, 0.05); self.w_te_min.setDecimals(4); self.w_te_min.setSingleStep(0.001); self.w_te_min.setValue(0.002); self.w_te_min.setSuffix(" м")
        flap_lay.addRow("Тип закрылка:", self.flap_kind)
        flap_lay.addRow("Ось по толщине носка (0…1):", self.flap_hinge_depth)
        flap_lay.addRow("Щель (м):", self.flap_gap)
        flap_lay.addRow("Радиус кромки (м):", self.flap_radius)
        flap_lay.addRow("Мин. толщина задней кромки крыла (м):", self.w_te_min)
        flap_lay.addRow("Сдвиг назад (доля):", self.flap_slide)
        flap_lay.addRow(hint("Крыло разрезается по заданной хорде: закрылок занимает его заднюю часть. Проверяйте щель и итоговую сетку для каждого положения."))
        self.flap_preset = QComboBox()
        for name, kind, angle, slide in (("Убраны", "plain", 0, 0),
                                          ("Взлёт", "slotted", 10, .025),
                                          ("Посадка", "slotted", 25, .08)):
            self.flap_preset.addItem(name, (kind, angle, slide))
        self.btn_apply_flap_preset = QPushButton("Применить состояние к крылу")
        self.btn_apply_flap_preset.clicked.connect(self.apply_flap_preset)
        flap_lay.addRow("Режим механизации:", self.flap_preset)
        flap_lay.addRow(self.btn_apply_flap_preset)
        self.flap_enabled.stateChanged.connect(lambda checked: self._toggle_flap_controls(checked))
        lay6.addWidget(flap_group)
        slat_group = QGroupBox("Предкрылки")
        slat_lay = QFormLayout(slat_group)
        self.slat_enabled = QCheckBox("Включить предкрылки")
        self.slat_enabled.setChecked(False)
        self.slat_deflection = QDoubleSpinBox(); self.slat_deflection.setRange(0, 30); self.slat_deflection.setValue(10); self.slat_deflection.setSuffix("°"); self.slat_deflection.setEnabled(False)
        self.slat_deflection.setToolTip("Угол отклонения предкрылка, градусы.")
        self.slat_span_ratio = QDoubleSpinBox(); self.slat_span_ratio.setRange(0.1, 0.95); self.slat_span_ratio.setValue(0.8); self.slat_span_ratio.setEnabled(False)
        self.slat_span_ratio.setToolTip("Конец панели в долях полуразмаха. Начало на 0,10. Минимальный конец 0,20.")
        self.slat_chord_ratio = QDoubleSpinBox(); self.slat_chord_ratio.setRange(0.05, 0.25); self.slat_chord_ratio.setValue(0.12); self.slat_chord_ratio.setEnabled(False)
        self.slat_chord_ratio.setToolTip("Генератор не использует это поле.")
        self.slat_slide = QDoubleSpinBox(); self.slat_slide.setRange(0.0, 0.2); self.slat_slide.setValue(0.04); self.slat_slide.setEnabled(False)
        self.slat_slide.setToolTip("Выдвижение предкрылка вперёд (доля хорды).")
        self.slat_help = device_help(slat_lay, self.slat_enabled)
        slat_lay.addRow(self.slat_enabled)
        slat_lay.addRow("Угол отклонения:", self.slat_deflection)
        slat_lay.addRow("Конец по полуразмаху:", self.slat_span_ratio)
        slat_lay.addRow("Хорда (резерв):", self.slat_chord_ratio)
        slat_lay.addRow("Сдвиг вперёд (доля):", self.slat_slide)
        slat_lay.addRow(hint("Хорда панели фиксирована на 18% корневой хорды. После изменений сгенерируйте крыло заново."))
        self.slat_enabled.stateChanged.connect(lambda checked: self._toggle_slat_controls(checked))
        lay6.addWidget(slat_group)
        lay6.addStretch()
        self.settings_stack.addWidget(self.page_flaps_slats)

        # Page 7: Stabilizers
        self.page_stabilizers = QWidget()
        lay7 = QVBoxLayout(self.page_stabilizers)
        lay7.setContentsMargins(10, 10, 10, 10)
        hs_group = QGroupBox("Горизонтальное оперение (ГО)")
        hs_lay = QFormLayout(hs_group)
        self.hs_span = QDoubleSpinBox(); self.hs_span.setRange(0.5, 30); self.hs_span.setValue(3.0)
        self.hs_span.setToolTip("Полный размах горизонтального оперения (м).")
        self.hs_chord = QDoubleSpinBox(); self.hs_chord.setRange(0.1, 5); self.hs_chord.setValue(0.8)
        self.hs_chord.setToolTip("Хорда стабилизатора (м).")
        self.hs_sweep = QDoubleSpinBox(); self.hs_sweep.setRange(-30, 45); self.hs_sweep.setValue(15)
        self.hs_sweep.setToolTip("Стреловидность ГО по передней кромке, градусы.")
        self.hs_pos_x = QDoubleSpinBox(); self.hs_pos_x.setRange(-50, 50); self.hs_pos_x.setValue(6.5)
        self.hs_pos_x.setToolTip("X-координата корневой хорды ГО (м).")
        self.hs_pos_z = QDoubleSpinBox(); self.hs_pos_z.setRange(-10, 10); self.hs_pos_z.setValue(0.0)
        self.hs_pos_z.setToolTip("Z-координата ГО (м).")
        self.elev_deflection = QDoubleSpinBox(); self.elev_deflection.setRange(-30, 30); self.elev_deflection.setValue(0.0); self.elev_deflection.setSuffix("°")
        self.elev_deflection.setToolTip("Угол отклонения руля высоты, градусы.")
        self.hs_auto = QCheckBox("Автоподбор по фюзеляжу")
        btn_gen_hs = self.generate_hs_button = QPushButton("Сгенерировать ГО")
        btn_gen_hs.clicked.connect(self.generate_horizontal_stabilizer)
        btn_export_hs = QPushButton("Экспорт")
        btn_export_hs.clicked.connect(lambda: self.export_component("h_stab"))
        hs_lay.addRow("Размах:", self.hs_span)
        hs_lay.addRow("Хорда:", self.hs_chord)
        hs_lay.addRow("Стреловидность °:", self.hs_sweep)
        hs_lay.addRow("X:", self.hs_pos_x)
        hs_lay.addRow("Z:", self.hs_pos_z)
        hs_lay.addRow("Руль высоты °:", self.elev_deflection)
        hs_lay.addRow(self.hs_auto)
        hs_lay.addRow(btn_gen_hs)
        hs_lay.addRow(btn_export_hs)
        lay7.addWidget(hs_group)
        vk_group = QGroupBox("Вертикальное оперение (ВО) / Киль")
        vk_lay = QFormLayout(vk_group)
        self.vk_height = QDoubleSpinBox(); self.vk_height.setRange(0.3, 15); self.vk_height.setValue(1.5)
        self.vk_height.setToolTip("Высота вертикального оперения от фюзеляжа (м).")
        self.vk_chord = QDoubleSpinBox(); self.vk_chord.setRange(0.1, 5); self.vk_chord.setValue(0.7)
        self.vk_chord.setToolTip("Хорда ВО (м).")
        self.vk_sweep = QDoubleSpinBox(); self.vk_sweep.setRange(-30, 60); self.vk_sweep.setValue(20)
        self.vk_sweep.setToolTip("Стреловидность ВО, градусы.")
        self.vk_pos_x = QDoubleSpinBox(); self.vk_pos_x.setRange(-50, 50); self.vk_pos_x.setValue(6.0)
        self.vk_pos_x.setToolTip("X-координата корневой хорды ВО (м).")
        self.vk_pos_z = QDoubleSpinBox(); self.vk_pos_z.setRange(-10, 10); self.vk_pos_z.setValue(0.0)
        self.vk_pos_z.setToolTip("Z-координата ВО (м).")
        btn_gen_vk = self.generate_vk_button = QPushButton("Сгенерировать ВО")
        btn_gen_vk.clicked.connect(self.generate_vertical_stabilizer)
        btn_export_vk = QPushButton("Экспорт")
        btn_export_vk.clicked.connect(lambda: self.export_component("v_stab"))
        vk_lay.addRow("Высота:", self.vk_height)
        vk_lay.addRow("Хорда:", self.vk_chord)
        vk_lay.addRow("Стреловидность °:", self.vk_sweep)
        vk_lay.addRow("X:", self.vk_pos_x)
        vk_lay.addRow("Z:", self.vk_pos_z)
        vk_lay.addRow(btn_gen_vk)
        vk_lay.addRow(btn_export_vk)
        lay7.addWidget(vk_group)
        self.settings_stack.addWidget(self.page_stabilizers)

        # Page 8: Mesh
        self.page_mesh = QWidget()
        lay8 = QVBoxLayout(self.page_mesh)
        lay8.setContentsMargins(10, 10, 10, 10)
        q_group = QGroupBox("Качество сетки")
        q_lay = QFormLayout(q_group)
        self.combo_mesh_quality = QComboBox()
        self.combo_mesh_quality.addItems(MESH_QUALITY)
        self.combo_mesh_quality.setCurrentIndex(1)
        self.lbl_mesh_info = QLabel("~30-60 сек")
        self.combo_mesh_quality.currentTextChanged.connect(self.on_mesh_quality_changed)
        q_lay.addRow("Качество:", self.combo_mesh_quality)
        q_lay.addRow("Инфо:", self.lbl_mesh_info)
        q_lay.addRow(hint("Грубая — для проверки геометрии, средняя — для первого расчёта, точная — для сравнения с предыдущей сеткой. У поверхности разрешение зависит от исходного STL."))
        lay8.addWidget(q_group)
        self.mesh_controls(lay8)
        self.stop_mesh = QPushButton("Остановить генерацию")
        self.stop_mesh.setEnabled(False)
        self.stop_mesh.clicked.connect(lambda: self._mesh_worker and self._mesh_worker.cancel())
        lay8.addWidget(self.stop_mesh)

        # === T1-визуал: Плоскости симметрии (XY/XZ/YZ) ================
        sym_group = QGroupBox("Плоскости симметрии")
        sym_lay = QVBoxLayout(sym_group)
        sym_info = hint("Добавьте плоскость ДО построения сетки. Она отсекает половину области. Проверьте симметрию модели и потока.")
        sym_info.setStyleSheet("color: #4A4A4A; font-size: 10px;")
        sym_lay.addWidget(sym_info)

        # Кнопки добавления
        sym_btns = QHBoxLayout()
        for plane in ("xy", "xz", "yz"):
            btn = QPushButton(f"＋ {plane.upper()}")
            btn.setToolTip(f"Добавить плоскость {plane.upper()} (через начало координат)")
            btn.clicked.connect(lambda checked=False, p=plane: self._add_symmetry_plane(p))
            btn.setMinimumWidth(75)
            if plane == "xz":
                self.symmetry_xz = btn
            sym_btns.addWidget(btn)
        sym_btns.addStretch()
        sym_lay.addLayout(sym_btns)

        # Список плоскостей с кнопками удаления
        self.sym_list_layout = QVBoxLayout()
        self.sym_list_layout.setSpacing(2)
        sym_lay.addLayout(self.sym_list_layout)
        # Список плоскостей в виде списка словарей:
        # [{"axis": "xy", "enabled": True, "actor": ...}, ...]
        self._symmetry_planes = []
        lay8.addWidget(sym_group)
        # ================================================================

        self.btn_make_mesh = QPushButton("Построить расчётную сетку")
        self.btn_make_mesh.setObjectName("buildMesh")
        self.btn_make_mesh.clicked.connect(self.make_mesh_from_bodies)
        lay8.addWidget(self.btn_make_mesh)
        self.btn_adapt_mesh = QPushButton("Адаптировать сетку (SU2_ADAPT)")
        self.btn_adapt_mesh.setToolTip(
            "Локально сгустить сетку по решению (restart.dat) из последнего "
            "расчёта: точнее в областях высоких градиентов, чем при "
            "глобальном сгущении. Требует SU2_ADAPT из дистрибутива SU2.")
        self.btn_adapt_mesh.clicked.connect(self.adapt_current_mesh)
        lay8.addWidget(self.btn_adapt_mesh)
        adapt2 = QGroupBox("Адаптация по распределению Cp (gmsh)")
        a2 = QFormLayout(adapt2)
        self.adapt_h_min = QDoubleSpinBox()
        self.adapt_h_min.setRange(1e-5, 1.0)
        self.adapt_h_min.setDecimals(5)
        self.adapt_h_min.setValue(0.002)
        self.adapt_h_min.setSuffix(" м")
        self.adapt_h_max = QDoubleSpinBox()
        self.adapt_h_max.setRange(1e-4, 10.0)
        self.adapt_h_max.setDecimals(4)
        self.adapt_h_max.setValue(0.05)
        self.adapt_h_max.setSuffix(" м")
        self.adapt_power = QDoubleSpinBox()
        self.adapt_power.setRange(0.2, 4.0)
        self.adapt_power.setSingleStep(0.1)
        self.adapt_power.setValue(1.0)
        self.adapt_power.setToolTip(
            "Показатель сгущения: 1 — линейно по градиенту Cp, "
            "больше — резче контраст между носком и остальной поверхностью.")
        self.btn_adapt_cp = QPushButton("Перестроить сетку по Cp")
        self.btn_adapt_cp.setToolTip(
            "Взять surface_flow.csv последнего расчёта, построить поле "
            "целевых размеров (мельче там, где больше |dCp/ds|) и "
            "перестроить поверхностную сетку через gmsh.\n"
            "Не требует SU2_ADAPT, но требует gmsh.")
        self.btn_adapt_cp.clicked.connect(self.adapt_mesh_by_cp)
        a2.addRow("Мин. размер:", self.adapt_h_min)
        a2.addRow("Макс. размер:", self.adapt_h_max)
        a2.addRow("Показатель:", self.adapt_power)
        a2.addRow(self.btn_adapt_cp)
        lay8.addWidget(adapt2)
        # Группы держат естественную высоту: пустота уходит вниз, а не
        # раздувает «Качество сетки» и «Плоскости симметрии».
        lay8.addStretch(1)
        self.settings_stack.addWidget(self.page_mesh)

        # Page 9: Solver — теперь с кнопкой «Готово: Применить» для ядер
        self.page_solver = QWidget()
        lay9 = QVBoxLayout(self.page_solver)
        lay9.setContentsMargins(10, 10, 10, 10)
        su2_group = QGroupBox("Настройка пути к решателю SU2")
        su2_lay = QVBoxLayout(su2_group)
        self.txt_su2_path = QLineEdit(config.su2_exe)
        self.txt_su2_path.setToolTip("Полный путь к исполняемому файлу SU2_CFD.exe")
        su2_lay.addWidget(QLabel("Путь к SU2_CFD.exe:"))
        su2_lay.addWidget(self.txt_su2_path)
        self.parallel = QComboBox()
        self.parallel.addItems(["OpenMP · одна копия SU2", "MPI · только сборка MPI", "Один поток"])
        self.parallel.setCurrentIndex({"mpi": 1, "serial": 2}.get(config.data.get("parallel"), 0))
        self.parallel.setToolTip(
            "OpenMP · один процесс с несколькими потоками, сборка SU2 -omp.\n"
            "MPI · несколько процессов, нужны сборка -mpi и mpiexec.\n"
            "Смена режима действует при следующем запуске SU2."
        )
        self.parallel.currentIndexChanged.connect(self._set_parallel)
        su2_lay.addWidget(self.parallel)
        su2_btn_lay = QGridLayout()
        btn_browse_su2 = QPushButton("Обзор...")
        btn_browse_su2.clicked.connect(self.browse_su2_exe)
        btn_check_su2 = QPushButton("Проверить связь")
        btn_check_su2.clicked.connect(self.check_su2_connection)
        btn_save_su2 = QPushButton("Сохранить путь")
        btn_save_su2.clicked.connect(self.save_su2_path)
        btn_install_su2 = QPushButton("Авто-установка SU2")
        btn_install_su2.setStyleSheet("background-color: #2E5A78; color: #FBFBFC; font-weight: bold;")
        btn_install_su2.clicked.connect(self.install_su2_automatically)
        su2_btn_lay.addWidget(btn_browse_su2,0,0)
        su2_btn_lay.addWidget(btn_check_su2,0,1)
        su2_btn_lay.addWidget(btn_save_su2,1,0)
        su2_btn_lay.addWidget(btn_install_su2,1,1)
        su2_lay.addLayout(su2_btn_lay)
        self.lbl_su2_status = hint("Статус: не проверено")
        self.lbl_su2_status.setStyleSheet("color: #6B7280; font-style: italic;")
        su2_lay.addWidget(self.lbl_su2_status)
        lay9.addWidget(su2_group)
        solver_group = QGroupBox("Решатель")
        s_lay = QVBoxLayout(solver_group)
        self.combo_solver = QComboBox()
        # === T4: выбор турбомодели (SA / SST) =============================
        self.combo_solver.addItems([
            "Euler (невязкий)",
            "RANS SA (вязкий, Спаларт-Аллмарас)",
            "RANS SST (вязкий, Menter k-ω)",
            "INC Euler (несжимаемый, малые скорости)",
            "INC RANS SA (несжимаемый вязкий)",
            "INC RANS SST (несжимаемый вязкий)",
        ])
        s_lay.addWidget(self.combo_solver)
        lay9.addWidget(solver_group)

        # Производительность: слайдеры нагрузки (CPU и GPU), вычислитель.
        # Пользователь задаёт проценты — программа сама считает,
        # сколько ядер CPU и долю GPU выделить.
        perf_group = QGroupBox("Производительность и ресурсы")
        perf_lay = QFormLayout(perf_group)
        cpu_info = _detect_cpu_cores()
        self._cpu_cores_max = cpu_info["physical"]
        self._cpu_cores_logical = cpu_info["logical"]
        self._cpu_cores_mpi_max = cpu_info["mpi_max"]

        # Слайдер «Нагрузка CPU» (10..100%).
        # cores = max(1, round(physical * percent / 100))
        cores_info_text = (
            f"Физических ядер CPU: {self._cpu_cores_max} "
            f"(логических: {self._cpu_cores_logical}). "
            "Ползунок задаёт число потоков OpenMP или процессов MPI "
            "в зависимости от выбранной сборки SU2."
        )

        self.slider_cpu_load = QSlider(Qt.Horizontal)
        self.slider_cpu_load.setRange(10, 100)
        self.slider_cpu_load.setValue(50)  # 50% = половина физических
        self.slider_cpu_load.setTickPosition(QSlider.TicksBelow)
        self.slider_cpu_load.setTickInterval(10)
        self.slider_cpu_load.setToolTip(cores_info_text)
        self.lbl_cpu_load_value = QLabel("50%")
        self.lbl_cpu_load_value.setStyleSheet(
            "color: #2E5A78; font-weight: bold; min-width: 40px;"
        )
        # Точный ручной override (спинбокс, 0 = «по слайдеру»)
        self.spin_cpu_cores = QSpinBox()
        self.spin_cpu_cores.setRange(0, max(1, self._cpu_cores_mpi_max))
        self.spin_cpu_cores.setValue(0)
        self.spin_cpu_cores.setSpecialValueText("авто")
        self.spin_cpu_cores.setToolTip(
            "0 = «авто» (по слайдеру). "
            "1..{} — принудительное число ядер (перекрывает слайдер).".format(
                self._cpu_cores_mpi_max
            )
        )
        cpu_load_lay = QHBoxLayout()
        cpu_load_lay.addWidget(self.slider_cpu_load, 1)
        cpu_load_lay.addWidget(self.lbl_cpu_load_value)
        perf_lay.addRow("Нагрузка CPU:", cpu_load_lay)
        perf_lay.addRow("Ядер вручную:", self.spin_cpu_cores)

        # === Вычислитель и нагрузка GPU из интерфейса убраны ============
        #
        # Официальные сборки SU2 (win64-omp, win64-mpi, linux64-omp,
        # linux64-mpi, macos64, macos64-mpi) видеокарту не используют: в
        # release-конфигурации SU2 опция -Denable-cuda не включена ни для
        # одной платформы. А сама поддержка CUDA в SU2 ограничена одним
        # местом — config_template.cfg: «Use CUDA GPU Acceleration for
        # FGMRES Linear Solver Only», то есть только произведение матрицы
        # на вектор во внутреннем цикле линейного решателя.
        #
        # Показывать пользователю выбор, который не работает, бессмысленно.
        # При этом весь служебный слой оставлен на месте: solver/gpu_launcher.py,
        # GPU-ветки в solver/workers.py, проводка ENABLE_CUDA в
        # solver/config_builder.py и поля _compute_device_pending /
        # _gpu_percent_pending. _current_device() жёстко возвращает "cpu",
        # поэтому код просто не выходит на GPU-ветки. Если в SU2 появится
        # рабочая GPU-сборка, вернуть интерфейс можно, не переписывая логику.
        #
        # self.combo_device, self.slider_gpu_load, self.lbl_gpu_load_value
        # и self.lbl_gpu_load_row больше не создаются; все обращения к ним
        # ниже защищены getattr().

        # === Опции расчёта: RAMP-разгон ================================
        # Галочки «Плоскость симметрии» больше нет: она дублировала список
        # плоскостей на странице Mesh 1. Симметрия включена тогда и только
        # тогда, когда добавлена хотя бы одна плоскость.
        opts_lay = QVBoxLayout()
        self.chk_use_ramp_aoa = QCheckBox("RAMP-разгон AoA")
        self.chk_use_ramp_aoa.setChecked(False)
        self.chk_use_ramp_aoa.setToolTip(
            "Плавно наращивать угол атаки от 0° до нужного за 100 итераций.\n"
            "Улучшает сходимость на жёстких моделях (высокие AoA, закрылки)."
        )
        opts_lay.addWidget(self.chk_use_ramp_aoa)

        self.chk_cfl_aggressive = QCheckBox("Быстрый CFL (до 1000)")
        self.chk_cfl_aggressive.setChecked(False)
        self.chk_cfl_aggressive.setToolTip(
            "Поднять потолок адаптивного CFL с 5 до 1000.\n"
            "Это главный рычаг скорости: неявная схема EULER_IMPLICIT при\n"
            "CFL 5 идёт очень мелким шагом. Официальный туториал SU2 по\n"
            "невязкому обтеканию ONERA M6 использует ( 0.1, 2.0, 100.0, 1e10 ).\n\n"
            "Включать только когда расчёт устойчиво сходится: на сетке,\n"
            "которая не разрешает геометрию, высокий CFL не ускоряет\n"
            "расчёт, а роняет его быстрее. При расходимости детектор\n"
            "застоя прервёт точку и предложит вернуться к осторожному CFL."
        )
        opts_lay.addWidget(self.chk_cfl_aggressive)
        opts_lay.addWidget(hint(
            "Рампа CFL («разгон») — расчёт стартует с малого CFL и наращивает "
            "его по мере сходимости: в начале мелкий шаг гасит пусковые "
            "возмущения, в конце большой шаг даёт скорость. «Быстрый CFL» "
            "поднимает потолок такого разгона."))
        opts_lay.addStretch()
        perf_lay.addRow(opts_lay)
        # =================================================================


        # Кнопка применения + индикатор
        cores_apply_lay = QHBoxLayout()
        self.btn_apply_cores = QPushButton("Применить")
        self.btn_apply_cores.setToolTip(
            "OpenMP позволяет ограничить CPU текущей точки и вернуть их до "
            "стартового числа потоков. Новое число потоков или процессов MPI "
            "используется со следующего запуска SU2."
        )
        self.btn_apply_cores.clicked.connect(self.apply_load_level)
        self.lbl_cores_status = QLabel("—")
        self.lbl_cores_status.setStyleSheet("color: #2c4257; font-style: italic;")
        self.lbl_cores_status.setToolTip(
            "Число потоков SU2 для СЛЕДУЮЩЕГО запуска расчёта.\n"
            "Идущий расчёт изменить нельзя — потоками управляет SU2 при старте.\n"
            "Больше ядер не всегда быстрее: на сетке до ~30 тыс. узлов overhead\n"
            "обмена съедает выигрыш (рекомендация показывается при построении сетки).\n"
            "ГПУ недоступно: ядро SU2 8.x CPU-only, официальной GPU-сборки нет.")
        cores_apply_lay.addWidget(self.btn_apply_cores)
        cores_apply_lay.addWidget(self.lbl_cores_status)
        cores_apply_lay.addStretch()
        perf_lay.addRow(cores_apply_lay)
        lay9.addWidget(perf_group)

        # Подключаем сигналы и инициализируем индикатор
        self._connect_load_signals()
        # === MCP: меню управления внешними ИИ-агентами ==============
        try:
            _mcp_menu = self.menuBar().addMenu("ИИ (MCP)")
            _mcp_menu.addAction("Подключить ИИ-агента…", self.mcp_connect_agent)
            _mcp_menu.addAction("Чат через API…", self.open_api_chat)
            _mcp_menu.addAction("Остановить подключение", self.mcp_stop_server)
            _mcp_menu.addAction("Загрузить измерения CSV…",
                                lambda: self._mcp_load_measurements_csv({}))
        except Exception as _e:
            try:
                from app_logging import get_logger
                get_logger().warning("Меню MCP не создано: %s", _e)
            except Exception:
                pass
        self._refresh_load_status_label()

        mode_group = QGroupBox("Режим продувки")
        m_lay = QVBoxLayout(mode_group)
        self.rb_single = QRadioButton("Одиночный расчёт")
        self.rb_single.setChecked(True)
        self.rb_sweep = QRadioButton("Поляра (Sweep)")
        self.mode_buttons = QButtonGroup()
        self.mode_buttons.addButton(self.rb_single)
        self.mode_buttons.addButton(self.rb_sweep)
        m_lay.addWidget(self.rb_single)
        m_lay.addWidget(self.rb_sweep)
        lay9.addWidget(mode_group)
        sweep_group = QGroupBox("Параметры Sweep")
        swf = QFormLayout(sweep_group)
        self.input_aoa_start = QDoubleSpinBox(); self.input_aoa_start.setRange(-15, 25); self.input_aoa_start.setValue(-2)
        self.input_aoa_end = QDoubleSpinBox(); self.input_aoa_end.setRange(-15, 25); self.input_aoa_end.setValue(12)
        self.input_aoa_step = QDoubleSpinBox(); self.input_aoa_step.setRange(0.1, 5); self.input_aoa_step.setValue(2)
        swf.addRow("Старт AoA:", self.input_aoa_start)
        swf.addRow("Конец AoA:", self.input_aoa_end)
        swf.addRow("Шаг:", self.input_aoa_step)
        lay9.addWidget(sweep_group)
        self.rb_single.toggled.connect(self.update_mode_ui)
        self.rb_sweep.toggled.connect(self.update_mode_ui)
        self.btn_run = QPushButton("ЗАПУСТИТЬ РАСЧЁТ")
        self.btn_run.setObjectName("run")
        self.btn_run.clicked.connect(self.start_calculation)
        self.btn_run.setEnabled(False)
        lay9.addWidget(self.btn_run)
        pause_resume_lay = QHBoxLayout()
        self.btn_pause = QPushButton("ПАУЗА")
        self.btn_pause.clicked.connect(self.pause_calculation)
        self.btn_pause.setEnabled(False)
        self.btn_resume = QPushButton("ВОЗОБНОВИТЬ")
        self.btn_resume.clicked.connect(self.resume_calculation)
        self.btn_resume.setEnabled(False)
        pause_resume_lay.addWidget(self.btn_pause)
        pause_resume_lay.addWidget(self.btn_resume)
        lay9.addLayout(pause_resume_lay)
        self.btn_cancel = QPushButton("ОТМЕНА")
        self.btn_cancel.clicked.connect(self.cancel_calculation)
        self.btn_cancel.setEnabled(False)
        lay9.addWidget(self.btn_cancel)
        self.settings_stack.addWidget(self.page_solver)

        # Page 10: Multipoint Optimization
        self.page_opt = QWidget()
        lay10 = QVBoxLayout(self.page_opt)
        lay10.setContentsMargins(10, 10, 10, 10)
        self.btn_start_opt = QPushButton("ЗАПУСТИТЬ ОПТИМИЗАЦИЮ")
        self.btn_start_opt.clicked.connect(self.run_geometric_optimization)
        lay10.addWidget(self.btn_start_opt)
        mp_group = QGroupBox("Многоточечная оптимизация")
        mp_lay = QVBoxLayout(mp_group)
        self.points_table = QTableWidget(0, 11)
        self.points_table.setHorizontalHeaderLabels(
            ["Режим", "AoA °", "Вес", "CL цель", "K цель",
             "V км/ч", "Высота м", "Масса кг", "Закрылок °",
             "Сдвиг (хорда)", "Тип закрылка"])
        self.points_table.setToolTip(
            "Пустые V/высота/положение = условия проекта. Масса задаёт "
            "минимальный CL для L=mg; каждое положение получает свою сетку.")
        self.points_table.horizontalHeader().setSectionResizeMode(
            QHeaderView.ResizeToContents)

        # Таблица растёт ВНИЗ при добавлении точек, а не прячется в
        # прокрутку фиксированной высоты.
        self.points_table.setSizeAdjustPolicy(
            QTableWidget.AdjustToContentsAndHeaderHeight if hasattr(
                QTableWidget, "AdjustToContentsAndHeaderHeight")
            else QTableWidget.AdjustIgnored)
        self.points_table.setMinimumHeight(120)
        mp_lay.addWidget(self.points_table)
        mp_btns = QHBoxLayout()
        btn_add_pt = QPushButton("Добавить точку")
        btn_add_pt.clicked.connect(self.add_opt_point)
        btn_load_preset_opt = QPushButton("Пресет")
        btn_load_preset_opt.clicked.connect(lambda: self.load_opt_points_preset("cruise"))
        mp_btns.addWidget(btn_add_pt)
        mp_btns.addWidget(btn_load_preset_opt)
        mp_lay.addLayout(mp_btns)
        lay10.addWidget(mp_group)
        self.opt_target_cl = QDoubleSpinBox(); self.opt_target_cl.setRange(0.01, 2.5); self.opt_target_cl.setValue(0.45)
        self.opt_target_k = QDoubleSpinBox(); self.opt_target_k.setRange(1, 100); self.opt_target_k.setValue(15)
        lay10.addWidget(QLabel("Целевой Cl:"))
        lay10.addWidget(self.opt_target_cl)
        lay10.addWidget(QLabel("Целевое K:"))
        lay10.addWidget(self.opt_target_k)
        self.lbl_opt_status = QLabel("Ожидание...")
        self.lbl_opt_status.setStyleSheet("color: #666; font-style: italic;")
        lay10.addWidget(self.lbl_opt_status)

        # ---- Табличная оптимизация (DOE): перебор вариантов по таблице ----
        doe_group = QGroupBox("Табличная оптимизация (перебор вариантов)")
        doe_lay = QVBoxLayout(doe_group)
        self.doe_table = QTableWidget(0, len(self._doe_param_names()))
        self.doe_table.setHorizontalHeaderLabels(self._doe_param_labels())
        self.doe_table.setSelectionBehavior(QTableWidget.SelectRows)
        self.doe_table.setSelectionMode(QTableWidget.ExtendedSelection)
        doe_lay.addWidget(self.doe_table)
        doe_btns = QGridLayout()
        doe_btns.setSpacing(6)
        btn_doe_from_current = QPushButton("Из текущих параметров")
        btn_doe_from_current.setToolTip(
            "Добавить строку со значениями из генератора крыла.")
        btn_doe_from_current.clicked.connect(self.add_doe_row_from_current)
        btn_doe_add = QPushButton("Ввести вручную…")
        btn_doe_add.clicked.connect(self.add_doe_row_dialog)
        btn_doe_del = QPushButton("Удалить выбранное")
        btn_doe_del.clicked.connect(self.remove_doe_rows)
        btn_doe_clear = QPushButton("Очистить")
        btn_doe_clear.clicked.connect(self.clear_doe_table)
        btn_doe_grid = QPushButton("Сетка вариантов…")
        btn_doe_grid.setToolTip(
            "Сгенерировать таблицу по диапазонам параметров: полный "
            "факторный план, варьирование по одному параметру или "
            "латинский гиперкуб.")
        btn_doe_grid.clicked.connect(self.show_doe_grid_dialog)
        doe_btns.addWidget(btn_doe_from_current, 0, 0, 1, 2)
        doe_btns.addWidget(btn_doe_add, 1, 0)
        doe_btns.addWidget(btn_doe_grid, 1, 1)
        doe_btns.addWidget(btn_doe_del, 2, 0)
        doe_btns.addWidget(btn_doe_clear, 2, 1)
        doe_lay.addLayout(doe_btns)
        gen_lay = QHBoxLayout()
        gen_lay.addWidget(QLabel("Поколений:"))
        self.doe_generations = QSpinBox()
        self.doe_generations.setRange(1, 10)
        self.doe_generations.setValue(1)
        self.doe_generations.setToolTip(
            "Сколько поколений перебора выполнить. Со 2-го поколения "
            "диапазоны сужаются вдвое вокруг лучшего варианта "
            "предыдущего поколения.")
        gen_lay.addWidget(self.doe_generations)
        gen_lay.addWidget(QLabel("Сужение диапазона:"))
        self.doe_shrink = QDoubleSpinBox()
        self.doe_shrink.setRange(0.1, 1.0)
        self.doe_shrink.setSingleStep(0.1)
        self.doe_shrink.setValue(0.5)
        gen_lay.addWidget(self.doe_shrink)
        gen_lay.addStretch()
        doe_lay.addLayout(gen_lay)
        self.doe_results = QTableWidget(0, 4)
        self.doe_results.setHorizontalHeaderLabels(
            ["Вариант", "Cl", "K", "Статус"])
        from PyQt5.QtWidgets import QHeaderView as _QH
        self.doe_results.horizontalHeader().setSectionResizeMode(
            _QH.ResizeToContents)
        self.doe_results.horizontalHeader().setStretchLastSection(True)
        self.doe_results.setMaximumHeight(170)
        doe_lay.addWidget(self.doe_results)
        doe_run_lay = QHBoxLayout()
        self.btn_start_doe = QPushButton("ЗАПУСТИТЬ ПЕРЕБОР")
        self.btn_start_doe.setToolTip(
            "Прогнать все строки таблицы: каждая строка = один расчёт "
            "(геометрия перестраивается, сетка перегенерируется).")
        self.btn_start_doe.clicked.connect(self.run_doe_optimization)
        self.lbl_doe_status = QLabel("—")
        self.lbl_doe_status.setStyleSheet("color: #666; font-style: italic;")
        doe_run_lay.addWidget(self.btn_start_doe)
        doe_run_lay.addWidget(self.lbl_doe_status, 1)
        doe_lay.addLayout(doe_run_lay)
        lay10.addWidget(doe_group)
        self.settings_stack.addWidget(self.page_opt)

        # Page 12: Flow Visualization
        self.page_flow_viz = QWidget()
        lay_viz = QVBoxLayout(self.page_flow_viz)
        lay_viz.setContentsMargins(10, 10, 10, 10)
        vg = QGroupBox("Параметры визуализации")
        v_lay = QFormLayout(vg)
        self.combo_scalar = QComboBox()
        self.combo_scalar.setEnabled(False)
        self.combo_scalar.currentIndexChanged.connect(self.render_flow_scene)
        self.chk_show_volume = QCheckBox("Объёмная сетка")
        self.chk_show_volume.stateChanged.connect(self.render_flow_scene)
        self.chk_show_arrows = QCheckBox("Стрелки скорости")
        self.chk_show_arrows.stateChanged.connect(self.render_flow_scene)
        self.flow_point = QComboBox()
        self.flow_point.currentIndexChanged.connect(self._select_flow_point)
        v_lay.addRow("Точка расчёта", self.flow_point)
        v_lay.addRow("Карта поля:", self.combo_scalar)
        v_lay.addRow(self.chk_show_volume)
        self.field_mode = QComboBox()
        self.field_mode.addItems(["Поверхность", "Сечение", "Линии тока",
                                  "Обратное течение", "Вихри Q > 0", "Завихренность",
                                  "След по X", "Изобара", "Изоскорость"])
        self.field_axis = QComboBox()
        self.field_axis.addItems(["y", "x", "z"])
        self.field_position = QDoubleSpinBox()
        self.field_position.setDecimals(5)
        self.field_position.setRange(-1e6, 1e6)
        self.field_position.setSuffix(" м")
        self.probe = QCheckBox("Измерять в ближайшем узле по щелчку")
        self.probe_info = QLabel()
        self.probe_info.setWordWrap(True)
        self.probe_mesh = None
        v_lay.addRow("Вид:", self.field_mode)
        v_lay.addRow("Нормаль сечения:", self.field_axis)
        v_lay.addRow("Координата:", self.field_position)
        self.slice_slider = QSlider(Qt.Horizontal)
        self.slice_slider.setRange(1, 999)
        self.slice_slider.setValue(500)
        self.slice_slider.setToolTip("Перемещение по габариту объёмной сетки")
        self.slice_slider.setTracking(False)
        self.slice_slider.valueChanged.connect(self._slide_section)
        self.iso_level = QDoubleSpinBox()
        self.iso_level.setDecimals(5)
        self.iso_level.setRange(-1e10,1e10)
        self.iso_level.setValue(101325)
        self.wake_reference = QDoubleSpinBox()
        self.wake_reference.setRange(0,1e6)
        self.wake_reference.setDecimals(4)
        self.wake_reference.setSpecialValueText("Задайте U∞")
        v_lay.addRow("Сдвиг сечения", self.slice_slider)
        v_lay.addRow("Изоуровень", self.iso_level)
        v_lay.addRow("След · U∞ по X", self.wake_reference)
        self.field_mode.currentTextChanged.connect(self._field_controls)
        self._field_controls(self.field_mode.currentText())
        v_lay.addRow(self.chk_show_arrows)
        v_lay.addRow(self.probe)
        self.flow_quality = QLabel()
        self.flow_quality.setWordWrap(True)
        v_lay.addRow(self.flow_quality)
        self.flow_range = QLabel()
        self.flow_range.setWordWrap(True)
        v_lay.addRow(self.flow_range)
        v_lay.addRow(self.probe_info)
        for title, action in (("Cp(x/c) при заданном Y", self._plot_chord),
                              ("Открыть файл поверхности…", self._open_surface),
                              ("Сравнить с другой поверхностью…", self._compare_flow),
                              ("Серия углов и MP4…", self._flow_series),
                              ("Сохранить вид PNG…", self._save_scene)):
            button = QPushButton(title)
            button.clicked.connect(action)
            if action == self._plot_chord:
                self.chord_button = button
            elif action == self._compare_flow:
                self.compare_button = button
            elif action == self._flow_series:
                self.series_button = button
            v_lay.addRow(button)
        self.field_mode.currentIndexChanged.connect(self.render_flow_scene)
        self.field_axis.currentIndexChanged.connect(self.render_flow_scene)
        for control in (self.field_position, self.iso_level, self.wake_reference):
            control.setKeyboardTracking(False)
            control.valueChanged.connect(self.render_flow_scene)
        lay_viz.addWidget(vg)
        self.settings_stack.addWidget(self.page_flow_viz)

        # Page 13: Generation History
        self.page_history = QWidget()
        lay12 = QVBoxLayout(self.page_history)
        lay12.setContentsMargins(10, 10, 10, 10)
        self.history_table = QTableWidget(0, 8)
        self.history_table.setHorizontalHeaderLabels([
            "ID", "Размах (м)", "Root хорда", "Tip хорда",
            "Стрел-ть (°)", "Крутка (°)", "Качество K", "Действие",
        ])
        from PyQt5.QtWidgets import QHeaderView as _QH2
        self.history_table.horizontalHeader().setSectionResizeMode(
            _QH2.ResizeToContents)
        self.history_table.horizontalHeader().setStretchLastSection(True)
        lay12.addWidget(self.history_table)
        btn_clear_history = QPushButton("Очистить историю")
        btn_clear_history.clicked.connect(self.clear_generation_history)
        lay12.addWidget(btn_clear_history)
        self.settings_stack.addWidget(self.page_history)

        # Page 14-17: аэроупругость, прочность, спецфункции, пресеты (ТЗ)
        from ui.analysis_pages import (
            build_aeroelastic_page, build_balance_page, build_presets_page,
            build_info_page, build_specials_page, build_structural_page)
        self.page_aeroelastic, self.ae_w = build_aeroelastic_page(
            on_check=self.run_aeroelastic_check,
            on_plot=self.plot_vg_diagram)
        self.settings_stack.addWidget(self.page_aeroelastic)
        self.page_structural, self.st_w = build_structural_page(
            on_calc=self.run_structural_check,
            on_vn=self.plot_vn_diagram,
            on_vn_save=self.save_vn_diagram)
        self.settings_stack.addWidget(self.page_structural)
        self.st_w["btn_beam"].clicked.connect(self.open_wing_beam)
        from ui.context_help import HelpKeys
        self.help_keys = HelpKeys(self)
        self.page_balance, self.mb_w = build_balance_page(
            on_fill=self.balance_fill_from_bodies,
            on_add=self.balance_add_row,
            on_remove=self.balance_remove_row,
            on_calc=self.run_balance_check)
        self.settings_stack.addWidget(self.page_balance)
        self.page_specials, self.sp_w = build_specials_page(
            on_polar=self.build_polar_from_results,
            on_report=self.export_analysis_report,
            on_csv=self.export_polar_csv,
            on_mat=self.export_results_mat)
        self.settings_stack.addWidget(self.page_specials)
        self.mb_w["table"].itemChanged.connect(self._balance_changed)
        self.mb_w["table"].model().rowsRemoved.connect(self._balance_changed)
        self.mb_w["cm_de"].valueChanged.connect(self._balance_changed)
        for group in (self.st_w, self.ae_w):
            for field in group.values():
                if isinstance(field, QDoubleSpinBox):
                    field.valueChanged.connect(self._loads_changed)
                elif isinstance(field, QCheckBox):
                    field.toggled.connect(self._loads_changed)
                elif isinstance(field, QComboBox):
                    field.currentIndexChanged.connect(self._loads_changed)
        # Корневые узлы дерева показывают поясняющий текст, а не поля:
        # настройки живут в дочерних узлах, дублировать их кнопками здесь
        # незачем. Кнопки перехода стоят в самом низу страницы.
        def _goto(node):
            def _h():
                self.tree.setCurrentItem(node)
                self.tree.scrollToItem(node)
            return _h
        self.page_info_global = build_info_page("global_defs", [
            ("Условия полёта и правила", "Полётные условия и правила "
             "проектирования", _goto(self.item_rules)),
            ("Формат конфигурации", "Именованные пресеты config.cfg",
             _goto(self.item_presets)),
        ])
        self.settings_stack.addWidget(self.page_info_global)
        self.page_info_component = build_info_page("component", [
            ("Состав модели", "Список деталей и их роли",
             _goto(self.item_components)),
            ("Расчётная сетка", "Построение объёмной сетки",
             _goto(self.item_mesh)),
        ])
        self.settings_stack.addWidget(self.page_info_component)
        self.page_info_study = build_info_page("study", [
            ("Настройки решателя", "Тип уравнений, итерации, ядра",
             _goto(self.item_solver)),
            ("Перебор вариантов", "Многоточечная оптимизация",
             _goto(self.item_opt)),
            ("Аэроупругость", "Флаттер и дивергенция",
             _goto(self.item_aeroelastic)),
        ])
        self.settings_stack.addWidget(self.page_info_study)
        self.page_info_results = build_info_page("results", [
            ("Массы и балансировка", "Массы, центровка, устойчивость, δe",
             _goto(self.item_balance)),
            ("Поле обтекания", "Распределение давлений по поверхности",
             _goto(self.item_flow_viz)),
            ("Поляра и отчёты", "Поляра, наилучшее качество, выгрузка",
             _goto(self.item_specials)),
        ])
        self.settings_stack.addWidget(self.page_info_results)

        self.page_presets, self.pr_w = build_presets_page(
            on_export=self.export_config_preset,
            on_import=self.import_config_preset,
            on_apply=self.apply_imported_preset)
        self.settings_stack.addWidget(self.page_presets)

        # Вертикаль всех страниц: группы прижаты вверх, пустота уходит
        # вниз — поля и таблицы не растягиваются на всю высоту
        # («необосновано длинные поля»: пресеты, оперение, ресурсы...).
        for _i in range(self.settings_stack.count()):
            _pg = self.settings_stack.widget(_i)
            _ly = _pg.layout() if _pg is not None else None
            if (_ly is not None and hasattr(_ly, "count") and _ly.count()
                    and isinstance(_ly, QVBoxLayout)):
                _it = _ly.itemAt(_ly.count() - 1)
                if _it is None or _it.spacerItem() is None:
                    _ly.addStretch(1)
        self._imported_preset = None

        self.tree.itemSelectionChanged.connect(self.on_tree_selection_changed)

        # ==================== ПРАВАЯ ЧАСТЬ ============================
        self.right_panel_container = QWidget()
        right_outer_lay = QVBoxLayout(self.right_panel_container)
        right_outer_lay.setContentsMargins(0, 0, 0, 0)
        right_outer_lay.setSpacing(5)
        self.right_splitter = QSplitter(Qt.Vertical)
        right_outer_lay.addWidget(self.right_splitter)

        # 3D-сцена
        self.plotter_widget = QWidget()
        plotter_layout = QVBoxLayout(self.plotter_widget)
        plotter_layout.setContentsMargins(0, 0, 0, 0)
        self.plotter = QtInteractor(self.plotter_widget)
        self.plotter.add_axes()
        self._plot_interactor = getattr(self.plotter, "interactor", None) \
            or self.plotter
        self._plot_interactor.setAcceptDrops(False)
        self.orientation = QLabel()
        self.orientation.setAlignment(Qt.AlignCenter)
        self.orientation.setStyleSheet("color:#23586b;background:#e8f2f4;padding:4px")
        plotter_layout.addWidget(self.orientation)
        self._plot_interactor.installEventFilter(self)
        plotter_layout.addWidget(self._plot_interactor)
        self.right_splitter.addWidget(self.plotter_widget)

        # нижние вкладки: лог / таблица / графики
        self.bottom_tabs = QTabWidget()
        self.bottom_tabs.setMinimumHeight(180)
        self.right_splitter.addWidget(self.bottom_tabs)
        tab_log_inner = QWidget()
        log_lay_in = QVBoxLayout(tab_log_inner)
        log_lay_in.setContentsMargins(3, 3, 3, 3)
        self.log_text = QTextEdit()
        self.log_text.setReadOnly(True)
        log_buttons = QHBoxLayout()
        log_lay_in.addWidget(self.log_text)
        import app_logging
        open_logs = QPushButton("Открыть папку журналов")
        open_logs.clicked.connect(lambda: app_logging.open_log_folder())
        log_buttons.addWidget(open_logs)
        self.btn_clear_log = QPushButton("Очистить лог")
        self.btn_clear_log.setToolTip("Удаляет все сообщения из окна лога")
        self.btn_clear_log.clicked.connect(self.clear_log)
        log_buttons.addWidget(self.btn_clear_log)
        log_lay_in.addLayout(log_buttons)
        self.bottom_tabs.addTab(tab_log_inner, "Сообщения / Лог (Messages)")
        tab_results_inner = QWidget()
        res_lay_in = QVBoxLayout(tab_results_inner)
        res_lay_in.setContentsMargins(3, 3, 3, 3)
        self.table = QTableWidget(0, 6)
        self.table.verticalHeader().setVisible(False)
        self.table.setHorizontalHeaderLabels(["AoA", "Cl", "Cd", "Cm", "K", "Статус"])
        from PyQt5.QtWidgets import QUndoStack
        self.result_edits = QUndoStack(self)
        self.table.cellChanged.connect(self._edit_result)
        for action, keys in ((self.result_edits.createUndoAction(self), "Ctrl+Z"),
                             (self.result_edits.createRedoAction(self), "Ctrl+Y")):
            action.setShortcut(keys)
            action.setShortcutContext(Qt.WidgetWithChildrenShortcut)
            self.table.addAction(action)
        res_lay_in.addWidget(self.table)
        _res_btns = QHBoxLayout()
        self.btn_copy_csv = QPushButton("Копировать")
        self.btn_copy_csv.setToolTip(
            "Копирует результаты в буфер обмена в формате CSV:\n"
            "AoA,Cl,Cd,Cm,L/D\n"
            "Точки с ошибкой расчёта не копируются: у них нет "
            "достоверных Cl/Cd/Cm.")
        self.btn_copy_csv.clicked.connect(self.copy_polar_csv)
        self.btn_copy_csv.setEnabled(False)
        _res_btns.addWidget(self.btn_copy_csv)
        self.btn_save_csv = QPushButton("CSV…")
        self.btn_save_csv.clicked.connect(self.save_polar_csv)
        self.btn_save_csv.setEnabled(False)
        _res_btns.addWidget(self.btn_save_csv)
        self.mode_box = QComboBox()
        self._mode_keys = set()
        self.mode_box.setToolTip("Выбор режима для поляры, анализа и отчёта")
        self.mode_box.currentIndexChanged.connect(self._change_mode)
        self.mode_box.setMinimumWidth(75)
        self.mode_box.setSizePolicy(QSizePolicy.Ignored,QSizePolicy.Fixed)
        _res_btns.addWidget(self.mode_box, 1)
        for title, action in (("Анализ…", self._engineering), ("Вариант…", self._snapshot)):
            button = QPushButton(title)
            button.clicked.connect(action)
            _res_btns.addWidget(button)
        res_lay_in.addLayout(_res_btns)
        self.bottom_tabs.addTab(tab_results_inner, "Таблица результатов (Results)")
        from ui.live import LivePlot
        self.live_plot = LivePlot()
        self.plot_canvas = AeroPlotCanvas(self, width=5, height=3)
        self.bottom_tabs.addTab(self.plot_canvas, "2D Аэро Графики (Aero Plots)")
        self.bottom_tabs.addTab(self.live_plot, "Ход расчёта SU2")
        self.right_splitter.setSizes([600, 300])
        self.outer_splitter.addWidget(self.left_panel_splitter)
        self.outer_splitter.addWidget(self.right_panel_container)
        self.outer_splitter.setSizes([650, 1100])

        # ==================== СТАТУС-БАР ==============================
        sb = self.statusBar()
        self.progress = QProgressBar()
        self.progress.setMaximumHeight(15)
        self.progress.setMaximumWidth(200)
        self.progress.setVisible(False)
        sb.addPermanentWidget(self.progress)
        self.lbl_status_time = QLabel("")
        self.lbl_status_time.setStyleSheet("font-weight: bold; color: #2E5A78; margin-right: 15px;")
        sb.addPermanentWidget(self.lbl_status_time)
        # Живые показатели как в диспетчере задач: ЦПУ и память.
        # ГПУ убран: SU2 считает только на CPU, и счётчик загрузки
        # видеокарты рядом с показателями расчёта вводил в заблуждение.
        _mono = "font-family: Consolas, monospace; color: #2c4257; margin-right: 12px;"
        self.lbl_status_cpu = QLabel("ЦПУ н/д")
        self.lbl_status_cpu.setStyleSheet(_mono)
        sb.addPermanentWidget(self.lbl_status_cpu)
        self.lbl_status_memory = QLabel("Память н/д")
        self.lbl_status_memory.setStyleSheet(_mono)
        sb.addPermanentWidget(self.lbl_status_memory)

        # CAD-навигация
        self.plotter.enable_trackball_style()
        try:
            self._nav_filter = CADNavigationEventFilter(self._plot_interactor)
            self._plot_interactor.installEventFilter(self._nav_filter)
        except Exception:
            self._nav_filter = None

        self.project_saved = True
        self.backup_timer = QTimer(self)
        self.backup_timer.timeout.connect(self._autosave)
        self.backup_timer.start(120000)
        self.mem_timer = QTimer(self)
        self.mem_timer.timeout.connect(self.update_system_status)
        self.mem_timer.start(2000)
        # Часы тикают собственным таймером: раньше надпись времени
        # перерисовывалась только по событиям прогресса, поэтому шла рывками.
        self._clock_start = None
        self._clock_eta = None
        self.clock_timer = QTimer(self)
        self.clock_timer.timeout.connect(self._tick_clock)
        self.clock_timer.start(250)
        self._system_monitor = None
        QTimer.singleShot(400, self.update_system_status)
        self.tree.setCurrentItem(self.item_components)
        self.update_isa()
        self.update_mode_ui()
        self.log_text.append(tr("AeroOpt запущен."))
        if hasattr(self, 'points_table'):
            self.load_opt_points_preset("cruise")
        self.set_calculation_buttons_enabled(run=False, pause=False,
                                             resume=False, cancel=False)
        workspace.install(self)
        self._check_pending_session()
        QTimer.singleShot(300, self._check_first_launch)
        if self._license:
            self._reminder = None
            self.expiry_timer = QTimer(self)
            self.expiry_timer.timeout.connect(self._expiry_notice)
            self.expiry_timer.start(3600000)
            QTimer.singleShot(2000, self._expiry_notice)

    # =============================================================
    # ПАМЯТЬ (без psutil: ctypes на Windows, resource на Unix)
    # =============================================================
    # ------------------------------------------------------------------
    # Живые показатели ЦПУ / ГПУ / памяти
    # ------------------------------------------------------------------
    def update_system_status(self):
        """Обновляет ЦПУ, ГПУ и память в панели состояния.

        Память процесса берётся через GetProcessMemoryInfo с явными
        argtypes: прежний вызов без объявления типов на 64-битной Windows
        возвращал ноль, поэтому индикатор всегда был пустым.
        """
        try:
            from ui.system_monitor import SystemMonitor
            if self._system_monitor is None:
                self._system_monitor = SystemMonitor()
            cores_used = self._cpu_cores_override() or None
            snap = self._system_monitor.snapshot(cores_used=cores_used)
            labels = SystemMonitor.labels(snap)
            self.lbl_status_cpu.setText(labels["cpu"])
            pass  # индикатора ГПУ в статус-баре больше нет
            self.lbl_status_memory.setText(labels["mem"])
            if snap["rss"] is None and not getattr(
                    self, "_psutil_install_attempted", False):
                self._psutil_install_attempted = True
                self._try_install_psutil()
        except Exception:
            self.lbl_status_cpu.setText("ЦПУ н/д")
            pass  # индикатора ГПУ в статус-баре больше нет
            self.lbl_status_memory.setText("Память н/д")

    # ------------------------------------------------------------------
    # Часы: собственный таймер, не зависит от событий прогресса
    # ------------------------------------------------------------------
    def _clock_begin(self, eta=None):
        self._clock_start = time.time()
        self._clock_eta = eta
        self._tick_clock()

    def _clock_set_eta(self, eta):
        """Обновляет оценку остатка; часы перерисует собственный таймер."""
        self._clock_eta = eta
        if self._clock_start is None:
            self._clock_start = time.time()

    def _clock_end(self):
        self._clock_start = None
        self._clock_eta = None
        self.lbl_status_time.setText("")

    # ------------------------------------------------------------------
    # Полоса прогресса: шаг не мельче 2%
    # ------------------------------------------------------------------
    def _set_progress(self, percent):
        """Двигает полосу шагами не мельче 2%.

        Воркер присылает процент по каждой записи SU2 (при INNER_ITER=6000
        и частоте вывода 50 это ~120 событий, шаг меньше процента). Без
        порога полоса дрожит; с порогом идёт заметными шагами 2-5%.
        Крайние значения 0 и 100 применяются всегда.
        """
        try:
            value = max(0, min(100, int(round(float(percent)))))
        except (TypeError, ValueError):
            return
        if value in (0, 100) or value - self.progress.value() >= 2 \
                or value < self.progress.value():
            self.progress.setValue(value)

    def _tick_clock(self):
        if not self._clock_start:
            return
        mins, secs = divmod(int(time.time() - self._clock_start), 60)
        text = f"{mins:02d}:{secs:02d}"
        eta = self._clock_eta
        if eta and eta > 0:
            em, es = divmod(int(eta), 60)
            text += f"  ·  осталось {em}м {es:02d}с"
        self.lbl_status_time.setText(text)

    # Совместимость со старыми вызовами.
    def update_memory_status(self):
        self.update_system_status()

    def _try_install_psutil(self):
        """Докачка psutil при первом запуске (только в режиме разработки).

        В собранном .exe НИЧЕГО не ставим: sys.executable там — сам
        AeroOpt.exe, и вызов 'python -m pip' перезапустил бы копию
        приложения. psutil либо вшит в сборку, либо работает ctypes-fallback.
        """
        if getattr(sys, "frozen", False):
            return

        class _Installer(QThread):
            def run(_self):
                try:
                    import subprocess
                    subprocess.run(
                        [sys.executable, "-m", "pip", "install", "--quiet",
                         "psutil", "--disable-pip-version-check"],
                        capture_output=True, timeout=90,
                    )
                except Exception:
                    pass

        try:
            self._mem_install_worker = _Installer(self)
            self._mem_install_worker.start()
        except Exception:
            pass

    def set_calculation_buttons_enabled(self, run=False, pause=False,
                                        resume=False, cancel=False):
        """Синхронизация визуального состояния кнопок расчёта (ТЗ 2.3 / п.2)."""
        self.btn_run.setEnabled(run)
        self.ribbon_btn_run.setEnabled(run)
        self.ribbon_btn_run.setToolTip("" if run or pause or cancel else tr("Для запуска сначала постройте и проверьте сетку."))
        self.btn_pause.setEnabled(pause)
        self.ribbon_btn_pause.setEnabled(pause)
        self.btn_resume.setEnabled(resume)
        self.ribbon_btn_resume.setEnabled(resume)
        self.btn_cancel.setEnabled(cancel)
        self.ribbon_btn_cancel.setEnabled(cancel)
        busy = pause or resume or cancel
        self.ribbon_btn_pause.setVisible(pause)
        self.ribbon_btn_resume.setVisible(resume)
        self.ribbon_btn_cancel.setVisible(cancel)
        self.build_now.setVisible(not busy)
        self.update_mesh_buttons()

    def update_mesh_buttons(self):
        busy = self.btn_cancel.isEnabled() or self.btn_pause.isEnabled() or self.btn_resume.isEnabled()
        can_build = not busy and not self._meshing and any(b.get("visible", True) for b in self.bodies)
        self.btn_make_mesh.setEnabled(can_build)
        self.build_now.setEnabled(can_build)

    # =============================================================
    # ПОЛЁТНЫЕ УСЛОВИЯ (новое)
    # =============================================================
    def on_flight_preset_changed(self, preset_name: str):
        if not preset_name or preset_name not in FLIGHT_PRESETS:
            return
        if preset_name == self.combo_flight_preset.itemText(self.combo_flight_preset.count()-1):
            self.update_isa()
            return
        fc = FLIGHT_PRESETS[preset_name]
        # Подставляем значения в поля (без рекурсивного срабатывания)
        for w in (self.input_speed, self.input_alt, self.input_aoa):
            w.blockSignals(True)
        try:
            self.input_speed.setValue(fc.speed_m_s)
            self.input_alt.setValue(int(fc.altitude_m))
            self.input_aoa.setValue(fc.aoa_deg)
        finally:
            for w in (self.input_speed, self.input_alt, self.input_aoa):
                w.blockSignals(False)
        self.update_isa()
        self.log_text.append(
            f"Пресет полётных условий: {preset_name} "
            f"(примените кнопкой «Применить условия полёта»)"
        )

    def on_flight_field_changed(self, *_args):
        self.combo_flight_preset.blockSignals(True)
        self.combo_flight_preset.setCurrentIndex(self.combo_flight_preset.count()-1)
        self.combo_flight_preset.blockSignals(False)
        # При ручном изменении просто обновляем ISA-метку,
        # но НЕ применяем self.flight (для этого отдельная кнопка)
        self.update_isa()

    def apply_flight_conditions(self):
        if getattr(self, "ae_w", None):
            self._loads_changed()
        self.flight.speed_m_s = float(self.input_speed.value())
        self.flight.altitude_m = float(self.input_alt.value())
        self.flight.aoa_deg = float(self.input_aoa.value())
        # Имя — из пресета, если выбран; иначе «Ручной режим»
        preset = self.combo_flight_preset.currentText()
        if preset and preset in FLIGHT_PRESETS and \
                abs(FLIGHT_PRESETS[preset].speed_m_s - self.flight.speed_m_s) < 1e-6 and \
                abs(FLIGHT_PRESETS[preset].altitude_m - self.flight.altitude_m) < 1e-6 and \
                abs(FLIGHT_PRESETS[preset].aoa_deg - self.flight.aoa_deg) < 1e-6:
            self.flight.name = FLIGHT_PRESETS[preset].name
            self.flight.preset_name = preset
        else:
            self.flight.name = "Ручной режим"
            self.flight.preset_name = ""
        self.update_isa()
        self.update_flow_arrow()
        self.statusBar().showMessage(tr("Условия полёта применены"),3500)
        self.log_text.append(
            f"Готово: Применены условия полёта: V={self.flight.speed_m_s:.1f} м/с, "
            f"H={self.flight.altitude_m:.0f} м, AoA={self.flight.aoa_deg:.2f}° "
            f"({self.flight.name})"
        )

    def apply_cpu_cores(self, new_value: int):
        """Совместимостный wrapper: применяет заданное количество ядер.

        Сейчас UI использует выпадающий список уровня нагрузки; этот
        метод оставлен, чтобы старые вызовы (если где-то есть) работали."""
        new_value = max(1, int(new_value))
        max_cores = getattr(self, "_cpu_cores_max", None)
        if max_cores and new_value > max_cores:
            self.log_text.append(
                f"Внимание: Запрошено {new_value} ядер, "
                f"но физически доступно {max_cores}. "
                f"Применяю {max_cores}."
            )
            new_value = max_cores
        self._cpu_cores_pending = new_value
        suffix = (
            f"Применено: {new_value} ядер (доступно: {max_cores})"
            if max_cores else f"Применено: {new_value} ядер"
        )
        try:
            self.lbl_cores_status.setText(suffix)
        except Exception:
            pass
        self.log_text.append(f"Готово: Применено количество ядер CPU: {new_value}")

    # ------------------------------------------------------------------
    # Нагрузка CPU/GPU через слайдеры процентов
    # ------------------------------------------------------------------
    # Пользователь задаёт процент нагрузки CPU (10..100%) и GPU (0..100%).
    # Программа сама считает число MPI-процессов и долю GPU-ресурса.
    # Спинбокс «вручную» (0=авто, N>0=принудительно) перекрывает слайдер CPU.
    def _cpu_load_percent(self) -> int:
        """Текущее значение слайдера нагрузки CPU (10..100)."""
        try:
            return int(self.slider_cpu_load.value())
        except Exception:
            return 50

    def _gpu_load_percent(self) -> int:
        """Текущее значение слайдера нагрузки GPU (0..100)."""
        try:
            # Слайдера нагрузки GPU в интерфейсе нет — доля GPU всегда 0.
            return 0
        except Exception:
            return 0

    def _cpu_cores_override(self) -> int:
        """Спинбокс ручного override: 0 = «по слайдеру», >0 = принудительно."""
        try:
            return int(self.spin_cpu_cores.value())
        except Exception:
            return 0

    def _resolve_cores_for_level(self) -> int:
        """Считает число MPI-процессов CPU из слайдера/спинбокса.

        Приоритет:
          1. spin_cpu_cores > 0 (ручной override).
          2. Иначе: physical * percent / 100.
        Ограничивает по mpiexec_max. В CPU+GPU — оставляет минимум
        одно ядро на CPU-часть (FFT, preconditioner).
        """
        if config.data.get("parallel") == "serial":
            return 1
        physical = max(1, int(self._cpu_cores_max or 1))
        mpi_max = int(self._cpu_cores_mpi_max or physical)
        override = self._cpu_cores_override()
        if override > 0:
            cores = override
        else:
            percent = max(10, min(100, self._cpu_load_percent()))
            cores = max(1, int(round(physical * percent / 100.0)))
        cores = min(max(1, cores), mpi_max)
        # CPU+GPU: не даём занять все ядра — минимум 1 на CPU-часть,
        # максимум 75% ядер отдаём CPU, остальное можно GPU.
        if self._current_device() == "cpu_gpu" and cores > 1:
            cores = max(1, min(cores, max(1, int(physical * 0.75))))
        return max(1, cores)

    def _current_device(self) -> str:
        """Всегда "cpu": выбора вычислителя в интерфейсе нет.

        GPU-ветки в solver/workers.py оставлены, но недостижимы, пока
        _current_device() возвращает "cpu".
        """
        try:
            return "cpu"
            idx = 0
        except Exception:
            idx = 0
        return "cpu_gpu" if idx == 1 else "cpu"

    def _refresh_load_status_label(self):
        """Обновляет lbl_cores_status: 'Применено: 4 ядер CPU (50%)'.

        GPU в индикаторе не показывается: выбора вычислителя в
        интерфейсе нет, _current_device() всегда возвращает "cpu".
        """
        if not hasattr(self, "lbl_cores_status"):
            return
        try:
            cpu_pct = self._cpu_load_percent()
            self.lbl_cpu_load_value.setText(f"{cpu_pct}%")
        except Exception:
            cpu_pct = 50
        cores = self._resolve_cores_for_level()
        try:
            self.lbl_cores_status.setText(
                f"Выбрано CPU · {cores}"
            )
        except Exception:
            pass

    def _connect_load_signals(self):
        """Подключает автообновление индикатора при изменении слайдеров/combo/spinbox."""
        if getattr(self, "_load_signals_connected", False):
            return
        try:
            self.slider_cpu_load.valueChanged.connect(
                lambda *_: self._refresh_load_status_label()
            )
            # Слайдера нагрузки GPU и выбора вычислителя в интерфейсе
            # нет, сигналы от них не подключаются.
            self.spin_cpu_cores.valueChanged.connect(
                lambda *_: self._refresh_load_status_label()
            )
        except Exception:
            pass
        self._load_signals_connected = True

    def _detect_gpus(self) -> list:
        """Возвращает список найденных GPU (словари {name, mem_mb}).

        Использует nvidia-smi (NVIDIA), rocm-smi (AMD ROCm) или WMI.
        При отсутствии всех — возвращает [] (CPU-only fallback)."""
        result = []
        # NVIDIA — nvidia-smi
        try:
            import subprocess
            r = subprocess.run(
                ["nvidia-smi", "--query-gpu=name,memory.total",
                 "--format=csv,noheader,nounits"],
                capture_output=True, text=True, timeout=5,
                **hidden_subprocess_kwargs(),
            )
            if r.returncode == 0 and r.stdout.strip():
                for line in r.stdout.strip().splitlines():
                    parts = [p.strip() for p in line.split(",")]
                    if len(parts) >= 2:
                        try:
                            mem = int(float(parts[1]))
                        except ValueError:
                            mem = 0
                        result.append({"name": parts[0], "mem_mb": mem, "vendor": "NVIDIA"})
        except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
            pass
        except Exception:
            pass
        # AMD — rocm-smi
        if not result:
            try:
                import subprocess
                r = subprocess.run(
                    ["rocm-smi", "--showproductname", "--csv"],
                    capture_output=True, text=True, timeout=5,
                    **hidden_subprocess_kwargs(),
                )
                if r.returncode == 0 and r.stdout.strip():
                    for line in r.stdout.strip().splitlines()[1:]:
                        name = line.split(",")[0].strip()
                        if name:
                            result.append({"name": name, "mem_mb": 0, "vendor": "AMD"})
            except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
                pass
            except Exception:
                pass
        # Windows — WMI (fallback)
        if not result and sys.platform == "win32":
            try:
                import subprocess
                ps = (
                    "Get-WmiObject Win32_VideoController | "
                    "Select-Object -Property Name, AdapterRAM | "
                    "ConvertTo-Csv -NoTypeInformation"
                )
                r = subprocess.run(
                    ["powershell", "-NoProfile", "-Command", ps],
                    capture_output=True, text=True, timeout=10,
                    **hidden_subprocess_kwargs(),
                )
                if r.returncode == 0:
                    for line in r.stdout.strip().splitlines()[1:]:
                        if "," not in line:
                            continue
                        try:
                            name = line.split(",")[0].strip().strip('"')
                            ram = int(line.split(",")[1].strip().strip('"') or 0)
                            if name and "Microsoft Basic" not in name:
                                result.append({
                                    "name": name, "mem_mb": ram // (1024 * 1024),
                                    "vendor": "Unknown"
                                })
                        except (ValueError, IndexError):
                            continue
            except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
                pass
            except Exception:
                pass
        return result

    def apply_load_level(self):
        """Применяет выбранные нагрузки CPU/GPU. Без диалогов.

        Фиксирует:
          * self._cpu_cores_pending     — число MPI-процессов
          * self._compute_device_pending — "cpu" или "cpu_gpu"
          * self._gpu_percent_pending    — 0..100 (доля GPU)

        Если GPU не обнаружены в системе — автоматический откат на чистый
        CPU с подробным логом. Старые вызовы и проекты остаются рабочими
        (по умолчанию device = "cpu", gpu_percent = 0)."""
        device = self._current_device()
        cores = self._resolve_cores_for_level()
        self._cpu_cores_pending = cores
        # Выбора вычислителя в интерфейсе нет: всегда CPU. Служебные
        # поля GPU-режима обнулены и оставлены только потому, что их
        # читает solver/workers.py и файл проекта.
        gpu_info = ""
        device = "cpu"
        self._compute_device_pending = "cpu"
        self._gpu_percent_pending = 0
        self._gpu_percent_last_applied = 0
        runner = getattr(self, "session_runner", None)
        if runner is not None and runner.isRunning():
            self.log_text.append(runner.change_cpu_limit(cores))
        else:
            if getattr(self, "_last_logged_cores", None) != cores:
                self._last_logged_cores = cores
                self.log_text.append(f"Для запуска выбрано CPU · {cores}")
        # Обновляем индикатор
        self._refresh_load_status_label()

    # =============================================================
    # ПЕРВЫЙ ЗАПУСК / SU2 (ТЗ 2.2)
    # =============================================================
    # =============================================================
    # T6: МЕТОДЫ ЛИЦЕНЗИРОВАНИЯ
    # =============================================================
    def _show_activate_dialog(self):
        """Диалог активации лицензионного ключа через сервер AeroOpt.

        Ввод ключа -> POST /v1/activate на воркере (привязка HWID в D1).
        Никакого локального разбора licenses.json и ручного HMAC здесь нет —
        всё это делает LicenseChecker.activate().
        """
        import logging
        try:
            from PyQt5.QtWidgets import (QApplication, QInputDialog,
                                         QMessageBox)
            from PyQt5.QtCore import Qt
        except ImportError:  # запасной вариант, если проект на PySide2
            from PySide2.QtWidgets import (QApplication, QInputDialog,
                                           QMessageBox)
            from PySide2.QtCore import Qt

        logger = logging.getLogger("aeroopt")

        try:
            key, ok = QInputDialog.getText(
                self,
                "Активация лицензии AeroOpt",
                "Введите лицензионный ключ:\n\n"
                "(формат: AERO-XXXX-XXXX-XXXX-XXXXX)\n\n"
                "Нет ключа? Напишите на sales@aeroopt.app",
            )
            if not ok:
                logger.info("Активация отменена пользователем")
                return

            key = (key or "").strip().upper()
            if not key:
                QMessageBox.warning(
                    self, "Активация лицензии",
                    "Ключ не введён.")
                return

            logger.info("Попытка активации лицензии")

            # Сетевой запрос (до ~20 с) — показываем курсор ожидания
            QApplication.setOverrideCursor(Qt.WaitCursor)
            try:
                success, message = self._license.activate(key)
            except Exception as e:
                logger.exception("Исключение при активации")
                success, message = False, f"Ошибка запроса к серверу: {e}"
            finally:
                QApplication.restoreOverrideCursor()

            if success:
                logger.info("Активация успешна: %s", message)
                QMessageBox.information(
                    self, "Активация лицензии",
                    f"Готово: Лицензия успешно активирована.\n\n{message}")
                # Обновить индикатор лицензии в главном окне, если такой
                # метод есть (имена в разных версиях UI могут отличаться)
                for meth in ("_update_license_status",
                             "_refresh_license_status",
                             "_update_license_ui",
                             "_show_license_status"):
                    fn = getattr(self, meth, None)
                    if callable(fn):
                        try:
                            fn()
                        except Exception:
                            logger.exception(
                                "Не удалось обновить индикатор лицензии "
                                "(метод %s)", meth)
                        break
            else:
                logger.warning("Активация отклонена: %s", message)
                QMessageBox.warning(
                    self, "Активация лицензии",
                    f"Не удалось активировать ключ.\n\n{message}\n\n"
                    "При обращении в поддержку укажите текст ошибки. "
                    "Не отправляйте ключ лицензии и полный журнал.")
        except Exception:
            logger.exception("Необработанное исключение в _show_activate_dialog")
            try:
                QMessageBox.critical(
                    self, "Активация лицензии",
                    "Внутренняя ошибка диалога активации.\n"
                    "Подробности — в логе сессии: %APPDATA%\\AeroOpt\\logs")
            except Exception:
                pass

    def _expiry_notice(self):
        days = self._license.reminder_days()
        marker = (self._license.license_key, days)
        if days and marker != self._reminder:
            self._reminder = marker
            self.log_text.append(f"До окончания лицензии осталось {days} дн. Проверьте статус подписки.")
            self.statusBar().showMessage(f"Лицензия · до окончания периода {days} дн.", 60000)

    def _start_trial(self):
        if not self._license:
            QMessageBox.warning(self, "Trial", "Модуль лицензирования недоступен.")
            return
        if QMessageBox.question(self, "Trial", "Начать 14 дней на этом компьютере? Для привязки "
                "на сервер отправятся HWID, имя компьютера и версия ОС. Карта не нужна.") != QMessageBox.Yes:
            return
        ok, message = self._license.start_trial()
        (QMessageBox.information if ok else QMessageBox.warning)(self, "Trial", message)

    def _transfer_license(self):
        from PyQt5.QtCore import QUrl
        from PyQt5.QtGui import QDesktopServices
        if QMessageBox.question(self, "Перенос лицензии",
                "Сохраните ключ. В кабинете выберите старый компьютер и освободите место. "
                "На новом компьютере откройте «Лицензия → Активировать ключ». "
                "Пробный период привязан к устройству. Открыть кабинет?") == QMessageBox.Yes:
            QDesktopServices.openUrl(QUrl("https://aeroopt-site.pages.dev/account/"))

    def _show_license_status(self):
        """Показывает текущий статус лицензии."""
        if self._license is None:
            QMessageBox.information(
                self, "Лицензия",
                "Модуль лицензирования недоступен."
            )
            return
        ok, hb_msg = self._license.heartbeat()
        info = self._license.get_activation_info()
        text = (
            f"Статус: {info['status_text']}\n"
            f"Ключ: {info['license_key'] or '—'}\n"
            f"Продукт: {info['product'] or '—'}\n"
            f"HWID: {info['hwid']}\n"
            f"Привязок: {info['hwid_count']} / {info['hwid_max']}\n"
        )
        if info['expires_at']:
            text += f"Истекает: {time.strftime('%Y-%m-%d %H:%M', time.localtime(info['expires_at']))}\n"
        if info['last_heartbeat']:
            text += f"Последний heartbeat: {time.strftime('%Y-%m-%d %H:%M', time.localtime(info['last_heartbeat']))}\n"
        text += f"\nHeartbeat: {'Готово: ' + hb_msg if ok else '' + hb_msg}"
        QMessageBox.information(self, "Статус лицензии", text)

    def _deactivate_license(self):
        """Отвязывает HWID от license_key."""
        if self._license is None or not self._license.license_key:
            QMessageBox.information(
                self, "Лицензия", "Нет активной привязки для отвязки."
            )
            return
        reply = QMessageBox.question(
            self, "Отвязка лицензии",
            f"Отвязать эту машину (HWID {self._license.hwid[:12]}...)\n"
            f"от ключа {self._license.license_key}?\n\n"
            "После этого приложение перестанет работать "
            "до повторной активации.",
            QMessageBox.Yes | QMessageBox.No
        )
        if reply != QMessageBox.Yes:
            return
        QApplication.setOverrideCursor(Qt.WaitCursor)
        ok, msg = self._license.deactivate()
        QApplication.restoreOverrideCursor()
        if ok:
            QMessageBox.information(
                self, "Отвязка",
                "Готово: Лицензия отвязана. Закройте приложение."
            )
            self.log_text.append("Лицензия отвязана")
        else:
            QMessageBox.warning(
                self, "Ошибка",
                f"Сервер вернул ошибку: {msg}\n\n"
                "Локальная привязка всё равно сброшена."
            )

    # =============================================================
    # T1-ВИЗУАЛ: Плоскости симметрии (XY / XZ / YZ)
    # =============================================================
    # Нормали и буквы осей для плоскостей симметрии. Вынесены в чистую
    # функцию, чтобы состояние видимости можно было проверить тестом
    # без отрисовки.
    _SYM_VIEW_NORMAL = {"xz": (0.0, 1.0, 0.0),
                        "xy": (0.0, 0.0, 1.0),
                        "yz": (1.0, 0.0, 0.0)}
    _SYM_VIEW_AXIS = {"xz": "y", "xy": "z", "yz": "x"}

    @staticmethod
    def symmetry_view_planes(planes):
        """Список плоскостей -> плоскости отсечения VTK ``(normal, origin)``.

        Состояние ``view`` у плоскости: 0 — видны обе стороны,
        1 — скрыта отрицательная половина, 2 — скрыта положительная.
        VTK отрезает ту часть, где значение плоскости отрицательно,
        поэтому для состояния 1 нормаль берётся как есть, а для
        состояния 2 — с обратным знаком.
        """
        idx = {"x": 0, "y": 1, "z": 2}
        out = []
        for p in planes or ():
            try:
                state = int(p.get("view", 0) or 0)
            except (TypeError, ValueError):
                state = 0
            if state not in (1, 2):
                continue
            axis = str(p.get("axis", "")).lower()
            normal = MainWindow._SYM_VIEW_NORMAL.get(axis)
            letter = MainWindow._SYM_VIEW_AXIS.get(axis)
            if normal is None or letter is None:
                continue
            sign = 1.0 if state == 1 else -1.0
            origin = [0.0, 0.0, 0.0]
            try:
                origin[idx[letter]] = float(p.get("offset", 0.0) or 0.0)
            except (TypeError, ValueError):
                pass
            # «+ 0.0» убирает -0.0, чтобы подпись и лог не путали.
            out.append((tuple(c * sign + 0.0 for c in normal),
                        tuple(origin)))
        return out

    @staticmethod
    def symmetry_view_label(axis, state):
        """Подпись кнопки видимости: «Всё», «y+» или «y-»."""
        if state == 1 or state == 2:
            letter = MainWindow._SYM_VIEW_AXIS.get(str(axis).lower(), "")
            return "%s%s" % (letter, "+" if state == 1 else "-")
        return "Всё"

    def _cycle_symmetry_view(self, axis: str):
        """Кнопка видимости: обе стороны -> без отрицательной половины ->
        без положительной половины -> снова обе."""
        for p in self._symmetry_planes:
            if p["axis"] == axis:
                try:
                    cur = int(p.get("view", 0) or 0)
                except (TypeError, ValueError):
                    cur = 0
                p["view"] = (cur + 1) % 3
                break
        self._apply_symmetry_view()
        self._rebuild_symmetry_list()

    def _apply_symmetry_view(self):
        """Накладывает плоскости отсечения на актёры тел.

        Сами меши не пересчитываются: отсечение живёт в свойстве актёра,
        поэтому состояние обратимо и не портит геометрию.
        """
        specs = self.symmetry_view_planes(self._symmetry_planes)
        try:
            import vtk
        except Exception:
            return
        self._sym_clip_planes = []
        for normal, origin in specs:
            try:
                pl = vtk.vtkPlane()
                pl.SetOrigin(*origin)
                pl.SetNormal(*normal)
                self._sym_clip_planes.append(pl)
            except Exception:
                pass
        for b in getattr(self, "bodies", []) or []:
            actor = b.get("actor") if isinstance(b, dict) else None
            if actor is None:
                continue
            # Плоскости отсечения в VTK 9 живут на маппере: у
            # vtkOpenGLProperty метода AddClippingPlane нет, поэтому
            # через свойство актёра это молча не сработало бы.
            try:
                mapper = actor.GetMapper()
            except Exception:
                mapper = None
            if mapper is None or not hasattr(mapper, "AddClippingPlane"):
                continue
            try:
                mapper.RemoveAllClippingPlanes()
                for pl in self._sym_clip_planes:
                    mapper.AddClippingPlane(pl)
            except Exception:
                pass
        try:
            self.plotter.render()
        except Exception:
            pass

    def _add_symmetry_plane(self, axis: str):
        """Добавляет плоскость симметрии с опциональным смещением."""
        axis = axis.lower()
        if axis not in ("xy", "xz", "yz"):
            return
        if any(p["axis"] == axis for p in self._symmetry_planes):
            self.log_text.append(f"Внимание: Плоскость {axis.upper()} уже добавлена.")
            return

        # Диалог смещения
        offset, ok = QInputDialog.getDouble(
            self, f"Смещение {axis.upper()}",
            f"Смещение плоскости {axis.upper()} от начала координат (м):\n"
            f"(0 = через центр, положительное = вправо/вверх/вперёд)",
            0.0, -100.0, 100.0, 2
        )
        if not ok:
            return

        plane = {"axis": axis, "enabled": True, "actor": None,
                 "offset": offset, "view": 0}
        self._symmetry_planes.append(plane)
        self._rebuild_symmetry_list()
        self._update_symmetry_3d()
        suffix = f" (смещение {offset:+.2f}м)" if abs(offset) > 0.001 else ""
        self.log_text.append(f"Готово: Добавлена плоскость {axis.upper()}{suffix}")

        # Резка выполняется при генерации сетки, поэтому уже построенная
        # сетка плоскости не знает: считалась бы полная модель.
        if self.mesh_ready or self._meshing:
            self.invalidate_mesh("добавлена плоскость симметрии")

    def _remove_symmetry_plane(self, axis: str):
        """Удаляет плоскость симметрии."""
        for i, p in enumerate(self._symmetry_planes):
            if p["axis"] == axis:
                if p.get("actor"):
                    try:
                        self.plotter.remove_actor(p["actor"])
                    except Exception:
                        pass
                self._symmetry_planes.pop(i)
                break
        self._rebuild_symmetry_list()
        self._update_symmetry_3d()
        self._apply_symmetry_view()
        self.log_text.append(f"Удалена плоскость {axis.upper()}")
        if self.mesh_ready or self._meshing:
            self.invalidate_mesh("удалена плоскость симметрии")

    def _rebuild_symmetry_list(self):
        while self.sym_list_layout.count():
            item = self.sym_list_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()
        from PyQt5.QtWidgets import QHBoxLayout as _QH, QLabel as _L, QPushButton as _PB
        for p in self._symmetry_planes:
            row = _QH()
            axis = p["axis"].upper()
            offset = p.get("offset", 0.0)
            if abs(offset) > 0.001:
                lbl_text = f"  • {axis}  (смещение {offset:+.2f}м)"
            else:
                lbl_text = f"  • {axis}  (через начало координат)"
            lbl = _L(lbl_text)
            lbl.setWordWrap(True)
            lbl.setObjectName("symmetryLabel")
            coord = MainWindow._SYM_VIEW_AXIS[p["axis"]].upper()
            lbl.setToolTip(f"Расчётная область: {coord} ≥ {offset:g} м. Кнопка справа меняет только вид модели.")
            row.addWidget(lbl, 1)
            state = int(p.get("view", 0) or 0)
            letter = MainWindow._SYM_VIEW_AXIS.get(p["axis"], "")
            btn_view = _PB(self.symmetry_view_label(p["axis"], state))
            btn_view.setFixedWidth(46)
            if state == 1:
                tip = ("Скрыта отрицательная половина по %s.\n"
                       "Ещё раз — скрыть положительную." % letter)
            elif state == 2:
                tip = ("Скрыта положительная половина по %s.\n"
                       "Ещё раз — показать обе стороны." % letter)
            else:
                tip = ("Показаны обе стороны.\n"
                       "Нажмите, чтобы скрыть отрицательную половину по %s."
                       % letter)
            btn_view.setToolTip(tip)
            btn_view.clicked.connect(lambda checked=False, a=p["axis"]:
                                     self._cycle_symmetry_view(a))
            row.addWidget(btn_view)
            btn_del = _PB("×")
            btn_del.setFixedWidth(28)
            btn_del.setToolTip("Удалить")
            btn_del.clicked.connect(lambda checked=False, a=p["axis"]:
                                    self._remove_symmetry_plane(a))
            row.addWidget(btn_del)
            w = QWidget()
            w.setLayout(row)
            self.sym_list_layout.addWidget(w)

    def _update_symmetry_3d(self):
        for p in self._symmetry_planes:
            if p.get("actor"):
                try:
                    self.plotter.remove_actor(p["actor"])
                    p["actor"] = None
                except Exception:
                    pass
        bounds = [b["mesh"].bounds for b in self.bodies if b.get("mesh") is not None]
        if bounds:
            x_min = min(b[0] for b in bounds); x_max = max(b[1] for b in bounds)
            y_min = min(b[2] for b in bounds); y_max = max(b[3] for b in bounds)
            z_min = min(b[4] for b in bounds); z_max = max(b[5] for b in bounds)
            size = 1.2 * max(x_max - x_min, y_max - y_min, z_max - z_min, 1.0)
        else:
            size = 5.0
        for p in self._symmetry_planes:
            try:
                offset = p.get("offset", 0.0)
                if p["axis"] == "xy":
                    plane = pv.Plane(center=(0, 0, offset), direction=(0, 0, 1),
                                     i_size=size, j_size=size)
                elif p["axis"] == "xz":
                    plane = pv.Plane(center=(0, offset, 0), direction=(0, 1, 0),
                                     i_size=size, j_size=size)
                else:
                    plane = pv.Plane(center=(offset, 0, 0), direction=(1, 0, 0),
                                     i_size=size, j_size=size)
                p["actor"] = self.plotter.add_mesh(
                    plane, color="#C75D2C", opacity=0.25,
                    show_edges=True, edge_color="#1A1A1A",
                    name=f"symmetry_{p['axis']}")
            except Exception as e:
                self.log_text.append(f"Внимание: Не удалось отрисовать плоскость {p['axis']}: {e}")
        try:
            self.plotter.render()
        except Exception:
            pass

    def get_symmetry_plane_axes(self) -> list:
        """Плоскости симметрии без смещения: только оси ``xy/xz/yz``.

        :meth:`get_symmetry_planes` может вернуть ``"xz:0.5"`` (плоскость
        со смещением) — такой формат понимают генератор сетки и GUI, но
        ``MARKER_SYM`` в ``config.cfg`` пишется по имени маркера, поэтому
        оптимизации нужны чистые имена осей.
        """
        out = []
        for spec in self.get_symmetry_planes():
            axis = str(spec).split(":", 1)[0].strip().lower()
            if axis in ("xy", "xz", "yz") and axis not in out:
                out.append(axis)
        return out

    def get_symmetry_planes(self) -> list:
        """Возвращает список плоскостей с учётом смещения."""
        result = []
        for p in self._symmetry_planes:
            if p.get("enabled", True):
                offset = p.get("offset", 0.0)
                if abs(offset) > 0.001:
                    result.append(f"{p['axis']}:{offset}")
                else:
                    result.append(p["axis"])
        return result

    # =============================================================
    # ПЕРВЫЙ ЗАПУСК / SU2 (ТЗ 2.2)
    # =============================================================
    def _check_first_launch(self):
        path = config.su2_exe
        if not path or not os.path.exists(path):
            dlg = SU2FirstLaunchDialog(self)
            if dlg.exec_() == QDialog.Accepted:
                if dlg.choice == "auto":
                    self.tree.setCurrentItem(self.item_solver)
                    self.install_su2_automatically()
                elif dlg.choice == "manual":
                    self.txt_su2_path.setText(dlg.manual_path)
                    self.save_su2_path()
                    self.check_su2_connection()
            else:
                self.log_text.append(
                    "Внимание: Первоначальная настройка пропущена. SU2 можно настроить позже "
                    "в разделе Solver Settings.")

    def browse_su2_exe(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "Выберите SU2_CFD.exe", "",
            "Исполняемые файлы (*SU2_CFD.exe *SU2_CFD);;Все файлы (*)")
        if path:
            self.txt_su2_path.setText(path)

    def _pricing(self):
        from ui.pricing import PricingDialog
        PricingDialog(self).exec_()

    def _set_parallel(self, index):
        config.data["parallel"] = ("omp", "mpi", "serial")[index]
        self._refresh_load_status_label()
        config.save()

    def save_su2_path(self):
        config.su2_exe = self.txt_su2_path.text().strip()
        config.save()
        self.lbl_su2_status.setText("Статус: путь сохранён")
        self.lbl_su2_status.setStyleSheet("color: #2c4257; font-style: italic;")
        self.log_text.append(f"Путь к SU2 сохранён: {config.su2_exe}")

    def check_su2_connection(self):
        import subprocess
        path = self.txt_su2_path.text().strip()
        if not path or not os.path.exists(path):
            self.lbl_su2_status.setText("Статус: файл не найден Ошибка: ")
            self.lbl_su2_status.setStyleSheet("color: #9B2C2C; font-weight: bold;")
            return
        QApplication.setOverrideCursor(Qt.WaitCursor)
        self.lbl_su2_status.setText("Статус: проверка...")
        QApplication.processEvents()
        try:
            check = subprocess.run([path, "--help"], capture_output=True, timeout=25,
                                   **hidden_subprocess_kwargs())
            ok = check.returncode == 0 and b"SU2" in check.stdout + check.stderr
        except Exception:
            ok = False
        QApplication.restoreOverrideCursor()
        if ok:
            self.lbl_su2_status.setText("Статус: SU2 доступен Готово: ")
            self.lbl_su2_status.setStyleSheet("color: #2E6B45; font-weight: bold;")
        else:
            self.lbl_su2_status.setText("Статус: SU2 не запускается Ошибка: ")
            self.lbl_su2_status.setStyleSheet("color: #9B2C2C; font-weight: bold;")

    def install_su2_automatically(self):
        install_dir = os.path.join(os.path.expanduser("~"), ".aeroopt", "SU2", "8.6.0-omp")
        os.makedirs(install_dir, exist_ok=True)
        QApplication.setOverrideCursor(Qt.WaitCursor)
        self.progress.setVisible(True)
        self.progress.setValue(0)
        self._install_worker = SU2InstallWorker(install_dir)
        self._install_worker.progress_signal.connect(self.on_su2_install_progress)
        self._install_worker.finished_signal.connect(
            lambda ok, msg: self.on_su2_install_finished(ok, msg, install_dir))
        self._install_worker.start()

    def on_su2_install_progress(self, percent, msg):
        self._set_progress(percent)
        self.lbl_su2_status.setText(msg)

    def on_su2_install_finished(self, ok, path_or_msg, install_dir):
        QApplication.restoreOverrideCursor()
        self.progress.setVisible(False)
        if self._install_worker:
            self._install_worker.deleteLater()
            self._install_worker = None
        if ok:
            self.parallel.setCurrentIndex(0)
            self.txt_su2_path.setText(path_or_msg)
            config.su2_exe = path_or_msg
            config.save()
            self.lbl_su2_status.setText("Статус: SU2 установлен Готово: ")
            self.lbl_su2_status.setStyleSheet("color: #2E6B45; font-weight: bold;")
            self.log_text.append(f"Готово: SU2 установлен: {path_or_msg}")
            self.check_su2_connection()
        else:
            self.lbl_su2_status.setText("Статус: ошибка установки Ошибка: ")
            self.lbl_su2_status.setStyleSheet("color: #9B2C2C; font-weight: bold;")
            QMessageBox.critical(self, "Установка SU2", path_or_msg)

    # =============================================================
    # MODEL BUILDER — без Active Parts (они дублировали таблицу)
    # =============================================================
    def update_model_builder_bodies(self):
        # Узел self.item_active_bodies удалён, метод оставлен как no-op,
        # чтобы не падать в местах, где он вызывается из update_bodies_table.
        return

    # =============================================================
    # ДЕРЕВО → СТРАНИЦЫ
    # =============================================================
    def on_tree_selection_changed(self):
        selected_items = self.tree.selectedItems()
        if not selected_items:
            return
        item = selected_items[0]
        if item.parent() is self.item_components:
            studio.select_part(self, self.item_components.indexOfChild(item))
            return
        if self.settings_container.isHidden() and hasattr(self, "inspector_sizes"):
            studio.inspector(self, True)
        if item != self.item_components:
            self.hide_gizmo()

        # узел 'Active Parts' больше не существует, но оставленная
        # проверка на parent == self.item_active_bodies теперь не сработает.
        mapping = [
            (self.item_global_defs, self.page_info_global,
             "Settings - Global Definitions"),
            (self.item_component, self.page_info_component,
             "Settings - Component 1"),
            (self.item_study, self.page_info_study,
             "Settings - Study 1"),
            (self.item_results, self.page_info_results,
             "Settings - Results"),
            (self.item_rules, self.page_global_defs,
             "Settings - Design Rules"),
            (self.item_components, self.page_components,
             "Settings - Component List"),
            (self.item_fuselage, self.page_fuselage,
             "Settings - Fuselage Generator"),
            (self.item_wing, self.page_wing, "Settings - Wing Generator"),
            (self.item_flaps_slats, self.page_flaps_slats,
             "Settings - Flaps & Slats"),
            (self.item_stabilizers, self.page_stabilizers,
             "Settings - Stabilizers & Tail"),
            (self.item_mesh, self.page_mesh, "Settings - Mesh 1"),
            (self.item_solver, self.page_solver, "Settings - Solver Settings"),
            (self.item_opt, self.page_opt, "Settings - Multipoint Optimization"),
            (self.item_flow_viz, self.page_flow_viz,
             "Settings - Flow Visualization"),
            (self.item_history, self.page_history,
             "Settings - Generation History"),
            (self.item_aeroelastic, self.page_aeroelastic,
             "Settings - Aeroelasticity"),
            (self.item_structural, self.page_structural,
             "Settings - Strength"),
            (self.item_balance, self.page_balance,
             "Settings - Mass & Balance"),
            (self.item_specials, self.page_specials,
             "Settings - Special Functions"),
            (self.item_presets, self.page_presets,
             "Settings - Config Presets"),
        ]
        for node, page, title in mapping:
            if item == node:
                self.settings_stack.setCurrentWidget(page)
                self.lbl_settings_header.setText(item.text(0))
                self.lbl_settings_header.setToolTip("")
                if item is self.item_flow_viz and not getattr(self, "tour", None):
                    self._refresh_flow_points()
                return

    # =============================================================
    # УТИЛИТЫ
    # =============================================================
    @staticmethod
    def _create_triangular_cap_faces(start_idx, n_points, center_idx=None):
        """Веерная триангуляция для замыкания полигона."""
        faces = []
        if center_idx is not None:
            for i in range(n_points):
                j = (i + 1) % n_points
                faces.append([3, center_idx, start_idx + i, start_idx + j])
        else:
            for i in range(n_points - 2):
                faces.append([3, start_idx, start_idx + i + 1, start_idx + i + 2])
        return faces

    @staticmethod
    def _compute_centroid(points_list, start, count):
        pts = points_list[start:start + count]
        cx = sum(p[0] for p in pts) / count
        cy = sum(p[1] for p in pts) / count
        cz = sum(p[2] for p in pts) / count
        return [cx, cy, cz]

    # =============================================================
    # ПРОЕКТ: СОХРАНЕНИЕ / ЗАГРУЗКА
    # =============================================================
    def save_project(self):
        if self._project_path:
            self._write_project(self._project_path)
        else:
            self.save_project_as()

    def save_project_as(self):
        path, _ = QFileDialog.getSaveFileName(
            self, "Сохранить проект как", self._project_path or "project.json",
            "JSON (*.json)")
        if not path:
            return
        if not os.path.splitext(path)[1]:
            path += ".json"
            if os.path.exists(path) and QMessageBox.question(
                    self, "Сохранить проект", f"Заменить файл {path}?",
                    QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
                return
        self._write_project(path)

    def _write_project(self, path):
        from PyQt5.QtCore import QSaveFile, QIODevice
        try:
            payload = json.dumps(self._project_data(), indent=2,
                                 ensure_ascii=False, allow_nan=False).encode("utf-8")
            target = QSaveFile(path)
            if not target.open(QIODevice.WriteOnly):
                raise OSError(target.errorString())
            if target.write(payload) != len(payload) or not target.commit():
                raise OSError(target.errorString())
        except (OSError, ValueError, TypeError) as exc:
            QMessageBox.warning(self, "Не удалось сохранить проект", str(exc))
            return
        self._project_path = path
        self.project_saved = True
        self._remember(path)
        self.log_text.append(f"Проект сохранён: {path}")

    def _project_data(self):
        opt_points = []
        if hasattr(self, 'points_table'):
            for row in range(self.points_table.rowCount()):
                try:
                    opt_points.append(self._get_opt_points()[row].to_dict())
                except Exception:
                    pass
        data = {
            "model_unit_factor": self._model_unit_factor,
            "domain": self.domain_options(),
            "fuselage_signature":self.fuselage_signature,
            "steps": [self.move_step.value(),self.angle_step.value()],
            "bodies": [
                {"generated_fuselage":b.get("generated_fuselage",False), "pose":b.get("pose"), "name": b["name"], "path": os.path.abspath(b["path"]) if b["path"] else "",
                 "role": b["role"], "material": b.get("material"),
                 "wing_generated": b.get("wing_generated", False),
                 "visible": b.get("visible", True)}
                for b in self.bodies
            ],
            "flap_geometry": {
                "enabled": self.flap_enabled.isChecked(),
                "kind": self.flap_kind.currentData(),
                "gap": self.flap_gap.value(), "radius": self.flap_radius.value(),
                "min_te": self.w_te_min.value(), "angle": self.flap_deflection.value(),
                "span_end": self.flap_span_ratio.value(),
                "chord": self.flap_chord_ratio.value(),
                "hinge": self.flap_hinge_depth.value(), "slide": self.flap_slide.value(),
            },
            "wing_box_params": {
                "cx": self.wbox_cx.value(), "cy": self.wbox_cy.value(),
                "cz": self.wbox_cz.value(), "lx": self.wbox_lx.value(),
                "ly": self.wbox_ly.value(), "lz": self.wbox_lz.value(),
                "auto_from_box": self.chk_wing_auto_from_box.isChecked(),
            },
            "rule_set": self.rule_set.to_dict(),
            "opt_points": opt_points,
            "doe_rows": self._get_doe_candidates(),
            # Полётные условия — сериализуем как часть проекта
            "flight": self.flight.to_dict(),
            # Настройки нагрузки (слайдеры)
            "cpu_percent": self._cpu_load_percent() if hasattr(self, "slider_cpu_load") else 50,
            # Поля оставлены для совместимости со старыми файлами проекта.
            "gpu_percent": 0,
            "cpu_cores_override": self._cpu_cores_override() if hasattr(self, "spin_cpu_cores") else 0,
            "compute_device": "cpu",
            "cpu_cores": self._cpu_cores_pending,
            # Опции расчёта: симметрия, RAMP и турбомодель
            # Галочки больше нет: симметрия включена, если есть плоскости.
            "use_symmetry": bool(self.get_symmetry_planes()),
            # T1-визуал: список плоскостей симметрии (XY/XZ/YZ) из 3D-инструмента
            "symmetry_planes": list(self.get_symmetry_planes()),
            "use_ramp_aoa": bool(getattr(self, "chk_use_ramp_aoa", None) and
                                self.chk_use_ramp_aoa.isChecked()),
            "turb_model": self.get_turb_model() if hasattr(self, "combo_solver") else "SA",
            # Тип решателя (в т.ч. INC_* для малых скоростей) — чтобы после
            # загрузки проекта комбо-бокс снова показывал выбранное.
            "solver": self.get_solver() if hasattr(self, "combo_solver") else "EULER",
            # === Конструктивный анализ (массы/центровка/прочность/АУ) ===
            "balance_items": self._balance_items(strict=True)
            if getattr(self, "mb_w", None) else [],
            "balance_cm_de": (self.mb_w["cm_de"].value()
                              if getattr(self, "mb_w", None) else 0.015),
            "beam_settings": self.beam_settings,
            "structural_params": {
                "fill_from_model": self.st_w["fill_from_model"].isChecked(),
                "span": self.st_w["span"].value(),
                "chord_root": self.st_w["chord_root"].value(),
                "mass_aircraft": self.st_w["mass_aircraft"].value(),
                "mass_wing": self.st_w["mass_wing"].value(),
                "mass_from_balance": self.st_w["mass_from_balance"].isChecked(),
                "n_limit": self.st_w["n_limit"].value(),
                "t_ratio": self.st_w["t_ratio"].value(),
                "cap_frac": self.st_w["cap_frac"].value(),
                "sigma_allow": self.st_w["sigma_allow"].value(),
                "sf": self.st_w["sf"].value(),
                "cl_max": self.st_w["cl_max"].value(),
                "cl_alpha": self.st_w["cl_alpha"].value(),
                "dist": self.st_w["dist"].currentText(),
            } if getattr(self, "st_w", None) else {},
            "report_params": self._report_params(),
            "measurements": self._measurement_rows,
            "results": self.all_results,
            "run_history": self.run_history,
            "selected_mode": self.mode_box.currentIndex(),
            "aeroelastic_params": {
                "fill_from_model": self.ae_w["fill_from_model"].isChecked(),
                **{k: self.ae_w[k].value() for k in ("span", "chord_root", "chord_tip", "rho", "v_cruise")},
                "mass_wing": self.ae_w["mass_wing"].value(),
                "x_ea_ratio": self.ae_w["x_ea_ratio"].value(),
                "x_cg_ratio": self.ae_w["x_cg_ratio"].value(),
                "t_ratio": self.ae_w["t_ratio"].value(),
                "safety": self.ae_w["safety"].value(),
                "v_dive": self.ae_w["v_dive"].value(),
            } if getattr(self, "ae_w", None) else {},
        }
        return data

    def _report_span(self):
        if self.ae_w.get("fill_from_model") and self.ae_w["fill_from_model"].isChecked():
            if not self.st_w["fill_from_model"].isChecked():
                return self.st_w["span"].value()
            geo = self._wing_geometry_ref()
            return geo["span"] if geo else self.w_span.value()
        return self.ae_w["span"].value()

    def _report_params(self):
        return {
            "project_name": self.sp_w["project_name"].text(),
            "template": self.sp_w["template"].currentText(),
            "span": self._report_span(),
            **{key: self.sp_w[key].value() for key in ("weight", "rho", "s_ref", "mach")},
        }

    def _restore_report_params(self, params):
        self.sp_w["project_name"].setText(str(params.get("project_name", "Без имени")))
        self.sp_w["template"].setCurrentText(str(params.get("template", "краткий")))
        self.ae_w["span"].setValue(float(params.get("span", 15.0)))
        for key, default in (("weight", 1200.0), ("rho", 1.225), ("s_ref", 12.0), ("mach", 0.15)):
            self.sp_w[key].setValue(float(params.get(key, default)))

    def load_project(self, path=None, recovery=False):
        if self.session_runner and self.session_runner.isRunning():
            QMessageBox.warning(self, "Открыть проект", "Дождитесь окончания расчёта.")
            return
        if not path:
            path, _ = QFileDialog.getOpenFileName(self, "Открыть проект", "", "JSON (*.json)")
        if not path:
            return
        try:
            with open(path, 'r', encoding='utf-8') as f:
                data = json.load(f)
            if not isinstance(data, dict) or not isinstance(data.get("bodies"), list):
                raise ValueError("Файл не содержит проекта AeroOpt.")
            for item in data["bodies"]:
                if item.get("path") and not os.path.isabs(item["path"]):
                    item["path"] = os.path.abspath(os.path.join(os.path.dirname(path), item["path"]))
            for run in data.get("run_history", []) + [{"rows": data.get("results", [])}]:
                for row in run["rows"]:
                    for k in ("aoa", "cl", "cd", "cm"):
                        if not math.isfinite(float(row[k])):
                            raise ValueError("Нечисловые данные в результатах")
                        row[k] = float(row[k])
        except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
            QMessageBox.warning(self, "Не удалось открыть проект", str(exc))
            return
        if self.all_results and QMessageBox.question(
                self, "Открыть проект",
                "Текущие результаты будут очищены. Продолжить?",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
            return
        QApplication.setOverrideCursor(Qt.WaitCursor)
        self._project_path = None
        self.project_saved = False
        try:
            self._apply_project(data)
        except Exception as exc:
            QMessageBox.warning(self, "Проект загружен не полностью", str(exc))
            return
        finally:
            QApplication.restoreOverrideCursor()
        if len(self.bodies) != len(data["bodies"]):
            QMessageBox.warning(self, "Проект загружен не полностью",
                                "Часть геометрии недоступна. При сохранении "
                                "выберите новый файл, чтобы сохранить оригинал.")
            return
        self._project_path = None if recovery else path
        if not recovery:
            self._remember(path)
        self.log_text.append(f"Проект загружен: {path}")
        self.project_saved = not recovery

    def _apply_project(self, data):
        self.hide_gizmo()
        self._reset_flow()
        self.plotter.clear()
        self.plotter.add_axes()
        self.bodies.clear()
        self.next_body_id = 0
        self.fuselage_signature=tuple(data.get("fuselage_signature") or ())
        self._model_unit_factor = float(data.get("model_unit_factor") or 1.)
        self.combo_model_units.setCurrentIndex(max(0, self.combo_model_units.findData(self._model_unit_factor)))
        domain = data.get("domain", {})
        self.domain_shape.setCurrentIndex(max(0,self.domain_shape.findData(domain.get("shape","auto"))))
        self.domain_radius.setValue(domain.get("radius",0))
        self.domain_length.setValue(domain.get("length",0))
        self.repair.setChecked(bool(domain.get("rebuild")))
        self.samples.setValue(domain.get("rebuild") or 220)
        move, angle = data.get("steps",[.01,5])
        self.move_step.setValue(move)
        self.angle_step.setValue(angle)
        for item in data.get("bodies", []):
            if os.path.exists(item.get("path", "")):
                try:
                    mesh = pv.read(item["path"])
                    if item.get("pose"):
                        mesh = mesh.transform(np.asarray(item["pose"]),inplace=False)
                    role = item.get("role", "other")
                    color = ROLE_COLORS.get(role, (0.5, 0.5, 0.5))
                    actor = self.plotter.add_mesh(mesh, color=color, opacity=0.8,
                                                  show_edges=self.model_edges)
                    self.bodies.append({
                        "id": self.next_body_id, "name": item["name"],
                        "material": item.get("material"),
                        "wing_generated": item.get("wing_generated", False),
                        "generated_fuselage":item.get("generated_fuselage",False),
                        "path": item["path"], "role": role, "pose":item.get("pose") or np.eye(4).tolist(),
                        "visible": item.get("visible", True), "color": color,
                        "mesh": mesh, "actor": actor,
                    })
                    self.next_body_id += 1
                except Exception as e:
                    self.log_text.append(f"Внимание: Не загружено {item.get('name')}: {e}")
        flap_data = data.get("flap_geometry", {})
        if flap_data:
            self.flap_kind.setCurrentIndex(max(0, self.flap_kind.findData(flap_data.get("kind", "plain"))))
            for attr, key in (("flap_gap", "gap"), ("flap_radius", "radius"),
                              ("w_te_min", "min_te"), ("flap_deflection", "angle"),
                              ("flap_span_ratio", "span_end"), ("flap_chord_ratio", "chord"),
                              ("flap_hinge_depth", "hinge"), ("flap_slide", "slide")):
                if key in flap_data:
                    getattr(self, attr).setValue(float(flap_data[key]))
            self.flap_enabled.setChecked(bool(flap_data.get("enabled", False)))
        wbp = data.get("wing_box_params", {})
        if wbp:
            self.wbox_cx.setValue(wbp.get("cx", 2.5))
            self.wbox_cy.setValue(wbp.get("cy", 0.0))
            self.wbox_cz.setValue(wbp.get("cz", 0.0))
            self.wbox_lx.setValue(wbp.get("lx", 2.0))
            self.wbox_ly.setValue(wbp.get("ly", 10.0))
            self.wbox_lz.setValue(wbp.get("lz", 1.0))
            self.chk_wing_auto_from_box.setChecked(wbp.get("auto_from_box", True))
            self.preview_wing_box()
        rs_data = data.get("rule_set")
        if rs_data:
            try:
                self.rule_set = RuleSet.from_dict(rs_data)
                self.update_rules_table()
            except Exception as e:
                self.log_text.append(f"Внимание: Ошибка загрузки правил: {e}")
        if hasattr(self, 'points_table'):
            self.points_table.setRowCount(0)
            for pt in data.get("opt_points", []):
                row = self.points_table.rowCount()
                self.points_table.insertRow(row)
                self.points_table.setItem(row, 0, QTableWidgetItem(pt.get("name", "")))
                self.points_table.setItem(row, 1, QTableWidgetItem(f"{pt.get('aoa', 3.0):.2f}"))
                self.points_table.setItem(row, 2, QTableWidgetItem(f"{pt.get('weight', 1.0):.2f}"))
                for col, key, scale in ((3, "target_cl", 1), (4, "target_k", 1),
                                        (5, "speed_m_s", 3.6), (6, "altitude_m", 1),
                                        (7, "mass_kg", 1), (8, "flap_angle", 1),
                                        (9, "flap_slide", 1)):
                    val = pt.get(key)
                    if val is not None:
                        self.points_table.setItem(row, col, QTableWidgetItem(f"{float(val)*scale:g}"))
                if pt.get("flap_kind"):
                    self.points_table.setItem(row, 10, QTableWidgetItem(pt["flap_kind"]))
            self._fit_points_table_height()
        # Таблица DOE (перебор вариантов)
        if hasattr(self, 'doe_table'):
            self.doe_table.setRowCount(0)
            for drow in data.get("doe_rows", []):
                row = self.doe_table.rowCount()
                self.doe_table.insertRow(row)
                for col, key in enumerate(self._doe_param_names()):
                    val = drow.get(key, self._doe_current_values().get(key, 0.0))
                    item = QTableWidgetItem(f"{float(val):.3f}")
                    item.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                    self.doe_table.setItem(row, col, item)
        from postprocessing.measurement_compare import compare_measurements
        try:
            rows = data.get("measurements", [])
            if rows:
                compare_measurements(rows, [])
            self._measurement_rows = rows
        except (ValueError, TypeError):
            self._measurement_rows = []
            self.log_text.append("Внимание: измерения проекта не прошли проверку.")
        # Полётные условия
        fc_data = data.get("flight")
        if fc_data:
            self.flight = FlightConditions.from_dict(fc_data)
            self.input_speed.setValue(self.flight.speed_m_s)
            self.input_alt.setValue(int(self.flight.altitude_m))
            self.input_aoa.setValue(self.flight.aoa_deg)
            if self.flight.preset_name and self.flight.preset_name in FLIGHT_PRESETS:
                idx = self.combo_flight_preset.findText(self.flight.preset_name)
                if idx >= 0:
                    self.combo_flight_preset.setCurrentIndex(idx)
            self.update_isa()
        # === Конструктивный анализ ====================================
        if hasattr(self, "mb_w"):
            self.mb_w["table"].setRowCount(0)
            for it in data.get("balance_items", []):
                r = self.mb_w["table"].rowCount()
                self.mb_w["table"].insertRow(r)
                vals = [str(it.get("name", "")),
                        f"{float(it.get('mass', 0.0) or 0.0):.3f}",
                        f"{float(it.get('position', (0, 0, 0))[0]):.3f}",
                        f"{float(it.get('position', (0, 0, 0))[1]):.3f}",
                        f"{float(it.get('position', (0, 0, 0))[2]):.3f}"]
                for c, v2 in enumerate(vals):
                    self.mb_w["table"].setItem(r, c, QTableWidgetItem(v2))
            try:
                self.mb_w["cm_de"].setValue(
                    float(data.get("balance_cm_de", 0.015)))
            except Exception:
                pass
        self.beam_settings = data.get("beam_settings") or {}
        sp = data.get("structural_params") or {}
        if sp and hasattr(self, "st_w"):
            try:
                self.st_w["fill_from_model"].setChecked(bool(sp.get("fill_from_model", True)))
                self.st_w["span"].setValue(float(sp.get("span", 15)))
                self.st_w["chord_root"].setValue(float(sp.get("chord_root", 1.5)))
                self.st_w["mass_aircraft"].setValue(
                    float(sp.get("mass_aircraft", 1200.0)))
                self.st_w["mass_wing"].setValue(
                    float(sp.get("mass_wing", 600.0)))
                self.st_w["mass_from_balance"].setChecked(
                    bool(sp.get("mass_from_balance", True)))
                self.st_w["n_limit"].setValue(float(sp.get("n_limit", 3.8)))
                self.st_w["t_ratio"].setValue(float(sp.get("t_ratio", 0.12)))
                self.st_w["cap_frac"].setValue(float(sp.get("cap_frac", 0.02)))
                self.st_w["sigma_allow"].setValue(
                    float(sp.get("sigma_allow", 2.8e8)))
                self.st_w["sf"].setValue(float(sp.get("sf", 1.5)))
                self.st_w["cl_max"].setValue(float(sp.get("cl_max", 0.0)))
                self.st_w["cl_alpha"].setValue(
                    float(sp.get("cl_alpha", 0.0)))
                _di = str(sp.get("dist", "elliptic"))
                _ix = self.st_w["dist"].findText(_di)
                if _ix >= 0:
                    self.st_w["dist"].setCurrentIndex(_ix)
            except Exception as e:
                self.log_text.append(
                    f"Внимание: Прочность: частичная загрузка: {e}")
        ap = data.get("aeroelastic_params") or {}
        if ap and hasattr(self, "ae_w"):
            try:
                self.ae_w["fill_from_model"].setChecked(bool(ap.get("fill_from_model", True)))
                for key, default in (("chord_root", 1.5), ("chord_tip", .7), ("rho", 1.225), ("v_cruise", 120)):
                    self.ae_w[key].setValue(float(ap.get(key, default)))
                self.ae_w["mass_wing"].setValue(
                    float(ap.get("mass_wing", 600.0)))
                self.ae_w["x_ea_ratio"].setValue(
                    float(ap.get("x_ea_ratio", 0.40)))
                self.ae_w["x_cg_ratio"].setValue(
                    float(ap.get("x_cg_ratio", 0.38)))
                self.ae_w["t_ratio"].setValue(float(ap.get("t_ratio", 0.12)))
                self.ae_w["safety"].setValue(float(ap.get("safety", 1.15)))
                self.ae_w["v_dive"].setValue(float(ap.get("v_dive", 0.0)))
            except Exception as e:
                self.log_text.append(
                    f"Внимание: Аэроупругость: частичная загрузка: {e}")
        # ==============================================================
        # Настройки нагрузки и вычислителя
        device = data.get("compute_device")
        # Новый формат (слайдеры процентов)
        cpu_percent = data.get("cpu_percent")
        gpu_percent = data.get("gpu_percent")
        override = data.get("cpu_cores_override")
        # Старый формат (load_level из 4 пресетов) — для обратной совместимости
        legacy_level = data.get("load_level")
        legacy_cpu_cores = data.get("cpu_cores")
        # Маппинг старых уровней на проценты
        legacy_to_percent = {
            "minimal": 25,
            "balanced": 50,
            "high": 100,
            "maximum": 100,
        }
        if cpu_percent is None:
            if legacy_level in legacy_to_percent:
                cpu_percent = legacy_to_percent[legacy_level]
            else:
                cpu_percent = 50
        if gpu_percent is None:
            gpu_percent = 0
        if override is None:
            # Старые проекты: если был «manual» — восстановим override
            if legacy_level == "manual" and legacy_cpu_cores:
                override = int(legacy_cpu_cores)
            else:
                override = 0
        try:
            self.slider_cpu_load.setValue(max(10, min(100, int(cpu_percent))))
        except Exception:
            pass
        try:
            pass  # слайдера нагрузки GPU нет, значение из файла не применяем
        except Exception:
            pass
        try:
            self.spin_cpu_cores.setValue(int(override))
        except Exception:
            pass
        if device in ("cpu", "cpu_gpu"):
            try:
                pass  # выбора вычислителя в интерфейсе нет
            except Exception:
                pass
        # === Восстановление опций расчёта: симметрия / RAMP
        #               и выбор турбомодели (SA/SST) =====================
        # data["use_symmetry"] из старых проектов читаем только как
        # признак того, что плоскости были; сам список восстанавливается
        # ниже из data["symmetry_planes"].
        # T1-визуал: восстановление плоскостей симметрии (XY/XZ/YZ)
        # Плоскости берём только из сохранённого списка: раньше при
        # use_symmetry=True без списка подставлялся "xz", и проект
        # открывался уже с разрезанной пополам моделью.
        planes_to_restore = data.get("symmetry_planes")
        if hasattr(self, "_symmetry_planes"):
            self._symmetry_planes = []  # очищаем актёров
            for spec in planes_to_restore or []:
                ax, _, offset = str(spec).partition(":")
                if ax in ("xy", "xz", "yz") and \
                        not any(p["axis"] == ax for p in self._symmetry_planes):
                    self._symmetry_planes.append(
                        {"axis": ax, "enabled": True, "actor": None, "offset": float(offset or 0)})
            self._rebuild_symmetry_list()
            self._update_symmetry_3d()
        if "use_ramp_aoa" in data and hasattr(self, "chk_use_ramp_aoa"):
            try:
                self.chk_use_ramp_aoa.setChecked(bool(data["use_ramp_aoa"]))
            except Exception:
                pass
        turb_model = data.get("turb_model")
        # Тип решателя из сохранённого проекта (0..5). Если его нет — откат
        # на прежнее поведение по турбомодели (Euler=0, RANS SA=1, RANS SST=2).
        solver_restore = {
            "EULER": 0,
            "RANS": -1,          # разрешается по турбомодели ниже
            "INC_EULER": 3,
            "INC_RANS": -1,      # разрешается по турбомодели ниже (4/5)
        }
        solved = data.get("solver")
        if isinstance(solved, str) and hasattr(self, "combo_solver"):
            try:
                idx = solver_restore.get(solved.upper())
                if idx is not None and idx >= 0:
                    self.combo_solver.setCurrentIndex(idx)
                elif solved.upper().startswith("INC_RANS"):
                    self.combo_solver.setCurrentIndex(
                        5 if turb_model == "SST" else 4)
                elif idx == -1:
                    self.combo_solver.setCurrentIndex(
                        2 if turb_model == "SST" else 1)
            except Exception:
                pass
        elif turb_model in ("SA", "SST") and hasattr(self, "combo_solver"):
            try:
                # Euler=0, RANS SA=1, RANS SST=2
                self.combo_solver.setCurrentIndex(2 if turb_model == "SST" else 1)
            except Exception:
                pass
        # ================================================================
        # Обновим индикатор
        try:
            self._refresh_load_status_label()
            self.apply_load_level()
        except Exception:
            pass
        self.update_bodies_table()
        # камеру НЕ сбрасываем — оставляем как было до загрузки
        self.session = None
        self.run_history = data.get("run_history", [])
        self._restore_rows(data.get("results", []))
        index = data.get("selected_mode", 0)
        if 0 <= index < self.mode_box.count():
            self.mode_box.setCurrentIndex(index)
        self._restore_report_params(data.get("report_params") or {})
        if "span" in ap:
            self.ae_w["span"].setValue(float(ap["span"]))
        self._last_balance_mass = 0.0
        self.invalidate_mesh("загружен проект")

    def _clear_results(self):
        self.mode_box.blockSignals(True)
        self.mode_box.clear()
        self._mode_keys.clear()
        self.mode_box.blockSignals(False)
        self._discard_flow_scene()
        self._reset_flow()
        self.result_edits.clear()
        self.table.setRowCount(0)
        self.all_results = []
        self.plot_canvas.update_plots([])
        self.btn_save_csv.setEnabled(False)
        self.btn_copy_csv.setEnabled(False)
        self.sp_w["out"].clear()
        self._last_aeroelastic = self._last_structural = self._last_balance = None

    def _reset_flow(self):
        blocked = self.flow_point.blockSignals(True)
        self.flow_point.clear()
        self.flow_point.blockSignals(blocked)
        self.flow_point.setEnabled(False)
        self.flow_point.setToolTip("")
        self._manual_surface = None
        self._clear_surface()

    def _clear_surface(self):
        self._flow_scene_ready = False
        self.current_surface_mesh = self.current_volume_mesh = self.probe_mesh = None
        self.latest_case_dir = None
        self.surface_path = None
        self.flow_range.clear()
        self.flow_quality.clear()
        self.probe_info.clear()
        self.combo_scalar.clear()
        self.combo_scalar.setEnabled(False)

    # =============================================================
    # UI-ОБРАБОТЧИКИ КОМПОНЕНТОВ
    # =============================================================
    def on_mesh_quality_changed(self, *args):
        if self.mesh_ready or self._meshing:
            self.invalidate_mesh("изменено качество сетки")
        q = self.combo_mesh_quality.currentText()
        if "Грубая" in q:
            self.lbl_mesh_info.setText("~15-30 сек")
        elif "Точная" in q:
            self.lbl_mesh_info.setText("~2-5 мин")
        else:
            self.lbl_mesh_info.setText("~30-60 сек")

    def select_and_highlight_body(self, index):
        self.current_selected_body_index = index
        if 0 <= index < len(self.bodies):
            self.show_gizmo(self.bodies[index])
        for i, b in enumerate(self.bodies):
            if b.get("actor"):
                try:
                    if i == index:
                        b["actor"].GetProperty().SetColor(1.0, 0.5, 0.0)
                        b["actor"].GetProperty().SetOpacity(1.0)
                    else:
                        color = ROLE_COLORS.get(b["role"], ROLE_COLORS["other"])
                        b["actor"].GetProperty().SetColor(*pv.Color(color).float_rgb)
                        b["actor"].GetProperty().SetOpacity(0.6)
                except Exception:
                    pass
        self.plotter.render()

    def on_3d_pick(self, point):
        if point is None:
            return
        if self.probe.isChecked() and self.probe_mesh is not None:
            from postprocessing.fields import near
            self.probe_info.setText(near(self.probe_mesh, point))
            return
        min_dist = float('inf')
        closest_idx = -1
        for i, b in enumerate(self.bodies):
            if b.get("actor") is None:
                continue
            bounds = b["mesh"].bounds
            if (bounds[0] <= point[0] <= bounds[1] and
                    bounds[2] <= point[1] <= bounds[3] and
                    bounds[4] <= point[2] <= bounds[5]):
                dist = np.linalg.norm(b["mesh"].points - point, axis=1).min()
                if dist < min_dist:
                    min_dist = dist
                    closest_idx = i
        if closest_idx >= 0:
            self.bodies_table.selectRow(closest_idx)
            self.select_and_highlight_body(closest_idx)

    def on_table_click(self, row, col):
        self.select_and_highlight_body(row)

    def _get_fuselage_body(self):
        return next((b for b in self.bodies if b["role"] == "fuselage" and b.get("generated_fuselage")),
                    next((b for b in self.bodies if b["role"] == "fuselage"), None))

    # =============================================================
    # WING-BOX
    # =============================================================
    def fill_wing_box_from_fuselage(self):
        fuselage = self._get_fuselage_body()
        if not fuselage:
            QMessageBox.warning(self, "Ошибка", "Сначала загрузите или сгенерируйте фюзеляж.")
            return
        x_min, x_max, y_min, y_max, z_min, z_max = fuselage["mesh"].bounds
        length = max(x_max - x_min, 1.0)
        height = max(z_max - z_min, 0.5)
        self.wbox_cx.setValue(x_min + 0.42 * length)
        self.wbox_cy.setValue((y_min + y_max) * 0.5)
        self.wbox_cz.setValue((z_min + z_max) * 0.5)
        self.wbox_lx.setValue(max(0.8, 0.22 * length))
        self.wbox_ly.setValue(max(2.0, 1.15 * length))
        self.wbox_lz.setValue(max(0.4, 1.2 * height))
        self.preview_wing_box()
        self.log_text.append("Область крыла заполнена по фюзеляжу.")

    def _get_wing_box_bounds(self):
        cx, cy, cz = self.wbox_cx.value(), self.wbox_cy.value(), self.wbox_cz.value()
        lx, ly, lz = self.wbox_lx.value(), self.wbox_ly.value(), self.wbox_lz.value()
        return (cx - lx / 2, cx + lx / 2,
                cy - ly / 2, cy + ly / 2,
                cz - lz / 2, cz + lz / 2)

    def preview_wing_box(self):
        if self.wing_box_actor:
            try:
                self.plotter.remove_actor(self.wing_box_actor)
            except Exception:
                pass
            self.wing_box_actor = None
        bounds = self._get_wing_box_bounds()
        box = pv.Box(bounds=bounds)
        self.wing_box_actor = self.plotter.add_mesh(
            box, color="yellow", style="wireframe", line_width=2)
        self.plotter.render()

    def _resolve_wing_params_from_box(self, span, chord_root, chord_tip):
        x_min, x_max, y_min, y_max, z_min, z_max = self._get_wing_box_bounds()
        lx = x_max - x_min
        ly = y_max - y_min
        half_span = span / 2.0
        sweep_rad = math.radians(self.w_sweep.value())
        sweep_offset = half_span * math.tan(sweep_rad)
        span = min(span, ly * 0.98)
        max_x_footprint = sweep_offset + chord_tip
        if max_x_footprint > lx * 0.98:
            scale = (lx * 0.98) / max_x_footprint
            chord_root *= scale
            chord_tip *= scale
        pos_x = x_min + 0.02 * lx
        pos_y = (y_min + y_max) * 0.5
        pos_z = (z_min + z_max) * 0.5
        self.w_span.setValue(span)
        self.w_chord_root.setValue(chord_root)
        self.w_chord_tip.setValue(chord_tip)
        self.w_pos_x.setValue(pos_x)
        self.w_pos_y.setValue(pos_y)
        self.w_pos_z.setValue(pos_z)
        return span, chord_root, chord_tip, pos_x, pos_y, pos_z

    # =============================================================
    # СПРАВОЧНЫЕ ДАННЫЕ
    # =============================================================
    def _model_bbox(self):
        """Габарит всей загруженной геометрии в метрах: строка 'X x Y x Z'."""
        pts = [np.asarray(b["mesh"].points, dtype=float)
               for b in self.bodies
               if b.get("mesh") is not None
               and len(np.asarray(b["mesh"].points, dtype=float)) > 0]
        if not pts:
            return ""
        d = np.vstack(pts)
        ext = d.max(0) - d.min(0)
        return " x ".join(f"{v:.3f}" for v in ext)

    def _refresh_model_units_label(self):
        """Подпись под выбором единиц: текущие единицы и габарит модели."""
        bb = self._model_bbox()
        if not bb:
            self.lbl_model_units.setText("Геометрия не загружена.")
            return
        self.lbl_model_units.setText(
            f"{tr('Габарит модели сейчас')}: {bb} {tr('м')}")

    def apply_model_units(self):
        """Пересчитывает загруженную геометрию под выбранные единицы.

        Комбо-бокс хранит единицы, в которых модель находится СЕЙЧАС, а
        ``self._model_unit_factor`` - множитель, уже применённый к
        координатам. Пересчёт идёт по их отношению, поэтому операция
        идемпотентна: повторное нажатие с тем же выбором геометрию не трогает.
        """
        if not self.bodies:
            self.log_text.append(
                "Внимание: нет загруженной геометрии - переводить нечего.")
            return
        new_factor = self.combo_model_units.currentData()
        if not new_factor:
            return
        new_factor = float(new_factor)
        label = self.combo_model_units.currentText()
        k = new_factor / float(self._model_unit_factor)
        if abs(k - 1.0) < 1e-12:
            self.log_text.append(
                f"Готово: модель уже задана в единицах «{label}», "
                f"геометрия не менялась.")
            self._refresh_model_units_label()
            return

        before = self._model_bbox()
        moved, failed = 0, 0
        for b in self.bodies:
            m = b.get("mesh")
            if m is None:
                continue
            try:
                m.points = np.asarray(m.points, dtype=float) * k
                b["pose"] = (np.diag([k,k,k,1]) @ np.asarray(b.get("pose") or np.eye(4))).tolist()
                moved += 1
            except Exception as e:
                failed += 1
                self.log_text.append(f"  Ошибка: {b['name']}: {e}")
        self._model_unit_factor = new_factor
        try:
            self.plotter.render()
        except Exception:
            pass
        self.log_text.append(
            f"Готово: единицы модели - «{label}». Пересчитано тел: "
            f"{moved} из {len(self.bodies)}, множитель {k:g}."
            + (f" С ошибками: {failed}." if failed else ""))
        after = self._model_bbox()
        if before and after:
            self.log_text.append(f"  Габарит был {before} м, стал {after} м.")
        self._refresh_model_units_label()
        if any(b.get("material") for b in self.bodies):
            materials.refresh(self)
        self.invalidate_mesh("изменены единицы модели")

    def calculate_reference_data(self):
        wing = next((b for b in self.bodies if b["role"] == "wing"), None)
        if wing:
            span = max(self.w_span.value(), 1e-6)
            cr = max(self.w_chord_root.value(), 1e-6)
            ct = max(self.w_chord_tip.value(), 1e-6)
            taper = ct / cr
            ref_area = 0.5 * (cr + ct) * span
            ref_length = (2.0 / 3.0) * cr * ((1 + taper + taper ** 2) / (1 + taper))
            sweep_offset = 0.5 * span * math.tan(math.radians(self.w_sweep.value()))
            ox = self.w_pos_x.value() + 0.25 * ref_length + 0.5 * sweep_offset
            oy = self.w_pos_y.value()
            oz = self.w_pos_z.value()
            # === Справочные данные по реальной геометрии крыла ==========
            #
            # Выше Sref и Lref считаются из спинбоксов «Размах / Хорда
            # корня / Хорда конца». Для крыла, построенного встроенным
            # генератором, это верно: спинбоксы и есть источник геометрии.
            # Но при импорте детали спинбоксы не обновляются и остаются
            # заводскими (размах 10 м, хорды 1.8/0.9 м), а коэффициенты
            # Cl = L/(q·Sref) и Cm = M/(q·Sref·Lref) нормируются именно на
            # них. Проверено на расчёте импортированного крыла: в лог
            # ушло Lref=1.400, Sref=13.500 — это ровно 0.5·(1.8+0.9)·10 и
            # (2/3)·1.8·(1+0.5+0.25)/1.5, то есть значения по умолчанию,
            # а не размеры загруженной детали.
            #
            # Поэтому, если размах в модели заметно отличается от размаха
            # в параметрах, справочные данные берутся прямо с сетки крыла.
            # Порог 2% — чтобы погрешность триангуляции не переключала
            # ветку на встроенном крыле, где спинбоксы точны.
            _mesh = wing.get("mesh")
            if _mesh is not None:
                try:
                    from geometry.reference import wing_reference_from_pv
                except Exception:
                    wing_reference_from_pv = None
                geo = (wing_reference_from_pv(_mesh)
                       if wing_reference_from_pv else None)
                if geo is not None:
                    _rel = abs(geo["span"] - span) / max(geo["span"], 1e-9)
                    if _rel > 0.02:
                        _ratio = geo["area"] / max(ref_area, 1e-9)
                        self.log_text.append(
                            f"Внимание: размах крыла в модели {geo['span']:.3f} м, "
                            f"а в параметрах крыла {span:.3f} м. Справочные "
                            f"данные взяты по загруженной геометрии: иначе Cl "
                            f"и Cd отличались бы в {_ratio:.2f} раз, а Cm — "
                            f"ещё и на отношение хорд.")
                        ref_area = geo["area"]
                        ref_length = geo["mac"]
                        ox = geo["x_le_mean"] + 0.25 * ref_length
                        oy = 0.5 * (geo["y_min"] + geo["y_max"])
                        _zb = _mesh.bounds
                        oz = 0.5 * (_zb[4] + _zb[5])
                        span = geo["span"]
            # =============================================================
            self.log_text.append(
                f"RefData: Lref={ref_length:.3f}, Sref={ref_area:.3f}, "
                f"O=({ox:.3f}, {oy:.3f}, {oz:.3f})")
            return (ref_length, ref_area, ox, oy, oz)
        bounds = [b["mesh"].bounds for b in self.bodies if b.get("mesh") is not None]
        if bounds:
            x_min = min(b[0] for b in bounds)
            x_max = max(b[1] for b in bounds)
            y_min = min(b[2] for b in bounds)
            y_max = max(b[3] for b in bounds)
            z_min = min(b[4] for b in bounds)
            z_max = max(b[5] for b in bounds)
            ref_length = max(x_max - x_min, 1.0)
            ref_area = max((y_max - y_min) * (z_max - z_min), 1.0)
            ox = 0.5 * (x_min + x_max)
            oy = 0.5 * (y_min + y_max)
            oz = 0.5 * (z_min + z_max)
            self.log_text.append(
                f"Внимание: Крыла нет, RefData по габаритам: Lref={ref_length:.3f}, "
                f"Sref={ref_area:.3f}")
            return (ref_length, ref_area, ox, oy, oz)
        self.log_text.append("Внимание: RefData не вычислены, по умолчанию 1.0/1.0")
        return (1.0, 1.0, 0.25, 0.0, 0.0)

    # =============================================================
    # ЗАГРУЗКА STL
    # =============================================================
    def load_stl_import(self):
        paths, _ = QFileDialog.getOpenFileNames(
            self, "Импорт геометрии", "", self._geometry_file_filter())
        for p in paths:
            self._add_body(p, "import")
        # КАМЕРУ НЕ СБРАСЫВАЕМ
        self.update_flow_arrow()

    def _cad_try_split(self, path, role, scale, records) -> bool:
        """Импорт CAD-сборки по телам. True — если импорт выполнен.

        Возвращает False, если в файле одно тело или gmsh недоступен:
        тогда вызывающий код идёт обычным путём (одна триангуляция).
        """
        from geometry.generators import cad_inspect, cad_split_to_stl
        try:
            solids = cad_inspect(path, log=lambda m: self.log_text.append(m))
        except Exception as e:
            self.log_text.append(f"  Разбор сборки недоступен: {e}")
            return False
        if len(solids) <= 1:
            self.log_text.append("  В файле одно тело — импорт без разбора")
            return False
        vols = "; ".join(f"{s_.get('name') or ('тело ' + str(s_['tag']))}"
                         f" V={s_.get('volume', 0.0):.4g}" for s_ in solids[:6])
        self.log_text.append(f"  Сборка из {len(solids)} тел: {vols}")
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            parts = cad_split_to_stl(
                path, WORK_DIR_BASE, scale=scale,
                log=lambda m: self.log_text.append(m))
        except Exception as e:
            QApplication.restoreOverrideCursor()
            self.log_text.append(f"  Внимание: Не удалось разобрать сборку: {e}")
            return False
        QApplication.restoreOverrideCursor()
        if not parts:
            return False
        for part in parts:
            previous = len(self.bodies)
            product = part.get("name", "").split("/")[-1].strip()
            self._add_body(part["stl"], role, records.get(product) or records.get(""), defer=True)
            if len(self.bodies) > previous:
                self.bodies[-1]["name"] = (
                    f"{part.get('name') or os.path.basename(part['stl'])}"
                    f" ({part['triangles']} тр.)")
        self.update_bodies_table()
        self.update_flow_arrow()
        self.log_text.append(f"Готово: Сборка импортирована по телам: {len(parts)}")
        self.log_text.append(self.mass_summary.text())
        return True

    @staticmethod
    def _geometry_file_filter() -> str:
        """Фильтр диалога импорта геометрии.

        Приложение поддерживает не только STL: ``cad_to_stl`` триангулирует
        CAD-модель через gmsh. Прежний фильтр ``"STL (*.stl)"`` это скрывал,
        и пользователь не мог выбрать STEP или IGES, хотя код их принимал.
        """
        cad = " ".join("*" + e for e in CAD_EXTENSIONS)
        return ("Все поддерживаемые (*.stl %s);;"
                "STL (*.stl);;CAD (%s);;Все файлы (*)" % (cad, cad))

    def add_bodies(self):
        paths, _ = QFileDialog.getOpenFileNames(
            self, "Добавить компоненты", "", self._geometry_file_filter())
        for p in paths:
            self._add_body(p, "other")
        # КАМЕРУ НЕ СБРАСЫВАЕМ
        self.update_flow_arrow()

    def _cad_ask_scale(self, path):
        """Масштаб CAD → модель. Возвращает множитель или None (отмена).

        Координаты STEP читаются как есть, а расчёт идёт в метрах. Файл
        FreeCAD по умолчанию объявляет миллиметры, и деталь 65 мм
        приезжает как «крыло размахом 65.077 м». Поэтому единицы
        показываются явно, а масштаб выбирает пользователь.
        """
        detected = None
        try:
            detected = cad_detect_units(path)
        except Exception:
            detected = None

        labels = [c[0] for c in _CAD_SCALE_CHOICES]
        current = 0
        if detected:
            name, factor = detected
            for i, (_lbl, f) in enumerate(_CAD_SCALE_CHOICES):
                if abs(f - factor) < 1e-15:
                    current = i
                    break
            prompt = (
                "В файле объявлены единицы: %s.\n"
                "После импорта размеры должны быть в метрах.\n\n"
                "В каких единицах задана модель?" % name)
        else:
            prompt = (
                "Единицы в файле определить не удалось.\n"
                "После импорта размеры должны быть в метрах.\n\n"
                "В каких единицах задана модель?")

        choice, ok = QInputDialog.getItem(
            self, "Единицы CAD-модели", prompt, labels, current, False)
        if not ok:
            return None
        for lbl, f in _CAD_SCALE_CHOICES:
            if lbl == choice:
                return f
        return 1.0

    def _add_body(self, path, role, material=None, defer=False):
        ext = os.path.splitext(path)[1].lower()
        source_path = path
        if ext in CAD_EXTENSIONS:
            # Direct CAD Import: конвертируем модель в STL через gmsh.
            # ТЗ п.4: многодетальная сборка раскладывается на отдельные
            # тела — иначе детали сливаются в одну и теряют имена.
            self.log_text.append(
                f"Direct CAD Import: {os.path.basename(path)} ({ext})")
            os.makedirs(WORK_DIR_BASE, exist_ok=True)
            stl_name = f"_cad_{self.next_body_id}_{os.path.splitext(os.path.basename(path))[0]}.stl"
            stl_path = os.path.join(WORK_DIR_BASE, stl_name)
            scale = self._cad_ask_scale(path)
            if scale is None:
                self.log_text.append("  Импорт отменён пользователем.")
                return
            try:
                records = {"": obj_material(path)} if ext == ".obj" else step_materials(path)
            except (OSError, ValueError, OverflowError) as exc:
                records = {}
                self.log_text.append(f"Материал не прочитан: {exc}")
            if ext in (".step", ".stp"):
                # OpenCASCADE normalizes STEP lengths to millimetres before meshing.
                declared = cad_detect_units(path)
                if declared:
                    scale *= .001 / declared[1]
            if ext != ".obj" and self.chk_cad_split.isChecked() and self._cad_try_split(path, role, scale, records):
                return
            material = records.get("")
            QApplication.setOverrideCursor(Qt.WaitCursor)
            try:
                cad_to_stl(path, stl_path,
                           log=lambda m: self.log_text.append(m),
                           scale=scale)
                self.log_text.append(f"  Готово: CAD → STL: {stl_path}")
                path = stl_path
            except Exception as e:
                QApplication.restoreOverrideCursor()
                self.log_text.append(f"Ошибка импорта CAD: {e}")
                QMessageBox.critical(
                    self, "Ошибка чтения CAD-формата",
                    f"Не удалось импортировать {ext}-файл: {e}\n\n"
                    "Проверьте, что файл не повреждён. Как запасной вариант "
                    "экспортируйте модель в STL из CAD-системы.")
                return
            QApplication.restoreOverrideCursor()
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            mesh = pv.read(path).triangulate().clean(tolerance=1e-6)
            color = ROLE_COLORS.get(role, ROLE_COLORS["other"])
            actor = self.plotter.add_mesh(mesh, color=color, opacity=0.8,
                                          show_edges=self.model_edges)
            self.bodies.append({
                "id": self.next_body_id, "name": os.path.basename(source_path), "material": material,
                "path": path, "role": role, "visible": True, "color": color,
                "mesh": mesh, "actor": actor,
            })
            self.next_body_id += 1
            if not defer:
                self.update_bodies_table()
            self.log_text.append(f"Готово: Загружен: {os.path.basename(source_path)}")
            if material and not defer:
                cell = self.bodies_table.item(len(self.bodies)-1, 2)
                self.log_text.append(f"{material['name']} · {cell.text()} кг · {cell.toolTip()}")
            self.invalidate_mesh("загружен новый STL")
        except Exception as e:
            self.log_text.append(f"Ошибка загрузки: {e}")
            if ext in CAD_EXTENSIONS:
                QMessageBox.critical(self, "Ошибка чтения CAD-формата",
                                     f"Не удалось импортировать {ext}-файл напрямую. "
                                     "Экспортируйте его в STL из CAD-системы.")
        QApplication.restoreOverrideCursor()

    # =============================================================
    # ОФИЦИАЛЬНАЯ ГЕОМЕТРИЯ SU2 (кнопка «Официальная геометрия»)
    # =============================================================
    def _downloadable_official_ids(self) -> list:
        """Идентификаторы официальных кейсов, для которых есть 3D-сетка.

        Берёт из official_cases каталог и оставляет только те кейсы, у
        которых заполнены ``mesh_path``/``mesh_filename`` (сетку можно
        скачать). Если пакет недоступен — пустой список.
        """
        if official_cases is None:
            return []
        ids = []
        try:
            for cid in official_cases.list_cases():
                case = official_cases.get_case(cid)
                if case.mesh_path and case.mesh_filename:
                    ids.append(cid)
        except Exception:
            return []
        return ids

    def load_official_geometry(self, case_id: str):
        """Скачивает официальную сетку SU2 и добавляет тело как компонент.

        Сетка при необходимости скачивается в ``official_cases/meshes/``,
        поверхность тела вытаскивается по маркерам из официального
        ``config.cfg`` (MARKER_EULER / MARKER_HEATFLUX) и добавляется через
        ``_add_body`` — тот же пайплайн, что и у обычного STL.
        """
        if official_cases is None:
            QMessageBox.warning(self, "Официальная геометрия",
                                "Библиотека official_cases недоступна.")
            return
        try:
            case = official_cases.get_case(case_id)
        except Exception as e:
            QMessageBox.critical(self, "Ошибка",
                                 f"Неизвестный официальный кейс: {case_id}: {e}")
            return
        # Загрузка и разбор сетки — тяжёлые операции, показываем wait-курсор.
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            try:
                mesh_path = official_cases.download_mesh(case_id)
            except Exception as e:
                QApplication.restoreOverrideCursor()
                self.log_text.append(
                    f"Ошибка: не удалось скачать сетку «{case.name}»: {e}")
                QMessageBox.critical(
                    self, "Загрузка официальной геометрии",
                    f"Не удалось скачать сетку кейса «{case.name}».\n\n"
                    f"{type(e).__name__}: {e}\n\n"
                    "Проверьте подключение к интернету и официальному "
                    "репозиторию SU2, либо загрузите сетку вручную в "
                    "official_cases/meshes/.")
                return
            markers = []
            try:
                cfg_text = official_cases.bundled_config_text(case.config_file)
                markers = official_cases.body_markers_from_config(cfg_text)
            except Exception:
                markers = []
            surf = official_cases.read_su2_boundary(mesh_path, markers=markers or None)
        except Exception as e:
            QApplication.restoreOverrideCursor()
            self.log_text.append(f"Ошибка разбора официальной сетки: {e}")
            QMessageBox.critical(self, "Официальная геометрия",
                                 f"Не удалось разобрать сетку: {e}")
            return
        QApplication.restoreOverrideCursor()

        tris = surf.get("triangles") or []
        pts = surf.get("points") or []
        # Замкнутая ли поверхность? Официальные 3D-модели SU2 — КРЫЛО/
        # половинки с плоскостью симметрии (открытые оболочки), а 2D-профили —
        # плоские контуры. Ни то, ни другое телооблекающая сетка не облегает,
        # и повторный re-mesh даёт ступенчатую сетку и мусорные Cl/Cd.
        if not tris or not pts or not official_cases.is_manifold_closed(tris):
            # Официальная поверхность не годится для телооблегающей сетки
            # как есть: у 2D-профилей (NACA0012, RAE2822) маркер стенки —
            # линии контура, у полу-моделей (ONERA M6) — открытая
            # оболочка. Пробуем починить геометрию до замкнутого тела
            # (профиль — вытяжкой по размаху, полу-модель — зеркалом).
            # АВТОЗАПУСКА ОФИЦИАЛЬНОГО КЕЙСА БОЛЬШЕ НЕТ: геометрия
            # добавляется как обычное тело — сетку строим свою, расчёт
            # запускается кнопкой Расчёт, как у любой геометрии.
            fixed = None
            try:
                fixed = official_cases.fix_body_surface(
                    mesh_path, markers=markers or None)
            except Exception as e:
                self.log_text.append(
                    f"Внимание: починить геометрию «{case.name}» не "
                    f"удалось: {type(e).__name__}: {e}")
            if fixed is None:
                self.log_text.append(
                    f"Внимание: «{case.name}» — поверхность не замкнута, "
                    f"и автоматически превратить её в тело не удалось. "
                    f"Телооблегающую сетку вокруг такой поверхности "
                    f"строить нельзя. Официальный кейс можно запустить "
                    f"вручную по его эталонной сетке: "
                    f"python -m official_cases prepare {case_id} <каталог>")
                QMessageBox.warning(
                    self, "Официальная геометрия",
                    f"«{case.name}»: официальная поверхность не замкнута "
                    f"(2D-профиль или полу-модель), автоматически в "
                    f"замкнутое тело её превратить не удалось.\n\n"
                    f"Сетка вокруг такой поверхности не строится. Кейс "
                    f"можно запустить вручную по официальной сетке:\n"
                    f"python -m official_cases prepare {case_id} <каталог>")
                return
            pts = fixed["points"]
            tris = fixed["triangles"]
            self.log_text.append("Готово: %s" % fixed.get("note", ""))

        # Собираем pyvista.PolyData из точек и треугольников.
        try:
            vertices = np.array([[float(p[0]), float(p[1]), float(p[2])]
                                 for p in pts], dtype=np.float64)
            faces = np.array([[3] + list(t) for t in tris],
                             dtype=np.int64).ravel()
            poly = pv.PolyData(vertices, faces)
            poly = poly.triangulate().clean(tolerance=1e-6)
        except Exception as e:
            self.log_text.append(f"Ошибка сборки поверхности: {e}")
            QMessageBox.critical(self, "Официальная геометрия",
                                 f"Не удалось собрать поверхность: {e}")
            return

        # Официальные кейсы идут в «авторской» плотности (ONERA M6 —
        # 72 908 граней): сетка по такой поверхности раздувается, а
        # точность аэродинамики от 3-кратного числа граней не растёт.
        # Автоматически приводим к разумному размеру — тому же, что у
        # параметрических моделей. До исходной плотности можно вернуться
        # ползунком «Упростить или уплотнить…» (вправо) или перекачать
        # кейс ещё раз.
        _OFFICIAL_MAX_FACES = 16000
        n_src = int(poly.n_cells)
        if n_src > _OFFICIAL_MAX_FACES:
            try:
                QApplication.setOverrideCursor(Qt.WaitCursor)
                _reduction = max(
                    0.0, min(0.99,
                             1.0 - _OFFICIAL_MAX_FACES / float(n_src)))
                poly = decimate_keep_topology(poly, _reduction)
                poly = poly.clean(tolerance=1e-7)
                self.log_text.append(
                    "Готово: официальная геометрия упрощена: %d → %d граней "
                    "(рекомендуемый размер; исходная плотность — ползунком "
                    "«Упростить или уплотнить…» вправо)" % (n_src, poly.n_cells))
                _open = getattr(poly, "n_open_edges", 0)
                if _open:
                    self.log_text.append(
                        "Внимание: после упрощения %d незакрытых рёбер — "
                        "для телаоблекающей сетки используйте «Объединить "
                        "пересекающиеся тела» или проверьте поверхность."
                        % _open)
            except Exception as _e:
                poly = poly if poly.n_cells else poly
                self.log_text.append(
                    "Внимание: упростить не удалось (%s) — строю по "
                    "исходной поверхности." % _e)
            finally:
                QApplication.restoreOverrideCursor()

        # Пишем во временный STL и проходим через _add_body — один и тот же
        # пайплайн (таблица, цвет, роль, invalidate_mesh), что и у импорта.
        os.makedirs(WORK_DIR_BASE, exist_ok=True)
        stl_path = os.path.join(
            WORK_DIR_BASE, f"_official_{case_id}_{self.next_body_id}.stl")
        try:
            poly.save(stl_path)
        except Exception as e:
            self.log_text.append(f"Ошибка сохранения STL: {e}")
            QMessageBox.critical(self, "Официальная геометрия",
                                 f"Не удалось сохранить STL: {e}")
            return

        # Официальные кейсы библиотеки — крылья/профили: роль «крыло»
        # сразу, иначе RefData падает на габариты («Крыла нет, RefData по
        # габаритам: Lref=..., Sref=1.000» — замер: ONERA M6).
        self._add_body(stl_path, "wing")
        if self.bodies:
            self.bodies[-1]["name"] = (
                f"Официальный: {case.name} ({poly.n_cells} тр.)")
            self.update_bodies_table()
            self.log_text.append(
                f"Готово: Официальная геометрия «{case.name}»: "
                f"{poly.n_points} точек, {poly.n_cells} треугольников "
                f"(исходно {len(pts)}/{len(tris)}), "
                f"маркеры: {list(surf.get('markers') or {})}")
        self.update_flow_arrow()

    # =============================================================
    # ТАБЛИЦА ТЕЛ
    # =============================================================
    def update_bodies_table(self):
        self.hide_gizmo()
        workspace.sync_fuselage(self)
        self._refresh_model_units_label()
        self.bodies_table.setRowCount(0)
        for body in self.bodies:
            row = self.bodies_table.rowCount()
            self.bodies_table.insertRow(row)
            self.bodies_table.setItem(row, 0, QTableWidgetItem(body["name"]))
            combo = QComboBox()
            for k, v in ROLES.items():
                combo.addItem(v, k)
            combo.setCurrentText(ROLES.get(body["role"], "Другое"))
            combo.currentIndexChanged.connect(
                lambda idx, c=combo, bid=body["id"]:
                self.on_role_changed(bid, c.currentData()))
            self.bodies_table.setCellWidget(row, 1, combo)
        materials.refresh(self)
        # update_model_builder_bodies — теперь no-op (узла в дереве нет)
        self.update_model_builder_bodies()
        studio.parts(self)
        # T1-визуал: пересчитать размер плоскостей симметрии по новому bbox
        if hasattr(self, "_symmetry_planes") and self._symmetry_planes:
            self._update_symmetry_3d()
        self.project_saved = False

    def on_role_changed(self, body_id, new_role):
        for b in self.bodies:
            if b["id"] == body_id:
                b["role"] = new_role
                workspace.sync_fuselage(self)
                b["color"] = ROLE_COLORS.get(new_role, ROLE_COLORS["other"])
                if b["actor"]:
                    try:
                        b["actor"].GetProperty().SetColor(*pv.Color(b["color"]).float_rgb)
                    except Exception:
                        b["actor"].GetProperty().SetColor(b["color"])
                    self.plotter.render()
                if new_role == "wing":
                    bounds = b["mesh"].bounds
                    x_min, x_max, y_min, y_max, z_min, z_max = bounds
                    self.wbox_cx.setValue((x_min + x_max) / 2)
                    self.wbox_cy.setValue((y_min + y_max) / 2)
                    self.wbox_cz.setValue((z_min + z_max) / 2)
                    self.wbox_lx.setValue(x_max - x_min)
                    self.wbox_ly.setValue(y_max - y_min)
                    self.wbox_lz.setValue(z_max - z_min)
                    self.preview_wing_box()
                    self.log_text.append(
                        f"Область генерации адаптирована под деталь '{b['name']}'.")
                break

    def union_bodies(self):
        """Объединить пересекающиеся тела в одну замкнутую оболочку.

        Крыло входит в фюзеляж, ГО пересекается с элеватором, киль стоит
        на фюзеляже. Пока тела лежат рядом как есть, внутри модели
        остаются внутренние стенки: в 3D они просвечивают сквозь обшивку,
        а в экспортированном STL детали пересекаются насквозь.

        Булево объединение разрезает поверхности по линиям пересечения и
        отбрасывает то, что оказалось внутри другого тела.

        Список компонентов не меняется — объединение нужно для просмотра
        и экспорта. На расчётную сетку это не влияет: сетка и так
        строится по объединённой поверхности (mesh/bodyfit_tetgen.py),
        поэтому повторное нажатие просто возвращает раздельный вид.
        """
        self.hide_gizmo()
        # Повторное нажатие — вернуть раздельный вид.
        if self.unified_actor is not None:
            try:
                self.plotter.remove_actor(self.unified_actor)
            except Exception:
                pass
            self.unified_actor = None
            self.unified_mesh = None
            for b in self.bodies:
                if b.get("actor") and b.get("visible", True):
                    try:
                        b["actor"].SetVisibility(not b.get("scene_hidden", False))
                    except Exception:
                        pass
            try:
                self.plotter.render()
            except Exception:
                pass
            self.log_text.append("Тела снова показаны раздельно.")
            return

        meshes = [b["mesh"] for b in self.bodies
                  if b.get("mesh") is not None and b.get("visible", True)]
        if len(meshes) < 2:
            self.log_text.append(
                "Внимание: для объединения нужно хотя бы два видимых тела.")
            return

        try:
            from geometry.solid_union import union_stats
        except Exception as e:
            self.log_text.append(
                f"Внимание: объединение недоступно ({type(e).__name__}: {e})")
            return

        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            st = union_stats(meshes, log=self.log_text.append)
        except Exception as e:
            QApplication.restoreOverrideCursor()
            self.log_text.append(
                f"Внимание: объединить тела не удалось "
                f"({type(e).__name__}: {e})")
            return
        QApplication.restoreOverrideCursor()

        merged = st.get("mesh")
        if merged is None:
            self.log_text.append(
                "Внимание: объединение не дало замкнутой поверхности. "
                "Проверьте, что каждое тело замкнуто — открытые оболочки "
                "(без заглушек на торцах) объединить нельзя.")
            return

        self.log_text.append(
            f"Готово: объединено тел: {st['n_bodies']}, "
            f"граней было {st['facets_in']}, стало {st['facets_out']}")
        if st["volume_in"] > 0:
            self.log_text.append(
                f"Объём тел по отдельности {st['volume_in']:.4f}, "
                f"после обрезки {st['volume_out']:.4f} — вырезано "
                f"{st['overlap']:.4f} пересечений")

        try:
            os.makedirs(WORK_DIR_BASE, exist_ok=True)
            self.unified_path = os.path.join(WORK_DIR_BASE,
                                             "unified_model.stl")
            merged.save(self.unified_path)
            self.log_text.append(
                f"Готово: объединённая модель сохранена: {self.unified_path}")
        except Exception as e:
            self.log_text.append(
                f"Внимание: не удалось сохранить unified_model.stl: {e}")

        for b in self.bodies:
            if b.get("actor"):
                try:
                    b["actor"].SetVisibility(False)
                except Exception:
                    pass
        try:
            self.unified_actor = self.plotter.add_mesh(
                merged, color="#2E5A78", opacity=0.95, show_edges=False)
            self.unified_mesh = merged
            self.plotter.render()
        except Exception as e:
            self.unified_actor = None
            self.log_text.append(
                f"Внимание: не удалось показать объединённую модель: {e}")
            for b in self.bodies:
                if b.get("actor") and b.get("visible", True):
                    try:
                        b["actor"].SetVisibility(not b.get("scene_hidden", False))
                    except Exception:
                        pass

    def remove_body(self):
        selected_ranges = self.bodies_table.selectedRanges()
        if not selected_ranges:
            return
        rows_to_delete = set()
        for r in selected_ranges:
            for row in range(r.topRow(), r.bottomRow() + 1):
                rows_to_delete.add(row)
        for row in sorted(list(rows_to_delete), reverse=True):
            if 0 <= row < len(self.bodies):
                body = self.bodies.pop(row)
                if body.get("actor"):
                    try:
                        self.plotter.remove_actor(body["actor"])
                    except Exception:
                        pass
        self.current_selected_body_index = -1
        self.update_bodies_table()
        self.plotter.render()
        self.invalidate_mesh("удалены компоненты")

    def simplify_geometry_dialog(self):
        """Ползунок целевого числа полигонов выбранного компонента.

        Влево от текущего — прореживание (decimate), вправо —
        уплотнение (subdivide). Живой пересчёт показывает, сколько
        граней получится. Замечание пользователя: официальные геометрии
        слишком крупные, а кнопки «грубо/средне» не дают выбора.
        """
        idx = self.bodies_table.currentRow()
        if idx < 0 or idx >= len(self.bodies):
            QMessageBox.warning(self, "Упрощение",
                                "Выберите компонент в таблице выше.")
            return
        body = self.bodies[idx]
        n0 = int(body["mesh"].n_cells)
        from PyQt5.QtWidgets import (QDialog, QDialogButtonBox, QHBoxLayout,
                                     QLabel, QSlider, QVBoxLayout)
        dlg = QDialog(self)
        dlg.setWindowTitle("Полигонов в «%s»" % body.get("name", "компонент"))
        dlg.setMinimumWidth(460)
        lay = QVBoxLayout(dlg)
        info = QLabel("Сейчас граней: %d" % n0)
        lay.addWidget(info)
        slider = QSlider(Qt.Horizontal)
        # 20% … 400% от текущего числа граней (шаг 5%)
        slider.setRange(20, 400)
        slider.setValue(100)
        lay.addWidget(slider)
        est = QLabel()
        lay.addWidget(est)
        hint = QLabel("Модель в окне обновляется на ходу — двигайте "
                      "ползунок и смотрите на компонент. «Сброс» вернёт "
                      "как было.")
        hint.setWordWrap(True)
        lay.addWidget(hint)

        # --- Живой предпросмотр: пересчёт поверхности с дебаунсом ----
        original_mesh = body["mesh"]
        original_path = body.get("path")
        original_actor = body.get("actor")
        preview = {"mesh": None, "target": None}
        timer = QTimer(dlg)
        timer.setSingleShot(True)

        def _make_preview(target):
            try:
                simplified = self._simplify_preview(original_mesh, target)
            except Exception as e:
                est.setText("Предпросмотр не удался: %s" % e)
                return
            preview["mesh"] = simplified
            preview["target"] = target
            body["mesh"] = simplified
            if body.get("actor"):
                try:
                    self.plotter.remove_actor(body["actor"])
                except Exception:
                    pass
                body["actor"] = self.plotter.add_mesh(
                    simplified, color=body.get("color", "white"),
                    opacity=0.6, show_edges=self.model_edges)
                if body.get("scene_hidden"):
                    body["actor"].SetVisibility(False)
                self.plotter.render()

        def _update():
            frac = slider.value() / 100.0
            target = max(int(n0 * frac), 8)
            est.setText("Целевое число граней: ≈ %d (%d%% от текущего)%s"
                        % (target, slider.value(),
                           "  (посчитано: %d)" % preview["mesh"].n_cells
                           if preview["mesh"] is not None
                           and preview["target"] == target else ""))
            timer.start(300)          # дебаунс: не пересчитывать на каждый тик
        timer.timeout.connect(lambda: _make_preview(
            max(int(n0 * slider.value() / 100.0), 8)))
        slider.valueChanged.connect(_update)
        _update()
        _make_preview(max(int(n0 * slider.value() / 100.0), 8))

        btns = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        reset_btn = btns.addButton("Сброс", QDialogButtonBox.ResetRole)
        # БАГФИКС: раньше кнопки не подключались к accept/reject —
        # «ОК» не закрывал диалог и применение не срабатывало.
        btns.accepted.connect(dlg.accept)
        btns.rejected.connect(dlg.reject)

        def _restore(_=None):
            body["mesh"] = original_mesh
            if original_path:
                body["path"] = original_path
            if body.get("actor"):
                try:
                    self.plotter.remove_actor(body["actor"])
                except Exception:
                    pass
            body["actor"] = original_actor
            if original_actor is not None:
                original_actor.SetVisibility(
                    not body.get("scene_hidden", False))
                self.plotter.render()
            preview["mesh"] = None

        def _on_reset():
            slider.setValue(100)
            _restore()
            info.setText("Сейчас граней: %d" % int(original_mesh.n_cells))
        if reset_btn is not None:
            reset_btn.clicked.connect(_on_reset)
        lay.addWidget(btns)
        accepted = False
        try:
            accepted = dlg.exec_() == QDialog.Accepted
        finally:
            if not accepted:
                _restore()
            else:
                preview["mesh"] = None     # актёра уже не трогаем
        if not accepted:
            return
        target = max(int(n0 * slider.value() / 100.0), 8)
        if preview["mesh"] is None or preview["target"] != target:
            self._simplify_to(body, target)
        else:
            # Предпросмотр уже посчитал нужную поверхность — фиксируем её
            # (сохранение STL, инвалидация сетки) без повторного расчёта.
            self._simplify_finalize(body, preview["mesh"])

    def _simplify_preview(self, mesh, target):
        """Считает поверхность с ~target гранями (без записи и лога).

        Меньше — pyvista.decimate (сохраняет топологию), больше —
        trimesh.remesh.subdivide_to_size (дробит рёбра длиннее порога).
        Используется живым предпросмотром диалога упрощения и самим
        применением.
        """
        n0 = int(mesh.n_cells)
        if target < n0:
            reduction = max(0.0, min(0.99, 1.0 - target / float(n0)))
            simplified = decimate_keep_topology(mesh, reduction)
            if simplified.n_cells > 10:
                simplified = simplified.smooth(n_iter=3,
                                               relaxation_factor=0.05)
        else:
            import trimesh
            faces = np.asarray(mesh.faces).reshape(-1, 4)[:, 1:]
            tm = trimesh.Trimesh(
                vertices=np.asarray(mesh.points, dtype=float),
                faces=np.asarray(faces, dtype=np.int64),
                process=False)
            factor = target / float(max(n0, 1))
            edges = tm.edges_unique_length
            max_edge = float(np.median(edges)) / max(np.sqrt(factor), 1e-3)
            v, f = trimesh.remesh.subdivide_to_size(
                tm.vertices, tm.faces, max_edge=max_edge, max_iter=12)
            simplified = pv.PolyData(np.asarray(v, dtype=float),
                                     np.hstack([np.full((len(f), 1), 3),
                                                np.asarray(f, np.int64)]))
        simplified.clean(tolerance=1e-7)
        return simplified

    def _simplify_finalize(self, body, simplified):
        """Фиксирует посчитанную поверхность: STL, актёр, инвалидация."""
        mesh = body["mesh"]
        n0 = int(mesh.n_cells)
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            if simplified.n_cells != n0:
                self.log_text.append(
                    "Готово: «%s»: %d → %d граней" % (body.get("name", ""), n0,
                                                      simplified.n_cells))
            _open = getattr(simplified, "n_open_edges", 0)
            if _open:
                self.log_text.append(
                    "Внимание: после операции %d незакрытых рёбер — "
                    "проверьте перед объединением тел." % _open)
            if body.get("actor"):
                self.plotter.remove_actor(body["actor"])
            body["mesh"] = simplified
            body["path"] = os.path.join(
                WORK_DIR_BASE, "_body_%s_%s_remesh.stl"
                % (body.get("id", "x"), body.get("role", "body")))
            os.makedirs(WORK_DIR_BASE, exist_ok=True)
            simplified.save(body["path"])
            body.pop("pose", None)
            body["actor"] = self.plotter.add_mesh(
                simplified, color=body.get("color", "white"), opacity=0.6,
                show_edges=self.model_edges)
            if body.get("scene_hidden"):
                body["actor"].SetVisibility(False)
            self.plotter.render()
            materials.refresh(self)
            self.invalidate_mesh("геометрия упрощена")
        except Exception as e:
            self.log_text.append("Внимание: упрощение не удалось: %s" % e)
        finally:
            QApplication.restoreOverrideCursor()

    def _simplify_to(self, body, target):
        """Приводит поверхность компонента к ~target граням и фиксирует.

        Незакрытые рёбра печатаются в лог, чтобы пользователь знал о
        риске перед объединением тел.
        """
        try:
            simplified = self._simplify_preview(body["mesh"], target)
        except Exception as e:
            self.log_text.append("Внимание: упрощение не удалось: %s" % e)
            return
        self._simplify_finalize(body, simplified)

    def simplify_geometry(self, level="medium"):
        idx = self.bodies_table.currentRow()
        if idx < 0 or idx >= len(self.bodies):
            QMessageBox.warning(self, "Ошибка", "Выберите компонент в таблице для упрощения.")
            return
        body = self.bodies[idx]
        mesh = body["mesh"]
        original_count = mesh.n_cells
        self.log_text.append(f"Упрощение '{body['name']}' ({original_count} граней)...")
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            if level == "simple":
                simplified = mesh.decimate(target_reduction=0.95)
                if simplified.n_points > 10:
                    simplified = simplified.smooth(n_iter=5, relaxation_factor=0.1)
            else:
                simplified = mesh.decimate(target_reduction=0.70)
                if simplified.n_points > 10:
                    simplified = simplified.smooth(n_iter=3, relaxation_factor=0.05)
            self.log_text.append(f"  Готово: {original_count} → {simplified.n_cells} граней")
            if simplified.n_cells == 0:
                self.log_text.append("  Ошибка: После упрощения 0 граней")
                return
            if body.get("actor"):
                self.plotter.remove_actor(body["actor"])
            body["mesh"] = simplified
            body["path"] = os.path.join(
                WORK_DIR_BASE, f"_body_{body['id']}_{body['role']}_simplified.stl")
            os.makedirs(WORK_DIR_BASE, exist_ok=True)
            simplified.save(body["path"])
            body.pop("pose",None)
            body["actor"] = self.plotter.add_mesh(
                simplified, color=body["color"], opacity=0.6, show_edges=self.model_edges)
            if body.get("scene_hidden"):
                body["actor"].SetVisibility(False)
            self.plotter.render()
            materials.refresh(self)
            self.invalidate_mesh("геометрия упрощена")
        except Exception as e:
            self.log_text.append(f"  Ошибка упрощения: {e}")
        QApplication.restoreOverrideCursor()

    # =============================================================
    # ПРИМИТИВЫ
    # =============================================================
    def _create_primitive(self, shape_type):
        dialog = QDialog(self)
        dialog.setWindowTitle(f"Создать: {shape_type}")
        dialog.setMinimumWidth(350)
        form = QFormLayout(dialog)
        param_widgets = {}
        if shape_type == "Куб":
            lx = QDoubleSpinBox(); lx.setRange(0.01, 100); lx.setValue(2.0); lx.setSuffix(" м")
            ly = QDoubleSpinBox(); ly.setRange(0.01, 100); ly.setValue(1.0); ly.setSuffix(" м")
            lz = QDoubleSpinBox(); lz.setRange(0.01, 100); lz.setValue(0.5); lz.setSuffix(" м")
            form.addRow("Длина X:", lx); param_widgets['lx'] = lx
            form.addRow("Ширина Y:", ly); param_widgets['ly'] = ly
            form.addRow("Высота Z:", lz); param_widgets['lz'] = lz
        elif shape_type == "Цилиндр":
            r = QDoubleSpinBox(); r.setRange(0.01, 50); r.setValue(0.5); r.setSuffix(" м")
            h = QDoubleSpinBox(); h.setRange(0.01, 100); h.setValue(3.0); h.setSuffix(" м")
            form.addRow("Радиус:", r); param_widgets['radius'] = r
            form.addRow("Высота:", h); param_widgets['height'] = h
        else:
            r = QDoubleSpinBox(); r.setRange(0.01, 100); r.setValue(1.0); r.setSuffix(" м")
            form.addRow("Радиус:", r); param_widgets['radius'] = r
        pos_x = QDoubleSpinBox(); pos_x.setRange(-50, 50); pos_x.setValue(0); pos_x.setSuffix(" м")
        pos_y = QDoubleSpinBox(); pos_y.setRange(-50, 50); pos_y.setValue(0); pos_y.setSuffix(" м")
        pos_z = QDoubleSpinBox(); pos_z.setRange(-50, 50); pos_z.setValue(0); pos_z.setSuffix(" м")
        form.addRow("X:", pos_x)
        form.addRow("Y:", pos_y)
        form.addRow("Z:", pos_z)
        role_combo = QComboBox()
        for k, v in ROLES.items():
            role_combo.addItem(v, k)
        form.addRow("Роль:", role_combo)
        btns = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        btns.accepted.connect(dialog.accept)
        btns.rejected.connect(dialog.reject)
        form.addRow(btns)
        if dialog.exec_() != QDialog.Accepted:
            return
        params = {k: w.value() for k, w in param_widgets.items()}
        pos = [pos_x.value(), pos_y.value(), pos_z.value()]
        try:
            mesh = create_primitive(shape_type, params, pos)
        except Exception as e:
            self.log_text.append(f"Ошибка создания примитива: {e}")
            return
        os.makedirs(WORK_DIR_BASE, exist_ok=True)
        prim_id = self.next_body_id
        prim_path = os.path.join(WORK_DIR_BASE, f"_primitive_{prim_id}.stl")
        mesh.save(prim_path)
        role = role_combo.currentData()
        color = ROLE_COLORS.get(role, ROLE_COLORS["other"])
        actor = self.plotter.add_mesh(mesh, color=color, opacity=0.6, show_edges=self.model_edges)
        self.bodies.append({
            "id": prim_id, "name": f"{shape_type}_{prim_id}", "path": prim_path,
            "role": role, "visible": True, "color": color, "mesh": mesh, "actor": actor,
        })
        self.next_body_id += 1
        self.update_bodies_table()
        # КАМЕРУ НЕ СБРАСЫВАЕМ
        self.log_text.append(f"Готово: Примитив '{shape_type}' создан ({role})")

    # =============================================================
    # ГЕНЕРАЦИЯ ГЕОМЕТРИИ
    # =============================================================
    def generate_fuselage(self):
        try:
            self.log_text.append("Генерация фюзеляжа...")
            QApplication.setOverrideCursor(Qt.WaitCursor)
            L = self.f_length.value()
            D = self.f_diameter.value()
            nose_ratio = self.f_nose_ratio.value()
            tail_ratio = self.f_tail_ratio.value()
            pos_x = self.f_pos_x.value()
            pos_y = self.f_pos_y.value()
            pos_z = self.f_pos_z.value()
            radius_max = D / 2.0
            nose_len = L * nose_ratio
            tail_len = L * tail_ratio
            n_rings = 28
            n_points = 48
            points = []
            faces = []
            rings = []
            for i in range(1, n_rings):
                t_global = i / n_rings
                x_local = -L / 2.0 + L * t_global
                x_from_nose = x_local + L / 2.0
                x_to_tail = L / 2.0 - x_local
                if x_from_nose < nose_len:
                    t = x_from_nose / nose_len
                    r = radius_max * math.sin(math.pi * t / 2.0)
                elif x_to_tail < tail_len:
                    t = x_to_tail / tail_len
                    r = radius_max * math.sin(math.pi * t / 2.0)
                else:
                    r = radius_max
                if r < 1e-6:
                    continue
                ring = []
                for j in range(n_points):
                    theta = 2.0 * math.pi * j / n_points
                    y = pos_y + r * math.cos(theta)
                    z = pos_z + r * math.sin(theta)
                    ring.append(len(points))
                    points.append([pos_x + x_local, y, z])
                rings.append(ring)
            nose_tip_idx = len(points)
            points.append([pos_x - L / 2.0, pos_y, pos_z])
            tail_tip_idx = len(points)
            points.append([pos_x + L / 2.0, pos_y, pos_z])
            first_ring = rings[0]
            for j in range(n_points):
                faces.append([3, nose_tip_idx, first_ring[(j + 1) % n_points], first_ring[j]])
            for k in range(len(rings) - 1):
                r1, r2 = rings[k], rings[k + 1]
                for j in range(n_points):
                    faces.append([4, r1[j], r1[(j + 1) % n_points],
                                  r2[(j + 1) % n_points], r2[j]])
            last_ring = rings[-1]
            for j in range(n_points):
                faces.append([3, last_ring[j], last_ring[(j + 1) % n_points], tail_tip_idx])
            flat_faces = [v for f in faces for v in f]
            fuselage_mesh = pv.PolyData(np.array(points),
                                        np.array(flat_faces)).triangulate().clean(tolerance=1e-6)
            fuselage_mesh.compute_normals(auto_orient_normals=True, inplace=True)
            os.makedirs(WORK_DIR_BASE, exist_ok=True)
            path = os.path.join(WORK_DIR_BASE, "generated_fuselage.stl")
            fuselage_mesh.save(path)
            self.hide_gizmo()
            for b in self.bodies:
                if b.get("generated_fuselage") and b.get("actor"):
                    self.plotter.remove_actor(b["actor"])
            self.bodies = [b for b in self.bodies if not b.get("generated_fuselage")]
            self.fuselage_signature = tuple(f.value() for f in self.fuselage_fields)
            color = ROLE_COLORS["fuselage"]
            actor = self.plotter.add_mesh(fuselage_mesh, color=color, opacity=0.8,
                                          show_edges=self.model_edges)
            self.bodies.append({
                "id": self.next_body_id, "name": "generated_fuselage.stl",
                "path": path, "role": "fuselage", "visible": True, "generated_fuselage": True,
                "color": color, "mesh": fuselage_mesh, "actor": actor,
            })
            self.next_body_id += 1
            self.update_bodies_table()
            self.plotter.render()
            self.log_text.append(f"Готово: Фюзеляж: L={L:.2f} м, D={D:.2f} м")
            self.invalidate_mesh("сгенерирован новый фюзеляж")
            self.update_flow_arrow()
            workspace.fit_model(self)
            self.statusBar().showMessage(tr("Фюзеляж готов. Откройте крыло для автоподбора."),6000)
        except Exception as e:
            self.log_text.append(f"Ошибка генерации фюзеляжа: {e}")
        QApplication.restoreOverrideCursor()

    def _generate_current_wing(self):
        if self.generate_wing_mesh_parametric(
                self.w_span.value(), self.w_chord_root.value(), self.w_chord_tip.value()):
            workspace.fit_model(self)
            return True
        return False

    def generate_wing_mesh_parametric(self, span, chord_root, chord_tip,
                                      silent=False, flap_deflection=0.0):
        try:
            old_materials = {b["role"]: b.get("material") for b in self.bodies if b.get("wing_generated")}
            span, chord_root, chord_tip, pos_x, pos_y, pos_z = \
                self._resolve_wing_params_from_box(span, chord_root, chord_tip)
            kink_pos_ratio = self.w_kink_pos.value() if self.chk_kink.isChecked() else None
            chord_kink = self.w_chord_kink.value() if self.chk_kink.isChecked() else None
            sweep_outer_deg = self.w_sweep_outer.value() if self.chk_kink.isChecked() else None
            if self.flap_enabled.isChecked():
                from geometry.flap_system import generate_split_wing
                if self.slat_enabled.isChecked():
                    raise ValueError("Одновременный параметрический разрез под закрылок и предкрылок пока не поддерживается. Отключите предкрылок.")
                wing_mesh, flap_parts = generate_split_wing(
                    span, chord_root, chord_tip, self.w_sweep.value(),
                    self.w_twist.value(), self.w_naca.text(), pos_x, pos_y, pos_z,
                    end=self.flap_span_ratio.value(),
                    flap_chord=self.flap_chord_ratio.value(),
                    gap=self.flap_gap.value(), radius=self.flap_radius.value(),
                    min_te=self.w_te_min.value(),
                    deflection=self.flap_deflection.value(),
                    slide=self.flap_slide.value() if self.flap_kind.currentData() == "slotted" else 0,
                    kind=self.flap_kind.currentData(),
                    hinge_depth=self.flap_hinge_depth.value(),
                    kink=kink_pos_ratio, kink_chord=chord_kink,
                    sweep_outer=sweep_outer_deg)
                from geometry.solid_union import union_to_polydata
                flaps_mesh = union_to_polydata(flap_parts, log=lambda *_: None)
                if flaps_mesh is None or flaps_mesh.n_open_edges:
                    raise ValueError("Не удалось собрать замкнутые закрылки")
                sweep_offset = span/2 * math.tan(math.radians(self.w_sweep.value()))
            else:
                wing_mesh, sweep_offset = generate_wing_mesh(
                    span=span, chord_root=chord_root, chord_tip=chord_tip,
                    sweep_deg=self.w_sweep.value(), twist_deg=self.w_twist.value(),
                    naca_code=self.w_naca.text(), pos_x=pos_x, pos_y=pos_y, pos_z=pos_z,
                    kink_pos_ratio=kink_pos_ratio, chord_kink=chord_kink,
                    sweep_outer_deg=sweep_outer_deg, min_te_thickness=self.w_te_min.value())
            # Генерация/проверка новых тел закончена. Старые удаляем лишь
            # после успешной проверки, чтобы ошибка зазора не уничтожила проект.
            for b in self.bodies:
                if b["role"] in ("wing", "flap", "slat") and b.get("actor"):
                    self.plotter.remove_actor(b["actor"])
            self.bodies = [b for b in self.bodies
                           if b["role"] not in ("wing", "flap", "slat")]
            os.makedirs(WORK_DIR_BASE, exist_ok=True)
            wing_path = os.path.join(WORK_DIR_BASE, "generated_wing.stl")
            wing_mesh.save(wing_path)
            color = ROLE_COLORS["wing"]
            actor = self.plotter.add_mesh(wing_mesh, color=color, opacity=0.9,
                                          show_edges=self.model_edges)
            self.bodies.append({
                "id": self.next_body_id, "name": "generated_wing.stl",
                "path": wing_path, "role": "wing", "visible": True,
                "wing_generated": True, "material": old_materials.get("wing"),
                "color": color, "mesh": wing_mesh, "actor": actor,
            })
            self.next_body_id += 1
            if self.flap_enabled.isChecked():
                flaps_path = os.path.join(WORK_DIR_BASE, "generated_flaps.stl")
                flaps_mesh.save(flaps_path)
                flap_color = ROLE_COLORS["flap"]
                flap_actor = self.plotter.add_mesh(
                    flaps_mesh, color=flap_color, opacity=0.9, show_edges=self.model_edges)
                self.bodies.append({
                    "id": self.next_body_id, "name": "generated_flaps.stl",
                    "path": flaps_path, "role": "flap", "visible": True,
                    "wing_generated": True, "material": old_materials.get("flap"),
                    "color": flap_color, "mesh": flaps_mesh, "actor": flap_actor,
                })
                self.next_body_id += 1
            if self.slat_enabled.isChecked():
                slats_mesh = generate_slats_mesh(
                    span=span, chord_root=chord_root, chord_tip=chord_tip,
                    slat_deflection=self.slat_deflection.value(),
                    slat_span_ratio=self.slat_span_ratio.value(),
                    slat_chord_ratio=self.slat_chord_ratio.value(),
                    pos_x=pos_x, pos_y=pos_y, pos_z=pos_z,
                    sweep_offset=sweep_offset, slide_ratio=self.slat_slide.value())
                if slats_mesh is not None:
                    slats_path = os.path.join(WORK_DIR_BASE, "generated_slats.stl")
                    slats_mesh.save(slats_path)
                    slat_color = ROLE_COLORS["slat"]
                    slat_actor = self.plotter.add_mesh(
                        slats_mesh, color=slat_color, opacity=0.9, show_edges=self.model_edges)
                    self.bodies.append({
                        "id": self.next_body_id, "name": "generated_slats.stl",
                        "path": slats_path, "role": "slat", "visible": True,
                        "wing_generated": True, "material": old_materials.get("slat"),
                        "color": slat_color, "mesh": slats_mesh, "actor": slat_actor,
                    })
                    self.next_body_id += 1
            self.update_bodies_table()
            # КАМЕРУ НЕ СБРАСЫВАЕМ
            self.plotter.render()
            record_id = len(self.generation_history) + 1
            last_k = 0.0
            if self.all_results:
                last_res = self.all_results[-1]
                cl = last_res.get("cl", 0.0)
                cd = last_res.get("cd", 0.0)
                if cd > 0.0001:
                    last_k = cl / cd
            self.generation_history.append({
                "id": record_id, "span": span, "chord_root": chord_root,
                "chord_tip": chord_tip, "sweep": self.w_sweep.value(),
                "twist": self.w_twist.value(), "k": last_k,
            })
            if hasattr(self, "update_history_table"):
                self.update_history_table()
            if not silent:
                self.log_text.append(
                    f"Готово: Крыло сгенерировано! (размах {span:.2f}м, хорда {chord_root:.2f}м)")
                if self.flap_enabled.isChecked():
                    self.log_text.append("Сгенерированы механизированные закрылки.")
                self.invalidate_mesh("сгенерировано новое крыло")
                self.wing_feedback.setText(tr("Крыло создано. Размах") + f" {span:.2f} {tr('м')}")
            return True
        except Exception as e:
            self.log_text.append(f"Ошибка генерации крыла: {e}")
            if silent:
                raise
            self.wing_feedback.setText(str(e))
            self.statusBar().showMessage(str(e), 12000)
            QTimer.singleShot(0, lambda: self._settings_scroll.ensureWidgetVisible(
                self.wing_feedback) if self.wing_feedback.isVisible() else None)
            return False

    def generate_horizontal_stabilizer(self):
        try:
            fuselage = self._get_fuselage_body()
            if fuselage and self.hs_auto.isChecked():
                bounds = fuselage["mesh"].bounds
                length = bounds[1] - bounds[0]
                self.hs_pos_x.setValue(bounds[1] - length * 0.15)
                self.hs_pos_z.setValue((bounds[4] + bounds[5]) * 0.5)
                self.hs_span.setValue(max(1.5, length * 0.35))
                self.hs_chord.setValue(max(0.3, length * 0.10))
                self.log_text.append("ГО автоподстроено по фюзеляжу")
            for b in self.bodies:
                if b["role"] in ("h_stab", "elevator") and b.get("actor"):
                    self.plotter.remove_actor(b["actor"])
            self.bodies = [b for b in self.bodies
                           if b["role"] not in ("h_stab", "elevator")]
            span = self.hs_span.value()
            chord = self.hs_chord.value()
            sweep = self.hs_sweep.value()
            pos_x = self.hs_pos_x.value()
            pos_z = self.hs_pos_z.value()
            elev_deflection = self.elev_deflection.value()
            half_span = span / 2.0
            sweep_offset = half_span * math.tan(math.radians(sweep))
            rx, rz = generate_naca4_section(chord * 0.70, "0012", twist=0.0)
            tx, tz = generate_naca4_section(chord * 0.5 * 0.70, "0012", twist=0.0)
            n = len(rx)
            points = []
            for i in range(n):
                points.append([tx[i] + sweep_offset + pos_x, -half_span, tz[i] + pos_z])
            for i in range(n):
                points.append([rx[i] + pos_x, 0.0, rz[i] + pos_z])
            for i in range(n):
                points.append([tx[i] + sweep_offset + pos_x, +half_span, tz[i] + pos_z])
            faces = []
            for i in range(n - 1):
                faces.append([4, i, i + 1, n + i + 1, n + i])
            faces.append([4, n - 1, 0, n, 2 * n - 1])
            for i in range(n - 1):
                faces.append([4, n + i, n + i + 1, 2 * n + i + 1, 2 * n + i])
            faces.append([4, 2 * n - 1, n, 2 * n, 3 * n - 1])
            left_c = len(points)
            points.append(self._compute_centroid(points, 0, n))
            faces.extend(self._create_triangular_cap_faces(0, n, center_idx=left_c))
            right_c = len(points)
            points.append(self._compute_centroid(points, 2 * n, n))
            faces.extend(self._create_triangular_cap_faces(2 * n, n, center_idx=right_c))
            flat_faces = [v for f in faces for v in f]
            hs_mesh = pv.PolyData(np.array(points),
                                  np.array(flat_faces)).triangulate().clean(tolerance=1e-6)
            hs_mesh.compute_normals(auto_orient_normals=True, inplace=True)
            os.makedirs(WORK_DIR_BASE, exist_ok=True)
            path = os.path.join(WORK_DIR_BASE, "h_stabilizer.stl")
            hs_mesh.save(path)
            actor = self.plotter.add_mesh(hs_mesh, color=ROLE_COLORS["h_stab"],
                                          opacity=0.9, show_edges=self.model_edges)
            self.bodies.append({
                "id": self.next_body_id, "name": "h_stabilizer.stl", "path": path,
                "role": "h_stab", "visible": True, "color": ROLE_COLORS["h_stab"],
                "mesh": hs_mesh, "actor": actor,
            })
            self.next_body_id += 1
            rx_el, rz_el = generate_naca4_section(chord * 0.30, "0012",
                                                  twist=elev_deflection)
            tx_el, tz_el = generate_naca4_section(chord * 0.5 * 0.30, "0012",
                                                  twist=elev_deflection)
            hinge_root_x = pos_x + chord * 0.70
            hinge_tip_x = pos_x + sweep_offset + chord * 0.5 * 0.70
            el_points = []
            for i in range(n):
                el_points.append([tx_el[i] + hinge_tip_x, -half_span, tz_el[i] + pos_z])
            for i in range(n):
                el_points.append([rx_el[i] + hinge_root_x, 0.0, rz_el[i] + pos_z])
            for i in range(n):
                el_points.append([tx_el[i] + hinge_tip_x, +half_span, tz_el[i] + pos_z])
            el_faces = []
            for i in range(n - 1):
                el_faces.append([4, i, i + 1, n + i + 1, n + i])
            el_faces.append([4, n - 1, 0, n, 2 * n - 1])
            for i in range(n - 1):
                el_faces.append([4, n + i, n + i + 1, 2 * n + i + 1, 2 * n + i])
            el_faces.append([4, 2 * n - 1, n, 2 * n, 3 * n - 1])
            el_left_c = len(el_points)
            el_points.append(self._compute_centroid(el_points, 0, n))
            el_faces.extend(self._create_triangular_cap_faces(0, n, center_idx=el_left_c))
            el_right_c = len(el_points)
            el_points.append(self._compute_centroid(el_points, 2 * n, n))
            el_faces.extend(self._create_triangular_cap_faces(2 * n, n, center_idx=el_right_c))
            el_flat_faces = [v for f in el_faces for v in f]
            el_mesh = pv.PolyData(np.array(el_points),
                                  np.array(el_flat_faces)).triangulate().clean(tolerance=1e-6)
            el_mesh.compute_normals(auto_orient_normals=True, inplace=True)
            el_path = os.path.join(WORK_DIR_BASE, "elevator.stl")
            el_mesh.save(el_path)
            el_actor = self.plotter.add_mesh(el_mesh, color=ROLE_COLORS["elevator"],
                                             opacity=0.9, show_edges=self.model_edges)
            self.bodies.append({
                "id": self.next_body_id, "name": "elevator.stl", "path": el_path,
                "role": "elevator", "visible": True, "color": ROLE_COLORS["elevator"],
                "mesh": el_mesh, "actor": el_actor,
            })
            self.next_body_id += 1
            self.update_bodies_table()
            # Не вызываем plotter.render() здесь — пользователь останется
            # на своём ракурсе (ГО/ВО генерируется поверх уже видимой геометрии).
            self.log_text.append(
                f"Готово: ГО и руль высоты сгенерированы! Отклонение руля: {elev_deflection:.1f}°")
            self.invalidate_mesh("сгенерировано горизонтальное оперение")
        except Exception as e:
            self.log_text.append(f"Ошибка генерации ГО: {e}")

    def generate_vertical_stabilizer(self):
        try:
            fuselage = self._get_fuselage_body()
            if fuselage:
                bounds = fuselage["mesh"].bounds
                length = bounds[1] - bounds[0]
                self.vk_pos_x.setValue(bounds[1] - length * 0.12)
                self.vk_pos_z.setValue((bounds[4] + bounds[5]) * 0.5)
                self.vk_height.setValue(max(0.5, (bounds[5] - bounds[4]) * 1.0))
            for b in self.bodies:
                if b["role"] == "v_stab" and b.get("actor"):
                    self.plotter.remove_actor(b["actor"])
            self.bodies = [b for b in self.bodies if b["role"] != "v_stab"]
            height = self.vk_height.value()
            chord = self.vk_chord.value()
            sweep = self.vk_sweep.value()
            pos_x = self.vk_pos_x.value()
            pos_z = self.vk_pos_z.value()
            # Геометрия киля берётся из готового генератора, а не
            # собирается здесь заново. Инлайн-копия разошлась с ним: она
            # ставила толщину профиля в Z и оставляла Y обоих сечений
            # нулём, поэтому киль выходил плоским листом нулевого объёма
            # (габарит по Y ровно 0.0000, volume 0.0, 316 граней). Такое
            # тело в сетку не попадает вовсе — ни у одной ячейки фона центр
            # не оказывается внутри нулевой толщины, — а объединение тел
            # даёт открытую оболочку и обрывает телооблекающий путь.
            # Генератор уже покрыт тестами, дублировать его незачем.
            vk_mesh = generate_vertical_stabilizer_geometry(
                None, "NACA0012", height, chord, chord * 0.45, sweep,
                z_offset=pos_z)
            vk_mesh.translate([pos_x, 0.0, 0.0], inplace=True)
            vk_mesh.compute_normals(auto_orient_normals=True, inplace=True)
            os.makedirs(WORK_DIR_BASE, exist_ok=True)
            path = os.path.join(WORK_DIR_BASE, "v_stabilizer.stl")
            vk_mesh.save(path)
            actor = self.plotter.add_mesh(vk_mesh, color=ROLE_COLORS["v_stab"],
                                          opacity=0.9, show_edges=self.model_edges)
            self.bodies.append({
                "id": self.next_body_id, "name": "v_stabilizer.stl", "path": path,
                "role": "v_stab", "visible": True, "color": ROLE_COLORS["v_stab"],
                "mesh": vk_mesh, "actor": actor,
            })
            self.next_body_id += 1
            self.update_bodies_table()
            # Не вызываем plotter.render() — пользователь остаётся на своём ракурсе.
            self.log_text.append(f"Готово: ВО: H={height:.1f}м, chord={chord:.2f}м")
            self.invalidate_mesh("сгенерировано вертикальное оперение")
        except Exception as e:
            self.log_text.append(f"Ошибка генерации ВО: {e}")

    def export_component(self, role):
        comp = next((b for b in self.bodies if b["role"] == role), None)
        if not comp:
            QMessageBox.warning(self, "Ошибка",
                                f"Компонент '{ROLES.get(role, role)}' не найден.")
            return
        path, _ = QFileDialog.getSaveFileName(
            self, f"Экспорт {ROLES.get(role, role)}", f"{role}.stl", "STL (*.stl)")
        if path:
            comp["mesh"].save(path)
            self.log_text.append(f"Экспортировано: {path}")

    def export_fuselage(self):
        fuselage = self._get_fuselage_body()
        if not fuselage:
            QMessageBox.warning(self, "Ошибка", "Фюзеляж не найден.")
            return
        path, _ = QFileDialog.getSaveFileName(self, "Экспорт фюзеляжа",
                                              "fuselage.stl", "STL (*.stl)")
        if path:
            fuselage["mesh"].save(path)
            self.log_text.append(f"Фюзеляж экспортирован: {path}")

    def export_wing(self):
        wing = next((b for b in self.bodies if b["role"] == "wing"), None)
        if not wing:
            QMessageBox.warning(self, "Ошибка", "Крыло не найдено.")
            return
        path, _ = QFileDialog.getSaveFileName(self, "Экспорт крыла", "wing.stl",
                                              "STL (*.stl)")
        if path:
            wing["mesh"].save(path)
            self.log_text.append(f"Крыло экспортировано: {path}")

    def generate_full_aircraft(self):
        try:
            self.log_text.append("Генерация полного самолёта...")
            if not self._get_fuselage_body():
                self.generate_fuselage()
            self.fill_wing_box_from_fuselage()
            self.preview_wing_box()
            if not self.auto_suggest_wing_params():
                return
            # ГО подстраивается по фюзеляжу всегда, а не только когда
            # включён чекбокс «Автоподбор по фюзеляжу». Без этого
            # hs_pos_x остаётся заводским (6.5 м), а фюзеляж длиной 8 м
            # кончается на x=+4: замер на сгенерированном самолёте дал ГО
            # на x от 6.50 до 7.18 и руль высоты до 7.30, то есть между
            # хвостом и оперением 2.5 м воздуха. Такое оперение не
            # работает — оно висит в следе за фюзеляжем, не будучи к нему
            # присоединённым, и момент тангажа считается от тела, которого
            # рядом нет. Для кнопки «Полный самолёт» связность обязательна.
            _hs_was_auto = self.hs_auto.isChecked()
            self.hs_auto.setChecked(True)
            self.generate_horizontal_stabilizer()
            if not _hs_was_auto:
                self.hs_auto.setChecked(False)
            self.generate_vertical_stabilizer()
            workspace.fit_model(self)
            self.log_text.append("Готово: Полный самолёт сгенерирован!")
        except Exception as e:
            self.log_text.append(f"Ошибка генерации самолёта: {e}")

    def auto_suggest_wing_params(self):
        fuselage = self._get_fuselage_body()
        if fuselage is None:
            QMessageBox.warning(self, "Нет фюзеляжа",
                                "Сначала загрузите или сгенерируйте фюзеляж.")
            return
        bounds = fuselage["mesh"].bounds
        length = bounds[1] - bounds[0]
        span = max(length * 1.2, 6.0)
        chord_root = length * 0.18
        chord_tip = chord_root * 0.5
        self.w_span.setValue(span)
        self.w_chord_root.setValue(chord_root)
        self.w_chord_tip.setValue(chord_tip)
        self.w_sweep.setValue(8.0)
        self.w_twist.setValue(2.0)
        self.w_pos_x.setValue(bounds[0] + length * 0.4)
        self.w_pos_y.setValue(0.0)
        self.w_pos_z.setValue((bounds[4] + bounds[5]) / 2.0)
        self.log_text.append(f"Автоподбор крыла: размах {span:.2f} м, "
                             f"корень {chord_root:.2f} м")
        return self._generate_current_wing()

    def heal_selected_stl(self):
        idx = self.bodies_table.currentRow()
        if idx < 0 or idx >= len(self.bodies):
            return
        body = self.bodies[idx]
        def log(msg):
            self.log_text.append(msg)
        log(f"\nЛечение: {body['name']}")
        QApplication.setOverrideCursor(Qt.WaitCursor)
        ok, msg, healed_path = heal_stl_mesh(body["path"], log_callback=log,
                                             work_dir=WORK_DIR_BASE)
        QApplication.restoreOverrideCursor()
        if ok and healed_path and os.path.exists(healed_path):
            try:
                new_mesh = pv.read(healed_path)
                if body.get("actor"):
                    self.plotter.remove_actor(body["actor"])
                body["actor"] = self.plotter.add_mesh(
                    new_mesh, color=body["color"], opacity=0.8, show_edges=self.model_edges)
                if body.get("scene_hidden"):
                    body["actor"].SetVisibility(False)
                body["mesh"] = new_mesh
                body["path"] = healed_path
                body.pop("pose",None)
                self.plotter.render()
            except Exception as e:
                log(f"Внимание: Не удалось обновить сцену: {e}")
        report = f"=== ОТЧЁТ О ЛЕЧЕНИИ ===\n\nФайл: {body['name']}\n{msg}"
        if ok and healed_path and os.path.exists(healed_path):
            nm = pv.read(healed_path)
            report += (f"\n\nПосле лечения:\n  Вершин: {nm.n_points}\n"
                       f"  Граней: {nm.n_cells}\n  Открытых рёбер: {nm.n_open_edges}")
        dlg = HealReportDialog("Отчёт о лечении STL", report, self)
        dlg.exec_()
        log("Готово")

    # =============================================================
    # ПРОВЕРКА СЕТКИ
    # =============================================================
    def _validate_mesh_file(self):
        if not os.path.exists(MESH_FILE):
            return False, "Файл mesh.su2 не найден."
        try:
            size = os.path.getsize(MESH_FILE)
            if size < 5000:
                return False, f"mesh.su2 слишком маленький ({size} байт)."
        except Exception as e:
            return False, f"Не удалось проверить размер mesh.su2: {e}"
        try:
            with open(MESH_FILE, "r", encoding="ascii", errors="ignore") as f:
                lines = [line.strip() for line in f if line.strip()]
        except Exception as e:
            return False, f"Не удалось прочитать mesh.su2: {e}"
        airfoil_elems = None
        farfield_elems = None
        symmetry = {}
        for i, line in enumerate(lines):
            if line.startswith("MARKER_TAG="):
                tag = line.split("=", 1)[1].strip()
                if i + 1 < len(lines) and lines[i + 1].startswith("MARKER_ELEMS="):
                    try:
                        elems = int(lines[i + 1].split("=", 1)[1].strip())
                    except Exception:
                        elems = 0
                    if tag == "airfoil":
                        airfoil_elems = elems
                    elif tag == "farfield":
                        farfield_elems = elems
                    elif tag.startswith("symmetry_"):
                        symmetry[tag] = elems
        planes = self.get_symmetry_planes()
        expected = {"symmetry_"+spec.split(":")[0] for spec in planes}
        if set(symmetry) != expected or any(n <= 0 for n in symmetry.values()):
            return False, ("Границы симметрии не соответствуют модели. Ожидались: "
                           + (", ".join(sorted(expected)) or "полная область")
                           + ". В сетке: " + (str(symmetry) if symmetry else "нет симметрии")
                           + ". Постройте сетку заново.")
        if planes:
            # A tag alone does not prove that the file is a half-domain.
            try:
                i = next(i for i, line in enumerate(lines) if line.startswith("NPOIN="))
                count = int(lines[i].split("=")[1].split()[0])
                for spec in planes:
                    axis, _, value = spec.partition(":")
                    coord = MainWindow._SYM_VIEW_AXIS[axis]
                    col = "xyz".index(coord)
                    cut = float(value or 0)
                    positions = np.fromiter((float(lines[j].split()[col])
                                             for j in range(i+1, i+1+count)), float, count=count)
                    tol = max(1e-9, 1e-7 * float(np.ptp(positions)))
                    if (not np.isfinite(positions).all() or abs(positions.min()-cut) > tol
                            or positions.max() <= cut):
                        return False, (f"Сетка не соответствует срезу {axis.upper()}. "
                                       f"Ожидалась область {coord.upper()} ≥ {cut:g} м.")
            except (StopIteration, IndexError, ValueError, KeyError):
                return False, "Не удалось проверить координаты узлов на срезе симметрии."
        if airfoil_elems is None:
            return False, "В mesh.su2 нет маркера airfoil."
        if farfield_elems is None:
            return False, "В mesh.su2 нет маркера farfield."
        if airfoil_elems <= 0:
            return False, ("Маркер airfoil есть, но в нём 0 граничных элементов. "
                           "Самолёт не вырезан из сетки. "
                           "В этом случае SU2 не сможет записать surface_flow.vtu — "
                           "нечего выводить на поверхность. "
                           "Постройте сетку заново, проверьте, что геометрия "
                           "попадает в фоновую сетку (включите 'Точная' качество).")
        if farfield_elems <= 0:
            return False, "Маркер farfield есть, но в нём 0 граничных элементов."
        details = "".join(f", {tag}={count}" for tag, count in symmetry.items())
        return True, f"Сетка OK: airfoil={airfoil_elems}, farfield={farfield_elems}{details}"

    def _ensure_mesh_ready(self):
        if self._meshing:
            QMessageBox.information(self, "Построение сетки", "Дождитесь завершения построения сетки.")
            return False
        if not self.mesh_ready:
            QMessageBox.warning(
                self, "Сетка не готова",
                "Сначала постройте расчётную сетку.\n\n"
                "Если вы меняли геометрию, крыло, фюзеляж, оперение "
                "или загружали новый STL — сетку нужно построить заново.")
            return False
        ok, msg = self._validate_mesh_file()
        if not ok:
            QMessageBox.critical(self, "Некорректная сетка",
                                 msg + "\n\nПостройте сетку заново.")
            self.mesh_ready = False
            return False
        from config.settings import MESH_DIAGNOSIS
        notes = MESH_DIAGNOSIS.get("rebuild_notes", [])
        if notes and QMessageBox.question(
                self, "Сетка по приближённой оболочке",
                "\n".join(notes[:6]) + "\nМогли исчезнуть тонкие детали. Выполнить черновой расчёт?",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
            return False
        # Картезианская сетка пригодна для запуска, но точность может снизиться.
        note = mesh_quality_note()
        if note:
            self.log_text.append(f"Внимание: {note}. Проверьте точность результатов.")
        self.log_text.append(f"Готово: Проверка сетки: {msg}")
        return True

    def invalidate_mesh(self, reason="геометрия изменена"):
        if getattr(self, "mb_w", None):
            self._balance_changed()
        if self._meshing and self._mesh_worker:
            self._mesh_worker.cancel()
        if self.mesh_ready:
            self.plotter.remove_actor("volume_mesh", reset_camera=False)
        self.mesh_ready = False
        if self.session:
            self._stale_flow_session = self.session
            if self.current_surface_mesh is not None:
                self._discard_flow_scene()
                self._reset_flow()
        if hasattr(self, "btn_run"):
            self.btn_run.setEnabled(False)
            self.ribbon_btn_run.setEnabled(False)
        self.log_text.append(f"Внимание: Сетка устарела: {reason}. "
                             "Нужно построить сетку заново.")

    # =============================================================
    # СЕТКА
    # =============================================================
    def make_mesh_from_bodies(self):
        if self._meshing:
            return
        self.hide_gizmo()
        self.btn_make_mesh.setEnabled(False)
        self.build_now.setEnabled(False)
        self.btn_run.setEnabled(False)
        self.ribbon_btn_run.setEnabled(False)
        if not self.bodies:
            QMessageBox.warning(self, "Ошибка", "Нет компонентов для построения сетки.")
            self.update_mesh_buttons()
            return
        os.makedirs(WORK_DIR_BASE, exist_ok=True)
        visible = [b for b in self.bodies if b.get("visible", True)]
        if not visible:
            QMessageBox.warning(self, "Ошибка", "Нет видимых компонентов.")
            self.update_mesh_buttons()
            return
        stl_paths = []
        t_save_start = time.time()
        self.log_text.append("\n" + "=" * 50)
        self.log_text.append("ПОСТРОЕНИЕ РАСЧЁТНОЙ СЕТКИ")
        if self.flap_enabled.isChecked() and any(b.get('role') == 'flap' for b in visible):
            self.log_text.append(
                f"Внимание: проектная щель закрылка {self.flap_gap.value()*1000:.1f} мм. "
                "Замкнутость STL не доказывает, что объёмная сетка разрешила "
                "щель. Проверьте сохранность отдельных поверхностей, "
                "локальный шаг/слои и сходимость результата на нескольких сетках. "
                "Стационарный SU2 не даёт достоверную картину всех вихрей.")
        self.log_text.append(f"   Старт: {datetime.now().strftime('%H:%M:%S')}, "
                             f"компонентов: {len(visible)}, "
                             f"качество: {self.combo_mesh_quality.currentText()}")
        self.log_text.append(
            "Подсказка: у построения сетки паузы нет — только "
            "«Остановить» (прогресс этапа теряется). Пауза с сохранением "
            "прогресса есть в расчёте SU2: применяется ПОСЛЕ текущей "
            "точки, ничего не обнуляется; число ядер меняют на ходу или "
            "на паузе — следующая точка стартует с новым значением.")
        self.log_text.append("=" * 50)
        for b in visible:
            try:
                path = os.path.join(WORK_DIR_BASE, f"_body_{b['id']}_{b['role']}.stl")
                b["mesh"].save(path)
                stl_paths.append(path)
                self.log_text.append(
                    f"  Готово: {b['name']} ({b['mesh'].n_cells} граней) → {path}"
                )
            except Exception as e:
                self.log_text.append(f"  Ошибка: {b['name']}: {e}")
        if len(stl_paths) != len(visible):
            QMessageBox.critical(self, "Ошибка", "Не удалось сохранить все компоненты.")
            self.update_mesh_buttons()
            return
        self.log_text.append(
            f"  Сохранение STL заняло {time.time() - t_save_start:.1f}с"
        )
        quality = self.combo_mesh_quality.currentText()
        self.log_text.append(f"\nКачество: {quality}")
        self.log_text.append("Генерация в фоновом режиме (UI не зависает)…")
        QApplication.setOverrideCursor(Qt.WaitCursor)
        self.mesh_ready = False
        self._meshing = True
        self._mesh_start_time = time.time()
        self._clock_begin()
        self._eta_ema = None
        self._last_logged_pct = -1
        self.progress.setVisible(True)
        self.progress.setValue(0)
        self.lbl_su2_status.setText("Генерация расчетной сетки...")
        self.lbl_su2_status.setStyleSheet("color: #2E5A78; font-style: italic;")
        # === Плоскости симметрии пробрасываются в MeshWorker ============
        # Источник — список плоскостей из 3D-инструмента.
        # Симметрия включена тогда и только тогда, когда плоскость
        # добавлена: отдельной галочки больше нет.
        sym_planes_for_mesh = list(self.get_symmetry_planes())
        use_sym_for_mesh = bool(sym_planes_for_mesh)
        if use_sym_for_mesh:
            self.log_text.append("Плоскости для построения сетки: " + ", ".join(sym_planes_for_mesh).upper())
        self._mesh_worker = MeshWorker(
            stl_paths, quality, parent=self, use_symmetry=use_sym_for_mesh,
            symmetry_planes=sym_planes_for_mesh, domain=self.domain_options())
        self.stop_mesh.setEnabled(True)
        self._mesh_worker.setProperty("stl_paths", stl_paths)
        self._connect_mesh_log(self._mesh_worker)
        self._mesh_worker.progress_signal.connect(self.on_mesh_progress)
        self._mesh_worker.finished_signal.connect(
            lambda ok, msg: self.on_mesh_finished(ok, msg, stl_paths))
        self._mesh_worker.start()

    def _connect_mesh_log(self, worker):
        """Диагностика генератора сетки — в лог приложения.

        Без этого причина, по которой сетка не облегает тело, остаётся в
        stdout: у собранного exe окна консоли нет, и пользователь видит
        только расходимость через десять минут счёта.
        """
        sig = getattr(worker, "log_signal", None)
        if sig is None:
            return
        sig.connect(lambda m: self.log_text.append(str(m)))

    def on_mesh_progress(self, percent, stage):
        self._set_progress(percent)
        self.lbl_mesh_info.setText(f"{stage} ({percent}%)")
        elapsed = time.time() - self._mesh_start_time
        if percent > 2:
            total_est = elapsed * 100.0 / percent
            remain = max(0.0, total_est - elapsed)
            self._eta_ema = remain if self._eta_ema is None \
                else 0.3 * remain + 0.7 * self._eta_ema
            mins = int(self._eta_ema // 60)
            secs = int(self._eta_ema % 60)
            self._clock_set_eta(self._eta_ema)
            # Подробный лог: первый раз при <5%, потом каждые ~20%
            if not hasattr(self, "_last_logged_pct"):
                self._last_logged_pct = -1
            if percent - self._last_logged_pct >= 20 or percent < 5:
                self.log_text.append(
                    f"  [{int(elapsed):02d}с] {stage} — {percent}%, "
                    f"осталось ~{mins}м {secs:02d}с"
                )
                self._last_logged_pct = percent

    def on_mesh_finished(self, ok, msg, stl_paths):
        if self._mesh_worker and self._mesh_worker._cancel_requested:
            ok, msg = False, "Построение отменено."
        self._meshing = False
        self.stop_mesh.setEnabled(False)
        self.progress.setVisible(False)
        self._clock_end()
        if self._mesh_worker:
            self._mesh_worker.wait()
            self._mesh_worker.deleteLater()
            self._mesh_worker = None
        for p in stl_paths or []:
            try:
                os.remove(p)
            except Exception:
                pass
        QApplication.restoreOverrideCursor()
        if ok:
            self.log_text.append("\n" + "=" * 50)
            elapsed = time.time() - self._mesh_start_time
            self.log_text.append(
                f"Готово: {msg}  (время: {int(elapsed)}с)"
            )
            self.log_text.append("=" * 50)
            valid, valid_msg = self._validate_mesh_file()
            if not valid:
                self.mesh_ready = False
                QMessageBox.critical(self, "Сетка создана, но некорректна", valid_msg)
                self.update_mesh_buttons()
                return
            self.mesh_ready = True
            self.log_text.append(f"Готово: {valid_msg}")
            # Размер mesh.su2
            try:
                sz = os.path.getsize(MESH_FILE)
                if sz > 1024 * 1024:
                    sz_str = f"{sz / (1024 * 1024):.1f} МБ"
                else:
                    sz_str = f"{sz / 1024:.0f} КБ"
                self.log_text.append(f"Размер mesh.su2: {sz_str}")
            except Exception:
                pass
            try:
                self.hide_gizmo()
                self.plotter.clear()
                self.plotter.add_axes()
                for b in self.bodies:
                    if b.get("visible", True):
                        b["actor"] = self.plotter.add_mesh(
                            b["mesh"], color=b["color"], opacity=0.6, show_edges=self.model_edges)
                        if b.get("scene_hidden"):
                            b["actor"].SetVisibility(False)
                if os.path.exists(PREVIEW_MESH):
                    try:
                        mesh_preview = pv.read(PREVIEW_MESH)
                        self.plotter.add_mesh(
                            mesh_preview, color="lightblue", opacity=0.15,
                            show_edges=True, name="volume_mesh", pickable=False)
                        self.log_text.append(
                            f"Отображена сетка: {mesh_preview.n_cells} ячеек")
                    except Exception as e:
                        self.log_text.append(f"Внимание: Не удалось загрузить preview: {e}")
                # T1-визуал: перерисовать плоскости симметрии после очистки
                if hasattr(self, "_symmetry_planes") and self._symmetry_planes:
                    self._update_symmetry_3d()
                    self._apply_symmetry_view()
                # КАМЕРУ НЕ СБРАСЫВАЕМ
            except Exception as e:
                self.log_text.append(f"Внимание: Ошибка визуализации: {e}")
            self.btn_run.setEnabled(True)
            self.ribbon_btn_run.setEnabled(True)
            self.ribbon_btn_run.setToolTip("")
            self._stale_flow_session = self.session
            self._reset_flow()
            self.lbl_su2_status.setText("Готово: Сетка успешно построена")
            self.lbl_su2_status.setStyleSheet("color: #2E6B45; font-weight: bold;")
        else:
            self.log_text.append("\n" + "=" * 50)
            self.log_text.append(f"Ошибка: {msg}")
            self.log_text.append("=" * 50)
            self.lbl_su2_status.setText("Ошибка построения сетки!")
            self.lbl_su2_status.setStyleSheet("color: #9B2C2C; font-weight: bold;")
            if msg != "Построение отменено.":
                workspace.report_error(self, "Ошибка генерации сетки", msg)
        self.update_mesh_buttons()

    # =============================================================
    # АДАПТИВНАЯ СЕТКА (SU2_ADAPT по решению)
    # =============================================================
    def adapt_mesh_by_cp(self):
        """Перестройка поверхностной сетки по градиенту Cp (gmsh)."""
        from mesh.adapt_gmsh import (adaptivity_report, format_adaptivity_report,
                                     parse_surface_flow_csv,
                                     pressure_gradient_along_surface,
                                     rebuild_with_metric, surface_size_metric,
                                     write_metric_msh)
        csv_path = self._find_latest_surface_flow_csv()
        if not csv_path:
            QMessageBox.information(
                self, "Адаптация по Cp",
                "Не найден surface_flow.csv — нужен завершённый расчёт с "
                "записью распределения по поверхности.\n\n"
                "В config.cfg должно быть SURFACE_CSV... / OUTPUT_FILES, "
                "либо выполните расчёт штатной кнопкой: приложение пишет "
                "surface_flow.csv в каталог расчёта.")
            return
        src_mesh = self._last_stl_or_mesh_source()
        if not src_mesh:
            QMessageBox.warning(self, "Адаптация по Cp",
                                "Нет исходной геометрии (STL) для "
                                "перестроения сетки. Сначала импортируйте "
                                "или сгенерируйте геометрию.")
            return
        try:
            samples = parse_surface_flow_csv(csv_path)
            grad = pressure_gradient_along_surface(
                samples["x"], samples["y"], samples["cp"],
                samples.get("z"))
            pts, sizes = surface_size_metric(
                samples["x"], samples["y"], grad,
                h_min=self.adapt_h_min.value(),
                h_max=self.adapt_h_max.value(),
                power=self.adapt_power.value(), z=samples.get("z"))
            os.makedirs(WORK_DIR_BASE, exist_ok=True)
            metric = os.path.join(WORK_DIR_BASE, "_adapt_metric.msh")
            write_metric_msh(metric, pts, sizes)
            out_stl = os.path.join(WORK_DIR_BASE, "_adapted_surface.stl")
            QApplication.setOverrideCursor(Qt.WaitCursor)
            try:
                rebuild_with_metric(src_mesh, metric, out_stl,
                                    h_min=self.adapt_h_min.value(),
                                    h_max=self.adapt_h_max.value(),
                                    log=lambda m: self.log_text.append(m))
            finally:
                QApplication.restoreOverrideCursor()
        except Exception as e:
            QApplication.restoreOverrideCursor()
            self.log_text.append(f"Ошибка: Адаптация по Cp не выполнена: {e}")
            QMessageBox.critical(self, "Адаптация по Cp", str(e))
            return
        rep = adaptivity_report(samples, sizes)
        text = format_adaptivity_report(rep)
        self.log_text.append("" + text.replace("\n", " | "))
        self.log_text.append(f"  Готово: Адаптивная геометрия: {out_stl}")
        self._add_body(out_stl, "other")
        self.update_flow_arrow()
        QMessageBox.information(
            self, "Адаптация по Cp",
            text + "\n\nАдаптивная поверхность добавлена как новый "
            "компонент. Удалите исходную деталь, если она больше не нужна, "
            "и перестройте расчётную сетку.")

    def _find_latest_surface_flow_csv(self) -> str:
        """Ищет свежайший surface_flow.csv в каталогах расчётов."""
        cands = []
        for root, _dirs, files in os.walk(WORK_DIR_BASE):
            for fn in files:
                if fn.lower() == "surface_flow.csv":
                    p = os.path.join(root, fn)
                    try:
                        cands.append((os.path.getmtime(p), p))
                    except OSError:
                        continue
        if not cands:
            return ""
        return max(cands)[1]

    def _last_stl_or_mesh_source(self) -> str:
        """Путь к STL первой видимой детали — источник для перестроения."""
        for b in getattr(self, "bodies", []):
            if b.get("visible", True) and str(b.get("path", "")).lower().endswith(".stl"):
                p = b["path"]
                if os.path.isfile(p):
                    return p
        return ""

    def adapt_current_mesh(self):
        if getattr(self, "_adapting", False):
            return
        if not os.path.isfile(MESH_FILE):
            QMessageBox.warning(self, "Адаптивная сетка",
                                "Сначала постройте сетку (кнопка «Построить сетку»).")
            return
        # Нужно решение (restart.dat) из завершённого расчёта
        restart = self._find_latest_restart()
        if not restart:
            QMessageBox.information(
                self, "Адаптивная сетка",
                "Для адаптации нужно решение (restart.dat) из завершённого "
                "расчёта.\n\n1. Постройте сетку и выполните расчёт.\n"
                "2. Затем нажмите «Адаптировать сетку» — сетка локально "
                "сгустится в областях высоких градиентов, и её можно "
                "считать ещё раз (точнее и с меньшим числом ячеек, чем "
                "при глобальном сгущении).")
            return
        case_dir = os.path.dirname(restart)
        npoin_before = _mesh_npoin(MESH_FILE) or 0
        reply = QMessageBox.question(
            self, "Адаптивная сетка",
            f"Сетка сейчас: {npoin_before or '?'} точек.\n\n"
            f"Адаптировать по решению из:\n{os.path.basename(case_dir)}\n\n"
            "После адаптации рабочая сетка (mesh.su2) будет заменена "
            "адаптированной. Продолжить?",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if reply != QMessageBox.Yes:
            return
        self._adapting = True
        self.btn_adapt_mesh.setEnabled(False)
        self.progress.setVisible(True)
        self.progress.setValue(0)
        self.lbl_su2_status.setText("Адаптация сетки (SU2_ADAPT)...")
        self.lbl_su2_status.setStyleSheet("color: #2E5A78; font-style: italic;")
        self.log_text.append("\n" + "=" * 50)
        self.log_text.append("АДАПТИВНАЯ СЕТКА (SU2_ADAPT)")
        self.log_text.append("=" * 50)
        self._adapt_worker = MeshAdaptWorker(
            case_dir=case_dir,
            mesh_path=MESH_FILE,
            restart_path=restart,
            adapt_markers=("airfoil",),
            parent=self,
        )
        self._adapt_worker.progress_signal.connect(
            lambda p, s: self.statusBar().showMessage(f"Адаптация: {s}", 5000))
        self._adapt_worker.finished_signal.connect(self.on_adapt_finished)
        self._adapt_worker.start()

    def _find_latest_restart(self):
        """Ищет самый свежий restart.dat в work/case_*/aoa_*/."""
        candidates = []
        for root, _dirs, files in os.walk(WORK_DIR_BASE):
            if "restart.dat" in files:
                candidates.append(os.path.join(root, "restart.dat"))
        if not candidates:
            return None
        try:
            return max(candidates, key=os.path.getmtime)
        except OSError:
            return candidates[-1]

    def on_adapt_finished(self, ok, msg):
        self._adapting = False
        self.btn_adapt_mesh.setEnabled(True)
        self.progress.setVisible(False)
        if getattr(self, "_adapt_worker", None):
            self._adapt_worker.deleteLater()
            self._adapt_worker = None
        if not ok:
            self.log_text.append(f"Ошибка: {msg}")
            self.lbl_su2_status.setText("Ошибка адаптации")
            self.lbl_su2_status.setStyleSheet("color: #9B2C2C; font-weight: bold;")
            QMessageBox.critical(self, "Ошибка адаптации сетки", msg)
            return
        # Заменяем рабочую сетку адаптированной
        try:
            npoin_before = _mesh_npoin(MESH_FILE) or 0
            shutil.copy2(msg, MESH_FILE)
            npoin_after = _mesh_npoin(MESH_FILE) or 0
            self.log_text.append(
                f"Готово: Адаптированная сетка: {msg}")
            self.log_text.append(
                f"   Точки: {npoin_before} → {npoin_after} "
                f"({(npoin_after / max(npoin_before, 1)):.2f}×)")
            self.lbl_su2_status.setText("Готово: Сетка адаптирована")
            self.lbl_su2_status.setStyleSheet("color: #2E6B45; font-weight: bold;")
            QMessageBox.information(
                self, "Адаптация завершена",
                f"Сетка адаптирована по решению.\n\n"
                f"Точки: {npoin_before} → {npoin_after}\n\n"
                "Теперь можно запустить расчёт заново — результат будет "
                "точнее в областях высоких градиентов.")
        except Exception as e:
            self.log_text.append(f"Не удалось применить адаптированную сетку: {e}")
            QMessageBox.critical(self, "Ошибка", f"{e}")

    # =============================================================
    # РАСЧЁТ
    # =============================================================
    # ------------------------------------------------------------------
    # Пропуск уже посчитанных точек серии (sweep)
    # ------------------------------------------------------------------
    def _sweep_signature(self):
        """Подпись условий, влияющих на результат серии.

        Меняется скорость/высота/Mach/скольжение/решатель/турбомодель/
        качество сетки/симметрия/сетка сама — прежние точки считаться
        «уже посчитанными» перестают.
        """
        try:
            phys = self.get_physics()
            st = os.stat(MESH_FILE)
            return (
                self.get_solver(),
                (self.get_turb_model()
                 if hasattr(self, "get_turb_model") else ""),
                self.combo_mesh_quality.currentText(),
                round(float(phys.get("speed", 0)), 3),
                round(float(phys.get("altitude", 0)), 2),
                round(float(phys.get("mach", 0)), 4),
                round(float(phys.get("beta", 0)), 3),
                bool(getattr(self, "chk_use_ramp_aoa", None)
                     and self.chk_use_ramp_aoa.isChecked()),
                bool(getattr(self, "chk_cfl_aggressive", None)
                     and self.chk_cfl_aggressive.isChecked()),
                tuple(self.get_symmetry_plane_axes())
                if hasattr(self, "get_symmetry_plane_axes") else (),
                int(st.st_mtime), int(st.st_size),
            )
        except Exception:
            return None

    def _sweep_computed_aoa(self, aoa_list):
        """Углы из серии, уже посчитанные с ТЕМ ЖЕ набором настроек."""
        sig = self._sweep_signature()
        if sig is None or sig != getattr(self, "_last_sweep_sig", None):
            return []
        have = set()
        for r in range(self.table.rowCount()):
            if self.table.isRowHidden(r):
                continue
            status = self.table.item(r, 5)
            if status is not None and status.data(Qt.UserRole) is False:
                continue
            it = self.table.item(r, 0)
            try:
                have.add(round(float(str(it.text()).replace(",", ".")), 2))
            except (TypeError, ValueError):
                continue
        return [a for a in aoa_list if round(a, 2) in have]

    def start_calculation(self, checked=False, plan=None):
        if self.session_runner and self.session_runner.isRunning():
            QMessageBox.information(self, "Расчёт", "Уже запущена серия.")
            return
        if not self._ensure_mesh_ready():
            return
        if plan and any(point["beta"] for point in plan):
            from solver.config_builder import _mesh_has_marker
            if self.get_symmetry_planes() or (os.path.isfile(MESH_FILE) and any(
                    _mesh_has_marker(MESH_FILE, "symmetry_"+axis) for axis in ("xy", "xz", "yz", "plane"))):
                QMessageBox.warning(self, "Скольжение", "Постройте полную сетку без симметрии.")
                return
        # === T6: проверка лицензии перед расчётом ======================
        if self._license is None:
            QMessageBox.warning(self, "Лицензия", "Модуль лицензирования недоступен.")
            return
        allowed, reason = self._license.is_calculation_allowed()
        if not allowed:
            msg_box = QMessageBox(self)
            msg_box.setIcon(QMessageBox.Warning)
            msg_box.setWindowTitle("Лицензия")
            msg_box.setTextFormat(Qt.RichText)
            msg_box.setText(
                f"<b>Расчёт заблокирован</b><br><br>"
                f"{reason}<br><br>"
                'Купить лицензию: '
                '<a href="https://aeroopt-site.pages.dev/#pricing">'
                'Тарифы AeroOpt</a><br><br>'
                "Введите ключ через меню <b>Лицензия → Активировать</b>."
            )
            msg_box.exec_()
            self.log_text.append(f"{reason}")
            return
        # Запрашиваем одноразовый run_token у сервера
        ok, msg = self._license.acquire_run_token()
        if not ok:
            QMessageBox.warning(
                self, "Лицензия", f"Не удалось подтвердить запуск расчёта.\n{msg}")
            self.log_text.append(f"{msg}")
            return
        # ok=True (или offline в grace) — продолжаем
        # ================================================================
        if not self.validate_rules_before_run():
            return
        # Перед расчётом автоматически фиксируем полётные условия,
        # чтобы не было сюрпризов с «забыл нажать Применить».
        self.apply_flight_conditions()
        # Проверка приостановленной сессии: если она есть и геометрия
        # изменилась (или просто есть) — даём выбор: продолжить или начать новую.
        existing = CalculationSession(WORK_DIR_BASE)
        if existing.exists_on_disk() and existing.load() and existing.paused \
                and not existing.is_complete:
            choice = self._ask_resume_or_new(existing)
            if choice == "cancel":
                return
            if choice == "new":
                existing.clear()
                self.log_text.append(
                    "Прошлая приостановленная сессия отменена, "
                    "стартуем новую."
                )
            elif choice == "resume":
                # compute_device и gpu_percent из старой сессии не
                # восстанавливаем: выбора вычислителя в интерфейсе нет,
                # иначе проект с "cpu_gpu" включил бы GPU-ветки в обход UI.
                self._compute_device_pending = "cpu"
                self._gpu_percent_pending = 0
                self._cpu_cores_pending = int(
                    getattr(existing, "cpu_cores", self._cpu_cores_pending) or
                    self._cpu_cores_pending
                )
                self.session = existing
                # Для старой сессии не присваиваем геометрию из текущего UI.
                self._run_geometry_ref = self._run_flap_angle = None
                self.log_text.append(
                    f"Возобновление сессии: точка "
                    f"{existing.current_index + 1}/{len(existing.aoa_list)}"
                )
                self._launch_session_runner()
                return
        self._cpu_cores_pending = self._resolve_cores_for_level()
        # Подсказка по числу ядер. Прежний делитель 150000 точек на ядро
        # для сетки в 174 тысячи точек давал рекомендацию «1 ядро» и тут
        # же советовал нагрузку увеличить — совет противоречил сам себе.
        # Ориентир для SU2 — порядка 25 тысяч узлов на ядро.
        try:
            npoin = _mesh_npoin(MESH_FILE) or 0
            if npoin > 0:
                phys = max(1, int(getattr(self, "_cpu_cores_max", 1) or 1))
                rec = min(phys, max(1, int(round(npoin / 25000.0))))
                cur = self._resolve_cores_for_level()
                if rec > cur:
                    tail = ("Для ускорения увеличьте нагрузку CPU "
                            "в Solver Settings.")
                elif rec < cur:
                    tail = ("Больше ядер здесь не ускорит расчёт: "
                            "нагрузка упрётся в память и обмен.")
                else:
                    tail = "Нагрузка подобрана по размеру сетки."
                self.log_text.append(
                    f"Сетка ~{npoin} узлов: рекомендуется ≈{rec} ядер "
                    f"(сейчас {cur}). {tail}")
        except Exception:
            pass
        physics = self.get_physics()
        solver = self.get_solver()
        ref_data = self.calculate_reference_data()
        active_markers = [b["role"] for b in self.bodies if b.get("visible", True)]
        if plan:
            aoa_list = [point["aoa"] for point in plan]
            mode = "series"
        elif self.rb_sweep.isChecked():
            a0, a1 = self.input_aoa_start.value(), self.input_aoa_end.value()
            st = self.input_aoa_step.value() or 1.0
            aoa_list = []
            cur = a0
            while cur <= a1 + 1e-6:
                aoa_list.append(round(cur, 2))
                cur += st
            mode = "sweep"
        else:
            aoa_list = [self.input_aoa.value()]
            mode = "single"
        if not aoa_list:
            QMessageBox.warning(self, "Углы атаки", "Проверьте начало и конец диапазона.")
            return
        # Пропуск уже посчитанных точек: пользователь добавил углы или
        # перезапустил серию — не гонять заново то, что сошлось.
        keep_rows = False
        if mode == "sweep" and not plan:
            computed = self._sweep_computed_aoa(aoa_list)
            if computed and len(computed) == len(aoa_list):
                self.log_text.append(
                    "Все точки серии уже посчитаны с теми же настройками — "
                    "запуск не нужен. Поляра: «Построить поляру по таблице "
                    "результатов».")
                return
            if computed:
                box = QMessageBox(self)
                box.setWindowTitle("Точки уже посчитаны")
                box.setIcon(QMessageBox.Question)
                box.setText(
                    "Посчитаны с теми же настройками: %s."
                    % ", ".join("%g°" % a for a in computed))
                btn_skip = box.addButton(
                    "Досчитать остальные", QMessageBox.AcceptRole)
                btn_all = box.addButton(
                    "Пересчитать всё", QMessageBox.DestructiveRole)
                box.addButton("Отмена", QMessageBox.RejectRole)
                box.exec_()
                clicked = box.clickedButton()
                if clicked is btn_all:
                    pass
                elif clicked is btn_skip:
                    aoa_list = [a for a in aoa_list
                                if round(a, 2) not in
                                {round(c, 2) for c in computed}]
                    keep_rows = True      # прежние строки остаются в таблице
                else:
                    return
        self.log_text.append(
            "Пауза доступна в любой момент расчёта: применяется после "
            "текущей точки (посчитанное сохраняется), на паузе или на "
            "ходу можно увеличить число ядер и продолжить.")
        self._store_run()
        self._last_sweep_sig = (self._sweep_signature()
                                if mode == "sweep" and not plan else None)
        if keep_rows:
            self.log_text.append(
                "Пропущены посчитанные точки: %d осталось досчитать."
                % len(aoa_list))
        else:
            self._clear_results()
        self.session = CalculationSession(WORK_DIR_BASE)
        self._stale_flow_session = None
        self._run_geometry_ref = self._geometry_ref()
        self._run_flap_angle = (self.flap_deflection.value()
                                if self.flap_enabled.isChecked() and
                                any(b.get('role') == 'flap' for b in self.bodies)
                                else None)
        # Запоминаем качество сетки — это влияет на INNER_ITER в config.cfg
        mesh_quality_now = self.combo_mesh_quality.currentText()
        # Гибридный GPU-режим. Если пользователь выбрал «CPU+GPU»,
        # но GPU не нашлись — apply_load_level уже сделал откат на cpu/0.
        # Здесь просто пробрасываем текущее применённое состояние.
        compute_device_now = getattr(self, "_compute_device_pending", "cpu")
        gpu_percent_now = getattr(self, "_gpu_percent_pending", 0)
        # === Флаги симметрии / RAMP / турбомодель =========================
        # Источник истины для симметрии — список плоскостей из 3D-инструмента.
        # Галочки нет: симметрия включена, если добавлена плоскость.
        symmetry_planes_now = self.get_symmetry_plane_axes()
        use_symmetry_now = bool(symmetry_planes_now)
        use_ramp_aoa_now = bool(
            getattr(self, "chk_use_ramp_aoa", None)
            and self.chk_use_ramp_aoa.isChecked()
        )
        turb_model_now = self.get_turb_model()
        # ==================================================================
        # Пытаемся передать через kwargs (если solver/session.py их поддерживает).
        # Если сигнатура старой версии — kwarg просто проигнорируется
        # и мы допишем атрибутами ниже.
        start_new_kwargs = {"cpu_cores": self._cpu_cores_pending}
        # Число компонентов и узлов сетки нужны для оценки потолка
        # итераций: одиночное крыло и самолёт из пяти компонентов с
        # механизацией не должны получать одинаковые 6000.
        n_bodies_now = len([b for b in getattr(self, "bodies", []) or []
                            if b.get("mesh") is not None])
        try:
            n_points_now = _mesh_npoin(MESH_FILE) or 0
        except Exception:
            n_points_now = 0
        cfl_fast_now = bool(getattr(self, "chk_cfl_aggressive", None)
                            and self.chk_cfl_aggressive.isChecked())
        try:
            import inspect
            sig = inspect.signature(self.session.start_new)
            for key, value in [
                ("plan", plan),
                ("compute_device", compute_device_now),
                ("gpu_percent", gpu_percent_now),
                ("use_symmetry", use_symmetry_now),
                ("symmetry_planes", symmetry_planes_now),
                ("use_ramp_aoa", use_ramp_aoa_now),
                ("turb_model", turb_model_now),
                ("n_bodies", n_bodies_now),
                ("n_points", n_points_now),
                ("cfl_aggressive", cfl_fast_now),
            ]:
                if key in sig.parameters:
                    start_new_kwargs[key] = value
        except Exception:
            pass
        try:
            self.session.start_new(mode, solver, physics, ref_data,
                                   active_markers, aoa_list, **start_new_kwargs)
        except TypeError:
            if plan:
                raise
            # Старая сигнатура: без **kwargs — вызываем как раньше
            self.session.start_new(mode, solver, physics, ref_data,
                                   active_markers, aoa_list,
                                   cpu_cores=self._cpu_cores_pending)
        # Дублируем атрибутами — solver/workers.py и config_builder.py
        # читают их напрямую (см. write_case_config).
        # Старые версии solver/session.py просто их проигнорируют.
        self.session.compute_device = compute_device_now
        self.session.gpu_percent = gpu_percent_now
        self.session.use_symmetry = use_symmetry_now
        self.session.symmetry_planes = symmetry_planes_now
        self.session.use_ramp_aoa = use_ramp_aoa_now
        self.session.turb_model = turb_model_now
        # start_new не принимает mesh_quality — пишем напрямую (атрибут есть
        # в __init__, см. solver/session.py)
        self.session.mesh_quality = mesh_quality_now
        self.log_text.append(
            f"\nЗапуск сессии ({mode}) в {datetime.now().strftime('%H:%M:%S')}, "
            f"точек: {len(aoa_list)}, ядер: {self._cpu_cores_pending}, "
            f"решатель: {solver}, сетка: {mesh_quality_now}"
        )
        # Старт таймера всей сессии — для итогового отчёта «расчёт шёл X секунд»
        self._session_start_time = time.time()
        if aoa_list:
            self.log_text.append(
                f"   Точки: {', '.join(f'{a:.2f}°' for a in aoa_list)}"
            )
        self._launch_session_runner()

    def _ask_resume_or_new(self, existing) -> str:
        """Диалог: «Продолжить прошлую / Начать новую / Отмена». Возвращает
        'resume' | 'new' | 'cancel'."""
        n_done = existing.current_index + 1
        n_total = len(existing.aoa_list)
        msg_box = QMessageBox(self)
        msg_box.setIcon(QMessageBox.Question)
        msg_box.setWindowTitle("Приостановленная сессия")
        msg_box.setText(
            f"Найдена приостановленная сессия ({existing.mode}).\n"
            f"Прогресс: точка {n_done}/{n_total}.\n\n"
            f"Что сделать?"
        )
        btn_resume = msg_box.addButton("Продолжить прошлую", QMessageBox.AcceptRole)
        btn_new = msg_box.addButton("Начать новую", QMessageBox.DestructiveRole)
        btn_cancel = msg_box.addButton("Отмена", QMessageBox.RejectRole)
        msg_box.setDefaultButton(btn_resume)
        msg_box.exec_()
        clicked = msg_box.clickedButton()
        if clicked is btn_resume:
            return "resume"
        if clicked is btn_new:
            return "new"
        return "cancel"

    def _launch_session_runner(self):
        if self.session.results or self.all_results:
            if self.session.results != self.all_results:
                self._store_run()
            self._restore_rows(self.session.results)
        self.session.save()
        QApplication.setOverrideCursor(Qt.WaitCursor)
        self.calc_start_time = time.time()
        self._eta_ema = None
        self._clock_begin()
        self.live_plot.reset_plot()
        self.session_runner = SessionRunner(self.session)
        self.session_runner.log_signal.connect(self.log_text.append)
        self.session_runner.progress_signal.connect(self.on_calculation_progress)
        self.session_runner.live_signal.connect(self.live_plot.update_sample)
        self.log_text.append("Графики невязки, Cl и Cd доступны на вкладке «Ход расчёта SU2».")
        self.session_runner.result_ready.connect(self.add_result)
        self.session_runner.paused_signal.connect(self.on_session_paused)
        self.session_runner.finished_all.connect(self.on_session_finished)
        total = max(1, len(self.session.aoa_list))
        self.progress.setVisible(True)
        self.progress.setValue(int(self.session.current_index / total * 100))
        self.set_calculation_buttons_enabled(run=False, pause=True,
                                             resume=False, cancel=True)
        self.session_runner.start()

    def on_calculation_progress(self, percent):
        self._set_progress(percent)
        if hasattr(self, "calc_start_time"):
            elapsed = time.time() - self.calc_start_time
            if percent > 2:
                total_est = elapsed / (percent / 100.0)
                remain = max(0.0, total_est - elapsed)
                self._eta_ema = remain if self._eta_ema is None \
                    else 0.3 * remain + 0.7 * self._eta_ema
                mins = int(self._eta_ema // 60)
                secs = int(self._eta_ema % 60)
                self._clock_set_eta(self._eta_ema
                                    if hasattr(self, "_eta_ema") else None)
        if self.session:
            curr_pt = self.session.current_index + 1
            total_pts = len(self.session.aoa_list)
            self.lbl_su2_status.setText(
                f"Расчёт точки {curr_pt}/{total_pts} ({percent}%)")
            self.lbl_su2_status.setStyleSheet("color: #2E5A78; font-style: italic;")

    def pause_calculation(self):
        if not (self.session_runner and self.session_runner.isRunning()):
            return
        # Предупреждение: пауза мягкая, ядра менять можно и на ходу.
        box = QMessageBox(self)
        box.setWindowTitle("Пауза расчёта")
        box.setIcon(QMessageBox.Information)
        box.setText(
            "Пауза вступит в силу после завершения ТЕКУЩЕЙ точки — "
            "процесс не обнулится, посчитанные точки сохранятся.\n\n"
            "Число ядер можно изменить прямо во время расчёта (поле CPU "
            "в Solver Settings подхватится с текущей точки) или на "
            "паузе — тогда новая точка стартует уже с новым числом "
            "ядер.\n\nПрервать текущую точку сразу — кнопка «Остановить» "
            "(текущая точка пересчитается заново при продолжении).")
        box.addButton("Поставить паузу", QMessageBox.AcceptRole)
        btn_cancel = box.addButton("Не паузить", QMessageBox.RejectRole)
        box.exec_()
        if box.clickedButton() is btn_cancel:
            return
        self.log_text.append(
            "Запрошена пауза: применится после текущей точки; посчитанное "
            "не теряется. Ядра можно изменить на паузе или на ходу.")
        self.btn_pause.setEnabled(False)
        self.session_runner.request_pause()

    def resume_calculation(self):
        session = CalculationSession(WORK_DIR_BASE)
        if not session.load():
            QMessageBox.warning(self, "Ошибка", "Сохранённая сессия не найдена.")
            return
        if not session.paused:
            QMessageBox.warning(self, "Ошибка", "Сессия не находится на паузе.")
            return
        # Вычислитель всегда CPU: GPU-режим из интерфейса убран, и старый
        # файл сессии не должен его включать.
        self._compute_device_pending = "cpu"
        self._gpu_percent_pending = 0
        self._cpu_cores_pending = int(
            getattr(session, "cpu_cores", self._cpu_cores_pending) or
            self._cpu_cores_pending
        )
        self.session = session
        self.log_text.append(
            f"Возобновление сессии: ядер {self._cpu_cores_pending}"
        )
        self._launch_session_runner()

    def cancel_calculation(self):
        while QApplication.overrideCursor() is not None:
            QApplication.restoreOverrideCursor()
        if self.session_runner and self.session_runner.isRunning():
            self.log_text.append("Отмена расчёта...")
            self.session_runner.request_cancel()
            self.session_runner.wait(5000)
        elif self.session:
            self.session.mark_cancelled()
            self.log_text.append("Приостановленная сессия отменена.")
        self.cleanup_session_data()
        self.set_calculation_buttons_enabled(run=self.mesh_ready, pause=False,
                                             resume=False, cancel=False)
        self.progress.setVisible(False)
        self._clock_end()
        self.lbl_su2_status.setText("Расчет отменен")
        self.lbl_su2_status.setStyleSheet("color: #9B2C2C; font-weight: bold;")

    def on_session_paused(self):
        while QApplication.overrideCursor() is not None:
            QApplication.restoreOverrideCursor()
        self.set_calculation_buttons_enabled(run=False, pause=False,
                                             resume=True, cancel=True)
        self.progress.setVisible(False)
        self._clock_end()
        self.lbl_su2_status.setText("На паузе")
        self.lbl_su2_status.setStyleSheet("color: orange; font-weight: bold;")
        self.log_text.append(
            "Сессия на паузе. Можно продолжить или отменить. Пока пауза — "
            "можно изменить число ядер: при «Продолжить» новая точка "
            "стартует с новым значением. Пауза безопасна между точками: "
            "посчитанные точки сохранены в сессии.")
        if not self.project_saved:
            reply = QMessageBox.question(
                self, "Сохранить проект",
                "Сессия поставлена на паузу.\n\n"
                "Хотите сохранить текущий проект сейчас, чтобы не потерять расчеты?",
                QMessageBox.Yes | QMessageBox.No)
            if reply == QMessageBox.Yes:
                self.save_project()
        if self.session:
            curr_dir = self.session.current_case_dir()
            if curr_dir:
                self._save_pause_history(curr_dir)

    def on_session_finished(self):
        while QApplication.overrideCursor() is not None:
            QApplication.restoreOverrideCursor()
        self.set_calculation_buttons_enabled(run=self.mesh_ready, pause=False,
                                             resume=False, cancel=False)
        self.progress.setVisible(False)
        self._clock_end()
        self.btn_save_csv.setEnabled(True)
        self.btn_copy_csv.setEnabled(True)
        if self.tree.currentItem() is self.item_flow_viz and not getattr(self, "tour", None):
            self._refresh_flow_points()
        QApplication.alert(self)
        self._autosave()
        n_fail = sum(bool(r.get("error")) for r in self.all_results)
        n_check = sum(not r.get("error") and r.get("converged") is False
                      for r in self.all_results)
        n_ok = len(self.all_results) - n_fail - n_check
        summary = f"{n_ok} успешно, {n_check} без подтверждения сходимости, {n_fail} с ошибкой"
        # Длительность всей сессии — от start_calculation до finished_all.
        # Полезно и при успехе, и при ошибке: видно, сколько реально шёл расчёт.
        elapsed = None
        try:
            start_t = getattr(self, "_session_start_time", None)
            if start_t is not None:
                elapsed = time.time() - float(start_t)
        except Exception:
            elapsed = None
        if n_check:
            self.lbl_su2_status.setText(summary)
            self.lbl_su2_status.setStyleSheet("color: #ac7610; font-weight: bold;")
        elif n_ok > 0:
            self.lbl_su2_status.setText(f"Готово: Расчёт завершён: {n_ok} успешно, {n_fail} с ошибкой")
            self.lbl_su2_status.setStyleSheet("color: #2E6B45; font-weight: bold;")
        else:
            self.lbl_su2_status.setText("Ошибка: Расчёт завершился безуспешно")
            self.lbl_su2_status.setStyleSheet("color: #9B2C2C; font-weight: bold;")
        if elapsed is not None:
            self.log_text.append(
                f"Расчёт шёл {_format_duration(elapsed)} "
                f"(≈ {elapsed:.1f} с)"
            )
        self.log_text.append(
            f"Сессия завершена: {summary}.")

    def _check_pending_session(self):
        tmp_session = CalculationSession(WORK_DIR_BASE)
        if (tmp_session.exists_on_disk() and tmp_session.load()
                and tmp_session.paused and not tmp_session.is_complete):
            QTimer.singleShot(600, lambda: self._offer_resume(tmp_session))

    def _offer_resume(self, tmp_session):
        reply = QMessageBox.question(
            self, "Незавершённый расчёт",
            f"Обнаружена приостановленная сессия ({tmp_session.mode}).\n"
            f"Точка {tmp_session.current_index + 1}/{len(tmp_session.aoa_list)}.\n"
            "\n"
            "Возобновить расчёт?",
            QMessageBox.Yes | QMessageBox.No)
        if reply == QMessageBox.Yes:
            # Вычислитель всегда CPU (см. выше).
            self._compute_device_pending = "cpu"
            self._gpu_percent_pending = 0
            self._cpu_cores_pending = int(
                getattr(tmp_session, "cpu_cores", self._cpu_cores_pending) or
                self._cpu_cores_pending
            )
            self.session = tmp_session
            self._launch_session_runner()
        else:
            tmp_session.clear()

    def _save_pause_history(self, case_dir):
        try:
            src = os.path.join(case_dir, "history.csv")
            if os.path.exists(src):
                dst = os.path.join(
                    case_dir,
                    f"history_paused_{datetime.now().strftime('%H%M%S')}.csv")
                shutil.copy2(src, dst)
                self.log_text.append(f"История расчёта сохранена: {dst}")
        except Exception as e:
            self.log_text.append(f"Внимание: Не удалось сохранить историю паузы: {e}")

    # =============================================================
    # РЕЗУЛЬТАТЫ
    # =============================================================
    def add_result(self, res, restoring=False):
        if res.get("stopped"):
            return
        if not restoring:
            if getattr(self, '_run_geometry_ref', None):
                res.setdefault('geometry_ref', self._run_geometry_ref)
            if getattr(self, '_run_flap_angle', None) is not None:
                res.setdefault('flap_angle', self._run_flap_angle)
        self.all_results.append(dict(res))
        # Оценка времени до конца серии: среднее на точку × оставшиеся
        try:
            t0 = getattr(self, "calc_start_time", None)
            if t0:
                total = len(self.session_runner.session.aoa_list)
                done = len(self.all_results)
                if 0 < done < total:
                    avg = (time.time() - t0) / done
                    remain = avg * (total - done)
                    self.log_text.append(
                        f"Точка {done}/{total}: среднее {avg:.0f} с/точка, "
                        f"осталось ~{int(remain // 60)}м {int(remain % 60)}с")
        except Exception:
            pass
        row = self.table.rowCount()
        self.table.insertRow(row)
        cl = res.get('cl', 0)
        cd = res.get('cd', 0)
        cm = res.get('cm', 0)
        k = cl / cd if cd > 0 else 0
        is_err = res.get('error', True)
        status_text = "OK" if not is_err else res.get("error_msg", "Ошибка расчета")
        pending = not is_err and res.get("converged") is False
        if pending:
            status_text = tr("Проверить")
        elif res.get("edited") and not is_err:
            status_text = "Вручную"
        values = [str(res.get('aoa', 0)), f"{cl:.4f}", f"{cd:.5f}",
                  f"{cm:.4f}", f"{k:.2f}" if cd > 0 else "—", status_text]
        for i, v in enumerate(values):
            item = QTableWidgetItem(v)
            if i < 4:
                item.setData(Qt.UserRole, (v, res.get(("aoa", "cl", "cd", "cm")[i])))
            if i >= 4 or is_err or pending:
                item.setFlags(item.flags() & ~Qt.ItemIsEditable)
            if i == 5:
                item.setData(Qt.UserRole, not is_err and res.get("converged") is not False)
                item.setForeground(QColor("#182a32"))
                item.setBackground(QColor(255, 200, 200) if is_err
                                   else QColor(200, 255, 200))
                if pending:
                    item.setBackground(QColor("#ffe3a3"))
                    item.setToolTip(res.get("convergence_note") or "Сходимость не подтверждена.")
                elif is_err:
                    item.setToolTip(res.get("error_msg", ""))
            self.table.setItem(row, i, item)
        self._register_mode(res)
        if not restoring and row == 0 and "mode_box" in vars(self):
            self._change_mode()
        if restoring:
            return
        self.plot_canvas.update_plots(self._active_rows())
        self.project_saved = False
        if is_err and getattr(self, "session", None) and self.session.mode == "series":
            self.log_text.append(f"Ошибка точки {res['aoa']}°: {status_text}")
            return
        if is_err:
            msg = workspace.cfd_error(res.get('aoa',0),status_text)
            workspace.report_error(self, "Ошибка расчета CFD", msg)

    # =============================================================
    # ОПТИМИЗАЦИЯ
    # =============================================================
    def _optimization_ready(self):
        parts = [b for b in self.bodies if b["role"] in ("wing", "flap", "slat")]
        wings = [b for b in parts if b["role"] == "wing"]
        if (len(wings) != 1 or not wings[0].get("visible", True)
                or any(not b.get("wing_generated") or
                       (b.get("pose") is not None and not np.allclose(b["pose"], np.eye(4)))
                       for b in parts)):
            QMessageBox.warning(self, "Оптимизация крыла",
                "Нужно одно видимое параметрическое крыло без ручного перемещения. "
                "Оптимизатор не изменяет форму импортированного STL или CAD. "
                "Сохраните копию проекта, удалите исходное крыло и создайте "
                "его в разделе «Крыло». Остальные видимые детали участвуют в обдуве.")
            return False
        return True

    def run_geometric_optimization(self):
        if not self._optimization_ready():
            return
        # === T6: проверка лицензии перед оптимизацией ======================
        if self._license is None:
            QMessageBox.warning(self, "Лицензия", "Модуль лицензирования недоступен.")
            return
        allowed, reason = self._license.acquire_run_token()
        if not allowed:
            msg_box = QMessageBox(self)
            msg_box.setIcon(QMessageBox.Warning)
            msg_box.setWindowTitle("Лицензия")
            msg_box.setTextFormat(Qt.RichText)
            msg_box.setText(
                f"<b>Оптимизация заблокирована</b><br><br>"
                f"{reason}<br><br>"
                'Купить лицензию: '
                '<a href="https://aeroopt-site.pages.dev/#pricing">'
                'Тарифы AeroOpt</a><br><br>'
                "Введите ключ через меню <b>Лицензия → Активировать</b>."
            )
            msg_box.exec_()
            self.log_text.append(f"{reason}")
            return
        # ================================================================
        if not self.bodies:
            QMessageBox.warning(self, "Ошибка", "Загрузите геометрию.")
            return
        if not self.validate_rules_before_run():
            return
        ref_data = self.calculate_reference_data()
        flight_points = self._get_opt_points()
        if self.flap_enabled.isChecked():
            self.log_text.append("Внимание: каждое положение закрылка получает свою сетку. Сохранность щели и сходимость по шагу проверьте отдельно; стационарный расчёт не описывает всю нестационарную вихревую картину.")
        if any(p.flap_angle is not None or p.flap_slide is not None or p.flap_kind is not None
               for p in flight_points) and not self.flap_enabled.isChecked():
            self.log_text.append("Внимание: сначала включите закрылок и сгенерируйте крыло.")
            return
        self.btn_start_opt.setEnabled(False)
        self.invalidate_mesh("запущен подбор крыла")
        self.btn_start_doe.setEnabled(False)
        self._opt_running = True
        self.progress.setVisible(True)
        self.progress.setValue(0)
        self.lbl_opt_status.setText("Оптимизация...")
        initial_params = {
            'span': self.w_span.value(),
            'chord_root': self.w_chord_root.value(),
            'chord_tip': self.w_chord_tip.value(),
            'sweep': self.w_sweep.value(),
        }
        if self.flap_enabled.isChecked():
            initial_params['flap_deflection'] = self.flap_deflection.value()
            initial_params['flap_slide'] = (self.flap_slide.value() if self.flap_kind.currentData() == 'slotted' else 0)
            initial_params['flap_kind'] = self.flap_kind.currentData()
            initial_params['flap_hinge_depth'] = self.flap_hinge_depth.value()
        if self.slat_enabled.isChecked():
            initial_params['slat_deflection'] = self.slat_deflection.value()
            initial_params['slat_slide'] = self.slat_slide.value()
        active_markers = [b["role"] for b in self.bodies if b.get("visible", True)]
        self.opt_worker = OptimizationWorker(
            target_cl=self.opt_target_cl.value(),
            target_k=self.opt_target_k.value(),
            physics=self.get_physics(),
            solver=self.get_solver(),
            initial_params=initial_params,
            rule_set=self.rule_set,
            flight_points=flight_points,
            ref_data=ref_data,
            body_markers=active_markers,
            cpu_cores=self._resolve_cores_for_level(),
            symmetry_planes=self.get_symmetry_plane_axes(),
        )
        self.opt_worker.mesh_quality = self.combo_mesh_quality.currentText()
        self.opt_worker.log_signal.connect(self.log_text.append)
        self.opt_worker.progress_signal.connect(self._set_progress)
        self.opt_worker.opt_finished.connect(self.optimization_completed)
        self.opt_worker.update_geometry_signal.connect(self._update_geometry_from_opt)
        self.opt_worker.start()

    def _update_geometry_from_opt(self, cand):
        try:
            self._apply_opt_wing(cand)
            self._rebuild_mesh_for_optimization()
        except Exception as exc:
            self.log_text.append(f"Ошибка перестроения крыла: {exc}")
            self.opt_worker.stop()

    def _apply_opt_wing(self, cand):
        self.w_span.setValue(cand['span'])
        self.w_chord_root.setValue(cand['chord_root'])
        self.w_chord_tip.setValue(cand['chord_tip'])
        self.w_sweep.setValue(cand['sweep'])
        if 'twist' in cand:
            self.w_twist.setValue(cand['twist'])
        if 'flap_deflection' in cand:
            self.flap_deflection.setValue(cand['flap_deflection'])
        if 'flap_slide' in cand:
            self.flap_slide.setValue(cand['flap_slide'])
        if 'flap_hinge_depth' in cand:
            self.flap_hinge_depth.setValue(cand['flap_hinge_depth'])
        if 'flap_kind' in cand:
            idx = self.flap_kind.findData(cand['flap_kind'])
            if idx < 0:
                raise ValueError('Неизвестный тип закрылка')
            self.flap_kind.setCurrentIndex(idx)
        if 'slat_deflection' in cand:
            self.slat_deflection.setValue(cand['slat_deflection'])
        if 'slat_slide' in cand:
            self.slat_slide.setValue(cand['slat_slide'])
        self.generate_wing_mesh_parametric(
            cand['span'], cand['chord_root'], cand['chord_tip'], silent=True)
        self._apply_symmetry_view()

    def _show_best_wing(self, best):
        try:
            self._apply_opt_wing(best)
            self.invalidate_mesh("применён лучший вариант крыла")
            self.log_text.append(f"Показан лучший вариант. Размах {self.w_span.value():.3f} м, "
                                 f"хорды {self.w_chord_root.value():.3f} и {self.w_chord_tip.value():.3f} м.")
            return True
        except Exception as exc:
            self.log_text.append(f"Не удалось показать лучший вариант: {exc}")
            return False

    def _rebuild_mesh_for_optimization(self):
        visible = [b for b in self.bodies if b.get("visible", True)]
        stl_paths = []
        for b in visible:
            try:
                path = os.path.join(WORK_DIR_BASE, f"_opt_body_{b['id']}_{b['role']}.stl")
                b["mesh"].save(path)
                stl_paths.append(path)
            except Exception:
                pass
        if not stl_paths or len(stl_paths) != len(visible):
            self.log_text.append("Оптимизация остановлена. Не удалось подготовить все тела.")
            self.opt_worker.stop()
            return
        self._meshing = True
        self._mesh_worker = MeshWorker(stl_paths,
                                       self.combo_mesh_quality.currentText(),
                                       parent=self,
                                       domain=self.domain_options(),
                                       use_symmetry=bool(self.get_symmetry_planes()),
                                       symmetry_planes=self.get_symmetry_planes())
        self._connect_mesh_log(self._mesh_worker)
        self._mesh_worker.progress_signal.connect(
            lambda p, s: self.statusBar().showMessage(f"Опт. сетка: {s} ({p}%)", 2000))
        self._mesh_worker.finished_signal.connect(
            lambda ok, msg: self._on_opt_mesh_done(ok, msg, stl_paths))
        self._mesh_worker.start()

    def _on_opt_mesh_done(self, ok, msg, stl_paths):
        self._meshing = False
        for p in stl_paths or []:
            try:
                os.remove(p)
            except Exception:
                pass
        if self._mesh_worker:
            self._mesh_worker.wait()
            self._mesh_worker.deleteLater()
            self._mesh_worker = None
        if ok:
            ok, msg = self._validate_mesh_file()
        if not ok:
            self.log_text.append(f"Внимание: Опт. сетка не построена: {msg}")
            if self.opt_worker:
                self.opt_worker.stop()
            return
        if self.opt_worker:
            self.opt_worker.geometry_ready()

    def optimization_completed(self, best):
        self.btn_start_opt.setEnabled(True)
        self._opt_running = False
        self.btn_start_doe.setEnabled(True)
        self.progress.setVisible(False)
        if best and 'cl_weighted' in best:
            if not self._show_best_wing(best):
                self.lbl_opt_status.setText("Не удалось показать лучший вариант")
                return
            cl = best['cl_weighted']
            k = best['k_weighted']
            self.lbl_opt_status.setText(f"Готово: Cl={cl:.3f}, K={k:.1f}")
            self.log_text.append(f"Оптимизация завершена: Cl={cl:.3f}, K={k:.1f}")
            target_cl = self.opt_target_cl.value()
            target_k = self.opt_target_k.value()
            unmet_recs = []
            if cl < target_cl:
                unmet_recs.append(
                    f"• Подъемная сила (Cl = {cl:.3f} при цели {target_cl:.2f}) не достигнута.\n"
                    "  Рекомендации:\n"
                    "     - Увеличьте хорду крыла или размах для роста площади.\n"
                    "     - Выберите профиль NACA с большей кривизной (напр. 4412).\n"
                    "     - Увеличьте угол атаки или крутку крыла.")
            if k < target_k:
                unmet_recs.append(
                    f"• Качество (K = {k:.1f} при цели {target_k:.1f}) не достигнуто.\n"
                    "  Рекомендации:\n"
                    "     - Увеличьте удлинение крыла (снизится индуктивное сопротивление).\n"
                    "     - Уменьшите толщину профиля NACA.\n"
                    "     - Снизьте стреловидность.")
            if unmet_recs:
                msg = ("Внимание: Оптимизация завершена, но цели не достигнуты полностью "
                       "в заданных границах.\n\n" + "\n\n".join(unmet_recs) +
                       "\n\nСовет: ослабьте ограничения в Rule Set или расширьте бокс.")
                QMessageBox.warning(self, "Цели оптимизации не достигнуты", msg)
            else:
                QMessageBox.information(
                    self, "Успех!",
                    f"Целевые параметры достигнуты!\n\nCl = {cl:.3f}, K = {k:.1f}")
        else:
            self.lbl_opt_status.setText("Ошибка: Решение не найдено")
            QMessageBox.critical(self, "Ошибка",
                                 "Не удалось найти допустимый вариант. "
                                 "Проверьте сетку и граничные условия.")


    # =============================================================
    # DOE: табличный перебор вариантов (ТЗ — параметрическая
    # оптимизация по таблице параметров)
    # =============================================================
    def _doe_param_names(self):
        """Параметры таблицы перебора (ТЗ п.5: расширенный набор)."""
        return ["span", "chord_root", "chord_tip", "sweep", "twist",
                "flap_deflection", "slat_deflection"]

    def _doe_param_labels(self):
        from optimization.doe import SPEC_BY_KEY
        return [SPEC_BY_KEY.get(k, (k,))[0] for k in self._doe_param_names()]

    def _doe_current_values(self):
        return {
            "span": self.w_span.value(),
            "chord_root": self.w_chord_root.value(),
            "chord_tip": self.w_chord_tip.value(),
            "sweep": self.w_sweep.value(),
            "twist": self.w_twist.value(),
            "flap_deflection": self.flap_deflection.value(),
            "slat_deflection": self.slat_deflection.value(),
        }

    def _fill_doe_table(self, rows):
        """Заполняет таблицу перебора списком словарей параметров."""
        names = self._doe_param_names()
        defaults = self._doe_current_values()
        self.doe_table.setRowCount(0)
        for vals in rows:
            row = self.doe_table.rowCount()
            self.doe_table.insertRow(row)
            for col, key in enumerate(names):
                v = vals.get(key, defaults.get(key, 0.0))
                item = QTableWidgetItem(f"{float(v):.3f}")
                item.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                self.doe_table.setItem(row, col, item)
        self.lbl_doe_status.setText(f"Вариантов в таблице: {len(rows)}")

    def show_doe_grid_dialog(self):
        """Диалог генерации сетки вариантов (DOE)."""
        from optimization.doe import (PLAN_FULL, PLAN_LHS, PLAN_OFAT, PLANS,
                                      SPEC_BY_KEY, make_plan, plan_size)
        base = self._doe_current_values()
        names = [k for k in self._doe_param_names() if k in SPEC_BY_KEY]

        dialog = QDialog(self)
        dialog.setWindowTitle("Генерация сетки вариантов (DOE)")
        dialog.setMinimumWidth(520)
        form = QFormLayout(dialog)
        combo_plan = QComboBox()
        combo_plan.addItems(list(PLANS))
        form.addRow("План:", combo_plan)
        spin_levels = QSpinBox()
        spin_levels.setRange(2, 7)
        spin_levels.setValue(3)
        form.addRow("Уровней на параметр:", spin_levels)
        spin_samples = QSpinBox()
        spin_samples.setRange(2, 200)
        spin_samples.setValue(9)
        form.addRow("Вариантов (ЛГК):", spin_samples)

        rows_ui = {}
        for k in names:
            label, lo, hi, _nd = SPEC_BY_KEY[k]
            chk = QCheckBox("варьировать")
            chk.setChecked(k in ("span", "chord_root", "sweep"))
            sp_lo = QDoubleSpinBox()
            sp_lo.setRange(lo, hi)
            sp_lo.setDecimals(3)
            sp_lo.setValue(float(base.get(k, lo)))
            sp_hi = QDoubleSpinBox()
            sp_hi.setRange(lo, hi)
            sp_hi.setDecimals(3)
            sp_hi.setValue(float(base.get(k, hi)))
            holder = QWidget()
            hl = QHBoxLayout(holder)
            hl.setContentsMargins(0, 0, 0, 0)
            hl.addWidget(chk)
            hl.addWidget(sp_lo)
            hl.addWidget(QLabel("…"))
            hl.addWidget(sp_hi)
            rows_ui[k] = (chk, sp_lo, sp_hi)
            form.addRow(label + ":", holder)

        lbl_size = QLabel("—")

        def _ranges():
            out = {}
            for k, (chk, sp_lo, sp_hi) in rows_ui.items():
                if chk.isChecked():
                    a, b = sp_lo.value(), sp_hi.value()
                    out[k] = (min(a, b), max(a, b))
            return out

        def _refresh_size(*_a):
            r = _ranges()
            n = plan_size(combo_plan.currentText(), len(r),
                          spin_levels.value(), spin_samples.value())
            gens = int(self.doe_generations.value())
            lbl_size.setText(f"Расчётов в поколении: {n}"
                             + (f"; всего при {gens} пок.: ≈ {n * gens}"
                                if gens > 1 else ""))

        for k, (chk, sp_lo, sp_hi) in rows_ui.items():
            chk.stateChanged.connect(_refresh_size)
            sp_lo.valueChanged.connect(_refresh_size)
            sp_hi.valueChanged.connect(_refresh_size)
        combo_plan.currentIndexChanged.connect(_refresh_size)
        spin_levels.valueChanged.connect(_refresh_size)
        spin_samples.valueChanged.connect(_refresh_size)
        _refresh_size()
        form.addRow("Размер плана:", lbl_size)

        btns = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        btns.accepted.connect(dialog.accept)
        btns.rejected.connect(dialog.reject)
        form.addRow(btns)
        if dialog.exec_() != QDialog.Accepted:
            return
        r = _ranges()
        if not r:
            self.lbl_doe_status.setText("Не выбран ни один параметр для "
                                        "варьирования")
            return
        try:
            rows = make_plan(combo_plan.currentText(), base, r,
                             n_levels=spin_levels.value(),
                             n_samples=spin_samples.value())
        except Exception as e:
            self.lbl_doe_status.setText(f"Не удалось построить план: {e}")
            return
        self._fill_doe_table(rows)
        self._doe_ranges = r
        self._doe_plan = combo_plan.currentText()
        self._doe_levels = int(spin_levels.value())
        self._doe_samples = int(spin_samples.value())
        self.log_text.append(f"Сетка DOE: план «{self._doe_plan}», "
                             f"вариантов {len(rows)}")

    def add_doe_row_from_current(self):
        v = self._doe_current_values()
        row = self.doe_table.rowCount()
        self.doe_table.insertRow(row)
        for col, key in enumerate(self._doe_param_names()):
            item = QTableWidgetItem(f"{v[key]:.3f}")
            item.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
            self.doe_table.setItem(row, col, item)

    def add_doe_row_dialog(self):
        dialog = QDialog(self)
        dialog.setWindowTitle("Вариант перебора (DOE)")
        form = QFormLayout(dialog)
        v = self._doe_current_values()
        spins = {}
        from optimization.doe import SPEC_BY_KEY
        cfg = [(k, SPEC_BY_KEY[k][0] + ":", SPEC_BY_KEY[k][1],
                SPEC_BY_KEY[k][2], v.get(k, 0.0))
               for k in self._doe_param_names() if k in SPEC_BY_KEY]
        for key, label, lo, hi, val in cfg:
            sp = QDoubleSpinBox()
            sp.setRange(lo, hi)
            sp.setDecimals(3)
            sp.setValue(float(val))
            form.addRow(label, sp)
            spins[key] = sp
        btns = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        btns.accepted.connect(dialog.accept)
        btns.rejected.connect(dialog.reject)
        form.addRow(btns)
        if dialog.exec_() == QDialog.Accepted:
            row = self.doe_table.rowCount()
            self.doe_table.insertRow(row)
            for col, key in enumerate(self._doe_param_names()):
                item = QTableWidgetItem(f"{spins[key].value():.3f}")
                item.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                self.doe_table.setItem(row, col, item)

    def remove_doe_rows(self):
        rows = sorted({i.row() for i in self.doe_table.selectedIndexes()},
                      reverse=True)
        for r in rows:
            self.doe_table.removeRow(r)

    def clear_doe_table(self):
        self.doe_table.setRowCount(0)
        self.doe_results.setRowCount(0)
        self.lbl_doe_status.setText("—")

    def _get_doe_candidates(self):
        cands = []
        defaults = self._doe_current_values()
        for row in range(self.doe_table.rowCount()):
            vals = {}
            ok = True
            for col, key in enumerate(self._doe_param_names()):
                it = self.doe_table.item(row, col)
                try:
                    vals[key] = float(it.text()) if it else defaults[key]
                except (ValueError, TypeError):
                    ok = False
                    break
            if ok:
                cands.append(vals)
        return cands

    def run_doe_optimization(self):
        """Старт перебора: инициализирует поколения и запускает первое."""
        if not self._optimization_ready():
            return
        self._doe_gen_index = 1
        self._doe_gen_total = max(1, int(self.doe_generations.value()))
        self._doe_best_overall = None
        self._doe_gen_results = []
        self._launch_doe_generation(interactive=True)

    def _launch_doe_generation(self, interactive: bool = False):
        """Одно поколение перебора (ТЗ п.5: несколько поколений)."""
        # === лицензия (та же проверка, что и у обычной оптимизации) ===
        if self._license is None:
            QMessageBox.warning(self, "Лицензия", "Модуль лицензирования недоступен.")
            return
        allowed, reason = self._license.acquire_run_token()
        if not allowed:
            QMessageBox.warning(self, "Лицензия", reason)
            self.log_text.append(f"{reason}")
            return
        cands = self._get_doe_candidates()
        if not cands:
            if interactive:
                QMessageBox.warning(self, "Перебор вариантов",
                                    "Таблица вариантов пуста или содержит "
                                    "некорректные значения. Добавьте строки "
                                    "кнопкой «Из текущих параметров» или "
                                    "сгенерируйте сетку «Сетка вариантов».")
            else:
                self.log_text.append("Внимание: Перебор остановлен: нет вариантов")
                self._finish_doe()
            return
        if not self.bodies:
            QMessageBox.warning(self, "Ошибка", "Загрузите геометрию.")
            return
        if not self.validate_rules_before_run():
            return
        ref_data = self.calculate_reference_data()
        flight_points = self._get_opt_points()
        if self.flap_enabled.isChecked():
            self.log_text.append("Внимание: каждое положение закрылка получает свою сетку. Сохранность щели и сходимость по шагу проверьте отдельно; стационарный расчёт не описывает всю нестационарную вихревую картину.")
        if any(p.flap_angle is not None or p.flap_slide is not None or p.flap_kind is not None
               for p in flight_points) and not self.flap_enabled.isChecked():
            self.log_text.append('Внимание: сначала включите закрылок и сгенерируйте крыло.')
            return
        if self.flap_enabled.isChecked():
            for cand in cands:
                cand['flap_kind'] = self.flap_kind.currentData()
                cand['flap_slide'] = (self.flap_slide.value() if self.flap_kind.currentData() == 'slotted' else 0)
        self.btn_start_doe.setEnabled(False)
        self.btn_start_opt.setEnabled(False)
        if getattr(self, "_doe_gen_index", 1) <= 1:
            self.invalidate_mesh("запущен перебор крыла")
            self.doe_results.setRowCount(0)
        gen = getattr(self, "_doe_gen_index", 1)
        total = getattr(self, "_doe_gen_total", 1)
        prefix = (f"Поколение {gen}/{total}: " if total > 1 else "")
        self.lbl_doe_status.setText(f"{prefix}перебор {len(cands)} "
                                    f"вариантов...")
        self.log_text.append(f"{prefix}запуск {len(cands)} вариантов")
        self.progress.setVisible(True)
        self.progress.setValue(0)
        active_markers = [b["role"] for b in self.bodies if b.get("visible", True)]
        self.opt_worker = OptimizationWorker(
            target_cl=self.opt_target_cl.value(),
            target_k=self.opt_target_k.value(),
            physics=self.get_physics(),
            solver=self.get_solver(),
            initial_params=self._doe_current_values(),
            rule_set=self.rule_set,
            flight_points=flight_points,
            ref_data=ref_data,
            body_markers=active_markers,
            candidates=cands,
            cpu_cores=self._resolve_cores_for_level(),
            symmetry_planes=self.get_symmetry_plane_axes(),
        )
        self.opt_worker.log_signal.connect(self.log_text.append)
        self.opt_worker.progress_signal.connect(self._set_progress)
        self.opt_worker.opt_finished.connect(self.on_doe_finished)
        self.opt_worker.update_geometry_signal.connect(self._update_geometry_from_opt)
        self.opt_worker.variant_ready.connect(self._on_doe_variant_ready)
        self.opt_worker.start()

    def _on_doe_variant_ready(self, info):
        try:
            row = self.doe_results.rowCount()
            self.doe_results.insertRow(row)
            idx = int(info.get("index", row)) + 1
            self.doe_results.setItem(row, 0, QTableWidgetItem(f"#{idx}"))
            self.doe_results.setItem(
                row, 1, QTableWidgetItem(f"{float(info.get('cl_weighted', 0.0)):.4f}"))
            self.doe_results.setItem(
                row, 2, QTableWidgetItem(f"{float(info.get('k_weighted', 0.0)):.2f}"))
            item = QTableWidgetItem("OK" if info.get("ok") else "отклонено")
            item.setForeground(QColor("#182a32"))
            if info.get("ok"):
                item.setBackground(QColor(200, 255, 200))
            else:
                item.setBackground(QColor(255, 220, 220))
                item.setToolTip(str(info.get("rejected_reason", "")))
            self.doe_results.setItem(row, 3, item)
        except Exception:
            pass

    def on_doe_finished(self, best):
        self.progress.setVisible(False)
        gen = getattr(self, "_doe_gen_index", 1)
        total = getattr(self, "_doe_gen_total", 1)
        if best and best.get("k_weighted"):
            prev = getattr(self, "_doe_best_overall", None)
            # Между поколениями сравниваем по score (K − штрафы − цели):
            # сравнение по голому K могло вернуть вариант, который
            # проиграл по правилам/целям внутри своего поколения.
            if prev is None or float(best.get("score", -1e18)) > float(
                    prev.get("score", -1e18)):
                self._doe_best_overall = best
            self._doe_gen_results.append(
                {"gen": gen, "k": float(best["k_weighted"]),
                 "cl": float(best.get("cl_weighted", 0.0)),
                 "params": {k: best.get(k) for k in self._doe_param_names()}})
        # есть ещё поколения и есть из чего стартовать — сужаем диапазон
        if gen < total and getattr(self, "_doe_best_overall", None):
            try:
                from optimization.doe import make_plan, next_generation
                ranges = next_generation(
                    self._doe_best_overall,
                    getattr(self, "_doe_ranges", None) or {},
                    shrink=float(self.doe_shrink.value()))
                rows = make_plan(getattr(self, "_doe_plan", None)
                                 or "Полный факторный",
                                 self._doe_best_overall, ranges,
                                 n_levels=int(getattr(self, "_doe_levels", 3)),
                                 n_samples=int(getattr(self, "_doe_samples", 9)))
            except Exception as e:
                self.log_text.append(f"Внимание: Не удалось построить следующее "
                                     f"поколение: {e}")
                rows = []
            if rows:
                self._doe_ranges = ranges
                self._fill_doe_table(rows)
                self._doe_gen_index = gen + 1
                self.log_text.append(
                    f"Поколение {gen + 1}: диапазоны сужены до "
                    + ", ".join(f"{k} {v[0]:g}…{v[1]:g}"
                                for k, v in ranges.items()))
                self._launch_doe_generation(interactive=False)
                return
        self._finish_doe()

    def _finish_doe(self):
        """Завершение перебора: лучший вариант по всем поколениям."""
        self.btn_start_doe.setEnabled(True)
        self.btn_start_opt.setEnabled(True)
        self.progress.setVisible(False)
        best = getattr(self, "_doe_best_overall", None)
        gens = getattr(self, "_doe_gen_results", [])
        if len(gens) > 1:
            self.log_text.append(
                "Поколения: " + " → ".join(f"{g['k']:.1f}" for g in gens))
        if best and best.get("k_weighted"):
            text = (f"Готово: Лучший вариант: span={best.get('span', 0):.2f} м, "
                    f"cr={best.get('chord_root', 0):.2f} м, "
                    f"ct={best.get('chord_tip', 0):.2f} м, "
                    f"sweep={best.get('sweep', 0):.1f}° → "
                    f"Cl={best.get('cl_weighted', 0):.3f}, "
                    f"K={best.get('k_weighted', 0):.1f}")
            self.lbl_doe_status.setText(text)
            self.log_text.append(f"{text}")
            if not self._show_best_wing(best):
                self.lbl_doe_status.setText("Не удалось показать лучший вариант")
        else:
            self.lbl_doe_status.setText("Ошибка: Допустимых вариантов не найдено")
        if self.opt_worker:
            self.opt_worker.deleteLater()
            self.opt_worker = None

    def _on_cpu_slider_changed(self, value):
        """При изменении слайдера — если анализ идёт, ставим в очередь."""
        cores = max(1, value)
        self.spin_cpu_cores.blockSignals(True)
        self.spin_cpu_cores.setValue(cores)
        self.spin_cpu_cores.blockSignals(False)
        # Расчёт уже запущен — новое число ядер применится на следующем этапе
        # (SessionRunner читает session.cpu_cores при подготовке каждого кейса).
        runner = getattr(self, "session_runner", None)
        running = runner is not None and getattr(runner, "isRunning", lambda: False)()
        if running:
            self.log_text.append(
                f"Изменение числа ядер на {cores} применится при следующем этапе.")
        else:
            self.log_text.append(f"Готово: Применено ядер CPU: {cores}")
        self._refresh_load_status_label()



    # =============================================================
    # ЭКСПОРТ / ВИЗУАЛИЗАЦИЯ
    # =============================================================
    def polar_csv_text(self, lineterminator="\r\n"):
        """Поляра как текст CSV с заголовком AoA,Cl,Cd,Cm,L/D.

        Один и тот же текст уходит и в файл («CSV…»), и в
        буфер обмена («Копировать»), поэтому содержимое файла и
        вставки всегда совпадает. Точки с ошибкой пропускаются: у них
        нет достоверных Cl/Cd/Cm.
        """
        buf = io.StringIO()
        w = csv.DictWriter(buf, fieldnames=["AoA", "Cl", "Cd", "Cm", "L/D"],
                           lineterminator=lineterminator)
        w.writeheader()
        for r in self._active_rows():
            if not r.get('error', True) and r.get("converged") is not False:
                cl, cd = r.get('cl', 0), r.get('cd', 0)
                w.writerow({"AoA": r.get('aoa', 0), "Cl": cl, "Cd": cd,
                            "Cm": r.get('cm', 0),
                            "L/D": cl / cd if cd > 0 else 0})
        return buf.getvalue()

    def copy_polar_csv(self):
        """Скопировать поляру в буфер обмена (AoA,Cl,Cd,Cm,L/D)."""
        if not self.all_results:
            return
        # \n, а не \r\n: в файл CSV переводы строк пишет csv-модуль, а при
        # вставке из буфера в блокнот или таблицу лишние \r только мешают.
        text = self.polar_csv_text(lineterminator="\n")
        n_rows = text.count("\n") - 1
        if n_rows <= 0:
            self.log_text.append(
                "Внимание: копировать нечего — все точки завершены с ошибкой.")
            return
        QApplication.clipboard().setText(text)
        self.log_text.append(
            f"Готово: скопировано строк: {n_rows} (AoA,Cl,Cd,Cm,L/D)")

    def clear_log(self):
        """Очистить окно лога."""
        self.log_text.clear()

    def save_polar_csv(self):
        if not self.all_results:
            return
        os.makedirs(RESULTS_DIR, exist_ok=True)
        path = os.path.join(
            RESULTS_DIR, f"polar_{datetime.now().strftime('%Y%m%d_%H%M%S')}.csv")
        with open(path, 'w', newline='', encoding='utf-8') as f:
            f.write(self.polar_csv_text())
        QMessageBox.information(self, "Готово", f"Сохранено: {path}")

    def _refresh_flow_points(self, preferred=None):
        # Never guess from directory timestamps: another project may be newer.
        box = self.flow_point
        previous = preferred or box.currentData()
        blocked = box.blockSignals(True)
        try:
            box.clear()
            if (self.session and self.session is not self._stale_flow_session
                    and self.session.results == self.all_results):
                for i, row in enumerate(self.all_results):
                    if row.get("error") or self.table.isRowHidden(i):
                        continue
                    directory = self.session.case_dir_for(i)
                    if not directory:
                        continue
                    for name in ("surface_flow.vtu", "surface_flow.vtu.vtu",
                                 "surface_flow.vtk", "surface.vtu", "surface.vtk"):
                        path = os.path.join(directory, name)
                        if os.path.isfile(path):
                            warning = " ⚠" if row.get("converged") is False else ""
                            box.addItem(f"{i+1} · α={row.get('aoa', '?')}°{warning}", path)
                            break
            manual = getattr(self, "_manual_surface", None)
            if manual and box.findData(manual) < 0:
                box.addItem(os.path.basename(manual), manual)
            if previous and box.findData(previous) >= 0:
                box.setCurrentIndex(box.findData(previous))
            box.setEnabled(bool(box.count()))
        finally:
            box.blockSignals(blocked)
        self._select_flow_point()

    def _select_flow_point(self, *_):
        path = self.flow_point.currentData()
        self.flow_point.setToolTip(path or "")
        if path and path == self.surface_path and self.current_surface_mesh is not None:
            self.render_flow_scene()
            return
        if path:
            self._load_surface(path)
        else:
            self._discard_flow_scene()
            self.flow_quality.setText(tr("Нет поверхности для выбранного режима. Откройте файл поверхности VTU или VTK."))

    def _discard_flow_scene(self):
        had_surface = self.current_surface_mesh is not None
        self._clear_surface()
        if had_surface:
            self._draw_flow_bodies()
            self.plotter.render()

    def _field_controls(self, mode):
        cut = mode in ("Завихренность", "Сечение")
        self.field_position.setEnabled(cut or mode == "След по X")
        self.field_axis.setEnabled(cut)
        self.slice_slider.setEnabled(cut or mode == "След по X")
        self.iso_level.setEnabled(mode in ("Изобара","Изоскорость"))
        self.wake_reference.setEnabled(mode == "След по X")

    def _slide_section(self, position):
        if self.current_volume_mesh is None:
            self.render_flow_scene()
        if self.current_volume_mesh is None:
            return
        axis = "x" if self.field_mode.currentText() == "След по X" else self.field_axis.currentText()
        low, high = np.array(self.current_volume_mesh.bounds).reshape(3, 2)["xyz".index(axis)]
        self.field_position.setValue(low + (high-low)*position/1000)

    def _compare_flow(self):
        if not getattr(self, "surface_path", None):
            QMessageBox.information(self, "Сравнение", "Откройте первую поверхность.")
            return
        other, _ = QFileDialog.getOpenFileName(self, "Вторая поверхность", self.latest_case_dir,
                                               "VTK (*.vtu *.vtk *.vtp)")
        if other:
            self._show_comparison([self.surface_path, other])

    def _flow_series(self):
        from pathlib import Path
        from ui.flow_compare import angle
        folder = QFileDialog.getExistingDirectory(self, "Папка одной поляры", self.latest_case_dir or "")
        if not folder:
            return
        try:
            files = [p for p in Path(folder).rglob("surface_flow.vtu*")
                     if p.name in ("surface_flow.vtu","surface_flow.vtu.vtu")]
            angles = [angle(p) for p in files]
            if (len(files)<2 or None in angles or not np.isfinite(angles).all()
                    or len(set(angles)) != len(angles)):
                raise ValueError("Нужны разные AOA в config.cfg и surface_flow.vtu для каждой точки.")
            self._show_comparison(sorted(files,key=angle))
        except Exception as exc:
            QMessageBox.warning(self, "Серия", str(exc))

    def _show_comparison(self, files):
        from ui.flow_compare import Compare
        try:
            Compare(self, files).exec_()
        except Exception as exc:
            QMessageBox.warning(self, "Сравнение", str(exc))

    def _open_surface(self):
        path, _ = QFileDialog.getOpenFileName(self, "Поверхность SU2", "", "VTK (*.vtu *.vtk *.vtp)")
        if path:
            self._manual_surface = path
            self._refresh_flow_points(path)

    def _save_scene(self):
        path, _ = QFileDialog.getSaveFileName(self, "Вид 3D", "view.png", "PNG (*.png)")
        if path:
            try:
                self.plotter.screenshot(path)
            except Exception as exc:
                QMessageBox.warning(self, "Снимок", str(exc))

    def _plot_chord(self):
        from postprocessing.fields import chord
        if self.current_surface_mesh is None:
            QMessageBox.information(self, "Cp", "Откройте поверхность SU2.")
            return
        y = self.field_position.value()
        try:
            x, cp = chord(self.current_surface_mesh, y)
            ax = self.plot_canvas.axes1
            ax.clear()
            ax.scatter(x, cp, s=6)
            ax.set(xlabel="x/c", ylabel="Cp", title=f"Сечение всей поверхности Y={y:g} м")
            ax.invert_yaxis()
            self.plot_canvas.draw()
            self.bottom_tabs.setCurrentWidget(self.plot_canvas)
        except Exception as exc:
            QMessageBox.warning(self, "Cp", str(exc))

    def _load_surface(self, surface_file):
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            mesh = pv.read(surface_file)
            self.latest_case_dir = os.path.dirname(surface_file)
            self.current_surface_mesh = mesh
            self.surface_path = surface_file
            from postprocessing.fields import result_note
            self.flow_quality.setText(result_note(surface_file))
            self.current_volume_mesh = None
            self.render_flow_scene()
        except Exception as e:
            self._discard_flow_scene()
            message = tr("Не удалось открыть поверхность") + f" · {e}"
            self.flow_quality.setText(message)
            self.log_text.append(message)
        finally:
            QApplication.restoreOverrideCursor()

    def _draw_flow_bodies(self):
        self.hide_gizmo()
        self.plotter.clear()
        self.plotter.add_axes()
        for b in self.bodies:
            if b.get("visible", True):
                b["actor"] = self.plotter.add_mesh(b["mesh"], color=b.get("color", (0.5, 0.5, 0.5)),
                                      opacity=0.7, show_edges=self.model_edges)
                if b.get("scene_hidden"):
                    b["actor"].SetVisibility(False)

    def render_flow_scene(self, *args):
        if self.current_surface_mesh is None:
            return
        try:
            self._render_flow_scene()
        except Exception as exc:
            self.probe_info.setText(str(exc))
            self.log_text.append(f"Ошибка отображения поля · {exc}")

    def _render_flow_scene(self):
        # Переключение карты поля перерисовывает сцену целиком, а clear()
        # убирает все актёры — вместе с этим уезжает и вид. Пользователь
        # крутит модель один раз и ожидает, что смена отображаемой величины
        # не сдвинет её с места, поэтому камеру запоминаем и возвращаем.
        saved_camera = None
        if self._flow_scene_ready:
            try:
                saved_camera = self.plotter.camera.copy()
            except Exception:
                saved_camera = None
        self._draw_flow_bodies()
        from postprocessing.fields import arrows, velocity_scene, flow_fields
        self.probe_mesh = None
        self.flow_range.clear()
        mode = self.field_mode.currentText()
        if (self.chk_show_volume.isChecked() or mode != "Поверхность") and self.latest_case_dir:
            if self.current_volume_mesh is None:
                # SU2 7.x: при VOLUME_FILENAME= flow пишет flow.vtu;
                # при VOLUME_FILENAME= flow.vtu пишет flow.vtu.vtu.
                # Поддерживаем оба варианта для совместимости.
                for vf in ("vol_solution.vtu", "flow.vtu", "flow.vtu.vtu"):
                    vp = os.path.join(self.latest_case_dir, vf)
                    if os.path.exists(vp):
                        try:
                            self.current_volume_mesh = pv.read(vp)
                        except Exception as exc:
                            self.probe_info.setText(str(exc))
                            return
                        break
            if self.chk_show_volume.isChecked() and self.current_volume_mesh is not None:
                self.plotter.add_mesh(self.current_volume_mesh, color="lightgray",
                                      opacity=0.05, style="wireframe")
        surface = self.current_surface_mesh
        field = self.combo_scalar.currentText()
        self.probe_info.clear()
        try:
            if mode in ("Завихренность", "След по X", "Изобара", "Изоскорость"):
                from postprocessing.fields import volume_view
                if self.current_volume_mesh is None:
                    raise ValueError("Рядом с поверхностью нужен flow.vtu")
                surface, field = volume_view(self.current_volume_mesh, mode, self.field_axis.currentText(),
                    self.field_position.value(), self.iso_level.value(), self.wake_reference.value())
                if not surface.n_points:
                    raise ValueError("Пустая изоповерхность")
                self.plotter.add_mesh(self.current_surface_mesh, color="silver", opacity=.4)
            elif mode != "Поверхность":
                if self.current_volume_mesh is None:
                    raise ValueError("Откройте поверхность рядом с файлом flow.vtu")
                surface = velocity_scene(self.current_volume_mesh, surface, mode,
                                         self.field_axis.currentText(), self.field_position.value())
                if not surface.n_points:
                    raise ValueError("Нет данных для выбранного вида")
                if mode == "Вихри Q > 0":
                    field = "Q-criterion"
                if mode == "Обратное течение":
                    field = "Ux"
                if mode == "Линии тока":
                    field = "Velocity"
                    self.plotter.add_mesh(self.current_surface_mesh, color="silver", opacity=.6)
            selectable = mode in ("Поверхность", "Сечение")
            names = flow_fields(surface) if selectable else [field]
            if field not in names:
                field = next((name for name in ("Pressure_Coefficient", "Pressure", "Mach", "Velocity")
                              if name in names), names[0] if names else "")
            previous = self.combo_scalar.blockSignals(True)
            try:
                self.combo_scalar.clear()
                self.combo_scalar.addItems(names)
                self.combo_scalar.setCurrentText(field)
                self.combo_scalar.setEnabled(selectable and bool(names))
            finally:
                self.combo_scalar.blockSignals(previous)
            if self.chk_show_arrows.isChecked():
                try:
                    self.plotter.add_mesh(arrows(surface), color="navy", show_scalar_bar=False)
                except ValueError as exc:
                    self.probe_info.setText(str(exc))
        except Exception as exc:
            self.probe_info.setText(str(exc))
            self.combo_scalar.setEnabled(False)
            self.plotter.render()
            return
        self.probe_mesh = surface
        if field and field in surface.array_names:
            if field in surface.point_data:
                arr = np.asarray(surface.point_data[field])
            elif field in surface.cell_data:
                arr = np.asarray(surface.cell_data[field])
            else:
                arr = np.array([])
            n_points, n_cells = surface.n_points, surface.n_cells
            valid_data = False
            if arr.size > 0:
                if arr.ndim == 2 and arr.shape[1] == 3:
                    surface = surface.copy(deep=False)
                    mag = np.linalg.norm(arr, axis=1)
                    scalar_name = f"{field}_mag"
                    if field in surface.point_data:
                        surface.point_data[scalar_name] = mag
                    else:
                        surface.cell_data[scalar_name] = mag
                    valid_data = True
                elif arr.ndim == 1 and (len(arr) == n_points or len(arr) == n_cells):
                    scalar_name = field
                    valid_data = True
                else:
                    self.log_text.append(f"Внимание: Поле {field}: неправильный размер {arr.shape}")
            if valid_data:
                values = mag if arr.ndim == 2 else arr
                finite = values[np.isfinite(values)]
                if not finite.size:
                    self.flow_range.setText("Нет конечных значений поля")
                    self.plotter.render()
                    return
                self.flow_range.setText(
                    f"{scalar_name} · мин. {finite.min():.6g} · макс. {finite.max():.6g}")
                self.plotter.add_mesh(surface, scalars=scalar_name, cmap="jet",
                                      scalar_bar_args=dict(position_x=.16, position_y=.03,
                                                           width=.68, height=.12, n_labels=3,
                                                           fmt="%.4g", title_font_size=13,
                                                           label_font_size=11))
            else:
                self.plotter.add_mesh(surface, color="lightblue", show_edges=True)
                self.log_text.append(f"Внимание: Не удалось отобразить поле {field}")
        else:
            self.plotter.add_mesh(surface, color="lightblue", show_edges=True)
        self.update_flow_arrow()
        if saved_camera is not None:
            try:
                self.plotter.camera = saved_camera
            except Exception:
                pass
        self._flow_scene_ready = True
        self.plotter.render()

    def update_flow_arrow(self):
        if self.flow_arrow_actor:
            try:
                self.plotter.remove_actor(self.flow_arrow_actor)
            except Exception:
                pass
            self.flow_arrow_actor = None
        bounds = [b["mesh"].bounds for b in self.bodies if b.get("mesh") is not None]
        if not bounds:
            return
        size = max(max(b[1] for b in bounds) - min(b[0] for b in bounds),
                   max(b[3] for b in bounds) - min(b[2] for b in bounds),
                   max(b[5] for b in bounds) - min(b[4] for b in bounds))
        if size < 1e-6:
            return
        cx = (min(b[0] for b in bounds) + max(b[1] for b in bounds)) / 2
        cy = (min(b[2] for b in bounds) + max(b[3] for b in bounds)) / 2
        cz = (min(b[4] for b in bounds) + max(b[5] for b in bounds)) / 2
        aoa_rad = math.radians(self.input_aoa.value())
        dir_vec = [math.cos(aoa_rad), 0.0, math.sin(aoa_rad)]
        arrow = pv.Arrow(
            start=[cx - dir_vec[0] * size * .85, cy, cz - dir_vec[2] * size * .85],
            direction=dir_vec, scale=size * .28)
        self.flow_arrow_actor = self.plotter.add_mesh(arrow, color="#16807a",pickable=False)
        self.plotter.render()

    # =============================================================
    # ФИЗИКА / СОЛВЕР
    # =============================================================
    def update_isa(self):
        T, P, rho, a = isa_atmosphere(self.input_alt.value())
        self.lbl_isa.setText(
            f"{T:.1f} K  ·  {P/1000:.2f} {tr('кПа')}  ·  {rho:.3f} {tr('кг/м³')}  ·  M {self.input_speed.value()/a:.3f}")
        dirty = (self.input_speed.value(),self.input_alt.value(),self.input_aoa.value()) != (
            self.flight.speed_m_s,self.flight.altitude_m,self.flight.aoa_deg)
        self.btn_apply_flight.setEnabled(dirty)
        if hasattr(self, "theme_action"):
            studio.update_steps(self)
        self.btn_apply_flight.setText(tr('Применить условия полёта' if dirty else 'Условия применены'))

    def resizeEvent(self,event):
        super().resizeEvent(event)
        if getattr(self,"tour",None):
            self.tour.setGeometry(self.rect())
            self.tour.position()

    def get_physics(self):
        # Источник истины — self.flight; синхронизируем с полями UI,
        # чтобы get_physics() работал даже если пользователь не нажал «Применить».
        # (поведение совпадает с прежним — раньше поля напрямую читались)
        self.flight.speed_m_s = float(self.input_speed.value())
        self.flight.altitude_m = float(self.input_alt.value())
        self.flight.aoa_deg = float(self.input_aoa.value())
        self.update_isa()
        return self.flight.to_physics_dict()

    def get_solver(self) -> str:
        """Возвращает тип решателя для config.cfg.

        T4: добавлен RANS SST (idx=2). Для совместимости со старыми
        вызовами возвращаем "RANS" для обоих вязких режимов — выбор
        SA/SST пробрасывается отдельно через session.turb_model.
        """
        idx = self.combo_solver.currentIndex()
        if idx == 1:
            return "RANS"
        if idx == 2:
            return "RANS"
        if idx == 3:
            return "INC_EULER"
        if idx == 4:
            return "INC_RANS"
        if idx == 5:
            return "INC_RANS"
        return "EULER"

    def get_turb_model(self) -> str:
        """Возвращает 'SA' или 'SST' (T4). По умолчанию 'SA'."""
        try:
            idx = int(self.combo_solver.currentIndex())
        except Exception:
            return "SA"
        if idx in (2, 5):
            return "SST"
        return "SA"

    def update_mode_ui(self):
        single = self.rb_single.isChecked()
        self.input_aoa.setEnabled(single)
        self.input_aoa_start.setEnabled(not single)
        self.input_aoa_end.setEnabled(not single)
        self.input_aoa_step.setEnabled(not single)

    def update_wing_aero_params(self):
        span = self.w_span.value()
        cr = self.w_chord_root.value()
        ct = self.w_chord_tip.value()
        if span > 0 and cr > 0 and ct > 0:
            S = 0.5 * (cr + ct) * span
            self.log_text.append(
                f"Крыло: S={S:.2f}м², λ={span ** 2 / S:.2f}, η={cr / ct:.2f}")

    # =============================================================
    # ПРАВИЛА
    # =============================================================
    def validate_rules_before_run(self):
        if not self.rule_set.rules:
            return True
        conflicts = self.rule_set.check_consistency()
        if conflicts:
            msg = "\n".join(conflicts)
            QMessageBox.critical(self, "Конфликт правил",
                                 f"Набор правил противоречив:\n\n{msg}")
            self.log_text.append("Ошибка: Расчёт остановлен: конфликт правил.")
            return False
        params = self._collect_current_params()
        result = self.rule_set.check_all(params)
        self.log_text.append("\nПроверка правил:")
        for msg in result["messages"]:
            self.log_text.append(msg)
        if not result["passed"]:
            details = "\n".join(f"• {v['rule']} — {v['violation']:.3f}"
                                for v in result["hard_violations"])
            QMessageBox.critical(self, "Нарушены жёсткие правила",
                                 f"Расчёт остановлен.\n\n{details}")
            return False
        if result["soft_violations"]:
            self.log_text.append(
                f"Внимание: Мягких нарушений: {len(result['soft_violations'])}, "
                f"штраф={result['penalty']:.3f}")
        return True

    def load_rule_preset(self):
        name = self.combo_preset.currentText()
        if name in PRESETS:
            self.rule_set = PRESETS[name]()
            self.update_rules_table()
            self.log_text.append(f"Готово: Загружен пресет: {name} "
                                 f"({len(self.rule_set.rules)} правил)")

    def apply_rule_units(self, length_unit, angle_unit, mass_unit):
        """Применяет выбор единиц (длина/углы/масса) к таблице правил."""
        self._rule_units = {"length": length_unit, "angle": angle_unit,
                            "mass": mass_unit}
        self.update_rules_table()
        self.log_text.append(
            "Единицы значений правил: длина %s, углы %s, масса %s "
            "(внутри хранится в м, °, кг)"
            % (length_unit, angle_unit, mass_unit))

    def update_rules_table(self):
        self.rules_table.setRowCount(0)
        for rule in self.rule_set.rules:
            row = self.rules_table.rowCount()
            self.rules_table.insertRow(row)
            self.rules_table.setItem(row, 0, QTableWidgetItem(rule.name))
            self.rules_table.setItem(row, 1, QTableWidgetItem(rule.parameter))
            self.rules_table.setItem(row, 2, QTableWidgetItem(rule.operator.value))
            dim = RULE_PARAM_DIMENSION.get(str(rule.parameter).strip())
            if dim:
                units = getattr(self, "_rule_units",
                                dict(DEFAULT_RULE_UNITS))
                val_str = rule_display_value(rule.value, dim,
                                             units.get(dim, ""))
            else:
                val_str = (f"[{rule.value[0]}, {rule.value[1]}]"
                           if isinstance(rule.value, list)
                           else str(rule.value))
            item = QTableWidgetItem(val_str)
            if dim:
                item.setToolTip("Значение показано в выбранных единицах; "
                                "внутри хранится в базовой (м, °, кг)")
            self.rules_table.setItem(row, 3, item)
            self.rules_table.setItem(row, 4, QTableWidgetItem(rule.severity.value))
            chk = QCheckBox()
            chk.setChecked(rule.enabled)
            chk.stateChanged.connect(
                lambda state, rn=rule.name: self.toggle_rule(rn, state == Qt.Checked))
            self.rules_table.setCellWidget(row, 5, chk)

    def toggle_rule(self, name, enabled):
        for rule in self.rule_set.rules:
            if rule.name == name:
                rule.enabled = enabled
                break

    def show_goals_dialog(self):
        """Мастер целей «Какое крыло хочешь?» → правила в набор."""
        try:
            from ui.goals_dialog import GoalsDialog
        except Exception as e:
            QMessageBox.warning(self, "Цели крыла",
                                "Мастер целей недоступен: %s" % e)
            return
        dlg = GoalsDialog(self)
        if dlg.exec_() != QDialog.Accepted:
            return
        rules = dlg.build_rules()
        if not rules:
            QMessageBox.information(
                self, "Цели крыла",
                "Не выбрано ни одной цели — правила не созданы.")
            return
        rule_set = getattr(self, "rule_set", None)
        if rule_set is None:
            QMessageBox.warning(self, "Цели крыла",
                                "Набор правил не инициализирован")
            return
        for r in rules:
            rule_set.remove(r.name)     # перезапись цели при повторе
            rule_set.add(r)
        self.update_rules_table()
        self.log_text.append(
            "Цели крыла → правила (%d): %s"
            % (len(rules), ", ".join(r.name for r in rules)))

    def add_rule_dialog(self):
        dialog = QDialog(self)
        dialog.setWindowTitle("Новое правило")
        dialog.setMinimumWidth(400)
        form = QFormLayout(dialog)
        name_edit = QLineEdit("Новое правило")
        param_combo = QComboBox()
        param_combo.addItems([
            "span", "chord_root", "chord_tip", "sweep",
            "aspect_ratio", "taper_ratio", "area", "mass",
            "cl", "cd", "cm", "k", "mach", "reynolds",
        ])
        param_combo.setEditable(True)
        op_combo = QComboBox()
        for op in RuleOperator:
            op_combo.addItem(op.value, op)
        val_edit = QLineEdit("10.0")
        val_edit.setToolTip("Для BETWEEN: '5.0, 15.0'")
        # Единицы значения — как в COMSOL: набор определяется
        # размерностью параметра, в проект сохраняется базовая единица
        # (м, °, м², кг) — расчётные проверки этого не замечают.
        _PARAM_UNITS = {
            "span": (["м", "мм", "см", "дюйм"], [1.0, 0.001, 0.01, 0.0254]),
            "chord_root": (["м", "мм", "см", "дюйм"], [1.0, 0.001, 0.01, 0.0254]),
            "chord_tip": (["м", "мм", "см", "дюйм"], [1.0, 0.001, 0.01, 0.0254]),
            "sweep": (["°", "рад"], [1.0, 57.29577951308232]),
            "twist": (["°", "рад"], [1.0, 57.29577951308232]),
            "area": (["м²", "см²", "мм²"], [1.0, 1e-4, 1e-6]),
            "mass": (["кг", "т", "г"], [1.0, 1000.0, 0.001]),
            "mach": (["—"], [1.0]),
            "aspect_ratio": (["—"], [1.0]),
            "taper_ratio": (["—"], [1.0]),
            "cl": (["—"], [1.0]),
            "cd": (["—"], [1.0]),
            "cm": (["—"], [1.0]),
            "k": (["—"], [1.0]),
            "reynolds": (["—"], [1.0]),
        }
        unit_combo = QComboBox()
        unit_combo.addItems(_PARAM_UNITS.get("span", (["—"], [1.0]))[0])
        unit_combo.setVisible(False)
        _unit_row = form.rowCount()
        form.addRow("Единицы:", unit_combo)

        def _sync_units():
            param = param_combo.currentText().strip()
            items, _f = _PARAM_UNITS.get(param, (["—"], [1.0]))
            unit_combo.blockSignals(True)
            unit_combo.clear()
            unit_combo.addItems(items)
            # По умолчанию — единица, выбранная на вкладке «Полёт и
            # правила» для этой размерности.
            dim = RULE_PARAM_DIMENSION.get(param)
            if dim:
                cur = getattr(self, "_rule_units",
                              dict(DEFAULT_RULE_UNITS)).get(dim)
                if cur in items:
                    unit_combo.setCurrentText(cur)
            unit_combo.setVisible(len(items) > 1 or items != ["—"])
            unit_combo.blockSignals(False)
        param_combo.currentTextChanged.connect(_sync_units)
        _sync_units()
        sev_combo = QComboBox()
        for s in RuleSeverity:
            sev_combo.addItem(s.value, s)
        weight_spin = QDoubleSpinBox(); weight_spin.setRange(0.1, 10.0); weight_spin.setValue(1.0)
        desc_edit = QLineEdit("")
        form.addRow("Имя:", name_edit)
        form.addRow("Параметр:", param_combo)
        form.addRow("Оператор:", op_combo)
        form.addRow("Значение:", val_edit)
        form.addRow("Жёсткость:", sev_combo)
        form.addRow("Вес:", weight_spin)
        form.addRow("Описание:", desc_edit)
        btns = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        btns.accepted.connect(dialog.accept)
        btns.rejected.connect(dialog.reject)
        form.addRow(btns)
        if dialog.exec_() != QDialog.Accepted:
            return
        try:
            op = op_combo.currentData()
            val_str = val_edit.text().strip()
            if op == RuleOperator.BETWEEN:
                parts = [float(x.strip()) for x in val_str.split(",")]
                if len(parts) != 2:
                    raise ValueError("Для BETWEEN нужно два числа")
                value = parts
            else:
                value = float(val_str)
            # Перевод значения в базовую единицу параметра: в правиле
            # хранятся м / ° / м² / кг — выбранные единицы на хранение
            # не влияют (проверки правил работают в базовых).
            _items, _factors = _PARAM_UNITS.get(
                param_combo.currentText().strip(), (["—"], [1.0]))
            _factor = _factors[min(unit_combo.currentIndex(), len(_factors) - 1)] \
                if _factors else 1.0
            value = value * _factor
            if isinstance(value, list):
                value = [x * _factor for x in value]
            rule = Rule(name=name_edit.text(), parameter=param_combo.currentText(),
                        operator=op, value=value, severity=sev_combo.currentData(),
                        weight=weight_spin.value(), description=desc_edit.text())
            self.rule_set.add(rule)
            self.update_rules_table()
            self.log_text.append(f"Готово: Добавлено правило: {rule.name}")
        except Exception as e:
            QMessageBox.warning(self, "Ошибка", f"Не удалось создать правило: {e}")

    def remove_selected_rule(self):
        # Удаляем ВСЕ выделенные строки (Ctrl/Shift поддерживаются в QTableWidget).
        rows = sorted({idx.row() for idx in self.rules_table.selectedIndexes()},
                      reverse=True)
        if not rows:
            return
        names = []
        for r in rows:
            item = self.rules_table.item(r, 0)
            if item is not None:
                names.append(item.text())
        if not names:
            return
        # Без подтверждения — пользователь явно нажал «Удалить» или Delete.
        for r in rows:
            self.rules_table.removeRow(r)
        for rule in self.rule_set.rules:
            if rule.name in names:
                self.rule_set.rules.remove(rule)
        self.log_text.append(
            f"Удалено правил: {len(names)} ({', '.join(names)})"
        )

    def check_rules_consistency(self):
        conflicts = self.rule_set.check_consistency()
        if not conflicts:
            QMessageBox.information(self, "Проверка", "Готово: Конфликтов не найдено.")
            self.log_text.append("Готово: Набор правил непротиворечив.")
        else:
            msg = "\n".join(conflicts)
            QMessageBox.warning(self, "Найдены конфликты!", msg)
            self.log_text.append("Внимание: Конфликты в правилах:")
            for c in conflicts:
                self.log_text.append(f"   {c}")

    def validate_current_design(self):
        params = self._collect_current_params()
        result = self.rule_set.check_all(params)
        self.log_text.append("\n" + "=" * 50)
        self.log_text.append("ПРОВЕРКА ТЕКУЩЕЙ ГЕОМЕТРИИ")
        self.log_text.append("=" * 50)
        for msg in result['messages']:
            self.log_text.append(msg)
        self.log_text.append(f"\nИтог: penalty = {result['penalty']:.3f}")
        if result['passed']:
            QMessageBox.information(
                self, "Проверка",
                f"Готово: Все жёсткие правила соблюдены!\n\n"
                f"Мягких: {len(result['soft_violations'])}\n"
                f"Информ.: {len(result['info_violations'])}\n"
                f"Штраф: {result['penalty']:.3f}")
        else:
            details = "\n".join(f"• {v['rule']} ({v['violation']:.3f})"
                                for v in result['hard_violations'])
            QMessageBox.critical(self, "Нарушения!", f"Ошибка: Жёсткие правила:\n\n{details}")

    def _collect_current_params(self):
        physics = self.get_physics()
        span = self.w_span.value()
        cr = self.w_chord_root.value()
        ct = self.w_chord_tip.value()
        params = {
            'span': span, 'chord_root': cr, 'chord_tip': ct,
            'sweep': self.w_sweep.value(), 'twist': self.w_twist.value(),
            'mach': physics.get('mach', 0), 'reynolds': 0,
            'aspect_ratio': span * 2.0 / max(cr + ct, 1e-6),
            'taper_ratio': ct / max(cr, 1e-6),
            'area': 0.5 * (cr + ct) * span,
        }
        try:
            params['mass'] = float(sum(
                (b.get('mass') or 0.0) for b in (self.bodies or [])))
        except Exception:
            params['mass'] = 0.0
        if self.all_results:
            last = self.all_results[-1]
            if not last.get('error', True):
                params['cl'] = last.get('cl', 0)
                params['cd'] = last.get('cd', 0)
                params['cm'] = last.get('cm', 0)
                cd = max(last.get('cd', 0.0), 1e-9)
                params['k'] = last.get('cl', 0.0) / cd
        return params

    def save_rule_set(self):
        path, _ = QFileDialog.getSaveFileName(self, "Сохранить правила",
                                              "rules.json", "JSON (*.json)")
        if path:
            self.rule_set.save(path)
            self.log_text.append(f"Правила сохранены: {path}")

    def load_rule_set(self):
        path, _ = QFileDialog.getOpenFileName(self, "Загрузить правила", "",
                                              "JSON (*.json)")
        if path:
            try:
                self.rule_set = RuleSet.load(path)
                self.update_rules_table()
                self.log_text.append(f"Загружено правил: {len(self.rule_set.rules)}")
            except Exception as e:
                QMessageBox.critical(self, "Ошибка", str(e))

    # =============================================================
    # ТОЧКИ ОПТИМИЗАЦИИ
    # =============================================================
    def _fit_points_table_height(self):
        """Высота таблицы точек = по числу строк (растёт вниз)."""
        t = self.points_table
        grow = t.verticalHeader().defaultSectionSize() * max(
            t.rowCount(), 1) + 2 * t.frameWidth() + 6
        t.setMinimumHeight(min(max(grow, 120), 460))

    def add_opt_point(self):
        dialog = QDialog(self)
        dialog.setWindowTitle("Новая расчётная точка")
        form = QFormLayout(dialog)
        name_edit = QLineEdit("Взлёт")
        aoa_spin = QDoubleSpinBox(); aoa_spin.setRange(-15, 25); aoa_spin.setValue(8.0)
        weight_spin = QDoubleSpinBox(); weight_spin.setRange(0.1, 10.0); weight_spin.setValue(1.0)
        cl_spin = QDoubleSpinBox(); cl_spin.setRange(0.0, 2.5); cl_spin.setValue(0.45)
        k_spin = QDoubleSpinBox(); k_spin.setRange(1.0, 100.0); k_spin.setValue(15.0)
        form.addRow("Имя режима:", name_edit)
        form.addRow("Угол атаки (°):", aoa_spin)
        form.addRow("Вес (важность):", weight_spin)
        form.addRow("Цель CL фазы:", cl_spin)
        form.addRow("Цель K фазы:", k_spin)
        form.addRow(QLabel("Дополнительные поля V (км/ч), высота, масса и "
                           "механизация редактируются прямо в таблице после добавления."))
        btns = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        btns.accepted.connect(dialog.accept)
        btns.rejected.connect(dialog.reject)
        form.addRow(btns)
        if dialog.exec_() == QDialog.Accepted:
            row = self.points_table.rowCount()
            self.points_table.insertRow(row)
            self.points_table.setItem(row, 0, QTableWidgetItem(name_edit.text()))
            self.points_table.setItem(row, 1, QTableWidgetItem(f"{aoa_spin.value():.2f}"))
            self.points_table.setItem(row, 2, QTableWidgetItem(f"{weight_spin.value():.2f}"))
            self.points_table.setItem(row, 3, QTableWidgetItem(f"{cl_spin.value():.2f}"))
            self.points_table.setItem(row, 4, QTableWidgetItem(f"{k_spin.value():.1f}"))
            self._fit_points_table_height()

    def _get_opt_points(self):
        from optimization.multipoint import FlightPoint
        points = []
        def _cell_float(row, col):
            it = self.points_table.item(row, col)
            if it is None:
                return None
            t = (it.text() or "").strip().replace(",", ".")
            if not t:
                return None
            try:
                return float(t)
            except ValueError:
                return None
        for row in range(self.points_table.rowCount()):
            try:
                name = self.points_table.item(row, 0).text()
                aoa = float(self.points_table.item(row, 1).text())
                wt = self.points_table.item(row, 2).text()
                weight = float(wt) if wt else 1.0
                points.append(FlightPoint(name=name, aoa=aoa, weight=weight,
                                          target_cl=_cell_float(row, 3),
                                          target_k=_cell_float(row, 4),
                                          speed_m_s=(_cell_float(row, 5)/3.6 if _cell_float(row, 5) is not None else None),
                                          altitude_m=_cell_float(row, 6),
                                          mass_kg=_cell_float(row, 7),
                                          flap_angle=_cell_float(row, 8),
                                          flap_slide=_cell_float(row, 9),
                                          flap_kind=(self.points_table.item(row, 10).text().strip() if self.points_table.item(row, 10) and self.points_table.item(row, 10).text().strip() else None)))
            except Exception:
                continue
        if not points:
            points.append(FlightPoint(name="Default", aoa=self.input_aoa.value(),
                                      weight=1.0))
        return points

    def load_opt_points_preset(self, preset_name):
        self.points_table.setRowCount(0)
        presets = {
            "cruise": [("Крейсер", 3.0, 1.0)],
            "multi": [("Крейсер", 3.0, 1.0), ("Взлёт", 8.0, 0.7)],
        }
        for name, aoa, weight in presets.get(preset_name, []):
            row = self.points_table.rowCount()
            self.points_table.insertRow(row)
            self.points_table.setItem(row, 0, QTableWidgetItem(name))
            self.points_table.setItem(row, 1, QTableWidgetItem(f"{aoa:.2f}"))
            self.points_table.setItem(row, 2, QTableWidgetItem(f"{weight:.2f}"))
            self.points_table.setItem(row, 3, QTableWidgetItem("0.45"))
            self.points_table.setItem(row, 4, QTableWidgetItem("15.0"))
        self._fit_points_table_height()

    # =============================================================
    # МЕХАНИЗАЦИЯ / KINK
    # =============================================================
    def apply_flap_preset(self):
        """Явно сменить положение: создать новую геометрию; сетка старого
        положения недействительна и строится только по команде пользователя."""
        kind, angle, slide = self.flap_preset.currentData()
        self.flap_enabled.setChecked(True)
        self.flap_kind.setCurrentIndex(self.flap_kind.findData(kind))
        self.flap_deflection.setValue(angle)
        self.flap_slide.setValue(slide)
        self.generate_wing_mesh_parametric(self.w_span.value(),
            self.w_chord_root.value(), self.w_chord_tip.value())

    def _toggle_flap_controls(self, checked):
        self.flap_deflection.setEnabled(checked)
        self.flap_span_ratio.setEnabled(checked)
        self.flap_chord_ratio.setEnabled(checked)
        self.flap_kind.setEnabled(checked)
        self.flap_hinge_depth.setEnabled(checked)
        self.flap_slide.setEnabled(checked and self.flap_kind.currentData() == "slotted")

    def _toggle_slat_controls(self, checked):
        self.slat_deflection.setEnabled(checked)
        self.slat_span_ratio.setEnabled(checked)
        self.slat_slide.setEnabled(checked)

    def _toggle_kink_controls(self, state):
        checked = (state == Qt.Checked)
        self.w_kink_pos.setEnabled(checked)
        self.w_chord_kink.setEnabled(checked)
        self.w_sweep_outer.setEnabled(checked)

    # =============================================================
    # ОБСЛУЖИВАНИЕ / ИСТОРИЯ / БАЛАНСИРОВКА
    # =============================================================
    def cleanup_old_cases(self, days=7):
        cutoff = time.time() - days * 86400
        if not os.path.exists(WORK_DIR_BASE):
            return
        for d in os.listdir(WORK_DIR_BASE):
            path = os.path.join(WORK_DIR_BASE, d)
            if os.path.isdir(path) and os.path.getmtime(path) < cutoff:
                try:
                    shutil.rmtree(path)
                except Exception as e:
                    self.log_text.append(f"Внимание: Не удалось удалить {d}: {e}")

    def update_history_table(self):
        self.history_table.setRowCount(0)
        for rec in self.generation_history:
            row = self.history_table.rowCount()
            self.history_table.insertRow(row)
            self.history_table.setItem(row, 0, QTableWidgetItem(str(rec["id"])))
            self.history_table.setItem(row, 1, QTableWidgetItem(f"{rec['span']:.2f}"))
            self.history_table.setItem(row, 2, QTableWidgetItem(f"{rec['chord_root']:.2f}"))
            self.history_table.setItem(row, 3, QTableWidgetItem(f"{rec['chord_tip']:.2f}"))
            self.history_table.setItem(row, 4, QTableWidgetItem(f"{rec['sweep']:.1f}"))
            self.history_table.setItem(row, 5, QTableWidgetItem(f"{rec['twist']:.1f}"))
            self.history_table.setItem(row, 6, QTableWidgetItem(f"{rec['k']:.2f}"))
            btn_restore = QPushButton("Применить")
            btn_restore.clicked.connect(lambda checked, r=rec: self.restore_history_record(r))
            self.history_table.setCellWidget(row, 7, btn_restore)

    def restore_history_record(self, rec):
        self.w_span.setValue(rec["span"])
        self.w_chord_root.setValue(rec["chord_root"])
        self.w_chord_tip.setValue(rec["chord_tip"])
        self.w_sweep.setValue(rec["sweep"])
        self.w_twist.setValue(rec["twist"])
        self.generate_wing_mesh_parametric(rec["span"], rec["chord_root"],
                                           rec["chord_tip"])
        self.log_text.append(f"Откат к версии #{rec['id']}: размах {rec['span']:.2f}м")

    def clear_generation_history(self):
        self.generation_history.clear()
        self.update_history_table()
        self.log_text.append("История очищена.")

    def keyPressEvent(self, event):
        if event.key() == Qt.Key_Delete:
            # Удаление выделенных компонентов
            if self.bodies_table.hasFocus():
                self.remove_body()
                event.accept()
                return
            # Удаление выделенных правил (Delete прямо в таблице правил)
            if self.rules_table.hasFocus():
                self.remove_selected_rule()
                event.accept()
                return
        super().keyPressEvent(event)

    def cleanup_session_data(self):
        """Очистка промежуточных расчётов (ТЗ 4.1)."""
        dirs_to_delete = []
        if self.session and self.session.case_dirs:
            for d in self.session.case_dirs:
                if d and os.path.exists(d):
                    dirs_to_delete.append(d)
        if os.path.exists(WORK_DIR_BASE):
            for d in os.listdir(WORK_DIR_BASE):
                path = os.path.join(WORK_DIR_BASE, d)
                if os.path.isdir(path) and d.startswith("OPT_P"):
                    dirs_to_delete.append(path)
        for d in dirs_to_delete:
            try:
                shutil.rmtree(d)
                print(f"Удалена временная расчетная папка: {d}")
            except Exception:
                pass

    def reset_interface(self):
        """Сбрасывает интерфейс к начальному состоянию."""
        reply = QMessageBox.question(
            self, "Сброс интерфейса",
            "Сбросить все настройки к начальным значениям?\n\n"
            "Это НЕ удалит загруженную геометрию и результаты.\n"
            "Сбросятся: полётные условия, правила, параметры крыла,\n"
            "настройки решателя, плоскости симметрии.",
            QMessageBox.Yes | QMessageBox.No
        )
        if reply != QMessageBox.Yes:
            return

        # Полётные условия
        self.beam_settings = {}
        self.flight = FlightConditions()
        self.input_speed.setValue(self.flight.speed_m_s)
        self.input_alt.setValue(int(self.flight.altitude_m))
        self.input_aoa.setValue(self.flight.aoa_deg)
        if hasattr(self, 'combo_flight_preset'):
            self.combo_flight_preset.setCurrentIndex(self.combo_flight_preset.count()-1)
        self.update_isa()

        # Крыло
        self.w_span.setValue(10.0)
        self.w_chord_root.setValue(1.8)
        self.w_chord_tip.setValue(0.9)
        self.w_sweep.setValue(12)
        self.w_twist.setValue(2)
        self.w_naca.setText("2412")
        self.w_pos_x.setValue(3)
        self.w_pos_y.setValue(0)
        self.w_pos_z.setValue(0)
        self.chk_kink.setChecked(False)

        # Фюзеляж
        self.f_length.setValue(8)
        self.f_diameter.setValue(1.2)
        self.f_nose_ratio.setValue(0.25)
        self.f_tail_ratio.setValue(0.3)
        self.f_pos_x.setValue(0)
        self.f_pos_y.setValue(0)
        self.f_pos_z.setValue(0)

        # Механизация
        self.flap_enabled.setChecked(False)
        self.slat_enabled.setChecked(False)

        # Оперение
        self.hs_span.setValue(3.0)
        self.hs_chord.setValue(0.8)
        self.hs_sweep.setValue(15)
        self.hs_pos_x.setValue(6.5)
        self.hs_pos_z.setValue(0.0)
        self.elev_deflection.setValue(0.0)
        self.hs_auto.setChecked(False)
        self.vk_height.setValue(1.5)
        self.vk_chord.setValue(0.7)
        self.vk_sweep.setValue(20)
        self.vk_pos_x.setValue(6.0)
        self.vk_pos_z.setValue(0.0)

        # Решатель
        self.combo_solver.setCurrentIndex(0)
        self.combo_mesh_quality.setCurrentIndex(1)
        self.domain_shape.setCurrentIndex(0)
        self.domain_length.setValue(0)
        self.domain_radius.setValue(0)
        self.repair.setChecked(False)
        self.samples.setValue(220)
        self.move_step.setValue(.01)
        self.angle_step.setValue(5)

        # Нагрузка CPU/GPU
        self.slider_cpu_load.setValue(50)
        pass  # слайдера нагрузки GPU в интерфейсе нет
        self.spin_cpu_cores.setValue(0)
        pass  # выбора вычислителя в интерфейсе нет
        self._refresh_load_status_label()

        # RAMP. Галочки симметрии больше нет — состояние симметрии
        # определяется списком плоскостей, который чистится ниже.
        self.chk_use_ramp_aoa.setChecked(False)

        # Плоскости симметрии (3D)
        for p in list(self._symmetry_planes):
            self._remove_symmetry_plane(p["axis"])

        # Правила
        self.rule_set = RuleSet()
        self.update_rules_table()

        # Режим
        self.rb_single.setChecked(True)
        self.input_aoa_start.setValue(-2)
        self.input_aoa_end.setValue(12)
        self.input_aoa_step.setValue(2)

        # Оптимизация
        self.opt_target_cl.setValue(0.45)
        self.opt_target_k.setValue(15)
        if hasattr(self, 'points_table'):
            self.load_opt_points_preset("cruise")

        self.tree.setCurrentItem(self.item_components)

        self.log_text.append("Интерфейс сброшен к начальным значениям.")
        self.project_saved = False


    def closeEvent(self, event):
        chat = getattr(self, "_api_chat", None)
        if chat is not None and chat.busy():
            event.ignore()
            self.open_api_chat()
            chat.status.setText("Дождитесь завершения запроса")
            return
        if not self.project_saved:
            reply = QMessageBox.question(
                self, "Несохраненные изменения",
                "У вас есть несохраненные изменения в проекте.\n\n"
                "Сохранить проект перед закрытием?\n"
                "(При выходе без сохранения временные папки расчетов будут удалены)",
                QMessageBox.Yes | QMessageBox.No | QMessageBox.Cancel)
            if reply == QMessageBox.Yes:
                self.save_project()
                if not self.project_saved:
                    event.ignore()
                    return
            elif reply == QMessageBox.Cancel:
                event.ignore()
                return
            else:
                self.cleanup_session_data()
        self.log_text.append("Закрытие приложения...")
        if hasattr(self, 'session_runner') and self.session_runner \
                and self.session_runner.isRunning():
            self.session_runner.request_pause()
            self.session_runner.wait(10000)
        if hasattr(self, 'opt_worker') and self.opt_worker \
                and self.opt_worker.isRunning():
            self.opt_worker.stop()
        if hasattr(self, '_mesh_worker') and self._mesh_worker \
                and self._mesh_worker.isRunning():
            self._mesh_worker.cancel()
            self._mesh_worker.wait(5000)
        if hasattr(self, '_adapt_worker') and self._adapt_worker \
                and self._adapt_worker.isRunning():
            self._adapt_worker.wait(5000)
        if hasattr(self, 'plotter'):
            self.hide_gizmo()
            self.plotter.close()
        event.accept()


    # =============================================================
    # АЭРОУПРУГОСТЬ (ТЗ, средний приоритет)
    # =============================================================
    @staticmethod
    def _show_linked_values(group, values):
        for key, label in group.items():
            if key.endswith("_auto"):
                name = key[:-5]
                label.setText(f"{values[name]:.5g}{group[name].suffix()}" if name in values else "Авто")

    def _loads_changed(self, *_):
        self._last_structural = self._last_aeroelastic = None
        for group in (self.st_w, self.ae_w):
            self._show_linked_values(group, {})
            if group["out"].toPlainText():
                group["out"].clear()

    def _balance_changed(self, *_):
        self._last_balance = None
        self._last_balance_mass = 0.0
        self.mb_w["out"].clear()
        self._loads_changed()

    def _analysis_masses(self):
        """Единый выбор масс. Ручные значения сохраняем для отключения связи."""
        w = self.st_w
        total, wing = w["mass_aircraft"].value(), w["mass_wing"].value()
        source = "Масса ЛА и крыла заданы вручную."
        incomplete = False
        if w["mass_from_balance"].isChecked():
            items = self._balance_items(strict=True)
            incomplete = not items or any(row["mass"] == 0 for row in items)
            measured = sum(row["mass"] for row in items)
            if measured <= 0:
                source = "Балансировка без массы. Использовано поле «Масса ЛА» и масса крыла из прочности."
            else:
                total = measured
                names = [b["name"] for b in self.bodies if b.get("role") == "wing"]
                matched = [row for row in items if row["name"] in names]
                if (names and len(names) == len(set(names)) == len(matched)
                        and {row["name"] for row in matched} == set(names)
                        and all(row["mass"] > 0 for row in matched)):
                    wing = sum(row["mass"] for row in matched)
                    source = "Масса ЛА и крыла из балансировки."
                else:
                    source = "Масса ЛА из балансировки. Проверьте ручную массу крыла в прочности."
                if any(row["mass"] == 0 for row in items):
                    source += " В ведомости есть нулевые массы."
        return total, wing, source, incomplete

    def _analysis_speeds(self):
        w = self.ae_w
        linked = "fill_from_model" not in w or w["fill_from_model"].isChecked()
        cruise = self.flight.speed_m_s if linked else w["v_cruise"].value()
        rho = isa_atmosphere(self.flight.altitude_m)[2] if linked else w["rho"].value()
        dive = w["v_dive"].value() or 1.4 * cruise
        return cruise, dive, rho

    def _aeroelastic_inputs(self):
        w = self.ae_w
        linked = w["fill_from_model"].isChecked()
        vc, vd, rho = self._analysis_speeds()
        params = {k: w[k].value() for k in ("span", "chord_root", "chord_tip",
                                           "mass_wing", "t_ratio", "x_ea_ratio", "x_cg_ratio")}
        if linked:
            geo = self._wing_geometry_ref()
            for key, field in (("span", self.w_span), ("chord_root", self.w_chord_root),
                               ("chord_tip", self.w_chord_tip)):
                params[key] = geo[key] if geo else field.value()
            if not self.st_w["fill_from_model"].isChecked():
                params.update(span=self.st_w["span"].value(),
                              chord_root=self.st_w["chord_root"].value())
            total, wing, _, _ = self._analysis_masses()
            if wing >= total:
                raise ValueError("Масса крыла должна быть меньше полной массы ЛА.")
            params.update(mass_wing=wing, t_ratio=self.st_w["t_ratio"].value(),
                          spar_area_frac=self.st_w["cap_frac"].value())
        params.update(rho=rho, V_cruise=vc, V_dive=vd, safety_factor=w["safety"].value(),
                      sound_speed=isa_atmosphere(self.flight.altitude_m)[3])
        return params

    def _aeroelastic_result(self):
        from physics import aeroelastic as AE
        inputs = self._aeroelastic_inputs()
        result = AE.flutter_assessment(**inputs)
        result["inputs"] = inputs
        if self.ae_w["fill_from_model"].isChecked():
            _, _, result["source"], incomplete = self._analysis_masses()
            if incomplete and result["ok"]:
                result.update(ok=False, verdict="Запас не подтверждён. Проверьте ведомость масс.")
        else:
            result["source"] = "Независимые ручные параметры сечения."
        return result

    def run_aeroelastic_check(self):
        """Оценка флатера и дивергенции; результат — в панель и лог."""
        self._last_aeroelastic = None
        try:
            from physics import aeroelastic as AE
            res = self._aeroelastic_result()
        except Exception as e:
            self.ae_w["out"].setText(f"Внимание: Не удалось выполнить оценку: {e}")
            self.log_text.append(f"Внимание: Аэроупругость: {e}")
            return
        inputs = res["inputs"]
        self._show_linked_values(self.ae_w, dict(inputs, v_cruise=inputs["V_cruise"]))
        p = res["props"]
        text = AE.format_report(res) + (
            "\n\nИсходные данные:\n"
            f"  размах {p['span']:.2f} м, полу-хорда b = {p['b']:.3f} м, "
            f"e = {p['e']:.3f} м\n"
            f"  погонная масса {p['m']:.2f} кг/м, K_h = {p['K_h']:.4g} Н/м², "
            f"K_alpha = {p['K_alpha']:.4g} Н/рад\n"
            f"  x_alpha = {p['x_alpha']:+.3f}, I_alpha = {p['I_alpha']:.4g} "
            f"кг·м²/м\n"
            "\nМетод: типичное сечение (изгиб + кручение), аэродинамика "
            "Теодорсена, p-k метод. Это предварительная оценка для ранней "
            "стадии проектирования, а не замена сертифицированного расчёта "
            "по КЭ-модели.")
        self.ae_w["out"].setText(text)
        self.log_text.append(
            "Аэроупругость: V_F="
            f"{res['V_F'] and round(res['V_F'], 1)} м/с, V_D="
            f"{res['V_D'] and round(res['V_D'], 1)} м/с, запас="
            f"{res['margin'] and round(res['margin'], 2)}")
        self._last_aeroelastic = res

    def plot_vg_diagram(self):
        """V-g диаграмма на вкладке «2D Аэро Графики» (левая ось)."""
        self.run_aeroelastic_check()
        res = self._last_aeroelastic
        if not res:
            return
        diag = res.get("vg_diagram") or []
        if not diag:
            self.ae_w["out"].setText("Внимание: Нет данных V-g диаграммы")
            return
        ax = self.plot_canvas.axes1
        ax.clear()
        ax.grid(True, linestyle="--", alpha=0.5)
        ax.tick_params(labelsize=8)
        for i, color in ((0, "#1f77b4"), (1, "#9B2C2C")):
            pts = [(d["modes"][i]["g"], d["V"], d["modes"][i]["freq_hz"])
                   for d in diag if len(d["modes"]) > i]
            if not pts:
                continue
            ax.plot([p[0] for p in pts], [p[1] for p in pts], "o-",
                    color=color, lw=1.4, ms=3,
                    label=f"мода {i + 1} (f₀={pts[0][2]:.1f} Гц)")
        ax.axvline(0.0, color="k", lw=0.8, ls="--")
        if res.get("V_F"):
            ax.axhline(float(res["V_F"]), color="r", lw=1.3,
                       label=f"V_F={float(res['V_F']):.1f} м/с")
        ax.set_title("V-g диаграмма (g>0 — нарастание колебаний)", fontsize=9,
                     fontweight="bold", color="#22384A")
        ax.set_xlabel("Структурное демпфирование g", fontsize=8)
        ax.set_ylabel("Скорость, м/с", fontsize=8)
        ax.legend(fontsize=7)
        self.plot_canvas.draw()
        self.bottom_tabs.setCurrentWidget(self.plot_canvas)
        self.log_text.append("V-g диаграмма построена")

    # =============================================================
    # ПРОЧНОСТЬ (ТЗ, низкий приоритет)
    # =============================================================
    def open_wing_beam(self):
        from ui.wing_beam import WingBeam
        try:
            dialog = WingBeam(self)
        except (ValueError, TypeError, AttributeError) as exc:
            QMessageBox.warning(self, "Параметры лонжерона", str(exc))
            return
        dialog.exec_()
        dialog.deleteLater()

    def run_structural_check(self):
        """Изгибающий момент и запас прочности корневого сечения."""
        w = self.st_w
        self._last_structural = None
        try:
            from physics import structural as ST
            span = w["span"].value()
            chord = w["chord_root"].value()
            # dict.get — чтобы фейковые окна тестов без новых полей не
            # падали: отсутствие чекбокса = старое поведение.
            if w.get("fill_from_model") and w["fill_from_model"].isChecked():
                # При отсутствии геометрии оба модуля используют генератор.
                geo = self._wing_geometry_ref()
                span = geo["span"] if geo else self.w_span.value()
                chord = geo["chord_root"] if geo else self.w_chord_root.value()
            total, wing, source, incomplete = self._analysis_masses()
            cap_area = (w["cap_frac"].value() * chord
                        * max(w["t_ratio"].value() * chord, 1e-6))
            res = ST.structural_assessment(
                span=span, chord_root=chord,
                mass_aircraft=total, mass_wing=wing,
                n_limit=w["n_limit"].value(), dist=w["dist"].currentText(),
                t_ratio=w["t_ratio"].value(), cap_area=cap_area,
                sigma_allow=w["sigma_allow"].value(),
                safety_factor=w["sf"].value())
            res["source"] = source
            if incomplete and res["ok"]:
                res.update(ok=False, verdict="Предварительная оценка. Заполните ведомость или выберите ручные массы.")
            self._show_linked_values(w, res)
            text = ST.format_report(res)
        except Exception as e:
            w["out"].setText(f"Внимание: Не удалось выполнить расчёт: {e}")
            return
        w["out"].setText(text)
        self.log_text.append(
            f"Прочность: σ = {res['sigma'] / 1e6:.1f} МПа, "
            f"τ = {res['tau'] / 1e6:.1f} МПа, запас по σ "
            f"{res['MS_sigma']:+.2f}")
        self._last_structural = res

    def _wing_geometry_ref(self):
        """Размеры крыла из РЕАЛЬНОЙ геометрии (mesh тела с ролью «крыло»).

        Возвращает словарь {'span', 'chord_root', 'chord_tip', 'mac',
        's_ref'} или None (нет крыла / не посчиталось).
        """
        wing = next((b for b in self.bodies if b["role"] == "wing"), None)
        if not wing or wing.get("mesh") is None:
            return None
        try:
            from geometry.reference import wing_reference_from_pv
            geo = wing_reference_from_pv(wing["mesh"])
        except Exception:
            return None
        if not geo or float(geo.get("mac", 0.0)) <= 1e-9:
            return None
        return {"span": float(geo["span"]),
                "chord_root": float(geo["chord_root"]),
                "chord_tip": float(geo["chord_tip"]),
                "mac": float(geo["mac"]),
                "s_ref": float(geo["area"])}

    def balance_add_row(self):
        t = self.mb_w["table"]
        t.insertRow(t.rowCount())

    def balance_remove_row(self):
        t = self.mb_w["table"]
        r = t.currentRow()
        if r >= 0:
            t.removeRow(r)

    def balance_fill_from_bodies(self):
        """Строки из загруженных тел: масса и центр однородного тела, иначе центр габаритов."""
        t = self.mb_w["table"]
        self._last_balance = None
        self._last_balance_mass = 0.0
        t.setRowCount(0)
        for b in self.bodies:
            mesh = b.get("mesh")
            if mesh is None:
                continue
            r = t.rowCount()
            t.insertRow(r)
            mass, center, _ = estimate(b)
            if center is None:
                bb = mesh.bounds
                center = [(bb[i]+bb[i+1])/2 for i in (0,2,4)]
            vals = [str(b.get("name", "тело")), f"{mass:.12g}" if mass else "0.0",
                    *(f"{v:.12g}" for v in center)]
            for c, val in enumerate(vals):
                t.setItem(r, c, QTableWidgetItem(val))
        self.log_text.append(
            f"Балансировка: компонентов из модели — {t.rowCount()}; "
            "заполните нулевые массы и проверьте ЦМ.")

    def _balance_items(self, strict=False) -> list:
        """Таблица баланса → список для physics.balance."""
        t = self.mb_w["table"]
        items = []
        for r in range(t.rowCount()):
            def _v(c, row=r):
                it = t.item(row, c)
                return it.text().strip() if it else ""
            try:
                mass = float((_v(1) or "0").replace(",", "."))
                pos = tuple(float(_v(c).replace(",", ".")) for c in (2, 3, 4))
                if mass < 0 or not all(math.isfinite(x) for x in (mass, *pos)):
                    raise ValueError
            except ValueError:
                if strict and any(_v(c) for c in range(5)):
                    raise ValueError(f"Строка {r+1}: проверьте массу и координаты X, Y, Z.")
                continue
            items.append({"name": _v(0), "mass": mass, "position": pos})
        return items

    def run_balance_check(self):
        """Полная центровка + устойчивость + балансировка."""
        from physics.balance import balance_assessment, format_report
        try:
            items = self._balance_items(strict=True)
            ref = self.calculate_reference_data()  # (Lref, Sref, ox, oy, oz)
            mac = max(float(ref[0]), 1e-9)
            x_le_mac = float(ref[2]) - 0.25 * mac
            from postprocessing.polar import build_polar
            polar = build_polar(self._active_rows())
            res = balance_assessment(
                items, polar, mac=mac, x_ref_over_c=0.25,
                x_le_mac=x_le_mac,
                cm_de=(self.mb_w["cm_de"].value() or None))
        except Exception as e:
            self.mb_w["out"].setText(
                f"Внимание: Не удалось выполнить расчёт: {e}")
            self.log_text.append(f"Внимание: Балансировка: {e}")
            return
        text = format_report(res)
        solids = []
        for body in self.bodies:
            if body.get("material"):
                mass, _, detail = estimate(body)
                if mass is not None:
                    solids.append(f"{body['name']} · {detail} · {mass:.2f} кг")
        if solids:
            text += ("\n\nДля сверки с ведомостью масс (сплошное заполнение):\n"
                     + "\n".join(solids) +
                     "\nПолости и обшивка отдельно не моделируются. Проверьте масштаб "
                     "и задайте фактическую массу в таблице для полых деталей.")
        text += ("\n\nМетод: ЦМ — взвешенное среднее по компонентам; "
                 "нейтральная точка — наклон dCm/dCL расчётной поляры "
                 "относительно точки RefData O (0.25 САХ); SM = x_np − "
                 "x_цг в долях САХ. Оценка ранней стадии проектирования.")
        self.mb_w["out"].setText(text)
        self._last_balance = res
        m = float(res.get("m_total") or 0.0)
        self._last_balance_mass = m
        if m >= 1 and self.st_w["mass_from_balance"].isChecked():
            self.st_w["mass_aircraft"].setValue(m)
            if "sp_w" in vars(self):
                self.sp_w["weight"].setValue(m)
            _, wing, source, _ = self._analysis_masses()
            self.st_w["mass_wing"].setValue(wing)
            self.log_text.append(source)
        sm = res.get("sm")
        self.log_text.append(
            "Балансировка: масса %.1f кг, SM %s"
            % (m, "—" if sm is None else f"{sm:+.3f}"))
        self.log_text.append(str(res.get("verdict", "")))

    def plot_vn_diagram(self):
        """V-n огибающая (манёвр + порыв) на графике результатов."""
        from physics.structural import vn_diagram
        w = self.st_w
        try:
            mass, _, mass_source, incomplete = self._analysis_masses()
            s_ref = 0.0
            span = w["span"].value()
            mean_chord = None
            if w["fill_from_model"].isChecked():
                geo = self._wing_geometry_ref()
                if geo:
                    span = geo["span"]
                    s_ref = geo["s_ref"]
                    mean_chord = geo["mac"]
                else:
                    span = self.w_span.value()
            if s_ref <= 0:
                s_ref = float(self.calculate_reference_data()[1])
            # CL_max / CL_alpha: из полей (0 = авто → из поляры расчётов)
            cl_max = w["cl_max"].value()
            cl_alpha = w["cl_alpha"].value()
            sources = ["вручную", "вручную"]
            notes = []
            if not cl_max or not cl_alpha:
                from postprocessing.polar import build_polar, linear_fit_cl_alpha, stall_point
                pol = build_polar(self._active_rows())
                angles = pol["aoa"]
                if len(set(angles)) < 2:
                    raise ValueError("Для режима «Авто» нужны хотя бы два разных угла "
                                     "активной поляры. Либо задайте CL_max и CLα вручную.")
                if not cl_alpha:
                    cl_alpha = linear_fit_cl_alpha(angles, pol["cl"])["cl_alpha_rad"]
                    sources[1] = "поляра"
                if not cl_max:
                    peak = stall_point(pol)
                    cl_max = peak["cl"]
                    sources[0] = "поляра"
                    if peak["aoa"] in (angles[0], angles[-1]):
                        notes.append("Максимум Cl на границе диапазона. Срыв не подтверждён.")
            if not all(math.isfinite(x) and x > 0 for x in (cl_max, cl_alpha)):
                raise ValueError("Проверьте поляру. Нужны положительные CL_max и CLα.")
            if incomplete:
                notes.append("Проверьте полноту ведомости масс.")
            v_c, v_d, rho = self._analysis_speeds()
            vnd = vn_diagram(mass_kg=mass, s_ref=s_ref, cl_max=cl_max,
                             cl_alpha_per_rad=cl_alpha, v_cruise=v_c,
                             v_dive=v_d, n_limit=w["n_limit"].value(),
                             rho=rho,
                             mean_chord=(mean_chord if mean_chord
                                         else (s_ref / span if span > 0
                                               else None)))
        except Exception as e:
            w["out"].setText(f"Внимание: V-n не построена: {e}")
            self.log_text.append(f"Внимание: V-n диаграмма: {e}")
            return
        ax = self.plot_canvas.axes1
        ax.clear()
        ax.grid(True, linestyle="--", alpha=0.5)
        ax.tick_params(labelsize=8)
        styles = {"срыв+манёвр (верх)": ("#1f77b4", 1.6, "-"),
                  "срыв (низ)": ("#1f77b4", 1.6, "-"),
                  "ограничение": ("#2E6B45", 1.6, "-"),
                  "порывы": ("#9B2C2C", 1.4, "--")}
        gust_label = False
        for label, pts in vnd["curves"]:
            c, lw, ls = styles.get(label, ("#666", 1.0, ":"))
            ax.plot([p[0] for p in pts], [p[1] for p in pts], ls,
                    color=c, lw=lw, label="_nolegend_" if label == "порывы" and gust_label else label)
            gust_label |= label == "порывы"
        ax.axhline(1.0, color="k", lw=0.6, ls=":")
        ax.axvline(vnd["v_stall"], color="#888", lw=0.8, ls=":")
        ax.set_title("V-n диаграмма (манёвр + порыв, K_g=%.2f)"
                     % vnd["k_g"], fontsize=9, fontweight="bold",
                     color="#22384A")
        ax.set_xlabel("Скорость, м/с", fontsize=8)
        ax.set_ylabel("Перегрузка n", fontsize=8)
        ax.legend(fontsize=7)
        self.plot_canvas.draw()
        self.bottom_tabs.setCurrentWidget(self.plot_canvas)
        # Данные последней огибающей — для «Сохранить V-n…» (PNG + CSV).
        self._last_vnd = vnd
        self._last_vnd_meta = dict(mass=mass, s_ref=s_ref, cl_max=cl_max,
                                   cl_alpha=cl_alpha, v_cruise=v_c,
                                   v_dive=v_d, n_limit=float(vnd["n_limit"]),
                                   k_g=float(vnd["k_g"]))
        # Расчётный случай для прочности: манёвренный n_limit или порыв
        # (что больше). Момент в корне ∝ перегрузке, поэтому прочность
        # разумно проверять именно на максимуме огибающей.
        _n_gust = max((g["n_pos"] for g in vnd["gust_points"]),
                      default=0.0)
        _n_size = max(float(vnd["n_limit"]), _n_gust)
        if vnd["v_stall"] > v_c:
            notes.append("Vs > Vc. На крейсерской скорости не хватает подъёмной силы для 1 g.")
        if vnd["v_a"] > v_d:
            notes.append("Va > Vd. Проверьте скорости и CL_max.")
        gust_min = min(g["n_neg"] for g in vnd["gust_points"])
        if gust_min < vnd["n_min"]:
            notes.append("Отрицательный порыв выходит за нижний предел. Проверьте обратный изгиб.")
        if notes:
            sizing = "Расчётный случай для прочности требует проверки исходных данных."
        else:
            sizing = f"Расчётный случай для прочности: n = {_n_size:.2f}"
            if _n_gust > vnd["n_limit"]:
                sizing += "\nПорыв превышает манёвренный предел. Проверьте n_y в «Прочности»."
        for note in notes:
            self.log_text.append("V-n · " + note)
        w["out"].setText(
            "V-n диаграмма построена.\n\n"
            f"Vs={vnd['v_stall']:.1f}  Va={vnd['v_a']:.1f}  "
            f"Vc={vnd['v_cruise']:.1f}  Vd={vnd['v_dive']:.1f} м/с\n"
            f"n ∈ [{vnd['n_min']:.2f}, {vnd['n_limit']:.2f}], "
            f"K_g={vnd['k_g']:.2f}, U={vnd['gust_u']:.1f} м/с\n"
            f"Масса {vnd['mass']:.1f} кг, S={vnd['s_ref']:.2f} м², "
            f"CL_max={vnd['cl_max']:.2f}, CLα={vnd['cl_alpha']:.2f} 1/рад\n"
            f"{mass_source}\nПорывы от 1 g · {gust_min:.2f} … {_n_gust:.2f} g\n"
            f"Источники · CL_max — {sources[0]}, CLα — {sources[1]}\n"
            + "".join("Внимание: " + note + "\n" for note in notes)
            + sizing + "\nКрасный пунктир показывает оценку порывов при Vc и Vd. "
            "Проверьте ограничение по срыву и исходные данные до выбора нагрузки.")
        self.log_text.append(
            f"V-n: Vs={vnd['v_stall']:.1f} м/с, Va={vnd['v_a']:.1f} м/с, "
            f"K_g={vnd['k_g']:.2f}")

    def save_vn_diagram(self):
        """Сохранение последней V-n огибающей: PNG графика + CSV кривых."""
        vnd = getattr(self, "_last_vnd", None)
        if not vnd:
            QMessageBox.information(
                self, "V-n", "Сначала постройте V-n диаграмму кнопкой выше.")
            return
        path, _ = QFileDialog.getSaveFileName(
            self, "Сохранить V-n диаграмму", "vn_diagram",
            "График PNG (*.png);;Таблица CSV (*.csv);;PNG и CSV (*.png *.csv)")
        if not path:
            return
        stem, ext = os.path.splitext(path)
        if not ext:
            ext = ".png"
            path += ext
        try:
            saved = []
            if ext.lower() in (".png",):
                png_path = stem + ".png"
                self.plot_canvas.figure.savefig(png_path, dpi=200,
                                                bbox_inches="tight",
                                                facecolor="white")
                saved.append(png_path)
            if ext.lower() in (".csv",) or ext.lower() not in (".png",):
                csv_path = stem + ".csv"
                meta = getattr(self, "_last_vnd_meta", {})
                with open(csv_path, "w", encoding="utf-8-sig", newline="") as f:
                    w = csv.writer(f, delimiter=";")
                    w.writerow(["V-n диаграмма AeroOpt"])
                    w.writerow(["Масса, кг", "%.1f" % meta.get("mass", vnd["mass"])])
                    w.writerow(["S_ref, м2", "%.2f" % meta.get("s_ref", vnd["s_ref"])])
                    w.writerow(["CL_max", "%.2f" % meta.get("cl_max", vnd["cl_max"])])
                    w.writerow(["CL_alpha, 1/рад", "%.2f" % meta.get("cl_alpha", vnd["cl_alpha"])])
                    w.writerow(["V_stall, м/с", "%.1f" % vnd["v_stall"]])
                    w.writerow(["V_A, м/с", "%.1f" % vnd["v_a"]])
                    w.writerow(["V_C, м/с", "%.1f" % vnd["v_cruise"]])
                    w.writerow(["V_D, м/с", "%.1f" % vnd["v_dive"]])
                    w.writerow(["K_g", "%.3f" % vnd["k_g"]])
                    w.writerow(["U порыва, м/с", "%.1f" % vnd["gust_u"]])
                    w.writerow([])
                    w.writerow(["Кривая", "V, м/с", "n"])
                    for label, pts in vnd["curves"]:
                        for v, n in pts:
                            w.writerow([label, "%.2f" % v, "%.3f" % n])
                    w.writerow([])
                    w.writerow(["Точка порыва", "V, м/с", "n+", "n-"])
                    for g in vnd["gust_points"]:
                        w.writerow([g.get("tag", "порыв"), "%.2f" % g["v"],
                                    "%.3f" % g["n_pos"], "%.3f" % g["n_neg"]])
                saved.append(csv_path)
            msg = "Сохранено:\n" + "\n".join(saved)
            self.log_text.append("V-n сохранена: " + ", ".join(saved))
            QMessageBox.information(self, "V-n", msg)
        except Exception as e:
            self.log_text.append(f"Внимание: Не удалось сохранить V-n: {e}")
            QMessageBox.warning(self, "V-n", f"Не удалось сохранить: {e}")

    # =============================================================
    # MCP: инструменты для внешних ИИ-агентов
    # =============================================================
    def _mcp_get_status(self, args):
        mesh_ok = bool(getattr(self, "_last_mesh_ok", False))
        try:
            mesh_ok = mesh_ok or os.path.isfile(MESH_FILE)
        except Exception:
            pass
        running = bool(getattr(self, "session", None)
                       and getattr(self.session, "running", False))
        bodies = []
        for b in (self.bodies or []):
            try:
                bodies.append({"name": b.get("name", ""),
                               "role": b.get("role", ""),
                               "faces": int(b["mesh"].n_cells)})
            except Exception:
                bodies.append({"name": b.get("name", ""),
                               "role": b.get("role", "")})
        rows = []
        try:
            for r in self._results_rows()[:12]:
                rows.append({k: r.get(k) for k in
                             ("aoa", "cl", "cd", "cm", "k", "converged")})
        except Exception:
            pass
        return {"project": getattr(self, "project_name", "") or "",
                "bodies": bodies,
                "mesh_built": mesh_ok,
                "solver_running": running,
                "results_preview": rows,
                "design_rules": len(getattr(self, "rule_set", None)
                                    and self.rule_set.rules or []),
                "app_version": "4.x", "mcp": "1.0"}

    def _mcp_list_results(self, args):
        # _results_rows() содержит только коэффициенты и теряет режим,
        # высоту и флаг ручного редактирования. Не подставлять ТЕКУЩУЮ
        # скорость в старые прогоны — так агент сопоставит чужие режимы.
        # Выбор режима в GUI фильтрует таблицу, но агенту нужны ВСЕ
        # сохранённые прогоны: совпадение условий определяет сравнение.
        source = self.all_results if self.all_results else self._results_rows()
        out = []
        for r in source:
            if r.get("error"):
                continue
            row = {k: r.get(k) for k in
                   ("aoa", "cl", "cd", "cm", "converged", "speed",
                    "altitude", "flap_angle", "geometry_ref", "edited",
                    "mach", "mesh_quality", "solver")}
            try:
                cd = float(row["cd"])
                row["k"] = float(row["cl"])/cd if cd > 0 else None
            except (ValueError, TypeError):
                row["k"] = None
            out.append(row)
        return {"count": len(out), "rows": out}

    def _mcp_load_measurements_csv(self, args):
        from postprocessing.measurement_compare import (
            parse_measurements_csv, compare_measurements)
        path, _ = QFileDialog.getOpenFileName(
            self, "Выбрать экспериментальные измерения", "", "CSV (*.csv)")
        if not path:
            return {"loaded": False, "reason": "Выбор отменён пользователем"}
        try:
            from pathlib import Path
            text = Path(path).read_text(encoding="utf-8-sig")
            rows = parse_measurements_csv(text)
            # Проверяем числа и обязательные условия ДО замены старых точек.
            compare_measurements(rows, [])
        except (OSError, UnicodeError, ValueError) as exc:
            return {"loaded": False, "error": str(exc)}
        self._measurement_rows = rows
        self.project_saved = False
        self.log_text.append(f"Измерения загружены: {len(rows)} точек ({path})")
        return {"loaded": True, "count": len(rows),
                "hint": "Вызовите compare_measurements; расчёты без скорости не сопоставляются."}

    def _mcp_get_measurements(self, args):
        rows = getattr(self, "_measurement_rows", [])
        return {"count": len(rows), "measurements": rows}

    def _mcp_compare_measurements(self, args):
        from postprocessing.measurement_compare import (
            compare_measurements, parse_measurements_csv)
        try:
            if "measurements" in args and "csv_text" in args:
                raise ValueError("Укажите measurements ИЛИ csv_text")
            measured = (args["measurements"] if "measurements" in args else
                        parse_measurements_csv(args["csv_text"]) if "csv_text" in args else
                        getattr(self, "_measurement_rows", []))
            return compare_measurements(
                measured, self._mcp_list_results({})["rows"],
                aoa_tolerance=args.get("aoa_tolerance", .1),
                speed_tolerance=args.get("speed_tolerance", .5))
        except (ValueError, TypeError) as exc:
            return {"error": str(exc)}

    def _mcp_get_log_tail(self, args):
        try:
            n = max(1, min(int((args or {}).get("n", 40)), 500))
        except Exception:
            n = 40
        text = self.log_text.toPlainText()
        lines = text.split("\n")[-n:]
        return {"lines": lines}

    def _mcp_set_flight_conditions(self, args):
        changed = []
        def _set(spin, key, label):
            if key in (args or {}) and args[key] is not None:
                spin.setValue(float(args[key]))
                changed.append(label)
        try:
            _set(self.input_speed, "speed", "скорость")
            _set(self.input_alt, "altitude", "высота")
            _set(self.input_aoa, "aoa", "угол атаки")
        except Exception as e:
            return {"error": "Не удалось задать условия: %s" % e}
        return {"applied": changed}

    def _mcp_list_design_rules(self, args):
        rules = getattr(self, "rule_set", None)
        if rules is None:
            return {"error": "Набор правил не инициализирован"}
        out = []
        for r in rules.rules:
            out.append({"name": r.name, "parameter": r.parameter,
                        "operator": r.operator.value, "value": r.value,
                        "severity": r.severity.value,
                        "rule_type": r.rule_type.value,
                        "enabled": r.enabled})
        return {"count": len(out), "rules": out}

    def _mcp_add_design_rule(self, args):
        rules = getattr(self, "rule_set", None)
        if rules is None:
            return {"error": "Набор правил не инициализирован"}
        from optimization.rules import (Rule, RuleOperator, RuleSeverity,
                                        RuleType)
        try:
            op = RuleOperator(str(args["operator"]).strip())
            value = args["value"]
            if op == RuleOperator.BETWEEN:
                if (not isinstance(value, (list, tuple))
                        or len(value) != 2):
                    raise ValueError("BETWEEN требует [min, max]")
                value = [float(value[0]), float(value[1])]
            else:
                value = float(value)
            rule = Rule(
                name=str(args["name"]), parameter=str(args["parameter"]),
                operator=op, value=value,
                severity=RuleSeverity(str(args.get("severity", "Мягкое"))),
                rule_type=RuleType(str(args.get("rule_type", "Геометрия"))),
                description=str(args.get("description", "")))
            rules.add(rule)
        except Exception as e:
            return {"error": "Правило не создано: %s" % e}
        self.update_rules_table()
        self.log_text.append("MCP: добавлено правило: %s" % rule.name)
        return {"added": rule.name}

    def _mcp_remove_design_rule(self, args):
        rules = getattr(self, "rule_set", None)
        name = str((args or {}).get("name", ""))
        if rules is None or not name:
            return {"error": "Нет набора правил или пустое имя"}
        ok = rules.remove(name)
        if ok:
            self.update_rules_table()
        return {"removed": bool(ok), "name": name}

    def _mcp_check_design_rules(self, args):
        try:
            params = self._collect_current_params()
            rep = self.rule_set.check_all(params)
            return {"passed": rep["passed"], "penalty": rep["penalty"],
                    "hard": rep.get("hard_violations", []),
                    "soft": rep.get("soft_violations", []),
                    "params": {k: params.get(k) for k in sorted(params)}}
        except Exception as e:
            return {"error": "Проверка не удалась: %s" % e}

    def _mcp_set_wing_geometry(self, args):
        mapping = {"span": "w_span", "chord_root": "w_chord_root",
                   "chord_tip": "w_chord_tip", "sweep": "w_sweep",
                   "twist": "w_twist"}
        try:
            for key, attr in mapping.items():
                if key in args:
                    sp = getattr(self, attr)
                    val = float(args[key])
                    if not sp.minimum() <= val <= sp.maximum():
                        raise ValueError(f"{key}: вне диапазона {sp.minimum()}..{sp.maximum()}")
            if "naca" in args and not __import__('re').fullmatch(r"(?:NACA)?[0-9]{4}", str(args['naca']).upper()):
                raise ValueError('Нужен четырёхзначный NACA-код')
            for key, attr in mapping.items():
                if key in args:
                    getattr(self, attr).setValue(float(args[key]))
            if 'naca' in args:
                self.w_naca.setText(str(args['naca']).upper())
            self.invalidate_mesh('параметры крыла изменены через MCP')
            return {'applied': args, 'hint': 'Вызовите generate_wing'}
        except (TypeError, ValueError) as exc:
            return {'error': str(exc)}

    def _mcp_set_flap_geometry(self, args):
        mapping = {'angle': 'flap_deflection', 'slide': 'flap_slide',
                   'span_end': 'flap_span_ratio', 'chord': 'flap_chord_ratio',
                   'gap': 'flap_gap', 'radius': 'flap_radius',
                   'min_te': 'w_te_min', 'hinge': 'flap_hinge_depth'}
        try:
            if 'kind' in args and self.flap_kind.findData(args['kind']) < 0:
                raise ValueError('Тип закрылка: plain или slotted')
            for key, attr in mapping.items():
                if key in args:
                    sp = getattr(self, attr)
                    val = float(args[key])
                    if not sp.minimum() <= val <= sp.maximum():
                        raise ValueError(f"{key}: вне диапазона {sp.minimum()}..{sp.maximum()}")
            if args.get('kind', self.flap_kind.currentData()) == 'plain' and float(args.get('slide', 0)):
                raise ValueError('У простого закрылка сдвиг 0; выберите kind=slotted')
            if 'kind' in args:
                self.flap_kind.setCurrentIndex(self.flap_kind.findData(args['kind']))
            for key, attr in mapping.items():
                if key in args:
                    getattr(self, attr).setValue(float(args[key]))
            if 'enabled' in args:
                self.flap_enabled.setChecked(bool(args['enabled']))
            self.invalidate_mesh('механизация изменена через MCP')
            return {'applied': args, 'hint': 'Вызовите generate_wing'}
        except (ValueError, TypeError) as exc:
            return {'error': str(exc)}

    def _mcp_generate_wing(self, args):
        try:
            self.generate_wing_mesh_parametric(self.w_span.value(),
                self.w_chord_root.value(), self.w_chord_tip.value(), silent=True)
            self.invalidate_mesh('через MCP сгенерировано крыло')
            return {'generated': True, 'bodies': [b['role'] for b in self.bodies],
                    'hint': 'Перед расчётом проверьте щель на итоговой сетке.'}
        except Exception as exc:
            return {'generated': False, 'error': str(exc)}

    def _mcp_set_optimization_points(self, args):
        from optimization.multipoint import FlightPoint
        points = args.get('points')
        if not isinstance(points, list) or not points or len(points) > 50:
            return {'error': 'Ожидается список 1..50 точек'}
        try:
            parsed = []
            for raw in points:
                if not isinstance(raw, dict):
                    raise ValueError('Точка должна быть объектом')
                keys = {'name', 'aoa', 'weight', 'target_cl', 'target_k',
                        'altitude_m', 'mass_kg', 'flap_angle', 'flap_slide',
                        'flap_kind'}
                if set(raw) - keys - {'speed_kmh'}:
                    raise ValueError(f"Неизвестные поля: {set(raw)-keys-{'speed_kmh'}}")
                values = {k: raw[k] for k in keys if k in raw}
                if raw.get('speed_kmh') is not None:
                    values['speed_m_s'] = float(raw['speed_kmh'])/3.6
                fp = FlightPoint(**values)
                if not -15 <= float(fp.aoa) <= 25 or float(fp.weight) <= 0:
                    raise ValueError('AoA -15..25°, вес >0')
                from optimization.flight_targets import point_physics
                point_physics(self.get_physics(), fp)
                if fp.mass_kg is not None and float(fp.mass_kg) <= 0:
                    raise ValueError('Масса должна быть положительной')
                if fp.flap_kind is not None and fp.flap_kind not in ('plain','slotted'):
                    raise ValueError('Тип закрылка: plain/slotted')
                if fp.flap_angle is not None and not 0 <= float(fp.flap_angle) <= 45:
                    raise ValueError('Угол закрылка 0..45°')
                if fp.flap_slide is not None and not 0 <= float(fp.flap_slide) <= .3:
                    raise ValueError('Сдвиг 0..0.3 хорды')
                parsed.append(fp)
            if any(fp.flap_angle is not None or fp.flap_kind is not None
                   or fp.flap_slide is not None for fp in parsed) and not self.flap_enabled.isChecked():
                raise ValueError('Для состояний сначала включите закрылок')
        except (TypeError, ValueError) as exc:
            return {'error': str(exc)}
        self.points_table.setRowCount(0)
        for fp in parsed:
            row = self.points_table.rowCount()
            self.points_table.insertRow(row)
            for col, value in enumerate((fp.name, fp.aoa, fp.weight,
                   fp.target_cl, fp.target_k,
                   fp.speed_m_s*3.6 if fp.speed_m_s is not None else None,
                   fp.altitude_m, fp.mass_kg, fp.flap_angle, fp.flap_slide,
                   fp.flap_kind)):
                if value is not None:
                    self.points_table.setItem(row, col, QTableWidgetItem(str(value)))
        self._fit_points_table_height()
        return {'count': len(parsed)}

    def _mcp_get_optimization_points(self, args):
        from optimization.flight_targets import point_physics, required_cl
        area = .5*(self.w_chord_root.value()+self.w_chord_tip.value())*self.w_span.value()
        out = []
        for fp in self._get_opt_points():
            entry = fp.to_dict()
            if fp.mass_kg is not None:
                try:
                    entry['required_cl'] = required_cl(fp.mass_kg,
                        point_physics(self.get_physics(), fp), area)
                    entry['wing_area_m2'] = area
                except ValueError as exc:
                    entry['error'] = str(exc)
            out.append(entry)
        return {'points': out}

    def _geometry_ref(self):
        """Отпечаток видимых STL-поверхностей, а не текущих полей полёта."""
        import hashlib
        digest = hashlib.sha256()
        bodies = sorted((b for b in self.bodies if b.get('visible', True)
                         and b.get('mesh') is not None),
                        key=lambda b: (str(b.get('role')), str(b.get('name'))))
        for body in bodies:
            digest.update(str(body.get('role')).encode('utf-8'))
            mesh = body['mesh']
            digest.update(np.asarray(mesh.points, dtype=np.float32).tobytes())
            digest.update(np.asarray(mesh.faces, dtype=np.int64).tobytes())
        return digest.hexdigest()[:20] if bodies else None

    def _mcp_get_geometry_report(self, args):
        from scipy.spatial import cKDTree
        wings = [b['mesh'] for b in self.bodies if b.get('role') == 'wing' and b.get('mesh') is not None]
        flaps = [b['mesh'] for b in self.bodies if b.get('role') == 'flap' and b.get('mesh') is not None]
        sampled_gap = None
        if wings and flaps:
            sampled_gap = float(cKDTree(wings[0].points).query(flaps[0].points)[0].min())
        return {'geometry_ref': self._geometry_ref(),
                'sampled_vertex_gap_m': sampled_gap,
                'sampled_gap_note': 'Расстояние между вершинами НЕ доказывает минимальный зазор между гранями или сохранность щели в сетке.',
                'bodies': [{'role': b.get('role'),
                           'closed': bool(b['mesh'].n_open_edges == 0),
                           'faces': int(b['mesh'].n_cells)}
                          for b in self.bodies if b.get('mesh') is not None],
                'flap_enabled': self.flap_enabled.isChecked(),
                'design_gap_m': self.flap_gap.value(),
                'min_te_m': self.w_te_min.value(),
                'mesh_verified': False,
                'hint': 'Проектный зазор не доказывает разрешение щели на объёмной сетке.'}

    def _mcp_build_mesh(self, args):
        if getattr(self, "_mesh_worker", None) is not None:
            return {"started": False,
                    "reason": "Построение сетки уже идёт",
                    "hint": "опрашивайте get_status"}
        QTimer.singleShot(0, self.make_mesh_from_bodies)
        return {"started": True, "hint": "опрашивайте get_status "
                "(mesh_built) и хвост журнала get_log_tail"}

    def _mcp_run_solver_point(self, args):
        aoa = (args or {}).get("aoa")
        if aoa is not None:
            try:
                self.input_aoa.setValue(float(aoa))
            except Exception as e:
                return {"error": "AoA не задан: %s" % e}
        if getattr(self, "session", None) is not None and \
                getattr(self.session, "running", False):
            return {"started": False, "reason": "Расчёт уже идёт",
                    "hint": "опрашивайте get_status"}
        QTimer.singleShot(0, self.start_calculation)
        return {"started": True, "aoa": aoa,
                "hint": "опрашивайте get_status (solver_running) и "
                        "list_results после завершения"}

    def _mcp_run_doe_optimization(self, args):
        if getattr(self, "opt_worker", None) is not None:
            return {"started": False, "reason": "Оптимизация уже идёт"}
        QTimer.singleShot(0, self.run_doe_optimization)
        return {"started": True,
                "hint": "строки результатов — get_doe_status"}

    def _mcp_get_doe_status(self, args):
        rows = []
        t = getattr(self, "doe_results", None)
        if t is not None:
            for row in range(t.rowCount()):
                rows.append([t.item(row, c).text() if t.item(row, c) else ""
                             for c in range(t.columnCount())])
        return {"status": self.lbl_doe_status.text(),
                "rows": rows,
                "params": self._doe_current_values(),
                "generations_done": getattr(self, "_doe_gen_index", 0),
                "generations_total": getattr(self, "_doe_gen_total", 0)}

    def open_api_chat(self):
        """Прямой чат API пользуется тем же реестром инструментов, что MCP."""
        from ui.api_chat import ApiChatDialog
        chat = getattr(self, "_api_chat", None)
        if chat is None:
            chat = self._api_chat = ApiChatDialog(self)
            chat.setAttribute(Qt.WA_DeleteOnClose)
            chat.finished.connect(lambda _: setattr(self, "_api_chat", None))
        chat.showNormal()
        chat.raise_()
        chat.activateWindow()

    def mcp_connect_agent(self):
        """Одна точка входа для всех MCP-клиентов; сервер не дублируем."""
        try:
            self.mcp_start_server()
        except Exception as exc:
            QMessageBox.warning(self, "Подключение ИИ-агента", str(exc))
            return
        self.mcp_show_agent_config()

    def mcp_start_server(self, port=8765):
        """Запуск TCP-сервера MCP (127.0.0.1) для внешних ИИ-агентов."""
        if getattr(self, "_mcp_tcp", None) is not None \
                and self._mcp_tcp.is_alive():
            return self._mcp_tcp.port
        self._mcp_invoker = _McpInvoker(self)
        # слот исполняется в главном потоке окна (queued connection)
        self._mcp_invoker.trigger.connect(self._mcp_execute)
        self._mcp_invoker.log_message.connect(self.log_text.append)
        self._mcp_tcp = McpTcpServer(
            self._mcp_invoker, "127.0.0.1", int(port),
            log=self._mcp_invoker.log_message.emit)
        self._mcp_tcp.start()
        if not self._mcp_tcp._ready.wait(2):
            self._mcp_tcp.stop()
            self._mcp_tcp = None
            raise RuntimeError("MCP-сервер не подтвердил запуск")
        if self._mcp_tcp._start_error:
            reason = self._mcp_tcp._start_error
            self._mcp_tcp = None
            raise OSError(reason)
        return self._mcp_tcp.port

    def mcp_stop_server(self):
        t = getattr(self, "_mcp_tcp", None)
        if t is not None:
            t.stop()
            t.join(timeout=1)
            self._mcp_tcp = None

    def _mcp_execute(self, payload, result_queue):
        """Слот главного потока: выполнить инструмент и отдать результат."""
        name = payload.get("name", "")
        args = payload.get("args") or {}
        try:
            handler = self.mcp_handlers().get(name)
            if handler is None:
                result_queue.put({"error": "Нет обработчика: %s" % name})
                return
            result_queue.put(handler(args))
        except Exception as e:
            result_queue.put({"error": "%s: %s" % (type(e).__name__, e)})

    def mcp_launch_user_installer(self):
        """Запустить только явно выбранный пользователем Windows-установщик.

        Произвольный MCP-клиент нельзя определить или скачать по имени
        «агент»: пользователь сам выбирает продукт и официальный источник.
        """
        if sys.platform != "win32":
            QMessageBox.information(self, "Установка",
                "Автозапуск установщика доступен в Windows-сборке. "
                "Установите выбранный MCP-совместимый клиент отдельно.")
            return
        path, _ = QFileDialog.getOpenFileName(
            self, "Выберите скачанный с официального сайта установщик",
            "", "Установщик Windows (*.exe *.msi)")
        if not path:
            return
        if not os.path.isfile(path) or not path.lower().endswith((".exe", ".msi")):
            QMessageBox.warning(self, "Установка", "Выберите файл .exe или .msi")
            return
        if QMessageBox.question(
                self, "Запустить установщик?",
                "Запустить выбранный файл?\n\n%s\n\n"
                "AeroOpt не проверяет издателя и не скачивает программы. "
                "Продолжайте только если получили файл с официального "
                "сайта выбранного MCP-клиента (либо Python, если он нужен)."
                % path,
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No) != QMessageBox.Yes:
            return
        try:
            os.startfile(path)
        except OSError as exc:
            QMessageBox.warning(self, "Установка", str(exc))

    def mcp_show_agent_config(self):
        """Пошаговая инструкция + готовый конфиг для ИИ-агентов.

        Общий сервер + один мост для любого stdio MCP-клиента. Установка
        выбранного клиентского приложения — только с согласия пользователя.
        """
        tcp = getattr(self, "_mcp_tcp", None)
        port = int(tcp.port if tcp else 8765)
        root = (os.path.dirname(sys.executable)
                if getattr(sys, "frozen", False)
                else os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        from mcp.connection import agent_config, probe_local_mcp
        try:
            cfg, install_note = agent_config(
                root, port, frozen=bool(getattr(sys, "frozen", False)),
                python=("python" if getattr(sys, "frozen", False)
                        else sys.executable))
        except FileNotFoundError as exc:
            QMessageBox.warning(self, "MCP", str(exc))
            return
        cfg_text = json.dumps(cfg, ensure_ascii=False, indent=2)

        from PyQt5.QtWidgets import (QDialog, QDialogButtonBox,
                                     QPlainTextEdit, QPushButton,
                                     QVBoxLayout)
        from mcp.server import TOOL_REGISTRY
        dlg = QDialog(self)
        dlg.setWindowTitle("Подключение ИИ-агента (MCP)")
        dlg.setMinimumSize(640, 480)
        lay = QVBoxLayout(dlg)
        steps = QLabel(
            "Один MCP-сервер AeroOpt для всех совместимых агентов: "
            "127.0.0.1:%d · инструментов %d.\n%s\n\n"
            "1. Если MCP-клиент уже установлен, скопируйте JSON ниже "
            "в его настройки либо сохраните файл. Формат импорта зависит "
            "от клиента; иногда нужна только секция mcpServers.\n"
            "2. Если клиента нет, выберите любой клиент с поддержкой "
            "локальных stdio MCP-серверов. Можно запустить скачанный "
            "вами официальный установщик кнопкой ниже — AeroOpt "
            "ничего не скачивает без вашего выбора.\n"
            "3. Перезапустите клиент и спросите: «Какие инструменты AeroOpt доступны?»\n"
            "Проверка связи подтверждает только локальный сервер, "
            "но не импорт настроек клиентом."
            % (port, len(TOOL_REGISTRY), install_note))
        steps.setWordWrap(True)
        lay.addWidget(steps)
        connection_status = QLabel("Связь не проверена")
        connection_status.setWordWrap(True)
        lay.addWidget(connection_status)
        edit = QPlainTextEdit()
        edit.setPlainText(cfg_text)
        edit.setReadOnly(True)
        lay.addWidget(edit)

        btn_row = QHBoxLayout()
        btn_save = QPushButton("Сохранить конфиг в файл…")
        btn_copy = QPushButton("Копировать")
        btn_open = QPushButton("Открыть папку моста")
        btn_install = QPushButton("Запустить выбранный установщик…")
        btn_check = QPushButton("Проверить связь")
        btn_row.addWidget(btn_save)
        btn_row.addWidget(btn_copy)
        btn_row.addWidget(btn_open)
        btn_row.addStretch(1)
        lay.addLayout(btn_row)
        setup_row = QHBoxLayout()
        setup_row.addWidget(btn_install)
        setup_row.addWidget(btn_check)
        setup_row.addStretch(1)
        lay.addLayout(setup_row)

        close_btns = QDialogButtonBox(QDialogButtonBox.Close)
        close_btns.rejected.connect(dlg.reject)
        lay.addWidget(close_btns)

        def _save():
            path, _f = QFileDialog.getSaveFileName(
                dlg, "Сохранить конфиг MCP", "aeroopt_mcp.json",
                "JSON (*.json)")
            if not path:
                return
            with open(path, "w", encoding="utf-8") as f:
                f.write(cfg_text)
            self.log_text.append("Конфиг MCP сохранён: %s" % path)
            QMessageBox.information(
                dlg, "Конфиг сохранён",
                "Файл: %s\n\nВ агенте выберите «импортировать "
                "конфиг/JSON» и укажите этот файл." % path)

        def _copy():
            QApplication.clipboard().setText(cfg_text)
            self.log_text.append("Конфиг MCP скопирован в буфер обмена")

        def _open_folder():
            from PyQt5.QtCore import QUrl
            from PyQt5.QtGui import QDesktopServices
            QDesktopServices.openUrl(
                QUrl.fromLocalFile(os.path.dirname(cfg["mcpServers"]["aeroopt"]["command"]
                    if getattr(sys, "frozen", False) and
                    os.path.isfile(cfg["mcpServers"]["aeroopt"]["command"])
                    else cfg["mcpServers"]["aeroopt"]["args"][0])))

        def _check():
            ok, message = probe_local_mcp(port)
            connection_status.setText(("Готово: " if ok else "Ошибка: ") + message)
            self.log_text.append("MCP: " + message)

        btn_save.clicked.connect(_save)
        btn_copy.clicked.connect(_copy)
        btn_open.clicked.connect(_open_folder)
        btn_install.clicked.connect(lambda _checked=False: self.mcp_launch_user_installer())
        btn_check.clicked.connect(_check)
        QTimer.singleShot(0, _check)
        dlg.exec_()

    def mcp_handlers(self):
        """Инструменты MCP → методы окна (словарь строится на экземпляре)."""
        return {
            "get_status": self._mcp_get_status,
            "list_results": self._mcp_list_results,
            "get_log_tail": self._mcp_get_log_tail,
            "set_flight_conditions": self._mcp_set_flight_conditions,
            "list_design_rules": self._mcp_list_design_rules,
            "add_design_rule": self._mcp_add_design_rule,
            "remove_design_rule": self._mcp_remove_design_rule,
            "check_design_rules": self._mcp_check_design_rules,
            "build_mesh": self._mcp_build_mesh,
            "run_solver_point": self._mcp_run_solver_point,
            "run_doe_optimization": self._mcp_run_doe_optimization,
            "set_wing_geometry": self._mcp_set_wing_geometry,
            "set_flap_geometry": self._mcp_set_flap_geometry,
            "generate_wing": self._mcp_generate_wing,
            "set_optimization_points": self._mcp_set_optimization_points,
            "get_optimization_points": self._mcp_get_optimization_points,
            "get_geometry_report": self._mcp_get_geometry_report,
            "load_measurements_csv": self._mcp_load_measurements_csv,
            "get_measurements": self._mcp_get_measurements,
            "compare_measurements": self._mcp_compare_measurements,
            "get_doe_status": self._mcp_get_doe_status,
        }

    # =============================================================
    # СПЕЦФУНКЦИИ: ПОЛЯРА И ОТЧЁТЫ (ТЗ)
    # =============================================================
    def _results_rows(self) -> list:
        """Строки таблицы результатов → list[dict] для постобработки.

        Несошедшиеся точки (статус «Проверить») НЕ выбрасываются, если
        коэффициенты посчитаны: SU2 сохраняет их и по недосошедшемуся
        прогону («Достигнут лимит итераций… Коэффициенты сохранены для
        проверки»). Флаг ``converged`` идёт рядом, чтобы поляра/отчёт
        могли пометить такие точки приближёнными. Отбрасываются только
        строки с ошибкой расчёта или без чисел.
        """
        rows = []
        for r in range(self.table.rowCount()):
            if "mode_box" in vars(self) and self.table.isRowHidden(r):
                continue
            status = self.table.item(r, 5)
            if status is not None and status.data(Qt.UserRole) is False:
                continue          # ошибка расчёта — коэффициентов нет

            def value(column):
                item = self.table.item(r, column)
                if item is None:
                    return None
                # До ручной правки используем исходную точность SU2.
                original = item.data(Qt.UserRole)
                if original and original[0] == item.text():
                    return original[1]
                return item.text().strip() or None

            try:
                aoa, cl, cd = (float(value(c)) for c in range(3))
                if cd > 0 and all(map(math.isfinite, (aoa, cl, cd))):
                    rows.append(dict(aoa=aoa, cl=cl, cd=cd, cm=value(3),
                                     converged=(status is None
                                                or status.text() != "Проверить")))
            except (TypeError, ValueError):
                continue
        return rows

    def _aspect_ratio_from_ui(self) -> float:
        """Удлинение крыла: размах² / площадь."""
        span = self._report_span()
        s_ref = float(self.sp_w["s_ref"].value())
        if s_ref > 0 and span > 0:
            return span * span / s_ref
        return 10.0

    def _polar_chars(self) -> dict:
        """Интегральные характеристики по текущей таблице результатов."""
        from postprocessing.polar import (build_polar,
                                          integrated_characteristics)
        rows = self._results_rows()
        if len(rows) < 3:
            raise ValueError(
                "в таблице результатов меньше трёх точек с коэффициентами "
                "(сейчас %d) — поляру не построить. Выполните расчёт по "
                "нескольким углам атаки; точки со статусом «Проверить» "
                "учитываются как приближённые." % len(rows))
        polar = build_polar(rows, include_non_converged=True)
        chars = integrated_characteristics(
            polar, self._aspect_ratio_from_ui(),
            weight_n=self.sp_w["weight"].value() * 9.80665,
            rho=self.sp_w["rho"].value(), s_ref=self.sp_w["s_ref"].value(),
            mach=self.sp_w["mach"].value())
        return chars

    @staticmethod
    def _format_polar_chars(ch: dict) -> str:
        def f(key, unit="", nd=4):
            v = ch.get(key)
            if v is None or not math.isfinite(float(v)):
                return "—"
            return f"{float(v):.{nd}f} {unit}".strip()
        return "\n".join([
            "ИНТЕГРАЛЬНЫЕ ХАРАКТЕРИСТИКИ ПО ПОЛЯРЕ",
            "=" * 44,
            f"Точек в поляре        : {ch.get('n_points', 0)}",
            f"Удлинение λ           : {f('aspect_ratio', '', 2)}",
            f"Наклон поляры dCl/dα  : {f('cl_alpha_deg', '1/град')}",
            f"Угол нулевой Cl (α₀)  : {f('alpha0', 'град')}",
            f"Профильное Cd₀        : {f('cd0', '', 5)}",
            f"Коэффициент Освальда e: {f('oswald_e', '', 3)}",
            f"Cl макс                : {f('cl_max')}",
            f"Угол сваливания       : {f('aoa_stall', 'град', 2)}",
            f"K макс                 : {f('k_max', '', 2)}",
            f"Угол при K макс        : {f('aoa_best_k', 'град', 2)}",
            f"Скорость сваливания   : {f('v_stall', 'м/с', 1)}",
            f"Число M               : {f('mach', '', 3)}",
        ])

    def build_polar_from_results(self):
        """Поляра и интегральные характеристики по таблице результатов."""
        try:
            ch = self._polar_chars()
        except Exception as e:
            self.sp_w["out"].setText(f"Внимание: {e}")
            return
        self.sp_w["out"].setText(self._format_polar_chars(ch))
        self.log_text.append(f"Поляра: точек {ch.get('n_points')}, "
                             f"e={ch.get('oswald_e') and round(ch['oswald_e'], 3)}, "
                             f"Cl_max={ch.get('cl_max') and round(ch['cl_max'], 3)}")

    def export_results_mat(self):
        """Экспорт по углам атаки в MATLAB .mat (aoa, cl, cd, cm, k)."""
        rows = self._results_rows()
        if not rows:
            self.sp_w["out"].setText(
                "Внимание: Нет данных для экспорта — выполните расчёт по "
                "нескольким углам атаки.")
            return
        path, _ = QFileDialog.getSaveFileName(
            self, "Сохранить .mat", "polar.mat", "MATLAB (*.mat)")
        if not path:
            return
        try:
            from postprocessing.report import export_mat
            meta = {"mach": self.sp_w["mach"].value(),
                    "rho": self.sp_w["rho"].value(),
                    "s_ref": self.sp_w["s_ref"].value(),
                    "weight_kgs": self.sp_w["weight"].value(),
                    "span_m": self._report_span()}
            export_mat(path, rows, meta=meta)
            self.log_text.append("Экспорт .mat сохранён: %s" % path)
            self.sp_w["out"].append("\nСохранено: %s" % path)
        except Exception as e:
            self.sp_w["out"].append(
                "\nВнимание: Не удалось сохранить .mat: %s" % e)

    def export_polar_csv(self):
        """Экспорт поляры в CSV (разделитель «;», UTF-8 BOM для Excel)."""
        rows = self._results_rows()
        if len(rows) < 1:
            self.sp_w["out"].setText("Внимание: Нет данных для экспорта")
            return
        path, _ = QFileDialog.getSaveFileName(
            self, "Сохранить поляру", "polar.csv", "CSV (*.csv)")
        if not path:
            return
        try:
            from postprocessing.report import export_csv
            export_csv(path, rows, include_non_converged=True)
            self.log_text.append(f"Поляра сохранена: {path}")
            self.sp_w["out"].append(f"\nСохранено: {path}")
        except Exception as e:
            self.sp_w["out"].append(f"\nВнимание: Не удалось сохранить: {e}")

    _REPORT_FIGURES = [
        ("polar", "График результатов (поляра / V-n)"),
        ("live", "Ход расчёта SU2 (невязки, Cl, Cd)"),
        ("scene", "Снимок окна модели / карты поля"),
        ("cp", "Карта давления Cp (последний расчёт)"),
        ("vel", "Карта скорости (последний расчёт)"),
    ]

    def _collect_report_figures(self, keys):
        """Рисунки для отчёта: [(подпись, png_bytes)].

        Недоступные (нет расчёта/файла) молча пропускаются с записью
        в журнал — отчёт собирается из того, что реально есть.
        """
        out = []
        for key in keys:
            try:
                if key == "polar":
                    fig = getattr(self, "plot_canvas", None)
                    if fig is None:
                        continue
                    buf = io.BytesIO()
                    fig.figure.savefig(buf, format="png", dpi=160,
                                       bbox_inches="tight", facecolor="white")
                    out.append(("Поляра / V-n", buf.getvalue()))
                elif key == "live":
                    lp = getattr(self, "live_plot", None)
                    if lp is None:
                        continue
                    buf = io.BytesIO()
                    lp.figure.savefig(buf, format="png", dpi=160,
                                      bbox_inches="tight", facecolor="white")
                    out.append(("Ход расчёта SU2", buf.getvalue()))
                elif key == "scene":
                    plotter = getattr(self, "plotter", None)
                    if plotter is None:
                        continue
                    img = plotter.screenshot(return_img=True)
                    png = self._ndarray_to_png(img)
                    if png:
                        out.append(("Вид модели / карты поля", png))
                elif key in ("cp", "vel"):
                    case = getattr(self, "latest_case_dir", None)
                    if not case:
                        continue
                    vtu = os.path.join(case, "surface_flow.vtu")
                    if not os.path.isfile(vtu):
                        vtu = os.path.join(case, "flow.vtu")
                    if not os.path.isfile(vtu):
                        continue
                    scalars = ("Pressure_Coefficient" if key == "cp"
                               else "Velocity")
                    png = self._render_scalar_png(vtu, scalars)
                    if png:
                        out.append(("Карта давления Cp" if key == "cp"
                                    else "Карта скорости", png))
            except Exception as e:
                self.log_text.append(
                    "Внимание: рисунок «%s» пропущен: %s"
                    % (dict(self._REPORT_FIGURES).get(key, key), e))
        return out

    def _ndarray_to_png(self, img):
        """RGB(A)-массив → PNG-байты (через QImage/QBuffer)."""
        import numpy as _np
        from PyQt5.QtCore import QBuffer
        from PyQt5.QtGui import QImage
        arr = _np.ascontiguousarray(img)
        h, w = arr.shape[:2]
        fmt = (QImage.Format_RGBA8888 if arr.shape[2] == 4
               else QImage.Format_RGB888)
        qimg = QImage(arr.data, w, h, arr.shape[2] * w, fmt)
        buf = QBuffer()
        buf.open(QBuffer.ReadWrite)
        qimg.save(buf, "PNG")
        return bytes(buf.data())

    def _render_scalar_png(self, vtu_path, scalars):
        """Офскрин-снимок поля на поверхности последнего расчёта."""
        mesh = pv.read(vtu_path)
        names = list(mesh.point_data.keys()) + list(mesh.cell_data.keys())
        if scalars not in names:
            alt = next((n for n in names if scalars.lower() in n.lower()), None)
            if alt is None:
                return None
            scalars = alt
        p = pv.Plotter(off_screen=True, window_size=(1200, 900))
        try:
            p.add_mesh(mesh, scalars=scalars, cmap="jet",
                       show_scalar_bar=True, smooth_shading=True)
            p.add_text(scalars, font_size=10, color="black")
            img = p.screenshot(return_img=True)
        finally:
            p.close()
        return self._ndarray_to_png(img)

    def _ask_report_options(self):
        """Диалог экспорта отчёта: формат, разделы, рисунок.

        Возвращает (расширение, выбранные_разделы, добавить_график) или
        None при отмене. Формат — HTML / TXT / Word / PDF (по запросу
        «отчет надо предлагать, хтмл, ворд, пдф»), рисунок — текущий
        график результатов (поляра или V-n).
        """
        from PyQt5.QtWidgets import (QCheckBox, QComboBox, QDialog,
                                     QDialogButtonBox, QFormLayout,
                                     QGroupBox, QVBoxLayout)
        dlg = QDialog(self)
        dlg.setWindowTitle("Экспорт отчёта")
        lay = QVBoxLayout(dlg)
        form = QFormLayout()
        fmt = QComboBox()
        fmt.addItems(["HTML (*.html)", "Текст (*.txt)",
                      "Word (*.docx)", "PDF (*.pdf)"])
        form.addRow("Формат:", fmt)
        lay.addLayout(form)

        sect_checks = []
        full = str(self.sp_w["template"].currentText()) == "полный"
        if full:
            gb = QGroupBox("Разделы конструктива (шаблон «полный»)")
            v = QVBoxLayout(gb)
            for title, attr in (("Аэроупругость (флаттер)", "_last_aeroelastic"),
                                ("Прочность (изгиб, V-n)", "_last_structural"),
                                ("Балансировка и центровка", "_last_balance")):
                cb = QCheckBox(title)
                cb.setToolTip("Раздел попадёт в отчёт, если расчёт этого "
                              "раздела выполнен в текущей сессии.")
                v.addWidget(cb)
                sect_checks.append((cb, attr))
            lay.addWidget(gb)

        gb_fig = QGroupBox("Рисунки в отчёт (недоступные будут пропущены)")
        vfig = QVBoxLayout(gb_fig)
        fig_checks = []
        for key, title in self._REPORT_FIGURES:
            cb = QCheckBox(title)
            vfig.addWidget(cb)
            fig_checks.append((cb, key))
        fig_checks[0][0].setChecked(True)
        lay.addWidget(gb_fig)
        lay.addStretch(1)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(dlg.accept)
        buttons.rejected.connect(dlg.reject)
        lay.addWidget(buttons)
        if dlg.exec_() != QDialog.Accepted:
            return None
        ext = {0: ".html", 1: ".txt", 2: ".docx", 3: ".pdf"}[fmt.currentIndex()]
        sections = [attr for cb, attr in sect_checks if cb.isChecked()]
        figures = [key for cb, key in fig_checks if cb.isChecked()]
        return ext, sections, figures

    def export_analysis_report(self):
        """Отчёт: HTML / TXT / Word / PDF + выбор разделов и рисунка."""
        rows = self._results_rows()
        if not rows:
            self.sp_w["out"].setText(
                "Внимание: В таблице результатов нет точек с "
                "коэффициентами — отчёт не сформировать. Выполните расчёт.")
            return
        if len(rows) < 3:
            self.sp_w["out"].setText(
                "Внимание: точек с коэффициентами %d — отчёт соберётся из "
                "того, что есть (полярные графики будут пропущены)." % len(rows))
        picked = self._ask_report_options()
        if picked is None:
            return
        ext, wanted_sections, with_figure = picked
        try:
            from postprocessing.report import (export_csv, render_html,
                                               make_report, export_mat)
            from postprocessing.exports import document
            path, _ = QFileDialog.getSaveFileName(
                self, "Сохранить отчёт", "report" + ext,
                {".html": "HTML (*.html)", ".txt": "Текст (*.txt)",
                 ".docx": "Word (*.docx)", ".pdf": "PDF (*.pdf)"}[ext])
            if not path:
                return
            stem = os.path.splitext(path)[0]
            path = stem + ext
            if os.path.exists(path) and QMessageBox.question(
                    self, "Отчёт", f"Заменить файл {path}?",
                    QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
                return
            if ext.lower() not in (".html", ".htm", ".txt", ".docx", ".pdf"):
                raise ValueError("Формат отчёта не поддерживается")
            csv_path = stem + "_polar.csv"
            if os.path.exists(csv_path) and QMessageBox.question(
                    self, "Поляра", f"Заменить файл {csv_path}?",
                    QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
                return
            kw = dict(aspect_ratio=self._aspect_ratio_from_ui(),
                      template=self.sp_w["template"].currentText(),
                      project_info={"Проект": self.sp_w["project_name"].text(),
                                    "Вес, кгс": self.sp_w["weight"].value(),
                                    "Плотность, кг/м³": self.sp_w["rho"].value(),
                                    "Площадь, м²": self.sp_w["s_ref"].value(),
                                    "Размах, м": self._report_span()},
                      weight_n=self.sp_w["weight"].value() * 9.80665,
                      rho=self.sp_w["rho"].value(),
                      s_ref=self.sp_w["s_ref"].value(),
                      mach=self.sp_w["mach"].value())
            from physics import aeroelastic, structural, balance
            sections = []
            if "mode_box" in vars(self):
                kw["project_info"]["Режим"] = self.mode_box.currentText()
                if any(row.get("edited") for row in self._active_rows()):
                    kw["project_info"]["Примечание"] = "Есть ручные правки"
            if kw["template"] == "полный":
                for attr, module in (("_last_aeroelastic", aeroelastic),
                                     ("_last_structural", structural),
                                     ("_last_balance", balance)):
                    if wanted_sections and attr not in wanted_sections:
                        continue
                    result = getattr(self, attr, None)
                    if result:
                        sections.append(module.format_report(result))
            _imgs = self._collect_report_figures(with_figure or [])
            if ext.lower() in (".docx", ".pdf"):
                text = make_report(rows, sections=sections, **kw)
                document(path, text, images=_imgs)
            else:
                render = make_report if ext.lower() == ".txt" else render_html
                text = render(rows, sections=sections, **kw)
                if _imgs and ext.lower().startswith(".htm"):
                    import base64 as _b64
                    for _cap, _png in _imgs:
                        _b64s = _b64.b64encode(_png).decode("ascii")
                        text += ('<p><img alt="%s" style="max-width:100%%" '
                                 'src="data:image/png;base64,%s"><br>%s</p>'
                                 % (_cap, _b64s, _cap))
                elif ext.lower() == ".txt" and _imgs:
                    text += "\n\n(Рисунков в TXT нет — выберите HTML/Word/PDF.)"
                with open(path, "w", encoding="utf-8") as f:
                    f.write(text)
                export_csv(csv_path, rows, include_non_converged=True)
            self.log_text.append(f"Отчёт сохранён: {path}")
            self.sp_w["out"].append(f"\nОтчёт: {path}"
                                    + (f"\nПоляра: {csv_path}"
                                       if ext.lower() not in (".docx", ".pdf") else ""))
        except Exception as e:
            self.sp_w["out"].append(f"\nВнимание: Не удалось сформировать отчёт: {e}")

    # =============================================================
    # ФОРМАТ КОНФИГУРАЦИИ: ПРЕСЕТЫ (ТЗ)
    # =============================================================
    def _session_params(self) -> dict:
        """Параметры SU2 текущего проекта (для экспорта пресета)."""
        import su2_preset_format as PF
        sess = getattr(self, "session", None)
        if sess is None:
            return {}
        params = {}
        try:
            keys = list(PF.key_catalogue().keys())
        except Exception:
            keys = []
        for k in keys:
            v = getattr(sess, k, None)
            if v is not None:
                params[k] = v
        if not params:
            for attr in ("turb_model", "mesh_quality", "use_ramp_aoa",
                         "cpu_cores", "compute_device"):
                if hasattr(sess, attr):
                    params[attr.upper() if attr.islower() else attr] = \
                        getattr(sess, attr)
        return params

    def export_config_preset(self):
        """Экспорт текущего конфига (или его выбранных значений) в .su2preset."""
        import su2_preset_format as PF
        w = self.pr_w
        try:
            if "table" in w:
                params = preset_table_params(w["table"])
            else:
                params = {}
            label = w["combo"].currentText() if "combo" in w else "пресет"
            if not params:
                w["out"].setText(
                    "Внимание: нечего экспортировать — сначала выберите "
                    "конфиг или заполните значения.")
                return
            # Имя файла выводим из подписи конфига (без префиксов вида
            # «Встроенный: / Официальный: / Мой: ») либо из названия пресета.
            name = label.split(": ", 1)[-1].strip() or "пресет"
            name = name.replace(":", "-").replace("/", "-")
            check = PF.validate_preset(PF.make_preset(name, params))
            if not check["ok"]:
                w["out"].setText("Внимание: Пресет не прошёл проверку:\n"
                                 + "\n".join("  • " + e
                                              for e in check["errors"]))
                return
            path, _ = QFileDialog.getSaveFileName(
                self, "Экспорт пресета", f"{name}{PF.EXTENSION}",
                f"Пресет AeroOpt (*{PF.EXTENSION});;JSON (*.json)")
            if not path:
                return
            PF.export_preset(path, name, params)
            w["out"].setText(
                PF.describe_format() + "\n\nСохранено: " + path
                + f"\nПараметров: {len(params)}\n\nСодержимое:\n"
                + "\n".join(f"  {k} = {v}" for k, v in sorted(params.items())))
            self.log_text.append(f"Пресет сохранён: {path}")
        except Exception as e:
            w["out"].setText(f"Внимание: Ошибка экспорта: {e}")

    def import_config_preset(self):
        """Импорт и проверка пресета — значения попадают в таблицу."""
        import su2_preset_format as PF
        w = self.pr_w
        path, _ = QFileDialog.getOpenFileName(
            self, "Импорт пресета", "",
            f"Пресет AeroOpt (*{PF.EXTENSION});;JSON (*.json);;Все файлы (*)")
        if not path:
            return
        try:
            preset = PF.import_preset(path)
        except Exception as e:
            w["out"].setText(f"Внимание: Не удалось прочитать пресет: {e}")
            return
        self._imported_preset = preset
        params = preset.get("params") or {}
        # Заполняем редактируемую таблицу — пользователь может править,
        # применить или сохранить как свой пресет.
        if "table" in w:
            table = w["table"]
            table.setRowCount(0)
            table.setRowCount(len(params))
            for i, (k, v) in enumerate(sorted(params.items())):
                table.setItem(i, 0, QTableWidgetItem(str(k)))
                table.setItem(i, 1, QTableWidgetItem(str(v)))
        lines = [f"Импорт: {os.path.basename(path)}",
                 f"Имя: {preset.get('name')}",
                 f"Версия формата: {preset.get('schema_version')}",
                 f"Параметров: {len(params)}"]
        for wn in preset.get("_warnings", []):
            lines.append(f"Внимание: {wn}")
        lines.append("")
        lines += [f"  {k} = {v}" for k, v in sorted(params.items())]
        w["out"].setText("\n".join(lines))
        self.log_text.append(f"Пресет импортирован: {path}")

    def apply_imported_preset(self):
        """Применяет конфиг (из таблицы или импортированный) к проекту."""
        import su2_preset_format as PF
        w = self.pr_w
        if "table" in w:
            params = preset_table_params(w["table"])
        else:
            params = {}
        preset = self._imported_preset
        if not params and preset:
            params = dict(preset.get("params") or {})
        if not params:
            w["out"].setText(
                "Внимание: Сначала импортируйте файл пресета или заполните "
                "таблицу параметров.")
            return
        try:
            catalogue = PF.key_catalogue()
        except Exception:
            catalogue = {}
        applied, skipped = [], []
        for k, v in params.items():
            if k in catalogue:
                applied.append(f"{k} = {v}")
            else:
                skipped.append(f"{k} (нет в каталоге параметров)")
        sess = getattr(self, "session", None)
        if sess is not None:
            for k, v in params.items():
                if k in catalogue:
                    try:
                        setattr(sess, k, v)
                    except Exception:
                        pass
        label = w["combo"].currentText() if "combo" in w else ""
        name = label or (preset.get("name") if preset else "конфиг")
        text = (f"Применено параметров: {len(applied)}\n"
                + "\n".join("  Готово: " + a for a in applied))
        if skipped:
            text += (f"\n\nПропущено: {len(skipped)}\n"
                     + "\n".join("  Внимание: " + s for s in skipped))
        text += ("\n\nЗначения записаны в объект расчёта проекта. Перед "
                 "запуском проверьте их в разделе Solver Settings и в меню "
                 "«SU2»: часть ключей SU2 пишется в config.cfg только при "
                 "подготовке нового расчёта.")
        w["out"].setText(text)
        self.log_text.append(f"Готово: Пресет «{name}» применён: "
                             f"{len(applied)} параметров")


# ---------------------------------------------------------------------------
# Single-instance lock — запрет двойного запуска
# ---------------------------------------------------------------------------
# Используем QLockFile (кросс-платформенный, без сторонних зависимостей).
# Если lock-файл занят, значит приложение уже запущено; вторую копию закрываем.
_INSTANCE_LOCK = None


def _acquire_single_instance_lock(app_name: str = "AeroOpt_v4"):
    """Возвращает QLockFile если это первая копия, иначе None.
    Lock-файл в %TEMP%/AeroOpt_v4.lock (Windows) или /tmp/... (Unix)."""
    try:
        lock_dir = QStandardPaths.writableLocation(
            QStandardPaths.StandardLocation.TempLocation
        )
        if not lock_dir:
            lock_dir = os.path.expanduser("~")
        os.makedirs(lock_dir, exist_ok=True)
        lock_path = os.path.join(lock_dir, f"{app_name}.lock")
        lock = QLockFile(lock_path)
        lock.setStaleLockTime(0)
        if lock.tryLock(100):
            return lock
        return None
    except Exception:
        return None


# ---------------------------------------------------------------------------
# Точка входа
# ---------------------------------------------------------------------------


def main():
    QApplication.setAttribute(Qt.AA_EnableHighDpiScaling, True)
    QApplication.setAttribute(Qt.AA_UseHighDpiPixmaps, True)
    app = QApplication(sys.argv)
    app.setFont(QFont("Segoe UI", 9))
    # Иконка окна: из папки сборки (frozen) или из корня проекта.
    try:
        from PyQt5.QtGui import QIcon as _QIcon
        _exe_dir = os.path.dirname(sys.executable) if getattr(sys, "frozen", False) else None
        _root = (_exe_dir if _exe_dir
                 else os.path.join(os.path.dirname(os.path.abspath(__file__)), os.pardir))
        _roots = [_root]
        if _exe_dir:
            # onedir-сборка PyInstaller 6: данные лежат в _internal.
            _roots.append(os.path.join(_exe_dir, "_internal"))
        _icon_paths = []
        for _r in _roots:
            _icon_paths += [os.path.join(_r, "assets", "aeroopt.ico"),
                            os.path.join(_r, "assets", "aeroopt_icon.png")]
        for _p in _icon_paths:
            if os.path.exists(_p):
                _ic = _QIcon(_p)
                if not _ic.isNull():
                    app.setWindowIcon(_ic)
                break
    except Exception:
        pass

    # Защита от двойного запуска — если AeroOpt уже открыт, вторую копию
    # тихо закрываем (без диалоговых окон, чтобы не раздражать).
    global _INSTANCE_LOCK
    _INSTANCE_LOCK = _acquire_single_instance_lock("AeroOpt_v4")
    if _INSTANCE_LOCK is None:
        # Уже запущено — тихо выходим. Пользователь увидит, что вторая
        # копия просто не открылась, а первая продолжает работать.
        return 0

    os.makedirs(WORK_DIR_BASE, exist_ok=True)
    os.makedirs(RESULTS_DIR, exist_ok=True)
    window = MainWindow()
    window.show()
    # Меню «SU2»: настройки config.cfg с подсказками, пресеты устойчивости,
    # откат config.cfg.orig.
    try:
        import su2_config_dialog
        su2_config_dialog.install_menu(window)
    except Exception as e:
        try:
            from app_logging import get_logger
            get_logger().warning("Меню SU2 не подключено: %s", e)
        except Exception:
            pass
    # Меню «Справка»: условия использования и политика конфиденциальности.
    try:
        from ui import legal as _legal
        _legal.install_menu(window)
    except Exception as e:
        try:
            from app_logging import get_logger
            get_logger().warning("Меню «Справка» не подключено: %s", e)
        except Exception:
            pass
    from ui.i18n import translate_window
    translate_window(window)
    return app.exec_()


if __name__ == "__main__":
    sys.exit(main())

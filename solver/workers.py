"""
solver/workers.py — НЕблокирующее исполнение SU2 и прогон сессий.

Патч: добавлен гибридный CPU+GPU запуск (без потери существующего
CPU-функционала). Использует helper-функции из solver.gpu_launcher.

Стратегия авто-фоллбэка (если compute_device == "cpu_gpu"):
  1. mpiexec -n N -gpu 0,1,...  (Microsoft MPI ≥10.0)
  2. mpiexec -n N + OMP_TARGET_OFFLOAD=MANDATORY  (OpenMP offload)
  3. mpiexec -n N  (чистый CPU — как раньше)

Для compute_device == "cpu" всё работает ровно как раньше.
"""

import os
import math
import re
import sys
import time
import shutil
import subprocess
from datetime import datetime
from solver.live import CpuLimit, History, Iterations, output_lines
from PyQt5.QtCore import QThread, pyqtSignal, QMutex, QWaitCondition

from config.settings import config, MESH_FILE, WORK_DIR_BASE

# Вердикт о последней построенной сетке (заполняет mesh/gmsh_generator.py).
# Нужен здесь, чтобы не перезапускать точку с другим численным пресетом,
# когда причина неудачи — сетка.
try:
    from config.settings import MESH_DIAGNOSIS
except ImportError:      # pragma: no cover
    MESH_DIAGNOSIS = {"body_fitted": True, "unresolved": [],
                      "flat": [], "reason": ""}


def mesh_quality_note():
    """Замечание о качестве сетки для лога, или None.

    ВАЖНО: это именно замечание, а не запрет повтора. Качество сетки
    определяет точность результата, но не возможность сходимости.
    Замер пользователя на plane_wing.step: на той же картезианской сетке
    (489021 тетраэдр, airfoil=6308) первый прогон встал на
    log10(rms[Rho])=0.60 при итерации 1100, а повтор с пресетом
    (CFL 2.0, MUSCL=NO, 1-й порядок) пошёл — 0.410, -1.864, -2.295,
    -2.728 — и точка завершилась успешно за 3695.8 с. Блокировать такой
    повтор значило бы оставить пользователя без единственного результата.

    Первое название функции было mesh_limits_solver_settings, и она
    обрывала цикл повторов. Это было неверно: пресет меняет не сетку, но
    меняет устойчивость схемы, и именно устойчивости часто не хватает.
    """
    if MESH_DIAGNOSIS.get("flat"):
        return ("у компонента(ов) %s нулевая толщина — тела нет в сетке "
                "вовсе" % ", ".join(MESH_DIAGNOSIS["flat"]))
    if MESH_DIAGNOSIS.get("unresolved"):
        return ("компонент(ы) %s тоньше шага сетки и попадают в неё "
                "ступенькой" % ", ".join(MESH_DIAGNOSIS["unresolved"]))
    if not MESH_DIAGNOSIS.get("body_fitted", True):
        return (MESH_DIAGNOSIS.get("reason")
                or "сетка не облегает поверхность тела")
    return None
from solver.config_builder import write_case_config, low_mach_incompressible_solver
# === ПАТЧ: импорт помощников гибридного GPU-режима =====================
from solver.gpu_launcher import (
    build_hybrid_command,
    build_cpu_fallback_command,
    is_unknown_gpu_option,
    is_openmp_offload_unavailable,
    detect_mpi_implementation,
    gpu_config_args,
    su2_gpu_capable,
)
# ======================================================================

# === Автоконфиг SU2: устойчивые пресеты при расхождении ==============
try:
    import su2_autoconfig
except Exception as _e:
    su2_autoconfig = None
    print("[AeroOpt] su2_autoconfig не загружен:", _e)
try:
    import su2_config_dialog
except Exception as _e:
    su2_config_dialog = None
    print("[AeroOpt] su2_config_dialog не загружен:", _e)
# ======================================================================
# ======================================================================

MPIEXEC_EXE = "mpiexec"


# ---------------------------------------------------------------------------
# Поиск вспомогательных исполняемых файлов SU2
# ---------------------------------------------------------------------------
def find_su2_adapt_exe() -> str:
    """Ищет исполняемый файл SU2_ADAPT (адаптация сетки по решению).

    SU2_ADAPT обычно лежит рядом с SU2_CFD.exe в каталоге bin.
    """
    candidates: list = []
    su2_dir = os.path.dirname(config.su2_exe) if getattr(config, "su2_exe", None) else ""
    if su2_dir:
        for name in ("SU2_ADAPT.exe", "SU2_ADAPT", "su2_adapt.exe", "su2_adapt"):
            candidates.append(os.path.join(su2_dir, name))
    su2_home = os.environ.get("SU2_HOME") or os.environ.get("SU2_RUN")
    if su2_home:
        for sub in ("bin", ""):
            for name in ("SU2_ADAPT.exe", "SU2_ADAPT", "su2_adapt.exe", "su2_adapt"):
                candidates.append(os.path.join(su2_home, sub, name))
    for path in candidates:
        try:
            if path and os.path.isfile(path):
                return os.path.abspath(path)
        except Exception:
            continue
    which = shutil.which("SU2_ADAPT") or shutil.which("SU2_ADAPT.exe")
    if which:
        return which
    return ""


def run_su2_adapt(case_dir: str, mesh_path: str, restart_path: str,
                  adapt_markers=("airfoil",), abs_error: float = 1e-6,
                  log_cb=None) -> str:
    """Запускает SU2_ADAPT: адаптивная перестройка сетки по решению.

    Требования:
      * SU2_ADAPT найден рядом с SU2_CFD.exe (иначе RuntimeError);
      * restart.dat — решение из завершённого расчёта той же сетки.

    Работает в каталоге case_dir (туда кладутся mesh.su2, restart.dat,
    адаптационный config.cfg). Результат — mesh_adapt.su2 в case_dir;
    возвращается путь к нему.
    """
    adapt_exe = find_su2_adapt_exe()
    if not adapt_exe:
        raise RuntimeError(
            "SU2_ADAPT не найден рядом с SU2_CFD.exe. "
            "Установите полный дистрибутив SU2 (с адаптивным модулем).")

    def _log(m):
        if log_cb:
            try:
                log_cb(m)
            except Exception:
                pass

    os.makedirs(case_dir, exist_ok=True)
    shutil.copy2(mesh_path, os.path.join(case_dir, "mesh.su2"))
    shutil.copy2(restart_path, os.path.join(case_dir, "restart.dat"))

    markers = [str(m).strip() for m in (adapt_markers or []) if str(m).strip()]
    if not markers:
        markers = ["airfoil"]

    cfg_path = os.path.join(case_dir, "adapt.cfg")
    with open(cfg_path, "w", encoding="utf-8") as f:
        f.write(
            "SOLVER= EULER\n"
            "MATH_PROBLEM= DIRECT\n"
            "MESH_FORMAT= SU2\n"
            "MESH_FILENAME= mesh.su2\n"
            "RESTART_FILENAME= restart.dat\n"
            "MESH_OUT_FILENAME= mesh_adapt.su2\n"
            f"MARKER_ADAPT= ( {' '.join(markers)} )\n"
            f"ADAPT_ABS_ERROR= {float(abs_error):g}\n"
            "ADAPT_BOUNDARY= YES\n"
            "ADAPT_NUM_ADAPT= 1\n"
            "ADAPT_STATISTICS= YES\n"
        )

    _log(f"SU2_ADAPT: {adapt_exe}")
    _log(f"   Сетка: mesh.su2, решение: restart.dat, маркеры: {markers}")
    try:
        proc = subprocess.run(
            [adapt_exe, "adapt.cfg"],
            cwd=case_dir,
            capture_output=True,
            text=True,
            encoding="utf-8", errors="replace",
            timeout=3600,
            **hidden_subprocess_kwargs(),
        )
    except subprocess.TimeoutExpired:
        raise RuntimeError("SU2_ADAPT превысил таймаут 60 мин.") from None
    except Exception as e:
        raise RuntimeError(f"Не удалось запустить SU2_ADAPT: {e}") from e

    out_mesh = os.path.join(case_dir, "mesh_adapt.su2")
    if proc.returncode != 0 or not os.path.isfile(out_mesh):
        tail = (proc.stdout or "")[-1500:] + (proc.stderr or "")[-1500:]
        raise RuntimeError("SU2_ADAPT завершился ошибкой.\n" + tail)
    _log("Готово: Адаптация завершена: mesh_adapt.su2")
    return out_mesh


def _mesh_npoin(mesh_path: str):
    """Читает число точек из mesh.su2 (NMARK-формат). Возвращает int|None."""
    try:
        with open(mesh_path, "r", encoding="ascii", errors="ignore") as f:
            for ln in f:
                s = ln.strip()
                if s.startswith("NPOIN="):
                    try:
                        return int(s.split("=", 1)[1].strip())
                    except (ValueError, IndexError):
                        return None
                if s.startswith(("NELEM=", "NMARK=")):
                    continue
    except OSError:
        pass
    return None


# ---------------------------------------------------------------------------
# ТЗ п.8 — скрытие «чёрного окна» консоли SU2 на Windows
# ---------------------------------------------------------------------------
CREATE_NO_WINDOW = 0x08000000
CREATE_NEW_PROCESS_GROUP = 0x00000200
STARTF_USESHOWWINDOW = 0x00000001
SW_HIDE = 0


def hidden_subprocess_kwargs() -> dict:
    if sys.platform != "win32":
        return {}
    si = subprocess.STARTUPINFO()
    si.dwFlags |= STARTF_USESHOWWINDOW
    si.wShowWindow = SW_HIDE
    return {"creationflags": CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP,
            "startupinfo": si}


# ---------------------------------------------------------------------------
# parse helpers
# ---------------------------------------------------------------------------
_SU2_ERROR_KEYWORDS = ("error", "exception", "cannot", "fail", "not found",
                       "invalid option", "appears twice")


def su2_log_gate(line, budget=0):
    """Решает, показывать ли строку вывода SU2 в логе приложения.

    Возвращает ``(показывать, новый_бюджет)``.

    SU2 печатает ошибку в три приёма: ``Error in "func":``, разделитель
    ``---- Error Exit ----`` и только ПОТОМ настоящую причину, например
    ``Line 52 TIME_DISCRETE_FLOW: invalid option name``. Раньше в лог
    попадали лишь строки со словом "error", поэтому причина терялась и
    приходилось гадать. Теперь после строки-признака следующие ``budget``
    строк печатаются как есть.
    """
    if budget > 0:
        return True, budget - 1
    low = (line or "").lower()
    if any(kw in low for kw in _SU2_ERROR_KEYWORDS):
        return True, 30
    return False, 0


_HISTORY_LINE = re.compile(r"^\s*(\d+)\s*\|\s*([-\deE.+]+)")


# Параметры детектора застоя. Вынесены в константы, чтобы их можно было
# менять и проверять тестами, не запуская SU2.
STALL_PATIENCE = 1000   # итераций без нового минимума невязки
STALL_RISE = 0.15       # рост относительно минимума вдали от цели
STALL_LOW_RMS = -4.0    # граница раннего отсечения, НЕ критерий сходимости
STALL_SPIKE_GRACE = 100 # не прерывать по одиночному скачку после низкой невязки
STALL_START = 50        # не судить раньше: совпадает с CONV_STARTITER
STALL_FLAT_MARGIN = 1.0  # порядков до цели сходимости — дальше ждать нечего
DEFAULT_CONV_MINVAL = -7.0  # как в CONV_RESIDUAL_MINVAL у config_builder

# Порог, выше которого коэффициент считается физически невозможным и
# расценен как blow-up (расхождение), а не как результат. У самолёта при
# M=0.176 CL/CD — единицы-десятки; 1e3 уже срыв, 1e19 — явный разлёт.
MAX_PHYSICAL_COEFF = 1e3


def stall_patience_for(max_iter):
    """Терпение детектора, согласованное с лимитом итераций.

    Фиксированные 1000 итераций годятся для лимита 6000, но на коротком
    прогоне в 500 итераций детектор просто не успевал сработать — расчёт
    расходился и умирал раньше. Терпение берётся как шестая часть лимита
    в коридоре 150..1000: на коротких прогонах решение принимается
    быстрее, на длинных не дёргается на каждом плато адаптивного CFL.
    """
    try:
        mi = int(max_iter)
    except (TypeError, ValueError):
        mi = 0
    if mi <= 0:
        return STALL_PATIENCE
    return int(max(150, min(STALL_PATIENCE, mi // 6)))


def stall_verdict(it, rms, best_rms, best_iter,
                  patience=STALL_PATIENCE, rise=STALL_RISE, start=STALL_START,
                  conv_minval=DEFAULT_CONV_MINVAL,
                  flat_margin=STALL_FLAT_MARGIN):
    """Решение детектора застоя по одной строке лога SU2.

    Возвращает ``(best_rms, best_iter, причина)``: причина — строка, если
    расчёт пора прерывать, иначе ``None``.

    Детектор экономит время при явном застое вдали от цели. Старый
    минимум может оказаться одиночным провалом при адаптации CFL.
    На низких невязках оставляем решение за SU2, даже если его цель
    строже. Отсутствие причины прерывания не означает сходимость.
    """
    if rms != rms:
        return best_rms, best_iter, None
    if best_rms is None or rms < best_rms:
        return rms, it, None
    if rms <= max(STALL_LOW_RMS, conv_minval):
        return best_rms, best_iter, None
    if it >= start and it - best_iter >= patience:
        if rms > best_rms + rise:
            return best_rms, best_iter, (
                "Расчёт не сходится: невязка не улучшалась %d итераций. "
                "Лучшее значение log10(res)=%.3f на итерации %d, "
                "сейчас %.3f."
                % (it - best_iter, best_rms, best_iter, rms))
        if best_rms > conv_minval + flat_margin:
            return best_rms, best_iter, (
                "Расчёт встал: невязка не улучшалась %d итераций и "
                "осталась на log10(res)=%.3f при цели сходимости %.1f. "
                "Остановка по правилу раннего прерывания AeroOpt."
                % (it - best_iter, best_rms, conv_minval))
    return best_rms, best_iter, None


def parse_iteration_line(line: str):
    """Строка таблицы итераций SU2: |  123|  -3.45| ..."""
    cells = [c.strip() for c in line.split("|") if c.strip()]
    if len(cells) >= 2:
        try:
            return int(float(cells[0])), float(cells[1])
        except ValueError:
            return None
    return None


def symmetry_scale(case_dir: str) -> float:
    """2.0, если расчёт шёл по половине модели, иначе 1.0.

    При включённой плоскости симметрии в сетке только половина самолёта,
    а REF_AREA берётся по полному крылу (справочные данные считаются до
    резки). SU2 интегрирует давление по тем маркерам, которые есть в
    сетке, поэтому подъёмная сила, сопротивление и момент выходят ровно
    вдвое меньше настоящих. L/D — отношение — от этого не меняется.

    Признак берётся из config.cfg того же каталога: незакомментированная
    строка MARKER_SYM хотя бы с одним именем. Выключенная плоскость
    записывается как «% MARKER_SYM= ( ... )  # выключено», поэтому
    строки с «%» пропускаются — в SU2 это единственный символ
    комментария.
    """
    try:
        cfg = os.path.join(case_dir, "config.cfg")
        if not os.path.exists(cfg):
            return 1.0
        with open(cfg, "r", encoding="utf-8", errors="ignore") as f:
            for ln in f:
                t = ln.strip()
                if not t or t.startswith("%"):
                    continue
                if not t.upper().startswith("MARKER_SYM"):
                    continue
                rhs = t.split("=", 1)[1] if "=" in t else ""
                if [n for n in re.split(r"[(),\s]+", rhs) if n]:
                    return 2.0
        return 1.0
    except Exception:
        return 1.0


def parse_history(case_dir: str):
    """Читает итоговые CL/CD/CMy из history*.csv. Возвращает dict или None."""
    try:
        hist = None
        for name in sorted(os.listdir(case_dir), key=lambda n: (n.lower() != "history.csv", n)):
            low = name.lower()
            if low.startswith("history") and low.endswith((".csv", ".dat")):
                hist = os.path.join(case_dir, name)
                break
        if not hist:
            return None
        with open(hist, "r", encoding="utf-8", errors="ignore") as f:
            lines = [ln.strip() for ln in f if ln.strip()]
        header, data = None, []
        for i, ln in enumerate(lines):
            if "," in ln and re.search(r"[A-Za-z]", ln):
                header = [h.strip().strip('"').lower() for h in ln.split(",")]
                data = lines[i + 1:]
                break
        if header is None or not data:
            return None

        def col(*names):
            for nm in names:
                if nm in header:
                    return header.index(nm)
            return None

        iiter = col("inner_iter", "iter")
        icl = col("cl")
        icd = col("cd")
        icm = col("cmy", "cm", "cmz")
        # Сжимаемый решатель пишет rms[Rho]; несжимаемый (INC_*) не имеет
        # уравнения плотности — его колонки rms[P], rms[Ux], rms[Uy],
        # rms[Uz]. Без колонок INC прогон INC_EULER сходился до -8 по
        # давлению, а в лог писалось log10(rms[Rho])=None, и сравнение
        # прогонов шло вслепую.
        irms = col("rms[rho]", "rms[p]", "rms[pressure]", "res_rms_rho",
                   "rms[res_rho]")
        if icl is None or icd is None:
            return None
        out = {"cl": None, "cd": None, "cm": 0.0, "iters": len(data),
               "rms": None}
        for ln in reversed(data):
            parts = [p.strip().strip('"') for p in ln.split(",")]
            if len(parts) <= max(icl, icd):
                continue
            try:
                if iiter is not None and iiter < len(parts) and parts[iiter].isdigit():
                    out["last_iter"] = int(parts[iiter])
                out["cl"] = float(parts[icl])
                out["cd"] = float(parts[icd])
                if icm is not None and len(parts) > icm:
                    out["cm"] = float(parts[icm])
                if irms is not None and len(parts) > irms:
                    try:
                        out["rms"] = float(parts[irms])
                    except ValueError:
                        out["rms"] = None
                break
            except ValueError:
                continue
        else:
            return None
        # Расчёт по половине модели даёт половину сил при полном REF_AREA.
        _k = symmetry_scale(case_dir)
        if _k != 1.0:
            out["cl"] = out["cl"] * _k
            out["cd"] = out["cd"] * _k
            out["cm"] = out["cm"] * _k
            out["half_model"] = True
        else:
            out["half_model"] = False
        if not all(math.isfinite(out[k]) for k in ("cl", "cd", "cm")):
            return None
        if out["rms"] is not None and not math.isfinite(out["rms"]):
            return None
        if not out["half_model"]:
            for key in ("cmx", "cmz", "csf"):
                j = col(key)
                if j is not None and j < len(parts):
                    try:
                        val = float(parts[j])
                        if math.isfinite(val):
                            out[key] = val
                    except ValueError:
                        pass
        # Ограничиваем размер истории в JSON независимо от лимита итераций.
        trace = []
        stride = max(1, math.ceil(len(data)/100))
        for index in sorted(set(range(0, len(data), stride)) | {len(data)-1}):
            parts = [p.strip().strip('"') for p in data[index].split(",")]
            try:
                sample = [index+1, _k*float(parts[icl]), _k*float(parts[icd]),
                          _k*float(parts[icm]) if icm is not None else None,
                          float(parts[irms]) if irms is not None else None]
                if all(v is None or math.isfinite(v) for v in sample):
                    trace.append(sample)
            except (ValueError, IndexError):
                continue
        out["trace"] = trace
        out["spread"] = {}
        for key, j in (("cl", icl), ("cd", icd), ("cm", icm)):
            if j is None or len(data) < 20:
                continue
            try:
                vals = [float(line.split(",")[j].strip().strip('"')) for line in data[-20:]]
                if all(map(math.isfinite, vals)):
                    out["spread"][key] = _k*(max(vals)-min(vals))
            except (ValueError, IndexError):
                continue
        return out
    except Exception:
        return None


# ---------------------------------------------------------------------------
# SU2Worker — исполнение одной расчётной точки в указанном каталоге
# ---------------------------------------------------------------------------
class SU2Worker:
    """Неблокирующий «исполнитель»; вызывается из потока раннера.

    Колбэки: log_cb(str), progress_cb(percent 0..100 точки).

    ПАТЧ: добавлены атрибуты compute_device ('cpu' | 'cpu_gpu') и
    gpu_percent (0..100). При compute_device='cpu' поведение
    полностью совпадает с прежним — никаких регрессий.
    """

    def __init__(self, case_dir: str, cpu_cores: int = 1,
                 log_cb=None, progress_cb=None,
                 compute_device: str = "cpu", gpu_percent: int = 0):
        self.case_dir = case_dir
        self.cpu_cores = max(1, int(cpu_cores))
        self.log_cb = log_cb or (lambda m: None)
        self.progress_cb = progress_cb or (lambda p: None)
        self._stop = False
        self._case_counter = int(time.time() * 10) % 100000
        self._tail = []
        self.live_cb = None
        self.cpu_limit = None
        # === ПАТЧ: гибридный GPU-режим ===================================
        self.compute_device = str(compute_device or "cpu")
        self.gpu_percent = int(gpu_percent or 0)
        # Счётчик попыток для авто-фоллбэка: 0 = ещё не пробовали,
        # 1 = mpiexec -gpu не сработал, 2 = OpenMP offload не сработал.
        self._gpu_attempts = 0
        # =================================================================

    def stop(self):
        self._stop = True

    # ------------------------------------------------------------------
    def _result(self, aoa, ok, error_msg="", stopped=False, rms=None):
        # Порядок схемы записывается в результат: по нему _better_result
        # выбирает, какой из прогонов точки оставить.
        second = None
        if su2_autoconfig is not None:
            try:
                v = su2_autoconfig.read_config_values(
                    os.path.join(self.case_dir, "config.cfg"), ("MUSCL_FLOW",))
                if v:
                    second = str(v.get("MUSCL_FLOW", "")).upper().startswith("Y")
            except Exception:
                second = None
        return {"aoa": aoa, "cl": 0.0, "cd": 0.0, "cm": 0.0, "rms": rms,
                "error": (not ok) and (not stopped), "error_msg": error_msg,
                "stopped": stopped, "second_order": second}

    def _tail_text(self, n=12):
        return "\n".join(self._tail[-n:])

    # ------------------------------------------------------------------
    def _build_cmd(self, exe: str) -> tuple:
        """Формирует (cmd, env_overlay) с учётом compute_device/gpu_percent.

        CPU: OpenMP (-t N), MPI (mpiexec -n N) или один поток.

        Для compute_device=='cpu_gpu':
            mpiexec -n N -gpu 0,1,... exe config.cfg + OMP_TARGET_OFFLOAD=MANDATORY
        """
        cfg_path_rel = "config.cfg"  # cwd = case_dir

        if self.compute_device == "cpu_gpu" and self.gpu_percent > 0:
            # Гибридный путь: ищем mpiexec. Если его нет — fallback на однопроцессный
            # запуск с OMP_TARGET_OFFLOAD (SU2 может использовать OpenMP offload
            # и без mpiexec, если собрана с -fopenmp).
            mpiexec_exe = shutil.which(config.mpiexec) if hasattr(config, "mpiexec") else None
            if mpiexec_exe and self.cpu_cores > 1:
                if self._gpu_attempts == 0:
                    cmd, env_overlay = build_hybrid_command(
                        mpiexec=mpiexec_exe,
                        n_proc=self.cpu_cores,
                        su2_exe=exe,
                        cfg_path=cfg_path_rel,
                        compute_device="cpu_gpu",
                        gpu_percent=self.gpu_percent,
                    )
                    return cmd, env_overlay, "mpiexec-gpu"
                else:
                    # Уже пробовали mpiexec-gpu и не вышло — OpenMP offload
                    cmd, env_overlay = build_cpu_fallback_command(
                        mpiexec=mpiexec_exe,
                        n_proc=self.cpu_cores,
                        su2_exe=exe,
                        cfg_path=cfg_path_rel,
                        use_openmp_offload=True,
                        gpu_percent=self.gpu_percent,
                    )
                    return cmd, env_overlay, "omp-offload"
            else:
                # Нет mpiexec (или cores==1) — однопроцессный запуск с OpenMP offload
                # SU2 в одном процессе сама выгрузит ядра на GPU при OMP_TARGET_OFFLOAD.
                env_overlay = {
                    "OMP_TARGET_OFFLOAD": "MANDATORY",
                }
                if shutil.which("nvidia-smi"):
                    env_overlay.setdefault("ACC_DEVICE_TYPE", "NVIDIA")
                if shutil.which("rocm-smi"):
                    env_overlay.setdefault("ACC_DEVICE_TYPE", "AMD")
                return [exe, cfg_path_rel], env_overlay, "omp-offload-single"

        # Наличие mpiexec не означает, что SU2 собран с MPI.
        parallel = config.data.get("parallel", "omp")
        if self.cpu_cores > 1 and parallel == "mpi":
            return [config.mpiexec, "-n", str(self.cpu_cores), exe, cfg_path_rel], {"OMP_NUM_THREADS": "1"}, "cpu"
        if self.cpu_cores > 1 and parallel == "omp":
            n = str(self.cpu_cores)
            env = {"OMP_NUM_THREADS": n, "OMP_DYNAMIC": "FALSE",
                   "OMP_WAIT_POLICY": os.environ.get("OMP_WAIT_POLICY", "PASSIVE")}
            return [exe, "-t", n, cfg_path_rel], env, "cpu"
        return [exe, cfg_path_rel], {"OMP_NUM_THREADS": "1"}, "cpu"

    # ------------------------------------------------------------------
    def run(self, aoa: float):
        exe = config.su2_exe
        cfg_path = os.path.join(self.case_dir, "config.cfg")
        mesh_path = os.path.join(self.case_dir, "mesh.su2")
        if not exe or not os.path.exists(exe):
            return self._result(aoa, False,
                f"Не найден SU2_CFD:\n{exe}\n\n"
                "Укажите путь в Solver Settings или установите SU2 автоматически.")
        if not os.path.exists(cfg_path):
            return self._result(aoa, False, "Отсутствует config.cfg в каталоге расчёта.")
        if not os.path.exists(mesh_path):
            return self._result(aoa, False,
                "Отсутствует mesh.su2. Постройте расчётную сетку заново.")

        # Проверяем config.cfg ДО запуска SU2. Иначе SU2 падает с
        # «Error in TokenizeString(): ... no "=" sign», а в логе это
        # выглядит как загадочный обрыв без указания строки.
        try:
            import su2_autoconfig as _ac
            _ok, _problems = _ac.validate_config(cfg_path)
        except Exception:
            _ok, _problems = True, []
        if not _ok:
            _lines = "\n".join(f"   стр. {n}: {txt!r}  <- {why}"
                                for n, txt, why in _problems[:5])
            return self._result(
                aoa, False,
                "config.cfg нечитаем для SU2 — запуск отменён.\n\n"
                f"{_lines}\n\n"
                "SU2 понимает как комментарий только '%', а не '#': любая "
                "строка без '=' роняет решатель. Исправьте файл или "
                "восстановите config.cfg.orig.")

        cmd, env_overlay, launch_mode = self._build_cmd(exe)

        # === ПАТЧ: лог GPU-режима =========================================
        if launch_mode != "cpu" and not su2_gpu_capable(exe):
            # Стандартные сборки SU2 с su2code.org идут без CUDA/HIP.
            # OMP_TARGET_OFFLOAD=MANDATORY в них ничего никуда не
            # выгружает, а прежняя надпись «Гибридный режим: GPU 82%»
            # обещала то, чего на самом деле не происходило.
            self.log_cb(
                "Внимание: рядом с SU2_CFD нет библиотек CUDA/HIP — эта "
                "сборка SU2 считает только на CPU."
            )
            self.log_cb(
                "Процент GPU в настройках на такой расчёт не влияет. "
                "Официальные сборки SU2 (win64-omp, win64-mpi, linux64-omp, "
                "linux64-mpi) видеокарту не используют: в release-конфигурации "
                "SU2 опция -Denable-cuda не включена ни для одной платформы. "
                "Для GPU нужен SU2, собранный из исходников с meson "
                "setup -Denable-cuda=true, и только под NVIDIA. "
                "Поддержки AMD/ROCm в SU2 нет — опции HIP в meson_options.txt "
                "не существует."
            )
            self.compute_device = "cpu"
            cmd, env_overlay, launch_mode = self._build_cmd(exe)
        # ENABLE_CUDA пишется в config.cfg только когда GPU-режим реально
        # состоялся: сборка умеет CUDA и команда построена под GPU.
        try:
            _sess = getattr(self, "session", None)
            if _sess is not None:
                _sess.enable_cuda = (launch_mode != "cpu")
        except Exception:
            pass
        if launch_mode != "cpu":
            self.log_cb(
                f"Гибридный режим ({launch_mode}): GPU {self.gpu_percent}%, "
                f"ядер CPU {self.cpu_cores}"
            )
            # Пишем в лог подсказку, какие строки можно добавить в config.cfg
            # при ручной настройке (но фактически cfg не меняем).
            for line in gpu_config_args(self.compute_device, self.gpu_percent):
                self.log_cb(f"  {line}")
            # Детектим MPI один раз — для информационного лога
            mpi_impl = detect_mpi_implementation()
            if mpi_impl != "unknown":
                self.log_cb(f"  MPI: {mpi_impl}")
        # =================================================================

        self.log_cb(f"[{datetime.now().strftime('%H:%M:%S')}] Запуск: {' '.join(cmd)} "
                    f"(cwd={self.case_dir})")
        # Какой именно конфиг сейчас пойдёт в расчёт: порядок схемы, CFL и
        # применённый пресет. Без этой строки в логе видно только имя файла.
        if su2_autoconfig is not None:
            try:
                self.log_cb("  " + su2_autoconfig.describe_config_scheme(
                    os.path.join(self.case_dir, "config.cfg")))
            except Exception:
                pass

        self.cpu_limit = None
        if launch_mode == "cpu":
            if "-n" in cmd:
                if not shutil.which(cmd[0]):
                    return self._result(aoa, False, "Не найден mpiexec. Установите MPI или выберите OpenMP.")
                self.log_cb(f"MPI · запрошено процессов {self.cpu_cores}")
            elif "-t" in cmd:
                self.log_cb(f"OpenMP · запрошено потоков {self.cpu_cores}")
            else:
                self.log_cb("SU2 · один поток")
        history = History(self.case_dir)
        try:
            proc = subprocess.Popen(
                cmd, cwd=self.case_dir,
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, bufsize=1, errors="replace",
                env={**os.environ, **env_overlay},
                **hidden_subprocess_kwargs())
        except Exception as e:
            return self._result(aoa, False, f"Не удалось запустить SU2: {e}")

        if "-t" in cmd:
            try:
                self.cpu_limit = CpuLimit(proc, self.cpu_cores)
                self.log_cb(f"Доступно логических CPU для SU2 · {len(self.cpu_limit.allowed)}")
            except (OSError, AttributeError) as exc:
                self.log_cb(f"Изменение лимита CPU недоступно ({exc})")

        max_iter = 300
        check_limit = False
        conv_minval = DEFAULT_CONV_MINVAL
        try:
            with open(cfg_path, "r", encoding="utf-8", errors="ignore") as f:
                _cfg_text = f.read()
                m = re.search(
                    r"^\s*(?:INNER_ITER|ITER)\s*=\s*(\d+)",
                    _cfg_text,
                    re.M,
                )
                if m:
                    max_iter = int(m.group(1)) or 300
                # Цель сходимости нужна детектору застоя: плоская невязка
                # вдали от неё может указывать на застой.
                mc = re.search(
                    r"^\s*CONV_RESIDUAL_MINVAL\s*=\s*([-+\d.eE]+)",
                    _cfg_text,
                    re.M,
                )
                if mc:
                    conv_minval = float(mc.group(1))
                    # An explicit CONV_FIELD can monitor drag or another quantity.
                    check_limit = bool(m and int(m.group(1)) > 0 and not re.search(
                        r"^\s*CONV_FIELD\s*=", _cfg_text, re.M | re.I))
        except Exception:
            pass

        nan_count = 0
        last_rms = None
        # После выхода из области малой невязки даём краткому скачку
        # затухнуть. Устойчивый рост и NaN всё ещё прерывают расчёт.
        low_at = None
        plateau_logged = False
        patience = stall_patience_for(max_iter)
        best_rms = None
        best_iter = 0
        # =================================================================
        # === ПАТЧ: для авто-фоллбэка собираем весь вывод ==================
        all_output_lines: list = []
        err_mode = 0
        monitor = Iterations(max_iter, symmetry_scale(self.case_dir))
        # =================================================================

        for header, line in output_lines(proc, history):
            if self._stop:
                proc.terminate()
                return self._result(aoa, False, stopped=True)
            if not line:
                continue
            if not header:
                self._tail.append(line)
                if len(self._tail) > 200:
                    self._tail = self._tail[-200:]
                # === ПАТЧ: копим вывод для детекта ошибок MPI/SU2 =========
                all_output_lines.append(line)
                if len(all_output_lines) > 1000:
                    all_output_lines = all_output_lines[-1000:]
                # =========================================================

            show, err_mode = su2_log_gate(line, err_mode) if not header else (False, err_mode)
            if show:
                self.log_cb(f"  SU2: {line}")

            sample = monitor.read(line, header)
            if sample:
                parsed = sample["it"], sample["rms"]
                if self.live_cb:
                    self.live_cb(sample)
            elif not header and monitor.columns is None:
                parsed = parse_iteration_line(line)
            else:
                parsed = None
            if parsed:
                it, rms = parsed
                last_rms = rms
                best_rms, best_iter, stall_why = stall_verdict(
                    it, rms, best_rms, best_iter,
                    patience=patience, conv_minval=conv_minval)
                if math.isfinite(rms) and rms <= max(STALL_LOW_RMS, conv_minval):
                    low_at = it
                    if not plateau_logged and it - best_iter >= patience:
                        self.log_cb(
                            f"Низкая невязка log10(res)={rms:.3f}, цель {conv_minval:g}. "
                            "SU2 продолжает расчёт. Проверьте динамику Cl и Cd.")
                        plateau_logged = True
                if stall_why and (low_at is None or it - low_at >= STALL_SPIKE_GRACE):
                    proc.terminate()
                    _r = self._result(
                        aoa, False,
                        stall_why + "\n"
                        f"AeroOpt остановил SU2 на итерации {it}. "
                        f"CONV_RESIDUAL_MINVAL = {conv_minval:g}.\n\n"
                        "Что попробовать:\n"
                        "  1. Пересобрать сетку после изменения геометрии.\n"
                        "  2. Снять галочку «Быстрый CFL» или снизить "
                        "CFL_ADAPT_PARAM.\n"
                        "  3. Уменьшить угол атаки.\n\n"
                        f"Хвост лога:\n{self._tail_text()}",
                        rms=best_rms)
                    # Коэффициенты к этому моменту уже посчитаны и лежат в
                    # history.csv. Без них прерванный прогон возвращал нули,
                    # и повтор с другим пресетом перезаписывал каталог —
                    # сравнить два прогона было не с чем.
                    _h = parse_history(self.case_dir)
                    if _h:
                        _r.update({"cl": _h["cl"], "cd": _h["cd"],
                                   "cm": _h["cm"]})
                    return _r
                if rms != rms:
                    nan_count += 1
                    if nan_count >= 3:
                        proc.terminate()
                        return self._result(
                            aoa, False,
                            "Решение разошлось (NaN в невязках).\n"
                            "Попробуйте снизить CFL или сделать сетку грубее.\n\n"
                            f"Хвост лога:\n{self._tail_text()}")
                self.progress_cb(max(0, min(99, int(round(100.0 * it / max_iter)))))
                if it % 20 == 0 or it >= max_iter - 1:
                    status = f"  итерация {it}/{max_iter}, log10(res)={rms:.3f}"
                    if sample and sample["rate"]:
                        minutes, seconds = divmod(round(sample["eta"]), 60)
                        status += (f" · {sample['rate']:.2f} ит/с · до лимита точки "
                                   f"≈{minutes} мин {seconds:02d} с")
                    self.log_cb(status)

        rc = proc.wait()
        self.progress_cb(100)
        if self._stop:
            return self._result(aoa, False, stopped=True)

        # === ПАТЧ: авто-фоллбэк для GPU-режима ============================
        if rc != 0 and launch_mode == "mpiexec-gpu":
            full_output = "\n".join(all_output_lines)
            if is_unknown_gpu_option(full_output):
                self.log_cb(
                    "Внимание: mpiexec не поддерживает опцию -gpu → фоллбэк "
                    "на OpenMP target offload."
                )
                self._gpu_attempts = 1
                return self.run(aoa)  # перезапуск с omp-offload
        if rc != 0 and launch_mode == "omp-offload" and self.compute_device == "cpu_gpu":
            full_output = "\n".join(all_output_lines)
            if is_openmp_offload_unavailable(full_output):
                self.log_cb(
                    "Внимание: SU2 собрана без GPU-поддержки (CUDA/HIP) → фоллбэк "
                    "на чистый CPU. Гибридный режим не активен."
                )
                self._gpu_attempts = 2
                self.compute_device = "cpu"  # дальше идём как обычный CPU
                return self.run(aoa)
        # =================================================================

        if rc != 0:
            return self._result(aoa, False,
                f"SU2 завершился с кодом ошибки {rc}.\n\n"
                f"Хвост лога:\n{self._tail_text()}")

        hist = parse_history(self.case_dir)
        if hist is None:
            return self._result(aoa, False,
                "SU2 отработал, но history не содержит CL/CD.\n"
                "Возможные причины: в mesh.su2 нет маркера 'airfoil', "
                "решение разошлось, итераций слишком мало.\n\n"
                f"Хвост лога:\n{self._tail_text()}")
        if abs(hist["cl"]) < 1e-12 and abs(hist["cd"]) < 1e-12:
            return self._result(aoa, False,
                "SU2 вернул нулевые CL/CD: силы не посчитаны.\n"
                "Проверьте, что тело самолёта нанесено на границу 'airfoil' "
                "и геометрия замкнута.")

        # Физический потолок коэффициентов. Разошедшийся расчёт (дырявая
        # стенка, вывернутые ячейки) всё равно пишет history.csv, и числа
        # 1e19 проходят проверку «не нули» выше. Такие коэффициенты — не
        # результат, а признак срыва: у самолёта при M=0.176 CL/CD физически
        # в пределах десятков, а 1e19 это 10^19 — явный blow-up.
        for _k, _name in (("cl", "CL"), ("cd", "CD"), ("cm", "CM")):
            try:
                _v = float(hist[_k])
            except (KeyError, TypeError, ValueError):
                continue
            if abs(_v) > MAX_PHYSICAL_COEFF:
                return self._result(aoa, False,
                    f"Решение разошлось ({_name}={_v:.3g} — физически "
                    f"невозможно, предел {MAX_PHYSICAL_COEFF:g}).\n"
                    "Проверьте сетку: стенка 'airfoil' должна быть "
                    "замкнутой (без дыр), иначе маркер стены дырявый и "
                    "давление интегрируется по потоку.\n\n"
                    f"Хвост лога:\n{self._tail_text()}")

        res = self._result(aoa, True, rms=hist.get("rms"))
        res.update(hist)
        # Read the final CSV iteration, not the number of saved samples or
        # the historical minimum. A clean process exit is not convergence.
        if (check_limit and hist.get("last_iter", -1) >= max_iter - 1
                and hist.get("rms") is not None and hist["rms"] > conv_minval):
            note = (f"Достигнут лимит {max_iter} итераций. Последняя невязка "
                    f"log10(res)={hist['rms']:.3f}, цель {conv_minval:g}. "
                    "Сходимость не подтверждена. Коэффициенты сохранены для проверки.")
            res.update(converged=False, convergence_note=note)
            self.log_cb("Внимание: " + note)
        if hist.get("half_model"):
            res["half_model"] = True
            self.log_cb(
                "  расчёт по половине модели: Cl, Cd и Cm удвоены — в сетке "
                "только половина самолёта, а REF_AREA взята по полному крылу.")
        return res


# ---------------------------------------------------------------------------
# SessionRunner — последовательный прогон точек сессии (single/sweep)
# ---------------------------------------------------------------------------
class SessionRunner(QThread):
    log_signal = pyqtSignal(str)
    progress_signal = pyqtSignal(int)          # общий прогресс 0..100
    live_signal = pyqtSignal(object)
    result_ready = pyqtSignal(object)          # dict результата
    paused_signal = pyqtSignal()
    finished_all = pyqtSignal()
    # Автоконфиг: поток расчёта шлёт запрос, диалог показывается в GUI-потоке

    def change_cpu_limit(self, cores):
        self.session.cpu_cores = cores
        queued = f"При следующем запуске SU2 выбрано CPU · {cores}."
        limit = getattr(self._worker, "cpu_limit", None)
        if limit is None:
            return "Текущий запуск без регулировки OpenMP. " + queued
        try:
            active = limit.apply(cores)
        except OSError as exc:
            return f"Не удалось изменить лимит CPU ({exc}). " + queued
        return (f"Сейчас доступно логических CPU · {active}, "
                f"потоков OpenMP при запуске · {limit.threads}. " + queued)

    def __init__(self, session, parent=None):
        super().__init__(parent)
        self.session = session
        self._pause_requested = False
        self._cancel_requested = False
        self._worker = None
        # Автоконфиг
        self._recovery_declined = False   # пользователь отказался — больше не спрашивать
        self._auto_preset = None          # 'safe'|'ultra' — применять ко всем точкам серии
        # Замечание о качестве сетки показывается один раз за сессию.
        # Атрибут обязан жить именно здесь: читает его SessionRunner.run,
        # а не SU2Worker. Когда он по ошибке был объявлен в SU2Worker,
        # первый же повтор прогона падал с
        # AttributeError: 'SessionRunner' object has no attribute
        # '_mesh_note_shown' — уже после успешно посчитанной сетки.
        self._mesh_note_shown = False
        # Слот-приёмник живёт в главном потоке (объект QThread создан там),
        # поэтому модальный диалог внутри него безопасен.

    # ------------------------------------------------------------------
    def request_pause(self):
        """Мягкая пауза: вступает в силу ПОСЛЕ текущей точки.

        Текущий расчёт SU2 не прерывается — прогресс не теряется («не
        обнуляется»). Жёсткое прерывание делает request_cancel.
        """
        self._pause_requested = True

    def request_cancel(self):
        self._cancel_requested = True
        if self._worker is not None:
            self._worker.stop()

    # ------------------------------------------------------------------
    # Автоконфиг: предложение устойчивого пресета после расхождения
    # ------------------------------------------------------------------
    @staticmethod
    def _usable(r):
        """Прогон действительно дал аэродинамику, а не нули.

        Признак — наличие коэффициентов, а НЕ флаги error/stopped. Это
        важно: прогон, вставший на плато (log10(rms) = -2.3 при норме -7),
        тоже помечен error=True, но коэффициенты у него настоящие, и его
        как раз надо сохранять — это и есть случай, ради которого вводилось
        предпочтение второго порядка.

        А разошедшийся прогон history.csv не оставляет вовсе и так и
        остаётся с cl=cd=cm=0.0 из _result(): коэффициенты проставляются
        только из разбора history.csv (res.update({"cl": hist["cl"], ...}),
        строка ~828). Такие нули нельзя выдавать за результат.

        Проверка «все три нуля», а не «cl != 0»: на симметричном профиле
        при нулевом угле атаки Cl законно равен нулю, но Cd ненулевой.
        """
        if not r:
            return False
        has_coeff = False
        for k in ("cl", "cd", "cm"):
            v = r.get(k)
            if isinstance(v, (int, float)) and abs(float(v)) > 1e-12:
                has_coeff = True
        if not has_coeff:
            return False
        # Ненулевые коэффициенты есть ещё и у разошедшегося прогона:
        # SU2 пишет history.csv по ходу счёта, и строка на пике вылета
        # содержит «мгновенные» CL/CD (замер на этой сетке: Cd = -0.05 при
        # log10(rms) = +0.05 — невязка не упала ни на порядок). Такой
        # прогон результатом не считается: невязка обязана упасть хотя бы
        # на порядок. Прогон на плато (log10(rms) = -2.3 при норме -7)
        # проходит — плато это не расходимость.
        rms = r.get("rms")
        if isinstance(rms, (int, float)) and float(rms) > -1.0:
            return False
        # Отрицательное сопротивление полного самолёта физически
        # невозможно (замер на этой сетке: второй порядок при log10(rms)
        # = -2.7 дал Cd = -0.0147 — недоразрешённая носка крыла даёт
        # «численную тягу»). Такой прогон в итог не идёт, как бы глубоко
        # ни упала невязка: пользователь получит отрицательное Cd и
        # отрицательное качество вместо честного «схема не справилась».
        cd = r.get("cd")
        if isinstance(cd, (int, float)) and float(cd) < -5e-3:
            return False
        return True

    @staticmethod
    def _better_result(prev, new, log_cb):
        """Лучший из двух прогонов одной точки.

        Повтор пишется в тот же каталог и перезаписывает history.csv,
        поэтому без явного сравнения результат первого прогона теряется.
        На plane_wing.step при телооблекающей сетке первый прогон дошёл до
        log10(rms[Rho])=-3.33, а повтор с пресетом выдал Cd=0.851 при
        L/D=0.40 — и в отчёт ушёл именно повтор, потому что он был
        последним, а не потому что лучшим.

        Сравнение по логарифму невязки: чем меньше, тем лучше. Если
        невязки нет хотя бы у одного из прогонов, сравнивать нечего и
        остаётся новый результат — прежнее поведение.
        """
        # Порядок схемы важнее глубины невязки, и проверять его надо раньше.
        # Первый порядок ВСЕГДА доводит невязку глубже: схемная вязкость гасит
        # всё подряд. Поэтому сравнение по невязке систематически выбирает
        # менее точный прогон — так в отчёт и уходил Cd = 0.36 из расчёта
        # первым порядком, хотя рядом лежал результат вторым порядком.
        # ...но только если прогон вторым порядком вообще что-то посчитал
        # И ХОТЬ ЧТО-ТО СОШЁЛСЯ. Замер на телооблекающей сетке (до правки
        # сетки): второй порядок расходился с невязкой 10^+0.05, его
        # «мгновенные» коэффициенты (Cd = -0.05, L/D = 0 — физически
        # невозможные) выигрывали у сошедшегося первого порядка только
        # потому, что он «второго порядка». Предпочтение схемы действует,
        # лишь если невязка второго порядка упала хотя бы на два порядка
        # (log10 <= -2): ниже этого порога «точность схемы» не имеет
        # смысла — коэффициенты не установились.
        _rms_2o = prev.get("rms")
        _conv_2o = (isinstance(_rms_2o, (int, float)) and _rms_2o <= -2.0)
        if (prev.get("second_order") is True
                and new.get("second_order") is False
                and _conv_2o
                and SessionRunner._usable(prev)):
            kept = dict(prev)
            kept["error"] = False
            kept["error_msg"] = (
                "Оставлен прогон вторым порядком (log10(rms[Rho])=%s), хотя "
                "повтор первым порядом сошёлся глубже (%s): у первого порядка "
                "глубокая невязка не означает точности, а Cd в нём завышен "
                "схемной вязкостью. Коэффициенты приблизительные."
                % (prev.get("rms"), new.get("rms")))
            log_cb("Внимание: повтор шёл первым порядком и сошёлся глубже "
                   "(log10(rms[Rho])=%s против %s), но оставлен результат "
                   "второго порядка — он точнее по схеме, а глубокая невязка "
                   "первого порядка достигается схемной вязкостью."
                   % (new.get("rms"), prev.get("rms")))
            return kept

        # Прогон без результата не может выиграть ни по какому признаку.
        if not SessionRunner._usable(prev):
            if SessionRunner._usable(new):
                _pcd = prev.get("cd")
                if (prev.get("second_order") is True
                        and isinstance(_pcd, (int, float))
                        and float(_pcd) < -5e-3):
                    log_cb("Внимание: второй порядок дал отрицательное "
                           "сопротивление (Cd=%+.4f) — физически "
                           "невозможно, это численный артефакт грубой "
                           "сетки (недоразрешённая носка крыла даёт "
                           "«тягу»). Такой результат в отчёт не идёт. "
                           "Оставлен %s; его Cd завышен схемной вязкостью "
                           "— коэффициенты приблизительные."
                           % (float(_pcd),
                              "2-й порядок" if new.get("second_order")
                              else "1-й порядок"))
                elif prev.get("second_order") is True and \
                        isinstance(_rms_2o, (int, float)):
                    log_cb("Внимание: второй порядок не сошёлся "
                           "(log10(rms)=%+.2f — невязка не упала даже на "
                           "порядок), его коэффициенты не установились и в "
                           "результат не идут. Оставлен повтор (%s); "
                           "коэффициенты приблизительные: схемная вязкость "
                           "первого порядка завышает Cd."
                           % (_rms_2o,
                              "2-й порядок" if new.get("second_order")
                              else "1-й порядок"))
                else:
                    log_cb("Внимание: прогон вторым порядком разошёлся и не "
                           "дал коэффициентов; оставлен повтор (%s). "
                           "Коэффициенты приблизительные: порядок схемы "
                           "снижен."
                           % ("2-й порядок" if new.get("second_order")
                              else "1-й порядок"))
            return new

        rp, rn = prev.get("rms"), new.get("rms")
        if not isinstance(rp, (int, float)) or not isinstance(rn, (int, float)):
            return new
        if rn <= rp:
            return new
        kept = dict(prev)
        kept["error"] = False
        kept["error_msg"] = (
            "Результат не сошёлся до порога (log10(rms[Rho])=%.3f при "
            "норме -4…-6), но это лучше, чем дал повтор с другим "
            "пресетом (%.3f). Коэффициенты приблизительные." % (rp, rn))
        log_cb("Внимание: повтор дал худшую сходимость "
               "(log10(rms[Rho])=%.3f против %.3f) — оставлен результат "
               "первого прогона." % (rn, rp))
        return kept

    def _recover(self, case_dir, res, log_cb):
        """Вызывается из потока расчёта. Определяет причину провала по
        history.csv, сам выбирает пресет и пишет всё в лог.

        Модального окна больше нет: выбор детерминированный и идёт по
        PRESET_ORDER — сначала 'ultra' (второй порядок, CFL с рампой),
        и только потом 'safe' (первый порядок). Возвращает
        'rerun_safe'|'rerun_ultra'|'abort'."""
        text = res.get("error_msg", "") or ""
        if su2_autoconfig is None:
            return "abort"
        det = su2_autoconfig.detect_result(case_dir, screen_text=text)
        if det["status"] == "converged":
            return "abort"
        log_cb(f"Внимание: {det.get('detail', 'Расчёт не сошёлся.')}")

        action, preset, note = su2_autoconfig.suggest(
            case_dir, screen_text=text, current_preset=self._auto_preset)
        if action != "apply_preset" or preset is None:
            log_cb(f"Внимание: {note}")
            return "abort"
        try:
            su2_autoconfig.apply_preset(
                os.path.join(case_dir, "config.cfg"), preset)
        except Exception as e:
            log_cb(f"Внимание: не удалось применить пресет '{preset}': {e}")
            return "abort"
        log_cb(f"Готово: применён пресет '{preset}', перезапускаю точку. {note}")
        return "rerun_ultra" if preset == "ultra" else "rerun_safe"

    # ------------------------------------------------------------------
    def run(self):
        sess = self.session
        total = max(1, len(sess.aoa_list))
        sess.paused = False
        # === ПАТЧ: вычислитель/GPU берём из session =====================
        compute_device = getattr(sess, "compute_device", "cpu")
        gpu_percent = int(getattr(sess, "gpu_percent", 0) or 0)
        if compute_device == "cpu_gpu":
            self.log_signal.emit(
                f"Сессия в гибридном режиме: GPU {gpu_percent}%, "
                f"ядер CPU {sess.cpu_cores}"
            )
        # =================================================================
        for idx in range(sess.next_index, len(sess.aoa_list)):
            if self._pause_requested or self._cancel_requested:
                sess.save()
                if self._pause_requested:
                    sess.mark_paused()
                    self.paused_signal.emit()
                return
            aoa = sess.aoa_list[idx]
            if getattr(sess, "plan", None):
                sess.select_point(idx)
                self.log_signal.emit(f"Режим {idx+1}/{total}: {sess.plan[idx]}")
            sess.current_index = idx
            sess.save()
            case_dir = sess.case_dir_for(idx)
            local_ref = {"p": 0}

            def log_cb(m):
                self.log_signal.emit(m)

            def progress_cb(p):
                local_ref["p"] = p
                overall = int(100.0 * (idx + p / 100.0) / total)
                self.progress_signal.emit(max(0, min(100, overall)))

            ok = self._prepare_case(case_dir, aoa, sess, log_cb)
            if ok:
                # Если пользователь ранее выбрал устойчивый пресет —
                # применяем его и ко всем последующим точкам серии.
                if self._auto_preset and su2_autoconfig is not None:
                    try:
                        su2_autoconfig.apply_preset(
                            os.path.join(case_dir, "config.cfg"),
                            self._auto_preset)
                        log_cb(f"К точке применён устойчивый пресет "
                               f"'{self._auto_preset}'.")
                    except Exception as e:
                        log_cb(f"Внимание: Не удалось применить пресет: {e}")

                def _make_worker():
                    worker = SU2Worker(
                        case_dir, sess.cpu_cores, log_cb, progress_cb,
                        compute_device=compute_device,
                        gpu_percent=gpu_percent,
                    )

                    worker.live_cb = lambda data: self.live_signal.emit(
                        dict(data, point=idx + 1, total=total, aoa=aoa))
                    return worker

                self._worker = _make_worker()
                res = self._worker.run(aoa)

                # Автоконфиг: до двух попыток (safe, затем ultra)
                for _attempt in range(2):
                    if not (res.get("error") and not res.get("stopped")):
                        break
                    if self._recovery_declined or su2_autoconfig is None:
                        break
                    _mesh_note = mesh_quality_note()
                    if _mesh_note and not self._mesh_note_shown:
                        # Не обрываем повтор: пресет меняет устойчивость
                        # схемы, и на картезианской сетке это регулярно
                        # единственный способ получить результат. Говорим
                        # лишь, что число будет неточным.
                        self._mesh_note_shown = True
                        log_cb("Внимание: %s. Расчёт может сойтись, но "
                               "аэродинамические коэффициенты будут "
                               "неточными: пресеты автоконфига меняют CFL и "
                               "порядок схемы, а не сетку. Для точности "
                               "нужна сетка, облегающая поверхность."
                               % _mesh_note)
                    verdict = self._recover(case_dir, res, log_cb)
                    if verdict in ("rerun_safe", "rerun_ultra", "settings"):
                        if verdict == "rerun_ultra":
                            self._auto_preset = "ultra"
                        elif verdict == "rerun_safe":
                            self._auto_preset = "safe"
                        log_cb("Повторный расчёт точки с новыми настройками...")
                        _prev = res
                        self._worker = _make_worker()
                        res = self._worker.run(aoa)
                        res = self._better_result(_prev, res, log_cb)
                    else:
                        self._recovery_declined = True
                        log_cb("Автоконфиг отклонён — продолжаю серию "
                               "без повторных вопросов.")
                        break
            else:
                res = {"aoa": aoa, "cl": 0.0, "cd": 0.0, "cm": 0.0,
                       "error": True,
                       "error_msg": "Не удалось подготовить каталог расчёта.",
                       "stopped": False}

            self._worker = None
            # Мягкая пауза: точка завершилась нормально — результат
            # СОХРАНЯЕМ (прогресс не обнуляется), пауза вступит в силу
            # перед следующей точкой (проверка в начале цикла).
            if res.get("stopped"):
                sess.save()
                if self._pause_requested and not self._cancel_requested:
                    sess.mark_paused()
                    self.paused_signal.emit()
                return
            if self._cancel_requested:
                sess.save()
                return

            for key in ("speed", "altitude", "beta", "rho", "mach"):
                res[key] = sess.physics.get(key, 0.0)
            effective = (low_mach_incompressible_solver(sess.solver, res["mach"])
                         if sess.use_incompressible_at_low_mach else sess.solver)
            res.update(area=sess.ref_data[1], solver=effective, nodes=sess.n_points,
                       mesh_quality=getattr(sess, "mesh_quality", None))
            sess.results.append(res)
            sess.mark_point_processed(idx)
            if res.get("error") and "Не найден SU2_CFD" in res.get("error_msg", ""):
                self.result_ready.emit(res)
                self.log_signal.emit("Серия прервана: нет исполняемого SU2.")
                self.finished_all.emit()
                return
            self.result_ready.emit(res)

        sess.mark_finished()
        self.progress_signal.emit(100)
        self.finished_all.emit()

    # ------------------------------------------------------------------
    @staticmethod
    def _prepare_case(case_dir, aoa, sess, log_cb) -> bool:
        try:
            os.makedirs(case_dir, exist_ok=True)
            if os.path.exists(MESH_FILE):
                shutil.copy2(MESH_FILE, os.path.join(case_dir, "mesh.su2"))
            write_case_config(case_dir, aoa, sess)
            return True
        except Exception as e:
            log_cb(f"Ошибка: Подготовка каталога {case_dir}: {e}")
            return False


class SweepWorker(SessionRunner):
    """Совместимость: прогон поляры (sweep) — тот же SessionRunner."""
    pass


# ---------------------------------------------------------------------------
# OptimizationWorker — многоточечная геометрическая оптимизация
# ---------------------------------------------------------------------------
class OptimizationWorker(QThread):
    log_signal = pyqtSignal(str)
    progress_signal = pyqtSignal(int)
    opt_finished = pyqtSignal(object)             # dict лучшего кандидата
    update_geometry_signal = pyqtSignal(object)   # dict параметров → GUI перестраивает крыло
    variant_ready = pyqtSignal(object)            # dict результата одного варианта (DOE)

    def __init__(self, target_cl, target_k, physics, solver, initial_params,
                 rule_set, flight_points, ref_data, body_markers, parent=None,
                 candidates=None, cpu_cores=1, use_symmetry=False,
                 symmetry_planes=None):
        super().__init__(parent)
        # Уникальные кейс-папки в пределах сессии (см. _evaluate).
        self._case_counter = int(time.time() * 10) % 100000
        self.target_cl = target_cl
        self.target_k = target_k
        self.physics = physics
        self.solver = solver
        self.initial_params = dict(initial_params)
        self.rule_set = rule_set
        self.flight_points = flight_points
        self.ref_data = ref_data
        self.body_markers = body_markers
        # ТЗ №1 (многоядерность) и №2 (плоскость симметрии): оптимизация
        # раньше всегда считала в одно ядро и без симметрии — теперь
        # настройки обычного расчёта пробрасываются и сюда.
        self.cpu_cores = max(1, int(cpu_cores or 1))
        self.use_symmetry = bool(use_symmetry)
        self.symmetry_planes = (list(symmetry_planes) if symmetry_planes
                                else (["xz"] if self.use_symmetry else None))
        self._stop = False
        self._mutex = QMutex()
        self._cond = QWaitCondition()
        self._geom_ready = False
        self.n_iterations = 6
        # Табличная оптимизация (DOE): если передан список кандидатов,
        # перебираем его вместо случайного поиска.
        self.candidates = list(candidates) if candidates else None

    # ------------------------------------------------------------------
    def stop(self):
        self._stop = True
        self._geom_ready = True
        self._cond.wakeAll()

    def geometry_ready(self):
        self._mutex.lock()
        self._geom_ready = True
        self._cond.wakeAll()
        self._mutex.unlock()

    def _wait_geometry(self, timeout_ms=120000) -> bool:
        self._mutex.lock()
        ok = True
        if not self._geom_ready:
            ok = self._cond.wait(self._mutex, timeout_ms)
        self._geom_ready = False
        self._mutex.unlock()
        return ok and not self._stop

    # ------------------------------------------------------------------
    def _candidate(self, it: int) -> dict:
        base = self.initial_params
        rng = __import__("random").Random(it * 7919 + 13)
        cand = dict(base)
        if it == 0:
            return cand
        scale = 1.0 + rng.uniform(-0.06, 0.06)
        shrink = 1.0 - 0.03 * min(it, 4)
        cand["span"] = round(max(base.get("span", 8.0) * scale, 0.5), 3)
        cand["chord_root"] = round(max(base.get("chord_root", 1.5), 0.05), 3)
        cand["chord_tip"] = round(max(base.get("chord_tip", 0.8) * shrink, 0.05), 3)
        if cand["chord_tip"] > cand["chord_root"]:
            cand["chord_tip"] = cand["chord_root"]
        cand["sweep"] = round(base.get("sweep", 10.0) + rng.uniform(-5.0, 5.0), 2)
        for key in ("flap_deflection", "flap_slide", "flap_hinge_depth",
                    "slat_deflection", "slat_slide"):
            if key in base:
                cand[key] = round(base[key] * (1.0 + rng.uniform(-0.1, 0.1)), 4)
        if "flap_deflection" in cand:
            cand["flap_deflection"] = min(max(cand["flap_deflection"], 0.0), 45.0)
        if "slat_deflection" in cand:
            cand["slat_deflection"] = min(max(cand["slat_deflection"], 0.0), 30.0)
        return cand

    # ------------------------------------------------------------------
    def _enabled_symmetry_planes(self, mesh_path: str) -> list:
        """Плоскости симметрии, которые действительно есть в сетке.

        MARKER_SYM с несуществующим маркером роняет SU2, поэтому каждая
        заявленная плоскость проверяется по ``mesh.su2`` (как это делает
        :func:`solver.config_builder.write_case_config` для обычного
        расчёта).
        """
        if not self.symmetry_planes:
            return []
        try:
            from solver.config_builder import _mesh_has_marker
        except Exception:
            return []
        tags = {"xz": ("symmetry_plane", "symmetry_xz"),
                "xy": ("symmetry_xy",), "yz": ("symmetry_yz",)}
        out = []
        for p in self.symmetry_planes:
            p = str(p).lower()
            if any(_mesh_has_marker(mesh_path, t) for t in tags.get(p, ())):
                out.append(p)
        return out

    # ------------------------------------------------------------------
    def _evaluate(self, cand: dict) -> dict:
        cl_w = cd_w = w_sum = 0.0
        results = []
        from optimization.flight_targets import point_physics, required_cl
        any_state = any(any(getattr(p, attr, None) is not None for attr in
                            ('flap_angle', 'flap_slide', 'flap_kind'))
                        for p in self.flight_points)
        for p_i, fp in enumerate(self.flight_points):
            if self._stop:
                break
            overrides = {}
            for key, attr in (("flap_deflection", "flap_angle"),
                              ("flap_slide", "flap_slide"),
                              ("flap_kind", "flap_kind")):
                val = getattr(fp, attr, None)
                if val is not None:
                    overrides[key] = val
            if any_state:
                # Даже точка с пустыми полями должна вернуться к БАЗОВОМУ
                # состоянию, а не наследовать предыдущее положение закрылка.
                # У каждого положения отдельная геометрия и сетка.
                self.update_geometry_signal.emit(dict(cand, **overrides))
                if not self._wait_geometry():
                    self.log_signal.emit('Перестройка состояния механизации прервана')
                    return {"ok": False, "results": results}
            try:
                phys = point_physics(self.physics, fp)
            except ValueError as exc:
                self.log_signal.emit(f"Недопустимая точка {fp.name}: {exc}")
                return {"ok": False, "results": results}
            # Уникальная папка на кандидата/точку: id()%1000 давал
            # коллизии (разные кандидаты — одна папка в пределах сессии).
            case_dir = os.path.join(
                WORK_DIR_BASE, "OPT_%d_P%d"
                % (self._case_counter, p_i))
            self._case_counter += 1
            os.makedirs(case_dir, exist_ok=True)
            try:
                mesh_dst = os.path.join(case_dir, "mesh.su2")
                if os.path.exists(MESH_FILE):
                    shutil.copy2(MESH_FILE, mesh_dst)
                from solver.config_builder import (
                    build_su2_config, low_mach_incompressible_solver)
                planes = self._enabled_symmetry_planes(mesh_dst)
                # T-low-mach: на малых скоростях считаем несжимаемым решателем
                # (как и в основном прогоне через write_case_config), иначе
                # оптимизация получает тот же завышенный Cd сжимаемого EULER.
                solver_eff = low_mach_incompressible_solver(
                    self.solver, phys.get("mach"))
                text = build_su2_config(
                    fp.aoa, phys, solver_eff, self.ref_data,
                    mesh_quality=getattr(self, "mesh_quality", None),
                    use_symmetry=bool(planes),
                    symmetry_planes=planes,
                )
                with open(os.path.join(case_dir, "config.cfg"), "w",
                          encoding="utf-8") as f:
                    f.write(text)
            except Exception as e:
                self.log_signal.emit(f"Внимание: Кейс оптимизации: {e}")
                results.append({"error": True, "error_msg": str(e)})
                continue
            # === ПАТЧ: пробрасываем compute_device/gpu_percent в оценку ===
            compute_device = getattr(self, "compute_device", "cpu")
            gpu_percent = int(getattr(self, "gpu_percent", 0) or 0)
            worker = SU2Worker(case_dir, self.cpu_cores, None, None,
                               compute_device=compute_device,
                               gpu_percent=gpu_percent)
            # =============================================================
            res = worker.run(fp.aoa)
            res['speed'] = phys.get('speed', 0.0)
            res['altitude'] = phys.get('altitude', 0.0)
            res['mach'] = phys.get('mach', 0.0)
            mass = getattr(fp, 'mass_kg', None)
            if mass is not None:
                area = .5*(cand['chord_root']+cand['chord_tip'])*cand['span']
                res['required_cl'] = required_cl(mass, phys, area)
                self.log_signal.emit(f"{fp.name}: V={phys['speed']:.1f} м/с, "
                                     f"q={.5*phys['rho']*phys['speed']**2:.0f} Па, "
                                     f"CL для L=mg: {res['required_cl']:.3f}")
            results.append(res)
            if not res.get("error") and res.get("converged") is not False:
                w = getattr(fp, "weight", 1.0)
                cl_w += w * res["cl"]
                cd_w += w * max(res["cd"], 1e-9)
                w_sum += w
        if (self._stop or w_sum <= 0 or len(results) != len(self.flight_points)
                or any(r.get('error') or r.get('converged') is False for r in results)):
            return {"ok": False, "results": results}
        cl_avg = cl_w / w_sum
        cd_avg = max(cd_w / w_sum, 1e-9)
        per_point = []
        for fp, res in zip(self.flight_points, results):
            ok_p = (not res.get("error")) and res.get("converged") is not False
            per_point.append({
                "name": getattr(fp, "name", ""), "aoa": getattr(fp, "aoa", 0.0),
                "ok": ok_p, "speed": res.get('speed'),
                "required_cl": res.get('required_cl'),
                "cl": float(res.get("cl", 0.0)) if ok_p else 0.0,
                "cd": float(res.get("cd", 0.0)) if ok_p else 1e-9,
                "k": (float(res.get("cl", 0.0)) / max(float(res.get("cd", 1e-9)), 1e-9))
                     if ok_p else 0.0,
            })
        return {"ok": True, "cl_weighted": cl_avg,
                "k_weighted": cl_avg / cd_avg, "results": results,
                "per_point": per_point}

    # ------------------------------------------------------------------
    def run(self):
        import time as _time
        best = {"cl_weighted": 0.0, "k_weighted": 0.0}
        best_score = -1e18
        t0 = _time.time()
        if self.candidates is not None:
            cands = self.candidates
            mode = "табличный перебор"
        else:
            cands = [self._candidate(it) for it in range(self.n_iterations)]
            mode = "случайный поиск"
        n_total = max(1, len(cands))
        self.log_signal.emit(f"Старт оптимизации ({mode}): {n_total} кандидатов, "
                             f"точек на кандидата: {len(self.flight_points)}")
        for it, cand in enumerate(cands):
            if self._stop:
                break
            self.log_signal.emit(f"→ Кандидат #{it + 1}: span={cand.get('span')}, "
                                 f"cr={cand.get('chord_root')}, ct={cand.get('chord_tip')}, "
                                 f"sweep={cand.get('sweep')}")
            self.update_geometry_signal.emit(dict(cand))
            if not self._wait_geometry():
                self.log_signal.emit("Внимание: Перестройка геометрии прервана.")
                break
            ev = self._evaluate(cand)
            params_for_rules = dict(cand)
            try:
                span = max(cand.get("span", 1.0), 1e-6)
                cr = max(cand.get("chord_root", 1.0), 1e-6)
                ct = max(cand.get("chord_tip", 0.5), 1e-6)
                params_for_rules["aspect_ratio"] = span * 2 / (cr + ct)
                params_for_rules["taper_ratio"] = ct / cr
                params_for_rules["area"] = 0.5 * (cr + ct) * span
                params_for_rules["mach"] = self.physics.get("mach", 0.0)
                params_for_rules["cl"] = ev.get("cl_weighted", 0.0)
                params_for_rules["k"] = ev.get("k_weighted", 0.0)
                from optimization.multipoint import phase_params
                for key, val in phase_params(ev.get("per_point")).items():
                    if val is not None:
                        params_for_rules[key] = val
            except Exception:
                pass

            penalty = 0.0
            hard_block = False
            if self.rule_set is not None:
                rep = self.rule_set.check_all(params_for_rules)
                penalty = rep["penalty"]
                hard_block = not rep["passed"]

            # Цели фаз полёта: у точки может быть своя цель CL/K («на
            # крейсере K≈20, на посадке CL≈1.2»). Нет своей — берётся
            # глобальная из диалога оптимизации.
            reason = ""
            _cand_score = None
            if ev.get("ok") and not hard_block:
                per_point = ev.get("per_point") or []
                score = 0.0
                w_sum = 0.0
                for fp, pp in zip(self.flight_points, per_point):
                    if not pp.get("ok"):
                        continue
                    w = max(0.0, float(getattr(fp, "weight", 1.0)))
                    cl_t = getattr(fp, "target_cl", None)
                    if cl_t is None:
                        cl_t = self.target_cl
                    if pp.get('required_cl') is not None:
                        # Нагрузка — нижний порог CL, а не пожелание.
                        if pp['cl'] < pp['required_cl']:
                            hard_block = True
                            reason = (f"недостаточная подъёмная сила в точке "
                                      f"{fp.name}: CL {pp['cl']:.3f} < "
                                      f"{pp['required_cl']:.3f}")
                        cl_t = max(float(cl_t), pp['required_cl'])
                    k_t = getattr(fp, "target_k", None)
                    if k_t is None:
                        k_t = self.target_k
                    # Отклонение CL от цели — жёсткий штраф в обе
                    # стороны (раньше превышение цели поощрялось);
                    # K — мягкий коридор ±20% вокруг цели.
                    cl_pen = abs(pp["cl"] - float(cl_t)) * 10.0
                    k_dev = max(0.0, abs(pp["k"] - float(k_t))
                                - 0.2 * float(k_t))
                    score += w * (pp["k"] - cl_pen - k_dev)
                    w_sum += w
                score = score / max(w_sum, 1e-9) - penalty
                _cand_score = score
                self.log_signal.emit(
                    f"  кандидат #{it + 1}: Cl={ev['cl_weighted']:.4f}, "
                    f"K={ev['k_weighted']:.2f}, штраф={penalty:.3f}, score={score:.3f}")
                if hard_block:
                    self.log_signal.emit(f"  кандидат #{it + 1} отклонён: {reason}")
                elif score > best_score:
                    best_score = score
                    best = dict(cand)
                    best["cl_weighted"] = ev["cl_weighted"]
                    best["k_weighted"] = ev["k_weighted"]
                    best["score"] = score
            else:
                reason = "жёсткое правило" if hard_block else "нет расчёта"
                self.log_signal.emit(f"  кандидат #{it + 1} отклонён: {reason}.")

            # Результат варианта — для таблицы DOE в GUI
            try:
                self.variant_ready.emit({
                    "index": it,
                    "params": dict(cand),
                    "ok": bool(ev.get("ok")) and not hard_block,
                    "cl_weighted": ev.get("cl_weighted", 0.0),
                    "k_weighted": ev.get("k_weighted", 0.0),
                    "score": _cand_score,
                    "rejected_reason": reason,
                })
            except Exception:
                pass

            pct = int(100.0 * (it + 1) / n_total)
            self.progress_signal.emit(pct)

        if self._stop:
            self.log_signal.emit("Оптимизация остановлена пользователем.")
        else:
            dt = _time.time() - t0
            self.log_signal.emit(f"Оптимизация завершена за {dt:.0f} сек. "
                                 f"Лучший K={best.get('k_weighted', 0):.2f}")
        self.opt_finished.emit(best if best_score > -1e17 else None)


# ---------------------------------------------------------------------------
# OfficialCaseRunWorker — одиночный «официальный кейс SU2» одним нажатием
# ---------------------------------------------------------------------------
class OfficialCaseRunWorker(QThread):
    """Запускает готовый официальный кейс SU2 (эталонные сетка+config).

    Подготавливается заранее через ``official_cases.prepare_case_run_dir``
    (каталог с ``mesh.su2`` и ``config.cfg``), а здесь только исполняется
    через ``SU2Worker`` — тот же механизм, что и обычная расчётная точка.
    По завершении сравнивает полученные Cl/Cd с эталонными значениями из
    регрессии SU2 (``ref_cl``/``ref_cd``).
    """

    log_signal = pyqtSignal(str)
    progress_signal = pyqtSignal(int, str)
    finished_signal = pyqtSignal(bool, str)

    def __init__(self, case_dir, cpu_cores=1, compute_device="cpu",
                 gpu_percent=0, case_name="", ref_cl=None, ref_cd=None,
                 parent=None):
        super().__init__(parent)
        self.case_dir = case_dir
        self.cpu_cores = max(1, int(cpu_cores or 1))
        self.compute_device = str(compute_device or "cpu")
        self.gpu_percent = int(gpu_percent or 0)
        self.case_name = case_name or os.path.basename(case_dir)
        self.ref_cl = ref_cl
        self.ref_cd = ref_cd

    def run(self):
        worker = SU2Worker(
            self.case_dir, self.cpu_cores,
            log_cb=lambda m: self.log_signal.emit(m),
            progress_cb=lambda p: self.progress_signal.emit(int(p), "Расчёт"),
            compute_device=self.compute_device,
            gpu_percent=self.gpu_percent,
        )
        try:
            res = worker.run(0.0)
        except Exception as e:                      # pragma: no cover
            self.finished_signal.emit(False, f"Ошибка запуска официального "
                                             f"кейса: {e}")
            return
        if res.get("error"):
            msg = res.get("error_msg") or f"расчёт не сошёлся ({res.get('rms')})"
            self.finished_signal.emit(
                False, f"«{self.case_name}»: {msg}")
            return
        cl = float(res.get("cl", 0.0) or 0.0)
        cd = float(res.get("cd", 0.0) or 0.0)
        cm = float(res.get("cm", 0.0) or 0.0)
        lines = [
            f"Готово: официальный кейс «{self.case_name}»: "
            f"CL={cl:.5f}, CD={cd:.5f}, CM={cm:.5f}.",
        ]
        if self.ref_cl is not None or self.ref_cd is not None:
            lines.append("Эталон (регрессия SU2):")
            if self.ref_cl is not None:
                dev = abs(cl - self.ref_cl) / max(abs(self.ref_cl), 1e-9) * 100
                lines.append(f"  CL={self.ref_cl:.5f} (отклонение {dev:.1f}%)")
            if self.ref_cd is not None:
                dev = abs(cd - self.ref_cd) / max(abs(self.ref_cd), 1e-9) * 100
                lines.append(f"  CD={self.ref_cd:.5f} (отклонение {dev:.1f}%)")
        else:
            lines.append("Эталонные значения для этого кейса не заданы.")
        self.log_signal.emit("\n".join(lines))
        self.finished_signal.emit(True, "\n".join(lines))

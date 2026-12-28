import argparse
import os
import shutil
import stat
import sys
import subprocess
import time

APP_EXE = "AeroOpt.exe"


def bridge_build_command(project_root):
    """Отдельный консольный stdio-мост: GUI --windowed не имеет stdout.

    Вспомогательный exe использует только stdlib и запускается MCP-клиентом
    напрямую, без установки Python на машине пользователя.
    """
    return [sys.executable, "-m", "PyInstaller", "--onefile", "--console",
            "--name=AeroOptMCP", "--clean", "--noconfirm",
            "--distpath=" + os.path.join(project_root, "dist", "AeroOpt"),
            "--workpath=" + os.path.join(project_root, "build", "mcp-bridge"),
            "--specpath=" + os.path.join(project_root, "build", "mcp-bridge"),
            os.path.join(project_root, "mcp", "bridge.py")]

def _running_pids(image=APP_EXE):
    """PID процессов с таким именем (пусто, если tasklist недоступен)."""
    if sys.platform != "win32":
        return []
    try:
        r = subprocess.run(
            ["tasklist", "/FI", "IMAGENAME eq " + image, "/FO", "CSV", "/NH"],
            capture_output=True, text=True, encoding="cp866", errors="replace")
    except Exception:
        return []
    pids = []
    for line in (r.stdout or "").splitlines():
        cols = [c.strip().strip('"') for c in line.split('","')]
        if len(cols) >= 2 and cols[0].lower() == image.lower():
            pids.append(cols[1])
    return pids


def _kill_app():
    """Снимает AeroOpt.exe и ждёт, пока Windows отпустит дескрипторы.

    Раньше taskkill вызывался и сразу шёл rmtree — а Windows освобождает
    файл не мгновенно, отсюда WinError 5 на «вроде бы закрытом» exe.
    """
    if sys.platform != "win32":
        return
    try:
        subprocess.run(["taskkill", "/F", "/T", "/IM", APP_EXE],
                       capture_output=True)
    except Exception:
        pass
    for _ in range(20):
        if not _running_pids():
            break
        time.sleep(0.25)
    time.sleep(0.5)


def _rmtree_force(path, attempts=6, delay=0.7):
    """Удаляет дерево, снимая read-only и пережидая блокировку.

    Возвращает (ok, err). Отсутствие каталога — это УСПЕХ, а не ошибка:
    раньше FileNotFoundError [WinError 3] печатался как сбой, хотя папку
    уже стёрли (вручную или частично предыдущей попыткой).
    """
    def _retry(func, target, _exc):
        try:
            os.chmod(target, stat.S_IWRITE | stat.S_IREAD)
            func(target)
        except OSError:
            pass

    kw = {}
    if sys.version_info >= (3, 12):
        kw["onexc"] = _retry
    else:
        kw["onerror"] = lambda f, t, ei: _retry(f, t, ei)

    err = None
    for attempt in range(1, attempts + 1):
        if not os.path.exists(path):
            return True, None
        try:
            shutil.rmtree(path, **kw)
            if not os.path.exists(path):
                return True, None
            err = "каталог не исчез после rmtree"
        except FileNotFoundError:
            return True, None          # уже удалён — нормально
        except OSError as e:
            err = e
        if attempt < attempts:
            time.sleep(delay * attempt)
    return (not os.path.exists(path)), err


def _prepare_dist(project_root):
    """Освобождает dist/AeroOpt перед сборкой. True — можно собирать.

    Если удалить не выходит, папка ПЕРЕИМЕНОВЫВАЕТСЯ: переименование
    каталога Windows разрешает даже при занятом файле внутри, поэтому
    сборка больше не упирается в блокировку.
    """
    dist_dir = os.path.join(project_root, "dist", "AeroOpt")
    if not os.path.isdir(dist_dir):
        print("Готово: dist/AeroOpt нет — чистая сборка.")
        return True

    # Командная строка, открытая внутри dist, сама держит папку.
    cwd = os.path.abspath(os.getcwd())
    dist_root = os.path.join(project_root, "dist")
    if cwd == dist_root or cwd.startswith(dist_root + os.sep):
        print("Внимание: Текущий каталог внутри dist/ — он и блокирует папку.")
        print("   Перехожу в корень проекта: " + project_root)
        try:
            os.chdir(project_root)
        except OSError:
            pass

    print("Освобождаю dist/AeroOpt ...")
    _kill_app()

    ok, err = _rmtree_force(dist_dir)
    if ok:
        print("Готово: dist/AeroOpt удалён.")
        return True

    print("Внимание: Удалить не удалось: " + str(err))
    pids = _running_pids()
    if pids:
        print("   " + APP_EXE + " всё ещё работает, PID: " + ", ".join(pids))
    left = []
    for root, _dirs, files in os.walk(dist_dir):
        for f in files:
            left.append(os.path.join(root, f))
            if len(left) >= 10:
                break
        if len(left) >= 10:
            break
    if left:
        print("   Остались файлы:")
        for f in left:
            print("     - " + f)

    stamp = time.strftime("%Y%m%d_%H%M%S")
    renamed = os.path.join(os.path.dirname(dist_dir), "AeroOpt_old_" + stamp)
    try:
        os.rename(dist_dir, renamed)
    except OSError as e:
        print("   Переименовать тоже не вышло: " + str(e))
        print()
        print("   Сделайте одно из и запустите сборку заново:")
        print("     1. Диспетчер задач → снимите " + APP_EXE +
              " и зависшие python.exe;")
        print("     2. закройте окно проводника, открытое в dist\\AeroOpt;")
        print("     3. запускайте сборку НЕ изнутри dist\\AeroOpt;")
        print("     4. добавьте C:\\su2_app в исключения антивируса/Defender;")
        print("     5. перезагрузите ПК и сразу запустите python build_exe.py.")
        return False

    print("   Не удалил, а переименовал в " + os.path.basename(renamed) +
          " — сборка продолжается.")
    print("      Сотрите эту папку вручную, когда " + APP_EXE + " точно закрыт.")
    return True


def prepare_environment(project_root, with_mesh):
    os.environ["QT_API"] = "pyqt5"
    print(f"Python {sys.version.split()[0]} ({sys.executable})", flush=True)
    install = [sys.executable, "-m", "pip", "install", "--disable-pip-version-check",
               "-r", "requirements-build.txt"]
    if with_mesh:
        install.extend(["-r", "requirements-mesh.txt"])
    checks = [
        "import PyInstaller, docx, openpyxl, psutil",
        "from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey",
        "from license_client.license_checker import LicenseChecker, LicenseStatus",
        "from PyQt5.QtWidgets import QApplication",
        "from pyvistaqt import QtInteractor",
        "import pyvista.plotting.affine_widget, scipy.spatial, matplotlib.backends.backend_qt5agg",
        "from ui.main_window import main",
    ]
    if with_mesh:
        checks.append("import gmsh, tetgen, trimesh, manifold3d")
    # A fresh process sees newly installed packages and detects DLL failures.
    probe = [sys.executable, "-c", "\n".join(checks)]
    log_path = os.path.join(project_root, "build_prepare.log")
    try:
        with open(log_path, "w", encoding="utf-8") as log:
            log.write(f"{sys.executable} {sys.version}\n")
            for cmd in (install, probe):
                log.write(subprocess.list2cmdline(cmd) + "\n")
                with subprocess.Popen(cmd, cwd=project_root, stdout=subprocess.PIPE,
                                      stderr=subprocess.STDOUT, text=True, encoding="utf-8",
                                      errors="replace", env=dict(os.environ, PYTHONIOENCODING="utf-8")) as proc:
                    for line in proc.stdout:
                        log.write(line)
                        print(line, end="", flush=True)
                    if status := proc.wait():
                        raise subprocess.CalledProcessError(status, cmd)
    except (OSError, subprocess.CalledProcessError) as exc:
        print(f"Ошибка подготовки сборки ({exc}). Подробности выше и в {log_path}.")
        print("Для повторной установки из корня проекта:", subprocess.list2cmdline(install))
        raise SystemExit(1) from exc
    print("Готово. Зависимости и импорт главного окна проверены.")


def build():
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true", help="Подготовить окружение без очистки dist и сборки")
    parser.add_argument("--with-mesh", action="store_true", help="Установить и проверить Gmsh и TetGen")
    args = parser.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    print("=" * 60)
    print("AeroOpt v4.1 Standalone Executable Build Script")
    print("=" * 60)

    if sys.platform != "win32":
        print("Внимание:")
        print("   Скрипт запущен в не-Windows окружении. PyInstaller собирает .exe")
        print("   только под ту ОС, где запущен. Скопируйте проект на Windows-ПК и")
        print("   запустите там:  python build_exe.py\n")

    project_root = os.path.dirname(os.path.abspath(__file__))
    lic_dir = os.path.join(project_root, "license_client")

    if not os.path.isdir(lic_dir):
        print(f"Ошибка: Папка license_client не найдена: {lic_dir}")
        print("   Убедитесь, что license_client/ лежит рядом с su2_gui.py")
        raise SystemExit(1)
    if not os.path.isfile(os.path.join(lic_dir, "__init__.py")):
        with open(os.path.join(lic_dir, "__init__.py"), "w", encoding="utf-8") as f:
            f.write('from .license_checker import LicenseChecker, LicenseStatus\n')
            f.write('__all__ = ["LicenseChecker", "LicenseStatus"]\n')
        print("Готово: Создан license_client/__init__.py")
    else:
        print("Готово: license_client/__init__.py найден")

    prepare_environment(project_root, args.with_mesh)
    if args.check:
        return

    from license_client.build_key import prepare
    try:
        public_key = prepare(lic_dir)
        if public_key:
            print(f"Готово: ключ собственного сервера {public_key} будет включён в сборку.")
        else:
            print("Готово: открытый ключ Ed25519 встроен в AeroOpt.")
    except Exception as exc:
        raise SystemExit(f"Проверьте открытый ключ Ed25519 ({type(exc).__name__}): {exc}") from exc

    entry = "su2_gui.py"
    if not os.path.isfile(os.path.join(project_root, entry)):
        print(f"Ошибка: Не найден точка входа: {os.path.join(project_root, entry)}")
        raise SystemExit(1)

    # Перед сборкой освобождаем dist/AeroOpt. Именно здесь раньше падало
    # с WinError 5 (exe занят) и WinError 3 (папку уже стёрли вручную,
    # а скрипт считал это ошибкой и трижды требовал Enter).
    if sys.platform == "win32":
        if not _prepare_dist(project_root):
            print("\nОшибка: Сборка прервана: не удалось освободить dist/AeroOpt.")
            print("   dist/AeroOpt остался нетронутым — ничего не сломано.\n")
            raise SystemExit(1)
        # Кэш PyInstaller тоже может быть занят — чистим, но не фатально.
        _rmtree_force(os.path.join(project_root, "build", "AeroOpt"),
                      attempts=2, delay=0.3)

    # Автоматически находим ЛОКАЛЬНЫЕ пакеты проекта (папки с __init__.py
    # прямо в корне: mesh, ui, solver и т.п.) и заставляем PyInstaller
    # собрать ВСЕ их подмодули — иначе динамически импортируемые модули
    # (например mesh.gmsh_generator) в .exe не попадают.
    local_packages = []
    for name in sorted(os.listdir(project_root)):
        p = os.path.join(project_root, name)
        if not os.path.isdir(p) or name in ("build", "dist", "venv", ".venv") \
                or name.startswith("."):
            continue
        # пакет: есть __init__.py ИЛИ внутри лежат .py (namespace-пакет)
        has_py = any(f.endswith(".py") for f in os.listdir(p))
        if has_py:
            local_packages.append(name)

    icon = os.path.join(project_root, "assets", "aeroopt.ico")
    cmd = [
        sys.executable, "-m", "PyInstaller",
        "--name=AeroOpt",
        "--windowed",
        "--exclude-module=PyQt6", "--exclude-module=PySide6", "--exclude-module=PySide2",
        "--clean",
        "--noconfirm",  # перезаписывать dist/AeroOpt без вопроса
        f"--paths={project_root}",
        # Иконка AeroOpt.exe и окна приложения.
        *(["--icon=" + icon] if os.path.exists(icon) else []),
        # Каталог иконок в сборку: окно загружает QIcon в рантайме
        # (в onedir-сборке PyInstaller кладёт данные в _internal).
        # MCP: stdio-мост нужен агентам рядом с exe (_internal/mcp)
        *(["--add-data=" + os.path.join(project_root, "mcp") + os.pathsep + "mcp"] if os.path.isdir(os.path.join(project_root, "mcp")) else []),
        *(["--add-data=" + os.path.join(project_root, "assets") + os.pathsep + "assets"]
          if os.path.isdir(os.path.join(project_root, "assets")) else []),
        # Only the public verification key is bundled.
        *([f"--add-data={public_key}{os.pathsep}license_client"] if public_key else []),
        "--hidden-import=license_client",
        "--hidden-import=license_client.license_checker",
        "--hidden-import=cryptography.hazmat.primitives.asymmetric.ed25519",
        "--hidden-import=app_logging",
        "--collect-all=docx",
        "--collect-all=openpyxl",
        # Тяжёлые научные пакеты (не связаны с лицензией) — как было.
        "--hidden-import=pyvista",
        "--hidden-import=pyvista.plotting.affine_widget",
        "--hidden-import=vtk",
        "--hidden-import=matplotlib",
        "--hidden-import=scipy.spatial.transform._rotation_groups",
    ]

    # Все подмодули локальных пакетов проекта.
    for pkg in local_packages:
        cmd.append(f"--collect-submodules={pkg}")

    for resource in ("docs/manual.md", "docs/mcp-measurements.md",
                     "docs/api-chat.md", "docs/deepseek-api-chat.md",
                     "docs/flap-mechanization.md",
                     "docs/images", "docs/reference", "README.md", "ENGINEERING.md"):
        destination = resource if os.path.isdir(os.path.join(project_root, resource)) else os.path.dirname(resource) or "."
        cmd.append(f"--add-data={os.path.join(project_root, resource)}{os.pathsep}{destination}")

    # Официальные кейсы SU2: конфиги (.cfg) — это данные, PyInstaller их сам
    # не подхватит. Сетки в official_cases/meshes/ качаются в рантайме и в
    # сборку не входят (они в .gitignore).
    _oc_cfgs = os.path.join(project_root, "official_cases", "configs")
    if os.path.isdir(_oc_cfgs):
        cmd.append(f"--add-data={_oc_cfgs}{os.pathsep}official_cases/configs")

    # gmsh — сторонняя либа с нативной DLL/данными, собираем целиком.
    try:
        import importlib.util
        if importlib.util.find_spec("gmsh") is not None:
            cmd.append("--collect-all=gmsh")
            print("Готово: gmsh найден — собираю с нативными библиотеками.")
    except Exception:
        pass

    # TetGen — телооблекающая сетка (mesh/bodyfit_tetgen.py). Пакет несёт
    # нативную библиотеку тетраэдрального разбиения, поэтому collect-all.
    # trimesh и manifold3d нужны ему для объединения тел в замкнутую
    # поверхность перед триангуляцией. Если чего-то нет, генератор сам
    # откатится на картезианский фон.
    _mesh_missing = []
    try:
        import importlib.util
        for _pkg in ("tetgen", "trimesh", "manifold3d"):
            try:
                _found = importlib.util.find_spec(_pkg) is not None
            except Exception:
                _found = False
            if _found:
                cmd.append(f"--collect-all={_pkg}")
                print(f"Готово: {_pkg} найден — собираю с нативными "
                      "библиотеками.")
            else:
                _mesh_missing.append(_pkg)
    except Exception:
        _mesh_missing = ["tetgen", "trimesh", "manifold3d"]

    # Без них mesh/bodyfit_tetgen не работает и генератор молча строит
    # картезианский фон: сетка не облегает поверхность, тонкие элементы
    # превращаются в ступеньку, и SU2 на такой сетке расходится. Раньше
    # отсутствие пакетов просто пропускалось, и пользователь узнавал об
    # этом только по расходимости — поэтому здесь это говорится вслух.
    if _mesh_missing:
        print()
        print("ВНИМАНИЕ: не установлены %s." % ", ".join(_mesh_missing))
        print("  Телооблекающая сетка (TetGen) в сборке работать НЕ будет,")
        print("  генератор откатится на картезианский фон. Расчёт на такой")
        print("  сетке может расходиться независимо от настроек решателя.")
        print("  Установка:  python -m pip install %s"
              % " ".join(_mesh_missing))
        print()

    # Если динамически импортируются и другие сторонние пакеты — добавляй
    # их так же здесь, например:  cmd.append("--collect-all=<пакет>")

    cmd.append(entry)

    print("\nЗапуск PyInstaller...")
    print(f"   Корень проекта: {project_root}")
    print(f"   Локальные пакеты (все подмодули): {', '.join(local_packages) or 'нет'}")
    print(f"   Полный лог: build_log.txt\n")

    log_path = os.path.join(project_root, "build_log.txt")
    with open(log_path, "w", encoding="utf-8", errors="replace") as logf:
        logf.write(" ".join(cmd) + "\n\n")
        logf.flush()
        proc = subprocess.run(cmd, cwd=project_root,
                              stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT,
                              text=True, encoding="utf-8", errors="replace")
        logf.write(proc.stdout or "")
        # И заодно показываем в консоли.
        print(proc.stdout or "")

    exe_path = os.path.join(project_root, "dist", "AeroOpt", APP_EXE)
    if proc.returncode == 0 and not os.path.isfile(exe_path):
        print("\nОшибка: PyInstaller завершился без ошибки, но " + exe_path +
              " не появился.")
        print("   Пришлите build_log.txt.\n")
        raise SystemExit(1)

    if proc.returncode == 0:
        bridge_cmd = bridge_build_command(project_root)
        bridge_proc = subprocess.run(
            bridge_cmd, cwd=project_root, stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, text=True, encoding="utf-8",
            errors="replace")
        with open(log_path, "a", encoding="utf-8", errors="replace") as logf:
            logf.write("\nMCP bridge: " + " ".join(bridge_cmd) + "\n")
            logf.write(bridge_proc.stdout or "")
        bridge_exe = os.path.join(project_root, "dist", "AeroOpt",
                                  "AeroOptMCP.exe" if sys.platform == "win32" else "AeroOptMCP")
        if bridge_proc.returncode != 0 or not os.path.isfile(bridge_exe):
            print("Ошибка: MCP-мост не собран. Основной exe создан, но "
                  "подключение без Python недоступно. Подробности в build_log.txt.")
            print((bridge_proc.stdout or "")[-3000:])
            raise SystemExit(1)
        print("Готово: консольный MCP-мост без Python: " + bridge_exe)
        print("\n" + "=" * 60)
        print("СБОРКА УСПЕШНО ЗАВЕРШЕНА!")
        print("   Результат: " + exe_path)
        print("   Папку dist/AeroOpt можно архивировать и переносить.")
        print("=" * 60)
    else:
        print("\nОшибка: Сборка не удалась. Настоящая причина — выше и в build_log.txt.")
        print("   Ищите строки с 'ERROR', 'Traceback', 'Unable to find'.")
        print("   Пришлите последние ~40 строк build_log.txt.\n")
        raise SystemExit(1)

if __name__ == "__main__":
    build()

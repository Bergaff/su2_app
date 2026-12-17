"""Run native meshers in a disposable process, including PyInstaller builds."""
import faulthandler
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import traceback


def child(folder):
    folder = Path(folder)
    with (folder / 'native.log').open('ab', buffering=0) as stream:
        for fd in (1, 2):
            os.dup2(stream.fileno(), fd)
        sys.stdout = sys.stderr = open(1, 'w', encoding='utf-8', buffering=1, closefd=False)
        faulthandler.enable(stream)
        try:
            from mesh import gmsh_generator as gen
            gen.MESH_FILE = str(folder / 'mesh.su2')
            gen.PREVIEW_MESH = str(folder / 'preview.vtk')
            job = json.loads((folder / 'job.json').read_text(encoding='utf-8'))
            with (folder / 'events').open('w', encoding='ascii', buffering=1) as events:
                def emit(*args):
                    print(json.dumps(args), file=events, flush=True)
                ok, msg = gen.generate_mesh_impl(**job, progress_cb=emit,
                                                log_cb=lambda line: emit(None, line))
            result = [bool(ok), str(msg), gen.MESH_DIAGNOSIS]
            (folder / 'result').write_text(json.dumps(result, default=str), encoding='ascii')
        except Exception:
            traceback.print_exc()
            return 1
        finally:
            faulthandler.disable()
    return 0


def run_job(job, progress, log, cancelled):
    from app_logging import log_dir
    from mesh import gmsh_generator as gen
    dest = Path(gen.MESH_FILE)
    with tempfile.TemporaryDirectory(prefix='.mesh-', dir=dest.parent) as tmp:
        folder = Path(tmp).resolve()
        job['stl_paths'] = [os.path.abspath(p) for p in job['stl_paths']]
        (folder / 'job.json').write_text(json.dumps(job), encoding='ascii')
        path = Path(log_dir()) / ('mesh-' + time.strftime('%Y%m%d-%H%M%S') + '-' + folder.name[-6:] + '.log')
        log(f'Журнал сетки — {path}')
        cmd = [sys.executable]
        if not getattr(sys, 'frozen', False):
            cmd.append(str(Path(__file__).resolve().parents[1] / 'su2_gui.py'))
        cmd.extend(['--mesh-worker', str(folder)])
        stage = 'Запуск генератора'
        events = folder / 'events'
        events.touch()
        with (folder / 'native.log').open('ab') as out, events.open(encoding='ascii') as reader:
            proc = subprocess.Popen(cmd, stdout=out, stderr=out, stdin=subprocess.DEVNULL,
                                    creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
            try:
                while True:
                    done = proc.poll() is not None
                    while True:
                        offset = reader.tell()
                        line = reader.readline()
                        if not line.endswith('\n'):
                            reader.seek(offset)
                            break
                        pct, stage = json.loads(line)
                        if pct is None:
                            log(stage)
                        else:
                            progress(pct, stage)
                    if cancelled():
                        return False, 'Построение отменено.'
                    if done:
                        break
                    time.sleep(.12)
            finally:
                if proc.poll() is None:
                    proc.kill()
                proc.wait()
                import shutil
                shutil.copyfile(folder / 'native.log', path)
        if proc.returncode or not (folder / 'result').exists():
            code = proc.returncode
            message = (f'Генератор завершился аварийно ({code}, 0x{code & 0xffffffff:08X}).'
                       f'\nПоследний этап — {stage[:360]}\nЖурнал — {path}')
            with path.open('a', encoding='utf-8') as f:
                print(message, file=f)
            return False, message
        ok, msg, diagnosis = json.loads((folder / 'result').read_text(encoding='ascii'))
        if not ok:
            return False, f'{msg}\nЖурнал — {path}'
        preview = folder / 'preview.vtk'
        if not preview.is_file() or not (folder / 'mesh.su2').is_file():
            return False, f'Неполный результат генератора. Журнал — {path}'
        os.replace(preview, gen.PREVIEW_MESH)
        os.replace(folder / 'mesh.su2', dest)
        gen.MESH_DIAGNOSIS.update(diagnosis)
        return True, msg

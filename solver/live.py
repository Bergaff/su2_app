"""Данные экрана SU2 и ограничение CPU только для дочернего процесса."""
import os
import time


class Iterations:
    def __init__(self, limit, scale):
        self.limit = limit
        self.scale = scale
        self.columns = None
        self.previous = None
        self.seconds = None
        self.started = time.monotonic()

    def read(self, line, header=""):
        cells = [x.strip() for x in line.strip().strip("|").split("|")]
        if cells[0].lower() in ("inner_iter", "iter"):
            self.columns = [x.lower() for x in cells]
            return
        columns = [x.strip().lower() for x in header.split("|")] if header else self.columns
        if not columns or len(cells) != len(columns):
            return
        try:
            it = int(cells[0])
            rms = float(next(x for key, x in zip(columns, cells)
                             if key.startswith("rms")))
        except (ValueError, StopIteration):
            return

        def coefficient(key):
            try:
                return float(cells[columns.index(key)]) * self.scale
            except ValueError:
                return float("nan")

        if self.previous and it <= self.previous[0]:
            return
        now = time.monotonic()
        if self.previous:
            last, stamp = self.previous
            if now > stamp:
                dt = (now - stamp) / (it - last)
                self.seconds = dt if self.seconds is None else .3 * dt + .7 * self.seconds
                # Несколько строк могут прийти одним пакетом при сбросе буфера.
                if now - stamp < .05:
                    self.seconds = (now - self.started) / max(1, it + 1)
        self.previous = it, now
        rate = 1 / self.seconds if self.seconds else None
        eta = max(0, self.limit - it - 1) * self.seconds if rate else None
        return dict(it=it, limit=self.limit, rms=rms, cl=coefficient("cl"),
                    cd=coefficient("cd"), rate=rate, eta=eta)


class CpuLimit:
    """Сохраняем исходную маску, чтобы можно было вернуть доступные CPU."""
    def __init__(self, proc, threads):
        self.proc = proc
        self.threads = threads
        if os.name == "nt":
            import ctypes as c
            self.kernel = c.WinDLL("kernel32", use_last_error=True)
            self.handle = c.c_void_p(int(proc._handle))
            mask, system = c.c_size_t(), c.c_size_t()
            if not self.kernel.GetProcessAffinityMask(self.handle, c.byref(mask), c.byref(system)):
                raise c.WinError(c.get_last_error())
            self.allowed = [i for i in range(mask.value.bit_length()) if mask.value & (1 << i)]
        else:
            self.allowed = sorted(os.sched_getaffinity(proc.pid))

    def apply(self, count):
        if self.proc.poll() is not None:
            raise ProcessLookupError("SU2 завершён")
        selected = self.allowed[:max(1, min(count, self.threads))]
        if os.name == "nt":
            import ctypes as c
            mask = c.c_size_t(sum(1 << i for i in selected))
            if not self.kernel.SetProcessAffinityMask(self.handle, mask):
                raise c.WinError(c.get_last_error())
        else:
            for tid in os.listdir(f"/proc/{self.proc.pid}/task"):
                try:
                    os.sched_setaffinity(int(tid), selected)
                except ProcessLookupError:
                    continue
        return len(selected)


class History:
    """Читаем только новые полные строки CSV, пока stdout буферизуется."""
    def __init__(self, folder):
        self.path = os.path.join(folder, "history.csv")
        self.before = self.signature()
        self.offset = 0
        self.header = ""

    def signature(self):
        try:
            st = os.stat(self.path)
            return st.st_mtime_ns, st.st_size
        except OSError:
            return None

    def rows(self):
        if not self.offset and self.before == self.signature():
            return
        try:
            with open(self.path, "rb") as fp:
                fp.seek(self.offset)
                while True:
                    line = fp.readline()
                    if not line.endswith(b"\n"):
                        break
                    self.offset = fp.tell()
                    fields = line.decode(errors="replace").replace('"', '').split(",")
                    if fields[0].strip().lower() in ("inner_iter", "iter"):
                        self.header = "|".join(fields)
                    elif fields[0].strip().isdigit() and int(fields[0]) % 20 == 0:
                        if self.header:
                            yield self.header, "|".join(fields)
        except OSError:
            return


def output_lines(proc, history):
    """Отдельный читатель не блокирует проверку CSV и кнопки остановки."""
    from queue import Empty, Queue
    from threading import Thread
    lines = Queue()

    def read():
        try:
            for line in iter(proc.stdout.readline, ""):
                lines.put(line)
        finally:
            lines.put(None)

    Thread(target=read, daemon=True).start()
    while True:
        try:
            line = lines.get(timeout=.25)
        except Empty:
            yield from history.rows()
            yield "", ""
            continue
        if line is None:
            break
        yield "", line.rstrip()

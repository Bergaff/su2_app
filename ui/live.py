"""Графики одной точки. Обновляются только в потоке интерфейса."""
from collections import deque

from matplotlib.backends.backend_qt5agg import FigureCanvasQTAgg
from matplotlib.figure import Figure


class LivePlot(FigureCanvasQTAgg):
    def __init__(self):
        fig = Figure(figsize=(7, 2.5), constrained_layout=True)
        super().__init__(fig)
        self.samples = deque(maxlen=1500)
        self.title = fig.suptitle("Ожидание первой итерации", fontsize=10)
        self.curves = {}
        for ax, name, label, color in zip(
                fig.subplots(1, 3), ("rms", "cl", "cd"),
                ("log₁₀ RMS", "Cl", "Cd"), ("#854ba6", "#067f73", "#bb551f")):
            ax.set_title(label, fontsize=10)
            ax.set_xlabel("Итерация", fontsize=8)
            ax.tick_params(labelsize=8)
            ax.grid(alpha=.2)
            self.curves[name], = ax.plot([], [], ".-", color=color, markersize=3)

    def reset_plot(self):
        self.samples.clear()
        self.title.set_text("Ожидание первой итерации")
        for curve in self.curves.values():
            curve.set_data([], [])
        self.draw_idle()

    def update_sample(self, data):
        if self.samples and (data["point"] != self.samples[-1]["point"]
                             or data["it"] <= self.samples[-1]["it"]):
            self.samples.clear()
        self.samples.append(data)
        status = (f"Точка {data['point']}/{data['total']} · α {data['aoa']:g}°"
                  f" · итерация {data['it']}/{data['limit']}")
        if data["rate"]:
            minutes, seconds = divmod(round(data["eta"]), 60)
            status += f" · {data['rate']:.2f} ит/с · до лимита ≈{minutes} мин {seconds:02d} с"
        self.title.set_text(status)
        xs = [row["it"] for row in self.samples]
        for name, curve in self.curves.items():
            curve.set_data(xs, [row[name] for row in self.samples])
            curve.axes.relim()
            curve.axes.autoscale_view()
        self.draw_idle()

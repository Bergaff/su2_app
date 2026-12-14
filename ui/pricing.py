"""Offline pricing reference."""
from PyQt5.QtWidgets import QDialog, QDialogButtonBox, QLabel, QVBoxLayout


class PricingDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Тарифы AeroOpt")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 20, 24, 18)
        info = QLabel("""
        <h2>Personal · $5 в месяц</h2>
        <p>Два компьютера одного пользователя. Версия 4.x.</p>
        <table cellpadding="5">
        <tr><th align="left">Тариф</th><th align="left">Стоимость</th><th>Компьютеры</th></tr>
        <tr><td>Trial</td><td>14 дней бесплатно</td><td align="center">1</td></tr>
        <tr><td>Student</td><td>Бесплатно для учёбы</td><td align="center">1</td></tr>
        <tr><td>Personal Annual</td><td>$49 в год</td><td align="center">2</td></tr>
        <tr><td>Personal Lifetime</td><td>$99 разово · 4.x</td><td align="center">2</td></tr>
        <tr><td>Pro Lifetime</td><td>$299 разово · 4.x и 5.x</td><td align="center">3</td></tr>
        </table>
        <p>Trial без карты · один раз на компьютере.<br>
        Stripe · $5 ежемесячно до отмены подписки.<br>
        Разовая покупка · ручное продление срочного ключа.</p>
        <a href="https://aeroopt-site.pages.dev/#pricing">Условия на сайте</a>""")
        info.setOpenExternalLinks(True)
        layout.addWidget(info)
        buttons = QDialogButtonBox(QDialogButtonBox.Close)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

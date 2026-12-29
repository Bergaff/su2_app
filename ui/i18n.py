"""Presentation-only labels. Never translate solver keys, user data or combo values."""
from PyQt5.QtCore import QSettings, QEvent, QObject
from PyQt5.QtWidgets import (QComboBox, QStyledItemDelegate, QStylePainter, QStyleOptionComboBox,
    QStyle, QLabel, QAbstractButton, QGroupBox, QTableWidget, QTabWidget, QAction,
    QDialog, QMenu, QWidget, QDoubleSpinBox, QSpinBox)
from ui.locales import EN

_LANGUAGE = None
NODES = {
 'global_defs':('Условия','Conditions'), 'rules':('Полёт и правила','Flight & rules'),
 'component':('Модель','Model'), 'components':('Компоненты','Components'),
 'fuselage':('Фюзеляж','Fuselage'), 'wing':('Крыло','Wing'),
 'flaps_slats':('Механизация','Flaps & slats'), 'stabilizers':('Оперение','Tail'),
 'mesh':('Сетка','Mesh'), 'study':('Расчёт','Analysis'), 'solver':('Решатель','Solver'),
 'opt':('Оптимизация','Optimization'), 'aeroelastic':('Аэроупругость','Aeroelasticity'),
 'structural':('Прочность','Strength'), 'results':('Результаты','Results'),
 'balance':('Балансировка','Balance'), 'flow_viz':('Поле обтекания','Flow field'),
 'history':('История','History'), 'specials':('Поляра и отчёты','Polar & reports'),
 'presets':('Настройки SU2','SU2 presets')}
RU = {'Global Definitions':'Условия','Component 1':'Модель','Study 1':'Расчёт','Results':'Результаты',
      'Полётные условия (Flight Conditions)':'Условия полёта',
      'Правила проектирования (Design Rules)':'Правила проектирования',
      'Сообщения / Лог (Messages)':'Журнал','Таблица результатов (Results)':'Результаты',
      '2D Аэро Графики (Aero Plots)':'Графики','Ход расчёта SU2':'Ход расчёта',
      'Direct CAD Import (STEP/IGES/BREP…)':'Импорт САПР','Область генерации (Wing Box)':'Область крыла',
      'Помощник импорта (Import Wizard)':'Импорт геометрии',
      'Close':'Закрыть','Cancel':'Отмена','Yes':'Да','No':'Нет','&Yes':'Да','&No':'Нет',
      'Save':'Сохранить','Open':'Открыть','Apply':'Применить','Help':'Справка'}


def english():
    global _LANGUAGE
    if _LANGUAGE is None:
        _LANGUAGE=QSettings('AeroOpt','Interface').value('language','ru')
    return _LANGUAGE=='en'


def tr(text):
    stripped=text.strip()
    if not stripped:
        return text
    key=RU.get(stripped,stripped)
    if stripped == 'Произвольный (ручной ввод)':
        return 'Manual' if english() else 'Вручную'
    if stripped.startswith(('Метры —','Миллиметры →','Сантиметры →','Дюймы →')):
        unit=stripped.split()[0]
        return {'Метры':'m','Миллиметры':'mm','Сантиметры':'cm','Дюймы':'in'}[unit] if english() else unit
    if english() and stripped.startswith(('ЦПУ ', 'Память ', 'Выбрано CPU ', 'ГПУ ', 'Крыло создано. Размах ')):
        for ru,en in [('ЦПУ','CPU'),('Память','Memory'),('Выбрано CPU','Selected CPUs'),('ГПУ','GPU'),('н/д','N/A'),
                      (' из ',' of '),('своб.','free'),('МБ','MB'),('ГБ','GB'),('ядер','cores'),('Крыло создано. Размах','Wing created. Span'),(' м',' m')]:
            key=key.replace(ru,en)
    if english():
        value=EN.get(key,EN.get(' '.join(key.split()),EN.get(stripped,key)))
    else:
        value=key
    return text.replace(stripped,value,1)


class Items(QStyledItemDelegate):
    def initStyleOption(self,opt,index):
        super().initStyleOption(opt,index)
        opt.text=tr(opt.text)


class Combo(QComboBox):
    """Only paint translated text. Keep the original value for currentTextChanged."""
    def __init__(self,*args,**kwargs):
        super().__init__(*args,**kwargs)
        self.setItemDelegate(Items(self))

    def paintEvent(self,event):
        if self.isEditable():
            return super().paintEvent(event)
        opt=QStyleOptionComboBox()
        self.initStyleOption(opt)
        opt.currentText=tr(opt.currentText)
        painter=QStylePainter(self)
        painter.drawComplexControl(QStyle.CC_ComboBox,opt)
        painter.drawControl(QStyle.CE_ComboBoxLabel,opt)
        painter.end()


def apply(obj,getter,setter):
    current=getter()
    if not current:
        return
    cache=obj.__dict__.setdefault('_labels',{})
    original,last=cache.get(getter.__name__,(current,current))
    if current!=last:
        if current==getattr(obj,'_wrapped',None) and getattr(obj,'_original',None)==last:
            pass
        else:
            original=current
    new=tr(original)
    cache[getter.__name__]=(original,new)
    if current!=new and (last!=new or current!=getattr(obj,'_wrapped',None)):
        setter(new)


def translate_widget(obj):
    if isinstance(obj,QAction):
        if not obj.data():
            apply(obj,obj.text,obj.setText)
        return
    if isinstance(obj,(QAbstractButton,QLabel)):
        apply(obj,obj.text,obj.setText)
    elif isinstance(obj,(QGroupBox,QMenu)):
        apply(obj,obj.title,obj.setTitle)
    elif isinstance(obj,(QSpinBox,QDoubleSpinBox)):
        apply(obj,obj.suffix,obj.setSuffix)
        apply(obj,obj.specialValueText,obj.setSpecialValueText)
    elif isinstance(obj,QTabWidget):
        for i in range(obj.count()):
            tab=obj.widget(i)
            if not hasattr(tab,'_tab_source'):
                tab._tab_source=obj.tabText(i)
            obj.setTabText(i,tr(tab._tab_source))
    elif isinstance(obj,QTableWidget):
        for i in range(obj.columnCount()):
            cell=obj.horizontalHeaderItem(i)
            if cell:
                if not hasattr(cell,'_source'):
                    cell._source=cell.text()
                cell.setText(tr(cell._source))
    elif isinstance(obj,QDialog):
        apply(obj,obj.windowTitle,obj.setWindowTitle)
    if isinstance(obj,QWidget):
        apply(obj,obj.toolTip,obj.setToolTip)


def translate_window(w):
    for obj in w.findChildren(QWidget)+w.findChildren(QAction):
        translate_widget(obj)
    idx=int(english())
    for name,pair in NODES.items():
        getattr(w,'item_'+name).setText(0,pair[idx])
    w.tree.setHeaderLabel(tr('Проект'))
    w.tree.topLevelItem(0).setText(0,'AeroOpt')
    w._refresh_model_units_label()
    if w.combo_preset.count():
        w.refresh_rules_hint(w.combo_preset.currentText())
    from ui.compact_forms import NumberRows
    for group in w.settings_stack.findChildren(NumberRows):
        if group.isVisible():
            group.arrange(group.width())
    w.settings_stack.sync()
    if w.tree.currentItem():
        w.lbl_settings_header.setText(w.tree.currentItem().text(0))
    w.orientation.setText(tr('Нос −X   ·   поток → +X   ·   вверх +Z'))
    w.update_isa()
    w.update()


def set_language(w,code):
    global _LANGUAGE
    _LANGUAGE=code
    QSettings('AeroOpt','Interface').setValue('language',code)
    translate_window(w)


class DisplayLanguage(QObject):
    def eventFilter(self,obj,event):
        if event.type()==QEvent.Show:
            if isinstance(obj,(QMenu,QDialog)):
                for action in obj.findChildren(QAction):
                    translate_widget(action)
            translate_widget(obj)
        elif event.type()==QEvent.Paint and isinstance(obj,(QLabel,QAbstractButton)):
            if obj.text() and getattr(obj,'_last_display',None)!=(obj.text(),_LANGUAGE):
                obj._last_display=(obj.text(),_LANGUAGE)
                apply(obj,obj.text,obj.setText)
        return False

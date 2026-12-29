"""Guided tasks. Each step points at a real control, without invoking its action."""
from ui.studio import text


CATEGORIES = {
    'start': ('Начало работы', 'Getting started'),
    'geometry': ('Геометрия и механизация', 'Geometry and high lift'),
    'cad': ('CAD и сборка', 'CAD and assembly'),
    'mesh': ('Сетка', 'Meshing'),
    'solver': ('Решатель и режимы', 'Solver and runs'),
    'flow': ('Поля и визуализация', 'Fields and visualization'),
    'opt': ('Оптимизация', 'Optimization'),
    'structure': ('Массы и конструкция', 'Mass and structures'),
    'analysis': ('Характеристики и отчёты', 'Performance and reports'),
    'diagnostics': ('Диагностика', 'Troubleshooting'),
}


def catalog(w):
    from ui.guide_tasks import tasks
    return basic_routes(w) + extra_routes(w) + tasks(w)


def basic_routes(w):
    def step(page, control, ru, en):
        return getattr(w, 'item_'+page), control, text(ru, en)

    intro = [
        (w.item_components,w.model_button,'Перетащите STL или CAD на окно. Здесь же можно создать самолёт из параметров.'),
        (w.item_rules,w.combo_flight_preset,'Задайте скорость, высоту и угол атаки. Пресеты заполняют поля примерами. После изменения нажмите «Применить».'),
        (w.item_mesh,w.ribbon_btn_mesh,'Выберите форму области и качество. Постройте сетку и дождитесь проверки её границ.'),
        (w.item_solver,w.ribbon_btn_run,'Укажите SU2_CFD, проверьте лицензию и запустите расчёт. Рядом находятся пауза и остановка.'),
        (w.item_results,w.bottom_tabs,'Смотрите прогресс и результаты на вкладках. Чтобы снова увидеть всю модель, нажмите F.')]
    _, flight, mesh, _, _ = intro
    polar = step('solver', w.rb_sweep,
        'Выберите поляру, задайте начало, конец и шаг угла атаки. Проверьте число точек перед запуском.',
        'Select Sweep. Set the first angle, last angle and step. Check the point count before running.')
    plot = step('specials', w.sp_w['btn_polar'],
        'Постройте поляру по таблице одного режима. Исключите ошибки и проверьте сходимость точек до оценки CL/CD.',
        'Plot one flight condition. Check errors and convergence before interpreting CL/CD.')
    field = step('flow_viz', w.combo_scalar,
        'В списке точек выберите угол. Смените Pressure на Velocity. Карта обновится сразу. Если точек нет, откройте surface_flow.vtu вручную.',
        'Select an angle and switch from Pressure to Velocity. The map updates immediately. If the list is empty, open surface_flow.vtu manually.')
    mass = step('balance', w.mb_w['btn_fill'],
        'Загрузите детали из модели. Для каждой задайте массу в кг и проверьте координаты её центра масс в метрах.',
        'Fill from model. Enter each mass in kg and check its centre of gravity coordinates in metres.')
    loads = step('structural', w.st_w['btn_vn'],
        'Проверьте массу, площадь, CLmax и скорости. Постройте V-n. Сравните перегрузки от манёвра и порыва.',
        'Check mass, area, CLmax and speeds. Plot V-n and compare manoeuvre and gust load factors.')
    strength = step('structural', w.st_w['btn_calc'],
        'Задайте расчётную перегрузку из V-n и параметры сечения. Рассчитайте прочность. Проверьте запасы по изгибу и сдвигу, затем прогиб.',
        'Enter the governing V-n load factor and section data. Calculate strength. Check bending and shear margins, then tip deflection.')
    beam = step('structural', w.st_w['btn_beam'],
        'Откройте лонжерон. Выберите материал, задайте полки и стенку. Сначала проверьте эпюры на эллиптической нагрузке.',
        'Open the spar tool. Choose a material and enter flange and web dimensions. Check the diagrams with an elliptical load first.')
    compare = step('results', w.menuBar(),
        'В меню «Расчёты» сохраните вариант до изменения проекта. Откройте «Анализ и сравнение» и сравните режимы при одинаковых опорных величинах.',
        'Save a variant under Calculations before changing the project. Open Analysis and comparison and use consistent reference values.')
    return [
        ('start', text('Обдув · от модели до результата','CFD · model to results'), intro),
        ('start', text('Первый запуск и лицензия','First launch and licence'), [
            step('solver', w.menuBar(), 'В меню «Лицензия» проверьте статус. Для нового компьютера активируйте ключ или начните доступный пробный период.',
                 'Check status in the License menu. On a new machine activate your key or start an available trial.'),
            step('solver', w.txt_su2_path, 'Укажите путь к SU2_CFD и проверьте доступность решателя. Сначала запустите одну точку на небольшой сетке.',
                 'Set the SU2_CFD path and verify solver availability. Start with one point on a small mesh.')]),
        ('cad', text('Импорт CAD и сборка','CAD import and assembly'), [
            step('components', w.wizard_hint, 'Для сборки подготовьте исходные файлы в общих единицах и проверьте ориентацию носа по −X.',
                 'Prepare assembly files in the same units and verify the nose points toward −X.'),
            step('components', w.btn_add_import, 'Импортируйте геометрию и назначьте роли деталям. Выберите деталь для перемещения или поворота.',
                 'Import the geometry and assign roles. Select a component to move or rotate it.'),
            step('components', w.combo_model_units, 'Сверьте размах с чертежом. При необходимости примените единицы ко всей модели один раз.',
                 'Check span against the drawing. Apply the correct model units once if needed.'), mesh]),
        ('geometry', text('Самолёт и механизация','Aircraft and high-lift devices'), [
            step('fuselage', w.btn_gen_fuselage, 'Задайте длину и диаметр. Создайте фюзеляж для автоподбора крыла.',
                 'Enter length and diameter. Generate the fuselage to fit the wing.'),
            step('wing', w.w_span, 'Проверьте полный размах, обе хорды, крутку и профиль NACA. Сгенерируйте крыло.',
                 'Check full span, both chords, twist and NACA profile. Generate the wing.'),
            step('flaps_slats', w.flap_enabled, 'Задайте конец панели, сдвиг и отклонение. Обновите крыло и проверьте зазоры.',
                 'Set span limit, travel and deflection. Regenerate the wing and inspect clearances.'),
            step('stabilizers', w.hs_span, 'Создайте горизонтальное и вертикальное оперение. Осмотрите стыки и положение руля.',
                 'Generate the horizontal and vertical tail. Inspect joints and elevator position.'), mesh]),
        ('solver', text('Условия и настройки SU2','Flight and SU2 setup'), [flight,
            step('rules', w.combo_preset, 'Выберите набор ограничений и прочитайте описание перед загрузкой. Жёсткие нарушения блокируют запуск. Проверьте модель и конфликты границ.',
                 'Review the constraint set before loading. Hard violations block a run. Check geometry and conflicting limits.'),
            step('presets', w.pr_w['combo'], 'Выберите конфигурацию, прочитайте её параметры и примените к проекту. Сверьте настройки в решателе.',
                 'Review a configuration and apply it to the project. Check the solver settings.'),
            step('solver', w.combo_solver, 'Для невязкого расчёта выберите Euler. Для вязкого сопротивления нужна подходящая вязкая модель и сетка у стенки.',
                 'Use Euler for inviscid flow. Viscous drag requires a suitable viscous model and near-wall mesh.')]),
        ('mesh', text('Симметрия, сетка и адаптация','Symmetry, mesh and adaptation'), [
            step('mesh', w.domain_shape, 'Задайте внешнюю область. Для симметричного самолёта без скольжения проверьте XZ при Y = 0. При асимметрии используйте полную модель.',
                 'Set the outer domain. For symmetric geometry with no sideslip check XZ at Y = 0. Use a full model for asymmetric flow.'),
            step('mesh', w.combo_mesh_quality, 'Начните с грубой сетки для осмотра. На средней и точной сравните разрешение кромок, размеры ячеек и число узлов.',
                 'Start coarse for inspection. Compare edge resolution, cell sizes and node counts on medium and fine meshes.'), mesh,
            step('mesh', w.btn_adapt_cp, 'После расчёта сохраните исходный вариант. Уточните сетку по Cp и повторите режим. Сравните CL и CD.',
                 'Save a baseline after solving. Refine by Cp, repeat the condition and compare CL and CD.')]),
        ('solver', text('Поляра и очередь режимов','Polar and batch runs'), [flight, polar,
            step('solver', w.input_aoa_step, 'Для углов от −2° до 6° с шагом 2° ожидайте пять точек. Запустите расчёт и проверьте статус каждой строки перед построением поляры.',
                 'From −2° to 6° in 2° steps expect five points. Run and check each row before plotting the polar.'),
            step('solver', w.menuBar(), 'Для нескольких скоростей и высот откройте «Расчёты → Очередь режимов». Проверьте таблицу плана. В результатах выбирайте один режим за раз.',
                 'For several speeds and altitudes use Calculations → Run queue. Review the plan. Inspect one condition at a time.'), plot]),
        ('diagnostics', text('Сходимость и восстановление','Convergence and recovery'), [
            step('solver', w.bottom_tabs, 'На вкладке хода расчёта следите за невязками, CL и CD. Если достигнут лимит итераций, проверьте сходимость до использования точки.',
                 'Monitor residuals, CL and CD in the progress tab. Review convergence before using points at the iteration limit.'),
            step('solver', w.menuBar(), 'Для перерыва используйте паузу и дождитесь подтверждения. При следующем запуске подтвердите продолжение сохранённой сессии. Для проекта доступна автокопия в меню «Файл».',
                 'Pause and wait for confirmation. Accept the saved session on restart. The File menu also offers project autosave recovery.')]),
        ('flow', text('Поля, сечения и след','Fields, sections and wake'), [field,
            step('flow_viz', w.field_mode, 'Для сечения нужен соседний flow.vtu. Выберите нормаль и сдвиньте плоскость. Для следа задайте X за крылом и скорость U∞.',
                 'Sections require flow.vtu next to the surface. Choose the normal and move the plane. For wake deficit set X downstream and enter U∞.'),
            step('flow_viz', w.probe, 'Включите измерение и щёлкните по карте. Проверьте значение в ближайшем узле. Сохраните вид в PNG.',
                 'Enable probing and click the map. Inspect the nearest node. Save the view as PNG.')]),
        ('opt', text('Оптимизация и перебор','Optimization and parameter study'), [
            step('opt', w.opt_target_cl, 'Проверьте исходный расчёт. Задайте целевые CL и качество для оптимизации.',
                 'Validate the baseline run. Set target CL and lift-to-drag ratio for optimization.'),
            step('opt', w.doe_table, 'Для перебора задайте диапазоны параметров. Начните с малого числа вариантов, проверьте допустимость геометрии.',
                 'Set parameter ranges for a study. Start with a small sample and check geometry validity.'),
            step('history', w.history_table, 'Сравните геометрию и качество вариантов. Для выбранного крыла перестройте сетку и перепроверьте расчёт.',
                 'Compare geometry and performance. Rebuild the mesh and verify the selected wing.')]),
        ('structure', text('Массы и балансировка','Mass and balance'), [mass, polar,
            step('balance', w.mb_w['cm_de'], 'Для оценки отклонения руля задайте производную момента по отклонению. Проверьте знак и единицы. Сопоставьте требуемый угол с доступным ходом.',
                 'For elevator trim enter the moment derivative. Check sign and units and compare the angle with available travel.'),
            step('balance', w.mb_w['btn_calc'], 'На линейном участке поляры проверьте наклон Cm(CL). Рассчитайте центровку, сверьте ЦМ и нейтральную точку в долях САХ.',
                 'Check the Cm(CL) slope over the linear range. Calculate balance and compare CG and neutral point in MAC fractions.')]),
        ('structure', text('V-n и прочность крыла','V-n and wing strength'), [mass, loads,
            step('structural', w.st_w['cl_max'], 'Для CLmax используйте подтверждённый максимум, для наклона — линейный участок в 1/рад. Проверьте, что заданная крейсерская скорость выше скорости сваливания.',
                 'Use a resolved peak for CLmax and the linear slope per radian. Check cruise speed exceeds stall speed.'),
            step('structural', w.st_w['sigma_allow'], 'Введите предел материала в Па и проверьте коэффициент запаса. Для 250 МПа введите 250000000 Па.',
                 'Enter material strength in Pa and check the safety factor. Use 250000000 Pa for 250 MPa.'), strength]),
        ('structure', text('Лонжерон и нагрузки SU2','Spar and SU2 loads'), [beam, field,
            step('structural', w.st_w['btn_beam'], 'Выберите SU2, консоль и поле давления. Для Cp сверьте скорость и плотность именно этой точки. Проверьте метры и выделение крыла на вкладке граней.',
              'Select SU2, side and pressure field. For Cp use this point’s speed and density. Verify metres and wing selection on the face tab.'),
             step('structural', w.st_w['btn_beam'], 'Подтвердите выбор и рассчитайте. Сверьте интеграл нагрузки с силой на выбранной консоли. Вертикальная Fz может отличаться от подъёмной силы.',
              'Confirm and calculate. Check the load integral against force on this side. Vertical Fz may differ from lift.'),
             step('structural', w.st_w['btn_beam'], 'Без концевых сил и пар Q и M на свободном конце близки к нулю. У заделки проверьте нулевой прогиб. Сверьте CSV и масштаб изображения.',
              'Without tip loads or couples, shear and moment approach zero at the tip. Check zero root deflection and compare CSV with the display scale.')]),
        ('structure', text('Флаттер и дивергенция','Flutter and divergence'), [mass, strength,
            step('aeroelastic', w.ae_w['x_ea_ratio'], 'Для типичного сечения сверьте массу крыла, ось упругости и ЦМ. Используйте доли хорды от одной точки отсчёта.',
                 'Check wing mass, elastic axis and CG for the typical section. Use chord fractions from the same origin.'),
            step('aeroelastic', w.ae_w['v_dive'], 'Проверьте плотность, расчётную скорость и требуемый запас. Сверьте ось упругости и центр масс в долях хорды.',
              'Check density, design speed and required margin. Verify elastic axis and CG as chord fractions.'),
             step('aeroelastic', w.ae_w['btn_check'], 'Сопоставьте скорость флаттера и статической дивергенции. Для запаса разделите меньшую на опорную скорость. 230 / 200 = 1,15.',
              'Compare flutter and static divergence speeds. Divide the smaller by the reference speed. 230 / 200 = 1.15.'),
             step('aeroelastic', w.ae_w['btn_plot'], 'На V-g проверьте смену знака у нуля. Не экстраполируйте пересечение за диапазон графика. Типичное сечение даёт предварительную оценку.',
              'Inspect V-g for a zero crossing. Do not extrapolate beyond the plot. A typical section gives a preliminary estimate.')]),
        ('analysis', text('Сравнение, характеристики и GCI','Comparison, performance and GCI'), [compare,
            step('results', w.menuBar(), 'В «Качество и устойчивость» введите числа ячеек трёх подобных сеток от грубой к точной и CL или CD в том же порядке. Сверьте режим, сходимость и порядок уточнения до оценки GCI.',
                 'Under quality and stability enter cell counts from coarse to fine and CL or CD in the same order. Check conditions, convergence and refinement order before using GCI.')]),
        ('analysis', text('Отчёты и сохранение','Reports and saving'), [plot,
            step('specials', w.sp_w['btn_report'], 'Выгрузите поляру в CSV или сохраните HTML/TXT. PDF, Word и Excel доступны в «Расчёты → Анализ и сравнение».',
                 'Export the polar to CSV or save HTML/TXT. Use the analysis window for PDF, Word and Excel.'),
            step('results', w.save_button, 'Сохраните проект дискетой. Правый щелчок создаёт отдельную копию через «Сохранить как». Для переноса используйте архив ZIP в меню «Файл».',
                 'Save with the disk icon. Right-click for Save As. Use the ZIP archive in File to transfer a project.')])
    ]


def extra_routes(w):
    """Short task guides. The first target also identifies the in-panel shortcut."""
    def step(page, control, ru, en):
        return getattr(w, 'item_'+page), control, text(ru, en)

    def device(control, ru, en):
        return step('flaps_slats', control, ru, en)

    generate = step('wing', w.btn_gen_wing,
        'Сохраните копию проекта. Генератор заменит детали с ролями крыла, закрылков и предкрылков. После настройки нажмите «Сгенерировать крыло».',
        'Save a project copy. Generation replaces parts assigned wing, flap and slat roles. Click Generate wing after setup.')
    check = step('mesh', w.combo_mesh_quality,
        'Осмотрите стыки сбоку и сверху. При пересечениях исправьте геометрию. Перестройте сетку и убедитесь, что тонкие детали и зазоры сохранились.',
        'Inspect joints from the side and above. Correct intersections. Remesh and check that thin parts and gaps are resolved.')
    return [
        ('geometry', text('Закрылки · задняя кромка', 'Flaps · trailing edge'), [
            device(w.flap_enabled, 'Закрылок меняет форму задней части крыла. Включите его для параметрического крыла. Для сравнения сначала сохраните вариант без механизации.',
                   'Flaps change the aft part of the wing. Save a clean reference first, then enable flaps for the parametric wing.'),
            device(w.flap_deflection, 'Попробуйте 15° вниз. Меняйте по одному параметру. Сравнивайте CL и CD при одинаковых скорости и угле атаки.',
                   'Try 15° down. Vary one parameter at a time. Compare CL and CD at the same speed and angle of attack.'),
            device(w.flap_span_ratio, 'Панель начинается на 5% полуразмаха. При 0,50 и размахе 10 м она идёт от 0,25 до 2,50 м от оси на каждой стороне.',
                   'The panel starts at 5% of semispan. With 0.50 and a 10 m span it runs from 0.25 to 2.50 m from the axis on each side.'),
            device(w.flap_chord_ratio, 'Здесь 0,25 задаёт положение шарнира на 75% корневой хорды. Хорда самой панели фиксирована на 30%. Глубину оси генератор не учитывает.',
                   'Here 0.25 places the hinge at 75% of root chord. Panel chord is fixed at 30%. Hinge depth is ignored.'),
            device(w.flap_slide, 'Выдвижение сдвигает панель назад. При корневой хорде 1,5 м значение 0,06 даёт 9 см. Проверьте, что панель не пересекает крыло.',
                   'Extension moves the panel aft. At 1.5 m root chord, 0.06 gives 9 cm. Check that the panel clears the wing.'),
            generate, check]),
        ('geometry', text('Предкрылки · передняя кромка', 'Slats · leading edge'), [
            device(w.slat_enabled, 'Предкрылок устанавливают у передней кромки для работы на больших углах атаки. Для отдельной проверки выключите закрылки.',
                   'Slats sit near the leading edge for high-angle operation. Disable flaps to isolate their effect.'),
            device(w.slat_deflection, 'Начните с 10°. Угол поворачивает отдельную панель. Паз в основном профиле автоматически не вырезается.',
                   'Start at 10°. This rotates a separate panel. The generator does not cut a recess in the wing.'),
            device(w.slat_span_ratio, 'Начало панели фиксировано на 10% полуразмаха. При размахе 10 м и значении 0,80 панель занимает участок от 0,5 до 4 м от оси.',
                   'The panel starts at 10% of semispan. With 10 m span and 0.80, it extends from 0.5 to 4 m from the axis.'),
            device(w.slat_slide, 'Выдвижение вперёд 0,04 при корневой хорде 1,5 м даёт 6 см. Хорда панели фиксирована на 18% корневой хорды.',
                   'Forward travel of 0.04 at 1.5 m root chord gives 6 cm. Panel chord is fixed at 18% of root chord.'),
            generate, check]),
        ('geometry', text('Излом крыла', 'Wing kink'), [
            step('wing', w.chk_kink, 'Включите излом для двух участков с разной стреловидностью. Внутренний угол задаётся у корня.',
                 'Enable a kink for two sweep angles. Set the inboard sweep at the root.'),
            step('wing', w.w_kink_pos, 'При полном размахе 10 м значение 0,40 ставит стык в 2 м от оси. Задайте хорду стыка в метрах.',
                 'At 10 m full span, 0.40 puts the joint 2 m from the axis. Enter its chord in metres.'),
            step('wing', w.w_sweep_outer, 'Задайте наружную стреловидность. После генерации откройте вид XY и проверьте обе консоли.', 'Set outboard sweep. After generation check both halves in XY view.'), generate]),
        ('geometry', text('Область и автоподбор крыла', 'Wing box and automatic sizing'), [
            step('wing', w.btn_auto_wing, 'Создайте фюзеляж или назначьте детали эту роль. Автоподбор сразу создаст крыло. Сохраните исходный проект.',
                 'Create a fuselage or assign that role. Auto-fit generates a wing immediately. Save your original project first.'),
            step('wing', w.wbox_ly, 'Размер Y ограничивает полный размах до 98% ширины области. При ширине 9,20 м предел равен 9,016 м.',
                 'Y size limits span to 98% of box width. A 9.20 m box permits up to 9.016 m.'),
            step('wing', w.box_preview, 'Покажите область. Проверьте центр и размеры по XYZ. После генерации сверьте фактический размах в журнале.',
                 'Preview the box. Check its centre and XYZ dimensions. Verify actual span in the log after generation.')]),
        ('geometry', text('Руль высоты и стабилизатор', 'Elevator and stabilizer'), [
            step('stabilizers', w.hs_auto, 'Автоподбор использует фюзеляж. Для ручной установки отключите его и задайте размах, хорду, X и Z.',
                 'Automatic sizing uses the fuselage. For manual placement disable it and enter span, chord, X and Z.'),
            step('stabilizers', w.elev_deflection, 'Сначала проверьте нейтральное положение 0°. Затем попробуйте 5° и проверьте направление отклонения в проекции XZ.',
                 'Check neutral at 0°. Then try 5° and verify the direction in XZ view.'),
            step('stabilizers', w.generate_hs_button, 'Создайте ГО. В компонентах появятся стабилизатор и руль. Для сравнения Cm используйте одну точку приведения моментов.',
                 'Generate the tailplane. Check for both stabilizer and elevator. Compare Cm about the same reference point.'), check]),
        ('geometry', text('Киль · вертикальное оперение', 'Fin · vertical tail'), [
            step('stabilizers', w.vk_height, 'Задайте высоту от фюзеляжа, корневую хорду и стреловидность киля. Проверьте единицы.',
                 'Enter height above the fuselage, root chord and sweep. Check units.'),
            step('stabilizers', w.vk_pos_x, 'Совместите основание с хвостовой частью координатами X и Z. Проверьте положение сбоку.',
                 'Place the fin root on the aft fuselage with X and Z. Inspect from the side.'),
            step('stabilizers', w.generate_vk_button, 'Сгенерируйте ВО отдельно от ГО. Сверьте стык с фюзеляжем и горизонтальным оперением.',
                 'Generate the fin separately. Check its junction with fuselage and tailplane.'), check]),
        ('cad', text('Сдвиг и поворот детали', 'Move and rotate a part'), [
            step('components', w.move_step, 'Выберите деталь. Шаг 0,01 м даёт 1 см за нажатие + или − по выбранной оси.',
                 'Select a part. A 0.01 m step moves it by 1 cm per + or − along the selected axis.'),
            step('components', w.angle_step, 'Задайте шаг в градусах. Используйте кнопки поворота или дугу в сцене. При отпускании угол округляется до шага.',
                 'Set a step in degrees. Use rotation buttons or drag an arc. Releasing snaps the angle to the step.'), check]),
        ('mesh', text('Восстановление STL', 'STL reconstruction'), [
            step('mesh', w.repair, 'Сначала сохраните исходную модель. При проблемах с оболочкой попробуйте приближённое восстановление. Сохраняется крупнейшая оболочка каждого файла.',
                 'Save the original first. Try approximate reconstruction for a damaged shell. Only the largest shell per file survives.'),
            step('mesh', w.samples, 'Проверьте детализацию на пробной сетке. Сверьте тонкие кромки и щели с исходной моделью. При потере деталей исправьте STL в CAD.',
                 'Test the resolution on a trial mesh. Check edges and gaps against the source. Repair the STL in CAD if details disappear.'), check]),
        ('solver', text('Ядра, OpenMP и MPI', 'CPU cores, OpenMP and MPI'), [
            step('solver', w.parallel, 'OpenMP использует потоки одного процесса. Для MPI нужны соответствующая сборка SU2 и mpiexec. При сомнениях проверьте один поток.',
                 'OpenMP uses one process with threads. MPI requires an MPI build and mpiexec. Test one thread if unsure.'),
            step('solver', w.spin_cpu_cores, 'Начните с небольшого числа ядер. Сравнивайте время одной итерации на одинаковой сетке.',
                 'Start with a few cores. Compare iteration times on the same mesh.'),
            step('solver', w.btn_apply_cores, 'Примените нагрузку. У текущей точки OpenMP можно ограничить доступные ядра. Новое число потоков или процессов MPI вступит в силу при следующем запуске.',
                 'Apply the load. You can restrict available CPUs during an OpenMP point. New thread or MPI process counts apply at the next start.')]),
        ('flow', text('Сечение и график Cp', 'Section and Cp plot'), [
            step('flow_viz', w.flow_point, 'Выберите точку с поверхностью и полем Cp. Для объёмного сечения рядом понадобится flow.vtu.',
                 'Choose a point with surface Cp data. A volume slice also requires flow.vtu.'),
            step('flow_viz', w.field_mode, 'Выберите «Сечение» и нормаль Y. Введите координату внутри крыла, вдали от фюзеляжа и законцовки.',
                 'Choose Section and the Y normal. Set a coordinate inside the wing away from the fuselage and tip.'),
            step('flow_viz', w.chord_button, 'Постройте Cp(x/c). График пересекает всю поверхность при заданном Y. Если попали другие детали, смените координату.',
                 'Plot Cp(x/c). The cut includes the full surface at this Y. Change the coordinate if other parts appear.')])
    ]

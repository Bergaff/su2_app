"""Guided tasks. Each step points at a real control, without invoking its action."""
from ui.studio import text


def routes(w):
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
        (text('Обдув · от модели до результата','CFD · model to results'), intro),
        (text('Первый запуск и лицензия','First launch and licence'), [
            step('solver', w.menuBar(), 'В меню «Лицензия» проверьте статус. Для нового компьютера активируйте ключ или начните доступный пробный период.',
                 'Check status in the License menu. On a new machine activate your key or start an available trial.'),
            step('solver', w.txt_su2_path, 'Укажите путь к SU2_CFD и проверьте доступность решателя. Сначала запустите одну точку на небольшой сетке.',
                 'Set the SU2_CFD path and verify solver availability. Start with one point on a small mesh.')]),
        (text('Импорт CAD и сборка','CAD import and assembly'), [
            step('components', w.btn_add_import, 'Импортируйте геометрию и назначьте роли деталям. Выберите деталь для перемещения или поворота.',
                 'Import the geometry and assign roles. Select a component to move or rotate it.'),
            step('rules', w.combo_model_units, 'Сверьте размах с чертежом. При необходимости примените единицы ко всей модели один раз.',
                 'Check span against the drawing. Apply the correct model units once if needed.'), mesh]),
        (text('Самолёт и механизация','Aircraft and high-lift devices'), [
            step('fuselage', w.btn_gen_fuselage, 'Задайте длину и диаметр. Создайте фюзеляж для автоподбора крыла.',
                 'Enter length and diameter. Generate the fuselage to fit the wing.'),
            step('wing', w.w_span, 'Проверьте полный размах, обе хорды, крутку и профиль NACA. Сгенерируйте крыло.',
                 'Check full span, both chords, twist and NACA profile. Generate the wing.'),
            step('flaps_slats', w.flap_enabled, 'Задайте доли размаха, хорды и отклонение. Обновите крыло и проверьте зазоры.',
                 'Set span fraction, chord fraction and deflection. Regenerate the wing and inspect clearances.'),
            step('stabilizers', w.hs_span, 'Создайте горизонтальное и вертикальное оперение. Осмотрите стыки и положение руля.',
                 'Generate the horizontal and vertical tail. Inspect joints and elevator position.'), mesh]),
        (text('Условия и настройки SU2','Flight and SU2 setup'), [flight,
            step('rules', w.combo_preset, 'Выберите набор ограничений и прочитайте описание перед загрузкой. Жёсткие нарушения блокируют запуск. Проверьте модель и конфликты границ.',
                 'Review the constraint set before loading. Hard violations block a run. Check geometry and conflicting limits.'),
            step('presets', w.pr_w['combo'], 'Выберите конфигурацию, прочитайте её параметры и примените к проекту. Сверьте настройки в решателе.',
                 'Review a configuration and apply it to the project. Check the solver settings.'),
            step('solver', w.combo_solver, 'Для невязкого расчёта выберите Euler. Для вязкого сопротивления нужна подходящая вязкая модель и сетка у стенки.',
                 'Use Euler for inviscid flow. Viscous drag requires a suitable viscous model and near-wall mesh.')]),
        (text('Симметрия, сетка и адаптация','Symmetry, mesh and adaptation'), [
            step('mesh', w.domain_shape, 'Задайте внешнюю область. Для симметричного самолёта без скольжения проверьте XZ при Y = 0. При асимметрии используйте полную модель.',
                 'Set the outer domain. For symmetric geometry with no sideslip check XZ at Y = 0. Use a full model for asymmetric flow.'), mesh,
            step('mesh', w.btn_adapt_cp, 'После расчёта сохраните исходный вариант. Уточните сетку по Cp и повторите режим. Сравните CL и CD.',
                 'Save a baseline after solving. Refine by Cp, repeat the condition and compare CL and CD.')]),
        (text('Поляра и очередь режимов','Polar and batch runs'), [flight, polar,
            step('solver', w.menuBar(), 'Для нескольких скоростей и высот откройте «Расчёты → Очередь режимов». Проверьте таблицу плана. В результатах выбирайте один режим за раз.',
                 'For several speeds and altitudes use Calculations → Run queue. Review the plan. Inspect one condition at a time.'), plot]),
        (text('Сходимость и восстановление','Convergence and recovery'), [
            step('solver', w.bottom_tabs, 'На вкладке хода расчёта следите за невязками, CL и CD. Если достигнут лимит итераций, проверьте сходимость до использования точки.',
                 'Monitor residuals, CL and CD in the progress tab. Review convergence before using points at the iteration limit.'),
            step('solver', w.menuBar(), 'Для перерыва используйте паузу и дождитесь подтверждения. При следующем запуске подтвердите продолжение сохранённой сессии. Для проекта доступна автокопия в меню «Файл».',
                 'Pause and wait for confirmation. Accept the saved session on restart. The File menu also offers project autosave recovery.')]),
        (text('Поля, сечения и след','Fields, sections and wake'), [field,
            step('flow_viz', w.field_mode, 'Для сечения нужен соседний flow.vtu. Выберите нормаль и сдвиньте плоскость. Для следа задайте X за крылом и скорость U∞.',
                 'Sections require flow.vtu next to the surface. Choose the normal and move the plane. For wake deficit set X downstream and enter U∞.'),
            step('flow_viz', w.probe, 'Включите измерение и щёлкните по карте. Проверьте значение в ближайшем узле. Сохраните вид в PNG.',
                 'Enable probing and click the map. Inspect the nearest node. Save the view as PNG.')]),
        (text('Оптимизация и перебор','Optimization and parameter study'), [
            step('opt', w.opt_target_cl, 'Проверьте исходный расчёт. Задайте целевые CL и качество для оптимизации.',
                 'Validate the baseline run. Set target CL and lift-to-drag ratio for optimization.'),
            step('opt', w.doe_table, 'Для перебора задайте диапазоны параметров. Начните с малого числа вариантов, проверьте допустимость геометрии.',
                 'Set parameter ranges for a study. Start with a small sample and check geometry validity.'),
            step('history', w.history_table, 'Сравните геометрию и качество вариантов. Для выбранного крыла перестройте сетку и перепроверьте расчёт.',
                 'Compare geometry and performance. Rebuild the mesh and verify the selected wing.')]),
        (text('Массы и балансировка','Mass and balance'), [mass, polar,
            step('balance', w.mb_w['btn_calc'], 'На линейном участке поляры проверьте наклон Cm(CL). Рассчитайте центровку, сверьте ЦМ и нейтральную точку в долях САХ.',
                 'Check the Cm(CL) slope over the linear range. Calculate balance and compare CG and neutral point in MAC fractions.')]),
        (text('V-n и прочность крыла','V-n and wing strength'), [mass, loads, strength]),
        (text('Лонжерон и нагрузки SU2','Spar and SU2 loads'), [beam, field,
            step('structural', w.st_w['btn_beam'], 'Для импорта давления выделите поверхность крыла. Сверьте суммарную силу и корневой момент, затем эпюры Q, M и прогиба.',
                 'Isolate the wing surface for pressure import. Check total force and root moment, then shear, moment and deflection diagrams.')]),
        (text('Флаттер и дивергенция','Flutter and divergence'), [mass, strength,
            step('aeroelastic', w.ae_w['btn_check'], 'Сверьте погонную массу, жёсткости и ось упругости. Рассчитайте обе критические скорости и сравните меньшую с расчётной.',
                 'Check mass per length, stiffness and elastic axis. Compare the lower critical speed with the design speed.'),
            step('aeroelastic', w.ae_w['btn_plot'], 'На диаграмме V-g найдите переход затухания через ноль. Это предварительная оценка, для допуска к полёту нужна отдельная проверка.',
                 'Look for zero damping on the V-g plot. This preliminary estimate requires independent validation before flight.')]),
        (text('Сравнение, характеристики и GCI','Comparison, performance and GCI'), [compare,
            step('results', w.menuBar(), 'В «Лётных характеристиках» проверьте массу и тягу. Для GCI нужны три последовательно сгущённые сетки при одном режиме и одинаковой геометрии.',
                 'Check mass and thrust under Flight performance. GCI needs three progressively refined meshes at the same condition and geometry.')]),
        (text('Отчёты и сохранение','Reports and saving'), [plot,
            step('specials', w.sp_w['btn_report'], 'Выгрузите поляру в CSV или сохраните HTML/TXT. PDF, Word и Excel доступны в «Расчёты → Анализ и сравнение».',
                 'Export the polar to CSV or save HTML/TXT. Use the analysis window for PDF, Word and Excel.'),
            step('results', w.save_button, 'Сохраните проект дискетой. Правый щелчок создаёт отдельную копию через «Сохранить как». Для переноса используйте архив ZIP в меню «Файл».',
                 'Save with the disk icon. Right-click for Save As. Use the ZIP archive in File to transfer a project.')])
    ]

<a id="contents"></a>
## Contents (English edition)

AeroOpt builds aircraft geometry, meshes it and runs SU2. This English
edition is a compact version of the full Russian manual; the F1 help
jumps to the matching topic. Screenshots and dialog captions follow the
application language (Language menu).

Quick start: build a model, set flight conditions, build the mesh, run
one point, then plot a polar. Chapters below follow the same order.

<a id="model"></a>
## 1. Create a model

Open the **Model** section. Either drop an STL/CAD file into the window,
or generate a parametric aircraft («Full aircraft»). Use the Import
Wizard: assign a role (fuselage, wing, stabilizer…) in the components
table. Press «Simplify or densify…» to change the polygon count of the
selected part with a slider — official cases like ONERA M6 are large and
benefit from simplification.

<a id="flight"></a>
## 2. Flight conditions

In **Flight** set speed, altitude and angle of attack, then press
Apply. Presets fill reasonable example values. Each solver point uses
these conditions.

<a id="symmetry"></a>
## 3. Half-model (symmetry)

If geometry and flow are symmetric, add a symmetry plane (XZ for most
aircraft) on the **Mesh** page. It halves the domain and speeds up both
meshing and solving. The app doubles forces automatically for
half-models — never double them yourself.

<a id="xz"></a>
## XZ plane specifics

The XZ cut passes through the fuselage. Keep the model symmetric about
Y = 0, otherwise the flow and forces will be wrong. The mesh log shows
what was moved to the symmetry marker.

<a id="timing"></a>
## Expected mesh times

Coarse — under a minute for typical models; Medium — a few minutes;
Fine — much longer because density comes from the surface triangles, not
from the preset. Simplify large imported parts first.

<a id="mesh"></a>
## 4. Build and check the mesh

Open **Mesh** and press «Build computation mesh». After the build the
log reports marker totals (airfoil, farfield, symmetry). The app guards
against empty body markers and void walls; if it rebuilds, read the
reason in the log.

<a id="solver"></a>
## 5. Configure SU2 and run a point

In **Solver** check the SU2_CFD path and CPU count, then launch from the
top bar. Presets: «safe» is first-order (robust, but Cd is not
meaningful), «ultra» is slow and careful. For viscous runs choose the
viscous mode — inviscid EULER Cd is dominated by artificial dissipation
at low Mach.

<a id="markers"></a>
## Boundary markers

airfoil — body walls; farfield — outer boundary; symmetry_xz — the cut
plane. SU2 needs every marker non-empty; the app validates this before
launch and refuses a broken mesh with a clear reason.

<a id="monitor"></a>
## 6. Monitor convergence

The «SU2 progress» tab shows residual, Cl and Cd live. A run is done
when the residual drops several decades and Cl/Cd stabilise. Stall and
divergence are detected automatically; the app retries with another
preset when useful.

<a id="sweep"></a>
## 7. Polar over angles of attack

Choose Sweep in the solver settings: first angle, last angle, step.
Each point re-uses the same mesh. Results land in the table — sort out
failed points before interpreting CL/CD.

<a id="retries"></a>
## Automatic retries

If a point does not converge, the app applies another preset
(ultra → safe) and restarts the point. The log shows the preset used for
every accepted line — Cd from first-order runs is inflated by numerical
viscosity.

<a id="compare"></a>
## Comparing runs

Store runs in history (Results → Save as variant) and compare polars of
different geometries from the same table. Keep mesh and reference values
consistent for fair comparison.

<a id="project"></a>
## 8. Projects, interface and recovery

Save the whole session (geometry, bodies, rules, report parameters) via
the save button (right-click — save as). Recent projects reopen from the
menu; autosave keeps a backup copy of the previous project file.

<a id="guide-list"></a>
## Guided tours and help

The «?» button opens step-by-step tours; the small «i» buttons near each
group open the relevant chapter. F1 opens help for the current page.

<a id="geometry"></a>
## 9. Components, CAD and high-lift devices

CAD formats (STEP, IGES, Parasolid, ACIS, BREP, NASTRAN, PLY, OBJ, OFF)
are triangulated through gmsh on import. Flaps and slats are generated
parametrically; each part keeps its own mass and centre of gravity in
the components table.

<a id="rules"></a>
## 10. Design rules and SU2 configuration

Design rules check parameters (span, chords, sweep, twist, area, mass,
Cl, Cd, Cm, K, Mach) against limits. Values are entered with units
(m/mm/in, degrees/radians, m², kg/t) and stored in base units. The SU2
menu edits config.cfg with hints.

<a id="refine"></a>
## 11. Mesh adaptation and accuracy

Adapt the mesh from a solved case (SU2_ADAPT or the built-in Cp-driven
remesh). Verify accuracy by doubling the surface resolution on a cheap
case and comparing coefficients.

<a id="numerics"></a>
## Numerics in brief

2nd-order MUSCL gives meaningful Cd but needs care at low Mach;
CFL ramping («разгон») starts small and accelerates. The «fast CFL»
option raises the ramp ceiling for well-behaved cases.

<a id="series"></a>
## 12. Solver modes and recovery

OpenMP threads apply at the next launch (a running SU2 cannot be
re-threaded). Pause stores history and stops SU2; resume restarts from
the latest restart file. There is no GPU build of SU2 8.x — CPU only.

<a id="opt"></a>
## 13. Mode queue and comparison

Queue several flight points; the app runs them one by one and collects
results in the table. Store and recall named variants for comparison.

## 14. Multipoint optimisation and sweeps

The DOE table sweeps parameters (span, chord, sweep…) rebuilding
geometry and mesh per row. Keep the set small first to estimate cost.

<a id="balance"></a>
## 15. Masses, centre of gravity and trim

Fill masses from the model, then run Trim &amp; Balance: neutral point,
static margin with corridor, trim CL and elevator angle, plus a verdict
ladder. Load the V-n case from the same page.

<a id="strength"></a>
## 16. Wing strength and deflection

Root bending moment, stresses, safety factor and tip deflection for the
manoeuvre + gust case. EI comes from the spar dimensions on the page.

<a id="vn"></a>
## 17. V-n diagram

Manoeuvre envelope plus gust lines (K_g computed from wing loading).
Save the diagram as PNG + CSV with the button below the plot.

<a id="elastic"></a>
## 18. Aeroelasticity: flutter and divergence

Estimated flutter speed and margin from bending-torsion approximations —
screening tool for early design only.

<a id="fields"></a>
## 19. Flow visualisation

Open surface_flow.vtu / flow.vtu of the last case. Maps: Cp, Mach,
velocity, Q-criterion vortices, wake cuts. All of these views can go
into the report via Export.

<a id="reports"></a>
## 20. Flight characteristics and reports

Best L/D, CL_max from the polar, flight performance estimates. Export
the report as HTML, TXT, Word or PDF and pick which figures (polar,
residuals, field maps, model snapshot) to include.

<a id="practice"></a>
## 21. Reference project and diagnostics

Files of every case stay in work/case_*/: config.cfg, history.csv,
surface_flow.vtu, mesh.su2 — send them when asking for support.

<a id="beam"></a>
## 22. Spar, SU2 loads and diagrams

The beam tool computes shear, bending and deflection from an elliptic,
uniform, triangular or SU2 pressure distribution; composite layers and
a material passport are included. Press «Go to the Section and SU2 tab»
in the Layers tab to configure the wing selection.

<a id="help"></a>
## If something goes wrong

Read the log — every refusal has a reason. Logs live in
%AeroOpt%/logs (Windows) or ~/.local/share/AeroOpt/logs (Linux).
Simplify oversized geometry, lower mesh quality, or switch the solver
preset before suspecting the tool itself.

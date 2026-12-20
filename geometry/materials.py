"""Physical properties of uniform solids. Lengths in m, densities in kg/m³."""
import math
import re
from pathlib import Path

import numpy as np

from physics.wing_beam import MATERIALS

DENSITIES = {key: props[1] for key, props in MATERIALS.items()}
DENSITIES.update({"Al 6061-T6": 2700, "Ti-6Al-4V": 4430, "ABS": 1040,
                  "PLA": 1240, "PETG": 1270, "Алюминий": 2700, "Сталь": 7850})
ALIASES = {"aluminium": "Алюминий", "aluminum": "Алюминий", "steel": "Сталь",
           "steel4130": "Сталь 4130"}


def normalized(name):
    return re.sub(r'[\s_-]+', '', name.casefold()).replace("aluminium", "aluminum")


def lookup(name):
    key = normalized(name)
    if key.startswith("aluminum") and key[8:9].isdigit():
        key = "al" + key[8:]
    return next((v for k, v in DENSITIES.items() if normalized(k) == key),
                DENSITIES.get(ALIASES.get(key)))


def properties(body):
    """Integrate closed oriented triangles about a nearby origin."""
    mesh = body["mesh"]
    if mesh.n_open_edges or not mesh.is_all_triangles:
        raise ValueError("Нужна замкнутая поверхность без открытых и неманифолдных рёбер.")
    if not np.isfinite(mesh.points).all():
        raise ValueError("Недопустимые координаты.")
    # Keep the orientation of inner shells (voids).
    surface = mesh.compute_normals(point_normals=False, consistent_normals=True,
                                   auto_orient_normals=False, inplace=False)
    origin = np.asarray(surface.center)
    points = np.asarray(surface.points, dtype=float) - origin
    faces = surface.regular_faces
    a, b, c = points[faces.T]
    weights = np.einsum("ij,ij->i", a, np.cross(b, c))
    volume = abs(weights.sum()) / 6
    if not math.isfinite(volume) or volume <= np.finfo(float).eps * surface.length**3:
        raise ValueError("Объём не определён.")
    center = origin + np.average(a+b+c, weights=weights, axis=0)/4
    return float(volume), center


def estimate(body):
    material = body.get("material") or {}
    if not isinstance(material, dict) or not material.get("density"):
        return None, None, "Укажите плотность." if material else "Выберите материал."
    try:
        density = float(material["density"])
        volume, center = properties(body)
        mass = density * volume
        if not math.isfinite(mass) or mass <= 0:
            raise ValueError("Проверьте плотность.")
        return mass, center, f"V = {volume:.7g} м³ · ρ = {density:g} кг/м³"
    except (ValueError, TypeError, RuntimeError) as exc:
        return None, None, str(exc)


def _density(entity, entities):
    """STEP derived SI unit with mass exponent 1 and length exponent -3."""
    value = re.search(r'(?:REAL|[A-Z_]*MEASURE)\s*\(\s*([-+.\dEe]+)\s*\)', entity, re.I)
    refs = re.findall(r'#\d+', entity)
    if not value or not refs:
        return None
    unit = entities.get(refs[-1], '')
    factors = {}
    for ref in re.findall(r'#\d+', unit):
        item = re.search(r'DERIVED_UNIT_ELEMENT\s*\(\s*(#\d+)\s*,\s*([-+.\dEe]+)', entities.get(ref, ''), re.I)
        if not item:
            return None
        si = re.search(r'SI_UNIT\s*\(\s*(\$|\.\w+\.)\s*,\s*\.(GRAM|METRE)\.', entities.get(item[1], '').upper())
        if not si or si[2] in factors:
            return None
        scale = {'$': 1, '.KILO.': 1000, '.CENTI.': .01, '.MILLI.': .001}.get(si[1])
        if scale is None or float(item[2]) != (1 if si[2] == 'GRAM' else -3):
            return None
        factors[si[2]] = scale
    if len(factors) == 2:
        rho = float(value[1])*factors['GRAM']*.001/factors['METRE']**3
        if math.isfinite(rho) and rho > 0:
            return rho


def step_materials(path):
    """STEP Part 21 material properties keyed by product definition, never file order."""
    if Path(path).suffix.lower() not in ('.step', '.stp'):
        return {}
    raw = Path(path).read_text(encoding='utf-8', errors='replace')
    if 'material' not in raw.lower() and 'density' not in raw.lower():
        return {}
    # Geometry can contain millions of entities. Keep only product and property data.
    entities = {match[1]: match[2] for match in re.finditer(r'(#\d+)\s*=\s*([^;]+);', raw)
                if re.match(r'(?:PRODUCT|PROPERTY_|REPRESENTATION|DESCRIPTIVE_|MEASURE_|DERIVED_|\()', match[2], re.I)}
    def refs(key):
        return re.findall(r'#\d+', entities.get(key, ''))
    def strings(key):
        return re.findall(r"'((?:[^']|'')*)'", entities.get(key, ''))
    products = {}
    for key, line in entities.items():
        if not line.upper().startswith('PROPERTY_DEFINITION_REPRESENTATION') or len(refs(key)) != 2:
            continue
        prop, rep = refs(key)
        if not refs(prop):
            continue
        target = refs(prop)[-1]
        if entities.get(target, '').upper().startswith('PRODUCT_DEFINITION_SHAPE') and refs(target):
            target = refs(target)[-1]
        if not entities.get(target, '').upper().startswith('PRODUCT_DEFINITION('):
            continue
        fields = products.setdefault(target, {'names': set(), 'densities': set()})
        for item in refs(rep):
            text = entities.get(item, '')
            labels = strings(prop)[:1]+strings(rep)[:1]+strings(item)[:1]
            label = ' '.join(labels).lower()
            if 'material' in label and text.upper().startswith('DESCRIPTIVE_REPRESENTATION_ITEM'):
                fields['names'].update(s.strip() for s in strings(item)[1:2] if s.strip())
            if 'density' in label:
                density = _density(text, entities)
                if density:
                    fields['densities'].add(density)
    result = {}
    for target, fields in products.items():
        if not refs(target) or not refs(refs(target)[0]):
            continue
        product = strings(refs(refs(target)[0])[0])
        if not product:
            continue
        part = (product[1] if len(product)>1 and product[1] else product[0]).strip()
        names, densities = fields['names'], fields['densities']
        if len(names)>1 or len(densities)>1 or part in result:
            result[part] = None
        elif names or densities:
            name = next(iter(names), 'STEP')
            result[part] = dict(name=name, density=next(iter(densities), lookup(name)),
                                source='STEP' if densities else 'STEP · справочник')
    # Only fall back to an unmatched name for a single-product file.
    if len(result) == 1 and sum(bool(re.match(r'PRODUCT\s*\(', line, re.I)) for line in entities.values()) == 1:
        result[''] = next(iter(result.values()))
    return result


def obj_material(path):
    """Only assign a single, explicit usemtl shared by every polygon."""
    names = set()
    current = None
    with open(path, encoding='utf-8', errors='replace') as stream:
        for line in stream:
            parts = line.partition('#')[0].split(None, 1)
            if len(parts) != 2:
                continue
            if parts[0] == 'usemtl':
                current = parts[1].strip()
            elif parts[0] == 'f':
                names.add(current)
                if len(names) > 1:
                    return None
    if names and None not in names:
        name = names.pop()
        return dict(name=name, density=lookup(name), source='OBJ · справочник')
